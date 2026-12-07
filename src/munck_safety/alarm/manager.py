"""
Gerenciador de alarmes e evidências.

- Alarme sonoro (arquivo .wav/.ogg ou beep sintético).
- Snapshot do frame no momento da intrusão.
- Log de eventos em JSONL auditável.
- Descarte de snapshots e registros JSONL fora do prazo de retenção.
"""
from __future__ import annotations

import errno
import itertools
import json
import os
import re
import secrets
import sqlite3
import stat
import threading
from contextlib import contextmanager, suppress
from datetime import datetime, timezone
from pathlib import Path
from typing import TYPE_CHECKING

from munck_safety.config import AlarmConfig
from munck_safety.logging_cfg import get_logger
from munck_safety.models import EventKind, SafetyEvent

if TYPE_CHECKING:
    from munck_safety.dashboard.store import EventStore

log = get_logger(__name__)

# Nível 2 — Perigo iminente: alarme sonoro pleno + snapshot
_ALARM_KINDS    = {EventKind.INTRUSION_START}
# Nível 1 — Atenção: só registro em log (sem som, sem parar operação)
_ATTENTION_KINDS = {EventKind.ATTENTION_START}
_SNAPSHOT_KINDS = {EventKind.INTRUSION_START, EventKind.MODEL_UNAVAILABLE}
ALERT_SNAPSHOT_MAX_EDGE = 640
ALERT_SNAPSHOT_JPEG_QUALITY = 70

# Snapshots ficam em subdiretório próprio, separados do SQLite e do JSONL.
SNAPSHOT_DIRNAME = "snapshots"
SNAPSHOT_NAME_RE = re.compile(r"snapshot_[A-Za-z0-9_-]+\.jpg")
_UNSAFE_NAME_CHARS = re.compile(r"[^A-Za-z0-9_-]")
_DIR_FD_OK = (
    hasattr(os, "O_NOFOLLOW")
    and hasattr(os, "O_DIRECTORY")
    and os.open in os.supports_dir_fd
    and os.unlink in os.supports_dir_fd
    and os.link in os.supports_dir_fd
    and os.stat in os.supports_dir_fd
    and os.rename in os.supports_dir_fd
    and os.mkdir in os.supports_dir_fd
    and os.rmdir in os.supports_dir_fd
    and os.scandir in os.supports_fd
)
_SNAPSHOT_WRITE_FLAGS = (
    os.O_WRONLY | os.O_CREAT | os.O_EXCL
    | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0)
)
_LOG_NOFOLLOW = getattr(os, "O_NOFOLLOW", 0)
_LOG_NAME = "events.jsonl"


def _at(directory: int | Path, name: str) -> str | Path:
    return name if isinstance(directory, int) else directory / name


def _fd(directory: int | Path) -> int | None:
    return directory if isinstance(directory, int) else None


def _file_version(info: os.stat_result) -> tuple[int, int, int, int]:
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns


class AlarmManager:
    """Processa SafetyEvent e executa resposta (som + evidência)."""

    def __init__(self, cfg: AlarmConfig, store: EventStore | None = None) -> None:
        self._cfg = cfg
        self._store = store  # EventStore opcional (Fase 2)
        self._artifacts, self._snapshots = prepare_evidence_dir(cfg.artifacts_dir)
        self._artifacts_stat = self._artifacts.stat(follow_symlinks=False)
        self._snapshots_stat = self._snapshots.stat(follow_symlinks=False)
        self._snapshot_lock = threading.Lock()
        self._adopt_legacy_snapshots()
        self._log_lock = threading.Lock()
        self._sound_backend = self._init_sound()

    def _adopt_legacy_snapshots(self) -> None:
        """Move para snapshots/ os JPGs que versões anteriores gravavam na raiz."""
        try:
            with (
                self._directories(snapshots=True) as (root, snapshots),
                os.scandir(root) as entries,
            ):
                for entry in entries:
                    if not (
                        SNAPSHOT_NAME_RE.fullmatch(entry.name)
                        and entry.is_file(follow_symlinks=False)
                    ):
                        continue
                    try:
                        self._adopt_legacy_snapshot(root, snapshots, entry.name)
                    except OSError as exc:
                        log.warning("snapshot_migration_failed", file=entry.name,
                                    error=type(exc).__name__)
        except OSError as exc:
            log.warning("snapshot_migration_failed", error=type(exc).__name__)

    def _adopt_legacy_snapshot(self, root, snapshots, name: str) -> None:
        # link + unlink nunca sobrescreve. Na colisão, o legado entra com outro nome:
        # sem evento associado, não é servido e segue a retenção por mtime como órfão.
        dest = name
        for n in itertools.count(1):
            try:
                self._check_portable(snapshots)
                os.link(_at(root, name), _at(snapshots, dest),
                        src_dir_fd=_fd(root), dst_dir_fd=_fd(snapshots), follow_symlinks=False)
                break
            except FileExistsError:
                dest = f"snapshot_legacy{n}_{name.removeprefix('snapshot_')}"
        self._check_portable(snapshots)
        os.unlink(_at(root, name), dir_fd=_fd(root))

    def _check_directories(self, *, snapshots: bool) -> None:
        locations = [(self._artifacts, self._artifacts_stat)]
        if snapshots:
            locations.append((self._snapshots, self._snapshots_stat))
        for path, expected in locations:
            if _is_redirected(path) or path.resolve() != path or not os.path.samestat(
                path.stat(follow_symlinks=False), expected,
            ):
                raise OSError(errno.ELOOP, "pasta de evidências redirecionada ou substituída")

    def _check_portable(self, directory: int | Path) -> None:
        if isinstance(directory, Path):
            self._check_directories(snapshots=directory != self._artifacts)

    @contextmanager
    def _directories(self, *, snapshots: bool = False):
        self._check_directories(snapshots=snapshots)
        if not _DIR_FD_OK:
            yield self._artifacts, self._snapshots
            return
        flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
        root = os.open(self._artifacts, flags)
        try:
            if not os.path.samestat(os.fstat(root), self._artifacts_stat):
                raise OSError(errno.ELOOP, "pasta de evidências substituída")
            if not snapshots:
                yield root, None
                return
            child = os.open(SNAPSHOT_DIRNAME, flags, dir_fd=root)
            try:
                if not os.path.samestat(os.fstat(child), self._snapshots_stat):
                    raise OSError(errno.ELOOP, "pasta de snapshots substituída")
                yield root, child
            finally:
                os.close(child)
        finally:
            os.close(root)

    def _write_snapshot(self, name: str, data: bytes) -> None:
        with self._directories(snapshots=True) as (_, snapshots):
            fd = os.open(_at(snapshots, name), _SNAPSHOT_WRITE_FLAGS, 0o600,
                         dir_fd=_fd(snapshots))
            with os.fdopen(fd, "wb") as f:
                f.write(data)

    def handle(self, event: SafetyEvent) -> int | None:
        self._log_event(event)
        snapshot_path: str | None = None

        if event.kind in _ALARM_KINDS:
            # Nível 2 — PERIGO: alarme sonoro pleno em thread separada
            threading.Thread(target=self._play_alarm, daemon=True).start()
        elif event.kind in _ATTENTION_KINDS:
            # Nível 1 — ATENÇÃO: beep suave único (não bloqueia)
            threading.Thread(target=self._play_attention, daemon=True).start()

        with self._snapshot_lock:
            if event.kind in _SNAPSHOT_KINDS and self._cfg.save_snapshots:
                snapshot_path = self._save_snapshot(event)
            if self._store is not None:
                try:
                    return self._store.save(event, snapshot_path)
                except Exception as exc:
                    log.warning("store_save_error", error=str(exc))
        return None

    def _play_alarm(self) -> None:
        if self._sound_backend == "pygame":
            self._play_pygame()
        elif self._sound_backend == "winsound":
            self._play_winsound()
        else:
            print("\a", end="", flush=True)

    def _play_pygame(self) -> None:
        try:
            import pygame  # type: ignore[import-untyped]
            if self._cfg.sound_file and Path(self._cfg.sound_file).exists():
                sound = pygame.mixer.Sound(self._cfg.sound_file)
                sound.set_volume(self._cfg.volume)
                sound.play()
            else:
                print("\a", end="", flush=True)
        except Exception as exc:
            log.warning("alarm_sound_error", error=str(exc))

    def _play_winsound(self) -> None:
        try:
            import winsound
            # Beep audível: 1000 Hz por 300ms, 3 vezes — PERIGO
            for _ in range(3):
                winsound.Beep(1000, 300)
        except Exception as exc:
            log.warning("alarm_winsound_error", error=str(exc))
            print("\a", end="", flush=True)

    def _play_attention(self) -> None:
        """Alerta leve de atenção — Nível 1. Tom suave, uma vez."""
        if self._sound_backend == "winsound":
            with suppress(Exception):
                import winsound
                winsound.Beep(600, 150)   # 600 Hz, 150ms — discreto
        elif self._sound_backend == "pygame":
            with suppress(Exception):
                import pygame  # type: ignore[import-untyped]  # noqa: F401
                # Sem arquivo de som — apenas beep de terminal
                print("\a", end="", flush=True)
        # backend "beep": sem som para não inundar o terminal

    def _save_snapshot(self, event: SafetyEvent) -> str | None:
        if event.frame is None:
            return None
        try:
            import cv2  # type: ignore[import-untyped]
            ts = datetime.now(tz=timezone.utc).strftime("%Y%m%dT%H%M%S%f")
            cam = _UNSAFE_NAME_CHARS.sub("_", event.camera_id or "unknown")
            name = f"snapshot_{ts}_{cam}_{event.kind.value}.jpg"
            height, width = event.frame.shape[:2]
            longest = max(height, width)
            if longest > ALERT_SNAPSHOT_MAX_EDGE:
                scale = ALERT_SNAPSHOT_MAX_EDGE / longest
                size = (max(1, round(width * scale)), max(1, round(height * scale)))
                image = cv2.resize(event.frame, size, interpolation=cv2.INTER_AREA)
            else:
                image = event.frame.copy()
            ok, buf = cv2.imencode(
                ".jpg", image, [cv2.IMWRITE_JPEG_QUALITY, ALERT_SNAPSHOT_JPEG_QUALITY],
            )
            if not ok:
                log.warning("snapshot_error", file=name, error="cv2.imencode returned False")
                return None
            self._write_snapshot(name, buf.tobytes())
            log.info("snapshot_saved", file=name)
            return name
        except Exception as exc:
            log.warning("snapshot_error", error=str(exc))
        return None

    def _log_event(self, event: SafetyEvent) -> None:
        try:
            ts = datetime.fromtimestamp(getattr(event, "timestamp", None), tz=timezone.utc)
        except (TypeError, ValueError, OverflowError, OSError):
            ts = datetime.now(tz=timezone.utc)
        record = {
            "ts": ts.isoformat(),
            "kind": event.kind.value,
            "severity": event.severity.value,
            "camera_id": event.camera_id,
            "track_id": event.track_id,
            "zone_id": event.zone_id,
            "message": event.message,
        }
        try:
            with self._log_lock, self._directories() as (root, _):
                fd = self._open_event_log(root, os.O_WRONLY | os.O_CREAT | os.O_APPEND)
                with os.fdopen(fd, "a", encoding="utf-8") as f:
                    f.write(json.dumps(record, ensure_ascii=False) + "\n")
        except Exception as exc:
            log.warning("event_log_error", error=str(exc))

    def purge_older_than(self, cutoff_ts: float) -> set[str] | None:
        """Purga arquivos e retorna os snapshots pendentes; None se não pôde classificá-los."""
        with self._snapshot_lock:
            snapshots, pending = self._purge_snapshots(cutoff_ts)
        records = self._purge_event_log(cutoff_ts)
        if snapshots or records:
            log.info("artifacts_purged", snapshots=snapshots, jsonl_records=records)
        return pending

    def _purge_snapshots(self, cutoff_ts: float) -> tuple[int, set[str] | None]:
        try:
            linked = self._store.snapshot_retention(cutoff_ts) if self._store else {}
        except sqlite3.Error as exc:
            log.warning("snapshot_purge_failed", error=type(exc).__name__)
            return 0, None
        try:
            with self._directories(snapshots=True) as (_, snapshots):
                return self._purge_snapshot_entries(snapshots, cutoff_ts, linked)
        except OSError as exc:
            log.warning("snapshot_purge_failed", error=type(exc).__name__)
            return 0, {
                name for name, current in linked.items()
                if not current and SNAPSHOT_NAME_RE.fullmatch(name)
            }

    def _purge_snapshot_entries(
        self, target, cutoff_ts: float, linked: dict[str, bool],
    ) -> tuple[int, set[str]]:
        removed = 0
        pending = set()
        with os.scandir(target) as entries:
            for entry in entries:
                if not SNAPSHOT_NAME_RE.fullmatch(entry.name) or linked.get(entry.name) is True:
                    continue
                deleted = 0
                try:
                    info = os.stat(
                        _at(target, entry.name), dir_fd=_fd(target), follow_symlinks=False,
                    )
                    if stat.S_ISREG(info.st_mode) and (
                        entry.name in linked or info.st_mtime < cutoff_ts
                    ):
                        deleted = self._remove_snapshot(target, entry.name, info)
                except OSError as exc:
                    log.warning("snapshot_purge_failed", file=entry.name,
                                error=type(exc).__name__)
                removed += deleted
                if not deleted and entry.name in linked:
                    pending.add(entry.name)
        return removed, pending

    def _remove_snapshot(self, target, name: str, expected: os.stat_result) -> int:
        staging_name = f".purge-{secrets.token_hex(16)}"
        staging_path = _at(target, staging_name)
        self._check_portable(target)
        os.mkdir(staging_path, 0o700, dir_fd=_fd(target))
        staging_fd = None
        try:
            staging = staging_path
            if isinstance(target, int):
                staging_fd = os.open(staging_path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW,
                                     dir_fd=target)
                staging = staging_fd
            source = _at(target, name)
            claimed = _at(staging, name)
            self._check_portable(target)
            os.rename(source, claimed, src_dir_fd=_fd(target), dst_dir_fd=_fd(staging))
            # O nome público pode ter mudado após o stat: só apague a versão selecionada.
            try:
                info = os.stat(claimed, dir_fd=_fd(staging), follow_symlinks=False)
                if stat.S_ISREG(info.st_mode) and _file_version(info) == _file_version(expected):
                    self._check_portable(target)
                    os.unlink(claimed, dir_fd=_fd(staging))
                    return 1
            except OSError:
                self._restore_snapshot(staging, target, name)
                raise
            self._restore_snapshot(staging, target, name)
            return 0
        finally:
            if staging_fd is not None:
                os.close(staging_fd)
            with suppress(OSError):
                self._check_portable(target)
                os.rmdir(staging_path, dir_fd=_fd(target))

    def _restore_snapshot(self, staging, target, name: str) -> None:
        # O hard link não sobrescreve um terceiro arquivo que já ocupou o nome.
        self._check_portable(target)
        os.link(_at(staging, name), _at(target, name), src_dir_fd=_fd(staging),
                dst_dir_fd=_fd(target), follow_symlinks=False)
        self._check_portable(target)
        os.unlink(_at(staging, name), dir_fd=_fd(staging))

    def _open_event_log(self, root, flags: int) -> int:
        self._check_portable(root)
        path = _at(root, _LOG_NAME)
        with suppress(FileNotFoundError):
            if not stat.S_ISREG(os.stat(path, dir_fd=_fd(root), follow_symlinks=False).st_mode):
                raise OSError(errno.ELOOP, "log de eventos inválido ou redirecionado")
        return os.open(path, flags | _LOG_NOFOLLOW | getattr(os, "O_BINARY", 0), 0o600,
                       dir_fd=_fd(root))

    def _purge_event_log(self, cutoff_ts: float) -> int:
        try:
            with self._log_lock, self._directories() as (root, _):
                return self._rewrite_event_log(root, cutoff_ts)
        except OSError as exc:
            log.warning("event_log_purge_failed", error=type(exc).__name__)
            return 0

    def _rewrite_event_log(self, root, cutoff_ts: float) -> int:
        removed = 0
        tmp = None
        try:
            try:
                source_fd = self._open_event_log(root, os.O_RDONLY)
            except FileNotFoundError:
                return 0
            with os.fdopen(source_fd, "rb") as source:
                original = os.fstat(source.fileno())
                name = _at(root, f".events.jsonl.{secrets.token_hex(16)}")
                self._check_portable(root)
                fd = os.open(name, _SNAPSHOT_WRITE_FLAGS, 0o600, dir_fd=_fd(root))
                tmp = name
                with os.fdopen(fd, "wb") as kept:
                    for line in source:
                        if _record_ts(line.decode("utf-8", errors="replace")) >= cutoff_ts:
                            kept.write(line)
                        else:
                            removed += 1
            if removed:
                self._check_portable(root)
                log_path = _at(root, _LOG_NAME)
                current = os.stat(log_path, dir_fd=_fd(root), follow_symlinks=False)
                if _file_version(current) != _file_version(original):
                    raise OSError(errno.EAGAIN, "log de eventos substituído")
                os.replace(tmp, log_path, src_dir_fd=_fd(root), dst_dir_fd=_fd(root))
                tmp = None
            return removed
        finally:
            if tmp is not None:
                with suppress(OSError):
                    self._check_portable(root)
                    os.unlink(tmp, dir_fd=_fd(root))

    def _init_sound(self) -> str:
        """Detecta o melhor backend de som disponível."""
        # Tenta pygame primeiro
        try:
            import pygame  # type: ignore[import-untyped]
            pygame.mixer.init()
            log.info("sound_backend", backend="pygame")
            return "pygame"
        except Exception:
            pass

        # Fallback: winsound (nativo no Windows, sem pip)
        try:
            import winsound  # type: ignore[import-untyped]  # noqa: F401
            log.info("sound_backend", backend="winsound")
            return "winsound"
        except ImportError:
            pass

        # Último recurso: beep de terminal
        log.warning("sound_backend", backend="terminal_beep",
                    hint="Instale pygame para alarme sonoro completo.")
        return "beep"


def prepare_evidence_dir(artifacts_dir: str) -> tuple[Path, Path]:
    """Valida e provisiona a pasta de evidências e snapshots/ antes de qualquer gravação.

    Devolve o caminho canônico: os pais seguem a resolução do sistema (inclusive `..`
    depois de um link) e só o último componente é checado como link.
    """
    path = Path(artifacts_dir).absolute()
    path = path.resolve() if path.name in ("", ".", "..") else path.parent.resolve() / path.name
    artifacts = _private_dir(path)
    return artifacts, _private_dir(artifacts / SNAPSHOT_DIRNAME)


def _is_redirected(path: Path) -> bool:
    """Link simbólico ou junção do Windows: a pasta resolve para outro lugar."""
    return path.is_symlink() or path.resolve() != path.parent.resolve() / path.name


def _private_dir(path: Path) -> Path:
    """Cria a pasta de evidências só para o dono (0700) e recusa link ou não-diretório."""
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    if _is_redirected(path) or not path.is_dir():
        raise RuntimeError(f"pasta de evidências redirecionada ou inválida: {path.name}")
    os.chmod(path, 0o700)
    return path


def _record_ts(line: str) -> float:
    """Timestamp de uma linha JSONL; linhas ilegíveis contam como expiradas."""
    try:
        return datetime.fromisoformat(json.loads(line)["ts"]).timestamp()
    except (ValueError, KeyError, TypeError, OverflowError, OSError):
        return float("-inf")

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
import tempfile
import threading
from contextlib import suppress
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
    and os.scandir in os.supports_fd
)
_SNAPSHOT_WRITE_FLAGS = (
    os.O_WRONLY | os.O_CREAT | os.O_EXCL
    | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0)
)
_LOG_NOFOLLOW = getattr(os, "O_NOFOLLOW", 0)


class AlarmManager:
    """Processa SafetyEvent e executa resposta (som + evidência)."""

    def __init__(self, cfg: AlarmConfig, store: EventStore | None = None) -> None:
        self._cfg = cfg
        self._store = store  # EventStore opcional (Fase 2)
        self._artifacts, self._snapshots = prepare_evidence_dir(cfg.artifacts_dir)
        self._adopt_legacy_snapshots()
        self._log_path = self._artifacts / "events.jsonl"
        self._log_lock = threading.Lock()
        self._sound_backend = self._init_sound()

    def _adopt_legacy_snapshots(self) -> None:
        """Move para snapshots/ os JPGs que versões anteriores gravavam na raiz."""
        try:
            with os.scandir(self._artifacts) as it:
                entries = [
                    e for e in it
                    if SNAPSHOT_NAME_RE.fullmatch(e.name) and e.is_file(follow_symlinks=False)
                ]
        except OSError as exc:
            log.warning("snapshot_migration_failed", error=type(exc).__name__)
            return
        for entry in entries:
            try:
                self._adopt_legacy_snapshot(entry)
            except OSError as exc:
                log.warning("snapshot_migration_failed", file=entry.name,
                            error=type(exc).__name__)

    def _adopt_legacy_snapshot(self, entry: os.DirEntry) -> None:
        # link + unlink nunca sobrescreve. Na colisão, o legado entra com outro nome:
        # sem evento associado, não é servido e segue a retenção por mtime como órfão.
        dest = entry.name
        for n in itertools.count(1):
            try:
                os.link(entry.path, self._snapshots / dest)
                break
            except FileExistsError:
                dest = f"snapshot_legacy{n}_{entry.name.removeprefix('snapshot_')}"
        os.unlink(entry.path)

    def _open_snapshots_dir(self) -> int:
        """Descritor da pasta snapshots/ real; falha com OSError se ela virou link."""
        return os.open(self._snapshots, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)

    def _write_snapshot(self, name: str, data: bytes) -> None:
        if _DIR_FD_OK:
            dir_fd = self._open_snapshots_dir()
            try:
                fd = os.open(name, _SNAPSHOT_WRITE_FLAGS, 0o600, dir_fd=dir_fd)
            finally:
                os.close(dir_fd)
        else:
            if _is_redirected(self._snapshots):
                raise OSError(errno.ELOOP, "snapshots/ redirecionada")
            fd = os.open(self._snapshots / name, _SNAPSHOT_WRITE_FLAGS, 0o600)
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
            with self._log_lock:
                if _is_redirected(self._artifacts) or (
                    not _LOG_NOFOLLOW and self._log_path.is_symlink()
                ):
                    raise OSError(errno.ELOOP, "log de eventos redirecionado")
                flags = os.O_WRONLY | os.O_CREAT | os.O_APPEND | _LOG_NOFOLLOW
                fd = os.open(self._log_path, flags, 0o600)
                with os.fdopen(fd, "a", encoding="utf-8") as f:
                    f.write(json.dumps(record, ensure_ascii=False) + "\n")
        except Exception as exc:
            log.warning("event_log_error", error=str(exc))

    def purge_older_than(self, cutoff_ts: float) -> None:
        """Descarta snapshots (inclusive órfãos) e linhas JSONL anteriores a cutoff_ts."""
        snapshots = self._purge_snapshots(cutoff_ts)
        records = self._purge_event_log(cutoff_ts)
        if snapshots or records:
            log.info("artifacts_purged", snapshots=snapshots, jsonl_records=records)

    def _purge_snapshots(self, cutoff_ts: float) -> int:
        if not _DIR_FD_OK:
            # Sem dir_fd (ex.: Windows): recusa a raiz redirecionada e remove por caminho.
            try:
                redirected = _is_redirected(self._snapshots)
            except OSError as exc:
                log.warning("snapshot_purge_failed", error=type(exc).__name__)
                return 0
            if redirected:
                log.warning("snapshot_purge_failed", error="RedirectedRoot")
                return 0
            return self._purge_snapshot_entries(
                self._snapshots, lambda n: os.unlink(self._snapshots / n), cutoff_ts)
        # O descritor com O_NOFOLLOW confina listagem e unlink à pasta real snapshots/.
        try:
            dir_fd = self._open_snapshots_dir()
        except OSError as exc:
            log.warning("snapshot_purge_failed", error=type(exc).__name__)
            return 0
        try:
            return self._purge_snapshot_entries(
                dir_fd, lambda n: os.unlink(n, dir_fd=dir_fd), cutoff_ts)
        finally:
            os.close(dir_fd)

    def _purge_snapshot_entries(self, target, unlink, cutoff_ts: float) -> int:
        removed = 0
        try:
            with os.scandir(target) as entries:
                for entry in entries:
                    if not (
                        SNAPSHOT_NAME_RE.fullmatch(entry.name)
                        and entry.is_file(follow_symlinks=False)
                    ):
                        continue
                    try:
                        if entry.stat(follow_symlinks=False).st_mtime < cutoff_ts:
                            unlink(entry.name)
                            removed += 1
                    except OSError as exc:
                        log.warning("snapshot_purge_failed", file=entry.name,
                                    error=type(exc).__name__)
        except OSError as exc:
            log.warning("snapshot_purge_failed", error=type(exc).__name__)
        return removed

    def _purge_event_log(self, cutoff_ts: float) -> int:
        with self._log_lock:
            tmp = None
            removed = 0
            try:
                if (
                    _is_redirected(self._artifacts)
                    or self._log_path.is_symlink()
                    or not self._log_path.is_file()
                ):
                    return 0
                fd, tmp = tempfile.mkstemp(dir=self._artifacts, prefix=".events.jsonl.")
                with os.fdopen(fd, "wb") as kept, self._log_path.open("rb") as source:
                    for line in source:
                        if _record_ts(line.decode("utf-8", errors="replace")) >= cutoff_ts:
                            kept.write(line)
                        else:
                            removed += 1
                if removed:
                    os.replace(tmp, self._log_path)
                    tmp = None
            except OSError as exc:
                log.warning("event_log_purge_failed", error=type(exc).__name__)
                return 0
            finally:
                if tmp is not None:
                    with suppress(OSError):
                        os.unlink(tmp)
            return removed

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

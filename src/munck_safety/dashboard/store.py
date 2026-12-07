"""
Persistência de eventos em SQLite para auditoria e dashboard.

Decisões:
  - SQLite: sem dependências de servidor, portátil no Jetson.
  - WAL mode: transações duráveis, com checkpoint explícito na retenção.
  - Retenção configurável: eventos antigos são removidos automaticamente.
  - Exportação CSV para integrações externas.
"""
from __future__ import annotations

import csv
import io
import os
import sqlite3
import stat
import threading
import time
from collections.abc import Collection, Generator
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path, PurePath
from typing import TypedDict

from munck_safety._evidence import prepare_private_directory, private_directory_stat
from munck_safety.logging_cfg import get_logger
from munck_safety.models import EventKind, SafetyEvent

log = get_logger(__name__)

_OPEN_LOCK = threading.Lock()

_SCHEMA = """
CREATE TABLE IF NOT EXISTS events (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    ts           REAL    NOT NULL,
    ts_iso       TEXT    NOT NULL,
    kind         TEXT    NOT NULL,
    severity     TEXT    NOT NULL,
    camera_id    TEXT,
    track_id     INTEGER,
    zone_id      TEXT,
    message      TEXT    NOT NULL,
    snapshot     TEXT                    -- caminho relativo do snapshot, se houver
);

CREATE INDEX IF NOT EXISTS idx_events_ts       ON events(ts DESC);
CREATE INDEX IF NOT EXISTS idx_events_kind     ON events(kind);
CREATE INDEX IF NOT EXISTS idx_events_severity ON events(severity);
CREATE INDEX IF NOT EXISTS idx_events_zone     ON events(zone_id);
"""


def _sqlite_uri(path: PurePath, mode: str) -> str:
    uri = path.as_uri()
    if uri.startswith("file://") and not uri.startswith("file:///"):
        # SQLite exige autoridade vazia para caminhos UNC.
        uri = uri.replace("file://", "file:////", 1)
    return f"{uri}?mode={mode}"


def _open_fd_identities() -> dict[int, tuple[int, int]] | None:
    for directory in ("/proc/self/fd", "/dev/fd"):
        try:
            names = os.listdir(directory)
        except OSError:
            continue
        identities = {}
        for name in names:
            if name.isdecimal():
                fd = int(name)
                try:
                    info = os.fstat(fd)
                except OSError:
                    continue
                identities[fd] = (info.st_dev, info.st_ino)
        return identities
    return None


def _check_db_file(info: os.stat_result) -> None:
    if not stat.S_ISREG(info.st_mode) or (
        os.name == "posix" and (
            info.st_uid != os.geteuid() or info.st_nlink != 1 or info.st_mode & 0o022
        )
    ):
        raise sqlite3.OperationalError("arquivo SQLite de evidências redirecionado ou inseguro")


class _StoredEvent(TypedDict):
    id: int
    ts: str
    kind: str
    severity: str
    camera_id: str | None
    track_id: int | None
    zone_id: str | None
    message: str
    snapshot: str | None


class EventPage(TypedDict):
    items: list[_StoredEvent]
    total: int
    page: int
    page_size: int
    pages: int


class EventStore:
    """
    Store thread-safe de eventos em SQLite.

    Uso:
        store = EventStore("artifacts/events.db")
        store.save(event)
        page = store.query(kind="INTRUSION_START", page=1)
    """

    def __init__(self, db_path: str, retention_days: int = 30) -> None:
        path = Path(db_path)
        try:
            parent = prepare_private_directory(path.parent)
            self._parent_stat = private_directory_stat(parent)
        except (OSError, RuntimeError) as exc:
            raise sqlite3.OperationalError(str(exc)) from exc
        self._path = parent / path.name
        self._retention_days = retention_days
        self._lock = threading.Lock()
        # Cria o banco já privado (0600) antes de o SQLite abri-lo.
        self._check_existing_files()
        flags = (
            os.O_WRONLY | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0)
            | getattr(os, "O_NONBLOCK", 0)
        )
        fd = os.open(self._path, flags, 0o600)
        try:
            self._db_stat = os.fstat(fd)
            _check_db_file(self._db_stat)
            if os.name == "posix":
                os.fchmod(fd, 0o600)
            else:
                os.chmod(self._path, 0o600)
        finally:
            os.close(fd)
        self._connection: sqlite3.Connection | None = self._open_db()

    def _check_existing_files(self) -> None:
        for suffix in ("", "-wal", "-shm", "-journal"):
            path = self._path.with_name(self._path.name + suffix)
            try:
                info = path.stat(follow_symlinks=False)
            except FileNotFoundError:
                continue
            _check_db_file(info)

    # ------------------------------------------------------------------
    # Escrita
    # ------------------------------------------------------------------

    def save(self, event: SafetyEvent, snapshot_path: str | None = None) -> int:
        """Persiste um SafetyEvent. Retorna o id gerado."""
        ts_iso = datetime.fromtimestamp(event.timestamp, tz=timezone.utc).isoformat()
        with self._conn() as conn:
            cur = conn.execute(
                """INSERT INTO events
                   (ts, ts_iso, kind, severity, camera_id, track_id, zone_id, message, snapshot)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    event.timestamp,
                    ts_iso,
                    event.kind.value,
                    event.severity.value,
                    event.camera_id,
                    event.track_id,
                    event.zone_id,
                    event.message,
                    snapshot_path,
                ),
            )
            return cur.lastrowid or 0

    def update_calibration_message(self, event_id: int, message: str) -> None:
        with self._conn() as conn:
            cursor = conn.execute(
                "UPDATE events SET message = ? WHERE id = ? AND kind = ?",
                (message, event_id, EventKind.ZONE_CALIBRATION.value),
            )
            if cursor.rowcount != 1:
                raise ValueError("Evento de calibração não encontrado.")

    def purge_old(
        self, cutoff_ts: float | None = None, *,
        pending_snapshots: Collection[str] | None = (),
    ) -> int:
        """Remove eventos vencidos, preservando referências ainda pendentes de purga."""
        if cutoff_ts is None:
            cutoff_ts = self._cutoff()
        with self._conn() as conn:
            conn.execute("PRAGMA secure_delete=ON")
            if pending_snapshots:
                conn.execute("DROP TABLE IF EXISTS temp.pending_snapshots")
                conn.execute("BEGIN")
            try:
                where = "ts < ?"
                if pending_snapshots is None:
                    where += " AND snapshot IS NULL"
                elif pending_snapshots:
                    conn.execute("CREATE TEMP TABLE pending_snapshots (name PRIMARY KEY)")
                    conn.executemany(
                        "INSERT OR IGNORE INTO pending_snapshots VALUES (?)",
                        ((name,) for name in pending_snapshots),
                    )
                    where += (
                        " AND (snapshot IS NULL OR snapshot NOT IN"
                        " (SELECT name FROM temp.pending_snapshots))"
                    )
                cur = conn.execute(f"DELETE FROM events WHERE {where}", (cutoff_ts,))
                removed = cur.rowcount
            finally:
                if pending_snapshots:
                    conn.execute("DROP TABLE IF EXISTS temp.pending_snapshots")
        # Sempre: um checkpoint que um leitor bloqueou fica para o ciclo seguinte.
        self._checkpoint_wal()
        if removed:
            log.info("events_purged", count=removed, retention_days=self._retention_days)
        return removed

    def snapshot_retention(self, cutoff_ts: float) -> dict[str, bool]:
        """Mapeia cada JPG vinculado à existência de uma referência vigente."""
        with self._ro_conn() as conn:
            return {
                name: bool(current)
                for name, current in conn.execute(
                    "SELECT snapshot, MAX(ts) >= ? FROM events "
                    "WHERE snapshot IS NOT NULL GROUP BY snapshot", (cutoff_ts,),
                )
            }

    def close(self) -> None:
        """Aplica e trunca o WAL antes de fechar a conexão."""
        with self._lock:
            conn = self._connection
            if conn is None:
                return
            try:
                self._check_db_location()
                self._truncate_wal(conn)
                self._check_db_location()
                conn.setconfig(sqlite3.SQLITE_DBCONFIG_NO_CKPT_ON_CLOSE, False)
            except sqlite3.Error as exc:
                log.warning("wal_checkpoint_failed", error=type(exc).__name__)
            finally:
                self._connection = None
                conn.close()

    def _checkpoint_wal(self) -> None:
        """Aplica o WAL ao banco e o trunca: linhas apagadas não ficam no events.db-wal."""
        with self._conn() as conn:
            self._truncate_wal(conn)

    @staticmethod
    def _truncate_wal(conn: sqlite3.Connection) -> None:
        busy, _, _ = conn.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()
        if busy:
            log.warning("wal_checkpoint_incomplete")

    # ------------------------------------------------------------------
    # Leitura / filtros
    # ------------------------------------------------------------------

    def query(
        self,
        kind: str | None = None,
        severity: str | None = None,
        camera_id: str | None = None,
        zone_id: str | None = None,
        since_ts: float | None = None,
        until_ts: float | None = None,
        page: int = 1,
        page_size: int = 50,
    ) -> EventPage:
        """
        Retorna página de eventos com filtros opcionais.

        Retorno: {"items": [...], "total": int, "page": int,
                  "page_size": int, "pages": int}
        """
        where, params = self._build_where(
            kind, severity, camera_id, zone_id, since_ts, until_ts
        )
        with self._ro_conn() as conn:
            total = conn.execute(
                f"SELECT COUNT(*) FROM events{where}", params
            ).fetchone()[0]
            offset = (page - 1) * page_size
            rows = conn.execute(
                f"""SELECT id, ts_iso, kind, severity, camera_id,
                           track_id, zone_id, message, snapshot
                    FROM events{where}
                    ORDER BY ts DESC
                    LIMIT ? OFFSET ?""",
                (*params, page_size, offset),
            ).fetchall()

        items: list[_StoredEvent] = [
            {
                "id": r[0], "ts": r[1], "kind": r[2], "severity": r[3],
                "camera_id": r[4], "track_id": r[5], "zone_id": r[6],
                "message": r[7], "snapshot": r[8],
            }
            for r in rows
        ]
        pages = max(1, (total + page_size - 1) // page_size)
        return {
            "items": items, "total": total, "page": page,
            "page_size": page_size, "pages": pages,
        }

    def has_snapshot(self, name: str) -> bool:
        """True se algum evento registrado referencia este snapshot."""
        with self._ro_conn() as conn:
            row = conn.execute(
                "SELECT 1 FROM events WHERE snapshot = ? AND ts >= ? LIMIT 1",
                (name, self._cutoff()),
            ).fetchone()
        return row is not None

    def summary(self) -> dict:
        """Contagens agrupadas por kind e severity para o dashboard."""
        cutoff = (self._cutoff(),)
        with self._ro_conn() as conn:
            by_kind = conn.execute(
                "SELECT kind, COUNT(*) FROM events WHERE ts >= ? GROUP BY kind", cutoff
            ).fetchall()
            by_severity = conn.execute(
                "SELECT severity, COUNT(*) FROM events WHERE ts >= ? GROUP BY severity",
                cutoff,
            ).fetchall()
            recent = conn.execute(
                """SELECT id, ts_iso, kind, severity, camera_id, zone_id, message
                   FROM events WHERE ts >= ? ORDER BY ts DESC LIMIT 10""",
                cutoff,
            ).fetchall()
        return {
            "by_kind": dict(by_kind),
            "by_severity": dict(by_severity),
            "recent": [
                {"id": r[0], "ts": r[1], "kind": r[2], "severity": r[3],
                 "camera_id": r[4], "zone_id": r[5], "message": r[6]}
                for r in recent
            ],
        }

    def export_csv(
        self,
        kind: str | None = None,
        since_ts: float | None = None,
        until_ts: float | None = None,
    ) -> str:
        """Exporta eventos filtrados como string CSV."""
        where, params = self._build_where(kind, None, None, None, since_ts, until_ts)
        with self._ro_conn() as conn:
            rows = conn.execute(
                f"""SELECT id, ts_iso, kind, severity, camera_id,
                           track_id, zone_id, message, snapshot
                    FROM events{where} ORDER BY ts DESC""",
                params,
            ).fetchall()
        buf = io.StringIO()
        writer = csv.writer(buf)
        writer.writerow(["id", "ts", "kind", "severity", "camera_id",
                         "track_id", "zone_id", "message", "snapshot"])
        writer.writerows(rows)
        return buf.getvalue()

    # ------------------------------------------------------------------
    # Helpers
    # ------------------------------------------------------------------

    def _cutoff(self) -> float:
        return time.time() - self._retention_days * 86400

    def _build_where(
        self,
        kind: str | None,
        severity: str | None,
        camera_id: str | None,
        zone_id: str | None,
        since_ts: float | None,
        until_ts: float | None,
    ) -> tuple[str, list[str | float]]:
        # Leituras nunca expõem eventos vencidos, mesmo antes de o purge rodar.
        clauses = ["ts >= ?"]
        params: list[str | float] = [self._cutoff()]
        if kind:
            clauses.append("kind = ?")
            params.append(kind)
        if severity:
            clauses.append("severity = ?")
            params.append(severity)
        if camera_id:
            clauses.append("camera_id = ?")
            params.append(camera_id)
        if zone_id:
            clauses.append("zone_id = ?")
            params.append(zone_id)
        if since_ts is not None:
            clauses.append("ts >= ?")
            params.append(since_ts)
        if until_ts is not None:
            clauses.append("ts <= ?")
            params.append(until_ts)
        return " WHERE " + " AND ".join(clauses), params

    def _open_db(self) -> sqlite3.Connection:
        conn = None
        try:
            with _OPEN_LOCK:
                self._check_db_location()
                before = _open_fd_identities()
                conn = sqlite3.connect(
                    _sqlite_uri(self._path, "rw"), uri=True, timeout=10, check_same_thread=False,
                )
                # Não deixe o fechamento remover sidecars por um caminho que pode ter mudado.
                conn.setconfig(sqlite3.SQLITE_DBCONFIG_NO_CKPT_ON_CLOSE, True)
                after = _open_fd_identities()
            expected = (self._db_stat.st_dev, self._db_stat.st_ino)
            if before is not None and after is not None and not any(
                identity == expected and before.get(fd) != identity
                for fd, identity in after.items()
            ):
                raise sqlite3.OperationalError("banco de evidências redirecionado ou substituído")
            self._check_db_location()
            conn.execute("PRAGMA journal_mode=WAL")
            conn.execute("PRAGMA foreign_keys=ON")
            conn.executescript(_SCHEMA)
            self._check_db_location()
        except BaseException:
            if conn is not None:
                conn.close()
            raise
        log.info("event_store_ready", path=str(self._path))
        return conn

    def _check_db_location(self) -> None:
        try:
            parent = self._path.parent
            if not os.path.samestat(private_directory_stat(parent), self._parent_stat):
                raise sqlite3.OperationalError("pasta do banco de evidências substituída")
            db_stat = self._path.stat(follow_symlinks=False)
            _check_db_file(db_stat)
            if not os.path.samestat(db_stat, self._db_stat):
                raise sqlite3.OperationalError("banco de evidências redirecionado ou substituído")
            self._check_existing_files()
        except (OSError, RuntimeError) as exc:
            raise sqlite3.OperationalError("caminho do banco de evidências inválido") from exc

    @contextmanager
    def _conn(self) -> Generator[sqlite3.Connection, None, None]:
        with self._lock:
            self._check_db_location()
            conn = self._connection
            if conn is None:
                raise sqlite3.ProgrammingError("banco de evidências fechado")
            try:
                yield conn
                conn.commit()
            except BaseException:
                conn.rollback()
                raise

    @contextmanager
    def _ro_conn(self) -> Generator[sqlite3.Connection, None, None]:
        with self._conn() as conn:
            conn.execute("PRAGMA query_only=ON")
            try:
                yield conn
            finally:
                conn.execute("PRAGMA query_only=OFF")

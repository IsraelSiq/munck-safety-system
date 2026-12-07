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

from munck_safety.dashboard._db_rpc import VFSUnavailable, WorkerConnection, worker_available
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
        self._path = Path(db_path)
        self._path.parent.mkdir(parents=True, exist_ok=True)
        self._path = self._path.parent.resolve() / self._path.name
        self._parent_stat = self._path.parent.stat(follow_symlinks=False)
        self._retention_days = retention_days
        self._lock = threading.Lock()
        self._connection: sqlite3.Connection | WorkerConnection | None = None
        if worker_available():
            try:
                self._connection = self._start_worker()
            except VFSUnavailable:
                self._check_db_location()
            else:
                return
        # Cria o banco já privado (0600) antes de o SQLite abri-lo.
        if self._path.is_symlink():
            raise sqlite3.OperationalError("banco de evidências redirecionado")
        fd = os.open(self._path, os.O_WRONLY | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0), 0o600)
        try:
            self._db_stat = os.fstat(fd)
        finally:
            os.close(fd)
        os.chmod(self._path, 0o600)
        self._connection = self._open_db()

    def _start_worker(self) -> WorkerConnection:
        parent = os.open(self._path.parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            if not os.path.samestat(os.fstat(parent), self._parent_stat):
                raise sqlite3.OperationalError("pasta do banco de evidências substituída")
            fd = os.open(
                self._path.name, os.O_WRONLY | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK,
                0o600, dir_fd=parent,
            )
            try:
                self._db_stat = os.fstat(fd)
                if not stat.S_ISREG(self._db_stat.st_mode):
                    raise sqlite3.OperationalError("banco de evidências não é arquivo regular")
                os.fchmod(fd, 0o600)
            finally:
                os.close(fd)
            conn = WorkerConnection(parent, self._path.name, self._db_stat)
        finally:
            os.close(parent)
        try:
            conn.ready()
            self._check_db_location()
        except BaseException:
            conn.close()
            raise
        log.info("event_store_ready", path=str(self._path))
        return conn

    # ------------------------------------------------------------------
    # Escrita
    # ------------------------------------------------------------------

    def save(self, event: SafetyEvent, snapshot_path: str | None = None) -> int:
        """Persiste um SafetyEvent. Retorna o id gerado."""
        if isinstance(self._connection, WorkerConnection):
            return self._request(
                "save", [event.kind.value, event.severity.value, event.camera_id,
                         event.track_id, event.zone_id, event.message, event.timestamp],
                snapshot_path,
            )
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
        if isinstance(self._connection, WorkerConnection):
            self._request("record_zone_calibration", event_id, message)
            return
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
        if isinstance(self._connection, WorkerConnection):
            pending = None if pending_snapshots is None else list(pending_snapshots)
            removed = self._request("purge_old", cutoff_ts, pending)
        else:
            removed = self._purge_rows(cutoff_ts, pending_snapshots)
        # Sempre: um checkpoint que um leitor bloqueou fica para o ciclo seguinte.
        self._checkpoint_wal()
        if removed:
            log.info("events_purged", count=removed, retention_days=self._retention_days)
        return removed

    def _purge_rows(self, cutoff_ts: float, pending_snapshots: Collection[str] | None) -> int:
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
        return removed

    def snapshot_retention(self, cutoff_ts: float) -> dict[str, bool]:
        """Mapeia cada JPG vinculado à existência de uma referência vigente."""
        if isinstance(self._connection, WorkerConnection):
            return self._request("snapshot_retention", cutoff_ts)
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
            self._connection = None
            if isinstance(conn, WorkerConnection):
                conn.close()
                return
            try:
                self._check_db_location()
                self._truncate_wal(conn)
                conn.setconfig(sqlite3.SQLITE_DBCONFIG_NO_CKPT_ON_CLOSE, False)
            except sqlite3.Error as exc:
                log.warning("wal_checkpoint_failed", error=type(exc).__name__)
            finally:
                conn.close()

    def _checkpoint_wal(self) -> None:
        """Aplica o WAL ao banco e o trunca: linhas apagadas não ficam no events.db-wal."""
        if isinstance(self._connection, WorkerConnection):
            if self._request("checkpoint_wal"):
                log.warning("wal_checkpoint_incomplete")
            return
        with self._conn() as conn:
            self._truncate_wal(conn)

    @staticmethod
    def _truncate_wal(conn: sqlite3.Connection | WorkerConnection) -> None:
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
        if isinstance(self._connection, WorkerConnection):
            return self._request(
                "query", self._cutoff(), kind, severity, camera_id, zone_id, since_ts,
                until_ts, page, page_size,
            )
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
        if isinstance(self._connection, WorkerConnection):
            return self._request("is_snapshot_authorized", self._cutoff(), name)
        with self._ro_conn() as conn:
            row = conn.execute(
                "SELECT 1 FROM events WHERE snapshot = ? AND ts >= ? LIMIT 1",
                (name, self._cutoff()),
            ).fetchone()
        return row is not None

    def summary(self) -> dict:
        """Contagens agrupadas por kind e severity para o dashboard."""
        if isinstance(self._connection, WorkerConnection):
            return self._request("summary", self._cutoff())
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
        if isinstance(self._connection, WorkerConnection):
            return self._request("export_csv", self._cutoff(), kind, since_ts, until_ts)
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
            if parent.resolve() != parent or not os.path.samestat(
                parent.stat(follow_symlinks=False), self._parent_stat,
            ):
                raise sqlite3.OperationalError("pasta do banco de evidências substituída")
            db_stat = self._path.stat(follow_symlinks=False)
            if not stat.S_ISREG(db_stat.st_mode) or not os.path.samestat(db_stat, self._db_stat):
                raise sqlite3.OperationalError("banco de evidências redirecionado ou substituído")
        except (OSError, RuntimeError) as exc:
            raise sqlite3.OperationalError("caminho do banco de evidências inválido") from exc

    @contextmanager
    def _conn(self) -> Generator[sqlite3.Connection | WorkerConnection, None, None]:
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

    def _request(self, operation: str, *args):
        with self._lock:
            self._check_db_location()
            conn = self._connection
            if not isinstance(conn, WorkerConnection):
                raise sqlite3.ProgrammingError("banco de evidências fechado")
            return conn.request(operation, *args)

    @contextmanager
    def _ro_conn(self) -> Generator[sqlite3.Connection | WorkerConnection, None, None]:
        with self._conn() as conn:
            conn.execute("PRAGMA query_only=ON")
            try:
                yield conn
            finally:
                conn.execute("PRAGMA query_only=OFF")

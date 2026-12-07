"""Linux SQLite worker with a directory-descriptor-backed Unix VFS."""
from __future__ import annotations

import _sqlite3
import ctypes as c
import json
import os
import sqlite3
import sys
from collections.abc import Generator
from contextlib import contextmanager
from pathlib import Path

from munck_safety.dashboard._db_rpc import VFSUnavailable
from munck_safety.dashboard.store import _SCHEMA, EventStore, _open_fd_identities, _sqlite_uri
from munck_safety.models import EventKind, SafetyEvent, Severity


class _VFS(c.Structure):
    _fields_ = [
        ("iVersion", c.c_int), ("szOsFile", c.c_int), ("mxPathname", c.c_int),
        ("pNext", c.c_void_p), ("zName", c.c_char_p), ("pAppData", c.c_void_p),
        ("xOpen", c.c_void_p), ("xDelete", c.c_void_p), ("xAccess", c.c_void_p),
        ("xFullPathname", c.c_void_p), ("xDlOpen", c.c_void_p), ("xDlError", c.c_void_p),
        ("xDlSym", c.c_void_p), ("xDlClose", c.c_void_p), ("xRandomness", c.c_void_p),
        ("xSleep", c.c_void_p), ("xCurrentTime", c.c_void_p), ("xGetLastError", c.c_void_p),
        ("xCurrentTimeInt64", c.c_void_p), ("xSetSystemCall", c.c_void_p),
        ("xGetSystemCall", c.c_void_p), ("xNextSystemCall", c.c_void_p),
    ]


_FullPathname = c.CFUNCTYPE(c.c_int, c.c_void_p, c.c_char_p, c.c_int, c.c_void_p)
_VFS_NAME = b"munck-pinned-unix"


def _register_vfs(path: Path):
    try:
        lib = c.CDLL(_sqlite3.__file__)
        lib.sqlite3_vfs_find.argtypes = (c.c_char_p,)
        lib.sqlite3_vfs_find.restype = c.POINTER(_VFS)
        lib.sqlite3_vfs_register.argtypes = (c.POINTER(_VFS), c.c_int)
    except (OSError, AttributeError) as exc:
        raise VFSUnavailable("API VFS SQLite indisponível") from exc
    lib.sqlite3_vfs_register.restype = c.c_int
    base = lib.sqlite3_vfs_find(b"unix")
    if not base or base.contents.iVersion != 3:
        raise VFSUnavailable("VFS unix v3 indisponível")
    vfs = _VFS.from_buffer_copy(base.contents)
    vfs.pNext = None
    vfs.zName = _VFS_NAME
    expected = os.fsencode(path)

    @_FullPathname
    def full_path(_vfs, name, size, output):
        if name != expected or len(expected) >= size:
            return sqlite3.SQLITE_CANTOPEN
        c.memmove(output, expected + b"\0", len(expected) + 1)
        return sqlite3.SQLITE_OK

    vfs.xFullPathname = c.cast(full_path, c.c_void_p)
    if lib.sqlite3_vfs_register(c.byref(vfs), 0) != sqlite3.SQLITE_OK:
        raise sqlite3.OperationalError("não foi possível registrar o VFS de evidências")
    return lib, vfs, full_path


def _reply(result=None, error: Exception | None = None) -> None:
    if error is None:
        print(json.dumps({"result": result}), flush=True)
    else:
        print(json.dumps({"error": type(error).__name__, "message": str(error)}), flush=True)


class _WorkerStore(EventStore):
    def __init__(self, conn: sqlite3.Connection) -> None:
        self._connection = conn
        self._read_cutoff = 0.0

    def _cutoff(self) -> float:
        return self._read_cutoff

    @contextmanager
    def _conn(self) -> Generator[sqlite3.Connection, None, None]:
        with self._connection as conn:
            yield conn

    def dispatch(self, operation: str, args: list):
        conn = self._connection
        if operation == "save":
            (kind, severity, *event), snapshot = args
            return self.save(SafetyEvent(EventKind(kind), Severity(severity), *event), snapshot)
        if operation == "record_zone_calibration":
            return self.update_calibration_message(*args)
        if operation == "purge_old":
            return self._purge_rows(*args)
        if operation == "snapshot_retention":
            return self.snapshot_retention(*args)
        if operation == "checkpoint_wal":
            return conn.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()[0]
        if operation in ("query", "summary", "export_csv", "is_snapshot_authorized"):
            self._read_cutoff, *args = args
            if operation == "is_snapshot_authorized":
                return self.has_snapshot(*args)
            return getattr(self, operation)(*args)
        if operation in ("execute", "executemany"):
            cursor = conn.execute(*args) if operation == "execute" else conn.executemany(*args)
            return cursor.fetchall(), cursor.rowcount, cursor.lastrowid
        if operation == "commit":
            return conn.commit()
        if operation == "rollback":
            return conn.rollback()
        raise ValueError("operação SQLite inválida")


def _authorize(action, _arg1, _arg2, _database, _trigger):
    return sqlite3.SQLITE_DENY if action == sqlite3.SQLITE_ATTACH else sqlite3.SQLITE_OK


def main() -> None:
    dir_fd, name, device, inode = sys.argv[1:]
    path = Path("/proc/self/fd") / dir_fd / name
    expected = (int(device), int(inode))
    conn = None
    initialized = False
    try:
        # SQLite's registered C pointers and the inherited directory FD live until exit.
        _vfs_owner = _register_vfs(path)
        before = _open_fd_identities()
        conn = sqlite3.connect(
            f"{_sqlite_uri(path, 'rw')}&vfs={_VFS_NAME.decode()}", uri=True, timeout=10,
        )
        conn.setconfig(sqlite3.SQLITE_DBCONFIG_NO_CKPT_ON_CLOSE, True)
        after = _open_fd_identities()
        if before is None or after is None or not any(
            identity == expected and before.get(fd) != identity
            for fd, identity in after.items()
        ):
            raise sqlite3.OperationalError("banco de evidências redirecionado ou substituído")
        conn.setconfig(sqlite3.SQLITE_DBCONFIG_NO_CKPT_ON_CLOSE, False)
        if conn.execute("PRAGMA journal_mode=WAL").fetchone() != ("wal",):
            raise sqlite3.OperationalError("modo WAL indisponível")
        conn.execute("PRAGMA foreign_keys=ON")
        conn.execute("PRAGMA temp_store=MEMORY")
        conn.executescript(_SCHEMA)
        conn.set_authorizer(_authorize)
        initialized = True
        store = _WorkerStore(conn)
        _reply()
        for line in sys.stdin:
            operation, args = json.loads(line)
            if operation == "close":
                break
            try:
                _reply(store.dispatch(operation, args))
            except Exception as exc:
                if conn.in_transaction:
                    conn.rollback()
                _reply(error=exc)
    except (OSError, sqlite3.Error) as exc:
        _reply(error=exc)
    finally:
        if conn is not None:
            try:
                if initialized:
                    conn.rollback()
                    conn.execute("PRAGMA busy_timeout=0")
                    conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
            finally:
                conn.close()


if __name__ == "__main__":
    main()

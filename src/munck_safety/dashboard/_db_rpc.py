"""Private connection protocol for the pinned SQLite worker."""
from __future__ import annotations

import json
import os
import sqlite3
import subprocess
import sys
import weakref
from contextlib import suppress


class VFSUnavailable(sqlite3.OperationalError):
    pass


def worker_available() -> bool:
    return (
        sys.platform == "linux" and hasattr(os, "O_DIRECTORY")
        and hasattr(os, "O_NOFOLLOW") and os.path.isdir("/proc/self/fd")
    )


def _finish(process: subprocess.Popen) -> None:
    with suppress(OSError):
        process.stdin.close()
    try:
        process.wait(timeout=12)
    except subprocess.TimeoutExpired:
        process.kill()
        process.wait()
    finally:
        process.stdout.close()


_ERRORS = {
    cls.__name__: cls for cls in (
        sqlite3.OperationalError, sqlite3.IntegrityError, sqlite3.ProgrammingError,
        sqlite3.DatabaseError, sqlite3.DataError, sqlite3.InterfaceError, ValueError,
        OverflowError, TypeError, VFSUnavailable,
    )
}


class _Cursor:
    def __init__(self, result: list) -> None:
        rows, self.rowcount, self.lastrowid = result
        self._rows = iter(map(tuple, rows))

    def fetchone(self) -> tuple | None:
        return next(self._rows, None)

    def fetchall(self) -> list[tuple]:
        return list(self._rows)

    def __iter__(self):
        return self._rows


class WorkerConnection:
    def __init__(self, dir_fd: int, name: str, info: os.stat_result) -> None:
        self._process = subprocess.Popen(
            [
                sys.executable, "-m", "munck_safety.dashboard._db_worker",
                str(dir_fd), name, str(info.st_dev), str(info.st_ino),
            ],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, encoding="utf-8",
            pass_fds=(dir_fd,), close_fds=True, start_new_session=True,
            env={**os.environ, "OPENBLAS_NUM_THREADS": "1"},
        )
        self._finish = weakref.finalize(self, _finish, self._process)

    def ready(self) -> None:
        self._read()

    def _read(self):
        line = self._process.stdout.readline()
        if not line:
            raise sqlite3.OperationalError("processo SQLite encerrou sem resposta")
        response = json.loads(line)
        if "error" in response:
            raise _ERRORS.get(response["error"], sqlite3.OperationalError)(response["message"])
        return response["result"]

    def request(self, operation: str, *args):
        try:
            self._process.stdin.write(json.dumps([operation, args]) + "\n")
            self._process.stdin.flush()
        except (BrokenPipeError, ValueError) as exc:
            raise sqlite3.OperationalError("processo SQLite indisponível") from exc
        return self._read()

    def execute(self, statement: str, params=()) -> _Cursor:
        return _Cursor(self.request("execute", statement, params))

    def executemany(self, statement: str, params) -> _Cursor:
        return _Cursor(self.request("executemany", statement, list(params)))

    def commit(self) -> None:
        self.request("commit")

    def rollback(self) -> None:
        self.request("rollback")

    def close(self) -> None:
        try:
            with suppress(OSError, ValueError):
                self._process.stdin.write('["close", []]\n')
                self._process.stdin.flush()
        finally:
            self._finish()

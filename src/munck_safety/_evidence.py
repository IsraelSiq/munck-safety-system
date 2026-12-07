"""Private storage directories for the local evidence backends."""
from __future__ import annotations

import os
import stat
from pathlib import Path


def _directory_stat(path: Path, *, private: bool) -> os.stat_result:
    info = path.stat(follow_symlinks=False)
    if not stat.S_ISDIR(info.st_mode):
        raise RuntimeError(f"pasta de evidências redirecionada ou inválida: {path}")
    uid = os.geteuid()
    mode = stat.S_IMODE(info.st_mode)
    if private:
        if info.st_uid != uid or mode != 0o700:
            raise RuntimeError(f"pasta de evidências deve pertencer ao usuário e usar 0700: {path}")
    elif info.st_uid not in (0, uid) or (mode & 0o022 and not mode & stat.S_ISVTX):
        raise RuntimeError(f"pasta ancestral de evidências não confiável: {path}")
    return info


def _prepare_parent(path: Path, links: int = 40) -> Path:
    if path == path.parent:
        _directory_stat(path, private=False)
        return path
    parent = _prepare_parent(path.parent, links)
    if path.name == "..":
        return parent.parent
    candidate = parent / path.name
    if candidate.is_symlink():
        if not links or candidate.lstat().st_uid not in (0, os.geteuid()):
            raise RuntimeError(f"link ancestral de evidências não confiável: {candidate}")
        return _prepare_parent(parent / candidate.readlink(), links - 1)
    candidate.mkdir(mode=0o700, exist_ok=True)
    _directory_stat(candidate, private=False)
    return candidate


def prepare_private_directory(path: Path) -> Path:
    path = path.absolute()
    if os.name == "posix":
        if path.name in ("", ".."):
            path = _prepare_parent(path)
        else:
            path = _prepare_parent(path.parent) / path.name
            try:
                path.mkdir(mode=0o700, exist_ok=True)
            except FileExistsError as exc:
                raise RuntimeError(
                    f"pasta de evidências redirecionada ou inválida: {path}"
                ) from exc
        _directory_stat(path, private=True)
    else:
        path = path.resolve() if path.name in ("", "..") else path.parent.resolve() / path.name
        path.mkdir(mode=0o700, parents=True, exist_ok=True)
        private_directory_stat(path)
        os.chmod(path, 0o700)
    return path


def private_directory_stat(path: Path) -> os.stat_result:
    if os.name == "posix":
        for parent in reversed(path.parents):
            _directory_stat(parent, private=False)
        return _directory_stat(path, private=True)
    if path.resolve() != path or not path.is_dir():
        raise RuntimeError(f"pasta de evidências redirecionada ou inválida: {path}")
    return path.stat(follow_symlinks=False)

"""Private filesystem and advisory lock operations used by local ChemRefine stores."""

from __future__ import annotations

import errno
import os
import stat
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

from chemrefine import _windows_files

WINDOWS = os.name == "nt"
DIRECTORY_LOCK_NAME = ".chemrefine.lock"


def lock(fd: int, *, exclusive: bool = True, blocking: bool = True) -> None:
    """Hold the dedicated lock descriptor until unlock or close, across processes."""
    if WINDOWS:
        _windows_files.lock(fd, exclusive=exclusive, blocking=blocking)
    else:
        import fcntl

        flags = fcntl.LOCK_EX if exclusive else fcntl.LOCK_SH
        fcntl.flock(fd, flags if blocking else flags | fcntl.LOCK_NB)


def unlock(fd: int) -> None:
    """Release one held lock without closing the caller's descriptor."""
    if WINDOWS:
        _windows_files.unlock(fd)
    else:
        import fcntl

        fcntl.flock(fd, fcntl.LOCK_UN)


def is_private(path: Path | int, *, directory: bool = False, relaxed: bool = False) -> bool:
    """Check the actual owner, kind and access policy. POSIX relaxed mode permits readers."""
    if WINDOWS:
        return _windows_files.is_private(path, directory=directory)
    info = os.fstat(path) if isinstance(path, int) else path.lstat()
    valid = (
        stat.S_ISDIR(info.st_mode)
        if directory
        else stat.S_ISREG(info.st_mode) and info.st_nlink == 1
    )
    return (
        valid and info.st_uid == os.geteuid() and not info.st_mode & (0o022 if relaxed else 0o077)
    )


def open_private(path: Path, *, exclusive: bool = False) -> int:
    """Create or open without truncation. Never adopt an untrusted lock or credentials file."""
    from chemrefine import io

    if WINDOWS:
        return _windows_files.open_file(path, write=True, exclusive=exclusive)
    fd = io.open_owner_file(path, exclusive=exclusive)
    try:
        if not is_private(fd):
            raise PermissionError(errno.EACCES, "Expected a private regular file", str(path))
        return fd
    except BaseException:
        os.close(fd)
        raise


def set_private(fd: int) -> None:
    """Restrict an open file before writing any data into it."""
    if WINDOWS:
        _windows_files.set_private(fd)
    else:
        os.fchmod(fd, 0o600)


def mkdir_private(path: Path, *, parents: bool = False, exist_ok: bool = False) -> None:
    """Create a private directory. Never repair or adopt an insecure existing directory."""
    from chemrefine import io

    if parents and not io.dir_there(path.parent):
        mkdir_private(path.parent, parents=True, exist_ok=True)
    try:
        if WINDOWS:
            _windows_files.create_directory(path)
        else:
            io.create_owner_directory(path)
    except FileExistsError:
        if not exist_ok:
            raise
    if not is_private(path, directory=True):
        raise PermissionError(errno.EACCES, "Expected a private directory", str(path))


@contextmanager
def directory_lock(path: Path, *, exclusive: bool) -> Iterator[None]:
    """Use the directory inode on POSIX and a stable private sidecar on Windows."""
    from chemrefine import io

    if WINDOWS:
        if not is_private(path, directory=True):
            raise PermissionError(errno.EACCES, "Expected a private directory", str(path))
        with pinned_directory(path):
            fd = open_private(path / DIRECTORY_LOCK_NAME)
            try:
                lock(fd, exclusive=exclusive)
                try:
                    yield
                finally:
                    unlock(fd)
            finally:
                os.close(fd)
    else:
        with io.readonly_fd(path, directory=True) as fd:
            lock(fd, exclusive=exclusive)
            yield


def sync_directory(path: Path) -> None:
    """Sync POSIX directory metadata. Windows publication uses write-through moves instead."""
    from chemrefine import io

    if not WINDOWS:
        with io.readonly_fd(path, directory=True) as fd:
            os.fsync(fd)


@contextmanager
def pinned_directory(path: Path) -> Iterator[None]:
    """Pin a Windows directory for path traversal. POSIX callers should use dir_fd."""
    from chemrefine import io

    if WINDOWS:
        with _windows_files.pinned_directory(path):
            yield
    else:
        with io.readonly_fd(path, directory=True):
            yield

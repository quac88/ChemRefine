"""Windows file handles, protected DACLs and byte-range locks, imported lazily."""

from __future__ import annotations

import errno
import os
from collections.abc import Iterator
from contextlib import contextmanager
from importlib import import_module
from pathlib import Path
from types import SimpleNamespace
from typing import Any

# Stable Win32 API constants. Keep this module importable outside Windows.
_READ = 0x80000000
_WRITE = 0x40000000
_READ_CONTROL = 0x20000
_WRITE_DAC = 0x40000
_READ_ATTRIBUTES = 0x80
_LIST_DIRECTORY = 1
_SYNCHRONIZE = 0x100000
_REPARSE = 0x400
_DIRECTORY = 0x10
_OPEN_REPARSE_POINT = 0x00200000
_BACKUP_SEMANTICS = 0x02000000
_CREATE_NEW, _OPEN_EXISTING, _OPEN_ALWAYS = 1, 3, 4
_FILE_OBJECT = 1
# pywin32 SetSecurityInfo accepts the protection flag as a signed Windows LONG.
_OWNER, _DACL, _PROTECT = 1, 4, -(1 << 31)


@contextmanager
def _api() -> Iterator[SimpleNamespace]:
    """Import only on demand and expose ordinary Python filesystem errors."""
    try:
        api = SimpleNamespace(
            file=import_module("win32file"),
            security=import_module("win32security"),
            types=import_module("pywintypes"),
            runtime=import_module("msvcrt"),
            system=import_module("win32api"),
        )
    except ImportError:
        raise OSError(errno.ENOSYS, "Windows filesystem support needs pywin32") from None
    try:
        yield api
    except api.types.error as exc:
        code = {
            2: errno.ENOENT,
            3: errno.ENOENT,
            5: errno.EACCES,
            32: errno.EACCES,
            33: errno.EAGAIN,
            80: errno.EEXIST,
            183: errno.EEXIST,
        }.get(exc.winerror, errno.EIO)
        raise OSError(code, "Windows filesystem operation failed") from exc


def _owner(api: SimpleNamespace) -> str:
    """Use the current user's SID, independent of account name or localization."""
    security = api.security
    token = security.OpenProcessToken(api.system.GetCurrentProcess(), 8)
    try:
        sid = security.GetTokenInformation(token, security.TokenUser)[0]
        return str(security.ConvertSidToStringSid(sid))
    finally:
        token.Close()


def _attributes(api: SimpleNamespace, *, directory: bool = False) -> Any:
    """Grant only the creator access, preventing inheritance from a broader parent."""
    owner = _owner(api)
    flags = "OICI" if directory else ""
    attributes = api.types.SECURITY_ATTRIBUTES()
    attributes.bInheritHandle = 0
    attributes.SECURITY_DESCRIPTOR = (
        api.security.ConvertStringSecurityDescriptorToSecurityDescriptor(
            f"O:{owner}D:P(A;{flags};FA;;;{owner})", 1
        )
    )
    return attributes


def _ordinary(api: SimpleNamespace, handle: Any, directory: bool) -> bool:
    """Check the opened object itself. A reparse point is never a plain file or folder."""
    info = api.file.GetFileInformationByHandle(handle)
    attrs = info[0]
    return (
        api.file.GetFileType(handle) == 1
        and not attrs & _REPARSE
        and bool(attrs & _DIRECTORY) == directory
        and (directory or info[7] == 1)
    )


def _private(api: SimpleNamespace, handle: Any) -> bool:
    """Reject a foreign owner, null DACL or access for any untrusted principal."""
    sec = api.security
    sd = sec.GetSecurityInfo(handle, _FILE_OBJECT, _OWNER | _DACL)
    acl = sd.GetSecurityDescriptorDacl()
    owner = _owner(api)
    if acl is None or sec.ConvertSidToStringSid(sd.GetSecurityDescriptorOwner()) != owner:
        return False
    trusted = {owner, "S-1-5-18", "S-1-5-32-544"}
    for index in range(acl.GetAceCount()):
        ace = acl.GetAce(index)
        if ace[0][0] == 1:  # ACCESS_DENIED_ACE
            continue
        if ace[0][0] != 0 or sec.ConvertSidToStringSid(ace[2]) not in trusted:
            return False
    return True


def _path(path: Path) -> str:
    """Reject device namespaces, alternate streams and redirected parent directories."""
    absolute = path.absolute()
    if (
        str(absolute).startswith(("\\\\.\\", "\\\\?\\"))
        or any(":" in part for part in absolute.parts[1:])
        or absolute.parent.resolve(strict=True) != absolute.parent
    ):
        raise PermissionError(errno.EACCES, "Unsafe Windows path")
    return str(absolute)


def open_file(path: Path, *, write: bool = False, exclusive: bool = False) -> int:
    """Open a disk file without following a reparse point and transfer handle ownership."""
    with _api() as api:
        flags = _READ | _WRITE if write else _READ
        creation = (_CREATE_NEW if exclusive else _OPEN_ALWAYS) if write else _OPEN_EXISTING
        handle = api.file.CreateFile(
            _path(path),
            flags,
            3 if write else 7,
            _attributes(api) if write else None,
            creation,
            _OPEN_REPARSE_POINT,
            None,
        )
        try:
            if not _ordinary(api, handle, False) or (write and not _private(api, handle)):
                raise PermissionError(errno.EACCES, "Untrusted Windows file")
            fd = int(
                api.runtime.open_osfhandle(
                    int(handle), (os.O_RDWR if write else os.O_RDONLY) | getattr(os, "O_BINARY", 0)
                )
            )
            handle.Detach()
            return fd
        except BaseException:
            handle.Close()
            raise


def create_directory(path: Path) -> None:
    """Install a protected, inheritable owner ACL at directory creation."""
    with _api() as api:
        api.file.CreateDirectory(_path(path), _attributes(api, directory=True))


def is_private(path: Path | int, *, directory: bool) -> bool:
    """Inspect security and file identity on one handle, including when handed an open fd."""
    with _api() as api:
        if isinstance(path, int):
            handle = api.runtime.get_osfhandle(path)
            return _ordinary(api, handle, directory) and _private(api, handle)
        opened = api.file.CreateFile(
            _path(path),
            _READ_CONTROL | _READ_ATTRIBUTES,
            7,
            None,
            _OPEN_EXISTING,
            _OPEN_REPARSE_POINT | _BACKUP_SEMANTICS,
            None,
        )
        try:
            return _ordinary(api, opened, directory) and _private(api, opened)
        finally:
            opened.Close()


def set_private(fd: int) -> None:
    """Set a protected DACL on the file referred to by an existing staging descriptor."""
    with _api() as api:
        handle = api.runtime.get_osfhandle(fd)
        if not _ordinary(api, handle, False):
            raise PermissionError(errno.EACCES, "Expected a regular Windows file")
        if not _private(api, handle):
            # A CRT file descriptor may lack WRITE_DAC. Reopen for that right and
            # verify the volume and file ID before setting permissions.
            path = api.file.GetFinalPathNameByHandle(handle, 0)
            other = api.file.CreateFile(
                path,
                _WRITE_DAC | _READ_ATTRIBUTES,
                7,
                None,
                _OPEN_EXISTING,
                _OPEN_REPARSE_POINT,
                None,
            )
            try:
                before = api.file.GetFileInformationByHandle(handle)
                after = api.file.GetFileInformationByHandle(other)
                if (before[4], before[8:]) != (after[4], after[8:]):
                    raise PermissionError(errno.EACCES, "Changed Windows staging file")
                dacl = _attributes(api).SECURITY_DESCRIPTOR.GetSecurityDescriptorDacl()
                api.security.SetSecurityInfo(
                    other, _FILE_OBJECT, _DACL | _PROTECT, None, None, dacl, None
                )
            finally:
                other.Close()
            if not _private(api, handle):
                raise PermissionError(errno.EACCES, "Cannot protect Windows file")


def lock(fd: int, *, exclusive: bool, blocking: bool) -> None:
    """Lock byte zero on a dedicated handle, including an initially empty file."""
    with _api() as api:
        flags = (2 if exclusive else 0) | (0 if blocking else 1)
        api.file.LockFileEx(api.runtime.get_osfhandle(fd), flags, 1, 0, api.types.OVERLAPPED())


def unlock(fd: int) -> None:
    """Release the same byte without modifying the descriptor's seek position."""
    with _api() as api:
        api.file.UnlockFileEx(api.runtime.get_osfhandle(fd), 1, 0, api.types.OVERLAPPED())


def replace(staged: Path, path: Path) -> None:
    """Use same-volume atomic publication with MOVEFILE_WRITE_THROUGH."""
    with _api() as api:
        api.file.MoveFileEx(_path(staged), _path(path), 9)


@contextmanager
def pinned_directory(path: Path) -> Iterator[None]:
    """Reject reparse points and deny directory deletion and renaming during traversal."""
    with _api() as api:
        # Attribute-only handles do not participate in Windows sharing checks.
        handle = api.file.CreateFile(
            _path(path),
            _LIST_DIRECTORY | _READ_ATTRIBUTES | _SYNCHRONIZE,
            3,
            None,
            _OPEN_EXISTING,
            _OPEN_REPARSE_POINT | _BACKUP_SEMANTICS,
            None,
        )
        try:
            if not _ordinary(api, handle, True):
                raise PermissionError(errno.EACCES, "Expected an ordinary directory")
            yield
        finally:
            handle.Close()

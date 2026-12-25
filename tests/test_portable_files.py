"""Exercise native locks and permissions, plus the Windows API contract on every host."""

from __future__ import annotations

import os
import stat
import threading
from concurrent.futures import ThreadPoolExecutor
from contextlib import nullcontext
from types import SimpleNamespace
from unittest.mock import MagicMock, Mock

import pytest

from chemrefine import _windows_files as windows
from chemrefine import io
from chemrefine import portable_files as files


def test_private_creation_and_atomic_replacement(tmp_path):
    folder = tmp_path / "outer" / "inside"
    files.mkdir_private(folder, parents=True)
    assert files.is_private(folder, directory=True)
    files.mkdir_private(folder, exist_ok=True)
    with pytest.raises(FileExistsError):
        files.mkdir_private(folder)
    path = folder / "data"
    fd = files.open_private(path, exclusive=True)
    try:
        assert files.is_private(fd)
        assert not os.get_inheritable(fd)
        files.set_private(fd)
        os.write(fd, b"a\r\nbinary\0")
    finally:
        os.close(fd)
    with pytest.raises(FileExistsError):
        files.open_private(path, exclusive=True)
    with io.readonly_fd(path) as opened:
        assert files.is_private(opened)
        assert os.read(opened, 20) == b"a\r\nbinary\0"
    assert files.is_private(path) and not files.is_private(path, directory=True)
    io.atomic_write(path, b"new", mode=0o600)
    assert files.is_private(path) and path.read_bytes() == b"new"
    with files.pinned_directory(folder), files.directory_lock(folder, exclusive=True):
        files.sync_directory(folder)
    with files.directory_lock(folder, exclusive=False):
        pass
    alias = folder / "extra"
    alias.hardlink_to(path)
    assert not files.is_private(path)
    with pytest.raises(OSError):
        files.open_private(path)


def test_shared_and_nonblocking_lock_lifetime(tmp_path):
    path = tmp_path / "lock"
    fds = [files.open_private(path) for _ in range(3)]
    try:
        first, second, writer = fds
        files.lock(first, exclusive=False)
        files.lock(second, exclusive=False, blocking=False)
        with pytest.raises(BlockingIOError):
            files.lock(writer, blocking=False)
        files.unlock(first)
        with pytest.raises(BlockingIOError):
            files.lock(writer, blocking=False)
        files.unlock(second)
        files.lock(writer)
        with pytest.raises(BlockingIOError):
            files.lock(second, exclusive=False, blocking=False)
        os.close(fds.pop())
        files.lock(first)  # Windows may finish releasing a closed handle asynchronously.
    finally:
        for fd in fds:
            os.close(fd)


def test_directory_lock_serializes_contending_writers(tmp_path):
    root = tmp_path / "workspace"
    files.mkdir_private(root)
    entered = threading.Event()
    acquired = threading.Event()

    def run():
        entered.set()
        with files.directory_lock(root, exclusive=True):
            acquired.set()

    with ThreadPoolExecutor(max_workers=1) as executor:
        with files.directory_lock(root, exclusive=False):
            future = executor.submit(run)
            assert entered.wait(3) and not acquired.wait(0.05)
        future.result(timeout=5)
    assert acquired.is_set()


@pytest.mark.skipif(os.name == "nt", reason="POSIX mode masks and symbolic links")
def test_posix_refuses_links_world_access_and_non_private_existing_entries(tmp_path):
    path = tmp_path / "data"
    path.write_bytes(b"data")
    path.chmod(0o644)
    assert not files.is_private(path) and files.is_private(path, relaxed=True)
    with pytest.raises(PermissionError):
        files.open_private(path)
    path.chmod(0o666)
    assert not files.is_private(path, relaxed=True)
    with path.open("rb") as handle:
        files.set_private(handle.fileno())
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    link = tmp_path / "link"
    link.symlink_to(path)
    assert not files.is_private(link)
    with pytest.raises(OSError):
        files.open_private(link)
    with pytest.raises(OSError), io.readonly_fd(link):
        pytest.fail("read through a symlink")
    bad = tmp_path / "public"
    bad.mkdir()
    bad.chmod(0o755)
    with pytest.raises(PermissionError):
        files.mkdir_private(bad, exist_ok=True)
    with pytest.raises(NotADirectoryError), files.pinned_directory(path):
        pytest.fail("pinned a file")


@pytest.mark.skipif(os.name != "nt", reason="native Windows directory sharing semantics")
def test_native_windows_directories_are_pinned(tmp_path):
    folder = tmp_path / "project"
    files.mkdir_private(folder)
    with files.pinned_directory(folder), pytest.raises(PermissionError):
        folder.rename(tmp_path / "moved")
    with pytest.raises(OSError), io.readonly_fd(folder, directory=True):
        pytest.fail("directory file descriptors are POSIX-only")
    with files.directory_lock(folder, exclusive=True):
        assert files.is_private(folder / files.DIRECTORY_LOCK_NAME)


class _WinError(Exception):
    def __init__(self, code):
        self.winerror = code


def _info(*, attrs=0, links=1, index=1):
    return (attrs, 0, 0, 0, 7, 0, 0, links, 0, index)


def _security(*principals, owner="user"):
    sd = Mock()
    sd.GetSecurityDescriptorOwner.return_value = owner
    acl = sd.GetSecurityDescriptorDacl.return_value
    entries = [((kind, 0), 1, sid) for kind, sid in principals]
    acl.GetAceCount.return_value = len(entries)
    acl.GetAce.side_effect = entries.__getitem__
    return sd


@pytest.fixture
def native(monkeypatch):
    monkeypatch.setattr(files, "WINDOWS", True)
    api = SimpleNamespace(
        win32security=Mock(),
        win32file=Mock(),
        win32api=Mock(),
        pywintypes=Mock(error=_WinError),
        msvcrt=Mock(),
    )
    api.win32security.GetTokenInformation.return_value = ("user", 1)
    api.win32security.ConvertSidToStringSid.side_effect = str
    api.win32security.GetSecurityInfo.return_value = _security(
        (0, "user"), (1, "everyone"), (0, "S-1-5-18"), (0, "S-1-5-32-544")
    )
    api.win32file.CreateFile.return_value = MagicMock()
    api.win32file.GetFileInformationByHandle.return_value = _info()
    api.win32file.GetFileType.return_value = 1
    api.msvcrt.open_osfhandle.return_value = 42
    api.msvcrt.get_osfhandle.return_value = 99
    monkeypatch.setattr(windows, "import_module", lambda name: getattr(api, name))
    return api


def test_native_windows_file_and_lock_calls(native, tmp_path):
    target = tmp_path / "file"
    assert files.open_private(target, exclusive=True) == 42
    assert native.win32file.CreateFile.call_args.args[4] == 1
    assert not native.win32file.CreateFile.call_args.args[3].bInheritHandle
    assert files.open_private(target) == 42
    assert native.win32file.CreateFile.call_args.args[4] == 4
    assert windows.open_file(target) == 42
    assert native.win32file.CreateFile.call_args.args[4] == 3
    assert native.win32file.CreateFile.call_args.args[5] & 0x200000
    assert native.win32file.CreateFile.return_value.Detach.call_count == 3
    assert files.is_private(42) and files.is_private(target)
    files.set_private(42)
    files.lock(42, exclusive=False)
    assert native.win32file.LockFileEx.call_args.args[:4] == (99, 0, 1, 0)
    files.unlock(42)
    assert native.win32file.UnlockFileEx.call_args.args[:3] == (99, 1, 0)
    native.win32file.LockFileEx.side_effect = _WinError(33)
    with pytest.raises(BlockingIOError):
        files.lock(42, blocking=False)
    assert native.win32file.LockFileEx.call_args.args[:4] == (99, 3, 1, 0)
    native.win32file.CreateFile.side_effect = _WinError(80)
    with pytest.raises(FileExistsError):
        files.open_private(target, exclusive=True)
    with pytest.raises(PermissionError):
        windows.open_file(tmp_path / "stream:secret")


def test_native_windows_dacl_rejections(native, tmp_path):
    acl = native.win32security.GetSecurityInfo
    for descriptor in (
        _security((0, "world")),
        _security((5, "user")),
        _security(owner="stranger"),
    ):
        acl.return_value = descriptor
        assert not files.is_private(1)
    acl.return_value.GetSecurityDescriptorDacl.return_value = None
    assert not files.is_private(1)
    with pytest.raises(PermissionError):
        files.open_private(tmp_path / "data")
    native.win32file.CreateFile.return_value.Close.assert_called_once()
    native.win32file.GetFileInformationByHandle.return_value = _info(attrs=0x400)
    assert not files.is_private(1)
    with pytest.raises(PermissionError):
        files.set_private(1)
    with pytest.raises(PermissionError), files.pinned_directory(tmp_path):
        pytest.fail("reparse point accepted")
    with pytest.raises(PermissionError), files.directory_lock(tmp_path, exclusive=True):
        pytest.fail("insecure directory lock")
    with pytest.raises(OSError), io.readonly_fd(tmp_path, directory=True):
        pytest.fail("directory descriptor on Windows")


def test_native_windows_acl_update_is_handle_bound(native):
    read = native.win32security.GetSecurityInfo
    bad = _security((0, "world"))
    good = _security((0, "user"))
    read.side_effect = [bad, good, bad, bad, bad]
    files.set_private(1)
    native.win32security.SetSecurityInfo.assert_called_once()
    assert native.win32security.SetSecurityInfo.call_args.args[2] == -2147483644
    with pytest.raises(PermissionError, match="protect"):
        files.set_private(1)
    native.win32file.GetFileInformationByHandle.side_effect = [_info(), _info(), _info(index=2)]
    with pytest.raises(PermissionError, match="Changed"):
        files.set_private(1)
    assert native.win32security.SetSecurityInfo.call_count == 2


def test_native_windows_directory_creation_and_no_delete_handle(native, tmp_path):
    native.win32file.GetFileInformationByHandle.return_value = _info(attrs=0x10, links=2)
    files.mkdir_private(tmp_path / "new")
    security = native.win32security.ConvertStringSecurityDescriptorToSecurityDescriptor
    security.assert_called_once_with("O:userD:P(A;OICI;FA;;;user)", 1)
    with files.pinned_directory(tmp_path):
        params = native.win32file.CreateFile.call_args.args
        assert params[1] & 1 and params[2] == 3 and params[5] == 0x2200000
    files.sync_directory(tmp_path)
    windows.replace(tmp_path / "old", tmp_path / "new")
    native.win32file.MoveFileEx.assert_called_once_with(
        str(tmp_path / "old"), str(tmp_path / "new"), 9
    )


def test_windows_without_support_never_falls_back(monkeypatch, tmp_path):
    monkeypatch.setattr(files, "WINDOWS", True)
    monkeypatch.setattr(windows, "import_module", Mock(side_effect=ImportError))
    with pytest.raises(OSError, match="pywin32"):
        files.open_private(tmp_path / "token")


def test_windows_atomic_write_and_directory_sidecar(monkeypatch, tmp_path):
    monkeypatch.setattr(files, "WINDOWS", True)
    monkeypatch.setattr(windows, "is_private", lambda *a, **kw: True)
    monkeypatch.setattr(windows, "pinned_directory", lambda path: nullcontext())
    locks = Mock()
    monkeypatch.setattr(windows, "lock", locks)
    monkeypatch.setattr(windows, "unlock", Mock())

    def simulate(path, *, write=False, exclusive=False):
        flags = os.O_RDWR | os.O_CREAT if write else os.O_RDONLY
        return os.open(path, flags | (os.O_EXCL if exclusive else 0), 0o600)

    monkeypatch.setattr(windows, "open_file", simulate)
    monkeypatch.setattr(windows, "replace", os.replace)
    target = tmp_path / "data"
    with files.directory_lock(tmp_path, exclusive=False):
        io.atomic_write(target, b"new", mode=0o600)
    assert locks.call_args.kwargs == {"exclusive": False, "blocking": True}
    assert (tmp_path / files.DIRECTORY_LOCK_NAME).is_file()
    with io.readonly_fd(target) as fd:
        assert os.read(fd, 3) == b"new"
    with pytest.raises(OSError):
        os.fstat(fd)


def test_local_sharing_imports_without_unix_socket_classes_and_refuses_early(tmp_path):
    """Reproduce a desktop interpreter without the Linux-only socket and UID APIs."""
    import subprocess
    import sys

    code = """
import os
import socket
import socketserver
import sys
from pathlib import Path
from contextlib import ExitStack
from chemrefine.errors import ConfigError

for module,name in ((socketserver,"UnixStreamServer"),(socket,"SO_PEERCRED"),(os,"geteuid")):
    if hasattr(module,name):
        delattr(module,name)
from chemrefine import catalog_service, sharing, sharing_socket
from chemrefine.sharing_commands import app
state = Path(sys.argv[1])/"forbidden"
endpoint = state/"socket"
for operation in (
    lambda stack: sharing.initialize(state),
    lambda stack: sharing.set_grant(state,"test",1,None),
    lambda stack: sharing.respond(state,1,{}),
    lambda stack: sharing.sweep(state),
    lambda stack: sharing_socket.request(endpoint,{}),
    lambda stack: stack.enter_context(sharing_socket.listener(state,endpoint)),
    lambda stack: stack.enter_context(catalog_service.listener(state,endpoint)),
    lambda stack: catalog_service.search(endpoint),
):
    with ExitStack() as stack:
        try:
            operation(stack)
        except ConfigError as error:
            assert "Linux" in str(error),error
        else:
            raise AssertionError("service without kernel identity")
assert not state.exists()
"""
    subprocess.run([sys.executable, "-c", code, str(tmp_path)], check=True, timeout=30)

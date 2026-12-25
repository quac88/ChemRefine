"""Directory-relative input reads for workflow bundles and worker transfers."""

from __future__ import annotations

import os
import re
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import BinaryIO

from chemrefine import io, portable_files, runtime

Directory = int | Path
_DEVICE = re.compile(r"(?i)(con|prn|aux|nul|conin\$|conout\$|(?:com|lpt)[0-9¹²³])")


def portable(name: str) -> bool:
    """Refuse separators, alternate streams and Windows device or ambiguous aliases."""
    return (
        bool(name)
        and name.isprintable()
        and not name.endswith((" ", "."))
        and not any(c in name for c in '<>:"/\\|?*')
        and _DEVICE.fullmatch(name.partition(".")[0].rstrip()) is None
    )


@contextmanager
def directory(path: Path, parent: Directory | None = None) -> Iterator[Directory]:
    """Pin each directory while reading its children, including on native Windows."""
    if parent is not None and path != Path() and not portable(str(path)):
        raise ValueError("Expected one portable input directory name.")
    if isinstance(parent, Path) or (parent is None and runtime.windows()):
        folder = parent / path if isinstance(parent, Path) else path
        with portable_files.pinned_directory(folder):
            yield folder
    else:
        with io.user_write(path):
            fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=parent)
            try:
                yield fd
            finally:
                os.close(fd)


def entry(parent: Directory, name: str) -> os.stat_result:
    """Inspect a directory entry without dereferencing a link."""
    if isinstance(parent, Path):
        return (parent / name).lstat()
    return os.stat(name, dir_fd=parent, follow_symlinks=False)


@contextmanager
def file(parent: Directory, name: str) -> Iterator[BinaryIO]:
    """Open a single child in binary mode, refusing links and reserved device names."""
    if not portable(name):
        raise ValueError("Expected one portable input file name.")
    if isinstance(parent, Path):
        with io.readonly_fd(parent / name) as fd, os.fdopen(fd, "rb", closefd=False) as stream:
            yield stream
    else:
        with io.user_write(Path(name)):
            descriptor = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=parent)
            with os.fdopen(descriptor, "rb") as stream:
                yield stream

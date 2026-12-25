"""Compare replay outputs by relative path without printing scientific payloads."""

import hashlib
import re
import sqlite3
from contextlib import closing
from pathlib import Path
from zipfile import ZipFile

from replay import ReplayCase


def _training_db(path: Path) -> bytes:
    """Retain the ASE schema and all row values except generated UUIDs and timestamps."""
    with (
        closing(sqlite3.connect(f"{path.as_uri()}?mode=ro", uri=True)) as source,
        closing(sqlite3.connect(":memory:")) as copy,
    ):
        source.backup(copy)
        # Keep row IDs and relationships intact. Only change the in-memory copy.
        copy.execute("UPDATE systems SET unique_id=id, ctime=0, mtime=0")
        return "\n".join(copy.iterdump()).encode()


def _contents(path: Path, root: bytes) -> bytes:
    """Remove only differences intrinsic to replaying in a second temporary directory."""
    if path.name == "arrays.npz":
        # Each NPY member contains the dtype, shape, storage order and exact array bytes.
        # ZIP timestamps and compression can differ between runs.
        with ZipFile(path) as archive:
            members = sorted(
                (item.filename, hashlib.sha256(archive.read(item)).digest())
                for item in archive.infolist()
            )
        return repr(members).encode()
    if path.name in {"train.db", "valid.db"}:
        return _training_db(path)
    data = path.read_bytes()
    if path.suffix in {".inp", ".py", ".yaml", ".runlog"}:
        data = data.replace(root, b"<case>/")
    if path.suffix == ".runlog" and b"ChemRefine fake stand-in starting" in data:
        # The replay stub invokes bash to write a real header and footer.
        data = re.sub(
            rb"(?m)^\[[0-9T:+\-]+\](?= ChemRefine fake stand-in (?:starting|finished)$)",
            b"[time]",
            data,
        )
        data = re.sub(rb"(?m)^(  (?:job_id|elapsed_seconds)=)\d+$", rb"\1<variable>", data)
    return data


def snapshot(case: ReplayCase) -> dict[str, str]:
    """Fingerprint scientific outputs, including failed and archived attempts."""
    root = (str(case.root.resolve()) + "/").encode()
    return {
        path.relative_to(case.output_dir).as_posix(): hashlib.sha256(
            _contents(path, root)
        ).hexdigest()
        for path in sorted(case.output_dir.rglob("*"))
        # Execution history has per-invocation UUIDs, hosts and timestamps.
        if path.is_file() and path != case.output_dir / ".chemrefine-executions.sqlite3"
    }

"""Verified local chunks and conditional S3 behavior without cloud credentials or SDKs."""

from __future__ import annotations

import hashlib
import io
import os
import stat
from concurrent.futures import ThreadPoolExecutor
from functools import partial
from unittest.mock import Mock

import numpy as np
import pytest
from pydantic import ValidationError

from chemrefine import team_objects as obj
from chemrefine.errors import CacheError, ConfigError, WriteRefusedError


def _sha(data):
    return hashlib.sha256(data).hexdigest()


class _S3:
    def __init__(self):
        self.objects = {}
        self.responses = []

    def put_object(self, *, Bucket, Key, Body, IfNoneMatch):
        assert IfNoneMatch == "*"
        if (Bucket, Key) in self.objects:
            error = RuntimeError("private service details")
            error.response = {"Error": {"Code": "PreconditionFailed"}}
            raise error
        self.objects[Bucket, Key] = Body

    def get_object(self, *, Bucket, Key):
        body = io.BytesIO(self.objects[Bucket, Key])
        self.responses.append(body)
        return {"Body": body}


@pytest.mark.parametrize("s3", [True, False])
def test_immutable_and_project_specific(tmp_path, s3):
    root = tmp_path / "store"
    sdk = _S3()
    store = (
        obj.S3Objects("team-results", prefix="root/test", client=sdk)
        if s3
        else obj.LocalObjects(root)
    )
    assert not root.exists()
    block = b"first"
    key = _sha(block)
    assert store.put("a", block) == store.put("a", block) == key
    assert store.get("a", key) == block
    with pytest.raises(CacheError):
        store.get("b", key)
    for project, digest in (
        ("..", key),
        ("lab", "A" * 64),
        ("lab/x", key),
        ("lab", ["x"]),
        (None, key),
    ):
        with pytest.raises(ConfigError):
            store.get(project, digest)
    for data in (b"", bytearray(b"fake"), b"x" * (obj.CHUNK_BYTES + 1)):
        with pytest.raises(ConfigError):
            store.put("a", data)
    if s3:
        assert all(body.closed for body in sdk.responses)
        path = ("team-results", f"root/test/a/{key[:2]}/{key}")
        assert sdk.objects == {path: block}
        sdk.objects[path] = b"other"
    else:
        local = next(root.rglob(key))
        assert stat.S_IMODE(local.stat().st_mode) == 0o600
        local.write_bytes(b"other")
    with pytest.raises(CacheError, match="checksum"):
        store.get("a", key)
    with pytest.raises(CacheError, match="checksum"):
        store.put("a", block)
    assert store.put("b", block) == key


def test_local_prevents_linked_or_shared_objects_and_handles_duplicate_writers(tmp_path):
    root = tmp_path / "store"
    store = obj.LocalObjects(root)
    with ThreadPoolExecutor(max_workers=5) as writers:
        keys = list(writers.map(partial(store.put, "lab"), [b"data"] * 12))
    assert len(set(keys)) == 1
    path = next(root.rglob(keys[0]))
    path.chmod(0o640)
    with pytest.raises(CacheError, match="private"):
        store.get("lab", keys[0])
    root.chmod(0o770)
    with pytest.raises(ConfigError, match="private"):
        store.put("lab", b"more")
    root.chmod(0o700)
    alias = tmp_path / "alias"
    alias.symlink_to(root)
    with pytest.raises(ConfigError, match="symlinks"):
        obj.LocalObjects(alias).put("p", b"data")
    path.unlink()
    path.symlink_to(root / "not-found")
    with pytest.raises(CacheError):
        store.put("lab", b"data")
    assert path.is_symlink()


def test_s3_configuration_is_lazy_and_errors_are_redacted(monkeypatch):
    for bucket, prefix in [
        ("UPPER", "p"),
        ("a..b", "p"),
        ("test", "../cross"),
        ("test", "x" * 257),
    ]:
        with pytest.raises(ConfigError):
            obj.S3Objects(bucket, prefix=prefix)
    missing = Mock(side_effect=ImportError("secret"))
    monkeypatch.setattr(obj, "import_module", missing)
    store = obj.S3Objects("lab")
    missing.assert_not_called()
    with pytest.raises(ConfigError, match="chemrefine") as exc:
        store.put("lab", b"hash")
    assert "secret" not in str(exc.value)
    sdk = Mock()
    sdk.client.return_value.put_object.side_effect = OSError("private")
    monkeypatch.setattr(obj, "import_module", lambda name: sdk)
    with pytest.raises(CacheError, match="conditional") as err:
        store.put("lab", b"hash")
    assert "private" not in str(err.value)
    sdk.client.assert_called_once_with("s3")
    body = io.BytesIO(bytes(obj.CHUNK_BYTES + 1))
    sdk.client.return_value.get_object.return_value = {"Body": body}
    with pytest.raises(ConfigError):
        store.get("lab", "b" * 64)
    assert body.closed


def test_real_multichunk_bytes_and_new_file_only(tmp_path):
    store = obj.LocalObjects(tmp_path / "local")
    put, get = partial(store.put, "study"), partial(store.get, "study")
    source = tmp_path / "input"
    block = b"z" * obj.CHUNK_BYTES
    source.write_bytes(block * 2 + b"k")
    payload = obj.upload(source, put)
    assert payload.chunks == (_sha(block), _sha(block), _sha(b"k"))
    assert payload.chunk_size(2) == 1
    assert payload == obj.Payload.model_validate_json(payload.model_dump_json())
    obj.verify(payload, get)
    dest = tmp_path / "out"
    obj.download(payload, get, dest)
    assert dest.read_bytes() == source.read_bytes()
    assert stat.S_IMODE(dest.stat().st_mode) == 0o600
    with pytest.raises(WriteRefusedError):
        obj.download(payload, get, dest)
    with pytest.raises(ConfigError):
        obj.frames(payload, get, 0, 1)
    for i in [True, -1, 3]:
        with pytest.raises(ConfigError):
            payload.chunk_size(i)
    with pytest.raises(CacheError, match="length"):
        payload.check_chunk(2, b"too long")
    broken = payload.model_copy(update={"sha256": "f" * 64})
    with pytest.raises(CacheError, match="File checksum"):
        obj.download(broken, get, tmp_path / "unverified")
    assert not (tmp_path / "unverified").exists()
    with pytest.raises(ConfigError, match="receipt"):
        obj.verify(payload.model_copy(update={"chunks": ()}), get)

    def swap_staging(key):
        staged = next(tmp_path.glob("*/download"))
        staged.unlink()
        staged.write_bytes(b"replacement")
        return get(key)

    with pytest.raises(CacheError, match="Staged"):
        obj.download(payload, swap_staging, tmp_path / "new")
    assert not (tmp_path / "new").exists()


def test_upload_checks_bounds_and_source_stability(tmp_path, monkeypatch):
    source = tmp_path / "source"
    with pytest.raises(ConfigError, match="Cannot read"):
        obj.upload(source, _sha)
    source.write_bytes(b"")
    assert obj.upload(source, _sha).chunks == ()
    linked = tmp_path / "link"
    linked.symlink_to(source)
    with pytest.raises(ConfigError, match="links"):
        obj.upload(linked, _sha)
    fifo = tmp_path / "pipe"
    os.mkfifo(fifo)
    with pytest.raises(ConfigError, match="regular"):
        obj.upload(fifo, _sha)
    source.write_bytes(b"first")
    with pytest.raises(CacheError, match="receipt"):
        obj.upload(source, lambda d: "0" * 64)

    def swap(data):
        source.unlink()
        source.write_bytes(b"other")
        return _sha(data)

    with pytest.raises(ConfigError, match="changed"):
        obj.upload(source, swap)
    source.write_bytes(b"x" * (obj.CHUNK_BYTES + 20))
    with monkeypatch.context() as patch:
        patch.setattr(obj, "MAX_CHUNKS", 1)
        with pytest.raises(ConfigError, match="maximum"):
            obj.upload(source, _sha)

    def truncate(data):
        source.write_bytes(b"short")
        return _sha(data)

    with pytest.raises(ConfigError, match="truncated"):
        obj.upload(source, truncate)


@pytest.mark.parametrize(("version", "dtype"), [((1, 0), "<f4"), ((2, 0), ">f8")])
def test_trajectory_partial_read_only_touches_relevant_objects(
    tmp_path, monkeypatch, version, dtype
):
    source = tmp_path / "trajectory.npy"
    data = np.arange(300 * 2048 * 3, dtype=dtype).reshape(300, 2048, 3)
    with source.open("wb") as f:
        np.lib.format.write_array(f, data, version=version, allow_pickle=False)
    # A small ceiling produces many boundaries without requiring a huge fixture.
    monkeypatch.setattr(obj, "CHUNK_BYTES", 256 * 1024)
    store = obj.LocalObjects(tmp_path / "store")
    payload = obj.upload(source, partial(store.put, "lab"), unit="angstrom")
    assert payload.dtype == dtype and payload.shape == data.shape
    fetch = Mock(side_effect=partial(store.get, "lab"))
    width = obj.CHUNK_BYTES // data[0].nbytes
    cut = obj.frames(payload, fetch, width - 1, width + 1)
    assert cut.dtype == np.dtype(dtype)
    assert np.array_equal(cut, data[width - 1 : width + 1])
    assert [call.args[0] for call in fetch.call_args_list] == list(payload.chunks[:3])
    assert np.array_equal(obj.frames(payload, fetch, 299, 300), data[299:])
    obj.verify(payload, fetch)
    for start, stop in [(1, 1), (-1, 2), (False, 4), (0, 301)]:
        with pytest.raises(ConfigError, match="range"):
            obj.frames(payload, fetch, start, stop)
    monkeypatch.setattr(obj, "MAX_SLICE_BYTES", 1)
    with pytest.raises(ConfigError, match="smaller"):
        obj.frames(payload, fetch, 0, 1)
    alternate = payload.model_copy(update={"dtype": ">f4" if dtype == "<f4" else "<f8"})
    with pytest.raises(CacheError, match="header"):
        obj.verify(alternate, fetch)


def test_untrusted_npy_or_payload_does_not_trigger_array_deserialization(tmp_path, monkeypatch):
    path = tmp_path / "run.npy"
    upload = partial(obj.upload, path, _sha, unit="nm")
    monkeypatch.setattr(np, "load", Mock(side_effect=AssertionError("unsafe loader called")))
    for content in [
        b"not NPY",
        b"\x93NUMPY\x02\x00\xff\xff\xff\xff",
        b"\x93NUMPY\x01\x00\x03\x00{}\n",
    ]:
        path.write_bytes(content)
        with pytest.raises(ConfigError, match="NPY"):
            upload()
    for data in [
        np.ones((1, 2)),
        np.ones((1, 1, 3), dtype=object),
        np.asfortranarray(np.ones((2, 2, 3))),
        np.zeros((1, 1, 3), dtype=int),
    ]:
        np.save(path, data)
        with pytest.raises(ConfigError, match="NPY"):
            upload()
    np.save(path, np.full((2, 2, 3), np.nan))
    with pytest.raises(ConfigError, match="finite"):
        upload()
    np.save(path, np.ones((2, 2, 3)))
    with pytest.raises(ConfigError, match="unit"):
        obj.upload(path, _sha, unit="unknown")
    payload = upload()
    path.write_bytes(path.read_bytes() + b"trailing")
    with pytest.raises(ConfigError, match="length"):
        upload()
    for changes in (
        {"shape": None},
        {"dtype": "O"},
        {"shape": (2, 4, 3)},
        {"shape": (2, 2**20, 3)},
        {"chunks": ()},
    ):
        with pytest.raises(ValidationError):
            obj.Payload.model_validate({**payload.model_dump(), **changes})

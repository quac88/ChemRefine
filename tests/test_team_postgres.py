"""Exercise an isolated PostgreSQL cluster and mock S3 with actual server identities."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import tempfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import numpy as np
import pytest
from catalog_samples import manifest

from chemrefine import team_objects
from chemrefine.errors import ConfigError
from chemrefine.team import Artifact, Team
from chemrefine.team_records import Dataset, Edge, Member, Result, bundled_workflow
from chemrefine.team_server import create_app, generate_key
from chemrefine.team_store import Database

pytestmark = pytest.mark.integration


@pytest.fixture
def isolated_postgres():
    """Start a private database on a temporary Unix socket, never an existing service."""
    initdb = shutil.which("initdb")
    pg_ctl = shutil.which("pg_ctl")
    if not initdb or not pg_ctl or os.geteuid() == 0:
        pytest.skip("Put PostgreSQL server tools on PATH and use a non-root account.")
    pytest.importorskip("psycopg")
    with tempfile.TemporaryDirectory(prefix="crpg-") as path:
        folder = Path(path)
        data = folder / "cluster"
        env = {"PATH": os.environ["PATH"], "LC_ALL": "C", "HOME": path}
        subprocess.run(
            [initdb, "-A", "trust", "-U", "team", "--no-locale", "-E", "UTF8", "-D", data],
            check=True,
            env=env,
            stdout=subprocess.DEVNULL,
        )
        cmd = [pg_ctl, "-D", str(data)]
        subprocess.run(
            [*cmd, "-l", folder / "log", "-o", "-k . -c listen_addresses=''", "start"],
            cwd=data,
            check=True,
            env=env,
        )
        try:
            yield f"host={data} dbname=postgres user=team"
        finally:
            subprocess.run([*cmd, "-m", "fast", "stop"], check=True, env=env)


def test_two_coordinators_commit_and_distribute_one_release(isolated_postgres, tmp_path):
    """Use two sessions, separate users and real SQL constraint/serialization semantics."""
    moto = pytest.importorskip("moto")
    boto = pytest.importorskip("boto3")
    with moto.mock_aws():
        storage = boto.client("s3", region_name="us-east-1")
        storage.create_bucket(Bucket="project-inputs")
        objects = team_objects.S3Objects("project-inputs", client=storage)
        teams = [Team(Database(dsn=isolated_postgres), objects) for _ in range(2)]
        project = "team"

        def owner(action, **fields):
            return teams[0].call("alice", action, project=project, **fields)

        owner("create")
        owner("grant", user="bob", role="viewer")
        wf = bundled_workflow("pyscf-water")

        def add(i):
            return teams[i].call(
                "alice", "put", project=project, document=wf.model_dump(mode="json")
            )

        with ThreadPoolExecutor(max_workers=2) as pool:
            assert sum(r["created"] for r in pool.map(add, range(2))) == 1

        trajectory = tmp_path / "coords.npy"
        coords = np.arange(1800000, dtype="<f4").reshape(2000, 300, 3)
        np.save(trajectory, coords, allow_pickle=False)
        import base64

        payload = team_objects.upload(
            trajectory,
            lambda data: owner("stage", data=base64.b64encode(data).decode())["digest"],
            unit="angstrom",
        )
        artifact = Artifact(key="trajectory", version="1", title="Trajectory", payload=payload)
        result = Result(
            manifest=manifest(),
            workflow=wf.revision,
            parents=(Edge(target=artifact.revision, ordinal=0, role="trajectory"),),
        )
        dataset = Dataset(
            key="water",
            version="1",
            title="Acceptance",
            members=(Member(result=result.revision, step=1, ordinal=0, split="train"),),
        )
        for record in (artifact, result, dataset):
            owner("put", document=record.model_dump(mode="json"))

        token = tmp_path / "token"
        keys = tmp_path / "keys"
        keys.write_text(json.dumps({"bob": generate_key(token)}))
        keys.chmod(0o600)
        api = create_app(teams[1], keys).test_client()

        def member(action, **fields):
            response = api.post(
                "/v1/team",
                headers={"Authorization": "Bearer " + token.read_text().strip()},
                json={"version": 1, "action": action, "project": project, **fields},
            )
            assert response.status_code == 200
            return response.get_json()

        assert member("search")["records"] == []
        release = owner("preview", revision=dataset.revision, audience="bob")
        assert len(release["records"]) == 4
        owner("publish", revision=dataset.revision, audience="bob", approve=release["approval"])
        assert member("search", query="acceptance")["records"][0]["revision"] == dataset.revision
        assert member("get", revision=result.revision)["document"] == result.model_dump(mode="json")
        assert member("graph", revision=dataset.revision)["nodes"] == release["records"]

        def fetch(digest):
            res = member("fetch", revision=artifact.revision, index=payload.chunks.index(digest))
            return base64.b64decode(res["data"])

        np.testing.assert_array_equal(
            team_objects.frames(payload, fetch, 1100, 1200), coords[1100:1200]
        )
        owner("revoke", user="bob")
        assert "error" in member("fetch", revision=artifact.revision, index=0)
        with pytest.raises(ConfigError):
            teams[1].call("bob", "get", project=project, revision=result.revision)
        assert len(owner("search")["records"]) == 4

        # A storage operator can move a coherent snapshot to a fresh namespace.
        from chemrefine import project_backup

        backup_root = tmp_path / "roundtrip"
        stats = owner("usage")
        assert stats["bytes"] > trajectory.stat().st_size
        owner("limit", size=stats["bytes"])
        row = project_backup.backup(teams[0], project, "alice", backup_root)
        assert row["records"] == 4
        project_backup.restore(
            teams[1], backup_root, "recovered", "alice", row["digest"], preserve_access=True
        )
        saved = teams[0].call("alice", "get", project="recovered", revision=artifact.revision)
        assert saved["document"] == artifact.model_dump(mode="json")
        assert teams[1].call("alice", "usage", project="recovered")["bytes"] == stats["bytes"]
        assert (
            teams[0].call("alice", "audit", project="recovered")["events"][0]["action"] == "restore"
        )
        with pytest.raises(ConfigError):
            teams[1].call("bob", "get", project="recovered", revision=result.revision)
        rebuilt = tmp_path / "roundtrip.npy"
        team_objects.download(payload, lambda key: objects.get("recovered", key), rebuilt)
        assert rebuilt.read_bytes() == trajectory.read_bytes()

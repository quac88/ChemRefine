"""One offline view of independent journals. No use of real compute or credentials."""

from __future__ import annotations

import json
import subprocess
from unittest.mock import Mock

import pytest
from test_cluster_builder import _run

from chemrefine import agent_tools, execution, paths
from chemrefine.config import load_config
from chemrefine.errors import ConfigError
from chemrefine.gui import jobs
from chemrefine.gui.app import create_app


@pytest.fixture
def post(tmp_path, monkeypatch):
    for area in ("CONFIG", "DATA", "STATE"):
        monkeypatch.setenv("XDG_" + area + "_HOME", str(tmp_path / area))
    client = create_app(token="private", desktop=True).test_client()
    origin = "http://127.0.0.1:4511"

    def call(data, endpoint="/api/compute/jobs"):
        return client.post(
            endpoint,
            json=data,
            base_url=origin,
            headers={"Origin": origin, "X-ChemRefine-Token": "private"},
        )

    return call


def test_track_across_restarts_and_keep_original_output_path(post, tmp_path, monkeypatch):
    cfg = tmp_path / "input.yaml"
    cfg.write_text("output_dir: outputs\ninput: water.xyz\nsteps: [{step: 1, engine: fake}]\n")
    config = load_config(cfg)
    config.output_dir.mkdir()
    with execution.recording(config, "run"):
        pass
    monkeypatch.setattr(agent_tools, "start_run", Mock(return_value={"pid": 1}))
    request = {"config_path": str(cfg)}
    assert post(request, "/api/run").status_code == 400
    review = post(request, "/api/run-review").get_json()
    approved = {**request, "approval": review["ticket"]}
    assert post(approved, "/api/run").status_code == 200
    assert post(approved, "/api/run").status_code == 400
    assert isinstance(agent_tools.start_run, Mock)
    agent_tools.start_run.assert_called_once()
    response = post({"action": "workflow", "path": str(cfg)})
    assert response.status_code == 200 and response.cache_control.no_store
    saved = response.get_json()
    (entry,) = saved["rows"]
    assert entry["state"] == "completed" and entry["kind"] == "local"
    cfg.write_text("deliberately no longer valid")
    assert jobs.overview()["rows"] == saved["rows"]
    snapshot = {
        "runs": [
            {
                "status": "failed",
                "run_id": "r",
                "started_at": 5,
                "steps": [],
                "action": "resume",
                "dispatch": "local",
            }
        ],
        "pending": [{"run_id": "r"}, {"run_id": "older"}],
    }
    monkeypatch.setattr(jobs.execution_history, "history_at", lambda *a, **kw: snapshot)
    assert [row["state"] for row in jobs.overview()["rows"]] == ["unresolved", "unresolved"]
    remove = {"action": "forget", "id": entry["source"], "confirm": True}
    assert post({**remove, "confirm": False}).status_code == 400
    assert post(remove).get_json()["rows"] == []
    assert (config.output_dir / execution.DATABASE).is_file()


def test_provider_journal_recovery_is_read_only(post, tmp_path, monkeypatch):
    from chemrefine.engines.qiskit.journal import RequestJournal, RequestSummary

    root = tmp_path / "provider_jobs"
    assert post({"action": "provider", "path": str(root)}).status_code == 400
    RequestJournal(root).begin(
        "a" * 64, RequestSummary(kind="sampler", implementation="executor", backend="test-device")
    )
    view = post({"action": "provider", "path": str(root)}).get_json()
    (row,) = view["rows"]
    assert row["attention"] and row["state"] == "intent" and row["kind"] == "quantum"
    assert "a" * 64 not in json.dumps(view)
    directory = paths.state_home() / "job-sources"
    (file,) = directory.iterdir()
    (directory / "note.txt").touch()
    (directory / "subdir").mkdir()
    file.rename(directory / ("b" * 64 + ".json"))
    assert jobs.overview()["warnings"]
    (directory / ("b" * 64 + ".json")).rename(file)
    root.rename(tmp_path / "moved")
    assert jobs.overview()["warnings"]
    with pytest.raises(ConfigError, match="moved"):
        jobs._tracked(jobs.Watch(kind="provider", root="relative", source=""))
    with monkeypatch.context() as m:
        m.setattr(jobs.portable_files, "mkdir_private", lambda *a, **kw: None)
        m.setattr(jobs.portable_files, "is_private", lambda *a, **kw: False)
        with pytest.raises(ConfigError, match="private"):
            jobs.track(str(tmp_path / "moved"), "provider")
    with monkeypatch.context() as m:
        m.setattr(type(file), "resolve", lambda *a, **kw: tmp_path)
        with pytest.raises(ConfigError, match="linked"):
            jobs.handle({"action": "forget", "id": file.stem, "confirm": True})


def test_one_broken_receipt_never_hides_older_live_records(post, tmp_path, monkeypatch):
    for module in (jobs.pool, jobs.cloud_run, jobs.remote, jobs.cluster):
        monkeypatch.setattr(module, "launch", Mock(side_effect=AssertionError("launch")))
        monkeypatch.setattr(module, "recover", Mock(side_effect=AssertionError("network")))
    monkeypatch.setattr(subprocess, "run", Mock(side_effect=AssertionError("SSH")))
    root = paths.state_home()
    for sub in ("remote/client", "remote/cluster-client", "pools", "cloud"):
        folder = root / sub / ("a" * 20)
        folder.mkdir(parents=True)
        (folder / "run.json").touch()
    for num in range(25):
        d = jobs.wire.home("cluster-client") / f"{num:020x}"
        d.mkdir()
        (d / "run.json").touch()
    (jobs.wire.home("client") / ("e" * 20)).mkdir()
    (jobs.wire.home("client") / "keep").touch()
    (jobs.wire.home("client") / "ignore-me").mkdir()

    def row(key):
        return {
            "run_id": key,
            "profile": "host",
            "name": "pool",
            "state": "running",
            "sources": ["study"],
            "created": 20,
            "results": "result",
        }

    monkeypatch.setattr(jobs.cluster, "status", row)
    monkeypatch.setattr(jobs.pool, "status", row)
    monkeypatch.setattr(jobs.remote, "status", Mock(side_effect=ConfigError("Private")))
    monkeypatch.setattr(
        jobs.cloud_run,
        "status",
        lambda key: {
            **row(key),
            "workers": [{"state": "cleanup_required"}],
            "profile": {"name": "on-demand", "secret": "Private"},
        },
    )
    response = post({"action": "list"})
    assert response.status_code == 200 and "Private" not in response.text
    view = response.get_json()
    assert len(view["rows"]) == 28 and len(view["warnings"]) == 2
    assert {r["kind"] for r in view["rows"]} == {"pool", "slurm", "cloud"}
    assert all(r["active"] for r in view["rows"])
    assert [r["state"] for r in view["rows"] if r["attention"]] == ["cleanup_required"]
    assert post({"action": "slurm", "id": "a" * 20}).get_json()["job"] == row("a" * 20)
    assert post({"action": "slurm", "id": "../foreign"}).status_code == 400
    assert post({"action": "launch", "id": "a" * 20}).status_code == 400
    for states, status in [
        (["running"], "running"),
        (["failed", "complete"], "failed"),
        (["running", "complete"], "running"),
        (["cancelled", "complete"], "cancelled"),
    ]:
        assert jobs._cloud({"workers": [{"state": v} for v in states]}) == status
    monkeypatch.setattr(jobs, "_receipts", Mock(side_effect=PermissionError))
    assert len(jobs.overview()["warnings"]) == 4


def test_jobs_ui_only_recovers_the_selected_receipt():
    result = _run("""
      b.page='jobs';
      const one={key:'ssh:1',state:'running',kind:'ssh',run_id:'id1',title:'lab',active:true};
      const two={key:'slurm:2',state:'unknown',kind:'slurm',
         run_id:'id2',title:'cluster',attention:true,active:true};
      b.privateRequest=async(route,body)=>{calls.push([route,body]);
          return {rows:[two,one],sources:[],warnings:[]}};
      b.api=async(...args)=>{calls.push(args);return {state:'running'}};
      await b.readJobs();
      await b.jobAction(one);await b.jobAction(two);
      b.jobs.search='lab';
      await b.jobAction(one);
      allow=true;
      await b.jobAction(one);
      b.jobs.search='';b.jobs.filter='attention';
      send({id:b.jobChoice().run_id,tone:b.jobTone(two),calls});b.stopJobView();
    """)
    assert result["id"] == "id2" and result["tone"] == "problem"
    assert result["calls"] == [
        ["jobs", {"action": "list"}],
        ["POST", "/api/remote/recover", {"run_id": "id1"}],
        ["jobs", {"action": "list"}],
    ]


@pytest.mark.parametrize(
    ("winner", "others"),
    [
        ("cleanup_required", ["transfer_failed", "recovery_required", "complete"]),
        ("transfer_failed", ["recovery_required", "running"]),
        ("recovery_required", ["complete", "pending"]),
    ],
)
@pytest.mark.parametrize("reverse", [False, True])
def test_cloud_mixed_worker_state_precedence(winner, others, reverse):
    states = [winner, *others]
    if reverse:
        states.reverse()
    workers = [{"state": state} for state in states]
    assert jobs._cloud({"workers": workers}) == winner

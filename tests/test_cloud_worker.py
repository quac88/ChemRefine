"""Exercise a generated SkyPilot task on local fixtures with no network or real installs."""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest
import yaml

from chemrefine.cloud_worker import write_task
from chemrefine.compute import CloudProfile
from chemrefine.errors import ConfigError


def _profile(**overrides):
    return CloudProfile.model_validate(
        {
            "name": "cloud-1",
            "kind": "elastic",
            "provider": "aws",
            "region": "us-east-1",
            "cpus": 8,
            "memory_gb": 32,
            "hourly_usd": 0.75,
            "max_workers": 4,
            "max_minutes": 10,
            "budget_usd": 8,
            **overrides,
        }
    )


@pytest.fixture
def worker(tmp_path: Path) -> Path:
    """Model the private numbered directories staged for a single worker."""
    path = tmp_path / "worker"
    for name in ("000002", "000008", "000014"):
        job = path / name
        job.mkdir(parents=True)
        (job / "input.yaml").write_text("dispatch: local\nmax_cores: 2\nmax_gpus: 0\n")
    tools = tmp_path / "bin"
    tools.mkdir()
    # No real Python, pip, uv or chemrefine is on the simulated worker's PATH.
    for tool in ("timeout", "mktemp"):
        (tools / tool).symlink_to("/usr/bin/" + tool)
    return path


def _write(worker: Path, **overrides):
    task_path = worker.parent / "task.yaml"
    write_task(_profile(**overrides), worker, task_path)
    task = yaml.safe_load(task_path.read_text())
    assert task["workdir"] == str(worker)
    assert task["run"] == "bash chemrefine-worker.sh"
    return task


def _run(worker: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["/bin/bash", "chemrefine-worker.sh"],
        cwd=worker,
        env={"PATH": str(worker.parent / "bin"), "HOME": str(worker.parent)},
        capture_output=True,
        text=True,
        timeout=8,
    )


def _install_stub(worker: Path, name: str, script: str) -> None:
    executable = worker.parent / "bin" / name
    executable.write_text("#!/bin/bash\nset -eu\n" + script)
    executable.chmod(0o700)


def test_cpu_yaml_and_timed_bootstrap_use_the_pinned_source(worker, monkeypatch):
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "PRIVATE")
    task = _write(worker)
    assert task == {
        "api_server_access": False,
        "num_nodes": 1,
        "workdir": str(worker),
        "resources": {
            "infra": "aws/us-east-1",
            "cpus": "8+",
            "memory": "32+",
            "max_hourly_cost": 0.75,
            "use_spot": False,
        },
        "run": "bash chemrefine-worker.sh",
    }
    script = (worker / "chemrefine-worker.sh").read_text()
    assert "PRIVATE" not in script
    assert "limit=600" in script
    assert "timeout --kill-after=" in script
    # Simulate installation without a package manager, interpreter or internet access.
    _install_stub(
        worker,
        "python3",
        r"""
echo "$*" >> "$HOME/installs"
case "$0" in
    */python3)
        while [[ $1 != --target ]]; do shift; done
        /bin/mkdir -p "$2/bin"
        /bin/ln -s "$0" "$2/bin/uv" ;;
    */uv)
        /bin/mkdir -p "${!#}/bin"
        /bin/ln -s "$0" "${!#}/bin/python" ;;
    */python)
        /bin/ln -s "$0" "${0%/*}/chemrefine" ;;
    */chemrefine)
        /bin/mkdir outputs ;;
    *) exit 1 ;;
esac
""",
    )
    result = _run(worker)
    assert result.returncode == 0, result.stderr
    installs = (worker.parent / "installs").read_text().splitlines()
    assert "uv==0.14.0" in installs[0]
    assert "venv --python 3.12 --seed" in installs[1]
    assert "chemrefine[pyscf] @ https://github.com/quac88/ChemRefine/archive/" in installs[2]
    assert installs[2].endswith("2dffdfdcc22f41217579adaad6d0e7d69be23bcd.zip")
    assert installs[3:] == ["run input.yaml --compute here"] * 3
    assert sorted(p.name for p in worker.iterdir()) == [
        "000002",
        "000008",
        "000014",
        "chemrefine-worker.sh",
    ]
    for job in worker.glob("0*"):
        assert (job / "outputs").is_dir()
        assert (job / "success").is_file()
        assert (job / "status").read_text() == "0\n"


def test_image_gpu_worker_keeps_independent_results_after_failure(worker):
    image = "docker:lab/ready:v1"
    task = _write(
        worker, provider="runpod", region="US", accelerator="H100", gpus=1, image_id=image
    )
    assert task["resources"]["infra"] == "runpod/US"
    assert task["resources"]["image_id"] == image
    assert task["resources"]["accelerators"] == {"H100": 1}
    assert " -m pip " not in (worker / "chemrefine-worker.sh").read_text()
    _install_stub(
        worker,
        "chemrefine",
        """
echo "$PWD" >> "$HOME/order"
echo "$*"
echo "stderr" >&2
if [[ "$PWD" == */000008 ]]; then exit 17; fi
""",
    )
    assert _run(worker).returncode == 1
    expected = {"000002": 0, "000008": 17, "000014": 0}
    order = (worker.parent / "order").read_text().splitlines()
    assert order == [str(worker / name) for name in expected]
    for name, code in expected.items():
        job = worker / name
        assert (job / "status").read_text() == f"{code}\n"
        assert (job / "success").exists() == (code == 0)
        assert (job / "run.log").read_text() == "run input.yaml --compute here\nstderr\n"
    # Replaying a previously populated worker must not manufacture fresh results.
    assert _run(worker).returncode == 1
    assert (worker.parent / "order").read_text().splitlines() == order


@pytest.mark.parametrize("image", ["ami-1234", None])
def test_missing_software_fails_every_assignment_without_a_success_marker(worker, image):
    _write(worker, image_id=image)
    assert _run(worker).returncode == 1
    for job in worker.glob("0*"):
        assert (job / "status").read_text() == "125\n"
        assert "setup failed" in (job / "run.log").read_text()
        assert not (job / "success").exists()


@pytest.mark.slow
def test_shared_timeout_applies_to_all_assigned_jobs(worker):
    _write(worker, image_id="ami-1234")
    script = worker / "chemrefine-worker.sh"
    # SECONDS has whole-second resolution. Give the first command time to
    # start even when setup crosses a tick on a loaded CI runner.
    script.write_text(script.read_text().replace("limit=600", "limit=3"))
    _install_stub(worker, "chemrefine", 'echo started >> "$HOME/calls"\nexec /bin/sleep 7\n')
    assert _run(worker).returncode == 1
    assert (worker.parent / "calls").read_text().splitlines() == ["started"]
    for job in worker.glob("0*"):
        assert (job / "status").read_text() == "124\n"
        assert not (job / "success").exists()


def test_deadline_exhausted_before_first_assignment_starts(worker):
    """Setup can consume the entire allowance. No invocation is permitted at that point."""
    _write(worker, image_id="ami-1234")
    script = worker / "chemrefine-worker.sh"
    script.write_text(script.read_text().replace("SECONDS=0", "SECONDS=600"))
    _install_stub(worker, "chemrefine", 'echo started >> "$HOME/calls"\n')
    assert _run(worker).returncode == 1
    assert not (worker.parent / "calls").exists()
    for job in worker.glob("0*"):
        assert (job / "status").read_text() == "124\n"
        assert "Worker time limit reached" in (job / "run.log").read_text()
        assert not (job / "success").exists()


def test_refuse_an_extra_upload_or_untrusted_script_argument(worker):
    with pytest.raises(ConfigError, match="outside"):
        write_task(_profile(), worker, worker / "task.yaml")
    (worker / "000004;id").mkdir()
    with pytest.raises(ConfigError, match="six-digit"):
        _write(worker)
    assert not (worker / "chemrefine-worker.sh").exists()

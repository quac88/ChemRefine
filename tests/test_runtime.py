"""Desktop launch safety without depending on a real checkout's environment variables."""

from __future__ import annotations

import json
import socket
import subprocess
import sys
from unittest.mock import Mock

import pytest

from chemrefine import agent_tools, execution_history, pipeline, recovery, runtime
from chemrefine.config import Config, StepConfig
from chemrefine.engines import _provision as provision
from chemrefine.engines.api import BackendRequirement
from chemrefine.errors import ConfigError
from chemrefine.slurm import dispatch


@pytest.fixture(autouse=True)
def normal_runtime(monkeypatch):
    monkeypatch.delenv("CHEMREFINE_PYTHON", raising=False)
    monkeypatch.delattr(sys, "frozen", raising=False)


def test_normal_interpreter_and_explicit_current_interpreter(monkeypatch):
    assert not runtime.bundled()
    assert runtime.python() == runtime.worker_python() == sys.executable
    monkeypatch.setenv("CHEMREFINE_PYTHON", sys.executable)
    assert runtime.bundled()
    assert runtime.python() == sys.executable


def test_frozen_app_never_relaunches_itself_or_overwrites_run_state(tmp_path, monkeypatch):
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    assert runtime.bundled()
    with pytest.raises(ConfigError, match="CHEMREFINE_PYTHON"):
        runtime.python()
    monkeypatch.setenv("CHEMREFINE_PYTHON", sys.executable)
    with pytest.raises(ConfigError, match="desktop launcher"):
        runtime.worker_python()
    marker = tmp_path / "results"
    marker.write_text("keep")
    with pytest.raises(ConfigError, match="desktop launcher"), pipeline.run_lock(tmp_path):
        pytest.fail("claimed the lock without a usable interpreter")
    assert list(tmp_path.iterdir()) == [marker]
    assert marker.read_text() == "keep"


def test_bundled_worker_and_preflight_use_one_genuine_python(tmp_path, monkeypatch):
    private = tmp_path / "private worker"
    private.touch()
    executable = sys.executable
    monkeypatch.setattr(sys, "executable", str(private))
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setenv("CHEMREFINE_PYTHON", executable)
    assert runtime.python() == runtime.worker_python() == executable
    req = BackendRequirement(extra="example", import_name="json")
    assert provision.resolve_launcher(req) == executable
    assert provision.resolve_launcher(req, "preferred") == "preferred"
    provision.require_backend(req)
    monkeypatch.setattr(provision, "_supported_pythons", lambda _: ())
    base = provision.resolve_base_python("example", "venv")
    assert base.version == provision.this_python() and base.interpreter == executable
    monkeypatch.setattr(sys, "frozen", False)
    # A managed backend that inherits the GUI's environment must still launch
    # its helpers in the environment that provides its optional dependencies.
    assert runtime.worker_python() == str(private)


def test_broken_launchers_fail_before_dispatch(tmp_path, monkeypatch):
    monkeypatch.setattr(sys, "executable", "")
    with pytest.raises(ConfigError, match="Python worker"):
        runtime.worker_python()
    for candidate in ("relative/python", str(tmp_path), str(tmp_path / "missing")):
        monkeypatch.setenv("CHEMREFINE_PYTHON", candidate)
        with pytest.raises(ConfigError, match="absolute executable"):
            runtime.python()
    fake = tmp_path / "broken"
    fake.touch(mode=0o700)
    monkeypatch.setenv("CHEMREFINE_PYTHON", str(fake))
    probe = Mock(return_value=subprocess.CompletedProcess([], 0, stdout=b"wrong interpreter"))
    monkeypatch.setattr(subprocess, "run", probe)
    with pytest.raises(ConfigError, match=r"3\.11"):
        runtime.python()
    probe.side_effect = subprocess.TimeoutExpired([], 10)
    with pytest.raises(ConfigError, match="Cannot start"):
        runtime.python()


@pytest.mark.skipif(runtime.windows(), reason="Detached native drivers are POSIX-only.")
def test_desktop_uses_checked_interpreter_for_detached_agent(tmp_path, monkeypatch):
    cfg = tmp_path / "input.yaml"
    cfg.write_text("steps: [{step: 1, engine: fake}]\n")
    launcher = tmp_path / "desktop"
    launcher.touch()
    executable = sys.executable
    monkeypatch.setattr(sys, "executable", str(launcher))
    monkeypatch.setenv("CHEMREFINE_PYTHON", executable)
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    runtime.require_execution()
    proc = Mock(return_value=Mock(pid=813))
    monkeypatch.setattr(subprocess, "Popen", proc)
    report = agent_tools.start_run(str(cfg), max_cores=2, max_gpus=0)
    assert report["pid"] == 813
    assert proc.call_args.args[0] == [
        executable,
        "-m",
        "chemrefine",
        "run",
        "--maxcores",
        "2",
        "--maxgpus",
        "0",
        "--",
        str(cfg),
    ]
    assert proc.call_args.kwargs["start_new_session"]


def test_native_windows_refuses_posix_work_before_any_effect(tmp_path, monkeypatch):
    monkeypatch.setattr(sys, "platform", "win32")
    assert runtime.windows()
    blocked = Mock(side_effect=AssertionError("attempted to launch or signal a process"))
    monkeypatch.setattr(subprocess, "Popen", blocked)
    monkeypatch.setattr(pipeline.os, "kill", blocked)
    monkeypatch.setattr(pipeline.os, "killpg", blocked, raising=False)
    marker = tmp_path / "previous"
    marker.write_text("stable")
    cfg = Config(output_dir=tmp_path, steps=[StepConfig(step=1, engine="fake")])
    with pytest.raises(ConfigError, match="WSL2"):
        recovery.execute(cfg, recovery.Action.RUN)
    with pytest.raises(ConfigError, match="WSL2"):
        pipeline.run(cfg)
    with pytest.raises(ConfigError, match="WSL2"):
        agent_tools.start_run(str(tmp_path / "input.yaml"))
    with pytest.raises(ConfigError, match="WSL2"):
        dispatch.submit(tmp_path / "job.slurm")
    with pytest.raises(ConfigError, match="WSL2"):
        dispatch.submit_array(
            tmp_path / "job", n_tasks=1, max_concurrent=1, manifest=marker, batch="1"
        )
    assert list(tmp_path.iterdir()) == [marker]
    assert marker.read_text() == "stable"
    (tmp_path / pipeline.RUN_LOCK_NAME).write_text(
        json.dumps({"host": socket.gethostname(), "pid": 8123, "started": "earlier"})
    )
    status = pipeline.lock_status(tmp_path)
    assert status.held and status.alive is None
    assert (
        execution_history._local_active({"pid": 8123, "host": socket.gethostname(), "pidns": None})
        is None
    )
    blocked.assert_not_called()


def test_windows_desktop_launch_port_survives_missing_getuser(monkeypatch):
    monkeypatch.setattr(runtime, "windows", lambda: True)
    monkeypatch.setattr(dispatch.getpass, "getuser", Mock(side_effect=ImportError))
    dispatch.current_user.cache_clear()
    try:
        assert dispatch.current_user() == "local"
    finally:
        dispatch.current_user.cache_clear()


def test_desktop_user_storage_avoids_writable_install_prefix(monkeypatch, tmp_path):
    monkeypatch.delenv("CHEMREFINE_HOME")
    monkeypatch.setenv("CHEMREFINE_PYTHON", sys.executable)
    monkeypatch.setattr(sys, "prefix", str(tmp_path))
    monkeypatch.setattr(provision.paths, "backend_home", lambda: tmp_path / "private")
    home = tmp_path / "private" / sys.implementation.cache_tag
    assert provision.chemrefine_home() == home
    monkeypatch.delenv("CHEMREFINE_PYTHON")
    for platform in ("win32", "darwin"):
        monkeypatch.setattr(sys, "platform", platform)
        assert provision.chemrefine_home() == home
    monkeypatch.setenv("CHEMREFINE_HOME", str(tmp_path / "explicit"))
    assert provision.chemrefine_home() == tmp_path / "explicit"


def test_windows_environment_layout_and_version_metadata(tmp_path, monkeypatch):
    monkeypatch.setattr(runtime, "windows", lambda: True)
    monkeypatch.setattr(provision, "_install_target", lambda _: ["package"])
    assert runtime.env_python(tmp_path) == tmp_path / "Scripts/python.exe"
    assert runtime.env_python(tmp_path, conda=True) == tmp_path / "python.exe"
    assert provision._env_lib(tmp_path) is None
    assert provision._env_python_version(tmp_path) is None
    settings = tmp_path / "pyvenv.cfg"
    settings.write_text("invalid")
    assert provision._env_python_version(tmp_path) is None
    for key in ("version", "version_info"):
        settings.write_text(f"{key} = 3.12.8.final.0\n")
        assert provision._env_python_version(tmp_path) == "3.12"
    metadata = tmp_path / "Lib/site-packages/chemrefine-1.2.3.dist-info"
    metadata.mkdir(parents=True)
    (metadata / "METADATA").write_text("Name: ChemRefine\nVersion: 1.2.3\n")
    assert provision._env_distribution(tmp_path).version == "1.2.3"
    for tool in ("conda", "venv", "uv"):
        _, install = provision._build_commands(
            provision.BasePython("3.12", tool), tmp_path, "example"
        )
        assert str(runtime.env_python(tmp_path, conda=tool == "conda")) in install
    (tmp_path / "python.exe").touch()
    assert runtime.env_python(tmp_path) == tmp_path / "python.exe"
    (tmp_path / "Scripts").mkdir()
    (tmp_path / "Scripts/python.exe").touch()
    assert runtime.env_python(tmp_path) == tmp_path / "Scripts/python.exe"


def test_windows_paths_keep_native_spelling_and_reject_command_metacharacters(monkeypatch):
    """Use the Windows path implementation even when the test process runs on Linux."""
    from pathlib import PurePosixPath, PureWindowsPath

    from chemrefine import config

    directory = PureWindowsPath(r"C:\Users\Researcher One\Lab Études\Water study")
    assert str(Config._reject_shell_metacharacters(directory)) == str(directory)
    with pytest.raises(ValueError, match="SLURM"):
        Config._reject_shell_metacharacters(PurePosixPath(r"/tmp/results\literal"))
    with pytest.raises(ValueError, match="SLURM"):
        Config._reject_shell_metacharacters(directory / "unsafe$parent")
    binaries = {"engine": r"C:\Program Files\Calculations\Calculate.exe"}
    monkeypatch.setattr(config, "Path", PureWindowsPath)
    assert Config._reject_unsafe_executables(binaries) == binaries
    with pytest.raises(ValueError, match="SLURM"):
        Config._reject_unsafe_executables({"engine": r"C:\Apps\unsafe`name\tool.exe"})
    with pytest.raises(ValueError, match="SLURM"):
        config.reject_shell_unsafe(r"calculation\unsafe", what="operation", fix="rename")


def test_desktop_option_paths_reach_the_engine_with_portable_separators(monkeypatch):
    """Windows path options can use drive letters, spaces, and a mixture of separators."""
    from chemrefine import config

    monkeypatch.setattr(config.os, "sep", "\\")
    options = Config._reject_unsafe_executables({"example": "C:/Program Files/Worker.exe"})
    cfg = Config(steps=[StepConfig(step=1, engine="fake")], executables=options)
    monkeypatch.setattr(config.io, "unreachable", lambda _: "test path")
    assert cfg.missing_executables()[0][0] == "example"
    row = StepConfig(
        step=1, engine="fake", options={"model_path": r"C:\Research group\models/checkpoint.dat"}
    )
    assert row.options["model_path"] == "C:/Research group/models/checkpoint.dat"
    assert StepConfig._read_home_in_option_paths({"model_path": None}) == {"model_path": None}


def test_imported_workspace_anchors_relative_paths_after_loading(tmp_path):
    """The real Windows CI case anchors WindowsPath values; Linux still preserves POSIX spelling."""
    from chemrefine.config import load_config

    project = tmp_path / "Chemistry projects" / "H₂ scan"
    project.mkdir(parents=True)
    path = project / "input.yaml"
    path.write_text(
        "template_dir: ./Input files\noutput_dir: ./Run results\nscratch_dir: ./Scratch Data\n"
        "input: ./Molecule Files/water.xyz\nsteps:\n"
        "  - step: 1\n    engine: fake\n    options: {model_path: ./Model files/weights.dat}\n",
        encoding="utf-8",
    )
    cfg = load_config(path)
    project = project.resolve()
    assert cfg.template_dir == project / "Input files"
    assert cfg.output_dir == project / "Run results"
    assert cfg.scratch_dir == project / "Scratch Data"
    assert cfg.input == project / "Molecule Files/water.xyz"
    assert cfg.steps[0].options["model_path"] == (project / "Model files/weights.dat").as_posix()


def test_packaged_backend_source_follows_the_private_runtime(tmp_path, monkeypatch):
    monkeypatch.setenv("CHEMREFINE_PYTHON", sys.executable)
    monkeypatch.setattr(sys, "prefix", str(tmp_path))
    monkeypatch.setattr(provision, "_this_distribution", lambda: None)
    assert provision._direct_url() is None
    folder = tmp_path / "chemrefine-wheel"
    folder.mkdir()
    with pytest.raises(ConfigError, match="Repair"):
        provision._install_target("pyscf")
    wheel = folder / f"chemrefine-{provision.__version__}-py3-none-any.whl"
    wheel.touch()
    (folder / "README.txt").touch()
    assert provision._install_target("pyscf") == [f"chemrefine[pyscf] @ {wheel.as_uri()}"]
    moved = tmp_path / "H₂O moved"
    moved.mkdir()
    folder.rename(moved / folder.name)
    monkeypatch.setattr(sys, "prefix", str(moved))
    assert provision._direct_url() == {"url": (moved / folder.name / wheel.name).as_uri()}

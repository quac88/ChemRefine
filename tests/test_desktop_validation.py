"""Validation uses trusted fixed inputs and never delegates a local check to a provider."""

import importlib
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from chemrefine import desktop_updates
from chemrefine import qualification as q
from chemrefine.engines.pyscf import qualification as molecular
from chemrefine.errors import ConfigError


@pytest.fixture
def app(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
    monkeypatch.setenv("CHEMREFINE_HOME", str(tmp_path / "engines"))
    identity = desktop_updates.Desktop(
        edition="main", target="linux-x86_64", build="2.0.0", revision="b" * 40
    )
    monkeypatch.setattr(desktop_updates, "identity", lambda: identity)
    monkeypatch.setattr(q.subprocess, "run", Mock(side_effect=AssertionError("unexpected command")))
    monkeypatch.setattr(q.runtime, "require_execution", lambda: None)
    return tmp_path


def test_scientific_checks_run_without_engines(app, monkeypatch):
    assert [item["count"] for item in q.suites()] == [8, 16, 3]
    report = q.run("core", print)
    assert report["passed"] and len(report["cases"]) == 8
    stored = json.loads(Path(report["path"]).read_bytes())
    assert "path" not in stored
    assert all(row["absolute_error"] <= row["tolerance"] for row in stored["cases"])
    assert stored["edition"] == "main"
    assert stored["reference_sha256"] == q.run("core", print)["reference_sha256"]
    with pytest.raises(ConfigError):
        q.run("unknown", print)
    monkeypatch.setattr(q.roles, "review", lambda *_: {"ready": False})
    with pytest.raises(ConfigError, match="scientific review"):
        q.run("core", print)


def test_missing_invalid_and_mismatched_numeric_values_fail():
    spec = {"a": ("test", "Eh", 0.0, 1e-6)}
    for value in ({"a": float("nan")}, {"a": float("inf")}, {"a": False}, {}, {"a": 1, "b": 2}):
        with pytest.raises(ConfigError):
            q._compare(spec, value)
    assert not q._compare(spec, {"a": 0.0005})[0]["passed"]
    assert q._compare(spec, {"a": 1e-6})[0]["passed"]


def test_qualify_commands_are_local_and_do_not_copy_service_environment(app, monkeypatch):
    exe = app / "python"
    exe.touch()
    monkeypatch.setattr(q, "backend_env_python", lambda _: exe)
    monkeypatch.setenv("IBM_CLOUD_API_KEY", "only-the-test")
    monkeypatch.setenv("SSH_AUTH_SOCK", "unused")
    monkeypatch.setenv("SBATCH_PARTITION", "unused")
    calls = []

    def run(argv, **kw):
        calls.append(argv)
        assert not {"SSH_AUTH_SOCK", "IBM_CLOUD_API_KEY", "SBATCH_PARTITION"} & kw["env"].keys()
        if "-m" in argv:
            assert argv[-5:] == ["chemrefine", "run", "input.yaml", "--compute", "here"]
            dir = kw["cwd"] / "outputs"
            dir.mkdir()
            (dir / "steps.csv").write_text(
                "Step,Energy type,Energy (Hartree)\n1,electronic,-76.27200096169335\n"
            )
            output = b""
        else:
            assert argv[0] == str(exe)
            compile(argv[4], "<probe>", "exec")
            module = importlib.import_module(argv[5])
            values = {k: item[2] for k, item in module.REFERENCE.items()}
            output = json.dumps({"measurements": values, "version": "unit-test"}).encode()
        return SimpleNamespace(returncode=0, stdout=output)

    monkeypatch.setattr(q.subprocess, "run", run)
    water = q.run("pyscf", print)
    quantum = q.run("qiskit", print)
    assert len(calls) == 3 and water["passed"] and quantum["passed"]
    assert "input_sha256" in water and "input_sha256" not in quantum
    assert len(water["cases"]) == 16 and len(quantum["cases"]) == 3
    monkeypatch.setattr(q.subprocess, "run", Mock(return_value=SimpleNamespace(returncode=1)))
    with pytest.raises(ConfigError, match="Local calculation"):
        q._process([], app)


def test_wrong_water_energy_row_rejected(app, monkeypatch):
    (app / "outputs").mkdir()
    (app / "outputs/steps.csv").write_text("Step,Energy type,Energy (Hartree)\n1,other,-1\n")
    monkeypatch.setattr(q, "_process", lambda *a: None)
    with pytest.raises(ConfigError, match="electronic"):
        q._water(app)


def test_numerical_minimum_gradient_and_failure_checks(monkeypatch):
    molecules = []

    def build(**kwargs):
        molecules.append(kwargs)
        return kwargs["positions_angstrom"][-1, 2]

    def run(r, **kwargs):
        assert kwargs["method"] == "hf" and kwargs["nthreads"] == 1 and not kwargs["want_gpu"]
        return (r - 0.72) ** 2, [[0.0, 0.0, 0.2], [0.0, 0.0, -0.2]], {"converged": True}, None

    monkeypatch.setattr(molecular._runtime, "build_mol", build)
    monkeypatch.setattr(molecular._runtime, "run_dft", run)
    water = {
        key: val[2]
        for key, val in molecular.REFERENCE.items()
        if key.startswith("water_") or key in ("bend", "symmetric", "asymmetric")
    }
    monkeypatch.setattr(molecular, "_optimize_water", lambda: water)
    data = molecular.measure()
    assert data.keys() == molecular.REFERENCE.keys()
    assert data["optimized"] == pytest.approx(0.72)
    assert data["stretch"] > 0 and data["balance"] == 0
    assert any(mol["multiplicity"] == 2 and mol["symbols"] == ["H"] for mol in molecules)
    monkeypatch.setattr(
        molecular._runtime, "run_dft", lambda *a, **kw: (1.0, [], {"converged": False}, None)
    )
    with pytest.raises(ConfigError, match="converge"):
        molecular.measure()
    monkeypatch.setattr(molecular, "_hf", lambda *a, **kw: (1.0, []))
    with pytest.raises(ConfigError, match="minimum"):
        molecular.measure()


def test_live_tiny_single_thread_reference():
    pytest.importorskip("pyscf")
    values = molecular.measure()
    comparisons = q._compare(molecular.REFERENCE, values)
    assert all(row["passed"] for row in comparisons), comparisons


def test_water_gradient_units_and_unstable_modes(monkeypatch):
    import numpy as np
    from scipy import optimize

    xyz = np.array([0.76, 0.6])
    monkeypatch.setattr(molecular._runtime, "build_mol", lambda **kw: kw)
    hess = Mock()
    hf = SimpleNamespace(Hessian=lambda: SimpleNamespace(kernel=hess))

    def fake(mol, **kwargs):
        assert mol["symbols"] == ["O", "H", "H"] and mol["multiplicity"] == 1
        return -75.0, [[0, 0, 0], [0, 1, 2], [0, -1, 2]], {"converged": True}, hf

    monkeypatch.setattr(molecular._runtime, "run_dft", fake)
    _, gradient, _ = molecular._single_point(xyz)
    assert np.allclose(gradient * molecular.BOHR_TO_ANGSTROM, [2, 4])

    def solve(objective, *a, **kw):
        assert objective(xyz)[0] == -75.0
        return SimpleNamespace(x=xyz, success=True)

    monkeypatch.setattr(optimize, "minimize", solve)
    hess.return_value = (
        np.diag([0.0] * 6 + [1.0, 2.0, 3.0]).reshape(3, 3, 3, 3).transpose(0, 2, 1, 3)
    )
    result = molecular._optimize_water()
    assert 0 < result["bend"] < result["symmetric"] < result["asymmetric"]
    hess.return_value = np.zeros((3, 3, 3, 3))
    with pytest.raises(ConfigError, match="curvature"):
        molecular._optimize_water()
    monkeypatch.setattr(optimize, "minimize", Mock(return_value=SimpleNamespace(success=False)))
    with pytest.raises(ConfigError, match="optimization failed"):
        molecular._optimize_water()
    monkeypatch.setattr(
        molecular._runtime, "run_dft", lambda *a, **kw: (-1.0, [], {"converged": False}, None)
    )
    with pytest.raises(ConfigError, match="did not converge"):
        molecular._single_point(xyz)

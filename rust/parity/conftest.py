"""Isolate the native comparison job from provisioned engines and real schedulers."""

import pytest
import replay

from chemrefine import slurm


@pytest.fixture(autouse=True)
def offline(tmp_path, monkeypatch):
    """Only ReplaySubmitter can accept work, using recorded outputs."""
    monkeypatch.setenv("CHEMREFINE_HOME", str(tmp_path / "backends"))
    monkeypatch.setenv("CUDA_VISIBLE_DEVICES", "")
    monkeypatch.setattr("chemrefine.slurm.dispatch.sbatch_available", lambda **kw: False)
    monkeypatch.setattr("chemrefine.engines._execution.run_batch", replay.forbid_run_batch)

    def forbidden(*args, **kwargs):
        pytest.fail("a comparison attempted to submit a real job")

    monkeypatch.setattr(slurm, "submit", forbidden)
    monkeypatch.setattr(slurm, "submit_array", forbidden)

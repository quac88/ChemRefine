"""Cloud previews, local snapshots and refusal paths with no provider or engine jobs."""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest
import yaml

from chemrefine import cloud_plan as cloud
from chemrefine.compute import CloudProfile
from chemrefine.errors import ConfigError
from chemrefine.workflows import copy_workflow


@pytest.fixture
def profile() -> CloudProfile:
    """A half-hour plus the extra ten minutes at one dollar per worker-hour."""
    return CloudProfile(
        name="lab",
        kind="elastic",
        provider="aws",
        region="us-east-1",
        cpus=4,
        memory_gb=32,
        max_workers=4,
        max_minutes=30,
        hourly_usd=1,
        budget_usd=3,
        image_id="ami-example",
    )


@pytest.fixture
def private(tmp_path: Path) -> Path:
    """The caller owns this empty directory before any workflow is staged."""
    dest = tmp_path / "staged"
    dest.mkdir(mode=0o700)
    return dest


def _workflow(folder: Path, seed: str = "seed.xyz", **kwargs) -> Path:
    """Prepare one minimal independent, inline workflow."""
    folder.mkdir(parents=True)
    raw = {"input": seed, "steps": [{"step": 1, "engine": "fake"}], **kwargs}
    (folder / "input.yaml").write_text(yaml.safe_dump(raw), encoding="utf-8")
    if seed == "seed.xyz":
        (folder / seed).write_text("1\nhydrogen\nH 0 0 0\n", encoding="utf-8")
    return folder


def test_staged_copy_is_reviewed_material(tmp_path: Path, profile: CloudProfile, private: Path):
    """A real example has relative inputs and a worker-local executable after staging."""
    source = tmp_path / "source"
    copy_workflow("transition-state", source)
    before = (source / "input.yaml").read_bytes()
    planned = cloud.plan(profile, source, 1)
    assert planned == json.loads(json.dumps(planned))
    assert planned["sources"] == ["."]
    assert planned["workers"] == planned["workflows"] == 1
    assert planned["estimated_usd"] == 0.67
    assert planned["grace_minutes"] == 10
    assert re.fullmatch("[0-9a-f]{64}", planned["digest"])
    assert any("/scratch" in line for line in planned["normalizations"])
    assert any("worker PATH" in line for line in planned["normalizations"])
    cloud.stage(profile, source, 1, private, planned["digest"])
    staged = private / "000000"
    assert planned["files"] == sorted(
        path.relative_to(staged).as_posix() for path in staged.rglob("*") if path.is_file()
    )
    assert planned["bytes"] == sum((staged / name).stat().st_size for name in planned["files"])
    for name in planned["files"]:
        if name != "input.yaml":
            assert (staged / name).read_bytes() == (source / name).read_bytes()
    config = yaml.safe_load((staged / "input.yaml").read_text())
    assert config["dispatch"] == "local"
    assert config["max_cores"] == 4
    assert config["max_gpus"] == 0
    assert config["output_dir"] == "./outputs"
    assert config["executables"] == {"orca": "orca"}
    assert "scratch_dir" not in config
    assert (source / "input.yaml").read_bytes() == before


def test_batch_order_and_concurrency(tmp_path: Path, profile: CloudProfile, private: Path):
    """Independent workflows with identical settings share validation and keep their own seeds."""
    source = tmp_path / "batch"
    for name in ("z", "a"):
        folder = _workflow(source / name, max_cores=2, max_gpus=0, scratch_dir="scratch")
        (folder / "seed.xyz").write_text(f"1\n{name}\nH 0 0 0\n", encoding="utf-8")
    choices = cloud.plan(profile, source, 2)
    assert choices["sources"] == ["a", "z"]
    assert choices["estimated_usd"] == 1.34
    assert choices["files"] == ["a/input.yaml", "a/seed.xyz", "z/input.yaml", "z/seed.xyz"]
    assert cloud.plan(profile, source, 1)["digest"] != choices["digest"]
    cloud.stage(profile, source, 2, private, choices["digest"])
    for index, name in enumerate(("a", "z")):
        staged = private / f"{index:06d}"
        assert (staged / "seed.xyz").read_text().splitlines()[1] == name
        assert yaml.safe_load((staged / "input.yaml").read_text())["max_cores"] == 2


def test_changed_approval_is_never_published(tmp_path: Path, profile: CloudProfile, private: Path):
    """The exact worker image and seed are bound to the preview."""
    source = _workflow(tmp_path / "inputs")
    approval = cloud.plan(profile, source, 1)["digest"]
    changed = profile.model_copy(update={"image_id": "ami-other"})
    with pytest.raises(ConfigError, match="plan changed"):
        cloud.stage(changed, source, 1, private, approval)
    (source / "seed.xyz").write_text("1\nnew\nH 0 0 0\n", encoding="utf-8")
    with pytest.raises(ConfigError, match="plan changed"):
        cloud.stage(profile, source, 1, private, approval)
    assert not list(private.iterdir())


def test_stage_checks_written_bytes(
    tmp_path: Path, profile: CloudProfile, private: Path, monkeypatch
):
    """A damaged staged seed must not inherit the original folder's approval."""
    source = _workflow(tmp_path / "inputs")
    digest = cloud.plan(profile, source, 1)["digest"]
    monkeypatch.setattr(Path, "read_bytes", lambda path: b"changed")
    with pytest.raises(ConfigError, match="during staging"):
        cloud.stage(profile, source, 1, private, digest)
    assert not list(private.iterdir())


def test_only_empty_private_staging(tmp_path: Path, profile: CloudProfile, private: Path):
    """Do not publish to a shared folder, or overwrite a previously staged job."""
    source = _workflow(tmp_path / "inputs")
    digest = cloud.plan(profile, source, 1)["digest"]
    private.chmod(0o755)
    with pytest.raises(ConfigError, match="private directory"):
        cloud.stage(profile, source, 1, private, digest)
    private.chmod(0o700)
    (private / "keep").touch()
    with pytest.raises(ConfigError, match="private directory"):
        cloud.stage(profile, source, 1, private, digest)
    assert (private / "keep").is_file()


@pytest.mark.parametrize("workers", [True, 0, -1, 1.5, 5])
def test_worker_count(tmp_path: Path, profile: CloudProfile, workers):
    with pytest.raises(ConfigError, match="Worker count"):
        cloud.plan(profile, tmp_path, workers)


def test_one_workflow_per_worker_and_budget(tmp_path: Path, profile: CloudProfile):
    source = _workflow(tmp_path / "inputs")
    with pytest.raises(ConfigError, match="one workflow per worker"):
        cloud.plan(profile, source, 2)
    small = profile.model_copy(update={"budget_usd": 0.66})
    with pytest.raises(ConfigError, match="cleanup exceeds"):
        cloud.plan(small, source, 1)


@pytest.mark.parametrize(
    ("settings", "reason"),
    [
        ({"dispatch": "slurm"}, "dispatch"),
        ({"output_dir": "../results"}, "output_dir"),
        ({"template_dir": "."}, "template_dir"),
        ({"scratch_dir": "/home/other"}, "scratch_dir"),
        ({"slurm_template": "../header"}, "Template and header"),
        ({"seed": "/home/private.csv"}, "relative regular"),
        ({"seed": "credentials.pem"}, "relative regular"),
        ({"seed": "templates/missing.xyz"}, "declared seed"),
        (
            {"steps": [{"step": 1, "engine": "fake", "options": {"model_path": "model.pkl"}}]},
            "external",
        ),
        (
            {"steps": [{"step": 1, "engine": "fake", "options": {"extra": {"d": ["../secret"]}}}]},
            "external",
        ),
        ({"steps": [{"step": 1, "engine": "pyscf", "operation": "bad"}]}, "Invalid cloud workflow"),
        ({"steps": [{"step": 1, "engine": "orca"}]}, "every required template"),
        ({"executables": {"other": "run"}}, "declared engine"),
        (
            {"steps": [{"step": 1, "engine": "orca"}], "executables": {"orca": "/opt/other"}},
            "bare executable",
        ),
    ],
)
def test_invalid_layout_rejected(tmp_path: Path, profile: CloudProfile, settings, reason):
    with pytest.raises(ConfigError, match=reason):
        cloud.plan(profile, _workflow(tmp_path / "source", **settings), 1)


@pytest.mark.parametrize(
    "name",
    [
        "outputs",
        ".env",
        "private.pem",
        "templates/token.py",
        "templates/unknown.dat",
        "templates/unrelated.py",
    ],
)
def test_extra_material_never_copied(tmp_path: Path, profile: CloudProfile, name):
    source = _workflow(tmp_path / "source")
    candidate = source / name
    candidate.parent.mkdir(exist_ok=True)
    candidate.touch()
    with pytest.raises(ConfigError):
        cloud.plan(profile, source, 1)


def test_aliases_and_credential_material(tmp_path: Path, profile: CloudProfile):
    source = _workflow(tmp_path / "source")
    (source / "input.yaml").write_text("x: &seed 2\ny: *seed\n", encoding="utf-8")
    with pytest.raises(ConfigError, match="YAML aliases"):
        cloud.plan(profile, source, 1)
    (source / "input.yaml").write_text("api_key: do-not-print\n", encoding="utf-8")
    with pytest.raises(ConfigError, match="credential material") as refusal:
        cloud.plan(profile, source, 1)
    assert "do-not-print" not in str(refusal.value)


def test_linked_files_refused(tmp_path: Path, profile: CloudProfile):
    source = _workflow(tmp_path / "source")
    seed = source / "seed.xyz"
    linked = tmp_path / "linked"
    linked.symlink_to(source, target_is_directory=True)
    with pytest.raises(ConfigError, match="symlinks"):
        cloud.plan(profile, linked, 1)
    outside = seed.rename(tmp_path / "outside.xyz")
    seed.symlink_to(outside)
    with pytest.raises(ConfigError, match="regular files"):
        cloud.plan(profile, source, 1)
    seed.unlink()
    seed.hardlink_to(outside)
    with pytest.raises(ConfigError, match="without links"):
        cloud.plan(profile, source, 1)


def test_sizes_depth_and_count(tmp_path: Path, profile: CloudProfile, monkeypatch):
    source = _workflow(tmp_path / "source")
    with monkeypatch.context() as patch:
        patch.setattr(cloud, "_MAX_TOTAL", 10)
        with pytest.raises(ConfigError, match="size limit"):
            cloud.plan(profile, source, 1)
    copy_workflow("first-run", tmp_path / "second")
    with monkeypatch.context() as patch:
        patch.setattr(cloud, "_MAX_FILES", 4)
        with pytest.raises(ConfigError, match="Too many input"):
            cloud.plan(profile, tmp_path / "second", 1)
    (source / "templates" / ("abc/" * 8)).mkdir(parents=True)
    with pytest.raises(ConfigError, match="too deep"):
        cloud.plan(profile, source, 1)


def test_nested_template_and_default_seed(tmp_path: Path, profile: CloudProfile):
    folder = tmp_path / "source"
    copy_workflow("first-run", folder)
    config = yaml.safe_load((folder / "input.yaml").read_text())
    del config["input"]
    config["executables"]["orca"] = "orca"
    config["steps"][0]["template"] = "inputs/screen.inp"
    (folder / "input.yaml").write_text(yaml.safe_dump(config))
    (folder / "step1.xyz").rename(folder / "templates" / "step1.xyz")
    (folder / "templates" / "inputs").mkdir()
    (folder / "templates" / "screen.inp").rename(folder / "templates" / "inputs" / "screen.inp")
    result = cloud.plan(profile, folder, 1)
    assert "templates/inputs/screen.inp" in result["files"]
    (folder / "templates" / "step1.xyz").write_text("no atoms")
    with pytest.raises(ConfigError, match="atom count"):
        cloud.plan(profile, folder, 1)


def test_csv_seed(tmp_path: Path, profile: CloudProfile):
    source = _workflow(tmp_path / "source", seed="seeds.csv")
    seed = source / "seeds.csv"
    seed.write_text("smiles\nO\n")
    assert "seeds.csv" in cloud.plan(profile, source, 1)["files"]
    seed.write_text("unrelated,table\n1,2\n")
    with pytest.raises(ConfigError, match="SMILES"):
        cloud.plan(profile, source, 1)


def test_memory_and_gpu_fit(tmp_path: Path, profile: CloudProfile):
    folder = tmp_path / "example"
    copy_workflow("host-guest", folder)
    with pytest.raises(ConfigError, match="GPU"):
        cloud.plan(profile, folder, 1)
    gpu = profile.model_copy(update={"accelerator": "A100", "gpus": 1})
    assert "templates/cl.xyz" in cloud.plan(gpu, folder, 1)["files"]
    template = folder / "templates" / "step1.inp"
    template.write_text(template.read_text() + "\n%maxcore 64000\n")
    with pytest.raises(ConfigError, match="memory"):
        cloud.plan(gpu, folder, 1)


@pytest.mark.parametrize(
    ("reference", "reason"),
    [
        ("/tmp/geometry.xyz", "stay inside"),
        ("../../guest.xyz", "stay inside"),
        ("guest.xyz", "referenced geometry"),
    ],
)
def test_external_template_references(tmp_path, profile, reference, reason):
    """Reject external and missing template dependencies before they can be staged."""
    folder = tmp_path / "case"
    copy_workflow("first-run", folder)
    (folder / "templates" / "screen.inp").write_text(f'! XTB\nGUEST "{reference}"\n')
    with pytest.raises(ConfigError, match=reason):
        cloud.plan(profile, folder, 1)


def test_aggregate_file_limit_without_templates(tmp_path, profile, monkeypatch):
    """The batch limit includes files from workflows without template trees."""
    for name in ["one", "two"]:
        _workflow(tmp_path / name)
    monkeypatch.setattr(cloud, "_MAX_FILES", 3)
    with pytest.raises(ConfigError, match="Too many input"):
        cloud.plan(profile, tmp_path, 1)


def test_default_image_only_covers_its_installed_engines(tmp_path: Path, profile: CloudProfile):
    """An unavailable engine still has an offline plan but cannot spend money."""
    cpu = profile.model_copy(update={"image_id": None})
    copy_workflow("first-run", tmp_path / "licensed")
    copy_workflow("pyscf-water", tmp_path / "cpu")
    assert cloud.plan(cpu, tmp_path / "licensed", 1)["image_required"]
    assert not cloud.plan(profile, tmp_path / "licensed", 1)["image_required"]
    result = cloud.plan(cpu, tmp_path / "cpu", 1)
    assert not result["image_required"]
    assert result["engines"] == ["pyscf"]


def test_aliased_system_tempdir_preserves_preview(tmp_path, profile, monkeypatch):
    """macOS exposes its own temporary directory through a /var alias."""
    source = tmp_path.resolve() / "source"
    copy_workflow("pyscf-water", source)
    expected = cloud.plan(profile, source, 1)
    alias = tmp_path / "system-temp"
    alias.symlink_to(tmp_path, target_is_directory=True)
    monkeypatch.setattr(cloud.tempfile, "tempdir", str(alias))
    assert cloud.plan(profile, source, 1) == expected

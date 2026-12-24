"""End-to-end reaction paths with real captured evidence and deliberately permuted atoms."""

from __future__ import annotations

import json
import shutil
import tarfile
from dataclasses import replace
from pathlib import Path

import numpy as np
import pytest
from replay import ReplaySubmitter, extract_case, forbid_run_batch, recording
from test_scientific_assembly import _assembly_binary
from test_scientific_multistep import _evaluation

from chemrefine import cache, ids, io, scientific, step
from chemrefine.config import MaxSample, StepConfig, load_config
from chemrefine.engines import api
from chemrefine.engines.orca import inspect
from chemrefine.engines.orca.output import saddle
from chemrefine.state import JobBatch, PipelineState, StepInputs, Structure

_DATA = Path(__file__).parent / "data"
_BATCH = "chemrefine.engines._execution.run_batch"
_HEADER = "Properties=species:S:1:pos:R:3:atom_id:S:1:atom_map:I:1"
_SADDLES = {"optts", "hfts", "exhausted", "scants"}


def _labels(xyz, order):
    rows = xyz.splitlines()[2:]
    return f"{len(rows)}\n{_HEADER}\n" + "".join(f"{rows[i]} site{i} {i + 1}\n" for i in order)


def _read(archive, root):
    with tarfile.open(_DATA / "scientific" / f"{archive}.tar.xz") as stream:
        stream.extractall(root, filter="data")


def _example(tmp_path, kind, *, gradient=False):
    """Start from the normal YAML, with just a native template and a labeled XYZ."""
    home = tmp_path / "case"
    shutil.copytree(_DATA / "e2e/cases/ts_path", home)
    cfg = load_config(home / "input.yaml")
    folder = tmp_path / "native"
    if kind.startswith("neb"):
        _read("band", folder)
        folder = folder / kind
        xyz = (_DATA / "engines/orca/nebts/step1_0_inp.xyz").read_text()
        rows = xyz.splitlines(keepends=True)
        product = "".join(rows[:7] + rows[8:10] + rows[7:8])
        (cfg.template_dir / "product.xyz").write_text(_labels(product, range(8)))
        xyz = _labels(xyz, range(8))
        template = (
            f"! XTB2 {kind.upper()}\n%pal nprocs 1 end\n%neb\n"
            '  neb_end_xyzfile "product.xyz"\n  nimages 6\nend\n'
        )
    elif kind in _SADDLES:
        _read("saddles", folder)
        folder = folder / kind
        template = (folder / "step1_0.inp").read_text().split("%output")[0]
        # A scan's coordinate indices refer to submitted rows. Preserve that
        # order here. Permute the two independent direct saddle inputs.
        xyz = _labels(
            (folder / "step1_0_inp.xyz").read_text(), (0, 1, 2) if kind == "scants" else (2, 0, 1)
        )
    else:
        _read("irc/" + kind, folder)
        template = (folder / "run.inp").read_text().split("%output")[0]
        xyz = _labels((folder / "seed.xyz").read_text(), (2, 0, 1))
    assert cfg.input is not None
    cfg.input.write_text(xyz)
    (cfg.template_dir / "step1.inp").write_text(template)
    steps = [StepConfig(step=1, engine="orca", sample=MaxSample(method="max", count=1))]
    if gradient:
        (cfg.template_dir / "step2.inp").write_text("! HF STO-3G EnGrad\n")
        steps.append(StepConfig(step=2, engine="orca"))
    return cfg.model_copy(update={"steps": steps}), folder


class _Jobs:
    """Copy only the native evidence. Keep the real parser, scheduling sink and cache."""

    def __init__(self, folder):
        self.folder = folder
        self.calls = []

    def __call__(self, engine, inputs, ctx, *, sink):
        while True:
            for inp, out, sid in inputs.files:
                self.calls.append((ctx.step_cfg.step, sid))
                if ctx.step_cfg.step == 2:
                    rendered = [*inp.read_text().splitlines(), "****END OF INPUT****"]
                    text = "".join(f"| {i}> {line}\n" for i, line in enumerate(rendered, 1))
                    xyz = ids.input_geometry_path(ctx.step_dir, 2, sid)
                    atoms = io.read_xyz_frames(xyz)[0]
                    text += "* Energy+Gradient Calculation *\n" + _evaluation(
                        atoms[::-1], -73.1, gradient=True, charge=0, multiplicity=1
                    )
                    out.write_text(text + "****ORCA TERMINATED NORMALLY****\n")
                    continue
                for file in self.folder.iterdir():
                    if file.suffix == ".inp" or file.name in {"seed.xyz", "step1_0_inp.xyz"}:
                        continue
                    if file.name.startswith("run"):
                        name = out.stem + file.name[3:]
                        text = file.read_text().replace("seed.xyz", out.stem + "_inp.xyz")
                        text = text.replace("run_", out.stem + "_").replace("run.", out.stem + ".")
                        (out.parent / name).write_text(text)
                    elif file.suffix == ".out" and self.folder.name.startswith("neb"):
                        text = file.read_text().replace(
                            "/run/product.xyz", str(ctx.template_dir / "product.xyz")
                        )
                        out.write_text(
                            text.replace(
                                "/run/step1_0_inp.xyz",
                                str(ids.input_geometry_path(ctx.step_dir, 1, sid)),
                            )
                        )
                    else:
                        shutil.copyfile(file, out.parent / file.name)
                if self.folder.name == "exhausted":
                    self.folder = self.folder.parent / "retried"
            follow = api.sweep(inputs, sink)
            if not follow:
                return JobBatch(jobs={})
            inputs = StepInputs(follow)


def _run(tmp_path, monkeypatch, kind, *, gradient=False):
    cfg, folder = _example(tmp_path, kind, gradient=gradient)
    submit = _Jobs(folder)
    monkeypatch.setattr(_BATCH, submit)
    run = scientific.run(cfg)
    monkeypatch.setattr(_BATCH, forbid_run_batch)
    assert scientific.load(cfg).steps == run.steps == scientific.run(cfg).steps
    return cfg, run, submit


def test_complete_scan_to_saddle_and_both_displacements(tmp_path, monkeypatch):
    archive = extract_case(recording("ts_path"), tmp_path / "case")
    cfg = load_config(archive.config_path)
    cfg.input.write_text(_labels(cfg.input.read_text(), range(3)))
    replay = ReplaySubmitter(archive)
    monkeypatch.setattr(_BATCH, replay)
    run = scientific.run(cfg)
    replay.assert_replayed()
    scan, ts, settle = run.steps
    (path,) = scan.paths
    assert path.saddle is None and path.points == scan.evaluations
    assert [e.path_point.target for e in path.points] == list(range(170, 29, -20))
    assert [e.path_point.ordinal for e in path.points] == list(range(1, 9))
    assert path.points[0].path_point.coordinate == pytest.approx(165.893807, abs=1e-4)
    assert all(e.path_point.coordinate_atom_ids == run.frames[0].atom_ids for e in path.points)
    assert scan.selected == (path.points[5],)
    assert ts.selected[0].sampling.imaginary_freqs == ((6, -1426.16),)
    assert settle.selected[0].sampling.resolved_from == "0-5_m6_pos"
    for stage in run.steps:
        for value in stage.evaluations:
            assert value.atom_ids == run.frames[0].atom_ids
            assert value.inventory.parent_id == "0"
    assert (
        json.loads((cfg.output_dir / "scientific.json").read_text())["version"]
        == "chemrefine.scientific/5"
    )
    assert tuple(run.as_state().structures[0].atoms.arrays["atom_map"]) == (1, 2, 3)
    monkeypatch.setattr(_BATCH, forbid_run_batch)
    assert scientific.load(cfg).steps == run.steps
    # A valid surviving maximum cannot repair a missing rejected point.
    log = cfg.step_dir(cfg.steps[0]) / "0/step1_0.out"
    log.write_text(log.read_text().replace("RELAXED SURFACE SCAN STEP", "OMITTED", 1))
    with pytest.raises(ValueError):
        scientific.load(cfg)


@pytest.mark.parametrize("kind", ["optts", "hfts", "exhausted", "scants", "neb-ts"])
def test_saddle_is_separate_from_initial_search_and_survives_retries(tmp_path, monkeypatch, kind):
    cfg, run, submit = _run(tmp_path, monkeypatch, kind, gradient=True)
    search, gradient = run.steps
    (path,) = search.paths
    (winner,) = search.evaluations
    assert winner == path.saddle and winner.structure_id == "0"
    assert winner.path_point.branch == "saddle"
    assert len(path.points) == {"scants": 7, "neb-ts": 8}.get(kind, 0)
    assert len(submit.calls) == (3 if kind == "exhausted" else 2)
    if kind == "scants":
        assert winner.path_point.ordinal == 6
        assert winner.energy_hartree != path.points[5].energy_hartree
    if kind == "neb-ts":
        stored = cache.load(cfg.step_dir(cfg.steps[0]))
        assert stored.operation == "verified-path/opt_sp"
        assert winner.path_point.ordinal == 4
        assert winner.energy_hartree == pytest.approx(-7.33223897965, abs=1e-10)
        assert winner.forces_ev_per_a is None
    assert winner.atom_ids == tuple(f"site{i}" for i in range(len(winner.atom_ids)))
    assert all(image.atom_ids == winner.atom_ids for image in path.points)
    assert gradient.selected[0].atom_ids == winner.atom_ids[::-1]
    assert gradient.selected[0].source_rows == winner.source_rows[::-1]
    assert tuple(run.as_state().structures[0].atoms.arrays["atom_id"]) == winner.atom_ids[::-1]


@pytest.mark.parametrize(
    "kind", ["neb", "neb-ci", "standalone", "combined", "forward", "backward", "hf"]
)
def test_ordered_paths_survive_selection_downstream_reordering_and_relocation(
    tmp_path, monkeypatch, kind, caplog
):
    cfg, run, submit = _run(tmp_path, monkeypatch, kind, gradient=True)
    stage, gradient = run.steps
    (path,) = stage.paths
    assert "no reader of its own" not in caplog.text
    assert stage.evaluations == path.points and path.saddle is None
    (selected,) = stage.selected
    assert selected == max(reversed(path.points), key=lambda e: e.energy_hartree)
    assert submit.calls == [(1, "0"), (2, selected.structure_id)]
    assert gradient.selected[0].atom_ids == selected.atom_ids[::-1]
    assert gradient.selected[0].source_rows == selected.source_rows[::-1]
    assert gradient.selected[0].inventory.parent_id == "0"
    assert path.sidecars and path.input_id == "0"
    for image in path.points:
        assert image.atom_ids == tuple(f"site{i}" for i in range(len(image.atom_ids)))
        assert image.inventory.parent_id == "0"
        assert image.inventory.root_id == "0"
    if kind.startswith("neb"):
        assert len(path.points) == 8
        markers = [
            (e.path_point.ordinal, e.path_point.marker) for e in path.points if e.path_point.marker
        ]
        assert markers == ([(3, "HEI")] if kind == "neb" else [(4, "CI")])
        assert [e.path_point.ordinal for e in path.points] == list(range(8))
        assert all(e.path_point.unit == "angstrom" for e in path.points)
    else:
        branches = [e.path_point.branch for e in path.points]
        assert branches.count("origin") == 1
        assert all(e.path_point.metric == "cartesian" for e in path.points)
        if kind in {"forward", "backward"}:
            assert branches[0] == "origin" and set(branches[1:]) == {kind}
        else:
            assert (branches[0], branches[-1]) == ("backward", "forward")
        if kind == "combined":
            assert len(branches) == 60 and branches[24] == "origin"
    # A final-frame reader cannot accept a cache containing a whole path.
    first = cfg.steps[0]
    original = PipelineState(tuple(Structure(f.structure_id, f.as_atoms()) for f in run.frames))
    engine = api.get_engine("orca")
    ctx = step.build_context(cfg, first, original, engine)
    stored = cache.load(ctx.step_dir)
    assert stored.fingerprint != step.derive_step_key(ctx, first, engine).fingerprint
    new = tmp_path / "moved"
    cfg.output_dir.parent.rename(new)
    moved = cfg.model_copy(
        update={
            "input": new / cfg.input.name,
            "output_dir": new / "outputs",
            "template_dir": new / "templates",
        }
    )
    before = {p: p.stat().st_mtime_ns for p in new.rglob("*")}
    assert scientific.load(moved).steps == run.steps
    assert before == {p: p.stat().st_mtime_ns for p in new.rglob("*")}


def test_direct_opt_ts_freq_without_displacements_preserves_final_spectrum(tmp_path, monkeypatch):
    archive = extract_case(recording("ts_path"), tmp_path / "case")
    cfg = load_config(archive.config_path)
    cfg.input.write_text(_labels(cfg.input.read_text(), range(3)))
    second = cfg.steps[1].model_copy(update={"nms": False})
    cfg = cfg.model_copy(update={"steps": [cfg.steps[0], second]})
    submit = ReplaySubmitter(archive)
    monkeypatch.setattr(_BATCH, submit)
    run = scientific.run(cfg)
    assert run.steps[-1].kind == "optts"
    (saddle_point,) = run.selected
    assert saddle_point.path_point.imaginary_freqs == ((6, -1426.16),)
    assert run.steps[-1].paths[0].saddle == saddle_point
    (result,) = run.as_state().structures
    assert result.parent_id == "0" and result.id == "0-5"
    assert result.frequencies is not None
    assert result.frequencies[6] == -1426.16 and result.imaginary_freqs == {6: -1426.16}
    assert result.gibbs_hartree == saddle_point.path_point.gibbs_hartree
    assert result.converged is True
    assert scientific.load(cfg).steps == run.steps


def test_scan_reload_ignores_last_bit_differences_in_derived_angles(tmp_path, monkeypatch):
    """Reproduce the difference between two NumPy builds on the 70-degree scan point."""
    from ase import Atoms

    archive = extract_case(recording("ts_path"), tmp_path / "case")
    cfg = load_config(archive.config_path)
    cfg = cfg.model_copy(update={"steps": cfg.steps[:1]})
    monkeypatch.setattr(_BATCH, ReplaySubmitter(archive))
    run = scientific.run(cfg)
    angle = Atoms.get_angle

    def next_angle(*args, **kwargs):
        return np.nextafter(angle(*args, **kwargs), np.inf)

    monkeypatch.setattr(Atoms, "get_angle", next_angle)
    monkeypatch.setattr(_BATCH, forbid_run_batch)
    assert scientific.load(cfg).steps == run.steps
    assert scientific.run(cfg).steps == run.steps


@pytest.mark.parametrize(
    "what,reason",
    [
        ("rename", "missing or changed"),
        ("wrong-extension", "existing product"),
        ("many", "exactly one"),
        ("charge", "same charge"),
        ("elements", "identical elements"),
        ("labels", "Product atom IDs"),
        ("maps", "atom maps disagree"),
        ("extra-column", "coordinates first"),
    ],
)
def test_band_endpoint_errors_never_dispatch(tmp_path, monkeypatch, what, reason):
    cfg, _ = _example(tmp_path, "neb")
    product = cfg.template_dir / "product.xyz"
    template = cfg.template_dir / "step1.inp"
    data = product.read_text()
    if what == "rename":
        product.unlink()
    elif what == "wrong-extension":
        template.write_text(template.read_text().replace("product.xyz", "product.dat"))
        product.rename(product.with_suffix(".dat"))
    elif what == "many":
        product.write_text(data * 2)
    elif what == "charge":
        product.write_text(io.plain_xyz_text(io.read_xyz_frames(product)[0], comment="1 2"))
    elif what == "elements":
        product.write_text(data.replace("C ", "O ", 1))
    elif what == "labels":
        product.write_text(data.replace("site3", "wrong"))
    elif what == "maps":
        product.write_text(data.replace("site3 4", "site3 99"))
    else:
        product.write_text(
            "8\nProperties=atom_id:S:1:species:S:1:pos:R:3\n"
            + "".join(
                f"{i} {' '.join(line.split()[:4])}\n"
                for i, line in enumerate(data.splitlines()[2:])
            )
        )
    monkeypatch.setattr(_BATCH, forbid_run_batch)
    with pytest.raises(ValueError, match=reason):
        scientific.run(cfg)
    assert not (cfg.output_dir / "scientific.json").exists()


def test_invalid_coordinate_and_later_endpoint_are_preflighted(tmp_path, monkeypatch):
    cfg, _ = _example(tmp_path, "scants", gradient=True)
    monkeypatch.setattr(_BATCH, forbid_run_batch)
    first = cfg.template_dir / "step1.inp"
    source = first.read_text()
    first.write_text(source.replace("0 1 2", "0 1 9"))
    with pytest.raises(ValueError, match="outside"):
        scientific.run(cfg)
    first.write_text(source)
    (cfg.template_dir / "step2.inp").write_text(
        '! XTB2 NEB\n%neb neb_end_xyzfile "product.xyz" end\n'
    )
    product = cfg.template_dir / "product.xyz"
    product.write_text(cfg.input.read_text() * 2)
    with pytest.raises(ValueError, match="exactly one"):
        scientific.run(cfg)
    assert not (cfg.output_dir / "scientific.json").exists()


@pytest.mark.parametrize(
    "template",
    [
        "! XTB2 NEB\n%neb nimages 3 end",
        '! NEB\n%neb neb_end_xyzfile "a.xyz" end',
        '! XTB2 NEB PAL2\n%pal nprocs 2 end\n%neb neb_end_xyzfile "a.xyz" end',
        '! XTB2 NEB-IDPP\n%neb neb_end_xyzfile "a.xyz" end',
        '! XTB2 NEB\n%neb neb_end_xyzfile "a.xyz" end\n%output JSONPropFile false end',
        "! XTB1 OptTS",
        "! HF OptTS NumFreq",
        "! XTB2 OptTS\n%geom InHess Read end",
        "! XTB2 OptTS\n* xyzfile 0 1 other.xyz",
    ],
)
def test_unsupported_path_requests(template):
    with pytest.raises(ValueError):
        inspect.path_kind(template)


@pytest.mark.parametrize(
    "kind,reader,reason",
    [
        ("optts", saddle.verify_saddle, "matching OptTS"),
        ("scants", saddle.verify_scan_ts, "matching ScanTS"),
        ("exhausted", saddle.saddle_restart, "matching electronic state"),
    ],
)
def test_saddle_state_mismatch(tmp_path, kind, reader, reason):
    _, folder = _example(tmp_path, kind)
    with pytest.raises(ValueError, match=reason):
        reader(
            rendered=(folder / "step1_0.inp").read_text(),
            text=(folder / "step1_0.out").read_text(),
            submitted=io.read_xyz_frames(folder / "step1_0_inp.xyz")[0],
            charge=1,
            multiplicity=2,
        )


@pytest.mark.parametrize(
    "kind,old,new,reason",
    [
        ("optts", "Following TS mode number", "Ignored mode", "mode following"),
        (
            "optts",
            "THE OPTIMIZATION HAS CONVERGED",
            "The optimization has not yet converged",
            "Unconverged",
        ),
        (
            "scants",
            "Choosing refined structure of point 6",
            "Choosing refined structure of point 5",
            "maximum",
        ),
    ],
)
def test_changed_saddle_proof(tmp_path, kind, old, new, reason):
    _, folder = _example(tmp_path, kind)
    text = (folder / "step1_0.out").read_text()
    assert old in text
    reader = saddle.verify_scan_ts if kind == "scants" else saddle.verify_saddle
    with pytest.raises(ValueError, match=reason):
        reader(
            rendered=(folder / "step1_0.inp").read_text(),
            text=text.replace(old, new, 1),
            submitted=io.read_xyz_frames(folder / "step1_0_inp.xyz")[0],
            charge=0,
            multiplicity=1,
        )


def test_saddle_frequency_test_is_independent_of_search_convergence(tmp_path, monkeypatch):
    from chemrefine.engines.orca.output import vibrations

    _, folder = _example(tmp_path, "combined")
    original = vibrations.evaluate_cycles

    def drop_imaginary(*args, **kwargs):
        atoms, result, rows = original(*args, **kwargs)
        return atoms, replace(result, imaginary_freqs={}), rows

    monkeypatch.setattr(vibrations, "evaluate_cycles", drop_imaginary)
    with pytest.raises(ValueError, match="exactly one imaginary"):
        saddle.verify_saddle(
            rendered=(folder / "run.inp").read_text(),
            text=(folder / "run.out").read_text(),
            submitted=io.read_xyz_frames(folder / "seed.xyz")[0],
            charge=0,
            multiplicity=1,
        )


def test_empty_verified_reader_cannot_become_one_fallback_energy(tmp_path, monkeypatch):
    from chemrefine.engines.orca.output import band

    cfg, folder = _example(tmp_path, "neb")
    monkeypatch.setattr(_BATCH, _Jobs(folder))
    monkeypatch.setattr(band, "verify_band", lambda **kwargs: api.NativePath(points=()))
    with pytest.raises(ValueError, match="No verified path"):
        scientific.run(cfg)


@pytest.mark.parametrize("damage", ["band", "cache", "product", "hessian", "irc", "record"])
def test_reopen_checks_filtered_and_supporting_evidence(tmp_path, monkeypatch, damage):
    kind = "standalone" if damage in {"irc", "hessian"} else "neb"
    cfg, _, _ = _run(tmp_path, monkeypatch, kind)
    directory = cfg.step_dir(cfg.steps[0])
    if damage == "cache":
        file = directory / "_cache/step.json"
        saved = json.loads(file.read_bytes())
        saved["structures"][0]["energy_hartree"] -= 0.1
        file.write_text(json.dumps(saved))
    elif damage == "product":
        file = cfg.template_dir / "product.xyz"
        file.write_text(file.read_text() + "\n")
    elif damage == "record":
        file = cfg.output_dir / "scientific.json"
        saved = json.loads(file.read_bytes())
        saved["steps"][0]["evaluations"][0]["path_point"]["ordinal"] = 99
        file.write_text(json.dumps(saved))
    else:
        suffix = {"band": "_MEP_trj.xyz", "irc": "_IRC_B_trj.xyz", "hessian": ".hess"}[damage]
        file = directory / "0" / ("step1_0" + suffix)
        # Even a numeric-preserving change of bytes invalidates the recorded evidence.
        file.write_bytes(file.read_bytes().replace(b" ", b"  ", 1))
    for action in (scientific.load, scientific.run):
        with pytest.raises(ValueError):
            action(cfg)


@pytest.mark.integration
@pytest.mark.parametrize("kind", ["neb-ci", "neb-ts", "optts", "scants", "combined", "standalone"])
def test_live_native_paths(tmp_path, kind):
    binary = _assembly_binary()
    cfg, _ = _example(tmp_path, kind)
    if kind.startswith("neb"):
        # Both ordinary endpoints are already in the requested common row order.
        product = cfg.template_dir / "product.xyz"
        (atoms,) = io.read_xyz_frames(product)
        product.write_text(io.plain_xyz_text(atoms, comment="0 1"))
    cfg = cfg.model_copy(update={"dispatch": "local", "executables": {"orca": binary}})
    run = scientific.run(cfg)
    (path,) = run.steps[0].paths
    for result in (*path.points, *run.selected):
        assert set(result.atom_ids) == set(run.frames[0].atom_ids)
        assert (
            tuple(run.frames[0].atom_ids[i] for i in result.source_rows if i is not None)
            == result.atom_ids
        )
    assert bool(path.saddle) == (kind in {"optts", "scants", "neb-ts"})
    assert scientific.load(cfg).steps == run.steps
    (state,) = run.as_state().structures
    assert tuple(state.atoms.arrays["atom_id"]) == run.selected[0].atom_ids
    np.testing.assert_array_equal(state.atoms.positions, run.selected[0].positions_angstrom)


@pytest.mark.parametrize("labeling", ["original", "missing", "submitted"])
def test_band_after_a_hydrogen_permutation_requires_a_matching_product(
    tmp_path, monkeypatch, labeling
):
    cfg, _ = _example(tmp_path, "neb")
    product = cfg.template_dir / "product.xyz"
    rows = product.read_text().splitlines(keepends=True)
    if labeling == "original":
        rows[4], rows[5] = rows[5], rows[4]
        product.write_text("".join(rows))
    elif labeling == "missing":
        product.write_text(io.plain_xyz_text(io.read_xyz_frames(product)[0], comment="0 1"))
    rows = cfg.input.read_text().splitlines(keepends=True)
    rows[4], rows[5] = rows[5], rows[4]
    cfg.input.write_text("".join(rows))
    (cfg.template_dir / "step1.inp").replace(cfg.template_dir / "step2.inp")
    (cfg.template_dir / "step1.inp").write_text("! HF STO-3G EnGrad\n")
    cfg = cfg.model_copy(update={"steps": [StepConfig(step=i, engine="orca") for i in (1, 2)]})
    dispatched = []

    def submit(engine, inputs, ctx, *, sink):
        dispatched.append(ctx.step_cfg.step)
        if ctx.step_cfg.step == 2:
            assert tuple(ctx.prev_state.structures[0].atoms.arrays["atom_id"]) == tuple(
                f"site{i}" for i in range(8)
            )
            raise RuntimeError("matching product admitted")
        ((inp, out, sid),) = inputs.files
        (atoms,) = io.read_xyz_frames(ids.input_geometry_path(ctx.step_dir, 1, sid))
        lines = [*inp.read_text().splitlines(), "****END OF INPUT****"]
        echo = "".join(f"| {i}> {line}\n" for i, line in enumerate(lines, 1))
        text = _evaluation(
            atoms[[0, 1, 3, 2, 4, 5, 6, 7]], -70.0, gradient=True, charge=0, multiplicity=1
        )
        out.write_text(
            echo + "* Energy+Gradient Calculation *\n" + text + "****ORCA TERMINATED NORMALLY****\n"
        )
        assert not api.sweep(inputs, sink)
        return JobBatch(jobs={})

    monkeypatch.setattr(_BATCH, submit)
    if labeling == "submitted":
        with pytest.raises(RuntimeError, match="matching product admitted"):
            scientific.run(cfg)
        assert dispatched == [1, 2]
    else:
        with pytest.raises(ValueError, match=r"Product atom IDs|explicit product"):
            scientific.run(cfg)
        assert dispatched == [1]


def test_source_charge_annotations_are_historical_even_at_constant_charge(tmp_path, monkeypatch):
    from chemrefine.scientific import workflow

    cfg, folder = _example(tmp_path, "optts", gradient=True)
    (frame,) = scientific.read_frames(cfg.input)
    frame = frame.model_copy(update={"formal_charges": (1, 0, -1), "charge": 0})
    monkeypatch.setattr(workflow, "read_frames", lambda _: (frame,))
    monkeypatch.setattr(_BATCH, _Jobs(folder))
    run = scientific.run(cfg)
    for result in (run, scientific.load(cfg)):
        (final,) = result.as_state().structures
        assert not final.atoms.has("formal_charge")
        assert tuple(final.atoms.arrays["source_formal_charge"]) == tuple(
            (1, 0, -1)[i] for i in result.selected[0].source_rows if i is not None
        )

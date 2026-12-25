"""Bounded analysis helpers for the Sterling Lab publication collection."""

from __future__ import annotations

import csv
import json
import math
import re
from pathlib import Path


def sampling_sets(step_folder, size=None):
    """Read verified decane minima and sample one positive-frequency mode per geometry.

    Use separate parent sets in the 50/50 mixture so a fit cannot see both a
    minimum and its displaced sibling on opposite sides of a random split.
    """
    import numpy as np
    from ase import Atoms

    from chemrefine.engines.orca.output import parse_dft

    dirs = sorted(
        (p for p in Path(step_folder).iterdir() if p.name.isdecimal() and p.is_dir()),
        key=lambda p: int(p.name),
    )
    if size is not None and len(dirs) != size:
        raise ValueError("Unexpected number of decane parents")
    if len(dirs) < 12 or [int(d.name) for d in dirs] != list(range(len(dirs))):
        raise ValueError("Incomplete decane batch")
    rng = np.random.default_rng(42)
    eq = []
    displaced = []
    for d in dirs:
        f = d / f"step1_{d.name}.out"
        obs = parse_dft(f)[0]
        if (
            not obs.terminated_normally
            or obs.converged is False
            or obs.imaginary_freqs
            or obs.frequencies is None
            or len(obs.frequencies) != 90
            or obs.normal_modes is None
        ):
            raise ValueError(
                f"An optimized minimum with all vibrational modes is required: {d.name}"
            )
        atoms = Atoms(obs.symbols, positions=obs.positions)
        if atoms.get_chemical_formula() != "C10H22":
            raise ValueError("Wrong substrate")
        valid = [k for k, v in sorted(obs.frequencies.items()) if v > 0]
        if len(valid) != 90:
            raise ValueError("Inspect zero modes")
        n = int(rng.choice(valid))
        vec = obs.normal_modes[:, :, n]
        sign = rng.choice((-1, 1))
        scale = np.linalg.norm(vec)
        if not math.isfinite(scale) or scale < 1e-8:
            raise ValueError("Unusable mode")
        child = atoms.copy()
        child.positions += sign * 0.15 * vec / scale
        eq.append(atoms)
        displaced.append(child)
    n = len(eq) // 2
    idx = rng.permutation(len(eq))
    return {
        "equilibrium": eq,
        "nms": displaced,
        "mixed": [eq[int(i)] for i in idx[:n]] + [displaced[int(i)] for i in idx[n : n * 2]],
    }


def spin_project(e_bs, e_t, s_bs, s_t):
    """Approximate Yamaguchi projection at identical broken-symmetry geometry."""
    if not 0 <= s_bs < s_t or s_t - s_bs <= 1.0e-5 or abs(s_t - 2) > 0.5:
        raise ValueError("Singlet and triplet spin expectations cannot support projection")
    return e_bs + (e_bs - e_t) * s_bs / (s_t - s_bs)


def cd_curve(transitions, stop=10.0, step=0.002):
    """Energy-domain Gaussian convolution of signed strengths. Area is conserved."""
    width = 0.2 / (2 * math.sqrt(2 * math.log(2)))
    sticks = [(e - 0.40, r) for e, r in transitions]
    if not sticks or any(not math.isfinite(e + r) or e <= 0 for e, r in sticks):
        raise ValueError("Require finite positive excitation energies and signed strengths")
    for n in range(1, int(stop / step) + 1):
        e = step * n
        y = sum(r * math.exp(-0.5 * ((e - x) / width) ** 2) for x, r in sticks) / (
            width * math.sqrt(2 * math.pi)
        )
        yield e, 1239.841984 / e, y


HARTREE_TO_KCAL = 627.509474
HARTREE_TO_EV = 27.211386245988
FACTORS = {
    "kcal/mol": HARTREE_TO_KCAL,
    "eV": HARTREE_TO_EV,
    "V vs SCE": HARTREE_TO_EV,
    "kJ/mol": 2625.49963947919,
    "Eh": 1.0,
    "rank": 1.0,
}


def read_table(path):
    """Keep explicit IDs. Sorted energy order must never determine a pairing."""
    rows = {}
    with path.open(encoding="utf-8-sig", newline="") as f:
        for row in csv.DictReader(f):
            n = int(row["Step"])
            i = row["Conformer"]
            if (
                not re.fullmatch("[0-9]+(?:[-_][a-z0-9]+)*", i)
                or n < 1
                or row["Energy type"] != "electronic"
            ):
                raise ValueError("Expect electronic energies with canonical IDs")
            e = float(row["Energy (Hartree)"])
            if not math.isfinite(e) or i in rows.setdefault(n, {}):
                raise ValueError("Duplicate or non-finite energy")
            rows[n][i] = e
    return rows


def orca_file(folder, cfg, n, i):
    return (
        folder
        / "outputs"
        / ("step" + str(n) + "_" + cfg["steps"][n - 1]["name"])
        / i
        / f"step{n}_{i}.out"
    )


def spin_value(path):
    text = path.read_text(encoding="utf-8", errors="replace")
    hits = re.findall(r"Expectation value of\s+<?S\*\*2>?\s*[:. ]+\s*(\d+\.\d+)", text, re.I)
    if not hits:
        raise ValueError("No measured spin expectation for projection")
    return float(hits[-1])


def measured(key, folder, meta, *, reviewed_mode=None):
    """Read this collection's electronic energies and supported thermochemistry.

    Treat missing terms as missing. Do not turn a Q-Chem reference energy or an
    unverified saddle into a correlated energy or an activation free energy.
    """
    import yaml

    from chemrefine.engines.orca.output import parse_dft

    cfg = yaml.safe_load((folder / "input.yaml").read_text(encoding="utf-8"))
    nsteps = len(cfg["steps"])
    steps = read_table(folder / "outputs" / "steps.csv")
    if nsteps != meta["steps"] or set(steps) != set(range(1, nsteps + 1)):
        raise ValueError("Incomplete step table")
    values = {}
    if "qchem" in meta["engines"]:
        return values, "Inspect raw Q-Chem jobs for the requested method-specific energies."
    for n, rows in steps.items():
        values[f"step{n}_survivors"] = len(rows)
        if len(rows) == 1:
            values[f"e{n}"] = next(iter(rows.values()))

    def job(n, i="0"):
        out = orca_file(folder, cfg, n, i)
        r = parse_dft(out)[0]
        if r.terminated_normally is not True or r.converged is False:
            raise ValueError(f"Unconverged or incomplete ORCA job {n}/{i}")
        if not math.isclose(r.energy_hartree, steps[n][i], abs_tol=1e-7, rel_tol=0):
            raise ValueError(f"Stale output at step {n}/{i}")
        return r

    def minimum_or_ts(r, ts):
        if (
            r.gibbs_hartree is None
            or r.imaginary_freqs is None
            or len(r.imaginary_freqs) != int(ts)
        ):
            raise ValueError("Check thermochemistry and imaginary modes before comparison")
        return r.gibbs_hartree

    case = meta["case"]
    if cfg["steps"][-1]["engine"] == "mlip-train":
        from chemrefine.engines.mlip.train.base import digest_of

        model_folder = folder / "outputs" / "step2_fit" / "train"
        record = json.loads((model_folder / "trained_model.json").read_text(encoding="utf-8"))
        if record["model_path"] not in ("train.model", "train_stagetwo.model"):
            raise ValueError("Unexpected checkpoint name")
        checkpoint = model_folder / record["model_path"]
        if (
            checkpoint.resolve() != checkpoint.absolute()
            or digest_of(checkpoint) != record["model_digest"]
        ):
            raise ValueError("Model file is missing or changed since the fit")
        if record["n_structures"] != len(steps[1]):
            raise ValueError("Model size differs from the label count")
        values["training_dataset_size"] = record["n_structures"]
        values["model"] = checkpoint.name
    elif key == "c1-dma":
        ids = set(steps[2])
        if not ids or any(set(steps[n]) != ids for n in range(3, 9)):
            raise ValueError("Charge ladders must retain all matched conformers")
        for i in sorted(ids):
            for name, n in [("uma", 3), ("dft", 6)]:
                values[f"{name}_red_{i}_eV"] = (steps[n + 1][i] - steps[n][i]) * HARTREE_TO_EV
                values[f"{name}_ox_{i}_eV"] = (steps[n + 2][i] - steps[n + 1][i]) * HARTREE_TO_EV
    elif key == "h3-pyscf":
        for i in range(5):
            datum = json.loads(
                (
                    folder / "outputs" / ("step1_" + cfg["steps"][0]["name"]) / str(i) / "pino.json"
                ).read_text()
            )
            for s, target in [("doublet", 0.75), ("cation_singlet", 0), ("cation_triplet", 2)]:
                if not math.isclose(datum[s]["spin_square"], target, abs_tol=1e-5):
                    raise ValueError("Incorrect spin in PINO output")
            v = steps[1][str(i)]
            if not math.isclose(datum["doublet"]["energy"], v, abs_tol=1e-8, rel_tol=0):
                raise ValueError("Inconsistent PINO sidecar")
            values[f"point{i}"] = v
            for state in ("doublet", "cation_singlet", "cation_triplet"):
                values[f"{state}_{i}_Eh"] = datum[state]["energy"]
                values[f"{state}_{i}_kinetic_Eh"] = datum[state]["kinetic"]
    elif case in ("C3", "J5"):
        if len(steps[nsteps]) != 1:
            raise ValueError("Expected a single spectrum for the selected structure")
        sid = next(iter(steps[nsteps]))
        sticks = spectrum(orca_file(folder, cfg, nsteps, sid), circular=case == "J5")
        if len(sticks) != (10 if case == "J5" else 20):
            raise ValueError("Incomplete ORCA transition table")
        for n, (e, f) in enumerate(sticks, 1):
            values[f"transition_{n}_eV"] = e
            values[f"transition_{n}_strength"] = f
    elif key in ("c6-water", "c6-shells"):
        for i in range(meta["frames"]):
            r = job(1, str(i))
            if len(r.symbols) != (3 if key == "c6-water" else 46 + 3 * i):
                raise ValueError("Unexpected cluster composition or frame order")
            values[f"g{i}"] = minimum_or_ts(r, False)
    elif key == "c4-click":
        valid = []
        for i in steps[3]:
            r = job(3, i)
            g = minimum_or_ts(r, True)
            if r.normal_modes is None:
                continue
            mode = next(iter(r.imaginary_freqs))
            # Phase is arbitrary. Require both intended distances to move in phase.
            rates = []
            for a, b in [(19, 5), (17, 6)]:
                if (r.symbols[a], r.symbols[b]) != ("N", "C"):
                    raise ValueError("Different atom order")
                v = r.positions[a] - r.positions[b]
                u = r.normal_modes[a, :, mode] - r.normal_modes[b, :, mode]
                rates.append(float(v @ u) / math.sqrt(float(v @ v)))
            if min(map(abs, rates)) > 0.05 and rates[0] * rates[1] > 0:
                valid.append(g)
        if not valid:
            raise ValueError("No saddle passed the two C\u2013N mode checks")
        values["saddle"] = min(valid)
    elif key == "c5-double-hybrid":
        e = steps[1]
        if set(e) != {str(i) for i in range(15)}:
            raise ValueError("All 15 conformer IDs required")
        values["rank0"] = 1 + sum(x < e["0"] for x in e.values())
        values["rel0"] = e["0"] - min(e.values())
    elif case in ("J1", "J2", "J3", "J4", "J6") and cfg["steps"][0]["name"] == "geometry":
        lo = job(1)
        hi = job(3 if key == "j6-n2" else 2)
        is_ts = "optts" in (folder / "templates/step1.inp").read_text().lower()
        if reviewed_mode is not None:
            # Kvasovs SI S82 reports one additional persistent mode <50 cm^-1.
            # Inspect the eigenvector before opting in. Do not change ORCA's G.
            extra = (lo.imaginary_freqs or {}).get(reviewed_mode)
            if (
                case != "J6"
                or extra is None
                or not -50 < extra < 0
                or lo.gibbs_hartree is None
                or len(lo.imaginary_freqs) != 1 + int(is_ts)
            ):
                raise ValueError("Expected exactly one extra reviewed sub-50 cm⁻¹ mode in J6")
            if is_ts and not any(f <= -50 for f in lo.imaginary_freqs.values()):
                raise ValueError("The TS needs a distinct reaction mode")
            g = lo.gibbs_hartree
        else:
            g = minimum_or_ts(lo, is_ts)
        if lo.symbols != hi.symbols or abs(lo.positions - hi.positions).max() > 2.0e-5:
            raise ValueError("Single-point and optimized geometries disagree")
        e = hi.energy_hartree
        if case in ("J1", "J2") and nsteps == 3:
            other = job(3)
            if lo.symbols != other.symbols or abs(lo.positions - other.positions).max() > 2.0e-5:
                raise ValueError("Triplet must use the broken-symmetry geometry")
            e = spin_project(
                e,
                other.energy_hartree,
                spin_value(orca_file(folder, cfg, 2, "0")),
                spin_value(orca_file(folder, cfg, 3, "0")),
            )
        # Absolute ORCA thermochemistry already includes electronic spin entropy.
        # Add the spreadsheet's 1 atm -> 1 M term exactly once where specified.
        delta = 0.0
        if case in ("J1", "J2"):
            delta = 0.00301983060470129
        if case == "J6" and key != "j6-n2":
            delta = 0.003019828323620658
        values["composite"] = g - lo.energy_hartree + e + delta
        if reviewed_mode is not None:
            return (
                values,
                (
                    f"Reviewed extra mode {reviewed_mode} ({extra} cm⁻¹)."
                    " Using the reported ORCA G with the S82 exception."
                ),
            )
        if case in ("J3", "J4") and nsteps == 4:
            raw = orca_file(folder, cfg, 4, "0").read_text(encoding="utf-8", errors="replace")
            if "the wavefunction is unstable" in raw:
                if key not in ("j3-concert", "j3-carbene-css"):
                    raise ValueError("Unstable spin solution. Recheck the SCF before comparison.")
                return (
                    values,
                    "Unstable restricted control. Do not report as a physical reaction path.",
                )
            if "the wavefunction is stable" not in raw:
                raise ValueError("Missing stability verdict")
        if is_ts:
            return (
                values,
                "Count verified. Inspect the mode and endpoints before accepting a saddle.",
            )
    return values, ""


def compare(metric, observations):
    """Evaluate a signed reaction or gap. No parsed expressions or implicit zeros."""
    missing = []
    terms = []
    for identifier, field, coeff in metric["terms"]:
        obs = observations.get(identifier, {})
        if field not in obs:
            missing.append(identifier + "." + field)
        else:
            terms.append(obs[field] * coeff)
    if missing:
        return {"value": None, "difference": None, "missing": missing}
    value = math.fsum(terms) * FACTORS[metric["unit"]] + metric["offset"]
    if not math.isfinite(value):
        raise ValueError("Non-finite computed quantity")
    ref = metric["reference"]
    return {"value": value, "difference": None if ref is None else value - ref, "missing": []}


def set_estimates(model):
    """Evaluate the two endpoints as the expressions are printed on S53."""
    dp = model["interaction"]
    estimates = []
    for solvent in model["lambda"]:
        g0 = ((math.sqrt(model["BDE"]) - math.sqrt(dp)) ** 2 + solvent) / 4
        estimates.append(g0 * (1 + (model["deltaG"] - dp) / (4 * g0)))
    return estimates


def spectrum(path, *, circular=True):
    """Parse the last ORCA 6 electric-dipole table, keeping signs and energy in eV."""
    text = Path(path).read_text(encoding="utf-8", errors="replace")
    title = (
        "CD" if circular else "ABSORPTION"
    ) + " SPECTRUM VIA TRANSITION ELECTRIC DIPOLE MOMENTS"
    _, sep, tail = text.rpartition(title)
    if not sep or "ORCA TERMINATED NORMALLY" not in tail:
        raise ValueError("A completed ORCA 6 electric-dipole spectrum is required")
    hits = []
    for line in tail.splitlines():
        cols = line.split()
        if len(cols) >= 7 and cols[1] == "->":
            e, r = float(cols[3]), float(cols[6])
            if not math.isfinite(e + r) or e <= 0:
                raise ValueError("Invalid spectral transition")
            hits.append((e, r))
        elif hits:
            break
    if not hits:
        raise ValueError("No spectral transitions found")
    return hits


def measure_trajectory(path):
    """Summarize a decane trajectory without assuming the order of carbon atoms."""
    import numpy as np
    from ase.io import iread

    baseline = None
    for n, atoms in enumerate(iread(str(path), index=":")):
        if atoms.get_chemical_formula() != "C10H22" or atoms.pbc.any():
            raise ValueError("Expected isolated decane")
        if baseline is None:
            baseline = atoms.copy()
            carbon = [i for i, z in enumerate(atoms.numbers) if z == 6]
            edges = {
                i: [j for j in carbon if i != j and atoms.get_distance(i, j) < 1.8] for i in carbon
            }
            starts = [i for i in carbon if len(edges[i]) == 1]
            if len(starts) != 2:
                raise ValueError("Check the initial carbon connectivity")
            idx = starts[:1]
            while len(idx) < 10:
                remaining = [j for j in edges[idx[-1]] if j not in idx]
                if len(remaining) != 1:
                    raise ValueError("Expected an unbranched decane chain")
                idx.append(remaining[0])
            ref = baseline.positions - baseline.positions.mean(axis=0)
        if list(atoms.numbers) != list(baseline.numbers):
            raise ValueError("Atom order changed")
        v = atoms.positions - atoms.positions.mean(axis=0)
        u, _, w = np.linalg.svd(v.T @ ref)
        u[:, -1] *= np.sign(np.linalg.det(u @ w))
        rmsd = np.sqrt(np.mean(np.sum((v @ u @ w - ref) ** 2, axis=1)))
        rg = np.sqrt(
            np.average(
                np.sum((v - np.average(v, axis=0, weights=atoms.get_masses())) ** 2, axis=1),
                weights=atoms.get_masses(),
            )
        )
        lengths = [atoms.get_distance(*idx[i : i + 2]) for i in range(9)]
        torsions = [(atoms.get_dihedral(*idx[i : i + 4]) + 180) % 360 - 180 for i in range(7)]
        row = [n, rmsd, rg, *lengths, *torsions]
        if not np.isfinite(row).all():
            raise ValueError("Non-finite trajectory data")
        yield row
    if baseline is None:
        raise ValueError("Empty trajectory")

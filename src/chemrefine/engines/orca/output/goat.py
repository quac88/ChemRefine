"""Evidence for a single-fragment, default GFN2-xTB GOAT search in ORCA 6.1.1.

The general ensemble reader tolerates bad frames. Here each native conformer,
including any later filtered out, must agree with the final summary in the job
log. The optimization printed before the search belongs to the seed. Its last
energy and its gradients are not labels for the final ensemble.
"""

from __future__ import annotations

import hashlib
import math
import re
from collections import Counter
from pathlib import Path, PurePosixPath

import numpy as np
from ase import Atoms
from ase.data import atomic_numbers
from numpy.typing import NDArray

from chemrefine import io
from chemrefine.correspondence import conformer_reference
from chemrefine.engines.api import NativeConformers, ParsedResult
from chemrefine.engines.orca.inspect import sampling_kind
from chemrefine.engines.orca.output import ensembles, status
from chemrefine.engines.orca.output.identity import input_echo, input_identity
from chemrefine.quantities import HARTREE_TO_KCALMOL

_FINAL = "# Final ensemble info #"
_WRITE = "Writing final ensemble to"
_GLOBAL = "Global parameters"
_EXIT = "****ORCA TERMINATED NORMALLY****"
_FRAME = re.compile(r"(-?\d+\.\d{10})\s+converged=true")
_ROW = re.compile(r"(\d+)\s+(-?\d+\.\d{3})\s+[1-9]\d*\s+(\d+\.\d{2})\s+(\d+\.\d{2})")


def _one(text: str, pattern: str, label: str) -> re.Match[str]:
    """Require one occurrence of a native field within its enclosing section."""
    found = list(re.finditer(pattern, text, re.MULTILINE))
    if len(found) != 1:
        raise ValueError(f"Expected exactly one GOAT {label}")
    return found[0]


def _request(rendered: str, text: str, stem: str, charge: int, multiplicity: int) -> str:
    """Match the archived echo after relocation and isolate the actual calculation."""
    echo = input_echo(text)
    expected = input_identity(rendered)
    if echo is None or input_identity(echo) != expected or expected[1:3] != (charge, multiplicity):
        raise ValueError("GOAT input echo or state disagrees with the submitted request")
    if sampling_kind("\n".join(expected[0])) != "goat":
        raise ValueError("Expected an explicit GOAT search")
    version = _one(text, r"^ +Program Version +(\S+)", "program version")[1]
    job = _one(text, r"^NAME = (.+)$", "input filename")[1].strip()
    xyz = _one(text, r"^The coordinates will be read from file: +(.+)$", "source XYZ")[1]
    if (
        version != "6.1.1"
        or PurePosixPath(job).name != f"{stem}.inp"
        or xyz.strip() != echo.rstrip().split()[-1]
    ):
        raise ValueError("Expected ORCA 6.1.1 with matching GOAT job and geometry files")
    output = text.rpartition("****END OF INPUT****")[2]
    markers = (
        "* Global Optimization Algorithm *",
        "THE OPTIMIZATION HAS CONVERGED",
        "FINAL ENERGY EVALUATION AT THE STATIONARY POINT",
        "OPTIMIZATION RUN DONE",
        _GLOBAL,
        _FINAL,
        _WRITE,
        _EXIT,
    )
    positions = [output.find(s) for s in markers]
    if (
        any(output.count(s) != 1 for s in markers)
        or positions != sorted(positions)
        or not re.search(rf"(?m)^[ \t]*{re.escape(_EXIT)}[ \t]*$", output)
        or "ORCA finished by error termination" in output
        or "SCF NOT CONVERGED" in output
        or not status.parse_converged(output)
    ):
        raise ValueError("Incomplete or contradictory GOAT completion evidence")
    return output


def _coordinates(lines: list[str]) -> tuple[tuple[str, ...], NDArray[np.float64]]:
    """Read complete Cartesian rows in native order without inferring atom IDs."""
    rows = [line.split() for line in lines]
    if not rows or any(len(row) != 4 or not atomic_numbers.get(row[0]) for row in rows):
        raise ValueError("Invalid GOAT coordinate row")
    positions = np.asarray([row[1:] for row in rows], dtype=np.float64)
    if not np.isfinite(positions).all():
        raise ValueError("Non-finite GOAT coordinate")
    if len(set(map(tuple, positions))) != len(rows):
        raise ValueError("Coincident GOAT coordinates")
    positions.setflags(write=False)
    return tuple(row[0] for row in rows), positions


def _seed(output: str, submitted: Atoms, charge: int, multiplicity: int) -> Atoms:
    """Validate every printed xTB evaluation in the preliminary optimization."""
    prefix, _, search = output.partition(_GLOBAL)
    variant = _one(search, r"^ +GOAT version +\.\.\. +(\S+)", "search variant")
    fragments = _one(search, r"^ +Number of fragments +\.\.\. +(\d+)", "fragment count")
    count = _one(search, r"^ +Number of atoms +\.\.\. +(\d+)", "atom count")
    sizes = re.findall(r"(?m)^Number of atoms +\.+ +(\d+) *$", prefix)
    if (
        variant[1] != "default"
        or fragments[1] != "1"
        or int(count[1]) != len(submitted)
        or set(sizes) != {count[1]}
    ):
        raise ValueError("Expected default GOAT on a single fragment of the submitted size")
    cycles = re.findall(r"GEOMETRY OPTIMIZATION CYCLE +(\d+)", prefix)
    total = int(_one(prefix, r"\(AFTER +(\d+) CYCLES?\)", "optimization cycle count")[1])
    blocks = re.split(r"(?m)^CARTESIAN COORDINATES \(ANGSTROEM\)\n-+\n", prefix)[1:]
    if (
        not cycles
        or total != len(cycles)
        or len(blocks) != total + 1
        or any(int(value) != i for i, value in enumerate(cycles, 1))
    ):
        raise ValueError("Incomplete GOAT initial optimization")
    inventory = Counter(submitted.get_chemical_symbols())
    relaxation = []
    for block in blocks:
        symbols, positions = _coordinates(block.partition("\n\n")[0].splitlines())
        if Counter(symbols) != inventory:
            raise ValueError("GOAT initial optimization atom inventory changed")
        relaxation.append(Atoms(symbols, positions=positions))
        model = _one(block, r"^ +: +Hamiltonian +(\S+) +:", "xTB Hamiltonian")
        call = _one(block, r"^ +program call +: .* -c (-?\d+) -u (\d+) ", "xTB command")
        q = _one(block, r"^ +: +net charge +(-?\d+) +:", "xTB charge")
        spin = _one(block, r"^ +: +unpaired electrons +(\d+) +:", "xTB unpaired electrons")
        converged = _one(
            block,
            r"^ +\*{3} convergence criteria satisfied after \d+ iterations? \*{3} *$",
            "xTB convergence",
        )
        energy = _one(block, r"^FINAL SINGLE POINT ENERGY +(-?\d+\.\d+) *$", "xTB energy")
        if (
            model[1] != "GFN2-xTB"
            or (int(call[1]), int(call[2]) + 1) != (charge, multiplicity)
            or (int(q[1]), int(spin[1]) + 1) != (charge, multiplicity)
            or not model.start() < q.start() < spin.start() < converged.start() < energy.start()
            or not math.isfinite(float(energy[1]))
        ):
            raise ValueError("Inconsistent GOAT xTB model, charge, spin or convergence")
    return conformer_reference(submitted, relaxation)


def _summary(output: str, name: str) -> tuple[list[float], float, int]:
    """Read the complete numbered table, its absolute reference and low-energy subtotal."""
    search, _, final = output.partition(_FINAL)
    iterations = re.findall(r"(?m)^\s*GOAT Global Iter +(\d+) *$", search)
    limits = re.findall(r"Reached the maximum number of global iterations \((\d+)\)!", search)
    if (
        not iterations
        or any(int(v) != i for i, v in enumerate(iterations, 1))
        or (limits and limits != [str(len(iterations))])
    ):
        raise ValueError("Incomplete GOAT global iteration history")
    below = _one(final, r"^\s*Conformers below 3 kcal/mol: +(\d+) *$", "low-energy count")
    lowest = _one(final, r"^\s*Lowest energy conformer +: +(-?\d+\.\d{6}) Eh *$", "minimum")
    written = _one(final, rf"^\s*{_WRITE} +(.+)$", "ensemble filename")
    if not below.start() < lowest.start() < written.start() or written[1].strip() != name:
        raise ValueError("Inconsistent GOAT final summary or ensemble filename")
    lines = [s.strip() for s in final[: below.start()].splitlines() if s.strip()]
    if (
        len(lines) < 4
        or lines[0].split() != ["Conformer", "Energy", "Degen.", "%", "total", "%", "cumul."]
        or lines[1] != "(kcal/mol)"
        or not re.fullmatch("-+", lines[2])
    ):
        raise ValueError("Missing GOAT conformer table or incorrect relative energy units")
    relative = []
    for i, line in enumerate(lines[3:]):
        row = _ROW.fullmatch(line)
        if (
            row is None
            or int(row[1]) != i
            or not 0 <= float(row[3]) <= 100
            or not 0 <= float(row[4]) <= 100
        ):
            raise ValueError(f"Invalid GOAT conformer table row {i}")
        relative.append(float(row[2]))
    return relative, float(lowest[1]), int(below[1])


def verify_goat(
    *,
    rendered: str,
    text: str,
    out_path: Path,
    submitted: Atoms,
    charge: int,
    multiplicity: int,
) -> NativeConformers:
    """Verify an entire final GOAT ensemble and digest the exact bytes consumed.

    Require every sidecar frame to be converged even when the global *search*
    ends at its requested iteration cap. Preserve the legacy parsed-result
    flags and leave source-to-conformer row transfer to the workflow.
    """
    output = _request(rendered, text, out_path.stem, charge, multiplicity)
    reference = _seed(output, submitted, charge, multiplicity)
    path = out_path.with_suffix(f".{ensembles.GOAT_SUFFIX}")
    relative, minimum, below = _summary(output, path.name)
    names = [
        p.name
        for p, _ in io.tree_entries(path.parent)
        if p.name.lower().endswith(f".{ensembles.GOAT_SUFFIX}")
        or (
            p.name.startswith(f"{out_path.stem}.")
            and p.name.endswith((".allopt.xyz", ".all.optimized.xyz", ".solventbuild.xyz"))
        )
    ]
    if names != [path.name] or not io.file_there(path):
        raise ValueError("Missing or competing GOAT final ensemble sidecars")
    data = path.read_bytes()
    lines = data.decode().splitlines()
    size = len(submitted)
    inventory = Counter(submitted.get_chemical_symbols())
    if len(lines) != len(relative) * (size + 2):
        raise ValueError("Incomplete GOAT ensemble or extra sidecar data")
    frames = []
    for i in range(len(relative)):
        start = i * (size + 2)
        header = _FRAME.fullmatch(lines[start + 1].strip())
        if lines[start].strip() != str(size) or header is None:
            raise ValueError(f"Invalid or unconverged GOAT frame {i}")
        symbols, positions = _coordinates(lines[start + 2 : start + 2 + size])
        if Counter(symbols) != inventory:
            raise ValueError(f"Changed GOAT atom inventory in frame {i}")
        frames.append(
            ParsedResult(
                symbols=symbols,
                positions=positions,
                energy_hartree=float(header[1]),
                forces_ev_per_a=None,
                terminated_normally=True,
            )
        )

    # Frame energies have ten decimal places (Eh). The minimum has six (Eh),
    # and relative energies have three (kcal/mol). Include both rounding errors.
    energies = [f.energy_hartree for f in frames]
    lowest = min(energies)
    if not all(map(math.isfinite, energies)) or abs(lowest - minimum) > 5.0005e-7:
        raise ValueError("GOAT absolute minimum disagrees with the ensemble")
    deltas = [(energy - lowest) * HARTREE_TO_KCALMOL for energy in energies]
    tolerance = 0.0005 + 1e-10 * HARTREE_TO_KCALMOL
    if (
        any(
            not math.isclose(delta, reported, abs_tol=tolerance, rel_tol=0)
            for delta, reported in zip(deltas, relative, strict=True)
        )
        or sum(delta < 3 for delta in deltas) != below
    ):
        raise ValueError("GOAT relative energies or low-energy count disagree with the ensemble")
    return NativeConformers(reference, tuple(frames), hashlib.sha256(data).hexdigest())

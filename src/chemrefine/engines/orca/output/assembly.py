"""Strict single-guest DOCKER and cumulative SOLVATOR evidence for ORCA 6.1.1.

The standard ensemble reader skips unusable frames. An identity transfer must instead
account for *every* pose or insertion, including those a subsequent filter discards.
The sidecar is read once so the returned digest identifies the exact parsed bytes.
"""

from __future__ import annotations

import hashlib
import math
import posixpath
import re
from collections import Counter
from pathlib import Path, PurePosixPath

import numpy as np
from ase.data import atomic_numbers
from numpy.typing import NDArray

from chemrefine import io
from chemrefine.engines.api import NativeAssembly, ParsedResult
from chemrefine.engines.orca.inspect import AssemblySettings, assembly_settings
from chemrefine.engines.orca.output import ensembles
from chemrefine.engines.orca.output.identity import input_echo, input_identity

_FILE = re.compile(r'(?i)(\b(?:guest|solventfile)\s+)"([^"\n]+)"')
_POSE = re.compile(r"(\d+)\s+Eopt=(-?\d+\.\d+)\s+\(Eh\)\s+Einter=(-?\d+\.\d+)\s+\(kcal/mol\)")
_CLUSTER = re.compile(r"Energy\s+(-?\d+\.\d+)")
_EXIT = "****ORCA TERMINATED NORMALLY****"


def _one(text: str, pattern: str, label: str) -> re.Match[str]:
    """Require one unambiguous piece of native evidence."""
    matches = list(re.finditer(pattern, text, re.MULTILINE))
    if len(matches) != 1:
        raise ValueError(f"Expected exactly one ORCA {label}")
    return matches[0]


def _relative_request(text: str) -> tuple[list[str], int, int, str]:
    """Allow relocation of a project, never substitution of a same-named fragment."""
    geometry = PurePosixPath(text.rstrip().rsplit(maxsplit=1)[-1])

    def relative(match: re.Match[str]) -> str:
        path = posixpath.relpath(match[2], str(geometry.parent))
        return f'{match[1]}"{path}"'

    return input_identity(_FILE.sub(relative, text))


def _check_request(
    kind: str, rendered: str, text: str, stem: str, state: tuple[int, int]
) -> tuple[AssemblySettings, str, str]:
    """Bind the rendered job, the numbered echo and the native module run."""
    echo = input_echo(text)
    if echo is None:
        raise ValueError("Missing ORCA assembly input echo")
    actual = _relative_request(echo)
    expected = _relative_request(rendered)
    if actual != expected or actual[1:3] != state:
        raise ValueError("ORCA input echo or state disagrees with the assembly request")
    # Parse the original paths with the same strict rules used in preflight.
    settings = assembly_settings("\n".join(input_identity(echo)[0]))
    if settings is None or settings.kind != kind:
        raise ValueError("ORCA template does not request the expected assembly")
    version = _one(text, r"^\s*Program Version\s+(\S+)", "program version")[1]
    job = _one(text, r"^NAME = (.+)$", "input name")[1].strip()
    source = _one(text, r"^The coordinates will be read from file:\s*(.+)$", "source XYZ")[1]
    if (
        version != "6.1.1"
        or PurePosixPath(job).name != f"{stem}.inp"
        or source.strip() != echo.rstrip().split()[-1]
    ):
        raise ValueError("Expected ORCA 6.1.1 and matching assembly job names")
    output = text.partition("****END OF INPUT****")[2]
    start = f"* ORCA {kind.capitalize()} *"
    end = f"****ORCA-{kind.upper()} TERMINATED NORMALLY****"
    if (
        any(output.count(item) != 1 for item in (start, end, _EXIT))
        or not output.index(start) < output.index(end) < output.index(_EXIT)
        or "ORCA finished by error termination" in output
        or "SCF NOT CONVERGED" in output
    ):
        raise ValueError("Missing or contradictory ORCA assembly completion evidence")
    module, _, tail = output[output.index(start) : output.index(_EXIT)].partition(end)
    if settings.file is not None or "Solvent structure read from file:" in module:
        label = (
            "Reading guests from file" if kind == "docker" else "Solvent structure read from file:"
        )
        read = _one(module, rf"^{label}[ \t]+(.+)$", "assembly file")[1].strip()
        if settings.file != read:
            raise ValueError("ORCA assembly file disagrees with the original input echo")
    return settings, module, tail


def _coordinates(lines: list[str]) -> tuple[tuple[str, ...], NDArray[np.float64]]:
    """Require complete finite XYZ rows and real elements, in source order."""
    rows = [line.split() for line in lines]
    if not rows or any(len(row) != 4 or not atomic_numbers.get(row[0]) for row in rows):
        raise ValueError("Invalid ORCA assembly coordinate row")
    positions = np.asarray([row[1:] for row in rows], dtype=np.float64)
    if not np.isfinite(positions).all():
        raise ValueError("Non-finite ORCA assembly coordinate")
    positions.setflags(write=False)
    return tuple(row[0] for row in rows), positions


def _table(output: str, *, docking: bool) -> list[tuple[float, float]]:
    """Read complete consecutive pose or insertion rows and check the printed units."""
    if docking:
        heading = r"Struc +Eopt +Interaction Energy +Time"
        footer = r"Time for +(\d+) geometry optimizations?:"
    else:
        heading = r"Iter +Energy +Einter +dE +Time"
        footer = r"Final radius after microsolvation:"
    start = _one(output, rf"^ +{heading} *$", "assembly table")
    stop = _one(output, rf"^{footer}", "assembly table footer")
    lines = [line for line in output[start.end() : stop.start()].splitlines() if line.strip()]
    units = (
        ["(Eh)", "(kcal/mol)", "(min)"]
        if docking
        else ["(Eh)", "(kcal/mol)", "(kcal/mol)", "(min)"]
    )
    if len(lines) < 3 or lines[0].split() != units or not re.fullmatch("-+", lines[1].strip()):
        raise ValueError("Incomplete ORCA assembly table or unexpected energy units")
    rows = []
    for i, line in enumerate(lines[2:], 1):
        fields = line.split()
        if (
            len(fields) != len(units) + 1
            or fields[0] != str(i)
            or not all(math.isfinite(float(v)) for v in fields[1:])
        ):
            raise ValueError(f"Invalid ORCA assembly table row {i}")
        rows.append((float(fields[1]), float(fields[2])))
    if docking and int(stop[1]) != len(rows):
        raise ValueError("Incomplete DOCKER optimization list")
    return rows


def _docker_state(
    output: str, settings: AssemblySettings, stem: str, charge: int
) -> tuple[tuple[int, int], int]:
    """Verify a single guest, independent docking, the final pose file and complex state."""
    guests = _one(output, r"^Number of structures read from file +(\d+) *$", "guest count")[1]
    approach = _one(output, r"^Docking approach +(\S+) *$", "docking approach")[1]
    number = _one(output, r"^Guest structure +\.+ +structure number +(\d+) *$", "guest structure")
    if guests != "1" or number[1] != "1" or approach != "independent":
        raise ValueError("Expected independent DOCKER with one guest")
    sidecar = _one(output, r"^All optimized structures saved to *: +(.+)$", "optimized pose file")
    if PurePosixPath(sidecar[1].strip()).name != f"{stem}.{ensembles.DOCKER_SUFFIX_611}":
        raise ValueError("DOCKER optimized pose filename disagrees with the assembly job")
    pattern = r" charge and multiplicity +\.+ +\( *(-?\d+) *, *(\d+) *\)"
    guest = _one(output, "^Guest" + pattern, "guest state")
    final = _one(output, "^Final" + pattern, "complex state")
    guest_charge, guest_mult = int(guest[1]), int(guest[2])
    # When omitted, ORCA can read the guest state from the XYZ comment. The
    # caller binds that source independently and compares the effective values.
    if (
        settings.charge not in (None, guest_charge)
        or settings.multiplicity not in (None, guest_mult)
        or guest_mult < 1
        or int(final[1]) != charge + guest_charge
        or int(final[2]) < 1
    ):
        raise ValueError("DOCKER guest or final charge and multiplicity disagree")
    return (int(final[1]), int(final[2])), guest_mult


def _solvent(
    output: str, settings: AssemblySettings, stem: str, count: int
) -> tuple[str, tuple[str, ...]]:
    """Require one declared solvent species and a complete docking-mode series."""
    method = _one(output, r"^Method used to add the solvent: +\.+ +(\S+) *$", "insertion method")[1]
    if method != "docking":
        raise ValueError("SOLVATOR placement scores cannot supply molecular energies")
    saved = _one(output, r"^Final structured saved to +: +(.+)$", "final solvent file")
    if PurePosixPath(saved[1].strip()).name != f"{stem}.solvator.xyz":
        raise ValueError("SOLVATOR final filename disagrees with the assembly job")
    if settings.file is not None:
        if "Solvent chosen:" in output:
            raise ValueError("Ambiguous SOLVATOR solvent source")
        name = PurePosixPath(settings.file).name
    else:
        name = _one(output, r"^Solvent chosen: +(\S+) *$", "solvent name")[1]
        if settings.solvent != name.casefold():
            raise ValueError("SOLVATOR solvent disagrees with the requested species")
    reported = _one(
        output, r"^Number of solvent molecules to be added: +\.+ +(\d+) molecules?", "solvent count"
    )
    if settings.count != count or int(reported[1]) != count:
        raise ValueError("Incomplete SOLVATOR insertion sequence")
    size = _one(output, r"^Number of atoms of solvent molecule: +\.+ +(\d+) atoms?", "solvent size")
    table = _one(output, r"^Coordinates of solvent in Angstroem: *$", "solvent coordinates")
    rows = output[table.end() :].lstrip().partition("\n\n")[0].splitlines()
    symbols, _ = _coordinates(rows)
    if len(symbols) != int(size[1]):
        raise ValueError("SOLVATOR solvent atom count disagrees with its geometry")
    return name, symbols


def _check_xtb(
    output: str, symbols: tuple[str, ...], state: tuple[int, int], solvent: str | None
) -> None:
    """Validate the *separate* terminal xTB calculation, without taking its labels.

    Its atom list must cover the final inventory exactly. It can order its atoms
    differently, and its single point is not the energy of the construction frame.
    """
    start = _one(output, r"^ +\* Single Point Calculation \* *$", "terminal xTB calculation")
    scf = _one(
        output,
        r"^ +\*{3} convergence criteria satisfied after \d+ iterations? \*{3} *$",
        "xTB convergence",
    )
    energy = _one(output, r"^FINAL SINGLE POINT ENERGY +(-?\d+\.\d+) *$", "terminal xTB energy")
    heading = _one(output, r"^ +ID +Z sym\. +atoms *$", "xTB atom table")
    if not (start.end() < heading.start() < scf.start() < energy.start()) or not math.isfinite(
        float(energy[1])
    ):
        raise ValueError("Invalid xTB single point following SOLVATOR")
    if solvent is not None:
        continuum = _one(output, r"^ +Solvent +(\S+) *$", "xTB solvent")[1]
        if solvent != continuum.casefold():
            raise ValueError("SOLVATOR continuum disagrees with the request")
    q = _one(output, r"^ +: +net charge +(-?\d+) +:", "net charge")
    spin = _one(output, r"^ +: +unpaired electrons +(\d+) +:", "unpaired electrons")
    if (int(q[1]), int(spin[1]) + 1) != state:
        raise ValueError("SOLVATOR final state disagrees with the submitted solute")
    rows = output[heading.end() :].lstrip().partition("\n\n")[0].splitlines()
    atoms: dict[int, str] = {}
    for ordinal, line in enumerate(rows, 1):
        fields = line.split(maxsplit=3)
        if (
            len(fields) != 4
            or fields[0] != str(ordinal)
            or not atomic_numbers.get(fields[2])
            or int(fields[1]) != atomic_numbers[fields[2]]
        ):
            raise ValueError("Invalid xTB element table")
        for span in fields[3].split(","):
            bounds = re.fullmatch(r"(\d+)(?:-(\d+))?", span.strip())
            if bounds is None:
                raise ValueError("Malformed xTB atom range")
            low, high = int(bounds[1]), int(bounds[2] or bounds[1])
            if not 1 <= low <= high <= len(symbols):
                raise ValueError("Invalid xTB atom range")
            for index in range(low, high + 1):
                if index in atoms:
                    raise ValueError("Duplicate xTB atom index")
                atoms[index] = fields[2]
    if Counter(atoms.values()) != Counter(symbols):
        raise ValueError("xTB atom inventory disagrees with the final SOLVATOR frame")


def _frames(
    data: bytes, table: list[tuple[float, float]], addition: tuple[str, ...]
) -> tuple[tuple[ParsedResult, ...], tuple[int, ...]]:
    """Read every XYZ frame without dropping bad rows, joining poses by printed ID."""
    lines = data.decode().splitlines()
    frames: list[ParsedResult] = []
    ordinals: list[int] = []
    seen: set[int] = set()
    start = 0
    for ordinal in range(1, len(table) + 1):
        if start + 1 >= len(lines) or not lines[start].strip().isdecimal():
            raise ValueError(f"Missing or invalid ORCA assembly frame {ordinal}")
        size = int(lines[start])
        end = start + 2 + size
        if end > len(lines):
            raise ValueError(f"Truncated ORCA assembly frame {ordinal}")
        header = lines[start + 1].strip()
        if addition:
            cluster = _CLUSTER.fullmatch(header)
            if cluster is None or float(cluster[1]) != table[ordinal - 1][0]:
                raise ValueError("SOLVATOR frame energy disagrees with insertion table")
            energy = float(cluster[1])
            ordinals.append(ordinal)
        else:
            pose = _POSE.fullmatch(header)
            if pose is None or not 1 <= int(pose[1]) <= len(table) or int(pose[1]) in seen:
                raise ValueError("Missing, duplicate or invalid DOCKER pose label")
            pose_id, energy = int(pose[1]), float(pose[2])
            seen.add(pose_id)
            ordinals.append(pose_id)
            expected, interaction = table[pose_id - 1]
            # Eopt has ten places in the sidecar and six in the native summary.
            if (
                energy == 1000.0
                or expected == 1000.0
                or abs(expected - energy) > 5.0005e-7
                or float(pose[3]) != interaction
            ):
                raise ValueError("DOCKER pose failed or disagrees with the optimization table")
        symbols, positions = _coordinates(lines[start + 2 : end])
        inventory = Counter(symbols)
        if frames:
            if inventory != Counter(frames[-1].symbols) + Counter(addition):
                raise ValueError("Inconsistent ORCA assembly atom inventory")
        elif len(symbols) <= len(addition) or not Counter(addition) <= inventory:
            raise ValueError("ORCA assembly frame has no solute or incomplete solvent")
        frames.append(
            ParsedResult(
                symbols=symbols,
                positions=positions,
                energy_hartree=energy,
                forces_ev_per_a=None,
                terminated_normally=True,
            )
        )
        start = end
    if any(line.strip() for line in lines[start:]):
        raise ValueError("Unexpected extra ORCA assembly frame or trailing data")
    return tuple(frames), tuple(ordinals)


def verify_assembly(
    *, kind: str, rendered: str, text: str, out_path: Path, charge: int, multiplicity: int
) -> NativeAssembly:
    """Verify one ORCA assembly job and return its unfiltered native frame series.

    The caller binds the exact guest file contents and source geometry, then checks
    every returned position and label against the cache before applying selection.
    """
    if kind not in {"docker", "solvator"}:
        raise ValueError("Expected DOCKER or SOLVATOR")
    state = (charge, multiplicity)
    settings, module, tail = _check_request(kind, rendered, text, out_path.stem, state)
    docking = kind == "docker"
    table = _table(module, docking=docking)
    if docking:
        state, guest_mult = _docker_state(module, settings, out_path.stem, charge)
        suffix = ensembles.DOCKER_SUFFIX_611
        addition: tuple[str, ...] = ()
        solvent = None
    else:
        guest_mult = None
        solvent, addition = _solvent(module, settings, out_path.stem, len(table))
        suffix = ensembles.SOLVATOR_SUFFIX_611
    sidecar = out_path.with_name(f"{out_path.stem}.{suffix}")
    names = [
        p.name
        for p, _ in io.tree_entries(out_path.parent)
        if (
            p.name.startswith(f"{out_path.stem}.docker.struc")
            and p.name.endswith((".allopt.xyz", ".all.optimized.xyz"))
        )
        or p.name
        in {
            f"{out_path.stem}.{ensembles.SOLVATOR_SUFFIX}",
            f"{out_path.stem}.{ensembles.SOLVATOR_SUFFIX_611}",
        }
    ]
    if names != [sidecar.name]:
        raise ValueError("Missing or competing ORCA assembly sidecars")
    data = sidecar.read_bytes()
    frames, ordinals = _frames(data, table, addition)
    if not docking:
        _check_xtb(tail, frames[-1].symbols, state, settings.solvent)
    return NativeAssembly(
        frames=frames,
        sidecar_sha256=hashlib.sha256(data).hexdigest(),
        addition=addition,
        charge=state[0],
        multiplicity=state[1],
        count=1 if docking else len(frames),
        ordinals=ordinals,
        solvent=solvent,
        guest_multiplicity=guest_mult,
    )

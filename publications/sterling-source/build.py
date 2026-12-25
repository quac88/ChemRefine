"""Build the Sterling collection for ChemRefine v2.0.0.dev4 from pinned public data.

Run from a ChemRefine checkout. Reads only the approved input formats from each ZIP.
Never executes an archived script or uses any supplied scheduler or account settings.
"""

from __future__ import annotations

import argparse
import hashlib
import io
import json
import math
import shutil
import tempfile
from pathlib import Path
from zipfile import ZipFile

import yaml
from ase import Atoms
from ase.data import chemical_symbols
from references import records

from chemrefine import team_bundle, team_objects, team_records
from chemrefine.agent_tools import validate_config_path
from chemrefine.catalog_models import canonical
from chemrefine.team import Artifact, Team
from chemrefine.team_client import Client
from chemrefine.team_records import Edge, Workflow, WorkflowFile

V = "1.0.0"
HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
PAPERS = {
    "chemrefine": (
        "Migliaro, Weiss & Sterling",
        "JCTC 2026",
        "10.1021/acs.jctc.5c01881",
        "10.1021/acs.jctc.5c01881.s002",
    ),
    "sulfur": ("Wang et al.", "JACS 2026", "10.1021/jacs.6c02960", "10.1021/jacs.6c02960.s001"),
    "cyclopropanation": (
        "Pal et al.",
        "JACS 2026",
        "10.1021/jacs.6c16304",
        "10.1021/jacs.6c16304.s001",
    ),
    "nickel": ("Kvasovs et al.", "JACS 2025", "10.1021/jacs.4c17586", "10.1021/jacs.4c17586.s002"),
    "hydrogen": (
        "Fernando & Sterling",
        "arXiv preprint 2026",
        "10.48550/arXiv.2609.28711",
        "10.48550/arXiv.2609.28711",
    ),
    "lewis": (
        "Weiss & Sterling",
        "ChemRxiv preprint 2026",
        "10.26434/chemrxiv.15013226/v1",
        "10.5281/zenodo.22738497",
    ),
}
# IDs are stable across releases. "paper" belongs to a scientific case, not an engine.
CASES = {
    "C1": (
        "chemrefine",
        "Amine oxidation and reduction",
        (
            "Compare charge-state gaps at matched geometries. Use the eight-molecule "
            "panel for the aggregate errors."
        ),
    ),
    "C2": (
        "chemrefine",
        "Fe(II) heme spin ladder",
        (
            "At a common quintet geometry compare singlet and triplet energies "
            "relative to each method's quintet."
        ),
    ),
    "C3": (
        "chemrefine",
        "Benzophenone photophysics",
        (
            "Retain singlet and triplet energies, TDDFT transitions and oscillator "
            "strengths in benzene."
        ),
    ),
    "C4": (
        "chemrefine",
        "Phenyl azide and norbornene cycloaddition",
        (
            "Scan both C\u2013N bonds together and verify that a single imaginary mode "
            "changes both distances."
        ),
    ),
    "C5": (
        "chemrefine",
        "Pd(PPh3)4 conformer ranking",
        (
            "Follow each conformer ID from GFN2-xTB through ML and DFT. Reuse the "
            "fixed ensemble to compare rankings."
        ),
    ),
    "C6": (
        "chemrefine",
        "Chloride docking and microsolvation",
        (
            "Check two iodine contacts after DFT refinement. Compare adjacent cluster "
            "sizes with an isolated water reference."
        ),
    ),
    "C7": (
        "chemrefine",
        "Decane model training and dynamics",
        (
            "Fit six MACE variants, then compare held-out energy and force errors and "
            "trajectory distributions."
        ),
    ),
    "J1": (
        "sulfur",
        "Thiophenol insertion at an iron carbene",
        (
            "Compare open-shell H transfer with polar addition. Preserve the crossing "
            "geometry as an electronic diagnostic."
        ),
    ),
    "J2": (
        "sulfur",
        "Doyle\u2013Kirmse rearrangement",
        (
            "Compare allyl sulfide addition for H and Me. Reference each [2,3] "
            "rearrangement to its own ylide."
        ),
    ),
    "J3": (
        "cyclopropanation",
        "Styrene cyclopropanation",
        (
            "Compare radical addition, rebound and concerted paths. Verify spin "
            "stability and the reaction coordinate."
        ),
    ),
    "J4": (
        "cyclopropanation",
        "Reductive activation of a gem-dibromide",
        (
            "Separate XAT and radical capture barriers, Fe reduction potentials and "
            "the model SET estimate."
        ),
    ),
    "J5": (
        "cyclopropanation",
        "Spirocycle 3r circular dichroism",
        (
            "Calculate signed rotatory strengths for 3r and its mirror. Compare "
            "shifted, broadened bands with Fig. S8."
        ),
    ),
    "J6": (
        "nickel",
        "Branched nickel hydroalkylation",
        "Reconstruct both sequences to C-1 and compare their turnover-limiting barriers from B-1.",
    ),
    "H3": (
        "hydrogen",
        "Collinear H2 + H atom transfer",
        (
            "Compare neutral doublet surfaces and ionized fixed-orbital profiles. "
            "Check correlated energies directly."
        ),
    ),
    "EDA": (
        "lewis",
        "Lewis acid\u2013carbonyl catalysis",
        (
            "Use the BF3 Diels\u2013Alder teaching example to prepare Q-Chem inputs. "
            "Complete the fragment decomposition with PyA3EDA."
        ),
    ),
}
SOURCES = {
    "chemrefine": (
        "ct5c01881_si_002.zip",
        61785594,
        "f79ff76a7d297fee6a682d3bf8cb733c620c9cbef566bd0f2fb42a595629d926",
    ),
    "sulfur": (
        "ja6c02960_si_001.zip",
        65370755,
        "c4d4064e59358f8bf201f25903d01ef6959e7bc721b56fc63f141475c02c7ad8",
    ),
    "cyclopropanation": (
        "ja6c16304_si_001.zip",
        71178321,
        "a54d3b6a16039f411d8c6fd810321b937d84440d00aa4bb4367d442a08930131",
    ),
    "nickel": (
        "ja4c17586_si_002.zip",
        52609338,
        "538c52df74957e97129738ff4fb65bea0aa9551e0d777142939e48839741bd1f",
    ),
}
# The chemical data are a separate collection. Never install ACS geometries as
# generally licensed program assets or silently change their license.
ACS = (
    "Coordinates and reference data adapted under CC BY-NC 4.0 "
    "(https://creativecommons.org/licenses/by-nc/4.0/)."
)
GPL = "Example data adapted from PyA3EDA, GPL-3.0 (see external/PyA3EDA/LICENSE)."
CODE = "ChemRefine workflow definitions, AGPL-3.0-or-later."
ALL = {"method": "min", "count": 0}
CPU = "#!/bin/bash\n#SBATCH --nodes=1\n#SBATCH --ntasks=1\n#SBATCH --time=24:00:00\n"
GPU = CPU + "#SBATCH --gres=gpu:1\n"
TEMPLATES = {
    "orca": "inp",
    "mlip-extopt": "inp",
    "mlip": "py",
    "mlip-train": "yaml",
    "pyscf": "py",
    "qchem": "in",
}


def safe_xyz(raw, caption):
    """Discard paths and untrusted comments. Preserve atom order and Cartesian values."""
    lines = raw.strip().splitlines()
    frames = []
    while lines:
        while lines and not lines[0].strip():
            lines.pop(0)
        if not lines:
            break
        if len(lines[0].split()) == 1:
            n = int(lines[0].strip())
            lines = lines[2:]
        else:
            # Pal's deposited 3r file has atomic numbers and no count/comment lines.
            n = len(lines)
        if not 1 <= n <= len(lines):
            raise ValueError(caption)
        symbols = []
        pos = []
        for line in lines[:n]:
            el, x, y, z = line.split()[:4]
            symbols.append(chemical_symbols[int(el)] if el.isdecimal() else el.title())
            pos.append([float(x), float(y), float(z)])
        if not all(math.isfinite(v) for r in pos for v in r):
            raise ValueError(caption)
        frames.append(Atoms(symbols, positions=pos))
        lines = lines[n:]
    if not frames:
        raise ValueError(caption)
    return frames


def xyz(atoms, comment):
    return f"{len(atoms)}\n{comment}\n" + "".join(
        f"{sym:<2} {x: .14f} {y: .14f} {z: .14f}\n"
        for sym, (x, y, z) in zip(atoms.get_chemical_symbols(), atoms.positions, strict=True)
    )


def step(name, text, *, engine="orca", sample=None, q=None, m=None, opts=None, nms=False, op=None):
    d = {
        "name": name,
        "engine": engine,
        "sample": ALL.copy() if sample is None else dict(sample),
        "on_failure": "stop",
    }
    if op:
        d["operation"] = op
    if q is not None:
        d["charge"] = q
    if m is not None:
        d["multiplicity"] = m
    if opts:
        d["options"] = opts
    if nms:
        d["nms"] = True
    return d, text.strip() + "\n"


def edge(rev, role, idx):
    return Edge(target=rev, role=role, ordinal=idx)


class Collection:
    def __init__(self, data, dest, scratch):
        self.dest = dest
        self.data = data
        self.tmp = scratch
        self.sources = {}
        self.jobs = {}
        self.cases = {k: [] for k in CASES}
        self.extra = {}
        self.checks = records()
        self.project = "sterling-lab"
        self.client = Client(local=Team.local(scratch / "store"))
        self.client.call("create", project=self.project)
        for code, (filename, _, digest) in SOURCES.items():
            source = (data / filename).read_bytes()
            if hashlib.sha256(source).hexdigest() != digest:
                raise ValueError("Unexpected source revision: " + filename)
            with ZipFile(io.BytesIO(source)) as archive:
                self.sources[code] = {
                    m.filename: archive.read(m).decode("utf-8-sig")
                    for m in archive.infolist()
                    if not m.filename.startswith("__MACOSX")
                    and m.filename.endswith(".xyz")
                    and m.file_size < 3000000
                }

    def frames(self, source, path):
        matches = [(k, v) for k, v in self.sources[source].items() if k.endswith("/" + path)]
        if len(matches) != 1:
            raise ValueError((source, path, len(matches)))
        return safe_xyz(matches[0][1], path)

    def put(self, doc):
        r = self.client.call("put", project=self.project, document=doc.model_dump(mode="json"))
        if not r["created"] or r["revision"] != doc.revision:
            raise ValueError(doc.key)
        return doc.revision

    def job(
        self,
        case,
        slug,
        title,
        frames,
        steps,
        *,
        seed,
        charge=0,
        mult=1,
        notes="",
        extra=None,
        level="adapted",
        category=None,
    ):
        code, topic, _ = CASES[case]
        authors, journal, doi, si = PAPERS[code]
        key = case.lower() + "-" + slug
        if key in self.jobs:
            raise ValueError(key)
        condition = ACS if code in SOURCES else GPL if code == "lewis" else CODE
        if not isinstance(frames, list):
            frames = [frames]
        data = "".join(
            xyz(a, f"{key} frame {n} | {authors} | {si} | {condition.split(' (')[0]}")
            for n, a in enumerate(frames)
        )
        has_gpu = any(opt.get("options", {}).get("device") == "cuda" for opt, _ in steps)
        engines = list(dict.fromkeys(opt["engine"] for opt, _ in steps))
        config = {
            "input": "./seed.xyz",
            "template_dir": "./templates",
            "output_dir": "./outputs",
            "charge": charge,
            "multiplicity": mult,
            "dispatch": "local",
            "max_cores": 4,
        }
        if has_gpu:
            config["max_gpus"] = 1
        if "orca" in engines or "mlip-extopt" in engines:
            config["executables"] = {"orca": "/path/to/orca"}
        if "qchem" in engines:
            config["executables"] = {"qchem": "qchem"}
        config["steps"] = []
        assets = {"seed.xyz": data, "templates/cpu.slurm.header": CPU}
        if has_gpu:
            assets["templates/cuda.slurm.header"] = GPU
        for n, (opt, tmpl) in enumerate(steps, 1):
            cfg = {"step": n, **opt}
            config["steps"].append(cfg)
            assets[f"templates/step{n}.{TEMPLATES[opt['engine']]}"] = tmpl
            for a in frames:
                # A chloride joins the neutral host at the end of step 1.
                guest = 17 if key == "c6-dock" and n > 1 else 0
                electrons = int(sum(a.numbers)) + guest - opt.get("charge", charge)
                spin = opt.get("multiplicity", mult)
                if (electrons + spin) % 2 != 1 or electrons < spin - 1:
                    raise ValueError((key, n, electrons, spin))
        if extra:
            assets.update(extra)
        memo = f"{topic}. {notes} Seed: {seed}. Data: {si}."
        assets["input.yaml"] = (
            f"# {case} | {title}\n# {authors} ({journal}) | https://doi.org/{doi}"
            f"\n# {memo}\n# {condition}\n"
        ) + yaml.safe_dump(config, sort_keys=False, allow_unicode=True, width=1000)
        # Config aliases are disallowed for externally shared records.
        files = tuple(WorkflowFile.from_text(f, txt) for f, txt in sorted(assets.items()))
        doc = Workflow(
            key=key,
            version=V,
            title=title,
            category=category or topic,
            system=seed,
            authors=authors + " (" + journal + ")",
            doi=doi,
            license=condition,
            tags=("sterling-lab", case, code, level),
            description=memo,
            files=files,
        )
        rev = self.put(doc)
        target = self.dest / "workflows" / key
        team_records.checkout(doc, target)
        r = validate_config_path(str(target / "input.yaml"))
        if not r["ok"]:
            raise ValueError((key, r["issues"]))
        unexpected = [
            w for w in r["warnings"] if w["kind"] not in ("executable", "options", "backend")
        ]
        if unexpected:
            raise ValueError((key, unexpected))
        self.jobs[key] = {
            "id": key,
            "case": case,
            "paper": code,
            "title": title,
            "version": V,
            "revision": rev,
            "seed": seed,
            "frames": len(frames),
            "formula": frames[0].get_chemical_formula(),
            "charge": charge,
            "multiplicity": mult,
            "steps": len(steps),
            "engines": engines,
            "cuda": has_gpu,
            "mode": level,
            "description": notes,
            "doi": doi,
        }
        self.cases[case].append(key)
        return key

    def artifact(self, key, title, content, refs=(), role="member"):
        path = self.tmp / key
        path.write_bytes(content)
        payload = team_objects.upload(path, lambda block: self.client.send(self.project, block))
        return self.put(
            Artifact(
                key=key,
                version=V,
                title=title,
                payload=payload,
                parents=tuple(edge(ref, role, n) for n, ref in enumerate(refs)),
            )
        )

    def finish(self):
        groups = {}
        all_ids = set()

        def group(k, label, kind, abstract, children, refs, **fields):
            if not children:
                raise ValueError("Empty group: " + k)
            entry = dict(
                id=k, title=label, kind=kind, purpose=abstract, children=children, **fields
            )
            ref = self.artifact(
                "unified-" + k, "Unified " + k + " · " + label, canonical(entry), refs, kind
            )
            groups[k] = dict(entry, revision=ref)
            return ref

        extra_refs = {}
        for case, paths in self.extra.items():
            extra_refs[case] = []
            for subpath in paths:
                key = "resources-" + hashlib.sha256(subpath.encode()).hexdigest()[:14]
                rev = self.artifact(
                    key,
                    "Companion for " + case + " · " + Path(subpath).name,
                    (self.dest / subpath).read_bytes(),
                )
                extra_refs[case].append({"revision": rev, "path": subpath})
        for case, (paper, title, purpose) in CASES.items():
            keys = self.cases[case]
            all_ids.update(keys)
            attachments = extra_refs.get(case, [])
            checks = self.checks[case]
            for formula in checks["quantities"]:
                if not {t[0] for t in formula.get("terms", [])} <= set(keys):
                    raise ValueError((case, formula))
            group(
                case,
                title,
                "case",
                purpose,
                keys,
                [self.jobs[k]["revision"] for k in keys] + [r["revision"] for r in attachments],
                paper=paper,
                reference=checks,
                resources=attachments,
            )
        if all_ids != self.jobs.keys():
            raise ValueError("Unattached study")
        for code, (authors, journal, doi, si) in PAPERS.items():
            cases = [k for k, (p, _, _) in CASES.items() if p == code]
            group(
                code,
                authors + " · " + journal,
                "paper",
                "Reconstruct the paper's cases in isolated folders.",
                cases,
                [groups[c]["revision"] for c in cases],
                authors=authors,
                doi=doi,
                data_doi=si,
                publication=journal,
            )
        top = group(
            "sterling",
            "Sterling Lab publication workflows",
            "collection",
            "Six papers, including two preprints. Compare observables within each case.",
            list(PAPERS),
            [groups[k]["revision"] for k in PAPERS],
            format="sterling.study/1",
            version=V,
        )
        summary = team_bundle.export_bundle(self.client, self.project, top, self.dest / "project")
        receipt = team_bundle.inspect_bundle(self.dest / "project")
        if summary["revision"] != receipt["revision"]:
            raise ValueError("Round trip changed the project.")
        print("Built:", len(self.jobs), "workflows in", len(groups), "groups.", receipt)
        (self.dest / "index.json").write_text(
            json.dumps(
                {
                    "format": "sterling.study/1",
                    "version": V,
                    "root": top,
                    "groups": groups,
                    "workflows": self.jobs,
                },
                indent=2,
                ensure_ascii=False,
                allow_nan=False,
            )
            + "\n",
            encoding="utf-8",
        )
        for f in ["study.py", "analysis_tools.py", "METHODS.md", "NOTICE.md", "VALIDATION.md"]:
            shutil.copyfile(HERE / f, self.dest / f)
        shutil.copyfile(HERE / "GUIDE.md.in", self.dest / "README.md")
        shutil.copyfile(ROOT / "LICENSE", self.dest / "LICENSE")
        readme = self.dest / "README.md"
        substitutions = {
            "__ROOT__": top,
            "__JOBS__": len(self.jobs),
            "__VERSION__": V,
            "__RECORDS__": receipt["records"],
            "__STEPS__": sum(j["steps"] for j in self.jobs.values()),
            "__CHECKS__": sum(len(c["quantities"]) for c in self.checks.values()),
        }
        text = readme.read_text(encoding="utf-8")
        for code, value in substitutions.items():
            text = text.replace(code, str(value))
        readme.write_text(text, encoding="utf-8", newline="\n")
        runner = self.dest / "study.py"
        runner.write_text(
            runner.read_text()
            .replace("__ROOT__", top)
            .replace(
                "__INDEX__", hashlib.sha256((self.dest / "index.json").read_bytes()).hexdigest()
            ),
            encoding="utf-8",
            newline="\n",
        )
        self.browse(groups, top)
        from render import browser

        browser(self.dest)

    def browse(self, groups, top):
        summary = [
            "# Sterling Lab workflow index",
            "",
            "Follow a workflow link to its folder. Open "
            + chr(96)
            + "input.yaml"
            + chr(96)
            + " in ChemRefine. "
            + (
                "Each folder includes its own structures and templates. The [study "
                "guide](README.md) covers unified copies and database import."
            ),
            "",
            (
                f"Project revision {chr(96)}{top}{chr(96)}."
                " See [methods and limitations](METHODS.md) and [reuse terms](NOTICE.md)."
            ),
            "",
        ]
        for k, (authors, journal, doi, si) in PAPERS.items():
            summary += [
                f"## {authors} · {journal}",
                "",
                (
                    f"[Publication](https://doi.org/{doi})"
                    f" · [Data or software](https://doi.org/{si}) · Group {chr(96)}{k}{chr(96)}"
                ),
                "",
            ]
            for case in groups[k]["children"]:
                g = groups[case]
                summary += [
                    f"### {case} · {g['title']}",
                    "",
                    g["purpose"],
                    "",
                    g["reference"]["note"],
                    "",
                    "| Workflow | Seed frames | Steps | Method or qualification |",
                    "|---|---:|---:|---|",
                ]
                for slug in g["children"]:
                    w = self.jobs[slug]
                    summary.append(
                        f"| [{w['title']}](workflows/{slug}/) · {chr(96)}{slug}{chr(96)}"
                        f" | {w['frames']} | {w['steps']} | {w['description']} |"
                    )
                summary.append("")
        (self.dest / "WORKFLOWS.md").write_text("\n".join(summary), encoding="utf-8")


def main():
    from protocols import make_workflows

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path, help="Directory containing verified public ZIPs")
    parser.add_argument("destination", type=Path, help="New package directory")
    args = parser.parse_args()
    out = args.destination.absolute()
    out.mkdir(mode=0o700)
    (out / "workflows").mkdir(mode=0o700)
    with tempfile.TemporaryDirectory() as tmp:
        lib = Collection(args.source, out, Path(tmp))
        make_workflows(lib)
        lib.finish()


if __name__ == "__main__":
    main()

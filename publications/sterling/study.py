"""Browse, verify, copy and run the Sterling Lab publication collection.

Opening, verifying, copying, planning and importing do not submit any jobs.
Only 'resume' runs calculations. Use 'resume --only WORKFLOW' to limit a run.
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import json
import math
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

BASE = Path(__file__).resolve().parent
# The release builder writes both digests in this file for an offline integrity check.
ROOT = "2ab4e2723acda86eda57dfc091b01f48359e76798816441a9bfd737d69cfc8cd"
INDEX = "dbda110e51b63e9d903552ebae273f1d2ac7939077a5755567157668f4d3528d"


def digest(b):
    return hashlib.sha256(b).hexdigest()


def entry():
    data = (BASE / "index.json").read_bytes()
    if digest(data) != INDEX:
        raise ValueError("The study index changed. Use a fresh copy.")
    d = json.loads(data)
    if d["root"] != ROOT or d["format"] != "sterling.study/1":
        raise ValueError("Unknown publication index.")
    return d


def members(data, selection):
    """Expand a paper or the whole collection exactly once per underlying calculation."""
    groups = data["groups"]
    rows = data["workflows"]
    ids = {k.lower(): k for k in [*groups, *rows]}
    if selection.lower() not in ids:
        raise ValueError(f"Unknown workflow or study {selection!r}. Try list.")
    result = []
    visited = set()

    def visit(key):
        if key in visited:
            return
        visited.add(key)
        if key in rows:
            result.append(key)
        else:
            for child in groups[key]["children"]:
                visit(child)

    visit(ids[selection.lower()])
    return result


def cases_for(d, selection):
    if selection in d["workflows"]:
        return [d["workflows"][selection]["case"]]
    cases = []

    def visit(k):
        g = d["groups"][k]
        if g["kind"] == "case":
            if k not in cases:
                cases.append(k)
        else:
            for c in g["children"]:
                visit(c)

    visit(selection)
    return cases


def document(rev, project=None, client=None):
    from chemrefine.team import parse_document

    if not re.fullmatch("[a-f0-9]{64}", rev):
        raise ValueError("Invalid revision")
    if client is None:
        data = json.loads((BASE / "project" / "records" / rev).read_bytes())
    else:
        data = client.call("get", project=project, revision=rev)["document"]
    doc = parse_document(data)
    if doc.revision != rev:
        raise ValueError("Changed project record")
    return doc


def payload(rev, project=None, client=None):
    doc = document(rev, project, client)
    parts = [
        doc.payload.check_chunk(
            i,
            (BASE / "project" / "chunks" / h).read_bytes()
            if client is None
            else client.fetch(project, rev, i),
        )
        for i, h in enumerate(doc.payload.chunks)
    ]
    data = b"".join(parts)
    if digest(data) != doc.payload.sha256:
        raise ValueError("Changed companion content")
    return data


def verify(data, deep=False):
    from chemrefine.team_bundle import inspect_bundle

    s = inspect_bundle(BASE / "project")
    if s["revision"] != ROOT:
        raise ValueError("Project and index disagree")
    if deep:
        from chemrefine.agent_tools import validate_config_path
        from chemrefine.team_records import Workflow

        for key, item in data["workflows"].items():
            d = document(item["revision"])
            if not isinstance(d, Workflow) or key != d.key or d.doi != item["doi"]:
                raise ValueError(f"Workflow identity mismatch in {key}")
            path = BASE / "workflows" / key
            for f in d.files:
                p = path / f.path
                if p.resolve() != p or digest(p.read_bytes()) != f.sha256:
                    raise ValueError(f"Changed example {key}/{f.path}")
            v = validate_config_path(str(path / "input.yaml"))
            if not v["ok"]:
                raise ValueError(f"Invalid config {key} {v['issues']}")
        items = {**data["groups"], **data["workflows"]}
        for key, g in data["groups"].items():
            rev = g["revision"]
            if json.loads(payload(rev)) != {k: v for k, v in g.items() if k != "revision"}:
                raise ValueError(f"Wrong manifest for {key}")
            expected = [items[k]["revision"] for k in g["children"]]
            for r in g.get("resources", []):
                expected.append(r["revision"])
                if payload(r["revision"]) != (BASE / r["path"]).read_bytes():
                    raise ValueError(f"Changed resource {r['path']}")
            if [e.target for e in document(rev).edges()] != expected:
                raise ValueError("Invalid membership")
    return s


def install(data, args):
    from chemrefine.team_bundle import import_bundle
    from chemrefine.team_client import connect

    verify(data)
    if args.approve != ROOT:
        raise ValueError("Review the exact revision printed by verify before installing.")
    client = connect(remote=args.remote)
    listing = client.call("projects")
    if args.project not in [x["project"] for x in listing["projects"]]:
        client.call("create", project=args.project)
    receipt = import_bundle(client, args.project, BASE / "project", expected_revision=ROOT)
    print(json.dumps({"actor": listing["actor"], "project": args.project, **receipt}, indent=2))


def inventory(path):
    """Digest inputs and templates only. Keep outputs and user notes out of the definition."""
    names = ["seed.xyz", "input.yaml"] + [
        x.relative_to(path).as_posix() for x in (path / "templates").rglob("*") if x.is_file()
    ]
    out = {}
    for name in sorted(names):
        p = path / name
        if p.resolve() != p or not p.is_file():
            raise ValueError("Only regular input files are supported")
        out[name] = digest(p.read_bytes())
    return out


def copy(data, args):
    import yaml

    from chemrefine.agent_tools import validate_config_path
    from chemrefine.team_records import checkout

    selected = next(
        (k for k in [*data["groups"], *data["workflows"]] if k.lower() == args.selection.lower()),
        None,
    )
    if not selected:
        raise ValueError("Unknown selection. Try list.")
    jobs = members(data, selected)
    project = getattr(args, "project", None)
    remote = getattr(args, "remote", False)
    if remote and not project:
        raise ValueError("Supply --project NAME for a remote checkout.")
    if project:
        from chemrefine.team_client import connect

        client = connect(remote=remote)
        if selected in data["groups"]:
            group = data["groups"][selected]
            if json.loads(payload(group["revision"], project, client)) != {
                k: v for k, v in group.items() if k != "revision"
            }:
                raise ValueError("Database study and selected release differ")
    else:
        verify(data)
        client = None
    target = args.destination.expanduser().absolute()
    if target.parent != target.parent.resolve(strict=True) or not target.parent.is_dir():
        raise ValueError("Use a real parent directory")
    for exe in [args.orca, args.qchem]:
        if exe and (
            not Path(exe).is_absolute() or not Path(exe).is_file() or not os.access(exe, os.X_OK)
        ):
            raise ValueError("Supply an absolute path to an installed executable")
    target.mkdir(mode=0o700, exist_ok=False)
    try:
        checksums = {}
        for key in jobs:
            doc = document(data["workflows"][key]["revision"], project, client)
            if doc.key != key:
                raise ValueError("Wrong workflow revision")
            directory = target / key
            checkout(doc, directory)
            path = directory / "input.yaml"
            cfg = yaml.safe_load(path.read_text(encoding="utf-8"))
            changed = False
            for name, exe in [("orca", args.orca), ("qchem", args.qchem)]:
                if exe and name in cfg.get("executables", {}):
                    cfg["executables"][name] = exe
                    changed = True
            if args.uma:
                for row in cfg["steps"]:
                    options = row.get("options", {})
                    if options.get("model_name") == "uma-s-1":
                        options["model_name"] = args.uma
                        changed = True
            if changed:
                comments = [
                    line
                    for line in path.read_text(encoding="utf-8").splitlines()
                    if line.startswith("#")
                ]
                path.write_text(
                    "\n".join(comments) + "\n" + yaml.safe_dump(cfg, sort_keys=False),
                    encoding="utf-8",
                )
            outcome = validate_config_path(str(path))
            if not outcome["ok"]:
                raise ValueError(str(outcome["issues"]))
            checksums[key] = inventory(directory)
        for case in cases_for(data, selected):
            for entry in data["groups"][case].get("resources", []):
                rel = Path(entry["path"])
                if rel.is_absolute() or ".." in rel.parts or rel.parts[0] != "external":
                    raise ValueError("Invalid resource path")
                p = target / rel
                p.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
                with p.open("xb") as f:
                    f.write(payload(entry["revision"], project, client))
        for f in ["METHODS.md", "NOTICE.md", "LICENSE"]:
            if (BASE / f).is_file():
                shutil.copyfile(BASE / f, target / f)
        marker = {
            "root": ROOT,
            "selection": selected,
            "workflows": checksums,
            "uma_override": args.uma,
        }
        (target / "study.json").write_text(json.dumps(marker, indent=2) + "\n", encoding="utf-8")
    except BaseException:
        shutil.rmtree(target, ignore_errors=True)
        raise
    print(f"Copied {len(jobs)} workflows to {target}. No computations submitted.")


def workspace(data, path):
    path = path.expanduser().resolve(strict=True)
    marker = json.loads((path / "study.json").read_text(encoding="utf-8"))
    if marker["root"] != ROOT:
        raise ValueError("Use the same publication release as the study")
    selection = marker["selection"]
    ids = members(data, selection)
    if set(marker["workflows"]) != set(ids):
        raise ValueError("Study membership changed")
    for k in ids:
        if (path / k).resolve() != path / k:
            raise ValueError("Unexpected workflow folder")
    return path, marker, ids


def choose(data, ids, only):
    if not only:
        return ids
    sel = set()
    for target in only:
        keys = members(data, target)
        if not set(keys) <= set(ids):
            raise ValueError("Selection is outside the copied study")
        sel.update(keys)
    return [k for k in ids if k in sel]


def configure(data, args):
    """Bind executable paths in a checked working copy without altering its science."""
    import yaml

    from chemrefine import io
    from chemrefine.config import Config

    root, marker, keys = workspace(data, args.directory)
    paths = {k: v for k, v in (("orca", args.orca), ("qchem", args.qchem)) if v}
    if not paths:
        raise ValueError("Provide --orca or --qchem")
    for v in paths.values():
        if not Path(v).is_absolute() or not Path(v).is_file() or not os.access(v, os.X_OK):
            raise ValueError("Expected an executable's absolute path")
    todo = []
    for key in keys:
        folder = root / key
        if inventory(folder) != marker["workflows"][key]:
            raise ValueError(f"Local edits in {key}. Kept the existing files.")
        path = folder / "input.yaml"
        raw = path.read_bytes()
        text = raw.decode("utf-8")
        config = yaml.safe_load(text)
        changes = {
            k: v
            for k, v in paths.items()
            if k in config.get("executables", {}) and config["executables"][k] != v
        }
        if not changes:
            continue
        config["executables"].update(changes)
        Config.model_validate(config)
        comments = [line for line in text.splitlines() if line.startswith("#")]
        content = ("\n".join(comments) + "\n" + yaml.safe_dump(config, sort_keys=False)).encode()
        marker["workflows"][key]["input.yaml"] = digest(content)
        todo.append((path, raw, content))
    manifest = root / "study.json"
    if manifest.is_symlink():
        raise ValueError("Use a regular study.json")
    changed = []
    try:
        for path, raw, content in todo:
            if path.read_bytes() != raw:
                raise ValueError("The working copy changed during configuration")
            io.atomic_write(path, content, mode=0o600)
            changed.append((path, raw))
        io.atomic_write(manifest, (json.dumps(marker, indent=2) + "\n").encode(), mode=0o600)
    except BaseException:
        for path, raw in changed:
            io.atomic_write(path, raw, mode=0o600)
        raise
    print(f"Updated paths in {len(todo)} inputs. No jobs submitted.")


def execute(data, args):
    from chemrefine.agent_tools import validate_config_path

    path, marker, ids = workspace(data, args.directory)
    jobs = choose(data, ids, args.only)
    problems = []
    for key in jobs:
        cfg = path / key / "input.yaml"
        result = validate_config_path(str(cfg))
        if not result["ok"]:
            problems.append(f"{key}: {result['issues']}")
        if inventory(path / key) != marker["workflows"][key]:
            print(f"{key}: local edits since copy, check numerical comparability", file=sys.stderr)
        for w in result["warnings"]:
            print(f"{key}: {w['message']}", file=sys.stderr)
            if w["kind"] == "executable":
                problems.append(f"{key}: program missing")
    if problems and args.command == "resume":
        raise ValueError("Fix before execution: " + "; ".join(problems))
    if args.command == "plan":
        print(
            f"{len(jobs)} independent workflows. Config validation and dry runs only.", flush=True
        )
    for i, key in enumerate(jobs, 1):
        command = [sys.executable, "-m", "chemrefine", "resume", str(path / key / "input.yaml")]
        if args.command == "plan":
            command.append("--dry-run")
        if args.maxcores is not None:
            command.extend(["--maxcores", str(args.maxcores)])
        print(f"[{i}/{len(jobs)}] {key}", flush=True)
        subprocess.run(command, check=True)  # noqa: S603 - local interpreter and explicit CLI arguments
    if problems:
        print(f"{len(problems)} prerequisites need attention before execution.", file=sys.stderr)


def report(data, args):
    from analysis_tools import compare, measured, set_estimates

    from chemrefine.errors import ChemRefineError

    path, marker, keys = workspace(data, args.directory)
    reviews = {}
    for pair in args.reviewed_soft_mode:
        key, sep, mode = pair.partition("=")
        if (
            not sep
            or not mode.isdecimal()
            or key not in keys
            or not key.startswith("j6-")
            or key in reviews
            or key == "j6-screen"
        ):
            raise ValueError(
                "Specify one J6 calculation and mode index per review, e.g. j6-bts-5=7"
            )
        reviews[key] = int(mode)
    obs = {}
    runs = []
    metrics = []
    for k in keys:
        folder = path / k
        status = "missing"
        msg = "No output yet"
        if (folder / "outputs" / "steps.csv").is_file():
            try:
                if inventory(folder) != marker["workflows"][k]:
                    raise ValueError(
                        "Inputs edited after copying. Check the intended reference separately."
                    )
                obs[k], msg = measured(
                    k, folder, data["workflows"][k], reviewed_mode=reviews.get(k)
                )
                status = "manual review" if msg else "read"
            except (ValueError, TypeError, KeyError, IndexError, OSError, ChemRefineError) as exc:
                status = "unavailable"
                msg = str(exc)
        runs.append({"id": k, "status": status, "note": msg, "observed": obs.get(k, {})})
    cases = cases_for(data, marker["selection"])
    supplements = {}
    for c in cases:
        ref = data["groups"][c]["reference"]
        for m in ref["quantities"]:
            if not {t[0] for t in m["terms"]}.issubset(keys):
                continue
            metrics.append(
                {
                    "case": c,
                    "name": m["name"],
                    "unit": m["unit"],
                    "reference": m["reference"],
                    **compare(m, obs),
                }
            )
        if c == "J4" and marker["selection"] in data["groups"]:
            model = ref["set_model"]
            supplements[c] = {
                "description": "S53 literal printed model, independent of new DFT results",
                "calculated_endpoints": set_estimates(model),
                **model,
            }
        if c == "C1":
            for direction in ["reduction", "oxidation"]:
                pairs = [m for m in metrics if m["case"] == "C1" and m["name"].endswith(direction)]
                if len(pairs) == 16 and all(m["value"] is not None for m in pairs):
                    err = [pairs[i]["value"] - pairs[i + 1]["value"] for i in range(0, 16, 2)]
                    supplements.setdefault(c, {})[direction] = {
                        "MAE_eV": sum(map(abs, err)) / 8,
                        "RMSE_eV": math.sqrt(sum(v * v for v in err) / 8),
                    }
    if marker.get("uma_override"):
        supplements["model_change"] = (
            "Alternate UMA model: " + marker["uma_override"] + ". Compare as an adaptation."
        )
    result = {
        "revision": ROOT,
        "selection": marker["selection"],
        "jobs": runs,
        "quantities": metrics,
        "additional": supplements,
    }
    if args.json:
        print(json.dumps(result, indent=2, ensure_ascii=False, allow_nan=False))
    else:
        print(f"Read {len(obs)} of {len(keys)} calculation outputs. Missing terms are excluded.")
        for m in metrics:
            if m["value"] is None:
                continue
            delta = (
                "no matched reference"
                if m["difference"] is None
                else f"difference {m['difference']:+.8g}"
            )
            print(f"{m['case']}  {m['name']}: {m['value']:.10g} {m['unit']} ({delta})")
        for j in runs:
            if j["note"] and j["status"] != "missing":
                print(j["id"], j["note"])
        if supplements:
            print(json.dumps(supplements, indent=2))
    if args.strict and (
        len(obs) != len(keys)
        or any(q["missing"] for q in metrics)
        or any(not x for x in obs.values())
    ):
        raise ValueError("Study is incomplete")


def decane(data, args):
    """Create fresh fitting copies without editing any pilot results."""
    import yaml
    from analysis_tools import sampling_sets
    from ase.io import write

    root, marker, ids = workspace(data, args.directory)
    if "c7-prepare" not in ids:
        raise ValueError("Copy C7 or chemrefine and run c7-prepare first.")
    src = root / "c7-prepare" / "outputs" / "step1_minima"
    sets = sampling_sets(src, 470)
    args.selection = "C7"
    args.qchem = None
    copy(data, args)
    new = args.destination.expanduser().absolute()
    try:
        marker = json.loads((new / "study.json").read_text())
        for kind, frames in sets.items():
            for mode in ("scratch", "tune"):
                k = f"c7-{kind}-{mode}"
                p = new / k
                write(p / "seed.xyz", frames, format="xyz")
                template = p / "templates/step2.yaml"
                # Honor a named update target with whole epochs. Actual optimizer
                # updates also depend on replay and the trainer's batch dropping.
                train = len(frames) - 2 * int(len(frames) * 0.1)
                epochs = math.ceil(3200 / max(1, train // 10))
                template.write_text(
                    template.read_text().replace("max_num_epochs: 20", f"max_num_epochs: {epochs}")
                )
                config = p / "input.yaml"
                comment = (
                    f"# {len(frames)} DFT-derived decane frames from c7-prepare."
                    " Check actual optimizer updates.\n"
                )
                config.write_text(
                    comment
                    + yaml.safe_dump(
                        yaml.safe_load(config.read_text(encoding="utf-8")), sort_keys=False
                    )
                )
                marker["workflows"][k] = inventory(p)
        marker["prepared_from"] = "c7-prepare"
        (new / "study.json").write_text(json.dumps(marker, indent=2) + "\n")
        print(
            "DFT training inputs created. Use --only with the six desired fits. The "
            "new copy includes unrun preparation workflows."
        )
    except BaseException:
        shutil.rmtree(new, ignore_errors=True)
        raise


def surface(data, args):
    """Prepare a stand-alone grid from explicit H-H distances."""
    from tempfile import TemporaryDirectory

    from chemrefine.agent_tools import validate_config_path
    from chemrefine.team_records import checkout

    ids = members(data, "H3")
    if args.method not in ids:
        raise ValueError("Use a single H3 calculation ID")
    if args.stride < 1 or args.start < 0 or args.limit < 1:
        raise ValueError("Invalid grid range")
    verify(data)
    dest = args.destination.expanduser().absolute()
    if dest.exists() or dest.is_symlink() or dest.parent.resolve(strict=True) != dest.parent:
        raise ValueError("Use a new directory with an existing, unlinked parent")
    doc = document(data["workflows"][args.method]["revision"])
    # Keep the CSV's original position and both distances. Ignore energy labels
    # and never join the separate trajectory download by row number.
    with TemporaryDirectory(dir=dest.parent) as temp:
        work = Path(temp) / "batch"
        checkout(doc, work)
        count = 0
        with (
            args.file.open(encoding="utf-8-sig", newline="") as source,
            (work / "seed.xyz").open("w", encoding="utf-8") as out,
            (work / "points.csv").open("x", encoding="utf-8", newline="") as points,
        ):
            writer = csv.writer(points)
            writer.writerow(["frame", "csv_row_zero_based", "left_A", "right_A"])
            rows = csv.DictReader(source)
            if (
                not rows.fieldnames
                or rows.fieldnames.count("x") != 1
                or rows.fieldnames.count("y") != 1
            ):
                raise ValueError("Supply a two-distance CSV with x and y headers in Å")
            for n, row in enumerate(rows):
                if n < args.start or (n - args.start) % args.stride:
                    continue
                x, y = float(row["x"]), float(row["y"])
                if not (0.1 < x <= 100 and 0.1 < y <= 100):
                    raise ValueError(f"Bad distances in data row {n}")
                out.write(
                    f"3\nCollinear H3 doublet | source row {n}"
                    f"\nH 0 0 {-x:.12f}\nH 0 0 0\nH 0 0 {y:.12f}\n"
                )
                writer.writerow([count, n, x, y])
                count += 1
                if count == args.limit:
                    break
        if not count:
            raise ValueError("Selection contains no rows")
        outcome = validate_config_path(str(work / "input.yaml"))
        if not outcome["ok"]:
            raise ValueError(str(outcome["issues"]))
        dest.mkdir(mode=0o700)
        try:
            for item in work.iterdir():
                item.rename(dest / item.name)
        except BaseException:
            shutil.rmtree(dest, ignore_errors=True)
            raise
    print(
        f"Prepared {count} grid points. Review {dest / 'input.yaml'}"
        " and use chemrefine resume on that configuration."
    )


def parser():
    p = argparse.ArgumentParser(description=__doc__)
    sub = p.add_subparsers(dest="command", required=True)
    q = sub.add_parser("list", help="Find an individual calculation or a unified study.")
    q.add_argument("query", nargs="?", default="")
    q.add_argument("--all", action="store_true", help="Include individual calculations.")
    sub.add_parser("verify", help="Verify the bundle, source copies and YAML offline.")
    q = sub.add_parser("configure", help="Set local program paths in an extracted study.")
    q.add_argument("directory", type=Path)
    q.add_argument("--orca")
    q.add_argument("--qchem")
    q = sub.add_parser(
        "surface", help="Prepare an H3 path or grid batch from the authors' distance CSVs."
    )
    q.add_argument("method", help="One H3 workflow, e.g. h3-pyscf, h3-cas or h3-ccsdt")
    q.add_argument("file", type=Path)
    q.add_argument("destination", type=Path)
    q.add_argument("--start", type=int, default=0)
    q.add_argument("--limit", type=int, default=100)
    q.add_argument("--stride", type=int, default=1)
    q = sub.add_parser(
        "spectrum", help="Convert a completed ORCA 6 ECD or UV\u2013visible table to CSV."
    )
    q.add_argument("file", type=Path)
    q.add_argument("--kind", choices=["ecd", "sticks", "uv"], default="ecd")
    q = sub.add_parser(
        "mode",
        help=("Inspect a calculated mode, its strongest atomic motions and bond projections."),
    )
    q.add_argument("config", type=Path)
    q.add_argument("index", type=int)
    q.add_argument("--step", type=int, default=1)
    q.add_argument("--structure", default="0")
    q = sub.add_parser("trajectory", help="Measure an isolated decane XYZ or ASE trajectory.")
    q.add_argument("file", type=Path)
    q = sub.add_parser("install", help="Import the verified project into a ChemRefine database.")
    q.add_argument("--approve", required=True, help="Project root shown by verify.")
    q.add_argument("--project", default="sterling-lab")
    q.add_argument(
        "--remote",
        action="store_true",
        help="Use the configured team service instead of local storage.",
    )
    for name in ("copy", "decane"):
        q = sub.add_parser(
            name,
            help=(
                "Copy one calculation, case, paper or the collection."
                if name == "copy"
                else "Derive training sets from completed c7-prepare frequencies."
            ),
        )
        if name == "copy":
            q.add_argument("selection")
            q.add_argument("--qchem")
            q.add_argument(
                "--project", help="Read pinned revisions from this database instead of the ZIP."
            )
            q.add_argument(
                "--remote",
                action="store_true",
                help="Read --project on the configured team service.",
            )
        else:
            q.add_argument("directory", type=Path)
        q.add_argument("destination", type=Path)
        q.add_argument("--orca", help="Absolute ORCA executable in a private working copy.")
        q.add_argument("--uma", help="Explicit alternate FAIRChem checkpoint name for UMA steps.")
    for name in ("plan", "resume", "report"):
        q = sub.add_parser(
            name,
            help={
                "plan": "Dry-run without submission.",
                "resume": "Execute selected workflows sequentially with cache reuse.",
                "report": "Compare saved results with the matching references.",
            }[name],
        )
        q.add_argument("directory", type=Path)
        if name == "report":
            q.add_argument("--json", action="store_true")
            q.add_argument(
                "--reviewed-soft-mode",
                action="append",
                default=[],
                metavar="ID=INDEX",
                help=(
                    "J6 only. Accept one inspected additional imaginary mode smaller than 50 "
                    "cm⁻¹, following SI S82."
                ),
            )
            q.add_argument(
                "--strict", action="store_true", help="Exit nonzero for incomplete observations."
            )
        else:
            q.add_argument(
                "--only", action="append", help="Restrict the selection. May be repeated."
            )
            q.add_argument("--maxcores", type=int)
    return p


def main():
    args = parser().parse_args()
    d = entry()
    if args.command == "mode":
        from chemrefine.agent_tools import analyze_mode

        mode = analyze_mode(str(args.config), args.step, args.structure, args.index)
        print(
            json.dumps(
                {name: value for name, value in mode.items() if name != "frequencies"},
                indent=2,
                allow_nan=False,
            )
        )
        return
    if args.command == "spectrum":
        from analysis_tools import cd_curve, spectrum

        transitions = spectrum(args.file, circular=args.kind != "uv")
        writer = csv.writer(sys.stdout, lineterminator="\n")
        if args.kind == "ecd":
            writer.writerow(["energy_eV", "wavelength_nm", "signed_strength_per_eV"])
            writer.writerows(cd_curve(transitions, stop=max(e for e, _ in transitions) + 1.0))
        else:
            writer.writerow(
                [
                    "energy_eV",
                    "oscillator_strength" if args.kind == "uv" else "rotatory_strength_1e40_cgs",
                ]
            )
            writer.writerows(transitions)
        return
    if args.command == "trajectory":
        from analysis_tools import measure_trajectory

        writer = csv.writer(sys.stdout, lineterminator="\n")
        writer.writerow(
            ["frame", "RMSD_A", "Rg_A"]
            + [f"CC{i + 1}_A" for i in range(9)]
            + [f"torsion{i + 1}_deg" for i in range(7)]
        )
        writer.writerows(measure_trajectory(args.file))
        return
    if args.command == "list":
        tokens = args.query.lower().split()
        for k, item in d["groups"].items():
            if all(t in str(item).lower() for t in tokens):
                print(f"{k:20} {len(members(d, k)):3} workflows   {item['title']}")
        if args.all or tokens:
            for k, item in d["workflows"].items():
                if all(t in str(item).lower() for t in tokens):
                    print(f"{k:40} {item['title']} ({item['mode']})")
        return
    if args.command == "verify":
        print(json.dumps(verify(d, True), indent=2))
        return
    {
        "copy": copy,
        "configure": configure,
        "install": install,
        "plan": execute,
        "resume": execute,
        "report": report,
        "decane": decane,
        "surface": surface,
    }[args.command](d, args)


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, KeyError, subprocess.CalledProcessError, ImportError) as exc:
        raise SystemExit(str(exc)) from None

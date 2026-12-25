"""Exercise the standalone release with a disposable local project and viewer.

Run against a built pack you trust. No remote service or chemistry jobs are used.
"""

from __future__ import annotations

import argparse
import hashlib
import importlib.util
import json
import os
import secrets
import subprocess
import sys
import tempfile
from collections import Counter
from pathlib import Path

import yaml
from ase.io import iread
from rdkit import Chem
from rdkit.Chem.rdMolDescriptors import CalcMolFormula

from chemrefine import team_bundle, team_records
from chemrefine.errors import ConfigError
from chemrefine.team import Team, parse_document
from chemrefine.team_client import Client


def require(ok, label):
    if not ok:
        raise ValueError(label)


def files(folder):
    return {
        p.relative_to(folder).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest()
        for p in folder.rglob("*")
        if p.is_file()
    }


def viewer_test(base, temp, index):
    srv = Team.local(temp / "db")
    client = Client(local=srv)
    project = "test-lab"
    client.call("create", project=project)
    client.call("grant", project=project, user="reader", role="viewer")
    opts = {"project": project, "revision": index["root"]}
    verify = team_bundle.inspect_bundle(base / "project")
    for attempt in range(2):
        r = team_bundle.import_bundle(
            client, project, base / "project", expected_revision=index["root"]
        )
        require(r["created"] == (0 if attempt else verify["records"]), "Idempotent import")
    require(not srv.call("reader", "search", project=project)["records"], "No draft visibility")
    preview = client.call("preview", **opts)
    require(len(preview["records"]) == verify["records"], "Closure on review")
    client.call("publish", **opts, approve=preview["approval"])
    visible = srv.call("reader", "graph", **opts)
    require(len(visible["nodes"]) == verify["records"], "Incomplete viewer access")
    seen = []
    for offset in range(0, verify["records"], 50):
        seen.extend(
            srv.call("reader", "search", project=project, kind="workflow", limit=50, offset=offset)[
                "records"
            ]
        )
    require({r["key"] for r in seen} == set(index["workflows"]), "Viewer pagination")
    for k, entry in index["workflows"].items():
        obj = parse_document(
            srv.call("reader", "get", project=project, revision=entry["revision"])["document"]
        )
        require(isinstance(obj, team_records.Workflow) and obj.key == k, k)
        target = temp / "reader" / k
        target.parent.mkdir(exist_ok=True)
        team_records.checkout(obj, target)
        require(files(target) == files(base / "workflows" / k), k + " checkout")
        cfg = yaml.safe_load((target / "input.yaml").read_text(encoding="utf-8"))
        require(cfg["dispatch"] == "local" and cfg["max_cores"] <= 4, "Unbounded job")
        frames = 0
        for a in iread(target / "seed.xyz", index=":", format="xyz"):
            frames += 1
            if k.startswith("c1-panel-"):
                require(
                    CalcMolFormula(Chem.MolFromSmiles(entry["seed"])) == a.get_chemical_formula(),
                    k + " substrate mismatch",
                )
            for j, s in enumerate(cfg["steps"]):
                electrons = (
                    sum(a.numbers)
                    + (17 if k == "c6-dock" and j > 0 else 0)
                    - s.get("charge", cfg["charge"])
                )
                require(
                    (electrons + s.get("multiplicity", cfg["multiplicity"])) % 2 == 1,
                    k + " spin parity",
                )
        require(frames == entry["frames"], k + " frames")
    require(
        len(srv.call("reader", "search", project=project, query="unified")["records"]) == 22,
        "Unified entries",
    )
    require(
        len(srv.call("reader", "search", project=project, query="10.1021/jacs.6c02960")["records"])
        == 29,
        "Wang DOI",
    )
    fresh = temp / "exported"
    team_bundle.export_bundle(client, project, index["root"], fresh)
    require(files(fresh) == files(base / "project"), "Re-export lost bytes")
    example = next((fresh / "records").iterdir())
    example.write_bytes(example.read_bytes() + b" ")
    try:
        team_bundle.inspect_bundle(fresh)
    except ConfigError:
        pass
    else:
        raise ValueError("Changed project accepted")
    print("Reader checked out every workflow. Export matched. Tampering was rejected.", flush=True)


def cli_test(base, temp, index, web):
    cmd = [sys.executable, str(base / "study.py")]
    subprocess.run([*cmd, "verify"], check=True)  # noqa: S603 - isolated CLI test using the active Python
    dest = temp / "all"
    subprocess.run([*cmd, "copy", "sterling", str(dest)], check=True)  # noqa: S603 - isolated CLI test using the active Python
    require(
        {p.name for p in dest.iterdir() if p.is_dir() and p.name != "external"}
        == index["workflows"].keys(),
        "All membership",
    )
    p = dest / "j1-phsh" / "input.yaml"
    orig = p.read_bytes()
    conflict = subprocess.run([*cmd, "copy", "H3", str(dest)], capture_output=True)  # noqa: S603 - isolated CLI test using the active Python
    require(conflict.returncode and p.read_bytes() == orig, "Overwrote existing directory")
    if not web:
        return
    from chemrefine.gui.app import create_app

    os.environ.update(HOME=str(temp), XDG_DATA_HOME=str(temp / "gui-data"))
    listing = subprocess.run(  # noqa: S603 - isolated CLI test using the active Python
        [*cmd, "install", "--approve", index["root"]], capture_output=True, text=True, check=True
    )
    require(json.loads(listing.stdout)["created"] > 0, "Installation")
    from_db = temp / "database-copy"
    subprocess.run(  # noqa: S603 - same isolated CLI test
        [*cmd, "copy", "sterling", str(from_db), "--project", "sterling-lab"], check=True
    )
    require(files(from_db) == files(dest), "Database checkout differs from the full study")
    session = secrets.token_hex(32)
    app = create_app(token=session).test_client()
    opts = {"remote": False, "project": "sterling-lab"}
    for kind, query in [
        ("artifact", "unified"),
        ("workflow", "thiophenol"),
        ("workflow", "10.48550/arXiv.2609.28711"),
    ]:
        r = app.post(
            "/api/team/search",
            headers={"X-ChemRefine-Token": session},
            json={**opts, "kind": kind, "query": query},
        )
        require(r.status_code == 200 and r.json["records"], f"GUI search {r.status_code} {r.json}")
    rev = index["workflows"]["h3-pyscf"]["revision"]
    r = app.post(
        "/api/team/get",
        headers={"X-ChemRefine-Token": session},
        json={**opts, "revision": rev},
    )
    require(r.status_code == 200 and r.json["document"]["key"] == "h3-pyscf", "GUI get")
    print("GUI search and workflow detail passed.", flush=True)


def analysis_test(base, index):
    spec = importlib.util.spec_from_file_location("analysis_under_test", base / "analysis_tools.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    require(
        abs(
            module.spin_project(-5418.09917761426, -5418.07231458502, 0.444812, 2.014701)
            + 5418.106788978988
        )
        < 1e-9,
        "Spin projection",
    )
    try:
        module.spin_project(-1, -2, 2, 2)
    except ValueError:
        pass
    else:
        raise ValueError("Invalid projection accepted")
    model = index["groups"]["J4"]["reference"]["set_model"]
    require(
        all(
            abs(x - y) < 1e-8
            for x, y in zip(module.set_estimates(model), [22.05, 25.525], strict=True)
        ),
        "SET equations",
    )
    rows = list(module.cd_curve([(2.4, -1)]))
    peak = min(rows, key=lambda row: row[-1])
    require(
        abs(peak[0] - 2.0) < 1e-8 and abs(sum(r[-1] for r in rows) * 0.002 + 1) < 1e-6,
        "ECD shift and area",
    )
    formulas = {
        k: Counter(
            next(
                iread(base / "workflows" / k / "seed.xyz", index=":", format="xyz")
            ).get_chemical_symbols()
        )
        for k in index["workflows"]
    }
    for c in index["groups"].values():
        if c["kind"] != "case":
            continue
        for metric in c["reference"]["quantities"]:
            require(module.compare(metric, {})["value"] is None, "Implicit zero")
            if len(metric["terms"]) < 2:
                continue
            atoms = Counter()
            for k, field, coef in metric["terms"]:
                comp = formulas[k].copy()
                if k == "c6-shells":
                    n = int(field[1:])
                    comp.update({"H": 2 * n, "O": n})
                for symbol, number in comp.items():
                    atoms[symbol] += coef * number
            require(not any(atoms.values()), f"Unbalanced comparison {metric['name']}: {atoms}")
    print("Stoichiometry, spin projection, missing values, SET and ECD checks passed.", flush=True)


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("release", type=Path)
    p.add_argument("--gui", action="store_true")
    args = p.parse_args()
    base = args.release.resolve(strict=True)
    data = json.loads((base / "index.json").read_bytes())
    require(len(data["groups"]) == 22, "Group count")
    require(
        set(data["groups"]["sterling"]["children"])
        == {"chemrefine", "sulfur", "cyclopropanation", "nickel", "hydrogen", "lewis"},
        "Paper count",
    )
    with tempfile.TemporaryDirectory() as scratch:
        d = Path(scratch).resolve()
        analysis_test(base, data)
        viewer_test(base, d, data)
        cli_test(base, d, data, args.gui)


if __name__ == "__main__":
    main()

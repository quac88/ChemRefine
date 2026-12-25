"""Verify a collected Slurm snapshot, display its scientific result and export a minimal receipt."""

from __future__ import annotations

import csv
import hashlib
import io as streams
import json
import math
import shlex
import subprocess
import tempfile
from datetime import UTC, datetime
from itertools import islice
from pathlib import Path
from typing import Annotated, Any

from pydantic import Field, ValidationError

from chemrefine import __version__, cluster, compute, io, portable_files, remote, workflows
from chemrefine import remote_wire as wire
from chemrefine.errors import ConfigError

_LIMIT = 16 * 1024**2
_Safe = Annotated[str, Field(pattern=r"^[A-Za-z0-9][a-zA-Z0-9_.+-]{0,95}$")]


class Accounting(wire.Record):
    """Restrict accounting output to an exact scheduler row and bounded display values."""

    job_id: cluster.JobID
    job_name: _Safe
    cluster: _Safe
    partition: _Safe
    cpus: str = Field(pattern=r"^[0-9]{1,8}$")
    state: _Safe
    exit: str = Field(pattern=r"^[0-9]{1,4}:[0-9]{1,4}$")
    elapsed: str = Field(pattern=r"^[0-9:-]{1,24}$")


def _account(row: dict[str, Any], root: Path) -> dict[str, Any] | None:
    """Cache a validated final accounting row, never treating disappearance as success."""
    job_name, binding, _ = cluster.result_identity(row["run_id"])
    cache = root / "accounting.json"
    cached = not io.absent(cache)
    if cached:
        info = wire.load(cache, Accounting)
    else:
        try:
            host = cluster.bound_host(row["profile"], binding)
            raw = cluster.inspect(
                host, {"action": "account", "job_id": row["job_id"], "job_name": job_name}
            )
        except ConfigError:
            return None
        if not raw:
            return None
        try:
            info = Accounting.model_validate(raw)
        except ValidationError:
            raise ConfigError(
                "Unrecognized accounting response. Keep the original results."
            ) from None
    if (
        info.job_id != row["job_id"]
        or info.job_name != job_name
        or info.partition != row["partition"]
    ):
        raise ConfigError("The scheduler record does not match this run.")
    if (
        not cached
        and row["scratch"] is not None
        and info.state == "COMPLETED"
        and info.exit == "0:0"
    ):
        wire.save(cache, info)
    return info.model_dump()


def _table(body: bytes, water: bool) -> tuple[float | None, int]:
    """Read a ChemRefine energy table and require a single electronic row for the reference."""
    try:
        reader = csv.DictReader(streams.StringIO(body.decode("utf-8")))
        count = 0
        last = None
        for entry in reader:
            count += 1
            if water and (entry["Step"] != "1" or entry["Energy type"] != "electronic"):
                raise ValueError
            value = entry["Energy (Hartree)"]
            last = float(value) if value else None
            if last is not None and not math.isfinite(last):
                raise ValueError
        if water and (count != 1 or last is None):
            raise ValueError
    except (csv.Error, KeyError, ValueError, TypeError):
        raise ConfigError(
            "The verified snapshot does not contain the expected energy table."
        ) from None
    return last, count


def report(run_id: str, index: int = 0) -> tuple[dict[str, Any], bytes]:
    """Check the snapshot and seed against the local receipt before displaying or exporting."""
    row = cluster.status(run_id)
    if (
        row["state"] != "complete"
        or not row["job_id"]
        or not row["result_sha256"]
        or not 0 <= index < row["workflows"]
    ):
        raise ConfigError("Collect a complete workflow before opening its report.")
    root = wire.directory("cluster-client", run_id)
    base = root / "results"
    if (
        wire.pack(base) != row["result_sha256"]
        or wire.pack(root / "inputs") != row["payload_sha256"]
    ):
        raise ConfigError("A local copy changed. Preserve it separately and collect the same job.")
    work = base / f"{index:06d}"
    if not io.file_there(work / "success") or (work / "status").read_bytes().strip() != b"0":
        raise ConfigError("Worker success was not confirmed.")
    reference = workflows.slurm_reference()
    water = row["payload_sha256"] == reference["payload"]
    if (
        water
        and (work / "step1.xyz").read_bytes() != workflows.water_inputs()["step1.xyz"].encode()
    ):
        raise ConfigError("Returned geometry does not match the reference.")
    path = work / "outputs/steps.csv"
    if not io.file_there(path) or path.stat().st_size > _LIMIT:
        raise ConfigError("Open the full result folder to inspect this workflow's output.")
    body = path.read_bytes()
    energy, count = _table(body, water)
    _, _, scope = cluster.result_identity(run_id)
    data = {
        "software": "ChemRefine " + __version__,
        "desktop_revision": scope.desktop_revision if scope else None,
        "desktop_build": scope.desktop_build if scope else None,
        "scratch": row["scratch"],
        "created_utc": datetime.fromtimestamp(row["created"], UTC).isoformat(timespec="seconds"),
        "worker_sha256": scope.worker_sha256 if scope else None,
        "run_id": run_id,
        "job_id": row["job_id"],
        "state": row["state"],
        "partition": row["partition"],
        "requested_cpus": row["cpus"],
        "requested_gpus": row["gpus"],
        "requested_ram_gb": row["memory_gb"],
        "requested_minutes": row["minutes"],
        "allocation_accounting": _account(row, root),
        "workflow": reference["title"] if water else "Workflow " + str(index + 1),
        "workflow_index": index,
        "rows": count,
        "energy_hartree": energy,
        "water": water,
        "study_sha256": row["digest"],
        "payload_sha256": row["payload_sha256"],
        "result_sha256": row["result_sha256"],
        "table_sha256": hashlib.sha256(body).hexdigest(),
        "verified_utc": datetime.now(UTC).isoformat(timespec="seconds"),
        "files": wire.file_count(base),
    }
    if water and energy is not None:
        difference = abs(energy - reference["energy_hartree"])
        data.update(
            reference_hartree=reference["energy_hartree"],
            absolute_difference_hartree=difference,
            tolerance_hartree=reference["tolerance_hartree"],
            agrees=difference <= reference["tolerance_hartree"],
        )
    return data, body


def preview(table: bytes) -> list[dict[str, str]]:
    """Show a bounded excerpt in the app without adding table contents to exported JSON."""
    fields = ("Step", "Conformer", "Energy (Hartree)", "Energy type")
    rows = csv.DictReader(streams.StringIO(table.decode("utf-8")))
    return [{key: (item.get(key) or "")[:64] for key in fields} for item in islice(rows, 50)]


def _pair(run_id: str, index: int) -> dict[str, bytes]:
    """Export only the public report and the selected verified table, with no machine paths."""
    info, body = report(run_id, index)
    name = "G2-report.json" if info["water"] else "Slurm-report.json"
    return {name: json.dumps(info, indent=2, allow_nan=False).encode() + b"\n", "steps.csv": body}


def export(run_id: str, index: int, parent: str) -> str:
    """Atomically save a new report folder. Never overwrite an existing export."""
    pair = _pair(run_id, index)
    dest = io.expand_user_path(parent)
    if (
        not dest.is_absolute()
        or not io.dir_there(dest)
        or dest.resolve().is_relative_to(wire.home("cluster-client").resolve())
    ):
        raise ConfigError("Choose an existing folder outside the verified results for the report.")
    folder = dest / f"ChemRefine-{run_id}-{index + 1}"
    with io.user_write(folder), tempfile.TemporaryDirectory(dir=dest) as temp:
        stage = Path(temp) / "report"
        portable_files.mkdir_private(stage)
        for name, data in pair.items():
            io.write_tree_file(stage / name, data, mode=0o600)
        if not io.absent(folder):
            raise ConfigError("An export already exists. Choose a different parent folder.")
        stage.rename(folder)
    return str(folder)


_SEND = """import json,hashlib,os,re,sys,tempfile
from pathlib import Path
os.umask(0o077)
base=Path.home().resolve(strict=True)/"ChemRefine-reports"
base.mkdir(mode=0o700,exist_ok=True)
if (base.resolve()!=base or base.stat().st_uid!=os.geteuid() or base.stat().st_mode&0o077):
    sys.exit(4)
header=json.loads(sys.stdin.buffer.readline(2048))
if (not re.fullmatch("[0-9a-f]{20}-[1-9][0-9]{0,5}",header["folder"])
        or len(header["files"])!=2 or header["files"][1][0]!="steps.csv"):
    sys.exit(4)
target=base/header["folder"]
if target.exists() or target.is_symlink():
    sys.exit(5)
with tempfile.TemporaryDirectory(dir=base) as tmp:
    staging=Path(tmp)/"report"
    staging.mkdir(mode=0o700)
    for name,size,digest in header["files"]:
        if name not in ("G2-report.json","Slurm-report.json","steps.csv") or not 0<size<=16777216:
            sys.exit(4)
        data=sys.stdin.buffer.read(size)
        if len(data)!=size or hashlib.sha256(data).hexdigest()!=digest:
            sys.exit(4)
        with (staging/name).open("xb") as dest:
            dest.write(data)
    if sys.stdin.buffer.read(1):
        sys.exit(4)
    staging.rename(target)
print("verified")
"""


def send(run_id: str, index: int, name: str, alias: str) -> str:
    """Copy a separately approved pair to an existing SSH workstation. Do not execute it."""
    target = compute.get_target(name)
    if target.kind != "ssh" or not alias or target.host != alias or remote.scheduler_host(alias):
        raise ConfigError("Choose an unchanged, saved SSH workstation.")
    pair = _pair(run_id, index)
    folder = f"{run_id}-{index + 1}"
    header = {
        "folder": folder,
        "files": [[k, len(v), hashlib.sha256(v).hexdigest()] for k, v in pair.items()],
    }
    response = subprocess.run(  # noqa: S603 - fixed receiver on a validated alias
        remote.ssh_command(alias, "python3 -I -B -c " + shlex.quote(_SEND)),
        input=json.dumps(header).encode() + b"\n" + b"".join(pair.values()),
        env=remote.ssh_environment(),
        capture_output=True,
        timeout=90,
        check=False,
    )
    if response.returncode == 255:
        raise ConfigError(remote.ssh_error(response.stderr))
    if response.returncode == 5:
        raise ConfigError("A report already exists at this destination. It was kept.")
    if response.returncode or response.stdout.strip() != b"verified":
        raise ConfigError("Report transfer unconfirmed. Check the destination before repeating.")
    return f"~/ChemRefine-reports/{folder}"

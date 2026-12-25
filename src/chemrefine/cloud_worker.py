"""Generate one single-node SkyPilot task for an isolated batch of staged workflows."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import yaml

from chemrefine import io
from chemrefine.compute import CloudProfile
from chemrefine.errors import ConfigError

DEFAULT_ENGINES = frozenset({"pyscf"})
DEFAULT_SOFTWARE = "ChemRefine with PySCF"
_SCRIPT = "chemrefine-worker.sh"
_ARCHIVE = (
    "https://github.com/quac88/ChemRefine/archive/bd569b39d169113aec4768fb21cdc6fbc1e48284.zip"
)

# Keep installation inside the timed job. A failure in SkyPilot's setup phase can
# precede activation of autodown. The environment stays outside the result tree.
_INSTALL = f"""\
    root=$(mktemp -d "$HOME/.chemrefine-worker.XXXXXXXX") || return 1
    bounded python3 -I -m pip --isolated --disable-pip-version-check install \\
        --no-input --target "$root/tools" 'uv==0.14.0' || return 1
    bounded "$root/tools/bin/uv" --no-config venv --python 3.12 --seed \\
        "$root/env" || return 1
    bounded "$root/env/bin/python" -I -m pip --isolated --disable-pip-version-check install \\
        --no-input 'chemrefine[pyscf] @ {_ARCHIVE}' || return 1
    export PATH="$root/env/bin:$PATH"
"""
_RUNNER = r"""
bounded() {
    local remaining=$((limit - SECONDS))
    if ((remaining <= 0)); then
        echo "Worker time limit reached." >&2
        return 124
    fi
    timeout --kill-after=30s "$remaining" "$@"
}

for job in "${jobs[@]}"; do
    if [[ ! -f "$job/input.yaml" || -L "$job" || -L "$job/input.yaml" ||
          -e "$job/status" || -e "$job/success" ]]; then
        echo "Missing input or stale worker directory: $job" >&2
        exit 1
    fi
done

ready=1
prepare || ready=0
failed=0
for job in "${jobs[@]}"; do
    code=0
    if ((ready)); then
        # Staging pins local dispatch and caps both YAML budgets. Preserve any
        # lower limits requested by the workflow, including a zero GPU budget.
        (cd "$job" && bounded chemrefine run input.yaml --compute here) \
            > "$job/run.log" 2>&1 || code=$?
    else
        code=125
        if ((SECONDS >= limit)); then code=124; fi
        echo "Worker setup failed. Check the cluster logs." > "$job/run.log"
    fi
    printf '%s\n' "$code" > "$job/status"
    if ((code == 0)); then
        : > "$job/success"
    else
        failed=1
    fi
done
exit "$failed"
"""


def requires_image(engines: set[str], *, needs_gpu: bool, prepared: bool) -> bool:
    """Use one default software policy for both a fit report and a reviewed launch."""
    return not prepared and (needs_gpu or not engines.issubset(DEFAULT_ENGINES))


def _script(profile: CloudProfile, workdir: Path) -> str:
    """Embed only the assigned numeric IDs and validated time limit in the runner."""
    entries = io.tree_entries(workdir)
    if not entries or any(
        not is_dir or path.is_symlink() or not re.fullmatch(r"[0-9]{6}", path.name)
        for path, is_dir in entries
    ):
        raise ConfigError("A worker needs a clean staging directory of six-digit workflow folders.")
    jobs = " ".join(path.name for path, _ in entries)
    install = _INSTALL if profile.image_id is None else ""
    return (
        "#!/bin/bash\nset -euo pipefail\numask 077\n"
        f"SECONDS=0\nlimit={profile.max_minutes * 60}\njobs=({jobs})\n"
        "prepare() {\n"
        f"{install}"
        "    command -v chemrefine >/dev/null\n"
        "}\n"
        f"{_RUNNER}"
    )


def write_task(profile: CloudProfile, workdir: Path, task_path: Path) -> None:
    """Write the worker script and a separate SkyPilot YAML without launching anything."""
    if task_path.resolve().is_relative_to(workdir.resolve()):
        raise ConfigError("Keep the SkyPilot task outside the worker upload directory.")
    resources: dict[str, Any] = {
        "infra": f"{profile.provider}/{profile.region}",
        "cpus": f"{profile.cpus}+",
        "memory": f"{profile.memory_gb}+",
        "max_hourly_cost": profile.hourly_usd,
        "use_spot": False,
    }
    if profile.accelerator:
        resources["accelerators"] = {profile.accelerator: profile.gpus}
    if profile.image_id:
        resources["image_id"] = profile.image_id
    task = {
        "num_nodes": 1,
        "api_server_access": False,
        "workdir": str(workdir.resolve()),
        "resources": resources,
        "run": f"bash {_SCRIPT}",
    }
    io.write_user_file(workdir / _SCRIPT, _script(profile, workdir))
    io.write_user_file(task_path, yaml.safe_dump(task, sort_keys=False))

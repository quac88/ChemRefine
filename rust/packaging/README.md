# Rehearsing the planner rollout

**Release decision.** Keep the ordinary Python wheel and source archive as the
public build. Only the candidate wheel selects Rust automatically. A successful
rehearsal qualifies that particular build for evaluation. It does not authorize
uploading a candidate, changing the public distribution or enabling native
execution for existing installations.

## How selection works

The ordinary [Python package](../../src/chemrefine/_native.py) selects the existing
Python implementation. It never searches for an optional planner, imports a
separately installed test binding or runs a compiler. The source build, editable
install, CLI, API, extras and backend environment markers have the same contract.

The [builder](build_candidate.py) creates the ordinary pair first. It uses Maturin's
CPython 3.11 stable ABI binary and its audited Linux platform tag to assemble a wheel
of the same project and version. It changes only the private adapter and wheel
metadata, adds the binary and its Cargo component inventory, and regenerates RECORD.
The supported test matrix is Linux x86-64, CPython 3.11–3.14. A resolver without a
compatible platform wheel still has the universal wheel.

For a candidate run, the dispatcher checks the lock and outstanding jobs first.
The [adapter](../parity/_native.py) checks the adjacent extension location, package
version, interface version, entry points and mode permissions before the first
discard. Missing, unloadable or incompatible bindings select Python. That selection
lasts for the entire action, including nested calls. Direct calls with an independent
Python plan keep Python behavior.

After selection, a planner failure stops the action through ChemRefine's error
handling. The driver releases the lock and preserves recovery evidence. It never
restarts a partially executed command automatically. A subsequent ordinary resume
can finish an interrupted cache commit or re-read a previously inaccessible result.

## Reproduce locally

Run from the repository root on a Linux builder with Rust 1.87.0 and an isolated
Python environment. Only this builder needs Rust. Repeat with each Python in the
matrix because the dependency wheels vary by interpreter. The same compatible
candidate can be reused across interpreters.

```bash
work="$(mktemp -d)"
python -m pip install build 'hatchling>=1.27' 'wheel==0.48.0' 'maturin==1.17.0' abi3audit
python -I rust/packaging/build_candidate.py "$work/packages"
python -I scripts/check_release_artifacts.py "$work/packages/pure"
abi3audit --strict --summary "$work"/packages/{candidate,upgrade}/*.whl

python - <<'PY' > "$work/requirements.txt"
import tomllib
with open("pyproject.toml", "rb") as f:
    p = tomllib.load(f)
for req in p["project"]["dependencies"] + p["build-system"]["requires"]:
    print(req)
PY
python -m pip download --only-binary=:all: --dest "$work/deps" \
  -r "$work/requirements.txt" editables 'pytest>=8'
python -I rust/packaging/rehearse.py "$work/packages" "$work/deps"
```

The [rehearsal](rehearse.py) checks the staging checksums, then creates fresh
consumer environments with pip restricted to the local wheelhouses. Their PATH
contains the virtual environment and only the utilities needed for the archived
jobs. There is no Cargo, rustc or Maturin on that PATH. Run the checks without
Python optimization so assertions are active.

| Check | Required result |
| --- | --- |
| Fresh installation | With both wheels present, pip picks the compatible native build. With an unsupported platform target, pip downloads the pure wheel. The installed version and actual planner are checked. |
| [Recorded workflows](replay_install.py) | All submissions come from fixtures. Batch order, survivor lineage and the normalized output tree match the pure reference. No live chemistry or scheduler job is allowed. |
| [Workers](worker_check.py) | Isolated worker metadata, interpreter selection, backend support, help, schema and engine list agree. For a second compatible environment, pass its prefix with `--worker`. Use the same installation source on both ends to preserve the existing source check. |
| [Failure injection](fault_check.py) | A broken package before selection can use Python. A failure after selection cannot re-enter the executor. A fresh resume succeeds without duplicate work or cache rewrites. |
| Rollback | Cross the boundary in both directions, including after an interrupted final cache write and a pending failure. Repeated resume preserves committed cache files. A Python-only patch removes the compiled library. |
| Source and editable installs | Both build offline with Hatchling and continue to use Python. |

## Release and rollback procedure

1. Keep `candidate/`, `upgrade/` and `rollback/` in temporary staging only. The
   last two use synthetic increasing post-release versions to exercise pip's
   upgrade rules. Never tag or publish these versions. `SHA256SUMS` checks the local
   files against what the builder produced. It is not an external attestation.
2. Before proposing a public rollout, assign maintainers for both implementations,
   document the platform matrix, review the Python and Rust dependency inventories,
   and require successful hosted checks. The current release guard accepts exactly
   the universal wheel and matching source archive. A future multi-wheel release
   needs a separately reviewed allowlist, checksums, SBOM and attestations for
   **each** artifact.
3. Block promotion on any unexplained behavioral difference, missing fallback,
   unexpected submission, failure to resume or missing provenance. For an already
   deployed native build, stop issuing native wheels and ship a higher-version
   Python-only patch through the regular reviewed release process. Use a new
   process after replacing an installation. Confirm worker versions and run
   ordinary recovery against a copy of the affected tree first. Preserve all
   manifests, ledgers and original outputs.

The [release workflow](../../.github/workflows/publish.yml) retains its existing
attestation and upload approvals. The local rehearsal never sends artifacts to an
index and never signs a release.

# Rust planner on the fork

For a successful push run on `quac88/ChemRefine` branches `main` and `codex/chemrefine-core`,
the [CI workflow](../../.github/workflows/ci.yml) produces **ChemRefine-fork-wheels**.
It contains the same-version Linux x86-64 ABI3 wheel, the universal Python wheel
and their SHA-256 checksums. Use a run whose installed-wheel tests passed on all
four Python versions. These jobs resolve the same pair through pip, require a
compiled planner and run the standard suite. The ordinary release artifacts and
PyPI workflow remain separate. The fork build does not update existing installs.

Pip prefers the compatible platform wheel when given both wheels in a fresh
environment. An incompatible platform gets the universal wheel. Installing the
source tree, including directly from Git, keeps Python planning. No installation
downloads a planner at startup or asks the user to build one.

## How selection works

Both wheels use the [same selector](../../src/chemrefine/_native.py). It only
loads the compiled library and adapter when both are regular files inside the
package with matching import origins. Before either import, the selector checks
both sizes and SHA-256 digests against the installed wheel's RECORD. A partial
library can otherwise crash the dynamic loader. The selector uses Python if
RECORD is missing, a rollback leaves unlisted files or the package version
differs. A separately installed test binding cannot enable Rust.
The CLI, API, extras and backend environment markers have the same contract.

The [builder](build_candidate.py) creates the ordinary pair first. It uses Maturin's
CPython 3.11 stable ABI binary and its audited Linux platform tag to assemble a wheel
of the same project and version. It preserves every Python file from the universal
wheel, adds a private adapter, the binary and its Cargo component inventory, and
regenerates the wheel tags and RECORD.
The supported test matrix is Linux x86-64, CPython 3.11–3.14. A resolver without a
compatible platform wheel still has the universal wheel.

The dispatcher selects the planner before claiming the run lock. The executor,
[adapter](../parity/_native.py) and extension must agree on contract 8. Read-only
probes check the decision interfaces before the first claim. Lock ownership
and outstanding jobs are checked before any discard. Receipt writes and cleanup
remain independent of the planner. Missing, unloadable or incompatible components select Python. That selection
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

1. Only copy the matching candidate and universal wheels from a verified build
   into the fork artifact. Keep `upgrade/` and `rollback/` in temporary staging
   only. These use synthetic increasing post-release versions to exercise pip's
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

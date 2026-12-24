# ChemRefine recovery planner

The offline suite runs ChemRefine's Python executor with plans from Rust and compares
the results with ordinary Python runs. Production always uses Python planning. There
is no user switch or native import in the installed package. The private test wheel
stays outside the release build.

## What is checked

- [Planning](chemrefine-core/src/plan.rs) accepts contiguous step numbers and a resolved
  target. Python owns names, defaults and NMS eligibility. The plan describes the
  discards, default mode, ordered overrides and optional reporting boundary. For example,
  `rerun-errors 2` lets steps 2 and later resume. A rebuild at step 2 can report later
  cached steps but can never submit.
- [Transitions](chemrefine-core/src/transition.rs) model the decision after the step
  summary. Only a mode eligible to halt under the stop policy requests a ledger read.
  A pending failure takes priority over an empty survivor set.
- The [private binding](chemrefine-python/src/lib.rs) exposes the versioned decisions to
  [comparison tests](parity/compare_planner.py). They capture real Python routes with
  external effects stubbed, then compare plans, permissions, reporting scope and
  transitions. An absent extension fails collection.

## Recorded workflows

The [trial adapter](parity/native_planner.py) supplies a planner inside a scoped
context. Python resolves the target, checks the whole plan against the requested
action before any discard, and passes the decoded Rust plan to the same
`pipeline.run` used by the CLI. The binding supplies the permissions, report
boundary and decisions after each summary. Python retains the independent
submission guard and reads the failure ledger only when required. Direct Python
calls with their own plans stay on the reference path.

[Scenario tests](parity/recorded_workflows.py) extract each recording into
independent temporary trees. They use the existing replay submitter for the actual
jobs and keep the original per-case scientific assertions. They compare job batches,
step outcomes, survivor lineage, logs, errors and output files after each action.
Completed runs switch planners twice without resubmitting or rewriting caches.
The halted scenario also changes planners at the recovery boundaries. A separate
test interrupts the final cache save and recovers with the other planner.

[Scoped recovery tests](parity/scoped_replay.py) exercise named reruns, normal-mode
rebuilds, missing caches before and after a rebuild target, CLI behavior and invalid
binding responses. All live submissions are forbidden. The replay fixture uses
stand-in model weights and job logs for training, so these tests make no claims
about live backend execution.

[Output comparisons](parity/replay_snapshot.py) preserve relative names and hash
file contents. Generated inputs and logs can contain the extraction root. Fake
training logs also contain clocks and process IDs. For ASE databases, compare the
schema and rows after replacing generated UUIDs and times in a memory copy. For
NPZ files, compare each named array with its full NPY header and bytes. Fingerprints,
energies, failure records and coordinates must match exactly.

The pure crate has no dependencies or unsafe code. No Rust code changes caches, starts
jobs or calls scientific libraries. Per-row adoption, retries and artifact handling
remain in Python.

## Run the checks

From the repository root in a fresh Python 3.12 virtual environment, use the same
Rust toolchain as the planner CI job. The pure crate also supports Rust 1.75.

```bash
rustup toolchain install 1.87.0 --profile minimal --component rustfmt,clippy
export RUSTUP_TOOLCHAIN=1.87.0
python -m pip install -e . 'pytest>=8' 'maturin==1.17.0'

(
  cd rust
  cargo fmt --all -- --check
  cargo clippy --workspace --locked --all-targets -- -D warnings
  cargo test --locked -p chemrefine-core
  cargo test --release --locked -p chemrefine-core
)

maturin build --release --locked --manifest-path rust/chemrefine-python/Cargo.toml \
  --interpreter "$(command -v python)" --out rust/target/wheels
python -m pip install --no-deps --no-index --force-reinstall rust/target/wheels/chemrefine_planner_test-*.whl
python -m pytest -q rust/parity/compare_planner.py rust/parity/recorded_workflows.py \
  rust/parity/scoped_replay.py
```

When a decision changes, update the Python characterization and the Rust tests
together. Keep invalid-input checks at the binding, including the distinction
between a Python boolean and an integer step selector.

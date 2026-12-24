# ChemRefine recovery planner

This workspace compares a Rust implementation of workflow decisions with the Python
dispatcher. Python still runs every production workflow. A normal install, source build
or test run needs no Rust tooling. The comparison wheel stays outside the release build.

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
python -m pytest -q rust/parity/compare_planner.py
```

When a decision changes, update the Python characterization and the Rust tests
together. Keep invalid-input checks at the binding, including the distinction
between a Python boolean and an integer step selector.

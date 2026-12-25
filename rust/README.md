# ChemRefine recovery planner

On `quac88/ChemRefine` branches `main` and `codex/chemrefine-core`, the [fork wheel
pair](packaging/README.md) defaults to the Rust recovery planner on compatible
Linux x86-64 CPython installations. Python remains the executor and the fallback
planner. Source, editable and universal installations use Python. No user switch,
compiler or first-run download is needed. The public release process stays separate.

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

## Cache and recovery decisions

Contract 8 extends the checks to ownership, staged writes, dependency fields,
scientific receipts, promotion, product completion and failure classification.

| Input | Decision | Verification |
| --- | --- | --- |
| [Cache identities and ledger state](chemrefine-core/src/cache.rs) | Serve a hit, inspect the manifest, repair failed rows or refuse a cache-only request. A missing cache never causes a speculative ledger read. | [Cache tables](parity/cache_cases.py) and [interrupted runs](parity/recovery_cases.py) |
| [Result provenance](chemrefine-core/src/provenance.rs) | Compare row keys by parent ID, distinguish changed displacement searches from changed selection criteria, and check a whole product against the stamp and completion evidence. | [Row and NMS recovery](parity/recovery_cases.py) and [whole-product cases](parity/artifact_cases.py) |
| [Failures and retries](chemrefine-core/src/retry.rs) | Decide whether to resubmit, retry from a geometry, or keep a failure. Choose the source of a backfill without importing energies from a previous step. | [Retry cases](parity/retry_cases.py), including mixed fan-out under both schedulers |
| [Cache commit](chemrefine-core/src/commit.rs) | Check which write may happen next and whether the failure ledger can be cleared, replaced or left alone. | [Ordering](parity/commit_cases.py), [write failures](parity/commit_faults.py) and [driver exits](parity/commit_crashes.py) |
| [Job accounting](chemrefine-core/src/jobs.rs) | Claim retries per origin, account for child rounds, and select successful frames in stable order. | [Ledger checks](parity/job_cases.py), [queue comparisons](parity/job_queue_cases.py) and [result comparisons](parity/job_result_cases.py) |
| [Resources](chemrefine-core/src/resources.rs) | Check task layouts, CPU and GPU admission, device assignment, completed charges and the next group of SLURM arrays. | [Arithmetic and faults](parity/resource_cases.py), [queues](parity/resource_queue_cases.py) and [arrays](parity/array_cases.py) |
| [Scientific results](chemrefine-core/src/scientific.rs) | Check unit factors, energy meaning, atom and frame order, paired labels, and cache boundaries. | [Reference comparisons](parity/scientific_cases.py), [cache faults](parity/scientific_cache_cases.py) and [archived calculations](parity/scientific_recordings.py) |
| [Workflow handoffs](chemrefine-core/src/handoff.rs) | Select eligible rows in group order, compare ordered parents, check training labels and split sizes, and check mode data. | [Decision comparisons](parity/handoff_cases.py) and [resumed workflows](parity/handoff_workflows.py) |
| [Resolution](chemrefine-core/src/resolution.rs) | Choose survivors, identify a reattempt, order promotion and assess training job receipts. | [Interrupted promotion and recovery](parity/resolution_cases.py) |
| [Ownership](chemrefine-core/src/ownership.rs) | Check nested entry, stale claims, outstanding workers, batch tags and array progress. | [Concurrency and queue checks](parity/ownership_cases.py) |
| [Scientific evidence](chemrefine-core/src/evidence.rs) | Bind a verified producer selection to an ordered set of atoms, including additions. | [Receipt tests](parity/evidence_cases.py) |
| [File integrity and dependencies](chemrefine-core/src/integrity.rs) | Check path components, replacements, key inputs, parent digests and parser diagnostics. | [Fault tests and generated cases](parity/integrity_cases.py) |

The [Python guard](../src/chemrefine/_decisions.py) checks each native
answer against the same observations the reference uses. A disagreement stops the run
before the corresponding action. A binding conversion error inside cache decoding
must never become an ordinary miss. The fallback follows the Python answer alone.

The pure crate has no external dependencies and forbids unsafe code. Python retains
the cache format, file reads, digest computation, reference decisions, geometry objects and
all writes. The existing finalizer records failures before saving the cache and removes
repaired rows only after a successful save. The tests interrupt recovery before and
after stamping, between the two cache files and around ledger cleanup. They also check
that a finished result with a permission error survives without resubmission.

### What a successful write permits

The [finalizer](../src/chemrefine/lifecycle.py) supplies the current failure count,
the size of the merged ledger when available, and the operations that returned
successfully. Rust checks that history before each operation. Python keeps the
records themselves and the original file formats. No progress file is added.

| Step outcome | Before preparing results | After both cache writes succeed |
| --- | --- | --- |
| No failures | Leave the ledger alone without reading it | Clear it if present |
| Failures, no older rows to remove | Write the current failures | Keep the ledger |
| Failures and repaired rows | Write the union, updating current failures | Replace it with just the current failures |
| Failures and an unreadable ledger | Preserve the unreadable file | Replace it with the current failures |

Preparation applies the failure policy and orders the results. Python encodes
all the metadata before replacing either member of an existing pair. It then
writes `arrays.npz` followed by `step.json`. A raised exception stops the
sequence even if a rename already took effect. On restart the existing digest
check detects arrays from a different save. A new driver can use either planner.
These checks cover interrupted drivers and refused writes. They do not make
separate filesystem operations a single atomic transaction or guarantee
durability across a machine power failure.

### Which job owns a result

Each batch gets a separate in-memory ledger. A root job with ID `5` can submit
the failed frame `5-3` for a retry. The original job owns the retry allowance,
and its successful frames stay in place. A full resubmission first removes all
the earlier frames for that job. Each child round has its own allowance even
when different parents use identical child IDs. The executor keeps the actual
structures and performs all parsing, archiving, submission and file writes.

The [adapter](parity/_native.py) keeps a native ledger only while its Python
scope is live. A completion delivered on a worker thread uses the submitting
queue's selection. Read-only parsing cannot write result records. A writable
report is counted only after its required result files have been written.
An empty report and a missing report remain distinct.

For example, if jobs finish in reverse order, a batch still emits its successful
frames and latest failures in manifest order. When preparing the cache, both
planners independently order results by incoming parent, then by numeric frame
number, preserving ties. Python normalizes decimal suffixes before crossing the
binding so long frame numbers and Unicode digits retain their ordering.
No job accounting state is stored in a workflow directory. Recovery uses the
same manifests, outputs and failure records as before.

### Scheduling within the budget

The Python throttler owns the active job IDs, demand and device tokens. Rust
checks a snapshot before submission and before Python releases any completed
charges. Local device tokens are distinct and retain their inherited order.
A duplicate active scheduler ID stops submission and preserves the batch
receipt. A malformed completion list releases no charges. Hardware probes,
processes, scheduler calls, deadlines and cleanup stay with Python. Counts outside
the native unsigned 64-bit range retain Python's exact arithmetic.

Each array task costs its full MPI rank count times threads per rank. Divide
the CPU limit by this cost, then apply the smaller GPU limit when one is set
and tasks use GPUs. Each concurrent array needs at least one slot. The driver
submits at most that many arrays, dividing the available slots evenly among
them. It waits for the group's parent IDs to drain before starting another
group. The same batch tag stays on disk throughout, including while waiting
for a submission receipt. Follow-ups run after all groups finish.

### Scientific evidence and its limits

Both implementations keep energy in hartree, positions in Å, forces in eV/Å
and frequencies in inverse centimetres. Scaling a gradient preserves its sign.
Computing a force from that gradient reverses the sign exactly once. Python
retains unit spelling, parsing, numerical arrays and floating-point operations.
The planner checks factors and distinguishes electronic, Gibbs, enthalpy and
zero-point-corrected energy when choosing the field to rank.

The same validators run on the Python fallback. A single result inherits its
input's lineage. Fan-out children keep their originating structure as parent.
Cache writes and reads check that positions and forces have the expected
Cartesian axes and per-frame boundaries, including when only some frames have
forces. A missing force table consumes no rows. A zero force is a value.
Malformed arrays or non-finite cached values follow the cache error path.
The v2.0 cache and v1.0 result formats and existing fingerprints are unchanged.

The [private label model](../src/chemrefine/_scientific.py) accepts explicit
source, ordered geometry, state, settings, evaluation and attempt references.
It composes supplied permutations and checks the inventory and spin constraints
of complete isolated molecules. A verified pair needs all six matching references
and identical ordered atom IDs and source rows. An external producer must establish
those references and the correspondence. Matching shapes, coordinates or element
names alone cannot do that.

The [separate scientific-data work](https://github.com/quac88/ChemRefine/tree/e838ff66ab9a280d8c9dbbb37bb8be342f62e251)
is a reference for these checks. The ordinary pipeline does not create an
additional identity file. Historical structures with both labels remain eligible
for their existing training workflows and are classified internally as unverified.
The planner cannot detect an exchange of same-shaped payloads if all independent
evidence of their origin is absent.

### From one step to the next

An unfiltered step passes every geometry on, including energyless backfills. A
filter needs an electronic energy and the requested ranking field. Groups
follow the first eligible occurrence of each parent. Python keeps the original
objects, numerical sorts and weights, training permutation and displacement
math. Random mode selection distinguishes an absent frequency table from a
reported empty table.

For a cache hit, the saved parent IDs must agree with the ordered inputs.
Before repairing a hit, the driver checks that the manifest still names
those jobs and that any recorded row keys and parent digests agree. Each
decision reads paths and provenance from one snapshot. A damaged manifest
or ledger cannot stand in for an empty one.
An artifact step passes its inputs through, so its saved result also supplies
a copy of its training labels. Compare those inputs including force shape and
float64 bytes before reusing a product or rebuilding a matching cache. The
ordinary step key omits forces. This comparison stays in memory and leaves
existing keys and files unchanged. A contradiction stops the action without
retraining. If the original copy is unavailable, the manifest alone cannot
establish which forces were used. Existing recovery rules still apply.

### Recovery after an interruption

Normal-mode promotion records the winning child, seals the first attempt,
copies the winning files and then updates the geometry. The planner checks
each completed prefix. A later command still compares the recorded child
output with the actual promoted file. A training checkpoint requires a
matching job and completion evidence. A known job failure takes precedence
over missing evidence about another job.

Nested entry to a run requires the original process, thread and lock record.
Only a confirmed dead local holder can be reclaimed. A scheduler batch tag
can identify live work before all submission receipts arrive. An unavailable
queue client preserves the existing warning and leases. A failed query on
a configured cluster blocks recovery. Queue observations cannot prove that
a newly accepted job is already visible. Python retains scheduler I/O,
receipt persistence and cleanup, even after planner failure.

After syncing a staged file, Python verifies identity, link count and size
before renaming it. Cleanup leaves unrelated staging files alone. A relative
manifest path must stay inside the step. Explicit absolute references remain
supported for legacy adoption. These checks assume a trusted workflow tree.
They cannot make multiple renames atomic or exclude a concurrent change
between a filesystem check and the operation.

Python still hashes the original sorted JSON. A row key includes physics,
template, parent and file inputs. A step key covers ordered rows and NMS
resolution. The criterion and search have separate dependencies. An available
parent digest contradicting a matching row blocks adoption. A changed row
key follows normal incremental recovery. Failure categories and log evidence
are compared before retry routing, retaining the existing error text.

### Optional scientific records

An integration with a verified producer can scope a private
[`Receipt`](../src/chemrefine/_evidence.py) to a training split with
`_evidence.using(receipt)`. The producer supplies the original document,
its independently verified SHA-256, stage number, fingerprint, selected
evaluation IDs in order, and output charge and multiplicity. The adapter
reads the consumer fields in scientific record versions 1 through 5. It
checks identities, lineage, positions, energies and forces against the
structures in memory. The producer remains responsible for verifying native
jobs and the full scientific record. The ordinary driver never scans for
these documents. Neither an extra file nor a new user option is required.

## Recorded workflows

The [trial adapter](parity/_native.py) supplies a planner inside a scoped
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

wheelhouse="$(mktemp -d)"
maturin build --release --locked --manifest-path rust/chemrefine-python/Cargo.toml \
  --interpreter "$(command -v python)" --out "$wheelhouse"
python -m pip install --no-deps --no-index --force-reinstall "$wheelhouse"/chemrefine_planner_test-*.whl
python -m pytest -q rust/parity/compare_planner.py rust/parity/recorded_workflows.py \
  rust/parity/scoped_replay.py rust/parity/cache_cases.py rust/parity/recovery_cases.py \
  rust/parity/artifact_cases.py rust/parity/retry_cases.py \
  rust/parity/commit_cases.py rust/parity/commit_faults.py rust/parity/commit_crashes.py \
  rust/parity/job_cases.py rust/parity/job_queue_cases.py rust/parity/job_result_cases.py \
  rust/parity/resource_cases.py rust/parity/resource_queue_cases.py rust/parity/array_cases.py \
  rust/parity/scientific_cases.py rust/parity/scientific_cache_cases.py \
  rust/parity/scientific_recordings.py \
  rust/parity/handoff_cases.py rust/parity/handoff_workflows.py \
  rust/parity/resolution_cases.py rust/parity/ownership_cases.py \
  rust/parity/evidence_cases.py rust/parity/integrity_cases.py \
  rust/packaging/test_release_artifacts.py
```

When a decision changes, update the Python characterization and the Rust tests
together. Keep invalid-input checks at the binding, including the distinction
between a Python boolean and an integer step selector.

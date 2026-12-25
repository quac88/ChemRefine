# One Qiskit engine for ChemRefine

**Implemented in Python, based on the design at `fe745690`.** See the
[Qiskit guide](../docs/engines/qiskit.md) and [linked tutorial](../docs/tutorials/qiskit.md). It does not require the [core proposal](chemrefine-core.md), a new
scheduler, a change to recovery policy or a new cache or bundle format.

## Five calculation types, one engine

Register one Qiskit engine, `qiskit`, and export one engine class, `QiskitEngine`.
In YAML, **`operation` describes the calculation type** and **`options.algorithm`
selects the method**. Use the same five groups in the documentation, schema
and GUI. Start with the [five-step YAML preview](qiskit-preview.yaml) or
[browse YAML for every method](qiskit-methods.md). The implementation uses one engine name for all five operations.

| Calculation | `operation` | Supported methods | What the user gets |
| --- | --- | --- | --- |
| Single-point energy | `sp` | Ground states, excited states and sampled subspaces (listed below) | One selected molecular energy in hartree per fixed geometry |
| Electronic properties | `properties` | `pauli_measurement`, `fermionic_shadows`, `rdm_reconstruction` | Expectation values, uncertainty or reduced density matrices |
| Quantum dynamics | `dynamics` | `lattice_dynamics`, `variational_dynamics`, `double_factorized_evolution` | Quantum states, circuit parameters or observables over time |
| Circuit analysis | `circuit_analysis` | `circuit_cutting`, `spacetime_postselection` | Reconstructed expectations or error-check outcomes |
| Resource estimation | `resources` | `pauli_resources`, `factorized_resources`, `surface_code_resources` | Query, logical gate, physical qubit or runtime estimates under stated assumptions |

The 12 single-point methods fall into three groups.

- **Ground states** use `exact`, `vqe`, `adapt_vqe`, `tetris_adapt`, `ceo_adapt` or `ffsim_vqe`.
- **Excited states** use `vqd` or `qeom`. The selected root supplies the ranking energy.
- **Sampled subspaces** use `sqd`, `sqdrift`, `skqd` or `extended_sqd`. They also retain electronic states.

State selection, sampling and active-orbital optimization all leave the
nuclei fixed. Real- and imaginary-time evolution are options of
`variational_dynamics`. No operation here moves atoms, calculates frequencies
or runs fault-tolerant phase estimation.

### What advances to the next step

- **Single points** use the existing Python template once per input structure.
  PySCF prepares the molecular problem, or a supplied integral bundle must match
  the geometry, charge and multiplicity. The selected state's total molecular
  energy goes to `energy_hartree`. Additional roots, diagnostics and optional
  circuit or state files stay with the job. A `sample` filter can use the new
  energies to select survivors.
- **Linked calculations** use `options.source` to read one result for each
  surviving structure. Schedule one generated worker per survivor and keep
  each report under `stepN[_name]/<structure_id>/experiment/artifact.json`.
- **Standalone calculations** supply their own input file, model or workload.
  With no source they keep the existing single worker and single bundle at
  `stepN[_name]/experiment/artifact.json`. Never repeat a fixed external
  circuit just because an ensemble is present.

Both kinds of report use a scheduler header and no user Python template. Start
with `on_failure: stop`. Preserve the structure IDs, parent IDs, coordinates
and molecular energies. An optional `sample` filter still acts on those
energies. Only `sp` supplies new ranking energies.

### Automatic inputs by structure

Use one optional field, `source`, beside `algorithm`. The method declares the
type of input it needs. ChemRefine handles storage and matching.

| Selection | Meaning |
| --- | --- |
| `source: previous` | The immediately preceding step's result for the same structure, using the producer's selected electronic state |
| `source: {step: solve}` | An earlier named step, even after filtering or other analyses. Step numbers also work. |
| `source: {step: solve, root: 1}` | An explicitly exported, zero-based electronic state when the source supports multiple roots |
| No `source` | Supply the method's existing standalone inputs. Missing inputs are errors. |

Choose the source once for the whole step. Never search backwards for a file
that happens to exist. Reject forward references, unavailable roots and
duplicate specifications of the same input, such as `source` plus a
measurement's `circuit_path`. Keep other required settings explicit. For
example, the circuit defines a state, while `observable` says what to measure.
The explicit link also makes the extra jobs visible before submission.

#### Which results can flow between steps?

| Consumer | What it can reuse | What still has to be supplied or built |
| --- | --- | --- |
| `pauli_measurement`, `circuit_cutting` | A bound logical circuit for the selected root | Observable and measurement or cutting controls. Check the register width and cutting constraints. |
| `fermionic_shadows` | An unreduced Jordan–Wigner preparation | Ensemble and sample settings, including the correct particle count where required |
| `rdm_reconstruction` | A linked shadow report containing both one- and two-body tensors | Particle count and fitting settings. Energy regularization also needs matching integrals. |
| `pauli_resources` | The active Pauli Hamiltonian already stored in a bound circuit bundle | Error budget and overlap assumptions. Keep energy offsets separate. A future independent Hamiltonian export would also support solvers without circuits. |
| `spacetime_postselection` | A bound circuit as the initial preparation | Supply the separate Clifford payload, checks and noisy Aer model. |
| `variational_dynamics` | A fixed VQE export of a parameterized circuit with ordered initial values and compatible Hamiltonian | A bound circuit has no free parameters. Retain the original circuit before binding. |
| `double_factorized_evolution`, `factorized_resources` | A per-geometry export of the real shared active molecular integrals, occupations and offsets | Keep representation limits, time grid or resource budget explicit. Evolution starts from declared occupations. THC also requires separate factors. |
| `lattice_dynamics`, `surface_code_resources` | No matching output in the current molecular pipeline | Keep the lattice model or machine and logical workload explicit. Allow linked execution only when a step supplies distinct compatible inputs per structure. |

The [current export contract](../docs/engines/qiskit-handoffs.md) supports
bound circuits from `vqe`, `adapt_vqe`, `tetris_adapt`, `ceo_adapt` and
`vqd`. The four sampled solvers export determinant states, which support
their own Python property calculations. None of today's experiment readers
accepts those states as a circuit. `exact`, `ffsim_vqe` and `qeom` currently
publish no reusable preparation. Reject incompatible links before the solve.

### How to read the preview

The first two steps adapt the [existing H₂ handoff](../examples/tutorials/qiskit_handoffs/input.yaml).
Step 1 prepares fresh integrals for each geometry. Its consumers request
circuit export automatically. With three H₂ geometries at different bond lengths,
the preview schedules three solves, keeps the two lowest energies and measures
each survivor’s own circuit.
Steps 3 and 4 each run once on an independent input. Step 5 uses the named
`solve` step's Hamiltonian for each of the two remaining structures.
Use the normal `qiskit` backend for steps 1, 2, 3 and 5, and `qiskit-cutting`
for step 4.

| Step | Scientific input | Check after implementation |
| --- | --- | --- |
| 1 · `sp` | H₂ XYZ with PySCF/STO-3G | Energy near −1.137306 hartree at 0.735 Å and a bound circuit for root 0 |
| 2 · `properties` | Each survivor's step 1 circuit and `IIZZ` | Parity −1 in the ideal example, with each H₂ energy preserved |
| 3 · `dynamics` | A separate parameterized one-qubit circuit and Pauli Z Hamiltonian | Nine time points from 0 to 0.5, including the initial state |
| 4 · `circuit_analysis` | A Bell circuit split into one-qubit fragments | Reconstructed expectation near 1.25 within sampling uncertainty |
| 5 · `resources` | Each survivor's step 1 Hamiltonian and the supplied precision budget | One query bound per survivor, agreeing with a direct estimate for that Hamiltonian |

### YAML rules

1. Prefer an explicit `operation`. Existing molecular steps may omit it.
   Preserve the omitted value in cache keys. A bare molecular step still runs
   `exact`. Require an explicit operation and method for the other four types.
2. Use `algorithm: vqe` for a method with no custom settings. Use
   `algorithm: {name: ..., options: {...}}` for method-specific settings.
   Keep `cores`, `device` and `backend_python` directly under step `options`.
   Molecular components such as `ansatz` remain siblings of `algorithm`.
   A measurement's sampler belongs under `algorithm.options.sampler`. Keep
   the optional artifact size limit at `options.max_output_bytes`.
3. The method determines the work. Its registration declares the result type.
   Check that `operation` agrees before provisioning or submission. Changing
   the operation alone must never silently switch the calculation. For example,
   `operation: dynamics` with `algorithm: vqe` should point to `sp` and list
   the three valid dynamics methods.
4. Reject unknown operations, missing method-specific inputs, mixed molecular
   and artifact settings and the obsolete `options.experiment` spelling with
   actionable errors. Check paths supplied by earlier steps when the consuming
   step prepares. Use `name` for a user's own label.

## Original delivery sequence

The following milestones record the implementation plan against the original baseline.

### 1. Capture today's behavior and draft the tutorial

Start with the [live handoff test](../tests/test_engines_qiskit_pipeline_live.py)
and [artifact recovery tests](../tests/test_engines_qiskit_experiment.py).
Record the current molecular options, template substitutions and cache key
for a fixed example. Add a multi-structure case that distinguishes one
standalone job from one linked job per survivor. Record
the job count, files, structure IDs and order, and backend selection.

Use the same inputs to write the expected results section of the tutorial.
The existing H₂ test checks approximately −1.1373060358 hartree within 10⁻⁶
hartree. Explain which file contains that number, where the measured
expectation and standard error live, and how to check a second run reused
both outputs. Use this example as the acceptance test throughout the change.

### 2. Consolidate the engine and keep the two result contracts

The main implementation constraint is in [step.py](../src/chemrefine/step.py).
Preflight checks `TemplateDriven` before `prepare()`. Execution and cache
rebuilding select a lifecycle using `ArtifactEngine`. Putting `artifact()` and
`run_dir()` directly on the current script engine would route every molecular
calculation through the artifact lifecycle.

- Add a narrow step-aware lookup beside [get_engine](../src/chemrefine/engines/api.py).
  Keep ordinary name-only discovery. For engines without a step-specific choice,
  return the existing engine unchanged. Keep the selection rule inside Qiskit.
- Declare the five operation names using `OperationsDeclaring`. Derive the
  operation-to-method catalog from the existing registries. Molecular algorithms
  belong to `sp`. Each experiment registration names one of the other four
  operations. Reject ambiguous registrations. Use this catalog for both
  validation and discovery. Leave the shared meaning of `operation` intact.
- Let [QiskitEngine](../src/chemrefine/engines/qiskit/engine.py) own configuration,
  component discovery and shared worker setup. Use the existing script behavior
  for molecules and a private adapter for the artifact-specific lifecycle.
  Remove the second registration and public engine class. Retain the separate
  scientific entry points `run_job`, `run_problem` and [run_experiment](../src/chemrefine/engines/qiskit/experiment.py).
- Preserve the strict molecular and experiment models behind the public YAML.
  The artifact adapter translates the validated `algorithm` selection to the
  existing worker's `experiment` argument. Keep the standalone Python API and
  bundle metadata compatible. Resolve file references and cache dependencies
  at the public `algorithm.options` paths, including QPY and nested NPZ payloads.
  Report errors at those same paths. Do not inject molecular defaults into
  artifact jobs or add experiment defaults to molecular cache keys.
- Share provider resolution, resource checks and journal setup wherever they
  agree. Keep scientific validation and output checks specific to each method.
- Use the same lookup for validation, template planning, backend selection,
  input discovery, execution, resume and rebuild. Leave the existing scheduler,
  retry logic and cache algorithms in control. Keep other engines covered by
  regression tests and keep Qiskit-specific branches out of shared code.

### 3. Resolve linked inputs before caching or scheduling

1. **Plan the required exports.** Validate links against the ordered YAML
   and each method's declared inputs and outputs. Start with VQE → Pauli
   measurement. Request `circuit_export` on the producing step before computing
   its key and rendering the worker. Honor explicit size limits. Leave
   unreferenced steps alone. Show export requirements, possible recomputation,
   expected job counts and provider budgets in the dry run. Filtering can make
   counts upper bounds. A missing export must never trigger hidden provider
   calls in the consumer, cache-only mode or a rebuild.
2. **Match accepted outputs.** The pipeline gives the engine a read-only map
   of accepted source outputs by structure ID using the existing
   [manifest](../src/chemrefine/cache.py) and failure records. Build the map
   from the current run or verified resume, including only successful rows.
   A named link may cross steps that only filter or pass through the same
   structures. Require the same identity, geometry, charge, multiplicity and
   compatible orbital and mapping conventions. Reject changed geometries,
   new descendants, failed backfills and missing or ambiguous matches. Never
   select by row order, directory scan, parent ID or newest attempt.
3. **Bind the correct product.** Read the producer's
   [quantum artifact references](../src/chemrefine/engines/qiskit/state_io.py)
   and selected root. Verify the descriptor and payload locally before cache
   lookup. Resolve each row into the strict worker inputs the method already
   accepts. Keep physical paths out of user YAML and portable cache identity.
   Identify the source step, consumer, structure, root and missing input in errors.
4. **Keep reuse local to each structure.** The current file digests in
   `StepKey.of` apply to every row. Add optional per-ID input dependencies
   before [derive_step_key](../src/chemrefine/step.py) completes. Include the
   source row identity, product kind, selected root and content digests of
   the relevant descriptor and payload in that row only. Preserve unrelated
   row keys. A changed circuit can matter even when the energy is identical.
5. **Use the existing job scheduler.** A generated worker per survivor uses
   the per-structure lifecycle, without advertising `ArtifactEngine` or a user
   template. Validate each worker's own completion and bundle independently
   of the incoming structure's convergence flags. Return exactly its matching
   structure. Record the link and report in that structure's job directory.
   Keep the one-job artifact lifecycle for standalone inputs.

### 4. Migrate examples and discovery together

Publish one entry in `chemrefine engines --json` and `chemrefine schema`.
Extend the [descriptor](../src/chemrefine/introspect.py) to describe the
conditional template, capabilities and allowed fields. The default form
shows single-point options. Selecting a calculation type narrows the method
list and shows its inputs, output and template requirements. Preserve the
separate provider catalogs. Test the GUI, CLI, MCP, agent guide,
scaffold and [generated engine table](../docs/hooks/tables.py) against the
same declaration. Listing options and validating YAML must work without
importing optional quantum SDKs.

**Recommended migration.** Both names are [unreleased](../CHANGELOG.md).
Retire `qiskit-experiment` in this change, with a migration note and no second
registry alias. All 21 experiment steps in 20 shipped YAML files already name
their experiment. Change the engine to `qiskit`, add the corresponding
`operation` and rename `options.experiment` to `options.algorithm`, retaining
the nested settings. Existing molecular steps with `sp` or no operation stay intact.
Use a filesystem-safe `name` for custom labels and account for any changed
step directory in downstream paths. For configs that relied on the old implicit
lattice experiment, specify `operation: dynamics` and
`options: {algorithm: lattice_dynamics}`, retaining any shared settings.
Changing only the engine on such a step could run a molecular calculation.
For callers importing `QiskitExperimentEngine`, document how to use
`run_experiment` directly for a
local calculation or the step-aware lookup for pipeline execution.

The [cache key](../src/chemrefine/cache.py) includes the engine name, operation
and resolved scientific options. Test that unchanged molecular inputs retain
their keys. Treat old experiment caches as
potential misses after renaming. Preserve readable bundles and provider
journals. Warn that a normal resume may repeat work and incur provider charges.
Show how to inspect existing results and job IDs before resuming. Never silently
rewrite cache records or resubmit a remote job during migration.

### 5. Organize the documentation around what readers want to do

The [main guide](../docs/engines/qiskit.md) currently spans 1,374 lines and
[navigation](../mkdocs.yml) lists 19 Qiskit engine pages at the same level.
Keep the detailed science and make it easier to reach from a short landing
page. Preserve working URLs and update links to any moved sections.

| Reader's question | What to deliver |
| --- | --- |
| Where do I start? | A five-operation chooser, minimal local install, first command and links to the expected output. Explain the difference between a managed worker and the Python environment running a helper script. Check the [cutting setup](../examples/tutorials/qiskit_cutting/README.md) in a clean environment. |
| How do I get a trustworthy energy? | A small H₂ exact reference followed by VQE on the same problem. Show the total energy, electronic objective, energy offsets, convergence status and limitations of the comparison. |
| How do I run a measurement? | A [standalone Bell circuit](../examples/tutorials/qiskit_experiment/measurement.yaml) followed by the two-step H₂ example. Show how to load the bundle, inspect counts and uncertainty, and distinguish a circuit observable from the energy in `steps.csv`. |
| Which methods can I use? | Give single-point energy, electronic properties, quantum dynamics, circuit analysis and resource estimation their own sections. For each method give its inputs, compatible providers, minimal example, output units, computational limits and a check readers can perform. Distinguish local, simulated and hardware evidence. |
| How do I reproduce or recover a result? | Link checkpoints, handoffs and recovery. Walk through a missing NPZ payload, an incompatible device, an invalid combination of components and an interrupted provider request. Explain which actions can submit jobs. |
| How do I configure or extend it? | One YAML reference with conditional defaults and component syntax, one Python API page, and a separate contributor recipe covering registration, lazy imports, validation, tests and output contracts. |

Include runnable YAML directly from the examples. Generate rosters and
provider facts from the registries. Keep explanations, worked calculations
and troubleshooting hand-written. Update the README, engine index, support
status, changelog and agent guidance with the same terminology.

## Completion checks

- **One engine.** One public registration, one GUI choice and five operations.
  Check the exact membership of all 23 methods across the five groups
  (12, 3, 3, 2, 3), their defaults and their schemas. Preserve the 11 existing
  experiment output validators. Check every wrong operation and method pairing.
- **Examples.** Run registry-aware validation and preflight over all 39 current
  Qiskit tutorial YAML files and any new ones. Discover them by directory,
  including files with names other than `input.yaml`. Check backend selection
  and template plans. The preview should require only one step Python template.
  Test invalid combinations before the first job submits.
- **Execution.** Run the local CPU handoff with the documented configuration,
  then the existing Aer integration case. Verify energy, measurement report,
  structure identity, scratch copy-back, CPU limits and a cache hit on repeat.
  Keep fake providers for remote cases. No live hardware is needed.
- **Recovery.** Change only a referenced QPY or NPZ payload and verify that
  stale results cannot be reused. Test missing and corrupt outputs. Cache-only
  and rebuild must never submit work, retrieve jobs or contact a provider.
- **Linked jobs.** Filter and reorder three geometries down to two. Check
  the dry-run dependencies, actual job counts `3 → 2 → 1 → 1 → 2`, distinct
  inputs, selected and overridden roots, unchanged molecular records,
  relocated runs and reuse when only one valid circuit changes. Refuse stale
  links instead of substituting another structure. Test both named and
  immediately preceding sources and a linked shadows → RDM sequence.
- **Docs and tests.** Update the [option coverage checks](../tests/test_engines_qiskit_experiment_knobs.py),
  contract fixtures, [replay inventory](../tests/test_e2e_replay.py) and
  [documentation drift checks](../tests/test_docs_drift.py) so both options
  models remain covered under one name. Run the existing provider tests,
  documentation checks and `mkdocs build --strict`.

Defer new algorithms, provider upgrades, solver changes and broader pipeline
refactoring. Start by testing the existing behavior and documenting the worked
H₂ result before changing any engine registration.

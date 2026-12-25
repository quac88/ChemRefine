# Verification, delivery order and open decisions

[Phase 1](README.md) · [Task catalog](catalog/README.md) · [Review cases](catalog/review-cases.csv)

## What was checked in this design review

The planning work uses three evidence levels. Keep them separate when deciding whether to enable a feature.

| Evidence | What the review established | What remains untested |
| --- | --- | --- |
| Current fork at [64b26bcf](https://github.com/quac88/ChemRefine/tree/64b26bcf526d4336de39201d55fb1fbcd7a3262b) | Selected existing tests and recorded engine runs support the baseline behavior described below. | New data types and logic are proposals. No live chemistry, training or quantum-provider jobs were requested. |
| Development work | The Qiskit inventory includes the development snapshot fe745690 and the consolidation design reviewed on 24 December 2026. The method names and proposed links are [mapped separately](handoffs.md#one-qiskit-family). | This branch makes no claim about which builds of that separate work can execute each link. |
| Design review | The task, type, relation and connection inventories were reconciled with the companion topology plan. The PROMap example's two permutation directions were checked. | No runtime implementation, PROMap reference reproduction, accuracy claim or automatic chemical acceptance policy was tested. |

### Inventory reconciliation

- The earlier 102 inventory numbers occur once each under the original 48 task roles. T29, T33, T35 and T37 organize existing capabilities without an additional source number.
- T01–T54 and D01–D37 preserve the task and record names in the companion topology tables. All 401 shared inputs and outputs match by task, type, direction, role and condition. They include the original 341 and the 60 topology relationships for T49–T54.
- The combined catalog adds 77 relationships covering new checks on earlier tasks, development exports and the seven endpoint workflow operations. It has 61 tasks, 40 record families, 296 field groups with the common header, 478 task-to-record relationships and 245 example connections. See the [count reconciliation](catalog/README.md#coverage-and-provenance).
- Every task has an input and an output role. Every listed task and record reference resolves. External sources and terminal reports are [identified separately](catalog/README.md#reading-inputs-and-outputs). Preserving a result does not make the current step its producer.
- The 194 connections in the earlier handbook and 34 companion review situations are preserved. Thirty additional scenarios cover the proposed reaction workflow and other boundaries. The 64 review cases contain **18 proceed, 30 block and 16 withhold** decisions. These are expected decisions for future tests.
- [All 14 existing Structure attributes](records.md#where-the-existing-structure-fields-go) are accounted for. The [worked examples](worked-examples.md) were checked directly against the archived water labels and HCN results, including the original and energy-sorted scan order, empty versus missing imaginary-mode data and the identity of the promoted child.
- The [hydrogen permutation](promap.md#follow-one-candidate-through-the-row-conventions) covers all six positions and composing the two inverse views returns the identity in both directions. This is a row-order check only.

### Existing tests used as evidence

In an isolated archive of the fork revision above, two targeted selections of the existing Python tests passed under Python 3.12.3 and pytest 9.2.0. **1,178 tests passed and 4 were deselected in the first selection. Another 440 passed in the second.** The selections use the repository's default exclusion of integration and performance tests. Archive replay uses recorded outputs. The result covers 22 selected test modules, not the entire build matrix.

| Selection | Existing test modules under the [test directory](../../tests) |
| --- | --- |
| First, 16 modules | test_state, test_io, test_examples, test_cache, test_filtering, test_nms, test_engines_orca_input, test_engines_orca_inspect, test_engines_orca_output, test_engines_orca_frequencies, test_engines_qchem_output, test_engines_mlip_training, test_engines_mlip_trainers, test_engines_mlip_train_engine, test_engines_pyscf, test_e2e_replay |
| Second, 6 modules | test_engines_qchem_input, test_engines_mlip_calculator, test_pipeline, test_step, test_step_artifact, test_agent_tools_chemistry |

| Existing behavior worth preserving or qualifying | Where to verify it |
| --- | --- |
| Import creates separate seed frames. A molecular export cannot be assumed to carry all labels. | [Seed tests](../../tests/test_pipeline.py#L50-L68) and [input/output tests](../../tests/test_io.py#L577-L609) |
| A final energy can refer to a different geometry from the last printed gradient. Earlier Hessian data must not migrate either. | [ORCA gradient checks](../../tests/test_engines_orca_output.py#L328-L401) and [Hessian checks](../../tests/test_engines_orca_output.py#L452-L466) |
| A mode frequency can survive without a usable vector. “No table” and “no imaginary modes in this table” are different outcomes. | [Q-Chem displacement test](../../tests/test_engines_qchem_output.py#L267-L290) and [cache test](../../tests/test_cache.py#L1563-L1585) |
| In the HCN scenario the saddle-target step keeps the unstable direction. The following minimum-target stage explores two signs. A child can be retried. | [Archived HCN replay](../../tests/test_e2e_replay.py#L752-L857) and [parent promotion](../../tests/test_nms.py#L582-L601) |
| NEB-TS and a job ending in an IRC have different parsing implications. The Q-Chem writer replaces the first molecule block. | [ORCA inspection](../../tests/test_engines_orca_inspect.py#L40-L60) and [Q-Chem replacement](../../tests/test_engines_qchem_input.py#L41-L50) |
| Ranking changes when comparable thermal fields are missing. The selected denominator must be explicit. | [Filtering tests](../../tests/test_filtering.py#L370-L399) and [summary writer](../../src/chemrefine/io.py#L817-L888) |
| Training requires labels. Tensor conversion and any per-atom normalization need a visible convention. | [Training validation](../../tests/test_engines_mlip_training.py#L121-L145), [energy conversion](../../tests/test_engines_mlip_trainers.py#L318-L328) and [per-atom conversion](../../tests/test_engines_mlip_trainers.py#L859-L887) |
| Model content matters even when its path stays the same. A geometry's own state can affect the calculator. | [Model change](../../tests/test_cache.py#L507-L523) and [effective charge and spin](../../tests/test_engines_mlip_calculator.py#L572-L604) |

These tests establish useful starting points. They do not by themselves establish lossless atom transfer, uncertainty handling, force-sensitive training identity or complete path support. For instance, the existing [structure fingerprint](../../src/chemrefine/cache.py#L163-L183) serves the legacy pipeline. A future scientific equivalence check must include the actual properties read by the task.

## First implementation boundary, once approved

The topology plan begins with input preservation and correspondence. That is also the smallest useful milestone for reusable workflows. Start with **one opt-in, fixed-inventory molecular route**. Keep the existing CLI, engine behavior, legacy run layout and restart behavior available while the design is evaluated. Do not require graph perception to run a geometry-only job.

| Action | Minimum acceptance check |
| --- | --- |
| Import | Preserve the source or verifiable reference, source row, units, atom IDs, supplied chemistry, isotope information and physical boundary. Label unknown input explicitly. |
| Prepare | Keep the user-visible request, effective provider settings, serialized coordinates and map. Report a boundary or isotope that the chosen route cannot carry. |
| Read | Bind one evaluation to exact rows and settings. Check each derivative block, units and signs. Refuse an unproved transfer while keeping local evidence. |
| Reopen | Recover identical bindings after relocation. Editing the file contents under an unchanged name must invalidate the affected dependency. Legacy results with incomplete evidence stay readable with limitations. |
| Use | Pair a complete energy and force evaluation. Reject a previous-cycle gradient, a partial block, independent labels or an unresolved row permutation. Record why each row was eligible. |
| Review | Opening an existing record, previewing an adapter or revisiting a decision cannot independently launch a job. Retry, review and a new calculation are separate actions. |

A small set of inputs should test the boundary from both directions. Include simple water, a reordered isotope-labeled water, equivalent unlabeled hydrogens, a charged fragment, an atom insertion and a periodic cell. A route need not implement every chemistry class at this stage. It must either preserve the required meaning or refuse the unsupported transfer explicitly.

### Suggested order after the first boundary

| Work | Depends on | Demonstration before expansion |
| --- | --- | --- |
| A. Lossless input | Frozen current behavior | Compare plain XYZ, richer metadata and an authored graph. Preserve source tags and warnings. |
| B. Correspondence | A | Trace a verified reorder, copied solvent, unresolved symmetry and a changed inventory. Keep cross-side hypotheses separate from history. |
| C. Graph review | A, B | Compare two valid interpretations, accept a limited scope and revise the decision without altering the original geometry. |
| D. Periodic and mixed systems | A, B | Verify image shifts, partially periodic axes, donor roles and a multicenter group without forcing a single organic drawing. |
| E. Evaluations and scientific products | A, B | Demonstrate the water label join and a state change, a thermal correction and a missing vector. Qualify orbital, model and tensor exchanges separately. |
| F. Endpoints and path assessment | B, C and the applicable parts of E | Use a manually mapped pair first. Then allow explicit graph hypotheses and the T55–T61 composition. Demonstrate that endpoint preparation, saddle refinement and connectivity assessment are separable. |
| G. Trajectory analysis | B, D and applicable E | Handle a gap, rewrapping, a restart and a changing inventory. Withhold an event that lacks support. |
| H. Reusable task interfaces | Only the data contracts required by the chosen workflow | Validate named roles and grouped selection, detect incompatible variants, expand a nested call and explain missing evidence before submission. |
| I. Publication | H and released implementations | Validate a pinned example in a fresh environment, record deviations and separate usage rights for code, data and workflow definition. |

These are dependency groups, not a requirement to finish every record before using one workflow. For example, endpoint preparation on isolated molecules does not depend on quantum resource estimates. Start T58 with a trusted supplied mapping while the full graph search is being designed. A reference-quality PROMap release still needs the [method-specific evidence](promap.md#publication-boundary).

## What a future reuse policy needs to know

The decision should depend on the *actual inputs read*, including roles, precise records, variants, array identity, versions and effective controls. Preserve the earlier result as evidence. Reconsider the dependent calculation or interpretation. Never turn an inspection or a failed compatibility check into implicit permission to submit a job.

| Change | Must be reconsidered | May remain usable |
| --- | --- | --- |
| Source row order with a verified map | File projections and row-indexed consumers | Original data, plus values explicitly transformed into the correct axes and order |
| Ambiguous assignment of equivalent atoms | Any claim about a particular atom or coordinate | Frame-local calculations and conclusions invariant over *all* allowed alternatives |
| Charge, multiplicity or selected root | State-dependent calculations and scoped interpretations | Unchanged nuclear geometry and genuinely state-independent measurements |
| Bond threshold or reviewer choice | Affected graphs, decisions, branches, assignments and reports | Compatible retained observations and geometry-only evaluations |
| Only force bytes, training mask or split | D07 identity and the resulting fit | Unchanged source geometries and independently valid energies |
| Replacing a model at the same path | Its predictions and dependent decisions | Other models and their independent results |
| A population denominator or survivor policy | The derived D18 and selections using that denominator | Original member values and full prefilter set when retained |
| Different source root or quantum circuit layout | Root-dependent exports, reports and register compatibility | A root-independent integral product with unchanged scientific inputs |
| Path metric or comparison direction | Scores, winner and any metric-dependent pruning | Saved images generated independently of that metric |
| Missing retained arrays | Claims and tasks that actually need the arrays | Independent scalar reports with sufficient provenance |

## Decisions that remain open

1. **Scope for unattended graph acceptance.** Begin with verified authored graphs and explicitly provisional inference. Define separate held-out validation criteria for each supported chemistry class before enabling automatic decisions. No universal bond threshold is implied.
2. **Evidence required to call a reaction connected.** Permit progressively stronger, clearly named claims. For a traced-path claim, require sufficient branch coverage, actual method and verified endpoints. Preserve partial observations without upgrading them.
3. **Retention and public release.** Decide who can approve a workflow, which native artifacts are kept and how restricted data are referenced. A catalog entry can link to a publication without claiming that the paper's protocol has been reproduced.

These choices do not block review of the data design. The proposed fields, case decisions and task interfaces are sufficient to specify an initial acceptance test. No production implementation is included in this branch.

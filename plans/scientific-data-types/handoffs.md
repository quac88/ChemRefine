# How a result moves between tasks

[Phase 1](README.md) · [Record directory](records.md) · [Task interfaces](tasks.md) · [Example connections](catalog/handoffs.csv)

**A matching type is the first check.** Before passing an object to another task, verify the named role, variant, number of values, exact scientific references and available evidence. Then confirm the selected implementation can actually consume it. A workflow should explain the first unmet requirement in scientific terms.

## Five examples of useful answers

| Request | Decision | Explanation to the researcher |
| --- | --- | --- |
| Rank two poses by the same energy convention | Allow if compatible | Both poses have complete comparable energy labels for the chosen state and composition. |
| Use a conformer as the start of a relaxed scan | Supply a coordinate | Choose the atoms, coordinate definition, bounds, units and step count. |
| Train on the final frame of an optimization | Require matched labels | The last gradient belongs to a different geometry. A new force calculation on the final frame would complete this row. |
| Feed a methyl chloride substitution pair into NEB-TS | Verify and prepare | The files contain the same elements. The product still needs the selected atom order and endpoint checks. |
| Start variational evolution from a bound circuit | Require a different export | Supply the parameterized circuit, ordered initial values and matching Hamiltonian. |

“Require a calculation” means show what is missing. A preview or data inspection must not launch a job. When a choice would add work, include it in the visible workflow plan and apply the existing execution permissions.

### A release, a plan and a run

- A **workflow definition** names versioned roles, compatible inputs, exposed settings, evidence requirements, nested dependencies and limits. It contains no binding to a particular researcher's private project.
- A **resolved plan** pins the selected versions, implementations, roles, actual inputs, effective defaults, requested products, conversion choices and available resource bounds. It includes the workflow instance path for each nested invocation.
- A **run record** retains actual attempts and outputs, source revisions, realized group membership, skipped work, failures and rejection reasons. This is the source of coverage for a selection even when no candidate was produced.

These are parts of the workflow infrastructure shared by every scientific family. They do not require a new molecular data type. Each nested invocation must retain its identity if the same definition appears twice. For example, one conformer workflow called on reactants and again on products needs two occurrence namespaces.

### Collection rules

| Operation | Example | Invariant |
| --- | --- | --- |
| Map | One force evaluation per geometry | Key results by the input occurrence. Finish order carries no meaning. |
| Matched join | Reunite two relaxed endpoint sides | Reject duplicate or missing sides for the intended parent and trial. |
| Expand | Conformer choices across fragments | Declare the permitted combinations and preview limits before expensive work. |
| Group | Compare candidates within one reaction | Partition by compatible protocol, preserving competing hypotheses inside the group. |
| Reduce | Select a mapped pair by score | Select the whole pair, preserve losers and explain a tie or incomplete search. |
| Collect | Assemble training examples | Verify each energy and force label before freezing row membership and split. |
| Branch | Keep two possible graph interpretations | Preserve both decisions and source identities until a scoped selection is made. |

A selection reads an already identified group and branch coverage. It cannot decide its own inputs retroactively. Give any algorithmic iteration a named owner, maximum work, stopping test and attempt history. A retry is a new attempt at an eligible operation. A review decision changes a scientific input and can lead to a new branch.

## Molecular input and atom preservation

1. **Read the authored material.** D09 identifies the source, file, row, model or frame, encoding, coordinate unit and any graph, isotope, stereochemistry or map declarations. A skipped row has a reason. A new frame is indexed back to that source before filtering. SMILES embedding additionally records generated hydrogens, stochastic settings and cleanup. See [molecular input handling](../../src/chemrefine/io.py#L747-L808) and [seed construction](../../src/chemrefine/pipeline.py#L106-L188).
2. **Build a D01 revision.** Give each imported atom a stable identifier within its lineage. Interpret any input atom number in its declared namespace. Preserve a physical cell and the periodic-axis mask independently. An artificial model box has a different role from a physical periodic cell.
3. **Resolve D10 and D13.** Resolve the requested state for every actual composition. Keep the applied value or the fact that the implementation ignores it. The current [MLIP adapter](../../src/chemrefine/engines/mlip/calculator.py#L186-L207) passes per-geometry information. Its backend-specific field spelling is insufficient as a general spin convention.
4. **Render and check.** Keep the exact input rows in D19 and the D32 projection, including coordinate unit conversion, constraints and engine-specific atom index origin. Check element, isotope, number and placement of any atoms added by the adapter. Reject a requested feature that disappears on rendering.
5. **Read each result block.** Require evidence linking position, energy, derivative and mode sections to the same evaluated frame when they are combined. A successful geometry match in one block cannot validate a shuffled force block.
6. **Persist and reopen.** Check all required identity, shape, units and provenance against the saved payloads. An ordinary XYZ export is a convenience geometry view. Treat a standalone reimport as a new source unless verifiable context accompanies it.

**Interoperability.** Existing object models are useful at the boundary. For example, [ASE Atoms](https://docs.ase-lib.org/_modules/ase/atoms.html) carries positions and cell information, and the [MolSSI topology schema](https://molssi-qc-schema.readthedocs.io/en/latest/auto_topology.html) describes fragment membership. A future adapter should document which fields round-trip, which need conversion and which require accompanying evidence. This proposal assumes no lossless conversion without that check.

### Docking and repeated solvent

For a host with one chloride guest and two added water molecules, give the two oxygen atoms distinct identities even if both copies came from one water template. A pose can preserve host atom identity while changing every coordinate. Record one placement map per occurrence and a subsequent merge. A solvent insertion changes the inventory. It does not by itself establish a new covalent bond. A later proton transfer can change the current component without changing the atom's origin.

A D02 collection may mix placement stages. A ranking task must declare the eligible group, composition and quantity before comparing entries. Preserve discarded or unreadable frames and their source ordinals in the evidence. The [ORCA ensemble readers](../../src/chemrefine/engines/orca/output/ensembles.py) already distinguish several file and frame conventions.

## Optimization, forces and training

| Stage | What the proposed consumer must check |
| --- | --- |
| T08 → T09 | Read the actual final geometry, applied state, evaluator and optimizer status. Request a fresh gradient only when needed. Verify geometry and energy references before combining. |
| T09 → D07 | Require one primary D03 and one D04 per training row, both finite and from the same geometry, state, evaluation and label protocol. Check that force rows correspond to that frame. |
| D07 → T32 | Preserve the member order and train, validation and test assignments. Keep sibling and duplicate handling explicit. Validate supported elements, atom counts, state handling and any derived periodic box or coordinate transform. |
| T32 → D08 | Bind exact model family, task head, weights, initialization and source training data. Separate weights, optimizer state and full training restart capability. |
| D08 → T33 → next evaluation | Resolve a new D13 with the selected model. A compatible source supplies weights. The next task supplies its own geometry and state. |

An optimizer can report a last energy without a matching final gradient. The current [ORCA result coordinator](../../src/chemrefine/engines/orca/output/coordinator.py#L246-L264) is the place to inspect that boundary. On the fork baseline, [Q-Chem forces](../../src/chemrefine/engines/qchem/output/forces.py) and [thermal extraction](../../src/chemrefine/engines/qchem/output/energy.py) are limited. An available engine keyword cannot guarantee a normalized label.

The current [training validation](../../src/chemrefine/engines/mlip/train/base.py#L634-L667) checks for energy and force labels. The proposed join additionally verifies where they came from. A force-only edit at fixed energy changes the dataset revision. For a training format that stores energy per atom, record the total, divisor and conversion at the boundary. A reader changing from an energy gradient to forces must record the negative sign and the unit conversion exactly once. The existing [dataset writer](../../src/chemrefine/engines/mlip/train/base.py#L753-L776) is one example of a boundary where the energy unit changes.

**Model reuse is independent of training.** A pretrained model can enter as an imported D08 with source evidence even without access to its training rows. A newly trained model links to D07. Neither route attaches an energy to a new structure until an evaluator actually computes it.

## Frequencies, thermal corrections and reaction claims

A D05 table is sufficient for counting available frequencies if coverage is complete. T22–T25 need displacement vectors when they move a geometry. T27 needs the selected vector and a frame. A mode index with a padded or missing column cannot drive a displacement. See the [Q-Chem mode reader](../../src/chemrefine/engines/qchem/output/frequencies.py) and [mode inspection logic](../../src/chemrefine/agent_tools.py#L1187-L1219).

Keep a native D06 extract linked to the exact source block if a D05 reference is missing. Treat it as incompletely verified. To combine a higher-level single-point energy with a lower-level thermal correction, explicitly name the common geometry, compatible states, two separate evaluations, correction formula, temperature, standard state and included terms. Preserve both sources. Adding a total thermal energy as if it were a correction would double-count the electronic contribution.

A reaction claim should list which evidence supports each conclusion.

| Claim | Evidence needed |
| --- | --- |
| A stationary point with one unstable direction | Convergence or justified residual evidence and a suitable vibrational analysis on the final geometry, with constraints and exclusions |
| The unstable direction is consistent with the intended motion | D17 projections or a suitable mode subspace on mapped sites, compared up to the arbitrary sign of the vector |
| Opposite relaxations reach two specified basins | Both starts, successful relaxed endpoints, correspondence, accepted endpoint criteria and state compatibility |
| A traced path connects the endpoints | The actual algorithm, metric, ordered branch coverage, completion and verified endpoints on the relevant surface |
| A barrier has been computed | Explicit reactant reference, compatible electronic or thermal quantities, composition and convention, including any standard-state corrections |

The [HCN scan and relaxation fixture](../../tests/data/e2e/cases/ts_path/input.yaml) is useful here. Its scan, optimized saddle and relaxed children have different meanings. The [replay expectations](../../tests/test_e2e_replay.py#L752-L857) provide checks for these stages. Preserve the two children even when the existing normal-mode sampler promotes one under the parent's label. Assign each geometry its own D01 revision. In this example, the saddle-target step has one imaginary direction and does not displace it. A subsequent minimum-target step explores both signs and relaxes them. Those relaxations alone do not demonstrate an intrinsic reaction coordinate.

Selection changes what a later report sees. For three equally weighted members the prefilter population is one third each. Keeping two and normalizing the survivors yields one half each. Both figures can be correct. Store the D18 comparison group, stage and denominator with the value. In particular, an energy-sorted XYZ must never supply the chronological order of a D15 trajectory or the scan order of D14.

## One Qiskit family

This section maps the **separate Qiskit consolidation proposal** into the record catalog. The fork baseline at 64b26bcf contains no Qiskit engine. The 23 names below come from the development inventory. Some linked inputs have changed during development. They are design targets here, with explicit prerequisites. Verify availability against the installed release before planning a run.

### Molecular solves

The twelve molecular methods operate at fixed nuclei. T05 is the energy-producing role. T10 describes the spectral question when roots or gaps are requested. T36 and T37 expose particular additional results at the source. The chosen *total molecular* energy can populate D03 only when all required contributions are known.

| Method | Task role | Which additional data can be meaningful? |
| --- | --- | --- |
| `exact` | T05 | D22 root and diagnostic data. A reported eigenvalue alone does not provide a circuit. |
| `vqe` | T05 | T37 bound preparation and D26 Hamiltonian for a compatible solve. A separate fixed-ansatz checkpoint retains parameters for T41. |
| `adapt_vqe` | T05 | T37 conditional bound preparation. Do not assume the changing ansatz supplies a fixed-parameter checkpoint. |
| `tetris_adapt` | T05 | T37 conditional bound preparation with the actual ansatz, order and mapper retained. |
| `ceo_adapt` | T05 | T37 conditional bound preparation with the selected operator and implementation settings. |
| `ffsim_vqe` | T05 | Record orbital frame, representation and diagnostics. Do not infer a reusable bound circuit from an ansatz name. |
| `vqd` | T05, T10 | D22 root table and T37 bound preparation for each explicitly supported exported root. |
| `qeom` | T05, T10 | D22 ground reference and excitations. A response excitation alone cannot serve as a preparation circuit. |
| `sqd` | T05 | D23 retained determinant states where exported. Check orbital iteration and sector before T36. |
| `sqdrift` | T05 | D23 sampled-state evidence when available, with the ordered orbital representation. |
| `skqd` | T05 | D23 states when retained. Preserve the projected sector and root identity. |
| `extended_sqd` | T05, T10 | D22 roots and D23 amplitudes where retained. Transition quantities require the two specified roots. |

A method capable of multiple roots can also support T10 when that output is selected. Multiple reported roots, an exported circuit and a retained determinant representation are separate promises. Molecular single points do not acquire nuclear gradients merely by producing an energy.

### Reports, properties and resource estimates

The design distinguishes an explicit standalone input, processed **once**, from a reference to a compatible earlier product, processed **once per surviving structure**. The following nine possible linked routes and two independent routes reflect the evolving development design. Each linked route can also have its own explicit input requirements. A standalone file does not become associated with a geometry because of its directory name.

| Method | Task | Proposed source and additional requirements |
| --- | --- | --- |
| `pauli_measurement` | T38 | Bound D25 and a separately selected D26 observable in the same frame. |
| `fermionic_shadows` | T39 | Unreduced Jordan–Wigner preparation. Choose measurements, ensemble and order. |
| `rdm_reconstruction` | T40 | A linked T39 result with maximum order 2, or a compatible standalone measured D24 bundle, plus particle count and fitting controls. Include matching D21 for energy regularization. |
| `variational_dynamics` | T41 | Fixed VQE parameterized D25 checkpoint, ordered initial values and matching D26. A bound export fails this check. |
| `lattice_dynamics` | T42 | Independent D28 plus initial occupations and evolution controls. |
| `double_factorized_evolution` | T43 | Linked real shared active-space D21 and occupations. Standalone one-body terms can be complex Hermitian with compatible real shared two-body terms. An evolution circuit still needs reference preparation. |
| `circuit_cutting` | T44 | Bound D25, D26 observable, supported widths and cut policy. |
| `spacetime_postselection` | T45 | The source can supply preparation. A compatible Clifford payload, checks and noise settings are additional roles. |
| `pauli_resources` | T46 | Active Hamiltonian D26, potentially from a circuit bundle. Keep the sum of absolute nonidentity coefficients separate from the identity offset. Supply precision, overlap and query assumptions. |
| `factorized_resources` | T47 | Compatible D21, cost assumptions and any separate tensor-hypercontraction factors. |
| `surface_code_resources` | T48 | Independent D30 schedule, machine and factory assumptions. D31 from T46 or T47 alone does not specify them. |

**How to resolve a source.** A request for the previous step means the immediate predecessor. A named reference must identify one earlier successful producer, surviving member, geometry and effective state, requested role, root where applicable, and actual descriptor and payload revisions. Check the source route, not only the record types. The development design permits a named link over preserving Qiskit reports and filters, with no search across another molecular solve or unrelated engine. Do not search backward for an older file after a failure or silently mix a file and a link for one role.

**Select a root only where it has meaning.** A circuit link uses the producer's selected root or an explicitly exported zero-based physical root. For T39, check the original spin-mode count, particle sector, mapper and unreduced logical register. Linked T40 inherits the measured T39 product without a new root choice. T43 and T47 consume Hamiltonian data without a root selector. They do not inherit the solved wavefunction. Use an explicit occupation convention for evolution.

For example, a solve returns three structures, **a**, **b** and **c**. Filtering keeps **c** then **a**. The next measurement receives the circuit exported for **c** and then the circuit for **a**, even if the previous output directory lists **a** first. A new evaluation of **c** at another geometry or a missing exported root blocks that link. A standalone lattice run still executes only once. A report leaves molecular D03 unchanged.

### What a portable orbital calculation needs

The existing [PySCF helpers](../../src/chemrefine/engines/pyscf/_runtime.py#L192-L262) distinguish a live calculation from an extracted tensor file. A raw integral dump can contain the nuclear constant and one- and two-electron terms without the full context for another solver. T35 should reject an underspecified conversion with a list of missing facts.

| Conversion | Required evidence |
| --- | --- |
| D20 → D21 | Verify molecule and state for molecular use, basis and orbital frame, spin blocks, tensor packing and convention, occupations, electron counts and all energy offsets. |
| D21 → D26 | Record mapping and reduction, mode and qubit order, coefficient units and which constants remain separate. |
| D23 → D24 | Preserve the root or ordered bra and ket, particle sector, coefficient conventions and common basis, including any rotations. |
| D24 → D35 | Confirm the chosen electronic index is defined on the available density, basis and operator. An active-space density may lack core contributions. |
| D25 → D27 | Bind the prepared state, operator, actual classical register mapping, measurement scheme and any conditioning or reconstruction. |
| D31 → D30 | A user or scheduler must provide missing workload, error and factory assumptions before physical costing. Keep the new workload separately identifiable. |

### How the builder should explain missing results

If the solver can emit an additional product only while it runs, request that product explicitly in the resolved plan. Adding a future link can therefore require a new upstream evaluation. Explain that cost before submission. If an already saved result is incomplete, inspection can identify what is missing without rebuilding it.

The [catalog links](catalog/handoffs.csv) retain the handbook's distinctions between a blocked quantity and a possible alternative route. A D03 scalar from T05 cannot supply T38. A companion T37 circuit from the same solve can. Both statements remain true even when a single GUI step requests all of them.

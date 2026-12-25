# Task interfaces for the proposed library

[Phase 1](README.md) · [Record directory](records.md) · [Every input and output](catalog/ports.csv) · [Task names and original inventory](catalog/tasks.csv)

**Read each row as one scientific responsibility.** A setting like charge selection can happen during configuration. An analysis can read an existing result. A calculation can call an engine. A workflow can expose a sequence of operations through a single interface. These distinctions prevent every preparation or review action from becoming a scheduled job.

## What a task promises

| Declaration | What a user or workflow builder should learn |
| --- | --- |
| Identity | Stable operation name, definition version and whether this is a calculation, preparation, configuration choice, analysis or composition |
| Named inputs | Role, accepted record and variant, number of values, whether nested references are allowed and any defaults or alternatives |
| Compatibility | Which records must share geometry, state, evaluation, atom order, basis, units, surface, revision or comparison group |
| Implementation | Provider and version, supported operations, method or model, requested products and any separate driver or optional dependency |
| Outputs | Which records are newly computed, preserved, conditional, native-only or selected by reference, including empty and ambiguous outcomes |
| Effects | Whether it only reads existing evidence, transforms data locally, schedules calculations or needs a decision |
| Reproducibility | Effective D13, source records and files, random seeds, completion and rejection evidence, release and invocation identity |

**For every task below**, D13 represents the relevant resolved inputs and choices. A setting can inherit its context from an enclosing calculation. The tables emphasize the main scientific data. The [relationship table](catalog/ports.csv) lists detailed conditions per record. “Native” means inspect the original engine evidence. “Proposed” identifies a new interface. The Qiskit rows use a separate development inventory. No row claims universal support across engines.

## T01–T11 · Molecular preparation and calculations

| Task | Required material and main output | Acceptance rule or limitation |
| --- | --- | --- |
| T01 Prepare 3D structures | D09 input → zero or more D01 frames grouped into D02 | Preserve source row and failures before numbering accepted frames. Keep authored graph and isotope evidence. A generated conformer has no calculated labels by default. |
| T02 Search for conformers | One D01 and D10 → D02 with member D01 and D03 where evaluated | A search can alter connectivity. Compare conformers only inside an eligible composition, state and chemical identity group. |
| T03 Dock a guest | Host D01, guest D01 and applicable D10 → D02 poses and D32 origin maps | A template can supply the guest. Resolve total state and per-occurrence identity. Keep the stage of each reported quantity. |
| T04 Solvate explicitly | Solute D01, D10, D11 and solvent definitions → D02 of actual clusters with D32 copy history | Check how many molecules were placed in each frame. Keep differently sized clusters in different groups unless a comparison protocol handles composition. |
| T05 Single-point energy | D01 and D10, with compatible method or model → preserved frame and D03 | Bind to effective input and state. D04, D20–D23 and exports depend on provider and request. A scalar alone cannot train a model or prepare a circuit. |
| T06 Resolve charge and spin | Defaults, overrides or supplied state → D10 | Distinguish total from fragment state and declared from provider-applied values. Recheck after any inventory change. |
| T07 Set implicit solvent | Solvent and implementation parameters → D11 | Setting a continuum adds no atoms. Physical comparisons need a solvent and reference convention. |
| T08 Optimize a geometry | D01 and D10 plus optimizer and evaluator → evaluated D01, D03 and convergence evidence | Check the final frame. A force on the penultimate geometry, a stale Hessian or successful termination alone cannot certify the result. |
| T09 Evaluate forces | D01 and D10 → D03 and D04 from one evaluation | Check gradient versus force, units, frame and each row. A route with no force reader leaves the label unavailable. |
| T10 Excited states | D01, D10 and root request → D22 or native D19, optionally a selected total D03 | Preserve excitation gaps, total energies and root diagnostics separately. Compare state character when ordering changes across geometries. |
| T11 Request NMR | D01, D10 and property request → native D19, future conditional D40 | The current request provides no general shielding reader. A site-resolved shielding needs axes and units. A shift additionally needs matched reference evidence. |

## T12–T19 · Scans, saddles and dynamics

| Task | Required material and main output | Acceptance rule or limitation |
| --- | --- | --- |
| T12 Relaxed scan | D01, D10 and D12 coordinates and targets → scan-point D01/D03 and a D14 order when recoverable | Preserve requested and realized values with original ordinals and gaps. ORCA can yield points. A final-frame fallback cannot supply a curve. |
| T13 Optimize a saddle | One near-saddle D01, D10 and solver settings → D01 candidate and D03 | An imported Hessian needs exact frame and settings. Verify modes separately. A pair is not a near-saddle guess. |
| T14 ScanTS | D01, D10 and D12 scan → refined saddle candidate with intermediate scan in D19 | Passing all individual points onward requires a verified point reader or separate scan. |
| T15 NEB-TS | D12 double-ended request, D10 and two matched D01 frames inside D38.mapped or equivalent checked files → D01 saddle candidate and D03 | Check row order, surface and endpoints before rendering. The native band is distinct from the saddle returned by the current reader. |
| T16 Follow an IRC | Checked saddle D01, appropriate D10, D12 direction and Hessian policy → directed native path evidence | Confirm actual algorithm, metric, starting mode, branch coverage and endpoint tests before claiming a connection. A final frame is insufficient. |
| T17 NEB or IDPP path | Matched endpoints and D12 path controls → D14 when extracted, otherwise native D19 | Distinguish interpolation from band relaxation. Inspect image files. The existing generic fallback cannot deliver all images. |
| T18 String methods | D12 double-ended request with D38.mapped or equivalent checked files → native string nodes if the job succeeds | The [Q-Chem writer](../../src/chemrefine/engines/qchem/input.py#L125-L141) replaces the first molecule block with one frame. Block a two-ended route that would lose the second geometry. Verify both endpoints before enabling this route. |
| T19 Nuclear dynamics | D01, D10, initial conditions, cell and integration settings → D15 when extracted, otherwise native D19 | Verify time step, frame stride, restarts and atom inventory. A readable final D01 does not supply a full trajectory. |

For T16–T19, a structured path or trajectory requires a verified reader or a separately documented external extraction and import. A native file alone can support inspection. For T15, verify final output rows independently before inheriting endpoint identities.

T14 and T15 can combine a path search with saddle refinement in one engine job. Preserve which stage produced each item. The current [ORCA template inspection](../../src/chemrefine/engines/orca/inspect.py) and [engine guide](../../docs/engines/index.md) distinguish these cases. T59 below is a reusable operation for generating an interpolation that other tasks can inspect without running an electronic search.

## T20–T31 · Vibrations, validation and selection

| Task | Required material and main output | Acceptance rule or limitation |
| --- | --- | --- |
| T20 Calculate frequencies | D01 and D10 → D05, with D03 and conditional D04/D06 | Keep the table, actual vector columns and Hessian availability separate. Verify evaluation, isotope masses and ordering. |
| T21 Read thermochemistry | D19 and D03 plus matched D05 if available → D06 | Keep a native extract identifiable when a table is missing. Comparative reuse requires verified source pairing, convention and conditions. |
| T22 Displace a mode | D01 and a usable D05 vector → new D01 for each requested displacement | Retain mode index, sign, scale, units and normalization. Old energies do not belong to the displaced coordinates. |
| T23 Sample random modes | D01 and D05 → D02 of sampled D01 frames, conditional child evaluations | Record seeds, weights, amplitudes and proposed versus evaluated children. Distinct trials can relax to one basin. |
| T24 Refine a minimum | Parent D01 and D05, optional child energies or thermal values → retained or promoted geometry and matching results | Preserve every attempt. Check the target on the winning geometry. A missing table is unresolved. |
| T25 Refine a saddle | Parent D01 and D05, target mode policy → retained or promoted candidate and matching results | Preserve the chosen imaginary direction while addressing additional instabilities. With only that direction, no child need be displaced. This step alone cannot show endpoint connectivity. |
| T26 Classify stationarity | D01, usable D05 and independent convergence information such as matched D04 or D19 residuals → D16 | Record thresholds, constraints, zero modes and missing data. A count alone cannot establish a reaction. |
| T27 Inspect motion | D01 and D05 with vectors, currently read from D19 → D17 | Check signed motion against mapped sites. The displayed strongest pairs may exclude a forming bond. |
| T28 Keep low energies | A D02 group with D03 plus matching D06 for thermal ranking → selected D02 and D18 | Require comparable references. Preserve exclusions and exact labels when selecting dataset rows. |
| T29 Keep high energies | D02 or D14 points with D03 plus D06 for thermal ranking → selected D02 and D18 | Keep the native order separately. A maximum at a scan boundary may be a poor saddle guess. |
| T30 Boltzmann weighting | D02 with D03 plus matching D06 for thermal weighting → weighted selection D18 and D02 | Bind population temperature, group, weighting convention and denominator. Record prefilter and survivor reports separately. |
| T31 Relative energies | Comparable members with D03 or D06 and a reference rule → D18 report | Name the reference. Differences from the lowest survivor are not automatically barriers, spin gaps or redox potentials. |

## T32–T37 · Training and electronic preparation

| Task | Required material and main output | Acceptance rule or limitation |
| --- | --- | --- |
| T32 Train or fine-tune | One D07 binding D01/D02 rows and D03/D04 labels, optionally initial D08 → new D08 | Validate each row, scope, split and model family. Keep the source ensemble unchanged. Weights alone do not guarantee optimizer recovery. |
| T33 Reuse a potential | D08 and requested D13 → new D13 model binding | Check model family, architecture, loader, exact weights and domain. Evaluation needs its own structure and state. |
| T34 Localize orbitals or extract tensors | D01 and D10 with a live D20 solution → D20 coefficient or integral representation | Match basis, localization, packing and method. A total energy cannot reconstruct the solution. |
| T35 Package molecular integrals | D20 plus explicit missing frame, spin and occupancy metadata → D21 | Check ordering, spatial versus spin blocks, occupation, constants and geometry. Packaging is a separate conversion. |
| T36 Analyze retained states | D22 diagnostics or D23 amplitudes → diagnostics or D24 | State and transition tensors require compatible bra and ket data. Spin, overlap and residual diagnostics require their own evidence. Compatible energies alone support energy differences. |
| T37 Export a bound circuit | Live supported solver context in D22 → D25.bound and mapped D26 | Request export during the solve. A serialized energy, determinant state or already measured sample cannot recover that context. |

## T38–T48 · Quantum reports

The molecular preparation tasks can feed some reports directly on the proposed linked route. A report preserves the supplied molecular ranking energy. A calculation using its own model, file or workload has independent scope. See the [method crosswalk](handoffs.md#one-qiskit-family) for the 23 algorithms in the consolidation plan.

| Task | Scientific inputs and output | Essential check |
| --- | --- | --- |
| T38 Measure Pauli operators | D25.bound preparation and D26 observable → D27 | Match logical ordering, width, measurement basis, grouping and any noise or uncertainty convention. |
| T39 Fermionic shadows | Compatible D25 preparation and measurement settings → D27 and measured D24 | Verify unreduced Jordan–Wigner ordering for the proposed route, applicable particle count and maximum measured order. |
| T40 Reconstruct a density | Measured one- and two-body D24 plus particle count → fitted D24 | Check tensor convention and basis. Match D21 for optional energy evaluation. Preserve the measured input separately. |
| T41 Variational evolution | Parameterized D25, ordered initial values and D26 → D29 | Require free parameters and consistent operator frame, time convention and estimator settings. A bound circuit cannot supply them. |
| T42 Lattice dynamics | Explicit D28 and time settings → D29 | Check spinful site order, occupations, coupling units and representation. This is an electronic lattice model. |
| T43 Double-factorized evolution | Compatible D21 and occupations → D29 and D25.evolution | Verify the integral restrictions and time grid. The evolution operation alone does not include the starting preparation. |
| T44 Circuit cutting | D25.bound, D26 observable and cut controls → D27 | Keep fragment identities, signed reconstruction weights, resource constraints and sampling information. |
| T45 Spacetime postselection | D25 Clifford payload, D26 checks and optional D25 preparation → D27 | Validate register roles and widths, noise settings, acceptance count and denominator before interpreting conditional means. |
| T46 Phase-estimation costs | D26 Hamiltonian and error budget → D31 query estimate | Keep squared overlap, energy units and oracle costs explicit. This estimate does not measure an eigenvalue. |
| T47 Factorized costs | Compatible D21, precision and, for tensor hypercontraction, required separate factors → D31 logical estimate | Record factorization, ranks, errors, basis, cost model and factor provenance. |
| T48 Physical resource estimate | Explicit D30 workload and machine assumptions → D31 physical estimate | Require scheduled cycles, factory limits, code and error assumptions. A query estimate alone is insufficient. |

## T49–T54 · Proposed identity and topology operations

| Task | Named inputs and outcome | Evidence boundary |
| --- | --- | --- |
| T49 Resolve atom correspondence | Source and target D01 frames with applicable D09, D19 or D32 evidence → D32 | Declare purpose. Preserve feasible alternatives, copies, additions and removals. A historical result and an endpoint hypothesis permit different uses. |
| T50 Propose topology | D01 plus authoritative input, state or observations as applicable → zero or more D33 and a D34 proposal | Keep provisional graphs, relation scope and reasons. No valid candidate is a reportable result. |
| T51 Collect bond evidence | D01 with source-specific D10, D19, D20 or D24 and any D32 → D35 | A reader can inspect existing evidence. A requested electronic calculation is a separately visible operation. An active-space tensor alone does not define an atomic index. |
| T52 Review and bind | D01, previous D34, zero or more D33 candidates and applicable D35 → revised D34 | Accept only a graph offered for that scope or introduce a new graph revision. Allow rejection and unresolved cases. |
| T53 Compare frames or track events | Mapped frames, path or trajectory with assignments or quantitative evidence → D36 | An endpoint difference has no time axis. Never confirm an event across a gap or from energy ordering. |
| T54 Assess a reaction | D36 plus claim-dependent evidence and a D12 target for a named match → D37 | Evaluate state, endpoint, reaction motion, branch and path coverage separately. A failed test and an unperformed test are distinct. |

## T55–T61 · Proposed endpoint preparation and selection

T50 supplies the graph-construction task for [PROMap](promap.md). T49 defines how to represent a valid atom correspondence. T57 uses it to search a set of alternatives under a bond-change hypothesis. The grouping operation belongs to the workflow.

| Task | Named inputs and outcome | Unit of comparison |
| --- | --- | --- |
| T55 Propose bond rearrangements | D12 side lists, frames, states and reviewed or explicitly branched graphs → D12 hypotheses | One reaction can admit several edit hypotheses. Preserve side-local atom selectors and provisional anchors. |
| T56 Orient and assemble | One hypothesis and conformer choice per fragment → D01 complexes, D32 placements and D38.oriented | One candidate binds both sides and one set of placements. The regrouping variant accepts a prior pair and verified relaxed frames. |
| T57 Enumerate atom mappings | D38.oriented and compatible edits and graphs → D32 endpoint hypotheses | Enumerate joint element- and isotope-compatible bijections. Record how much of the search was completed. |
| T58 Prepare mapped pair | One D38.oriented and one D32 hypothesis → D38.mapped with ordered D01 and projection | Keep both original frames and the original-to-output relationship. Reject double reordering. |
| T59 Interpolate | D38.mapped and interpolation controls → D14 with ordered D01 images | Check that first and last images correspond to the pair under the declared convention. Electronic evaluations are optional downstream work. |
| T60 Measure path length | One D14, its pair and metric → D39 | Require compatible axes, units and coverage. Bind the value to its exact candidate and path. |
| T61 Select candidates | A D12 request, group outcomes and possibly empty D38 and D39 collections → D18 plus selected D38 references | Select whole pairs within each reaction. Record ties, failures, exclusions and incomplete searches explicitly. |

## What the builder should check

First compare **type, variant, named role, number of items and grouping**. Then compare the scientific references and evidence required by the consumer. Finally check the selected implementation, including which results it actually exports. A missing conversion should be visible to the user before expensive work is scheduled.

For example, a conformer search and a saddle search both involve D01. T13 also needs a candidate near the saddle. T14 needs scan coordinates. T15 needs a corresponding product and atom order. The builder should tell the user which route is compatible with the input they actually have.

The [connection examples](catalog/handoffs.csv) cover valid, conditional and blocked routes. An absent pair of tasks does not imply a prohibition or guarantee of compatibility.

# What a scientific record means

[Phase 1](README.md) · [Field dictionary](catalog/fields.csv) · [Task interfaces](tasks.md)

**An atom can keep its name while moving. A geometry can stay fixed while its spin changes. One evaluation can return several quantities.** Those are three different relationships. ChemRefine needs to answer each one before reusing a result.

## A concrete example

An optimization ends on water geometry **g2**. During the last relaxation cycle it evaluated energy and forces at **g1**. At **g2** it reports an energy only. Another job evaluates the triplet at **g2**. All three rows could carry the same workflow label, *water-0*.

| Evaluation | Geometry | Charge, multiplicity | Available data | Eligible for a singlet energy + force dataset? |
| --- | --- | --- | --- | --- |
| A | g1 | 0, 1 | Energy and forces | Yes, if g1 is the intended frame and the label protocol matches |
| B | g2 | 0, 1 | Energy | Missing a matching force array |
| C | g2 | 0, 3 | Energy and forces | Different state |

The user can keep all three evaluations. To label the optimized singlet, request a matched energy and force evaluation at g2. Selecting A's forces by workflow label or C's forces by coordinates would silently produce an incorrect training row.

## Identity and ownership

| Reference | Identifies | When it changes |
| --- | --- | --- |
| Structure label | A lineage within a run | A new branch can mint a child label. A promoted child can retain the parent label. |
| Atom ID | One nucleus in an established lineage | A newly added atom, replica or unrelated import gets a fresh identity. Preserve verified survivors. |
| Geometry revision | An ordered nuclear frame | Change of coordinates, composition, isotope, atom order, physical cell or boundary semantics. A changed identity assertion requires a new version of the binding. |
| State reference | A specified charge and spin, relevant sector, target or root | A different state can reuse the same nuclear frame. |
| Evaluation ID | One scientific evaluation on the effective frame and state under resolved settings | A new cycle, image, state evaluation or fresh solution gets a distinct ID. Group outputs from the same evaluation. A multi-root solve also needs the root selector. |
| Record ID | One immutable version of a scientific record | Corrections and reinterpretations supersede existing records. They do not edit the evidence. |
| Invocation and attempt | A call in a workflow and the specific execution that produced evidence | A retry changes the attempt. A cached read points to the original producer and records reuse separately. |
| File and section | Exact source bytes, role, block and local row convention | A path alone cannot identify content. Several evaluations can share a file. |

A chemistry program can center, rotate or reorder a submitted frame. Retain the requested frame, the rendered input and the evaluated geometry separately when they differ. Apply a row map to each property block that needs it. A geometry match does not prove that a gradient in a different block uses the same ordering.

**D01 owns the nuclear frame.** Store element, atom ID, isotope or mass information when supplied, Cartesian position in Å, stable origin group and the cell and periodic axes when applicable. The compact topology examples use atom rows. The [field table](catalog/fields.csv) names equivalent columns. Column *i* refers to the same atom throughout. A model-specific mass override belongs with that calculation when it changes only the evaluator's convention.

**Store everything else by reference.** A molecular graph, charges, electronic root, energy, Hessian, thermochemistry, parent history, scores and log files have their own meanings and revision histories. A creation-state hint on a frame never overrides an evaluation's D10. Several graphs and several spin states can refer to one D01. An atom's origin in a solvent fragment survives even if its current covalent component changes.

### Where the existing structure fields go

The [fork's Structure](../../src/chemrefine/state.py#L36-L135) is a useful view of one result. A future implementation could preserve that view for existing callers and resolve the following scientific owners underneath it. This is a read mapping, not a request to migrate old runs.

| Current fields | Proposed owner | Important qualification |
| --- | --- | --- |
| `id`, `parent_id` | D01 lineage and D02 member occurrence | A parent can have many children. A merged structure needs D32 references to all source occurrences. |
| `atoms` | D01 plus D09 source and D32 row evidence | Preserve symbols and coordinates in order. Retain supplied isotope, masses, cell and periodic axes where available. |
| `energy_hartree` | D03 | An old number can be displayed even if its effective state or reference cannot be reconstructed. Restrict comparisons accordingly. |
| `forces_ev_per_a` | D04 | Require the geometry, state, axes, row mapping and matching evaluation for a training join. |
| `converged`, `terminated_normally` | Evaluation and attempt status | Neither flag substitutes for the other. Neither alone assigns a stationary point. |
| `gibbs_hartree`, `enthalpy_hartree`, `energy_zpe_hartree` | D06 | These fields are totals. Preserve missing conditions explicitly rather than inferring a temperature or standard state. |
| `imaginary_freqs`, `frequencies`, `normal_modes` | D05 | Tables can survive without the vectors. Keep an empty imaginary subset distinct from a missing table. |
| `resolved_from` | D18 selection and D02 occurrence history | Link to the accepted child's evidence. Do not create an extra scientific observation for the promotion. |

The [current serializer](../../src/chemrefine/cache.py#L530-L579) retains only symbols and positions from the atom object and omits mode-vector arrays. A reader cannot infer that an old result had no isotope labels or periodic boundaries merely because those fields are absent. Keep unknown context explicit. Let a future opt-in record preserve it at import, before a simpler representation is written.

### Shared header

Each record identifies a type, definition version, optional narrower variant, its immutable revision, producer or import, direct source revisions with roles and production status. Calculations also bind the exact effective settings and evaluation. An imported value can name a source document, frame and location. Future workflow releases should additionally identify the release and the fully scoped invocation within its parent.

- **Distinguish success, usability and scientific interpretation.** An engine can terminate normally without converging. A report can be complete while concluding that the chemistry is unresolved. A successful data import may lack a state.
- **Keep missingness explicit.** Distinguish unknown, inapplicable, below a print threshold, omitted, rejected and failed. Preserve a bound only when the source actually specifies it. A missing table differs from a parsed empty subset.
- **Write role-labelled references.** A comparison can have two D01 inputs with different roles. A collection can have several instances of the same template. Each reference names an exact revision, never a path or a current row number alone.
- **Bind large payloads without choosing a storage format yet.** A descriptor carries role, relative location, digest and digest method, format and version, data type, array shape, axis order, units, any index origin and source section. A missing companion array cannot be replaced by an empty one. Live objects such as a PySCF solution have process lifetime unless explicitly exported.
- **Keep history acyclic.** Resolve a request to effective settings, then reference those settings from the evaluation. A selection references preselection members. The surviving collection can reference that selection. A source collection cannot point to its own future decision.

## Shared values and units

A geometry, score and estimated cost all contain numbers. They are interchangeable only within a declared scientific meaning. Use the following common building blocks inside the record families. A new algorithm does not need to define these again.

| Value | Interpretation and check |
| --- | --- |
| Reference | Exact revision, expected family and variant, role and occurrence where needed. A label meaningful inside one file needs its source namespace. |
| Quantity | Numerical value, physical or statistical meaning, unit or explicit dimensionless status, convention, uncertainty when known and evidence for the value. A finite zero, an upper bound and a missing result need different representations. |
| Array or tensor | Named axes and their order, dimensions, element representation including complex values where applicable, frame, units and valid entries. Carry an index map when a provider omits or pads a column. |
| Ordered collection | Each member has an occurrence ID, subject revision, original ordinal, grouping key and outcome. Two copies of the same guest are independent occurrences. Preserve source order when presenting a sorted view. |
| Relation | Record the two sides or participants, the direction, scope and evidence. For a row map, identify which list supplies rows and which list is being indexed. |
| Decision | Requested claim, policy and version, considered records, exclusions, reasons and a disposition. A later review can change the decision while reusing the same observations. |

### Dimensions

Read dimensions locally to each field group. **N** normally counts nuclei in one ordered geometry. **K** can count members or coordinate definitions. **P** counts points along a path. **M** can count indexed mode columns or dataset rows. **T** counts frames in one fixed-inventory segment. For electronic tensors, distinguish **n** spatial orbitals, **m** spin modes and **q** qubits. An axis of length three might be Cartesian directions or three different atoms. Equal dimensions alone do not establish compatibility.

For example, one D07 row can carry forces for three atoms and the next for ten. Each D04 has shape N × 3 for its own D01. A packed representation must preserve boundaries between rows. A trajectory with an insertion starts a new inventory segment. Padding a missing atom with zero force would invent an observation.

### Preferred exchange conventions

| Data | Working convention | Preserve through conversion |
| --- | --- | --- |
| Coordinates and cells | Cartesian Å, cell vectors in rows | Original unit and precision, coordinate axes, periodic directions, any image shifts or basis transform |
| Molecular energies | Hartree (Eh) for D03 and D06 | Reference zero, electronic or total meaning, corrections and offsets. State whether a training target is a total or normalized per atom. |
| Forces | eV/Å in D04 | Source gradient or force convention, original units and any applied transform. A change of unit alone does not change a gradient into a force. |
| Vibrations and temperatures | cm⁻¹ for frequencies and K for absolute temperatures | Sign, mode numbering, normalization, masses, omitted dimensions, standard state and whether temperature applies to thermochemistry or population weighting |
| Motion and path coordinates | fs for nuclear time. Path index, angle, distance or electronic evolution parameter use their own axis definitions. | Actual time versus index, branch, restarts, stride and metric. Never infer elapsed time from an image count. |
| Candidate scores and reports | Metric-specific units or an explicit unitless value | Definition, normalization, comparison group and direction. A score measured in Å cannot enter an energy window. |

Retain native quantities and a reproducible conversion rule whenever interpretation depends on the transformation. The [existing quantity helpers](../../src/chemrefine/quantities.py) provide a reference for supported conversions. A relative report can display kcal/mol without changing the D03 values it cites. Tolerances should follow source precision, the algorithm and the purpose of a comparison. They are separate from the exact identity of a stored revision.

## Directory of record families

The [field table](catalog/fields.csv) specifies field groups, shapes, units and presence. Each row below identifies what a consumer must check beyond the family name.

### Molecular data and inputs

| ID | Unit of exchange | Reuse condition |
| --- | --- | --- |
| D01 | Molecular structure | Preserve the exact order, cell, boundary mask and atom identity scope. No bond inference is required to hold positions. |
| D02 | Structure ensemble | Preserve member revisions, explicit ordering, group keys, stage, per-member labels and exclusion history. Members can differ in atom count. |
| D03 | Molecular energy | Bind the energy in hartree to the geometry, state, selected root, evaluation, reference zero and included offsets. A gap is not a total. |
| D04 | Atomic forces | Store one finite Cartesian vector per atom in eV/Å. Incomplete or unmapped blocks remain D19 evidence. Preserve the original sign, unit and axes. Reverse a gradient's sign once. Pair training labels with the same D03 evaluation. |
| D05 | Vibrations and modes | Keep frequencies in cm⁻¹, valid mode indices, imaginary subset, numbering and vectors with normalization and mass convention when available. Check availability per column. |
| D06 | Thermochemistry | Distinguish a correction from a total. Track temperature, pressure or concentration standard, model and actual source. Preserve native extracts if structured frequency evidence is absent. |
| D07 | Labeled dataset | Bind each row to exact D01, D03 and D04 revisions. Record split membership, label policy and any transformed training representation. |
| D08 | Potential model | Identify family, compatible loader, exact weights, domain, initialization, training source and whether optimizer state is available. |
| D09 | Molecular input | Retain bytes or a verified source, frame or row, units, field names, authority, import conversion and rejected rows. Preserve authored graph, stereo, isotope and map evidence where present. |
| D10 | Charge and spin | Distinguish fragment and total states, requested and applied values, root or state sector and unsupported settings. Unknown is an explicit value. |
| D11 | Solvent settings | Preserve continuum parameters and separately requested explicit components and counts. Actual inventory belongs to the resulting D01/D02. |
| D12 | Reaction specification | Identify sides, occurrences, intended changes, selectors and mapped constraints or the appropriate scan, saddle or path request. Each proposed edit branches from a request. |
| D13 | Task settings | Version the operation, implementation, method or model, optional driver, state and solvent bindings, resolved defaults, resource constraints and seeds. |

### Paths, analyses and supporting evidence

| ID | Unit of exchange | Reuse condition |
| --- | --- | --- |
| D14 | Scan or reaction path | Preserve scan or image index, ordered frame references, algorithm, direction, requested and realized coordinates, gaps and evaluation references when available. Generated images can lack energies. |
| D15 | Nuclear trajectory | Time in fs, integration step, segments, positions, PBC, cell and ordering. Dimensions T and N are local to a segment. Track restart boundaries and changing inventories. A path index alone supplies no physical time. |
| D16 | Stationary-point assessment | Record optimizer or residual evidence, constraints, usable mode coverage, thresholds and classification in the analyzed space. Keep incomplete tests explicit. |
| D17 | Mode analysis | Identify a specific vector, axis frame, normalization, phase convention and selected sites. Pair-distance projections do not by themselves assert bond changes. |
| D18 | Selection and energy report | The energy variant binds D03 or D06 values and the population denominator. The score variant binds D39 and its comparison rule. Both retain member identity and rejection reasons. |
| D19 | Native job files | Identify a preserved input, output, sidecar, binary or block with job, attempt, content, format and target evaluation. A file name cannot guarantee a reusable property. |

### Electronic structure and quantum data

| ID | Unit of exchange | Reuse condition |
| --- | --- | --- |
| D20 | Orbitals and raw integrals | Identify live solution versus extracted tensors. Require compatible orbital definition, localization, occupations, tensor order and packing. |
| D21 | Portable molecular integrals | State the orbital and spin frame, real or complex convention, electron sector, active space and constants. Bind geometry and state for molecular use. |
| D22 | Electronic roots and diagnostics | Identify the Hamiltonian or reference problem, physical root, state sector, absolute energies or gaps and diagnostics. Solver order alone need not track a state across geometries. |
| D23 | Determinant states | Preserve amplitudes, determinants, root IDs, bit order, orbital rotations and normalization. These describe states in one frame. |
| D24 | Reduced density matrices | Declare state, transition, measured or fitted origin, ordered bra and ket, tensor convention, frame and available orders. Preserve raw measurements and fitted estimates separately. |
| D25 | Quantum circuits | Declare bound preparation, parameterized ansatz, check payload or evolution. Require the register, wire order, parameter binding and any reference preparation. |
| D26 | Pauli operators | Distinguish Hamiltonian, measurement observable and error-detection check. Track coefficient units, offsets, frame, mapping, reduction and qubit order. |
| D27 | Measurement records | State whether data represent occupation, randomized frames, Pauli groups, cuts or selected outcomes. Retain register interpretation, samples, acceptance and uncertainty where defined. |
| D28 | Fermionic lattice model | Identify site and spin-mode order, edges, parameters, particle occupation and energy convention. Electronic lattice sites need no D01 nuclear interpretation. |
| D29 | Quantum state trajectories | Keep real versus imaginary evolution, time units, state frame, parameters and observables. These records do not contain nuclear velocities. |
| D30 | Logical workload and hardware model | Require explicit schedule assumptions, cycles, counts, factory rates, physical error model and target. A gate count cannot uniquely supply them. |
| D31 | Quantum resource estimates | Distinguish query, factorization, logical and physical estimates. Bind cost model, success budget, assumptions and units to every count or duration. |

### Chemical interpretation and preparation

| ID | Unit of exchange | Reuse condition |
| --- | --- | --- |
| D32 | Atom correspondence | Declare historical transfer, endpoint hypothesis or file projection. Account for additions, deletions, copies, transforms and jointly possible alternatives. |
| D33 | Molecular topology | Define the relation being asserted, atom and image scope, edge and group types, charge, stereo, order vocabulary, coverage and model. Keep alternative drawings separate. |
| D34 | Topology assignment | Bind an exact geometry and state or explicit state-independent scope to candidate graphs, the decision, authority, permitted use and evidence. Only an accepted decision picks one candidate. |
| D35 | Quantitative observations | Keep metric, units, signed or bounded values, evaluated sites, evaluation and source. A printed electronic index is independent of formal bond order. |
| D36 | Change history | Identify the comparison axis, maps, selected assignments or comparable observations. Separate net and intervening changes, inventory edits, contact changes and chemical interpretation. |
| D37 | Reaction assessment | Bind actual observations to the claim. Record stationarity, mode, path and endpoint checks independently, including contradictions and insufficient coverage. |
| D38 | Endpoint pair | The oriented variant groups two assembled complexes. The mapped variant also requires one complete compatible cross-side mapping and the exact common-order output projection. |
| D39 | Candidate score | Bind one measurement to a subject, source path where relevant, group, protocol, value, units and validity. A missing score can record failure but cannot win. |
| D40 | NMR properties | A future extraction must bind a nucleus to an isotope scope, frame and evaluation. A derived shift cites its shielding and reference. See the [ORCA treatment of NMR referencing](https://www.faccts.de/docs/orca/6.1/tutorials/spec/NMR.html). |

## Four distinctions that prevent silent mistakes

### 1. Identity, correspondence and row order

The same number can be a source-file index, an external reaction-map label or a local row. Attach a namespace and index base to each. Use stable, separately scoped IDs for atom occurrences. Preserve known labels as evidence. A new frame with unknown origins can receive fresh local identities so that its own forces are usable. It cannot silently inherit atom-specific annotations from a previous frame.

| D32 purpose | What can follow | What remains unproved |
| --- | --- | --- |
| Historical transfer | Verified survivors retain their atom identities. Added, copied and removed atoms are explicitly accounted for. | That two distinct placements of a guest are the same pose |
| Endpoint hypothesis | An admissible atom correspondence for comparing two independent sides | Nuclear history between those inputs |
| File projection | A precise row permutation for one serialization or result block | An independently verified chemical mapping |

A row may point to a different source occurrence after a merge. Every source must be retained, copied with a fresh target ID, explicitly removed or unresolved. Keep *jointly feasible* assignments. Two alternatives for each of two equivalent hydrogens cannot be combined in a way that maps both to the same nucleus.

When an exact rigid transform is justified, specify a proper rotation **R**, translation **t** in Å and row source **p**. For column vectors, positions obey **yᵢ = R xₚ₍ᵢ₎ + t**. A force vector transforms by **R** after the same reorder. A Cartesian second-rank tensor requires both axes to transform. An alignment to a relaxed geometry quantifies similarity only. It does not make two evaluations identical. Reflections require separate treatment because they may change stereochemistry.

### 2. Topology and observation

A proposed edge can be a covalent bond, a coordination relation or a geometric contact. Record the kind, participating atoms, any image and the declared domain. A known bond can have unknown order. A contact can have no order concept. Missing an edge in a partial graph says nothing about its absence. Missing an observation in a thresholded printout says nothing about its exact value.

| Chemical context | Minimum information for a defensible interpretation |
| --- | --- |
| Organic molecules | Preserve a supplied graph, stereochemistry and alternatives such as resonance forms. Name the equivalence policy for each comparison. |
| Ions and radicals | Keep total state, localized formal labels and measured partial quantities distinct. Unknown spin cannot be filled by choosing a convenient drawing. |
| Transition metals | Keep metal coordination, donor identity and model scope separate from ligand covalent connectivity. Document unassigned states. |
| Organometallics | Permit group binding and hapticity, partial scaffolds and multiple defensible interpretations. Do not require an integer bond to every donor. |
| Periodic systems | Preserve real cell and boundary mask, cell-image shift, direction and wrapping convention. One atom can contact a nonzero image of itself. |
| Mixed systems and changing inventories | Track which sites were inserted or removed and which relation sets are covered. A ligand or solvent copy can move across components while preserving its origin. |

With lattice vectors in rows, the displacement from *a* to image *s* of *b* is **rᵦ − rₐ + s · cell**. A shift component on a nonperiodic axis must be zero. Reversing a pair reverses its shift. Canonicalizing an undirected pair must preserve any separate donor direction. The [ASE neighbor-list convention](https://docs.ase-lib.org/ase/neighborlist.html) is a useful boundary check.

### 3. Results and evidence

A D19 file can be sufficient to support inspection and insufficient to populate a D14, D15 or D40. Cite its exact section before interpreting it. A D35 observation can support a D34 decision, but the decision also needs a graph, a scope and a policy. A D36 comparison can support a D37 assessment when the desired claim is defined. Preserve the distinction between missing evidence and evidence against a claim.

### 4. Record families and storage

A field group can refer to an existing native file or array without copying it into every structure. Boundary checks occur on the actual source, including content and frame metadata. Keep a small result inline where useful. Store heavy tensors once under a verified descriptor. The choice of JSON, a columnar store or another persistence layer can be deferred. The current cache remains responsible for existing recovery decisions.

A family warrants a separate identity when its evidence, lifetime, consumer or validity can change independently. A bounded variation of the same relationship can use a tagged variant. This is why D38 is separate from D12 intent, D39 can be rescored independently of D38, and both energy and path ranking can use D18 without assigning a path an electronic energy.

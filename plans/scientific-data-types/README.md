# Phase 1 · Scientific data types for ChemRefine

The scientific interfaces are available in the [installed planner](implementation.md). The original design notes below describe the reasoning and evidence available on 24 December 2026. Some examples discuss future scientific products. Consult the live registry and the selected implementation before scheduling a calculation.

**Recommendation.** Keep a structure small. Give it an ordered set of nuclei, coordinates, persistent atom identifiers and boundary information. Use separate records for calculations, chemical interpretations and decisions. Let a task declare which of those records it reads and returns. A workflow can expose the same interface as a single operation.

Consider the question *Can I take the output of a geometry optimization and train a model on it?* The atom list and energy may be available. The final gradient may belong to an earlier cycle. A check on the exact geometry and evaluation should identify the missing force label and offer a new force calculation. It should never label the final geometry with the last gradient it happens to find.

## What to read

| Decision | Guide |
| --- | --- |
| What lives on a structure, what gets its own record and how references work | [Record design and directory](records.md) · [Units and dimensions](records.md#shared-values-and-units) |
| What can go wrong when two tasks exchange data | [Two real examples from the archived water and HCN runs](worked-examples.md) |
| What each task needs, what it can return and when a connection fails | [All 61 task interfaces](tasks.md) |
| How PROMap can be built as a reusable workflow | [Reaction preparation, mapping and ranking](promap.md) |
| How an electronic solver, trained model or circuit can be reused safely | [Handoffs across engines and tasks](handoffs.md) |
| Which behaviors to test first and what remains a design choice | [Verification and delivery sequence](verification.md) · [64 review cases](catalog/review-cases.csv) |
| The detailed tables, with one row per field group, task or relationship | [Filterable catalog](catalog/README.md) |

## What the inventory requires

| Record families | What they represent | Key distinction |
| --- | --- | --- |
| D01–D08 | Geometry, collections, energy, forces, vibrations, thermal quantities, datasets and trained potentials | A result belongs to an evaluation of a particular geometry. |
| D09–D13 | Inputs, charge and spin, solvent, reaction intent and effective settings | A requested setting can differ from the one the provider used. |
| D14–D19 | Paths, trajectories, stationarity, motion, selection reports and native evidence | Order can mean energy rank, path position or physical time. |
| D20–D31 | Orbitals, integrals, roots, states, densities, circuits, measurements, dynamics and resource estimates | A molecular state, a circuit and a laboratory measurement have different reuse conditions. |
| D32–D37 | Atom correspondence, topology, assignment, observations, change history and reaction assessment | A measured contact, a proposed bond and a confirmed reaction are different claims. |
| D38–D39 | Endpoint pair and candidate score | A single selection must carry both geometries and their map. A length is never stored as energy. |
| D40 | Site-resolved NMR property | A native output can exist without a parsed shielding. A chemical shift also needs a reference. |

These **40 families** are names for scientific meanings. They do not prescribe 40 classes, tables, dependencies or user choices. A structure-only calculation can run without assigning a bond graph. A calculation on a standalone lattice model need not invent a molecule. D40 is a proposed future interface for the existing native-only NMR request.

The original **102 inventory entries** map to **48 task roles**, including four supporting roles without inventory numbers. The topology plan adds **T49–T54**. Endpoint preparation adds **T55–T61**. The resulting **61 roles** include calculations, options, preparation, analysis and file conversions. A role can run inside a larger calculation. Counting roles does not count scheduled jobs.

## What changes for a published workflow

A researcher preparing a transition-state search should be able to use one of three entry points.

| Starting material | Necessary work | What another workflow receives |
| --- | --- | --- |
| Separate reactant and product species | Establish topology, propose edits, orient the fragments, compare mappings and rank paths | One or more selected D38 mapped pairs plus a D18 selection report |
| Two endpoints and a trusted atom mapping | Validate the correspondence, state and ordering. Preserve the source files. | The same mapped-pair interface |
| An existing saddle guess | Check state and settings, run a saddle optimization and assess the result | A D01 candidate with calculation evidence. A connectivity claim still needs endpoint evidence. |

**PROMap belongs in the catalog as a versioned workflow.** Its inputs can be a D12 reaction request referencing D01 species and D10 state records. Its primary output is a D38 mapped pair, or an explicit unresolved selection. The record types carry enough information for a different preparation workflow to serve the same downstream calculation. [The proposed decomposition](promap.md) separates the preprint's scientific idea from choices that still need verification.

A second researcher should be able to replace the interpolator or path metric. That produces a derived workflow with its own settings and evidence. The original publication stays linked. A successful input check establishes compatibility only. Reproducing a numerical result or a published benchmark needs its own evidence.

## Original implementation priorities

Start with one complete journey for a small molecule. Preserve the source, assign stable local atom IDs, follow their ordering into an engine calculation and recover an energy and force label after save and reload. Repeat with reordered rows and an ambiguous pair of hydrogens. A user should see which results are safe to reuse, which are incomplete and why.

This exercises D09, D01, D10, D13, D19, D32, D03 and D04, plus a shared record header. Add D02 for multiple frames and D07 to test the training boundary. Build out topology decisions and paired endpoints on that foundation. No change to Rust recovery logic, runtime dispatch or public YAML is needed to review this plan.

## Scope of the evidence

The molecular baseline is [quac88/ChemRefine at 64b26bcf](https://github.com/quac88/ChemRefine/tree/64b26bcf526d4336de39201d55fb1fbcd7a3262b). The [current state model](../../src/chemrefine/state.py), [step configuration](../../src/chemrefine/config.py), [energy filtering](../../src/chemrefine/filtering.py) and [engine contract](../../src/chemrefine/engines/api.py) describe existing behavior. They do not implement these proposed record families. The Qiskit review uses a **separate development line** and qualifies proposed links accordingly. The [verification notes](verification.md) describe source versions, checked coverage, evidence limits and the remaining decisions.

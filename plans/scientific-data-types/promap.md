# PROMap as a reusable endpoint preparation workflow

[Phase 1](README.md) · [Task interfaces](tasks.md) · [Record directory](records.md)

**The test of the architecture is substitution.** A researcher can prepare endpoints using PROMap, import a trusted pair, or choose a later published method. Each route can supply the same D38 mapped pair to a compatible search. A researcher who wants only the prepared endpoints can stop there.

## What comes from the paper

The [Maiti, Buttar and Duarte preprint, version 1](https://doi.org/10.26434/chemrxiv.15013548/v1) describes generating reaction endpoints from separate three-dimensional species. Graph-based bond rearrangement proposals guide rigid assembly. The approach examines compatible graph mappings and ranks endpoint choices by interpolated path length. The [deposited abstract](https://api.crossref.org/works/10.26434/chemrxiv.15013548/v1) also describes sensitivity to the metric and an extension using conformer sampling and complex optimization before mapping.

**Evidence limit.** This decomposition is a ChemRefine design based on the abstract. The full protocol, supplementary data, released code, license for any software reuse and reference outputs have not been verified. The task names, types and example below are proposals. No default potential, interpolation algorithm, success threshold or benchmark result is claimed for a ChemRefine implementation.

## External interface

| Role | Proposed meaning |
| --- | --- |
| Reaction | One D12 preparation request. Each side contains at least one separately identified occurrence with a D01 frame and D10 state scope. Equal formulas do not imply one occurrence. |
| Constraints | Optional known correspondence, atom anchors, stereo or bond-change constraints, allowed transformations and approved graph evidence. Record who supplied them. |
| Protocol | D13 with workflow release, task implementations and versions, graph policy, orientation controls, search limits, metric and selection policy. |
| Primary result | A selected D38.mapped pair for a resolved single choice. Keep both role-labelled geometries, original identities, chosen mapping, projection and checks. |
| Decision | A D18.score comparison per reaction. It retains candidate identities, D39 scores or reasons for their absence, completeness, ties and selection. Every upstream invocation records branch outcomes, including empty outputs. |
| Inspectable intermediates | Placement maps, graph alternatives, hypotheses and paths by reference, with explicit retention. A workflow may keep scores while releasing large arrays only if the retained evidence policy allows it. |
| Unresolved outcome | Keep reasons and available alternatives. An empty or tied result cannot silently bind a consumer that requires exactly one eligible pair. |

The public unit is one reaction. A batch is a collection keyed by reaction ID. Ranking happens inside each reaction and comparison protocol. There is no global minimum across unrelated reactions.

## Inside the workflow

| Operation | What changes | What must stay connected |
| --- | --- | --- |
| T50 Propose topology, T51/T52 where needed | Recover authored chemistry, gather appropriate evidence and decide which graphs are eligible | Record the state, atom namespace, graph scope and any permitted alternatives per fragment. A complete organic covalent graph does not imply complete metal coordination. |
| T55 Propose rearrangements | Derive alternative D12 hypotheses from compatible graph interpretations | Give each hypothesis an ID. Use atom selectors local to each side or provisional anchors. A final permutation is not a prerequisite. |
| T56 Orient and assemble | Place the fragment instances under the hypothesis and create D38.oriented | Both D01 complexes cite the exact chosen conformers. Preserve per-fragment transforms and merge maps. Do not confuse the artificial origin in an assembled frame with molecular identity. |
| T57 Enumerate mappings using T49 semantics | Generate complete D32 endpoint hypotheses compatible with the proposed edits and constraints | Bind each map to the exact pair. Keep all permitted alternatives or explicitly record the search bound, equivalence rule and omissions. |
| T58 Materialize a pair | Reorder the product once into the reactant order and write D38.mapped | Preserve the original product, a verified D32 transfer to its reordered D01 and a separate D32 file projection. A change of row order leaves the product's own persistent atom IDs intact. |
| T59 Interpolate | Create one D14 path per eligible candidate and interpolation protocol | Cite the same pair, surface context, native image order and endpoint convention. Images are geometric until evaluated. |
| T60 Measure | Calculate a D39 path score | Cite the candidate and D14 revision, definition, units, image policy, alignment, normalizations and any masses or other weights. |
| T61 Select | Compare all eligible alternatives within the declared reaction group and produce D18.score | Select references to entire D38 pairs. Preserve the ranking rationale and distinguish a partial best-so-far from an exhaustive result. |

**Scope of graph evidence.** Keep unannotated XYZ in proposal-only mode. An explicit exploratory branch can explore a candidate graph while preserving its status. With verified D32 placements, a union of fragment graphs can describe the intrafragment relations already covered. The union alone cannot assert or exclude a new interfragment bond or contact. Assess the assembled complex through T50–T52 if the mapping or interpretation needs that relation. Preserve unknown, proposed, ambiguous, accepted, rejected and conflicted decisions.

**Why T55 can precede T57.** A provisional correspondence can support a proposed bond change without fixing the mapping of all spectator atoms. Record what is fixed, what is provisional and which graph constraints would make that proposal impossible. If no full map satisfies the proposal, reject that branch. The selected edit remains an *intention* in D12. It does not establish an observed change in D36.

**Why T57 and T49 are related.** T49 supplies the common correspondence rules for one claimed relation. T57 decides which endpoint hypotheses to enumerate under a particular search. A matching library can collapse equivalent matches or cap results. For example, [RDKit exposes both uniqueness and maximum-match controls](https://www.rdkit.org/docs/cppapi/structRDKit_1_1SubstructMatchParameters.html). A returned list alone does not establish complete coverage. Require a known exhaustion condition for an exhaustive claim. A symmetry reduction also needs justification under the actual orientation and scoring metric.

## Worked example · methyl chloride and fluoride

This is an illustrative substitution, **CH₃Cl + F⁻ → CH₃F + Cl⁻**. Supply the two 3D fragments on each side. For this example each combined side has charge −1 and multiplicity 1. The intended edits are loss of C–Cl and gain of C–F. Each side has six nuclei. The three equivalent hydrogen sites permit six permutations if there are no additional identifiers or stereo constraints.

### Follow one candidate through the row conventions

Use zero-based rows here. A proposed correspondence for one set of independently supplied endpoints is shown below. The letters on hydrogen atoms are local labels only.

| Assembled reactant row | Reactant atom | Chosen original product row | Product atom | Product row sent to the engine |
| --- | --- | --- | --- | --- |
| 0 | C | 0 | C | 0 |
| 1 | Cl | 2 | Cl | 1 |
| 2 | F | 1 | F | 2 |
| 3 | H-a | 4 | H-y | 3 |
| 4 | H-b | 5 | H-z | 4 |
| 5 | H-c | 3 | H-x | 5 |

The original product file has rows **C, F, Cl, H-x, H-y, H-z**. The engine receives **C, Cl, F, H-y, H-z, H-x**.

| Relation | Row convention | Contents |
| --- | --- | --- |
| D12 supplied map, if present, or forward view of a T57 hypothesis | Original product row for each reactant row | 0, 2, 1, 4, 5, 3 |
| D32 endpoint hypothesis with original product as target | Reactant row for each original product row | 0, 2, 1, 5, 3, 4 |
| D32 output projection with ordered product as target | Original product row for each ordered product row | 0, 2, 1, 4, 5, 3 |
| Correspondence after preparing the two files | Output product row for each input reactant row | 0, 1, 2, 3, 4, 5 |

The three-cycle on hydrogen rows exposes an inverse-map error that a two-atom swap would miss. Check both inverse compositions, that all six source rows appear exactly once and that the reordered coordinates come from the indicated original rows. Checking element order alone will miss an incorrect hydrogen permutation. Testing the map against itself must not become a substitute for independent row evidence.

This choice is usable for a geometric path. A favorable path score does not prove that H-a physically became H-y. Identity conclusions shared by all surviving mappings can be reported separately. Isotopic substitutions, known identity anchors or stereochemical constraints can reduce the allowed set.

### Test a selection without claiming a chemical result

Take two orientations, **A** and **B**, with six permitted mappings each. This makes twelve candidate pairs. The following counts are invented for a design review. They do not come from the paper.

| Situation | Record to retain | Decision under an exhaustive, single-winner policy |
| --- | --- | --- |
| Twelve finite, comparable scores and one strict minimum | All twelve score references and a D18 group decision | Pass the one selected D38.mapped revision |
| Eleven finite scores and one interpolation failure | Eleven D39 values. D18 cites the failed T59 attempt directly. There is no twelfth path or score. | No exhaustive winner. Report the best observed candidate only if the workflow separately permits it. |
| A path exists but its metric is undefined | A D39 referring to that path, with a reason and no value | Exclude it under the stated policy. Never substitute zero. |
| A limit stopped enumeration at ten | Ten attempted candidates and a truncated branch with its limit | Preserve search status. Do not assume how many unseen candidates would have existed. |
| Two minima within the declared tolerance | Both candidate IDs, difference and tie definition | Return a tie or apply the declared deterministic tie policy. Retain the ambiguity. |
| Every map violates a trusted isotope anchor | Completed empty search with the incompatibility reason | No D38.mapped output. A valid empty set is distinguishable from a crashed search. |
| Two reactions were processed together | Two reaction groups with independent coverage | Choose independently. A shorter path for a second reaction cannot eliminate the first. |

**Empty and failed branches.** Declare the group under the original D12 and D13 before enumeration. Every invoked task records the branch key, parent invocation, attempts, completion, retained output IDs and any failure, pruning or truncation. A successful search with zero outputs still has a coverage record. T61 receives this accounting and the pair and score collections, which can both be empty. D39 refers to the previously declared group, never to the D18 it helps produce. Missing coverage is an unresolved search, even if every available score is finite.

A candidate's identity includes its reaction, hypothesis, fragment occurrences, conformer choices, orientation and complete mapping. A path additionally identifies its interpolation and preprocessing. A score adds its metric. Separate *which candidate was measured* from *which candidates are comparable*. Grouping by orientation or atom map would incorrectly select a separate winner within every alternative.

### What can be reused after an edit?

| User change | Earliest result that needs reconsideration |
| --- | --- |
| Change the requested number of winners | T61 if all compatible prior scores and exclusions are available |
| Change the path metric | T60 if the full ordered images, frame and required properties were retained. Revisit earlier pruning if it depended on the old metric. |
| Change the interpolation or constraints on images | T59, also revisit any optimizations or pruning using that interpolation |
| Change an isotope anchor, allowed bond changes or graph selection | The first task that actually depended on it. Affected hypotheses, orientations and maps may all change. |
| Change the basis used only for the later TS calculation | The downstream calculation. A preparation variant that optimizes complexes at that level also depends on it. |
| Change only an author affiliation or catalog description | Citation or display metadata. Keep computed scientific content unchanged. |

These are dependency rules for future reuse. They do not alter current cache behavior. A request to inspect or rebuild from existing evidence cannot silently trigger a missing calculation.

## The boundary with ORCA

[ORCA's NEB documentation](https://www.faccts.de/docs/orca/6.1/manual/contents/structurereactivity/neb.html) uses a reactant geometry and a product file with matched atom rows. It recommends relaxed endpoints or explicit endpoint preoptimization. ChemRefine's [NEB-TS fixture](../../tests/data/engines/orca/nebts/step1_0.out#L212-L219) demonstrates the product-file convention. The [ORCA writer](../../src/chemrefine/engines/orca/input.py) resolves existing quoted auxiliary files. These are useful foundations for an eventual adapter.

A future handoff should meet five conditions.

1. **Pair association.** One job resolves exactly one D38.mapped with matching original and prepared revisions. A two-frame ensemble would permit independent filtering and cannot guarantee this association.
2. **Chemical scope.** Verify composition, isotope inventory, total charge, supported spin surface, boundary treatment and any constraints for the selected method. An unsupported periodic or mixed-surface case remains inspectable without automatic export.
3. **Actual rows.** Verify both serialized files against the selected pair, the index convention and the tolerance justified by file precision. Capture both file identities. Changing only the product must change the job's input identity.
4. **Endpoint readiness.** Retain the evidence for endpoint minima or an explicit preoptimization request. If optimization alters the chemical assignment, revisit correspondence and eligibility before interpreting the path. Keep the ranking geometry distinct from the actual engine endpoints.
5. **Result scope.** The current [engine guide](../../docs/engines/index.md) describes a final saddle candidate for NEB-TS. A band, verified first-order saddle, intended reaction, or barrier each requires additional evidence. A successful parser or the length of an interpolation cannot supply it.

## Publication boundary

The base catalog entry should record the primary DOI and version, contributions of the method authors and implementers, reuse rights for included files, workflow release, dependency versions, requested parameters, resolved defaults and per-case evidence. Keep the following levels of evidence visible individually.

- **Designed.** The task interfaces and compatibility rules are specified here.
- **Runnable.** A versioned implementation can execute with explicit dependencies and a retained test input.
- **Reference checked.** Identified input files produce the reference mappings or accepted equivalents and scores under declared tolerances.
- **Benchmark evaluated.** A recorded protocol states dataset version, eligible cases, denominators, failures, downstream search settings and the criterion for recovering the intended transition state.

The present entry is at **designed**. Before claiming fidelity, verify graph construction and rearrangement bounds, the orienting potential and sampling policy, symmetry handling, interpolation and exact path metric, tie handling, endpoints, and any optional optimizations. Distinguish failures in graph choice, orientation, mapping, interpolation, electronic search and validation. A TS recovery rate cannot be reported as an atom-mapping accuracy.

## Optional conformer and relaxation variant

Add T02 before assembly. If T08 optimizes the assembled complexes before final mapping, the workflow must put the two new frames back together.

1. Give each optimization input the reaction ID, hypothesis revision, original pair revision, trial or conformer branch and side. Preserve the accepted attempt and rejected attempts for each role.
2. Require exactly one eligible reactant and product for each intended comparison. Duplicate successes need an explicit decision. Never combine rows by completion order. A failed product cannot borrow the next pair's product.
3. Use T49 to verify correspondence from each unrelaxed complex to its own relaxed geometry. Relaxation does not preserve the original rigid transform. Revisit topology assignments at the new geometries before relying on them.
4. Use a second T56 invocation in its regrouping role to bind the two verified frames into a fresh D38.oriented. Link its parent and maps. Keep original placement evidence on that parent. Regrouping adds no extra orientation calculation.
5. T57 now sees the new frames. If a graph or state changed incompatibly, stop that branch or open a new explicit hypothesis. Record the disposition even if one branch is the only survivor.

This variant should carry its own release and evidence. The same D38 output keeps the downstream consumer independent of how the endpoints were prepared.

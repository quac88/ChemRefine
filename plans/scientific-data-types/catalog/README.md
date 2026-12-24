# How to read the scientific task catalog

**Design proposal · 24 December 2026.** These four tables are review material. They do not configure a job or define a released file format. Open a CSV on GitHub to filter by a task such as **T15** or a record such as **D38**.

| Question | Table | What a row means |
| --- | --- | --- |
| What work is represented? | [Tasks](tasks.csv) | One of 61 task roles, its unit of work and the original inventory entries it covers |
| What must be retained? | [Fields](fields.csv) | A field or group of fields, shape, units, presence and interpretation. Eight shared fields plus variant and coverage qualifiers apply across record families. |
| What can a task receive or produce? | [Task inputs and outputs](ports.csv) | One task, one record family, one direction and a role with its condition |
| Can one task supply another? | [Example connections](handoffs.csv) | A particular use of a result and what else must happen for the connection to be valid |

The **T** and **D** numbers are stable cross-references for discussion. The numbers do not specify execution order or imply a public API. The same type can be needed in several roles, such as the host and guest of T03. Read the role and condition together.

## Try a lookup

1. In **tasks**, T15 is a double-ended transition-state search.
2. In **ports**, T15 accepts a reaction specification (D12) and, on the proposed prepared-pair route, the corresponding endpoint pair (D38). The latter binds both geometries. There is no need for a second, conflicting copy of the product.
3. In **fields**, D38 identifies its reactant, original product, common-order product and map. Check the mapped variant and state policy.
4. In **handoffs**, T56 → T15 is blocked because orientation does not establish atom order. T61 → T15 can supply a selected pair with additional calculation settings. A verified import can enter later in the same sequence.

## Reading inputs and outputs

| Direction | Role | Interpretation |
| --- | --- | --- |
| In | Requires | The logical value must be available. A nested reference or resolved setting can supply it. |
| In | Optional | The operation has a route without this input. It becomes required when the selected route depends on it. |
| In | Alternative | Choose the compatible source for the stated role. Avoid supplying conflicting versions of the same input. |
| In | Manual | Select, inspect or convert before transfer. The consumer cannot read the source directly. |
| Out | Produces | The successful route creates this kind of result. A search may have an empty result set. |
| Out | Conditional | The producer needs specific settings, capabilities or retained evidence. |
| Out | Passes | Retain the original revision or a subset. The step did not recompute the result. |
| Out | Native | Evidence may exist in an engine file. A structured, reusable value still needs verified extraction. |

A required field can explicitly contain **unknown** where the definition permits it. A calculation that needs a resolved value still has to check it. For a tagged family, fields marked required apply within the relevant variant. An absent field carries no numerical value. A displayed zero must have evidence.

**Scope of the tables.** The inputs and outputs table lists direct scientific relationships, selected pass-throughs and important nested dependencies. It omits general bookkeeping, automatic ensemble wrapping, incidental file reads and checks inherited through an exact reference. For instance, the 11 Qiskit reports can carry D02 unchanged in a molecular run. A standalone hardware estimate needs no molecular structure. A D32 check on an incoming atom array need not itself be a new task.

**Where information starts and stops.** D09 molecular input, D28 lattice models and D30 hardware workloads enter from outside this task set. D18 selections and energy reports, D31 estimates, D37 assessments and the future D40 NMR records are terminal reports in the direct relationships table. The *selected objects* of T61 can feed T15 even though the D18 report itself cannot supply its input geometry.

## Connection labels

**Forward** carries a compatible object. **Attach** sets an option on another task. **Supply** requires additional inputs. **Review** needs a scientific or compatibility decision. **Report** analyzes an existing result. **File** requires a retained descriptor or payload. **Convert** requires an explicit transformation. **External** requires evidence or processing outside the current reader. **Blocked** records a specific invalid inference.

A connection is an example, not a complete list of prerequisites. A task pair can have several connections with different conditions. Missing rows make no claim. In particular, two tasks sharing a record family do not automatically compose.

## Coverage and provenance

- **Task handbook** covers T01–T48. Its 102 numbered inventory entries each appear once in the original inventory column. Four roles have no additional inventory number. They make existing behavior explicit, including high-energy selection, checkpoint reuse, integral packaging and circuit export.
- **Dictionary** preserves the earlier 341 relationships for D01–D31, including their conditions. These describe both current behavior and intended scientific products. Read the route limitations alongside them.
- **Topology** adds the T49–T54 review roles and the D32–D37 relationships. The companion topology study also lists possible downstream applications. Those are not mandatory input ports.
- **Reaction** adds T55–T61, building on T49–T54. The design keeps PROMap as a composition of operations. No implementation or benchmark validation is implied.
- **Extension** covers additional checks and proposals such as structured NMR and typed endpoint inputs. **Development** describes proposed quantum exports on a separate development line.

This edition includes **40 record families, 269 field groups including the shared header, 474 input/output relationships and 243 example connections**. Of the connections, 194 come from the original task handbook. Of all 243, 26 are explicitly blocked uses. Counts measure coverage of the plan. They do not count installed engines or successful runs.

The tables reflect the ChemRefine task handbook and scientific data dictionary dated 24 December 2026, the topology design and a separate reaction-preparation review. The source snapshot for current molecular behavior is [fork revision 64b26bcf](https://github.com/quac88/ChemRefine/tree/64b26bcf526d4336de39201d55fb1fbcd7a3262b). Qiskit behavior is separately qualified because that snapshot has no Qiskit engine. The tables contain logical names, not instructions to change the existing cache, command line or YAML.

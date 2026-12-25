# Scientific workflow plans

A role describes a scientific responsibility. A step describes a calculation the existing executor knows how to run. For example, setting the charge, evaluating an energy, selecting one structure and reading a relative-energy report can all belong to one step. No extra jobs are required for those settings or that report.

## Try the planner

Copy the water example and inspect its inferred roles.

```bash
chemrefine workflows copy pyscf-water water-study
chemrefine roles review water-study/input.yaml
```

The existing energy step implements T05. Its minimum-energy filter implements T28. Inference is read-only. A step with no declared operation and no unambiguous provider default can appear as an unassigned role. Inspect its template before committing a role.

To express the sample as a role explicitly, use this configuration in the copied folder. It uses the example's original template and seed file.

```yaml
input: ./step1.xyz
template_dir: ./templates
output_dir: ./outputs
charge: 0
multiplicity: 1
steps:
  - step: 1
    engine: pyscf
    operation: sp
    options: {method: dft, xc: pbe, basis: def2-svp, device: cpu, cores: 4}
role_plan:
  version: 1
  nodes:
    - {id: seeds, role: T01}
    - {id: energy, role: T05, step: 1}
    - {id: retain, role: T28, step: 1, settings: {count: 1}}
  links:
    - {source: seeds, target: energy, record: D01}
    - {source: energy, target: retain, record: D03}
```

`chemrefine roles compile water-study/input.yaml` writes a reviewed configuration to standard output. It includes the original role plan and the effective step settings. `chemrefine validate water-study/input.yaml` also checks the actual templates and local configuration. These commands do not submit jobs. Running still requires the chosen engine, a compatible worker and any applicable permissions.

## Contracts and validation

- Node IDs identify invocations. The same role can occur several times in one workflow. Each numbered step needs one owning calculation task, in order. Options and reports can refer to the same step. If an explicit setting conflicts with a step field, resolve the conflict before running.
- Connections use the source ID, target ID and record code. Forward paths can carry the prior survivors to the next molecular step. A role that only passes a geometry along does not create a new evaluation. Native-only and manual ports need explicit extraction. A prohibited inference blocks compilation even when the record code appears to match.
- A supported quantum export connection binds the consumer's actual source step. The provider verifies the method, root, product and intervening steps. Its existing job machinery checks each surviving structure and input revision before use.
- Local analyses and preparation actions read explicit records. Store the returned evidence envelope with its node. A subsequent review repeats the evaluation and checks the revision, original inputs, settings and outputs. A linked local action must consume the exact upstream record. To use a prepared record in an external job, explicitly materialize the appropriate file or use a supported provider link. A record code alone cannot wire an arbitrary file into an engine.
- A review-only plan can be inspected independently. A plan without a scheduled calculation is not a runnable pipeline. A successful structural review does not certify scientific accuracy, available licenses or a working cluster login.

## Python API

```python
from chemrefine import role_actions, roles
from chemrefine.config import Config

registry = roles.catalog()
proposal = roles.infer({"steps": [{"step": 1, "engine": "orca", "operation": "sp"}]})
definition = {"steps": [{"step": 1, "engine": "orca", "operation": "sp"}], "role_plan": proposal}
report = roles.review(definition)
if report["ready"]:
    effective = roles.compile_plan(definition)
    original_and_effective = Config.model_validate(definition)

sample = role_actions.examples()["T50"]
evidence = role_actions.evaluate("T50", sample["inputs"], sample["settings"])
role_actions.validate_evidence("T50", evidence)
```

The Python compiler returns the ordinary step configuration. Loading the complete definition through `Config` retains the role plan alongside those controls. Legacy YAML without a role plan follows its existing execution route.

The [catalog](catalog/README.md) contains 61 roles, 40 record families, 296 field groups, 478 input/output relationships, 245 example connections and 64 review cases. The cases are examples with expected decisions. They are not measurements or a blanket claim that a provider can generate every product.

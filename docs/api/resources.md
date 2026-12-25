# Compute resources

Use a resource to describe CPU, GPU and memory limits without opening a connection.
A request describes **one job**. For example, two tasks with four threads each use
eight CPUs.

```python
from chemrefine.resources import ComputeResource, ResourceRequest

lab = ComputeResource(name="laboratory", host="lab-server", cpus=32, gpus=2, memory_gb=128)
job = ResourceRequest(ntasks=2, cpus_per_task=4, gpus=1, memory_mb=16000)
print(job.cpus)  # 8
print(lab.assess(job).status)  # fits
print(lab.route)  # remote
```

This example compares numeric limits. Constructing a value neither saves a profile
nor connects to the host. The host alias is excluded from JSON. A known capacity
conflict takes precedence over missing information. The result retains both lists.

## Inspect a saved workflow

```python
from chemrefine import compute, resource_report

here = compute.get_resource("here")
print(here.cpus, here.gpus)
report = resource_report.describe("input.yaml")
for row in report["resources"]:
    print(row["name"], row["status"], row["issues"], row["unknowns"])
```

Use the [compute guide](../running/compute.md#check-workflow-fit) to interpret the
report. The Python function, CLI and GUI expose the same versioned JSON structure.
The local GUI requires a session token. A GET to `/api/compute/resources` lists
resources and a POST accepts a JSON object with a single `config_path` string.

| Field | Meaning in `chemrefine.resources/1` |
| --- | --- |
| `resources` | Worker descriptions in profile order, starting with `here` |
| `basis` | `host` for this process, `profile` for saved ceilings, `request` for an on-demand worker |
| `route` | `run` for direct execution, `remote` for a [reviewed SSH transfer](../running/remote.md), `cloud` for a separately approved deployment |
| `cpus`, `gpus`, `memory_gb` | Declared resource limits or the requested size of one cloud worker. A null value means unknown. |
| `max_cores`, `max_gpus` | Effective concurrent limits when the request can be placed, after applying the saved workflow settings |
| `steps` | Per-job task count, CPUs per task, GPU count and memory in MB where the engine can supply them |
| `issues`, `unknowns` | Reasons for a refusal and missing evidence, respectively |
| `services` | Service aliases and provider kinds with a separate check route. They cannot be selected as workers. |

The report includes local profile names, engine names and provider regions. Review
those before sharing it. It omits host aliases, account selectors, image IDs, rates,
budgets, device IDs, paths and credentials. Keep resource reports out of scientific
identities. A forecast describes an execution choice and cannot establish that an
evaluation has run.

## Python reference

::: chemrefine.resources.ComputeResource

::: chemrefine.resources.ResourceRequest

::: chemrefine.resources.ResourceFit

::: chemrefine.compute.get_resource

::: chemrefine.compute.resource_inventory

::: chemrefine.resource_report.describe

::: chemrefine.resource_report.workflow_fit

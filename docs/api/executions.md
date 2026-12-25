# Execution history

Use the [recovery guide](../running/executions.md) to interpret the states
and verify inactivity before any operator confirmation.

```python
from chemrefine.config import load_config
from chemrefine.execution_history import history

config = load_config("input.yaml")
report = history(config, limit=5)
for run in report["runs"]:
    print(run["run_id"], run["status"], run["attempt_count"])

for attempt in report["pending"]:
    print(attempt["attempt_id"], attempt["state"], attempt["job_id"])
```

The CLI's `--json` output, Python API and authenticated local GUI share
the `chemrefine.executions/1` report. The GUI reads it through
`POST /api/executions` with `config_path` and an optional `run_id`.
The GUI has no reconciliation endpoint.

| Field | Meaning |
| --- | --- |
| `runs` | Newest first, including per-step summaries. Specify `run_id` to include that run's attempts and their task records. |
| `pending` | Unresolved submissions across the output tree, independent of the run selection and limit. |
| `truncated` | More runs matched than the requested limit. |

Times are Unix seconds. A run's `ended_at` can be absent after an abrupt
interruption. Reconciliation can update the database and query Slurm.
Check the returned `pending` list before proceeding.

::: chemrefine.execution_history.history

::: chemrefine.execution_history.reconcile

# Execution history and recovery

If the driver stopped, first check whether submitted jobs can still write to
the output directory. Read the history of a local or Slurm run with these commands.

```bash
chemrefine history input.yaml
chemrefine history input.yaml --limit 5 --json
```

Use the saved configuration pointing to the **original output directory**.
History reads local records without acquiring the driver lock, querying the
scheduler or launching jobs. It lists the newest runs first and includes
unresolved submissions from the entire directory, even outside the requested
limit. The [Builder](../workflow/builder.md#execution-history) offers the same
inspection. For a SkyPilot deployment, use [cloud recovery](cloud.md#recover-existing-workers).

## Read a run

Copy a full 32-character `run_id` from history to inspect one invocation.

```bash
chemrefine history input.yaml --run-id RUN_ID --json
```

- A **run** records the action, target step, dispatch setting, selected profile
  if any, CPU/GPU limits, timing and driver status. An `interrupted` or `failed` driver
  can leave jobs running. `unknown` means its lock cannot confirm the driver.
- A **step** records its engine, execution mode, cache hit and survivor count
  once the pipeline reaches the step summary. A step can have zero submissions
  after a cache hit, during a rebuild or when the engine runs inline.
- An **attempt** identifies one local or Slurm submission, including a retry or
  one array chunk. Its `tasks` map task indices to structure IDs. Exit codes and
  scratch retention come from available runlog footers. An absent value is unknown.

| Attempt state | What ChemRefine knows |
| --- | --- |
| `submitting` | The intent was saved. The job may have started before its ID could be recorded. |
| `accepted` | A job ID was recorded. The driver has yet to record completion. |
| `drained` | The job left the active set. Check the outputs and failure ledger for scientific success. |
| `inactive` | Reconciliation found evidence that the job is no longer active. |
| `confirmed_inactive` | An operator attested that the attempt is inactive. |

## Resolve pending submissions

1. Wait for a live driver to finish. If the driver died, inspect the original
   host or cluster, including jobs under the recorded batch tag and any submit
   command still waiting for a reply.
2. Run `chemrefine reconcile input.yaml --json`. It takes the output-tree lock
   and updates the journal without running calculations. Inspect `pending` even
   when the command exits successfully.
3. For a local job, ChemRefine checks the process group on its original host in
   the same PID namespace. A stale or mismatched namespace can block automatic
   recovery. For Slurm, an unavailable queue, a different submission host or a
   lost job ID can leave an attempt pending. An empty queue alone cannot settle
   an unacknowledged submission.
4. If the attempt remains ambiguous, verify independently that it and all its
   tasks have stopped. **Only then** use the exact `attempt_id` from `pending`
   in place of `ATTEMPT_ID` below.

```bash
chemrefine reconcile input.yaml --confirm-inactive ATTEMPT_ID --json
```

!!! warning "An incorrect confirmation can duplicate work and charges"
    A confirmation cannot override a job known to be active. It does not cancel
    work, clear [job leases](when-a-run-fails.md#a-previous-runs-jobs-are-still-queued-or-running)
    or validate results. If you cannot establish inactivity, leave the attempt
    pending and contact the cluster operator.

Once the tree is safe, use `chemrefine resume input.yaml`. The usual
[cache and manifest checks](caching.md#resume-and-recovery) still decide what
can be reused. Matching usable rows can be reparsed without another job.
Missing or unusable outputs can require new work. An unfinished normal-mode
sampling round can run displacement children again. `run` starts over and
`rerun` deliberately discards the selected step's cache and manifest.

## Storage and privacy

Run and recovery actions automatically record their work in
`<output_dir>/.chemrefine-executions.sqlite3`. Dry runs leave it untouched.
Older output trees need no migration and have no retroactive history.
The existing driver lock and per-step `active_jobs.json` leases still apply.
Workflow YAML, scientific cache keys and native output formats stay unchanged.

The launcher creates the database with mode `0600`. It records fingerprints
of the configuration, scripts and inputs, never their raw contents or API keys.
Treat the journal and exported reports as private. They can identify profiles,
structures, processes and scheduler jobs. The database also records host and
PID namespace information for recovery.

Use a filesystem with reliable SQLite locking and a single driver writing the
tree. Keep the journal with the complete output directory. Back up a quiescent
tree and restore a damaged journal from a consistent backup. Deleting the
database can hide unresolved work. Rebuilding the step cache cannot restore it.

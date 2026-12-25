# Compute profiles

Open **Compute** in the [local GUI](../workflow/builder.md) to save a machine or
link an IBM account. A compute target selects where ChemRefine runs. A service
profile refers to a provider account. To provision temporary workers, see
[Cloud workers](cloud.md). To use several machines in one batch, open
[Pools](pools.md). Operators can also [provision an SSH inventory](opentofu.md)
or [share a pool](sharing.md) with Linux users.

## Check workflow fit

Open a saved workflow in **Builder**, go to **Compute** and choose **Check workflow fit**.
The check reads the file on disk. Save any edits you want included. Use the same
check from a terminal with the following commands.

```bash
chemrefine compute resources
chemrefine compute resources --config input.yaml
chemrefine compute resources --config input.yaml --json
```

The report distinguishes four outcomes.

| Result | Interpretation |
| --- | --- |
| Fits declared limits | The known requirements fit within the target's limits. |
| Unknown | A required fact is missing, such as a GPU count or a template. Check the listed reason. |
| Blocked | A limit or dispatch rule prevents this placement. Review the affected step or choose another resource. |
| Not assessed | No workflow was supplied. |

For a job requiring one GPU, a profile capped at zero is blocked. An unset GPU count
is unknown unless the process inherited an explicit device allocation. An explicit
limit of one allows the comparison to pass without establishing that a device is
actually available. CPU limits on local profiles are narrowed to the CPU count
available to this process. An inherited device list counts a repeated token once
and stops at `-1`. Neither limit on the submission host restricts cluster capacity.

The check evaluates each step as if its jobs were needed. It uses the engine's
task and thread layout after applying the workflow and resource limits. A job
requiring four tasks with two CPUs each consumes eight CPUs. If it needs 500 MB
per job and two jobs can run concurrently, the cloud worker needs 1,000 MB for
that step. The comparison uses 1,000 MB per GB.

No job is launched or selected. The check does not query GPUs, schedulers or
providers, inspect credentials, validate licenses, predict cache hits or calculate
costs. It only checks for the Slurm client on PATH. Use `chemrefine validate` to
check the workflow and [review a cloud plan](cloud.md) to check transfer eligibility,
the full input manifest and estimated charges. Read the [Python and JSON
reference](../api/resources.md) for the portable interface.

## Select a target

For local work, select the built-in `here` target. To set your own limits, go to
**Add a connection**, choose **Local CPU / GPU** or **Slurm on this host**, name the
profile and click **Save target**. Click **Select** or choose it from **Run on**
in the Builder's Run panel. This choice applies to the current tab and leaves
the YAML unchanged.

| Choice | What happens |
| --- | --- |
| `here` or a saved local target | Run on the host where ChemRefine is running, even if `sbatch` is installed. Check the hostname when the browser connects over SSH. |
| Slurm | Submit from this host using its `sbatch` command and the workflow's [cluster headers](clusters.md). Missing `sbatch` stops the launch. |
| SSH workstation or cloud VM | Save a verified OpenSSH alias. Under **SSH runs**, [review the transfer](remote.md) before launching on an existing machine. Use **Check and collect** to retrieve results. |

The CLI can also manage profiles. These commands create a four-CPU target,
list targets, preview a local run and remove the example profile.

```bash
chemrefine compute add office --kind local --cpus 4 --gpus 0
chemrefine compute list
chemrefine resume input.yaml --compute office --dry-run
chemrefine compute remove office
```

With `dispatch: auto`, the selected target determines dispatch for this invocation.
An incompatible `dispatch: local` or `dispatch: slurm` in YAML stops the launch. A
profiled dry run checks for `sbatch` on a Slurm target and can probe local GPUs
when a positive ceiling caps automatic detection. It contacts no scheduler or provider.

Use `--compute` for local and Slurm targets with `run`, `resume`, `rerun` or `rerun-errors`. Omit it to keep the
workflow's own [dispatch rules](clusters.md). In an agent request, pass
`compute_profile="here"` to `start_run`. The `target` argument still identifies a step.
The rebuild commands have no `--compute` option. They ignore the target selected in
the GUI and reparse existing outputs.

Set `slurm_array: true` to use [Slurm job arrays](clusters.md#job-arrays) with a
profile or pool. Concurrent arrays share the run's CPU limit and any explicit
GPU limit. A task using two MPI ranks with four threads each costs eight cores.
If only two tasks fit, a third array waits until the first group drains.
Local dispatch ignores this option.

The profile limits apply **after** `--maxcores` and `--maxgpus`. A workflow requesting
eight concurrent cores on a four-core profile gets at most four. A profile cannot
raise a lower requested limit. Leave the GPU ceiling blank to keep existing behavior,
or set it to zero for CPU-only work. These are per-run concurrency ceilings.
They do not enforce a lab-wide quota, an account balance or a time limit.

## Link IBM Quantum

### ChemRefine Desktop

1. Open **Compute → Add a connection → IBM Quantum**. Choose a profile name such as
   `Quac`, or leave it blank to use `ibm-quantum`.
2. From the [IBM Quantum dashboard](https://quantum.cloud.ibm.com/) create an
   IBM Cloud API key. Paste it into the masked **IBM Cloud API key** field.
3. Click **Find instances**. Pick the correct instance and region. Compare the full
   cloud resource name (CRN) if two instances share a name.
4. Click **Connect IBM Quantum**. ChemRefine verifies the selected instance and lists
   accessible devices. Approve the system credential manager prompt if one appears.
   **Test access** checks again. Neither action submits a job.

The installer includes the connector. Discovery exchanges your key with IBM IAM,
then uses [Global Search](https://cloud.ibm.com/apidocs/search) and the
[IBM Quantum backend catalog](https://quantum.cloud.ibm.com/docs/en/api/qiskit-runtime-rest/tags/backends).
The key needs permission to search the account and access a provisioned US East
or Frankfurt instance. If none appear, check the account and the instance allocation.

A successful connection saves your key in macOS Keychain, Windows Credential Manager
or a Linux Secret Service keyring. Keep your keyring unlocked during setup.
**Unlink** removes that profile's local key. Revoke compromised keys through IBM.
The SDK account file is untouched. Browser-only and tunneled sessions can use
existing SDK aliases. Paste credentials only in a trusted local desktop session.

For local IBM Runtime workflows, use the profile's **account_name** such as
`chemrefine:Quac`. The profile determines the exact instance. Hardware execution
still requires the optional `qiskit-runtime` engine and the usual explicit QPU
authorization. A remote worker needs its own credentials. Keys do not travel in YAML.

### Existing SDK accounts and command-line setup

Choose **Use a saved SDK account** in the desktop wizard if you already have one.
Use the same host and user account for setup and the connection check.

1. Install the optional Runtime SDK in the Python environment running ChemRefine.

    ```bash
    python -m pip install 'qiskit-ibm-runtime~=0.50.0'
    ```

2. If you already have a named SDK account with an explicit instance, skip setup.
   Otherwise, on a **trusted personal machine** with a private home directory, replace
   `my-instance` with your IBM instance name or Cloud Resource Name (CRN).

    ```bash
    chemrefine compute setup-ibm --account research --instance my-instance
    ```

    !!! warning "The SDK stores the key in plain text"
        Setup writes a new non-default account to `~/.qiskit/qiskit-ibm.json` after
        confirmation. Enter the key only at the hidden terminal prompt. Keep it out of
        YAML, shell arguments, chat, the GUI and job scripts. Setup is local and does
        not check whether the key works. See also [IBM's account guidance](https://quantum.cloud.ibm.com/docs/en/ibm-quantum-compute/initialize-account).

3. In **Compute**, choose **IBM Quantum** and name the profile `lab-ibm`. Supply the saved
   account name (`research`) and the exact instance saved with it. Click **Link saved account**.
4. Click **Test access** or run `chemrefine compute test lab-ibm`. This contacts IBM. An unknown
   account, mismatched instance or ambiguous instance name stops the check.

### Select a host and a quantum device

A saved IBM connection lets you check access from this host. It never grants
permission to submit a job. A workflow that uses IBM Runtime still needs its
own account and instance selectors available where the calculation runs.

For a [Qiskit workflow](../engines/qiskit-hardware.md#authorize-a-specific-qpu),
use `--compute` to choose a local or Slurm profile. Review the workload with
`chemrefine qiskit estimate input.yaml` and preview the chosen host with
`chemrefine run input.yaml --compute here --dry-run`. To authorize a real
submission, use the exact `--allow-hardware BACKEND` on that invocation.
Extra charges may apply. SSH transfers, cloud worker launches and pools reject
workflows requesting a new hardware submission, including when a pool uses
only your local machine.

## Where settings live

ChemRefine stores names, limits, aliases and service references in
`~/.config/chemrefine/compute.json`, or under `$XDG_CONFIG_HOME/chemrefine/` when
that variable names an absolute directory. Unlinking a desktop IBM profile also removes its vault entry. Separate IBM SDK accounts and active jobs are unaffected.

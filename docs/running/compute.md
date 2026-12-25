# Compute profiles

Open **Compute** in the [local GUI](../workflow/builder.md) to save a machine or
link an IBM account. A compute target selects where ChemRefine runs. A service
profile refers to a provider account. To provision temporary workers, see
[Cloud workers](cloud.md).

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
| SSH workstation or cloud VM | Save an SSH alias as a bookmark. This bookmark cannot transfer files, create a VM or launch jobs remotely. Run ChemRefine [on the destination host](../workflow/builder.md#from-a-cluster) to use it. |

These commands list targets and preview a local run without launching jobs.

```bash
chemrefine compute list
chemrefine resume input.yaml --compute here --dry-run
```

With `dispatch: auto`, the selected target determines dispatch for this invocation.
An incompatible `dispatch: local` or `dispatch: slurm` in YAML stops the launch. A
profiled dry run checks for `sbatch` on a Slurm target and can probe local GPUs
when a positive ceiling caps automatic detection. It contacts no scheduler or provider.

Use `--compute` with `run`, `resume`, `rerun` or `rerun-errors`. Omit it to keep the
workflow's own [dispatch rules](clusters.md). In an agent request, pass
`compute_profile="here"` to `start_run`. The `target` argument still identifies a step.
The rebuild commands have no `--compute` option. They ignore the target selected in
the GUI and reparse existing outputs.

!!! note "Slurm profiles require individual jobs"
    Set `slurm_array: false` for a Slurm profile. Concurrent arrays can exceed a shared
    limit on this branch, so the launcher refuses this combination. Existing runs
    without a profile keep their original array behavior.

The profile limits apply **after** `--maxcores` and `--maxgpus`. A workflow requesting
eight concurrent cores on a four-core profile gets at most four. A profile cannot
raise a lower requested limit. Leave the GPU ceiling blank to keep existing behavior,
or set it to zero for CPU-only work. These are per-run concurrency ceilings.
They do not enforce a lab-wide quota, an account balance or a time limit.

## Link IBM Quantum

IBM linking supports a **read-only device check**. No hardware job is submitted.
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

## Where settings live

ChemRefine stores names, limits, aliases and service references in
`~/.config/chemrefine/compute.json`, or under `$XDG_CONFIG_HOME/chemrefine/` when
that variable names an absolute directory. Deleting a profile removes its local
reference. The IBM SDK account, provider credentials and existing jobs remain unchanged.

# Run on an SSH workstation or existing VM

Choose **SSH workstation** or **Cloud VM** in [Compute](compute.md) and save an
OpenSSH host alias with CPU and GPU limits. The same commands work for a
departmental desktop and a machine you have already provisioned in the cloud.
The remote runner never creates or shuts down a VM. A rented VM can continue
to accrue charges after the workflow finishes.

## Connect from the desktop

1. In **Compute → Add a connection**, choose **SSH workstation**, or **Cloud VM via SSH**
   for an existing VM. Use a friendly profile name, for example `desk`.
2. Select a trusted OpenSSH alias or enter a hostname. The menu suggests literal
   names from `~/.ssh/config` on this computer. Aliases defined in included files
   can still be typed. Keep your private key in OpenSSH or the local agent.
3. Set CPU and GPU limits, click **Save target**, then **Test connection**.
   The check signs in noninteractively and imports the remote worker to verify
   compatibility. It sends no workflow and starts no calculation.
4. In **SSH runs**, select a saved target and a clean study directory, then
   **Review transfer**. Only **Transfer and run** starts the jobs.

An example entry for an existing account in `~/.ssh/config` follows.
Use the address, login name and port supplied by your administrator.

```sshconfig
Host lab-box
    HostName workstation.example.edu
    User your-login
    Port 22
```

## Prepare both machines

Install the same ChemRefine release on both hosts. In **Execution targets**
expand **Set up worker**. Select the optional engine dependencies for this
installation, or choose **Core only** if the site already supplies the
programs. Confirm **Install private worker** only on a host where you are
allowed to install software. The desktop transfers its verified Python
wheel and the host installs binary dependencies in its own environment.
The environment is under `~/.local/share/chemrefine/workers/VERSION`.
This operation needs network access to Python packages and space in the
home directory. It does not change shell startup files or a system Python.
Existing environments are left in place. A different set of dependencies
may need a separately prepared environment.

**Test connection** verifies a noninteractive login. On macOS, GUI SSH
connections search both common Homebrew directories so that a
`ProxyCommand` can find `cloudflared` even when started from Finder.
If a terminal login works but the app still fails, check that the same
alias, user, identity file and proxy are in your OpenSSH configuration.
Complete any required Cloudflare Access sign-in and unlock the SSH key
in the agent. Verify unknown or changed fingerprints independently.
A profile name labels the connection. The alias determines the login.

Without the private worker, the destination needs
`python3 -I -m chemrefine` available in its noninteractive SSH environment,
along with the selected engines, licenses, and any required device drivers.
Use a system environment or a virtual environment on the SSH command path.
Isolated Python ignores `PYTHONPATH` and the per-user site directory.

The machine launching the run needs an OpenSSH client and a trusted SSH
configuration. Verify the destination host key independently, then configure
key-based authentication that can run without a prompt. For an alias called
`lab-box`, check the connection and release from the launching machine.

```bash
ssh -T -o BatchMode=yes -o StrictHostKeyChecking=yes lab-box python3 -I -m chemrefine --version
chemrefine --version
```

The runner enforces [OpenSSH's strict host-key checks](https://man.openbsd.org/ssh_config#StrictHostKeyChecking)
and disables agent, port and X11 forwarding. SSH must return clean standard
output, so send login messages to standard error. Keep the alias pointing at
the same machine and user. ChemRefine binds the saved profile to the review.
OpenSSH resolves that alias using your trusted configuration at connection time.

Only run [trusted workflows](../internals/security.md). Templates execute
under the remote account and can access its files. Never place keys in the
workflow. The worker needs a persistent, private home or state directory
and a host that permits detached jobs after logout. Use [Slurm](clusters.md)
on systems that require scheduler submission. This runner uses local
dispatch on the destination.

## Review and launch

In this example `desk` is the saved profile name. Create it in Compute or
run the following once after configuring the alias. Use `--kind cloud` for
an existing rented VM.

```bash
chemrefine compute add desk --kind ssh --host lab-box --cpus 4 --gpus 0
```

In **Compute → SSH runs**, choose the destination and a folder on the GUI host.
Click **Review transfer**, inspect the files and settings, then **Transfer and run**.
Return to **Show recent SSH runs** and **Check and collect** to retrieve results.

For the equivalent CLI commands, the source can be one
clean workflow containing `input.yaml`, its seed and `templates/`, or a
directory of independent workflow folders. Remove prior outputs and unrelated
files. The same input restrictions apply as for [cloud batches](cloud.md).

```bash
chemrefine remote plan ./study --profile desk
```

Review the files, byte count, normalizations and run ID. Planning stays
offline. Copy the returned single-use approval code into the launch command.

```bash
chemrefine remote launch ./study --profile desk --approve APPROVAL --wait
```

Omit `--wait` to return after submission. The remote supervisor runs numbered
folders sequentially and continues after an individual workflow fails.
The staged YAML requests local dispatch and narrows each workflow's CPU and
GPU ceilings. The destination applies its own process affinity and inherited
GPU allocation through `--compute here`. Existing source files remain unchanged.

## Inspect and recover

```bash
chemrefine remote status
chemrefine remote status RUN_ID
chemrefine remote recover RUN_ID
chemrefine remote wait RUN_ID --timeout 600
```

Both status commands read local records. Recovery contacts the original
profile once. Waiting repeats that check and collects completed results.
The timeout applies between checks. An SSH transfer already underway can
take longer. Stopping the wait leaves the remote job alone.

| State | What to do |
| --- | --- |
| `pending` or `running` | Use `wait` to follow the existing run and collect it. |
| `unknown` | Check host access, the remote installation and the original run directory. Use `recover` with the same ID. An absent acknowledgement cannot establish that the job never started. |
| `transfer_failed` | Check local disk space and the remote files. Retry `recover`. If you edited a previously collected copy, move it aside first. |
| `complete` or `failed` | Open the verified local tree under `results`. Review each numbered directory's `status`, `run.log` and `outputs/`. A `success` file records a zero process exit code. |

Both machines retain their copies under `$XDG_STATE_HOME/chemrefine/remote/`,
defaulting to `~/.local/state/chemrefine/remote/`. The client uses
`client/RUN_ID/` and the destination uses `worker/RUN_ID/work/`. The
`sources` list maps entries in order to `000000/`, `000001/` and so on.
Keep the remote copy until you have checked local results. Recovery never
resubmits. It verifies the original receipt, filenames, lengths and contents
before publishing a new results directory. The transfer accepts up to 100,000
regular files and 16 GiB per batch. Links and special files are refused.
Allow local space for both the transfer and the verified copy.

## Python

```python
from chemrefine import remote

review = remote.preview("desk", "./study")
print(review["files"], review["bytes"], review["normalizations"])
print(review["approval"])
```

After reviewing the plan, enter its code to approve submission.

```python
run = remote.launch("desk", "./study", input("Approval code: "))
report = remote.wait(run["run_id"], timeout=600)
print(report["state"], report["results"])
```

## Remote Slurm over SSH

Use a **remote Slurm** profile for a scheduler-managed login host. The desktop
sends a verified input snapshot over OpenSSH. The login process submits a
single-node batch allocation to Slurm. Only the allocated process runs the
workflows. The ordinary SSH workstation route would run work directly on its host.

For [Ganymede 2 at UT Dallas](https://hpc.utdallas.edu/systems-resources/ganymede2/),
connect to the campus VPN when required and configure a trusted OpenSSH alias
such as `g2` for your NetID. Verify the fingerprint with the site and confirm
noninteractive key-based login. The [G2 user guide](https://utdallas-hpc-ganymede2-ug.readthedocs-hosted.com/en/latest/)
covers access, Slurm and shared storage.

1. Choose **Compute → Set up Ganymede 2** or **Remote Slurm via SSH**.
   Check the alias and CPU/GPU limits, save the profile, then choose
   **Check cluster & partitions**. The check needs `python3`, `sinfo`,
   `sbatch`, `squeue` and `scancel` in the noninteractive login environment.
   It lists visible partitions. Visibility does not guarantee permission to submit.
2. Install a matching worker through the app, or supply a trusted absolute or
   home-relative Python path to a site-approved shared environment containing
   the same ChemRefine version and required engines. The default is
   `~/.local/share/chemrefine/workers/VERSION/bin/python`. Check the connection
   again. The login and compute nodes must share the worker environment and
   run storage. No environments are installed as part of review or submission.
3. Choose a clean workflow folder and a partition. Set the charge account
   only if required. A small CPU example uses `cpu-preempt`, four CPUs,
   zero GPUs, 8 GB and 15 minutes. Use `gpu-preempt` with a positive GPU count
   for GPU work, or use your group's own authorized partition. Preemptible
   jobs may stop early. This route requests `--no-requeue` to avoid automatic
   reruns of workflows that might have external effects.
4. Review the exact input files and allocation. Approve only trusted templates.
   One Slurm job covers the entire batch. Each numbered workflow uses local
   dispatch **inside** that allocation, with narrowed limits, and workflows run
   sequentially. Use `dispatch: auto` or `local` in the source. For a separate
   Slurm job per calculation, use [native cluster dispatch](clusters.md) instead.
5. Keep the ChemRefine run ID and Slurm job number. After reconnecting, poll
   the same run to collect the verified result tree. Cancellation checks the
   original profile, unique job name, ownership and live scheduler ID.
   `cancelling` is a request, not a confirmed stop. If `sacct` is unavailable
   or the job disappears without a receipt, inspect the scheduler history before
   considering any new submission. The usual worker directory is
   `~/.local/state/chemrefine/remote/cluster-worker/RUN_ID`, including
   `scheduler-JOB_ID.log`. An absolute `XDG_STATE_HOME` replaces `~/.local/state`.

The equivalent CLI uses a separate approval and never requires pasting credentials.

```bash
chemrefine compute add lab-g2 --kind cluster --host g2 --cpus 4 --gpus 0
chemrefine cluster check --profile lab-g2
chemrefine cluster plan ./water --profile lab-g2 --partition cpu-preempt
chemrefine cluster launch ./water --profile lab-g2 --partition cpu-preempt --approve APPROVAL
chemrefine cluster status
chemrefine cluster recover RUN_ID
```

Use the same `--cpus`, `--gpus`, `--memory-gb`, `--minutes`, `--account` and
`--python` options on plan and launch if overriding defaults. To request a
stop, use `chemrefine cluster cancel RUN_ID --confirm`. Reconnecting or cancelling
never submits another job. If interrupted before a verified completion snapshot,
the remote work directory remains available for manual inspection.

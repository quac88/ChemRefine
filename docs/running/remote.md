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

Install the same ChemRefine release on both hosts. The destination needs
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

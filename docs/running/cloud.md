# Cloud workers

Use **Cloud** in the [local GUI](../workflow/builder.md) to launch temporary
single-node workers through SkyPilot. Each workflow stays on one worker. To use an
existing VM yourself, see [Compute profiles](compute.md) instead.

!!! warning "Isolate credentials before launching"
    Use a dedicated OS account with a private home directory and a separate
    SkyPilot API server for each provider. Give that account only the permissions
    this deployment needs. SkyPilot can copy credential files to workers, including
    files for other providers. ChemRefine disables nested API server access, but
    that setting covers only SkyPilot API credentials. Review SkyPilot's
    [identity configuration](https://docs.skypilot.ai/en/latest/reference/config.html)
    and [API server access](https://docs.skypilot.ai/en/latest/reference/yaml-spec.html#api-server-access).
    Run only [trusted workflows, templates](../internals/security.md) and images.
    Keep secrets out of the entire input tree.

## Connect from the desktop

Open **Cloud → New cloud profile** and choose a provider. If you already have a
machine to use, choose **Connect over SSH** to [link the existing host](remote.md).
For new workers, ChemRefine checks two different kinds of access.

| Provider | What the desktop can check | Identity used for worker provisioning |
| --- | --- | --- |
| DigitalOcean | [Available regions](https://docs.digitalocean.com/reference/api/reference/regions/) with a `dop_v1_` personal access token scoped to `regions:read` | The launch host’s doctl credentials |
| RunPod | [Data centers](https://docs.runpod.io/api-reference-v2/catalog/list-data-centers) with an `rpa_` API key scoped to `catalog:read`, grouped by country code | The launch host’s RunPod configuration |
| AWS | SkyPilot compute access | Configured AWS profile and role |
| Google Compute Engine | SkyPilot compute access | Configured project and application default credentials |
| Azure | SkyPilot compute access | Active Azure CLI subscription |
| Oracle Cloud Infrastructure | SkyPilot compute access | Configured OCI profile and tenancy |

**DigitalOcean and RunPod.** Paste the read-only key in the desktop app and choose
**Load regions**. Select a region from the returned list. The desktop sends the
key only to the selected provider’s catalog endpoint over HTTPS. The field clears
on submission or provider change. Leave **Remember this key** off to use it once.
Enabling it saves a verified key in the operating system credential store, replacing
that provider’s previous ChemRefine catalog key. If storage is unavailable, the
returned list remains usable. **Use saved key** checks the catalog again and
**Forget key** removes the local copy. Revoke the key through the provider if needed.

**All six providers.** On a configured Linux or macOS host choose **Check launch access**
to verify SkyPilot’s current compute identity. A successful catalog check does not
authorize provisioning. Cloud profiles contain resource settings only. The desktop
never copies the pasted catalog key into a profile, a workflow, SkyPilot or a worker.
Check the intended billing account independently before approving a plan.

You can skip both checks to create a profile offline. Enter a profile name and region,
select **Set worker limits**, choose resource and spending limits, and click
**Save profile**. New profiles do not start workers. On Windows, use a Linux launch
host or WSL2 for provisioning. Each launch host maintains its own profiles.

## Set up the launch host

1. Install SSH, rsync and the **SkyPilot 0.15.x** CLI on the host running
   ChemRefine. Install the extra for the provider you will use. For example, for AWS
   in a dedicated environment, run `python -m pip install 'skypilot[aws]~=0.15.0'`.
   Make sure `sky --version` on the launch host reports 0.15.x.
2. Follow [SkyPilot's installation and provider setup](https://docs.skypilot.ai/en/latest/getting-started/installation.html).
   Supported profile identifiers and [0.15 extras](https://pypi.org/project/skypilot/0.15.0/)
   are `aws`, `gcp`, `azure`, `do` (DigitalOcean), `runpod` and `oci`.
   Configure the provider in SkyPilot's `default` workspace. Confirm your account,
   region, compute and GPU quotas, spending alerts and permissions to delete resources.
3. Open **Cloud** and choose a provider, region and per-worker resources. Specify
   the maximum workers, time per worker, hourly rate and total budget. For GPU
   jobs set both the accelerator model and count. RunPod requires a GPU.
   Click **Save profile**. **Test launch access** contacts SkyPilot to check compute
   credentials. This can start its API server but provisions no worker. A successful
   check does not guarantee capacity, pricing, image compatibility or quota.

On a headless host, save an AWS profile with the CLI. The hourly rate and budget
below are examples. Check current pricing for your region before choosing limits.

```bash
chemrefine cloud add lab --provider aws --region us-east-1 --cpus 4 --memory-gb 16 \
  --max-workers 2 --max-minutes 30 --hourly-usd 1 --budget-usd 2
```

Use `chemrefine compute list` to inspect profiles. `chemrefine cloud remove lab`
forgets the profile and leaves any running workers active.

Use a trusted Linux worker image with Bash, GNU `timeout`, SSH and rsync. A custom
image must already provide a compatible `chemrefine` command, its engine environments,
licenses, GPU drivers and binaries on the worker's PATH. Without a custom image the
runner installs a pinned ChemRefine revision with the PySCF extra using Python and
pip. This requires outbound downloads. For other engine environments and licensed or
GPU software, supply a prepared image.

## Prepare and review

Start with a fresh [workflow library](../tutorials/library.md) copy. Choose either a
single directory containing `input.yaml` or a batch folder whose immediate children
each contain a complete, independent workflow. ChemRefine orders children by name,
then assigns them round-robin to workers. Each worker runs its assigned workflows
sequentially. A large ensemble inside a single YAML remains one workflow.

- Include only the YAML, a declared XYZ or SMILES CSV seed, and the required
  `templates/` tree with input templates, headers and referenced guest geometries.
  Include the required scheduler header even for local dispatch.
- Set `output_dir: ./outputs` and `dispatch: auto` or `local`. Remove prior outputs,
  hidden files, links, keys, external datasets and interpreter or checkpoint paths.
  Use simple filenames with letters, digits, dots, underscores and hyphens.
- Each batch allows up to 1,000 workflows, 10,000 files and 64 MiB of staged input.
  Each file is limited to 8 MiB and each `input.yaml` to 256 KiB.
- Choose no more workers than workflows or the profile limit, up to 256 per run.
  One supervisor issues at most six simultaneous launch requests. The number of
  running workers can be higher.

Select the batch folder or use **Plan on cloud** from Builder. Click **Review plan**
to check the manifest and changes to the upload offline. Copies use local dispatch with CPU/GPU ceilings
limited by the profile. A `/scratch` setting becomes temporary storage under the
worker's output tree. An absolute program path ending in its declared command name
uses that command from the worker's PATH. The originals stay unchanged.

### Read the cost estimate

The hourly limit filters on-demand instances by [SkyPilot's price catalog](https://docs.skypilot.ai/en/latest/reference/yaml-spec.html#resources-max-hourly-cost).
ChemRefine estimates the whole batch at that rate for the full time allowance plus
ten minutes of idle cleanup per worker, rounding the total up to cents. At $1 per
worker-hour, two workers with 30 minutes each give an estimate of $1.34.
The time allowance covers setup inside the job and all assigned workflows together.

ChemRefine refuses an estimate above the profile budget. **The provider can bill
more than this estimate.** Startup, storage, network transfers, billing increments,
overlapping runs and delayed or failed cleanup can increase the bill.

## Launch and collect

Click the approval checkbox and **Launch workers** only after reviewing the request. The equivalent CLI starts
with a saved profile, called `lab` below. The first command copies an example. The
second checks access online. The third previews the inputs offline.

```bash
chemrefine workflows copy pyscf-water water-study
chemrefine cloud check lab
chemrefine cloud plan water-study --profile lab --workers 1
```

The next command **can create billable resources**. Replace `APPROVAL` with the
one-time `approval` value returned by the reviewed plan. Changed inputs, profile or
worker count require a fresh plan. Record the returned `run_id`.

```bash
chemrefine cloud launch water-study --profile lab --workers 1 --approve APPROVAL
chemrefine cloud status
chemrefine cloud status RUN_ID
```

Keep the launch host online. A detached supervisor monitors workers and collects
results. Status reads local records. Each worker's `updated_at` is the Unix time
of its last recorded transition, so check the provider if progress stalls.

Records, staged inputs and results live under `~/.local/state/chemrefine/cloud/RUN_ID/`
or `$XDG_STATE_HOME/chemrefine/cloud/RUN_ID/` for an absolute state root.
Use the worker's `result_dir` under `results/` to find published files. For
example, `results/000/000000/` holds worker 0's first workflow. The six-digit
number indexes `sources` from zero. A retry uses a fresh suffix if the destination
already exists. Earlier results stay in place.

ChemRefine checks the exit status of every assigned workflow and requires a
`success` marker for each zero exit. A worker reaches `complete` only after
SkyPilot reports success, collection passes these checks and teardown is
confirmed. Inspect `run.log`, `status` and `outputs/` to assess the calculations.
The default bootstrap includes the [execution journal](executions.md). For a
collected workflow, run `chemrefine history input.yaml` inside its six-digit
directory to inspect the worker's own execution records. A custom image must
include the journal feature to create those records.

!!! warning "Recover immediately after a transfer failure"
    ChemRefine leaves the worker available for a retry when it cannot verify a
    transfer. SkyPilot's [idle teardown](https://docs.skypilot.ai/en/latest/reference/auto-stop.html)
    can still delete it after **10 idle minutes**. Some or all of that time may
    already have elapsed. Recovery does not extend the timer. Charges can continue
    until deletion. Arrange independent durable storage for irreplaceable data.

## Recover existing workers

After a supervisor interruption or transfer failure, use **Recover** in Cloud
or run the following commands on the original launch host with the same SkyPilot
environment. Replace `RUN_ID` with the ID from the launch.

```bash
chemrefine cloud recover RUN_ID
chemrefine cloud status RUN_ID
```

Recovery returns a local snapshot immediately. Check status again as the
supervisor works. Only one supervisor can act on a run at a time. It reconnects
to recorded workers in the `default` workspace, checks the exact cluster name
and identity, and retries collection or release. It never creates or restarts
workers or submits calculations. If a launch response was lost, the
supervisor keeps a worker whose identity it could verify for recovery.
Verify it promptly. An incomplete launch may still be billable and idle
teardown might not have been enabled. Work that was still pending when the supervisor
died is cancelled during recovery. A new launch requires a new reviewed plan.

| Worker state | What to do |
| --- | --- |
| `transfer_failed` | Recover immediately. Partial files under `results/.transfer-*` may be incomplete. |
| `recovery_required` | Restore access and recover. Check SkyPilot if the job status, identity or saved results remain uncertain. |
| `cleanup_required` | Verify billing and worker identity immediately. If `collected_state` is present, recovery rechecks those results before retrying release. |
| `complete`, `failed`, `cancelled` or `refused` | These states are final. Recovery leaves them unchanged. |

If the identity is missing or conflicts with SkyPilot, ChemRefine will not
delete a worker by name alone. Check `sky status --refresh` in the original
environment and verify the exact worker in the provider console. Check for
remaining instances, disks and charges. Idle teardown can fail, particularly
during provisioning. A missing local record cannot prove release.

## Stop and release

**Stop and release** or `chemrefine cloud down RUN_ID --yes` stops new admissions
and requests teardown of known workers. **Uncollected remote files may be lost.**
Use recovery first if you need those files. Once stopping is requested, retry
cleanup with the same down command and verify termination in the provider console.

## Control overlapping deployments

In the native app choose **Cloud → Review limits**. Configure a ceiling on
open workers, open cost estimates, estimated spend over 30 days, or all
three. Zero disables an individual ceiling. Set a warning percentage for
approaching a limit. The limits apply across profiles using this local
state directory. Other users, machines, applications and resources outside
the recorded deployments are outside the calculation.

The rolling total includes each batch started in the last 30 days and older
unresolved batches. While any worker remains unresolved the full estimate
stays reserved. Warnings in the panel and review identify stale workers and
thresholds. An action checks the limits again before creating a deployment
receipt. Changing a limit or confirming billing invalidates an old launch
approval. Preserve receipts for recovery. A missing or inconsistent reservation
can block new launches until investigated.

Before approving paid work, set the provider's own alerts, quotas and
deletion permissions. **Record billing review** records your acknowledgement
for this profile and launch configuration for up to 30 days. Enabling
**Require billing review before launch** enforces that check locally.
These controls do not create a provider alert or stop an existing worker.
For AWS, the optional read-only CLI check counts cost budgets and notification
rules for the active CLI identity. Verify the account, recipients and thresholds
in the [AWS console](https://docs.aws.amazon.com/cost-management/latest/userguide/budgets-managing-costs.html).
For [Google Cloud](https://docs.cloud.google.com/billing/docs/how-to/budgets)
and other providers, inspect billing directly.

**Inspect SkyPilot** refreshes the default workspace and compares exact names
and identities with saved deployments. It can update the local CLI cache and
SSH configuration. Treat untracked, mismatched, absent or still-visible
workers as prompts for investigation. The inspection never takes ownership
or deletes resources. OpenTofu state inspection is local. A provider console
is the authority on existing resources and costs.

## Qualify a provider

Use a separate test account and a preapproved budget. Confirm the provider,
region, account, hourly ceiling, resource limits and worker image. A reference
requires at least four CPUs and 8 GB per worker. **Review water test** prepares
one worker and a local copy of the exact bundled inputs. This step is offline.
**Launch workers** is a separate, billable action. CPU qualification does not
establish the accuracy of a GPU backend or a licensed engine.

After a separately approved run, check that its receipt records collection
and release. The desktop verifies the returned geometry, execution status,
single electronic energy row and local result-tree digest before reporting
agreement with the bundled tolerance. Check billing and leftover disks in
the provider console, even after a successful check. A failed or ambiguous
transfer needs recovery by the original run ID. Never retry by submitting a
second copy of the same work.

On the launch host, `chemrefine cloud safety --profile NAME` reads the local
assessment. `chemrefine cloud inventory --profile NAME` contacts SkyPilot.
`chemrefine cloud limits --help` describes the host-wide settings.

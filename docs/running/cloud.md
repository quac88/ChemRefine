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
   Click **Save profile**. **Test access** contacts SkyPilot to check compute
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

Keep the launch host online. A detached supervisor monitors workers and downloads
results. Status reads local records, which can be stale if the supervisor stops.
Records, input copies and results live under `~/.local/state/chemrefine/cloud/RUN_ID/`
or `$XDG_STATE_HOME/chemrefine/cloud/RUN_ID/` for an absolute state root. Match
`results/000/000000/` to worker 0 and the first workflow in `sources`. Check
`run.log`, `status`, the `success` marker and `outputs/`.

!!! danger "Uncollected results can be lost"
    ChemRefine requests teardown even if a transfer fails. Stopping early can
    skip collection. For irreplaceable data, arrange independent durable storage
    before launching.

## Stop or recover a run

Use **Stop and release** or `chemrefine cloud down RUN_ID --yes` to stop admitting
work and request termination. This is asynchronous. Check status again. Recovery
requests cleanup only and never relaunches unfinished calculations.

If a worker reports `cleanup_required`, the launch host goes offline or the API
server becomes unavailable, check `sky status --refresh` in the original SkyPilot
environment. Match the exact cluster name, workspace and provider identity before
deleting anything. Retry cleanup when access is restored. If SkyPilot lost its state,
inspect the provider console for remaining instances, disks and other billable
resources, then verify termination there. A missing local record cannot prove release.
SkyPilot's [idle teardown](https://docs.skypilot.ai/en/latest/reference/cli.html)
is a fallback and may never activate after a provisioning or setup failure.

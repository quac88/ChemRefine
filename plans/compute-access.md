# Compute access for ChemRefine

## Integrated implementation

| Phase | Available now | Boundary |
| --- | --- | --- |
| 1. Resources | [Workflow library](../docs/tutorials/library.md), [private profiles and device checks](../docs/running/compute.md) and a shared [resource API](../docs/api/resources.md) | Account tests are read-only. QPU submissions require [explicit approval](../docs/engines/qiskit-hardware.md#authorize-a-specific-qpu). |
| 2. Execution history | [Run journals, scheduler receipts](../docs/running/executions.md) and [cloud recovery](../docs/running/cloud.md) | Scientific validation stays with the manifest, parser and cache checks. |
| 3. Remote execution | [Detached SSH runs and verified downloads](../docs/running/remote.md) | Preconfigured, trusted hosts with matching installations and local dispatch. |
| 4. Pools | [Review and run batches](../docs/running/pools.md) across direct local, Slurm, SSH and temporary cloud workers | Concurrent Slurm arrays share each assigned worker’s CPU and explicit GPU limits. |
| 5. Provisioning | [OpenTofu deployments](../docs/running/opentofu.md) and SSH inventory import | Operators review each change, including teardown. |
| 6. Scaling | Size each batch to the backlog, then collect results and release temporary workers | No continuous admission or automatic destruction of persistent machines. |
| 7. Placement | Compare estimated cost and finish time under CPU, GPU, worker and budget limits | Estimates come from the operator. Provider billing and queue time can vary. |
| 8. Sharing | [Linux service](../docs/running/sharing.md) with pool and member grants and a reviewed catalog | One service host. Operators retain the results. |

The sections below also describe longer-term design goals. Proposed commands
and TOML illustrate possible extensions. The current private settings use JSON.
An agent or catalog entry must never supply site policy. Qiskit hardware permissions remain separate from worker access.

## What the researcher sees

Add a **Compute** section to the workflow builder and run preview. A fresh installation
offers **This computer**. A lab member can add a machine, select a cluster, or connect
an IBM account once. Opening a published workflow shows what can run, what is missing,
what data would leave this machine and which allocation would pay. Opening it spends nothing.

For example, a chemist runs H₂ preparation on a workstation, then requests a measurement
on `ibm_kingston`. The workstation runs Python and holds the run directory. IBM receives
the provider workload. Switching to a cluster changes where Python runs. It does not give
that cluster the workstation's IBM credentials, internet access or permission to submit.

| User choice | What it selects | Who controls it |
| --- | --- | --- |
| Workflow | Scientific method, data, required software, job shape, any required device or layout | Author and researcher |
| Run on | One target for the run, including host, launcher, environment and storage | User or site |
| Connect service | A named, site-specific way for an engine to call a provider such as IBM | Account owner or site |
| Charge to | An allocation with a subject, project, allowed destinations, limits and expiry | Resource owner or institution |
| Approve run | One reviewed action with explicit destinations, input revision and spending bounds | Authorized operator |

Keep one workflow portable across installations. Publish the requirements. Keep account
bindings and machine configuration private. Issue access through the scheduler, provider
or a trusted lab service. A copied settings file never confers access.

## Proposed interface

1. **Add compute** offers This computer, SSH workstation, Slurm cluster, existing cloud VM
   and eventually a managed queue. Show CPU, GPU, memory, software, license, storage and
   outbound access with a source and last-check time. Distinguish declared, detected,
   unavailable and unknown. Display the host serving the GUI, which may be remote.
2. **Connect IBM Quantum** offers an existing named Qiskit account on the execution site.
   If the user has only a key, offer a masked prompt in a trusted local setup process
   backed by the OS credential store. Show the selected instance and accessible devices
   after an explicit read-only test. Never ask for a key in chat, a command argument,
   a workflow or a forwarded web form.
3. **Preview** shows compatible targets and specific reasons for refusals. Show fresh work
   alongside reusable results, missing prerequisites, retry allowance, estimates, enforceable
   limits and unknowns. Preview remains useful without credentials or a network.
4. **Run** rechecks the reviewed plan. A cloud charge, data transfer or QPU submission
   must be covered by explicit authorization. Show where to reconnect and how to cancel.

Proposed CLI for a trusted personal workstation, with a saved IBM account already present.
The final command illustrates a future authorized execution path and can consume quota.

```bash
chemrefine compute list
chemrefine compute connect ibm --name lab-ibm --on here
chemrefine compute test lab-ibm
chemrefine compute plan h2.yaml --action resume --compute here --service ibm=lab-ibm
chemrefine resume h2.yaml --compute here --service ibm=lab-ibm --allow-hardware ibm_kingston
```

Use `--compute` and the Python argument `compute_profile`. The existing
[`target`](../src/chemrefine/agent_tools.py) already selects a recovery step.
Have the CLI, builder and agent tools consume the same Python planner. Expose read-only
listing and planning first. Agents can request review, but cannot mint approval by
passing a boolean. Keep hardware submission in the CLI until the GUI can authorize
the exact plan and the detached child can verify it. A normal local run remains simple.

Example private settings under the user's configuration directory, such as
`~/.config/chemrefine/compute.toml`. Ship a built-in `here` target. The values below
are illustrative. The site provisions the referenced environment and controls access.

```toml
version = 1

[targets.here]
transport = "direct"
dispatch = "local"
max_cores = 8
max_gpus = 0

[targets.lab]
transport = "ssh"
host = "lab-desktop"
dispatch = "local"
environment = "chemrefine-gpu"
max_cores = 16
max_gpus = 1

[targets.campus]
transport = "ssh"
host = "campus-login"
dispatch = "slurm"
site = "chemistry"
partition = "cpu"
account = "research"
max_cores = 64
max_gpus = 0

[services.lab-ibm]
provider = "ibm"
on = "here"
credential = { source = "qiskit_account", name = "chemrefine" }
instance = "lab-instance"
allowed_backends = ["ibm_kingston"]
```

Validate a closed, versioned schema. No inline credential values, command strings, shell
expansion or implicit profile search in a downloaded project. Keep this file out of the
potentially shared `CHEMREFINE_HOME`, which serves [software provisioning](../src/chemrefine/engines/_provision.py).
Resolve private names only after an explicit selection. Site policy is read independently
from a trusted source. An editable file can narrow that policy, never broaden it.

## Placement and credentials

Model **transport** (direct, SSH, later a paired worker) separately from **dispatch**
(local, Slurm, later a batch adapter). A cloud VM and a lab desktop use the same SSH
path. HPC is a site with its own policy, storage and scheduler. IBM Runtime is an engine
service. `chemrefine backends` continues to manage software environments.

| Destination | First useful implementation | Preflight that matters |
| --- | --- | --- |
| Current computer | Existing local runner, explicit local dispatch | Supported shell, CPU/GPU availability, engine binaries and memory |
| Desktop or cloud VM | User's existing SSH alias, verified host, site-side ChemRefine driver | Remote identity, version, engine/license, free space, allowed inputs and return path |
| University cluster | Driver on an approved submission host, direct there or reached over SSH, existing Slurm dispatch | Account, partition, QoS, wall time, effective header, shared outputs, scratch, compute-node environment |
| Managed cloud queue | One adapter for a pre-existing queue and pinned job definition, scoped storage and workload identity | Region, data policy, image, budget, cancellation and result retention |
| Restricted or offline HPC | Site-prepared environment and explicit export/import of a verified run bundle | No assumption of compute-node internet, login-node compute permission or remote daemon |

Start with owned, reachable machines. A later volunteer desktop option can pair an
outbound worker using a one-time enrollment code, a revocable machine identity, owner
limits, pause/drain and heartbeat expiry. Allow only approved workloads under a separate
OS identity with isolation. Do not expose a desktop shell or schedule arbitrary catalog
scripts under a researcher's personal account. Start cloud support with existing capacity.
Creating instances needs a separate lifecycle with pricing review, expiry, cleanup on
failure and an independent cleanup check. [AWS Batch queues](https://docs.aws.amazon.com/batch/latest/userguide/batch_components.html)
and [temporary roles](https://docs.aws.amazon.com/batch/latest/userguide/security-iam.html) are one possible later implementation.

**IBM binding.** Build on [named account checks](../src/chemrefine/compute_ibm.py) and the
Qiskit branch’s device discovery and Runtime adapter. Pin the account, resolved instance
and exact device. Require a matching binding on the site that calls IBM. Reject conflicts
with existing account, instance, channel or backend settings and refuse implicit SDK
fallback. Keep simulated, retrieval-only and new hardware requests distinct. Do not
silently switch a scientific method, device, physical layout or simulator.

For a future keychain option, use a separate credential resolver in the trusted provider process.
Pass the secret in memory to the SDK with an explicit instance. Never combine token
and saved-name modes. Offer rotation, disconnect and a separate provider revocation
link. If secure storage is unavailable, report it and offer session-only entry in a
supported foreground process. The initial SDK path requires explicit consent to write its plaintext file. IBM describes
[account selection and trust assumptions](https://quantum.cloud.ibm.com/docs/en/ibm-quantum-compute/initialize-account).

**Trust boundary.** [Workflows and templates can execute code](../docs/internals/security.md).
Even a keychain cannot protect a key from arbitrary code entitled to read it. Personal
mode is for trusted projects. For shared access, prefer per-user site identities. If
an institution delegates its provider account, isolate the credential in a service that
checks structured requests and submits them itself. Never hand the key to a job. Deny
unsupported routes, including a cluster with no approved path to IBM. A future split
run can return a verified checkpoint to a trusted submitter after explicit data approval.

The Qiskit branch’s worker environment can inherit the
driver environment and [array dispatch](../src/chemrefine/slurm/dispatch.py) uses
`--export=ALL`. Do not put long-lived keys there. For managed profiles, build a clean,
site-approved environment for local workers, single jobs and arrays. Check effective
`SBATCH_*` settings, step and GPU headers, script directives and CLI flags together.
Check for implicit login-environment loading as well. Test with sentinel secrets.
See [Slurm export rules](https://slurm.schedmd.com/sbatch.html) and
[OWASP secrets management](https://cheatsheetseries.owasp.org/cheatsheets/Secrets_Management_Cheat_Sheet.html).

## Issuing access to a research group

A project lead wants to offer a student 160 CPU core-hours on the campus cluster and
two IBM measurement jobs before a deadline. Set up the corresponding Slurm association
and provider access first. The lab grants the student's authenticated identity the right
to use those resources through a controlled submission path. Record who issued the grant,
the project, eligible queues and devices, allowed data destinations, concurrency ceilings,
cumulative limits, retry policy, start and expiry. Distribute a profile reference. Never
distribute the lead's personal key. A private desktop by itself cannot enforce team policy.

1. **Estimate** the candidate work. Show expected usage, uncertainty and any missing inputs.
   Reuse, reparse and retrieval are separate actions. Never count an unresolved cost as zero.
2. **Reserve** the upper bound required for a bounded submission, atomically across clients.
   For 16 cores with a five-hour wall limit, reserve 80 allocated core-hours. If one full
   retry is preauthorized, hold another 80 or require fresh admission for that attempt.
   A forecast of 100 core-hours cannot authorize a worst case of 160 under a hard cap of 100.
3. **Authorize and submit** only if the subject, reviewed action, input and template digests,
   destination, policy revision, device and limits still match. Recheck before any cache
   invalidation, staging or provisioning and at submission. Store durable submission intent
   before sending. Record a target-scoped remote handle as soon as one is known.
4. **Reconcile** using scheduler or provider accounting. Charge failed attempts too. Release
   unused holds only once consumption is known. An interrupted submit is unresolved until
   reconciled. Retry retrieval, never duplicate submission on a lost reply.
5. **Revoke** to prevent new admission immediately. Decide explicitly whether to request
   cancellation of existing jobs and keep their holds until the outcome is confirmed.

Keep simultaneous cores/GPUs, allocated core-hours, GPU-hours, wall time, QPU time,
provider units, shots and currency separate. A hard bound requires enforcement outside
editable clients. Prefer [Slurm limits](https://slurm.schedmd.com/resource_limits.html)
and [accounting](https://slurm.schedmd.com/sacct.html) where available. A broker can
enforce its own submission count. It cannot bound spending from independent access
to the same provider account. If a required hard bound has no reliable enforcement,
refuse that plan or offer a smaller, bounded one for review.

### Acceptance case from the Qiskit branch

Two fresh H₂ estimates for Kingston have different work counts. Both use qubits 68
and 67. Each example has one surviving structure. These are offline, fresh-pass counts.

| Estimator | Nominal shots | Expanded shots | New IBM jobs |
| --- | ---: | ---: | ---: |
| Control | 16,128 | 8,064 | 1 |
| TREX and ZNE | 4,608 | 8,064 | 1 |

The control measures two bases at 4,032 shots. The second measures two bases at three
noise factors plus one calibration, each at 1,152 shots. Reusing those moments for Z
verification does not need another job. A two-job grant covers the pair with no automatic
retry. A verified cache hit on resume may reduce the required work. Expanded shots do
not establish a bill. [IBM's per-job execution limit](https://quantum.cloud.ibm.com/docs/en/ibm-quantum-compute/max-execution-time)
does not guarantee exact aggregate usage. Keep the Qiskit branch’s explicit
`--allow-hardware BACKEND` gate, per-request journal and worker requeue refusal.

## Integration order and review gates

1. **Portable catalog and local execution.** Use the Git-backed manifest and the same
   [catalog reader](../src/chemrefine/workflows.py) in documentation, Python, CLI and GUI.
   Publish author, DOI, revision, inputs, required engines and tested examples. Distinguish
   a cited application from a reproduction verified against benchmarks. A new scientific
   workflow can reuse existing operations. A new algorithm needs an independently tested
   implementation before the catalog claims support.
2. **Scheduler parity.** Profiled Slurm runs and pools use the core scheduler’s shared
   array accounting. Charge ranks × threads per task and GPU demand across concurrent
   arrays. Python owns scheduler interactions and devices. Keep native decisions pure and
   check parity with the Python fallback. Do not change the no-profile execution path.
3. **Remote execution.** Stage only declared inputs to an isolated destination. Verify file
   digests, paths, versions and environment. Let the remote driver own one authoritative run
   tree, its lock, leases, journals and outputs. Reconnect by stable run ID. Downloads are
   verified snapshots. Test interruptions before and after scheduler acceptance, missing
   accounting, duplicate clients, cancellation, corrupt transfers and offline recovery.
4. **Provider integration.** Resolve the saved binding only for a consumed service. Offline
   plans and cache rebuilds need no account. Discovery requires a distinct user action.
   Test credential redaction in every output, unavailable egress, wrong device, expired
   access and refusal before cache changes. Run provider tests with fakes by default.
5. **Shared allocations and managed cloud.** Add a transactional authority when a lab needs
   cross-user limits. Test competing reservations, expired holds with unknown job state,
   reduced limits, actual overages, held retries and revocation. Pilot one provider behind
   a stable submit, status, cancel and collect interface before adding another.

For each attempt keep a separate execution record linking its parent request and any
verified evaluation to the exact geometry, rendered inputs, native outputs and supporting
files. Record environment, effective device, requested and observed resources, forecast,
reservation and actual usage. Retain retry and promotion ancestry. Retries are not
independent scientific benchmark cases. Keep new aliases, credentials and grants out of
scientific identities. Recheck compatibility if placement changes effective precision,
backend behavior, physical layout or method. Preserve existing cache keys until a
versioned compatibility change is reviewed.

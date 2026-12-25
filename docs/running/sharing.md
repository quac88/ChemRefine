# Share a managed pool

Let a lab member run a staff-approved workflow on a managed compute pool without
giving them the service account's keys, an upload channel or a remote shell. A
broker on one Linux host receives **plan**, **launch** and **status** requests.
The member chooses a pool, a catalog entry and a worker limit. Only the broker
submits work to the managed account.

## Operator setup

Use a dedicated unprivileged service account with a private home directory,
private pool profiles, credentials and result storage. Configure the pool in
that account first. The example below creates a pool called `lab` using the
service host, which must have the software needed by the water example. Use a trusted working directory, executable
search path and environment. Workers run staff-reviewed templates as code.
Review [cloud credential isolation](cloud.md) for pools that include cloud workers.

Have the system administrator create `/run/chemrefine` owned by the service
account and the authorized client group, with mode `2750`. The set-group-ID
directory makes the socket inherit the client group. Use trusted parents and
keep the directory unwritable by members. The broker sets socket mode `0660`
and uses the kernel's [Unix socket peer credentials](https://man7.org/linux/man-pages/man7/unix.7.html)
to identify the connecting UID. Use distinct OS accounts in the same user
namespace. Exclude guest and unmapped UIDs and revoke grants before reassigning
accounts. Do not proxy the socket through a shared account.

As the service user, initialize a new state directory on a private local disk,
install one reviewed bundle and authorize a pool and a member. Substitute the
member's numeric UID for `1001`. The permissions apply to the whole catalog
tree, including directories.

```bash
umask 077
STATE="$HOME/lab-sharing"
chemrefine pool add lab --member here=15 --max-cpus 4 --deadline-minutes 60
chemrefine share init "$STATE"
chemrefine workflows copy pyscf-water "$STATE/catalog/water"

chemrefine share grant "$STATE" lab --workflow water --hours 72 \
  --workers 4 --cpus 16 --minutes 60 --worker-minutes 480 \
  --cpu-minutes 1920 --budget-cents 2000
chemrefine share grant "$STATE" lab --uid 1001 --workflow water --hours 24 \
  --workers 1 --cpus 4 --minutes 60 --worker-minutes 120 \
  --cpu-minutes 480 --budget-cents 500

chemrefine share serve "$STATE" --socket /run/chemrefine/share.sock
```

Keep the foreground service running. Only the service user should have access
to `STATE`. Each workflow ID refers to a directory immediately under
`STATE/catalog/`. Supply self-contained, service-owned inputs with no links or
group/world-writable entries. Never place credentials in the catalog. For
additional IDs repeat `--workflow` on both grants.

## Member workflow

On that host, use your own account. Review the returned totals before launching.
A plan holds no capacity. Its approval expires after ten minutes or when a grant
expires, whichever comes first.

```bash
SOCKET=/run/chemrefine/share.sock
chemrefine share plan lab water --workers 1 --socket "$SOCKET"
```

To approve a billable launch, replace `APPROVAL` with the displayed identifier.
Keep this same ID to check status even if the launch reply is lost.

```bash
chemrefine share launch APPROVAL --socket "$SOCKET"
chemrefine share status APPROVAL --socket "$SOCKET"
```

The approval belongs to the requesting UID and can be used once. Another user
cannot retrieve the job by guessing or copying its ID. The service returns
allocation figures and status. Results, provider receipts and worker paths
remain with the operator for controlled distribution.

## Limits and recovery

- Both grants must allow the workflow and have enough capacity. `--workers`,
  `--cpus` and `--gpus` cap concurrent reservations across this ledger.
  GPUs default to zero. `--minutes` caps the forecast horizon of a submission.
- `--worker-minutes`, `--cpu-minutes`, `--gpu-minutes` and `--budget-cents`
  cap cumulative planned use. Each selected slot is charged for the plan's
  entire horizon. The estimated USD amount rounds up to whole cents. GPU
  minutes and money default to zero. Failed and cancelled admissions still
  count. Grant replacements preserve earlier charges.
- These limits enforce admission into this service. They cannot enforce a
  physical runtime deadline, measure consumption or cap provider invoices.
  Use scheduler and provider limits for those controls. Separate pools should
  have disjoint capacity or an independent shared scheduler.
- Launch rechecks the plan and both grants and commits the hold in a local
  [SQLite transaction](https://www.sqlite.org/lang_transaction.html) before
  submission. `held` means reserved. After interruption or an `unknown` reply,
  check the same ID. Do not approve a replacement before verifying the first
  submission. Status checks release concurrent slots only after the pool
  confirms `complete`, `failed` or `cancelled`. Other states retain holds.

Operators can recheck outstanding jobs, replace a grant by issuing it again, or
revoke further submissions. Omit `--uid` to revoke the entire pool.

```bash
chemrefine share sweep "$STATE"
chemrefine share revoke "$STATE" lab --uid 1001
```

Expiry and revocation block new admissions. Existing jobs and charges remain.
After a broker failure, restore the same account, ledger and private pool state.
Verify the previous service is gone before removing a stale socket. Restart the
broker and sweep outstanding holds. Operators can use the returned
`pool_run_id` with `chemrefine pool status POOL_RUN_ID` to inspect the private
records. If the pool cannot verify a job, check the provider before proceeding. Keep the hold while the
outcome remains uncertain. Never reset the ledger to clear an unknown job.

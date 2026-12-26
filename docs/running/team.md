# Scientific projects and access

A project groups immutable workflow definitions, measured results, frozen
datasets and large files. You can use the [Projects page](team-gui.md)
or the CLI. The same document has the same revision on either branch and
across installations. A grant belongs to one project on one service.

## Start on your workstation

```bash
umask 077
chemrefine team create lab
chemrefine team prepare workflow --library pyscf-water > water.json
chemrefine team review water.json
```

Read the workflow and take the full revision from the review. To save it
as a draft, substitute that revision here.

```bash
WORKFLOW_REVISION='REPLACE_WITH_REVISION'
chemrefine team put lab water.json --approve "$WORKFLOW_REVISION"
chemrefine team search lab water --kind workflow
chemrefine team show lab "$WORKFLOW_REVISION"
```

The local identity is `local`. SQLite metadata and project-specific objects
live under `$XDG_DATA_HOME/chemrefine/projects`, defaulting to
`~/.local/share/chemrefine/projects`. Keep this directory private on a local
disk. The GUI and CLI see the same records for the same account. Use a
coordinator or [portable bundle](team-objects.md) to share across machines.

The [result archive](catalog.md) and execution journals stay separate.
Finishing a calculation never uploads it. Check out trusted templates into
a fresh directory before running them. A project membership, dataset
selection or publication grants no scheduler, cloud or quantum access.

## Trace a dataset

Follow [workflows and datasets](team-records.md) to prepare a result from
the local archive, associate it with a specific workflow and record an
ordered selection of observations. Read [large objects](team-objects.md)
for trajectory uploads and retrieval. Project search accepts literal
substrings of searchable metadata and `--kind workflow`, `result`, `dataset`
or `artifact`. Pass `--limit` and `--offset` to page through matching records.

```bash
chemrefine team graph lab "$DATASET_REVISION"
chemrefine team graph lab "$WORKFLOW_REVISION" --reverse
```

An edge points from a record to a prerequisite. It retains its role,
zero-based position and optional numerical coefficient. An unchanged input
can appear more than once. A dependency must already exist in that project
and be readable before a new document can reference it. Pins cannot float
to a different version. Reverse traversal shows only consumers you may read.

The graph describes recorded dependencies, not a molecular bond graph.
A workflow association is the depositor's declaration. The result still
carries the original attempt IDs, settings digest and evidence level.
A new selection or changed protocol requires a new version. A retry with
a distinct journal invocation has its own result identity. Submitting an
identical revision twice creates one record.

## Configure the coordinator

One trusted operator manages a dedicated PostgreSQL database, private S3
bucket and member registry. Use a dedicated OS user. Keep provider and
database credentials only on that host. Install the server dependencies
from the chosen checkout with `python -m pip install '.[team]'`. Clients
need only their usual ChemRefine install and a project token.

1. Create an empty PostgreSQL database. Give the coordinator a dedicated
   role with schema creation and table access confined to this database.
   Configure a libpq service entry with the appropriate host, database,
   certificate verification and authentication. The example below uses
   `service=chemrefine`. The first start creates version 1 of the project
   schema. An unknown schema version stops startup.
2. Configure an operator-owned bucket and prefix that other deployments
   cannot write. Use the SDK's standard credential chain and region.
   For compatible stores set `AWS_ENDPOINT_URL_S3` to the site's HTTPS
   endpoint. The service requires conditional creation and readback.
   Use a different storage prefix for each independent database.
3. Give each user a unique account name. The user runs the following on
   their own machine in a private directory.

    ```bash
    umask 077
    chemrefine team keygen "$HOME/chemrefine-team.token"
    ```

    Register the printed fingerprint through a trusted channel. The secret
    token remains in its owner-only file. Never paste it into a workflow,
    command argument, GUI form or chat.
4. On the server, create a mode-0600 JSON file owned by the service
   account. Replace both example values with the corresponding fingerprints.

    ```json
    {
      "alice": "REPLACE_WITH_ALICE_FINGERPRINT",
      "bob": "REPLACE_WITH_BOB_FINGERPRINT"
    }
    ```

5. Start the service from a private operator environment.

    ```bash
    export CHEMREFINE_TEAM_DSN='service=chemrefine'
    export CHEMREFINE_TEAM_BUCKET='lab-private-store'
    export CHEMREFINE_TEAM_PREFIX='research/chemrefine'
    chemrefine team serve --keys /srv/chemrefine/members.json --port 8766
    ```

The server listens on `127.0.0.1` only. Expose `POST /v1/team` through an
operator-controlled HTTPS reverse proxy with a trusted certificate. Forward
the Authorization header, disable request body and credential logging,
allow request bodies up to 48 MiB and set timeouts for the intended storage
workload. Keep arbitrary service credentials, executable workflows and
worker processes separate. The service does not execute imported code.

On each client set these variables before launching the CLI or GUI.

```bash
export CHEMREFINE_TEAM_URL='https://team.example.org'
export CHEMREFINE_TEAM_TOKEN_FILE="$HOME/chemrefine-team.token"
chemrefine team list --remote
```

Use an HTTPS origin with no embedded credentials, path, query or fragment.
HTTP is accepted only on literal loopback addresses for local testing or
a trusted tunnel. Clients never switch to a local project after a remote
error. Replace the registration file atomically to rotate keys. Keep
member names stable and never reassign a departed researcher's name.

## Manage access and publish

Any authenticated account can create a new project and own it. Only the
owner can add, revoke or change another member's role. Every role can
read active project-wide releases and its own individual grants.

| Role | Additional access |
| --- | --- |
| Viewer | No private draft access or writes |
| Contributor | Create private drafts and read their own drafts |
| Maintainer | Inspect all drafts, publish, withdraw, list members, inspect releases and audit changes |
| Owner | Maintainer access and membership administration |

```bash
chemrefine team create lab --remote
chemrefine team grant lab bob viewer --remote
chemrefine team members lab --remote
```

Register drafts in this remote project with `team put ... --remote`, or
[import a reviewed local bundle](team-objects.md). To release one dataset
to Bob only, review all of its upstream records.

```bash
chemrefine team preview lab "$DATASET_REVISION" --audience bob --remote
```

**A dataset release includes each referenced result in full**, even if
only one observation is selected. It can also expose complete workflow
templates and attached files. Review all records and their sharing rights.
Create a separate permissible source record before publishing any sensitive
subset. To approve, use the exact returned code and the same audience.

```bash
chemrefine team publish lab "$DATASET_REVISION" --audience bob --approve "$APPROVAL" --remote
chemrefine team releases lab --remote
chemrefine team audit lab --remote
chemrefine team withdraw lab "$DATASET_REVISION" --audience bob --remote
chemrefine team revoke lab bob --remote
```

Omitting `--audience` shares with every current and future project member.
Review is bound to the caller, audience, project, dependency graph and
current access policy. A policy change invalidates the review. Withdrawal
removes access through that publication only. Another release may still
grant access to its dependencies. Member revocation removes that member's
direct grants. Neither operation can recall already downloaded files.

Use `team restore PROJECT RESULT_REVISION --remote` to copy an authorized
project result back into your initialized private Results catalog. It
retains the original result revision and does not confer run permissions.

## Storage and recovery

PostgreSQL holds project memberships, version keys, search metadata,
ordered links, chunk references, release grants and an audit log. Document
and artifact bytes are verified in object storage before a transaction
commits their references. Membership and release changes invalidate
in-flight operations at their next access check. Readers cannot request
arbitrary object keys. They must know a visible revision and chunk ordinal.

A failed transfer can leave unreferenced chunks. Retry with the same bytes
and version. A bundle import is atomic per record and can be repeated after
an interruption. There is no automatic publication or object deletion.
Use project snapshots alongside independent database and bucket backups.
A service outage does not change existing run recovery or submit additional
calculations.

### Migration and storage

Open the service with the new version after backing up both storage layers.
Upgrade every writer before relying on quotas. The additive capacity extension
preserves base schema version 1. An unrecognized extension version stops
startup. A storage check backfills legacy records and referenced chunks.
Previous writers cannot enforce new accounting rules.

Use `chemrefine team storage PROJECT` to inspect reserved bytes and
`--limit-bytes N` to set a project limit as owner. Use `--remote` for the
configured service. Zero removes the limit. A project counts unique blocks
once. Reservations for incomplete uploads or failed writes can remain charged.
Do not remove them while transfers are active. Allow for database overhead,
backup copies and provider charges separately. The service does not meter
downloads.

### Restore drill

Use a new destination on access-controlled storage. Snapshots contain
research data, membership, grants and the audit history in readable form.
Keep a separate trusted copy of the digest and encrypt the storage as needed.

```bash
chemrefine team backup lab /private/archive/lab-dec
chemrefine team inspect-backup /private/archive/lab-dec
chemrefine team restore-backup lab-restored /private/archive/lab-dec --approve DIGEST
chemrefine team storage lab-restored
```

The snapshot contains committed revisions and their referenced objects.
Unfinished uploads, engine installations, provider credentials and live
execution state are outside it. Verification checks the canonical manifest,
document revisions, linked dependencies, grants, audit ordering and payload
digests. The current bounds are 10,000 documents, 32 MiB of manifest and
256 MiB of document blocks. Numerical artifacts stream separately. If a
project changes during a snapshot, take a fresh backup during a quiet period.

On the storage host, pass `--coordinator --owner OWNER_ID` to backup or
restore using the configured database and bucket. Only use `--preserve-access`
after independently verifying the original owner, members and release grants.
The default restore creates an owner-only copy under a new ID. Existing project
IDs are never eligible. Test access and compare representative document and
artifact hashes after a restore.

For managed backups set `CHEMREFINE_TEAM_BACKUP_ROOT` on each coordinator to
the same absolute, private directory on storage with reliable interprocess
locks. Use `chemrefine team retention PROJECT COUNT --coordinator --owner OWNER_ID`.
Local projects can use `chemrefine team retention PROJECT COUNT` or the
[desktop controls](team-gui.md). A value of 1 through 30 creates a verified
restore point and retains recent generations after project changes. Zero
pauses backups. Monitor storage and completion time. When a post-commit backup
fails, the change has already been saved. Inspect the project, resolve the
storage issue and make a backup without repeating the original write.

# Archive and share results from the command line

Use `chemrefine catalog` to keep a completed run, find it again, and
transfer a selected revision. The [workflow library](../tutorials/library.md)
provides starting inputs. The [execution history](executions.md) describes
what happened in a run directory. The results catalog keeps an independent
snapshot that you can inspect even after moving that directory.

## Review and archive a completed run

Start with a completed workflow. To create an example, install the PySCF
backend and use the following commands in a writable directory. Only
`chemrefine run` starts calculations. The `here` profile selects local
execution.

```bash
chemrefine workflows copy pyscf-water water
```

Check `water/input.yaml` before running. If `/scratch` is unavailable on
your machine, remove the `scratch_dir: /scratch/` line or change it to
`scratch_dir: ./scratch`. Use the same file for review and archive.

```bash
chemrefine run water/input.yaml --compute here
```

Initialize a private catalog once per user. Its default root is
`$XDG_DATA_HOME/chemrefine/results`, falling back to
`~/.local/share/chemrefine/results`. Skip initialization if a catalog
already exists. Use `--root PATH` after a subcommand to select a different
local catalog, such as one for a separate project.

```bash
chemrefine catalog init
chemrefine catalog preview water/input.yaml --producer lab-a --label 'Water single point'
```

Preview reads the saved run without adding records. Check the producer,
label, run ID, evidence, step summaries and observation data. Choose a
stable producer name of up to 64 characters, beginning with a letter or
digit and continuing with letters, digits, dots, dashes or underscores.
Use a printable label of 1–128 characters without path separators or
surrounding whitespace. Avoid confidential information in either field.

Copy the full 64-character lowercase hexadecimal `revision` into the
following commands. This digest identifies the precise snapshot, including
its attribution. If the saved result or attribution changes, review it again.

```bash
REVISION='REPLACE_WITH_THE_REVIEWED_REVISION'
chemrefine catalog archive water/input.yaml --producer lab-a \
  --label 'Water single point' --approve "$REVISION"
chemrefine catalog show "$REVISION"
```

Archive captures the run again and checks it against your approval before
writing. A response with `created: false` means the catalog already held the
same revision. The run ID and revision serve different purposes. Use the
full revision for `show`, `export`, and `pull`.

## Find and check records

```bash
chemrefine catalog list --limit 20 --offset 0
chemrefine catalog search Water --engine pyscf
chemrefine catalog list --evidence scientific
chemrefine catalog list --evidence cache
chemrefine catalog observations --engine pyscf --selected
chemrefine catalog verify
```

`list` and `search` return a JSON array of summaries. Use `--limit` for the
page size (1–100, default 50) and increase `--offset` by that size for the
next page. `scientific` identifies observations with source frames and atom
correspondence. `cache` preserves available results without claiming that
level of evidence. The minimum energy is a final-step value in Hartree
when available. Check the method, state, units and selected structures
before comparing values across workflows.

Use `observations` to view individual rows in your local catalog. By default
it includes structures discarded by selection. Add `--selected` to keep only
selected rows. Pass the exact `geometry` digest from a row to
`chemrefine catalog observations --geometry DIGEST` to find other occurrences
with that stored geometry. Equal coordinates can have different labels,
methods and energies.

`verify` checks the local archive and reports counts. If the search index
needs rebuilding, first preserve a backup, then run the following commands
against the same catalog. Reindexing cannot recover missing result data.

```bash
chemrefine catalog reindex
chemrefine catalog verify
```

## Transfer one revision

Export a single revision to a new file. For the example, keep the bundle
private and initialize a separate destination.

```bash
umask 077
chemrefine catalog export "$REVISION" water.bundle
PROJECT="$HOME/published-water"
chemrefine catalog init --root "$PROJECT"
chemrefine catalog import water.bundle --root "$PROJECT"
chemrefine catalog show "$REVISION" --root "$PROJECT"
chemrefine catalog verify --root "$PROJECT"
```

Use a trusted transfer channel between hosts. Compare the returned revision
with the one supplied by the producer through a trusted channel. A digest
checks content identity. Anyone creating a bundle can choose a producer
label. Keep the original run directory when you need native outputs,
recovery state or executable inputs.

## Publish one project on a Linux host

!!! warning "Every revision in the published catalog is readable by every allowed member"
    Create a dedicated catalog as above. Import only reviewed revisions.
    Members can keep independent copies. The server refuses to publish the
    operator's default private catalog. Keep all other private catalogs
    separate as well.

Run one foreground service per project. Use a dedicated unprivileged
operator account. Keep the project and its SQLite files on private local
storage, inaccessible to members. Put the socket in a separate directory
whose parents you trust. Have the administrator create that directory
with the operator as owner, the client group as group owner, and mode
`2750`. The set-group-ID bit gives the socket the group's identity.
The service sets socket permissions to `0660`. Members need access to
the socket and permission to traverse its parent directories.

The example below uses two numeric user IDs. Substitute the IDs of the
authorized members. Repeat `--uid` for each account. With no `--uid`, only
the service account is authorized. Supplying any IDs replaces that default.

```bash
SOCKET=/run/chemrefine/water.sock
chemrefine catalog serve --root "$PROJECT" --socket "$SOCKET" \
  --uid 1001 --uid 1002
```

The service checks the kernel's Unix socket peer credentials for each
connection. Use distinct Linux accounts in the same user namespace.
Do not forward the socket through a shared identity. Restart the service
with an updated allowlist to change access, especially before reassigning
a UID. Stop the service before replacing a project's files. A socket
left by an interrupted process must be checked by the operator before
removal. A new server will refuse to overwrite an existing socket.

### Member commands

On the same host, set `SOCKET` to the operator's trusted socket path. List,
search and show use the service when `--socket` is given. The service accepts
only selectors for a search or a specific revision. It provides no uploads,
file paths, database queries or job submissions.

```bash
SOCKET=/run/chemrefine/water.sock
chemrefine catalog list --socket "$SOCKET"
chemrefine catalog search Water --engine pyscf --socket "$SOCKET"
REVISION='REPLACE_WITH_THE_SELECTED_REVISION'
chemrefine catalog show "$REVISION" --socket "$SOCKET"
```

To keep a copy, initialize your own private catalog once, then pull. The
client checks the received bundle against the selected revision before
import. The local destination never travels over the socket. You can use
`--root PATH` with `pull` to select another initialized destination. For
`list`, `search` and `show`, choose either `--root` or `--socket`.

```bash
chemrefine catalog init
chemrefine catalog pull "$REVISION" --socket "$SOCKET"
chemrefine catalog show "$REVISION"
chemrefine catalog verify
```

The service verifies the project before opening its socket. It bounds each
query to 128 characters and each reply to 32 MiB.
It handles up to four responses concurrently. If access fails, confirm
the project, socket, group membership, allowed UID and full revision with
the operator. Use [managed pool sharing](sharing.md) separately for the
ability to submit calculations.

### Python client

```python
from pathlib import Path

from chemrefine import catalog_service
from chemrefine.catalog import Catalog, default_root

socket_path = Path("/run/chemrefine/water.sock")
for summary in catalog_service.search(socket_path, "Water", engine="pyscf"):
    print(summary["label"], summary["revision"])
```

After choosing a revision, inspect it and optionally save a verified copy
to an initialized local catalog.

```python
revision = input("Reviewed revision: ").strip()
result = catalog_service.get(socket_path, revision)
print(result.summary())
print(catalog_service.pull(socket_path, revision, Catalog(default_root())))
```

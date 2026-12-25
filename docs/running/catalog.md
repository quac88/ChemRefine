# Scientific results catalog

Archive a completed calculation before changing its inputs or clearing its
run directory. The catalog keeps the scientific values, their order and
the evidence available at capture time. You can look up a structure
later without rerunning the workflow or contacting a provider.

| Where to look | What you will find |
| --- | --- |
| [Workflow library](../tutorials/library.md) | Starting inputs and templates that can be copied to a new study |
| [Execution history](executions.md) | The private record of attempts and receipts used for recovery |
| **Results** | Independent, immutable snapshots explicitly archived or imported by this user |

## Archive a run in the GUI

1. In **Results**, choose **Archive a run**. Enter the saved YAML path on
   the GUI host or choose **Use saved workflow from Builder**. Finish any
   running work first. Only the latest matching, completed run is eligible.
2. Choose a label such as “Water single point” and a producer ID such as
   `lab-a`. Choose a stable ID for the person or lab supplying the data.
   It is an attribution, not a login.
3. Select **Review archive**. Check the producer, run, number of observations
   and evidence level. A cache observation may lack atom labels, convergence
   or some properties. A scientific snapshot can retain the original atom
   IDs and row correspondence. See [what capture checks](catalog-capture.md).
4. Confirm to create the private archive on the GUI host. ChemRefine
   rereads the saved inputs and results and rejects changes since review.
   There is no automatic publishing step when a calculation finishes.

Search by a literal substring of the label, producer, formula, method,
basis, step name, run ID or revision. The engine filter uses the exact
registered name. Select a run, step and structure. A structure marked
**selected** survived that step's filter. Unselected observations remain
available. Open the atom table to see positions and any recorded forces.
Rows in the table start at one. Row indices in the portable data start at zero.

The final-step minimum covers recorded electronic energies in that step.
A reporting step may pass through geometries without calculating another
energy. A blank minimum in this case is intentional. Compare energies only
after checking the molecular state, method, basis and reference convention.

## Read the same records from Python

The following query finds occurrences of an identical coordinate block
across runs without treating them as interchangeable calculations.

```python
from chemrefine.catalog import Catalog, default_root

db = Catalog(default_root())
for hit in db.search("H2O", engine="pyscf"):
    run = db.get(hit["revision"])
    for stage in run.steps:
        for i in stage.selected:
            result = stage.observations[i]
            print(stage.number, result.structure_id, result.energy_hartree)

first = db.observations(selected=True, limit=1)
if first:
    for occurrence in db.observations(geometry=first[0]["geometry"]):
        print(occurrence["run_id"], occurrence["charge"], occurrence["basis"])
```

Both searches support `limit` and `offset`. The first page has 50 rows by
default. `Catalog.get` verifies one complete revision. `Catalog.verify`
also compares the search tables against a reconstruction from all records.
An imported revision reports what its producer recorded. Matching checksums
establish consistency with that snapshot. They cannot certify its authorship
or scientific accuracy.

## Versioned projects

Open [Projects](team-gui.md) to group workflows, archived results and
artifacts, freeze ordered datasets or trace dependencies. The
[team service](team.md) provides authenticated multi-machine access and
separate publication grants. A project references a copy of the reviewed
result. Changing its visibility has no effect on the original archive.

## Share a project

See the [CLI guide](catalog-cli.md) for executable examples. Export an exact
revision as one JSON bundle. A bundle includes every retained step of
that run, including discarded candidates, but no other runs in the catalog.
Review the labels, atom IDs, structures and derived values before sharing.
No original input templates, credentials or native restart files are needed
to open the bundle. Keep raw calculations separately for reproducibility.

A project owner can import chosen revisions into a separate private catalog
and serve it read-only over a Linux socket. Access is to **the entire
published project**. Use a distinct root, socket and member list for each
group. Members can inspect the project and pull a verified local copy.
Revocation cannot recall a copy that was already exported. Use a file
transfer approved by your site for exchanging bundles between machines.

## Storage, identity and recovery

A producer ID and journal run ID identify one immutable publication.
An identical import returns `created: false`. A different payload under
the same identity is refused, even for a label edit. Independent attempts
within a run retain their own IDs and task order. A resume gets its own
run ID and records cache hits without inventing new job submissions.

The project root contains the following files and directories.

| Item | Purpose |
| --- | --- |
| `FORMAT` | Catalog storage version |
| `manifests/` | Committed records named by SHA-256 revision |
| `objects/` | Deduplicated coordinate and force blocks, each with quantity, units, dimensions, ordered elements and numerical values |
| `index.sqlite3` | Rebuildable search tables for runs, stages, attempts, observations and object references |
| `PENDING` | Interrupted publication marker. Reads stop until recovery. |

Keep this directory on local storage. The service owner controls all
writes. Concurrent readers can share the catalog on that host. A writer
validates data and stores blocks before publishing the manifest atomically.
An interrupted index update is resolved by `catalog reindex` or by retrying
the import. Rebuilding checks each referenced block before replacing the
index. Unreferenced blocks from interrupted writes are left untouched.
Restore missing or corrupt objects from a trusted backup. Reindexing cannot
recreate scientific evidence.

Back up the entire project while writes are stopped. Do not edit SQLite
tables, combine catalog folders by copying files, or put a live index on a
multi-host filesystem. The first format supports result bundles up to 32 MiB.
It retains structured observations, not a full native-output archive.
The catalog grants no permission to reuse a cache or submit a calculation.

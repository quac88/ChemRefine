# Store large files and trajectories

Team projects keep large files separately from searchable metadata. Upload
a file once, record its exact content in an artifact revision, and retrieve
either the whole file or a range of molecular trajectory frames. The
[local results catalog](catalog-cli.md) still uses its own 32 MiB limit
for a single portable result bundle.

## Choose storage for the project service

The operator chooses one backend. Ordinary members use the project client.
Give only the operator access to the underlying files or bucket. Project
membership and permission checks are made by the service. Knowing a chunk
digest alone does not grant permission to read it through the client.

| Backend | Setup |
| --- | --- |
| Local disk | Use a persistent, private directory on a local filesystem that supports file locks and atomic renames. The first write creates the store. Directories use mode `0700` and chunks use `0600`. Symlinks and shared directories are refused. |
| S3-compatible | Install `chemrefine[team]` on the service host. Prepare a dedicated private bucket and grant the service identity read and conditional write access to its prefix. Configure the SDK through the operator environment. Keep credentials out of workflows, documents and command arguments. |

An operator can construct a storage adapter in Python. The constructors
do not access any objects. The SDK is imported lazily for the first S3
operation unless an existing configured client was supplied.

```python
from pathlib import Path
from chemrefine.team_objects import LocalObjects, S3Objects

disk = LocalObjects(Path.home() / "project-objects")
bucket = S3Objects("lab-research-example", prefix="chemrefine")
```

For a compatible endpoint, supply the configured client explicitly. Use
the endpoint and certificate settings approved by your administrator.

```python
import boto3

client = boto3.client("s3", endpoint_url="https://objects.example.org")
bucket = S3Objects("lab-research-example", prefix="chemrefine", client=client)
```

The S3 adapter uses [conditional PutObject](https://docs.aws.amazon.com/boto3/latest/reference/services/s3/client/put_object.html)
with `IfNoneMatch="*"`. It reads back each object, including a key that
already exists. Use a backend that implements this condition. The adapter
does not provision a bucket, list other projects or remove objects.
Account for readback traffic and the provider's storage and request fees.

## Check a file transfer

The following standalone example uses the operator's local adapter. For
an authorized project publication, use the project commands so the
service can register the revision, its provenance and access permissions.

```python
from functools import partial
from pathlib import Path

from chemrefine.team_objects import download, upload, verify

send = partial(disk.put, "water")
fetch = partial(disk.get, "water")
payload = upload(Path("calculation.out"), send)
verify(payload, fetch)
download(payload, fetch, Path("restored.out"))
```

The upload copies raw bytes, so always review files for private or
licensed content before transferring them. Each object is keyed by the
project, a two-character digest prefix and a SHA-256 digest. Equal chunks
within a project share storage. The receipt retains the ordered digests,
including repeats, plus the file size and SHA-256 checksum. The service
can detect a mismatched chunk even when its length is correct.

Each chunk holds at most 4 MiB. The maximum of 262,144 chunks supports
opaque files up to 1 TiB. An interrupted upload may leave unreferenced
objects. Retrying with the same input reuses matching objects. Preserve
the original until publication and verification succeed. Download writes
a private staging file and checks all chunk and whole-file digests before
installing the requested new file. It refuses to overwrite an existing
destination. Back up project metadata and objects together.

## Slice a trajectory

To enable frame reads, provide a unit when uploading a single
[NumPy NPY file](https://numpy.org/doc/stable/reference/generated/numpy.lib.format.html).
Use C-order Cartesian coordinates of shape `(frames, atoms, 3)` with a
fixed atom count, finite values and an explicit float32 or float64 byte
order. Both NPY 1.0 and 2.0 are supported with headers up to 10,000 bytes.
Object arrays, structured arrays, Fortran order and pickle decoding are
excluded. The unit must be `angstrom`, `bohr` or `nm`. Coordinates stay in
the declared unit. Store atom identity and simulation context with the
associated scientific records.

```python
import numpy as np
from chemrefine.team_objects import frames

coordinates = np.zeros((20, 3, 3), dtype="<f8")
np.save("positions.npy", coordinates, allow_pickle=False)
trajectory = upload(Path("positions.npy"), send, unit="angstrom")
print(trajectory.shape, trajectory.dtype, trajectory.unit)
subset = frames(trajectory, fetch, start=4, stop=9)
assert subset.shape == (5, 3, 3)
```

The header occupies its own object. Subsequent objects contain whole
frames, so each frame must fit within 4 MiB. Use a nonempty zero-based
range with an exclusive stop. Each returned array is limited to 64 MiB.
A slice verifies the header and every intersecting data chunk. Use
`verify` separately to check all other chunks and the whole-file digest.
An upload without a unit remains opaque, even if its filename ends in
`.npy`.

## Upload through a team project

For a local project named `water`, first inspect the file and planned record.
Use `team create water` once if you need a new project. Add `--remote` to
project commands for a configured team coordinator. Reviewing an upload
reads only the local file.

```bash
chemrefine team upload water positions.npy positions v1 'Water trajectory' --unit angstrom
```

Check the project, title, file digest, shape, units, and provenance. The
`revision` in the review covers both the metadata and the file receipt.
Replace the placeholder with the entire revision before sending the file.
Use the same arguments on review and upload. To link an input revision,
supply `--parent ROLE=REVISION` on both commands.

```bash
REVISION='REPLACE_WITH_REVIEWED_REVISION'
chemrefine team upload water positions.npy positions v1 'Water trajectory' \
  --unit angstrom --approve "$REVISION"
chemrefine team frames water "$REVISION" 4 9 subset.npy
chemrefine team download water "$REVISION" copy.npy
```

`frames` creates a new numeric NPY file and reports the selected interval
and units. `download` preserves the original file bytes. Use new filenames
for both operations.

## Move a revision and its dependencies

A project bundle contains one chosen revision plus every pinned prerequisite.
For example, exporting a dataset brings its referenced results, associated
workflows, and any upstream file artifacts. A repeated dataset selection
stays repeated in the dataset. Its underlying result and file chunks need
only one copy. The bundle excludes project roles, grants, publication
state and account credentials. Review all the scientific data, raw files
and templates you intend to distribute. Workflow code is treated as data
throughout this transfer.

Start by checking the upstream graph. Export to a new directory on a
private filesystem. Use a trusted transfer channel to deliver that directory
and preserve its file names and contents.

```bash
chemrefine team graph water "$REVISION"
chemrefine team export water "$REVISION" water-transfer
chemrefine team inspect water-transfer
```

Inspection works offline. Compare the displayed revision with a digest
from a trusted source and check its title, record count, chunk count and
unique artifact bytes. The directory contains a `bundle.json` marker, a
`records/` directory of canonical JSON documents and a `chunks/` directory
of binary objects. Additional files, missing dependencies, symlinks,
hard links, malformed records, conflicting identities and corrupted
chunks cause verification to fail. Avoid reformatting the JSON.

To import into an existing destination project named `second-lab`, use the
reviewed root revision. Append `--remote` when sending to a coordinator.

```bash
chemrefine team import second-lab water-transfer --approve "$REVISION"
chemrefine team graph second-lab "$REVISION"
```

Import verifies the complete bundle locally before sending any data. It
then stages the chunks, followed by each prerequisite before its dependents.
A service refusal or connection loss may leave some dependencies in the
new project. Repeating the import with the same bundle reuses the exact
records. Import never starts a calculation or publishes a revision.
Access decisions remain local to the destination project.

One bundle supports up to 10,000 revisions and 10,000 relationships. Each
document can occupy up to 40 MiB. The total canonical document limit is
128 MiB, including the ordered digest lists. Binary chunks are streamed
separately and do not count against that metadata limit.

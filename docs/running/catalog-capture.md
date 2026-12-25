# What a results snapshot contains

Use a finished, idle workflow with its input files and output directory in
place. [Preview and archive](catalog-cli.md) use the same read-only capture
operation. In Python, inspect the snapshot before you decide to keep it.

```python
from pathlib import Path

from chemrefine.catalog import capture
from chemrefine.config import load_config

config = load_config(Path("water/input.yaml"))
result = capture(config, producer="lab-a", label="Water single point")
print(result.summary())
print(result.revision)
```

Capture reads the latest [execution history](executions.md) entry. It
requires a completed execution with all configured steps, matching inputs
and an idle output tree. It accounts for CPU and GPU budget overrides and
the dispatch recorded for a saved compute profile, without looking up the
profile. A later failed or interrupted run blocks capture because the files
may already have changed. Capture never submits work, reconstructs missing
jobs or repairs a cache.

## Two levels of evidence

**Scientific** snapshots use the public scientific reader to recheck
`scientific.json` and its supporting files. The snapshot keeps original
source-frame identities, atom labels, row correspondence and verified
evaluation digests. An atom added during assembly has a fragment identity
and no original source row. A missing or damaged proof inside a scientific
record stops capture.

**Cache** snapshots use the normal step inspector and compare parsed native
results with cached structures. They preserve available quantities and
structure IDs without assigning atom IDs. Ordinary capture supports XYZ
files and directories of XYZ files. It refuses inputs that require generating
new structures, such as a SMILES CSV without an existing scientific record.
Use the original output tree with its job inputs, native outputs, manifests
and required sidecars. A copied table of energies alone is insufficient.

## Reading the records

- Observations retain their calculation order. Each step's `selected` tuple
  contains zero-based indices in the order passed to the next step.
  When `evaluated` is present it identifies the candidates considered by
  selection. A reaction path can also contain supporting images. The
  `points` and `saddle` indices refer to the same observations.
- Energies use Hartree, positions use Å and forces use eV/Å. Missing
  quantities remain absent. A validated report that passes its inputs
  through has `passthrough=true` and contributes no fresh solver energy.
  The snapshot does not package report payloads or executable artifacts.
- Attempts belong to this execution only. A cache hit can have no new
  submissions. Each recorded task carries its own input digest and
  zero-based task index. An unknown exit status remains unknown.
- The manifest omits raw configurations, file paths, scheduler job IDs,
  hosts, compute profile names and credentials. Review the producer,
  descriptive label, scientific identifiers and coordinates before sharing.
  Treat the revision as an integrity check. It does not authenticate a
  researcher or certify the accuracy of a calculation.

# Workflow library

Start from an example that ships with your installation. Search by role, molecule,
method, engine or DOI in **Workflow library** in the [local GUI](../workflow/builder.md).
Filter by goal, role or software, or choose **Paper examples** for entries with
citations. Check the included files. Select **Copy and open in builder** to create the
suggested new folder on the displayed host. You can also type a new path or use
**Browse…** to choose an existing parent folder. A relative folder name in the desktop
app starts in your home directory. If a destination already exists, choose a different
name. The copy will never replace an existing folder.

Select a role in the example preview for its scientific contract. **Explore 61 roles**
opens the full directory in Builder, including roles without a bundled example.
Results and project versions also show role details where the stored records
identify them. Reviewing a contract does not run a job or modify a saved version.

## Find and copy a workflow

For a single-point energy of water, search for PySCF and copy the matching workflow.

```bash
chemrefine workflows list --query "water pyscf"
chemrefine workflows copy pyscf-water water-study
chemrefine validate water-study/input.yaml
chemrefine resume water-study/input.yaml --compute here --dry-run
```

The copy includes the YAML, starting structures and templates. Choose a directory that
doesn't exist yet under a writable parent. These commands leave existing work alone and
submit no calculations. The water example keeps temporary files inside the output folder.
Before running, review [the templates](../internals/security.md), install the
[required engines](../engines/installing.md) and select a [compute profile](../running/compute.md).

## Bundled workflows

This table uses the same catalog as `chemrefine workflows list --json`. **CUDA** marks
a GPU request reported by the engine’s options model. A dash leaves hardware requirements to the
selected engines and templates. The source links identify cited studies. **Example**
marks an entry without a publication listed in the catalog.

<!-- chemrefine:workflows -->

## Use the library from Python

`search` matches all query words regardless of case. `load` returns metadata for one
workflow. Supply a version to require that exact revision in the installed library.

```python
from pathlib import Path
from chemrefine import workflows

for item in workflows.search("water pyscf"):
    print(item["id"], item["version"], item["engines"])

study = workflows.load("pyscf-water", version="1.0.1")
path = workflows.copy_workflow(study["id"], Path("water-python"), version=study["version"])
print(path)  # path to the copied input.yaml
```

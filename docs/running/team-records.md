# Prepare workflows, results and datasets for a project

Each project revision identifies the complete JSON document, including its
metadata, file contents and ordered inputs. Record dependencies first and
use their full 64-character revision IDs. The example commands below
assume a local project named `lab` already exists.

## Preserve workflow inputs

Prepare an installed example or a local workflow directory. Each command
writes a draft to standard output. Redirect it to a private file for
review. Preparation never starts a calculation.

```bash
umask 077
chemrefine team prepare workflow --library pyscf-water > example.json
chemrefine team prepare workflow --directory ./water --key water-pbe \
  --version 2 --title 'Water PBE single point' --tag water > workflow.json
chemrefine team review workflow.json
```

Check the draft, then set `WORKFLOW_REVISION` to its reviewed digest and
submit that exact document.

```bash
chemrefine team put lab workflow.json --approve "$WORKFLOW_REVISION"
chemrefine team prepare checkout lab "$WORKFLOW_REVISION" ./water-copy
```

Checkout verifies the revision and writes to a new private directory.
Use `--remote` on checkout to read from the configured project service.
Workflow text can include Python code and scheduler commands. Review all
files and adapt site-specific program or scratch paths before running any
workflow obtained from another person. Checkout never executes it.

A library draft preserves the source identifier and library version even
when you give the project document its own key and version. A custom draft
reads `input.yaml`, a relative XYZ, extended XYZ or SMILES CSV seed,
required step templates and scheduler headers, and supported quoted
auxiliary files such as guest geometries. Files retain their UTF-8 bytes,
including line endings. The limits are 512 files, 256 KiB for `input.yaml`,
8 MiB per other file and 16 MiB total. Remove links and keep external
binary payloads in [separate artifacts](team-objects.md). Unrelated files
and previous output directories are excluded. Check for confidential
content yourself, since pattern checks cannot recognize every secret.

## Associate an archived result

Use the revision from the [local results catalog](catalog-cli.md) as
`CATALOG_REVISION`. You can choose another private catalog with `--root`.
Omit `--workflow` if the workflow is unknown.

```bash
chemrefine team prepare result "$CATALOG_REVISION" \
  --workflow "$WORKFLOW_REVISION" > result.json
chemrefine team review result.json
chemrefine team put lab result.json --approve "$RESULT_REVISION"
```

Set `RESULT_REVISION` from the **project review** before the last command.
The local manifest keeps its original evidence level and identity. The
project revision also includes the declared workflow and parents. A
workflow link records the depositor's association. It cannot prove the
workflow generated those measurements.

Add other dependencies to a workflow or result with repeated
`--parent ROLE=REVISION` options. Their order and repetitions are
preserved. The Python `Edge` model also accepts a finite signed
`coefficient`. Its dependency `ordinal` starts at zero.

## Freeze a dataset

Create a file named `selection.json` with the following shape. Replace
the placeholder with the full **project result** revision.

```json
{
  "key": "water-energies",
  "version": "1",
  "title": "Selected water energies",
  "source_query": "Water ground state",
  "members": [
    {
      "result": "REPLACE_WITH_PROJECT_RESULT_REVISION",
      "step": 1,
      "ordinal": 0,
      "split": "train",
      "role": "reference",
      "selected": true,
      "labels": ["energy_hartree"]
    }
  ]
}
```

```bash
chemrefine team prepare dataset selection.json > dataset.json
chemrefine team review dataset.json
```

Use the reviewed dataset digest with `team put`. The project checks the
exact result revision, step, observation and requested quantities at
insertion. Step numbers start at one. The member's `ordinal` starts at
zero in that step's full observation list, before filtering. Optional
`selected` checks whether the observation survived. An empty label list
requires no calculated quantity. Missing quantities fail validation and
an explicitly empty frequency table remains a recorded observation.

Membership preserves order and duplicates. The same observation may
serve multiple roles in one split. It cannot appear in conflicting
splits. Different observations at identical coordinates remain distinct.
The optional source query describes how you assembled the list and is
never reevaluated to update the dataset.

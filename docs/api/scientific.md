# Verified energy and forces

Use `chemrefine.scientific` to keep each atom's identity attached to its coordinates
and forces in a fixed-geometry calculation. This opt-in Python API supports **one
native ORCA analytic EnGrad step**. The regular Python pipeline and CLI keep their
existing behavior, file formats and cache rules.

## Try a water calculation

Start in a new directory. Create `water.xyz` with coordinates in Å and three
distinct labels. The two hydrogens can be distinguished even if their evaluated
rows change order.

```text
3
Properties=species:S:1:pos:R:3:atom_id:S:1
O  0.000  0.000 0 O-a
H  0.958  0.000 0 H-left
H -0.240  0.927 0 H-right
```

Create `input.yaml` and replace the executable with the absolute path to your
ORCA installation. This example runs locally on one core.

```yaml
input: ./water.xyz
template_dir: ./templates
output_dir: ./outputs
dispatch: local
max_cores: 1
executables: {orca: /path/to/orca}
charge: 0
multiplicity: 1
steps:
  - step: 1
    name: labels
    engine: orca
```

Create `templates/step1.inp` with the following keyword line.

```text
! HF STO-3G EnGrad
```

The local runner also reads `templates/cpu.slurm.header`. For this example the
file needs just a shell header.

```bash
#!/bin/bash
```

Use the existing configuration loader. Only `scientific.run` can launch jobs in
this example. Inspecting input frames does not create an output tree.

```python
from pathlib import Path

from chemrefine import scientific
from chemrefine.config import load_config

config = load_config("input.yaml")
seeds = scientific.read_frames(Path("water.xyz"))
print(seeds[0].atom_ids)

run = scientific.run(config)
saved = scientific.load(config)
assert saved.evaluations == run.evaluations

for value in saved.selected:
    print(value.structure_id, value.energy_hartree)
    for label, force in zip(value.atom_ids, value.forces_ev_per_a, strict=True):
        print(label, force)
```

The energy is in hartree. Each force is a Cartesian vector in eV/Å. For output
row `i`, `source_rows[i]` gives the zero-based row in the imported frame.
The rows of `atom_ids`, `positions_angstrom` and `forces_ev_per_a` always follow
the **evaluated** order. The original coordinates and their original row order
remain in `saved.frames`.

Use `saved.evaluations` for all verified results and `saved.selected` for the
configured electronic-energy filter. `saved.as_state()` returns new selected
structures with labels in `structure.atoms.arrays["atom_id"]`. Changing the
returned atoms leaves the saved records intact.

## Import rules

- Read one XYZ or Extended XYZ file, a directory of naturally ordered
  `*.xyz` files, or a CSV with a `smiles` column. Source frame or data-row indices
  start at zero. Blank SMILES rows do not shift later source ordinals.
- With plain XYZ, ChemRefine generates IDs from the source filename, file
  contents, frame ordinal and atom row. Moving an unchanged project preserves
  them. A reimport of edited or renamed inputs starts a different identity scope.
- The supported Extended XYZ profile reads `species:S:1`, `pos:R:3` and optional
  scalar columns for atom IDs, isotope, mass, origin group and atom-map number.
  Use `atom_id:S:1` for labels such as `001`. IDs must be nonblank and unique
  **within a frame**. Independent frames with equal labels have no implied
  historical correspondence.
- SMILES map numbers remain separate from atom IDs. The importer keeps source
  charge information, fragment membership and which hydrogens were added.
  CSV rows may include integer `charge` (or `net_charge`) and `multiplicity`.
  A declared charge must match the molecular graph. All frames must agree
  with the step's effective charge and spin. Invalid nonblank rows stop import.
- You can inspect periodic cells, isotopes and mass overrides with
  `read_frames`. The molecular calculation rejects active periodic axes,
  explicit isotopes or masses, unsupported coordinate units and atoms that
  coincide at the job writer's precision. It never guesses an atom match
  by proximity.

## Reopen, resume and diagnose

Use a fresh output directory on first opt-in. The versioned
`outputs/scientific.json` records source identities and expected input digests
before the job writes its coordinate file. Its status changes from `prepared`
to `verified` after all results pass the checks. The ordinary files still exist.
A plain XYZ export alone does not carry these bindings.

The verifier checks the rendered input, the echoed request, actual charge and
multiplicity, normal termination, SCF convergence, the evaluated row assignment,
the gradient row labels and the cached numerical values. This profile was
tested with ORCA 6.1.1. It requires a single evaluation with the expected
coordinate and gradient tables. It declines to certify unfamiliar formats,
geometry changes, ambiguous mappings and incomplete output.

- `scientific.load(config)` is read-only. Keep the original inputs, templates,
  native job files, cache and companion record together. After moving a
  completed project, load the configuration from the new location.
- `scientific.run(config)` verifies a completed run before reuse. It can resume
  an interrupted preparation at the same location if the inputs still match.
  Changed sources or settings require a fresh directory. Never relabel an
  existing cache by editing the companion file.
- A failed verification leaves the original calculation available for
  inspection. A missing or damaged companion cannot establish historical
  identity. Existing projects remain readable through the
  [ordinary result and cache APIs](cache.md).
- Keep the default `on_failure: stop`. Normal-mode sampling, geometry
  optimization, multiple steps, inventory changes and thermal ranking are
  outside this workflow. Other workflows do not automatically inherit these IDs.

## Python reference

::: chemrefine.scientific.inputs.read_frames

::: chemrefine.scientific.inputs.Frame

::: chemrefine.scientific.workflow.run

::: chemrefine.scientific.workflow.load

::: chemrefine.scientific.workflow.Run

::: chemrefine.scientific.workflow.Evaluation

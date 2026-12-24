# Verified energy and forces

Use `chemrefine.scientific` to keep each atom's identity attached to its coordinates
and any forces as a molecule relaxes. This opt-in Python API supports **native
ORCA geometry optimizations, analytic gradients and single points**, alone or
in sequence. The regular Python pipeline and CLI keep their existing behavior,
file formats and cache rules.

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

Use `saved.evaluations` for all verified results of the last step and
`saved.selected` for its electronic-energy filter. `saved.as_state()` returns new selected
structures with labels in `structure.atoms.arrays["atom_id"]`. Changing the
returned atoms leaves the saved records intact.

## Optimize, calculate forces and refine the energy

Keep the water file and shell header above. Use a new output directory and
create the following three input templates. Each step uses the previous step's
selected geometries. Here the second step calculates fresh forces at the
optimized coordinates. The third calculates an energy with a different basis.

| Template | Contents |
| --- | --- |
| `templates/step1.inp` | `! HF STO-3G Opt` |
| `templates/step2.inp` | `! HF STO-3G EnGrad` |
| `templates/step3.inp` | `! HF def2-SVP SP` |

Save this configuration as `refine.yaml`, with your ORCA path.

```yaml
input: ./water.xyz
template_dir: ./templates
output_dir: ./refined
dispatch: local
max_cores: 1
executables: {orca: /path/to/orca}
charge: 0
multiplicity: 1
steps:
  - {step: 1, name: relax, engine: orca}
  - {step: 2, name: labels, engine: orca}
  - {step: 3, name: refine, engine: orca}
```

```python
from chemrefine import scientific
from chemrefine.config import load_config

config = load_config("refine.yaml")
run = scientific.run(config)
relax, labels, refine = run.steps
for stage in run.steps:
    for value in stage.selected:
        print(stage.name, value.structure_id, value.atom_ids, value.energy_hartree)

gradient = labels.selected[0]
assert gradient.forces_ev_per_a is not None
forces_by_id = dict(zip(gradient.atom_ids, gradient.forces_ev_per_a, strict=True))
print(forces_by_id["H-left"])
assert scientific.load(config).steps == run.steps
```

Each stage reports its number, name, kind (`opt`, `engrad` or `sp`), effective
charge and multiplicity, cache status, all evaluations and selected evaluations.
The step number is one-based. Python tuple indices and atom row indices start
at zero. A single optimization uses the same API with just the first step.

**Use energy and forces from the same evaluation.** ORCA can finish an
optimization with an energy evaluation after the last gradient. That outcome
has `forces_ev_per_a = None`. The last single point in this example also has
no forces. Pair the force array with the energy from `labels` for training.

### How identity survives changes of order

1. ChemRefine matches the first printed geometry to the submitted XYZ by element
   and coordinates at the writer's six-decimal precision. It checks every printed
   optimization cycle, convergence and the final stationary-point evaluation.
2. Between consecutive frames in the same Cartesian coordinate system, each
   displacement must be below 0.35 Å and below half the nearest interatomic
   distance at **both** ends, allowing for rounding. Each match must be unique
   and preserve the element. These conservative limits apply per frame.
3. ChemRefine composes these row maps across cycles, verified retries and
   subsequent jobs. `source_rows` always points back to the **original imported
   frame**. Results stay in the engine's output order. When a filter changes the
   order of structures, each survivor keeps its own identity and provenance.

For example, if one step returns rows `[1, 2, 0]` and the next applies that
same permutation to its own input, the final source rows are `[2, 0, 1]`.
Join results by structure identity and atom ID within that structure, never
by rank or by matching row numbers across steps. Source annotations such as
formal charges and fragment origin describe the imported atoms.

The continuity check assumes bounded motion. It cannot detect a hidden exchange
between observations that looks exactly like a permutation. It does not fit
rotated frames. Missing cycles, large jumps, collisions, ambiguous assignments
or inventory changes prevent verification and stop downstream work. Native files
remain available for inspection.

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
  with the first step's effective charge and spin. Later calculations may
  select another compatible state. Invalid nonblank rows stop import.
- You can inspect periodic cells, isotopes and mass overrides with
  `read_frames`. The molecular calculation rejects active periodic axes,
  explicit isotopes or masses, unsupported coordinate units and atoms that
  coincide at the job writer's precision.

## Reopen, resume and diagnose

Use a fresh output directory on first opt-in. The versioned
`outputs/scientific.json` records source identities and expected input digests
before the job writes its coordinate file. A lone EnGrad retains the original
version 1 record. Version 2 stores the imported frames once, the planned steps,
and the parent evaluations and results at each boundary. The recorded ChemRefine
version identifies the original import. Status changes from `prepared` to
`verified` after all results pass the checks. The ordinary files still exist.
A plain XYZ export alone does not carry these bindings.

The verifier checks the rendered input, the echoed request, actual charge and
multiplicity, normal termination, SCF convergence, the evaluated row assignment,
the gradient row labels and the cached numerical values. This profile was
tested with ORCA 6.1.1. An optimization that reached the cycle limit can
contribute its last evaluated geometry to a successful retry. The verifier
checks the archived input, output and row correspondence before accepting
that handoff. An incomplete or failed attempt cannot supply final force labels.

- `scientific.load(config)` is read-only. Keep the original inputs, templates,
  native job files, cache and companion record together. After moving a
  completed project, load the configuration from the new location.
- `scientific.run(config)` verifies a completed run before reuse. It can resume
  an interrupted preparation at the same location if the inputs still match.
  Completed steps are rechecked in cache-only mode before unfinished work.
  Use a fresh directory for changed inputs, methods or an upstream selection
  that changes the ordered parents of an existing step. You can refilter
  the final results without repeating the chemistry.
- A failed verification leaves the original calculation available for
  inspection. A missing or damaged companion cannot establish historical
  identity. Existing projects remain readable through the
  [ordinary result and cache APIs](cache.md).
- Keep the default `on_failure: stop`. Use one supported calculation per template.
  Frequency jobs, transition-state searches, xTB, external optimizers, normal-mode
  sampling and thermal ranking are outside the current verification profile.
  Other workflows do not automatically inherit these IDs.

## Python reference

::: chemrefine.scientific.inputs.read_frames

::: chemrefine.scientific.inputs.Frame

::: chemrefine.scientific.workflow.run

::: chemrefine.scientific.workflow.load

::: chemrefine.scientific.workflow.Run

::: chemrefine.scientific.workflow.Stage

::: chemrefine.scientific.workflow.Evaluation

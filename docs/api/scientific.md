# Verified energy and forces

Use `chemrefine.scientific` to follow atom IDs through ORCA geometry optimizations,
analytic gradients, single points, host–guest docking, explicit solvation,
GOAT conformer searches, normal-mode sampling, relaxed scans, NEB, transition-state
searches and IRC paths. Each inserted atom gets
a new identity. Conformers and displaced copies keep their atoms' IDs. The regular
Python pipeline and CLI keep their existing behavior, file formats and cache rules.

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
An atom added later has `None` in that column and a distinct entry in `atom_ids`.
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

Each stage reports its number, name, calculation kind, resulting charge and
multiplicity, cache status, all evaluations and selected evaluations.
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
   subsequent jobs. For retained source atoms, `source_rows` points back to the
   **original imported frame**. Results stay in the engine's output order. When a filter changes the
   order of structures, each survivor keeps its own identity and provenance.

For example, if one step returns rows `[1, 2, 0]` and the next applies that
same permutation to its own input, the final source rows are `[2, 0, 1]`.
Join results by structure identity and atom ID within that structure, never
by rank or by matching row numbers across steps. Source annotations such as
formal charges and fragment origin describe the imported atoms.

The continuity check assumes bounded motion. It cannot detect a hidden exchange
between observations that looks exactly like a permutation. It does not fit
rotated frames. Missing cycles, large jumps, collisions, ambiguous assignments
or undeclared inventory changes prevent verification and stop downstream work. Native files
remain available for inspection.

## Dock a guest and add explicit solvent

This example uses the same water host, ORCA 6.1.1 and a working xTB installation.
Use a fresh directory with the `water.xyz` and `templates/cpu.slurm.header` from
the first example. Create `templates/cl.xyz` with one chloride guest.

```text
1
chloride
Cl 0 0 0
```

Create `templates/step1.inp` for independent docking. The quoted guest path is
relative to the template. Keeping the host fixed helps preserve correspondence.

```text
! XTB
%DOCKER
  GUEST "cl.xyz"
  GuestCharge -1
  DOCKLEVEL QUICK
  FIXHOST TRUE
END
```

Create `templates/step2.inp` for one explicit water per selected pose.

```text
! XTB ALPB(WATER)
%solvator nsolv 1 end
```

Save this as `assembly.yaml` and replace the executable path. The input charge
describes the host. The guest changes the complex charge to −1, which the
solvation step must specify explicitly when the workflow default is zero.

```yaml
input: ./water.xyz
template_dir: ./templates
output_dir: ./assembled
dispatch: local
max_cores: 1
executables: {orca: /path/to/orca}
charge: 0
multiplicity: 1
steps:
  - step: 1
    name: dock
    engine: orca
    sample: {method: min, count: 2}
  - step: 2
    name: solvate
    engine: orca
    charge: -1
```

```python
from chemrefine import scientific
from chemrefine.config import load_config

config = load_config("assembly.yaml")
run = scientific.run(config)
dock, solvate = run.steps
host_ids = set(run.frames[0].atom_ids)
for cluster in solvate.selected:
    assert host_ids <= set(cluster.atom_ids)
    assert len(set(cluster.atom_ids)) == 7
    for addition in cluster.inventory.additions:
        print(addition.role, addition.input_id, addition.ordinal, addition.atom_ids)

assert scientific.load(config).steps == run.steps
```

Each pose inherits the three host IDs. Its chloride has a fresh ID even if the
same guest template appears in every pose. Each inserted water receives three
more IDs. A single output can retain its input structure ID even as the atom
count grows. Use the atom IDs and `inventory.additions` to identify the changes.
The ASE representation returned by `as_state()` includes both `atom_id` and
`origin_group` arrays. You can follow the cluster with a verified energy,
force or optimization step at the appropriate charge and spin.

### What is verified

- Each guest pose is independent. The verifier joins the native pose number
  to the logged energy and checks every coordinate frame, including poses
  that the energy filter later removes. It verifies the guest file contents,
  composition and combined electronic state. Template atom labels are retained
  as source evidence. They do not become copy IDs.
- Within one solvation job, successive `NSOLV` frames are cumulative. For
  example, `nsolv 2` above produces seven- and ten-atom stages for each pose.
  The later stage retains the first water's IDs. The solute must match its
  submitted coordinates at six-decimal precision. New atoms can occur anywhere
  in the returned row order.
- The verifier checks a mobile host or earlier solvent sites in the submitted
  axes. A retained site must have a unique match within 0.50 Å and less than
  half the closest same-element separation at both ends. For previously placed
  waters it follows the oxygen and requires a unique assignment of the two
  O–H directions, each turning less than 60°. A solvent hydrogen must have
  a single oxygen partner within 1.2 Å. These are conservative checks for
  this profile, not general definitions of a bond.
  A hidden exchange that produces indistinguishable endpoints cannot be proved
  from snapshots. Ambiguous assignments stop the next job.
- `Addition.input_id` names the job's input structure. `ordinal` is the native
  pose number or solvent iteration, independent of sorting. `instance_id` groups
  the atoms of one copy. Its evidence includes the original ensemble digest.
  A successful assembly does not imply a separately converged frequency or
  gradient evaluation. Forces remain absent until explicitly computed.

Use the independent single-guest [ORCA DOCKER](https://www.faccts.de/docs/orca/6.1/manual/contents/structurereactivity/docker.html)
profile or docking-mode [SOLVATOR](https://www.faccts.de/docs/orca/6.1/manual/contents/structurereactivity/solvator.html)
with a positive integer `NSOLV`. A quoted `SOLVENTFILE` can provide one neutral
singlet solvent geometry. External files must start each atom row with element
and Cartesian XYZ columns. Unsupported cases include repeated guests in a
single request, stochastic placement scores, missing insertion records, ambiguous
spin coupling and legacy ensemble formats without the required native evidence.

Clusters with different solvent counts have different compositions. Their
absolute energies alone cannot establish a population or solvation free energy.
Population and energy-window selection require comparable inventories.
For larger clusters, successive single-water steps keep the earlier cluster
fixed and avoid relying on unobserved motion between insertions.

## Sample conformers and normal modes

Use the existing GOAT template and `nms: true` settings. For example, start
in a fresh directory with the shell header from the water example, ORCA
6.1.1 and xTB. Save this labeled formic acid as `acid.xyz`.

```text
5
Properties=species:S:1:pos:R:3:atom_id:S:1
C  0       0      0 C
O  1.2000  0      0 O-carbonyl
O -0.7686  1.0977 0 O-hydroxyl
H -0.6151 -0.9119 0 H-carbon
H -0.1714  1.8621 0 H-hydroxyl
```

Create `templates/step1.inp` for a short conformer search.

```text
! GOAT XTB
%goat
  MAXEN 10
  MINGLOBALITER 1
  MAXGLOBALITER 1
  NWORKERS 1
  TEMPLIST 2903.97
  RANDOMSEED FALSE
end
```

Use `! Opt Freq XTB2` in `templates/step2.inp` and `! HF STO-3G` in
`templates/step3.inp`. Save the following as `sample.yaml` with your ORCA path.

```yaml
input: ./acid.xyz
template_dir: ./templates
output_dir: ./sampled
dispatch: local
max_cores: 1
executables: {orca: /path/to/orca}
charge: 0
multiplicity: 1
steps:
  - step: 1
    name: goat
    engine: orca
    sample: {method: boltzmann, percent_cumulative: 99}
  - step: 2
    name: kick
    engine: orca
    nms: true
    options: {target: random, num_random_displacements: 1, displacement_value: 0.3, seed: 7}
  - step: 3
    name: ionise
    engine: orca
    charge: 1
    multiplicity: 2
    sample: {method: min, count: 1}
```

The two signs of a mode have distinct structure IDs. To follow the hydroxyl
hydrogen, look it up independently in the displaced input and relaxed result.

```python
from chemrefine import scientific
from chemrefine.config import load_config

config = load_config("sample.yaml")
goat, kick, ionise = scientific.run(config).steps
for conformer in goat.evaluations:
    print(conformer.structure_id, conformer.sampling.conformer_index)
for result in kick.selected:
    shift = result.sampling.displacement
    before = shift.positions_angstrom[shift.atom_ids.index("H-hydroxyl")]
    after = result.positions_angstrom[result.atom_ids.index("H-hydroxyl")]
    print(result.structure_id, shift.mode_index, shift.direction, before, after)
assert scientific.load(config).selected == ionise.selected
```

GOAT verification covers default GFN2-xTB searches of one intact covalent
molecule. ChemRefine tracks the initial optimization, then matches each
conformer independently by element and connectivity. It checks every frame
in `.finalensemble.xyz`, including those removed by the filter. The conformer
index starts at zero. Completing the requested search does not establish a
global energy minimum.

The connectivity check supports H, B, C, N, O, F, Si, P, S, Cl, Br and I.
It treats distances between 0.65 and 1.20 times the sum of the ASE covalent
radii as bonds and distances above 1.30 times that sum as nonbonds, allowing
for rounding. It rejects uncertain contacts, disconnected fragments and
changed connectivity. Equivalent sites also need a unique local match
under the motion limits above. Two snapshots cannot rule out hidden
exchanges or reactions that preserve the inferred graph.

Normal-mode sampling checks the final frequency table and vector rows
against the evaluated geometry before preparing children. It reproduces the
signed displacements and verifies the submitted XYZ, any retries and the
results of both signs on reload. Keep the `attempt*/` directories, including
the other candidates and any `resolution.json`. An incomplete candidate
prevents verification even if a different candidate won.

- `random` keeps both signs of each sampled mode before filtering.
- `minimum` and `ts` keep the parent's structure ID. A promoted child is
  named in `result.sampling.resolved_from`. A parent already at its target
  has no displacement or promotion.
- Use `Freq`, `Opt Freq` or `OptTS Freq` with native evidence for the
  geometry and modes. With GFN2-xTB use an optimization with frequencies.
  Bare xTB `Freq` lacks the required geometry. Frequency steps support
  thermal ranking when the corresponding energy is present. The frequency
  table is retained on reload. The full mode tensor remains in the native output.

## Follow a scan through a saddle and an IRC

This example follows one labeled hydrogen as the H–C–N angle changes.
Use a fresh directory, the one-core shell header from the water example,
ORCA 6.1.1 and a working xTB installation. Save the input as `hcn.xyz`.

```text
3
Properties=species:S:1:pos:R:3:atom_id:S:1
H 0 0 -1.064 H-moving
C 0 0  0.000 C
N 0 0  1.156 N
```

Create `templates/step1.inp` for a relaxed scan. The three indices refer
to the zero-based rows submitted to this step. The two angles are in degrees.

```text
! Opt XTB2
%geom Scan A 0 1 2 = 170, 30, 8 end end
```

For `templates/step2.inp`, refine the highest-energy point and evaluate
the frequencies at the resulting stationary geometry.

```text
! OptTS Freq XTB2
%geom Calc_Hess true end
```

For `templates/step3.inp`, follow the intrinsic reaction coordinate in both
directions. Both branches must converge.

```text
! IRC XTB2
%irc MaxIter 100 end
```

Save this as `path.yaml`, using your ORCA executable.

```yaml
input: ./hcn.xyz
template_dir: ./templates
output_dir: ./path-results
dispatch: local
max_cores: 1
executables: {orca: /path/to/orca}
charge: 0
multiplicity: 1
steps:
  - step: 1
    name: scan
    engine: orca
    sample: {method: max, count: 1}
  - {step: 2, name: saddle, engine: orca}
  - {step: 3, name: follow, engine: orca}
```

`stage.paths` contains one trace per submitted structure. It preserves the
native order even when an energy filter keeps one result or changes its rank.
Use `stage.selected` to see which geometries went to the next step.

```python
from chemrefine import scientific
from chemrefine.config import load_config

config = load_config("path.yaml")
run = scientific.run(config)
scan, search, follow = run.steps
for image in scan.paths[0].points:
    point = image.path_point
    print(point.ordinal, point.coordinate_atom_ids, point.target, point.coordinate)

candidate = search.paths[0].saddle
print(candidate.path_point.imaginary_freqs)
for image in follow.paths[0].points:
    row = image.atom_ids.index("H-moving")
    print(image.path_point.branch, image.positions_angstrom[row], image.energy_hartree)
assert scientific.load(config).steps == run.steps
```

### Reading the evidence

- **Relaxed scans** support one explicit, evenly spaced bond (`B`), angle
  (`A`) or dihedral (`D`) grid. Ordinals start at one. `target` is the requested
  value. `coordinate` is measured from the actual geometry in Å or degrees
  and stored to eight decimal places after the full-precision check.
  Near linearity, the optimizer can impose two bend constraints, so the
  reported angle can differ from the target. A missing interior point or
  an ambiguous jump stops verification.
- **OptTS** returns a saddle candidate. With `Freq`, the final spectrum
  must contain one imaginary mode. The initial Hessian alone cannot
  establish that. `ScanTS` retains the scanned prefix, including a native
  early stop after the maximum, and checks refinement of that maximum.
  Only the refined result goes to the next step. Existing `nms: true`
  workflows keep their normal-mode sampling and promotion rules.
- **IRC** supports a supplied saddle and combined `OptTS Freq IRC` jobs.
  The reader checks the native Hessian, lowest mode, first displacements,
  convergence, trajectories and summary. A two-sided trace runs from the
  backward endpoint through the origin to the forward endpoint. A single
  direction starts at the origin. Ordinals follow the one-based summary.
  The branch names describe mode direction. Identifying the intended
  reactant and product requires a separate check of the endpoints.

### Run a double-ended band

For fixed-end GFN2-xTB bands, use a reactant as the workflow input and
place `product.xyz` beside the template. Use `NEB`, `NEB-CI` or `NEB-TS`
on the keyword line. Let ChemRefine infer the operation.

```text
! XTB2 NEB-CI
%neb
  NEB_End_XYZFile "product.xyz"
  NImages 6
end
```

The two endpoints must have the same charge, multiplicity and element
sequence. **Product row i declares the partner of reactant row i.** Use
matching `atom_id` labels or atom maps to check that assignment explicitly.
Plain XYZ cannot distinguish a user-supplied swap of equivalent atoms.
After an earlier step has reordered or added atoms of the same element,
the verifier requires matching product IDs or complete atom maps in the
actual submitted order. Along a path and in its descendants, imported
formal charges are exposed as `source_formal_charge`. The reaction can
change their distribution even if the net charge stays the same.
The verifier checks both ends, native alignment and the row map between
adjacent images. Use more images when the displacement between them is
too large to establish a unique match.

Six interior images give eight points numbered 0 through 7. The path
coordinate is cumulative Cartesian distance in Å. The native `HEI` or
`CI` designation is available as `image.path_point.marker`. Band energies
come from the final summary at its printed precision. A trajectory header
can contain a previous iteration's energy. A tie at the printed precision
can make `sample: {method: max, count: 1}` select another image. For
`NEB-TS`, inspect `stage.paths[0].points` for the band and
`stage.paths[0].saddle` for the separate refined geometry.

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
and the parent evaluations and results at each boundary. Version 3 adds
fragment occurrences and native ensemble evidence for assembly workflows.
Version 4 records sampling, displacement and promotion evidence on workflows
that use GOAT or normal-mode sampling. Version 5 adds reaction paths.
Keep the native trajectories, Hessians, endpoint files and property JSON
with the run. The opt-in NEB and IRC readers use distinct cache keys so an
ordinary final-frame result cannot be mistaken for a complete trajectory.
The recorded ChemRefine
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

- `scientific.load(config)` is read-only. Keep original inputs, templates,
  guest or solvent files, native outputs including ensemble files, the cache
  and companion record together. After moving a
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
  Standalone frequencies require a supported NMS step. Reactive GOAT, standalone
  xTB, external optimizers, imported Hessians, IDPP-only interpolation and
  multidimensional scans remain outside this profile.
  Other workflows do not automatically inherit these IDs.

## Python reference

::: chemrefine.scientific.inputs.read_frames

::: chemrefine.scientific.inputs.Frame

::: chemrefine.scientific.workflow.run

::: chemrefine.scientific.workflow.load

::: chemrefine.scientific.workflow.Run

::: chemrefine.scientific.workflow.Stage

::: chemrefine.scientific.workflow.Evaluation

::: chemrefine.scientific.assembly.Inventory

::: chemrefine.scientific.assembly.Addition

::: chemrefine.scientific.sampling.Sampling

::: chemrefine.scientific.sampling.Displacement

::: chemrefine.scientific.workflow.ReactionPath

::: chemrefine.scientific.paths.PathPoint

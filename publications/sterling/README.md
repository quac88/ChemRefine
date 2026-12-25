# Sterling Lab workflows for ChemRefine

**150 individual calculations, 15 scientific cases, six publication workflows and one collection.** This independent collection covers four peer-reviewed papers from the [Sterling Lab at UT Dallas](https://labs.utdallas.edu/sterling/publications/) and two clearly marked preprints. It targets the [quac88 ChemRefine fork](https://github.com/quac88/ChemRefine) at version 2.0.0.dev4.

[Browse individual inputs on GitHub](WORKFLOWS.md) · [Download the application and project ZIP](https://github.com/quac88/ChemRefine/archive/refs/heads/sterling-lab.zip) · [Methods and limitations](METHODS.md) · [Numerical checks](VALIDATION.md) · [Data sources and licenses](NOTICE.md)

### Start here

1. Extract the ZIP. Open **publications/sterling/Browse.html** in a current browser. Search by molecule, method, author, ID or DOI. Select **Cases**, **Papers** or **Individual**. A selected download includes a working copy and runner. The full ZIP also includes the project database.
2. To run a single workflow, copy its folder from `workflows/` and open `input.yaml` in ChemRefine Builder. Review the templates, executable paths, CPU/GPU budget and charge/spin before starting. Keep the originals unchanged.
3. For an end-to-end example without ORCA, start with `h3-pyscf`. It uses five small geometries and a CPU. The independent PySCF calculation can be compared with the authors' Q-Chem results.

For a fresh install, use a Python 3.12 virtual environment at the **repository root**. If you already have this version, activate that environment and skip installation. The command below installs the PySCF option as well as the base application. Other engines have their own [requirements](https://github.com/quac88/ChemRefine/blob/3ea4bc7074446673dd7ba177de0e8be61c7785e1/docs/engines/installing.md).

```bash
python -m pip install ".[pyscf]"
cd publications/sterling
python study.py list
python study.py verify
python study.py copy h3-pyscf my-h3
python study.py plan my-h3
```

Only the next `resume` command runs the study. Use the same command after interruption. ChemRefine checks the saved inputs and reuses compatible results.

```bash
python study.py resume my-h3
python study.py report my-h3 --json
```

If you downloaded a subset from **Browse.html**, the extracted folder already contains a study. From that folder, use `python study.py plan workflows`. If needed, set local paths with `python study.py configure workflows --orca /absolute/path/to/orca`. For the remaining examples use the full archive.

### Copy by scientific question or paper

| Group | Workflows to compare | Publication |
| --- | --- | --- |
| `chemrefine` | C1 amines, C2 iron heme, C3 benzophenone, C4 cycloaddition, C5 Pd conformers, C6 chloride hydration and C7 decane training | [Migliaro et al., JCTC 2026](https://doi.org/10.1021/acs.jctc.5c01881) |
| `sulfur` | J1 thiophenol insertion and J2 Doyle–Kirmse rearrangement | [Wang et al., JACS 2026](https://doi.org/10.1021/jacs.6c02960) |
| `cyclopropanation` | J3 styrene cyclopropanation, J4 reductive activation and J5 spirocycle ECD | [Pal et al., JACS 2026](https://doi.org/10.1021/jacs.6c16304) |
| `nickel` | J6 competing routes to an alkyl nickel carbene | [Kvasovs et al., JACS 2025](https://doi.org/10.1021/jacs.4c17586) |
| `hydrogen` | H3 atom transfer, fixed-orbital ionization and energy decomposition | [Fernando and Sterling, arXiv preprint](https://arxiv.org/abs/2609.28711) |
| `lewis` | EDA, Lewis acid barrier decomposition with PyA3EDA | [Weiss and Sterling, ChemRxiv preprint](https://doi.org/10.26434/chemrxiv.15013226/v1) |
| `sterling` | Complete collection. Shared species appear once. | All six |

```bash
python study.py list "thiophenol"
python study.py list --all
python study.py copy J6 nickel-work --orca /absolute/path/to/orca
python study.py plan nickel-work --only j6-mecn
python study.py copy sulfur sulfur-work
python study.py copy sterling complete-library
```

Each copy needs a new directory. Configure ORCA with `--orca` or Q-Chem with `--qchem` at copy time. The default placeholders are portable. A successful validation can still warn about a missing executable. The original `uma-s-1` model requires access to its weights. If the installed backend requires another model, supply its supported checkpoint name with `--uma`. The study records that choice.

A unified workflow is a set of independent, pinned pipelines plus an analysis recipe. Shared species are reused by ID. Every member has its own working folder, configuration and cache. `plan` performs dry runs. `resume` runs the selected members sequentially, stopping on the first failed pipeline. No selection means **all** members, including controls and alternative protocols. A full collection run can be very expensive. In particular, C7 contains a 470-conformer DFT preparation. Use repeated `--only` options for a subset.

```bash
python study.py resume nickel-work --only j6-mecn --maxcores 4
python study.py report nickel-work --json > nickel-comparison.json
```

`report` reads existing outputs only. It preserves missing terms and marks modified inputs. Differences use calculated minus reference in the same units. Raw step energies are in hartree. `--strict` returns a nonzero exit code when required observations are absent. Inspect all saddle modes, spin solutions and reaction references before interpreting a number. See [METHODS.md](METHODS.md) for data preparation, the spin projection, trajectory and spectra commands, and the manual Q-Chem checks.

### Add the workflows to Projects

The `project/` directory is an immutable ChemRefine transfer bundle. Inspect it offline and compare its root with this version. The installation command creates the local project if needed and imports exactly the reviewed records. Importing the same release twice preserves the original revisions.

```bash
chemrefine team inspect project
python study.py install --approve 2ab4e2723acda86eda57dfc091b01f48359e76798816441a9bfd737d69cfc8cd
chemrefine team search sterling-lab unified
chemrefine team search sterling-lab "thiophenol" --kind workflow
python study.py copy J1 thiophenol-copy --project sterling-lab
chemrefine team graph sterling-lab 2ab4e2723acda86eda57dfc091b01f48359e76798816441a9bfd737d69cfc8cd
```

Open **Projects → Local projects → sterling-lab** on that host. The individual calculations are workflow records. The 22 unified definitions are JSON artifacts with ordered links to their exact inputs, so the existing database can store and transfer them without a schema migration. Select a workflow and copy its full revision to check it out with `chemrefine team prepare checkout sterling-lab REVISION new-folder`. The `--project` copy command reads and verifies the exact revisions from the database. Add `--remote` to read a configured team project. The [project service](https://github.com/quac88/ChemRefine/blob/3ea4bc7074446673dd7ba177de0e8be61c7785e1/docs/running/team.md) also supports a configured team coordinator. Use `--remote` only when you intend to upload to that service. Team publication has its own audience review. The public GitHub download works independently of team accounts.

### Provenance

The article authors created the underlying scientific protocols. These portable reconstructions and method checks were prepared independently. The public dataset contains no credentials, original private job paths, licensed solver binaries, model weights or previously run production trees. Supplied ACS research data carry **CC BY-NC 4.0**. The code and external examples have separate terms. Read [NOTICE.md](NOTICE.md) before redistribution or commercial use.

Release 1.0.0 · 198 project records · 150 workflows · 401 configured steps · 111 numerical comparisons.

`2ab4e2723acda86eda57dfc091b01f48359e76798816441a9bfd737d69cfc8cd`

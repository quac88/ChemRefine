# Prepare a study on the desktop

Start from **Home** in ChemRefine Desktop. You can inspect examples, prepare
structures, map a workflow and read saved results offline. Opening a project or
creating a study does not run a calculation.

## Choose a goal

1. Select a scientific objective. **Home** shows the roles involved and an
   example where one is available. Select a role to see the records it needs,
   its units and its outputs.
2. Choose **Prepare molecule** for a single-point energy, geometry optimization
   or conformer screen. For more specialized tasks, explore a library example
   or the role catalog. A goal can involve software that needs a separate
   installation or license.
3. To inspect an existing study choose **Open workflow…** and open its YAML.
   **Recent jobs** reads this device's saved receipts. Its display can lag a
   scheduler. Use [Jobs](desktop-tools.md) to reconnect to a known run.

## Edit a molecule

Choose **Molecules → Load water** for a small example. For your own input use
**File**, **SMILES** or **Paste XYZ**. The import accepts UTF-8 XYZ, extended XYZ,
MOL and SDF files up to 4 MiB. The editor supports isolated molecules with at
most 1,500 atoms per frame, 500 frames and 25,000 atoms in total. Use your
original data in Builder for periodic systems.

- SMILES generates a three-dimensional starting geometry with explicit
  hydrogens. A two-dimensional MOL or SDF drawing is embedded before editing.
  Three-dimensional MOL and SDF records retain their supplied coordinates
  and can gain hydrogen atoms. Check the count and geometry before use.
- Drag to rotate. Use **Labels**, **+**, **−** and **Fit** to inspect crowded
  regions. Display bonds are distance-based guides. Select atoms in sequence
  in the view or the table to measure a distance, angle or signed dihedral.
  Coordinates and distances are in ångströms. Angles are in degrees.
- Change a symbol or coordinate in the table. An added atom starts near the
  last selected atom. Edit its position before use. **Undo edit** restores
  the previous edit in the current frame. Moving to another frame resets undo.
- Set the total charge and multiplicity. Where absent, the editor suggests
  the lowest multiplicity consistent with electron parity. Determine the
  physical state independently. Check any new geometry and all frames for
  clashes and the appropriate electronic state.
- **Play frames** steps through the imported coordinates. Select **Use all
  frames** only when every frame has the same atom order, charge and spin.

Choose an existing **Save in** folder or leave it blank for your home folder.
**Export XYZ…** creates a uniquely named file. **Create and open in Builder**
requires a new study folder. Both write plain XYZ with the elements, coordinates,
charge and multiplicity. Preserve the original file for atom identities,
bond orders, masses, isotope labels and other annotations.

## Inspect the workflow map

Open **Builder → Workflow map**. Node numbers show workflow order. Arrows
represent actual record links. Separate nodes may have no shared record.
Select a node to inspect inputs, outputs and current status. Drag a source to
a later compatible role or choose **Connect from here**, then the destination.
Choose the record and **Connect record**. **Disconnect** clears dependent
review evidence. **Undo** reverses the latest role edit if the draft still
matches. **Configure** returns to the selected role in Builder.

Choose **Check plan** and resolve any missing inputs. A valid record handoff
does not establish that the software, license or compute is available. Some
roles describe external work or local review. Review **Apply to steps** before
saving. Generated studies start with local CPU dispatch, four cores and no
GPU. Configure software paths and target settings for your own environment.
See the [connection guide](compute.md) for other targets.

## Execute only trusted inputs

The native Builder shows a review before starting a saved workflow. The
review covers the action, selected target, budgets, YAML, seed inputs,
declared option files, templates and scheduler headers. The approval expires
after five minutes and is single use. A change to a reviewed input requires
a fresh review. An embedded credential warning asks you to remove the value
before proceeding.

This check cannot find every secret or validate imported scripts, programs or
dynamically loaded files. Check their provenance before execution. Keep the
study private and stable while the worker runs. For a remote or cloud workflow
use that target's own transfer and cost review. If an acknowledgement is lost,
inspect existing job records before considering any new run.

## Compare results

In **Results**, archive a completed study or select an archived revision.
Select a step and an observation. Use **Pin structure**, then choose another
observation, step or revision. The pin stays in memory for the desktop session.
**Unpin** clears it. Select **Copy to Molecules** to reuse an isolated geometry
without modifying the archived result.

The energy selector switches between electronic energy, Gibbs energy,
enthalpy and energy with zero-point correction when recorded. Absolute
energies use Hartree. Relative energies use kcal/mol or kJ/mol and subtract
the lowest included value in the selected series. The comparison reads
**current minus pinned** in the selected units.

- The curve preserves missing points. Carried values, explicit failures,
  nonconverged rows and incompatible compositions are omitted. Missing
  convergence metadata still requires review.
- The difference requires matching element and isotope counts, cell, periodic
  axes, charge, multiplicity, software, operation, method fields and step
  fingerprint. Check all method and thermodynamic assumptions yourself.
- A path follows its recorded point indices, including repeated indices.
  The other modes use archive or selection order. Playback is a sequence of
  recorded structures, without physical time interpolation.

See [scientific evidence](catalog-capture.md) for provenance limits and
[project versions](team-gui.md) for sharing or restoring a workflow.

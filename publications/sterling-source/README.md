# Rebuild the Sterling Lab publication project

For ordinary use, start with [the released folder](../sterling/README.md). This directory contains the authoring code. Nothing here contacts a solver, team server or paper repository during a build.

Use the ChemRefine dev4 controller in this branch, Python 3.12, ASE 3.29 and PyYAML 6.0. The two source ZIPs for a paper can be distinguished by their [data file names and checksums](../sterling/NOTICE.md). Place the four original data ZIPs in a fresh folder called `sources`, using those exact names. Also download [the pinned PyA3EDA archive](https://codeload.github.com/sterling-group/PyA3EDA/zip/aec84cd43bfd95618e4640dd431da0c41e66ea51) as `sources/pya_source`. The builder checks each source digest before processing any files. Keep raw archives outside the distribution.

To preserve the exact regenerated geometry variants, reuse the published starting structures. The following commands run at the repository root.

```bash
pack=publications/sterling
cp "$pack/workflows/j6-b-1/seed.xyz" sources/hydride.xyz
cp "$pack/workflows/j6-bts-5-tight/seed.xyz" sources/rotated-ts.xyz
cp -r "$pack/external/PyA3EDA/templates/molecule" sources/eda-inputs
for set in equilibrium nms mixed
do
    cp "$pack/workflows/c7-$set-scratch/seed.xyz" "sources/pilot-$set.xyz"
done
python publications/sterling-source/build.py sources rebuilt
python publications/sterling-source/check_release.py rebuilt --gui
```

The new directory must not exist. Compare the immutable project revision in `rebuilt/project/bundle.json` with the released marker. The optional browser test uses Playwright with Chromium. With Playwright installed, run `node publications/sterling-source/check_browser.mjs rebuilt` from a disposable copy of the checkout. It writes three screenshots and two sample ZIPs in its working directory.

The source of the pilot and reoriented seeds is described in [Methods](../sterling/METHODS.md). When regenerating the 16-frame pilot from ORCA frequency outputs, place them under `sources/decane-smoke/outputs/step1_decane/<id>/step1_<id>.out` for IDs 0 through 15. Recomputing structures, changing numerical libraries or editing templates can change a revision. Assign a new release version to scientific changes. Never replace an existing project revision.

`build.py` constructs workflow documents with the native team API. Each case references an ordered list of workflow revisions and companion resources. The four paper studies and two preprint studies reference their cases. One collection record names all six. The index and browser derive from the same records. Usage instructions and source attributions are stored in the release directory. No permission or billing records are part of the transfer.

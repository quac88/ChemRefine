# Sterling Lab workflow index

Follow a workflow link to its folder. Open `input.yaml` in ChemRefine. Each folder includes its own structures and templates. The [study guide](README.md) covers unified copies and database import.

Project revision `2ab4e2723acda86eda57dfc091b01f48359e76798816441a9bfd737d69cfc8cd`. See [methods and limitations](METHODS.md) and [reuse terms](NOTICE.md).

## Migliaro, Weiss & Sterling · JCTC 2026

[Publication](https://doi.org/10.1021/acs.jctc.5c01881) · [Data or software](https://doi.org/10.1021/acs.jctc.5c01881.s002) · Group `chemrefine`

### C1 · Amine oxidation and reduction

Compare charge-state gaps at matched geometries. Use the eight-molecule panel for the aggregate errors.

Amine redox sheet, rows 3–26. Reduction uses E(neutral) minus E(anion). Compare individual gaps before aggregating absolute errors over eight molecules.

| Workflow | Seed frames | Steps | Method or qualification |
|---|---:|---:|---|
| [Dimethylaniline redox ladder](workflows/c1-dma/) · `c1-dma` | 1 | 8 | Six fixed-geometry energies per retained conformer. Compare oxidation E(+) minus E(0) and reduction E(0) minus E(−) in eV. |
| [Dimethylaniline · DFT only](workflows/c1-dft/) · `c1-dft` | 1 | 3 | CPU-only redox check. Score the anion, neutral and cation on the same input geometry. |
| [Redox panel 1 · Dimethylaniline](workflows/c1-panel-0/) · `c1-panel-0` | 1 | 6 | Rescore the deposited frame 0-0 on both surfaces. Use AutoAux as in the panel archive. |
| [Redox panel 2 · Piperidine](workflows/c1-panel-1/) · `c1-panel-1` | 1 | 6 | Rescore the deposited frame 1-0 on both surfaces. Use AutoAux as in the panel archive. |
| [Redox panel 3 · Pyrrolidinylcyclohexene](workflows/c1-panel-2/) · `c1-panel-2` | 1 | 6 | Rescore the deposited frame 2-0 on both surfaces. Use AutoAux as in the panel archive. |
| [Redox panel 4 · Indole](workflows/c1-panel-3/) · `c1-panel-3` | 1 | 6 | Rescore the deposited frame 3-0 on both surfaces. Use AutoAux as in the panel archive. |
| [Redox panel 5 · Triethylamine](workflows/c1-panel-4/) · `c1-panel-4` | 1 | 6 | Rescore the deposited frame 4-0 on both surfaces. Use AutoAux as in the panel archive. |
| [Redox panel 6 · DBU](workflows/c1-panel-5/) · `c1-panel-5` | 1 | 6 | Rescore the deposited frame 5-0 on both surfaces. Use AutoAux as in the panel archive. |
| [Redox panel 7 · Pyrazole](workflows/c1-panel-6/) · `c1-panel-6` | 1 | 6 | Rescore the deposited frame 6-0 on both surfaces. Use AutoAux as in the panel archive. |
| [Redox panel 8 · N-Benzylideneaniline](workflows/c1-panel-7/) · `c1-panel-7` | 1 | 6 | Rescore the deposited frame 7-0 on both surfaces. Use AutoAux as in the panel archive. |

### C2 · Fe(II) heme spin ladder

At a common quintet geometry compare singlet and triplet energies relative to each method's quintet.

Spin Heme, rows 2–7. The reported gap column uses the opposite sign. Recalculate positive excited-minus-quintet differences from the raw energies.

| Workflow | Seed frames | Steps | Method or qualification |
|---|---:|---:|---|
| [Heme spin gaps after quintet optimization](workflows/c2-heme/) · `c2-heme` | 1 | 7 | Compare each method to its quintet at one geometry. Keep all spin states. |
| [Heme DFT reference](workflows/c2-dft/) · `c2-dft` | 1 | 3 | CPU-only ladder on the final deposited coordinates. Use E(state) minus E(quintet). |

### C3 · Benzophenone photophysics

Retain singlet and triplet energies, TDDFT transitions and oscillator strengths in benzene.

Spin Benzophenone, rows 10–12. The spreadsheet has no unambiguous step 5 singlet energy. Report the new vertical gap without assigning a literature value.

| Workflow | Seed frames | Steps | Method or qualification |
|---|---:|---:|---|
| [Benzophenone vertical gap and UV–visible spectrum](workflows/c3-benzophenone/) · `c3-benzophenone` | 1 | 7 | Uses the ma-def2-TZVPP TDDFT basis stated on S18. Retain absorption energies and oscillator strengths. |
| [Benzophenone TDDFT basis comparison](workflows/c3-td-diffuse/) · `c3-td-diffuse` | 1 | 1 | Uses def2-TZVPPD from the deposited input template as a separate basis check. |

### C4 · Phenyl azide and norbornene cycloaddition

Scan both C–N bonds together and verify that a single imaginary mode changes both distances.

Transition State, rows 2–3. The two archived stationary points differ by 0.92246 kcal/mol in G. The workflow may converge directly to the good saddle.

| Workflow | Seed frames | Steps | Method or qualification |
|---|---:|---:|---|
| [Two-coordinate cycloaddition saddle search](workflows/c4-click/) · `c4-click` | 1 | 4 | Relax the five highest points. Reoptimize and check three candidates. Inspect both C–N distances in the imaginary mode. Final energy follows the manuscript. |
| [Cycloaddition single point from the archive](workflows/c4-si-score/) · `c4-si-score` | 1 | 1 | Preserve the distinct supporting-file CPCM and functional choices for comparison. |
| [Cycloaddition scan · uma-s-1](workflows/c4-uma/) · `c4-uma` | 1 | 1 | Save all points of the simultaneous scan. Verify the selected checkpoint against the publication. |
| [Cycloaddition scan · esen-md-direct-all-omol](workflows/c4-esen/) · `c4-esen` | 1 | 1 | Save all points of the simultaneous scan. Verify the selected checkpoint against the publication. |
| [Cycloaddition scan · medium](workflows/c4-mace-off/) · `c4-mace-off` | 1 | 1 | Save all points of the simultaneous scan. Verify the selected checkpoint against the publication. |
| [Cycloaddition scan · extra_large](workflows/c4-mace-omol/) · `c4-mace-omol` | 1 | 1 | Save all points of the simultaneous scan. Verify the selected checkpoint against the publication. |

### C5 · Pd(PPh3)4 conformer ranking

Follow each conformer ID from GFN2-xTB through ML and DFT. Reuse the fixed ensemble to compare rankings.

Conformer Sampling, block 6. Match frame 0 by identity. The workbook contains six energy blocks and the deposited YAML has five stages. Check the assignment before interpreting the last block.

| Workflow | Seed frames | Steps | Method or qualification |
|---|---:|---:|---|
| [Palladium conformer search and ranking](workflows/c5-pd/) · `c5-pd` | 1 | 5 | Run a fresh GOAT search. The archive uses PBE without an explicit D4 keyword at step 3. |
| [Rerank 15 deposited palladium structures](workflows/c5-fixed/) · `c5-fixed` | 15 | 4 | Uses PBE-D4 from the manuscript. Match the rank of conformer 0 across methods. |
| [Palladium double-hybrid energies](workflows/c5-double-hybrid/) · `c5-double-hybrid` | 15 | 1 | CPU-only single points on the published optimized conformers. Match by ID. |

### C6 · Chloride docking and microsolvation

Check two iodine contacts after DFT refinement. Compare adjacent cluster sizes with an isolated water reference.

Microsolvation, rows 2–33. Each reported increment subtracts one isolated water. The first sign change is at water 8. Later increments need not be positive.

| Workflow | Seed frames | Steps | Method or qualification |
|---|---:|---:|---|
| [Chloride docking and stepwise hydration](workflows/c6-dock/) · `c6-dock` | 1 | 5 | Keep the host neutral during docking. All complexes are anionic. Keep every hydration size and analyze successive free energies. |
| [Hydration series from zero to 30 waters](workflows/c6-shells/) · `c6-shells` | 31 | 1 | All sizes are distinct compositions. Retain every frame. Compare incremental G using c6-water. |
| [Water reference for cluster free energies](workflows/c6-water/) · `c6-water` | 1 | 1 | Use the same thermochemistry convention as the cluster series. |

### C7 · Decane model training and dynamics

Fit six MACE variants, then compare held-out energy and force errors and trajectory distributions.

Table S3. Scratch and MACE-OFF fits use the same seed within a set. The pilots test the machinery. Historical split membership, fitted weights and MD histories are not deposited.

| Workflow | Seed frames | Steps | Method or qualification |
|---|---:|---:|---|
| [Decane equilibrium geometries and normal modes](workflows/c7-prepare/) · `c7-prepare` | 470 | 1 | Retain all optimized modes. Use the preparation command to form the three datasets from these DFT results. |
| [Regenerate the decane ensemble](workflows/c7-goat/) · `c7-goat` | 1 | 1 | Optional fresh stochastic search. Use the deposited ensemble for the shared preparation. |
| [Train MACE from scratch · equilibrium](workflows/c7-equilibrium-scratch/) · `c7-equilibrium-scratch` | 16 | 2 | 16-frame native-xTB pilot. Relabel with DFT before fitting. For production replace with the DFT-derived set and review the update budget. |
| [Fine-tune MACE-OFF · equilibrium](workflows/c7-equilibrium-tune/) · `c7-equilibrium-tune` | 16 | 2 | 16-frame native-xTB pilot. Relabel with DFT before fitting. For production replace with the DFT-derived set and review the update budget. |
| [Train MACE from scratch · nms](workflows/c7-nms-scratch/) · `c7-nms-scratch` | 16 | 2 | 16-frame native-xTB pilot. Relabel with DFT before fitting. For production replace with the DFT-derived set and review the update budget. |
| [Fine-tune MACE-OFF · nms](workflows/c7-nms-tune/) · `c7-nms-tune` | 16 | 2 | 16-frame native-xTB pilot. Relabel with DFT before fitting. For production replace with the DFT-derived set and review the update budget. |
| [CPU check · decane to MACE](workflows/c7-quick/) · `c7-quick` | 16 | 2 | CPU check with xTB labels and one epoch. Verify the model handoff only. |
| [Train MACE from scratch · mixed](workflows/c7-mixed-scratch/) · `c7-mixed-scratch` | 16 | 2 | 16-frame native-xTB pilot. Relabel with DFT before fitting. For production replace with the DFT-derived set and review the update budget. |
| [Fine-tune MACE-OFF · mixed](workflows/c7-mixed-tune/) · `c7-mixed-tune` | 16 | 2 | 16-frame native-xTB pilot. Relabel with DFT before fitting. For production replace with the DFT-derived set and review the update budget. |

## Wang et al. · JACS 2026

[Publication](https://doi.org/10.1021/jacs.6c02960) · [Data or software](https://doi.org/10.1021/jacs.6c02960.s001) · Group `sulfur`

### J1 · Thiophenol insertion at an iron carbene

Compare open-shell H transfer with polar addition. Preserve the crossing geometry as an electronic diagnostic.

Wang SI, rows 29, 36 and 37. The 19.7 kcal/mol comparison uses polar conformer B. Keep the 19.6 kcal/mol conformer distinct. Check spin expectation values before projection.

| Workflow | Seed frames | Steps | Method or qualification |
|---|---:|---:|---|
| [Me carbene, broken-symmetry singlet](workflows/j1-carbene-me/) · `j1-carbene-me` | 1 | 3 | Verify zero imaginary modes. Use both spin expectations for Yamaguchi projection at the singlet geometry. |
| [Thiophenol](workflows/j1-phsh/) · `j1-phsh` | 1 | 2 | Verify zero imaginary modes. |
| [Hydrogen transfer saddle](workflows/j1-hat/) · `j1-hat` | 1 | 3 | Check one imaginary mode against the reaction coordinate. Use both spin expectations for Yamaguchi projection at the singlet geometry. |
| [Triplet radical pair](workflows/j1-pair/) · `j1-pair` | 1 | 2 | Verify zero imaginary modes. |
| [Radical rebound saddle](workflows/j1-rebound/) · `j1-rebound` | 1 | 2 | Check one imaginary mode against the reaction coordinate. |
| [Doublet hydrogenated carbene fragment](workflows/j1-br-h/) · `j1-br-h` | 1 | 2 | Verify zero imaginary modes. |
| [Phenylthiyl radical](workflows/j1-thiyl/) · `j1-thiyl` | 1 | 2 | Verify zero imaginary modes. |
| [Pyridylalkyl radical](workflows/j1-pyridyl/) · `j1-pyridyl` | 1 | 2 | Verify zero imaginary modes. |
| [Quintet 5P1 porphyrin](workflows/j1-heme/) · `j1-heme` | 1 | 2 | Verify zero imaginary modes. |
| [Insertion product](workflows/j1-sulfide/) · `j1-sulfide` | 1 | 2 | Verify zero imaginary modes. |
| [Polar addition saddle A](workflows/j1-polar/) · `j1-polar` | 1 | 2 | Check one imaginary mode against the reaction coordinate. |
| [Polar addition saddle B](workflows/j1-polar-b/) · `j1-polar-b` | 1 | 2 | Check one imaginary mode against the reaction coordinate. |
| [Polar addition saddle C](workflows/j1-polar-c/) · `j1-polar-c` | 1 | 2 | Check one imaginary mode against the reaction coordinate. |
| [Polar adduct](workflows/j1-adduct/) · `j1-adduct` | 1 | 2 | Verify zero imaginary modes. |
| [N–H zwitterion](workflows/j1-ylide-nh/) · `j1-ylide-nh` | 1 | 2 | Verify zero imaginary modes. |
| [S–H zwitterion](workflows/j1-ylide-sh/) · `j1-ylide-sh` | 1 | 2 | Verify zero imaginary modes. |
| [Dissociation crossing check](workflows/j1-crossing/) · `j1-crossing` | 1 | 2 | Evaluate two energies at a deposited crossing. A new crossing optimization and a thermal barrier require separate treatment. |

### J2 · Doyle–Kirmse rearrangement

Compare allyl sulfide addition for H and Me. Reference each [2,3] rearrangement to its own ylide.

Wang SI, K43, K46, K65 and K68. Use the individual reaction columns. The H shift is 13.331 in the workbook and 13.4 in the article.

| Workflow | Seed frames | Steps | Method or qualification |
|---|---:|---:|---|
| [Me carbene, broken-symmetry singlet](workflows/j1-carbene-me/) · `j1-carbene-me` | 1 | 3 | Verify zero imaginary modes. Use both spin expectations for Yamaguchi projection at the singlet geometry. |
| [Quintet 5P1 porphyrin](workflows/j1-heme/) · `j1-heme` | 1 | 2 | Verify zero imaginary modes. |
| [Allyl phenyl sulfide](workflows/j2-allyl/) · `j2-allyl` | 1 | 2 | Verify zero imaginary modes. |
| [H carbene, broken-symmetry singlet](workflows/j2-carbene-h/) · `j2-carbene-h` | 1 | 3 | Verify zero imaginary modes. Use both spin expectations for Yamaguchi projection at the singlet geometry. |
| [Me sulfide addition saddle](workflows/j2-attack-me/) · `j2-attack-me` | 1 | 2 | Check one imaginary mode against the reaction coordinate. |
| [H sulfide addition saddle](workflows/j2-attack-h/) · `j2-attack-h` | 1 | 2 | Check one imaginary mode against the reaction coordinate. |
| [Me sulfide adduct](workflows/j2-adduct-me/) · `j2-adduct-me` | 1 | 2 | Verify zero imaginary modes. |
| [H sulfide adduct](workflows/j2-adduct-h/) · `j2-adduct-h` | 1 | 2 | Verify zero imaginary modes. |
| [Me sulfonium ylide](workflows/j2-ylide-me/) · `j2-ylide-me` | 1 | 2 | Verify zero imaginary modes. |
| [H sulfonium ylide](workflows/j2-ylide-h/) · `j2-ylide-h` | 1 | 2 | Verify zero imaginary modes. |
| [Me rearrangement saddle](workflows/j2-shift-me/) · `j2-shift-me` | 1 | 2 | Check one imaginary mode against the reaction coordinate. |
| [H rearrangement saddle](workflows/j2-shift-h/) · `j2-shift-h` | 1 | 2 | Check one imaginary mode against the reaction coordinate. |
| [Me rearrangement product](workflows/j2-product-me/) · `j2-product-me` | 1 | 2 | Verify zero imaginary modes. |
| [H rearrangement product](workflows/j2-product-h/) · `j2-product-h` | 1 | 2 | Verify zero imaginary modes. |

## Pal et al. · JACS 2026

[Publication](https://doi.org/10.1021/jacs.6c16304) · [Data or software](https://doi.org/10.1021/jacs.6c16304.s001) · Group `cyclopropanation`

### J3 · Styrene cyclopropanation

Compare radical addition, rebound and concerted paths. Verify spin stability and the reaction coordinate.

Pal Fig. 5B and SI pp. S49–50. Energies use one common open-shell reference. Restricted carbene and concerted solutions are unstable controls.

| Workflow | Seed frames | Steps | Method or qualification |
|---|---:|---:|---|
| [Transfer · carbene](workflows/j3-carbene/) · `j3-carbene` | 1 | 4 | Check for a minimum. Compare table and prose basis choices separately. Confirm broken symmetry using spin and orbital overlap. |
| [Transfer · carbene css](workflows/j3-carbene-css/) · `j3-carbene-css` | 1 | 4 | Check for a minimum. Compare table and prose basis choices separately. Restricted solution reported unstable. Use as a control only. |
| [Transfer · carbene t](workflows/j3-carbene-t/) · `j3-carbene-t` | 1 | 3 | Check for a minimum. Compare table and prose basis choices separately. |
| [Transfer · carbene q](workflows/j3-carbene-q/) · `j3-carbene-q` | 1 | 3 | Check for a minimum. Compare table and prose basis choices separately. |
| [Transfer · styrene](workflows/j3-styrene/) · `j3-styrene` | 1 | 2 | Check for a minimum. |
| [Transfer · concert](workflows/j3-concert/) · `j3-concert` | 1 | 4 | Check saddle displacement and endpoints. Compare table and prose basis choices separately. Restricted solution reported unstable. Use as a control only. |
| [Transfer · addition](workflows/j3-addition/) · `j3-addition` | 1 | 4 | Check saddle displacement and endpoints. Compare table and prose basis choices separately. Confirm broken symmetry using spin and orbital overlap. |
| [Transfer · addition t](workflows/j3-addition-t/) · `j3-addition-t` | 1 | 3 | Check saddle displacement and endpoints. Compare table and prose basis choices separately. |
| [Transfer · radical](workflows/j3-radical/) · `j3-radical` | 1 | 4 | Check for a minimum. Compare table and prose basis choices separately. Confirm broken symmetry using spin and orbital overlap. |
| [Transfer · radical t](workflows/j3-radical-t/) · `j3-radical-t` | 1 | 3 | Check for a minimum. Compare table and prose basis choices separately. |
| [Transfer · radical t b3](workflows/j3-radical-t-b3/) · `j3-radical-t-b3` | 1 | 3 | Check for a minimum. Compare table and prose basis choices separately. |
| [Transfer · rebound](workflows/j3-rebound/) · `j3-rebound` | 1 | 4 | Check saddle displacement and endpoints. Compare table and prose basis choices separately. Confirm broken symmetry using spin and orbital overlap. |
| [Transfer · rebound t](workflows/j3-rebound-t/) · `j3-rebound-t` | 1 | 3 | Check saddle displacement and endpoints. Compare table and prose basis choices separately. |
| [Transfer · cis](workflows/j3-cis/) · `j3-cis` | 1 | 2 | Check for a minimum. |
| [Transfer · trans](workflows/j3-trans/) · `j3-trans` | 1 | 2 | Check for a minimum. |
| [Search the styrene addition intermediate](workflows/j3-radical-goat/) · `j3-radical-goat` | 1 | 2 | The five-structure cap is a practical screening choice. Verify connectivity after xTB. |

### J4 · Reductive activation of a gem-dibromide

Separate XAT and radical capture barriers, Fe reduction potentials and the model SET estimate.

Pal Fig. 7 and pp. S49–53. The reduction offset is 4.44 + 0.241 V. Check the tabulated sextet capture saddle separately from the article's 5.2 kcal/mol estimate.

| Workflow | Seed frames | Steps | Method or qualification |
|---|---:|---:|---|
| [Activation · dibromide](workflows/j4-dibromide/) · `j4-dibromide` | 1 | 2 | Check for a minimum. |
| [Activation · radical](workflows/j4-radical/) · `j4-radical` | 1 | 2 | Check for a minimum. |
| [Activation · anion](workflows/j4-anion/) · `j4-anion` | 1 | 2 | Check for a minimum. |
| [Activation · xat](workflows/j4-xat/) · `j4-xat` | 1 | 3 | Check saddle displacement and endpoints. Compare table and prose basis choices separately. |
| [Activation · xat t](workflows/j4-xat-t/) · `j4-xat-t` | 1 | 3 | Check saddle displacement and endpoints. Compare table and prose basis choices separately. |
| [Activation · capture](workflows/j4-capture/) · `j4-capture` | 1 | 3 | Check saddle displacement and endpoints. Compare table and prose basis choices separately. |
| [Activation · heme 1](workflows/j4-heme-1/) · `j4-heme-1` | 1 | 4 | Check for a minimum. Compare table and prose basis choices separately. |
| [Activation · heme 3](workflows/j4-heme-3/) · `j4-heme-3` | 1 | 3 | Check for a minimum. Compare table and prose basis choices separately. |
| [Activation · heme 5](workflows/j4-heme-5/) · `j4-heme-5` | 1 | 3 | Check for a minimum. Compare table and prose basis choices separately. |
| [Activation · bromide 1](workflows/j4-bromide-1/) · `j4-bromide-1` | 1 | 4 | Check for a minimum. Compare table and prose basis choices separately. |
| [Activation · bromide 3](workflows/j4-bromide-3/) · `j4-bromide-3` | 1 | 3 | Check for a minimum. Compare table and prose basis choices separately. |
| [Activation · bromide 5](workflows/j4-bromide-5/) · `j4-bromide-5` | 1 | 3 | Check for a minimum. Compare table and prose basis choices separately. |
| [Activation · alkyl 1](workflows/j4-alkyl-1/) · `j4-alkyl-1` | 1 | 4 | Check for a minimum. Compare table and prose basis choices separately. |
| [Activation · alkyl 3](workflows/j4-alkyl-3/) · `j4-alkyl-3` | 1 | 3 | Check for a minimum. Compare table and prose basis choices separately. |
| [Activation · alkyl 5](workflows/j4-alkyl-5/) · `j4-alkyl-5` | 1 | 3 | Check for a minimum. Compare table and prose basis choices separately. |
| [Activation · heme iii 2](workflows/j4-heme-iii-2/) · `j4-heme-iii-2` | 1 | 3 | Check for a minimum. Compare table and prose basis choices separately. |
| [Activation · heme iii 4](workflows/j4-heme-iii-4/) · `j4-heme-iii-4` | 1 | 3 | Check for a minimum. Compare table and prose basis choices separately. |
| [Activation · heme iii 6](workflows/j4-heme-iii-6/) · `j4-heme-iii-6` | 1 | 3 | Check for a minimum. Compare table and prose basis choices separately. |
| [Activation · bromide iii 2](workflows/j4-bromide-iii-2/) · `j4-bromide-iii-2` | 1 | 3 | Check for a minimum. Compare table and prose basis choices separately. The deposited filename says singlet. The table and odd electron count require the doublet. |
| [Activation · bromide iii 4](workflows/j4-bromide-iii-4/) · `j4-bromide-iii-4` | 1 | 3 | Check for a minimum. Compare table and prose basis choices separately. |
| [Activation · bromide iii 6](workflows/j4-bromide-iii-6/) · `j4-bromide-iii-6` | 1 | 3 | Check for a minimum. Compare table and prose basis choices separately. |
| [Activation · alkyl iii 2](workflows/j4-alkyl-iii-2/) · `j4-alkyl-iii-2` | 1 | 3 | Check for a minimum. Compare table and prose basis choices separately. |
| [Activation · alkyl iii 4](workflows/j4-alkyl-iii-4/) · `j4-alkyl-iii-4` | 1 | 3 | Check for a minimum. Compare table and prose basis choices separately. |
| [Activation · alkyl iii 6](workflows/j4-alkyl-iii-6/) · `j4-alkyl-iii-6` | 1 | 3 | Check for a minimum. Compare table and prose basis choices separately. |
| [Capture crossing · sextet to quartet](workflows/j4-cross-4/) · `j4-cross-4` | 1 | 2 | Check the two spin surfaces at the archived crossing geometry. |
| [Capture crossing · sextet to doublet](workflows/j4-cross-2/) · `j4-cross-2` | 1 | 2 | Check the two spin surfaces at the archived crossing geometry. |
| [Bromine atom](workflows/j4-br/) · `j4-br` | 1 | 2 | Atomic electronic reference. Use the atomic thermal correction for free-energy cycles. |
| [Bromide ion](workflows/j4-bromide/) · `j4-bromide` | 1 | 2 | Atomic electronic reference. Use the atomic thermal correction for free-energy cycles. |

### J5 · Spirocycle 3r circular dichroism

Calculate signed rotatory strengths for 3r and its mirror. Compare shifted, broadened bands with Fig. S8.

Pal Fig. S8 and p. S49. Compare signed spectra for the two enantiomers after a −0.40 eV shift and 0.20 eV Gaussian FWHM. No digitized experimental curve was supplied.

| Workflow | Seed frames | Steps | Method or qualification |
|---|---:|---:|---|
| [Spirocycle 3r ECD](workflows/j5-3r/) · `j5-3r` | 1 | 3 | S49 prints r2scan-2c. This runnable version assumes r2SCAN-3c. Apply a −0.40 eV shift and 0.20 eV Gaussian FWHM. |
| [3r mirror control](workflows/j5-mirror/) · `j5-mirror` | 1 | 3 | S49 prints r2scan-2c. This runnable version assumes r2SCAN-3c. Apply a −0.40 eV shift and 0.20 eV Gaussian FWHM. |

## Kvasovs et al. · JACS 2025

[Publication](https://doi.org/10.1021/jacs.4c17586) · [Data or software](https://doi.org/10.1021/jacs.4c17586.s002) · Group `nickel`

### J6 · Branched nickel hydroalkylation

Reconstruct both sequences to C-1 and compare their turnover-limiting barriers from B-1.

Kvasovs SI pp. S82–S86. Both routes start at B-1. Include displaced MeCN, keep N2 at 1 atm and use 1 M for the other species.

| Workflow | Seed frames | Steps | Method or qualification |
|---|---:|---:|---|
| [Nickel cycle · AAR](workflows/j6-aar/) · `j6-aar` | 1 | 2 | Reoptimize the deposited structure. Apply the 298.15 K, 1 M correction. |
| [Nickel cycle · B*-2](workflows/j6-bts-2/) · `j6-bts-2` | 1 | 2 | Verify the saddle mode. Apply the 298.15 K, 1 M correction. |
| [Nickel cycle · B*-4](workflows/j6-bts-4/) · `j6-bts-4` | 1 | 2 | Verify the saddle mode. Apply the 298.15 K, 1 M correction. |
| [Nickel cycle · B*-5](workflows/j6-bts-5/) · `j6-bts-5` | 1 | 2 | Verify the saddle mode. Apply the 298.15 K, 1 M correction. |
| [Nickel cycle · B*-7](workflows/j6-bts-7/) · `j6-bts-7` | 1 | 2 | Verify the saddle mode. Apply the 298.15 K, 1 M correction. |
| [Nickel cycle · B-1](workflows/j6-b-1/) · `j6-b-1` | 1 | 2 | Use tighter convergence to resolve both methyl rotors. Apply the 298.15 K, 1 M correction. |
| [Nickel cycle · B-2](workflows/j6-b-2/) · `j6-b-2` | 1 | 2 | Reoptimize the deposited structure. Apply the 298.15 K, 1 M correction. |
| [Nickel cycle · B-3+](workflows/j6-b-3-plus/) · `j6-b-3-plus` | 1 | 2 | Reoptimize the deposited structure. Apply the 298.15 K, 1 M correction. |
| [Nickel cycle · B-3](workflows/j6-b-3/) · `j6-b-3` | 1 | 2 | Reoptimize the deposited structure. Apply the 298.15 K, 1 M correction. |
| [Nickel cycle · B-4](workflows/j6-b-4/) · `j6-b-4` | 1 | 2 | Reoptimize the deposited structure. Apply the 298.15 K, 1 M correction. |
| [Nickel cycle · B-5](workflows/j6-b-5/) · `j6-b-5` | 1 | 2 | Reoptimize the deposited structure. Apply the 298.15 K, 1 M correction. |
| [Nickel cycle · B-6](workflows/j6-b-6/) · `j6-b-6` | 1 | 2 | Reoptimize the deposited structure. Apply the 298.15 K, 1 M correction. |
| [Nickel cycle · B-7](workflows/j6-b-7/) · `j6-b-7` | 1 | 2 | Reoptimize the deposited structure. Apply the 298.15 K, 1 M correction. |
| [Nickel cycle · B-8](workflows/j6-b-8/) · `j6-b-8` | 1 | 2 | Reoptimize the deposited structure. Apply the 298.15 K, 1 M correction. |
| [Nickel cycle · C-1](workflows/j6-c-1/) · `j6-c-1` | 1 | 2 | Reoptimize the deposited structure. Apply the 298.15 K, 1 M correction. |
| [Nickel cycle · D*-1](workflows/j6-dts-1/) · `j6-dts-1` | 1 | 2 | Verify the saddle mode. Apply the 298.15 K, 1 M correction. |
| [Nickel cycle · D-1](workflows/j6-d-1/) · `j6-d-1` | 1 | 2 | Reoptimize the deposited structure. Apply the 298.15 K, 1 M correction. |
| [Nickel cycle · D-2](workflows/j6-d-2/) · `j6-d-2` | 1 | 2 | Reoptimize the deposited structure. Apply the 298.15 K, 1 M correction. |
| [Nickel cycle · MDA](workflows/j6-mda/) · `j6-mda` | 1 | 2 | Reoptimize the deposited structure. Apply the 298.15 K, 1 M correction. |
| [Nickel cycle · MeCN](workflows/j6-mecn/) · `j6-mecn` | 1 | 2 | Reoptimize the deposited structure. Apply the 298.15 K, 1 M correction. |
| [Nickel cycle · N2](workflows/j6-n2/) · `j6-n2` | 1 | 3 | Reoptimize the deposited structure. Compare SMD and gas single points. Use the 1 atm gas reference in cycles. |
| [Nickel cycle · TFE-](workflows/j6-tfe-anion/) · `j6-tfe-anion` | 1 | 2 | Reoptimize the deposited structure. Apply the 298.15 K, 1 M correction. |
| [Nickel cycle · TFE](workflows/j6-tfe/) · `j6-tfe` | 1 | 2 | Reoptimize the deposited structure. Apply the 298.15 K, 1 M correction. |
| [Nickel cycle · propene](workflows/j6-propene/) · `j6-propene` | 1 | 2 | Reoptimize the deposited structure. Apply the 298.15 K, 1 M correction. |
| [Carbene-first saddle · tighter geometry](workflows/j6-bts-5-tight/) · `j6-bts-5-tight` | 1 | 2 | Test sensitivity to a low-frequency rotor with an alternate starting torsion, tighter optimization and a finer integration grid. |
| [Nickel conformer search · B-4](workflows/j6-screen/) · `j6-screen` | 1 | 4 | Flexible-species template. Retain five after the PBE screen. Inspect convergence before reuse. |

## Fernando & Sterling · arXiv preprint 2026

[Publication](https://doi.org/10.48550/arXiv.2609.28711) · [Data or software](https://doi.org/10.48550/arXiv.2609.28711) · Group `hydrogen`

### H3 · Collinear H2 + H atom transfer

Compare neutral doublet surfaces and ionized fixed-orbital profiles. Check correlated energies directly.

Fernando and Sterling SI p. S-5. Barriers reference H + H2 at 100 Å. Check total correlated energies. An SCF energy alone is insufficient for CASSCF or CCSDT.

| Workflow | Seed frames | Steps | Method or qualification |
|---|---:|---:|---|
| [Doublet CASSCF and both fixed-orbital cations](workflows/h3-pyscf/) · `h3-pyscf` | 5 | 1 | PySCF ROHF reference and CASSCF(3,3). Singlet and triplet H3+ CASCI(2,3) share each neutral orbital set. Read pino.json. |
| [Doublet surface · CASSCF(3,3)](workflows/h3-cas/) · `h3-cas` | 5 | 1 | Use the method-specific final energy in the raw output. The generic Q-Chem energy may be the SCF reference. Refine both the asymptote and saddle. |
| [Doublet surface · wB97M-V](workflows/h3-dft/) · `h3-dft` | 5 | 1 | Use the method-specific final energy in the raw output. The generic Q-Chem energy may be the SCF reference. Refine both the asymptote and saddle. |
| [Doublet surface · CCSDT](workflows/h3-ccsdt/) · `h3-ccsdt` | 5 | 1 | Use the method-specific final energy in the raw output. The generic Q-Chem energy may be the SCF reference. Refine both the asymptote and saddle. |
| [PINO ionization · singlet](workflows/h3-pino-singlet/) · `h3-pino-singlet` | 5 | 1 | Keep both linked jobs together. Audit the read orbitals and extract neutral and ionic energies separately from Q-Chem. |
| [PINO ionization · triplet](workflows/h3-pino-triplet/) · `h3-pino-triplet` | 5 | 1 | Keep both linked jobs together. Audit the read orbitals and extract neutral and ionic energies separately from Q-Chem. |

## Weiss & Sterling · ChemRxiv preprint 2026

[Publication](https://doi.org/10.26434/chemrxiv.15013226/v1) · [Data or software](https://doi.org/10.5281/zenodo.22738497) · Group `lewis`

### EDA · Lewis acid–carbonyl catalysis

Use the BF3 Diels–Alder teaching example to prepare Q-Chem inputs. Complete the fragment decomposition with PyA3EDA.

The BF3 example uses independently rebuilt starting structures. Verify the DFT stationary points before interpreting the barrier decomposition.

| Workflow | Seed frames | Steps | Method or qualification |
|---|---:|---:|---|
| [BF3 example · bf3](workflows/eda-bf3/) · `eda-bf3` | 1 | 3 | New Diels–Alder seed. Verify the Q-Chem stationary point and use PyA3EDA for the fragment decomposition. |
| [BF3 example · buta13diene](workflows/eda-buta13diene/) · `eda-buta13diene` | 1 | 3 | New Diels–Alder seed. Verify the Q-Chem stationary point and use PyA3EDA for the fragment decomposition. |
| [BF3 example · cyclohex3ene1carbaldehyde](workflows/eda-cyclohex3ene1carbaldehyde/) · `eda-cyclohex3ene1carbaldehyde` | 1 | 3 | New Diels–Alder seed. Verify the Q-Chem stationary point and use PyA3EDA for the fragment decomposition. |
| [BF3 example · postTS_bf3-cyclohex3ene1carbaldehyde](workflows/eda-postts-bf3-cyclohex3ene1carbaldehyde/) · `eda-postts-bf3-cyclohex3ene1carbaldehyde` | 1 | 3 | New Diels–Alder seed. Verify the Q-Chem stationary point and use PyA3EDA for the fragment decomposition. |
| [BF3 example · preTS_bf3-prop2enal](workflows/eda-prets-bf3-prop2enal/) · `eda-prets-bf3-prop2enal` | 1 | 3 | New Diels–Alder seed. Verify the Q-Chem stationary point and use PyA3EDA for the fragment decomposition. |
| [BF3 example · prop2enal](workflows/eda-prop2enal/) · `eda-prop2enal` | 1 | 3 | New Diels–Alder seed. Verify the Q-Chem stationary point and use PyA3EDA for the fragment decomposition. |
| [BF3 example · ts_bf3-tscomplex](workflows/eda-ts-bf3-tscomplex/) · `eda-ts-bf3-tscomplex` | 1 | 3 | New Diels–Alder seed. Verify the Q-Chem stationary point and use PyA3EDA for the fragment decomposition. |
| [BF3 example · tscomplex](workflows/eda-tscomplex/) · `eda-tscomplex` | 1 | 3 | New Diels–Alder seed. Verify the Q-Chem stationary point and use PyA3EDA for the fragment decomposition. |

# Two archived runs, read as scientific records

[Phase 1](README.md) · [Record directory](records.md) · [PROMap example](promap.md#worked-example--methyl-chloride-and-fluoride)

The numbers below were read from the fork's existing recordings. Labels such as **water-A** and **scan-6** illustrate the proposed references. The recordings do not already implement this design. Only the indicated components are shown.

## 1. Two valid force arrays and one invalid training row

The [water input](../../tests/data/e2e/cases/mlip_train/waters.xyz) contains two neutral singlet water geometries in O, H, H order. The [labeling step](../../tests/data/e2e/cases/mlip_train/input.yaml#L13-L31) uses ORCA HF/STO-3G with an energy and gradient request.

| Field | Water A | Water B |
| --- | ---: | ---: |
| Source frame, zero-based | 0 | 1 |
| First O–H distance (Å) | 0.958 | 0.975 |
| Proposed ordered D01 revision | water-A | water-B |
| Proposed evaluation ID | label-A | label-B |
| D03 energy (Eh) | −74.963012925724 | −74.964672025326 |
| D04 oxygen force along x (eV/Å) | −1.9150974 | −1.0957127 |

Suppose a workflow sorts the two energies from low to high while keeping the original order of the force arrays. The first row would then have water B's energy and water A's forces. Both arrays have the expected shape of 3 × 3. Both frames have the same elements, charge, spin and method. **The incorrect join still changes the oxygen x force by about 0.8194 eV/Å.**

The proposed T32 input keeps the following references together.

| Proposed D07 entry | D01 | D03 evaluation | D04 evaluation | Decision |
| --- | --- | --- | --- | --- |
| First after sorting | water-B | label-B | label-B | Eligible for the matching label protocol |
| Second after sorting | water-A | label-A | label-A | Eligible for the matching label protocol |
| Incorrect positional join | water-B | label-B | label-A | Reject before splitting |
| Same coordinates, new model | water-B | MACE prediction | label-B | Reject as an HF reference row |

The [recording](../../tests/data/e2e/recordings/mlip_train.tar.xz) contains the labels under `captured_outputs/step1_labels/_cache/`. In `step.json`, read the energy from each structure. In `arrays.npz`, the force offsets are 0, 3 and 6 and both presence flags are true. The later `step6_mace_model/1/step6_1.json` reports a different energy for the second input geometry. That evaluation has a new model reference. The tiny fit exercises data transfer and makes no claim about predictive accuracy.

## 2. One HCN label, three geometries and two different conclusions

The [HCN case](../../tests/data/e2e/cases/ts_path/input.yaml) scans the H–C–N angle, refines the highest sampled point and then explores displacements from the saddle. The workflow reuses the label **0-5**. Preserve each evaluated frame and its associated values separately.

| Stage | Proposed D01 revision | Existing label | Energy (Eh) | Relevant observation |
| --- | --- | --- | ---: | --- |
| Sixth scan point, target 70° | scan-6 | 0-5 | −5.38763956484 | No frequency table |
| Refined saddle | saddle | 0-5 | −5.38737353282 | Mode 6 at −1426.16 cm⁻¹ |
| Promoted relaxed child | minimum-HCN | 0-5 | −5.50406622361 | Empty imaginary subset. Source child 0-5_m6_pos. |

**First question. Which coordinate did the workflow select?** The input requests eight angles from 170° down to 30°. The native order is **170, 150, 130, 110, 90, 70, 50, 30**. In ascending energy the same scan targets appear as **170, 150, 130, 110, 30, 90, 50, 70**. D14 must preserve the first sequence. A D18 display or selection can use the second. The displayed target angle and the measured angle from the evaluated Cartesian coordinates are separate quantities.

**Second question. What did the saddle calculation establish?** The saddle-target step found one imaginary mode and needed no child displacements. A later minimum-target step displaced both ways. The negative branch ended its first attempt normally but reached the optimization cycle limit. A retry converged on the HNC side. Keep both attempts and the positive branch, even though the positive child was promoted under the parent label. The promoted copy is not a third outcome.

| Supported use | Additional evidence needed for a stronger claim |
| --- | --- |
| D05 and D16 can describe the local saddle evidence. | A D17 interpretation requires the actual vector and an explicit motion test. |
| D36 can compare the two relaxed endpoints under checked correspondence and topology. | D37 needs the independent D12 target to establish agreement with the intended reaction. |
| The two displacement relaxations give endpoint evidence. | A traced intrinsic reaction coordinate requires its own path, algorithm, metric, directions and completion evidence. |

In the [recording](../../tests/data/e2e/recordings/ts_path.tar.xz), compare `_cache/step.json` below `step1_scan`, `step2_ts` and `step3_settle` under `captured_outputs`. The unsuccessful negative attempt is inside the negative child's `attempt1` directory. The accepted retry occupies the child's canonical result location. The [replay assertions](../../tests/test_e2e_replay.py#L752-L857) distinguish these stages.

**Connection to PROMap.** This HCN example starts with a scan. It does not use PROMap. Both approaches eventually need the same distinction between a candidate, an observation and a validated claim. A selected D38 pair can start a different search while relying on the same downstream D16, D17, D36 and D37 checks.

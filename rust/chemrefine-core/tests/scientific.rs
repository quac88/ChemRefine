//! Scientific decisions are independent of geometry parsing and file formats.

use chemrefine_core::scientific::{
    factor, layout, lineage, pair, AtomMap, Convention, Energy, EnergyKind, Forces, Label,
    MolecularState, Pair, Provenance, Unit,
};

fn water() -> AtomMap {
    AtomMap::new(
        vec!["O".into(), "left".into(), "right".into()],
        vec![0, 1, 2],
    )
    .unwrap()
}

fn proof() -> Provenance {
    Provenance {
        source: "water:0".into(),
        geometry: "frame-a".into(),
        state: "neutral-singlet".into(),
        settings: "hf".into(),
        evaluation: "cycle-3".into(),
        attempt: "original".into(),
    }
}

#[test]
fn scale_alone_does_not_turn_a_gradient_into_a_force() {
    use Unit::*;
    let scale = factor(HartreePerBohr, EvPerAngstrom, Convention::Scale).unwrap();
    let signed = factor(HartreePerBohr, EvPerAngstrom, Convention::GradientToForce).unwrap();
    assert_eq!(scale, 51.422_067_476_325_886);
    assert_eq!(signed, -scale);
    assert_eq!((signed * -0.0).to_bits(), 0.0_f64.to_bits());
    assert_eq!(
        factor(Hartree, ElectronVolt, Convention::GradientToForce),
        None
    );
}

#[test]
fn incompatible_units_and_unsupported_paths_have_no_factor() {
    use Unit::*;
    assert_eq!(factor(Hartree, Angstrom, Convention::Scale), None);
    assert_eq!(factor(ElectronVolt, KilojouleMol, Convention::Scale), None);
    assert_eq!(
        factor(Bohr, Angstrom, Convention::Scale),
        Some(0.529_177_210_903)
    );
}

#[test]
fn energy_meaning_does_not_follow_from_unit_alone() {
    use EnergyKind::*;
    assert_eq!(
        [Electronic, Enthalpy, Gibbs, ZeroPointCorrected].map(EnergyKind::field),
        [
            "energy_hartree",
            "enthalpy_hartree",
            "gibbs_hartree",
            "energy_zpe_hartree"
        ]
    );
}

#[test]
fn missing_forces_do_not_consume_rows() {
    let plan = layout(&[(3, true), (2, false), (0, true), (1, true)]).unwrap();
    assert_eq!(plan.positions, [0, 3, 5, 5, 6]);
    assert_eq!(plan.forces, [0, 3, 3, 4]);
    assert_eq!(layout(&[]).unwrap().forces, [0]);
    assert!(layout(&[(usize::MAX, false), (1, true)]).is_none());
}

#[test]
fn finite_observations_allow_zero_and_imaginary_modes() {
    use chemrefine_core::scientific::{finite, Wavenumber};
    assert!(finite(
        [Some(Energy(0.0)), None, None, None],
        [Wavenumber(-13.0)]
    ));
    assert!(!finite([None, None, None, Some(Energy(f64::INFINITY))], []));
    assert!(!finite([None, None, None, None], [Wavenumber(f64::NAN)]));
}

#[test]
fn repeated_elements_keep_their_individual_source_rows() {
    let reordered = water().compose(&[1, 2, 0]).unwrap();
    let (ids, rows) = reordered.compose(&[1, 2, 0]).unwrap().into_parts();
    assert_eq!(ids, ["right", "O", "left"]);
    assert_eq!(rows, [2, 0, 1]);
    assert!(reordered.compose(&[0, 1, 1]).is_none());
    assert!(reordered.compose(&[1, 2, 3]).is_none());
    assert!(reordered.compose(&[0, 1]).is_none());
    assert!(AtomMap::new(vec!["a".into(), "a".into()], vec![0, 1]).is_none());
}

#[test]
fn explicit_inventory_must_agree_with_the_row_map_and_state() {
    let neutral = MolecularState {
        charge: 0,
        multiplicity: 1,
    };
    let ion = MolecularState {
        charge: 1,
        multiplicity: 2,
    };
    let source = [8, 1, 1];
    let evaluated = [1, 8, 1];
    assert!(neutral.compatible(&source, &evaluated, &[1, 0, 2]));
    assert!(ion.compatible(&source, &evaluated, &[1, 0, 2]));
    assert!(!neutral.compatible(&source, &evaluated, &[0, 1, 2]));
    assert!(!neutral.compatible(&source, &evaluated, &[1, 0, 1]));
    assert!(!neutral.compatible(&[1], &[1], &[0]));
    assert!(!neutral.compatible(&[0], &[0], &[0]));
    assert!(!neutral.compatible(&[120], &[120], &[0]));
    assert!(!MolecularState {
        charge: 0,
        multiplicity: 5
    }
    .compatible(&[2], &[2], &[0]));
}

#[test]
fn same_geometry_is_insufficient_for_a_label_join() {
    let energy = || Some(Label::<Energy>::new(Some(proof()), Some(water())));
    let forces = |p| Some(Label::<Forces>::new(Some(p), Some(water())));
    assert_eq!(pair(energy(), forces(proof())), Pair::Match);
    for changed in [
        Provenance {
            evaluation: "cycle-2".into(),
            ..proof()
        },
        Provenance {
            attempt: "retry".into(),
            ..proof()
        },
        Provenance {
            state: "triplet".into(),
            ..proof()
        },
        Provenance {
            settings: "model".into(),
            ..proof()
        },
    ] {
        assert_eq!(pair(energy(), forces(changed)), Pair::Conflict);
    }
    let swapped = water().compose(&[0, 2, 1]);
    assert_eq!(
        pair(energy(), Some(Label::new(Some(proof()), swapped))),
        Pair::Conflict
    );
    assert_eq!(
        pair(energy(), Some(Label::new(None, None))),
        Pair::Unverified
    );
    assert_eq!(pair(energy(), None), Pair::MissingForces);
    assert_eq!(pair(None, None), Pair::MissingEnergy);
}

#[test]
fn single_result_inherits_lineage_and_fanout_starts_new_children() {
    assert_eq!(
        lineage("5-2", Some("5"), 1, 0),
        Some(("5-2".into(), Some("5".into())))
    );
    assert_eq!(
        lineage("5-2", None, 4, 3),
        Some(("5-2-3".into(), Some("5-2".into())))
    );
    assert_eq!(lineage("5", None, 0, 0), None);
}

//! Consumer compatibility independent of the executor, scheduler and numeric libraries.

use chemrefine_core::handoff::{
    column, modes, parents, partition, selection, training, Column, Link, Member, Modes, Selection,
};
use chemrefine_core::scientific::{EnergyKind, Pair};

fn row(id: u8, parent: Option<u8>, energies: [bool; 4]) -> Member {
    Member {
        id: vec![id],
        parent: parent.map(|p| vec![p]),
        energies,
    }
}

#[test]
fn pass_through_preserves_energyless_occurrences() {
    let rows = [row(3, None, [false; 4]), row(3, None, [true; 4])];
    assert_eq!(
        selection(&rows, None, false),
        Selection {
            groups: vec![vec![0, 1]],
            missing: vec![]
        }
    );
    assert_eq!(selection(&[], None, false), Selection::default());
}

#[test]
fn ranking_uses_only_the_requested_field_after_electronic_eligibility() {
    let rows = [
        row(0, None, [false, true, true, true]),
        row(1, None, [true, true, false, false]),
        row(2, None, [true, false, true, false]),
        row(3, None, [true, false, false, true]),
    ];
    let plan = |energy| selection(&rows, Some(energy), false);
    assert_eq!(plan(EnergyKind::Electronic).groups, [vec![1, 2, 3]]);
    assert_eq!(plan(EnergyKind::Gibbs).groups, [vec![1]]);
    assert_eq!(plan(EnergyKind::Gibbs).missing, [2, 3]);
    assert_eq!(plan(EnergyKind::Enthalpy).groups, [vec![2]]);
    assert_eq!(plan(EnergyKind::ZeroPointCorrected).groups, [vec![3]]);
}

#[test]
fn group_order_follows_first_eligible_occurrence_even_for_repeated_ids() {
    let rows = [
        row(2, Some(9), [false; 4]),
        row(7, None, [true; 4]),
        row(2, Some(9), [true; 4]),
        row(7, None, [true; 4]),
        row(0, Some(1), [true; 4]),
    ];
    assert_eq!(
        selection(&rows, Some(EnergyKind::Electronic), true).groups,
        [vec![1, 3], vec![2], vec![4]]
    );
}

#[test]
fn a_matching_structure_id_cannot_replace_a_missing_evaluation() {
    let a = (vec![0], Some(vec![1]));
    let b = (vec![0], Some(vec![2]));
    let other = (vec![3], Some(vec![1]));
    let unknown = (vec![0], None);
    let check = |expected| parents(std::slice::from_ref(&a), &[expected]);
    assert_eq!(check(a.clone()), Link::Match);
    assert_eq!(check(b.clone()), Link::Revision);
    assert_eq!(check(other), Link::Order);
    assert_eq!(check(unknown.clone()), Link::Unverified);
    assert_eq!(parents(&[], &[a.clone()]), Link::Count);
    assert_eq!(
        parents(&[unknown.clone(), a], &[unknown, b]),
        Link::Revision
    );
}

#[test]
fn first_unusable_training_occurrence_survives_policy_selection() {
    let rows = [
        Pair::Match,
        Pair::Unverified,
        Pair::Conflict,
        Pair::MissingForces,
    ];
    assert_eq!(training(&rows, true), Some((1, Pair::Unverified)));
    assert_eq!(training(&rows, false), Some((2, Pair::Conflict)));
    assert_eq!(training(&rows[..2], false), None);
    for reason in [Pair::MissingEnergy, Pair::MissingForces, Pair::Conflict] {
        assert_eq!(training(&[reason], false), Some((0, reason)));
    }
}

#[test]
fn validation_never_silently_consumes_the_last_training_row() {
    assert_eq!(partition(1, 0, 0, false), Some((1, 1)));
    assert_eq!(partition(1, 0, 0, true), None);
    assert_eq!(partition(4, 0, 1, true), Some((2, 3)));
    assert_eq!(partition(10, 2, 3, true), Some((5, 7)));
    assert_eq!(partition(2, usize::MAX, 3, false), None);
}

#[test]
fn frequency_evidence_must_support_the_requested_displacement() {
    assert_eq!(modes(true, false, false), Modes::MissingTensor);
    assert_eq!(modes(true, true, false), Modes::MissingFrequencies);
    assert_eq!(modes(false, true, false), Modes::Ready);
    assert_eq!(column(6, 6, &[2, 3], &[3, 3]), Column::Outside);
    assert_eq!(column(6, 7, &[2, 3], &[3, 3]), Column::Shape);
    assert_eq!(column(0, 1, &[3], &[3]), Column::Shape);
    assert_eq!(column(0, 1, &[2, 2], &[2, 2]), Column::Shape);
    assert_eq!(column(6, 7, &[2, 3], &[2, 3]), Column::Ready);
}

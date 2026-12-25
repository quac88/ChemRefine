//! Scientific selection and interruption checks without touching an output tree.

use chemrefine_core::resolution::{
    choose, completion, inspect_record, next, reattempt, stationary, Choice, Completion, Effect,
    Receipt,
};

#[test]
fn distinguish_minimum_saddle_and_unobserved_table() {
    for child in [false, true] {
        for count in [None, Some(0), Some(1), Some(2)] {
            for target in [0, 1] {
                assert_eq!(
                    stationary(child, false, count, Some(target)),
                    count == Some(target)
                );
            }
            assert_eq!(stationary(child, false, count, None), child);
            assert!(!stationary(true, true, count, None));
            assert!(!stationary(true, true, count, count));
        }
    }
}

#[test]
fn first_tied_occurrence_wins_and_missing_ranking_values_sort_last() {
    let energies = [None, Some(-1.25), None, Some(-1.25), Some(0.)];
    assert_eq!(choose(false, true, &energies), Choice::Promote(1));
    assert_eq!(choose(false, true, &[None, None]), Choice::Promote(0));
    assert_eq!(
        choose(false, true, &[Some(0.), Some(-0.)]),
        Choice::Promote(0)
    );
    assert_eq!(choose(true, true, &energies), Choice::FanOut);
}

#[test]
fn unresolved_parents_keep_the_best_attempt_or_their_original_geometry() {
    for random in [false, true] {
        assert_eq!(choose(random, false, &[]), Choice::Unresolved(None));
        assert_eq!(
            choose(random, false, &[None, Some(-3.)]),
            Choice::Unresolved(Some(1))
        );
    }
}

#[test]
fn changing_the_criterion_invalidates_a_resolution_claim() {
    assert!(inspect_record(Some(b"ts"), b"ts"));
    assert!(!inspect_record(Some(b"minimum"), b"ts"));
    assert!(!inspect_record(None, b"ts"));
}

#[test]
fn no_operation_is_permitted_out_of_order_or_after_completion() {
    use Effect::{Geometry, Promote, Record, Seal};
    let order = [Record, Seal, Promote, Geometry];
    for i in 0..order.len() {
        assert_eq!(next(&order[..i]), Some(order[i]));
        for op in order {
            if op != order[i] {
                let mut wrong = order[..i].to_vec();
                wrong.push(op);
                assert_eq!(next(&wrong), None);
            }
        }
    }
    assert_eq!(next(&order), None);
}

#[test]
fn reattempt_removes_failed_rows_and_all_their_children() {
    let failed = [vec![4], vec![2]];
    let jobs = [vec![2], vec![3], vec![4], vec![2]];
    let rows = [
        (vec![3], None),
        (vec![4], None),
        (vec![8], Some(vec![2])),
        (vec![9], Some(vec![3])),
    ];
    assert_eq!(
        reattempt(&failed, &jobs, &rows),
        (vec![0, 2, 3], vec![0, 3])
    );
}

#[test]
fn artifact_failures_outrank_unknown_completion_and_missing_copy_back() {
    use Receipt::{Failed, Missing, Returned, ScratchKept};
    assert_eq!(completion(false, &[Returned]), Completion::Absent);
    assert_eq!(completion(true, &[]), Completion::NoJob);
    assert_eq!(
        completion(true, &[Returned, Returned]),
        Completion::Complete
    );
    assert_eq!(
        completion(true, &[Returned, Missing, ScratchKept]),
        Completion::Unreported(1)
    );
    assert_eq!(
        completion(true, &[ScratchKept, Missing]),
        Completion::ScratchKept(0)
    );
    assert_eq!(
        completion(true, &[ScratchKept, Missing, Failed, Failed]),
        Completion::Failed(2)
    );
}

//! Invariants of a single batch, independent of Python and the scheduler.

use chemrefine_core::jobs::{batch_retries, parent_order, Frame, Ledger, Outcome};

const GOOD: (bool, bool) = (false, false);
const UNCONVERGED: (bool, bool) = (false, true);
const ABNORMAL: (bool, bool) = (true, false);

#[test]
fn missing_empty_and_failed_reports_are_distinct_in_manifest_order() {
    let mut ledger = Ledger::new(vec![vec![1], vec![2], vec![3]], true);
    ledger.report(vec![3], &[], true);
    ledger.report(vec![2], &[], false);
    let entries: Vec<_> = ledger.outcomes().collect();
    assert_eq!(entries[0], None);
    assert_eq!(entries[1], Some(&Outcome::default()));
    assert_eq!(
        entries[2],
        Some(&Outcome {
            successes: vec![],
            failed: true
        })
    );
}

#[test]
fn retry_keeps_good_frames_and_replaces_the_failure() {
    let mut ledger = Ledger::new(vec![vec![5]], true);
    assert_eq!(
        ledger.report(vec![5], &[GOOD, UNCONVERGED, GOOD, ABNORMAL], true),
        0
    );
    assert!(ledger.claim(vec![5]));
    assert_eq!(ledger.report(vec![5], &[GOOD], false), 4);
    assert_eq!(
        ledger.outcomes().next().flatten(),
        Some(&Outcome {
            successes: vec![0, 2, 4],
            failed: false
        })
    );
}

#[test]
fn resubmission_discards_the_entire_old_attempt() {
    let mut ledger = Ledger::new(vec![vec![5]], true);
    ledger.report(vec![5], &[GOOD, GOOD, ABNORMAL], true);
    assert!(ledger.restart(&[5]));
    assert!(!ledger.restart(&[5]));
    assert_eq!(ledger.outcomes().next(), Some(None));
    assert_eq!(ledger.report(vec![5], &[GOOD], false), 0);
    assert_eq!(ledger.outcomes().flatten().next().unwrap().successes, [0]);
}

#[test]
fn retry_budget_belongs_to_the_origin_in_one_scope() {
    let mut root = Ledger::new(vec![vec![1], vec![2]], true);
    let mut children = Ledger::new(vec![vec![1]], true);
    assert!(root.claim(vec![1]));
    assert!(root.spent(&[1]));
    assert!(!root.claim(vec![1]));
    assert!(root.claim(vec![2]));
    assert!(!children.spent(&[1]));
    assert!(children.claim(vec![1]));
    assert!(!children.claim(vec![1]));
}

#[test]
fn only_an_accepted_round_consumes_the_parent_slot() {
    let mut root = Ledger::new(Vec::new(), true);
    assert!(!root.eligible(b"id", false));
    assert!(root.eligible(b"id", true));
    assert!(root.eligible(b"id", true));
    assert!(root.register_round(b"id".to_vec()));
    assert!(!root.eligible(b"id", true));
    assert!(!root.register_round(b"id".to_vec()));
}

#[test]
fn only_a_writable_nonempty_report_can_create_result_files() {
    let writable = Ledger::new(Vec::new(), true);
    let reader = Ledger::new(Vec::new(), false);
    assert!(writable.may_write(true));
    assert!(!writable.may_write(false));
    assert!(!reader.may_write(true));
    assert!(!reader.may_write(false));
}

#[test]
fn batch_retry_preserves_the_positions_of_eligible_failures() {
    let flags = [(false, true), (true, true), (true, false), (true, true)];
    assert_eq!(batch_retries(&flags), [1, 3]);
    assert!(batch_retries(&[]).is_empty());
}

#[test]
fn parent_order_preserves_ties_and_arbitrary_precision() {
    let frame = |id, parent, number: &str| Frame {
        id: vec![id],
        parent: Some(vec![parent]),
        number: number.to_owned(),
    };
    let rows = [
        frame(8, 2, "100000000000000000000"),
        frame(3, 2, "9"),
        frame(9, 8, ""),
        frame(1, 2, ""),
        frame(4, 2, "9"),
        frame(5, 2, "10"),
    ];
    assert_eq!(parent_order(&[vec![1], vec![2]], &rows), [3, 1, 4, 5, 0, 2]);
}

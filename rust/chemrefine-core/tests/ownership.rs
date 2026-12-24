//! Driver and scheduler ownership invariants without a filesystem or cluster.

use chemrefine_core::ownership::{
    fence, local_indices, queue_rows, reclaim, reenter, wait, worker, Fence, Wait, Worker,
};

#[test]
fn nested_lock_must_be_the_same_driver() {
    for process in [false, true] {
        for thread in [false, true] {
            for record in [false, true] {
                assert_eq!(
                    reenter(process, thread, record),
                    (process, thread, record) == (true, true, true)
                );
            }
        }
    }
}

#[test]
fn only_one_reclaim_when_the_holder_is_proven_dead() {
    assert!(reclaim(true, false, Some(false)));
    assert!(!reclaim(true, true, Some(false)));
    assert!(!reclaim(false, false, Some(false)));
    assert!(!reclaim(true, false, None));
    assert!(!reclaim(true, false, Some(true)));
}

#[test]
fn an_unknown_pid_cannot_clear_a_local_lease() {
    let ids = [
        b"cr12".to_vec(),
        b"local-1".to_vec(),
        b"12".to_vec(),
        b"local-2".to_vec(),
    ];
    assert_eq!(local_indices(&ids), [1, 3]);
    assert_eq!(worker(false, Some(false)), Worker::Foreign);
    assert_eq!(worker(true, None), Worker::Hold);
    assert_eq!(worker(true, Some(true)), Worker::Hold);
    assert_eq!(worker(true, Some(false)), Worker::Drained);
}

#[test]
fn missing_client_is_distinct_from_a_poll_failure() {
    assert_eq!(fence(false, false, false), Fence::Preserve);
    assert_eq!(fence(true, false, false), Fence::Unknown);
    assert_eq!(fence(true, true, true), Fence::Busy);
    assert_eq!(fence(true, true, false), Fence::Drained);
}

#[test]
fn batch_names_cover_an_array_without_a_receipt() {
    let jobs = [b"cr12".to_vec(), b"1".to_vec(), b"10".to_vec()];
    let rows = [
        (b"10_9".to_vec(), b"step1.cr12".to_vec()),
        (b"15_[1-2%2]".to_vec(), b"name with space.cr12".to_vec()),
        (b"11".to_vec(), b"job.cr123".to_vec()),
        (b"12".to_vec(), b"no_separatorcr12".to_vec()),
        (b"15_[1-2%2]".to_vec(), b"another".to_vec()),
    ];
    assert_eq!(queue_rows(&jobs, &rows), (vec![1], vec![0, 1, 4]));
    assert_eq!(queue_rows(&jobs, &[]), (vec![0, 1, 2], vec![]));
}

#[test]
fn a_failed_poll_does_not_restart_the_stall_timer() {
    assert_eq!(wait(true, false, false, true), Wait::Waiting);
    assert_eq!(wait(true, false, true, false), Wait::Waiting);
    assert_eq!(wait(true, false, true, true), Wait::Progress);
    assert_eq!(wait(true, true, false, false), Wait::Progress);
    assert_eq!(wait(false, true, true, true), Wait::Finished);
}

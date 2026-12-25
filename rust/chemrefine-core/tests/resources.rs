//! Resource invariants do not require a scheduler or any graphics hardware.

use chemrefine_core::resources::{device, layout, releases, wave, Refusal, Resources, Wave};

fn demand(cores: u64, gpus: u64) -> Resources {
    Resources { cores, gpus }
}

#[test]
fn admission_accounts_for_all_charges_without_wrapping() {
    let budget = demand(16, 2);
    let active = [demand(3, 1), demand(5, 1)];
    assert!(budget.admits(active, demand(8, 0)));
    assert!(!budget.admits(active, demand(9, 0)));
    assert!(!budget.admits(active, demand(1, 1)));
    assert!(!budget.admits([demand(17, 0)], demand(0, 0)));
    let max = demand(u64::MAX, u64::MAX);
    assert!(max.admits([max], demand(0, 0)));
    assert!(!max.admits([max], demand(0, 1)));
    assert!(!max.admits([max, demand(1, 0)], demand(0, 0)));
}

#[test]
fn layout_preserves_factors_and_refusal_precedence() {
    assert_eq!(layout(2, 4, 2, 8, Some(2), false), Ok(demand(8, 2)));
    assert_eq!(layout(0, 1, 0, 8, None, true), Err(Refusal::Layout));
    assert_eq!(layout(1, 0, 0, 8, None, true), Err(Refusal::Layout));
    assert_eq!(layout(2, 4, 2, 7, Some(0), true), Err(Refusal::Cores));
    assert_eq!(
        layout(2, u64::MAX, 0, u64::MAX, None, false),
        Err(Refusal::Cores)
    );
    assert_eq!(
        layout(2, 4, 2, 8, Some(0), true),
        Err(Refusal::LocalDevices)
    );
    assert_eq!(layout(2, 4, 1, 8, Some(0), false), Err(Refusal::Gpus));
}

#[test]
fn three_arrays_share_two_slots_without_rounding_up() {
    let job = demand(8, 0);
    assert_eq!(
        wave(job, 16, None, 3),
        Some(Wave {
            arrays: 2,
            per_array: 1
        })
    );
    assert_eq!(
        wave(job, 16, None, 1),
        Some(Wave {
            arrays: 1,
            per_array: 2
        })
    );
    assert_eq!(
        wave(job, 512, None, 3),
        Some(Wave {
            arrays: 3,
            per_array: 21
        })
    );
}

#[test]
fn all_concurrent_arrays_fit_both_limits() {
    for cores in [0, 1, 2, 3, 16, 64, u64::MAX] {
        for gpus in [None, Some(0), Some(1), Some(5), Some(u64::MAX)] {
            for cpu in [0, 1, 2, 8, u64::MAX] {
                for gpu in [0, 1, 2, u64::MAX] {
                    for n in [0, 1, 2, 3, 1000, u64::MAX] {
                        let job = demand(cpu, gpu);
                        let Some(group) = wave(job, cores, gpus, n) else {
                            assert!(
                                n == 0 || cpu == 0 || cpu > cores || gpus.is_some_and(|g| gpu > g)
                            );
                            continue;
                        };
                        assert!(cpu > 0 && group.arrays > 0 && group.arrays <= n);
                        assert!(group.per_array > 0);
                        let tasks = u128::from(group.arrays) * u128::from(group.per_array);
                        assert!(tasks * u128::from(cpu) <= u128::from(cores));
                        if let Some(limit) = gpus {
                            assert!(tasks * u128::from(gpu) <= u128::from(limit));
                        }
                        if group.arrays < n {
                            assert!(tasks == u128::from(group.arrays));
                            assert!(
                                (tasks + 1) * u128::from(cpu) > u128::from(cores)
                                    || gpus.is_some_and(
                                        |g| (tasks + 1) * u128::from(gpu) > u128::from(g)
                                    )
                            );
                        }
                    }
                }
            }
        }
    }
}

#[test]
fn gpu_tokens_are_opaque_and_keep_the_inherited_order() {
    let devices = [b"MIG-7".to_vec(), b"2".to_vec(), vec![0xff]];
    assert_eq!(device(&devices, &[]), Some(0));
    assert_eq!(device(&devices, &devices[..1]), Some(1));
    assert_eq!(device(&devices, &devices[..2]), Some(2));
    assert_eq!(device(&devices, &devices), None);
}

#[test]
fn release_is_by_receipt_and_preserves_poll_order() {
    let active = [(vec![1], demand(4, 0)), (vec![2], demand(1, 1))];
    assert_eq!(
        releases(&active, &[vec![2], vec![1]]),
        Some(vec![demand(1, 1), demand(4, 0)])
    );
    assert_eq!(releases(&active, &[]), Some(vec![]));
    assert_eq!(releases(&active, &[vec![9]]), None);
    assert_eq!(releases(&active, &[vec![1], vec![1]]), None);
    assert_eq!(
        releases(&[active[0].clone(), active[0].clone()], &[vec![1]]),
        None
    );
}

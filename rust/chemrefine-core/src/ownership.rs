//! Ownership and queue decisions. All probes and durable receipts belong to Python.

use std::collections::BTreeSet;

/// Only a definitely dead local holder justifies one reclaim attempt.
#[must_use]
pub const fn reclaim(same_host: bool, attempted: bool, alive: Option<bool>) -> bool {
    same_host && !attempted && matches!(alive, Some(false))
}

/// Another worker thread in the same driver process is still a separate writer.
#[must_use]
pub const fn reenter(same_process: bool, same_thread: bool, same_record: bool) -> bool {
    same_process && same_thread && same_record
}

/// Local lease ordinals. Scheduler tags and scheduler IDs remain separate from PIDs.
#[must_use]
pub fn local_indices(ids: &[Vec<u8>]) -> Vec<usize> {
    ids.iter()
        .enumerate()
        .filter_map(|(i, id)| id.starts_with(b"local-").then_some(i))
        .collect()
}

/// How a driver's preflight must treat a recorded background worker.
#[derive(Clone, Copy, Debug, Eq, PartialEq)]
pub enum Worker {
    /// The current host cannot answer for the process.
    Foreign,
    /// The worker is alive or the probe could not show it dead.
    Hold,
    /// A local probe established the worker is gone.
    Drained,
}

/// A foreign lease cannot be cleared by a PID from this host.
#[must_use]
pub const fn worker(same_host: bool, alive: Option<bool>) -> Worker {
    match (same_host, alive) {
        (false, _) => Worker::Foreign,
        (true, Some(false)) => Worker::Drained,
        _ => Worker::Hold,
    }
}

/// Scheduler lease policy for a recovery command.
#[derive(Clone, Copy, Debug, Eq, PartialEq)]
pub enum Fence {
    /// The host has no queue client. Keep scheduler evidence for a future driver.
    Preserve,
    /// An installed client failed. Refuse the run without sweeping anything.
    Unknown,
    /// At least one tracked row is still in the queue.
    Busy,
    /// The queue returned no tracked jobs.
    Drained,
}

/// Distinguish a tree copied to a laptop from an unresponsive cluster.
#[must_use]
pub const fn fence(reachable: bool, known: bool, busy: bool) -> Fence {
    match (reachable, known, busy) {
        (false, _, _) => Fence::Preserve,
        (_, false, _) => Fence::Unknown,
        (_, _, true) => Fence::Busy,
        _ => Fence::Drained,
    }
}

/// Completion indices in request order and live row indices in listing order.
/// A batch tag can identify a submitted job even if the driver lost its receipt.
#[must_use]
pub fn queue_rows(ids: &[Vec<u8>], queued: &[(Vec<u8>, Vec<u8>)]) -> (Vec<usize>, Vec<usize>) {
    let mut matched = vec![false; ids.len()];
    let mut active = BTreeSet::new();
    for (job, name) in queued {
        let mut owned = false;
        for (id, found) in ids.iter().zip(&mut matched) {
            let hit = if id.starts_with(b"cr") {
                name.strip_suffix(id.as_slice())
                    .is_some_and(|stem| stem.ends_with(b"."))
            } else {
                job.strip_prefix(id.as_slice())
                    .is_some_and(|tail| tail.is_empty() || tail.starts_with(b"_"))
            };
            *found |= hit;
            owned |= hit;
        }
        if owned {
            active.insert(job);
        }
    }
    // A queue listing can repeat an ID with a different name. The executor
    // tracks each ID once and keeps it live if any line identifies it.
    let live = queued
        .iter()
        .enumerate()
        .filter_map(|(i, (id, _))| active.contains(id).then_some(i))
        .collect();
    let finished = matched
        .into_iter()
        .enumerate()
        .filter_map(|(i, seen)| (!seen).then_some(i))
        .collect();
    (finished, live)
}

/// Next state of a wait for one wave of arrays.
#[derive(Clone, Copy, Debug, Eq, PartialEq)]
pub enum Wait {
    /// All requested IDs have drained.
    Finished,
    /// Reset the stall clock for a completion or a confirmed change of task rows.
    Progress,
    /// Continue against the existing deadline.
    Waiting,
}

/// An unreachable controller cannot reset a stall timer.
#[must_use]
pub const fn wait(remaining: bool, completed: bool, observed: bool, changed: bool) -> Wait {
    if !remaining {
        Wait::Finished
    } else if completed || (observed && changed) {
        Wait::Progress
    } else {
        Wait::Waiting
    }
}

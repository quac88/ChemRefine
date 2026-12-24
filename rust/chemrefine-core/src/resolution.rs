//! Decide what an NMS attempt resolved and which evidence can establish a product.
//! Python owns the files, diagnostics and geometries. Indices refer to occurrences.

use std::collections::BTreeSet;

/// Random sampling always explores a parent and accepts every surviving child.
/// For stationary points, an absent table cannot establish even a zero count.
#[must_use]
pub const fn stationary(
    child: bool,
    stopped: bool,
    imaginary: Option<usize>,
    target: Option<usize>,
) -> bool {
    if child && stopped {
        return false;
    }
    match (imaginary, target) {
        (_, None) => child,
        (Some(n), Some(wanted)) => n == wanted,
        _ => false,
    }
}

/// Result of one parent's exploration.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Choice {
    /// Keep every resolved random displacement in its existing order.
    FanOut,
    /// Carry one resolved child under the parent's canonical ID.
    Promote(usize),
    /// Use the best attempted child, or the parent when there were no attempts.
    Unresolved(Option<usize>),
}

/// The first lowest present energy wins. Absent fields sort last and ties
/// preserve the first occurrence, even when every ranking energy is missing.
/// The caller supplies resolved children when available, otherwise all attempts.
#[must_use]
pub fn choose(random: bool, resolved: bool, energies: &[Option<f64>]) -> Choice {
    if resolved && random && !energies.is_empty() {
        return Choice::FanOut;
    }
    let mut best = None;
    let mut lowest = None;
    for (index, &value) in energies.iter().enumerate() {
        let better = match (value, lowest) {
            (Some(a), Some(b)) => a < b,
            (Some(_), None) => true,
            _ => false,
        };
        if best.is_none() || better {
            best = Some(index);
            lowest = value;
        }
    }
    match (resolved, best) {
        (true, Some(i)) => Choice::Promote(i),
        _ => Choice::Unresolved(best),
    }
}

/// A matching resolution criterion permits verification of the output itself.
#[must_use]
pub fn inspect_record(stored: Option<&[u8]>, requested: &[u8]) -> bool {
    stored == Some(requested)
}

/// Only a successful operation can be acknowledged before the next one.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Effect {
    /// Identify the selected child and the criterion that selected it.
    Record,
    /// Archive the original parent's files beside this exploration.
    Seal,
    /// Install the winning child's files under the parent ID.
    Promote,
    /// Restore the winner's geometry with a provenance caption.
    Geometry,
}

/// Reject skipped, repeated or out-of-order operations and any operation after completion.
#[must_use]
pub fn next(completed: &[Effect]) -> Option<Effect> {
    use Effect::{Geometry, Promote, Record, Seal};
    match completed {
        [] => Some(Record),
        [Record] => Some(Seal),
        [Record, Seal] => Some(Promote),
        [Record, Seal, Promote] => Some(Geometry),
        _ => None,
    }
}

/// The selected jobs and retained rows are disjoint by failed origin.
/// A failed parent invalidates all its fan-out rows, including those whose
/// own IDs do not appear in the ledger.
#[must_use]
pub fn reattempt(
    failed: &[Vec<u8>],
    jobs: &[Vec<u8>],
    rows: &[(Vec<u8>, Option<Vec<u8>>)],
) -> (Vec<usize>, Vec<usize>) {
    let failed: BTreeSet<_> = failed.iter().collect();
    let retry = jobs
        .iter()
        .enumerate()
        .filter_map(|(i, id)| failed.contains(id).then_some(i));
    let keep = rows.iter().enumerate().filter_map(|(i, (id, parent))| {
        (!failed.contains(id) && !parent.as_ref().is_some_and(|p| failed.contains(p))).then_some(i)
    });
    (retry.collect(), keep.collect())
}

/// The latest run log status, supplied by the executor.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Receipt {
    /// No footer was found for the last run.
    Missing,
    /// The run block exited unsuccessfully.
    Failed,
    /// The run succeeded but results did not all return.
    ScratchKept,
    /// The run and copy-back succeeded.
    Returned,
}

/// Evidence for the existing artifact policy, with the first diagnostic location.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Completion {
    /// No product exists.
    Absent,
    /// A product exists with no producing job in the manifest.
    NoJob,
    /// The first run whose completion could not be established.
    Unreported(usize),
    /// A partial copy-back.
    ScratchKept(usize),
    /// A reported failure overrides any earlier unknown status.
    Failed(usize),
    /// Every job returned successfully.
    Complete,
}

/// The executor stops reading on a definite failure. Keep the first ambiguous
/// observation only when no job in the prefix reported a failure.
#[must_use]
pub fn completion(present: bool, receipts: &[Receipt]) -> Completion {
    if !present {
        return Completion::Absent;
    }
    if receipts.is_empty() {
        return Completion::NoJob;
    }
    let mut result = Completion::Complete;
    for (i, receipt) in receipts.iter().enumerate() {
        match receipt {
            Receipt::Failed => return Completion::Failed(i),
            Receipt::Missing if result == Completion::Complete => {
                result = Completion::Unreported(i)
            }
            Receipt::ScratchKept if result == Completion::Complete => {
                result = Completion::ScratchKept(i)
            }
            _ => {}
        }
    }
    result
}

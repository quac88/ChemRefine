//! Order the writes that finish one step. Acknowledgements describe successful
//! operations in this invocation only. A restart inspects the existing files.

/// Operations whose successful return lets the executor advance.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Completed {
    /// Preserve earlier failures and add the current failures.
    Merge,
    /// Apply the failure policy and put the results in parent order.
    Prepare,
    /// Write the array sidecar.
    Arrays,
    /// Write the cache document identifying that sidecar.
    Metadata,
}

/// The only permitted operation at a particular point in finalization.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Next {
    /// Perform one operation, then acknowledge it only if it succeeded.
    Perform(Completed),
    /// The new cache covers all structures. Remove the old ledger if present.
    Clear,
    /// Replace a conservative or unreadable ledger with the current failures.
    Replace,
    /// The merged ledger already contains exactly the current failures.
    Keep,
}

/// A contradictory observation must never authorize cleanup.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum CommitError {
    /// A clean step never reads the ledger. Otherwise a merge includes all new failures.
    InvalidCounts,
    /// An operation was skipped, duplicated, or acknowledged out of order.
    InvalidOrder,
}

/// Decide the next operation from failure counts and a short, ordered history.
///
/// A missing merged count means the step was clean or the prior ledger was
/// unreadable. Preserve an unreadable ledger until the new cache is complete.
///
/// # Errors
///
/// Returns a [`CommitError`] for inconsistent counts or an invalid prefix.
pub fn next(
    failures: usize,
    merged: Option<usize>,
    completed: &[Completed],
) -> Result<Next, CommitError> {
    use Completed::{Arrays, Merge, Metadata, Prepare};

    let cleanup = match (failures, merged) {
        (0, None) => Next::Clear,
        (0, Some(_)) => return Err(CommitError::InvalidCounts),
        (_, None) => Next::Replace,
        (_, Some(n)) if n < failures => return Err(CommitError::InvalidCounts),
        (_, Some(n)) if n == failures => Next::Keep,
        (_, Some(_)) => Next::Replace,
    };
    let cache = if merged.is_some() {
        match completed {
            [] => return Ok(Next::Perform(Merge)),
            [Merge, rest @ ..] => rest,
            _ => return Err(CommitError::InvalidOrder),
        }
    } else {
        completed
    };
    match cache {
        [] => Ok(Next::Perform(Prepare)),
        [Prepare] => Ok(Next::Perform(Arrays)),
        [Prepare, Arrays] => Ok(Next::Perform(Metadata)),
        [Prepare, Arrays, Metadata] => Ok(cleanup),
        _ => Err(CommitError::InvalidOrder),
    }
}

#[cfg(test)]
mod tests {
    use super::Completed::{Arrays, Merge, Metadata, Prepare};
    use super::*;

    #[test]
    fn cleanup_requires_exactly_the_successful_prefix_for_each_ledger() {
        for (failures, merged, sequence, cleanup) in [
            (0, None, &[Prepare, Arrays, Metadata][..], Next::Clear),
            (2, None, &[Prepare, Arrays, Metadata], Next::Replace),
            (2, Some(2), &[Merge, Prepare, Arrays, Metadata], Next::Keep),
            (
                2,
                Some(3),
                &[Merge, Prepare, Arrays, Metadata],
                Next::Replace,
            ),
        ] {
            for end in 0..=sequence.len() {
                let prefix = &sequence[..end];
                let expected = sequence.get(end).copied().map_or(cleanup, Next::Perform);
                assert_eq!(next(failures, merged, prefix), Ok(expected));
                for ack in [Merge, Prepare, Arrays, Metadata] {
                    if Some(&ack) != sequence.get(end) {
                        let mut wrong = prefix.to_vec();
                        wrong.push(ack);
                        assert_eq!(
                            next(failures, merged, &wrong),
                            Err(CommitError::InvalidOrder)
                        );
                    }
                }
            }
        }
    }

    #[test]
    fn a_merge_cannot_lose_failures_or_be_present_on_a_clean_step() {
        for (current, merged) in [(0, 0), (0, 1), (1, 0), (3, 2)] {
            assert_eq!(
                next(current, Some(merged), &[]),
                Err(CommitError::InvalidCounts)
            );
        }
    }
}

//! Per-failure routing. The executor owns the retry budget and the actual geometries.

use crate::FailurePolicy;

/// When a failure was observed.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Stage {
    /// A finished job whose convergence retry may still be available.
    Fresh,
    /// A previously attempted row inspected during recovery.
    Recover {
        /// Its stored result belongs to another input and has already been archived.
        stale: bool,
    },
    /// The convergence retry itself returned a failure.
    Retry,
}

/// Classification reported by the Python parser or normal-mode resolution.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum FailureKind {
    /// The file is absent.
    MissingOutput,
    /// The file was read but could not be parsed.
    Unparseable,
    /// The filesystem refused access to a potentially complete result.
    Unreadable,
    /// The process did not terminate cleanly.
    NotTerminatedNormally,
    /// The calculation completed without convergence.
    NotConverged,
    /// Normal-mode sampling did not reach the requested stationary point.
    UnresolvedNms,
    /// A winning child did not reach the canonical path.
    UnpromotedNms,
    /// Other engine-reported failure.
    Failed,
}

/// Work permitted for a single failed row.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Retry {
    /// Preserve the failure for the step policy.
    Keep,
    /// Recreate the job from its original input during recovery.
    Resubmit,
    /// Allow the executor to claim the single retry from the best geometry.
    FromBest,
}

/// Decide what to retry. Staleness overrides even a parseable output, while
/// an unreadable result from the current configuration must be left in place.
/// The spent flag refers only to a convergence retry within this origin's scope.
#[must_use]
pub const fn retry(stage: Stage, kind: FailureKind, has_best: bool, spent: bool) -> Retry {
    let recovering = match stage {
        Stage::Recover { stale: true } => return Retry::Resubmit,
        Stage::Recover { stale: false } => true,
        Stage::Fresh => false,
        Stage::Retry => return Retry::Keep,
    };
    match kind {
        FailureKind::Unreadable => Retry::Keep,
        FailureKind::NotConverged => {
            if has_best && !spent {
                Retry::FromBest
            } else {
                Retry::Keep
            }
        }
        FailureKind::MissingOutput
        | FailureKind::Unparseable
        | FailureKind::NotTerminatedNormally
        | FailureKind::UnresolvedNms
        | FailureKind::UnpromotedNms
        | FailureKind::Failed => {
            if recovering {
                Retry::Resubmit
            } else {
                Retry::Keep
            }
        }
    }
}

/// Which Python object to use when finalizing a failed row.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Retention {
    /// Keep successes only. Halting is a separate decision after reporting.
    Successes,
    /// Carry this step's parsed result, preserving its values.
    Best,
    /// Carry only the input's geometry and lineage.
    Input,
    /// Neither this step nor the input supplied a usable geometry.
    Unavailable,
}

/// Apply the failure policy without transporting any geometry or energy.
#[must_use]
pub const fn retention(policy: FailurePolicy, has_best: bool, has_input: bool) -> Retention {
    match policy {
        FailurePolicy::Stop | FailurePolicy::Skip => Retention::Successes,
        FailurePolicy::Best => match (has_best, has_input) {
            (true, _) => Retention::Best,
            (false, true) => Retention::Input,
            (false, false) => Retention::Unavailable,
        },
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    const RECOVER: Stage = Stage::Recover { stale: false };

    #[test]
    fn only_recovery_resubmits_unusable_rows() {
        for kind in [
            FailureKind::MissingOutput,
            FailureKind::Unparseable,
            FailureKind::NotTerminatedNormally,
            FailureKind::UnresolvedNms,
            FailureKind::UnpromotedNms,
            FailureKind::Failed,
        ] {
            assert_eq!(retry(Stage::Fresh, kind, true, false), Retry::Keep);
            assert_eq!(retry(RECOVER, kind, false, false), Retry::Resubmit);
            assert_eq!(retry(Stage::Retry, kind, true, true), Retry::Keep);
        }
    }

    #[test]
    fn stale_rows_take_precedence_over_failure_classification() {
        let stale = Stage::Recover { stale: true };
        for kind in [FailureKind::Unreadable, FailureKind::NotConverged] {
            assert_eq!(retry(stale, kind, true, false), Retry::Resubmit);
        }
        assert_eq!(
            retry(RECOVER, FailureKind::Unreadable, true, false),
            Retry::Keep
        );
    }

    #[test]
    fn convergence_needs_both_a_geometry_and_an_unused_retry() {
        let kind = FailureKind::NotConverged;
        for stage in [Stage::Fresh, RECOVER] {
            assert_eq!(retry(stage, kind, true, false), Retry::FromBest);
            assert_eq!(retry(stage, kind, false, false), Retry::Keep);
            assert_eq!(retry(stage, kind, true, true), Retry::Keep);
        }
        assert_eq!(retry(Stage::Retry, kind, true, false), Retry::Keep);
    }

    #[test]
    fn only_best_can_backfill_and_prefers_the_current_result() {
        for policy in [FailurePolicy::Stop, FailurePolicy::Skip] {
            assert_eq!(retention(policy, true, true), Retention::Successes);
        }
        assert_eq!(retention(FailurePolicy::Best, true, true), Retention::Best);
        assert_eq!(
            retention(FailurePolicy::Best, false, true),
            Retention::Input
        );
        assert_eq!(
            retention(FailurePolicy::Best, false, false),
            Retention::Unavailable
        );
    }
}

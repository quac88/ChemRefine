//! Decisions after the executor has reported a completed step.

use crate::StepMode;

/// The step's configured handling of failed structures.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum FailurePolicy {
    /// Halt if the mode permits it and failures remain.
    Stop,
    /// Drop failed structures from the survivors.
    Skip,
    /// Keep the best available geometry for each failed structure.
    Best,
}

/// Evidence available from the step's failure ledger.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Ledger {
    /// The executor has not inspected the ledger.
    NotRead,
    /// The executor found no failure records.
    Empty,
    /// The executor found at least one failure record.
    Pending,
}

/// The next operation for the executor.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Transition {
    /// Read the ledger and call [`after_step`] again with the observation.
    ReadLedger,
    /// Report the outstanding failures and halt with an error.
    Halt,
    /// Finish normally because the step produced no survivors.
    StopEmpty,
    /// Advance to the next step if one exists.
    Continue,
}

/// Decide whether a reported step ends the run.
///
/// A pending failure takes precedence over an empty survivor set. Start with
/// [`Ledger::NotRead`] so a step that cannot halt never requires ledger access
/// for this decision. The executor propagates any read error before reentry.
#[must_use]
pub const fn after_step(
    mode: StepMode,
    policy: FailurePolicy,
    has_survivors: bool,
    ledger: Ledger,
) -> Transition {
    let check_failures = match policy {
        FailurePolicy::Stop => mode.can_halt(),
        FailurePolicy::Skip | FailurePolicy::Best => false,
    };
    if check_failures {
        match ledger {
            Ledger::NotRead => return Transition::ReadLedger,
            Ledger::Pending => return Transition::Halt,
            Ledger::Empty => {}
        }
    }
    if has_survivors {
        Transition::Continue
    } else {
        Transition::StopEmpty
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn stop_checks_for_failures_even_when_no_structures_survive() {
        for mode in [StepMode::Execute, StepMode::Resume, StepMode::Rebuild] {
            for survivors in [false, true] {
                let decide = |ledger| after_step(mode, FailurePolicy::Stop, survivors, ledger);
                assert_eq!(decide(Ledger::NotRead), Transition::ReadLedger);
                assert_eq!(decide(Ledger::Pending), Transition::Halt);
                let expected = if survivors {
                    Transition::Continue
                } else {
                    Transition::StopEmpty
                };
                assert_eq!(decide(Ledger::Empty), expected);
            }
        }
    }

    #[test]
    fn cache_only_passes_earlier_failures_on_the_way_to_the_target() {
        for ledger in [Ledger::NotRead, Ledger::Empty, Ledger::Pending] {
            let decide =
                |survivors| after_step(StepMode::CacheOnly, FailurePolicy::Stop, survivors, ledger);
            assert_eq!(decide(true), Transition::Continue);
            assert_eq!(decide(false), Transition::StopEmpty);
        }
    }

    #[test]
    fn resolved_failures_never_require_a_ledger_read_or_halt() {
        for mode in [
            StepMode::Execute,
            StepMode::Resume,
            StepMode::CacheOnly,
            StepMode::Rebuild,
        ] {
            for policy in [FailurePolicy::Skip, FailurePolicy::Best] {
                for ledger in [Ledger::NotRead, Ledger::Empty, Ledger::Pending] {
                    assert_eq!(after_step(mode, policy, true, ledger), Transition::Continue);
                    assert_eq!(
                        after_step(mode, policy, false, ledger),
                        Transition::StopEmpty
                    );
                }
            }
        }
    }
}

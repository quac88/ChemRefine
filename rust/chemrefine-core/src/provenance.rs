//! Decide which existing results belong to the current workflow.
//! Python supplies the recorded keys and observes completion on disk.

use std::collections::BTreeMap;

/// Differences in lexicographic ID order, matching Python's sorted manifest checks.
#[derive(Debug, Default, PartialEq, Eq)]
pub struct RowDiff<'a> {
    /// Current IDs requiring computation on resume.
    pub changed: Vec<&'a str>,
    /// Stored IDs that disappeared or now identify a different calculation.
    pub foreign: Vec<&'a str>,
    /// Current IDs without a recorded key.
    pub missing: Vec<&'a str>,
}

/// Compare per-parent job keys. The caller handles unstamped legacy manifests
/// before using the differences to authorize a rebuild.
#[must_use]
pub fn rows<'a>(
    current: &'a BTreeMap<String, String>,
    stored: &'a BTreeMap<String, String>,
) -> RowDiff<'a> {
    let mut diff = RowDiff::default();
    for (id, key) in current {
        let previous = stored.get(id);
        if previous != Some(key) {
            diff.changed.push(id);
            if previous.is_none() {
                diff.missing.push(id);
            }
        }
    }
    for (id, key) in stored {
        if current.get(id) != Some(key) {
            diff.foreign.push(id);
        }
    }
    diff
}

/// A changed search alters the displaced geometries. The resolution criterion
/// is deliberately absent because it can be reapplied to the same children.
#[must_use]
pub fn search_conflict(nms_capable_and_enabled: bool, stored: &str, current: &str) -> bool {
    nms_capable_and_enabled && !stored.is_empty() && stored != current
}

/// Actions that may encounter a previous whole-ensemble artifact.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Recovery {
    /// Continue a run using proven results.
    Resume,
    /// Explicitly read existing results without submitting jobs.
    Rebuild,
}

/// Whether a stored step fingerprint permits inspecting a product.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum StampDecision {
    /// Check the product and its run log.
    Inspect,
    /// Resume needs a stamp, even if the product appears complete.
    RefuseUnstamped,
    /// A rebuild cannot accept another workflow's product.
    RefuseMismatch,
    /// Resume must compute a new product.
    Run,
}

/// Check the step stamp before requesting any product or run-log reads.
#[must_use]
pub fn artifact_stamp(mode: Recovery, stored: &str, current: &str) -> StampDecision {
    match mode {
        Recovery::Resume if stored.is_empty() => StampDecision::RefuseUnstamped,
        Recovery::Resume if stored != current => StampDecision::Run,
        Recovery::Rebuild if !stored.is_empty() && stored != current => {
            StampDecision::RefuseMismatch
        }
        Recovery::Resume | Recovery::Rebuild => StampDecision::Inspect,
    }
}

/// The point at which product completion is checked.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum ProductMode {
    /// Final verification before committing a normal run.
    Execute,
    /// Decide whether the product can save a new submission.
    Resume,
    /// Rebuild on the caller's explicit request.
    Rebuild,
}

/// Evidence obtained by Python from the product and its run log.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Evidence {
    /// The product exists and its job reported a clean finish and copy-back.
    Complete,
    /// The product exists but its successful return is unconfirmed.
    Unverified,
    /// The product is absent or the job reported failure.
    Failed,
}

/// Action permitted by the available completion evidence.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum ProductDecision {
    /// Parse the product.
    Adopt,
    /// Warn the user before parsing an unverified product.
    Warn,
    /// Resume must submit a fresh job.
    Run,
    /// Report a failed step without caching it.
    Refuse,
}

/// Only an explicit rebuild can adopt an unverified artifact with a warning.
#[must_use]
pub const fn product(mode: ProductMode, evidence: Evidence) -> ProductDecision {
    match (mode, evidence) {
        (ProductMode::Execute | ProductMode::Resume | ProductMode::Rebuild, Evidence::Complete) => {
            ProductDecision::Adopt
        }
        (ProductMode::Resume, Evidence::Unverified | Evidence::Failed) => ProductDecision::Run,
        (ProductMode::Rebuild, Evidence::Unverified) => ProductDecision::Warn,
        (ProductMode::Execute, Evidence::Unverified | Evidence::Failed)
        | (ProductMode::Rebuild, Evidence::Failed) => ProductDecision::Refuse,
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn keys<const N: usize>(pairs: [(&str, &str); N]) -> BTreeMap<String, String> {
        pairs
            .into_iter()
            .map(|(id, key)| (id.into(), key.into()))
            .collect()
    }

    #[test]
    fn resume_and_rebuild_differ_on_added_changed_and_removed_parents() {
        let current = keys([("2", "new"), ("10", "added"), ("0-1", "same")]);
        let stored = keys([("2", "old"), ("0-1", "same"), ("1", "removed")]);
        assert_eq!(
            rows(&current, &stored),
            RowDiff {
                changed: vec!["10", "2"],
                foreign: vec!["1", "2"],
                missing: vec!["10"],
            }
        );
    }

    #[test]
    fn exact_matches_and_absent_keys_are_distinct_in_both_directions() {
        let current = keys([("0", "same")]);
        assert_eq!(rows(&current, &current), RowDiff::default());
        let empty = keys([]);
        assert_eq!(
            rows(&current, &empty),
            RowDiff {
                changed: vec!["0"],
                foreign: vec![],
                missing: vec!["0"],
            }
        );
        assert_eq!(
            rows(&empty, &current),
            RowDiff {
                changed: vec![],
                foreign: vec!["0"],
                missing: vec![],
            }
        );
    }

    #[test]
    fn only_a_known_mismatch_blocks_reusing_displacements() {
        assert!(search_conflict(true, "old", "new"));
        assert!(!search_conflict(false, "old", "new"));
        assert!(!search_conflict(true, "", "new"));
        assert!(!search_conflict(true, "new", "new"));
    }

    #[test]
    fn a_missing_stamp_is_different_from_a_mismatched_stamp() {
        use StampDecision::{Inspect, RefuseMismatch, RefuseUnstamped, Run};
        for (stored, resume, rebuild) in [
            ("", RefuseUnstamped, Inspect),
            ("old", Run, RefuseMismatch),
            ("current", Inspect, Inspect),
        ] {
            assert_eq!(artifact_stamp(Recovery::Resume, stored, "current"), resume);
            assert_eq!(
                artifact_stamp(Recovery::Rebuild, stored, "current"),
                rebuild
            );
        }
    }

    #[test]
    fn product_completion_is_checked_again_when_committing_a_resume() {
        use ProductDecision::{Adopt, Refuse, Run, Warn};
        for (evidence, resume, execute, rebuild) in [
            (Evidence::Complete, Adopt, Adopt, Adopt),
            (Evidence::Unverified, Run, Refuse, Warn),
            (Evidence::Failed, Run, Refuse, Refuse),
        ] {
            assert_eq!(product(ProductMode::Resume, evidence), resume);
            assert_eq!(product(ProductMode::Execute, evidence), execute);
            assert_eq!(product(ProductMode::Rebuild, evidence), rebuild);
        }
    }
}

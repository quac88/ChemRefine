//! Admission of decoded caches and manifests. The caller owns decoding, hashing and I/O.

use crate::provenance::Recovery;
use crate::FailurePolicy;

/// A missing or malformed identity never matches an expected one.
#[must_use]
pub fn matches(stored: Option<&str>, expected: &str) -> bool {
    stored == Some(expected)
}

/// A cache has already passed the format, sidecar and fingerprint checks here.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Hit {
    /// No failed rows. Every policy keeps the same structures.
    Clean,
    /// Failed rows were finalized with this policy. None denotes an unknown policy.
    Failures(Option<FailurePolicy>),
}

/// A cache-only step cannot repair or launch a job.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum ReadOnly {
    /// Serve the cached results and reapply the requested filter.
    Serve,
    /// Diagnose the unusable cache.
    Refuse,
}

/// A resumable step can repair failed rows or inspect an interrupted run.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Resume {
    /// Serve the cache without reattempting a resolved failure.
    Serve,
    /// Re-read the results to determine which failures remain.
    Repair,
    /// Check the manifest for evidence before requesting any computation.
    InspectManifest,
}

fn stores_backfills(policy: FailurePolicy) -> bool {
    match policy {
        FailurePolicy::Best => true,
        FailurePolicy::Stop | FailurePolicy::Skip => false,
    }
}

fn compatible(hit: Hit, current: FailurePolicy) -> bool {
    match hit {
        Hit::Clean => true,
        Hit::Failures(None) => false,
        Hit::Failures(Some(stored)) => stores_backfills(stored) == stores_backfills(current),
    }
}

/// Pending failures alone never stop a cache-only prefix.
#[must_use]
pub fn cache_only(hit: Option<Hit>, current: FailurePolicy) -> ReadOnly {
    match hit {
        Some(hit) if compatible(hit, current) => ReadOnly::Serve,
        Some(_) | None => ReadOnly::Refuse,
    }
}

/// Repair a hit when the policy changes the survivors or leaves failures pending.
#[must_use]
pub fn resume(hit: Option<Hit>, current: FailurePolicy) -> Resume {
    match hit {
        None => Resume::InspectManifest,
        Some(Hit::Clean) => Resume::Serve,
        Some(hit) if current == FailurePolicy::Stop || !compatible(hit, current) => Resume::Repair,
        Some(Hit::Failures(_)) => Resume::Serve,
    }
}

/// What the existing manifest reader observed, at the applicable provenance grain.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Manifest {
    /// No manifest on disk.
    Absent,
    /// A valid manifest without jobs.
    Empty,
    /// The manifest names jobs but has no row keys or whole-product stamp.
    Legacy,
    /// The recorded keys still need to be checked against current inputs.
    Stamped,
}

/// How to proceed after a miss or explicit rebuild request.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum ManifestDecision {
    /// Resume has no prior jobs to adopt.
    FullRun,
    /// Compare the actual keys and inspect the outputs.
    Inspect,
    /// Only an explicit rebuild may adopt legacy evidence.
    RefuseUnstamped,
    /// A rebuild needs a manifest.
    RefuseAbsent,
}

/// A missing manifest and one without stamps have distinct recovery paths.
#[must_use]
pub const fn manifest(mode: Recovery, state: Manifest) -> ManifestDecision {
    match (mode, state) {
        (Recovery::Resume, Manifest::Absent | Manifest::Empty) => ManifestDecision::FullRun,
        (Recovery::Resume, Manifest::Legacy) => ManifestDecision::RefuseUnstamped,
        (Recovery::Rebuild, Manifest::Absent) => ManifestDecision::RefuseAbsent,
        (Recovery::Rebuild, Manifest::Empty | Manifest::Legacy)
        | (Recovery::Resume | Recovery::Rebuild, Manifest::Stamped) => ManifestDecision::Inspect,
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use FailurePolicy::{Best, Skip, Stop};

    #[test]
    fn identities_must_match_exactly() {
        assert!(matches(Some("row"), "row"));
        assert!(!matches(Some("ROW"), "row"));
        assert!(!matches(None, ""));
    }

    #[test]
    fn a_miss_never_authorizes_immediate_submission() {
        assert_eq!(resume(None, Stop), Resume::InspectManifest);
        assert_eq!(cache_only(None, Best), ReadOnly::Refuse);
    }

    #[test]
    fn clean_caches_ignore_policy_edits() {
        for policy in [Stop, Skip, Best] {
            assert_eq!(cache_only(Some(Hit::Clean), policy), ReadOnly::Serve);
            assert_eq!(resume(Some(Hit::Clean), policy), Resume::Serve);
        }
    }

    #[test]
    fn compatible_failures_are_pending_only_on_resumable_stop_steps() {
        for stored in [Skip, Stop] {
            let hit = Some(Hit::Failures(Some(stored)));
            assert_eq!(cache_only(hit, Stop), ReadOnly::Serve);
            assert_eq!(resume(hit, Stop), Resume::Repair);
            assert_eq!(resume(hit, Skip), Resume::Serve);
        }
        assert_eq!(resume(Some(Hit::Failures(Some(Best))), Best), Resume::Serve);
    }

    #[test]
    fn a_conflict_requires_repair_or_refusal() {
        for (stored, current) in [(Some(Best), Skip), (Some(Stop), Best), (None, Skip)] {
            let hit = Some(Hit::Failures(stored));
            assert_eq!(resume(hit, current), Resume::Repair);
            assert_eq!(cache_only(hit, current), ReadOnly::Refuse);
        }
    }

    #[test]
    fn rebuilding_never_runs_a_job_even_without_a_stamp() {
        use ManifestDecision::{FullRun, Inspect, RefuseAbsent, RefuseUnstamped};
        for (state, on_resume, on_rebuild) in [
            (Manifest::Absent, FullRun, RefuseAbsent),
            (Manifest::Empty, FullRun, Inspect),
            (Manifest::Legacy, RefuseUnstamped, Inspect),
            (Manifest::Stamped, Inspect, Inspect),
        ] {
            assert_eq!(manifest(Recovery::Resume, state), on_resume);
            assert_eq!(manifest(Recovery::Rebuild, state), on_rebuild);
        }
    }
}

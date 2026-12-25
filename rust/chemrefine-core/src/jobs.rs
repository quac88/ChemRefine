//! Per-scope job accounting. Only identities, status flags and positions cross
//! the boundary. The executor retains the structures, failures and files.

use std::collections::{BTreeMap, BTreeSet};

/// Opaque identity within a manifest. Never derive an origin from a job path.
pub type Id = Vec<u8>;

/// The original frames to emit and whether the latest report has a failure.
#[derive(Debug, Default, PartialEq, Eq)]
pub struct Outcome {
    /// Successful indices across all attempts, including good siblings of a retry.
    pub successes: Vec<usize>,
    /// Only the most recent failure is still pending.
    pub failed: bool,
}

#[derive(Debug, Default)]
struct Entry {
    frames: usize,
    outcome: Outcome,
}

/// One root batch or one parent's child round. Dropping it ends its retry budget.
#[derive(Debug)]
pub struct Ledger {
    manifest: Vec<Id>,
    writable: bool,
    entries: BTreeMap<Id, Entry>,
    attempted: BTreeSet<Id>,
    rounds: BTreeSet<Id>,
}

impl Ledger {
    /// Keep manifest order even when completions arrive in another order.
    #[must_use]
    pub fn new(manifest: Vec<Id>, writable: bool) -> Self {
        Self {
            manifest,
            writable,
            entries: BTreeMap::new(),
            attempted: BTreeSet::new(),
            rounds: BTreeSet::new(),
        }
    }

    /// A whole-job resubmission supersedes every frame. A convergence retry
    /// instead appends to that origin and does not call this method.
    pub fn restart(&mut self, origin: &[u8]) -> bool {
        self.entries.remove(origin).is_some()
    }

    /// Check record permissions without accepting a report whose write may fail.
    #[must_use]
    pub fn may_write(&self, has_frames: bool) -> bool {
        self.writable && has_frames
    }

    /// Accept a completed report after any required record writes, including empty reports.
    /// Each pair is (explicitly abnormal termination, explicitly unconverged).
    /// Return the append offset for this attempt.
    pub fn report(&mut self, origin: Id, flags: &[(bool, bool)], failed: bool) -> usize {
        let entry = self.entries.entry(origin).or_default();
        let start = entry.frames;
        for &(abnormal, unconverged) in flags {
            if !abnormal && !unconverged {
                entry.outcome.successes.push(entry.frames);
            }
            entry.frames += 1;
        }
        entry.outcome.failed = failed;
        start
    }

    /// Missing reports are distinct from completed jobs with no successful frames.
    pub fn outcomes(&self) -> impl Iterator<Item = Option<&Outcome>> {
        self.manifest
            .iter()
            .map(|origin| self.entries.get(origin).map(|entry| &entry.outcome))
    }

    /// Has this origin consumed its convergence retry in this scope?
    #[must_use]
    pub fn spent(&self, origin: &[u8]) -> bool {
        self.attempted.contains(origin)
    }

    /// Claim one retry against the original job, even if a child frame is submitted.
    pub fn claim(&mut self, origin: Id) -> bool {
        self.attempted.insert(origin)
    }

    /// A failed frame or a parent with an existing round cannot earn another.
    #[must_use]
    pub fn eligible(&self, parent: &[u8], successful: bool) -> bool {
        successful && !self.rounds.contains(parent)
    }

    /// A parent for which the engine declined to produce children is never registered.
    pub fn register_round(&mut self, parent: Id) -> bool {
        self.rounds.insert(parent)
    }
}

/// Partition a recovery batch by position, preserving repeated IDs and input order.
/// Flags indicate a convergence failure and the presence of a restart geometry.
#[must_use]
pub fn batch_retries(failures: &[(bool, bool)]) -> Vec<usize> {
    failures
        .iter()
        .enumerate()
        .filter_map(|(i, &(unconverged, best))| (unconverged && best).then_some(i))
        .collect()
}

/// Identity and normalized numeric suffix of one result, without scientific data.
pub struct Frame {
    /// A one-to-one result can itself be a parent in the preceding step.
    pub id: Id,
    /// Used when the result ID is not in the preceding step.
    pub parent: Option<Id>,
    /// Python normalizes decimal suffixes of arbitrary precision. Empty means unnumbered.
    pub number: String,
}

/// Stable permutation for cache storage, separate from manifest-order emission.
#[must_use]
pub fn parent_order(parents: &[Id], frames: &[Frame]) -> Vec<usize> {
    let index: BTreeMap<_, _> = parents.iter().enumerate().map(|(i, id)| (id, i)).collect();
    let mut order: Vec<_> = (0..frames.len()).collect();
    order.sort_by_cached_key(|&i| {
        let frame = &frames[i];
        let owner = index
            .get(&frame.id)
            .or_else(|| frame.parent.as_ref().and_then(|parent| index.get(parent)))
            .copied()
            .unwrap_or(index.len());
        (owner, frame.number.len(), frame.number.as_str())
    });
    order
}

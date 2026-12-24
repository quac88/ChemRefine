//! CPU and GPU policy for one scheduler snapshot. No clocks, device probes or job submission.

use std::collections::{BTreeMap, BTreeSet};

/// Demand for one job, or the remaining capacity of a queue.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct Resources {
    /// Total cores, including every task's threads.
    pub cores: u64,
    /// Number of GPUs charged to the job.
    pub gpus: u64,
}

impl Resources {
    fn subtract(self, used: Self) -> Option<Self> {
        Some(Self {
            cores: self.cores.checked_sub(used.cores)?,
            gpus: self.gpus.checked_sub(used.gpus)?,
        })
    }

    /// Check both limits without overflowing even when the queue is already over budget.
    #[must_use]
    pub fn admits(self, active: impl IntoIterator<Item = Self>, request: Self) -> bool {
        active
            .into_iter()
            .try_fold(self, Self::subtract)
            .and_then(|free| free.subtract(request))
            .is_some()
    }
}

/// Refusals correspond to the executor's existing preflight diagnostics.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Refusal {
    /// Zero tasks or threads cannot describe a job.
    Layout,
    /// One complete job cannot fit the core budget.
    Cores,
    /// A local job can be pinned to only one GPU.
    LocalDevices,
    /// One complete job cannot fit the configured GPU budget.
    Gpus,
}

/// Validate a layout and return the full charge without clamping the engine's shape.
///
/// # Errors
/// Reject impossible requests in the same order as Python, including an overflowing product.
pub fn layout(
    tasks: u64,
    threads: u64,
    gpus: u64,
    cores_limit: u64,
    gpu_limit: Option<u64>,
    local: bool,
) -> Result<Resources, Refusal> {
    if tasks == 0 || threads == 0 {
        return Err(Refusal::Layout);
    }
    let cores = tasks.checked_mul(threads).ok_or(Refusal::Cores)?;
    if cores > cores_limit {
        return Err(Refusal::Cores);
    }
    if local && gpus > 1 {
        return Err(Refusal::LocalDevices);
    }
    if gpu_limit.is_some_and(|limit| gpus > limit) {
        return Err(Refusal::Gpus);
    }
    Ok(Resources { cores, gpus })
}

/// One group of concurrent SLURM arrays. All must drain before the next group starts.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct Wave {
    /// Number of consecutive manifests to submit.
    pub arrays: u64,
    /// Positive per-array task limit for sbatch.
    pub per_array: u64,
}

/// Split available job slots among as many remaining arrays as can share them.
/// An absent GPU limit means SLURM controls placement without a ChemRefine cap.
/// Returns `None` for an empty batch or when even one task cannot run.
#[must_use]
pub fn wave(
    job: Resources,
    cores_limit: u64,
    gpu_limit: Option<u64>,
    remaining: u64,
) -> Option<Wave> {
    let mut slots = cores_limit.checked_div(job.cores)?;
    if let Some(gpu_slots) = gpu_limit.and_then(|limit| limit.checked_div(job.gpus)) {
        slots = slots.min(gpu_slots);
    }
    let arrays = remaining.min(slots);
    Some(Wave {
        arrays,
        per_array: slots.checked_div(arrays)?,
    })
}

/// Index of the first granted token not currently held by a GPU job.
/// Tokens are opaque, including UUIDs, MIG handles and non-UTF-8 names.
#[must_use]
pub fn device(granted: &[Vec<u8>], held: &[Vec<u8>]) -> Option<usize> {
    let used: BTreeSet<_> = held.iter().collect();
    granted.iter().position(|token| !used.contains(token))
}

/// Match completions to their original charges in poll order. Unknown or duplicate
/// receipts cannot free a resource twice. The caller retains ownership of live jobs.
#[must_use]
pub fn releases(active: &[(Vec<u8>, Resources)], finished: &[Vec<u8>]) -> Option<Vec<Resources>> {
    let mut jobs: BTreeMap<_, _> = active.iter().map(|(id, charge)| (id, *charge)).collect();
    if jobs.len() != active.len() {
        return None;
    }
    finished.iter().map(|id| jobs.remove(id)).collect()
}

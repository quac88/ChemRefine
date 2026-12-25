//! Routing after Python has resolved a step selector and checked NMS eligibility.

use std::fmt;
use std::num::NonZeroUsize;

/// Actions accepted by the recovery dispatcher, in its public vocabulary.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Action {
    /// Discard every step before starting the pipeline.
    Run,
    /// Attempt to reuse work from all steps.
    Resume,
    /// Discard one step and resume the workflow.
    Rerun,
    /// Repair pending failures from the target onwards.
    RerunErrors,
    /// Reparse an existing step from disk.
    RebuildCache,
    /// Reparse the selected normal-mode sampling step.
    RebuildNms,
}

/// The execution rules of a step, including the modes that cannot submit.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum StepMode {
    /// Ignore previously cached results.
    Execute,
    /// Reuse valid results and repair pending work.
    Resume,
    /// Serve a usable cache or refuse the step.
    CacheOnly,
    /// Reparse existing outputs, including any outstanding failures.
    Rebuild,
}

impl StepMode {
    /// Whether a step participates in submission preflight and can launch work.
    #[must_use]
    pub const fn may_submit(self) -> bool {
        match self {
            Self::Execute | Self::Resume => true,
            Self::CacheOnly | Self::Rebuild => false,
        }
    }

    /// Whether the ordinary step driver handles this mode.
    #[must_use]
    pub const fn runs_through_run_step(self) -> bool {
        match self {
            Self::Execute | Self::Resume | Self::CacheOnly => true,
            Self::Rebuild => false,
        }
    }

    /// Whether pending failures under the stop policy may halt the pipeline.
    #[must_use]
    pub const fn can_halt(self) -> bool {
        match self {
            Self::Execute | Self::Resume | Self::Rebuild => true,
            Self::CacheOnly => false,
        }
    }
}

/// How to handle an unusable cache at this point in the workflow.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum ReportScope {
    /// Propagate the original error.
    Required,
    /// End a rebuild's trailing report on NoUsableCacheError only.
    BestEffort,
}

/// The target itself is still required. Later cached steps extend the CSV report.
#[must_use]
pub const fn report_scope(step: NonZeroUsize, stop_after: Option<NonZeroUsize>) -> ReportScope {
    match stop_after {
        Some(last) if step.get() > last.get() => ReportScope::BestEffort,
        _ => ReportScope::Required,
    }
}

/// A broken contract between the caller and the planner.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum PlanError {
    /// A workflow must contain at least one step.
    EmptyWorkflow,
    /// Step numbering must be exactly 1 through N in order.
    InvalidSequence,
    /// A scoped action requires a resolved target.
    MissingTarget,
    /// Python must strip ignored selectors from whole-workflow actions.
    UnexpectedTarget,
    /// A resolved target must be a member of the workflow.
    InvalidTarget,
}

impl fmt::Display for PlanError {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        f.write_str(match self {
            Self::EmptyWorkflow => "empty workflow",
            Self::InvalidSequence => "expected contiguous step numbers from 1",
            Self::MissingTarget => "missing resolved target",
            Self::UnexpectedTarget => "unexpected target for whole workflow",
            Self::InvalidTarget => "target outside workflow",
        })
    }
}

impl std::error::Error for PlanError {}

// Only checked targets reach these variants. A rebuild cannot carry discards
// or resume overrides, even if a new dispatcher action is added.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
enum Route {
    Run,
    Resume,
    Rerun(NonZeroUsize),
    RepairFrom(NonZeroUsize),
    Rebuild(NonZeroUsize),
}

/// A validated plan. All projections below come from one immutable route.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct Plan {
    route: Route,
    count: usize,
}

impl Plan {
    /// Check a normalized request without reading files or contacting an engine.
    ///
    /// # Errors
    ///
    /// Returns a [`PlanError`] for an invalid workflow or incompatible target.
    pub fn new(steps: &[usize], action: Action, target: Option<usize>) -> Result<Self, PlanError> {
        if steps.is_empty() {
            return Err(PlanError::EmptyWorkflow);
        }
        if steps.iter().copied().ne(1..=steps.len()) {
            return Err(PlanError::InvalidSequence);
        }
        let resolved = || {
            let n = target.ok_or(PlanError::MissingTarget)?;
            NonZeroUsize::new(n)
                .filter(|id| id.get() <= steps.len())
                .ok_or(PlanError::InvalidTarget)
        };
        let route = match action {
            Action::Run | Action::Resume if target.is_some() => {
                return Err(PlanError::UnexpectedTarget)
            }
            Action::Run => Route::Run,
            Action::Resume => Route::Resume,
            Action::Rerun => Route::Rerun(resolved()?),
            Action::RerunErrors => Route::RepairFrom(resolved()?),
            Action::RebuildCache | Action::RebuildNms => Route::Rebuild(resolved()?),
        };
        Ok(Self {
            route,
            count: steps.len(),
        })
    }

    /// Steps whose results and manifest Python must discard before pipeline entry.
    #[must_use]
    pub fn discards(self) -> Vec<usize> {
        match self.route {
            Route::Run => (1..=self.count).collect(),
            Route::Rerun(id) => vec![id.get()],
            Route::Resume | Route::RepairFrom(_) | Route::Rebuild(_) => Vec::new(),
        }
    }

    /// Default mode for steps without explicit overrides.
    #[must_use]
    pub const fn default_mode(self) -> StepMode {
        match self.route {
            Route::Run => StepMode::Execute,
            Route::Resume | Route::Rerun(_) => StepMode::Resume,
            Route::RepairFrom(_) | Route::Rebuild(_) => StepMode::CacheOnly,
        }
    }

    /// Ordered overrides. Steps after a failed job may never have run.
    #[must_use]
    pub fn overrides(self) -> Vec<(usize, StepMode)> {
        match self.route {
            Route::RepairFrom(id) => (id.get()..=self.count)
                .map(|step| (step, StepMode::Resume))
                .collect(),
            Route::Rebuild(id) => vec![(id.get(), StepMode::Rebuild)],
            Route::Run | Route::Resume | Route::Rerun(_) => Vec::new(),
        }
    }

    /// The last required step when reporting the tail of a rebuild.
    #[must_use]
    pub const fn stop_after(self) -> Option<NonZeroUsize> {
        match self.route {
            Route::Rebuild(id) => Some(id),
            Route::Run | Route::Resume | Route::Rerun(_) | Route::RepairFrom(_) => None,
        }
    }
}

//! Pure workflow decisions. Callers resolve selectors and own every external effect.
#![forbid(unsafe_code)]
#![deny(missing_docs)]

pub mod cache;
pub mod commit;
pub mod evidence;
pub mod handoff;
pub mod integrity;
pub mod jobs;
pub mod ownership;
mod plan;
pub mod provenance;
pub mod resolution;
pub mod resources;
pub mod retry;
pub mod scientific;
mod transition;

pub use plan::{report_scope, Action, Plan, PlanError, ReportScope, StepMode};
pub use transition::{after_step, FailurePolicy, Ledger, Transition};

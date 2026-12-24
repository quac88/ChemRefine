//! Convert the failure vocabulary at the private Python boundary.

use chemrefine_core::retry::{retention, retry, FailureKind, Retention, Retry, Stage};
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;

use super::failure_policy;

/// Classify a failed row using its enum name, independent of its human-readable reason.
#[pyfunction]
fn retry_v2(
    stage: &str,
    kind: &str,
    has_best: bool,
    stale: bool,
    spent: bool,
) -> PyResult<&'static str> {
    let stage = match stage {
        "recover" => Stage::Recover { stale },
        "fresh" | "retry" if stale => {
            return Err(PyValueError::new_err("stale rows require recovery"))
        }
        "fresh" => Stage::Fresh,
        "retry" => Stage::Retry,
        _ => return Err(PyValueError::new_err("unknown retry stage")),
    };
    let kind = match kind {
        "MISSING_OUTPUT" => FailureKind::MissingOutput,
        "UNPARSEABLE" => FailureKind::Unparseable,
        "UNREADABLE" => FailureKind::Unreadable,
        "NOT_TERMINATED_NORMALLY" => FailureKind::NotTerminatedNormally,
        "NOT_CONVERGED" => FailureKind::NotConverged,
        "UNRESOLVED_NMS" => FailureKind::UnresolvedNms,
        "UNPROMOTED_NMS" => FailureKind::UnpromotedNms,
        "FAILED" => FailureKind::Failed,
        _ => return Err(PyValueError::new_err("unknown failure kind")),
    };
    Ok(match retry(stage, kind, has_best, spent) {
        Retry::Keep => "keep",
        Retry::Resubmit => "resubmit",
        Retry::FromBest => "retry-best",
    })
}

/// Select the source of a failure backfill without copying Python structures.
#[pyfunction]
fn policy_v2(policy: &str, has_best: bool, has_input: bool) -> PyResult<&'static str> {
    Ok(
        match retention(failure_policy(policy)?, has_best, has_input) {
            Retention::Successes => "successes",
            Retention::Best => "best",
            Retention::Input => "input",
            Retention::Unavailable => "unavailable",
        },
    )
}

pub(super) fn register(module: &Bound<'_, PyModule>) -> PyResult<()> {
    module.add_function(wrap_pyfunction!(retry_v2, module)?)?;
    module.add_function(wrap_pyfunction!(policy_v2, module)?)
}

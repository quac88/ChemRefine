//! The executor supplies observations and retains the original files and exceptions.
use chemrefine_core::integrity::{self, Parse, Scope};
use chemrefine_core::retry::FailureKind;
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;

#[pyfunction]
fn component_v8(id: &[u8]) -> bool {
    integrity::component(id)
}

#[pyfunction]
fn manifest_path_v8(absolute: bool, parts: Vec<Vec<u8>>, contained: bool) -> bool {
    integrity::manifest_path(absolute, &parts, contained)
}

#[pyfunction]
fn replacement_v8(same_file: bool, single_link: bool, complete: bool) -> bool {
    integrity::replace(same_file, single_link, complete)
}

#[pyfunction]
fn dependencies_v8(scope: &str, options: bool, auxiliary: bool) -> PyResult<Vec<&'static str>> {
    let key = match scope {
        "row" => Scope::Row { options, auxiliary },
        _ if options || auxiliary => {
            return Err(PyValueError::new_err("file digests belong to rows"))
        }
        "step" => Scope::Step,
        "resolution" => Scope::Resolution,
        "criterion" => Scope::Criterion,
        "search" => Scope::Search,
        _ => return Err(PyValueError::new_err("unknown dependency scope")),
    };
    Ok(integrity::dependencies(key))
}

#[pyfunction]
fn input_conflict_v8(rows: Vec<(bool, bool, bool)>) -> bool {
    integrity::conflict(&rows)
}

#[pyfunction]
fn diagnostic_v8(
    source: &str,
    terminated: Option<bool>,
    converged: Option<bool>,
) -> PyResult<&'static str> {
    let parse = match source {
        "frame" => Parse::Frame {
            terminated,
            converged,
        },
        _ if terminated.is_some() || converged.is_some() => {
            return Err(PyValueError::new_err("unexpected frame flags"))
        }
        "missing" => Parse::Missing,
        "denied" => Parse::Denied,
        "stopped" => Parse::Stopped,
        "invalid" => Parse::Invalid,
        _ => return Err(PyValueError::new_err("unknown parser status")),
    };
    Ok(match integrity::classify(parse) {
        FailureKind::MissingOutput => "MISSING_OUTPUT",
        FailureKind::Unreadable => "UNREADABLE",
        FailureKind::NotTerminatedNormally => "NOT_TERMINATED_NORMALLY",
        FailureKind::Unparseable => "UNPARSEABLE",
        FailureKind::NotConverged => "NOT_CONVERGED",
        FailureKind::Failed => "FAILED",
        FailureKind::UnresolvedNms | FailureKind::UnpromotedNms => {
            return Err(PyValueError::new_err("resolution precedes no parse"))
        }
    })
}

#[pyfunction]
fn abnormal_v8(footer_ok: Option<bool>, cut_short: bool) -> bool {
    integrity::abnormal(footer_ok, cut_short)
}

pub(super) fn register(module: &Bound<'_, PyModule>) -> PyResult<()> {
    module.add_function(wrap_pyfunction!(component_v8, module)?)?;
    module.add_function(wrap_pyfunction!(manifest_path_v8, module)?)?;
    module.add_function(wrap_pyfunction!(replacement_v8, module)?)?;
    module.add_function(wrap_pyfunction!(dependencies_v8, module)?)?;
    module.add_function(wrap_pyfunction!(input_conflict_v8, module)?)?;
    module.add_function(wrap_pyfunction!(diagnostic_v8, module)?)?;
    module.add_function(wrap_pyfunction!(abnormal_v8, module)?)
}

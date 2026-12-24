//! Convert existing manifest and product observations for the private test binding.

use std::collections::BTreeMap;

use chemrefine_core::provenance::{
    self, Evidence, ProductDecision, ProductMode, Recovery, StampDecision,
};
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::types::{PyList, PyTuple};

/// Return changed-or-new, foreign and missing IDs in order.
#[pyfunction]
fn rows_v2(
    py: Python<'_>,
    current: BTreeMap<String, String>,
    stored: BTreeMap<String, String>,
) -> PyResult<Bound<'_, PyTuple>> {
    let diff = provenance::rows(&current, &stored);
    PyTuple::new(
        py,
        [
            PyList::new(py, diff.changed)?,
            PyList::new(py, diff.foreign)?,
            PyList::new(py, diff.missing)?,
        ],
    )
}

#[pyfunction]
fn search_conflict_v2(nms_capable_and_enabled: bool, stored: &str, current: &str) -> bool {
    provenance::search_conflict(nms_capable_and_enabled, stored, current)
}

#[pyfunction]
fn artifact_stamp_v2(mode: &str, stored: &str, current: &str) -> PyResult<&'static str> {
    let mode = match mode {
        "resume" => Recovery::Resume,
        "rebuild" => Recovery::Rebuild,
        _ => return Err(PyValueError::new_err("unknown artifact recovery mode")),
    };
    Ok(match provenance::artifact_stamp(mode, stored, current) {
        StampDecision::Inspect => "inspect",
        StampDecision::RefuseUnstamped => "refuse-unstamped",
        StampDecision::RefuseMismatch => "refuse-mismatch",
        StampDecision::Run => "run",
    })
}

#[pyfunction]
fn product_v2(mode: &str, evidence: &str) -> PyResult<&'static str> {
    let mode = match mode {
        "execute" => ProductMode::Execute,
        "resume" => ProductMode::Resume,
        "rebuild" => ProductMode::Rebuild,
        _ => return Err(PyValueError::new_err("unknown product mode")),
    };
    let evidence = match evidence {
        "complete" => Evidence::Complete,
        "unverified" => Evidence::Unverified,
        "failed" => Evidence::Failed,
        _ => return Err(PyValueError::new_err("unknown product evidence")),
    };
    Ok(match provenance::product(mode, evidence) {
        ProductDecision::Adopt => "adopt",
        ProductDecision::Warn => "warn",
        ProductDecision::Run => "run",
        ProductDecision::Refuse => "refuse",
    })
}

pub(super) fn register(module: &Bound<'_, PyModule>) -> PyResult<()> {
    module.add_function(wrap_pyfunction!(rows_v2, module)?)?;
    module.add_function(wrap_pyfunction!(search_conflict_v2, module)?)?;
    module.add_function(wrap_pyfunction!(artifact_stamp_v2, module)?)?;
    module.add_function(wrap_pyfunction!(product_v2, module)?)?;
    Ok(())
}

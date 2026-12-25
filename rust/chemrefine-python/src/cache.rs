//! Translate Python's already-read observations without accessing the filesystem.

use chemrefine_core::cache::{self, Hit, Manifest, ManifestDecision, ReadOnly, Resume};
use chemrefine_core::commit::{self, Completed, Next};
use chemrefine_core::provenance::Recovery;
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::types::{PyInt, PyTuple};

use super::failure_policy;

#[pyfunction]
fn fingerprint_v2(stored: Option<&str>, expected: &str) -> bool {
    cache::matches(stored, expected)
}

#[pyfunction]
fn cache_v2(
    mode: &str,
    stored: Option<&str>,
    current: &str,
    failed: bool,
) -> PyResult<&'static str> {
    let current = failure_policy(current)?;
    let hit = match (stored, failed) {
        (None, true) => {
            return Err(PyValueError::new_err(
                "a cache miss has no ledger observation",
            ))
        }
        (None, false) => None,
        (Some(_), false) => Some(Hit::Clean),
        // Unknown historical policy names conflict with every current policy.
        (Some(stored), true) => Some(Hit::Failures(failure_policy(stored).ok())),
    };
    match mode {
        "cache-only" => Ok(match cache::cache_only(hit, current) {
            ReadOnly::Serve => "serve",
            ReadOnly::Refuse => "refuse",
        }),
        "resume" => Ok(match cache::resume(hit, current) {
            Resume::Serve => "serve",
            Resume::Repair => "repair",
            Resume::InspectManifest => "manifest",
        }),
        _ => Err(PyValueError::new_err("mode does not read the cache")),
    }
}

#[pyfunction]
fn manifest_v2(mode: &str, state: &str) -> PyResult<&'static str> {
    let mode = match mode {
        "resume" => Recovery::Resume,
        "rebuild" => Recovery::Rebuild,
        _ => return Err(PyValueError::new_err("unknown manifest recovery mode")),
    };
    let state = match state {
        "absent" => Manifest::Absent,
        "empty" => Manifest::Empty,
        "legacy" => Manifest::Legacy,
        "stamped" => Manifest::Stamped,
        _ => return Err(PyValueError::new_err("unknown manifest observation")),
    };
    Ok(match cache::manifest(mode, state) {
        ManifestDecision::FullRun => "full-run",
        ManifestDecision::Inspect => "inspect",
        ManifestDecision::RefuseUnstamped => "refuse-unstamped",
        ManifestDecision::RefuseAbsent => "refuse-absent",
    })
}

/// Interpret acknowledgements, never paths, ledger contents or scientific data.
#[pyfunction]
fn commit_v3(
    failures: &Bound<'_, PyInt>,
    merged: Option<&Bound<'_, PyInt>>,
    completed: &Bound<'_, PyTuple>,
) -> PyResult<&'static str> {
    let count = |value: &Bound<'_, PyInt>| {
        if !value.is_exact_instance_of::<PyInt>() {
            return Err(pyo3::exceptions::PyTypeError::new_err(
                "expected an integer record count",
            ));
        }
        value.extract::<usize>()
    };
    let mut history = Vec::with_capacity(4);
    if completed.len() > 4 {
        return Err(PyValueError::new_err("too many commit acknowledgements"));
    }
    for item in completed.iter() {
        history.push(match item.extract::<&str>()? {
            "merge" => Completed::Merge,
            "prepare" => Completed::Prepare,
            "arrays" => Completed::Arrays,
            "metadata" => Completed::Metadata,
            _ => return Err(PyValueError::new_err("unknown commit acknowledgement")),
        });
    }
    let next = commit::next(count(failures)?, merged.map(count).transpose()?, &history)
        .map_err(|_| PyValueError::new_err("invalid cache commit sequence"))?;
    Ok(match next {
        Next::Perform(Completed::Merge) => "merge",
        Next::Perform(Completed::Prepare) => "prepare",
        Next::Perform(Completed::Arrays) => "arrays",
        Next::Perform(Completed::Metadata) => "metadata",
        Next::Keep => "keep",
        Next::Replace => "replace",
        Next::Clear => "clear",
    })
}

pub(super) fn register(module: &Bound<'_, PyModule>) -> PyResult<()> {
    module.add_function(wrap_pyfunction!(commit_v3, module)?)?;
    module.add_function(wrap_pyfunction!(fingerprint_v2, module)?)?;
    module.add_function(wrap_pyfunction!(cache_v2, module)?)?;
    module.add_function(wrap_pyfunction!(manifest_v2, module)?)
}

//! Private, effect-free adapter for NMS and artifact evidence.

use chemrefine_core::resolution::{self, Choice, Completion, Effect, Receipt};
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::types::PyInt;

#[pyfunction]
#[pyo3(signature = (child, stopped, imaginary, target))]
fn stationary_v8(
    child: bool,
    stopped: bool,
    imaginary: Option<&Bound<'_, PyInt>>,
    target: Option<&Bound<'_, PyInt>>,
) -> PyResult<bool> {
    Ok(resolution::stationary(
        child,
        stopped,
        imaginary.map(super::step_number).transpose()?,
        target.map(super::step_number).transpose()?,
    ))
}

#[pyfunction]
fn nms_choice_v8(
    random: bool,
    resolved: bool,
    energies: Vec<Option<f64>>,
) -> (&'static str, Option<usize>) {
    match resolution::choose(random, resolved, &energies) {
        Choice::FanOut => ("fanout", None),
        Choice::Promote(i) => ("promote", Some(i)),
        Choice::Unresolved(i) => ("unresolved", i),
    }
}

#[pyfunction]
fn nms_record_v8(stored: Option<Vec<u8>>, requested: Vec<u8>) -> bool {
    resolution::inspect_record(stored.as_deref(), &requested)
}

#[pyfunction]
fn promotion_v8(completed: Vec<String>) -> PyResult<&'static str> {
    let history = completed
        .iter()
        .map(|name| match name.as_str() {
            "record" => Ok(Effect::Record),
            "seal" => Ok(Effect::Seal),
            "promote" => Ok(Effect::Promote),
            "geometry" => Ok(Effect::Geometry),
            _ => Err(PyValueError::new_err("unknown promotion operation")),
        })
        .collect::<PyResult<Vec<_>>>()?;
    match resolution::next(&history) {
        Some(Effect::Record) => Ok("record"),
        Some(Effect::Seal) => Ok("seal"),
        Some(Effect::Promote) => Ok("promote"),
        Some(Effect::Geometry) => Ok("geometry"),
        None => Err(PyValueError::new_err("invalid promotion history")),
    }
}

type Row = (Vec<u8>, Option<Vec<u8>>);

#[pyfunction]
fn reattempt_v8(
    failed: Vec<Vec<u8>>,
    jobs: Vec<Vec<u8>>,
    rows: Vec<Row>,
) -> (Vec<usize>, Vec<usize>) {
    resolution::reattempt(&failed, &jobs, &rows)
}

#[pyfunction]
fn completion_v8(
    present: bool,
    receipts: Vec<Option<(bool, bool)>>,
) -> (&'static str, Option<usize>) {
    let status: Vec<_> = receipts
        .into_iter()
        .map(|entry| match entry {
            None => Receipt::Missing,
            Some((false, _)) => Receipt::Failed,
            Some((true, true)) => Receipt::ScratchKept,
            Some((true, false)) => Receipt::Returned,
        })
        .collect();
    match resolution::completion(present, &status) {
        Completion::Absent => ("absent", None),
        Completion::NoJob => ("no-job", None),
        Completion::Complete => ("complete", None),
        Completion::Unreported(i) => ("unreported", Some(i)),
        Completion::ScratchKept(i) => ("scratch", Some(i)),
        Completion::Failed(i) => ("failed", Some(i)),
    }
}

pub(super) fn register(module: &Bound<'_, PyModule>) -> PyResult<()> {
    module.add_function(wrap_pyfunction!(stationary_v8, module)?)?;
    module.add_function(wrap_pyfunction!(nms_choice_v8, module)?)?;
    module.add_function(wrap_pyfunction!(nms_record_v8, module)?)?;
    module.add_function(wrap_pyfunction!(promotion_v8, module)?)?;
    module.add_function(wrap_pyfunction!(reattempt_v8, module)?)?;
    module.add_function(wrap_pyfunction!(completion_v8, module)?)
}

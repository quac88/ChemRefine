//! Keep each native ledger owned by the lifetime of its Python job scope.

use chemrefine_core::jobs::{self, Frame, Id, Ledger};
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;

#[pyclass]
struct JobLedger(Ledger);

#[pymethods]
impl JobLedger {
    fn restart(&mut self, origin: &[u8]) -> bool {
        self.0.restart(origin)
    }

    fn may_write(&self, has_frames: bool) -> bool {
        self.0.may_write(has_frames)
    }

    fn report(&mut self, origin: Id, flags: Vec<(bool, bool)>, failed: bool) -> usize {
        self.0.report(origin, &flags, failed)
    }

    fn emit(&self) -> Vec<Option<(Vec<usize>, bool)>> {
        self.0
            .outcomes()
            .map(|row| row.map(|r| (r.successes.clone(), r.failed)))
            .collect()
    }

    fn spent(&self, origin: &[u8]) -> bool {
        self.0.spent(origin)
    }

    fn claim(&mut self, origin: Id) -> bool {
        self.0.claim(origin)
    }

    fn eligible(&self, parent: &[u8], successful: bool) -> bool {
        self.0.eligible(parent, successful)
    }

    fn register_round(&mut self, parent: Id) -> bool {
        self.0.register_round(parent)
    }
}

#[pyfunction]
fn jobs_v4(manifest: Vec<Id>, writable: bool) -> JobLedger {
    JobLedger(Ledger::new(manifest, writable))
}

#[pyfunction]
fn batch_retries_v4(failures: Vec<(bool, bool)>) -> Vec<usize> {
    jobs::batch_retries(&failures)
}

#[pyfunction]
fn parent_order_v4(parents: Vec<Id>, rows: Vec<(Id, Option<Id>, String)>) -> PyResult<Vec<usize>> {
    let frames = rows
        .into_iter()
        .map(|(id, parent, number)| {
            if !number.bytes().all(|b| b.is_ascii_digit())
                || (number.len() > 1 && number.starts_with('0'))
            {
                return Err(PyValueError::new_err("invalid normalized frame number"));
            }
            Ok(Frame { id, parent, number })
        })
        .collect::<PyResult<Vec<_>>>()?;
    Ok(jobs::parent_order(&parents, &frames))
}

pub(super) fn register(module: &Bound<'_, PyModule>) -> PyResult<()> {
    module.add_function(wrap_pyfunction!(jobs_v4, module)?)?;
    module.add_function(wrap_pyfunction!(batch_retries_v4, module)?)?;
    module.add_function(wrap_pyfunction!(parent_order_v4, module)?)
}

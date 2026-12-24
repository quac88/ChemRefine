//! Only opaque identities and row maps cross this boundary.

use chemrefine_core::evidence::{self, Occurrence};
use pyo3::prelude::*;
use pyo3::types::PyInt;

#[pyfunction]
fn binding_v8(
    expected: &[u8],
    observed: &[u8],
    available: Vec<Occurrence>,
    selected: Vec<Occurrence>,
) -> Option<Vec<usize>> {
    evidence::binding(expected, observed, &available, &selected)
}

#[pyfunction]
fn inventory_v8(
    source: Vec<Vec<u8>>,
    additions: Vec<Vec<u8>>,
    evaluated: Vec<Vec<u8>>,
    rows: Vec<Option<Bound<'_, PyInt>>>,
) -> PyResult<Option<Vec<usize>>> {
    let rows = rows
        .iter()
        .map(|row| row.as_ref().map(super::step_number).transpose())
        .collect::<PyResult<Vec<_>>>()?;
    Ok(evidence::inventory(&source, &additions, &evaluated, &rows))
}

pub(super) fn register(module: &Bound<'_, PyModule>) -> PyResult<()> {
    module.add_function(wrap_pyfunction!(binding_v8, module)?)?;
    module.add_function(wrap_pyfunction!(inventory_v8, module)?)
}

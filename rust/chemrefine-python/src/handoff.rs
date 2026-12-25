//! Scientific consumer contracts operate on occurrence indices and evidence only.

use chemrefine_core::handoff::{self, Column, Link, Member, Modes, Parent};
use chemrefine_core::scientific::Pair;
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::types::PyInt;

use super::scientific::{energy_kind, indices, pair_name, Rows};

type Row = (Vec<u8>, Option<Vec<u8>>, [bool; 4]);

#[pyfunction]
fn selection_v7(
    rows: Vec<Row>,
    energy: Option<&str>,
    grouped: bool,
) -> PyResult<(Vec<Vec<usize>>, Vec<usize>)> {
    let rows: Vec<_> = rows
        .into_iter()
        .map(|(id, parent, energies)| Member {
            id,
            parent,
            energies,
        })
        .collect();
    let plan = handoff::selection(&rows, energy.map(energy_kind).transpose()?, grouped);
    Ok((plan.groups, plan.missing))
}

#[pyfunction]
fn parents_v7(selected: Vec<Parent>, required: Vec<Parent>) -> &'static str {
    match handoff::parents(&selected, &required) {
        Link::Match => "match",
        Link::Unverified => "unverified",
        Link::Count => "count",
        Link::Order => "order",
        Link::Revision => "revision",
    }
}

#[pyfunction]
fn training_v7(
    rows: Vec<String>,
    require_verified: bool,
) -> PyResult<Option<(usize, &'static str)>> {
    let pairs = rows
        .iter()
        .map(|status| match status.as_str() {
            "match" => Ok(Pair::Match),
            "missing-energy" => Ok(Pair::MissingEnergy),
            "missing-forces" => Ok(Pair::MissingForces),
            "unverified" => Ok(Pair::Unverified),
            "conflict" => Ok(Pair::Conflict),
            _ => Err(PyValueError::new_err("unknown training evidence")),
        })
        .collect::<PyResult<Vec<_>>>()?;
    Ok(handoff::training(&pairs, require_verified).map(|(i, reason)| (i, pair_name(reason))))
}

#[pyfunction]
fn partition_v7(
    total: &Bound<'_, PyInt>,
    validation: &Bound<'_, PyInt>,
    test: &Bound<'_, PyInt>,
    requested: bool,
) -> PyResult<Option<(usize, usize)>> {
    Ok(handoff::partition(
        super::step_number(total)?,
        super::step_number(validation)?,
        super::step_number(test)?,
        requested,
    ))
}

#[pyfunction]
fn modes_v7(random: bool, tensor: bool, frequencies: bool) -> &'static str {
    match handoff::modes(random, tensor, frequencies) {
        Modes::Ready => "ready",
        Modes::MissingTensor => "missing-tensor",
        Modes::MissingFrequencies => "missing-frequencies",
    }
}

#[pyfunction]
fn column_v7(
    index: &Bound<'_, PyInt>,
    columns: &Bound<'_, PyInt>,
    positions: Rows<'_>,
    vector: Rows<'_>,
) -> PyResult<&'static str> {
    Ok(
        match handoff::column(
            super::step_number(index)?,
            super::step_number(columns)?,
            &indices(&positions)?,
            &indices(&vector)?,
        ) {
            Column::Ready => "ready",
            Column::Outside => "outside",
            Column::Shape => "shape",
        },
    )
}

pub(super) fn register(module: &Bound<'_, PyModule>) -> PyResult<()> {
    module.add_function(wrap_pyfunction!(selection_v7, module)?)?;
    module.add_function(wrap_pyfunction!(parents_v7, module)?)?;
    module.add_function(wrap_pyfunction!(training_v7, module)?)?;
    module.add_function(wrap_pyfunction!(partition_v7, module)?)?;
    module.add_function(wrap_pyfunction!(modes_v7, module)?)?;
    module.add_function(wrap_pyfunction!(column_v7, module)?)
}

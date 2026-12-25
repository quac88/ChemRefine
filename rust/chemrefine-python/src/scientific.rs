//! Translate private scientific metadata. Numerical arrays stay in Python.

use chemrefine_core::scientific::{self, AtomMap, Convention, Label, Pair, Provenance, Unit};
use pyo3::exceptions::{PyTypeError, PyValueError};
use pyo3::prelude::*;
use pyo3::types::PyInt;

pub(super) fn energy_kind(kind: &str) -> PyResult<scientific::EnergyKind> {
    use scientific::EnergyKind;
    Ok(match kind {
        "electronic" => EnergyKind::Electronic,
        "gibbs" => EnergyKind::Gibbs,
        "enthalpy" => EnergyKind::Enthalpy,
        "electronic_zero_point" => EnergyKind::ZeroPointCorrected,
        _ => return Err(PyValueError::new_err("invalid ranking energy")),
    })
}

#[pyfunction]
fn ranking_v6(kind: &str) -> PyResult<&'static str> {
    Ok(energy_kind(kind)?.field())
}

fn unit(token: &str) -> Option<Unit> {
    Some(match token {
        "hartree" => Unit::Hartree,
        "ev" => Unit::ElectronVolt,
        "kj/mol" => Unit::KilojouleMol,
        "kcal/mol" => Unit::KilocalorieMol,
        "angstrom" => Unit::Angstrom,
        "bohr" => Unit::Bohr,
        "hartree/bohr" => Unit::HartreePerBohr,
        "ev/angstrom" => Unit::EvPerAngstrom,
        _ => return None,
    })
}

#[pyfunction]
fn factor_v6(source: &str, target: &str, gradient_to_force: bool) -> Option<f64> {
    let convention = if gradient_to_force {
        Convention::GradientToForce
    } else {
        Convention::Scale
    };
    scientific::factor(unit(source)?, unit(target)?, convention)
}

#[pyfunction]
fn finite_v6(energies: [Option<f64>; 4], modes: Vec<f64>) -> bool {
    scientific::finite(
        energies.map(|e| e.map(scientific::Energy)),
        modes.into_iter().map(scientific::Wavenumber),
    )
}

#[pyfunction]
fn scientific_v6(frames: Vec<(Bound<'_, PyInt>, bool)>) -> PyResult<(Vec<usize>, Vec<usize>)> {
    let counts = frames
        .iter()
        .map(|(n, present)| Ok((super::step_number(n)?, *present)))
        .collect::<PyResult<Vec<_>>>()?;
    let layout =
        scientific::layout(&counts).ok_or_else(|| PyValueError::new_err("offset overflow"))?;
    Ok((layout.positions, layout.forces))
}

#[pyfunction]
fn lineage_v6(
    id: &str,
    parent: Option<&str>,
    count: &Bound<'_, PyInt>,
    index: &Bound<'_, PyInt>,
) -> PyResult<(String, Option<String>)> {
    scientific::lineage(
        id,
        parent,
        super::step_number(count)?,
        super::step_number(index)?,
    )
    .ok_or_else(|| PyValueError::new_err("frame outside fan-out"))
}

pub(super) type Rows<'py> = Vec<Bound<'py, PyInt>>;

#[pyfunction]
fn molecular_v6(
    source: &[u8],
    evaluated: &[u8],
    rows: Rows<'_>,
    charge: &Bound<'_, PyInt>,
    multiplicity: &Bound<'_, PyInt>,
) -> PyResult<bool> {
    if !charge.is_exact_instance_of::<PyInt>() || !multiplicity.is_exact_instance_of::<PyInt>() {
        return Err(PyTypeError::new_err(
            "expected integer charge and multiplicity",
        ));
    }
    let state = scientific::MolecularState {
        charge: charge.extract()?,
        multiplicity: multiplicity.extract()?,
    };
    Ok(state.compatible(source, evaluated, &indices(&rows)?))
}

pub(super) fn indices(rows: &[Bound<'_, PyInt>]) -> PyResult<Vec<usize>> {
    rows.iter().map(super::step_number).collect()
}

#[pyfunction]
fn compose_v6(
    ids: Vec<String>,
    rows: Rows<'_>,
    order: Rows<'_>,
) -> PyResult<(Vec<String>, Vec<usize>)> {
    let order = indices(&order)?;
    AtomMap::new(ids, indices(&rows)?)
        .and_then(|atoms| atoms.compose(&order))
        .map(AtomMap::into_parts)
        .ok_or_else(|| PyValueError::new_err("invalid atom correspondence"))
}

type References = (String, String, String, String, String, String);
type Property<'py> = (Option<References>, Vec<String>, Rows<'py>);

fn label<Q>((proof, ids, rows): Property<'_>) -> PyResult<Label<Q>> {
    let evidence =
        proof.map(
            |(source, geometry, state, settings, evaluation, attempt)| Provenance {
                source,
                geometry,
                state,
                settings,
                evaluation,
                attempt,
            },
        );
    Ok(Label::new(evidence, AtomMap::new(ids, indices(&rows)?)))
}

#[pyfunction]
fn pair_v6(energy: Option<Property<'_>>, forces: Option<Property<'_>>) -> PyResult<&'static str> {
    let verdict = scientific::pair(
        energy.map(label).transpose()?,
        forces.map(label).transpose()?,
    );
    Ok(pair_name(verdict))
}

pub(super) fn pair_name(verdict: Pair) -> &'static str {
    match verdict {
        Pair::MissingEnergy => "missing-energy",
        Pair::MissingForces => "missing-forces",
        Pair::Unverified => "unverified",
        Pair::Conflict => "conflict",
        Pair::Match => "match",
    }
}

pub(super) fn register(module: &Bound<'_, PyModule>) -> PyResult<()> {
    module.add_function(wrap_pyfunction!(finite_v6, module)?)?;
    module.add_function(wrap_pyfunction!(molecular_v6, module)?)?;
    module.add_function(wrap_pyfunction!(ranking_v6, module)?)?;
    module.add_function(wrap_pyfunction!(factor_v6, module)?)?;
    module.add_function(wrap_pyfunction!(scientific_v6, module)?)?;
    module.add_function(wrap_pyfunction!(lineage_v6, module)?)?;
    module.add_function(wrap_pyfunction!(compose_v6, module)?)?;
    module.add_function(wrap_pyfunction!(pair_v6, module)?)
}

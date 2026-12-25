//! Translate scheduler snapshots without retaining jobs or accessing devices.

use chemrefine_core::resources::{self, Refusal, Resources};
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;

type Pair = (u64, u64);

fn demand((cores, gpus): Pair) -> Resources {
    Resources { cores, gpus }
}

#[pyfunction]
fn layout_v5(
    tasks: u64,
    threads: u64,
    gpus: u64,
    cores_limit: u64,
    gpu_limit: Option<u64>,
    local: bool,
) -> &'static str {
    match resources::layout(tasks, threads, gpus, cores_limit, gpu_limit, local) {
        Ok(_) => "accept",
        Err(Refusal::Layout) => "layout",
        Err(Refusal::Cores) => "cores",
        Err(Refusal::LocalDevices) => "local-gpus",
        Err(Refusal::Gpus) => "gpus",
    }
}

#[pyfunction]
fn array_wave_v5(
    job: Pair,
    cores_limit: u64,
    gpu_limit: Option<u64>,
    remaining: u64,
) -> PyResult<Pair> {
    let wave = resources::wave(demand(job), cores_limit, gpu_limit, remaining)
        .ok_or_else(|| PyValueError::new_err("no array task can be scheduled"))?;
    Ok((wave.arrays, wave.per_array))
}

#[pyfunction]
fn admission_v5(budget: Pair, active: Vec<Pair>, request: Pair) -> bool {
    demand(budget).admits(active.into_iter().map(demand), demand(request))
}

#[pyfunction]
fn device_v5(granted: Vec<Vec<u8>>, held: Vec<Vec<u8>>) -> Option<usize> {
    resources::device(&granted, &held)
}

#[pyfunction]
fn release_v5(active: Vec<(Vec<u8>, Pair)>, finished: Vec<Vec<u8>>) -> PyResult<Vec<Pair>> {
    let charges: Vec<_> = active
        .into_iter()
        .map(|(id, pair)| (id, demand(pair)))
        .collect();
    let freed = resources::releases(&charges, &finished)
        .ok_or_else(|| PyValueError::new_err("unknown or duplicate job receipt"))?;
    Ok(freed.into_iter().map(|r| (r.cores, r.gpus)).collect())
}

pub(super) fn register(module: &Bound<'_, PyModule>) -> PyResult<()> {
    module.add_function(wrap_pyfunction!(layout_v5, module)?)?;
    module.add_function(wrap_pyfunction!(array_wave_v5, module)?)?;
    module.add_function(wrap_pyfunction!(admission_v5, module)?)?;
    module.add_function(wrap_pyfunction!(device_v5, module)?)?;
    module.add_function(wrap_pyfunction!(release_v5, module)?)
}

//! Typed ownership decisions over observations, with no access to locks or schedulers.

use chemrefine_core::ownership::{self, Fence, Wait, Worker};
use pyo3::prelude::*;

#[pyfunction]
fn lock_v8(same_host: bool, attempted: bool, alive: Option<bool>) -> bool {
    ownership::reclaim(same_host, attempted, alive)
}

#[pyfunction]
fn lock_match_v8(same_process: bool, same_thread: bool, same_record: bool) -> bool {
    ownership::reenter(same_process, same_thread, same_record)
}

#[pyfunction]
fn lease_update_v8(ids: Vec<Vec<u8>>) -> Vec<usize> {
    ownership::local_indices(&ids)
}

#[pyfunction]
fn local_lease_v8(same_host: bool, alive: Option<bool>) -> &'static str {
    match ownership::worker(same_host, alive) {
        Worker::Foreign => "foreign",
        Worker::Hold => "hold",
        Worker::Drained => "drained",
    }
}

#[pyfunction]
fn queue_fence_v8(reachable: bool, known: bool, busy: bool) -> &'static str {
    match ownership::fence(reachable, known, busy) {
        Fence::Preserve => "preserve",
        Fence::Unknown => "unknown",
        Fence::Busy => "busy",
        Fence::Drained => "drained",
    }
}

#[pyfunction]
fn queue_rows_v8(ids: Vec<Vec<u8>>, queued: Vec<(Vec<u8>, Vec<u8>)>) -> (Vec<usize>, Vec<usize>) {
    ownership::queue_rows(&ids, &queued)
}

#[pyfunction]
fn wait_state_v8(remaining: bool, completed: bool, observed: bool, changed: bool) -> &'static str {
    match ownership::wait(remaining, completed, observed, changed) {
        Wait::Finished => "finished",
        Wait::Progress => "progress",
        Wait::Waiting => "waiting",
    }
}

pub(super) fn register(module: &Bound<'_, PyModule>) -> PyResult<()> {
    module.add_function(wrap_pyfunction!(lock_v8, module)?)?;
    module.add_function(wrap_pyfunction!(lock_match_v8, module)?)?;
    module.add_function(wrap_pyfunction!(lease_update_v8, module)?)?;
    module.add_function(wrap_pyfunction!(local_lease_v8, module)?)?;
    module.add_function(wrap_pyfunction!(queue_fence_v8, module)?)?;
    module.add_function(wrap_pyfunction!(queue_rows_v8, module)?)?;
    module.add_function(wrap_pyfunction!(wait_state_v8, module)?)
}

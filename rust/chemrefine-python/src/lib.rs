//! Private bindings for the comparison suite and prebuilt candidate wheels.

mod cache;
mod evidence;
mod handoff;
mod integrity;
mod jobs;
mod ownership;
mod provenance;
mod resolution;
mod resources;
mod retry;
mod scientific;

use std::num::NonZeroUsize;

use chemrefine_core::{
    after_step, report_scope, Action, FailurePolicy, Ledger, Plan, ReportScope, StepMode,
    Transition,
};
use pyo3::exceptions::{PyTypeError, PyValueError};
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyInt};

// Python's bool is an int subclass. True must never select step 1.
fn step_number(value: &Bound<'_, PyInt>) -> PyResult<usize> {
    if !value.is_exact_instance_of::<PyInt>() {
        return Err(PyTypeError::new_err("expected an integer step number"));
    }
    value.extract()
}

fn positive_step(value: &Bound<'_, PyInt>) -> PyResult<NonZeroUsize> {
    NonZeroUsize::new(step_number(value)?)
        .ok_or_else(|| PyValueError::new_err("expected a positive step number"))
}

fn step_mode(token: &str) -> PyResult<StepMode> {
    match token {
        "execute" => Ok(StepMode::Execute),
        "resume" => Ok(StepMode::Resume),
        "cache-only" => Ok(StepMode::CacheOnly),
        "rebuild" => Ok(StepMode::Rebuild),
        _ => Err(PyValueError::new_err("unknown step mode")),
    }
}

fn mode_name(mode: StepMode) -> &'static str {
    match mode {
        StepMode::Execute => "execute",
        StepMode::Resume => "resume",
        StepMode::CacheOnly => "cache-only",
        StepMode::Rebuild => "rebuild",
    }
}

/// Return the ordered discards and fields of Python's RunPlan.
#[pyfunction]
fn plan_v1<'py>(
    py: Python<'py>,
    steps: Vec<Bound<'py, PyInt>>,
    action: &str,
    target: Option<&Bound<'py, PyInt>>,
) -> PyResult<Bound<'py, PyDict>> {
    let action = match action {
        "run" => Action::Run,
        "resume" => Action::Resume,
        "rerun" => Action::Rerun,
        "rerun-errors" => Action::RerunErrors,
        "rebuild-cache" => Action::RebuildCache,
        "rebuild-nms" => Action::RebuildNms,
        _ => return Err(PyValueError::new_err("unknown recovery action")),
    };
    let steps = steps
        .iter()
        .map(step_number)
        .collect::<PyResult<Vec<_>>>()?;
    let target = target.map(step_number).transpose()?;
    let plan =
        Plan::new(&steps, action, target).map_err(|e| PyValueError::new_err(e.to_string()))?;
    let overrides: Vec<_> = plan
        .overrides()
        .into_iter()
        .map(|(id, mode)| (id, mode_name(mode)))
        .collect();
    let result = PyDict::new(py);
    result.set_item("discard", plan.discards())?;
    result.set_item("default", mode_name(plan.default_mode()))?;
    result.set_item("overrides", overrides)?;
    result.set_item("stop_after", plan.stop_after().map(NonZeroUsize::get))?;
    Ok(result)
}

/// Return may_submit, runs_through_run_step and can_halt in that order.
#[pyfunction]
fn mode_rules_v1(mode: &str) -> PyResult<(bool, bool, bool)> {
    let mode = step_mode(mode)?;
    Ok((
        mode.may_submit(),
        mode.runs_through_run_step(),
        mode.can_halt(),
    ))
}

/// Return whether the current step is required or part of the reporting tail.
#[pyfunction]
fn report_scope_v1(
    step: &Bound<'_, PyInt>,
    stop_after: Option<&Bound<'_, PyInt>>,
) -> PyResult<&'static str> {
    let scope = report_scope(
        positive_step(step)?,
        stop_after.map(positive_step).transpose()?,
    );
    Ok(match scope {
        ReportScope::Required => "required",
        ReportScope::BestEffort => "best-effort",
    })
}

fn failure_policy(policy: &str) -> PyResult<FailurePolicy> {
    match policy {
        "stop" => Ok(FailurePolicy::Stop),
        "skip" => Ok(FailurePolicy::Skip),
        "best" => Ok(FailurePolicy::Best),
        _ => Err(PyValueError::new_err("unknown failure policy")),
    }
}

/// Decide whether to read the ledger, stop or proceed after the summary.
#[pyfunction]
fn after_step_v1(
    mode: &str,
    policy: &str,
    has_survivors: bool,
    ledger: &str,
) -> PyResult<&'static str> {
    let policy = failure_policy(policy)?;
    let ledger = match ledger {
        "not-read" => Ledger::NotRead,
        "empty" => Ledger::Empty,
        "pending" => Ledger::Pending,
        _ => return Err(PyValueError::new_err("unknown ledger observation")),
    };
    Ok(
        match after_step(step_mode(mode)?, policy, has_survivors, ledger) {
            Transition::ReadLedger => "read-ledger",
            Transition::Halt => "halt",
            Transition::StopEmpty => "stop-empty",
            Transition::Continue => "continue",
        },
    )
}

#[pymodule]
fn _chemrefine_planner_test(module: &Bound<'_, PyModule>) -> PyResult<()> {
    module.add("CONTRACT_VERSION", 8)?;
    // Only the isolated wheel builder supplies a release identity. A separately
    // installed test binding cannot enable native planning in a normal install.
    module.add("PACKAGE_VERSION", option_env!("CHEMREFINE_WHEEL_VERSION"))?;
    cache::register(module)?;
    evidence::register(module)?;
    handoff::register(module)?;
    integrity::register(module)?;
    jobs::register(module)?;
    ownership::register(module)?;
    provenance::register(module)?;
    resolution::register(module)?;
    resources::register(module)?;
    retry::register(module)?;
    scientific::register(module)?;
    module.add_function(wrap_pyfunction!(plan_v1, module)?)?;
    module.add_function(wrap_pyfunction!(mode_rules_v1, module)?)?;
    module.add_function(wrap_pyfunction!(report_scope_v1, module)?)?;
    module.add_function(wrap_pyfunction!(after_step_v1, module)?)?;
    Ok(())
}

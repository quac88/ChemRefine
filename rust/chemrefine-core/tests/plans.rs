//! Public planning contract, independent of the Python comparison suite.

use std::num::NonZeroUsize;

use chemrefine_core::{report_scope, Action, Plan, PlanError, ReportScope, StepMode};

const STEPS: &[usize] = &[1, 2, 3];

#[test]
fn run_and_resume_have_opposite_cache_intent() {
    let run = Plan::new(STEPS, Action::Run, None).unwrap();
    assert_eq!(run.discards(), STEPS);
    assert_eq!(run.default_mode(), StepMode::Execute);
    let resume = Plan::new(STEPS, Action::Resume, None).unwrap();
    assert!(resume.discards().is_empty());
    assert_eq!(resume.default_mode(), StepMode::Resume);
    for plan in [run, resume] {
        assert!(plan.overrides().is_empty());
        assert_eq!(plan.stop_after(), None);
    }
}

#[test]
fn rerun_discards_only_the_target_then_resumes_every_step() {
    let plan = Plan::new(STEPS, Action::Rerun, Some(2)).unwrap();
    assert_eq!(plan.discards(), [2]);
    assert_eq!(plan.default_mode(), StepMode::Resume);
    assert!(plan.overrides().is_empty());
    assert_eq!(plan.stop_after(), None);
}

#[test]
fn repair_continues_through_steps_that_never_ran() {
    let plan = Plan::new(STEPS, Action::RerunErrors, Some(2)).unwrap();
    assert!(plan.discards().is_empty());
    assert_eq!(plan.default_mode(), StepMode::CacheOnly);
    assert_eq!(
        plan.overrides(),
        [(2, StepMode::Resume), (3, StepMode::Resume)]
    );
    assert_eq!(plan.stop_after(), None);
}

#[test]
fn rebuild_never_submits_and_only_the_tail_is_best_effort() {
    for action in [Action::RebuildCache, Action::RebuildNms] {
        let plan = Plan::new(STEPS, action, Some(2)).unwrap();
        assert!(plan.discards().is_empty());
        assert_eq!(plan.default_mode(), StepMode::CacheOnly);
        assert_eq!(plan.overrides(), [(2, StepMode::Rebuild)]);
        assert_eq!(plan.stop_after(), NonZeroUsize::new(2));
        for (step, scope) in [
            (1, ReportScope::Required),
            (2, ReportScope::Required),
            (3, ReportScope::BestEffort),
        ] {
            assert_eq!(
                report_scope(NonZeroUsize::new(step).unwrap(), plan.stop_after()),
                scope
            );
        }
    }
}

#[test]
fn permission_to_halt_is_independent_of_permission_to_submit() {
    for (mode, submit, ordinary, halt) in [
        (StepMode::Execute, true, true, true),
        (StepMode::Resume, true, true, true),
        (StepMode::CacheOnly, false, true, false),
        (StepMode::Rebuild, false, false, true),
    ] {
        assert_eq!(mode.may_submit(), submit);
        assert_eq!(mode.runs_through_run_step(), ordinary);
        assert_eq!(mode.can_halt(), halt);
    }
}

#[test]
fn invalid_workflows_cannot_produce_a_plan() {
    assert_eq!(
        Plan::new(&[], Action::Run, None),
        Err(PlanError::EmptyWorkflow)
    );
    for steps in [[0, 1], [1, 3], [1, 1], [2, 1], [1, usize::MAX]] {
        assert_eq!(
            Plan::new(&steps, Action::Run, None),
            Err(PlanError::InvalidSequence)
        );
    }
}

#[test]
fn only_scoped_actions_accept_a_target_and_it_must_exist() {
    for action in [Action::Run, Action::Resume] {
        assert_eq!(
            Plan::new(STEPS, action, Some(1)),
            Err(PlanError::UnexpectedTarget)
        );
    }
    for action in [
        Action::Rerun,
        Action::RerunErrors,
        Action::RebuildCache,
        Action::RebuildNms,
    ] {
        assert_eq!(
            Plan::new(STEPS, action, None),
            Err(PlanError::MissingTarget)
        );
        for target in [0, 4, usize::MAX] {
            assert_eq!(
                Plan::new(STEPS, action, Some(target)),
                Err(PlanError::InvalidTarget)
            );
        }
    }
}

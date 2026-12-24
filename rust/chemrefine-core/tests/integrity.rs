//! A refused action must remain refused independently of the Python adapter.

use chemrefine_core::integrity::{
    abnormal, classify, component, conflict, dependencies, manifest_path, replace, Parse, Scope,
};
use chemrefine_core::retry::FailureKind;

#[test]
fn step_identity_is_aggregate_only() {
    assert_eq!(
        dependencies(Scope::Step),
        ["format", "step", "rows", "resolution"]
    );
    assert_eq!(dependencies(Scope::Criterion), ["criterion"]);
    assert_eq!(dependencies(Scope::Search), ["search"]);
    assert_eq!(dependencies(Scope::Resolution), ["criterion", "search"]);
    for options in [true, false] {
        for auxiliary in [true, false] {
            let fields = dependencies(Scope::Row { options, auxiliary });
            assert_eq!(fields.contains(&"option_digests"), options);
            assert_eq!(fields.contains(&"aux_digests"), auxiliary);
            for name in [
                "engine",
                "operation",
                "charge",
                "multiplicity",
                "parent_digest",
                "template_digest",
                "engine_options",
                "format",
            ] {
                assert!(fields.contains(&name));
            }
            assert_eq!(
                fields.len(),
                8 + usize::from(options) + usize::from(auxiliary)
            );
        }
    }
}

#[test]
fn stale_rows_differ_from_conflicting_evidence() {
    assert!(!conflict(&[
        (true, false, false),
        (false, true, false),
        (true, true, true)
    ]));
    assert!(conflict(&[(true, true, true), (true, true, false)]));
}

#[test]
fn replacement_needs_every_postcondition() {
    for flags in 0..8 {
        assert_eq!(
            replace(flags & 1 != 0, flags & 2 != 0, flags & 4 != 0),
            flags == 7
        );
    }
}

#[test]
fn movable_paths_are_scoped_and_opaque() {
    for id in [b"..".as_slice(), b"../x", b".", b"", b"/", b"x\0x"] {
        assert!(!component(id));
    }
    assert!(component(b"..1"));
    assert!(component(b"\xff"));
    assert!(manifest_path(
        true,
        &[b"/".to_vec(), b"other".to_vec()],
        false
    ));
    assert!(!manifest_path(false, &[b"..".to_vec()], true));
    assert!(!manifest_path(false, &[b"link".to_vec()], false));
    assert!(manifest_path(
        false,
        &[b"jobs".to_vec(), b"job.out".to_vec()],
        true
    ));
}

#[test]
fn undecided_engines_need_positive_evidence_of_abnormal_termination() {
    assert!(!abnormal(None, false));
    assert!(abnormal(None, true));
    assert!(abnormal(Some(false), false));
    assert!(!abnormal(Some(true), false));
}

#[test]
fn a_failed_job_has_one_stable_reason() {
    use FailureKind::{
        Failed, MissingOutput, NotConverged, NotTerminatedNormally, Unparseable, Unreadable,
    };
    assert_eq!(classify(Parse::Missing), MissingOutput);
    assert_eq!(classify(Parse::Denied), Unreadable);
    assert_eq!(classify(Parse::Stopped), NotTerminatedNormally);
    assert_eq!(classify(Parse::Invalid), Unparseable);
    for terminated in [None, Some(true), Some(false)] {
        for converged in [None, Some(true), Some(false)] {
            let reason = match (terminated, converged) {
                (Some(false), _) => NotTerminatedNormally,
                (_, Some(false)) => NotConverged,
                _ => Failed,
            };
            assert_eq!(
                classify(Parse::Frame {
                    terminated,
                    converged
                }),
                reason
            );
        }
    }
}

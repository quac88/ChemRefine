"""Exercise preselection fallback and postselection failures in an installed native wheel."""

# ruff: noqa: S101 -- executable regression checks
import logging
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock

import pytest
from typer.testing import CliRunner

from chemrefine import __version__, _workflow, pipeline, recovery
from chemrefine import _chemrefine_planner_test as binding
from chemrefine import _rust as adapter
from chemrefine.cli import app
from chemrefine.config import load_config
from chemrefine.errors import ChemRefineError

# -I excludes the checkout. Only add the local test helpers after the installed imports.
sys.path.insert(0, str(Path(__file__).resolve().parent))
from replay_install import _isolate, replay, snapshot


def _resume(case, expected):
    """Prove the CLI chose the expected planner and ran the pipeline exactly once."""
    with pytest.MonkeyPatch.context() as patch:
        _isolate(patch, case.root / "home", expected)
        result = CliRunner().invoke(app, ["resume", str(case.config_path)])
        assert result.exit_code == 0, (result.exception, result.output)


def _fault(case, method):
    """Break an operation only after the executor has received a valid native plan."""
    config = load_config(case.config_path)
    failure = Mock(side_effect=RuntimeError("injected planner failure"))
    select = _workflow.for_plan
    with pytest.MonkeyPatch.context() as patch:

        def inject(plan):
            planner = select(plan)
            assert planner is not None
            patch.setattr(binding, method, failure)
            return planner

        patch.setattr(_workflow, "for_plan", inject)
        _isolate(patch, case.root / "home", "rust")
        rebuild = method in {"commit_v3", "jobs_v4", "parent_order_v4"}
        action = recovery.Action.REBUILD_CACHE if rebuild else recovery.Action.RESUME
        with pytest.raises(ChemRefineError) as caught:
            recovery.execute(config, action)
        assert caught.value.exit_code == 1, caught.value
        failure.assert_called_once()
    assert not (case.output_dir / pipeline.RUN_LOCK_NAME).exists()


def main():
    if not __debug__:
        raise RuntimeError("fault checks require assertions")
    # Avoid keeping a CliRunner capture stream after its invocation ends.
    logging.basicConfig(handlers=[logging.NullHandler()])
    assert __version__ == binding.PACKAGE_VERSION and binding.CONTRACT_VERSION == 8
    with TemporaryDirectory() as tmp:
        case = replay.extract_case(replay.recording("conformers"), Path(tmp))
        replay.relocate(case)
        _resume(case, "rust")
        # The recording predates some per-job result records. A rebuild writes
        # those during parsing, before finalization. Compare like-for-like trees.
        with pytest.MonkeyPatch.context() as patch:
            _isolate(patch, case.root / "home", "rust")
            assert (
                recovery.execute(load_config(case.config_path), recovery.Action.REBUILD_CACHE) == 0
            )
        before = snapshot(case)
        caches = [p for p in case.output_dir.glob("*/_cache/*") if p.is_file()]
        assert caches
        stamps = {p: (p.stat().st_ino, p.stat().st_mtime_ns) for p in caches}

        for version in (None, 7, 8.0):
            with pytest.MonkeyPatch.context() as patch:
                if version is None:
                    patch.delattr(adapter, "CONTRACT_VERSION")
                else:
                    patch.setattr(adapter, "CONTRACT_VERSION", version)
                _resume(case, "python")
                assert snapshot(case) == before

        for key, value in [
            ("PACKAGE_VERSION", None),
            ("PACKAGE_VERSION", "other"),
            ("CONTRACT_VERSION", None),
            ("CONTRACT_VERSION", 999),
            ("CONTRACT_VERSION", 2),  # A pre-sequencing wheel of the same package version.
            ("CONTRACT_VERSION", 3),
            ("CONTRACT_VERSION", 4),
            ("CONTRACT_VERSION", 5),
            ("CONTRACT_VERSION", 6),
            ("CONTRACT_VERSION", 7),
            ("CONTRACT_VERSION", 8.0),
            ("component_v8", None),
            ("component_v8", len),
            ("manifest_path_v8", None),
            ("manifest_path_v8", len),
            ("replacement_v8", None),
            ("replacement_v8", len),
            ("dependencies_v8", None),
            ("dependencies_v8", len),
            ("input_conflict_v8", None),
            ("input_conflict_v8", len),
            ("diagnostic_v8", None),
            ("diagnostic_v8", len),
            ("abnormal_v8", None),
            ("abnormal_v8", len),
            ("stationary_v8", None),
            ("stationary_v8", len),
            ("nms_choice_v8", None),
            ("nms_choice_v8", len),
            ("nms_record_v8", None),
            ("nms_record_v8", len),
            ("promotion_v8", None),
            ("promotion_v8", len),
            ("reattempt_v8", None),
            ("reattempt_v8", len),
            ("completion_v8", None),
            ("completion_v8", len),
            ("lock_v8", None),
            ("lock_v8", len),
            ("lock_match_v8", None),
            ("lock_match_v8", len),
            ("lease_update_v8", None),
            ("lease_update_v8", len),
            ("local_lease_v8", None),
            ("local_lease_v8", len),
            ("queue_fence_v8", None),
            ("queue_fence_v8", len),
            ("queue_rows_v8", None),
            ("queue_rows_v8", len),
            ("wait_state_v8", None),
            ("wait_state_v8", len),
            ("binding_v8", None),
            ("binding_v8", len),
            ("inventory_v8", None),
            ("inventory_v8", len),
            ("selection_v7", None),
            ("parents_v7", None),
            ("training_v7", None),
            ("partition_v7", None),
            ("modes_v7", None),
            ("column_v7", None),
            ("selection_v7", len),
            ("parents_v7", len),
            ("training_v7", len),
            ("partition_v7", len),
            ("modes_v7", len),
            ("column_v7", len),
            ("factor_v6", None),
            ("scientific_v6", None),
            ("finite_v6", None),
            ("finite_v6", len),
            ("scientific_v6", len),
            ("lineage_v6", None),
            ("lineage_v6", len),
            ("ranking_v6", None),
            ("ranking_v6", len),
            ("compose_v6", None),
            ("compose_v6", len),
            ("pair_v6", None),
            ("pair_v6", len),
            ("molecular_v6", None),
            ("molecular_v6", len),
            ("factor_v6", len),
            ("layout_v5", None),
            ("array_wave_v5", None),
            ("array_wave_v5", len),
            ("admission_v5", None),
            ("device_v5", None),
            ("release_v5", None),
            ("jobs_v4", None),
            ("jobs_v4", len),
            ("batch_retries_v4", None),
            ("parent_order_v4", None),
            ("commit_v3", None),
            ("plan_v1", None),
            ("mode_rules_v1", len),  # Even a builtin must return valid permissions.
        ]:
            with pytest.MonkeyPatch.context() as patch:
                if value is None:
                    patch.delattr(binding, key)
                else:
                    patch.setattr(binding, key, value)
                _resume(case, "python")
                assert snapshot(case) == before, key
        _resume(case, "rust")

        for method in (
            "dependencies_v8",
            "component_v8",
            "report_scope_v1",
            "fingerprint_v2",
            "after_step_v1",
            "scientific_v6",
            "parents_v7",
            "selection_v7",
            "commit_v3",
            "jobs_v4",
            "parent_order_v4",
        ):
            _fault(case, method)
            # A transition failure may interrupt the CSV after its first row.
            # The next resume must restore the report without rewriting a cache.
            _resume(case, "rust")
            assert snapshot(case) == before, method
            assert {p: (p.stat().st_ino, p.stat().st_mtime_ns) for p in caches} == stamps
    print("Verified fallback, failure without replay and clean recovery")


if __name__ == "__main__":
    main()

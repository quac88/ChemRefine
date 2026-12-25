"""Provider profiles and registry schemas stay in step with component consumption."""

from __future__ import annotations

import dataclasses
import json
import subprocess
import sys

import pytest
from fake_engine import FakeEngine

from chemrefine.config import Config, StepConfig
from chemrefine.engines.api import (
    ENGINES,
    BackendRequirement,
    ComponentCatalogDeclaring,
    ComponentCategory,
    ComponentDescriptor,
    get_engine,
    get_step_engine,
    preflight_steps,
)
from chemrefine.engines.qiskit.backend import QiskitBackend
from chemrefine.engines.qiskit.experiment import EXPERIMENTS, QiskitExperimentOptions
from chemrefine.engines.qiskit.options import QiskitOptions
from chemrefine.engines.qiskit.profiles import BACKEND_PROFILES, BackendProfileRegistry
from chemrefine.engines.qiskit.registry import (
    ALGORITHMS,
    INITIAL_STATES,
    OPTIMIZERS,
    REGISTRIES,
    SAMPLERS,
    ComponentRegistry,
    ComponentSpec,
    NoComponentOptions,
    consumed_component_categories,
)
from chemrefine.errors import ConfigError
from chemrefine.introspect import schema_document
from chemrefine.scaffold import plan_templates
from chemrefine.validate import validate_config_text


def test_catalog_matches_all_registered_models_and_defaults():
    """Every runtime selection is discoverable with precisely its validating schema."""
    engine = get_engine("qiskit")
    assert isinstance(engine, ComponentCatalogDeclaring)
    catalog = engine.component_catalog()
    defaults = QiskitOptions().component_selections()
    defaults["experiment"] = QiskitExperimentOptions().experiment
    registries = {**REGISTRIES, "experiment": EXPERIMENTS}
    assert set(catalog) == set(registries)
    for category, registry in registries.items():
        assert catalog[category].default == defaults[category].name
        assert list(catalog[category].components) == sorted(registry.names())
        for name in registry.names():
            spec = registry.spec(name)
            described = catalog[category].components[name]
            assert described.options_schema == spec.options_cls.model_json_schema()
            assert described.requires == tuple(sorted(spec.requires))
            assert described.capabilities == tuple(sorted(spec.capabilities))
            assert described.status == spec.status
            assert described.supported_domains == spec.supported_domains
            assert described.backend_extra == (
                spec.backend_requirement.extra if spec.backend_requirement else None
            )
    document = schema_document()
    assert document["engines"]["qiskit"]["component_catalog"] == {
        name: dataclasses.asdict(category) for name, category in catalog.items()
    }
    assert document["engines"]["orca"]["component_catalog"] is None
    json.dumps(document)
    for name in ("skqd", "extended_sqd", "vqd", "qeom"):
        assert catalog["algorithm"].components[name].status == "experimental"
        assert catalog["algorithm"].components[name].supported_domains


def test_operation_profiles_describe_each_method_once_under_the_single_public_engine():
    """Each calculation type exposes the options and job shape of its actual adapter."""
    document = schema_document()["engines"]
    assert {name for name in document if name.startswith("qiskit")} == {"qiskit"}
    descriptor = document["qiskit"]
    profiles = descriptor["operation_profiles"]
    assert (
        set(profiles)
        == set(descriptor["operations"])
        == {"sp", "properties", "dynamics", "circuit_analysis", "resources"}
    )
    assert document["orca"]["operation_profiles"] is None
    assert [op for op, profile in profiles.items() if profile["default"]] == ["sp"]
    seen: set[str] = set()
    for operation, profile in profiles.items():
        methods = set(profile["methods"])
        if operation == "sp":
            assert methods == set(REGISTRIES["algorithm"].names())
            assert profile["template_driven"]
            assert set(profile["capabilities"]) == {"provisionable", "streaming"}
        else:
            assert methods == {
                name
                for name in EXPERIMENTS.names()
                if EXPERIMENTS.spec(name).operation == operation
            }
            assert not profile["template_driven"]
            assert set(profile["capabilities"]) == {"artifact", "provisionable"}
        assert methods and methods.isdisjoint(seen)
        seen.update(methods)
        assert set(profile["linked_methods"]) <= methods
        step = StepConfig(
            step=1, engine="qiskit", operation=operation, options={"algorithm": min(methods)}
        )
        adapter = get_step_engine(step)
        assert adapter.name == "qiskit"
        assert profile["options_schema"] == adapter.options_cls.model_json_schema()
    assert seen == set(REGISTRIES["algorithm"].names()) | set(EXPERIMENTS.names())
    assert "pauli_measurement" in profiles["properties"]["linked_methods"]
    assert "lattice_dynamics" not in profiles["dynamics"]["linked_methods"]


@pytest.mark.parametrize(
    ("operation", "options", "reason"),
    [
        (None, {"algorithm": "lattice_dynamics"}, "dynamics"),
        ("sp", {"algorithm": "lattice_dynamics"}, "dynamics"),
        ("properties", {"algorithm": "lattice_dynamics"}, "dynamics"),
        ("dynamics", {"algorithm": "vqe"}, "operation: sp"),
        ("dynamics", {}, "algorithm"),
        ("dynamics", {"experiment": "lattice_dynamics"}, "experiment"),
        ("dynamics", {"algorithm": "lattice_dynamics", "basis": "sto-3g"}, "basis"),
        ("sp", {"algorithm": "exact", "max_output_bytes": 12}, "max_output_bytes"),
        ("properties", {"algorithm": "pauli_measurement"}, "circuit_path"),
    ],
)
def test_operation_and_algorithm_must_agree_in_validation_and_preflight(
    operation, options, reason, tmp_path
):
    """Invalid combinations fail with the same guidance in both configuration paths."""
    step = StepConfig(step=1, engine="qiskit", operation=operation, options=options)
    with pytest.raises(ConfigError, match=reason):
        preflight_steps([step], charge=0, multiplicity=1)
    report = validate_config_text(json.dumps({"steps": [step.model_dump()]}), base_dir=tmp_path)
    assert any(reason in issue.message for issue in report.issues), report


def test_mixed_operations_need_only_the_molecular_template(tmp_path):
    """Generated reports share the scheduler header and add no user Python template."""
    config = Config(
        template_dir=tmp_path,
        steps=[
            StepConfig(step=1, engine="qiskit"),
            StepConfig(
                step=2,
                engine="qiskit",
                operation="dynamics",
                options={"algorithm": "lattice_dynamics"},
            ),
        ],
    )
    assert [plan.path.name for plan in plan_templates(config)] == ["step1.py", "cpu.slurm.header"]


@pytest.mark.parametrize(
    ("registry", "name", "operation", "reason"),
    [
        (EXPERIMENTS, "VQE", "properties", "already registered"),
        (ALGORITHMS, "lattice-dynamics", None, "already registered"),
        (EXPERIMENTS, "invalid_report", "sp", "unsupported operation"),
        (EXPERIMENTS, "invalid_report", "unknown", "unsupported operation"),
    ],
)
def test_registration_refuses_ambiguous_or_unknown_operations(
    monkeypatch, registry, name, operation, reason
):
    """A method name can designate only one workflow after spelling normalization."""
    monkeypatch.setattr(registry, "_specs", dict(registry._specs))
    before = registry.names()
    with pytest.raises(ValueError, match=reason):
        registry.register(name, operation=operation)(lambda: pytest.fail("builder was invoked"))
    assert registry.names() == before


def test_catalog_is_generic_and_reflects_registration(monkeypatch):
    """Introspection detects the capability rather than naming Qiskit specially."""
    category = ComponentCategory("demo", {"demo": ComponentDescriptor({"type": "object"})})

    class CatalogEngine(FakeEngine):
        """A third-party engine with its own nested selection."""

        def component_catalog(self):
            """Supply an ordinary public catalog declaration."""
            return {"solver": category}

    monkeypatch.setitem(ENGINES, "catalog_test", CatalogEngine)
    assert schema_document()["engines"]["catalog_test"]["component_catalog"] == {
        "solver": dataclasses.asdict(category)
    }
    registry = ComponentRegistry("demo")
    registry.register("new", requires=frozenset({"sampler"}))(lambda: pytest.fail("not built"))
    assert registry.describe("new").components["new"].requires == ("sampler",)


def test_schema_discovery_never_imports_compute_providers():
    """Even an SDK-free wheel can publish complete component schemas."""
    script = """
import importlib.abc
import sys
class NoCompute(importlib.abc.MetaPathFinder):
    def find_spec(self, fullname, path=None, target=None):
        if fullname.split('.')[0] in {'qiskit', 'qiskit_nature', 'qiskit_algorithms',
                                      'qiskit_aer', 'ffsim', 'qiskit_fermions', 'pyscf'}:
            raise AssertionError('optional import: ' + fullname)
sys.meta_path.insert(0, NoCompute())
from chemrefine.config import StepConfig
from chemrefine.engines.api import preflight_steps
from chemrefine.introspect import schema_document
descriptor = schema_document()['engines']['qiskit']
assert descriptor['component_catalog']['algorithm']['components']
assert descriptor['component_catalog']['experiment']['components']
assert descriptor['operation_profiles']['properties']['methods']
preflight_steps(
    [
        StepConfig(step=1, engine='qiskit'),
        StepConfig(step=2, engine='qiskit', operation='dynamics',
                   options={'algorithm': 'lattice_dynamics'}),
    ],
    charge=0, multiplicity=1,
)
"""
    result = subprocess.run([sys.executable, "-c", script], capture_output=True, text=True)
    assert result.returncode == 0, result.stderr


def test_profiles_resolve_transitive_combination_without_selection_of_the_profile():
    """Two required providers resolve through a separately registered compatible superset."""
    profiles = BackendProfileRegistry()
    base = BackendRequirement("qiskit", "qiskit_nature")
    aer = BackendRequirement("aer", "qiskit_aer")
    remote = BackendRequirement("remote", "remote")
    shared = BackendRequirement("shared", "shared")
    profiles.register(base)
    profiles.register(aer, includes=frozenset({"qiskit"}))
    profiles.register(remote, includes=frozenset({"qiskit"}))
    profiles.register(shared, includes=frozenset({"aer", "remote"}))
    assert profiles.provided_extras("leaf") == {"leaf"}
    assert profiles.provided_extras("shared") == {"shared", "aer", "remote", "qiskit"}
    assert profiles.resolve([]) == base
    assert profiles.resolve([aer]) == aer
    assert profiles.resolve([remote, aer]) == shared
    assert profiles.resolve([aer, remote]) == shared
    with pytest.raises(ValueError, match="already registered"):
        profiles.register(shared)


def test_profiles_reject_undeclared_combinations_and_cycles():
    """A fallback custom provider cannot silently absorb unrelated dependencies."""
    profiles = BackendProfileRegistry()
    left = BackendRequirement("left", "left")
    right = BackendRequirement("right", "right")
    assert profiles.resolve([left]) == left
    with pytest.raises(ConfigError, match="incompatible managed environments"):
        profiles.resolve([left, right])
    profiles.register(left, includes=frozenset({"right"}))
    profiles.register(right, includes=frozenset({"left"}))
    with pytest.raises(ConfigError, match="cyclic"):
        profiles.resolve([left])


def test_combined_profiles_are_discoverable(monkeypatch):
    """The provisioner's engine extra roster includes registered shared profiles."""
    from chemrefine.engines._provision import known_backend_extras

    monkeypatch.setattr(BACKEND_PROFILES, "_profiles", dict(BACKEND_PROFILES._profiles))
    BACKEND_PROFILES.register(
        BackendRequirement("qiskit-shared-test", "shared"),
        includes=frozenset({"qiskit-fermionic"}),
    )
    assert "qiskit-shared-test" in QiskitBackend().backend_extras()
    assert "qiskit-shared-test" in known_backend_extras()


def test_report_provider_is_discoverable_through_the_public_engine(monkeypatch):
    """A provider declared only by a report still appears in backend installation choices."""
    from chemrefine.engines import known_backend_extras

    monkeypatch.setattr(EXPERIMENTS, "_specs", dict(EXPERIMENTS._specs))
    requirement = BackendRequirement("qiskit-report-test", "report_test")
    assert requirement.extra not in known_backend_extras()

    @EXPERIMENTS.register("custom_report", operation="properties", backend_requirement=requirement)
    def report(**kwargs):
        pytest.fail("discovering backend extras must never run a worker")

    assert requirement.extra in get_engine("qiskit").backend_extras()
    assert requirement.extra in known_backend_extras()
    assert requirement.extra in schema_document()["engines"]["qiskit"]["backend_extras"]


def test_provider_dependencies_follow_optimizer_sampler_and_reference(monkeypatch):
    """Indirect resource requirements are charged to the same selected worker."""
    sampler_requirement = BackendRequirement("qiskit-test-sampler", "sampler_test")
    monkeypatch.setitem(
        OPTIMIZERS._specs,
        "indirect_test",
        ComponentSpec(NoComponentOptions, lambda: None, requires=frozenset({"sampler"})),
    )
    monkeypatch.setitem(
        SAMPLERS._specs,
        "indirect_test",
        ComponentSpec(
            NoComponentOptions,
            lambda: None,
            requires=frozenset({"optimizer"}),
            backend_requirement=sampler_requirement,
        ),
    )
    options = QiskitOptions(algorithm="vqe", optimizer="indirect_test", sampler="indirect_test")
    assert consumed_component_categories(options) == {
        "algorithm",
        "mapper",
        "estimator",
        "optimizer",
        "sampler",
        "initial_point",
        "initial_state",
        "ansatz",
    }
    assert QiskitBackend().backend_requirement(options.as_job_spec()) == sampler_requirement
    reference_requirement = BackendRequirement("qiskit-test-reference", "reference_test")
    monkeypatch.setitem(
        INITIAL_STATES._specs,
        "custom_test",
        ComponentSpec(NoComponentOptions, lambda: None, backend_requirement=reference_requirement),
    )
    assert (
        QiskitBackend().backend_requirement({"algorithm": "vqe", "initial_state": "custom_test"})
        == reference_requirement
    )


def test_unused_components_and_supplied_counts_add_no_resources():
    """Exact and supplied-count execution do not provision unused sampler components."""
    assert consumed_component_categories(QiskitOptions()) == {"algorithm", "mapper"}
    assert consumed_component_categories(QiskitOptions(algorithm="sqd")) == {
        "algorithm",
        "mapper",
        "sampler",
        "ansatz",
        "initial_state",
        "initial_point",
    }
    supplied = QiskitOptions(algorithm={"name": "sqd", "options": {"counts": {"11": 4}}})
    assert consumed_component_categories(supplied) == {"algorithm"}


def test_indirect_component_capabilities_fail_during_preflight(monkeypatch):
    """An optimizer's requirements cannot bypass the graph's capability checks."""
    monkeypatch.setitem(
        OPTIMIZERS._specs,
        "requires_pool",
        ComponentSpec(NoComponentOptions, lambda: None, requires=frozenset({"operator_pool"})),
    )
    with pytest.raises(ConfigError, match="optimizer 'requires_pool' requires ansatz"):
        QiskitBackend().backend_requirement(
            {"algorithm": "vqe", "ansatz": "efficient_su2", "optimizer": "requires_pool"}
        )

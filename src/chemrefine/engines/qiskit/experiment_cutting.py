"""Artifact adapter for bounded circuit cutting and durable signed reconstruction."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from pydantic import Field, field_validator

from chemrefine.engines.api import BackendRequirement
from chemrefine.engines.qiskit.cutting import CuttingOptions, execute_cutting, plan_cutting
from chemrefine.engines.qiskit.experiment import EXPERIMENTS, ExperimentResult
from chemrefine.engines.qiskit.experiment_measurement import PauliCircuitInput, read_circuit
from chemrefine.engines.qiskit.options import ComponentSelection
from chemrefine.errors import ConfigError


class CuttingExperimentOptions(PauliCircuitInput):
    """A bound preparation circuit, Hermitian Pauli sum and explicit cutting controls."""

    cutting: CuttingOptions = Field(default_factory=CuttingOptions)
    sampler: ComponentSelection = Field(
        default_factory=lambda: ComponentSelection.named("basic_backend")
    )

    @field_validator("sampler", mode="before")
    @classmethod
    def _sampler_name(cls, value: Any) -> Any:
        """Accept the standard named-component shorthand."""
        return {"name": value} if isinstance(value, str) else value


@EXPERIMENTS.register(
    "circuit_cutting",
    CuttingExperimentOptions,
    operation="circuit_analysis",
    requires=frozenset({"sampler"}),
    capabilities=frozenset({"cuda"}),
    status="experimental",
    supported_domains=(
        "bound qubit circuits and Hermitian Pauli observables",
        "manual gate/wire, named partitions and automatic width-constrained cuts",
    ),
    backend_requirement=BackendRequirement(
        extra="qiskit-cutting", import_name="qiskit_addon_cutting"
    ),
)
def cutting_experiment(*, options: CuttingExperimentOptions, **context: Any) -> ExperimentResult:
    """Plan before execution, enforcing output capacity before any quantum submission."""
    circuit = read_circuit(Path(options.circuit_path), max_bytes=options.max_circuit_bytes)
    # A logical preparation may be one opaque, many-qubit instruction (e.g. UCCSD).
    # Expand in the original logical order before graph partitioning. Manual cuts
    # refer to the saved instruction sequence and must keep those indices.
    expanded = options.cutting.mode != "manual" and "chemrefine_preparation" in (
        circuit.metadata or {}
    )
    if expanded:
        from qiskit import transpile

        if (
            circuit.num_qubits > options.cutting.max_input_qubits
            or len(circuit.data) > options.cutting.max_input_instructions
        ):
            raise ConfigError("cutting input exceeds qubit or instruction budget")
        circuit = transpile(circuit, basis_gates=["u", "cx"], optimization_level=0)
        circuit.metadata = {}
    plan = plan_cutting(circuit, options.observable, options.cutting)
    if (
        plan.metadata["shot_record_bytes_bound"]
        + plan.metadata["generated_qpy_bytes"]
        + 8 * (len(plan.coefficients) + 2 * len(plan.observable))
        > context["max_output_bytes"]
    ):
        raise ConfigError("prospective cutting artifact exceeds max_output_bytes")
    result = execute_cutting(
        plan, options.sampler, device=context["device"], cores=context["cores"]
    )
    metadata = dict(result.metadata)
    if expanded:
        metadata["preparation_basis"] = ["u", "cx"]
        metadata["preparation_instructions"] = len(circuit.data)
    return ExperimentResult(kind="circuit_cutting", arrays=result.arrays, metadata=metadata)

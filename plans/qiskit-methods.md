# Qiskit YAML by calculation type

See the [Qiskit guide](../docs/engines/qiskit.md) for installation and the
[complete five-step file](qiskit-preview.yaml)
for a measurement and a resource estimate that automatically reuse each
surviving molecule's results.

Use the header below and **one** of the `steps` blocks. The paths assume the
YAML file lives in `plans/`. Give each independent run its own `output_dir`
and adjust any references to earlier outputs accordingly. All examples are
local. The worker profile depends on the selected method.

```yaml
input: ../examples/tutorials/qiskit_sp/h2.xyz
template_dir: ../examples/tutorials/qiskit_sp/templates
output_dir: ./outputs_example
charge: 0
multiplicity: 1
max_cores: 1
dispatch: local
```

## 1. Single-point energy · `sp`

Each incoming geometry gets its own energy. These examples use PySCF to
prepare H₂ at the default STO-3G basis. Only this group uses `step1.py`.
For larger systems, choose a suitable active space and check solver limits.

### Ground states

**Exact diagonalization** provides a small-system reference in the chosen space.
It does not export a preparation circuit. Use the VQE example for a subsequent
circuit measurement.

```yaml
steps:
  - step: 1
    engine: qiskit
    operation: sp
    options: {basis: sto-3g, algorithm: exact}
```

**VQE** optimizes a fixed UCCSD circuit. Here the worker also saves the final preparation.

```yaml
steps:
  - step: 1
    engine: qiskit
    operation: sp
    options:
      algorithm: vqe
      active_space: {electrons: 2, orbitals: 2}
      mapper: jordan_wigner
      ansatz: uccsd
      estimator: statevector
      optimizer: slsqp
      circuit_export: {}
```

**ADAPT-VQE** grows an ansatz from a pool of UCC operators.

```yaml
steps:
  - step: 1
    engine: qiskit
    operation: sp
    options:
      algorithm: {name: adapt_vqe, options: {max_iterations: 20}}
      ansatz: uccsd
      optimizer: {name: slsqp, options: {ftol: 1.0e-12}}
```

**TETRIS-ADAPT** can add multiple operators with disjoint qubit support in one round.

```yaml
steps:
  - step: 1
    engine: qiskit
    operation: sp
    options:
      algorithm: {name: tetris_adapt, options: {max_iterations: 30, max_parameters: 128}}
      ansatz: uccsd
      optimizer: {name: slsqp, options: {ftol: 1.0e-12}}
```

**CEO-ADAPT** uses a coupled-exchange pool.

```yaml
steps:
  - step: 1
    engine: qiskit
    operation: sp
    options:
      algorithm: {name: ceo_adapt, options: {variant: adaptive, tetris: true}}
      ansatz: ceo
      optimizer: {name: slsqp, options: {ftol: 1.0e-12}}
```

**UCJ or LUCJ** runs in the `qiskit-fermionic` worker. The simulator takes its
own ansatz inside the algorithm settings. Change `lucj` to `ucj` for UCJ.

```yaml
steps:
  - step: 1
    engine: qiskit
    operation: sp
    options:
      algorithm:
        name: ffsim_vqe
        options: {ansatz: lucj, spin_variant: balanced, n_reps: 1, initialization: random, seed: 0}
      optimizer: {name: slsqp, options: {maxiter: 200, ftol: 1.0e-10}}
```

### Excited states

Both examples select the second state, counting from zero. ChemRefine ranks
by that state's total energy. The excitation gap is a separate quantity.

**Variational quantum deflation** penalizes overlap with an earlier state.

```yaml
steps:
  - step: 1
    engine: qiskit
    operation: sp
    options:
      algorithm:
        name: vqd
        options: {k: 2, target_root: 1, betas: [3.0], fidelity_shots: 32768}
      ansatz: uccsd
      sampler: {name: statevector, options: {seed: 8}}
      optimizer: {name: cobyla, options: {maxiter: 500, tol: 0.0001}}
      initial_point: {name: random, options: {seed: 31}}
```

**Quantum equation of motion** solves for excitations relative to a reference.

```yaml
steps:
  - step: 1
    engine: qiskit
    operation: sp
    options:
      algorithm: {name: qeom, options: {excitation_ranks: [1, 2], target_root: 1}}
      ansatz: {name: uccsd, options: {include_imaginary: true}}
      optimizer: {name: slsqp, options: {maxiter: 300, ftol: 1.0e-12}}
      initial_point: {name: random, options: {seed: 31}}
```

### Sampled subspaces

These methods use the `qiskit-fermionic` worker. They report an energy from
diagonalization in a selected space. Evolution times here control how the
space is sampled. The output is still a single point.

**SQD** can consume supplied counts. These four bitstrings are specific to this H₂ example.

```yaml
steps:
  - step: 1
    engine: qiskit
    operation: sp
    options:
      algorithm:
        name: sqd
        options:
          projection: explicit
          counts: {"0101": 10, "0110": 10, "1001": 10, "1010": 10}
          configuration_recovery: false
          samples_per_batch: 4
          num_batches: 1
          spin_constraint: report
```

**SqDRIFT** samples grouped randomized evolution circuits.

```yaml
steps:
  - step: 1
    engine: qiskit
    operation: sp
    options:
      algorithm:
        name: sqdrift
        options:
          times: [0.5, 1.0]
          num_groups: 20
          randomizations: 4
          shots: 1024
          samples_per_batch: 4
          num_batches: 1
          configuration_recovery: false
          seed: 17
      sampler: {name: statevector, options: {seed: 17}}
```

**SKQD** samples successive powers of one approximate evolution operator.

```yaml
steps:
  - step: 1
    engine: qiskit
    operation: sp
    options:
      algorithm:
        name: skqd
        options:
          time_step: 1.0
          num_steps: 3
          repetitions: 2
          shots: 512
          samples_per_batch: 4
          num_batches: 1
          max_iterations: 2
      sampler: {name: statevector, options: {seed: 4}}
```

**Extended SQD** expands samples with single and double excitations.

```yaml
steps:
  - step: 1
    engine: qiskit
    operation: sp
    options:
      algorithm:
        name: extended_sqd
        options:
          counts: {"0101": 128}
          num_batches: 1
          configuration_recovery: false
          excitation_ranks: [1, 2]
          num_roots: 4
          target_root: 1
          spin_constraint: report
```

## 2. Electronic properties · `properties`

The standalone examples below read explicit inputs and write one report per
step. For a linked method, set `options.source: previous` or name an earlier
step with `options.source: {step: solve}` and omit the matching input path.
Each survivor then gets its own report. See the [compatibility table](qiskit.md#which-results-can-flow-between-steps)
for the inputs each method needs. Reports preserve molecular ranking energies.

**Pauli measurement** estimates a correlation in a Bell state. For the
molecular version, use the first two steps of the [preview](qiskit-preview.yaml).

```yaml
steps:
  - step: 1
    engine: qiskit
    operation: properties
    options:
      algorithm:
        name: pauli_measurement
        options:
          circuit_path: ../examples/tutorials/qiskit_experiment/bell_clifford.qpy
          observable: {ZZ: 1.0}
          sampler: {name: statevector, options: {seed: 7}}
          measurement: {shots: 1024, pilot_shots: 32}
```

**Fermionic shadows followed by RDM reconstruction** shows two methods in
the same group. Step 1 estimates one- and two-body reduced density matrices
using `qiskit-fermionic`. Step 2 reads those tensors and fits them to physical
constraints using `qiskit-rdm`. If you change the output directory, update
`rdm_bundle_path` too.

```yaml
steps:
  - step: 1
    engine: qiskit
    operation: properties
    options:
      algorithm:
        name: fermionic_shadows
        options:
          circuit_path: ../examples/tutorials/qiskit_experiment/one_particle.qpy
          sampler: {name: statevector, options: {seed: 7}}
          shadows:
            ensemble: orbital_haar
            num_particles: 1
            num_settings: 64
            shots_per_setting: 8
            max_order: 2
            seed: 13
  - step: 2
    engine: qiskit
    operation: properties
    options:
      algorithm:
        name: rdm_reconstruction
        options:
          rdm_bundle_path: ./outputs_example/step1/experiment/artifact.json
          reconstruction: {num_particles: 1, constraints: DQG, loss: frobenius}
```

## 3. Quantum dynamics · `dynamics`

**Variational dynamics** takes a parameterized circuit. Choose `varqrte`
for real time or `varqite` for imaginary time. An exported VQE circuit has
already had its parameters fixed and cannot be used here.

```yaml
steps:
  - step: 1
    engine: qiskit
    operation: dynamics
    options:
      algorithm:
        name: variational_dynamics
        options:
          circuit_path: ../examples/tutorials/qiskit_experiment/ry.qpy
          initial_parameters: [1.5707963267948966]
          observable: {Y: 1.0}
          observables: [{X: 1.0}]
          dynamics: {method: varqrte, time: 0.5, steps: 8, integrator: rk4}
```

**Lattice dynamics** evolves one particle on a two-site model in
`qiskit-fermionic`. Time is expressed in inverse model energy units with ℏ set to one.

```yaml
steps:
  - step: 1
    engine: qiskit
    operation: dynamics
    options:
      algorithm:
        name: lattice_dynamics
        options:
          model:
            num_sites: 2
            spinful: false
            edges: [{source: 0, target: 1, hopping: 1.0}]
          occupied_modes: [0]
          times: [0.0, 0.25, 0.5, 1.0]
          dynamics: {steps: 4, order: 2, exact_reference: true}
```

**Double-factorized evolution** propagates an electronic state from stored
integrals and occupations in `qiskit-fermionic`. The nuclei stay fixed.

```yaml
steps:
  - step: 1
    engine: qiskit
    operation: dynamics
    options:
      algorithm:
        name: double_factorized_evolution
        options:
          integral_bundle_path: ../examples/tutorials/qiskit_experiment/double_factorized_integrals.json
          times: [0.0, 0.25, 0.5]
          evolution: {steps: 4, order: 2, factorization: eigh, exact_reference: true}
```

## 4. Circuit analysis · `circuit_analysis`

**Circuit cutting** splits a two-qubit Bell circuit into one-qubit fragments.
The `qiskit-cutting` worker reconstructs a weighted expectation from the samples.
Here `num_samples: exact` enumerates the decomposition terms. The actual
measurements still use finite shots.

```yaml
steps:
  - step: 1
    engine: qiskit
    operation: circuit_analysis
    options:
      algorithm:
        name: circuit_cutting
        options:
          circuit_path: ../examples/tutorials/qiskit_experiment/bell_clifford.qpy
          observable: {XX: 1.0, ZZ: 0.5, YY: 0.25}
          cutting:
            mode: partition
            partition_labels: [A, B]
            max_subcircuit_qubits: 1
            num_samples: exact
            shots: 20000
          sampler: basic_backend
```

**Spacetime postselection** records which shots pass the endpoint checks.
It requires a Clifford payload and an explicit noise model in `qiskit-aer`.

```yaml
steps:
  - step: 1
    engine: qiskit
    operation: circuit_analysis
    options:
      algorithm:
        name: spacetime_postselection
        options:
          circuit_path: ../examples/tutorials/qiskit_experiment/bell_clifford.qpy
          spacetime: {checks: [ZI, IX], diagonal_observables: [ZZ, ZI, IZ], shots: 2048}
          sampler:
            name: aer
            options:
              optimization_level: 0
              seed_simulator: 7
              noise_model:
                errors:
                  - type: qerror
                    operations: [h]
                    instructions:
                      - [{name: x, qubits: [0]}]
                      - [{name: id, qubits: [0]}]
                    probabilities: [0.08, 0.92]
```

## 5. Resource estimation · `resources`

These examples estimate costs under supplied assumptions. They submit no
quantum hardware jobs. Each needs its own inputs.

**Pauli resources** estimates query counts for a specified target error in hartree.

```yaml
steps:
  - step: 1
    engine: qiskit
    operation: resources
    options:
      algorithm:
        name: pauli_resources
        options:
          hamiltonian: {II: -0.5, ZI: 0.8, IZ: -0.4, XX: 0.2}
          budget: {energy_error_hartree: 0.001, failure_probability: 0.01, target_overlap: 0.25}
```

**Factorized resources** estimates logical costs in the Python 3.12
`qiskit-resources` worker. The [input helper](../examples/tutorials/qiskit_resources/make_inputs.py)
generates the example integrals and factors. For tensor hypercontraction,
change `method` to `thc` and add `thc_bundle_path` pointing to the generated
`thc.json` beside `integrals.json`.

```yaml
steps:
  - step: 1
    engine: qiskit
    operation: resources
    options:
      algorithm:
        name: factorized_resources
        options:
          integral_bundle_path: ../examples/tutorials/qiskit_resources/inputs/integrals.json
          method: df
          factorization_threshold: 1.0e-8
          budget:
            energy_error_hartree: 0.001
            representation_error_hartree: 1.0e-8
            synthesis_error_hartree: 0.00001
```

**Surface-code resources** translates an illustrative logical workload into
physical qubits and a runtime lower bound. This example assumes zero T and
CCZ states. A workload consuming either needs its corresponding factory model.

```yaml
steps:
  - step: 1
    engine: qiskit
    operation: resources
    options:
      algorithm:
        name: surface_code_resources
        options:
          logical_qubits: 100
          logical_cycles: 1000000
          code_distance: 25
          physical_error_probability: 0.001
          threshold_probability: 0.01
          logical_error_prefactor: 0.1
          physical_qubits_per_patch_d2: 2.0
          routing_patch_multiplier: 1.5
          cycle_time_seconds: 0.000001
          failure_budget: 0.01
          hardware_provenance: Illustrative surface-code assumptions for a Clifford workload
```

# Installing engines & backends

ORCA and Q-Chem are programs you install yourself and point ChemRefine at with
`executables:`. Everything else — the machine-learned potentials, PySCF and Qiskit —
is a Python stack, and ChemRefine can install it for you.

## One environment, or one per backend

The MLIP libraries have mutually incompatible dependency stacks (`e3nn==0.4.4` against
`>=0.5`, competing torch trees), so one Python process can only host one backend family.
Two ways to add one:

- **A single backend** — install its extra straight into the ChemRefine environment and
  run as usual:

    ```bash
    pip install "chemrefine[mlip]"        # FAIRChem / UMA (the default backend)
    ```

- **Several conflicting backends** — keep the core light and provision one *managed
  environment* per backend:

    ```bash
    chemrefine backends install mlip-mace mlip-fairchem
    ```

    Each environment is built once with the **same tool that created the environment you
    have activated** (conda / uv / venv, detected automatically), reused by every later
    run, and resolved **by name** at run time — no interpreter paths in your YAML.
    They are built **from the same source as the orchestrator**: a PyPI install pins the
    version, a Git install its commit, and an editable checkout (`pip install -e .`) is
    installed editably too, so a managed environment runs the code you are running — and
    on the **Python that backend supports**, which is not always yours (see below).

`chemrefine backends list` shows what is provisioned. Every run validates its steps'
backends **up front**: a step whose backend is neither importable nor provisioned fails
before any job is submitted, naming the fix — and so does one whose managed environment
holds a different ChemRefine from the one driving the run (provisioned by an older or
another install), naming the `backends install` that brings it up to date.

## Available backends

These are the names `chemrefine backends install` accepts — and the only ones it accepts.
`[mlip]` is a pip extra that aliases `[mlip-fairchem]`; it is not a backend name.

<!-- chemrefine:backends -->

The `model_name` releases column lists, per `task_name`, the names its library takes for
`model_name`; any other name under such a task is refused before the run starts. A library
that declares none takes its own vocabulary.

The backends don't pin a CUDA build of `torch`, so for GPU install the matching `torch`
first (or let the extra resolve the default build). FAIRChem's default checkpoint is
`uma-s-1p2`. PySCF is the exception to one-environment-per-name: `pyscf` and `pyscf-gpu`
deliberately share one, because the GPU extra is a strict superset and two would duplicate
a large libcint/libxc tree for nothing.

For MLIP engines, `task_name` is the only key that selects a backend. To run a model you fine-tuned
yourself, name the library that trained it and point `model_path` at the checkpoint —
there is no `custom_<library>` task for any of them.

## Each backend gets the Python it supports

A backend's dependency stack is isolated so it never has to match anyone else's, and the
**interpreter is part of that stack**. Some backends have no wheels for the newest Pythons —
today `mlip-orb` installs only on 3.12 (orb-models pins `dm-tree==0.1.8`, whose newest wheels
are cp312) and `mlip-chgnet` only up to 3.12 (chgnet ships no cp313 wheel). Without wheels,
pip falls back to building from source, which for those packages means compiling C++.
`mlip-mace` stops at 3.13 for a reason of its own: MACE names no Python past it, and torch
does not support TorchScript, which MACE is built on, on 3.14.

So `chemrefine backends install` builds each environment on the newest Python that backend's
extra installs on, and says which one it picked:

```console
$ chemrefine backends install mlip-orb        # on a 3.13 orchestrator
provisioning mlip-orb on Python 3.12 …
mlip-orb: ~/venvs/chemrefine/share/chemrefine/backends/mlip-orb/bin/python
```

The path shown is the default for a writable (venv/conda) install — the envs live
beside it. On a read-only or system Python they land under
`~/.chemrefine/<interpreter tag>/backends/` instead (e.g. `~/.chemrefine/cpython-313/…`
— tagged, because `$HOME` is routinely shared across clusters, and two machines on
different Pythons must not resolve each other's envs). `$CHEMREFINE_HOME` overrides
both.

Nothing about your run changes: the environment is still resolved by name, and a step still
launches `<env>/bin/python`. Where the interpreter comes from depends on the tool:

- **conda** resolves `python=3.12` from its channels, and **uv** downloads a managed build —
  neither needs anything on the machine.
- a plain **venv** needs a `python3.12` on `PATH` (a distribution package, pyenv, Homebrew, a
  loaded HPC module). If there is none but a `uv` binary is on `PATH`, that is used instead;
  if there is neither, the command says so and stops, rather than starting a doomed build.

`--python` overrides the choice with a version, a command name, or a path:

```bash
chemrefine backends install mlip-orb --python /opt/python3.12/bin/python3
```

It applies only when an environment is **created**. An existing one is extended on the Python
it already has — and if that Python is one the backend cannot install on (an environment
built before a cap was known), the command refuses and tells you to remove the directory,
because installing into it would report success having installed nothing.

The same reason makes the single-environment route unavailable for those backends on a Python
they exclude: `pip install "chemrefine[mlip-orb]"` on 3.13 succeeds and installs no orb, since
every requirement the extra declares is excluded there. Use the managed environment.

## Several backends in one run

Because each step resolves its own backend environment by name, one pipeline can mix
models whose dependency stacks conflict — e.g. a broad MACE screen refined by UMA:

```bash
chemrefine backends install mlip-mace mlip-fairchem   # once
```

```yaml
steps:
  - step: 1                       # broad screen — MACE
    engine: mlip
    operation: opt_sp
    options: { task_name: mace_off, model_name: medium }
    sample: { method: boltzmann, percent_cumulative: 99 }

  - step: 2                       # refine — UMA
    engine: mlip
    operation: opt_sp
    options: { task_name: omol, model_name: uma-s-1p2 }
    sample: { method: min, count: 5 }
```

Step 1 runs each structure with the `mlip-mace` environment's Python, step 2 with
`mlip-fairchem`'s — the conflicting stacks never share a process. The same works for
`mlip-extopt` steps (the gradient server launches from the step's environment) and for
`pyscf`. The `options.backend_python` knob overrides the resolution with an explicit
interpreter (an escape hatch — normally environments are resolved by name only).

## Every pip extra

The full `pip install "chemrefine[…]"` vocabulary, including the ones that are not compute
backends:

<!-- chemrefine:extras -->

`[server]` is flask + waitress — the ExtOpt HTTP server — and MLIP and PySCF extras
pull it in. `[gui]` is the [workflow builder](../workflow/builder.md), `[mcp]` and `[agent]` the
two [AI agent](../workflow/agents.md) routes; `[dev]`, `[docs]` and `[test]` are for
working on ChemRefine itself. `[pyscf-gpu]` targets CUDA 12 — CUDA-11 hosts swap in the
`-cuda11x` wheels.

## Qiskit Nature

Install the molecular stack directly or provision its managed backend:

```bash
pip install "chemrefine[qiskit]"
# From a source checkout: pip install -e ".[qiskit]"
chemrefine backends install qiskit
```

The integral-input API can use `[qiskit-core]` without PySCF. It declares Qiskit
`>=1.4,<2.6`, Nature `>=0.8,<0.9`, Algorithms `>=0.4,<0.5` and SciPy `>=1.13.0`.
`[qiskit]` adds the PySCF adapter for XYZ-driven calculations. Optional providers
have separate extras and managed backend names:

| Managed backend / extra | Additional provider requirements | Base profile |
| --- | --- | --- |
| `qiskit-aer` | CPU Aer `>=0.17,<0.18` | `qiskit` |
| `qiskit-fermionic` | Qiskit `>=2.5,<2.6`, ffsim `>=0.0.84,<0.0.85`, Fermions `>=0.1,<0.2`, Addon SQD `>=0.13.1,<0.14` | `qiskit-aer` |
| `qiskit-runtime` | IBM Runtime `>=0.50,<0.51`, Mitigation `>=0.1.1,<0.2`, Samplomatic `>=0.21,<0.22` | `qiskit-aer` |
| `qiskit-cutting` | Addon Cutting `>=0.10,<0.11` | `qiskit-aer` |
| `qiskit-rdm` | CVXPY `>=1.6.5,<2`, SCS `>=3.2.7.post2,<4` | `qiskit` |
| `qiskit-toolkit` | Fermionic, Runtime, cutting and RDM providers together | Their complete dependency sets |
| `qiskit-resources` | OpenFermion resources `>=1.8.1,<2`, Qualtran `>=0.7.0,<0.8`; Python `>=3.12` | `qiskit` |

Install a profile with `pip install "chemrefine[PROFILE]"` or
`chemrefine backends install PROFILE`. The component graph selects the smallest
profile containing all consumed providers; separately provisioned interpreters
cannot be combined into one worker. `options.backend_python` can name a compatible
custom interpreter. Provision resource estimation separately with
`chemrefine backends install qiskit-resources --python 3.12`.

The `statevector` and `basic_backend` estimators need the core molecular stack;
`aer_statevector` and `aer_shots` need Aer. These all execute locally. IBM hardware
uses the separate [Runtime provider](qiskit-runtime.md). See the
[support status](qiskit-status.md) for method restrictions and unverified hardware paths.

### Aer CUDA: working paths and known failures

GPU simulation needs a CUDA-enabled Aer build within `>=0.17,<0.18`. CPU Aer and
GPU wheels share the `qiskit_aer` import directory, so use one distribution per
environment. The older `qiskit-aer-gpu==0.15.1` wheel is outside this range and
was found incompatible with Qiskit 2.5. A tested Linux alternative is Conda Forge's
CUDA build of Aer 0.17.2:

```bash
conda create -n chemrefine-cuda -c conda-forge python=3.12 'qiskit-aer=0.17.2=*cuda*' cuda-version=12
conda activate chemrefine-cuda
python -m pip install -e '.[qiskit-toolkit]'
python -m pip check
python -c 'from qiskit_aer import AerSimulator; print(AerSimulator().available_devices())'
```

The Conda distribution satisfies the pip Aer requirement; do not force-reinstall
CPU Aer over it. Verify an actual GPU circuit and requested method before scheduling
production work. See the [Aer build instructions](https://github.com/Qiskit/qiskit-aer/blob/main/CONTRIBUTING.md)
for other compatible builds.

Local validation covered statevector and density-matrix GPU simulation. Some
tensor-network sampling workloads failed with `CUTENSORNET_STATUS_INTERNAL_ERROR`
and unusable shot memory. Explicitly choose statevector or density matrix within
its memory budget for affected workloads; ChemRefine preserves the provider failure
and does not replace the configured method automatically.

Set `device: cuda`, select a CUDA-capable estimator or sampler, and supply a GPU
budget (`max_gpus: 1` for local dispatch or a GPU-requesting SLURM header). A custom
worker must use compatible SDKs and the same ChemRefine source/version as the
orchestrator. CUDA Aer is a classical simulator; hardware submission uses Runtime.

### Keep the executing environment with the checkpoint

Record package versions from the worker interpreter that ran the calculation:

```bash
python -m pip check
python -m pip freeze > checkpoint-python-packages.txt
python -c 'import platform, sys; print(sys.version); print(platform.platform())' > checkpoint-platform.txt
# Retain native package builds for a Conda CUDA environment:
conda list --explicit > checkpoint-conda-explicit.txt
```

Preserve the ChemRefine revision, GPU/driver identity, execution options and seeds
alongside [integral and bound-circuit checkpoints](qiskit-checkpoints.md). Package
inventories alone cannot reconstruct the prepared Hamiltonian or uncommitted source.

## FAIRChem model access

The UMA / OMol checkpoints are gated on Hugging Face: request access to the
[UMA repository](https://huggingface.co/facebook/UMA) and authenticate your machine with a
Hugging Face token. Follow the
[FAIRChem documentation](https://fair-chem.github.io/) for the current access +
authentication steps — they are defined upstream and may change.

## If a backend will not install

| Symptom | Likely cause |
|---------|--------------|
| `backend '…' is not available` at run start | The step's backend is neither importable nor provisioned — run `chemrefine backends install <extra>` (on a cluster: on a login node), or install `chemrefine[<extra>]` into the main environment. |
| `No matching distribution found for chemrefine==…` during `backends install` | ChemRefine came from an index that pip does not reach from here (a TestPyPI dev build, or a mirror named only on the original install's command line), so the version it pins is not there. Install ChemRefine from PyPI, Git or a checkout — `backends install` reinstalls from the same source. |
| A C++ wall (`dm-tree`, abseil, `enum class … : uint8_t`) or a torch source build during an install | A hand-made environment on a Python that backend has no wheels for. `chemrefine backends install <extra>` builds on a Python the backend supports — see [above](#each-backend-gets-the-python-it-supports). |
| `installs on Python 3.12 … neither python3.12 nor uv is on PATH` | The env tool in use (a plain venv) cannot produce the interpreter that backend needs. Install one — `pip install uv` is enough, it downloads the rest — or pass `--python /path/to/python3.12`. |
| `holds a different ChemRefine from the one running` at run start | The environment was provisioned by another install of ChemRefine — an upgrade since, or another checkout. Re-run `chemrefine backends install <extra>`; it installs into the environment that is there. |
| `was built on Python 3.13, which chemrefine[…] does not install on` | The environment predates the backend's Python constraint and holds nothing. Remove the directory it names and re-run `chemrefine backends install <extra>`. |
| `Server crashed during startup` (MLIP) | Check the per-job `server_${SLURM_JOB_ID}.log`; common causes are out-of-memory at model load or a missing Hugging Face token for FAIRChem. |

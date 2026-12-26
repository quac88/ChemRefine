"""Small, specified CPU reference computations through the same SCF adapter as real jobs."""

from __future__ import annotations

import math
from typing import Any

import numpy as np
from numpy.typing import NDArray

from chemrefine.engines.pyscf import _runtime
from chemrefine.errors import ConfigError
from chemrefine.quantities import BOHR_TO_ANGSTROM, HARTREE_TO_J

# Reference geometries in angstrom. The bond minimum used the zero of the analytic
# gradient, and its frequency used an analytic Hessian and 1.00782503223 u per atom.
# The release check instead minimizes energies and differentiates them numerically.
REFERENCE = {
    "atom": ("H · unrestricted HF / STO-3G, doublet", "Eh", -0.46658184955727533, 1e-8),
    "short": ("H₂ · RHF / STO-3G at 0.50 Å", "Eh", -1.042996274540095, 1e-8),
    "bond": ("H₂ · RHF / STO-3G at 0.74 Å", "Eh", -1.1167593073964255, 1e-8),
    "long": ("H₂ · RHF / STO-3G at 1.50 Å", "Eh", -0.9108735545943865, 1e-8),
    "gradient": ("H₂ · analytic gradient at 0.74 Å", "Eh/bohr", 0.027679600706795204, 1e-7),
    "balance": ("H₂ · translational gradient balance", "Eh/bohr", 0.0, 1e-8),
    "optimized": ("H₂ · equilibrium bond length", "Å", 0.7122298538744799, 2e-5),
    "minimum": ("H₂ · optimized energy", "Eh", -1.117505885116132, 1e-8),
    "stretch": ("H₂ · harmonic stretch, STO-3G model", "cm⁻¹", 5481.24390942, 0.5),
    # Independent stationary point from a direct gradient root at RHF/STO-3G.
    # Frequency references use finite differences of gradients at +/- 0.0003 bohr.
    "water_r": ("H₂O · optimized OH bond", "Å", 0.9894093181130946, 2e-5),
    "water_a": ("H₂O · optimized HOH angle", "°", 100.02687978204055, 2e-3),
    "water_hf": ("H₂O · optimized RHF / STO-3G", "Eh", -74.96590119230036, 1e-7),
    "bend": ("H₂O · bend, harmonic model", "cm⁻¹", 2170.04578954, 0.5),
    "symmetric": ("H₂O · symmetric stretch", "cm⁻¹", 4140.00196938, 0.5),
    "asymmetric": ("H₂O · asymmetric stretch", "cm⁻¹", 4391.06685356, 0.5),
}


def _single_point(yz: NDArray[np.float64]) -> tuple[float, NDArray[np.float64], Any]:
    """A neutral, closed-shell bent geometry with two symmetry-related hydrogen atoms."""
    y, z = yz
    mol = _runtime.build_mol(
        symbols=["O", "H", "H"],
        charge=0,
        multiplicity=1,
        basis="sto-3g",
        positions_angstrom=np.array([[0.0, 0.0, 0.0], [0.0, y, z], [0.0, -y, z]]),
    )
    energy, g, meta, hf = _runtime.run_dft(
        mol, method="hf", xc=None, use_df=False, want_gpu=False, nthreads=1, dograd=True
    )
    if not meta["converged"]:
        raise ConfigError("Water reference did not converge.")
    grad = np.array([g[1][1] - g[2][1], g[1][2] + g[2][2]]) / BOHR_TO_ANGSTROM
    return energy, grad, hf


def _optimize_water() -> dict[str, float]:
    """Optimize the two internal degrees of freedom, then inspect the full Cartesian Hessian."""
    from scipy.constants import atomic_mass, c
    from scipy.optimize import minimize

    result = minimize(
        lambda yz: _single_point(yz)[:2],
        np.array([0.7572, 0.5865]),
        method="BFGS",
        jac=True,
        options={"gtol": 1e-6, "maxiter": 30},
    )
    if not result.success:
        raise ConfigError("Water geometry optimization failed.")
    energy, _, hf = _single_point(result.x)
    # Atom-pair, Cartesian-pair layout → two composite atom/Cartesian indices.
    hessian = hf.Hessian().kernel().transpose(0, 2, 1, 3).reshape(9, 9)
    masses = np.repeat([15.99491461957, 1.00782503223, 1.00782503223], 3) * atomic_mass
    matrix = (
        hessian
        * (HARTREE_TO_J / (BOHR_TO_ANGSTROM * 1e-10) ** 2)
        / np.sqrt(np.outer(masses, masses))
    )
    eig = np.linalg.eigvalsh((matrix + matrix.T) / 2)
    if not np.isfinite(eig).all() or eig[-3] <= 0 or abs(eig[0]) > 1e-4 * eig[-3]:
        raise ConfigError("Unexpected curvature at the reference minimum.")
    frequencies = np.sqrt(eig[-3:]) / (2 * math.pi * c * 100)
    y, z = result.x
    return {
        "water_r": math.hypot(y, z),
        "water_a": math.degrees(2 * math.atan2(y, z)),
        "water_hf": energy,
        "bend": float(frequencies[0]),
        "symmetric": float(frequencies[1]),
        "asymmetric": float(frequencies[2]),
    }


def _hf(length: float, *, gradient: bool = False) -> tuple[float, list[list[float]]]:
    """Return a neutral hydrogen atom for zero length, else a neutral closed-shell dimer."""
    molecule = _runtime.build_mol(
        symbols=["H", "H"] if length else ["H"],
        positions_angstrom=np.array(
            [[0.0, 0.0, 0.0], [0.0, 0.0, length]] if length else [[0.0, 0.0, 0.0]]
        ),
        charge=0,
        multiplicity=1 if length else 2,
        basis="sto-3g",
    )
    energy, forces, meta, _ = _runtime.run_dft(
        molecule, method="hf", xc=None, use_df=False, want_gpu=False, nthreads=1, dograd=gradient
    )
    if not meta["converged"] or not math.isfinite(energy):
        raise ConfigError("The reference SCF did not converge.")
    return energy, forces


def measure() -> dict[str, float]:
    """Recompute the one-dimensional minimum and force constant without cached values."""
    from scipy.constants import atomic_mass, c
    from scipy.optimize import minimize_scalar

    def energy(length: float) -> float:
        """Electronic energy including the nuclear repulsion at a fixed distance."""
        return _hf(length)[0]

    bond, grad = _hf(0.74, gradient=True)
    minimum = minimize_scalar(energy, bounds=(0.6, 0.9), method="bounded", options={"xatol": 1e-8})
    x = float(minimum.x)
    step = 0.001
    curvature = (energy(x - step) - 2 * minimum.fun + energy(x + step)) / step**2
    if not minimum.success or curvature <= 0:
        raise ConfigError("The optimized reference is not a stable minimum.")
    reduced_mass = 1.00782503223 * atomic_mass / 2
    k = curvature * HARTREE_TO_J / 1e-20
    return {
        **_optimize_water(),
        "atom": energy(0),
        "short": energy(0.5),
        "bond": bond,
        "long": energy(1.5),
        "gradient": grad[1][2],
        "balance": float(np.linalg.norm(np.sum(grad, axis=0))),
        "optimized": x,
        "minimum": float(minimum.fun),
        "stretch": math.sqrt(k / reduced_mass) / (2 * math.pi * c * 100),
    }

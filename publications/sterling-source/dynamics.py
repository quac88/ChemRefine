"""Explicitly run an ASE dynamics check on a local, trusted decane model.

No checkpoint or trajectory is downloaded. A short run is a stability check only.
"""

from __future__ import annotations

import argparse
from pathlib import Path


def main():
    import numpy as np
    from ase import units
    from ase.constraints import FixCom
    from ase.io import read
    from ase.md.langevin import Langevin
    from ase.md.velocitydistribution import Stationary

    try:
        from ase.md.velocitydistribution import thermalize_momenta
    except ImportError:  # ASE 3.26 to 3.28
        from ase.md.velocitydistribution import (
            MaxwellBoltzmannDistribution as thermalize_momenta,
        )
    from mace.calculators import MACECalculator

    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("model", type=Path)
    p.add_argument("geometry", type=Path)
    p.add_argument("destination", type=Path)
    p.add_argument("--steps", type=int, default=200)
    p.add_argument("--fs", type=float, default=0.5)
    p.add_argument("--temperature", type=float, default=298.15)
    p.add_argument("--seed", type=int, default=42)
    p.add_argument("--device", choices=["cpu", "cuda"], default="cpu")
    p.add_argument("--head", help="Model head to evaluate for a multihead fine-tune")
    a = p.parse_args()
    if not (a.steps > 0 and 0 < a.fs <= 1.0 and 0 < a.temperature <= 1000):
        p.error("Use positive steps, timestep up to 1 fs and a 0\u20131000 K temperature")
    atoms = read(a.geometry, index=0)
    if atoms.get_chemical_formula() != "C10H22":
        p.error("Expected decane")
    a.destination.mkdir(mode=0o700)
    rng = np.random.default_rng(a.seed)
    kwargs = {"head": a.head} if a.head else {}
    atoms.calc = MACECalculator(model_paths=str(a.model), device=a.device, **kwargs)
    atoms.set_constraint(FixCom())
    thermalize_momenta(atoms, temperature_K=a.temperature, rng=rng)
    Stationary(atoms)
    traj = a.destination / "trajectory.traj"
    from ase.io.trajectory import Trajectory

    with Trajectory(str(traj), "w", atoms) as stream:
        md = Langevin(
            atoms,
            a.fs * units.fs,
            temperature_K=a.temperature,
            friction=0.01 / units.fs,
            fixcm=False,
            rng=rng,
            logfile=str(a.destination / "md.log"),
        )

        def record():
            if not (
                np.isfinite(atoms.positions).all() and np.isfinite(atoms.get_potential_energy())
            ):
                raise RuntimeError("Unstable trajectory")
            stream.write(atoms)

        md.attach(record, interval=1)
        md.run(a.steps)


if __name__ == "__main__":
    main()

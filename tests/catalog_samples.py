"""Small complete offline publication for the catalog and its clients."""

from chemrefine.catalog_models import Observation, ResultManifest, Stage


def manifest(run_id="a" * 32, label="Example", producer="lab"):
    """Return a fresh, portable cache-level observation without private identifiers."""
    water = Observation(
        structure_id="0",
        symbols=("O", "H", "H"),
        positions_angstrom=((0.0, 0.0, 0.0), (0.958, 0.0, 0.0), (-0.24, 0.927, 0.0)),
        energy_hartree=-76.27,
        converged=True,
    )
    stage = Stage(
        number=1,
        engine="pyscf",
        operation="sp",
        charge=0,
        multiplicity=1,
        fingerprint="b" * 16,
        cache_hit=False,
        observations=(water,),
        selected=(0,),
    )
    return ResultManifest(
        producer=producer,
        label=label,
        run_id=run_id,
        config_sha256="c" * 64,
        action="run",
        started_at=1000.0,
        ended_at=1001.0,
        evidence="cache",
        steps=(stage,),
    )

"""Opt-in readers for ordered ORCA paths and their individual saddle searches."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

from ase import Atoms

from chemrefine.engines.api import NativePath, PathRoute
from chemrefine.engines.orca import inspect
from chemrefine.engines.orca.output.saddle import verify_saddle, verify_scan_ts
from chemrefine.engines.orca.output.scan import scan_settings, verify_scan
from chemrefine.ids import StepTemplate
from chemrefine.state import StepContext


def path_route(
    kind: str, template: StepTemplate, ctx: StepContext, render: Callable[[Path], str]
) -> PathRoute:
    """Check the complete request before work and pair it with the matching native reader."""
    indices: tuple[int, ...] = ()
    endpoint: Path | None = None
    if kind in {"pes", "scants"}:
        indices = scan_settings(template.text).atoms
    elif kind == "irc":
        from chemrefine.engines.orca.output.irc import irc_settings

        irc_settings(template.text)
    elif kind.startswith("neb"):
        settings = inspect.band_settings(template.text)
        endpoint = template.path.parent / settings.file
        preview = render(ctx.step_dir / "preview.xyz").rsplit("* xyzfile", 1)[0]
        actual = inspect.band_settings(preview)
        if not Path(actual.file).is_absolute() or Path(actual.file).resolve() != endpoint.resolve():
            raise ValueError("NEB product file is missing or changed during rendering")

    def read(rendered: str, text: str, out: Path, seed: Atoms, product: Atoms | None) -> NativePath:
        if kind in {"pes", "scants"}:
            scan_reader = verify_scan if kind == "pes" else verify_scan_ts
            return scan_reader(
                rendered=rendered,
                text=text,
                submitted=seed,
                charge=ctx.charge,
                multiplicity=ctx.multiplicity,
            )
        if kind == "optts":
            point = verify_saddle(
                rendered=rendered,
                text=text,
                submitted=seed,
                charge=ctx.charge,
                multiplicity=ctx.multiplicity,
            )
            return NativePath(points=(), saddle=point)
        if product is not None:
            from chemrefine.engines.orca.output.band import verify_band

            return verify_band(
                rendered=rendered,
                text=text,
                out_path=out,
                submitted=seed,
                product=product,
                charge=ctx.charge,
                multiplicity=ctx.multiplicity,
            )
        from chemrefine.engines.orca.output.irc import verify_irc

        return verify_irc(
            rendered=rendered,
            text=text,
            out_path=out,
            submitted=seed,
            charge=ctx.charge,
            multiplicity=ctx.multiplicity,
        )

    return PathRoute(read, indices, endpoint, separate_reader=kind == "irc" or endpoint is not None)

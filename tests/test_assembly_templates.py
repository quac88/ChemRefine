"""Exercise the opt-in ORCA assembly grammar independently of the ordinary parser."""

from pathlib import Path

import pytest

from chemrefine.engines.orca.inspect import (
    AssemblySettings,
    assembly_settings,
    inspect_template,
    scientific_kind,
)

_TEMPLATES = Path(__file__).parent / "data/e2e/cases/host_guest/templates"
_DOCK = '%docker guest "cl.xyz" end'
_SOLVATE = "%solvator nsolv 2 end"


def test_recorded_host_guest_templates() -> None:
    """Inspect both stages of the archived run without resolving the guest path."""
    assert assembly_settings((_TEMPLATES / "step1.inp").read_text()) == AssemblySettings(
        "docker", "cl.xyz", -1, None, 1
    )
    assert assembly_settings((_TEMPLATES / "step2.inp").read_text()) == AssemblySettings(
        "solvator", None, None, None, 2, "water"
    )


def test_docking_preserves_the_original_guest_path_and_state() -> None:
    """A hash or space inside a quoted path cannot hide a later guest setting."""
    template = """
    !XTB2 DOCKER PAL4
    %maxcore 1200
    %Docker
       Guest "../My Guests/ion#2.xyz" # GuestCharge -3
       GuestCharge +1 GuestMult 2
       DockLevel QUICK FixHost TRUE
       NRepeatGuest 1 Cumulative false NOpt 3
    End
    """
    assert assembly_settings(template) == AssemblySettings(
        "docker", "../My Guests/ion#2.xyz", 1, 2, 1
    )


@pytest.mark.parametrize(
    ("template", "expected"),
    [
        (f"! XTB\n{_DOCK}", AssemblySettings("docker", "cl.xyz", None, None, 1)),
        (
            '!xtb\n%docker guest "file.xyz" guestcharge 0 guestmult 1 fixhost false end',
            AssemblySettings("docker", "file.xyz", 0, 1, 1),
        ),
        (
            '! XTB ALPB(WATER)\n%solvator nsolv 1 solventfile "water.xyz" end',
            AssemblySettings("solvator", "water.xyz", None, None, 1, "water"),
        ),
        (
            '! XTB2\n%solvator solventfile "Custom #1.xyz" nsolv 7 end',
            AssemblySettings("solvator", "Custom #1.xyz", None, None, 7),
        ),
        (
            "!GFN2-XTB SOLVATOR ALPB(ETHANOL)\n%pal nprocs 2 end\n"
            "%solvator ClusterMode Docking NSolv 3 FixSolute true end\n"
            "%docker DockLevel Quick end\n%output JSONPropFile True end",
            AssemblySettings("solvator", None, None, None, 3, "ethanol"),
        ),
    ],
)
def test_explicit_and_inferred_assembly_templates(
    template: str, expected: AssemblySettings
) -> None:
    """Resolve explicit and inferred blocks to the same operation as the ordinary reader."""
    assert assembly_settings(template) == expected
    assert inspect_template(template).operation == expected.kind


def test_nonassembly_templates_and_existing_dispatch_are_unchanged() -> None:
    """Commented directives and quoted filenames do not opt in to assembly."""
    assert assembly_settings("# ! DOCKER\n! HF Opt # %solvator NSolv 1 end") is None
    assert assembly_settings('! HF\n%pointcharges "%docker"') is None
    assert assembly_settings("! XTB2") is None
    assert inspect_template("! DOCKER").operation == "docker"
    with pytest.raises(ValueError, match="EnGrad"):
        scientific_kind("! DOCKER")
    assert inspect_template(f"! XTB Opt\n{_DOCK}").operation == "docker"


@pytest.mark.parametrize(
    "template",
    [
        "! DOCKER",
        "! XTB DOCKER",
        "! XTB SOLVATOR",
        _DOCK,
        f"! XTB SOLVATOR\n{_DOCK}",
        f"! XTB DOCKER ALPB(WATER)\n{_SOLVATE}",
        f"! XTB DOCKER SOLVATOR\n{_DOCK}",
        f"! XTB XTB2\n{_DOCK}",
        f"! XTB PAL4\n%pal nprocs 2 end\n{_DOCK}",
        f"! XTB ALPB(WATER) ALPB(ETHANOL)\n{_SOLVATE}",
        f"! XTB ALPB()\n{_SOLVATE}",
        f"! HF\n{_DOCK}",
        f"! XTB\n{_DOCK}\n$new_job\n! HF SP",
        f"! XTB\n{_DOCK}\n* xyzfile 0 1 other.xyz",
        f"! XTB\n{_DOCK}\n%coords end",
        f"! XTB\n{_DOCK}\n%compound end",
        f"! XTB\n%maxcore 0\n{_DOCK}",
        f"! XTB\n{_DOCK}\n{_DOCK}",
        f"! XTB ALPB(WATER)\n{_SOLVATE} {_SOLVATE}",
        f"! XTB ALPB(WATER)\n{_SOLVATE}\n{_DOCK}",
        f"! XTB ALPB(WATER)\n{_SOLVATE}\n%docker fixhost false end",
        '! XTB\n%docker guest "a.xyz" ! HF end',
        '! XTB\n%docker guest "a.xyz" guest "b.xyz" end',
        '! XTB\n%docker guest "a.xyz" guestcharge -1 GUESTCHARGE -1 end',
        '! XTB\n%docker guest "a.xyz" guestcharge 0.5 end',
        '! XTB\n%docker guest "a.xyz" guestmult 0 end',
        '! XTB\n%docker guest "a.xyz" nrepeatguest 2 end',
        '! XTB\n%docker guest "a.xyz" cumulative true end',
        '! XTB\n%docker guest "a.xyz" docklevel screening end',
        '! XTB\n%docker guest "a.xyz" fixhost maybe end',
        '! XTB\n%docker guest "a.xyz" end trailing',
        '! XTB\n%docker guest "a.xyz"',
        '! XTB\n%docker guest "a.xyz end',
        '! XTB\n%docker guest "   " end',
        '! XTB\n%docker guest "" end',
        "! XTB\n%docker guest a.xyz end",
        "! XTB\n%docker docklevel quick end",
        "! XTB\n%docker end",
        "! XTB\n%solvator nsolv 1 end",
        '! XTB ALPB(WATER)\n%solvator nsolv 1 solventfile "  " end',
        '! XTB\n%solvator nsolv 1 solventfile "a.xyz" solventfile "b.xyz" end',
        "! XTB ALPB(WATER)\n%solvator clustermode docking end",
        "! XTB ALPB(WATER)\n%solvator nsolv 1 nsolv 2 end",
        "! XTB ALPB(WATER)\n%solvator nsolv 0 end",
        "! XTB ALPB(WATER)\n%solvator nsolv -1 end",
        "! XTB ALPB(WATER)\n%solvator nsolv 2.5 end",
        "! XTB ALPB(WATER)\n%solvator nsolv 1 fixsolute false end",
        "! XTB ALPB(WATER)\n%solvator nsolv 1 clustermode stochastic end",
        "! XTB ALPB(WATER)\n%solvator nsolv 1 droplet true end",
    ],
)
def test_incomplete_or_ambiguous_assemblies_are_refused(template: str) -> None:
    """A malformed assembly can never silently turn into a single-point calculation."""
    with pytest.raises(ValueError):
        assembly_settings(template)


@pytest.mark.parametrize("other", ["Opt", "SP", "EnGrad", "Freq", "GOAT", "IRC", "Bohrs"])
def test_docking_rejects_another_operation_or_unit(other: str) -> None:
    """Only the scientific route requires the requested job to be unambiguous."""
    with pytest.raises(ValueError, match="keyword"):
        assembly_settings(f"! XTB {other}\n{_DOCK}")

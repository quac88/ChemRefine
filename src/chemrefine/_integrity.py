"""Evidence about replacements, dependency scopes and parser failures."""

from __future__ import annotations

from typing import TYPE_CHECKING, NamedTuple

if TYPE_CHECKING:
    from collections.abc import Mapping


class Component(NamedTuple):
    """An opaque name expected to occupy exactly one directory component."""

    name: str


def safe_component(name: str) -> bool:
    """Validate a stored ID before treating it as a POSIX path component."""
    from chemrefine import _decisions

    safe = name not in {"", ".", ".."} and "/" not in name and "\0" not in name
    return _decisions.choose(Component(name), safe)


class ManifestPath(NamedTuple):
    """Relative entries are portable inside a step. Legacy absolute references are explicit."""

    absolute: bool
    parts: tuple[str, ...]
    contained: bool

    def allowed(self) -> bool:
        """Keep explicit references and refuse malformed or escaping relative names."""
        from chemrefine import _decisions

        clean = bool(self.parts) and all("\0" not in part for part in self.parts)
        return _decisions.choose(
            self, clean and (self.absolute or (".." not in self.parts and self.contained))
        )


class Replacement(NamedTuple):
    """What the staged file is after its contents and mode have been synced."""

    same_file: bool
    single_link: bool
    complete: bool

    def allowed(self) -> bool:
        """Only promote the same private file with the full expected payload."""
        from chemrefine import _decisions

        return _decisions.choose(self, self.same_file and self.single_link and self.complete)


class Dependencies(NamedTuple):
    """Fields contributing to a particular calculation or aggregate identity."""

    scope: str
    option_files: bool = False
    auxiliary_files: bool = False


class InputProof(NamedTuple):
    """Row-key match, presence of an independent parent digest, and digest match."""

    rows: tuple[tuple[bool, bool, bool], ...]


def check_inputs(
    current: Mapping[str, tuple[str, str]], stored: Mapping[str, tuple[str, str]]
) -> None:
    """Refuse conflicting provenance before a matching row can be adopted or archived."""
    from chemrefine import _decisions
    from chemrefine.errors import CacheError

    evidence = InputProof(
        tuple(
            (key == old_key, bool(old_digest), digest == old_digest)
            for sid, (key, digest) in current.items()
            if sid in stored
            for old_key, old_digest in (stored[sid],)
        )
    )
    conflict = any(same and known and not agrees for same, known, agrees in evidence.rows)
    if _decisions.choose(evidence, conflict):
        raise CacheError(
            "a matching manifest row has a conflicting parent digest. "
            "Check the input files before reusing the calculation."
        )


class Diagnostic(NamedTuple):
    """An engine observation independent of the wording in its log."""

    source: str
    terminated: bool | None = None
    converged: bool | None = None


class ExitEvidence(NamedTuple):
    """What the run log adds when an engine has no verdict for a usable frame."""

    footer_ok: bool | None
    cut_short: bool

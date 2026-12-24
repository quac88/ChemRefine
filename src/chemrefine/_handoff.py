"""Private consumer requirements for scientific workflow boundaries."""

from __future__ import annotations

from typing import TYPE_CHECKING, NamedTuple, TypeAlias

if TYPE_CHECKING:
    from collections.abc import Iterable

    from chemrefine._scientific import Pair
    from chemrefine.config import EnergyType


class Member(NamedTuple):
    """One occurrence and the energy fields it actually carries."""

    sid: str
    parent: str | None
    energies: tuple[bool, bool, bool, bool]


class Selection(NamedTuple):
    """Eligibility and grouping before numerical filtering."""

    members: tuple[Member, ...]
    energy: EnergyType | None
    grouped: bool


Parent: TypeAlias = tuple[str, str | None]
"""Structure ID and, when available, the revision of the evidence being compared."""


class Parents(NamedTuple):
    """Selected occurrences and the ordered input binding expected by the consumer."""

    selected: tuple[Parent, ...]
    required: tuple[Parent, ...]

    def check(self) -> str:
        """Identify the first conflicting occurrence without inventing missing evidence."""
        from chemrefine import _decisions

        expected = "match"
        if len(self.selected) != len(self.required):
            expected = "count"
        else:
            for (sid, actual), (wanted, revision) in zip(self.selected, self.required, strict=True):
                if sid != wanted:
                    expected = "order"
                    break
                if not actual or not actual.strip() or not revision or not revision.strip():
                    expected = "unverified"
                elif actual != revision:
                    expected = "revision"
                    break
        return _decisions.choose(self, expected)


class Training(NamedTuple):
    """Ordered energy/force pair decisions for one dataset."""

    statuses: tuple[str, ...]
    require_verified: bool


def training(pairs: Iterable[Pair], *, require_verified: bool) -> tuple[int, str] | None:
    """Return the first row a trainer cannot use, preserving the original error order."""
    from chemrefine import _decisions, _scientific

    statuses = []
    refusal = None
    for index, labels in enumerate(pairs):
        status = _scientific.pair(*labels)
        statuses.append(status)
        if status == "match" or (status == "unverified" and not require_verified):
            continue
        refusal = index, status
        break
    return _decisions.choose(Training(tuple(statuses), require_verified), refusal)


class Partition(NamedTuple):
    """Subset sizes after the existing NumPy rounding, before drawing a permutation."""

    total: int
    validation: int
    test: int
    requested: bool


class Modes(NamedTuple):
    """Evidence required to attempt a normal-mode displacement."""

    random: bool
    tensor: bool
    frequencies: bool


class Column(NamedTuple):
    """A selected vibrational mode and its Cartesian axes."""

    mode: int
    columns: int
    positions: tuple[int, ...]
    vector: tuple[int, ...]

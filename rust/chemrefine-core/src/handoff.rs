//! Compatibility of scientific outputs with the next consumer. The executor
//! supplies evidence in occurrence order and retains all numerical payloads.

use crate::scientific::{EnergyKind, Pair};
use std::collections::BTreeMap;

/// One occurrence in a collection. Equal structure IDs do not collapse occurrences.
pub struct Member {
    /// Opaque structure identifier.
    pub id: Vec<u8>,
    /// Explicit lineage, when present.
    pub parent: Option<Vec<u8>>,
    /// Presence of electronic, Gibbs, enthalpy and zero-point-corrected energy.
    pub energies: [bool; 4],
}

/// Inputs eligible for a filter, before sorting or computing any populations.
#[derive(Debug, Default, PartialEq, Eq)]
pub struct Selection {
    /// Original ordinals, grouped in first-appearance order.
    pub groups: Vec<Vec<usize>>,
    /// Electronically labelled occurrences lacking the requested thermal energy.
    pub missing: Vec<usize>,
}

/// An unfiltered geometry handoff retains even energyless backfills. Filtering
/// requires an electronic result first and then the requested ranking field.
#[must_use]
pub fn selection(rows: &[Member], energy: Option<EnergyKind>, by_parent: bool) -> Selection {
    let mut plan = Selection::default();
    let mut groups = BTreeMap::new();
    for (i, row) in rows.iter().enumerate() {
        if let Some(kind) = energy {
            if !row.energies[0] {
                continue;
            }
            let present = match kind {
                EnergyKind::Electronic => true,
                EnergyKind::Gibbs => row.energies[1],
                EnergyKind::Enthalpy => row.energies[2],
                EnergyKind::ZeroPointCorrected => row.energies[3],
            };
            if !present {
                plan.missing.push(i);
                continue;
            }
        }
        let group = if by_parent && energy.is_some() {
            let parent = row
                .parent
                .as_ref()
                .filter(|p| !p.is_empty())
                .unwrap_or(&row.id);
            *groups.entry(parent).or_insert(plan.groups.len())
        } else {
            0
        };
        if group == plan.groups.len() {
            plan.groups.push(Vec::new());
        }
        plan.groups[group].push(i);
    }
    plan
}

/// A selected structure and the exact evaluation the consumer expects, when known.
pub type Parent = (Vec<u8>, Option<Vec<u8>>);

/// The first incompatible property of an ordered input collection.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Link {
    /// All occurrences and their supplied revisions agree.
    Match,
    /// The legacy collection does not include complete evaluation evidence.
    Unverified,
    /// A member is missing or extra.
    Count,
    /// The wrong structure occurrence would receive an input.
    Order,
    /// An ID was reused across different scientific evaluations.
    Revision,
}

/// Compare in order, never joining by energy rank or collapsing a repeated ID.
#[must_use]
pub fn parents(selected: &[Parent], required: &[Parent]) -> Link {
    if selected.len() != required.len() {
        return Link::Count;
    }
    let mut status = Link::Match;
    for ((actual, produced), (expected, wanted)) in selected.iter().zip(required) {
        if actual != expected {
            return Link::Order;
        }
        match (produced, wanted) {
            (Some(a), Some(b)) if !a.is_empty() && !b.is_empty() => {
                if a != b {
                    return Link::Revision;
                }
            }
            _ => status = Link::Unverified,
        }
    }
    status
}

/// The first training label the consumer cannot use. Legacy callers can retain
/// complete historical rows without claiming that their provenance was verified.
#[must_use]
pub fn training(rows: &[Pair], require_verified: bool) -> Option<(usize, Pair)> {
    rows.iter()
        .copied()
        .enumerate()
        .find(|(_, evidence)| match evidence {
            Pair::Match => false,
            Pair::Unverified => require_verified,
            Pair::MissingEnergy | Pair::MissingForces | Pair::Conflict => true,
        })
}

/// Positions at which the validation and test subsets begin, in the seeded
/// permutation. A nonzero validation request always receives at least one row.
#[must_use]
pub fn partition(
    total: usize,
    validation: usize,
    test: usize,
    requested: bool,
) -> Option<(usize, usize)> {
    let start_test = total.checked_sub(test)?;
    let start_valid = start_test.checked_sub(validation.max(usize::from(requested)))?;
    (start_valid > 0).then_some((start_valid, start_test))
}

/// Prerequisites for using the result of a frequency calculation.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Modes {
    /// The consumer can ask for displacement columns.
    Ready,
    /// A frequency table cannot replace a displacement tensor.
    MissingTensor,
    /// Random sampling needs the engine's identified vibrations.
    MissingFrequencies,
}

/// A reported empty table is distinct from an absent table.
#[must_use]
pub const fn modes(random: bool, tensor: bool, frequencies: bool) -> Modes {
    match (random, tensor, frequencies) {
        (_, false, _) => Modes::MissingTensor,
        (true, true, false) => Modes::MissingFrequencies,
        _ => Modes::Ready,
    }
}

/// What the selected displacement column can supply.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Column {
    /// The column has the same Cartesian axes as the frame.
    Ready,
    /// A frequency was reported without a corresponding column.
    Outside,
    /// The column's axes cannot be applied to this geometry.
    Shape,
}

/// Select a displacement column without doing any numerical work.
#[must_use]
pub fn column(index: usize, columns: usize, positions: &[usize], vector: &[usize]) -> Column {
    if index >= columns {
        Column::Outside
    } else if !matches!(positions, [_, 3]) || positions != vector {
        Column::Shape
    } else {
        Column::Ready
    }
}

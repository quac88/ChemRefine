//! Typed scientific decisions. The caller owns the coordinates, arrays, digests and I/O.

use std::collections::BTreeSet;
use std::marker::PhantomData;

/// The four ranking fields are all expressed in hartree, but have different meanings.
#[derive(Clone, Copy, Debug, Eq, PartialEq)]
pub enum EnergyKind {
    /// Electronic energy.
    Electronic,
    /// Gibbs free energy.
    Gibbs,
    /// Total enthalpy.
    Enthalpy,
    /// Electronic energy including the zero-point correction.
    ZeroPointCorrected,
}

impl EnergyKind {
    /// Canonical result field for ranking, sampling and reporting.
    #[must_use]
    pub const fn field(self) -> &'static str {
        match self {
            Self::Electronic => "energy_hartree",
            Self::Gibbs => "gibbs_hartree",
            Self::Enthalpy => "enthalpy_hartree",
            Self::ZeroPointCorrected => "energy_zpe_hartree",
        }
    }
}

/// Units supported by the existing conversion table. No implicit conversion paths.
#[derive(Clone, Copy, Debug, Eq, PartialEq)]
pub enum Unit {
    /// Molecular energy in atomic units.
    Hartree,
    /// Energy in electronvolts.
    ElectronVolt,
    /// Molar energy in kJ/mol.
    KilojouleMol,
    /// Molar energy in kcal/mol.
    KilocalorieMol,
    /// Atomic unit of length.
    Bohr,
    /// Cartesian length.
    Angstrom,
    /// Atomic units of force or gradient.
    HartreePerBohr,
    /// ASE units of force or gradient.
    EvPerAngstrom,
}

/// Distinguish a change of scale from reversing a derivative to obtain a force.
#[derive(Clone, Copy, Debug, Eq, PartialEq)]
pub enum Convention {
    /// Preserve the physical meaning and sign.
    Scale,
    /// Convert an energy gradient to a force.
    GradientToForce,
}

/// The same anchors and order of operations as Python's quantities module.
/// An unsupported conversion has no factor. Multiplication of payloads remains in Python.
#[must_use]
pub fn factor(from: Unit, to: Unit, convention: Convention) -> Option<f64> {
    use Unit::*;
    const EV: f64 = 27.211_386_245_988;
    const ANGSTROM: f64 = 0.529_177_210_903;
    const KJ: f64 = (4.359_744_722_206e-18 * 1.0e-3) * 6.022_140_76e23;
    const CAL: f64 = 1.0 / 4.184;
    const KCAL: f64 = KJ * CAL;
    const DERIVATIVE: f64 = EV / ANGSTROM;
    let scale = match (from, to) {
        (Hartree, ElectronVolt) => EV,
        (ElectronVolt, Hartree) => 1.0 / EV,
        (Hartree, KilojouleMol) => KJ,
        (KilojouleMol, Hartree) => 1.0 / KJ,
        (Hartree, KilocalorieMol) => KCAL,
        (KilocalorieMol, Hartree) => 1.0 / KCAL,
        (KilojouleMol, KilocalorieMol) => CAL,
        (KilocalorieMol, KilojouleMol) => 1.0 / CAL,
        (Bohr, Angstrom) => ANGSTROM,
        (Angstrom, Bohr) => 1.0 / ANGSTROM,
        (HartreePerBohr, EvPerAngstrom) => DERIVATIVE,
        (EvPerAngstrom, HartreePerBohr) => 1.0 / DERIVATIVE,
        _ if from == to => 1.0,
        _ => return None,
    };
    match convention {
        Convention::Scale => Some(scale),
        Convention::GradientToForce if matches!(from, HartreePerBohr | EvPerAngstrom) => {
            Some(-scale)
        }
        Convention::GradientToForce => None,
    }
}

/// Ordered Cartesian frame lengths for a packed cache. Positions and forces
/// have different offsets because a calculation may have no force table.
#[derive(Debug, PartialEq, Eq)]
pub struct Layout {
    /// Starts and final length of all position blocks, in atoms.
    pub positions: Vec<usize>,
    /// Starts and final length of only the present force blocks, in atoms.
    pub forces: Vec<usize>,
}

/// Compute the two sets of boundaries, refusing a sum that cannot be represented.
#[must_use]
pub fn layout(frames: &[(usize, bool)]) -> Option<Layout> {
    let mut positions = vec![0usize];
    let mut forces = vec![0usize];
    for &(count, present) in frames {
        positions.push(positions.last()?.checked_add(count)?);
        if present {
            forces.push(forces.last()?.checked_add(count)?);
        }
    }
    Some(Layout { positions, forces })
}

/// A calculation label is scoped by source occurrence, ordered geometry revision,
/// electronic state, effective settings, evaluation and attempt. These are opaque
/// references supplied by the producer, not inferred from structure names.
#[derive(Debug, PartialEq, Eq)]
pub struct Provenance {
    /// Original input and frame occurrence.
    pub source: String,
    /// Exact ordered nuclear geometry.
    pub geometry: String,
    /// Effective charge, multiplicity and any additional state specification.
    pub state: String,
    /// Effective method and settings.
    pub settings: String,
    /// Evaluation that produced this observation.
    pub evaluation: String,
    /// Execution attempt that produced the evidence.
    pub attempt: String,
}

/// Evaluated atom identities and their original input rows, in output order.
#[derive(Debug, PartialEq, Eq)]
pub struct AtomMap {
    ids: Vec<String>,
    rows: Vec<usize>,
}

impl AtomMap {
    /// Require a bijection. Matching element names alone cannot identify repeated atoms.
    #[must_use]
    pub fn new(ids: Vec<String>, rows: Vec<usize>) -> Option<Self> {
        if ids.is_empty()
            || ids.len() != rows.len()
            || ids.iter().any(|id| id.trim().is_empty())
            || ids.iter().collect::<BTreeSet<_>>().len() != ids.len()
            || !permutation(&rows, ids.len())
        {
            return None;
        }
        Some(Self { ids, rows })
    }

    /// Compose an output-to-previous permutation with this map, without reordering data.
    #[must_use]
    pub fn compose(&self, order: &[usize]) -> Option<Self> {
        permutation(order, self.ids.len()).then(|| Self {
            ids: order.iter().map(|&i| self.ids[i].clone()).collect(),
            rows: order.iter().map(|&i| self.rows[i]).collect(),
        })
    }

    /// Recover both axes in the actual evaluation order.
    #[must_use]
    pub fn into_parts(self) -> (Vec<String>, Vec<usize>) {
        (self.ids, self.rows)
    }
}

fn permutation(rows: &[usize], count: usize) -> bool {
    let mut seen = vec![false; count];
    rows.len() == count
        && rows
            .iter()
            .all(|&i| i < count && !std::mem::replace(&mut seen[i], true))
}

/// Evidence for a molecular calculation with a complete, isolated atom inventory.
/// Callers must supply a proven output-to-source map. Never infer one by element.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct MolecularState {
    /// Effective net charge in elementary charge units.
    pub charge: i64,
    /// Twice the spin plus one.
    pub multiplicity: u64,
}

impl MolecularState {
    /// Check the atomic numbers in evaluation order and full-electron spin constraints.
    #[must_use]
    pub fn compatible(self, source: &[u8], evaluated: &[u8], rows: &[usize]) -> bool {
        if source.is_empty() || evaluated.len() != source.len() || !permutation(rows, source.len())
        {
            return false;
        }
        if evaluated
            .iter()
            .zip(rows)
            .any(|(&z, &row)| !(1..=118).contains(&z) || z != source[row])
        {
            return false;
        }
        let electrons =
            source.iter().map(|&z| i128::from(z)).sum::<i128>() - i128::from(self.charge);
        let unpaired = i128::from(self.multiplicity) - 1;
        (0..=electrons).contains(&unpaired) && (electrons - unpaired) % 2 == 0
    }
}

/// An energy in hartree, with its meaning supplied by the field.
pub struct Energy(pub f64);

/// A vibrational frequency in inverse centimetres. Negative frequencies are valid.
pub struct Wavenumber(pub f64);

/// Check every supplied value without filling missing energies or frequency tables.
#[must_use]
pub fn finite(energies: [Option<Energy>; 4], modes: impl IntoIterator<Item = Wavenumber>) -> bool {
    energies.iter().flatten().all(|e| e.0.is_finite())
        && modes.into_iter().all(|mode| mode.0.is_finite())
}

/// Cartesian forces in eV/Å.
pub enum Forces {}

/// Evidence for one typed property. Numeric payloads remain with the engine.
pub struct Label<Q> {
    evidence: Option<Provenance>,
    atoms: Option<AtomMap>,
    quantity: PhantomData<Q>,
}

impl<Q> Label<Q> {
    /// Missing evidence is retained as unknown, never promoted to a verified observation.
    #[must_use]
    pub fn new(evidence: Option<Provenance>, atoms: Option<AtomMap>) -> Self {
        Self {
            evidence,
            atoms,
            quantity: PhantomData,
        }
    }
}

/// Whether two scientific labels can be attributed to a single evaluation.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Pair {
    /// No electronic energy.
    MissingEnergy,
    /// No force table.
    MissingForces,
    /// The legacy record has values but insufficient evidence.
    Unverified,
    /// Inconsistent provenance or invalid atom rows.
    Conflict,
    /// All evidence and both ordered atom maps agree.
    Match,
}

/// Classify a training pair without fabricating evidence for historical records.
#[must_use]
pub fn pair(energy: Option<Label<Energy>>, forces: Option<Label<Forces>>) -> Pair {
    let Some(energy) = energy else {
        return Pair::MissingEnergy;
    };
    let Some(forces) = forces else {
        return Pair::MissingForces;
    };
    let (Some(left), Some(right)) = (energy.evidence, forces.evidence) else {
        return Pair::Unverified;
    };
    if [&left, &right].iter().any(|p| {
        [
            &p.source,
            &p.geometry,
            &p.state,
            &p.settings,
            &p.evaluation,
            &p.attempt,
        ]
        .iter()
        .any(|value| value.trim().is_empty())
    }) {
        return Pair::Unverified;
    }
    if left != right || energy.atoms.is_none() || energy.atoms != forces.atoms {
        return Pair::Conflict;
    }
    Pair::Match
}

/// Project one parsed result's structure ID and parent, keeping the entire ID opaque.
#[must_use]
pub fn lineage(
    id: &str,
    parent: Option<&str>,
    count: usize,
    index: usize,
) -> Option<(String, Option<String>)> {
    if index >= count {
        return None;
    }
    if count == 1 {
        Some((id.to_owned(), parent.map(str::to_owned)))
    } else {
        Some((format!("{id}-{index}"), Some(id.to_owned())))
    }
}

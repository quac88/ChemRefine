//! Bind a verified scientific record to the consumer's actual inputs.
//! The caller supplies the independently checked receipt, not files or arrays.

use std::collections::BTreeMap;

/// A structure and the evaluation revision that produced its labels.
pub type Occurrence = (Vec<u8>, Vec<u8>);

/// Find the selected evaluations in consumer order. An occurrence is keyed by
/// its evaluation ID. A repeated structure ID alone cannot select another row.
#[must_use]
pub fn binding(
    expected: &[u8],
    observed: &[u8],
    available: &[Occurrence],
    selected: &[Occurrence],
) -> Option<Vec<usize>> {
    if expected.is_empty() || expected != observed || selected.is_empty() {
        return None;
    }
    let mut revisions = BTreeMap::new();
    for (index, (sid, revision)) in available.iter().enumerate() {
        if sid.is_empty()
            || revision.is_empty()
            || revisions.insert(revision, (sid, index)).is_some()
        {
            return None;
        }
    }
    selected
        .iter()
        .map(|(sid, revision)| {
            let (wanted, index) = revisions.remove(revision)?;
            (sid == wanted).then_some(index)
        })
        .collect()
}

/// Map reported rows into the complete inventory, original atoms first, followed
/// by added atoms in placement order. A missing original row must be justified
/// by an explicit addition with a distinct atom ID.
#[must_use]
pub fn inventory(
    source: &[Vec<u8>],
    additions: &[Vec<u8>],
    evaluated: &[Vec<u8>],
    rows: &[Option<usize>],
) -> Option<Vec<usize>> {
    if source.is_empty()
        || source.len().checked_add(additions.len())? != evaluated.len()
        || evaluated.len() != rows.len()
    {
        return None;
    }
    let mut indices = BTreeMap::new();
    for (index, atom) in source.iter().chain(additions).enumerate() {
        if atom.is_empty() || atom.contains(&0) || indices.insert(atom, index).is_some() {
            return None;
        }
    }
    evaluated
        .iter()
        .zip(rows)
        .map(|(atom, row)| {
            let index = indices.remove(atom)?;
            let original = (index < source.len()).then_some(index);
            (original == *row).then_some(index)
        })
        .collect()
}

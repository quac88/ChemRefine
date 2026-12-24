//! Explicit evaluation and atom evidence at a scientific handoff.

use chemrefine_core::evidence::{binding, inventory};

#[test]
fn filters_may_select_a_subset_in_a_different_order() {
    let a = (vec![1], vec![5]);
    let b = (vec![1], vec![6]);
    let c = (vec![2], vec![7]);
    let all = [a.clone(), b, c.clone()];
    assert_eq!(binding(b"ok", b"ok", &all, &[c, a]), Some(vec![2, 0]));
}

#[test]
fn a_revision_is_unique_and_cannot_change_its_structure() {
    let a = (vec![1], vec![5]);
    let rows = std::slice::from_ref(&a);
    let dup = [a.clone(), a.clone()];
    assert_eq!(binding(b"k", b"k", rows, &dup), None);
    assert_eq!(binding(b"k", b"k", &dup, rows), None);
    assert_eq!(binding(b"k", b"k", rows, &[(vec![2], vec![5])]), None);
    assert_eq!(binding(b"k", b"k", rows, &[(vec![1], vec![6])]), None);
    assert_eq!(binding(b"k", b"q", rows, rows), None);
    assert_eq!(binding(b"", b"", rows, rows), None);
}

#[test]
fn inserted_atoms_have_no_original_index_and_keep_their_own_order() {
    let frame = [vec![1], vec![2]];
    let added = [vec![3], vec![4]];
    let output = [vec![4], vec![1], vec![3], vec![2]];
    let projected = [None, Some(0), None, Some(1)];
    assert_eq!(
        inventory(&frame, &added, &output, &projected),
        Some(vec![3, 0, 2, 1])
    );
    assert_eq!(
        inventory(&frame, &added, &output, &[Some(3), Some(0), None, Some(1)]),
        None
    );
    assert_eq!(
        inventory(&frame, &added, &output, &[None, None, None, Some(1)]),
        None
    );
}

#[test]
fn an_added_id_cannot_overwrite_a_source_or_hide_an_absent_atom() {
    let root = [vec![1]];
    let output = [vec![1], vec![1]];
    let rows = [Some(0), None];
    assert_eq!(inventory(&root, &root, &output, &rows), None);
    assert_eq!(inventory(&root, &[vec![2]], &output, &rows), None);
    assert_eq!(inventory(&root, &[], &root, &[Some(usize::MAX)]), None);
    assert_eq!(inventory(&root, &[], &root, &[]), None);
}

//! Eligibility of staged files, cache dependency sets and job diagnostics.
//! Values and paths stay with the executor. IDs are opaque POSIX components.

use crate::retry::FailureKind;

/// A structure name cannot redirect a write outside its containing directory.
#[must_use]
pub fn component(id: &[u8]) -> bool {
    !matches!(id, b"" | b"." | b"..") && !id.contains(&0) && !id.contains(&b'/')
}

/// Explicit absolute references are part of the adoption format. Relative
/// references must stay inside their step even after symlink resolution.
#[must_use]
pub fn manifest_path(absolute: bool, parts: &[Vec<u8>], contained: bool) -> bool {
    !parts.is_empty()
        && parts.iter().all(|p| !p.contains(&0))
        && (absolute || (contained && parts.iter().all(|p| p != b"..")))
}

/// Replacement is conditional on the identity and length of the synced file.
#[must_use]
pub const fn replace(same_file: bool, single_link: bool, complete: bool) -> bool {
    same_file && single_link && complete
}

/// The unit for which a dependency is relevant.
pub enum Scope {
    /// A first-round job. Tuning a search does not affect this key.
    Row {
        /// At least one named model or other option file was digested.
        options: bool,
        /// At least one template dependency was digested.
        auxiliary: bool,
    },
    /// The ordered sequence of row keys and the current resolution.
    Step,
    /// Both parts of the post-processing identity.
    Resolution,
    /// Determines which displaced result wins.
    Criterion,
    /// Determines which geometries were displaced.
    Search,
}

/// Inputs the caller must include in the existing fingerprint, in construction order.
/// Reporting, filtering, scheduling and recovery policy never enter these keys.
#[must_use]
pub fn dependencies(scope: Scope) -> Vec<&'static str> {
    match scope {
        Scope::Row { options, auxiliary } => {
            let mut fields = vec![
                "format",
                "engine",
                "operation",
                "template_digest",
                "charge",
                "multiplicity",
                "engine_options",
                "parent_digest",
            ];
            if options {
                fields.push("option_digests");
            }
            if auxiliary {
                fields.push("aux_digests");
            }
            fields
        }
        Scope::Step => vec!["format", "step", "rows", "resolution"],
        Scope::Resolution => vec!["criterion", "search"],
        Scope::Criterion => vec!["criterion"],
        Scope::Search => vec!["search"],
    }
}

/// A changed key is ordinary invalidation. A matching key with conflicting
/// independent evidence is a contradiction and cannot authorize reuse.
#[must_use]
pub fn conflict(rows: &[(bool, bool, bool)]) -> bool {
    rows.iter()
        .any(|&(same_key, known, agrees)| same_key && known && !agrees)
}

/// Evidence from any engine, before applying a failure policy or retry.
pub enum Parse {
    /// No output or the file disappeared while parsing.
    Missing,
    /// An access failure means a result may still be present.
    Denied,
    /// The engine detected premature termination before reading a geometry.
    Stopped,
    /// Output could not be decoded.
    Invalid,
    /// An engine supplied a geometry and independently optional verdicts.
    Frame {
        /// Whether the program terminated normally.
        terminated: Option<bool>,
        /// Whether the optimization converged.
        converged: Option<bool>,
    },
}

/// Explain an already failed job. Termination takes priority over convergence.
#[must_use]
pub const fn classify(source: Parse) -> FailureKind {
    match source {
        Parse::Missing => FailureKind::MissingOutput,
        Parse::Denied => FailureKind::Unreadable,
        Parse::Invalid => FailureKind::Unparseable,
        Parse::Stopped
        | Parse::Frame {
            terminated: Some(false),
            ..
        } => FailureKind::NotTerminatedNormally,
        Parse::Frame {
            converged: Some(false),
            ..
        } => FailureKind::NotConverged,
        Parse::Frame { .. } => FailureKind::Failed,
    }
}

/// A missing log gives no verdict. An unfinished run does.
#[must_use]
pub const fn abnormal(footer_ok: Option<bool>, cut_short: bool) -> bool {
    match footer_ok {
        Some(ok) => !ok,
        None => cut_short,
    }
}

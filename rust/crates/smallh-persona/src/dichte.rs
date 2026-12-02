// SPDX-License-Identifier: Apache-2.0
//! Dense (embedding) support for the selector: the persona matrix file and unit-length helpers.

use crate::types::Fehler;
use serde::Deserialize;
use std::path::Path;

#[derive(Deserialize)]
struct Datei {
    ids: Vec<String>,
    v: Vec<Vec<f32>>,
}

/// Persona vectors by id, as written by `tools/persona_embed.py`.
pub struct Vektoren {
    pub(crate) ids: Vec<String>,
    pub(crate) v: Vec<Vec<f32>>,
}

/// Scale to unit length (a zero vector stays zero).
#[must_use]
pub fn einheit(mut v: Vec<f32>) -> Vec<f32> {
    let n = v.iter().map(|x| x * x).sum::<f32>().sqrt();
    if n > 0.0 {
        v.iter_mut().for_each(|x| *x /= n);
    }
    v
}

impl Vektoren {
    /// # Errors
    /// `Fehler::Io` when the file cannot be read, `Fehler::Format` when it is not `{ids, v}` of equal length.
    pub fn laden(pfad: &Path) -> Result<Vektoren, Fehler> {
        let roh = std::fs::read_to_string(pfad)
            .map_err(|e| Fehler::Io(format!("{}: {e}", pfad.display())))?;
        let d: Datei = serde_json::from_str(&roh)
            .map_err(|e| Fehler::Format(format!("{}: {e}", pfad.display())))?;
        if d.ids.len() != d.v.len() {
            return Err(Fehler::Format(format!(
                "{}: ids and v differ in length",
                pfad.display()
            )));
        }
        Ok(Vektoren {
            ids: d.ids,
            v: d.v.into_iter().map(einheit).collect(),
        })
    }
}

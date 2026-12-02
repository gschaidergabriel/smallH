//! Shared data types of the persona selector.

use serde::{Deserialize, Serialize};
use std::fmt;

#[derive(Clone, Copy, Debug, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum Quelle {
    Katalog,
    Experte,
}

/// One persona. `id` is `<bereich-dir>/<file-stem>` for catalogue files and `experte/NN-slug` for experts.
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
pub struct Profil {
    pub id: String,
    pub name: String,
    pub bereich: String,
    pub quelle: Quelle,
    pub beschreibung: String,
    pub vibe: String,
    pub text: String,
    pub schlagworte: Vec<String>,
    pub pfad: String,
}

#[derive(Clone, Debug, Default, Serialize, Deserialize)]
pub struct Aufgabe {
    pub text: String,
    /// Optional task class ("code", "review", ...) used to look up learned outcomes.
    pub klasse: Option<String>,
}

#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
pub struct Treffer {
    pub id: String,
    pub name: String,
    pub bereich: String,
    pub score: f64,
    pub bm25: f64,
    pub semantik: f64,
    pub prior: f64,
    pub gruende: Vec<String>,
}

#[derive(Debug)]
pub enum Fehler {
    Io(String),
    Format(String),
}

impl fmt::Display for Fehler {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        match self {
            Self::Io(m) => write!(f, "io: {m}"),
            Self::Format(m) => write!(f, "format: {m}"),
        }
    }
}

impl std::error::Error for Fehler {}

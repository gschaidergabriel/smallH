// SPDX-License-Identifier: Apache-2.0
//! Catalogue loader: markdown personas with front matter and `experten.json` files.

use crate::types::{Fehler, Profil, Quelle};
use serde_json::Value;
use std::collections::BTreeMap;
use std::path::{Path, PathBuf};

const TEXT_MAX: usize = 4000;

fn kuerzen(s: &str) -> String {
    s.chars().take(TEXT_MAX).collect()
}

fn io(e: &std::io::Error, p: &Path) -> Fehler {
    Fehler::Io(format!("{}: {e}", p.display()))
}

fn wert(v: &str) -> String {
    v.trim().trim_matches(|c| c == '"' || c == '\'').to_owned()
}

/// Front matter (`key: value` lines between `---` fences) and the body after it.
fn kopf(text: &str) -> Option<(BTreeMap<String, String>, String)> {
    let text = text.trim_start_matches('\u{feff}').replace("\r\n", "\n");
    let rest = text.strip_prefix("---\n")?;
    let ende = rest.find("\n---")?;
    let felder = rest[..ende]
        .lines()
        .filter_map(|l| l.split_once(':'))
        .map(|(k, v)| (k.trim().to_owned(), wert(v)))
        .collect();
    let body = rest[ende + 4..]
        .trim_start_matches(['-', ' '])
        .trim_start_matches('\n')
        .to_owned();
    Some((felder, body))
}

fn markdown(pfad: &Path, wurzel: &Path) -> Result<Option<Profil>, Fehler> {
    let text = std::fs::read_to_string(pfad).map_err(|e| io(&e, pfad))?;
    let Some((felder, body)) = kopf(&text) else {
        return Ok(None);
    };
    let Some(name) = felder.get("name").filter(|n| !n.is_empty()) else {
        return Ok(None);
    };
    let rel = pfad.strip_prefix(wurzel).unwrap_or(pfad);
    let teile: Vec<_> = rel
        .components()
        .map(|c| c.as_os_str().to_string_lossy().into_owned())
        .collect();
    let bereich = if teile.len() > 1 {
        teile
            .iter()
            .find(|t| t.as_str() != "data")
            .filter(|_| teile.len() > 1)
            .cloned()
            .unwrap_or_else(|| "root".into())
    } else {
        "root".into()
    };
    let eltern = pfad
        .parent()
        .and_then(|p| p.file_name())
        .map_or_else(String::new, |n| n.to_string_lossy().into_owned());
    let stamm = pfad
        .file_stem()
        .map_or_else(String::new, |n| n.to_string_lossy().into_owned());
    Ok(Some(Profil {
        id: format!("{eltern}/{stamm}"),
        name: name.clone(),
        bereich,
        quelle: Quelle::Katalog,
        beschreibung: felder.get("description").cloned().unwrap_or_default(),
        vibe: felder.get("vibe").cloned().unwrap_or_default(),
        text: kuerzen(&body),
        schlagworte: Vec::new(),
        pfad: pfad.display().to_string(),
    }))
}

fn s(v: &Value, k: &str) -> String {
    v.get(k).and_then(Value::as_str).unwrap_or("").to_owned()
}

fn liste(v: &Value, k: &str) -> Vec<String> {
    v.get(k)
        .and_then(Value::as_array)
        .map(|a| {
            a.iter()
                .filter_map(|x| x.as_str().map(str::to_owned))
                .collect()
        })
        .unwrap_or_default()
}

fn experten(pfad: &Path) -> Result<Vec<Profil>, Fehler> {
    let text = std::fs::read_to_string(pfad).map_err(|e| io(&e, pfad))?;
    let json: Value = serde_json::from_str(&text)
        .map_err(|e| Fehler::Format(format!("{}: {e}", pfad.display())))?;
    let Some(eintraege) = json.as_array() else {
        return Err(Fehler::Format(format!(
            "{}: expected an array",
            pfad.display()
        )));
    };
    Ok(eintraege
        .iter()
        .map(|o| {
            let p = o.get("persona").cloned().unwrap_or(Value::Null);
            let fokus = liste(&p, "focus").join(", ");
            let fragen = liste(&p, "guiding_questions").join(" ");
            Profil {
                id: s(o, "id"),
                name: s(o, "name"),
                bereich: s(o, "bereich"),
                quelle: Quelle::Experte,
                beschreibung: format!("{} {}", s(o, "feld"), s(o, "auftrag"))
                    .trim()
                    .to_owned(),
                vibe: s(&p, "voice"),
                text: kuerzen(format!("{} {fokus} {fragen}", s(&p, "thinking_style")).trim()),
                schlagworte: liste(o, "schlagworte"),
                pfad: pfad.display().to_string(),
            }
        })
        .collect())
}

fn gehe(dir: &Path, wurzel: &Path, aus: &mut BTreeMap<String, Profil>) -> Result<(), Fehler> {
    let mut eintraege: Vec<PathBuf> = std::fs::read_dir(dir)
        .map_err(|e| io(&e, dir))?
        .filter_map(|e| e.ok().map(|e| e.path()))
        .collect();
    eintraege.sort();
    for pfad in eintraege {
        let name = pfad
            .file_name()
            .map(|n| n.to_string_lossy().into_owned())
            .unwrap_or_default();
        let neu = if pfad.is_dir() {
            gehe(&pfad, wurzel, aus)?;
            continue;
        } else if name == "experten.json" {
            experten(&pfad)?
        } else if name.ends_with(".md") {
            markdown(&pfad, wurzel)?.into_iter().collect()
        } else {
            continue;
        };
        for p in neu {
            aus.entry(p.id.clone()).or_insert(p);
        }
    }
    Ok(())
}

/// Load every persona below the roots; ids are unique (first in sort order wins), result sorted by id.
pub fn laden(wurzeln: &[PathBuf]) -> Result<Vec<Profil>, Fehler> {
    let mut aus = BTreeMap::new();
    for w in wurzeln {
        if !w.is_dir() {
            return Err(Fehler::Io(format!("{}: not a directory", w.display())));
        }
        gehe(w, w, &mut aus)?;
    }
    Ok(aus.into_values().collect())
}

#[cfg(test)]
mod lader_tests;

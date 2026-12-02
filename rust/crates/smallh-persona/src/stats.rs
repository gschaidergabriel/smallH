// SPDX-License-Identifier: Apache-2.0
//! Learned outcomes per profile and task class: the selector's only memory.

use crate::types::Fehler;
use serde::{Deserialize, Serialize};
use std::collections::BTreeMap;
use std::path::Path;

/// profile id -> task class -> (ok, fail)
#[derive(Clone, Debug, Default, Serialize, Deserialize)]
pub struct Stats {
    pub zaehler: BTreeMap<String, BTreeMap<String, (u32, u32)>>,
}

fn mittel(ok: u32, fail: u32) -> (f64, f64) {
    let n = f64::from(ok) + f64::from(fail);
    ((1.0 + f64::from(ok)) / (2.0 + n), n)
}

impl Stats {
    /// Missing, unreadable or corrupt files give an empty memory, never an error.
    #[must_use]
    pub fn laden(pfad: &Path) -> Self {
        std::fs::read_to_string(pfad)
            .ok()
            .and_then(|s| serde_json::from_str(&s).ok())
            .unwrap_or_default()
    }

    /// Atomic save: write `<file>.tmp`, then rename.
    pub fn speichern(&self, pfad: &Path) -> Result<(), Fehler> {
        if let Some(eltern) = pfad.parent().filter(|p| !p.as_os_str().is_empty()) {
            std::fs::create_dir_all(eltern).map_err(|e| Fehler::Io(e.to_string()))?;
        }
        let json = serde_json::to_string_pretty(self).map_err(|e| Fehler::Format(e.to_string()))?;
        let mut tmp = pfad.as_os_str().to_owned();
        tmp.push(".tmp");
        std::fs::write(&tmp, json).map_err(|e| Fehler::Io(e.to_string()))?;
        std::fs::rename(&tmp, pfad).map_err(|e| Fehler::Io(e.to_string()))
    }

    pub fn buche(&mut self, profil: &str, klasse: &str, ok: bool) {
        let z = self
            .zaehler
            .entry(profil.to_owned())
            .or_default()
            .entry(klasse.to_owned())
            .or_default();
        if ok {
            z.0 = z.0.saturating_add(1);
        } else {
            z.1 = z.1.saturating_add(1);
        }
    }

    /// `(mean, n)` with a uniform Beta(1,1) prior; falls back to all classes of the profile.
    #[must_use]
    pub fn posterior(&self, profil: &str, klasse: &str) -> (f64, f64) {
        let Some(klassen) = self.zaehler.get(profil) else {
            return (0.5, 0.0);
        };
        match klassen.get(klasse) {
            Some(&(ok, fail)) if ok + fail > 0 => mittel(ok, fail),
            _ => {
                let (ok, fail) = klassen.values().fold((0u32, 0u32), |a, v| {
                    (a.0.saturating_add(v.0), a.1.saturating_add(v.1))
                });
                if ok + fail == 0 {
                    (0.5, 0.0)
                } else {
                    mittel(ok, fail)
                }
            }
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn temp(name: &str) -> std::path::PathBuf {
        std::env::temp_dir().join(format!("smallh-stats-{name}-{}", std::process::id()))
    }

    #[test]
    fn unknown_profile_has_neutral_prior() {
        assert_eq!(Stats::default().posterior("x", "code"), (0.5, 0.0));
    }

    #[test]
    fn three_ok_one_fail_is_four_sixths() {
        let mut s = Stats::default();
        for ok in [true, true, true, false] {
            s.buche("p", "code", ok);
        }
        let (m, n) = s.posterior("p", "code");
        assert!((m - 4.0 / 6.0).abs() < 1e-12 && (n - 4.0).abs() < 1e-12);
    }

    #[test]
    fn unknown_class_falls_back_to_the_profile_aggregate() {
        let mut s = Stats::default();
        s.buche("p", "code", true);
        s.buche("p", "review", false);
        assert_eq!(s.posterior("p", "design"), (0.5, 2.0));
        assert_eq!(s.posterior("q", "design"), (0.5, 0.0));
    }

    #[test]
    fn counters_saturate() {
        let mut s = Stats::default();
        s.zaehler
            .entry("p".into())
            .or_default()
            .insert("c".into(), (u32::MAX, 0));
        s.buche("p", "c", true);
        assert_eq!(s.zaehler["p"]["c"].0, u32::MAX);
    }

    #[test]
    fn save_load_round_trip_with_missing_parents_and_no_tmp_left() {
        let dir = temp("rt");
        let pfad = dir.join("a/b/stats.json");
        let mut s = Stats::default();
        s.buche("p", "code", true);
        s.speichern(&pfad).expect("save");
        assert_eq!(Stats::laden(&pfad).zaehler, s.zaehler);
        assert!(!pfad.with_file_name("stats.json.tmp").exists());
        std::fs::remove_dir_all(&dir).ok();
    }

    #[test]
    fn corrupt_or_missing_file_loads_as_default() {
        let dir = temp("bad");
        std::fs::create_dir_all(&dir).expect("dir");
        std::fs::write(dir.join("s.json"), "{kaputt").expect("write");
        assert!(Stats::laden(&dir.join("s.json")).zaehler.is_empty());
        assert!(Stats::laden(&dir.join("fehlt.json")).zaehler.is_empty());
        std::fs::remove_dir_all(&dir).ok();
    }
}

// SPDX-License-Identifier: Apache-2.0
//! The selector: BM25 over weighted fields + hashed semantics + bilingual expansion + learned
//! prior per task class, and an MMR team picker. Deterministic: no randomness, no clock.

use crate::stats::Stats;
use crate::text::{erweitern, tokens};
use crate::types::{Aufgabe, Profil, Treffer};
use smallh_hash::{cosine, HashEncoder};
use std::collections::{HashMap, HashSet};

const K1: f64 = 1.4;
const B: f64 = 0.75;
const EXPANSION_GEWICHT: f64 = 0.6;
/// A best raw cosine below this is "nothing in common", however it normalises.
const SEM_REF: f64 = 0.35;
const SEM_MIN: f64 = 0.6;

struct Dok {
    tf: HashMap<String, f64>,
    laenge: f64,
    vektor: Vec<f32>,
}

/// (effective bm25, raw semantic cosine, matched query terms with their idf)
type Roh = (f64, f64, Vec<(String, f64)>);

struct Kandidat {
    idx: usize,
    treffer: Treffer,
}

pub struct Waehler {
    profile: Vec<Profil>,
    dok: Vec<Dok>,
    df: HashMap<String, f64>,
    mittlere_laenge: f64,
    stats: Stats,
    enc: HashEncoder,
}

impl Waehler {
    #[must_use]
    pub fn neu(profile: Vec<Profil>, stats: Stats) -> Waehler {
        let enc = HashEncoder::new(384);
        let mut df: HashMap<String, f64> = HashMap::new();
        let mut dok = Vec::with_capacity(profile.len());
        for p in &profile {
            let text: String = p.text.chars().take(1500).collect();
            let felder = [
                (&p.name, 4.0),
                (&p.schlagworte.join(" "), 3.0),
                (&p.beschreibung, 2.0),
                (&p.vibe, 1.0),
                (&text, 1.0),
            ];
            let mut tf: HashMap<String, f64> = HashMap::new();
            for (inhalt, gewicht) in felder {
                for t in tokens(inhalt) {
                    *tf.entry(t).or_default() += gewicht;
                }
            }
            for t in tf.keys() {
                *df.entry(t.clone()).or_default() += 1.0;
            }
            let laenge = tf.values().sum();
            let vektor = enc.encode(&format!(
                "{0} {0} {1} {2} {3}",
                p.name,
                p.beschreibung,
                p.vibe,
                p.schlagworte.join(" ")
            ));
            dok.push(Dok { tf, laenge, vektor });
        }
        let mittlere_laenge = if dok.is_empty() {
            1.0
        } else {
            dok.iter().map(|d| d.laenge).sum::<f64>() / dok.len() as f64
        };
        Waehler {
            profile,
            dok,
            df,
            mittlere_laenge: mittlere_laenge.max(1.0),
            stats,
            enc,
        }
    }

    fn idf(&self, term: &str) -> f64 {
        let n = self.profile.len() as f64;
        let df = self.df.get(term).copied().unwrap_or(0.0);
        (1.0 + (n - df + 0.5) / (df + 0.5)).ln()
    }

    fn kandidaten(&self, a: &Aufgabe) -> Vec<Kandidat> {
        let mut q0: Vec<String> = Vec::new();
        for t in tokens(&a.text) {
            if !q0.contains(&t) {
                q0.push(t);
            }
        }
        if q0.is_empty() || self.profile.is_empty() {
            return Vec::new();
        }
        let qe: Vec<String> = erweitern(&q0)
            .into_iter()
            .filter(|t| !q0.contains(t))
            .collect();
        let idf_summe: f64 = q0.iter().map(|t| self.idf(t)).sum();
        let task_vektor = self.enc.encode(&format!("{} {}", a.text, qe.join(" ")));
        let klasse = a.klasse.as_deref().unwrap_or("allgemein");
        // (bm25_eff, semantic, matched q0 terms)
        let roh: Vec<Roh> = self
            .dok
            .iter()
            .map(|d| {
                let mut bm25 = 0.0;
                for (t, w) in q0
                    .iter()
                    .map(|t| (t, 1.0))
                    .chain(qe.iter().map(|t| (t, EXPANSION_GEWICHT)))
                {
                    if let Some(&tf) = d.tf.get(t) {
                        bm25 += w * self.idf(t) * tf * (K1 + 1.0)
                            / (tf + K1 * (1.0 - B + B * d.laenge / self.mittlere_laenge));
                    }
                }
                let mut treffer: Vec<(String, f64)> = q0
                    .iter()
                    .filter(|t| d.tf.contains_key(*t))
                    .map(|t| (t.clone(), self.idf(t)))
                    .collect();
                treffer.sort_by(|x, y| y.1.total_cmp(&x.1).then_with(|| x.0.cmp(&y.0)));
                let abdeckung = if idf_summe > 0.0 {
                    treffer.iter().map(|t| t.1).sum::<f64>() / idf_summe
                } else {
                    0.0
                };
                (
                    bm25 * (0.5 + 0.5 * abdeckung),
                    f64::from(cosine(&d.vektor, &task_vektor)).max(0.0),
                    treffer,
                )
            })
            .collect();
        let max_bm25 = roh.iter().map(|r| r.0).fold(0.0, f64::max);
        let max_sem = roh.iter().map(|r| r.1).fold(0.0, f64::max).max(SEM_REF);
        let mut aus = Vec::new();
        for (idx, (bm25, sem, treffer)) in roh.into_iter().enumerate() {
            let (bm25n, semn) = (
                if max_bm25 > 0.0 { bm25 / max_bm25 } else { 0.0 },
                sem / max_sem,
            );
            if bm25n == 0.0 && semn < SEM_MIN {
                continue;
            }
            let p = &self.profile[idx];
            let (mittel, n) = self.stats.posterior(&p.id, klasse);
            let prior = 0.5 + (mittel - 0.5) * (n / 10.0).min(1.0);
            let mut gruende = Vec::new();
            if !treffer.is_empty() {
                gruende.push(format!(
                    "treffer: {}",
                    treffer
                        .iter()
                        .take(3)
                        .map(|t| t.0.as_str())
                        .collect::<Vec<_>>()
                        .join(", ")
                ));
            }
            if semn >= 0.5 {
                gruende.push("semantik".to_owned());
            }
            if n > 0.0 {
                gruende.push(format!("gelernt: {:.0}% n={n:.0}", mittel * 100.0));
            }
            let score = 0.60 * bm25n + 0.30 * semn + 0.10 * prior;
            aus.push(Kandidat {
                idx,
                treffer: Treffer {
                    id: p.id.clone(),
                    name: p.name.clone(),
                    bereich: p.bereich.clone(),
                    score,
                    bm25: bm25n,
                    semantik: semn,
                    prior,
                    gruende,
                },
            });
        }
        aus.sort_by(|x, y| {
            y.treffer
                .score
                .total_cmp(&x.treffer.score)
                .then_with(|| x.treffer.id.cmp(&y.treffer.id))
        });
        aus
    }

    /// The best `k` profiles for a task, best first.
    #[must_use]
    pub fn waehle(&self, aufgabe: &Aufgabe, k: usize) -> Vec<Treffer> {
        self.kandidaten(aufgabe)
            .into_iter()
            .take(k)
            .map(|c| c.treffer)
            .collect()
    }

    /// A complementary team: greedy MMR over the top candidates (relevance minus similarity to the picked).
    #[must_use]
    pub fn team(&self, aufgabe: &Aufgabe, k: usize) -> Vec<Treffer> {
        let kand: Vec<Kandidat> = self.kandidaten(aufgabe).into_iter().take(30).collect();
        let Some(erster) = kand.first() else {
            return Vec::new();
        };
        let top = erster.treffer.score.max(f64::EPSILON);
        let mut gewaehlt: Vec<usize> = vec![0];
        let mut ids: HashSet<&str> = HashSet::from([erster.treffer.id.as_str()]);
        while gewaehlt.len() < k {
            let naechster = kand
                .iter()
                .enumerate()
                .filter(|(_, c)| {
                    !ids.contains(c.treffer.id.as_str()) && c.treffer.score >= 0.25 * top
                })
                .map(|(i, c)| {
                    let aehnlich = gewaehlt
                        .iter()
                        .map(|&g| {
                            f64::from(cosine(
                                &self.dok[kand[g].idx].vektor,
                                &self.dok[c.idx].vektor,
                            ))
                            .max(0.0)
                        })
                        .fold(0.0, f64::max);
                    (i, 0.7 * c.treffer.score / top - 0.3 * aehnlich)
                })
                .max_by(|x, y| {
                    x.1.total_cmp(&y.1)
                        .then_with(|| kand[y.0].treffer.id.cmp(&kand[x.0].treffer.id))
                });
            let Some((i, _)) = naechster else { break };
            ids.insert(kand[i].treffer.id.as_str());
            gewaehlt.push(i);
        }
        gewaehlt
            .iter()
            .enumerate()
            .map(|(pos, &i)| {
                let mut t = kand[i].treffer.clone();
                if pos > 0 {
                    t.gruende
                        .push(format!("team: ergaenzt {}", kand[0].treffer.id));
                }
                t
            })
            .collect()
    }
}

#[cfg(test)]
mod waehler_tests;

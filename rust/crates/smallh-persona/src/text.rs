// SPDX-License-Identifier: Apache-2.0
//! Tokenising (fold, stop words, light stemmer) and bilingual query expansion.

use std::collections::{HashMap, HashSet};
use std::sync::OnceLock;

const STOP: &str = "der die das den dem des ein eine einen einem einer und oder mit fuer von zu zum zur im in am an auf aus bei nach ueber unter vor als wie wir ich du sie es ist sind war wird werden hat haben kann koennen soll muss nicht auch noch nur dann dass wenn aber so mein dein unser unsere \
    the a an and or of to for with in on at by is are was be been it its this that these those as from we you they he she my our your their can will should must not also just but if then so do does did have has had into about over \
    what which who whom whose how why when where give list name explain describe suggest show tell please max min between difference differences numbered three two one four five concrete sentence sentences short brief simple example examples way ways common \
    was welche welcher welches wer wo warum wieso weshalb gib nenne erklaere erklaer beschreibe liste unterschied unterschiede zwischen drei zwei eins vier fuenf kurz saetze satz beispiel beispiele bitte";

/// Raw bilingual lexicon: `german<TAB>english english ...` per line.
const LEXIKON: &str = include_str!("lexikon.tsv");

fn falten(s: &str) -> String {
    s.chars()
        .flat_map(|c| match c {
            'ä' | 'Ä' => vec!['a', 'e'],
            'ö' | 'Ö' => vec!['o', 'e'],
            'ü' | 'Ü' => vec!['u', 'e'],
            'ß' => vec!['s', 's'],
            c => c.to_lowercase().collect(),
        })
        .collect()
}

/// Strip up to two common suffixes (longest first), keeping at least four characters.
fn stamm(wort: &str) -> String {
    let mut w = wort.to_owned();
    for _ in 0..2 {
        if w.chars().count() <= 4 {
            break;
        }
        if let Some(b) = w.strip_suffix("ies").filter(|b| b.chars().count() >= 3) {
            w = format!("{b}y");
            continue;
        }
        let kuerzer = ["ing", "en", "er", "es", "em", "ed", "ly", "s", "e", "n"]
            .iter()
            .find_map(|suf| {
                w.strip_suffix(suf)
                    .filter(|b| b.chars().count() >= 4)
                    .map(str::to_owned)
            });
        match kuerzer {
            Some(k) => w = k,
            None => break,
        }
    }
    w
}

fn stopwoerter() -> &'static HashSet<String> {
    static S: OnceLock<HashSet<String>> = OnceLock::new();
    S.get_or_init(|| STOP.split_whitespace().map(falten).collect())
}

/// Lowercase, fold umlauts, split on non-alphanumerics, drop stop words and 1-char tokens, stem.
#[must_use]
pub fn tokens(text: &str) -> Vec<String> {
    falten(text)
        .split(|c: char| !c.is_alphanumeric())
        .filter(|t| t.chars().count() >= 2 && !stopwoerter().contains(*t))
        .map(stamm)
        .collect()
}

fn lexikon() -> &'static HashMap<String, Vec<String>> {
    static L: OnceLock<HashMap<String, Vec<String>>> = OnceLock::new();
    L.get_or_init(|| {
        let mut m: HashMap<String, Vec<String>> = HashMap::new();
        for zeile in LEXIKON
            .lines()
            .filter(|z| !z.trim().is_empty() && !z.starts_with('#'))
        {
            let Some((de, en)) = zeile.split_once('\t') else {
                continue;
            };
            let schluessel = tokens(de).into_iter().next().unwrap_or_default();
            if schluessel.is_empty() {
                continue;
            }
            let eintrag = m.entry(schluessel.clone()).or_default();
            for wert in en.split_whitespace().flat_map(tokens) {
                if wert != schluessel && !eintrag.contains(&wert) {
                    eintrag.push(wert);
                }
            }
        }
        m
    })
}

/// Lexicon values for a token: exact key, else the umlaut-plural's singular, else compound parts
/// (a key of >= 4 chars at the start or end with a remainder of >= 5 chars), keys in sorted order.
fn nachschlagen(t: &str) -> Vec<&'static String> {
    let l = lexikon();
    if let Some(v) = l.get(t) {
        return v.iter().collect();
    }
    for (mit, ohne) in [("ae", "a"), ("oe", "o"), ("ue", "u")] {
        if let Some(v) = t
            .contains(mit)
            .then(|| l.get(&t.replace(mit, ohne)))
            .flatten()
        {
            return v.iter().collect();
        }
    }
    let laenge = t.chars().count();
    let mut keys: Vec<&String> = l
        .keys()
        .filter(|k| {
            let kl = k.chars().count();
            kl >= 4 && laenge >= kl + 5 && (t.starts_with(k.as_str()) || t.ends_with(k.as_str()))
        })
        .collect();
    keys.sort();
    keys.into_iter().flat_map(|k| l[k].iter()).collect()
}

/// The tokens followed by their lexicon equivalents (no duplicates, capped at 3 x input + 10).
#[must_use]
pub fn erweitern(tokens: &[String]) -> Vec<String> {
    let mut aus: Vec<String> = Vec::with_capacity(tokens.len() * 2);
    let mut gesehen: HashSet<String> = HashSet::new();
    let grenze = tokens.len() * 3 + 10;
    for t in tokens {
        if gesehen.insert(t.clone()) {
            aus.push(t.clone());
        }
    }
    for t in tokens {
        for wert in nachschlagen(t) {
            if aus.len() < grenze && gesehen.insert(wert.clone()) {
                aus.push(wert.clone());
            }
        }
    }
    aus
}

#[cfg(test)]
mod text_tests;

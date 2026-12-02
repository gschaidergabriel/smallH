// Independent oracle for the persona selector: queries (German and English) with accepted
// profile ids, written from the catalogue by hand. `golden_dev` is visible to the code
// generators, `golden_holdout` is only run by the maintainer. The baseline is a naive token
// overlap with its own tokenizer, so the selector must beat plain keyword matching.

use smallh_persona::{laden, Aufgabe, Profil, Stats, Waehler};
use std::collections::HashSet;
use std::path::PathBuf;

#[derive(serde::Deserialize)]
struct Fall {
    q: String,
    ok: Vec<String>,
}

fn wurzel() -> PathBuf {
    std::env::var_os("SMALLH_PERSONAS")
        .map(PathBuf::from)
        .unwrap_or_else(|| {
            PathBuf::from(env!("CARGO_MANIFEST_DIR")).join("../../../smallh/personas")
        })
}

fn faelle(datei: &str) -> Vec<Fall> {
    let pfad = PathBuf::from(env!("CARGO_MANIFEST_DIR"))
        .join("tests")
        .join(datei);
    serde_json::from_str(&std::fs::read_to_string(pfad).expect("golden file")).expect("golden json")
}

fn woerter(s: &str) -> HashSet<String> {
    s.to_lowercase()
        .split(|c: char| !c.is_alphanumeric())
        .filter(|w| w.len() > 2)
        .map(str::to_owned)
        .collect()
}

fn basis(profile: &[Profil], q: &str, k: usize) -> Vec<String> {
    let qw = woerter(q);
    let mut s: Vec<(usize, &str)> = profile
        .iter()
        .map(|p| {
            (
                woerter(&format!("{} {} {}", p.name, p.beschreibung, p.vibe))
                    .intersection(&qw)
                    .count(),
                p.id.as_str(),
            )
        })
        .collect();
    s.sort_by(|a, b| b.0.cmp(&a.0).then(a.1.cmp(b.1)));
    s.into_iter().take(k).map(|(_, id)| id.to_owned()).collect()
}

fn messen(datei: &str) -> (f64, f64, f64, f64) {
    let profile = laden(&[wurzel()]).expect("catalogue");
    assert!(
        profile.len() >= 280,
        "catalogue too small: {}",
        profile.len()
    );
    let w = Waehler::neu(profile.clone(), Stats::default());
    let f = faelle(datei);
    let n = f.len() as f64;
    let (mut t1, mut t3, mut b1, mut b3) = (0.0, 0.0, 0.0, 0.0);
    for fall in &f {
        let a = Aufgabe {
            text: fall.q.clone(),
            klasse: None,
        };
        let top: Vec<String> = w.waehle(&a, 3).into_iter().map(|t| t.id).collect();
        let hit = |ids: &[String], k: usize| ids.iter().take(k).any(|i| fall.ok.contains(i));
        t1 += f64::from(u8::from(hit(&top, 1)));
        t3 += f64::from(u8::from(hit(&top, 3)));
        let b = basis(&profile, &fall.q, 3);
        b1 += f64::from(u8::from(hit(&b, 1)));
        b3 += f64::from(u8::from(hit(&b, 3)));
        if !hit(&top, 3) {
            eprintln!("MISS {:?} -> {:?} (expected {:?})", fall.q, top, fall.ok);
        }
    }
    eprintln!(
        "{datei}: top1 {:.2} top3 {:.2} | baseline top1 {:.2} top3 {:.2} | n={n}",
        t1 / n,
        t3 / n,
        b1 / n,
        b3 / n
    );
    (t1 / n, t3 / n, b1 / n, b3 / n)
}

#[test]
fn golden_dev() {
    let (t1, t3, b1, b3) = messen("golden_dev.json");
    assert!(t3 >= 0.85, "dev top3 {t3}");
    assert!(t1 >= 0.65, "dev top1 {t1}");
    assert!(
        t3 >= b3 + 0.20 && t1 >= b1 + 0.20,
        "must beat the keyword baseline clearly"
    );
}

#[test]
fn golden_holdout() {
    let (t1, t3, b1, b3) = messen("golden_holdout.json");
    assert!(t3 >= 0.80, "holdout top3 {t3}");
    assert!(t1 >= 0.55, "holdout top1 {t1}");
    assert!(
        t3 >= b3 + 0.15 && t1 >= b1 + 0.15,
        "must beat the keyword baseline clearly"
    );
}

#[test]
fn deterministisch_und_katalog_vollstaendig() {
    let profile = laden(&[wurzel()]).expect("catalogue");
    let ids: HashSet<&str> = profile.iter().map(|p| p.id.as_str()).collect();
    assert_eq!(ids.len(), profile.len(), "ids must be unique");
    assert!(
        ids.contains("experte/07-workspace") && ids.contains("engineering/engineering-ai-engineer")
    );
    let w = Waehler::neu(profile, Stats::default());
    let a = Aufgabe {
        text: "Datenbank Abfragen optimieren".into(),
        klasse: None,
    };
    assert_eq!(w.waehle(&a, 5), w.waehle(&a, 5));
}

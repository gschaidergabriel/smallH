// SPDX-License-Identifier: Apache-2.0
use super::Waehler;
use crate::stats::Stats;
use crate::types::{Aufgabe, Profil, Quelle};

fn p(id: &str, name: &str, beschr: &str) -> Profil {
    Profil {
        id: id.into(),
        name: name.into(),
        bereich: "t".into(),
        quelle: Quelle::Katalog,
        beschreibung: beschr.into(),
        vibe: String::new(),
        text: String::new(),
        schlagworte: vec![],
        pfad: String::new(),
    }
}

fn welt() -> Vec<Profil> {
    vec![
        p(
            "t/db",
            "Database Optimizer",
            "Tunes slow SQL queries, indexes and query plans",
        ),
        p(
            "t/seo",
            "SEO Specialist",
            "Keyword research and landing page optimization for search engines",
        ),
        p(
            "t/pen",
            "Penetration Tester",
            "Finds vulnerabilities in web APIs and reports them",
        ),
        p(
            "t/fe1",
            "Frontend Developer",
            "Builds responsive user interfaces with components",
        ),
        p(
            "t/fe2",
            "Frontend Engineer",
            "Builds responsive user interfaces with components",
        ),
        p(
            "t/tax",
            "Tax Strategist",
            "Plans taxes and deductions for small companies",
        ),
        p(
            "t/dbsec",
            "Database Security Auditor",
            "Audits database permissions and query logs for vulnerabilities",
        ),
    ]
}

fn a(text: &str) -> Aufgabe {
    Aufgabe {
        text: text.into(),
        klasse: None,
    }
}

fn ids(w: &Waehler, q: &str, k: usize) -> Vec<String> {
    w.waehle(&a(q), k).into_iter().map(|t| t.id).collect()
}

#[test]
fn english_query_ranks_the_matching_profile_first() {
    assert_eq!(
        ids(
            &Waehler::neu(welt(), Stats::default()),
            "optimize slow SQL queries",
            3
        )[0],
        "t/db"
    );
}

#[test]
fn german_query_finds_the_english_profile_through_expansion() {
    assert_eq!(
        ids(
            &Waehler::neu(welt(), Stats::default()),
            "Datenbank Abfragen optimieren",
            3
        )[0],
        "t/db"
    );
}

#[test]
fn k_limits_and_degenerate_queries_give_nothing() {
    let w = Waehler::neu(welt(), Stats::default());
    assert_eq!(ids(&w, "database query", 1).len(), 1);
    assert!(ids(&w, "database query", 0).is_empty());
    assert!(ids(&w, "", 3).is_empty() && ids(&w, "the and of mit und", 3).is_empty());
    assert!(ids(&w, "zzyzx qwertyuiop", 3).is_empty());
}

#[test]
fn profile_matching_both_concepts_beats_one_matching_a_single_concept() {
    assert_eq!(
        ids(
            &Waehler::neu(welt(), Stats::default()),
            "database vulnerabilities audit",
            3
        )[0],
        "t/dbsec"
    );
}

#[test]
fn results_are_sorted_deterministic_and_bounded() {
    let w = Waehler::neu(welt(), Stats::default());
    let r = w.waehle(&a("database security vulnerabilities"), 5);
    assert!(r.windows(2).all(|x| x[0].score >= x[1].score));
    assert!(r.iter().all(|t| (0.0..=1.1).contains(&t.score)));
    assert_eq!(r, w.waehle(&a("database security vulnerabilities"), 5));
}

#[test]
fn learned_outcomes_break_ties_but_never_beat_a_clearly_better_text_match() {
    let mut s = Stats::default();
    for _ in 0..12 {
        s.buche("t/fe2", "ui", true);
        s.buche("t/fe1", "ui", false);
    }
    let w = Waehler::neu(welt(), s);
    let q = Aufgabe {
        text: "responsive user interfaces".into(),
        klasse: Some("ui".into()),
    };
    assert_eq!(w.waehle(&q, 2)[0].id, "t/fe2");
    let mut s2 = Stats::default();
    for _ in 0..12 {
        s2.buche("t/tax", "database", true);
    }
    let q2 = Aufgabe {
        text: "tune slow SQL queries indexes".into(),
        klasse: Some("database".into()),
    };
    assert_eq!(Waehler::neu(welt(), s2).waehle(&q2, 1)[0].id, "t/db");
}

#[test]
fn team_prefers_a_different_relevant_profile_over_a_near_duplicate() {
    let w = Waehler::neu(welt(), Stats::default());
    let team = w.team(
        &a("responsive user interfaces and database security vulnerabilities"),
        2,
    );
    assert_eq!(team.len(), 2);
    let ids: Vec<_> = team.iter().map(|t| t.id.as_str()).collect();
    assert!(
        !(ids.contains(&"t/fe1") && ids.contains(&"t/fe2")),
        "near-duplicates picked together: {ids:?}"
    );
    assert!(team[1]
        .gruende
        .iter()
        .any(|g| g.starts_with("team: ergaenzt")));
}

#[test]
fn reasons_name_the_matched_terms() {
    let r = Waehler::neu(welt(), Stats::default()).waehle(&a("penetration vulnerabilities"), 1);
    assert!(r[0]
        .gruende
        .iter()
        .any(|g| g.starts_with("treffer:") && g.contains("vulnerabilit")));
}

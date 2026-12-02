// SPDX-License-Identifier: Apache-2.0
use super::{erweitern, tokens};

fn t(s: &str) -> Vec<String> {
    tokens(s)
}

#[test]
fn stop_words_and_single_letters_are_dropped() {
    assert_eq!(t("Der Hund und the cat a b"), t("Hund cat"));
    assert!(t("mit fuer von the of").is_empty());
}

#[test]
fn umlauts_are_folded_so_both_spellings_match() {
    assert_eq!(t("Prüfung Größe"), t("Pruefung Groesse"));
}

#[test]
fn inflected_forms_share_a_stem() {
    assert_eq!(t("test"), t("tests"));
    assert_eq!(t("testing"), t("test"));
    assert_eq!(t("databases"), t("database"));
    assert_eq!(t("queries"), t("query"));
    assert_eq!(t("Abfragen"), t("Abfrage"));
}

#[test]
fn short_domain_tokens_survive() {
    assert_eq!(
        t("CI CD UI UX SEO LLM API SQL"),
        ["ci", "cd", "ui", "ux", "seo", "llm", "api", "sql"]
    );
}

#[test]
fn german_request_is_expanded_with_english_stems() {
    let e = erweitern(&t("Datenbank Abfragen optimieren"));
    for want in ["database", "query", "optimize"] {
        assert!(e.contains(&t(want)[0]), "missing {want} in {e:?}");
    }
}

#[test]
fn inflected_german_key_still_expands() {
    assert!(erweitern(&t("Rechnungen")).contains(&t("invoice")[0]));
}

#[test]
fn expansion_keeps_the_input_first_has_no_duplicates_and_respects_the_cap() {
    let input = t("Datenbank Datenbank Sicherheit Fehler");
    let e = erweitern(&input);
    assert_eq!(&e[..3], &t("Datenbank Sicherheit Fehler")[..]);
    let mut sorted = e.clone();
    sorted.sort();
    sorted.dedup();
    assert_eq!(sorted.len(), e.len());
    assert!(e.len() <= input.len() * 3 + 10);
}

#[test]
fn deterministic_and_empty_in_empty_out() {
    assert_eq!(
        erweitern(&t("Strategie Marke")),
        erweitern(&t("Strategie Marke"))
    );
    assert!(tokens("").is_empty() && erweitern(&[]).is_empty());
}

#[test]
fn unknown_words_are_not_invented() {
    assert_eq!(erweitern(&t("zzyzx")), t("zzyzx"));
}

#[test]
fn umlaut_plurals_reach_the_singular_key() {
    assert!(erweitern(&t("Verträge prüfen")).contains(&t("contract")[0]));
}

#[test]
fn german_compounds_expand_through_their_head_or_modifier() {
    let e = erweitern(&t("Nutzerinterviews Stichprobengröße"));
    assert!(e.contains(&t("user")[0]), "{e:?}");
    assert!(e.contains(&t("sample")[0]), "{e:?}");
}

#[test]
fn short_keys_do_not_expand_unrelated_words_by_prefix() {
    let e = erweitern(&t("marketing"));
    assert!(!e.contains(&t("brand")[0]), "{e:?}");
}

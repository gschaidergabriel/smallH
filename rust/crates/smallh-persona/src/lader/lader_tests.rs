// SPDX-License-Identifier: Apache-2.0
use super::laden;
use crate::types::{Fehler, Quelle};
use std::path::PathBuf;

fn wurzel(name: &str) -> PathBuf {
    let d = std::env::temp_dir().join(format!("smallh-lader-{name}-{}", std::process::id()));
    std::fs::remove_dir_all(&d).ok();
    std::fs::create_dir_all(&d).expect("dir");
    d
}

fn schreibe(d: &std::path::Path, rel: &str, inhalt: &str) {
    let p = d.join(rel);
    std::fs::create_dir_all(p.parent().expect("parent")).expect("mkdir");
    std::fs::write(p, inhalt).expect("write");
}

#[test]
fn markdown_with_front_matter_becomes_a_profile() {
    let d = wurzel("md");
    schreibe(&d, "engineering/eng-db.md", "---\nname: \"DB Optimizer\"\ndescription: 'Tunes queries'\nvibe: calm\n---\n\n# Body\ntext");
    schreibe(&d, "engineering/README.md", "# no front matter");
    schreibe(&d, "engineering/noname.md", "---\ncolor: blue\n---\nbody");
    let p = laden(std::slice::from_ref(&d)).expect("load");
    assert_eq!(p.len(), 1, "files without a name are skipped");
    let p = &p[0];
    assert_eq!(
        (p.id.as_str(), p.name.as_str(), p.bereich.as_str()),
        ("engineering/eng-db", "DB Optimizer", "engineering")
    );
    assert_eq!(
        (p.beschreibung.as_str(), p.vibe.as_str(), p.quelle),
        ("Tunes queries", "calm", Quelle::Katalog)
    );
    assert!(p.text.starts_with("# Body"));
    std::fs::remove_dir_all(d).ok();
}

#[test]
fn data_directory_is_not_the_area_and_nested_dirs_use_their_own_name_in_the_id() {
    let d = wurzel("nest");
    schreibe(
        &d,
        "data/game-development/unity/u-editor.md",
        "---\nname: Unity Editor\n---\nx",
    );
    let p = laden(std::slice::from_ref(&d)).expect("load");
    assert_eq!(
        (p[0].id.as_str(), p[0].bereich.as_str()),
        ("unity/u-editor", "game-development")
    );
    std::fs::remove_dir_all(d).ok();
}

#[test]
fn experts_json_maps_fields_and_keeps_keywords() {
    let d = wurzel("exp");
    schreibe(
        &d,
        "experts/experten.json",
        r#"[{"id":"experte/01-x","name":"X","bereich":"b","feld":"Field","auftrag":"Task","schlagworte":["a","b"],
        "persona":{"thinking_style":"Think","focus":["f1","f2"],"guiding_questions":["q1?","q2?"],"voice":"dry"}}]"#,
    );
    let p = laden(std::slice::from_ref(&d)).expect("load");
    assert_eq!(
        (p[0].quelle, p[0].beschreibung.as_str(), p[0].vibe.as_str()),
        (Quelle::Experte, "Field Task", "dry")
    );
    assert_eq!(
        (p[0].text.as_str(), p[0].schlagworte.len()),
        ("Think f1, f2 q1? q2?", 2)
    );
    std::fs::remove_dir_all(d).ok();
}

#[test]
fn invalid_json_is_a_format_error_and_missing_root_an_io_error() {
    let d = wurzel("err");
    schreibe(&d, "experten.json", "{kaputt");
    assert!(matches!(
        laden(std::slice::from_ref(&d)),
        Err(Fehler::Format(_))
    ));
    assert!(matches!(laden(&[d.join("fehlt")]), Err(Fehler::Io(_))));
    std::fs::remove_dir_all(d).ok();
}

#[test]
fn body_is_cut_to_4000_chars_without_splitting_a_character_and_result_is_sorted() {
    let d = wurzel("cut");
    schreibe(
        &d,
        "b/z.md",
        &format!("---\nname: Z\n---\n{}", "ä".repeat(9000)),
    );
    schreibe(&d, "a/y.md", "---\nname: Y\n---\nx");
    let p = laden(std::slice::from_ref(&d)).expect("load");
    assert_eq!(
        p.iter().map(|x| x.id.as_str()).collect::<Vec<_>>(),
        ["a/y", "b/z"]
    );
    assert_eq!(p[1].text.chars().count(), 4000);
    std::fs::remove_dir_all(d).ok();
}

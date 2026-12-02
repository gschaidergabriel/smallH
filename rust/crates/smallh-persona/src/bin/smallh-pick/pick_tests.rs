// SPDX-License-Identifier: Apache-2.0
use super::*;
use std::path::Path;

fn args(s: &str) -> Vec<String> {
    s.split_whitespace().map(str::to_owned).collect()
}

fn katalog(name: &str) -> PathBuf {
    let dir = std::env::temp_dir().join(format!("smallh-pick-{name}-{}", std::process::id()));
    let sub = dir.join("data/eng");
    std::fs::create_dir_all(&sub).expect("dir");
    let md = |n: &str, d: &str| format!("---\nname: {n}\ndescription: {d}\n---\nBody of {n}\n");
    std::fs::write(
        sub.join("db.md"),
        md("Database Optimizer", "Tunes slow SQL queries and indexes"),
    )
    .expect("write");
    std::fs::write(
        sub.join("seo.md"),
        md("SEO Specialist", "Keyword research for search engines"),
    )
    .expect("write");
    dir
}

fn opt(wurzel: &Path, stats: &Path) -> Optionen {
    Optionen {
        wurzeln: vec![wurzel.to_path_buf()],
        stats: Some(stats.to_path_buf()),
        json: true,
    }
}

#[test]
fn pick_defaults_to_three_and_accepts_a_dash_led_task() {
    let Ok(Befehl::Pick { k, task, team, .. }) = parse(&args("pick --task -x")) else {
        panic!("parse failed")
    };
    assert_eq!((k, task.as_str(), team), (3, "-x", false));
}

#[test]
fn usage_errors_are_rejected() {
    for bad in [
        "",
        "pick",
        "pick --task a -k 0",
        "pick --task a -k 51",
        "pick --task a -k x",
        "outcome --profil p --klasse c",
        "outcome --profil p --klasse c --ok --fail",
        "zeige",
        "nope",
        "liste --wat",
    ] {
        assert!(parse(&args(bad)).is_err(), "{bad}");
    }
}

#[test]
fn pick_ranks_the_matching_persona_first_and_unknown_id_exits_3() {
    let (w, s) = (
        katalog("pick"),
        std::env::temp_dir().join("smallh-pick-nostats.json"),
    );
    let treffer = ausfuehren(&Befehl::Pick {
        opt: opt(&w, &s),
        task: "optimize slow SQL queries".into(),
        k: 2,
        klasse: None,
        team: false,
    })
    .expect("pick");
    assert_eq!(treffer["treffer"][0]["id"], "eng/db");
    let fehler = ausfuehren(&Befehl::Zeige {
        opt: opt(&w, &s),
        id: "eng/gibtsnicht".into(),
    })
    .expect_err("unknown");
    assert_eq!(fehler.0, 3);
    std::fs::remove_dir_all(&w).ok();
}

#[test]
fn outcome_persists_and_counts_up() {
    let (w, s) = (
        katalog("out"),
        std::env::temp_dir().join(format!("smallh-pick-out-{}.json", std::process::id())),
    );
    for ok in [true, true, false] {
        ausfuehren(&Befehl::Outcome {
            opt: opt(&w, &s),
            profil: "eng/db".into(),
            klasse: "code".into(),
            ok,
        })
        .expect("outcome");
    }
    let v = ausfuehren(&Befehl::Outcome {
        opt: opt(&w, &s),
        profil: "eng/db".into(),
        klasse: "code".into(),
        ok: true,
    })
    .expect("outcome");
    assert_eq!(
        (v["ok_runs"].as_u64(), v["fail_runs"].as_u64()),
        (Some(3), Some(1))
    );
    std::fs::remove_dir_all(&w).ok();
    std::fs::remove_file(&s).ok();
}

#[test]
fn liste_counts_profiles_per_area() {
    let (w, s) = (
        katalog("liste"),
        std::env::temp_dir().join("smallh-pick-nostats.json"),
    );
    let v = ausfuehren(&Befehl::Liste { opt: opt(&w, &s) }).expect("liste");
    assert_eq!(
        (v["anzahl"].as_u64(), v["bereiche"]["eng"].as_u64()),
        (Some(2), Some(2))
    );
    std::fs::remove_dir_all(&w).ok();
}

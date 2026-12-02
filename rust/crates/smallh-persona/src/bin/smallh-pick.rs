// SPDX-License-Identifier: Apache-2.0
//! `smallh-pick`: choose the best persona (or a team) for a use case. Thin CLI over `smallh_persona`.

use serde_json::{json, Value};
use smallh_persona::{laden, Aufgabe, Profil, Stats, Waehler};
use std::collections::BTreeMap;
use std::path::PathBuf;
use std::process::ExitCode;

const USAGE: &str = "usage: smallh-pick pick --task TEXT [-k N] [--klasse C] [--team] [--wurzel DIR]... [--stats FILE] [--json]\n       smallh-pick zeige --id ID [--wurzel DIR]... [--json]\n       smallh-pick outcome --profil ID --klasse C (--ok | --fail) [--stats FILE]\n       smallh-pick liste [--wurzel DIR]... [--json]";

#[derive(Debug, PartialEq)]
struct Optionen {
    wurzeln: Vec<PathBuf>,
    stats: Option<PathBuf>,
    json: bool,
}

#[derive(Debug, PartialEq)]
enum Befehl {
    Pick {
        opt: Optionen,
        task: String,
        k: usize,
        klasse: Option<String>,
        team: bool,
    },
    Zeige {
        opt: Optionen,
        id: String,
    },
    Outcome {
        opt: Optionen,
        profil: String,
        klasse: String,
        ok: bool,
    },
    Liste {
        opt: Optionen,
    },
}

fn parse(args: &[String]) -> Result<Befehl, String> {
    let (cmd, rest) = args.split_first().ok_or("missing command")?;
    let mut opt = Optionen {
        wurzeln: Vec::new(),
        stats: None,
        json: false,
    };
    let (mut task, mut id, mut profil, mut klasse) = (None, None, None, None);
    let (mut k, mut team, mut ok, mut fail) = (3usize, false, false, false);
    let mut it = rest.iter();
    while let Some(a) = it.next() {
        let mut wert = || it.next().cloned().ok_or(format!("{a} needs a value"));
        match a.as_str() {
            "--task" => task = Some(wert()?),
            "--id" => id = Some(wert()?),
            "--profil" => profil = Some(wert()?),
            "--klasse" => klasse = Some(wert()?),
            "--wurzel" => opt.wurzeln.push(PathBuf::from(wert()?)),
            "--stats" => opt.stats = Some(PathBuf::from(wert()?)),
            "-k" => {
                k = wert()?
                    .parse()
                    .ok()
                    .filter(|k| (1..=50).contains(k))
                    .ok_or("-k must be 1..=50")?
            }
            "--team" => team = true,
            "--json" => opt.json = true,
            "--ok" => ok = true,
            "--fail" => fail = true,
            other => return Err(format!("unknown option {other}")),
        }
    }
    match cmd.as_str() {
        "pick" => Ok(Befehl::Pick {
            opt,
            task: task.ok_or("pick needs --task")?,
            k,
            klasse,
            team,
        }),
        "zeige" => Ok(Befehl::Zeige {
            opt,
            id: id.ok_or("zeige needs --id")?,
        }),
        "outcome" if ok != fail => Ok(Befehl::Outcome {
            opt,
            profil: profil.ok_or("outcome needs --profil")?,
            klasse: klasse.ok_or("outcome needs --klasse")?,
            ok,
        }),
        "outcome" => Err("outcome needs exactly one of --ok / --fail".into()),
        "liste" => Ok(Befehl::Liste { opt }),
        other => Err(format!("unknown command {other}")),
    }
}

fn home() -> PathBuf {
    std::env::var_os("HOME")
        .map(PathBuf::from)
        .unwrap_or_default()
}

fn wurzeln(opt: &Optionen) -> Vec<PathBuf> {
    if !opt.wurzeln.is_empty() {
        return opt.wurzeln.clone();
    }
    if let Some(w) = std::env::var_os("SMALLH_PERSONAS") {
        return vec![PathBuf::from(w)];
    }
    let neben = std::env::current_exe().ok().and_then(|e| {
        e.ancestors()
            .map(|a| a.join("smallh/personas"))
            .find(|p| p.is_dir())
    });
    vec![neben.unwrap_or_else(|| home().join("smallH/smallh/personas"))]
}

fn stats_pfad(opt: &Optionen) -> PathBuf {
    opt.stats
        .clone()
        .or_else(|| std::env::var_os("SMALLH_STATS").map(PathBuf::from))
        .unwrap_or_else(|| home().join(".local/share/smallh/persona-stats.json"))
}

fn profile(opt: &Optionen) -> Result<Vec<Profil>, String> {
    laden(&wurzeln(opt)).map_err(|e| e.to_string())
}

fn ausfuehren(b: &Befehl) -> Result<Value, (u8, String)> {
    match b {
        Befehl::Pick {
            opt,
            task,
            k,
            klasse,
            team,
        } => {
            let w = Waehler::neu(
                profile(opt).map_err(|e| (1, e))?,
                Stats::laden(&stats_pfad(opt)),
            );
            let a = Aufgabe {
                text: task.clone(),
                klasse: klasse.clone(),
            };
            Ok(json!({ "treffer": if *team { w.team(&a, *k) } else { w.waehle(&a, *k) } }))
        }
        Befehl::Zeige { opt, id } => {
            let p = profile(opt)
                .map_err(|e| (1, e))?
                .into_iter()
                .find(|p| &p.id == id)
                .ok_or((3, format!("unbekannte id: {id}")))?;
            Ok(json!({ "profil": p }))
        }
        Befehl::Outcome {
            opt,
            profil,
            klasse,
            ok,
        } => {
            let pfad = stats_pfad(opt);
            let mut s = Stats::laden(&pfad);
            s.buche(profil, klasse, *ok);
            s.speichern(&pfad).map_err(|e| (1, e.to_string()))?;
            let (okr, failr) = s.zaehler[profil][klasse];
            Ok(
                json!({ "ok": true, "profil": profil, "klasse": klasse, "ok_runs": okr, "fail_runs": failr }),
            )
        }
        Befehl::Liste { opt } => {
            let alle = profile(opt).map_err(|e| (1, e))?;
            let mut bereiche: BTreeMap<&str, usize> = BTreeMap::new();
            for p in &alle {
                *bereiche.entry(p.bereich.as_str()).or_default() += 1;
            }
            Ok(json!({ "anzahl": alle.len(), "bereiche": bereiche }))
        }
    }
}

fn menschlich(b: &Befehl, v: &Value) -> String {
    match b {
        Befehl::Pick { .. } => v["treffer"]
            .as_array()
            .into_iter()
            .flatten()
            .map(|t| {
                format!(
                    "{:.3}  {}  {}",
                    t["score"].as_f64().unwrap_or(0.0),
                    t["id"].as_str().unwrap_or(""),
                    t["name"].as_str().unwrap_or("")
                )
            })
            .collect::<Vec<_>>()
            .join("\n"),
        Befehl::Zeige { .. } => format!(
            "{}\n{}\n\n{}",
            v["profil"]["name"].as_str().unwrap_or(""),
            v["profil"]["beschreibung"].as_str().unwrap_or(""),
            v["profil"]["text"].as_str().unwrap_or("")
        ),
        _ => v.to_string(),
    }
}

fn json_gewuenscht(b: &Befehl) -> bool {
    match b {
        Befehl::Pick { opt, .. } | Befehl::Zeige { opt, .. } | Befehl::Liste { opt } => opt.json,
        Befehl::Outcome { .. } => true,
    }
}

fn main() -> ExitCode {
    let args: Vec<String> = std::env::args().skip(1).collect();
    let befehl = match parse(&args) {
        Ok(b) => b,
        Err(e) => {
            eprintln!("{e}\n{USAGE}");
            return ExitCode::from(2);
        }
    };
    match ausfuehren(&befehl) {
        Ok(v) => {
            println!(
                "{}",
                if json_gewuenscht(&befehl) {
                    v.to_string()
                } else {
                    menschlich(&befehl, &v)
                }
            );
            ExitCode::SUCCESS
        }
        Err((code, msg)) => {
            eprintln!(
                "{}",
                if code == 3 {
                    json!({ "fehler": msg }).to_string()
                } else {
                    msg
                }
            );
            ExitCode::from(code)
        }
    }
}

#[cfg(test)]
#[path = "smallh-pick/pick_tests.rs"]
mod pick_tests;

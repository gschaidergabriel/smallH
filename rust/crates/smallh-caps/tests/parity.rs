//! Parity against golden/caps.json produced by the Python reference (tools/golden.py).
use serde_json::{json, Value};
use smallh_caps::*;
use std::collections::HashMap;
use std::sync::{Arc, Mutex};

fn golden() -> Value {
    let p = concat!(env!("CARGO_MANIFEST_DIR"), "/../../../golden/caps.json");
    serde_json::from_str(&std::fs::read_to_string(p).expect("golden/caps.json (run tools/golden.py)")).unwrap()
}

fn limit_json(l: Option<Limit>) -> Value {
    match l {
        None => Value::Null,
        Some(Limit::Tpm { limit, requested }) => json!(["tpm", limit, requested]),
        Some(Limit::Ctx(n)) => json!(["ctx", n]),
        Some(Limit::Out(n)) => json!(["out", n]),
    }
}

#[test]
fn constants_match_python() {
    let g = golden();
    let c = &g["constants"];
    let f = |k: &str| c[k].as_f64().unwrap();
    assert_eq!(f("DEFAULT_OUT") as i64, DEFAULT_OUT);
    assert_eq!(f("DEFAULT_TIMEOUT") as i64, DEFAULT_TIMEOUT);
    assert_eq!(f("MAX_TIMEOUT") as i64, MAX_TIMEOUT);
    assert_eq!(f("SAFETY") as i64, SAFETY);
    assert_eq!(f("MIN_OUT") as i64, MIN_OUT);
    assert_eq!(f("TTL_S"), TTL_S);
    assert_eq!(f("NEG_TTL_S"), NEG_TTL_S);
    assert_eq!(f("DEAD_TTL_S"), DEAD_TTL_S);
    assert_eq!(f("NOTFOUND_TTL_S"), NOTFOUND_TTL_S);
    assert_eq!(f("PROBE_TOKENS") as i64, PROBE_TOKENS);
    assert_eq!(f("ACCEPT_FALLBACK") as i64, ACCEPT_FALLBACK);
    assert_eq!(f("DEFAULT_TPS"), DEFAULT_TPS);
}

#[test]
fn parse_limit_table_matches_python() {
    let g = golden();
    let rows = g["parse_limit"].as_array().unwrap();
    assert!(rows.len() >= 10);
    for r in rows {
        let t = r["text"].as_str().unwrap();
        assert_eq!(limit_json(parse_limit(t)), r["expected"], "text {t:?}");
    }
}

fn tmpdir(name: &str) -> std::path::PathBuf {
    let d = std::env::temp_dir().join(format!("smallh-caps-test-{}-{}", std::process::id(), name));
    let _ = std::fs::remove_dir_all(&d);
    std::fs::create_dir_all(&d).unwrap();
    d
}

#[test]
fn scenarios_match_python() {
    let g = golden();
    let scs = g["scenarios"].as_array().unwrap();
    assert!(scs.len() >= 25, "only {} scenarios", scs.len());
    for sc in scs {
        let name = sc["name"].as_str().unwrap();
        let envmap: HashMap<String, String> =
            sc.get("env").and_then(|e| e.as_object()).map(|o| o.iter().map(|(k, v)| (k.clone(), v.as_str().unwrap().to_string())).collect()).unwrap_or_default();
        let routes: Arc<Mutex<HashMap<String, (u16, String)>>> = Arc::new(Mutex::new(HashMap::new()));
        let calls: Arc<Mutex<usize>> = Arc::new(Mutex::new(0));
        let clock = Arc::new(Mutex::new(1_000_000.0f64));
        let (r2, c2) = (routes.clone(), calls.clone());
        let transport: Transport = Box::new(move |method, url, _h, _b, _t| {
            *c2.lock().unwrap() += 1;
            let kind = if url.ends_with("/models") { "models" } else { "chat" };
            r2.lock().unwrap().get(&format!("{kind}:{method}")).cloned().unwrap_or((0, "no route".into()))
        });
        let ck = clock.clone();
        let dir = tmpdir(name);
        let caps = Caps::with(dir.join("caps.json"), transport, Box::new(move || *ck.lock().unwrap()), Box::new(move |k| envmap.get(k).cloned()));
        let steps = sc["steps"].as_array().unwrap();
        let expected = sc["expected"].as_array().unwrap();
        for (i, (st, want)) in steps.iter().zip(expected).enumerate() {
            let ctx = format!("scenario {name} step {i} ({})", st["op"]);
            match st["op"].as_str().unwrap() {
                "routes" => {
                    let mut m = routes.lock().unwrap();
                    m.clear();
                    for (k, v) in st["routes"].as_object().unwrap() {
                        m.insert(k.clone(), (v[0].as_u64().unwrap() as u16, v[1].as_str().unwrap().to_string()));
                    }
                    *calls.lock().unwrap() = 0;
                }
                "advance" => *clock.lock().unwrap() += st["seconds"].as_f64().unwrap(),
                "plan" => {
                    let n0 = *calls.lock().unwrap();
                    let p = caps
                        .plan(
                            st["provider"].as_str().unwrap(),
                            st["model"].as_str().unwrap(),
                            st.get("chat_url").and_then(|v| v.as_str()).unwrap_or("https://api.example.test/v1/chat/completions"),
                            st.get("est_in").and_then(|v| v.as_i64()).unwrap_or(0),
                            st.get("key").and_then(|v| v.as_str()).unwrap_or("test-key"),
                        )
                        .unwrap();
                    let got = json!({"max_tokens": p.max_tokens, "timeout": p.timeout, "known": p.known, "dead": p.dead, "src": p.src, "calls": *calls.lock().unwrap() - n0});
                    assert_eq!(&got, want, "{ctx}");
                }
                "learn" => {
                    let r = caps.learn(
                        st["provider"].as_str().unwrap(),
                        st["model"].as_str().unwrap(),
                        st["status"].as_u64().unwrap() as u16,
                        st["body"].as_str().unwrap(),
                        st["elapsed_ms"].as_i64().unwrap(),
                        st["requested"].as_i64().unwrap(),
                        st.get("est_in").and_then(|v| v.as_i64()).unwrap_or(0),
                    );
                    assert_eq!(json!({"retry": r}), *want, "{ctx}");
                }
                "entry" => {
                    let e = caps.entry(st["provider"].as_str().unwrap(), st["model"].as_str().unwrap()).unwrap_or_default();
                    for k in ["max_out", "ctx", "tpm", "src", "tps", "n", "ok_max", "dead", "retry_after", "checked"] {
                        let g = e.get(k).cloned().unwrap_or(Value::Null);
                        match (g.as_f64(), want[k].as_f64()) {
                            (Some(a), Some(b)) => assert!((a - b).abs() < 1e-9, "{ctx} key {k}: {a} vs {b}"),
                            _ => assert_eq!(g, want[k], "{ctx} key {k}"),
                        }
                    }
                }
                other => panic!("unknown op {other}"),
            }
        }
        let _ = std::fs::remove_dir_all(&dir);
    }
}

#[test]
fn cache_file_is_private_and_python_readable_json() {
    let dir = tmpdir("perm");
    let t: Transport = Box::new(|_, _, _, _, _| (200, r#"{"data":[{"id":"m","max_completion_tokens":4096}]}"#.to_string()));
    let caps = Caps::with(dir.join("c.json"), t, Box::new(|| 5.0), Box::new(|_| None));
    let p = caps.plan("p", "m", "https://x.test/v1/chat/completions", 10, "k").unwrap();
    assert_eq!(p.max_tokens, 4096);
    let text = std::fs::read_to_string(dir.join("c.json")).unwrap();
    assert!(!text.contains("\"k\"") && !text.contains("Bearer"), "key leaked into cache");
    let v: Value = serde_json::from_str(&text).unwrap();
    assert_eq!(v["p/m"]["max_out"], 4096);
    #[cfg(unix)]
    {
        use std::os::unix::fs::PermissionsExt;
        assert_eq!(std::fs::metadata(dir.join("c.json")).unwrap().permissions().mode() & 0o777, 0o600);
    }
    let _ = std::fs::remove_dir_all(&dir);
}

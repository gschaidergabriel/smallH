//! Parity with golden/keys.json from the Python reference (tools/golden.py). DO NOT EDIT to make it pass.
use serde_json::Value;
use smallh_connector::keys::{Key, KeyPool, Spec};
use std::collections::HashMap;
use std::sync::{Arc, Mutex};

fn golden() -> Value {
    let p = concat!(env!("CARGO_MANIFEST_DIR"), "/../../../golden/keys.json");
    serde_json::from_str(&std::fs::read_to_string(p).expect("golden/keys.json")).unwrap()
}

fn strs(v: &Value) -> Vec<String> {
    v.as_array().map(|a| a.iter().map(|x| x.as_str().unwrap().to_string()).collect()).unwrap_or_default()
}

fn spec_of(v: &Value, file: Option<String>) -> Spec {
    Spec { env: strs(&v["env"]), env_glob: strs(&v["env_glob"]), file }
}

fn env_of(v: &Value) -> HashMap<String, String> {
    v.as_object().unwrap().iter().map(|(k, x)| (k.clone(), x.as_str().unwrap().to_string())).collect()
}

fn num(v: &Value) -> f64 {
    match v {
        Value::String(s) if s == "inf" => f64::INFINITY,
        _ => v.as_f64().unwrap(),
    }
}

#[test]
fn scenarios_match_python() {
    let g = golden();
    let scs = g["scenarios"].as_array().unwrap();
    assert!(scs.len() >= 12);
    for sc in scs {
        let name = sc["name"].as_str().unwrap();
        let t = Arc::new(Mutex::new(1000.0f64));
        let t2 = t.clone();
        let pool = KeyPool::from_spec("p", &spec_of(&sc["spec"], None), &env_of(&sc["environ"]), Box::new(move || *t2.lock().unwrap()));
        assert_eq!(pool.missing, strs(&sc["missing"]), "{name} missing");
        let ids: Vec<String> = pool.status().iter().map(|s| s.id.clone()).collect();
        assert_eq!(ids, strs(&sc["ids"]), "{name} ids");
        let mut held: HashMap<String, Key> = HashMap::new();
        for (i, (st, want)) in sc["steps"].as_array().unwrap().iter().zip(sc["expected"].as_array().unwrap()).enumerate() {
            let ctx = format!("{name} step {i} {}", st["op"]);
            match st["op"].as_str().unwrap() {
                "acquire" => {
                    let k = pool.acquire();
                    let got = k.as_ref().map(|k| Value::String(k.name.clone())).unwrap_or(Value::Null);
                    assert_eq!(&got, want, "{ctx}");
                    if let Some(k) = k {
                        held.insert(k.name.clone(), k);
                    }
                }
                "release" => {
                    let k = held.get(st["name"].as_str().unwrap()).expect("held key");
                    pool.release(k, st["status"].as_u64().unwrap() as u16, st["retry_after"].as_f64());
                }
                "advance" => *t.lock().unwrap() += st["seconds"].as_f64().unwrap(),
                "wait_time" => {
                    let (a, b) = (pool.wait_time(), num(want));
                    assert!(a == b || (a - b).abs() < 1e-6, "{ctx}: {a} vs {b}");
                }
                "status" => {
                    let got = pool.status();
                    let exp = want.as_array().unwrap();
                    assert_eq!(got.len(), exp.len(), "{ctx}");
                    for (s, e) in got.iter().zip(exp) {
                        assert_eq!(s.id, e["id"].as_str().unwrap(), "{ctx}");
                        assert_eq!(s.name, e["name"].as_str().unwrap(), "{ctx}");
                        assert_eq!(s.fingerprint, e["fingerprint"].as_str().unwrap(), "{ctx}");
                        assert_eq!(s.state, e["state"].as_str().unwrap(), "{ctx} state of {}", s.name);
                        assert_eq!(s.in_flight as u64, e["in_flight"].as_u64().unwrap(), "{ctx} in_flight of {}", s.name);
                        assert_eq!(s.ok, e["ok"].as_u64().unwrap(), "{ctx} ok of {}", s.name);
                        assert_eq!(s.fail, e["fail"].as_u64().unwrap(), "{ctx} fail of {}", s.name);
                        assert!((s.cooldown_left - e["cooldown_left"].as_f64().unwrap()).abs() < 1e-6, "{ctx} cooldown of {}: {}", s.name, s.cooldown_left);
                    }
                }
                other => panic!("op {other}"),
            }
        }
    }
}

#[test]
fn from_spec_dotenv_matches_python() {
    let g = golden();
    let dir = std::env::temp_dir().join(format!("smallh-keys-{}", std::process::id()));
    std::fs::create_dir_all(&dir).unwrap();
    let file = dir.join(".env");
    std::fs::write(&file, format!("{}K_BOTH=from-file\n", g["dotenv"].as_str().unwrap())).unwrap();
    let absent = dir.join(".env.absent");
    let cases = g["from_spec"].as_array().unwrap();
    assert!(cases.len() >= 6);
    for (i, c) in cases.iter().enumerate() {
        let f = match c["spec"]["file"].as_str() {
            Some("@FILE@") => Some(file.to_string_lossy().to_string()),
            Some("@ABSENT@") => Some(absent.to_string_lossy().to_string()),
            _ => None,
        };
        let pool = KeyPool::from_spec("prov", &spec_of(&c["spec"], f), &env_of(&c["env"]), Box::new(|| 0.0));
        let st = pool.status();
        assert_eq!(st.iter().map(|s| s.id.clone()).collect::<Vec<_>>(), strs(&c["ids"]), "case {i} ids");
        assert_eq!(st.iter().map(|s| s.fingerprint.clone()).collect::<Vec<_>>(), strs(&c["fingerprints"]), "case {i} fp");
        assert_eq!(pool.missing, strs(&c["missing"]), "case {i} missing");
    }
    let _ = std::fs::remove_dir_all(&dir);
}

#[test]
fn secret_never_in_debug_display_or_status() {
    let mut env = HashMap::new();
    env.insert("K_X".to_string(), "super-secret-value-123".to_string());
    let pool = KeyPool::from_spec("p", &Spec { env: vec!["K_X".into()], env_glob: vec![], file: None }, &env, Box::new(|| 0.0));
    let k = pool.acquire().unwrap();
    assert_eq!(k.secret(), "super-secret-value-123");
    let shown = format!("{k:?} {k} {:?}", pool.status().iter().map(|s| format!("{} {} {}", s.id, s.name, s.fingerprint)).collect::<Vec<_>>());
    assert!(!shown.contains("super-secret"), "{shown}");
}

#[test]
fn pool_is_thread_safe() {
    let mut env = HashMap::new();
    for i in 0..8 {
        env.insert(format!("K_{i}"), format!("v{i}"));
    }
    let pool = Arc::new(KeyPool::from_spec("p", &Spec { env: vec![], env_glob: vec!["K_*".into()], file: None }, &env, Box::new(|| 0.0)));
    let hs: Vec<_> = (0..8)
        .map(|_| {
            let p = pool.clone();
            std::thread::spawn(move || {
                let mut got = 0;
                for _ in 0..200 {
                    if let Some(k) = p.acquire() {
                        got += 1;
                        p.release(&k, 200, None);
                    }
                }
                got
            })
        })
        .collect();
    let total: i32 = hs.into_iter().map(|h| h.join().unwrap()).sum();
    assert!(total > 0);
    assert!(pool.status().iter().all(|s| s.in_flight == 0));
}

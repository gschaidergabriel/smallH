//! Parity with golden/providers.json from the Python reference. DO NOT EDIT to make it pass.
//! Request bodies are compared as parsed JSON (Python json.dumps spacing/ASCII escaping may differ).
use serde_json::{json, Map, Value};
use smallh_connector::providers::{classify, Adapter};

fn golden() -> Value {
    let p = concat!(env!("CARGO_MANIFEST_DIR"), "/../../../golden/providers.json");
    serde_json::from_str(&std::fs::read_to_string(p).expect("golden/providers.json")).unwrap()
}

fn headers_of(v: &Value) -> Vec<(String, String)> {
    v.as_object().unwrap().iter().map(|(k, x)| (k.clone(), x.as_str().unwrap().to_string())).collect()
}

#[test]
fn builds_match_python() {
    let g = golden();
    let cases = g["builds"].as_array().unwrap();
    assert!(cases.len() >= 200, "{}", cases.len());
    for (i, c) in cases.iter().enumerate() {
        let ad = Adapter::by_name(c["adapter"].as_str().unwrap()).expect("adapter");
        let msgs: Vec<Value> = c["messages"].as_array().unwrap().clone();
        let params: Map<String, Value> = c["params"].as_object().unwrap().clone();
        let r = ad.build(c["base_url"].as_str().unwrap(), c["model"].as_str().unwrap(), &msgs, &params, c["secret"].as_str().unwrap());
        let e = &c["expected"];
        let ctx = format!("build {i} {} {}", c["adapter"], c["base_url"]);
        assert_eq!(r.url, e["url"].as_str().unwrap(), "{ctx}");
        assert_eq!(r.method, e["method"].as_str().unwrap(), "{ctx}");
        let mut got: Vec<_> = r.headers.clone();
        got.sort();
        let mut want = headers_of(&e["headers"]);
        want.sort();
        assert_eq!(got, want, "{ctx} headers");
        let body: Value = serde_json::from_slice(&r.body).expect("body is JSON");
        assert_eq!(body, e["body"], "{ctx} body (messages {}, params {})", c["messages"], c["params"]);
    }
}

#[test]
fn parses_match_python() {
    let g = golden();
    let cases = g["parses"].as_array().unwrap();
    assert!(cases.len() >= 40, "{}", cases.len());
    for (i, c) in cases.iter().enumerate() {
        let ad = Adapter::by_name(c["adapter"].as_str().unwrap()).unwrap();
        let hdr: Vec<(String, String)> = headers_of(&c["headers"]);
        let res = ad.parse(c["status"].as_u64().unwrap() as u16, &hdr, c["body"].as_str().unwrap().as_bytes());
        let ctx = format!("parse {i} {} status {} body {}", c["adapter"], c["status"], c["body"]);
        let exp = &c["expected"];
        if let Some(ok) = exp.get("ok") {
            let r = res.unwrap_or_else(|e| panic!("{ctx}: expected ok, got error {e:?}"));
            assert_eq!(r.text, ok["text"].as_str().unwrap(), "{ctx} text");
            assert_eq!(r.model, ok["model"].as_str().unwrap_or(""), "{ctx} model");
            assert_eq!(json!({"prompt_tokens": r.usage.prompt_tokens, "completion_tokens": r.usage.completion_tokens, "total_tokens": r.usage.total_tokens}), ok["usage"], "{ctx} usage");
            assert_eq!(r.finish_reason.as_deref(), ok["finish_reason"].as_str(), "{ctx} finish");
            assert_eq!(r.status as u64, ok["status"].as_u64().unwrap(), "{ctx} status");
        } else {
            let e = res.expect_err(&ctx);
            let w = &exp["err"];
            assert_eq!(e.kind, w["kind"].as_str().unwrap(), "{ctx} kind");
            assert_eq!(e.status as u64, w["status"].as_u64().unwrap(), "{ctx} status");
            assert_eq!(e.retry_after, w["retry_after"].as_f64(), "{ctx} retry_after");
        }
    }
}

#[test]
fn classify_basics_and_secret_free_messages() {
    assert!(classify(200, &[], b"").is_none());
    assert_eq!(classify(429, &[("Retry-After".into(), "9".into())], b"x").unwrap().retry_after, Some(9.0));
    assert_eq!(classify(0, &[], b"").unwrap().kind, "network");
    assert_eq!(classify(404, &[], b"").unwrap().kind, "client");
    assert_eq!(Adapter::by_name("nope").is_none(), true);
    assert_eq!(Adapter::OpenAICompat.kind(), "openai");
}

//! Dynamic per-model output-token cap and timeout learner. Parity port of `smallh.connector.caps`.
//!
//! The cache file (`modelcaps.json`) has the same format as the Python implementation, so both can share it.
//! Fail-open: any I/O problem degrades to defaults, never to a broken call. The API key is only used
//! for the discovery request and is never stored, logged or returned.
use regex::Regex;
use serde_json::{json, Map, Value};
use std::path::{Path, PathBuf};
use std::sync::{Mutex, OnceLock};

pub const DEFAULT_OUT: i64 = 3000;
pub const DEFAULT_TIMEOUT: i64 = 60;
pub const MAX_TIMEOUT: i64 = 600;
pub const SAFETY: i64 = 256;
pub const MIN_OUT: i64 = 256;
pub const TTL_S: f64 = 7.0 * 86400.0;
pub const NEG_TTL_S: f64 = 300.0;
pub const DEAD_TTL_S: f64 = 7.0 * 86400.0;
pub const NOTFOUND_TTL_S: f64 = 86400.0;
pub const PROBE_TOKENS: i64 = 10_000_000;
pub const ACCEPT_FALLBACK: i64 = 131072;
pub const DEFAULT_TPS: f64 = 30.0;
const CTX_KEYS: [&str; 4] = ["context_window", "max_context_length", "context_length", "max_model_len"];
const OUT_KEYS: [&str; 2] = ["max_completion_tokens", "max_output_tokens"];

/// (method, url, headers, body, timeout seconds) -> (status, body text). Status 0 = network error.
pub type Transport = Box<dyn Fn(&str, &str, &[(String, String)], Option<&[u8]>, f64) -> (u16, String) + Send + Sync>;
pub type Clock = Box<dyn Fn() -> f64 + Send + Sync>;
pub type EnvFn = Box<dyn Fn(&str) -> Option<String> + Send + Sync>;

#[derive(Clone, Debug, PartialEq)]
pub enum Limit {
    Tpm { limit: i64, requested: i64 },
    Ctx(i64),
    Out(i64),
}

fn num(s: &str) -> i64 {
    let cleaned: String = s.chars().filter(|c| !matches!(c, ',' | '_' | ' ')).collect();
    cleaned.parse::<i64>().unwrap_or(i64::MAX)
}

struct Res {
    ws: Regex,
    tpm: Regex,
    ctx1: Regex,
    ctx2: Regex,
    out1: Regex,
    out2: Regex,
}

fn res() -> &'static Res {
    static R: OnceLock<Res> = OnceLock::new();
    R.get_or_init(|| Res {
        ws: Regex::new(r"\s+").unwrap(),
        tpm: Regex::new(r"(?i)tokens per minute \(TPM\): Limit (\d[\d,]*), Requested (\d[\d,]*)").unwrap(),
        ctx1: Regex::new(r"(?i)maximum context (?:length|window)(?: of| is)?[^0-9]{0,30}?(\d[\d,_]*)").unwrap(),
        ctx2: Regex::new(r"(?i)context (?:length|window) (?:is|of|limit)[^0-9]{0,20}(\d[\d,_]*)").unwrap(),
        out1: Regex::new(
            r"(?i)max(?:imum)?(?:[_ ]completion)?[_ ]tokens[^0-9]{0,70}?(?:exceed|greater than|more than|less than or equal to|<=|at most|maximum(?: value)?(?: of| is)?|limit(?: is)?|up to)[^0-9]{0,20}(\d[\d,_]*)",
        )
        .unwrap(),
        out2: Regex::new(r"(?i)(?:at most|no more than|maximum of|up to)\s+(\d[\d,_]*)\s+(?:completion |output )?tokens").unwrap(),
    })
}

/// Limit hint from a provider error text; `None` when the wording is unknown.
pub fn parse_limit(text: &str) -> Option<Limit> {
    let r = res();
    let t = r.ws.replace_all(text, " ");
    if let Some(m) = r.tpm.captures(&t) {
        return Some(Limit::Tpm { limit: num(&m[1]), requested: num(&m[2]) });
    }
    if let Some(m) = r.ctx1.captures(&t).or_else(|| r.ctx2.captures(&t)) {
        return Some(Limit::Ctx(num(&m[1])));
    }
    if let Some(m) = r.out1.captures(&t) {
        return Some(Limit::Out(num(&m[1])));
    }
    if let Some(m) = r.out2.captures(&t) {
        return Some(Limit::Out(num(&m[1])));
    }
    None
}

#[derive(Clone, Debug, PartialEq)]
pub struct Plan {
    pub max_tokens: i64,
    pub timeout: i64,
    pub known: bool,
    pub dead: bool,
    pub src: String,
}

impl std::fmt::Display for Plan {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        if self.dead {
            write!(f, "DEAD")
        } else {
            write!(f, "{} {}", self.max_tokens, self.timeout)
        }
    }
}

fn truthy(v: &Value) -> bool {
    match v {
        Value::Null => false,
        Value::Bool(b) => *b,
        Value::Number(n) => n.as_f64().map(|x| x != 0.0).unwrap_or(true),
        Value::String(s) => !s.is_empty(),
        Value::Array(a) => !a.is_empty(),
        Value::Object(o) => !o.is_empty(),
    }
}

fn fnum(e: &Map<String, Value>, k: &str) -> Option<f64> {
    e.get(k).and_then(|v| v.as_f64()).filter(|x| *x != 0.0)
}

fn inum(e: &Map<String, Value>, k: &str) -> Option<i64> {
    e.get(k).filter(|v| truthy(v)).and_then(|v| v.as_i64().or_else(|| v.as_f64().map(|x| x as i64)))
}

pub fn default_path(env: &dyn Fn(&str) -> Option<String>) -> PathBuf {
    let tilde = |s: String| -> PathBuf {
        match s.strip_prefix("~/") {
            Some(rest) => PathBuf::from(env("HOME").unwrap_or_default()).join(rest),
            None => PathBuf::from(s),
        }
    };
    if let Some(p) = env("MODELCAPS_DB").filter(|s| !s.is_empty()) {
        return tilde(p);
    }
    let base = match env("SMALLH_DATA").filter(|s| !s.is_empty()) {
        Some(b) => PathBuf::from(b),
        None => PathBuf::from(env("HOME").unwrap_or_default()).join(".local/share/smallh"),
    };
    base.join("modelcaps.json")
}

pub struct Caps {
    pub path: PathBuf,
    transport: Transport,
    clock: Clock,
    env: EnvFn,
    lock: Mutex<()>,
}

fn now_s() -> f64 {
    std::time::SystemTime::now().duration_since(std::time::UNIX_EPOCH).map(|d| d.as_secs_f64()).unwrap_or(0.0)
}

impl Caps {
    pub fn new(path: Option<PathBuf>) -> Self {
        let env: EnvFn = Box::new(|k| std::env::var(k).ok());
        let p = path.unwrap_or_else(|| default_path(&*env));
        Self::with(p, http_transport(), Box::new(now_s), env)
    }

    pub fn with(path: PathBuf, transport: Transport, clock: Clock, env: EnvFn) -> Self {
        Self { path, transport, clock, env, lock: Mutex::new(()) }
    }

    fn load(&self) -> Map<String, Value> {
        match std::fs::read_to_string(&self.path).ok().and_then(|t| serde_json::from_str::<Value>(&t).ok()) {
            Some(Value::Object(m)) => m,
            _ => Map::new(),
        }
    }

    fn save(&self, d: &Map<String, Value>) {
        let _ = (|| -> std::io::Result<()> {
            let dir = self.path.parent().unwrap_or_else(|| Path::new("."));
            std::fs::create_dir_all(dir)?;
            let tmp = dir.join(format!(".caps-{}-{}", std::process::id(), (self.clock)().to_bits()));
            let mut buf = Vec::new();
            let fmt = serde_json::ser::PrettyFormatter::with_indent(b" ");
            let mut ser = serde_json::Serializer::with_formatter(&mut buf, fmt);
            serde::Serialize::serialize(d, &mut ser).map_err(std::io::Error::other)?;
            std::fs::write(&tmp, &buf)?;
            #[cfg(unix)]
            {
                use std::os::unix::fs::PermissionsExt;
                std::fs::set_permissions(&tmp, std::fs::Permissions::from_mode(0o600))?;
            }
            std::fs::rename(&tmp, &self.path)
        })();
    }

    pub fn key(provider: &str, model: &str) -> String {
        format!("{provider}/{model}")
    }

    pub fn entry(&self, provider: &str, model: &str) -> Option<Map<String, Value>> {
        self.load().get(&Self::key(provider, model)).and_then(|v| v.as_object().cloned())
    }

    fn update(&self, provider: &str, model: &str, kw: Vec<(&str, Value)>) -> Map<String, Value> {
        let _g = self.lock.lock().unwrap_or_else(|e| e.into_inner());
        let mut d = self.load();
        let slot = d.entry(Self::key(provider, model)).or_insert_with(|| Value::Object(Map::new()));
        if !slot.is_object() {
            *slot = Value::Object(Map::new());
        }
        let e = slot.as_object_mut().unwrap();
        for (k, v) in kw {
            e.insert(k.to_string(), v);
        }
        e.insert("updated".into(), json!((self.clock)()));
        let out = e.clone();
        self.save(&d);
        out
    }

    /// Find the limits of a model (metadata, else one probe). Stores and returns the entry.
    pub fn discover(&self, provider: &str, model: &str, chat_url: &str, api_key: &str) -> Map<String, Value> {
        let trimmed = chat_url.trim_end_matches('/');
        let base = trimmed.strip_suffix("/chat/completions").unwrap_or(trimmed).to_string();
        let hdr = vec![
            ("Authorization".to_string(), format!("Bearer {api_key}")),
            ("Content-Type".to_string(), "application/json".to_string()),
            ("User-Agent".to_string(), "smallh-caps/1".to_string()),
        ];
        let now = (self.clock)();
        let (mut ctx, mut out): (Option<i64>, Option<i64>) = (None, None);
        let (st, txt) = (self.transport)("GET", &format!("{base}/models"), &hdr, None, 30.0);
        if st == 200 {
            if let Ok(Value::Object(top)) = serde_json::from_str::<Value>(&txt) {
                if let Some(Value::Array(items)) = top.get("data") {
                    for item in items {
                        let Some(item) = item.as_object() else { break };
                        if item.get("id").and_then(|v| v.as_str()) != Some(model) {
                            continue;
                        }
                        let tp = item.get("top_provider").filter(|v| truthy(v)).and_then(|v| v.as_object()).cloned().unwrap_or_default();
                        let pick = |k: &str| -> Option<i64> {
                            let v = match item.get(k) {
                                Some(v) if truthy(v) => Some(v),
                                _ => tp.get(k),
                            };
                            v.and_then(|v| if v.is_i64() || v.is_u64() { v.as_i64() } else { None }).filter(|n| *n > 0)
                        };
                        for k in CTX_KEYS {
                            if let Some(v) = pick(k) {
                                ctx = ctx.or(Some(v));
                            }
                        }
                        for k in OUT_KEYS {
                            if let Some(v) = pick(k) {
                                out = out.or(Some(v));
                            }
                        }
                        break;
                    }
                }
            }
        }
        let mut src = if ctx.is_some() || out.is_some() { "metadata" } else { "probe" };
        if out.is_none() {
            let body = json!({"model": model, "messages": [{"role": "user", "content": "Reply with the single word PONG"}], "max_tokens": PROBE_TOKENS})
                .to_string()
                .into_bytes();
            let (st, txt) = (self.transport)("POST", &format!("{base}/chat/completions"), &hdr, Some(&body), 60.0);
            if st == 410 {
                return self.update(provider, model, vec![("dead", json!(now + DEAD_TTL_S)), ("src", json!("eol")), ("checked", json!(now))]);
            }
            if st == 404 {
                return self.update(provider, model, vec![("dead", json!(now + NOTFOUND_TTL_S)), ("src", json!("notfound")), ("checked", json!(now))]);
            }
            if st == 400 {
                match parse_limit(&txt) {
                    Some(Limit::Out(n)) => out = Some(n),
                    Some(Limit::Ctx(n)) => ctx = ctx.or(Some(n)),
                    _ => {}
                }
                src = "probe";
            } else if (200..300).contains(&st) {
                out = Some(ctx.unwrap_or(ACCEPT_FALLBACK));
                src = "probe-accepted";
            } else if ctx.is_none() && out.is_none() {
                return self.update(provider, model, vec![("retry_after", json!(now + NEG_TTL_S)), ("src", json!("transient"))]);
            }
        }
        self.update(
            provider,
            model,
            vec![("max_out", json!(out)), ("ctx", json!(ctx)), ("src", json!(src)), ("checked", json!(now)), ("dead", Value::Null), ("retry_after", Value::Null)],
        )
    }

    pub fn effective(e: &Map<String, Value>, est_in: i64) -> i64 {
        let mut cap = inum(e, "max_out");
        if let Some(c) = inum(e, "ctx") {
            let c = c - est_in - SAFETY;
            cap = Some(cap.map_or(c, |x| x.min(c)));
        }
        if let Some(c) = inum(e, "tpm") {
            let c = c - est_in - SAFETY;
            cap = Some(cap.map_or(c, |x| x.min(c)));
        }
        cap.map_or(DEFAULT_OUT, |c| c.max(MIN_OUT))
    }

    fn env_int(&self, k: &str, default: &str) -> Result<i64, String> {
        let s = (self.env)(k).unwrap_or_else(|| default.to_string());
        s.trim().parse::<i64>().map_err(|_| format!("{k}={s:?} is not an integer"))
    }

    pub fn plan(&self, provider: &str, model: &str, chat_url: &str, est_in: i64, api_key: &str) -> Result<Plan, String> {
        let env_cap = (self.env)("ASK_MAX_TOKENS").filter(|s| !s.is_empty());
        let env_cap_n = |s: &Option<String>| -> Result<Option<i64>, String> {
            match s {
                Some(s) => s.trim().parse::<i64>().map(Some).map_err(|_| format!("ASK_MAX_TOKENS={s:?} is not an integer")),
                None => Ok(None),
            }
        };
        if (self.env)("MODELCAPS").as_deref() == Some("off") {
            return Ok(Plan { max_tokens: env_cap_n(&env_cap)?.unwrap_or(DEFAULT_OUT), timeout: DEFAULT_TIMEOUT, known: false, dead: false, src: "off".into() });
        }
        let now = (self.clock)();
        let mut e = self.entry(provider, model).filter(|m| !m.is_empty());
        let stale = match &e {
            None => true,
            Some(m) => {
                let src = m.get("src").and_then(|v| v.as_str()).unwrap_or("");
                let f = |k: &str| m.get(k).and_then(|v| v.as_f64()).unwrap_or(0.0);
                (src == "transient" && now >= f("retry_after"))
                    || (!matches!(src, "transient" | "eol" | "notfound") && now - f("checked") > TTL_S)
                    || (fnum(m, "dead").is_some() && now >= f("dead"))
            }
        };
        if stale && !chat_url.is_empty() && !api_key.is_empty() {
            e = Some(self.discover(provider, model, chat_url, api_key));
        }
        let Some(e) = e else {
            return Ok(Plan { max_tokens: env_cap_n(&env_cap)?.unwrap_or(DEFAULT_OUT), timeout: DEFAULT_TIMEOUT, known: false, dead: false, src: "default".into() });
        };
        let src = e.get("src").and_then(|v| v.as_str()).unwrap_or("default").to_string();
        if let Some(d) = fnum(&e, "dead") {
            if now < d {
                return Ok(Plan { max_tokens: 0, timeout: 0, known: true, dead: true, src: e.get("src").and_then(|v| v.as_str()).unwrap_or("dead").to_string() });
            }
        }
        let known = inum(&e, "max_out").is_some() || inum(&e, "ctx").is_some() || inum(&e, "tpm").is_some();
        let mut cap = Self::effective(&e, est_in);
        if let Some(n) = env_cap_n(&env_cap)? {
            cap = if known { n.min(cap) } else { n };
        }
        let expect = self.env_int("ASK_EXPECT_OUT", "4000")?;
        let tps = fnum(&e, "tps").unwrap_or(DEFAULT_TPS);
        let t = 30.0 + (cap.min(expect) as f64) / tps;
        let timeout = t.max(DEFAULT_TIMEOUT as f64).min(MAX_TIMEOUT as f64) as i64;
        Ok(Plan { max_tokens: cap, timeout, known, dead: false, src })
    }

    /// Feed one response back. Returns a corrected max_tokens worth ONE immediate retry, else `None`.
    pub fn learn(&self, provider: &str, model: &str, status: u16, body_text: &str, elapsed_ms: i64, requested: i64, est_in: i64) -> Option<i64> {
        let now = (self.clock)();
        if (200..300).contains(&status) {
            let d: Value = serde_json::from_str(body_text).ok()?;
            let d = d.as_object()?;
            let comp = match d.get("usage").filter(|v| truthy(v)) {
                None => 0,
                Some(u) => match u.as_object()?.get("completion_tokens").filter(|v| truthy(v)) {
                    None => 0,
                    Some(Value::Number(n)) => n.as_i64().or_else(|| n.as_f64().map(|x| x as i64))?,
                    Some(Value::String(s)) => s.trim().parse::<i64>().ok()?,
                    Some(_) => 1,
                },
            };
            let e = self.entry(provider, model).unwrap_or_default();
            let ok_max = inum(&e, "ok_max").unwrap_or(0).max(requested);
            let n = inum(&e, "n").unwrap_or(0) + 1;
            let mut kw = vec![("ok_max", json!(ok_max)), ("n", json!(n))];
            if comp >= 64 && elapsed_ms >= 1000 {
                let tps = comp as f64 / (elapsed_ms as f64 / 1000.0);
                let v = match fnum(&e, "tps") {
                    Some(old) => 0.7 * old + 0.3 * tps,
                    None => tps,
                };
                kw.push(("tps", json!((v * 100.0).round() / 100.0)));
            }
            self.update(provider, model, kw);
            return None;
        }
        if status == 410 {
            self.update(provider, model, vec![("dead", json!(now + DEAD_TTL_S)), ("src", json!("eol")), ("checked", json!(now))]);
            return None;
        }
        let lim = if matches!(status, 400 | 413 | 422 | 429) { parse_limit(body_text) } else { None }?;
        let new = match lim {
            Limit::Tpm { limit, requested: req } => {
                let in_tokens = (req - requested).max(0);
                self.update(provider, model, vec![("tpm", json!(limit)), ("checked", json!(now))]);
                limit - in_tokens - SAFETY
            }
            Limit::Ctx(n) => {
                self.update(provider, model, vec![("ctx", json!(n)), ("checked", json!(now))]);
                n - est_in - SAFETY
            }
            Limit::Out(n) => {
                self.update(provider, model, vec![("max_out", json!(n)), ("checked", json!(now))]);
                n
            }
        };
        if (MIN_OUT..requested).contains(&new) {
            Some(new)
        } else {
            None
        }
    }
}

/// Real HTTP transport (ureq). Status 0 on network errors; HTTP error statuses are returned, not raised.
pub fn http_transport() -> Transport {
    Box::new(|method, url, headers, body, timeout| {
        let cfg = ureq::Agent::config_builder()
            .http_status_as_error(false)
            .timeout_global(Some(std::time::Duration::from_secs_f64(timeout)))
            .build();
        let agent: ureq::Agent = cfg.into();
        let result = if method == "GET" {
            let mut r = agent.get(url);
            for (k, v) in headers {
                r = r.header(k, v);
            }
            r.call()
        } else {
            let mut r = agent.post(url);
            for (k, v) in headers {
                r = r.header(k, v);
            }
            r.send(body.unwrap_or(&[]))
        };
        match result {
            Ok(mut resp) => {
                let st = resp.status().as_u16();
                (st, resp.body_mut().read_to_string().unwrap_or_default())
            }
            Err(e) => {
                let s = e.to_string();
                (0, s.chars().take(120).collect())
            }
        }
    })
}

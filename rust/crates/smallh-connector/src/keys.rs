use glob::Pattern;
use sha2::{Digest, Sha256};
use std::collections::{BTreeSet, HashMap};
use std::fmt;
use std::path::Path;
use std::sync::{Mutex, MutexGuard};

pub type Clock = Box<dyn Fn() -> f64 + Send + Sync>;

#[derive(Clone)]
pub struct Key {
    pub id: String,
    pub name: String,
    pub fingerprint: String,
    secret: String,
}

impl Key {
    pub fn secret(&self) -> &str {
        &self.secret
    }
}

impl fmt::Debug for Key {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        write!(
            f,
            "Key(id={:?}, name={:?}, fingerprint={:?})",
            self.id, self.name, self.fingerprint
        )
    }
}

impl fmt::Display for Key {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        write!(f, "Key({})", self.id)
    }
}

#[derive(Default, Clone, Debug)]
pub struct Spec {
    pub env: Vec<String>,
    pub env_glob: Vec<String>,
    pub file: Option<String>,
}

#[derive(Clone, Debug)]
pub struct KeyStatus {
    pub id: String,
    pub name: String,
    pub fingerprint: String,
    pub state: String,
    pub in_flight: u32,
    pub ok: u64,
    pub fail: u64,
    pub cooldown_left: f64,
}

struct KeyState {
    key: Key,
    in_flight: u32,
    ok: u64,
    fail: u64,
    consecutive_429: u32,
    consecutive_5xx: u32,
    cooling_until: f64,
    dead: bool,
    last_used: f64,
}

impl KeyState {
    fn new(key: Key) -> Self {
        Self {
            key,
            in_flight: 0,
            ok: 0,
            fail: 0,
            consecutive_429: 0,
            consecutive_5xx: 0,
            cooling_until: 0.0,
            dead: false,
            last_used: 0.0,
        }
    }

    fn state(&self) -> &str {
        if self.dead {
            "dead"
        } else if self.cooling_until > 0.0 {
            "cooling"
        } else {
            "ok"
        }
    }

    fn cooldown_left(&self, now: f64) -> f64 {
        if self.cooling_until <= now {
            0.0
        } else {
            self.cooling_until - now
        }
    }

    fn is_available(&self, now: f64) -> bool {
        !self.dead && self.cooling_until <= now && self.in_flight == 0
    }
}

pub struct KeyPool {
    #[allow(dead_code)]
    provider: String,
    pub missing: Vec<String>,
    states: Mutex<Vec<KeyState>>,
    clock: Clock,
}

impl KeyPool {
    pub fn new(provider: &str, keys: Vec<Key>, clock: Clock) -> Self {
        let states = keys.into_iter().map(KeyState::new).collect();
        Self {
            provider: provider.to_string(),
            missing: Vec::new(),
            states: Mutex::new(states),
            clock,
        }
    }

    pub fn from_spec(
        provider: &str,
        spec: &Spec,
        environ: &HashMap<String, String>,
        clock: Clock,
    ) -> Self {
        let use_process_env = environ.is_empty();
        let env_ref: &HashMap<String, String>;
        let process_env: HashMap<String, String>;
        if use_process_env {
            process_env = std::env::vars().collect();
            env_ref = &process_env;
        } else {
            env_ref = environ;
        }

        let mut selected_names: BTreeSet<String> = BTreeSet::new();

        for name in &spec.env {
            selected_names.insert(name.clone());
        }

        for pattern_str in &spec.env_glob {
            if let Ok(pattern) = Pattern::new(pattern_str) {
                for name in env_ref.keys() {
                    if pattern.matches(name) {
                        selected_names.insert(name.clone());
                    }
                }
            }
        }

        let mut file_values: HashMap<String, String> = HashMap::new();
        if let Some(file_path) = &spec.file {
            let expanded = if file_path.starts_with("~/") {
                if let Some(home) = std::env::home_dir() {
                    home.join(&file_path[2..])
                } else {
                    Path::new(file_path).to_path_buf()
                }
            } else {
                Path::new(file_path).to_path_buf()
            };

            if expanded.exists() {
                if let Ok(content) = std::fs::read_to_string(&expanded) {
                    file_values = Self::parse_dotenv_file(&content);
                }
            }
        }

        let mut keys = Vec::new();
        let mut missing = Vec::new();

        for name in selected_names {
            let mut value = env_ref.get(&name).cloned();
            if value.is_none() {
                value = file_values.get(&name).cloned();
            }

            match value {
                Some(v) if !v.is_empty() => {
                    let fingerprint = Self::fingerprint(&v);
                    let key_id = format!("{}:{}:{}", provider, name, fingerprint);
                    keys.push(Key {
                        id: key_id,
                        name,
                        fingerprint,
                        secret: v,
                    });
                }
                _ => {
                    missing.push(name);
                }
            }
        }

        let mut pool = Self::new(provider, keys, clock);
        pool.missing = missing;
        pool
    }

    fn parse_dotenv_file(content: &str) -> HashMap<String, String> {
        let mut result = HashMap::new();
        for line in content.lines() {
            let line = line.trim();
            if line.is_empty() || line.starts_with('#') {
                continue;
            }
            let line = if let Some(stripped) = line.strip_prefix("export ") {
                stripped.trim()
            } else {
                line
            };
            let Some((name, value)) = line.split_once('=') else {
                continue;
            };
            let name = name.trim();
            let mut value = value.trim();
            if value.len() >= 2 {
                let first = value.chars().next().unwrap();
                let last = value.chars().last().unwrap();
                if (first == '"' && last == '"') || (first == '\'' && last == '\'') {
                    value = &value[1..value.len() - 1];
                }
            }
            result.insert(name.to_string(), value.to_string());
        }
        result
    }

    fn fingerprint(value: &str) -> String {
        let mut hasher = Sha256::new();
        hasher.update(value.as_bytes());
        let hash = hasher.finalize();
        // Python: hashlib.sha256(value.encode()).hexdigest()[:8] -> first 8 hex chars (4 bytes)
        let hex = Self::encode_hex(&hash);
        hex[..8].to_string()
    }

    fn encode_hex(bytes: &[u8]) -> String {
        const HEX: &[u8; 16] = b"0123456789abcdef";
        let mut out = String::with_capacity(bytes.len() * 2);
        for &b in bytes {
            out.push(HEX[(b >> 4) as usize] as char);
            out.push(HEX[(b & 0xF) as usize] as char);
        }
        out
    }

    fn lock_states(&self) -> MutexGuard<'_, Vec<KeyState>> {
        self.states.lock().unwrap_or_else(|e| e.into_inner())
    }

    pub fn acquire(&self) -> Option<Key> {
        let mut states = self.lock_states();
        let now = (self.clock)();
        let mut candidates: Vec<_> = states
            .iter_mut()
            .filter(|ks| ks.is_available(now))
            .collect();
        if candidates.is_empty() {
            return None;
        }
        candidates.sort_by(|a, b| {
            a.in_flight
                .cmp(&b.in_flight)
                .then_with(|| a.last_used.partial_cmp(&b.last_used).unwrap())
                .then_with(|| a.key.name.cmp(&b.key.name))
        });
        let chosen = &mut candidates[0];
        chosen.in_flight += 1;
        chosen.last_used = now;
        Some(chosen.key.clone())
    }

    pub fn release(&self, key: &Key, status: u16, retry_after: Option<f64>) {
        let mut states = self.lock_states();
        let now = (self.clock)();
        let Some(ks) = states.iter_mut().find(|ks| ks.key.id == key.id) else {
            return;
        };
        ks.in_flight = ks.in_flight.saturating_sub(1);

        if (200..300).contains(&status) {
            ks.ok += 1;
            ks.consecutive_429 = 0;
            ks.consecutive_5xx = 0;
            ks.cooling_until = 0.0;
        } else if status == 429 {
            ks.fail += 1;
            ks.consecutive_429 += 1;
            ks.consecutive_5xx = 0;
            let n = ks.consecutive_429;
            let backoff = 2.0 * (2.0_f64.powi((n - 1) as i32));
            let delay = retry_after.unwrap_or(0.0).max(backoff).min(300.0);
            ks.cooling_until = now + delay;
        } else if status == 401 || status == 403 {
            ks.fail += 1;
            ks.dead = true;
            ks.cooling_until = 0.0;
        } else if status >= 500 || status == 0 {
            ks.fail += 1;
            ks.consecutive_5xx += 1;
            ks.consecutive_429 = 0;
            let n = ks.consecutive_5xx;
            let backoff = 5.0 * (2.0_f64.powi((n - 1) as i32));
            let delay = backoff.min(60.0);
            ks.cooling_until = now + delay;
        } else {
            ks.fail += 1;
            ks.consecutive_429 = 0;
            ks.consecutive_5xx = 0;
        }
    }

    pub fn wait_time(&self) -> f64 {
        let states = self.lock_states();
        let now = (self.clock)();

        for ks in states.iter() {
            if ks.is_available(now) {
                return 0.0;
            }
        }

        if states.is_empty() || states.iter().all(|ks| ks.dead) {
            return f64::INFINITY;
        }

        let min_cooldown = states
            .iter()
            .filter(|ks| !ks.dead)
            .map(|ks| ks.cooldown_left(now))
            .fold(f64::INFINITY, f64::min);

        min_cooldown.max(0.0)
    }

    pub fn status(&self) -> Vec<KeyStatus> {
        let states = self.lock_states();
        let now = (self.clock)();
        states
            .iter()
            .map(|ks| KeyStatus {
                id: ks.key.id.clone(),
                name: ks.key.name.clone(),
                fingerprint: ks.key.fingerprint.clone(),
                state: ks.state().to_string(),
                in_flight: ks.in_flight,
                ok: ks.ok,
                fail: ks.fail,
                cooldown_left: ks.cooldown_left(now),
            })
            .collect()
    }
}

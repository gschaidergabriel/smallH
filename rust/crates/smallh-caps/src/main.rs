//! CLI compatible with `python -m smallh.connector.caps` (used by ask.sh):
//!   plan PROVIDER MODEL CHAT_URL EST_IN   (key in env MODELCAPS_KEY) -> "max_tokens timeout" | DEAD
//!   learn PROVIDER MODEL STATUS REQUESTED ELAPSED_MS [EST_IN]   (response on stdin) -> corrected max_tokens | "-"
//! Fail-open: any error prints the defaults.
use smallh_caps::{Caps, DEFAULT_OUT, DEFAULT_TIMEOUT};
use std::io::Read;

fn run(a: &[String]) -> Result<String, String> {
    let c = Caps::new(None);
    match a.first().map(String::as_str) {
        Some("plan") => {
            let p = c.plan(&a[1], &a[2], &a[3], a[4].parse().map_err(|_| "est_in")?, &std::env::var("MODELCAPS_KEY").unwrap_or_default())?;
            Ok(p.to_string())
        }
        Some("learn") => {
            let mut body = String::new();
            let _ = std::io::stdin().read_to_string(&mut body);
            let est = a.get(6).map(|s| s.parse().unwrap_or(0)).unwrap_or(0);
            let r = c.learn(&a[1], &a[2], a[3].parse().map_err(|_| "status")?, &body, a[5].parse().map_err(|_| "ms")?, a[4].parse().map_err(|_| "requested")?, est);
            Ok(r.map(|n| n.to_string()).unwrap_or_else(|| "-".into()))
        }
        _ => Err("usage".into()),
    }
}

fn main() {
    let a: Vec<String> = std::env::args().skip(1).collect();
    if !matches!(a.first().map(String::as_str), Some("plan") | Some("learn")) {
        std::process::exit(2);
    }
    match std::panic::catch_unwind(|| run(&a)) {
        Ok(Ok(s)) => println!("{s}"),
        _ => println!("{}", if a[0] == "plan" { format!("{DEFAULT_OUT} {DEFAULT_TIMEOUT}") } else { "-".to_string() }),
    }
}

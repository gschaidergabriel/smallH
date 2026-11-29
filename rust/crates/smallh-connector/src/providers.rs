use serde_json::{json, Map, Value};
use std::error::Error;
use std::fmt;

#[derive(Clone, Debug)]
pub struct Request {
    pub url: String,
    pub method: String,
    pub headers: Vec<(String, String)>,
    pub body: Vec<u8>,
}

#[derive(Clone, Debug, Default, PartialEq)]
pub struct Usage {
    pub prompt_tokens: i64,
    pub completion_tokens: i64,
    pub total_tokens: i64,
}

#[derive(Clone, Debug)]
pub struct Reply {
    pub text: String,
    pub model: String,
    pub usage: Usage,
    pub finish_reason: Option<String>,
    pub status: u16,
}

#[derive(Clone, Debug)]
pub struct ProviderError {
    pub status: u16,
    pub retry_after: Option<f64>,
    pub kind: String,
    pub message: String,
}

impl fmt::Display for ProviderError {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        write!(f, "{}", self.message)
    }
}

impl Error for ProviderError {}

pub fn classify(status: u16, headers: &[(String, String)], _body: &[u8]) -> Option<ProviderError> {
    if (200..300).contains(&status) {
        return None;
    }

    let mut retry_after: Option<f64> = None;
    for (k, v) in headers {
        if k.eq_ignore_ascii_case("retry-after") {
            let trimmed = v.trim();
            if let Ok(parsed) = trimmed.parse::<f64>() {
                retry_after = Some(parsed);
            }
            break;
        }
    }

    let (kind, message) = match status {
        429 => ("rate_limit", "Rate limited"),
        401 | 403 => ("auth", "Authentication failed"),
        s if s >= 500 => ("server", "Server error"),
        0 => ("network", "Network error"),
        s if (400..500).contains(&s) => ("client", "Client error"),
        _ => ("client", "Client error"),
    };

    Some(ProviderError {
        status,
        retry_after,
        kind: kind.to_string(),
        message: message.to_string(),
    })
}

#[derive(Clone, Copy, Debug, PartialEq)]
pub enum Adapter {
    OpenAICompat,
    Anthropic,
    Gemini,
}

impl Adapter {
    pub fn by_name(name: &str) -> Option<Self> {
        match name {
            "openai" => Some(Self::OpenAICompat),
            "anthropic" => Some(Self::Anthropic),
            "gemini" => Some(Self::Gemini),
            _ => None,
        }
    }

    pub fn kind(&self) -> &'static str {
        match self {
            Self::OpenAICompat => "openai",
            Self::Anthropic => "anthropic",
            Self::Gemini => "gemini",
        }
    }

    pub fn build(
        &self,
        base_url: &str,
        model: &str,
        messages: &[Value],
        params: &Map<String, Value>,
        secret: &str,
    ) -> Request {
        match self {
            Self::OpenAICompat => build_openai_compat(base_url, model, messages, params, secret),
            Self::Anthropic => build_anthropic(base_url, model, messages, params, secret),
            Self::Gemini => build_gemini(base_url, model, messages, params, secret),
        }
    }

    pub fn parse(
        &self,
        status: u16,
        headers: &[(String, String)],
        body: &[u8],
    ) -> Result<Reply, ProviderError> {
        if let Some(err) = classify(status, headers, body) {
            return Err(err);
        }

        match self {
            Self::OpenAICompat => parse_openai_compat(status, headers, body),
            Self::Anthropic => parse_anthropic(status, headers, body),
            Self::Gemini => parse_gemini(status, headers, body),
        }
    }
}

fn usage_token_value(v: &Value) -> i64 {
    match v {
        Value::Null => 0,
        Value::Number(n) => n.as_i64().or_else(|| n.as_f64().map(|f| f as i64)).unwrap_or(0),
        Value::String(s) => s.parse::<f64>().map(|f| f as i64).unwrap_or(0),
        _ => 0,
    }
}

fn build_openai_compat(
    base_url: &str,
    model: &str,
    messages: &[Value],
    params: &Map<String, Value>,
    secret: &str,
) -> Request {
    let url = format!("{}/chat/completions", base_url.trim_end_matches('/'));
    let mut headers = vec![
        ("Authorization".to_string(), format!("Bearer {}", secret)),
        ("Content-Type".to_string(), "application/json".to_string()),
    ];
    headers.sort_by(|a, b| a.0.cmp(&b.0));

    let mut body_dict = Map::new();
    body_dict.insert("model".to_string(), Value::String(model.to_string()));
    body_dict.insert("messages".to_string(), Value::Array(messages.to_vec()));

    for key in ["max_tokens", "temperature", "top_p", "stop", "seed"] {
        if let Some(val) = params.get(key) {
            if !val.is_null() {
                body_dict.insert(key.to_string(), val.clone());
            }
        }
    }

    let body = serde_json::to_vec(&body_dict).unwrap_or_default();
    Request {
        url,
        method: "POST".to_string(),
        headers,
        body,
    }
}

fn parse_openai_compat(
    status: u16,
    _headers: &[(String, String)],
    body: &[u8],
) -> Result<Reply, ProviderError> {
    let data: Value = serde_json::from_slice(body).map_err(|e| ProviderError {
        status,
        retry_after: None,
        kind: "parse".to_string(),
        message: format!("Invalid JSON: {}", e),
    })?;

    let choice = data
        .get("choices")
        .and_then(|c| c.as_array())
        .and_then(|arr| arr.first())
        .ok_or_else(|| ProviderError {
            status,
            retry_after: None,
            kind: "parse".to_string(),
            message: "Missing fields: 'choices'".to_string(),
        })?;

    let msg = choice
        .get("message")
        .ok_or_else(|| ProviderError {
            status,
            retry_after: None,
            kind: "parse".to_string(),
            message: "Missing fields: 'message'".to_string(),
        })?;

    let content = msg.get("content").cloned().unwrap_or(Value::Null);
    let text = match &content {
        Value::Null => String::new(),
        Value::Array(arr) => arr
            .iter()
            .filter_map(|part| {
                if part.get("type").and_then(|t| t.as_str()) == Some("text") {
                    part.get("text").and_then(|t| t.as_str()).map(|s| s.to_string())
                } else {
                    None
                }
            })
            .collect::<Vec<_>>()
            .join(""),
        Value::String(s) => s.clone(),
        _ => {
            // For numbers, bools, etc. - match Python's str() behavior
            if content.is_null() {
                String::new()
            } else {
                // serde_json's to_string for non-string values gives raw representation
                // (e.g., 42 -> "42", true -> "true"), which matches Python's str()
                serde_json::to_string(&content).unwrap_or_default()
            }
        }
    };

    let model = data
        .get("model")
        .and_then(|m| m.as_str())
        .unwrap_or("")
        .to_string();

    let usage_data = data.get("usage").cloned().unwrap_or(Value::Null);
    let usage = Usage {
        prompt_tokens: usage_data.get("prompt_tokens").map(usage_token_value).unwrap_or(0),
        completion_tokens: usage_data.get("completion_tokens").map(usage_token_value).unwrap_or(0),
        total_tokens: usage_data.get("total_tokens").map(usage_token_value).unwrap_or(0),
    };

    let finish_reason = choice
        .get("finish_reason")
        .and_then(|v| v.as_str())
        .map(|s| s.to_string());

    Ok(Reply {
        text,
        model,
        usage,
        finish_reason,
        status,
    })
}

fn build_anthropic(
    base_url: &str,
    model: &str,
    messages: &[Value],
    params: &Map<String, Value>,
    secret: &str,
) -> Request {
    let base = base_url.trim_end_matches('/');
    let url = if base.ends_with("/v1") {
        format!("{}/messages", base)
    } else {
        format!("{}/v1/messages", base)
    };

    let mut headers = vec![
        ("x-api-key".to_string(), secret.to_string()),
        ("anthropic-version".to_string(), "2023-06-01".to_string()),
        ("Content-Type".to_string(), "application/json".to_string()),
    ];
    headers.sort_by(|a, b| a.0.cmp(&b.0));

    let mut system_parts = Vec::new();
    let mut non_system = Vec::new();
    for m in messages {
        if m.get("role").and_then(|r| r.as_str()) == Some("system") {
            if let Some(content) = m.get("content").and_then(|c| c.as_str()) {
                system_parts.push(content.to_string());
            }
        } else {
            non_system.push(m.clone());
        }
    }

    let mut body_dict = Map::new();
    body_dict.insert("model".to_string(), Value::String(model.to_string()));
    body_dict.insert("messages".to_string(), Value::Array(non_system));

    // max_tokens: Python always includes it, default 1024 if missing, but null if explicitly null
    match params.get("max_tokens") {
        Some(v) if !v.is_null() => {
            if let Some(i) = v.as_i64() {
                body_dict.insert("max_tokens".to_string(), Value::Number(i.into()));
            }
        }
        Some(_) => {
            // Explicitly null - include null
            body_dict.insert("max_tokens".to_string(), Value::Null);
        }
        None => {
            // Missing - use default
            body_dict.insert("max_tokens".to_string(), Value::Number(1024.into()));
        }
    }

    if !system_parts.is_empty() {
        body_dict.insert(
            "system".to_string(),
            Value::String(system_parts.join("\n")),
        );
    }

    for key in ["temperature", "top_p", "stop", "seed"] {
        if let Some(val) = params.get(key) {
            if !val.is_null() {
                body_dict.insert(key.to_string(), val.clone());
            }
        }
    }

    let body = serde_json::to_vec(&body_dict).unwrap_or_default();
    Request {
        url,
        method: "POST".to_string(),
        headers,
        body,
    }
}

fn parse_anthropic(
    status: u16,
    _headers: &[(String, String)],
    body: &[u8],
) -> Result<Reply, ProviderError> {
    let data: Value = serde_json::from_slice(body).map_err(|e| ProviderError {
        status,
        retry_after: None,
        kind: "parse".to_string(),
        message: format!("Invalid JSON: {}", e),
    })?;

    let content_blocks = data
        .get("content")
        .and_then(|c| c.as_array())
        .ok_or_else(|| ProviderError {
            status,
            retry_after: None,
            kind: "parse".to_string(),
            message: "Missing fields: 'content'".to_string(),
        })?;

    let model = data
        .get("model")
        .and_then(|m| m.as_str())
        .ok_or_else(|| ProviderError {
            status,
            retry_after: None,
            kind: "parse".to_string(),
            message: "Missing fields: 'model'".to_string(),
        })?
        .to_string();

    let usage_data = data
        .get("usage")
        .ok_or_else(|| ProviderError {
            status,
            retry_after: None,
            kind: "parse".to_string(),
            message: "Missing fields: 'usage'".to_string(),
        })?;

    let text = content_blocks
        .iter()
        .filter_map(|block| {
            if block.get("type").and_then(|t| t.as_str()) == Some("text") {
                block.get("text").and_then(|t| t.as_str()).map(|s| s.to_string())
            } else {
                None
            }
        })
        .collect::<Vec<_>>()
        .join("");

    let input_tokens = usage_data.get("input_tokens").map(usage_token_value).unwrap_or(0);
    let output_tokens = usage_data.get("output_tokens").map(usage_token_value).unwrap_or(0);

    let usage = Usage {
        prompt_tokens: input_tokens,
        completion_tokens: output_tokens,
        total_tokens: input_tokens + output_tokens,
    };

    let finish_reason = data
        .get("stop_reason")
        .and_then(|v| v.as_str())
        .map(|s| s.to_string());

    Ok(Reply {
        text,
        model,
        usage,
        finish_reason,
        status,
    })
}

fn build_gemini(
    base_url: &str,
    model: &str,
    messages: &[Value],
    params: &Map<String, Value>,
    secret: &str,
) -> Request {
    let url = format!(
        "{}/v1beta/models/{}:generateContent",
        base_url.trim_end_matches('/'),
        model
    );
    let mut headers = vec![
        ("x-goog-api-key".to_string(), secret.to_string()),
        ("Content-Type".to_string(), "application/json".to_string()),
    ];
    headers.sort_by(|a, b| a.0.cmp(&b.0));

    let mut contents = Vec::new();
    let mut system_instruction: Option<Value> = None;

    for m in messages {
        let role = m.get("role").and_then(|r| r.as_str());
        let content = m.get("content").and_then(|c| c.as_str()).unwrap_or("");
        match role {
            Some("system") => {
                system_instruction = Some(json!({
                    "parts": [{"text": content}]
                }));
            }
            Some("user") => {
                contents.push(json!({
                    "role": "user",
                    "parts": [{"text": content}]
                }));
            }
            Some("assistant") => {
                contents.push(json!({
                    "role": "model",
                    "parts": [{"text": content}]
                }));
            }
            _ => {}
        }
    }

    let mut body_dict = Map::new();
    body_dict.insert("contents".to_string(), Value::Array(contents));

    if let Some(sys) = system_instruction {
        body_dict.insert("systemInstruction".to_string(), sys);
    }

    let mut gen_config = Map::new();
    for key in ["max_tokens", "temperature", "top_p", "stop", "seed"] {
        if let Some(val) = params.get(key) {
            if !val.is_null() {
                let gemini_key = match key {
                    "max_tokens" => "maxOutputTokens",
                    "top_p" => "topP",
                    "stop" => "stopSequences",
                    _ => key,
                };
                if key == "stop" {
                    // Handle stop as array or string
                    if let Some(arr) = val.as_array() {
                        gen_config.insert(gemini_key.to_string(), Value::Array(arr.clone()));
                    } else if let Some(s) = val.as_str() {
                        gen_config.insert(gemini_key.to_string(), Value::Array(vec![Value::String(s.to_string())]));
                    }
                } else {
                    gen_config.insert(gemini_key.to_string(), val.clone());
                }
            }
        }
    }

    if !gen_config.is_empty() {
        body_dict.insert("generationConfig".to_string(), Value::Object(gen_config));
    }

    let body = serde_json::to_vec(&body_dict).unwrap_or_default();
    Request {
        url,
        method: "POST".to_string(),
        headers,
        body,
    }
}

fn parse_gemini(
    status: u16,
    _headers: &[(String, String)],
    body: &[u8],
) -> Result<Reply, ProviderError> {
    let data: Value = serde_json::from_slice(body).map_err(|e| ProviderError {
        status,
        retry_after: None,
        kind: "parse".to_string(),
        message: format!("Invalid JSON: {}", e),
    })?;

    let candidate = data
        .get("candidates")
        .and_then(|c| c.as_array())
        .and_then(|arr| arr.first())
        .ok_or_else(|| ProviderError {
            status,
            retry_after: None,
            kind: "parse".to_string(),
            message: "Missing fields: 'candidates'".to_string(),
        })?;

    let content = candidate.get("content").cloned().unwrap_or(Value::Null);
    let parts = content.get("parts").and_then(|p| p.as_array());
    let text = parts
        .map(|parts_arr| {
            parts_arr
                .iter()
                .filter_map(|part| part.get("text").and_then(|t| t.as_str()))
                .collect::<Vec<_>>()
                .join("")
        })
        .unwrap_or_default();

    let model = data
        .get("modelVersion")
        .and_then(|m| m.as_str())
        .unwrap_or("")
        .to_string();

    let usage_meta = data.get("usageMetadata").cloned().unwrap_or(Value::Null);
    let usage = Usage {
        prompt_tokens: usage_meta.get("promptTokenCount").map(usage_token_value).unwrap_or(0),
        completion_tokens: usage_meta.get("candidatesTokenCount").map(usage_token_value).unwrap_or(0),
        total_tokens: usage_meta.get("totalTokenCount").map(usage_token_value).unwrap_or(0),
    };

    let finish_reason = candidate
        .get("finishReason")
        .and_then(|v| v.as_str())
        .map(|s| s.to_string());

    Ok(Reply {
        text,
        model,
        usage,
        finish_reason,
        status,
    })
}

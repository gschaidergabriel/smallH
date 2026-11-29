//! Feature-hashing text encoder, bit-compatible in feature selection with
//! `smallh.memory.embed.HashEncoder` (crc32 over word, char n-gram and bigram features).
//!
//! Honest limit: captures lexical overlap only ("car" vs "automobile" are unrelated).
//! Known divergence risk: the word tokenizer uses Unicode general categories matching Python `str.isalnum`;
//! Unicode-table versions of Rust and Python may differ for very new characters. The golden vectors pin the cases covered.

pub const DIM: usize = 384;
pub const HASH_NAME: &str = "smallh-hash-384";

#[derive(Clone, Debug)]
pub struct HashEncoder {
    pub dim: usize,
}

impl Default for HashEncoder {
    fn default() -> Self {
        Self { dim: DIM }
    }
}

/// Python `\w` minus `_` is `str.isalnum()`: categories L*, Nd, Nl, No. (Rust's `is_alphanumeric` also
/// keeps Other_Alphabetic marks such as Devanagari vowel signs, which Python splits on.)
fn py_alnum(c: char) -> bool {
    use unicode_general_category::{get_general_category as g, GeneralCategory as C};
    matches!(
        g(c),
        C::UppercaseLetter | C::LowercaseLetter | C::TitlecaseLetter | C::ModifierLetter | C::OtherLetter | C::DecimalNumber | C::LetterNumber | C::OtherNumber
    )
}

/// Python `[^\W_]+` over `text.lower()`: runs of alphanumeric characters.
fn tokens(text: &str) -> Vec<String> {
    let lower = text.to_lowercase();
    let mut out = Vec::new();
    let mut cur = String::new();
    for c in lower.chars() {
        if py_alnum(c) {
            cur.push(c);
        } else if !cur.is_empty() {
            out.push(std::mem::take(&mut cur));
        }
    }
    if !cur.is_empty() {
        out.push(cur);
    }
    out
}

impl HashEncoder {
    pub fn new(dim: usize) -> Self {
        Self { dim }
    }

    fn add(&self, v: &mut [f32], feat: &str, weight: f32) {
        let h = crc32fast::hash(feat.as_bytes());
        let idx = (h as usize) % self.dim;
        let sign: f32 = if (h >> 16) & 1 == 1 { 1.0 } else { -1.0 };
        v[idx] += sign * weight;
    }

    pub fn encode(&self, text: &str) -> Vec<f32> {
        let mut v = vec![0f32; self.dim];
        let words = tokens(text);
        for w in &words {
            self.add(&mut v, &format!("w:{w}"), 1.0);
            let padded: Vec<char> = format!("<{w}>").chars().collect();
            for n in 3..=5usize {
                if padded.len() < n {
                    continue;
                }
                for i in 0..=(padded.len() - n) {
                    let g: String = padded[i..i + n].iter().collect();
                    self.add(&mut v, &format!("c{n}:{g}"), 0.35);
                }
            }
        }
        for pair in words.windows(2) {
            self.add(&mut v, &format!("b:{}_{}", pair[0], pair[1]), 0.6);
        }
        let norm = v.iter().map(|x| x * x).sum::<f32>().sqrt();
        if norm > 0.0 {
            for x in v.iter_mut() {
                *x /= norm;
            }
        }
        v
    }

    pub fn encode_batch<S: AsRef<str>>(&self, texts: &[S]) -> Vec<Vec<f32>> {
        texts.iter().map(|t| self.encode(t.as_ref())).collect()
    }
}

pub fn cosine(a: &[f32], b: &[f32]) -> f32 {
    a.iter().zip(b).map(|(x, y)| x * y).sum()
}

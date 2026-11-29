//! Parity against golden/hash.json produced by the Python reference (tools/golden.py).
use smallh_hash::{cosine, HashEncoder, DIM, HASH_NAME};

fn golden() -> serde_json::Value {
    let p = concat!(env!("CARGO_MANIFEST_DIR"), "/../../../golden/hash.json");
    serde_json::from_str(&std::fs::read_to_string(p).expect("golden/hash.json (run tools/golden.py)")).unwrap()
}

#[test]
fn constants_match() {
    let g = golden();
    assert_eq!(g["dim"].as_u64().unwrap() as usize, DIM);
    assert_eq!(g["name"].as_str().unwrap(), HASH_NAME);
}

#[test]
fn every_golden_vector_matches() {
    let g = golden();
    let enc = HashEncoder::default();
    let cases = g["cases"].as_array().unwrap();
    assert!(cases.len() >= 30, "golden too small: {}", cases.len());
    let mut worst = 0f64;
    for c in cases {
        let text = c["text"].as_str().unwrap();
        let want: Vec<f64> = c["vec"].as_array().unwrap().iter().map(|x| x.as_f64().unwrap()).collect();
        let got = enc.encode(text);
        assert_eq!(got.len(), want.len(), "len for {text:?}");
        for (i, (a, b)) in got.iter().zip(&want).enumerate() {
            let d = (*a as f64 - b).abs();
            worst = worst.max(d);
            assert!(d < 2e-6, "text {text:?} dim {i}: rust {a} python {b}");
        }
        let norm: f64 = got.iter().map(|x| (*x as f64).powi(2)).sum::<f64>().sqrt();
        let wn = c["norm"].as_f64().unwrap();
        assert!((norm - wn).abs() < 2e-6, "norm {text:?}: {norm} vs {wn}");
    }
    eprintln!("worst abs diff {worst:e} over {} cases", cases.len());
}

#[test]
fn empty_is_zero_vector_and_similar_texts_are_close() {
    let e = HashEncoder::default();
    assert!(e.encode("").iter().all(|x| *x == 0.0));
    let a = e.encode("memory graph claims");
    assert!(cosine(&a, &e.encode("memory graph claim")) > cosine(&a, &e.encode("completely different words")));
}

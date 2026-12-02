//! smallH persona selector: loads the persona catalogue and picks the best profiles (or a
//! complementary team) for a use case. Deterministic: same inputs, same output.

pub mod dichte;
pub mod lader;
pub mod stats;
pub mod text;
pub mod types;
pub mod waehler;

pub use dichte::Vektoren;
pub use lader::laden;
pub use stats::Stats;
pub use types::{Aufgabe, Fehler, Profil, Quelle, Treffer};
pub use waehler::Waehler;

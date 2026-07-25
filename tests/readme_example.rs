//! The README's library example, compiled so it cannot rot.
//!
//! Doc examples on `lib.rs` are checked by `cargo test --doc`; this one lives
//! in the README, which nothing else would notice going stale.

#[test]
fn readme_library_example_compiles() {
    fn example() -> Result<(), Box<dyn std::error::Error>> {
        use scs_tool::sii::{self, bsii};

        let raw = std::fs::read("game.sii")?;
        let binary = sii::decode(&raw, /* keep_binary */ true)?;
        let units = bsii::parse(&binary)?;
        for block in units.blocks_named("delivery_log_entry") {
            for (field, value) in units.fields(block).into_iter().flatten() {
                println!("{}: {value:?}", field.name);
            }
        }
        Ok(())
    }
    // Only the types matter here; there is no game.sii to read.
    let _ = example;
}

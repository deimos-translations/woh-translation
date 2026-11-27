//! Upgrading from a version that translated the English language files in place.

use std::fs;
use tempfile::TempDir;
use woh_patcher_core::{Entry, Manifest, Pack, install, sha256_bytes};

#[test]
fn old_translation_over_english_is_undone_but_updated_files_are_kept() {
    let text = "перевод|".as_bytes();
    let manifest = Manifest {
        version: "t".into(),
        files: vec![Entry {
            path: "language/rusLanguage/woh_ui.jn".into(),
            input_sha256: None,
            output_sha256: sha256_bytes(text),
            blob_len: text.len() as u64,
        }],
    };
    let pack = Pack::decode(&Pack::encode(&manifest, &[text]).unwrap()).unwrap();

    let game = TempDir::new().unwrap();
    let english = game.path().join("language/engLanguage");
    fs::create_dir_all(&english).unwrap();
    let write = |name: &str, data: &str| fs::write(english.join(name), data).unwrap();
    let read = |name: &str| fs::read_to_string(english.join(name)).unwrap();
    write("woh_ui.jn", "Привет|KANA");
    write("woh_ui.jn.orig", "Hello|KANA");
    write("woh_go.jn", "New from a game update|KANA");
    write("woh_go.jn.orig", "Stale|KANA");

    install(&pack, game.path(), &mut |_| {}).unwrap();

    assert_eq!(read("woh_ui.jn"), "Hello|KANA");
    assert!(!english.join("woh_ui.jn.orig").exists());
    assert_eq!(read("woh_go.jn"), "New from a game update|KANA");
    assert_eq!(
        fs::read(game.path().join("language/rusLanguage/woh_ui.jn")).unwrap(),
        text
    );
}

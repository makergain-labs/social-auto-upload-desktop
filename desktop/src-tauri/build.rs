use std::{fs, path::Path};

fn main() {
    println!("cargo:rerun-if-changed=icons");
    if let Ok(entries) = fs::read_dir(Path::new("icons")) {
        let mut paths: Vec<_> = entries
            .flatten()
            .map(|entry| entry.path())
            .filter(|path| path.is_file())
            .collect();
        paths.sort();
        for path in paths {
            println!("cargo:rerun-if-changed={}", path.display());
        }
    }
    tauri_build::build()
}

use std::{fs, path::Path};

fn watch_dir(dir: &Path) {
    println!("cargo:rerun-if-changed={}", dir.display());
    if let Ok(entries) = fs::read_dir(dir) {
        let mut paths: Vec<_> = entries.flatten().map(|entry| entry.path()).collect();
        paths.sort();
        for path in paths {
            if path.is_dir() {
                watch_dir(&path);
            } else {
                println!("cargo:rerun-if-changed={}", path.display());
            }
        }
    }
}

fn main() {
    watch_dir(Path::new("icons"));
    let dist_dir = Path::new("../dist");
    if dist_dir.exists() {
        watch_dir(dist_dir);
    } else {
        println!("cargo:rerun-if-changed={}", dist_dir.display());
    }
    tauri_build::build()
}

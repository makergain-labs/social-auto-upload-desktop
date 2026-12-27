#!/usr/bin/env python3
"""Build and trim an embedded python-build-standalone runtime for Tauri bundling.

Supports:
  - macos-arm64   (aarch64-apple-darwin)
  - macos-x86_64  (x86_64-apple-darwin)
  - windows-x64   (x86_64-pc-windows-msvc)
"""

from __future__ import annotations

import argparse
import os
import shutil
import subprocess
import sys
import tarfile
import urllib.request
from pathlib import Path

PYTHON_STANDALONE_RELEASE = "20241206"
PYTHON_VERSION = "3.11.11"

TARGET_TRIPLES: dict[str, str] = {
    "macos-arm64": "aarch64-apple-darwin",
    "macos-x86_64": "x86_64-apple-darwin",
    "windows-x64": "x86_64-pc-windows-msvc",
}

PRUNE_DIR_NAMES = frozenset(
    {
        "test",
        "tests",
        "tkinter",
        "idlelib",
        "ensurepip",
        "turtledemo",
        "lib2to3",
        "__pycache__",
        "pydoc_data",
    }
)
PRUNE_FILE_SUFFIXES = (".pyc", ".pyo", ".a")


def release_url(target: str) -> str:
    triple = TARGET_TRIPLES[target]
    filename = f"cpython-{PYTHON_VERSION}+{PYTHON_STANDALONE_RELEASE}-{triple}-install_only_stripped.tar.gz"
    return (
        f"https://github.com/indygreg/python-build-standalone/releases/download/"
        f"{PYTHON_STANDALONE_RELEASE}/{filename}"
    )


def trim_python_tree(root: Path) -> dict[str, int]:
    """Strip dev/GUI/test bloat from an embedded Python directory tree."""
    removed_dirs = 0
    removed_files = 0
    reclaimed_bytes = 0

    for current_root, dirs, files in os.walk(root, topdown=True):
        cur = Path(current_root)
        # Preserve patchright/driver and vendored upstream engine assets intact,
        # except removing any cached Chromium browser bundle under .local-browsers.
        if ("patchright" in cur.parts and "driver" in cur.parts) or (
            "vendor" in cur.parts and "upstream_sau" in cur.parts
        ):
            if cur.name == "driver" and "patchright" in cur.parts:
                local_browsers = cur / "package" / ".local-browsers"
                if local_browsers.is_dir():
                    for sub in local_browsers.rglob("*"):
                        if sub.is_file() and not sub.is_symlink():
                            try:
                                reclaimed_bytes += sub.stat().st_size
                            except OSError:
                                pass
                    shutil.rmtree(local_browsers, ignore_errors=True)
                    removed_dirs += 1
            dirs[:] = []
            continue
        # Prune bloat directories in-place so os.walk skips descending into them.
        kept_dirs: list[str] = []
        for dirname in dirs:
            if dirname == "driver" and "patchright" in cur.parts:
                kept_dirs.append(dirname)
                continue
            if dirname == "upstream_sau" and "vendor" in cur.parts:
                kept_dirs.append(dirname)
                continue
            if dirname in PRUNE_DIR_NAMES:
                target_dir = cur / dirname
                for sub in target_dir.rglob("*"):
                    if sub.is_file() and not sub.is_symlink():
                        try:
                            reclaimed_bytes += sub.stat().st_size
                        except OSError:
                            pass
                shutil.rmtree(target_dir, ignore_errors=True)
                removed_dirs += 1
            else:
                kept_dirs.append(dirname)
        dirs[:] = kept_dirs

        for filename in files:
            if filename.endswith(PRUNE_FILE_SUFFIXES):
                file_path = cur / filename
                try:
                    if not file_path.is_symlink():
                        reclaimed_bytes += file_path.stat().st_size
                    file_path.unlink(missing_ok=True)
                    removed_files += 1
                except OSError:
                    pass

    total_bytes = sum(
        p.stat().st_size for p in root.rglob("*") if p.is_file() and not p.is_symlink()
    )
    return {
        "removed_dirs": removed_dirs,
        "removed_files": removed_files,
        "reclaimed_bytes": reclaimed_bytes,
        "remaining_bytes": total_bytes,
    }


def _embedded_python_exe(runtime_dir: Path, target: str) -> Path:
    if target.startswith("windows"):
        return runtime_dir / "python.exe"
    return runtime_dir / "bin" / "python3"


def safe_extract_tar(tar_path: Path, dest_dir: Path) -> None:
    """Safely extract a tar archive rejecting path traversal and unsafe links (PR #330)."""
    dest_resolved = dest_dir.resolve()
    dest_dir.mkdir(parents=True, exist_ok=True)
    with tarfile.open(tar_path, "r:*") as tf:
        members = tf.getmembers()
        for member in members:
            name = member.name
            if not name or name.startswith("/") or "\\" in name:
                raise ValueError(f"Unsafe tar member path rejected: {name}")
            target = (dest_resolved / name).resolve()
            if target != dest_resolved and dest_resolved not in target.parents:
                raise ValueError(f"Tar member escapes destination directory: {name}")
            if member.isdev() or member.isfifo():
                raise ValueError(f"Unsupported special tar member rejected: {name}")
            if member.issym() or member.islnk():
                link_raw = member.linkname
                if link_raw.startswith("/"):
                    raise ValueError(f"Absolute symlink/hardlink target rejected: {name} -> {link_raw}")
                link_base = dest_resolved if member.islnk() else target.parent
                link_target = (link_base / link_raw).resolve()
                if link_target != dest_resolved and dest_resolved not in link_target.parents:
                    raise ValueError(
                        f"Symlink/hardlink escapes destination directory: {name} -> {link_raw}"
                    )
        tf.extractall(dest_resolved, members=members)


def build_embedded_python(
    *,
    target: str,
    output_dir: Path,
    backend_dir: Path,
    archive_path: Path | None = None,
    install_backend: bool = True,
    include_engine: bool = True,
    manifest_path: Path | None = None,
) -> dict[str, int]:
    if target not in TARGET_TRIPLES:
        raise ValueError(f"Unsupported target '{target}'. Expected one of {sorted(TARGET_TRIPLES)}")

    work_dir = output_dir.parent / f".work-{target}"
    if work_dir.exists():
        shutil.rmtree(work_dir)
    work_dir.mkdir(parents=True, exist_ok=True)

    tarball = archive_path
    if tarball is None:
        tarball = work_dir / "python-standalone.tar.gz"
        url = release_url(target)
        print(f"[embedded-python] downloading {url}")
        urllib.request.urlretrieve(url, tarball)

    extract_dir = work_dir / "extracted"
    extract_dir.mkdir(parents=True, exist_ok=True)
    safe_extract_tar(tarball, extract_dir)

    src_root = extract_dir / "python"
    if not src_root.is_dir():
        raise RuntimeError(f"Unexpected archive layout: missing {src_root}")

    if output_dir.exists():
        shutil.rmtree(output_dir)
    shutil.move(str(src_root), str(output_dir))

    if install_backend:
        py_exe = _embedded_python_exe(output_dir, target)
        if not py_exe.is_file():
            raise RuntimeError(f"Embedded Python executable not found: {py_exe}")
        install_spec = f"{backend_dir}[engine]" if include_engine else str(backend_dir)
        print(f"[embedded-python] installing {install_spec} into {py_exe}")
        env = {**os.environ, "PYTHONNOUSERSITE": "1"}
        # Installs patchright Python/Node driver only; never downloads Chromium.
        subprocess.run(
            [str(py_exe), "-m", "pip", "install", "--no-compile", install_spec],
            check=True,
            env=env,
        )

    resolved_manifest = (
        manifest_path
        if manifest_path is not None
        else backend_dir.resolve().parent / "engine-manifest.json"
    )
    if resolved_manifest.is_file():
        shutil.copy2(resolved_manifest, output_dir / "engine-manifest.json")

    stats = trim_python_tree(output_dir)
    if install_backend:
        # The app never writes bytecode into its own folder, so without this every start
        # compiles thousands of files again. "unchecked-hash" also skips reading the sources.
        subprocess.run(
            [
                str(_embedded_python_exe(output_dir, target)),
                *("-m", "compileall", "-q", "-j", "0"),
                *("--invalidation-mode", "unchecked-hash", str(output_dir)),
            ],
            check=False,  # a few vendored templates are not valid Python
        )
    shutil.rmtree(work_dir, ignore_errors=True)
    mb = stats["remaining_bytes"] / (1024 * 1024)
    print(
        f"[embedded-python] ready at {output_dir} ({mb:.1f} MB, "
        f"removed {stats['removed_dirs']} dirs / {stats['removed_files']} files)"
    )
    return stats


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--target", required=True, choices=sorted(TARGET_TRIPLES))
    parser.add_argument(
        "--output",
        type=Path,
        default=Path("desktop/src-tauri/resources/embedded-python"),
    )
    parser.add_argument("--backend", type=Path, default=Path("backend"))
    parser.add_argument("--archive", type=Path, default=None, help="Pre-downloaded tarball path")
    parser.add_argument("--skip-backend", action="store_true")
    parser.add_argument(
        "--no-engine",
        action="store_true",
        help="Skip installing the optional [engine] (patchright driver) extra",
    )
    parser.add_argument(
        "--manifest",
        type=Path,
        default=None,
        help="Path to engine-manifest.json to copy into embedded-python root",
    )
    args = parser.parse_args(argv)

    build_embedded_python(
        target=args.target,
        output_dir=args.output,
        backend_dir=args.backend,
        archive_path=args.archive,
        install_backend=not args.skip_backend,
        include_engine=not args.no_engine,
        manifest_path=args.manifest,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

"""Contract test ensuring desktop/src/lib/api/generated.ts matches FastAPI OpenAPI schema."""

from __future__ import annotations

import importlib.util
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]


def test_openapi_generated_types_in_sync() -> None:
    script = REPO_ROOT / "scripts" / "generate_openapi_types.py"
    spec = importlib.util.spec_from_file_location("generate_openapi_types", script)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)

    out_path: Path = mod.OUTPUT_PATH
    assert out_path.is_file(), "Missing desktop/src/lib/api/generated.ts"
    expected = mod.render_typescript(mod.build_openapi_doc())
    actual = out_path.read_text(encoding="utf-8")
    assert actual == expected, (
        "OpenAPI schema drifted from desktop/src/lib/api/generated.ts. "
        "Run: uv run --directory backend python ../scripts/generate_openapi_types.py --write"
    )

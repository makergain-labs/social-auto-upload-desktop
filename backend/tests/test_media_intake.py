from __future__ import annotations

import hashlib
import os
import stat
from pathlib import Path

from fastapi.testclient import TestClient

from sadou.app import create_app
from sadou.config import Settings
from sadou.security import generate_token


def test_media_intake_inspect_and_cors_header(tmp_path: Path) -> None:
    settings = Settings(home_dir=tmp_path / "sau", port=17865)
    token = generate_token()
    app = create_app(settings, token=token, bound_port=17865)
    headers = {"Authorization": f"Bearer {token}"}

    with TestClient(app, base_url="http://127.0.0.1:17865") as client:
        # CORS preflight allows X-File-Name
        pre = client.options("/api/v1/media/intake", headers={"Origin": "tauri://localhost"})
        assert pre.status_code == 204
        assert "X-File-Name" in pre.headers.get("access-control-allow-headers", "")

        # Streamed intake sanitizes traversal name and enforces 0600
        video_bytes = b"fake-mp4-stream-payload-123456"
        expected_sha = hashlib.sha256(video_bytes).hexdigest()
        r = client.post(
            "/api/v1/media/intake",
            headers={**headers, "X-File-Name": "..%2Fevil%20demo.mp4"},
            content=video_bytes,
        )
        assert r.status_code == 200
        data = r.json()
        assert data["kind"] == "video"
        assert data["sha256"] == expected_sha
        assert data["size_bytes"] == len(video_bytes)
        assert ".." not in data["filename"]
        stored = Path(data["path"])
        assert stored.is_file()
        assert stored.parent == settings.media_dir.resolve()
        if os.name != "nt":
            assert stat.S_IMODE(stored.stat().st_mode) == 0o600

        # Empty upload rejected
        r_empty = client.post(
            "/api/v1/media/intake",
            headers={**headers, "X-File-Name": "empty.mp4"},
            content=b"",
        )
        assert r_empty.status_code == 400

        # Zero-copy local inspect
        img = tmp_path / "cover.png"
        img_bytes = b"\x89PNG\r\n\x1a\ncoverdata"
        img.write_bytes(img_bytes)
        insp = client.post(
            "/api/v1/media/inspect",
            headers=headers,
            json={"path": str(img)},
        )
        assert insp.status_code == 200
        assert insp.json()["kind"] == "image"
        assert insp.json()["sha256"] == hashlib.sha256(img_bytes).hexdigest()

        # Missing file rejected
        missing = client.post(
            "/api/v1/media/inspect",
            headers=headers,
            json={"path": str(tmp_path / "nope.mp4")},
        )
        assert missing.status_code == 400

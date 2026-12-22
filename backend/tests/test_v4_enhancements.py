"""Tests for V4 enhancements: xlsx/csv parsing, multi-ratio covers, draft versions, identity verification, and job evidence."""

from __future__ import annotations

import io
import json
import shutil
import subprocess
import zipfile
from pathlib import Path
from urllib.parse import quote

from fastapi.testclient import TestClient

from sau_desktop.app import create_app
from sau_desktop.config import Settings
from sau_desktop.security import generate_token
from sau_desktop.service import ControlPlaneService


def _build_minimal_xlsx(rows: list[list[str]]) -> bytes:
    """Create a minimal valid .xlsx archive using stdlib XML + zipfile."""
    shared_strings: list[str] = []
    str_to_idx: dict[str, int] = {}

    def _intern(s: str) -> int:
        if s not in str_to_idx:
            str_to_idx[s] = len(shared_strings)
            shared_strings.append(s)
        return str_to_idx[s]

    sheet_rows_xml: list[str] = []
    for r_idx, row in enumerate(rows, start=1):
        cells_xml: list[str] = []
        for c_idx, val in enumerate(row):
            col_letter = chr(ord("A") + c_idx)
            s_idx = _intern(val)
            cells_xml.append(f'<c r="{col_letter}{r_idx}" t="s"><v>{s_idx}</v></c>')
        sheet_rows_xml.append(f'<row r="{r_idx}">{"".join(cells_xml)}</row>')

    si_xml = "".join(f"<si><t>{s}</t></si>" for s in shared_strings)
    shared_xml = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        f'<sst xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" count="{len(shared_strings)}" uniqueCount="{len(shared_strings)}">'
        f"{si_xml}</sst>"
    )
    sheet_xml = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
        f'<sheetData>{"".join(sheet_rows_xml)}</sheetData>'
        "</worksheet>"
    )
    content_types = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
        '<Default Extension="xml" ContentType="application/xml"/>'
        '<Override PartName="/xl/worksheets/sheet1.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>'
        '<Override PartName="/xl/sharedStrings.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sharedStrings+xml"/>'
        "</Types>"
    )
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("[Content_Types].xml", content_types)
        zf.writestr("xl/sharedStrings.xml", shared_xml)
        zf.writestr("xl/worksheets/sheet1.xml", sheet_xml)
    return buf.getvalue()


def test_spreadsheet_parser_csv_and_xlsx(tmp_path: Path) -> None:
    settings = Settings(home_dir=tmp_path / "sau", port=17920)
    token = generate_token()
    app = create_app(settings, token=token, bound_port=17920)
    auth = {"Authorization": f"Bearer {token}"}

    with TestClient(app, base_url="http://127.0.0.1:17920") as client:
        xlsx_bytes = _build_minimal_xlsx(
            [
                ["video_path", "title", "group_name"],
                ["/tmp/a.mp4", "第一期视频", "主号组"],
                ["/tmp/b.mp4", "第二期视频", "副号组"],
            ]
        )
        res = client.post(
            "/api/v1/batch/parse-spreadsheet",
            headers={
                **auth,
                "X-File-Name": quote("发布计划.xlsx"),
                "Content-Type": "application/octet-stream",
            },
            content=xlsx_bytes,
        )
        assert res.status_code == 200, res.text
        data = res.json()
        assert data["headers"] == ["video_path", "title", "group_name"]
        assert data["row_count"] == 2
        assert "第一期视频" in data["csv_text"]
        assert "第二期视频" in data["csv_text"]

        csv_bytes = "video_path,title\n/tmp/c.mp4,中文CSV标题\n".encode("utf-8-sig")
        res_csv = client.post(
            "/api/v1/batch/parse-spreadsheet",
            headers={
                **auth,
                "X-File-Name": "plan.csv",
                "Content-Type": "application/octet-stream",
            },
            content=csv_bytes,
        )
        assert res_csv.status_code == 200, res_csv.text
        csv_data = res_csv.json()
        assert csv_data["row_count"] == 1
        assert "中文CSV标题" in csv_data["csv_text"]


def test_extract_multi_ratio_covers(tmp_path: Path) -> None:
    settings = Settings(home_dir=tmp_path / "sau", port=17921)
    token = generate_token()
    app = create_app(settings, token=token, bound_port=17921)
    auth = {"Authorization": f"Bearer {token}"}

    ffmpeg_bin = shutil.which("ffmpeg")
    video = tmp_path / "sample.mp4"
    if ffmpeg_bin:
        subprocess.run(
            [
                ffmpeg_bin,
                "-y",
                "-v",
                "error",
                "-f",
                "lavfi",
                "-i",
                "color=c=blue:s=640x360:d=1",
                "-pix_fmt",
                "yuv420p",
                str(video),
            ],
            check=True,
            timeout=20,
        )
    else:
        video.write_bytes(b"fake")

    with TestClient(app, base_url="http://127.0.0.1:17921") as client:
        res = client.post(
            "/api/v1/media/extract-covers",
            headers=auth,
            json={"video_path": str(video), "at": 0.2, "ratios": ["16:9", "4:3", "3:4"]},
        )
        if not ffmpeg_bin:
            assert res.status_code in (400, 404)
            return
        assert res.status_code == 200, res.text
        covers = res.json()["covers"]
        assert set(covers.keys()) == {"16:9", "4:3", "3:4"}
        for ratio, info in covers.items():
            p = Path(info["path"])
            assert p.is_file(), f"Missing generated cover for {ratio}"
            assert p.is_relative_to(settings.media_dir.resolve())
            assert p.name.startswith("autocover_")


def test_draft_versions_and_restore(tmp_path: Path) -> None:
    settings = Settings(home_dir=tmp_path / "sau", port=17922)
    token = generate_token()
    app = create_app(settings, token=token, bound_port=17922)
    auth = {"Authorization": f"Bearer {token}"}

    with TestClient(app, base_url="http://127.0.0.1:17922") as client:
        created = client.post(
            "/api/v1/drafts",
            headers=auth,
            json={"title": "初稿V1", "content_type": "article", "data": {"articleBody": "第一版正文"}},
        )
        assert created.status_code == 201
        draft_id = created.json()["id"]

        u1 = client.put(
            f"/api/v1/drafts/{draft_id}",
            headers=auth,
            json={"title": "修改V2", "content_type": "article", "data": {"articleBody": "第二版正文内容"}},
        )
        assert u1.status_code == 200
        u2 = client.put(
            f"/api/v1/drafts/{draft_id}",
            headers=auth,
            json={"title": "定稿V3", "content_type": "article", "data": {"articleBody": "第三版最终正文"}},
        )
        assert u2.status_code == 200

        vers_res = client.get(f"/api/v1/drafts/{draft_id}/versions", headers=auth)
        assert vers_res.status_code == 200
        vers = vers_res.json()
        assert len(vers) == 2
        assert vers[0]["title"] == "修改V2"
        assert vers[1]["title"] == "初稿V1"

        v1_id = vers[1]["id"]
        restored = client.post(f"/api/v1/drafts/{draft_id}/versions/{v1_id}/restore", headers=auth)
        assert restored.status_code == 200
        assert restored.json()["title"] == "初稿V1"
        assert restored.json()["data"]["articleBody"] == "第一版正文"

        vers_after = client.get(f"/api/v1/drafts/{draft_id}/versions", headers=auth).json()
        assert vers_after[0]["reason"] == "before_restore"
        assert vers_after[0]["title"] == "定稿V3"


def test_account_identity_extraction_and_duplicate_uid_warning(tmp_path: Path) -> None:
    settings = Settings(home_dir=tmp_path / "sau", port=17923)
    token = generate_token()
    app = create_app(settings, token=token, bound_port=17923)
    auth = {"Authorization": f"Bearer {token}"}

    with TestClient(app, base_url="http://127.0.0.1:17923") as client:
        a1 = client.post(
            "/api/v1/accounts",
            headers=auth,
            json={"platform": "bilibili", "display_name": "B站主号"},
        ).json()
        a2 = client.post(
            "/api/v1/accounts",
            headers=auth,
            json={"platform": "bilibili", "display_name": "B站小号"},
        ).json()

        p1 = Path(a1["profile_dir"])
        p1.mkdir(parents=True, exist_ok=True)
        bili_json = json.dumps({"cookie_info": {"cookies": [{"name": "DedeUserID", "value": "99887766"}]}})
        (p1 / "biliup_cookies.json").write_text(bili_json, encoding="utf-8")
        import hashlib

        bili_sha = hashlib.sha256(bili_json.encode("utf-8")).hexdigest()
        (p1 / ".sau_verified_identity.json").write_text(
            json.dumps(
                {
                    "platform": "bilibili",
                    "platform_uid": "99887766",
                    "platform_nickname": "明哥开源号",
                    "storage_state_sha256": bili_sha,
                },
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )

        v1 = client.post(f"/api/v1/accounts/{a1['id']}/verify-identity", headers=auth)
        assert v1.status_code == 200, v1.text
        body1 = v1.json()
        assert body1["account"]["platform_uid"] == "99887766"
        assert body1["account"]["platform_nickname"] == "明哥开源号"
        assert body1["account"]["duplicate_uid_account_names"] == []

        # Second account shares exact same UID -> duplicate warning triggers
        v2 = client.post(
            f"/api/v1/accounts/{a2['id']}/verify-identity",
            headers=auth,
            json={"platform_uid": "99887766", "platform_nickname": "明哥开源号"},
        )
        assert v2.status_code == 200
        assert "B站主号" in v2.json()["account"]["duplicate_uid_account_names"]


def test_verify_status_inference_and_job_evidence_upload(tmp_path: Path) -> None:
    video = tmp_path / "ev.mp4"
    video.write_bytes(b"mp4")
    settings = Settings(home_dir=tmp_path / "sau", port=17924)
    token = generate_token()
    app = create_app(settings, token=token, bound_port=17924)
    auth = {"Authorization": f"Bearer {token}"}

    with TestClient(app, base_url="http://127.0.0.1:17924") as client:
        acc = client.post(
            "/api/v1/accounts",
            headers=auth,
            json={"platform": "douyin", "display_name": "抖音证据号"},
        ).json()
        svc: ControlPlaneService = app.state.service
        batch = svc.create_batch_with_jobs(
            title_hint="证据测试",
            video_path=str(video),
            video_sha256="sha_ev_001",
            jobs_spec=[{"account_id": acc["id"], "payload": {"title": "证据测试", "dry_run": False}}],
        )
        jid = batch["jobs"][0]["id"]

        # Under review inference
        j_rev = svc.apply_verify_result(jid, ok=True, message="平台正在审核中，请稍后刷新")
        assert j_rev["payload"]["verification_status"] == "under_review"

        # Confirmed inference
        j_ok = svc.apply_verify_result(jid, ok=True, work_url="https://example.com/v/1", message="作品已上线公开")
        assert j_ok["payload"]["verification_status"] == "confirmed"
        assert j_ok["work_url"] == "https://example.com/v/1"

        # JSON evidence update
        r_json = client.post(
            f"/api/v1/jobs/{jid}/evidence",
            headers=auth,
            json={"verification_status": "under_review", "note": "人工复核中"},
        )
        assert r_json.status_code == 200
        assert r_json.json()["payload"]["verification_status"] == "under_review"
        assert r_json.json()["payload"]["verify_message"] == "人工复核中"

        # Raw PNG upload evidence
        png_stub = b"\x89PNG\r\n\x1a\n" + b"\x00" * 32
        r_img = client.post(
            f"/api/v1/jobs/{jid}/evidence?verification_status=confirmed&note=已截图存证",
            headers={
                **auth,
                "X-File-Name": "receipt_shot.png",
                "Content-Type": "application/octet-stream",
            },
            content=png_stub,
        )
        assert r_img.status_code == 200, r_img.text
        assert r_img.json()["payload"]["verification_status"] == "confirmed"

        ev_list = client.get(f"/api/v1/jobs/{jid}/evidence", headers=auth)
        assert ev_list.status_code == 200
        items = ev_list.json()
        assert len(items) == 1
        assert items[0]["label"] == "receipt_shot.png"
        assert items[0]["exists"] is True

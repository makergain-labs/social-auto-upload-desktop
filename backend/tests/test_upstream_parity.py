from __future__ import annotations

import json
import stat
from pathlib import Path

from fastapi.testclient import TestClient

from sau_desktop.adapters.sau_adapter import SauAdapter
from sau_desktop.app import create_app
from sau_desktop.config import Settings
from sau_desktop.policies import PLATFORM_POLICIES
from sau_desktop.protocol import RunnerRequest
from sau_desktop.sau_runner import PLATFORM_LOGIN_URLS, execute_request
from sau_desktop.security import generate_token
from sau_desktop.upstream_bridge import build_upstream_command

EXPECTED_21 = {
    "douyin",
    "tencent",
    "bilibili",
    "kuaishou",
    "baijiahao",
    "toutiao",
    "wechat",
    "weibo",
    "dayu",
    "zhihu",
    "alipay",
    "hupu",
    "xueqiu",
    "xiaohongshu",
    "youtube",
    "tiktok",
    "instagram",
    "facebook",
    "facebook-page",
    "x",
    "threads",
}


def test_all_21_platforms_aligned_across_registries() -> None:
    manifest_path = Path(__file__).resolve().parents[2] / "engine-manifest.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))

    assert set(PLATFORM_POLICIES.keys()) == EXPECTED_21
    assert set(manifest["platforms"].keys()) == EXPECTED_21
    assert set(SauAdapter.supported_platforms) == EXPECTED_21
    assert set(PLATFORM_LOGIN_URLS.keys()) == EXPECTED_21


def test_upstream_bridge_command_building_and_asset_staging(tmp_path: Path) -> None:
    img = tmp_path / "diagram.png"
    img.write_bytes(b"pngdata")
    work_dir = tmp_path / "stage"

    # Article with inline asset rewriting (Dayu supports --theme, --author, --cover-indices)
    req_art = RunnerRequest(
        action="publish_article",
        content_type="article",
        platform="dayu",
        account_id="acc_dayu",
        profile_dir=str(tmp_path / "prof"),
        content_body=f"# 标题\n\n![图]({img})",
        article_theme="grace",
        article_assets=[str(img)],
        title="大鱼号文章测试标题",
        author="明哥",
        digest="摘要",
        cover_index=1,
        category="科技",
        originality="original",
        save_draft=True,
    )
    cmd, env = build_upstream_command(req_art, work_dir=work_dir, sau_bin=["sau"])
    assert cmd[:4] == ["sau", "dayu", "upload-article", "--account"]
    assert "--theme" in cmd and "grace" in cmd
    assert "--author" in cmd and "明哥" in cmd
    assert "--cover-indices" in cmd and "1" in cmd
    assert "--source" in cmd
    assert "--prepare-only" in cmd
    assert env["SAU_STORAGE_STATE"].endswith("storage_state.json")
    staged_md = (work_dir / "article.md").read_text(encoding="utf-8")
    assert "./assets/diagram.png" in staged_md
    assert (work_dir / "assets" / "diagram.png").is_file()

    # Delete permanent flag (Facebook personal supports --permanent)
    req_del = RunnerRequest(
        action="delete_work",
        platform="facebook",
        account_id="acc_fb",
        profile_dir=str(tmp_path / "prof"),
        work_url="https://facebook.com/post/123",
        description="核验正文",
        channel_name="1000012345",
        permanent=True,
    )
    del_cmd, _ = build_upstream_command(req_del, work_dir=work_dir, sau_bin=["sau"])
    assert del_cmd[:3] == ["sau", "facebook", "delete"]
    assert "--post-url" in del_cmd and "--permanent" in del_cmd


def test_live_bridge_mock_executable_and_receipt_extraction(
    tmp_path: Path, monkeypatch, capsys
) -> None:
    mock_sau = tmp_path / "mock_sau.py"
    mock_sau.write_text(
        "import sys\n"
        "print('uploading...', flush=True)\n"
        "print('published: https://zhuanlan.zhihu.com/p/999888', flush=True)\n",
        encoding="utf-8",
    )
    mock_sau.chmod(mock_sau.stat().st_mode | stat.S_IXUSR)
    monkeypatch.setenv("SAU_UPSTREAM_BIN", str(mock_sau))

    prof = tmp_path / "prof"
    prof.mkdir()
    video = tmp_path / "demo.mp4"
    video.write_bytes(b"mp4")

    rc = execute_request(
        RunnerRequest(
            action="publish_video",
            content_type="video",
            platform="zhihu",
            account_id="acc_zhihu",
            profile_dir=str(prof),
            chrome_executable="/usr/bin/true",
            video_path=str(video),
            title="桥接测试",
            dry_run=False,
        )
    )
    assert rc == 0
    out = capsys.readouterr().out
    assert "https://zhuanlan.zhihu.com/p/999888" in out
    assert '"event": "commit_point"' in out
    assert '"event": "receipt"' in out


def test_lifecycle_endpoints_verify_publish_draft_and_delete(tmp_path: Path) -> None:
    settings = Settings(home_dir=tmp_path / "sau", port=17869)
    token = generate_token()
    app = create_app(settings, token=token, bound_port=17869)
    headers = {"Authorization": f"Bearer {token}"}

    with TestClient(app, base_url="http://127.0.0.1:17869") as client:
        acc = client.post(
            "/api/v1/accounts",
            headers=headers,
            json={"platform": "dayu", "display_name": "大鱼主号"},
        ).json()
        batch = client.post(
            "/api/v1/batches",
            headers=headers,
            json={
                "content_type": "article",
                "title_hint": "大鱼号文章测试标题",
                "content_body": "# 正文\n\n内容",
                "dry_run": True,
                "jobs": [
                    {
                        "account_id": acc["id"],
                        "payload": {"title": "大鱼号文章测试标题", "dry_run": True, "save_draft": True},
                    }
                ],
            },
        ).json()
        job_id = batch["jobs"][0]["id"]

        r_ver = client.post(f"/api/v1/jobs/{job_id}/verify", headers=headers)
        assert r_ver.status_code == 200
        assert r_ver.json()["ok"] is True

        r_draft = client.post(f"/api/v1/jobs/{job_id}/publish-draft", headers=headers)
        assert r_draft.status_code == 200
        assert r_draft.json()["ok"] is True

        r_del = client.post(
            f"/api/v1/jobs/{job_id}/delete-work",
            headers=headers,
            json={"permanent": False},
        )
        assert r_del.status_code == 200
        assert r_del.json()["ok"] is True
        assert "回收站" in r_del.json()["message"]

        logs = client.get(f"/api/v1/jobs/{job_id}/logs", headers=headers).json()
        assert any("线上核验" in entry["message"] for entry in logs)
        assert any("草稿发布" in entry["message"] for entry in logs)
        assert any("回收站" in entry["message"] for entry in logs)

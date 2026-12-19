from __future__ import annotations

import importlib.util
import io
import tarfile
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from sau_desktop.app import create_app
from sau_desktop.browser import ProfileLockError, acquire_profile_lock
from sau_desktop.config import Settings
from sau_desktop.policies import sanitize_tencent_short_title, validate_publish_payload
from sau_desktop.runner_helpers import (
    pick_exact_topic_suggestion,
    require_positive_auth_evidence,
    select_all_shortcut,
    should_declare_repost,
    verify_schedule_readback,
)
from sau_desktop.security import generate_token

REPO_ROOT = Path(__file__).resolve().parents[2]


def _load_packaging_mod():
    spec = importlib.util.spec_from_file_location(
        "build_embedded_python", REPO_ROOT / "packaging" / "build_embedded_python.py"
    )
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_xiaohongshu_default_auto_publish_protection_and_group_default(tmp_path: Path) -> None:
    # Default policy blocks non-dry-run live publish unless allow_high_risk=True
    blocked = validate_publish_payload("xiaohongshu", title="标题")
    assert any("默认禁止自动发布" in e for e in blocked["errors"])

    dry = validate_publish_payload("xiaohongshu", title="标题", dry_run=True)
    assert not any("默认禁止自动发布" in e for e in dry["errors"])

    unlocked = validate_publish_payload("xiaohongshu", title="标题", allow_high_risk=True)
    assert not any("默认禁止自动发布" in e for e in unlocked["errors"])

    settings = Settings(home_dir=tmp_path / "sau", port=17865)
    token = generate_token()
    app = create_app(settings, token=token, bound_port=17865)
    headers = {"Authorization": f"Bearer {token}"}
    with TestClient(app, base_url="http://127.0.0.1:17865") as client:
        # New group defaults excluded_platforms to ["xiaohongshu"]
        grp = client.post(
            "/api/v1/account-groups",
            headers=headers,
            json={"name": "DefaultSafe"},
        ).json()
        assert grp["excluded_platforms"] == ["xiaohongshu"]

        acc = client.post(
            "/api/v1/accounts",
            headers=headers,
            json={"platform": "xiaohongshu", "display_name": "XHS Main", "account_id": "acc_xhs"},
        ).json()

        # Live batch blocked with 400
        r_block = client.post(
            "/api/v1/batches",
            headers=headers,
            json={
                "title_hint": "Blocked",
                "video_path": "/tmp/v.mp4",
                "video_sha256": "sha_xhs_block",
                "jobs": [{"account_id": acc["id"], "payload": {"title": "Hi"}}],
            },
        )
        assert r_block.status_code == 400

        # dry_run allowed
        r_dry = client.post(
            "/api/v1/batches",
            headers=headers,
            json={
                "title_hint": "DryRun",
                "video_path": "/tmp/v.mp4",
                "video_sha256": "sha_xhs_dry",
                "dry_run": True,
                "jobs": [{"account_id": acc["id"], "payload": {"title": "Hi"}}],
            },
        )
        assert r_dry.status_code == 201

        # Explicit high-risk unlock allowed
        r_unlock = client.post(
            "/api/v1/batches",
            headers=headers,
            json={
                "title_hint": "Unlocked",
                "video_path": "/tmp/v.mp4",
                "video_sha256": "sha_xhs_unlock",
                "allow_high_risk_auto_publish": True,
                "jobs": [{"account_id": acc["id"], "payload": {"title": "Hi"}}],
            },
        )
        assert r_unlock.status_code == 201


def test_profile_lock_prevents_concurrent_access(tmp_path: Path) -> None:
    profile = tmp_path / "profiles" / "acc_lock"
    with acquire_profile_lock(profile):
        with pytest.raises(ProfileLockError):
            with acquire_profile_lock(profile):
                pass
    # Released cleanly after exit
    with acquire_profile_lock(profile):
        pass


def test_upstream_pr_runner_helpers() -> None:
    # PR #315: OS-specific select-all shortcut
    assert select_all_shortcut("Darwin") == "Meta+KeyA"
    assert select_all_shortcut("Windows") == "Control+KeyA"
    assert select_all_shortcut("Linux") == "Control+KeyA"

    # PR #315 / #334: Schedule read-back verification (Asia/Shanghai)
    assert verify_schedule_readback("2026-12-20T08:00:00+08:00", "2026-12-20 08:00") is True
    assert verify_schedule_readback("2026-12-20T00:00:00Z", "2026/12/20 08:00") is True
    assert verify_schedule_readback("2026-12-20T08:00:00+08:00", "2026-12-20 07:00") is False

    # PR #328: Exact topic match instead of clicking index 0
    assert pick_exact_topic_suggestion("大学生", ["大学生日常vlog", "大学生", "大学生就业"]) == 1
    assert pick_exact_topic_suggestion("#AI工具", ["ai工具推荐", "AI工具"]) == 1
    assert pick_exact_topic_suggestion("不存在", ["话题A", "话题B"]) is None

    # PR #292 / #297: Optional Tencent short title sanitization
    assert sanitize_tencent_short_title(None) is None
    assert sanitize_tencent_short_title("   ") is None
    assert sanitize_tencent_short_title("「测试标题」，精彩内容") == "“测试标题” 精彩内容"
    with pytest.raises(ValueError):
        sanitize_tencent_short_title("短")

    # PR #293: Positive backend auth evidence required
    assert require_positive_auth_evidence(
        "https://channels.weixin.qq.com/platform/post/list",
        login_url_markers=["/login", "qrconnect"],
        authenticated_signals=[False, False],
    ) is False
    assert require_positive_auth_evidence(
        "https://channels.weixin.qq.com/login",
        login_url_markers=["/login"],
        authenticated_signals=[True],
    ) is False
    assert require_positive_auth_evidence(
        "https://channels.weixin.qq.com/platform/post/list",
        login_url_markers=["/login"],
        authenticated_signals=[True],
    ) is True

    # PR #318: Repost declaration is opt-in only
    assert should_declare_repost(None) is False
    assert should_declare_repost("   ") is False
    assert should_declare_repost("https://example.com/source") is True


def test_safe_extract_tar_rejects_path_traversal(tmp_path: Path) -> None:
    mod = _load_packaging_mod()
    evil_tar = tmp_path / "evil.tar.gz"
    with tarfile.open(evil_tar, "w:gz") as tf:
        data = b"pwned"
        info = tarfile.TarInfo(name="../escape.txt")
        info.size = len(data)
        tf.addfile(info, io.BytesIO(data))

    with pytest.raises(ValueError, match="escapes destination"):
        mod.safe_extract_tar(evil_tar, tmp_path / "out")

    good_tar = tmp_path / "good.tar.gz"
    with tarfile.open(good_tar, "w:gz") as tf:
        data = b"ok"
        info = tarfile.TarInfo(name="python/bin/hello.txt")
        info.size = len(data)
        tf.addfile(info, io.BytesIO(data))

    out = tmp_path / "good_out"
    mod.safe_extract_tar(good_tar, out)
    assert (out / "python" / "bin" / "hello.txt").read_bytes() == b"ok"

from __future__ import annotations

import importlib.util
import io
import tarfile
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from sadou.app import create_app
from sadou.browser import ProfileLockError, acquire_profile_lock
from sadou.config import Settings
from sadou.policies import PLATFORM_POLICIES, sanitize_tencent_short_title, validate_publish_payload
from sadou.runner_helpers import (
    pick_exact_topic_suggestion,
    require_positive_auth_evidence,
    select_all_shortcut,
    should_declare_repost,
    verify_schedule_readback,
)
from sadou.security import generate_token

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
    assert PLATFORM_POLICIES["xiaohongshu"].selectable is False
    assert PLATFORM_POLICIES["xiaohongshu"].disabled_reason
    # Live publishing is closed for every caller; only a rehearsal is possible
    blocked = validate_publish_payload("xiaohongshu", title="标题")
    assert any("暂不支持自动投稿" in e for e in blocked["errors"])

    dry = validate_publish_payload("xiaohongshu", title="标题", dry_run=True)
    assert not any("暂不支持自动投稿" in e for e in dry["errors"])

    settings = Settings(home_dir=tmp_path / "sau", port=17865)
    token = generate_token()
    app = create_app(settings, token=token, bound_port=17865)
    headers = {"Authorization": f"Bearer {token}"}
    with TestClient(app, base_url="http://127.0.0.1:17865") as client:
        policies_resp = client.get("/api/v1/system/policies", headers=headers)
        assert policies_resp.status_code == 200
        policies_data = policies_resp.json()
        assert policies_data["xiaohongshu"]["selectable"] is False
        assert policies_data["xiaohongshu"]["disabled_reason"]
        assert policies_data["douyin"]["selectable"] is True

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

        # The old unlock flag no longer opens the platform, on the batch or on the job
        r_unlock = client.post(
            "/api/v1/batches",
            headers=headers,
            json={
                "title_hint": "Unlocked",
                "video_path": "/tmp/v.mp4",
                "video_sha256": "sha_xhs_unlock",
                "allow_high_risk_auto_publish": True,
                "jobs": [
                    {
                        "account_id": acc["id"],
                        "payload": {"title": "Hi", "allow_high_risk_auto_publish": True},
                    }
                ],
            },
        )
        assert r_unlock.status_code == 400
        assert "暂不支持自动投稿" in r_unlock.text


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


def test_tencent_short_title_no_illegal_comma_and_6char_valid(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import sys
    from sadou.upstream_bridge import VENDORED_SAU_DIR

    monkeypatch.setenv("SAU_UPSTREAM_DATA_DIR", str(tmp_path / "engine-runtime"))
    if str(VENDORED_SAU_DIR) not in sys.path:
        sys.path.insert(0, str(VENDORED_SAU_DIR))

    from uploader.tencent_uploader.main import format_str_for_short_title

    allowed = set("《》“”:+?%°")
    assert format_str_for_short_title("小猫咪啊啊啊") == "小猫咪啊啊啊"

    for raw in ("猫咪", ""):
        res = format_str_for_short_title(raw)
        assert len(res) >= 6
        assert "，" not in res
        assert all(ch.isalnum() or ch in allowed for ch in res)


def test_vendored_uploaders_use_cross_platform_select_all(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import sys
    from sadou.upstream_bridge import VENDORED_SAU_DIR

    monkeypatch.setenv("SAU_UPSTREAM_DATA_DIR", str(tmp_path / "engine-runtime"))
    if str(VENDORED_SAU_DIR) not in sys.path:
        sys.path.insert(0, str(VENDORED_SAU_DIR))

    from utils.base_social_media import select_all_shortcut as vendor_select_all

    assert vendor_select_all("darwin") == "Meta+KeyA"
    assert vendor_select_all("linux") == "Control+KeyA"
    assert vendor_select_all("win32") == "Control+KeyA"

    forbidden = (
        'keyboard.press("Control+KeyA")',
        'keyboard.press("Control+A")',
        'keyboard.press("Control+a")',
    )
    uploader_root = VENDORED_SAU_DIR / "uploader"
    for py_file in sorted(uploader_root.rglob("*.py")):
        src = py_file.read_text(encoding="utf-8", errors="replace")
        for needle in forbidden:
            assert needle not in src, f"{py_file} still contains hardcoded {needle}"


def test_schedule_readback_mismatch_and_disabled_tencent_publish_fail_before_commit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import asyncio
    import sys
    from datetime import datetime
    from sadou.upstream_bridge import VENDORED_SAU_DIR

    monkeypatch.setenv("SAU_UPSTREAM_DATA_DIR", str(tmp_path / "engine-runtime"))
    if str(VENDORED_SAU_DIR) not in sys.path:
        sys.path.insert(0, str(VENDORED_SAU_DIR))

    import uploader.douyin_uploader.main as dy_mod
    import uploader.tencent_uploader.main as tx_mod
    import utils.sau_events as sau_events
    from utils.base_social_media import select_all_shortcut as vendor_select_all

    expected_shortcut = vendor_select_all()
    target_dt = datetime(2026, 12, 22, 18, 0)

    class _FakeKeyboard:
        def __init__(self) -> None:
            self.pressed: list[str] = []
            self.typed: list[str] = []

        async def press(self, key: str) -> None:
            self.pressed.append(key)

        async def type(self, text: str) -> None:
            self.typed.append(text)

    class _FakeLocator:
        def __init__(
            self,
            *,
            value: str = "",
            btn_class: str = "",
            disabled: bool = False,
            text: str = "",
        ) -> None:
            self._value = value
            self._btn_class = btn_class
            self._disabled = disabled
            self._text = text

        @property
        def first(self) -> "_FakeLocator":
            return self

        def filter(self, **_kw) -> "_FakeLocator":
            return self

        def nth(self, _idx: int) -> "_FakeLocator":
            return self

        async def count(self) -> int:
            return 1

        async def is_visible(self) -> bool:
            return True

        async def is_disabled(self) -> bool:
            return self._disabled

        async def get_attribute(self, name: str) -> str | None:
            return self._btn_class if name == "class" else None

        async def wait_for(self, **_kw) -> None:
            return None

        async def click(self, **_kw) -> None:
            return None

        async def fill(self, _val: str) -> None:
            return None

        async def input_value(self, **_kw) -> str:
            return self._value

        async def inner_text(self) -> str:
            return self._text

        async def all(self) -> list["_FakeLocator"]:
            return []

    class _FakePage:
        def __init__(self, locators: dict[str, _FakeLocator], *, month_text: str = "12月") -> None:
            self.keyboard = _FakeKeyboard()
            self._locators = locators
            self._month_text = month_text

        def locator(self, selector: str) -> _FakeLocator:
            return self._locators.get(selector, _FakeLocator())

        def get_by_role(self, _role: str, **_kw) -> _FakeLocator:
            return self._locators.get("role_button", _FakeLocator())

        async def click(self, _selector: str) -> None:
            return None

        async def inner_text(self, _selector: str) -> str:
            return self._month_text

        async def query_selector_all(self, _selector: str) -> list[object]:
            return []

        async def evaluate(self, _js: str):
            return None

        async def wait_for_timeout(self, _ms: int) -> None:
            return None

    async def _noop_sleep(_secs: float) -> None:
        return None

    monkeypatch.setattr(dy_mod.asyncio, "sleep", _noop_sleep)
    monkeypatch.setattr(tx_mod.asyncio, "sleep", _noop_sleep)

    # 1. Douyin schedule setter uses select_all_shortcut() and raises on read-back mismatch.
    dy_page = _FakePage({'.semi-input[placeholder="日期和时间"]': _FakeLocator(value="2026-12-22 04:00")})
    dy_uploader = dy_mod.DouYinVideo("t", "/tmp/v.mp4", [], target_dt, "/tmp/s.json")
    with pytest.raises(RuntimeError, match="抖音定时发布时间设置失败"):
        asyncio.run(dy_uploader.set_schedule_time_douyin(dy_page, target_dt))
    assert expected_shortcut in dy_page.keyboard.pressed

    # 2. Tencent schedule setter uses select_all_shortcut() and raises when outer input stays wrong.
    tx_page = _FakePage(
        {
            'input[placeholder="请选择发表时间"]': _FakeLocator(value="2026-12-22 04:00"),
            'input[placeholder="请选择时间"]': _FakeLocator(value="04:00"),
        }
    )
    tx_uploader = tx_mod.TencentVideo("小猫咪啊啊啊", "/tmp/v.mp4", [], target_dt, "/tmp/s.json")
    with pytest.raises(RuntimeError, match="视频号定时发表时间校验失败"):
        asyncio.run(tx_uploader.set_schedule_time_tencent(tx_page, target_dt))
    assert expected_shortcut in tx_page.keyboard.pressed

    # 3. Tencent submit_publish refuses disabled button and emits NO commit_point.
    emitted: list[str] = []
    monkeypatch.setattr(sau_events, "emit_sau_event", lambda ev, **_kw: emitted.append(ev))
    disabled_btn = _FakeLocator(btn_class="weui-desktop-btn weui-desktop-btn_disabled", disabled=False)
    tx_disabled_page = _FakePage({"role_button": disabled_btn})
    with pytest.raises(RuntimeError, match="禁用状态"):
        asyncio.run(tx_uploader.submit_publish(tx_disabled_page))
    assert "commit_point" not in emitted

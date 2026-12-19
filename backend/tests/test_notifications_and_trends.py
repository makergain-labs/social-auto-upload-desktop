from __future__ import annotations

import json
from pathlib import Path

from fastapi.testclient import TestClient

from sau_desktop.app import create_app
from sau_desktop.config import Settings
from sau_desktop.notifier import Notifier, detect_webhook_kind
from sau_desktop.security import generate_token


def test_detect_webhook_kind_zero_ak_sk_services() -> None:
    assert detect_webhook_kind("https://open.feishu.cn/open-apis/bot/v2/hook/abc") == "feishu"
    assert detect_webhook_kind("https://open.larksuite.com/open-apis/bot/v2/hook/xyz") == "feishu"
    assert detect_webhook_kind("https://qyapi.weixin.qq.com/cgi-bin/webhook/send?key=123") == "wecom"
    assert detect_webhook_kind("https://oapi.dingtalk.com/robot/send?access_token=abc") == "dingtalk"
    assert detect_webhook_kind("https://discord.com/api/webhooks/123/token") == "discord"
    assert detect_webhook_kind("https://hooks.slack.com/services/T00/B00/XXX") == "slack"
    assert detect_webhook_kind("https://api.day.app/devicekey/") == "bark"
    assert detect_webhook_kind("https://sctapi.ftqq.com/SCT123.send") == "serverchan"
    assert detect_webhook_kind("https://example.com/custom-hook") == "generic"


def test_multi_webhook_dispatch_and_single_master_behavior(tmp_path: Path, monkeypatch) -> None:
    captured: list[tuple[str, dict]] = []

    class _FakeResp:
        status = 200

        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

    def _fake_urlopen(req, timeout=5):
        captured.append((req.full_url, json.loads(req.data.decode("utf-8"))))
        return _FakeResp()

    monkeypatch.setattr("sau_desktop.notifier.urllib.request.urlopen", _fake_urlopen)

    settings = Settings(home_dir=tmp_path / "sau", port=17870)
    token = generate_token()
    app = create_app(settings, token=token, bound_port=17870)
    headers = {"Authorization": f"Bearer {token}"}

    with TestClient(app, base_url="http://127.0.0.1:17870") as client:
        saved = client.put(
            "/api/v1/notifications/settings",
            headers=headers,
            json={
                "desktop_enabled": True,
                "webhooks": [
                    {
                        "name": "飞书运营群",
                        "url": "https://open.feishu.cn/open-apis/bot/v2/hook/bot1",
                        "kind": "auto",
                        "enabled": True,
                    },
                    {
                        "name": "飞书备份群",
                        "url": "https://open.feishu.cn/open-apis/bot/v2/hook/bot2",
                        "kind": "auto",
                        "enabled": True,
                    },
                    {
                        "name": "钉钉值班群",
                        "url": "https://oapi.dingtalk.com/robot/send?access_token=d1",
                        "kind": "auto",
                        "enabled": True,
                    },
                    {
                        "name": "企微停用群",
                        "url": "https://qyapi.weixin.qq.com/cgi-bin/webhook/send?key=w1",
                        "kind": "auto",
                        "enabled": False,
                    },
                ],
                "notify_on_complete": False,  # ignored: single toggle always notifies all events
            },
        )
        assert saved.status_code == 200
        webhooks = saved.json()["webhooks"]
        assert len(webhooks) == 4
        assert [w["kind"] for w in webhooks] == ["feishu", "feishu", "dingtalk", "wecom"]

        # Test dispatch to all enabled webhooks (3 enabled, 1 disabled)
        res = client.post("/api/v1/notifications/test", headers=headers, json={})
        assert res.status_code == 200
        data = res.json()
        assert data["webhook_sent"] is True
        assert len(data["webhook_results"]) == 3
        assert len(captured) == 3
        assert captured[0][1]["msg_type"] == "text"
        assert captured[1][1]["msg_type"] == "text"
        assert captured[2][1]["msgtype"] == "text"

        # Single-channel test (even if disabled)
        captured.clear()
        wecom_id = webhooks[3]["id"]
        single = client.post(
            "/api/v1/notifications/test",
            headers=headers,
            json={"webhook_id": wecom_id},
        )
        assert single.status_code == 200
        assert len(captured) == 1
        assert "qyapi.weixin.qq.com" in captured[0][0]


def test_analytics_trend_ranges_7d_30d_90d_365d_all(tmp_path: Path) -> None:
    settings = Settings(home_dir=tmp_path / "sau2", port=17871)
    token = generate_token()
    app = create_app(settings, token=token, bound_port=17871)
    headers = {"Authorization": f"Bearer {token}"}

    with TestClient(app, base_url="http://127.0.0.1:17871") as client:
        r7 = client.get("/api/v1/analytics/overview?range=7d", headers=headers).json()
        assert r7["trend_range"] == "7d"
        assert r7["trend_granularity"] == "day"
        assert len(r7["trend"]) == 7

        r30 = client.get("/api/v1/analytics/overview?range=30d", headers=headers).json()
        assert r30["trend_range"] == "30d"
        assert r30["trend_granularity"] == "day"
        assert len(r30["trend"]) == 30

        r90 = client.get("/api/v1/analytics/overview?range=90d", headers=headers).json()
        assert r90["trend_range"] == "90d"
        assert r90["trend_granularity"] == "week"
        assert len(r90["trend"]) == 13
        assert "~" in r90["trend"][-1]["range_label"]

        r365 = client.get("/api/v1/analytics/overview?range=365d", headers=headers).json()
        assert r365["trend_range"] == "365d"
        assert r365["trend_granularity"] == "month"
        assert len(r365["trend"]) == 12

        rall = client.get("/api/v1/analytics/overview?range=all", headers=headers).json()
        assert rall["trend_range"] == "all"
        assert len(rall["trend"]) >= 7

        # Backward compatibility with ?days=14
        r14 = client.get("/api/v1/analytics/overview?days=14", headers=headers).json()
        assert r14["trend_granularity"] == "day"
        assert len(r14["trend"]) == 14

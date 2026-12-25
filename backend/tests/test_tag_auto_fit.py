from __future__ import annotations

from pathlib import Path

from sadou.db import Database
from sadou.policies import resolve_tags_for_platform, validate_publish_payload
from sadou.service import ControlPlaneService


def test_resolve_tags_strict_and_auto_fit() -> None:
    tags = ["#AI", "效率", "AI", "工具", "创作", "自动化", "桌面端", "a" * 25]

    strict = resolve_tags_for_platform("douyin", tags, policy="strict")
    assert strict["applied"] == ["AI", "效率", "工具", "创作", "自动化", "桌面端", "a" * 25]
    assert strict["skipped"] == []
    assert strict["changed"] is False

    # Douyin max 5 tags; Bilibili max 10 tags & max 20 chars
    dy = resolve_tags_for_platform("douyin", tags, policy="auto_fit")
    assert dy["applied"] == ["AI", "效率", "工具", "创作", "自动化"]
    assert [s["reason"] for s in dy["skipped"]] == ["over_limit", "over_limit"]

    bili = resolve_tags_for_platform("bilibili", tags, policy="auto_fit")
    assert bili["applied"] == ["AI", "效率", "工具", "创作", "自动化", "桌面端"]
    assert bili["skipped"] == [{"tag": "a" * 25, "reason": "too_long", "detail": "超过 20 字"}]

    # Threads defaults to 1 topic
    th = resolve_tags_for_platform("threads", ["t1", "t2", "t3"], policy="auto_fit")
    assert th["applied"] == ["t1"]
    assert len(th["skipped"]) == 2


def test_validate_publish_payload_auto_fit_and_x_limit() -> None:
    strict_res = validate_publish_payload(
        "douyin",
        title="演示标题",
        tags=["a", "b", "c", "d", "e", "f"],
        tag_overflow_policy="strict",
        dry_run=True,
    )
    assert any("标签数量超过上限" in e for e in strict_res["errors"])

    fit_res = validate_publish_payload(
        "douyin",
        title="演示标题",
        tags=["a", "b", "c", "d", "e", "f"],
        tag_overflow_policy="auto_fit",
        dry_run=True,
    )
    assert not any("标签数量超过上限" in e for e in fit_res["errors"])
    assert any("已自动采用前 5 个标签" in w for w in fit_res["warnings"])

    # X 280-char total check still blocks when body itself is too long
    x_res = validate_publish_payload(
        "x",
        title="t",
        description="x" * 285,
        tags=["tag1"],
        tag_overflow_policy="auto_fit",
        dry_run=True,
    )
    assert any("280" in e for e in x_res["errors"])


def test_preflight_and_create_batch_auto_fit_persistence(tmp_path: Path) -> None:
    db = Database(tmp_path / "tags.db")
    db.init_schema()
    svc = ControlPlaneService(db, profiles_dir=tmp_path / "profiles")
    try:
        dy_acc = svc.create_account(platform="douyin", display_name="抖音")
        bili_acc = svc.create_account(platform="bilibili", display_name="B站")
        tags = ["t1", "t2", "t3", "t4", "t5", "t6", "t7"]

        pf = svc.validate_batch_preflight(
            title="测试标题",
            video_path=str(tmp_path / "v.mp4"),
            tags=tags,
            tag_overflow_policy="auto_fit",
            dry_run=True,
            check_file_exists=False,
            account_ids=[dy_acc["id"], bili_acc["id"]],
        )
        assert pf["ok"] is True
        by_plat = {item["platform"]: item for item in pf["accounts"]}
        assert by_plat["douyin"]["effective_tags"] == ["t1", "t2", "t3", "t4", "t5"]
        assert len(by_plat["douyin"]["skipped_tags"]) == 2
        assert by_plat["bilibili"]["effective_tags"] == tags
        assert by_plat["bilibili"]["skipped_tags"] == []

        batch = svc.create_batch_with_jobs(
            title_hint="测试标题",
            video_path=str(tmp_path / "v.mp4"),
            video_sha256="d" * 64,
            tag_overflow_policy="auto_fit",
            jobs_spec=[
                {"account_id": dy_acc["id"], "payload": {"title": "测试标题", "tags": tags, "dry_run": True}},
                {"account_id": bili_acc["id"], "payload": {"title": "测试标题", "tags": tags, "dry_run": True}},
            ],
        )
        jobs_by_plat = {j["platform"]: j["payload"] for j in batch["jobs"]}
        assert jobs_by_plat["douyin"]["tags"] == ["t1", "t2", "t3", "t4", "t5"]
        assert jobs_by_plat["douyin"]["original_tags"] == tags
        assert len(jobs_by_plat["douyin"]["tags_skipped"]) == 2
        assert jobs_by_plat["bilibili"]["tags"] == tags
        assert "original_tags" not in jobs_by_plat["bilibili"]
    finally:
        db.close()

-- Sadou Transparent Telemetry & 23-Platform Live Status Schema (Cloudflare D1 / SQLite)
-- Zero IP addresses, zero cookies, zero user/machine IDs, zero post content.

CREATE TABLE IF NOT EXISTS publish_hourly_stats (
    hour_bucket TEXT NOT NULL,
    app_version TEXT NOT NULL,
    platform TEXT NOT NULL,
    content_type TEXT NOT NULL,
    os_arch TEXT NOT NULL,
    total_count INTEGER NOT NULL DEFAULT 0,
    success_count INTEGER NOT NULL DEFAULT 0,
    failed_count INTEGER NOT NULL DEFAULT 0,
    unknown_count INTEGER NOT NULL DEFAULT 0,
    waiting_human_count INTEGER NOT NULL DEFAULT 0,
    err_user_input INTEGER NOT NULL DEFAULT 0,
    err_auth_required INTEGER NOT NULL DEFAULT 0,
    err_platform_risk INTEGER NOT NULL DEFAULT 0,
    err_engine_bug INTEGER NOT NULL DEFAULT 0,
    err_network INTEGER NOT NULL DEFAULT 0,
    total_duration_ms INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (hour_bucket, app_version, platform, content_type, os_arch)
);

CREATE INDEX IF NOT EXISTS idx_publish_hourly_hour
    ON publish_hourly_stats(hour_bucket);

CREATE INDEX IF NOT EXISTS idx_publish_hourly_platform
    ON publish_hourly_stats(platform, hour_bucket);

CREATE TABLE IF NOT EXISTS crash_groups (
    day_bucket TEXT NOT NULL,
    app_version TEXT NOT NULL,
    source TEXT NOT NULL,
    platform TEXT NOT NULL DEFAULT '',
    error_code TEXT NOT NULL DEFAULT '',
    fingerprint TEXT NOT NULL,
    summary TEXT NOT NULL,
    os_arch TEXT NOT NULL DEFAULT 'unknown',
    occurrences INTEGER NOT NULL DEFAULT 1,
    last_seen_at TEXT NOT NULL,
    PRIMARY KEY (day_bucket, app_version, source, fingerprint)
);

CREATE INDEX IF NOT EXISTS idx_crash_groups_day
    ON crash_groups(day_bucket DESC, occurrences DESC);

-- 风控情况按天汇总：只有平台、内容类型、发布方式和固定名单里的信号。
-- risk_signal = 'none' 表示正常发布，用来比较手动和自动两种方式遇到风控的比例。
CREATE TABLE IF NOT EXISTS risk_signal_daily (
    day_bucket TEXT NOT NULL,
    app_version TEXT NOT NULL,
    platform TEXT NOT NULL,
    content_type TEXT NOT NULL,
    publish_mode TEXT NOT NULL,
    risk_signal TEXT NOT NULL,
    occurrences INTEGER NOT NULL DEFAULT 1,
    PRIMARY KEY (day_bucket, app_version, platform, content_type, publish_mode, risk_signal)
);

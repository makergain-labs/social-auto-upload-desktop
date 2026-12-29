import assert from "node:assert/strict";
import test from "node:test";
import {
  describeAttention,
  describeJobDetailText,
  formatBeijingTime,
  formatBeijingTimestamp,
  humanStatusBadge,
  summarizeBatch,
  waitingKind,
} from "@/components/tasks/taskStatus";
import { readyToPublishJobs } from "@/components/tasks/ReadyToPublishBanner";
import type { PublishBatch, PublishJob } from "@/lib/api";

function makeJob(overrides: Partial<PublishJob> = {}): PublishJob {
  return {
    id: "job_test_1",
    batch_id: "batch_test_1",
    account_id: "acc_1",
    platform: "douyin",
    status: "queued",
    idempotency_key: "idem_1",
    payload: {},
    error_code: null,
    error_detail: null,
    clicked_publish: false,
    paused: false,
    work_id: null,
    work_url: null,
    lease_until: null,
    created_at: "2026-12-26T01:00:00Z",
    updated_at: "2026-12-26T02:05:33Z",
    ...overrides,
  };
}

test("formatBeijingTime omits seconds and formats midnight as 00:00", () => {
  assert.equal(formatBeijingTime("2026-12-28T01:00:45Z"), "2026/12/28 09:00");
  assert.equal(formatBeijingTime("2026-12-27T16:00:00Z"), "2026/12/28 00:00");
  assert.equal(formatBeijingTime(""), "");
  assert.equal(formatBeijingTime("not-a-date"), "not-a-date");
});

test("formatBeijingTimestamp preserves seconds for technical logs", () => {
  assert.equal(formatBeijingTimestamp("2026-12-28T01:00:45Z"), "2026/12/28 09:00:45");
  assert.equal(formatBeijingTimestamp("2026-12-27T16:00:09Z"), "2026/12/28 00:00:09");
  assert.equal(formatBeijingTimestamp(null), "");
});

test("humanStatusBadge and describeJobDetailText avoid redundant scheduled copy", () => {
  const scheduledAt = "2026-12-28T01:00:00Z"; // 2026/12/28 09:00 CST

  const platformDone = makeJob({
    status: "success",
    payload: {
      publish_mode: "scheduled",
      schedule_strategy: "platform",
      scheduled_at: scheduledAt,
      verification_status: "scheduled",
    },
  });
  assert.equal(humanStatusBadge(platformDone, scheduledAt).label, "平台已定时");
  assert.equal(
    describeJobDetailText(platformDone, { scheduled_at: scheduledAt, content_type: "video" }),
    "2026/12/28 09:00 发布",
  );

  const localQueued = makeJob({
    status: "queued",
    payload: {
      publish_mode: "scheduled",
      schedule_strategy: "local",
      scheduled_at: scheduledAt,
    },
  });
  assert.equal(humanStatusBadge(localQueued, scheduledAt).label, "本机待执行");
  assert.equal(
    describeJobDetailText(localQueued, { scheduled_at: scheduledAt, content_type: "video" }),
    "2026/12/28 09:00 填好后提醒你点发布",
  );
  const localAuto = makeJob({ ...localQueued, payload: { ...localQueued.payload, commit_mode: "auto" } });
  assert.equal(
    describeJobDetailText(localAuto, { scheduled_at: scheduledAt, content_type: "video" }),
    "2026/12/28 09:00 自动发布",
  );

  const platformQueued = makeJob({
    status: "queued",
    payload: {
      publish_mode: "scheduled",
      schedule_strategy: "platform",
      scheduled_at: scheduledAt,
    },
  });
  assert.equal(humanStatusBadge(platformQueued, scheduledAt).label, "待上传排期");
  assert.equal(
    describeJobDetailText(platformQueued, { scheduled_at: scheduledAt, content_type: "video" }),
    "计划 2026/12/28 09:00",
  );

  const pausedSched = makeJob({
    status: "queued",
    paused: true,
    payload: {
      publish_mode: "scheduled",
      schedule_strategy: "local",
      scheduled_at: scheduledAt,
    },
  });
  assert.equal(humanStatusBadge(pausedSched, scheduledAt).label, "已暂停");
  assert.equal(
    describeJobDetailText(pausedSched, { scheduled_at: scheduledAt, content_type: "video" }),
    "原定 2026/12/28 09:00",
  );

  const immediateQueued = makeJob({
    status: "queued",
    payload: { publish_mode: "automatic" },
  });
  assert.equal(humanStatusBadge(immediateQueued).label, "排队中");
  assert.equal(describeJobDetailText(immediateQueued), "等待执行");

  const immediateSuccess = makeJob({
    status: "success",
    payload: { publish_mode: "automatic" },
    updated_at: "2026-12-26T02:05:33Z", // 2026/12/26 10:05 CST
  });
  assert.equal(humanStatusBadge(immediateSuccess).label, "投稿成功");
  assert.equal(describeJobDetailText(immediateSuccess), "完成于 2026/12/26 10:05");

  const localSuccess = makeJob({
    status: "success",
    payload: {
      publish_mode: "scheduled",
      schedule_strategy: "local",
      scheduled_at: scheduledAt,
    },
  });
  assert.equal(humanStatusBadge(localSuccess, scheduledAt).label, "投稿成功");
  assert.equal(
    describeJobDetailText(localSuccess, { scheduled_at: scheduledAt, content_type: "video" }),
    "2026/12/28 09:00 本机定时发布",
  );
});

test("describeAttention names the platform and what it needs", () => {
  const failed = makeJob({ status: "failed", error_code: "engine_bug" });
  const unknown = makeJob({ id: "job_test_2", platform: "bilibili", status: "unknown" });
  const done = makeJob({ id: "job_test_3", platform: "kuaishou", status: "success" });
  assert.equal(describeAttention({ jobs: [failed, done] }), "抖音没发成功");
  assert.equal(describeAttention({ jobs: [unknown] }), "B 站不确定发没发");
  assert.equal(describeAttention({ jobs: [failed, unknown] }), "2 个账号要处理");
});

test("a batch shows the time its posts were moved to, not the original one", () => {
  const summary = (payload: Record<string, unknown>) =>
    summarizeBatch({
      id: "b",
      content_type: "video",
      scheduled_at: "2026-12-29T11:30:00Z",
      jobs: [makeJob({ payload })],
    } as unknown as PublishBatch);
  const moved = summary({ publish_mode: "scheduled", schedule_strategy: "local", scheduled_at: "2026-12-30T11:30:00Z" });
  assert.equal(moved.scheduledPreview, "2026-12-30T11:30:00Z");
  assert.equal(summary({ publish_mode: "scheduled" }).scheduledPreview, "2026-12-29T11:30:00Z");
  const sentNow = summary({ publish_mode: "automatic", scheduled_at: null });
  assert.equal(sentNow.scheduledPreview, null);
  assert.equal(sentNow.publishModeKind, "automatic");
});

test("jobs waiting for the user say what to do: publish, confirm, or pass a check", () => {
  const waiting = (reason: string) => makeJob({ status: "waiting_human", payload: { waiting: { reason } } });
  const batch = (jobs: PublishJob[]) => ({ jobs }) as unknown as PublishBatch;

  assert.equal(waitingKind(waiting("confirm_publish")), "publish");
  assert.equal(waitingKind(waiting("confirm_publish_app")), "confirm");
  assert.equal(waitingKind(waiting("sms_code")), "check");
  assert.equal(waitingKind(makeJob({ status: "running" })), null);
  assert.equal(humanStatusBadge(waiting("confirm_publish")).label, "等你发布");
  assert.equal(humanStatusBadge(waiting("sms_code")).label, "等你验证");
  assert.equal(describeAttention(batch([waiting("confirm_publish")])), "抖音等你点发布");
  assert.equal(describeAttention(batch([waiting("sms_code")])), "抖音要验证");
  assert.equal(summarizeBatch(batch([waiting("confirm_publish")])).primaryCta, "去发布");
  assert.equal(
    summarizeBatch(batch([waiting("confirm_publish"), waiting("sms_code")])).primaryCta,
    "去验证",
  );
});

test("the ready banner waits until nothing is being filled in", () => {
  const ready = makeJob({ status: "waiting_human", payload: { waiting: { reason: "confirm_publish" } } });
  const running = makeJob({ id: "job_2", status: "running" });
  assert.equal(readyToPublishJobs([{ jobs: [ready, running] }]).length, 0);
  assert.equal(readyToPublishJobs([{ jobs: [ready] }]).length, 1);
});

test("a risk signal is explained, a post the user did not send keeps its own words", () => {
  const failed = (code: string, detail: string, risk_signal?: string) =>
    makeJob({ status: "failed", error_code: code, error_detail: detail, payload: { risk_signal } } as Partial<PublishJob>);
  assert.match(describeJobDetailText(failed("platform_risk", "投稿过于频繁", "rate_limited")), /操作太频繁/);
  assert.match(describeJobDetailText(failed("platform_risk", "作品未通过审核", "content_rejected")), /作品未通过审核/);
  assert.equal(
    describeJobDetailText(failed("user_input", "窗口关闭了，没有发出去", "sms_code")),
    "窗口关闭了，没有发出去",
  );
});

// Cloudflare Workers configuration for sadou-telemetry (cf CLI).
export default {
  worker: {
    name: "sadou-telemetry",
    entrypoint: "./src/worker.js",
    compatibilityDate: "2026-12-20",
    observability: {
      enabled: true,
      headSamplingRate: 1,
      logs: { enabled: true, invocationLogs: true, persist: true },
      traces: { enabled: true, headSamplingRate: 0.2, persist: true },
    },
    env: {
      DB: {
        type: "d1",
        name: "sadou-telemetry",
        id: "b8d63995-73f4-400d-b450-916c944fa9c6",
      },
      INGEST_LIMITER: {
        type: "rate-limit",
        namespace: "20261",
        simple: { limit: 30, period: 60 },
      },
    },
    triggers: [{ type: "scheduled", schedule: "17 3 * * *" }],
    domains: ["sadou-status.makergain.com"],
  },
};

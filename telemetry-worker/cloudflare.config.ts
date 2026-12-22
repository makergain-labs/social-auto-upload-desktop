// Cloudflare Workers configuration for sadou-telemetry (cf CLI)
// Custom domain: sadou-status.makergain.com
// Docs: https://github.com/makergain-labs/social-auto-upload-desktop/tree/main/telemetry-worker

export default {
  name: "sadou-telemetry",
  main: "src/worker.js",
  compatibilityDate: "2026-12-20",
  observability: {
    enabled: true,
    headSamplingRate: 1,
    logs: {
      enabled: true,
      invocationLogs: true,
      persist: true,
    },
    traces: {
      enabled: true,
      headSamplingRate: 0.2,
      persist: true,
    },
  },
  d1Databases: [
    {
      binding: "DB",
      databaseName: "sadou-telemetry",
      databaseId: "b8d63995-73f4-400d-b450-916c944fa9c6",
    },
  ],
  ratelimits: [
    {
      name: "INGEST_LIMITER",
      namespaceId: "20261",
      simple: {
        limit: 30,
        period: 60,
      },
    },
  ],
  triggers: {
    crons: ["17 3 * * *"],
  },
  domains: ["sadou-status.makergain.com"],
};

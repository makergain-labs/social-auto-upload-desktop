// Cloudflare Workers Static Assets configuration for sadou-landing (cf CLI).
export default {
  worker: {
    name: "sadou-landing",
    compatibilityDate: "2026-12-20",
    assets: {
      htmlHandling: "auto-trailing-slash",
      notFoundHandling: "404-page",
    },
    domains: ["sadou.makergain.com"],
  },
};

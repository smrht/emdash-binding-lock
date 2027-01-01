import { bindings, defineConfig } from "cf/config";

// BROKEN FIXTURE: R2 MEDIA bucket and scheduled cron trigger were dropped during migration.
export default defineConfig({
  worker: {
    name: "acme-emdash-blog",
    compatibilityDate: "2026-12-01",
    env: {
      DB: bindings.d1({
        name: "acme-blog-prod",
        id: "11111111-2222-4333-8444-555555555555",
      }),
      SESSION: bindings.kv({
        id: "aaaaaaaabbbbbbbbccccccccdddddddd",
      }),
      IMAGES: bindings.images(),
    },
  },
});

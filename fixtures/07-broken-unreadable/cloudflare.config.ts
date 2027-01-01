import { bindings, defineConfig, triggers } from "cf/config";

// BROKEN FIXTURE: D1 ID relies on an unset environment variable (resolves to undefined).
export default defineConfig({
  worker: {
    name: "acme-emdash-blog",
    compatibilityDate: "2026-12-01",
    env: {
      DB: bindings.d1({
        name: "acme-blog-prod",
        id: process.env.UNSET_PROD_D1_ID,
      }),
      MEDIA: bindings.r2({
        name: "acme-blog-media",
      }),
      SESSION: bindings.kv({
        id: "aaaaaaaabbbbbbbbccccccccdddddddd",
      }),
      IMAGES: bindings.images(),
    },
    triggers: [
      triggers.scheduled({ schedule: "* * * * *" }),
    ],
  },
});

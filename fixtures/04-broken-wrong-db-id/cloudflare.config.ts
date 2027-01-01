import { bindings, defineConfig, triggers } from "cf/config";

// BROKEN FIXTURE: D1 database ID silently swapped to a different database.
export default defineConfig({
  worker: {
    name: "acme-emdash-blog",
    compatibilityDate: "2026-12-01",
    env: {
      DB: bindings.d1({
        name: "acme-blog-prod",
        id: "ffffffff-eeee-4ddd-8ccc-bbbbbbbbbbbb",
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

import { bindings, defineConfig, triggers } from "cf/config";
import * as entrypoint from "./src/worker.ts" with { type: "cf-worker" };

export default defineConfig({
  worker: {
    name: "acme-emdash-blog",
    entrypoint,
    compatibilityDate: "2026-12-01",
    compatibilityFlags: ["nodejs_compat"],
    env: {
      DB: bindings.d1({
        name: "acme-blog-prod",
        id: "11111111-2222-4333-8444-555555555555",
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

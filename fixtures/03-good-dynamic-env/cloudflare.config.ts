import { bindings, defineConfig, triggers } from "cf/config";
import * as entrypoint from "./src/worker.ts" with { type: "cf-worker" };

export default defineConfig(({ mode, isPreview }) => {
  const isStaging = mode === "staging" || isPreview;
  return {
    worker: {
      name: isStaging ? "acme-emdash-blog-staging" : "acme-emdash-blog",
      entrypoint,
      compatibilityDate: "2026-12-01",
      compatibilityFlags: ["nodejs_compat"],
      env: {
        DB: bindings.d1({
          name: isStaging ? "acme-blog-staging" : "acme-blog-prod",
          id: isStaging
            ? "99999999-8888-4777-8666-555555555555"
            : "11111111-2222-4333-8444-555555555555",
        }),
        MEDIA: bindings.r2({
          name: isStaging ? "acme-blog-media-staging" : "acme-blog-media",
        }),
        SESSION: bindings.kv({
          id: isStaging
            ? "11111111222222223333333344444444"
            : "aaaaaaaabbbbbbbbccccccccdddddddd",
        }),
        IMAGES: bindings.images(),
      },
      triggers: isStaging
        ? []
        : [triggers.scheduled({ schedule: "* * * * *" })],
    },
  };
});

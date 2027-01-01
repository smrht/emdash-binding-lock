import { bindings, defineConfig, triggers } from "cf/config";

// BROKEN FIXTURE: Inverted condition sends production traffic to the staging D1 database.
export default defineConfig(({ mode, isPreview }) => {
  const useProd = mode === "staging" && !isPreview;
  return {
    worker: {
      name: "acme-emdash-blog",
      compatibilityDate: "2026-12-01",
      env: {
        DB: bindings.d1({
          name: useProd ? "acme-blog-prod" : "acme-blog-staging",
          id: useProd
            ? "11111111-2222-4333-8444-555555555555"
            : "99999999-8888-4777-8666-555555555555",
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
  };
});

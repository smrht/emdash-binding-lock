#!/usr/bin/env node
/**
 * Evaluates a Cloudflare config file (cloudflare.config.ts / .mts / .mjs / .js)
 * for a given { mode, isPreview } context without deploying or calling Cloudflare APIs.
 *
 * Notice: evaluating a TypeScript/JavaScript config executes project code locally.
 * Tested with Node 22.24.0, @astrojs/cloudflare 15.0.1, cf 1.4.0, @cloudflare/config 1.0.0.
 */

import fs from "node:fs";
import path from "node:path";
import os from "node:os";
import { pathToFileURL } from "node:url";

function parseArgs(argv) {
  const opts = {
    config: "",
    mode: undefined,
    isPreview: false,
  };
  for (let i = 0; i < argv.length; i += 1) {
    const arg = argv[i];
    if (arg === "--config" && argv[i + 1]) {
      opts.config = argv[++i];
    } else if (arg === "--mode" && argv[i + 1]) {
      const val = argv[++i];
      opts.mode = val === "" || val === "undefined" ? undefined : val;
    } else if (arg === "--preview") {
      const next = argv[i + 1];
      if (next === "true" || next === "false") {
        opts.isPreview = next === "true";
        i += 1;
      } else {
        opts.isPreview = true;
      }
    }
  }
  return opts;
}

/**
 * Minimal compatible stub for `cf/config` (@cloudflare/config 1.0.0) so projects can be
 * checked even before `npm ci` runs or inside lightweight CI jobs.
 */
const CF_CONFIG_STUB_SOURCE = `
export function defineConfig(input) {
  return input;
}
export function defineWorker(input) {
  return input;
}
export function defineContainer(input) {
  return input;
}
const makeBinding = (type) => (options = {}) => ({ type, ...options });
export const bindings = {
  d1: makeBinding("d1"),
  r2: makeBinding("r2"),
  kv: makeBinding("kv"),
  images: makeBinding("images"),
  assets: () => ({ type: "assets" }),
  text: (value) => ({ type: "text", value }),
  json: (value) => ({ type: "json", value }),
  secret: () => ({ type: "secret" }),
  queue: makeBinding("queue"),
  durableObject: makeBinding("durable-object"),
  worker: makeBinding("worker"),
  ai: makeBinding("ai"),
  browser: makeBinding("browser"),
  hyperdrive: makeBinding("hyperdrive"),
  vectorize: makeBinding("vectorize"),
  workflow: makeBinding("workflow"),
  sendEmail: makeBinding("send-email"),
  versionMetadata: () => ({ type: "version-metadata" }),
};
const makeTrigger = (type) => (options = {}) => ({ type, ...options });
export const triggers = {
  fetch: makeTrigger("fetch"),
  queue: makeTrigger("queue"),
  scheduled: makeTrigger("scheduled"),
  email: makeTrigger("email"),
  connect: makeTrigger("connect"),
};
export const exports = {
  durableObject: makeTrigger("durable-object"),
  worker: makeTrigger("worker"),
  workflow: makeTrigger("workflow"),
};
`;

function rewriteConfigForSafeEval(source, stubUrl) {
  let out = source;

  // Replace `import ... from "cf/config"` or `"@cloudflare/config"` with the local stub
  // so evaluation does not require node_modules to be installed.
  out = out.replace(
    /from\s+["'](?:cf\/config|@cloudflare\/config(?:\/public)?)["']/g,
    `from ${JSON.stringify(stubUrl)}`
  );

  // Replace Cloudflare worker entrypoint imports (`with { type: "cf-worker" }`) with a plain
  // string marker so Node does not attempt to execute workerd-only Worker code.
  out = out.replace(
    /^\s*import\s+\*\s+as\s+([A-Za-z_$][\w$]*)\s+from\s+["']([^"']+)["']\s+with\s*\{\s*type\s*:\s*["']cf-worker["']\s*\}\s*;?/gm,
    (_, ident, spec) => `const ${ident} = { __cfWorkerEntrypoint: ${JSON.stringify(spec)} };`
  );
  out = out.replace(
    /^\s*import\s+([A-Za-z_$][\w$]*)\s+from\s+["']([^"']+)["']\s+with\s*\{\s*type\s*:\s*["']cf-worker["']\s*\}\s*;?/gm,
    (_, ident, spec) => `const ${ident} = { __cfWorkerEntrypoint: ${JSON.stringify(spec)} };`
  );

  return out;
}

async function resolveInput(value, ctx) {
  let current = value;
  if (typeof current === "function") {
    current = current(ctx);
  }
  current = await current;
  return current;
}

async function main() {
  const opts = parseArgs(process.argv.slice(2));
  if (!opts.config) {
    process.stdout.write(JSON.stringify({ ok: false, error: "Missing --config path" }));
    process.exit(2);
  }

  const absPath = path.resolve(opts.config);
  if (!fs.existsSync(absPath)) {
    process.stdout.write(JSON.stringify({ ok: false, error: `Config file not found: ${absPath}` }));
    process.exit(2);
  }

  const rawSource = fs.readFileSync(absPath, "utf8");
  const ext = path.extname(absPath) || ".ts";
  const tmpDir = fs.mkdtempSync(path.join(os.tmpdir(), "emdash-binding-lock-"));
  const stubFile = path.join(tmpDir, "cf-config-stub.mjs");
  const evalExt = [".ts", ".mts", ".cts", ".mjs", ".js"].includes(ext) ? ext : ".ts";
  const evalFile = path.join(tmpDir, `config${evalExt}`);

  try {
    fs.writeFileSync(stubFile, CF_CONFIG_STUB_SOURCE, "utf8");
    const rewritten = rewriteConfigForSafeEval(rawSource, pathToFileURL(stubFile).href);
    fs.writeFileSync(evalFile, rewritten, "utf8");

    const mod = await import(pathToFileURL(evalFile).href);
    const ctx = {
      mode: opts.mode,
      isPreview: Boolean(opts.isPreview),
    };

    const rawDefault = mod.default;
    if (rawDefault === undefined) {
      process.stdout.write(
        JSON.stringify({ ok: false, error: "Config file has no default export" })
      );
      process.exit(2);
    }

    const isDynamic = typeof rawDefault === "function";
    const resolved = await resolveInput(rawDefault, ctx);

    if (!resolved || typeof resolved !== "object") {
      process.stdout.write(
        JSON.stringify({ ok: false, error: "Resolved config is not an object" })
      );
      process.exit(2);
    }

    let worker = resolved.worker ?? resolved;
    const workerIsDynamic = typeof worker === "function";
    worker = await resolveInput(worker, ctx);

    if (!worker || typeof worker !== "object") {
      process.stdout.write(
        JSON.stringify({ ok: false, error: "Resolved worker config is not an object" })
      );
      process.exit(2);
    }

    // Preserve explicit undefined keys on binding objects so Python can flag them as unreadable.
    const serialized = JSON.stringify(
      {
        ok: true,
        dynamic: isDynamic || workerIsDynamic,
        context: ctx,
        worker,
      },
      (_, v) => (v === undefined ? "__EMDASH_LOCK_UNDEFINED__" : v)
    );
    process.stdout.write(serialized);
  } catch (err) {
    const message = err instanceof Error ? err.message : String(err);
    process.stdout.write(
      JSON.stringify({
        ok: false,
        error: `Failed to evaluate ${path.basename(absPath)}: ${message}`,
      })
    );
    process.exit(2);
  } finally {
    fs.rmSync(tmpDir, { recursive: true, force: true });
  }
}

main();

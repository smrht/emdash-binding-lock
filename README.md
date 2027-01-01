# EmDash Binding Lock

Lock your EmDash Cloudflare bindings (`DB` D1 database ID, `MEDIA` R2 bucket, `SESSION` KV namespace, `IMAGES`, Worker name, and `triggers.scheduled` cron rules) in a small JSON file (`binding-lock.json`) and check every config change before deploy.

Built for migrating from `wrangler.jsonc` / `wrangler.toml` to `cloudflare.config.ts` on `@astrojs/cloudflare` 15, and for catching accidental binding swaps on every deploy after that.

Interactive browser checker, sample outputs, and setup notes:
https://emdashplugins.nl/en/cloudflare-binding-lock

## Tested versions (verified 1 January 2027)

- `@astrojs/cloudflare` `15.0.1` (`astro ^7.5.0`, `@cloudflare/vite-plugin ^2.0.3`, `vite ^8.4.2`)
- `cf` `1.4.0` (`@cloudflare/config` `1.0.0`)
- `emdash` `1.8.0`
- Node `22.24.0` and Python `3.13.5` (standard library only, zero pip packages)

## Works without an AI agent

You do not need Claude, ChatGPT, or Codex to use this package.

1. Lock your current working bindings before migrating:

```bash
python3 scripts/binding_lock.py lock \
  --config wrangler.jsonc \
  --output binding-lock.json \
  --env production
```

For dynamic multi-environment configs (`defineConfig(({ mode, isPreview }) => ...)`):

```bash
python3 scripts/binding_lock.py lock \
  --config cloudflare.config.ts \
  --output binding-lock.json \
  --env production --env staging --env preview
```

2. Compare `cloudflare.config.ts` against `binding-lock.json` before every deploy:

```bash
python3 scripts/binding_lock.py check \
  --lock binding-lock.json \
  --config cloudflare.config.ts
```

Exit codes:
- `0`: all locked bindings match
- `1`: at least one binding changed or went missing (`CHANGED` / `MISSING`)
- `2`: at least one binding is unreadable (`UNREADABLE`, missing env var, or evaluation error)

Evaluating `cloudflare.config.ts` executes your project config code locally in Node for each locked `{ mode, isPreview }` pair. The script prints a notice before doing so, uses no `CLOUDFLARE_API_TOKEN`, and never deploys. Pass `--no-eval` if you want to block local TypeScript evaluation (dynamic configs will report `UNREADABLE`).

## GitHub Actions CI step

Copy `.github/workflows/binding-lock.yml` into your repository. It runs on pull requests and pushes to `main`, needs no Cloudflare deploy secret, and fails the job whenever a binding drifts or cannot be read.

## Using it as an AI agent skill

This repository includes `SKILL.md` for Claude Code, Codex, Claude, and ChatGPT. The skill instructs the agent to create the lockfile, run the check, and explain every finding with its checklist, while forbidding the agent from approving diffs or deploying on its own.

## Run the test suite (including broken fixtures)

```bash
python3 -m unittest discover -s tests -v
```

The `fixtures/` directory contains three passing setups and four broken ones (`04-broken-wrong-db-id`, `05-broken-missing-r2-cron`, `06-broken-preview-leak`, `07-broken-unreadable`) so you can verify what the check catches.

## Privacy and safety

- Runs locally with standard-library Python and Node.
- Never sends your config or database IDs to an external service.
- Never requires or reads `CLOUDFLARE_API_TOKEN`.
- Never runs `cf deploy` or `wrangler deploy`.

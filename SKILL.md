---
name: emdash-binding-lock
description: Lock and verify EmDash Cloudflare bindings (D1 database ID, R2 media bucket, KV session namespace, Images, Worker name, cron triggers) across wrangler.jsonc to cloudflare.config.ts migrations (@astrojs/cloudflare 15) and every deploy after. Use when upgrading Astro Cloudflare adapter 15, running cf migrate, or adding a pre-deploy binding check.
---

# EmDash Binding Lock Skill

Use this skill to create a `binding-lock.json` file from an existing `wrangler.jsonc` / `wrangler.toml` / `cloudflare.config.ts`, and to check every subsequent config change before a deploy runs.

Tested versions (verified 2027-01-01):
- `@astrojs/cloudflare` `15.0.1` (peer `astro ^7.5.0`, `@cloudflare/vite-plugin ^2.0.3`, `vite ^8.4.2`)
- `cf` `1.4.0` (`@cloudflare/config` `1.0.0`)
- `emdash` `1.8.0`
- Node `22.24.0` and Python `3.13.5` (standard library only)

If the project uses a newer major version of `@astrojs/cloudflare` or `@cloudflare/config` (after January 2027), warn the user that the config schema may have changed before trusting a green result.

## Hard stop rules (never break these)

1. **Never approve a diff yourself.** If `binding_lock.py check` reports `CHANGED`, `MISSING`, or `UNREADABLE`, explain each finding and its checklist to the user and stop. Do not overwrite `binding-lock.json` unless the user explicitly confirms each binding change.
2. **Never deploy.** Do not run `cf deploy`, `wrangler deploy`, or trigger a production release.
3. **No deploy token required.** Never ask the user for `CLOUDFLARE_API_TOKEN` or Cloudflare credentials to run this check.
4. **Be transparent about local config evaluation.** Evaluating `cloudflare.config.ts` executes project config code locally via Node. Tell the user before running it, or pass `--no-eval` if the user does not want local code executed.

## Step 1: Create the lockfile before migrating or changing config

Run the lock script against the current working config (before running `npx cf migrate`):

```bash
python3 scripts/binding_lock.py lock \
  --config wrangler.jsonc \
  --output binding-lock.json \
  --env production
```

For multi-environment configs, pass `--env` multiple times (for example `--env production --env staging --env preview`).

## Step 2: Run the check after migrating or editing `cloudflare.config.ts`

```bash
python3 scripts/binding_lock.py check \
  --lock binding-lock.json \
  --config cloudflare.config.ts
```

Note on `@astrojs/cloudflare` 15.0.1: the adapter's migration error prints `npx cf migrate --bundler vite`, but `cf` 1.4.0 removed `--bundler`. Tell the user to run `npx cf migrate --dry-run` first, then `npx cf migrate` without `--bundler`.

## Step 3: Explain the result using the script's output

- **Exit 0 (`PASS`):** every locked binding (`worker_name`, D1, R2, KV, Images, cron triggers) matches for every checked environment.
- **Exit 1 (`FAIL`):** one or more bindings changed or went missing. List every failing binding, show `locked` vs `actual`, and copy the exact checklist item so the maintainer can verify it in the Cloudflare Dashboard or `wrangler d1 list`.
- **Exit 2 (`UNREADABLE`):** a binding resolved to `undefined`/empty, a required env var is missing, or the config failed to evaluate. Treat this as a hard stop, never as a pass.

## Step 4: Only update `binding-lock.json` after explicit human approval

When the maintainer confirms an intentional change (for example moving to a newly created D1 database or adding a second R2 bucket), regenerate `binding-lock.json` from the approved config and commit the lockfile change in the same pull request so the diff is visible in code review.

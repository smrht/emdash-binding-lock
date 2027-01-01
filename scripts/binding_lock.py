#!/usr/bin/env python3
"""
Binding lock for EmDash sites on Cloudflare Workers (@astrojs/cloudflare 15 / cf 1.4).

Locks D1 databases, R2 buckets, KV namespaces, Images bindings, Worker name, and cron
triggers in a small JSON lockfile (`binding-lock.json`), then compares future configs
(`wrangler.jsonc`, `wrangler.json`, `wrangler.toml`, or `cloudflare.config.ts`) against
that lockfile before deployment.

Standard library Python 3.11+ only. Dynamic `cloudflare.config.ts` files are evaluated
locally per environment via Node 22+ (`eval_cloudflare_config.mjs`). No Cloudflare API
token is required and nothing is deployed.
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import pathlib
import re
import shutil
import subprocess
import sys
import tomllib
from typing import Any

TOOL_VERSION = "1.0.0"
LOCK_SCHEMA_VERSION = 1
UNDEFINED_SENTINEL = "__EMDASH_LOCK_UNDEFINED__"

TESTED_VERSIONS = {
    "@astrojs/cloudflare": "15.0.1",
    "cf": "1.4.0",
    "@cloudflare/config": "1.0.0",
    "emdash": "1.8.0",
    "node": "22.24.0",
    "python": "3.13.5",
    "verified_date": "2027-01-01",
}

CHECKLIST_BY_KIND = {
    "worker": {
        "changed": "Confirm the Worker name matches the target Cloudflare Worker before approving; a renamed Worker deploys to a separate script instead of updating your live site.",
        "missing": "Restore `worker.name` in your config so `cf deploy` does not create or target an unnamed Worker.",
        "unreadable": "Make `worker.name` resolve to a non-empty string for this environment.",
    },
    "d1": {
        "changed": "Open Cloudflare Dashboard > Workers & Pages > D1 (or run `wrangler d1 list`) and verify that the new database ID and name really belong to this environment. Never approve a staging or preview D1 ID for production.",
        "missing": "Re-add the D1 binding (`DB`) with the locked database ID and name. Deploying without it breaks EmDash database reads and writes.",
        "unreadable": "The D1 binding resolved to an empty or undefined value (for example a missing environment variable). Set the variable or hardcode the expected ID per mode before deploying.",
    },
    "r2": {
        "changed": "Verify the R2 bucket name in Cloudflare Dashboard > R2. Switching `MEDIA` or `DOWNLOADS` to another bucket breaks existing media URLs or file downloads.",
        "missing": "Restore the R2 bucket binding (`MEDIA` or custom bucket) in `cloudflare.config.ts` so uploaded images and assets stay reachable.",
        "unreadable": "The R2 bucket name resolved to an empty or undefined value. Fix the expression or environment variable so it produces a concrete bucket name.",
    },
    "kv": {
        "changed": "Check the KV namespace ID in Cloudflare Dashboard > Workers KV. Changing `SESSION` invalidates active admin sessions.",
        "missing": "Restore the KV binding (`SESSION`) with its locked namespace ID so Astro/EmDash sessions keep using the same namespace.",
        "unreadable": "The KV namespace ID resolved to an empty or undefined value. Provide a concrete ID or verify auto-provisioning deliberately before updating the lock.",
    },
    "images": {
        "changed": "Check the Images binding name and configuration in `cloudflare.config.ts`.",
        "missing": "Restore the `IMAGES` binding (`bindings.images()`) if your EmDash site relies on Cloudflare Images transforms.",
        "unreadable": "Check the `IMAGES` binding definition; it could not be read cleanly.",
    },
    "cron": {
        "changed": "Verify the cron schedule expression (for example `* * * * *` for EmDash scheduled posts). Changing it alters when scheduled posts publish.",
        "missing": "Re-add `triggers.scheduled({ schedule: ... })` in `cloudflare.config.ts`. Without it, EmDash scheduled posts stop publishing automatically.",
        "unreadable": "A cron trigger schedule resolved to an empty or non-string value. Replace it with a valid cron string.",
    },
}


def strip_jsonc(text: str) -> str:
    """Remove // comments, /* */ comments, and trailing commas while preserving strings."""
    out: list[str] = []
    i = 0
    n = len(text)
    in_string = False
    escape = False
    while i < n:
        ch = text[i]
        if in_string:
            out.append(ch)
            if escape:
                escape = False
            elif ch == "\\":
                escape = True
            elif ch == '"':
                in_string = False
            i += 1
            continue

        if ch == '"':
            in_string = True
            out.append(ch)
            i += 1
        elif ch == "/" and i + 1 < n and text[i + 1] == "/":
            i += 2
            while i < n and text[i] not in ("\n", "\r"):
                i += 1
        elif ch == "/" and i + 1 < n and text[i + 1] == "*":
            i += 2
            while i + 1 < n and not (text[i] == "*" and text[i + 1] == "/"):
                i += 1
            i += 2
        else:
            out.append(ch)
            i += 1

    no_comments = "".join(out)
    # Strip trailing commas outside strings
    cleaned: list[str] = []
    i = 0
    n = len(no_comments)
    in_string = False
    escape = False
    while i < n:
        ch = no_comments[i]
        if in_string:
            cleaned.append(ch)
            if escape:
                escape = False
            elif ch == "\\":
                escape = True
            elif ch == '"':
                in_string = False
            i += 1
            continue
        if ch == '"':
            in_string = True
            cleaned.append(ch)
            i += 1
            continue
        if ch == ",":
            j = i + 1
            while j < n and no_comments[j] in " \t\r\n":
                j += 1
            if j < n and no_comments[j] in "}]":
                i += 1
                continue
        cleaned.append(ch)
        i += 1
    return "".join(cleaned)


def _is_unreadable_val(val: Any) -> bool:
    if val is None or val == UNDEFINED_SENTINEL:
        return True
    if isinstance(val, str) and val.strip() == "":
        return True
    return False


def _clean_optional_str(val: Any) -> str | None:
    if val is None or val == UNDEFINED_SENTINEL:
        return None
    if isinstance(val, str):
        s = val.strip()
        return s if s else None
    return str(val)


def normalize_wrangler(data: dict[str, Any], mode: str | None = None) -> dict[str, Any]:
    """Normalize a parsed wrangler.jsonc / wrangler.json / wrangler.toml dict."""
    base = dict(data)
    if mode and mode not in ("production", "default"):
        envs = base.get("env")
        if isinstance(envs, dict) and mode in envs and isinstance(envs[mode], dict):
            env_override = envs[mode]
            merged = dict(base)
            for k, v in env_override.items():
                merged[k] = v
            base = merged

    unreadable_notes: list[dict[str, str]] = []
    worker_name = _clean_optional_str(base.get("name"))

    d1: dict[str, dict[str, Any]] = {}
    for entry in base.get("d1_databases") or []:
        if not isinstance(entry, dict):
            continue
        binding = _clean_optional_str(entry.get("binding"))
        if not binding:
            unreadable_notes.append({"kind": "d1", "binding": "<unnamed>", "reason": "D1 entry missing binding name"})
            continue
        d1[binding] = {
            "id": _clean_optional_str(entry.get("database_id")),
            "name": _clean_optional_str(entry.get("database_name")),
            "jurisdiction": _clean_optional_str(entry.get("jurisdiction")),
        }

    r2: dict[str, dict[str, Any]] = {}
    for entry in base.get("r2_buckets") or []:
        if not isinstance(entry, dict):
            continue
        binding = _clean_optional_str(entry.get("binding"))
        if not binding:
            unreadable_notes.append({"kind": "r2", "binding": "<unnamed>", "reason": "R2 entry missing binding name"})
            continue
        r2[binding] = {
            "name": _clean_optional_str(entry.get("bucket_name")),
            "jurisdiction": _clean_optional_str(entry.get("jurisdiction")),
        }

    kv: dict[str, dict[str, Any]] = {}
    for entry in base.get("kv_namespaces") or []:
        if not isinstance(entry, dict):
            continue
        binding = _clean_optional_str(entry.get("binding"))
        if not binding:
            unreadable_notes.append({"kind": "kv", "binding": "<unnamed>", "reason": "KV entry missing binding name"})
            continue
        kv[binding] = {
            "id": _clean_optional_str(entry.get("id")),
        }

    images: dict[str, dict[str, Any]] = {}
    img_cfg = base.get("images")
    if isinstance(img_cfg, dict):
        img_binding = _clean_optional_str(img_cfg.get("binding")) or "IMAGES"
        images[img_binding] = {"enabled": True}

    crons: list[str] = []
    triggers = base.get("triggers")
    if isinstance(triggers, dict) and isinstance(triggers.get("crons"), list):
        for expr in triggers["crons"]:
            if isinstance(expr, str) and expr.strip():
                crons.append(expr.strip())
            else:
                unreadable_notes.append({"kind": "cron", "binding": "crons", "reason": f"Invalid cron entry: {expr!r}"})

    return {
        "worker_name": worker_name,
        "d1": dict(sorted(d1.items())),
        "r2": dict(sorted(r2.items())),
        "kv": dict(sorted(kv.items())),
        "images": dict(sorted(images.items())),
        "crons": sorted(set(crons)),
        "unreadable": unreadable_notes,
        "dynamic": False,
    }


def normalize_cloudflare_worker(worker: dict[str, Any], dynamic: bool) -> dict[str, Any]:
    """Normalize an evaluated `cloudflare.config.ts` worker object (@cloudflare/config 1.0)."""
    unreadable_notes: list[dict[str, str]] = []

    raw_name = worker.get("name")
    worker_name = None if _is_unreadable_val(raw_name) else str(raw_name).strip()
    if "name" in worker and _is_unreadable_val(raw_name):
        unreadable_notes.append({"kind": "worker", "binding": "worker.name", "reason": "worker.name resolved to undefined or empty"})

    d1: dict[str, dict[str, Any]] = {}
    r2: dict[str, dict[str, Any]] = {}
    kv: dict[str, dict[str, Any]] = {}
    images: dict[str, dict[str, Any]] = {}

    env = worker.get("env")
    if env is not None and not isinstance(env, dict):
        unreadable_notes.append({"kind": "worker", "binding": "worker.env", "reason": "worker.env is not an object"})
        env = {}

    for binding_name, spec in (env or {}).items():
        if not isinstance(spec, dict):
            continue
        btype = spec.get("type")
        if btype == "d1":
            raw_id = spec.get("id")
            raw_db_name = spec.get("name")
            if "id" in spec and _is_unreadable_val(raw_id):
                unreadable_notes.append(
                    {"kind": "d1", "binding": binding_name, "reason": "D1 `id` resolved to undefined or empty"}
                )
            if "name" in spec and _is_unreadable_val(raw_db_name):
                unreadable_notes.append(
                    {"kind": "d1", "binding": binding_name, "reason": "D1 `name` resolved to undefined or empty"}
                )
            d1[binding_name] = {
                "id": _clean_optional_str(raw_id),
                "name": _clean_optional_str(raw_db_name),
                "jurisdiction": _clean_optional_str(spec.get("jurisdiction")),
            }
        elif btype == "r2":
            raw_bucket = spec.get("name")
            if "name" in spec and _is_unreadable_val(raw_bucket):
                unreadable_notes.append(
                    {"kind": "r2", "binding": binding_name, "reason": "R2 bucket `name` resolved to undefined or empty"}
                )
            r2[binding_name] = {
                "name": _clean_optional_str(raw_bucket),
                "jurisdiction": _clean_optional_str(spec.get("jurisdiction")),
            }
        elif btype == "kv":
            raw_kv_id = spec.get("id")
            if "id" in spec and _is_unreadable_val(raw_kv_id):
                unreadable_notes.append(
                    {"kind": "kv", "binding": binding_name, "reason": "KV `id` resolved to undefined or empty"}
                )
            kv[binding_name] = {
                "id": _clean_optional_str(raw_kv_id),
            }
        elif btype == "images":
            images[binding_name] = {"enabled": True}

    crons: list[str] = []
    triggers = worker.get("triggers")
    if isinstance(triggers, list):
        for idx, trig in enumerate(triggers):
            if isinstance(trig, dict) and trig.get("type") == "scheduled":
                sched = trig.get("schedule")
                if _is_unreadable_val(sched) or not isinstance(sched, str):
                    unreadable_notes.append(
                        {"kind": "cron", "binding": f"triggers[{idx}]", "reason": "Scheduled trigger `schedule` resolved to undefined or empty"}
                    )
                else:
                    crons.append(sched.strip())
    elif triggers is not None and triggers != UNDEFINED_SENTINEL:
        unreadable_notes.append({"kind": "cron", "binding": "worker.triggers", "reason": "worker.triggers is not a list"})

    return {
        "worker_name": worker_name,
        "d1": dict(sorted(d1.items())),
        "r2": dict(sorted(r2.items())),
        "kv": dict(sorted(kv.items())),
        "images": dict(sorted(images.items())),
        "crons": sorted(set(crons)),
        "unreadable": unreadable_notes,
        "dynamic": dynamic,
    }


def load_config(
    config_path: pathlib.Path,
    *,
    mode: str | None = None,
    is_preview: bool = False,
    allow_eval: bool = True,
    quiet: bool = False,
) -> tuple[dict[str, Any] | None, str | None]:
    """Load and normalize wrangler.* or cloudflare.config.* for one environment."""
    if not config_path.exists():
        return None, f"Config file not found: {config_path}"

    suffix = config_path.suffix.lower()
    if suffix in (".json", ".jsonc"):
        try:
            raw = config_path.read_text(encoding="utf-8")
            parsed = json.loads(strip_jsonc(raw))
        except Exception as exc:
            return None, f"Could not parse {config_path.name}: {exc}"
        if not isinstance(parsed, dict):
            return None, f"{config_path.name} root must be a JSON object"
        return normalize_wrangler(parsed, mode=mode), None

    if suffix == ".toml":
        try:
            parsed = tomllib.loads(config_path.read_text(encoding="utf-8"))
        except Exception as exc:
            return None, f"Could not parse {config_path.name}: {exc}"
        return normalize_wrangler(parsed, mode=mode), None

    if suffix in (".ts", ".mts", ".cts", ".js", ".mjs"):
        if not allow_eval:
            return None, (
                f"{config_path.name} requires local Node evaluation to resolve bindings safely; "
                "re-run without --no-eval to evaluate project config code locally."
            )
        node_bin = shutil.which("node")
        if not node_bin:
            return None, "Node.js (>=22.19) is required to evaluate cloudflare.config.ts, but `node` was not found in PATH."

        eval_script = pathlib.Path(__file__).resolve().parent / "eval_cloudflare_config.mjs"
        if not eval_script.exists():
            return None, f"Missing helper script: {eval_script}"

        if not quiet:
            mode_label = mode if mode is not None else "production (default)"
            print(
                f"Notice: evaluating {config_path.name} runs project config code locally "
                f"(mode={mode_label}, isPreview={str(is_preview).lower()}). "
                "No Cloudflare API token is used and nothing is deployed.",
                file=sys.stderr,
            )

        cmd = [
            node_bin,
            str(eval_script),
            "--config",
            str(config_path.resolve()),
            "--preview",
            "true" if is_preview else "false",
        ]
        if mode is not None:
            cmd.extend(["--mode", mode])

        proc = subprocess.run(cmd, capture_output=True, text=True, check=False)
        if not proc.stdout.strip():
            err = proc.stderr.strip() or f"Node exited with status {proc.returncode}"
            return None, f"Could not evaluate {config_path.name}: {err}"
        try:
            payload = json.loads(proc.stdout)
        except json.JSONDecodeError as exc:
            return None, f"Evaluator returned invalid JSON: {exc}"

        if not payload.get("ok"):
            return None, str(payload.get("error") or "Unknown evaluation error")

        return normalize_cloudflare_worker(payload["worker"], bool(payload.get("dynamic"))), None

    return None, f"Unsupported config file extension: {config_path.name}"


def compare_snapshot(locked: dict[str, Any], actual: dict[str, Any]) -> list[dict[str, Any]]:
    """Compare one environment snapshot against the locked bindings."""
    findings: list[dict[str, Any]] = []
    unreadable_map: dict[tuple[str, str], list[str]] = {}
    for note in actual.get("unreadable") or []:
        key = (note["kind"], note["binding"])
        unreadable_map.setdefault(key, []).append(note["reason"])

    def add_finding(kind: str, binding: str, status: str, locked_val: Any, actual_val: Any, detail: str) -> None:
        checklist = CHECKLIST_BY_KIND.get(kind, {}).get(status, "")
        findings.append(
            {
                "kind": kind,
                "binding": binding,
                "status": status,
                "locked": locked_val,
                "actual": actual_val,
                "detail": detail,
                "checklist": checklist,
            }
        )

    # 1. Worker name
    l_name = locked.get("worker_name")
    a_name = actual.get("worker_name")
    if ("worker", "worker.name") in unreadable_map:
        add_finding("worker", "worker.name", "unreadable", l_name, a_name, "; ".join(unreadable_map[("worker", "worker.name")]))
    elif l_name and not a_name:
        add_finding("worker", "worker.name", "missing", l_name, None, f"Expected worker name `{l_name}`, but none is set")
    elif l_name != a_name:
        add_finding("worker", "worker.name", "changed", l_name, a_name, f"Worker name changed from `{l_name}` to `{a_name}`")
    else:
        add_finding("worker", "worker.name", "match", l_name, a_name, f"Worker name `{a_name}` matches lock")

    # 2. D1, R2, KV, Images
    for kind in ("d1", "r2", "kv", "images"):
        l_map: dict[str, Any] = locked.get(kind) or {}
        a_map: dict[str, Any] = actual.get(kind) or {}
        all_keys = sorted(set(l_map.keys()) | set(a_map.keys()))
        for key in all_keys:
            if (kind, key) in unreadable_map:
                add_finding(
                    kind,
                    key,
                    "unreadable",
                    l_map.get(key),
                    a_map.get(key),
                    "; ".join(unreadable_map[(kind, key)]),
                )
                continue
            if key in l_map and key not in a_map:
                add_finding(kind, key, "missing", l_map[key], None, f"Locked {kind.upper()} binding `{key}` is missing")
                continue
            if key not in l_map and key in a_map:
                add_finding(kind, key, "changed", None, a_map[key], f"New {kind.upper()} binding `{key}` is not in the lockfile")
                continue

            lv = l_map[key]
            av = a_map[key]
            if lv != av:
                # Special check: if lock requires an id/name and actual dropped it to None, mark unreadable/changed clearly
                if kind == "d1" and lv.get("id") and not av.get("id"):
                    add_finding(
                        kind,
                        key,
                        "unreadable",
                        lv,
                        av,
                        f"Locked D1 `{key}` requires id `{lv['id']}`, but new config has no explicit `id`",
                    )
                elif kind == "r2" and lv.get("name") and not av.get("name"):
                    add_finding(
                        kind,
                        key,
                        "unreadable",
                        lv,
                        av,
                        f"Locked R2 `{key}` requires bucket `{lv['name']}`, but new config has no bucket name",
                    )
                elif kind == "kv" and lv.get("id") and not av.get("id"):
                    add_finding(
                        kind,
                        key,
                        "unreadable",
                        lv,
                        av,
                        f"Locked KV `{key}` requires id `{lv['id']}`, but new config has no explicit `id`",
                    )
                else:
                    add_finding(
                        kind,
                        key,
                        "changed",
                        lv,
                        av,
                        f"{kind.upper()} binding `{key}` differs from lock",
                    )
            else:
                add_finding(kind, key, "match", lv, av, f"{kind.upper()} binding `{key}` matches lock")

    # 3. Crons
    cron_unreadable = [note["reason"] for note in (actual.get("unreadable") or []) if note["kind"] == "cron"]
    if cron_unreadable:
        add_finding("cron", "triggers.scheduled", "unreadable", locked.get("crons") or [], actual.get("crons") or [], "; ".join(cron_unreadable))
    else:
        l_crons = sorted(set(locked.get("crons") or []))
        a_crons = sorted(set(actual.get("crons") or []))
        if not l_crons and not a_crons:
            add_finding("cron", "triggers.scheduled", "match", [], [], "No cron triggers locked or configured")
        else:
            for expr in sorted(set(l_crons) | set(a_crons)):
                if expr in l_crons and expr not in a_crons:
                    add_finding("cron", expr, "missing", expr, None, f"Locked cron `{expr}` is missing")
                elif expr not in l_crons and expr in a_crons:
                    add_finding("cron", expr, "changed", None, expr, f"New cron `{expr}` is not in the lockfile")
                else:
                    add_finding("cron", expr, "match", expr, expr, f"Cron `{expr}` matches lock")

    # 4. Catch any leftover unreadable notes (e.g. worker.env malformed)
    seen_pairs = {(f["kind"], f["binding"]) for f in findings}
    for note in actual.get("unreadable") or []:
        pair = (note["kind"], note["binding"])
        if pair not in seen_pairs:
            add_finding(note["kind"], note["binding"], "unreadable", None, None, note["reason"])

    return findings


def parse_env_spec(spec: str) -> tuple[str, str | None, bool]:
    """
    Parse an environment spec string:
      - "production" -> label="production", mode="production", is_preview=False
      - "staging"    -> label="staging", mode="staging", is_preview=False
      - "preview"    -> label="preview", mode="production", is_preview=True
      - "staging:preview" -> label="staging:preview", mode="staging", is_preview=True
    """
    raw = spec.strip()
    if not raw:
        return "production", "production", False
    if raw == "preview":
        return "preview", "production", True
    if ":" in raw:
        mode_part, flag_part = raw.split(":", 1)
        is_prev = flag_part.strip().lower() in ("preview", "true", "1")
        return raw, (mode_part.strip() or None), is_prev
    return raw, raw, False


def cmd_lock(args: argparse.Namespace) -> int:
    config_path = pathlib.Path(args.config)
    env_specs = args.env or ["production"]
    environments: dict[str, Any] = {}

    for spec in env_specs:
        label, mode, is_preview = parse_env_spec(spec)
        snap, err = load_config(
            config_path,
            mode=mode,
            is_preview=is_preview,
            allow_eval=not args.no_eval,
            quiet=args.json,
        )
        if err or snap is None:
            print(f"ERROR [{label}]: {err}", file=sys.stderr)
            return 2
        if snap.get("unreadable"):
            print(f"ERROR [{label}]: cannot create lockfile while config has unreadable values:", file=sys.stderr)
            for item in snap["unreadable"]:
                print(f"  - {item['kind']}.{item['binding']}: {item['reason']}", file=sys.stderr)
            return 2

        environments[label] = {
            "mode": mode,
            "isPreview": is_preview,
            "worker_name": snap["worker_name"],
            "d1": snap["d1"],
            "r2": snap["r2"],
            "kv": snap["kv"],
            "images": snap["images"],
            "crons": snap["crons"],
        }

    lock_doc = {
        "schema_version": LOCK_SCHEMA_VERSION,
        "tool_version": TOOL_VERSION,
        "created_at": dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "source_file": config_path.name,
        "tested_versions": TESTED_VERSIONS,
        "environments": environments,
    }

    out_path = pathlib.Path(args.output)
    out_path.write_text(json.dumps(lock_doc, indent=2) + "\n", encoding="utf-8")
    if args.json:
        print(json.dumps({"ok": True, "lockfile": str(out_path), "environments": list(environments.keys())}, indent=2))
    else:
        print(f"Wrote {out_path} from {config_path.name} ({', '.join(environments.keys())}).")
    return 0


def cmd_check(args: argparse.Namespace) -> int:
    lock_path = pathlib.Path(args.lock)
    config_path = pathlib.Path(args.config)

    if not lock_path.exists():
        msg = f"Lockfile not found: {lock_path}"
        if args.json:
            print(json.dumps({"ok": False, "exit_code": 2, "error": msg}, indent=2))
        else:
            print(f"UNREADABLE: {msg}", file=sys.stderr)
        return 2

    try:
        lock_doc = json.loads(lock_path.read_text(encoding="utf-8"))
    except Exception as exc:
        msg = f"Invalid lockfile JSON ({lock_path}): {exc}"
        if args.json:
            print(json.dumps({"ok": False, "exit_code": 2, "error": msg}, indent=2))
        else:
            print(f"UNREADABLE: {msg}", file=sys.stderr)
        return 2

    locked_envs: dict[str, Any] = lock_doc.get("environments") or {}
    if not locked_envs:
        msg = f"Lockfile {lock_path} has no environments defined"
        if args.json:
            print(json.dumps({"ok": False, "exit_code": 2, "error": msg}, indent=2))
        else:
            print(f"UNREADABLE: {msg}", file=sys.stderr)
        return 2

    target_envs = args.env if args.env else list(locked_envs.keys())
    results: dict[str, Any] = {}
    has_diff = False
    has_unreadable = False

    for env_label in target_envs:
        if env_label not in locked_envs:
            has_unreadable = True
            results[env_label] = {
                "status": "unreadable",
                "error": f"Environment `{env_label}` is not present in {lock_path.name}",
                "findings": [],
            }
            continue

        locked = locked_envs[env_label]
        mode = locked.get("mode")
        is_preview = bool(locked.get("isPreview", False))
        actual, err = load_config(
            config_path,
            mode=mode,
            is_preview=is_preview,
            allow_eval=not args.no_eval,
            quiet=args.json,
        )
        if err or actual is None:
            has_unreadable = True
            results[env_label] = {
                "status": "unreadable",
                "error": err,
                "findings": [
                    {
                        "kind": "worker",
                        "binding": config_path.name,
                        "status": "unreadable",
                        "locked": locked,
                        "actual": None,
                        "detail": err,
                        "checklist": "Fix the syntax, runtime error, or missing environment variable so the config resolves cleanly before deploying.",
                    }
                ],
            }
            continue

        findings = compare_snapshot(locked, actual)
        env_statuses = {f["status"] for f in findings}
        if "unreadable" in env_statuses:
            env_status = "unreadable"
            has_unreadable = True
        elif "changed" in env_statuses or "missing" in env_statuses:
            env_status = "fail"
            has_diff = True
        else:
            env_status = "pass"

        results[env_label] = {
            "status": env_status,
            "dynamic": actual.get("dynamic", False),
            "findings": findings,
        }

    exit_code = 2 if has_unreadable else (1 if has_diff else 0)
    summary = {
        "ok": exit_code == 0,
        "exit_code": exit_code,
        "lockfile": str(lock_path),
        "config": str(config_path),
        "tested_versions": TESTED_VERSIONS,
        "environments": results,
    }

    if args.json:
        print(json.dumps(summary, indent=2))
    else:
        for env_label, res in results.items():
            header_status = res["status"].upper()
            print(f"[{header_status}] Environment: {env_label} ({config_path.name} vs {lock_path.name})")
            for f in res["findings"]:
                tag = f["status"].upper()
                print(f"  - {tag:10s} {f['kind']}.{f['binding']}: {f['detail']}")
                if f["status"] != "match":
                    print(f"      locked : {json.dumps(f['locked'])}")
                    print(f"      actual : {json.dumps(f['actual'])}")
                    if f["checklist"]:
                        print(f"      check  : {f['checklist']}")
        if exit_code == 0:
            print("All locked bindings match. Safe to continue to deploy.")
        elif exit_code == 1:
            print("STOP: One or more bindings changed or went missing. Review every checklist item before updating the lockfile.")
        else:
            print("STOP: One or more bindings could not be read reliably. Fix the config or missing env vars before deploying.")

    return exit_code


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="binding_lock.py",
        description="Lock and verify Cloudflare D1, R2, KV, Images, Worker name, and cron bindings before deploy.",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p_lock = sub.add_parser("lock", help="Create binding-lock.json from wrangler.jsonc/toml or cloudflare.config.ts")
    p_lock.add_argument("--config", required=True, help="Path to wrangler.jsonc, wrangler.toml, or cloudflare.config.ts")
    p_lock.add_argument("--output", default="binding-lock.json", help="Output lockfile path (default: binding-lock.json)")
    p_lock.add_argument("--env", action="append", help="Environment to lock (e.g. production, staging, preview). Repeatable.")
    p_lock.add_argument("--no-eval", action="store_true", help="Refuse executing cloudflare.config.ts via Node")
    p_lock.add_argument("--json", action="store_true", help="Emit JSON output")
    p_lock.set_defaults(func=cmd_lock)

    p_check = sub.add_parser("check", help="Compare current config against binding-lock.json")
    p_check.add_argument("--lock", default="binding-lock.json", help="Path to binding-lock.json")
    p_check.add_argument("--config", required=True, help="Path to cloudflare.config.ts or wrangler.jsonc/toml")
    p_check.add_argument("--env", action="append", help="Check only specific environment(s) from the lockfile")
    p_check.add_argument("--no-eval", action="store_true", help="Refuse executing cloudflare.config.ts via Node")
    p_check.add_argument("--json", action="store_true", help="Emit JSON output")
    p_check.set_defaults(func=cmd_check)

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    return int(args.func(args))


if __name__ == "__main__":
    raise SystemExit(main())

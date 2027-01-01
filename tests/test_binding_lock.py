#!/usr/bin/env python3
"""Tests for emdash-binding-lock (stdlib unittest, no external dependencies)."""

from __future__ import annotations

import json
import pathlib
import subprocess
import sys
import tempfile
import unittest

ROOT = pathlib.Path(__file__).resolve().parent.parent
SCRIPT = ROOT / "scripts" / "binding_lock.py"
FIXTURES = ROOT / "fixtures"


def run_cli(*args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(SCRIPT), *args],
        capture_output=True,
        text=True,
        check=False,
    )


class TestBindingLock(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.tmp_path = pathlib.Path(self.tmp.name)
        self.prod_lock = self.tmp_path / "binding-lock.json"
        res = run_cli(
            "lock",
            "--config",
            str(FIXTURES / "01-good-wrangler" / "wrangler.jsonc"),
            "--output",
            str(self.prod_lock),
            "--env",
            "production",
        )
        self.assertEqual(res.returncode, 0, msg=res.stderr)

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_01_lock_matches_good_static_cloudflare_config(self) -> None:
        res = run_cli(
            "check",
            "--lock",
            str(self.prod_lock),
            "--config",
            str(FIXTURES / "02-good-cf-config" / "cloudflare.config.ts"),
            "--json",
        )
        self.assertEqual(res.returncode, 0, msg=res.stdout + res.stderr)
        data = json.loads(res.stdout)
        self.assertTrue(data["ok"])
        statuses = {f["status"] for f in data["environments"]["production"]["findings"]}
        self.assertEqual(statuses, {"match"})

    def test_02_dynamic_multi_env_lock_and_check_pass(self) -> None:
        dyn_lock = self.tmp_path / "dyn-lock.json"
        dyn_cfg = FIXTURES / "03-good-dynamic-env" / "cloudflare.config.ts"
        r_lock = run_cli(
            "lock",
            "--config",
            str(dyn_cfg),
            "--output",
            str(dyn_lock),
            "--env",
            "production",
            "--env",
            "staging",
            "--env",
            "preview",
        )
        self.assertEqual(r_lock.returncode, 0, msg=r_lock.stderr)
        self.assertIn("runs project config code locally", r_lock.stderr)

        lock_data = json.loads(dyn_lock.read_text(encoding="utf-8"))
        self.assertEqual(
            lock_data["environments"]["production"]["d1"]["DB"]["id"],
            "11111111-2222-4333-8444-555555555555",
        )
        self.assertEqual(
            lock_data["environments"]["staging"]["d1"]["DB"]["id"],
            "99999999-8888-4777-8666-555555555555",
        )
        self.assertEqual(
            lock_data["environments"]["preview"]["d1"]["DB"]["id"],
            "99999999-8888-4777-8666-555555555555",
        )
        self.assertEqual(lock_data["environments"]["production"]["crons"], ["* * * * *"])
        self.assertEqual(lock_data["environments"]["staging"]["crons"], [])

        r_check = run_cli("check", "--lock", str(dyn_lock), "--config", str(dyn_cfg), "--json")
        self.assertEqual(r_check.returncode, 0, msg=r_check.stdout + r_check.stderr)
        self.assertTrue(json.loads(r_check.stdout)["ok"])

    def test_03_broken_wrong_db_id_fails_with_checklist(self) -> None:
        res = run_cli(
            "check",
            "--lock",
            str(self.prod_lock),
            "--config",
            str(FIXTURES / "04-broken-wrong-db-id" / "cloudflare.config.ts"),
            "--json",
        )
        self.assertEqual(res.returncode, 1)
        data = json.loads(res.stdout)
        db_findings = [
            f for f in data["environments"]["production"]["findings"] if f["kind"] == "d1" and f["binding"] == "DB"
        ]
        self.assertEqual(len(db_findings), 1)
        self.assertEqual(db_findings[0]["status"], "changed")
        self.assertIn("wrangler d1 list", db_findings[0]["checklist"])

    def test_04_broken_missing_r2_and_cron_fails(self) -> None:
        res = run_cli(
            "check",
            "--lock",
            str(self.prod_lock),
            "--config",
            str(FIXTURES / "05-broken-missing-r2-cron" / "cloudflare.config.ts"),
            "--json",
        )
        self.assertEqual(res.returncode, 1)
        data = json.loads(res.stdout)
        missing = [f for f in data["environments"]["production"]["findings"] if f["status"] == "missing"]
        missing_kinds = {f["kind"] for f in missing}
        self.assertEqual(missing_kinds, {"r2", "cron"})
        for item in missing:
            self.assertTrue(item["checklist"])

    def test_05_broken_preview_leak_caught_in_production(self) -> None:
        res = run_cli(
            "check",
            "--lock",
            str(self.prod_lock),
            "--config",
            str(FIXTURES / "06-broken-preview-leak" / "cloudflare.config.ts"),
            "--json",
        )
        self.assertEqual(res.returncode, 1)
        data = json.loads(res.stdout)
        db_finding = next(
            f for f in data["environments"]["production"]["findings"] if f["kind"] == "d1" and f["binding"] == "DB"
        )
        self.assertEqual(db_finding["status"], "changed")
        self.assertEqual(db_finding["actual"]["name"], "acme-blog-staging")

    def test_06_broken_unreadable_env_var_exits_2(self) -> None:
        res = run_cli(
            "check",
            "--lock",
            str(self.prod_lock),
            "--config",
            str(FIXTURES / "07-broken-unreadable" / "cloudflare.config.ts"),
            "--json",
        )
        self.assertEqual(res.returncode, 2)
        data = json.loads(res.stdout)
        db_finding = next(
            f for f in data["environments"]["production"]["findings"] if f["kind"] == "d1" and f["binding"] == "DB"
        )
        self.assertEqual(db_finding["status"], "unreadable")
        self.assertTrue(db_finding["checklist"])

    def test_07_no_eval_flag_refuses_ts_config_cleanly(self) -> None:
        res = run_cli(
            "check",
            "--lock",
            str(self.prod_lock),
            "--config",
            str(FIXTURES / "02-good-cf-config" / "cloudflare.config.ts"),
            "--no-eval",
            "--json",
        )
        self.assertEqual(res.returncode, 2)
        data = json.loads(res.stdout)
        self.assertEqual(data["environments"]["production"]["status"], "unreadable")

    def test_08_wrangler_toml_supported(self) -> None:
        toml_path = self.tmp_path / "wrangler.toml"
        toml_path.write_text(
            'name = "acme-emdash-blog"\n'
            '[[d1_databases]]\n'
            'binding = "DB"\n'
            'database_name = "acme-blog-prod"\n'
            'database_id = "11111111-2222-4333-8444-555555555555"\n'
            '[[r2_buckets]]\n'
            'binding = "MEDIA"\n'
            'bucket_name = "acme-blog-media"\n'
            '[[kv_namespaces]]\n'
            'binding = "SESSION"\n'
            'id = "aaaaaaaabbbbbbbbccccccccdddddddd"\n'
            '[images]\n'
            'binding = "IMAGES"\n'
            '[triggers]\n'
            'crons = ["* * * * *"]\n',
            encoding="utf-8",
        )
        res = run_cli("check", "--lock", str(self.prod_lock), "--config", str(toml_path), "--json")
        self.assertEqual(res.returncode, 0, msg=res.stdout + res.stderr)


if __name__ == "__main__":
    unittest.main()

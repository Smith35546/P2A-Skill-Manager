"""Exercise the M2 registry against disposable Skill packages and an M1 database."""
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import stat
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from p2a.manager import Manager, ManagerError
from p2a import skill_document


DOCUMENT = """---
name: Inventory Guide  # local display name
description: >-
  汇总库存交接，
  支持中文查询。
license: MIT
compatibility: Windows and local tools
allowed-tools: Bash(test:*) Read
metadata:
  author: local-review
  "版本": "1.0" # map values stay strings
  approved: 'yes'
x-integration:
  notes: |-
    First line
      indented line
---

# 指令

使用本地说明并保留单位。  

"""


class M2RegistryTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.folder = self.root / "package"
        self.folder.mkdir()
        self.home = self.root / "manager"
        self.document = self.folder / "SKILL.md"
        self.raw = b"\xef\xbb\xbf" + DOCUMENT.replace("\n", "\r\n").encode("utf-8")
        self.document.write_bytes(self.raw)

    def put(self, path, value):
        file = self.folder / path
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_bytes(value)
        return file

    def test_original_bytes_structured_metadata_resources_and_search(self):
        files = {"SKILL.md": self.raw, "LICENSE.txt": b"license", "references/tips.md": b"reference\r\n",
                 "scripts/helper.py": b"raise SystemExit('must not execute')\r\n",
                 "assets/nested/template.bin": bytes(range(256)), "agents/agent.yaml": b"name: display-only"}
        for relative, value in files.items():
            self.put(relative, value)
        self.put(".git/config", b"private")
        self.put(".env", b"private")
        self.put("assets/.env.local", b"private")
        self.put("scripts/__pycache__/helper.pyc", b"cache")
        self.put("other/unrelated.txt", b"unrelated")
        with Manager(self.home) as manager:
            skill = manager.register(self.folder)
            self.assertFalse(skill["enabled"])
            self.assertEqual(skill["metadata"]["description"], "汇总库存交接， 支持中文查询。")
            self.assertEqual(skill["metadata"]["metadata"], {"author": "local-review", "版本": "1.0", "approved": "yes"})
            self.assertEqual(skill["metadata"]["x-integration"]["notes"], "First line\n  indented line")
            self.assertEqual(skill["metadata"]["allowed-tools"], "Bash(test:*) Read")
            self.assertEqual(skill["document_bytes"], self.raw)
            self.assertEqual(skill["manifest"], [dict(path=path, size=len(raw), sha256=hashlib.sha256(raw).hexdigest())
                                                  for path, raw in sorted(files.items())])
            self.assertEqual([row["name"] for row in manager.skills("INVENTORY 中文")], ["Inventory Guide"])
            self.assertEqual(manager.skills("不存在"), [])
            manager.enable("inventory guide", True)
            self.assertEqual(manager.invoke("inventory guide")["mode"], "指令接收")
            self.assertFalse(manager.inspect_source("inventory guide")["changed"])
        self.assertEqual(self.document.read_bytes(), self.raw)

    def test_refresh_checks_changed_resources_and_stale_preview(self):
        resource = self.put("references/tips.md", b"first")
        disposable = self.put("assets/temporary.txt", b"gone")
        with Manager(self.home) as manager:
            original = manager.register(self.folder)
            manager.enable("Inventory Guide", True)
            resource.write_bytes(b"second")
            disposable.unlink()
            self.put("scripts/readme.txt", b"new")
            self.document.write_bytes(self.raw.replace(b"Windows", b"Linux  "))
            preview = manager.inspect_source("Inventory Guide")
            self.assertTrue(preview["changed"])
            self.assertEqual(preview["previous_manifest"], original["manifest"])
            self.assertEqual(preview["added"], ["scripts/readme.txt"])
            self.assertEqual(preview["removed"], ["assets/temporary.txt"])
            self.assertEqual(preview["modified"], ["SKILL.md", "references/tips.md"])
            with self.assertRaisesRegex(ManagerError, "确认"):
                manager.refresh("Inventory Guide")
            resource.write_bytes(b"third")
            with self.assertRaisesRegex(ManagerError, "预览后"):
                manager.refresh("Inventory Guide", confirmed=True, expected_manifest=preview["manifest"])
            self.assertEqual(manager.detail("Inventory Guide")["document_bytes"], self.raw)
            preview = manager.inspect_source("Inventory Guide")
            updated = manager.refresh("Inventory Guide", confirmed=True, expected_manifest=preview["manifest"])
            self.assertEqual(updated["document_bytes"], self.document.read_bytes())
            self.assertEqual(updated["manifest"], preview["manifest"])
            self.assertTrue(updated["enabled"])
            self.assertFalse(manager.inspect_source("Inventory Guide")["changed"])
            self.document.write_bytes(self.raw.replace(b"Inventory Guide", b"Renamed Guide"))
            with self.assertRaisesRegex(ManagerError, "name 已改变"):
                manager.refresh("Inventory Guide", confirmed=True)
            self.assertEqual(manager.detail("Inventory Guide"), updated)

    def test_m1_migration_preserves_snapshot_until_confirmed(self):
        self.home.mkdir()
        old = sqlite3.connect(self.home / "manager.sqlite3")
        with old:
            old.execute("""CREATE TABLE skills(name TEXT PRIMARY KEY, name_key TEXT NOT NULL UNIQUE,
                        folder TEXT NOT NULL, path_key TEXT NOT NULL UNIQUE, metadata TEXT NOT NULL,
                        instructions TEXT NOT NULL, digest TEXT NOT NULL, enabled INTEGER NOT NULL DEFAULT 0)""")
            old.execute("INSERT INTO skills VALUES(?,?,?,?,?,?,?,1)",
                        ("Inventory Guide", "inventory guide", str(self.folder), os.path.normcase(str(self.folder)),
                         json.dumps({"name": "Inventory Guide", "description": "Expected M1 description"}),
                         "Only the M1 snapshot", "a" * 64))
        old.close()
        with Manager(self.home) as manager:
            detail = manager.detail("Inventory Guide")
            self.assertTrue(detail["enabled"])
            self.assertIsNone(detail["manifest"])
            self.assertIsNone(detail["document_bytes"])
            self.assertEqual(manager.invoke("Inventory Guide")["output"]["excerpt"], "Only the M1 snapshot")
            preview = manager.inspect_source("Inventory Guide")
            self.assertTrue(preview["changed"])
            self.assertIsNone(preview["previous_manifest"])
            self.assertIsNone(manager.detail("Inventory Guide")["manifest"])
            detail = manager.refresh("Inventory Guide", confirmed=True, expected_manifest=preview["manifest"])
            self.assertEqual(detail["document_bytes"], self.raw)
        with Manager(self.home) as manager:
            self.assertEqual(manager.detail("Inventory Guide"), detail)
            self.assertEqual(len(manager.history()), 1)

    def test_rejects_nonstring_map_values_and_invalid_yaml(self):
        variants = ("  nested: yes", "  date: 2026-11-28", "  x: [one, two]", "  x: *synthetic",
                    "  x: &alias no", "  x:\n    deeper:\n      third:\n        fourth: one",
                    "  x: safe\n  x: duplicate", "  x: safe\n   bad-indent: safe",
                    "  x: !custom value", "  x:\n    - !custom value", "  x: 1e9999",
                    "  x:\n    deeper: one\n    deeper: duplicate", "  x:\n    - one\n    mixed: two")
        with Manager(self.home) as manager:
            for block in variants:
                with self.subTest(block=block), self.assertRaises(ManagerError):
                    self.document.write_text("---\nname: test\ndescription: Test\nmetadata:\n" + block + "\n---\nBody\n",
                                             encoding="utf-8")
                    manager.register(self.folder)
            self.assertEqual(manager.skills(), [])

    def test_metadata_accepts_typed_scalars_block_lists_and_bounded_mappings(self):
        body = """---
name: test
description: Test
metadata:
  priority: 8
  enabled: true
  fraction: -1.25e-2
  optional: null
  docs:
    - "https://example.invalid/one"
    - "https://example.invalid/two"
  credits:
    skill: show-me
    active: false
    version: "49"
  pathPatterns: []
  keywords:
    - [something, off, "quoted, text"]
retrieval:
  aliases:
    - release review
validate:
  -
    severity: 2
    message: |-
      First line.

      # Still text.
---
Body
"""
        self.document.write_text(body, encoding="utf-8")
        with Manager(self.home) as manager:
            skill_id = manager.register(self.folder)["skill_id"]
        with Manager(self.home) as manager:
            saved = manager.detail(skill_id)
        self.assertEqual(saved["instructions"], "Body")
        self.assertEqual(saved["metadata"]["metadata"], {
            "priority": 8, "enabled": True, "fraction": -0.0125, "optional": None,
            "docs": ["https://example.invalid/one", "https://example.invalid/two"],
            "credits": {"skill": "show-me", "active": False, "version": "49"},
            "pathPatterns": [],
            "keywords": [["something", "off", "quoted, text"]],
        })
        self.assertEqual(saved["metadata"]["retrieval"], {"aliases": ["release review"]})
        self.assertEqual(saved["metadata"]["validate"], [{"severity": 2, "message": "First line.\n\n# Still text."}])

    def test_metadata_extensions_do_not_relax_other_front_matter_fields(self):
        for field in ("description:\n  child: name", "compatibility:\n  child: name",
                      "extra:\n  count: 27", "extra:\n  nested:\n    child: name"):
            doc = "---\nname: test\ndescription: Test\n" + field + "\n---\nBody\n"
            if field.startswith("description:"):
                doc = doc.replace("description: Test\n", "")
            self.document.write_text(doc, encoding="utf-8")
            with self.subTest(field=field), Manager(self.home) as manager:
                with self.assertRaises(ManagerError):
                    manager.register(self.folder)

    def test_rejects_in_scope_hardlink_without_registration(self):
        outside = self.root / "unrelated.txt"
        outside.write_bytes(b"outside")
        (self.folder / "references").mkdir()
        link = self.folder / "references" / "link.txt"
        try:
            os.link(outside, link)
        except OSError:
            # Restricted Windows test runners can deny creating a hard link.
            link.write_bytes(b"test fixture")
            actual_check = skill_document.checked_path

            def check_with_hardlink(path):
                return SimpleNamespace(st_mode=stat.S_IFREG, st_nlink=2) if path == link else actual_check(path)

            self.enterContext(patch.object(skill_document, "checked_path", side_effect=check_with_hardlink))
        with Manager(self.home) as manager:
            with self.assertRaisesRegex(ManagerError, "硬链接"):
                manager.register(self.folder)
            self.assertEqual(manager.skills(), [])
        self.assertEqual(outside.read_bytes(), b"outside")

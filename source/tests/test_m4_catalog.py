"""Verify the catalog with disposable M3 registry snapshots and live SQLite indexes."""
from contextlib import closing
import json
import os
from pathlib import Path
import sqlite3
import tempfile
import unittest

from p2a.catalog import Catalog
from p2a.manager import Manager, ManagerError
from p2a.skill_document import read_source


def make_legacy_store(store, folder):
    source = read_source(folder)
    name = source.metadata["name"]
    store.mkdir()
    database = store / "manager.sqlite3"
    with closing(sqlite3.connect(database)) as connection, connection:
        connection.executescript("""
            CREATE TABLE skills(name TEXT PRIMARY KEY, name_key TEXT NOT NULL UNIQUE,
                                folder TEXT NOT NULL, path_key TEXT NOT NULL UNIQUE, metadata TEXT NOT NULL,
                                instructions TEXT NOT NULL, digest TEXT NOT NULL, enabled INTEGER NOT NULL,
                                document_bytes BLOB, manifest TEXT);
            CREATE TABLE calls(id TEXT PRIMARY KEY, name TEXT NOT NULL, utc TEXT NOT NULL, mode TEXT NOT NULL,
                               input TEXT NOT NULL, status TEXT NOT NULL, output TEXT, error TEXT,
                               experiment_id TEXT);
        """)
        connection.execute("INSERT INTO skills VALUES(?,?,?,?,?,?,?,?,?,?)",
                           (name, name.casefold(), str(source.folder), os.path.normcase(str(source.folder)),
                            json.dumps(source.metadata), source.instructions, source.digest, 1, source.raw,
                            json.dumps(source.manifest)))
    return database


class M4CatalogTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.store = self.root / "管理目录 #1"
        self.ids = {}

    def snapshot(self, name, description, body, *, enabled=True):
        folder = self.root / name
        folder.mkdir()
        document = folder / "SKILL.md"
        self.write_document(document, name, description, body)
        with Manager(self.store) as manager:
            self.ids[name] = manager.register(folder)["skill_id"]
            manager.enable(name, enabled)
        return document

    @staticmethod
    def write_document(document, name, description, body):
        document.write_text(f"---\nname: {name}\ndescription: {description}\n---\n{body}\n", encoding="utf-8")

    def test_read_only_legacy_store_preserves_history_and_schema(self):
        folder = self.root / "legacy"
        folder.mkdir()
        self.write_document(folder / "SKILL.md", "legacy", "legacy metadata", "legacy instructions")
        database = make_legacy_store(self.store, folder)
        with closing(sqlite3.connect(database)) as connection, connection:
            connection.execute("INSERT INTO calls(id,name,utc,mode,input,status) VALUES(?,?,?,?,?,?)",
                               ("historic", "legacy", "2000-01-01", "local", "{}", "complete"))
        before = database.read_bytes()
        with Catalog(self.store) as catalog:
            self.assertEqual(catalog.list_skill_catalog(), [])
            self.assertEqual(catalog.search_skills("legacy"), [])
            self.assertIsNone(catalog.get_skill_content("legacy"))
            self.assertEqual(catalog.decisions(), [dict(skill_id="legacy", name="legacy", enabled=True,
                                                        category=None, state="pending")])
            with self.assertRaisesRegex(ManagerError, "只读"):
                catalog.admit("legacy", "local")
            with self.assertRaisesRegex(sqlite3.OperationalError, "readonly"):
                catalog.db.execute("DELETE FROM calls")
        self.assertEqual(database.read_bytes(), before)
        self.assertEqual(list(self.store.iterdir()), [database])

    def test_default_pending_hard_exclusion_and_disabled_out_of_index(self):
        names = ("stop-that-shit", "hindsight-coding-agent", "caveman", "codex-dream-skin", "other", "disabled")
        for name in names:
            self.snapshot(name, f"{name} quarantine-marker", f"{name} snapshot", enabled=name != "disabled")
        with Catalog(self.store, writable=True) as catalog:
            for skill_id in ("STOP-THAT-SHIT", "stop-that-shit:stop-that-shit", self.ids["stop-that-shit"]):
                with self.assertRaisesRegex(ManagerError, "已排除"):
                    catalog.admit(skill_id, "local")
            self.assertEqual(catalog.hold("STOP-THAT-SHIT"),
                             dict(skill_id=self.ids["stop-that-shit"], name="stop-that-shit", source="stop-that-shit",
                                  category=None, enabled=True, state="excluded"))
            self.assertEqual(catalog.admit(" DISABLED ", " local "),
                             dict(skill_id=self.ids["disabled"], name="disabled", source="disabled",
                                  category="local", enabled=False, state="admitted"))
            self.assertEqual(list(catalog.db.execute("SELECT name FROM catalog_fts")), [])
            self.assertEqual(catalog.list_skill_catalog(), [])
            self.assertEqual(catalog.search_skills("quarantine-marker"), [])
            for skill_id in (*names, "stop-that-shit:stop-that-shit"):
                self.assertIsNone(catalog.get_skill_content(skill_id))
            by_id = {entry["skill_id"]: entry["state"] for entry in catalog.decisions()}
            self.assertEqual(by_id, {self.ids[name]: "pending" for name in names[1:-1]} |
                             {self.ids["stop-that-shit"]: "excluded", self.ids["disabled"]: "admitted"})
            catalog.admit("caveman", "tested-local")
            indexed = [row["name"] for row in catalog.db.execute("SELECT name FROM catalog_fts")]
            self.assertEqual(indexed, ["caveman"])
            self.assertEqual([row["skill_id"] for row in catalog.search_skills("quarantine-marker")],
                             [self.ids["caveman"]])
        with Manager(self.store) as manager:
            self.assertTrue(manager.detail("stop-that-shit")["enabled"])
            self.assertFalse(manager.detail("disabled")["enabled"])
            self.assertEqual(len(manager.skills()), len(names))

    def test_literal_search_category_and_stored_content(self):
        document = self.snapshot("inventory", "通用收据整理，Résumé", '月度库存核对。Literal "OR" tokens. item%_marker')
        self.snapshot("packing", "库存整理", "包装清单和库存核对。")
        with Catalog(self.store, writable=True) as catalog:
            catalog.admit("inventory", "办公资料")
            catalog.admit("packing", "仓库")
            catalog.admit("inventory", "办公室")
        self.write_document(document, "inventory", "未登记描述", "未登记正文中有另一种流程。")
        with Catalog(self.store) as catalog:
            for query in ("月", "月度", "库存核对", "RÉSUMÉ", '"OR"', "%_"):
                with self.subTest(query=query):
                    self.assertEqual([row["skill_id"] for row in catalog.search_skills(query, category="办公室")],
                                     [self.ids["inventory"]])
            self.assertEqual(catalog.search_skills("收据 OR 包装"), [])
            self.assertEqual(catalog.search_skills("未登记正文"), [])
            self.assertEqual(catalog.search_skills("库存", category="办公室' OR 1=1 --"), [])
            self.assertEqual(len(catalog.search_skills("库存核对", limit=1)), 1)
            self.assertEqual(catalog.list_skill_catalog("办公资料"), [])
            self.assertEqual([row["skill_id"] for row in catalog.list_skill_catalog(limit=1)],
                             [self.ids["inventory"]])
            entry, = catalog.list_skill_catalog("办公室")
            self.assertEqual(entry, dict(skill_id=self.ids["inventory"], name="inventory", source="inventory",
                                         category="办公室", summary="通用收据整理，Résumé"))
            content = catalog.get_skill_content("INVENTORY")
            indexed, = catalog.search_skills("库存核对", category="办公室")
            self.assertEqual(content, dict(skill_id=entry["skill_id"], name=entry["name"], source=entry["source"],
                                           category=entry["category"], description=entry["summary"],
                                           digest=indexed["digest"], profile_status="missing",
                                           metadata={"name": "inventory", "description": "通用收据整理，Résumé"},
                                           instructions='月度库存核对。Literal "OR" tokens. item%_marker'))

    def test_updates_disable_hold_and_unregister_refresh_an_open_catalog(self):
        document = self.snapshot("inventory", "initial-description", "initial-body")
        with Catalog(self.store) as catalog, Manager(self.store) as manager:
            self.assertEqual(catalog.list_skill_catalog(), [])
            with Catalog(self.store, writable=True) as editor:
                editor.admit("inventory", "local")
                before, = catalog.search_skills("initial-body")
                self.write_document(document, "inventory", "updated-description", "updated-body")
                preview = manager.inspect_source("inventory")
                manager.refresh_reviewed("inventory", confirmed=True, review_sha256=preview["review_sha256"])
                self.assertEqual(catalog.search_skills("initial-body"), [])
                after, = catalog.search_skills("updated-body")
                self.assertNotEqual(before["digest"], after["digest"])
                self.assertEqual(catalog.get_skill_content("inventory")["instructions"], "updated-body")
                for revoke in (lambda: manager.enable("inventory", False), lambda: editor.hold("inventory"),
                               lambda: manager.unregister("inventory")):
                    revoke()
                    self.assertEqual(list(catalog.db.execute("SELECT name FROM catalog_fts")), [])
                    self.assertEqual(catalog.list_skill_catalog(), [])
                    self.assertEqual(catalog.search_skills("updated-body"), [])
                    self.assertIsNone(catalog.get_skill_content("inventory"))
                    if manager.skills():
                        manager.enable("inventory", True)
                        if catalog.decisions()[0]["state"] == "pending":
                            editor.admit("inventory", "local")
                        self.assertEqual(catalog.search_skills("updated-body"), [after])
                manager.register(document.parent)
                manager.enable("inventory", True)
                self.assertEqual(catalog.decisions()[0]["state"], "pending")
                self.assertEqual(catalog.list_skill_catalog(), [])

    def test_invalid_requests_dont_publish_or_run_sql(self):
        nonexistent = self.root / "missing"
        with self.assertRaisesRegex(ManagerError, "数据库不存在"):
            Catalog(nonexistent)
        self.assertFalse(nonexistent.exists())
        self.snapshot("inventory", "description", "body")
        with Catalog(self.store, writable=True) as catalog:
            with self.assertRaisesRegex(ManagerError, "未注册"):
                catalog.admit("inventory' OR 1=1 --", "local")
            with self.assertRaises(ManagerError):
                catalog.admit("inventory", " ")
            with self.assertRaises(ManagerError):
                catalog.search_skills("query\x00")
            with self.assertRaises(ManagerError):
                catalog.list_skill_catalog(limit=True)
            with self.assertRaises(ManagerError):
                catalog.list_skill_catalog(limit=101)
            self.assertEqual(catalog.list_skill_catalog(), [])
            self.assertIsNone(catalog.get_skill_content("inventory' OR 1=1 --"))

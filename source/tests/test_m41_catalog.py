"""Verify scoped admission and literal catalog searches using disposable databases."""
from contextlib import closing
import os
from pathlib import Path
import sqlite3
import tempfile
import unittest

from p2a.catalog import Catalog, CatalogScopeError, MAX_OFFSET
from p2a.manager import Manager, ManagerError
from test_m4_catalog import make_legacy_store


class M41CatalogTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.store = self.root / "manager"
        self.manager = self.enterContext(Manager(self.store))
        self.ids = {}

    def snapshot(self, name, description, instructions):
        folder = self.root / name
        folder.mkdir()
        (folder / "SKILL.md").write_text(
            f"---\nname: {name}\ndescription: {description}\n---\n{instructions}\n", encoding="utf-8")
        self.ids[name] = self.manager.register(folder)["skill_id"]
        self.manager.enable(name, True)

    def test_tokens_match_across_fields_with_short_literals_and_whitespace(self):
        self.snapshot("archive-summary", "归档年度收据", '使用 QA 命名。保留 "OR" 和 %_标记。')
        self.snapshot("archive-review", "归档收据", "使用 QA 命名。保留 %_标记。")
        self.snapshot("review-summary", "归档年度收据", "使用 QA 命名。")
        with Catalog(self.store, writable=True) as catalog:
            for name in ("archive-summary", "archive-review", "review-summary"):
                catalog.admit(name, "资料")
            for query in ("archive\t年度收据\nQA", "archive\t年度收据\r\nQA",
                          'QA "OR" 年度收据', "年度收据 QA %_"):
                with self.subTest(query=query):
                    result = catalog.search_skills(query)
                    self.assertEqual([row["skill_id"] for row in result], [self.ids["archive-summary"]])
            with self.assertRaises(ManagerError):
                catalog.search_skills("archive\rQA")
            for query in ('"OR" NOT QA', '%_标记 archive"'):
                self.assertEqual(catalog.search_skills(query), [])
            full_results = catalog.search_skills("归档 QA")
            first = catalog.search_skills("归档 QA", limit=1, page=True)
            second = catalog.search_skills("归档 QA", limit=2, offset=first["next_offset"], page=True)
            self.assertEqual(first["skills"] + second["skills"], full_results)
            self.assertNotIn("next_offset", second)
            self.assertEqual(catalog.list_skill_catalog(offset=MAX_OFFSET, page=True), {"skills": []})
            for offset in (-1, True, MAX_OFFSET + 1):
                with self.subTest(offset=offset), self.assertRaises(ManagerError):
                    catalog.list_categories(offset=offset)

    def test_bilingual_source_review_query_requires_corroborating_evidence(self):
        self.snapshot("code-review", "代码审查", "核对变更的实现与规范。")
        self.snapshot("python-debug", "定位 Python 源码运行错误", "按调用链定位故障。")
        self.snapshot("word-review", "审查文档", "检查 Word 版式。")
        self.snapshot("plant-lighting", "番茄补光", "核对实际灯具。")
        with Catalog(self.store, writable=True) as catalog:
            for skill_id in self.ids.values():
                catalog.admit(skill_id, "专业工具")
            rows = catalog.search_skills("审查 Python 源码")
            self.assertEqual([row["name"] for row in rows], ["code-review"])
            self.assertTrue(rows[0]["match_reason"])
            self.assertEqual(catalog.search_skills("水培番茄的医疗校准"), [])
            self.snapshot("source-audit", "源码审查", "按规范审阅变更。")
            catalog.admit(self.ids["source-audit"], "专业工具")
            self.assertEqual({row["name"] for row in catalog.search_skills("审查 Python 源码")},
                             {"code-review", "source-audit"})

    def test_legacy_installation_counts_as_registered_and_hidden_overrides_it(self):
        self.snapshot("private-guide", "仅项目可见", "项目手册")
        project = self.root / "Old Project"
        project.mkdir()
        self.manager.db.executescript("""
            CREATE TABLE project_installations(name TEXT, project_key TEXT, project TEXT, ownership TEXT);
        """)
        with self.manager.db:
            self.manager.db.execute("INSERT INTO project_installations VALUES(?, ?, ?, ?)",
                                    ("private-guide", os.path.normcase(str(project)), str(project), "{}"))
        with Catalog(self.store, writable=True) as editor:
            editor.admit("private-guide", "内部", project=project)
        with Catalog(self.store) as public, Catalog(self.store, project=project) as private:
            self.assertEqual(public.list_skill_catalog(), [])
            self.assertEqual(private.list_categories(), {"categories": [{"category": "内部", "count": 1}]})
            self.assertIsNotNone(private.get_skill_content("private-guide"))
            self.manager.remove_project(project)
            for call in (lambda: private.list_skill_catalog(), lambda: private.search_skills("项目手册"),
                         lambda: private.list_categories(), lambda: private.get_skill_content("private-guide")):
                with self.assertRaises(CatalogScopeError):
                    call()
        with self.assertRaises(CatalogScopeError):
            Catalog(self.store, project=project)
        with Catalog(self.store, writable=True) as editor:
            with self.assertRaises(CatalogScopeError):
                editor.admit("private-guide", "内部", project=project)

    def test_bound_project_cannot_be_replaced_by_a_directory_at_the_same_path(self):
        project = self.root / "Project"
        unrelated = self.root / "Unregistered"
        project.mkdir()
        unrelated.mkdir()
        self.manager.add_project(project)
        self.snapshot("private-guide", "仅项目可见", "项目手册")
        self.snapshot("global-guide", "用于全部项目", "公共手册")
        with Catalog(self.store, writable=True) as editor:
            editor.admit("private-guide", "内部", project=project)
            editor.admit("global-guide", "通用")
        with self.assertRaises(CatalogScopeError):
            Catalog(self.store, project=unrelated)
        with Catalog(self.store, project=project) as catalog:
            self.assertEqual([row["skill_id"] for row in catalog.list_skill_catalog()],
                             [self.ids["global-guide"], self.ids["private-guide"]])
            project.rename(self.root / "Former Project")
            with self.assertRaises(CatalogScopeError):
                catalog.list_skill_catalog()
            project.mkdir()
            with self.assertRaisesRegex(CatalogScopeError, "身份"):
                catalog.list_skill_catalog()
        with Catalog(self.store, project=project) as replacement:
            self.assertEqual([row["skill_id"] for row in replacement.list_skill_catalog()],
                             [self.ids["global-guide"]])
            self.assertEqual(replacement.search_skills("项目手册"), [])
            self.assertEqual(replacement.list_categories(), {"categories": [{"category": "通用", "count": 1}]})
            self.assertIsNone(replacement.get_skill_content("private-guide"))
            with Catalog(self.store, writable=True) as editor:
                editor.admit("private-guide", "内部", project=project)
            self.assertIsNotNone(replacement.get_skill_content("private-guide"))

    def test_unscoped_m4_admission_is_held_until_explicit_approval(self):
        folder = self.root / "legacy-guide"
        folder.mkdir()
        (folder / "SKILL.md").write_text("---\nname: legacy-guide\ndescription: 旧版资料\n---\n旧版正文\n",
                                         encoding="utf-8")
        store = self.root / "legacy-manager"
        database = make_legacy_store(store, folder)
        with closing(sqlite3.connect(database)) as connection:
            connection.executescript("""
            CREATE TABLE catalog_admissions(entry_id INTEGER PRIMARY KEY, skill_id TEXT NOT NULL UNIQUE,
                                            category TEXT NOT NULL);
            CREATE VIEW catalog_eligible AS SELECT entry_id FROM catalog_admissions;
            CREATE VIRTUAL TABLE catalog_fts USING fts5(name, description, instructions, tokenize='trigram');
            INSERT INTO catalog_fts(catalog_fts, rank) VALUES('secure-delete', 1);
            CREATE TRIGGER catalog_admission_added AFTER INSERT ON catalog_admissions BEGIN
                INSERT INTO catalog_fts(rowid, name, description, instructions)
                    SELECT new.entry_id, name, json_extract(metadata, '$.description'), instructions
                    FROM skills WHERE name_key=new.skill_id AND enabled=1;
            END;
            CREATE TRIGGER catalog_admission_removed AFTER DELETE ON catalog_admissions BEGIN SELECT 1; END;
            CREATE TRIGGER catalog_skill_updated AFTER UPDATE ON skills BEGIN SELECT 1; END;
            CREATE TRIGGER catalog_skill_removed AFTER DELETE ON skills BEGIN SELECT 1; END;
            INSERT INTO catalog_admissions VALUES(1, 'legacy-guide', '旧分类');
            """)
        original = database.read_bytes()
        unconfirmed = dict(skill_id="legacy-guide", name="legacy-guide", enabled=True,
                           category="旧分类", state="pending", scope="unconfirmed")
        with Catalog(store) as catalog:
            self.assertEqual(catalog.list_skill_catalog(), [])
            self.assertEqual(catalog.search_skills("旧版正文"), [])
            self.assertEqual(catalog.decisions(), [unconfirmed])
            self.assertIsNone(catalog.get_skill_content("legacy-guide"))
        self.assertEqual(database.read_bytes(), original)

        with Catalog(store, writable=True) as editor:
            skill_id = editor.db.execute("SELECT skill_id FROM skills").fetchone()[0]
            held = editor.db.execute("SELECT * FROM catalog_admissions").fetchone()
            self.assertEqual(tuple(held), (1, skill_id, "旧分类", None, None))
            self.assertIsNone(editor.db.execute("SELECT name FROM catalog_fts").fetchone())
            self.assertEqual(editor.decisions(), [dict(unconfirmed, skill_id=skill_id, source="legacy-guide")])
            editor.admit("legacy-guide", "新分类")
            self.assertEqual(editor.decisions()[0]["scope"], "global")
        with Catalog(store) as catalog, Manager(store) as manager:
            self.assertEqual([row["skill_id"] for row in catalog.search_skills("旧版正文")], [skill_id])
            manager.enable("legacy-guide", False)
            self.assertEqual(catalog.list_skill_catalog(), [])
            self.assertIsNone(catalog.db.execute("SELECT name FROM catalog_fts").fetchone())

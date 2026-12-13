"""Check stable registry identities and preservation of legacy ownership."""
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from p2a.manager import Manager, ManagerError
from p2a.manager_console import menu
from p2a.project_skills import install, install_plan, installation_status, installations, uninstall, update_plan


class M42IdentityTests(unittest.TestCase):
    def setUp(self):
        tmp = self.enterContext(tempfile.TemporaryDirectory())
        self.root = Path(tmp)
        self.home = self.root / "manager"
        self.first = self.package("mirror-a")
        self.second = self.package("mirror-b")
        self.project = self.root / "project"
        self.project.mkdir()

    def package(self, leaf, name="guide"):
        folder = self.root / leaf
        folder.mkdir()
        (folder / "SKILL.md").write_bytes(
            f"---\nname: {name}\ndescription: 登记示例\n---\n最初正文\n".encode("utf-8"))
        return folder

    def copy_to_project(self, manager, skill_id, project):
        plan = install_plan(manager, skill_id, project)
        self.assertEqual(plan["skill_id"], skill_id)
        return install(manager, skill_id, project, confirmed=True, review_sha256=plan["review_sha256"])

    def test_identical_packages_have_independent_snapshots_calls_and_labels(self):
        with Manager(self.home) as manager:
            first = manager.register(self.first)
            second = manager.register(self.second, source="内部资料")
            a, b = first["skill_id"], second["skill_id"]
            self.assertNotEqual(a, b)
            self.assertEqual(first["digest"], second["digest"])
            self.assertEqual([row["source"] for row in manager.skills()], ["mirror-a", "内部资料"])
            for selector in ("guide", "GUIDE"):
                with self.assertRaisesRegex(ManagerError, "有歧义"):
                    manager.enable(selector, True)
                with self.assertRaisesRegex(ManagerError, "有歧义"):
                    installations(manager, selector)
            self.assertIsNone(manager.invoke("guide")["skill_id"])
            disabled = manager.invoke(b)
            self.assertEqual(disabled["skill_id"], b)
            self.assertEqual(disabled["error"], "Skill 已禁用")
            manager.enable(a, True)
            source = self.first / "SKILL.md"
            source.write_bytes(source.read_bytes().replace("最初正文".encode(), "修订正文".encode()))
            preview = manager.inspect_source(a)
            manager.refresh_reviewed(a, confirmed=True, review_sha256=preview["review_sha256"])
            called = manager.invoke(a)
            self.assertEqual(called["skill_id"], a)
            self.assertEqual(called["output"]["excerpt"], "修订正文")
            self.assertEqual(manager.detail(b), second)
            candidate = self.package("invalid-label")
            for label in (str(self.first), "../parent", "control\nline", " "):
                with self.subTest(label=label), self.assertRaises(ManagerError):
                    manager.register(candidate, source=label)
            copy = self.package("id-as-name", name=a)
            manager.register(copy)
            self.assertEqual(manager.detail(a)["folder"], str(self.first))
            manager.unregister(b)
            self.assertEqual(manager.detail("guide")["skill_id"], a)
        with Manager(self.home) as manager:
            self.assertEqual(manager.detail(a)["source"], "mirror-a")
            self.assertEqual(manager.call_log(disabled["id"])["skill_id"], b)

    def test_same_name_cannot_claim_another_project_copy(self):
        project_b = self.root / "project-b"
        project_b.mkdir()
        with Manager(self.home) as manager:
            a = manager.register(self.first)["skill_id"]
            b = manager.register(self.second)["skill_id"]
            for skill_id in (a, b):
                manager.enable(skill_id, True)
            plan = self.copy_to_project(manager, a, self.project)
            self.copy_to_project(manager, b, project_b)
            self.assertEqual(installations(manager, a)[0]["project"], str(self.project))
            self.assertEqual(installations(manager, b)[0]["project"], str(project_b))
            self.assertEqual(installation_status(manager, a, self.project)["status"], "consistent")
            self.assertEqual(installation_status(manager, b, self.project)["status"], "unknown")
            with self.assertRaisesRegex(ManagerError, "不允许更新"):
                update_plan(manager, b, self.project)
            with self.assertRaisesRegex(ManagerError, "没有受管安装记录"):
                uninstall(manager, b, self.project, confirmed=True)
            installed = Path(plan["destination"])
            with self.assertRaises(ManagerError):
                install_plan(manager, b, self.project)
            self.assertEqual((installed / "SKILL.md").read_bytes(), (self.first / "SKILL.md").read_bytes())
            # A missing copy still has an ownership record, which protects the target.
            (installed / "SKILL.md").unlink()
            installed.rmdir()
            with self.assertRaisesRegex(ManagerError, "已有同名 Skill 的安装记录"):
                install_plan(manager, b, self.project)
            self.assertEqual(uninstall(manager, a, self.project, confirmed=True)["skill_id"], a)
            manager.unregister(a)
            self.assertEqual(installations(manager, b)[0]["skill_id"], b)

    def test_legacy_migration_preserves_ownership_and_unresolved_history(self):
        with Manager(self.home) as manager:
            original = manager.register(self.first)
            manager.enable(original["skill_id"], True)
            manager.add_project(self.project)
            manager.select_project(self.project)
            plan = self.copy_to_project(manager, original["skill_id"], self.project)
            saved = manager.db.execute("SELECT ownership FROM project_installations").fetchone()[0]
            manager.db.executescript("""
                CREATE TABLE legacy_skills(
                    name TEXT PRIMARY KEY,name_key TEXT NOT NULL UNIQUE,folder TEXT NOT NULL,
                    path_key TEXT NOT NULL UNIQUE,metadata TEXT NOT NULL,instructions TEXT NOT NULL,
                    digest TEXT NOT NULL,enabled INTEGER NOT NULL,document_bytes BLOB,manifest TEXT);
                INSERT INTO legacy_skills SELECT name,name_key,folder,path_key,metadata,instructions,
                    digest,enabled,document_bytes,manifest FROM skills;
                DROP TABLE skills;
                ALTER TABLE legacy_skills RENAME TO skills;
                CREATE TABLE legacy_installations(
                    name TEXT NOT NULL,project_key TEXT NOT NULL,project TEXT NOT NULL,ownership TEXT NOT NULL,
                    PRIMARY KEY(name,project_key));
                INSERT INTO legacy_installations SELECT name,project_key,project,ownership FROM project_installations;
                DROP TABLE project_installations;
                ALTER TABLE legacy_installations RENAME TO project_installations;
                ALTER TABLE calls DROP COLUMN skill_id;
                INSERT INTO calls VALUES ('old','guide',strftime('%Y-%m-%dT%H:%M:%SZ','now'), '指令接收','{}','成功',
                    '{"excerpt":"历史正文"}',NULL,NULL);
            """)
        with Manager(self.home) as manager:
            migrated = manager.detail("guide")
            a = migrated["skill_id"]
            self.assertEqual(migrated, dict(original, skill_id=a, enabled=True))
            b = manager.register(self.second)["skill_id"]
            self.assertEqual(installations(manager, b), [])
            self.assertEqual(installations(manager, a)[0]["skill_id"], a)
            self.assertEqual(manager.db.execute("SELECT ownership FROM project_installations").fetchone()[0], saved)
            self.assertEqual(manager.current_project()["project"], str(self.project))
            self.assertIsNone(manager.call_log("old")["skill_id"])
            self.assertEqual(manager.call_log("old")["output"], {"excerpt": "历史正文"})
            self.assertEqual((Path(plan["destination"]) / "SKILL.md").read_bytes(), original["document_bytes"])
            manager.unregister(b)
            with self.assertRaisesRegex(ManagerError, "仍有项目安装记录"):
                manager.unregister(a)
        with Manager(self.home) as manager:
            self.assertEqual(manager.detail("guide")["skill_id"], a)
            self.assertEqual(manager.history()[0]["id"], "old")

    def test_console_selects_by_id_with_same_named_rows(self):
        with Manager(self.home) as manager:
            a = manager.register(self.first)["skill_id"]
            b = manager.register(self.second)["skill_id"]
        output = StringIO()
        with patch("builtins.input", side_effect=("2", "2", "4", "5", "0")), redirect_stdout(output):
            self.assertEqual(menu(self.home), 0)
        with Manager(self.home) as manager:
            self.assertFalse(manager.detail(a)["enabled"])
            self.assertTrue(manager.detail(b)["enabled"])
            self.assertEqual(manager.history()[0]["skill_id"], b)
        self.assertIn("Skill ID：" + b, output.getvalue())
        self.assertIn(str(self.second), output.getvalue())

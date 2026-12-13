"""Project listings and source previews with disposable local fixtures."""
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from p2a.manager import Manager, ManagerError
from p2a.project_skills import install, install_plan, installations


NAME = "inventory-guide"
DOCUMENT = b"---\nname: inventory-guide\ndescription: Local inventory guide\n---\nReview the checklist.\n"


class M3RegistryTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.home = self.root / "manager"
        self.first = self.root / "项目一"
        self.second = self.root / "项目二"
        self.source = self.root / NAME
        for directory in (self.first, self.second, self.source):
            directory.mkdir()
        self.put("SKILL.md", DOCUMENT)

    def put(self, relative, content):
        file = self.source / relative
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_bytes(content)
        return file

    def test_register_switch_and_clear_selection_across_reopens(self):
        with Manager(self.home) as manager:
            self.assertEqual(manager.projects(), [])
            self.assertIsNone(manager.current_project())
            for folder in (self.second, self.first, self.second):
                row = manager.add_project(folder)
                self.assertEqual(row["status"], "available")
                self.assertFalse(row["current"])
            self.assertEqual([row["project"] for row in manager.projects()],
                             sorted((str(self.first.resolve()), str(self.second.resolve())), key=os.path.normcase))
            self.assertTrue(manager.select_project(self.first)["current"])
        with Manager(self.home) as manager:
            self.assertEqual(manager.current_project()["project"], str(self.first.resolve()))
            self.assertEqual(manager.select_project(self.second)["project"], str(self.second.resolve()))
            self.assertEqual(sum(row["current"] for row in manager.projects()), 1)
        with Manager(self.home) as manager:
            self.assertEqual(manager.current_project()["project"], str(self.second.resolve()))
            manager.select_project(None)
        with Manager(self.home) as manager:
            self.assertIsNone(manager.current_project())
            self.assertEqual(len(manager.projects()), 2)

    def test_legacy_install_is_listed_and_project_removal_preserves_it(self):
        with Manager(self.home) as manager:
            manager.register(self.source)
            manager.enable(NAME, True)
            plan = install_plan(manager, NAME, self.first)
            install(manager, NAME, self.first, confirmed=True, review_sha256=plan["review_sha256"])
            existing = installations(manager)
            document = Path(existing[0]["destination"]) / "SKILL.md"
            with manager.db:
                manager.db.execute("DROP TABLE projects")
        with Manager(self.home) as manager:
            row, = manager.projects()
            self.assertEqual(row["project"], str(self.first.resolve()))
            self.assertEqual(row["installations"], 1)
            manager.select_project(self.first)
            manager.remove_project(self.first)
            self.assertIsNone(manager.current_project())
            self.assertEqual(manager.projects(), [])
            self.assertEqual(installations(manager), existing)
            self.assertEqual(document.read_bytes(), DOCUMENT)
        with Manager(self.home) as manager:
            self.assertEqual(manager.projects(), [])
            self.assertIsNone(manager.current_project())
            self.assertEqual(manager.add_project(self.first)["installations"], 1)
            self.assertEqual(installations(manager), existing)

    def test_missing_and_inaccessible_projects_remain_available_to_remove(self):
        with Manager(self.home) as manager:
            manager.add_project(self.first)
            manager.select_project(self.first)
            manager.add_project(self.second)
            self.second.rename(self.root / "renamed")
            with self.assertRaisesRegex(ManagerError, "已缺失"):
                manager.select_project(self.second)
            self.assertEqual(manager.current_project()["project"], str(self.first.resolve()))
            status = {row["project"]: row["status"] for row in manager.projects()}
            self.assertEqual(status[str(self.second)], "missing")
            with patch("p2a.manager.os.scandir", side_effect=PermissionError("test access denial")):
                row = manager.current_project()
                self.assertEqual(row["status"], "inaccessible")
                self.assertIn("test access denial", row["message"])
                with self.assertRaisesRegex(ManagerError, "无法访问"):
                    manager.select_project(self.first)
                manager.remove_project(self.first)
            manager.remove_project(self.second)
            self.assertEqual(manager.projects(), [])
            self.assertIsNone(manager.current_project())

    def test_reviewed_refresh_requires_confirmation_and_unchanged_source(self):
        resource = self.put("references/checklist.md", b"first")
        obsolete = self.put("assets/old.txt", b"obsolete")
        with Manager(self.home) as manager:
            original = manager.register(self.source)
            manager.enable(NAME, True)
            resource.write_bytes(b"second")
            obsolete.unlink()
            added = self.put("assets/new.txt", b"added")
            preview = manager.inspect_source(NAME)
            self.assertEqual(preview["added"], ["assets/new.txt"])
            self.assertEqual(preview["modified"], ["references/checklist.md"])
            self.assertEqual(preview["removed"], ["assets/old.txt"])
            with self.assertRaisesRegex(ManagerError, "需要预览"):
                manager.refresh_reviewed(NAME, confirmed=True)
            with self.assertRaisesRegex(ManagerError, "明确确认"):
                manager.refresh_reviewed(NAME, review_sha256=preview["review_sha256"])
            resource.write_bytes(b"third")
            with self.assertRaisesRegex(ManagerError, "预览后"):
                manager.refresh_reviewed(NAME, confirmed=True, review_sha256=preview["review_sha256"])
            self.assertEqual(manager.detail(NAME)["manifest"], original["manifest"])
            preview = manager.inspect_source(NAME)
            updated = manager.refresh_reviewed(NAME, confirmed=True, review_sha256=preview["review_sha256"])
            self.assertEqual(updated["manifest"], preview["manifest"])
            self.assertTrue(updated["enabled"])
            self.assertFalse(manager.inspect_source(NAME)["changed"])
            self.assertEqual(resource.read_bytes(), b"third")
            self.assertEqual(added.read_bytes(), b"added")
            self.assertFalse(obsolete.exists())

    def test_reviewed_refresh_rejects_concurrently_changed_snapshot(self):
        resource = self.put("references/checklist.md", b"first")
        with Manager(self.home) as manager:
            manager.register(self.source)
            resource.write_bytes(b"second")
            preview = manager.inspect_source(NAME)
            with Manager(self.home) as other:
                current = other.refresh(NAME, confirmed=True, expected_manifest=preview["manifest"])
            with self.assertRaisesRegex(ManagerError, "登记快照.*预览后"):
                manager.refresh_reviewed(NAME, confirmed=True, review_sha256=preview["review_sha256"])
            self.assertEqual(manager.detail(NAME), current)

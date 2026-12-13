"""Compare and update installed Skill copies in isolated project directories."""
import os
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

from p2a import project_skills
from p2a.manager import Manager, ManagerError
from p2a.project_skills import install, install_plan, installation_status, installations, uninstall, update, update_plan


class ProjectSkillStatusTests(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.root = Path(scratch.name).resolve()
        self.project = self.root / "project"
        self.project.mkdir()
        self.source = self.root / "guide-source"
        (self.source / "assets" / "nested").mkdir(parents=True)
        (self.source / "SKILL.md").write_bytes(b"---\nname: guide\ndescription: Test guide\n---\nOld instructions.\n")
        (self.source / "assets" / "nested" / "old.txt").write_bytes(b"old resource")
        self.manager = Manager(self.root / "manager")
        self.addCleanup(self.manager.db.close)
        self.manager.register(self.source)
        self.manager.enable("guide", True)
        self.destination = self.project / ".agents" / "skills" / "guide"

    def _install(self, project=None):
        project = project or self.project
        plan = install_plan(self.manager, "guide", project)
        install(self.manager, "guide", project, confirmed=True, review_sha256=plan["review_sha256"])

    def _status(self):
        return installation_status(self.manager, "guide", self.project)

    def _refresh_source(self):
        document = self.source / "SKILL.md"
        document.write_bytes(document.read_bytes().replace(b"Old instructions.", b"New instructions."))
        (self.source / "assets" / "nested" / "old.txt").unlink()
        (self.source / "references").mkdir()
        (self.source / "references" / "new.md").write_bytes(b"new resource")
        (self.source / "scripts").mkdir()
        (self.source / "scripts" / "never-run.py").write_bytes(b"raise RuntimeError('must stay inert')\n")
        self.manager.refresh("guide", confirmed=True)

    def _update(self, plan, confirmed=True, project=None):
        return update(self.manager, "guide", project or self.project, confirmed=confirmed,
                      review_sha256=plan["review_sha256"])

    def test_uninstalled_unowned_and_inaccessible_project_are_distinct(self):
        self.assertEqual(self._status()["status"], "uninstalled")
        self.assertEqual(self._status()["files"], [])
        self.assertFalse(self.destination.parent.exists())
        self.destination.mkdir(parents=True)
        foreign = self.destination / "SKILL.md"
        foreign.write_bytes(b"manual")
        self.assertEqual(self._status()["status"], "unknown")
        with self.assertRaises(ManagerError):
            update_plan(self.manager, "guide", self.project)
        self.assertEqual(foreign.read_bytes(), b"manual")
        self.assertEqual(installation_status(self.manager, "guide", self.root / "missing")["status"], "unknown")

    def test_status_checks_manifest_beyond_skill_document_and_enablement(self):
        self._install()
        self.manager.enable("guide", False)
        self.assertFalse(self._status()["enabled"])
        self.assertEqual(self._status()["status"], "consistent")
        self._refresh_source()
        self.assertEqual(self._status()["status"], "update_available")
        with self.assertRaisesRegex(ManagerError, "禁用"):
            update_plan(self.manager, "guide", self.project)
        self.manager.enable("guide", True)
        installed_resource = self.destination / "assets" / "nested" / "old.txt"
        installed_resource.unlink()
        installed_resource.parent.rmdir()
        self.assertEqual(self._status()["status"], "files_missing")
        self.assertEqual(self._status()["missing"], ["assets/nested", "assets/nested/old.txt"])
        with self.assertRaises(ManagerError):
            update_plan(self.manager, "guide", self.project)
        self.assertTrue((self.destination / "SKILL.md").is_file())
        self.project.rename(self.root / "relocated")
        self.assertEqual(self._status()["status"], "files_missing")
        self.assertIn(".", self._status()["missing"])

    def test_same_bytes_replacement_directory_and_extra_paths_refuse_update(self):
        self._install()
        self._refresh_source()
        preview = update_plan(self.manager, "guide", self.project)
        installed_resource = self.destination / "assets" / "nested" / "old.txt"
        replacement = self.root / "replacement"
        replacement.write_bytes(installed_resource.read_bytes())
        os.replace(replacement, installed_resource)
        self.assertEqual(self._status()["modified"], ["assets/nested/old.txt"])
        (self.destination / "unowned-empty").mkdir()
        (self.destination / ".user").write_bytes(b"extra")
        state = self._status()
        self.assertEqual(state["status"], "externally_modified")
        self.assertEqual(state["extra"], [".user", "unowned-empty"])
        with self.assertRaises(ManagerError):
            self._update(preview)
        self.assertEqual(installed_resource.read_bytes(), b"old resource")
        self.assertEqual((self.destination / ".user").read_bytes(), b"extra")
        self.assertTrue((self.destination / "unowned-empty").is_dir())
        self.assertEqual(list(self.destination.parents[1].glob(".p2a-update-*")), [])
        installed_resource.parent.rename(self.root / "original")
        installed_resource.parent.mkdir()
        self.assertEqual(self._status()["modified"], ["assets/nested"])

    def test_changed_hash_is_detected_with_same_length_and_timestamp(self):
        self._install()
        installed_resource = self.destination / "assets" / "nested" / "old.txt"
        info = installed_resource.stat()
        installed_resource.write_bytes(b"OLD resource")
        os.utime(installed_resource, ns=(info.st_atime_ns, info.st_mtime_ns))
        self.assertEqual(installed_resource.stat().st_mtime_ns, info.st_mtime_ns)
        state = self._status()
        self.assertEqual(state["status"], "externally_modified")
        self.assertEqual(state["modified"], ["assets/nested/old.txt"])

    def test_bad_ownership_is_unknown_and_cannot_be_overwritten(self):
        self._install()
        self._refresh_source()
        plan = update_plan(self.manager, "guide", self.project)
        with self.manager.db:
            self.manager.db.execute("UPDATE project_installations SET ownership='{}'")
        self.assertEqual(self._status()["status"], "unknown")
        with self.assertRaises(ManagerError):
            self._update(plan)
        self.assertIn(b"Old instructions.", (self.destination / "SKILL.md").read_bytes())

    @unittest.skipUnless(os.name == "nt", "project update uses verified Windows directory handles")
    def test_update_diff_confirmation_scope_and_subsequent_uninstall(self):
        self._install()
        other = self.root / "other"
        other.mkdir()
        self._install(other)
        initial = {item["project"]: item["installation_id"] for item in installations(self.manager)}
        old_document = (self.destination / "SKILL.md").read_bytes()
        self._refresh_source()
        plan = update_plan(self.manager, "guide", self.project)
        self.assertEqual(plan["added"], ["references/new.md", "scripts/never-run.py"])
        self.assertEqual(plan["changed"], ["SKILL.md"])
        self.assertEqual(plan["removed"], ["assets/nested/old.txt"])
        with self.assertRaisesRegex(ManagerError, "明确确认"):
            self._update(plan, confirmed=False)
        with self.assertRaisesRegex(ManagerError, "预览已变化"):
            self._update(plan, project=other)
        self.assertEqual((self.destination / "SKILL.md").read_bytes(), old_document)
        self.assertEqual(self._update(plan), plan)
        self.assertEqual(self._status()["status"], "consistent")
        self.assertEqual(installation_status(self.manager, "guide", other)["status"], "update_available")
        self.assertEqual((other / self.destination.relative_to(self.project) / "SKILL.md").read_bytes(), old_document)
        self.assertFalse((self.destination / "assets").exists())
        for item in plan["files"]:
            self.assertEqual((self.destination / item["path"]).read_bytes(),
                             (self.source / item["path"]).read_bytes())
        current = {item["project"]: item["installation_id"] for item in installations(self.manager)}
        self.assertNotEqual(initial[str(self.project)], current[str(self.project)])
        self.assertEqual(initial[str(other)], current[str(other)])
        with self.assertRaisesRegex(ManagerError, "安装记录已变化"):
            uninstall(self.manager, "guide", self.project, confirmed=True, installation_id=initial[str(self.project)])
        self.assertEqual(list(self.destination.parents[1].glob(".p2a-update-*")), [])
        uninstall(self.manager, "guide", self.project, confirmed=True)
        self.assertFalse(self.destination.exists())

    @unittest.skipUnless(os.name == "nt", "project update uses verified Windows directory handles")
    def test_source_change_or_refresh_after_preview_is_refused(self):
        self._install()
        self._refresh_source()
        plan = update_plan(self.manager, "guide", self.project)
        new_source = self.source / "references" / "new.md"
        new_source.write_bytes(b"changed again")
        with self.assertRaisesRegex(ManagerError, "来源已变更"):
            self._update(plan)
        self.manager.refresh("guide", confirmed=True)
        with self.assertRaisesRegex(ManagerError, "预览已变化"):
            self._update(plan)
        self.assertIn(b"Old instructions.", (self.destination / "SKILL.md").read_bytes())
        self.assertEqual(new_source.read_bytes(), b"changed again")

    @unittest.skipUnless(os.name == "nt", "project update uses verified Windows directory handles")
    def test_staging_publication_and_database_errors_preserve_old_copy(self):
        self._install()
        self._refresh_source()
        old_record = installations(self.manager)
        plan = update_plan(self.manager, "guide", self.project)
        old_document = (self.destination / "SKILL.md").read_bytes()
        old_resource = self.destination / "assets" / "nested" / "old.txt"
        move = project_skills._move_owned_directory

        def fail_publication(source, destination, identity):
            if source.name == "new":
                raise OSError("publication failure")
            return move(source, destination, identity)

        with patch("p2a.project_skills._write_new", side_effect=OSError("stage failure")):
            with self.assertRaisesRegex(ManagerError, "stage failure"):
                self._update(plan)
        with patch("p2a.project_skills._move_owned_directory", side_effect=fail_publication):
            with self.assertRaisesRegex(ManagerError, "publication failure"):
                self._update(plan)
        with self.manager.db:
            self.manager.db.execute("""CREATE TRIGGER test_abort_update BEFORE UPDATE ON project_installations
                BEGIN SELECT RAISE(ABORT,'database failure'); END""")
        with self.assertRaisesRegex(ManagerError, "database failure"):
            self._update(plan)
        with self.manager.db:
            self.manager.db.execute("DROP TRIGGER test_abort_update")
        self.assertEqual(installations(self.manager), old_record)
        self.assertEqual((self.destination / "SKILL.md").read_bytes(), old_document)
        self.assertEqual(old_resource.read_bytes(), b"old resource")
        self.assertEqual(self._status()["status"], "update_available")
        self.assertEqual(list(self.destination.parents[1].glob(".p2a-update-*")), [])
        self.assertEqual(self._update(plan), plan)

    @unittest.skipUnless(os.name == "nt", "project update uses verified Windows directory handles")
    def test_foreign_destination_appearing_during_publication_is_preserved(self):
        self._install()
        self._refresh_source()
        old_record = installations(self.manager)
        old_document = (self.destination / "SKILL.md").read_bytes()
        plan = update_plan(self.manager, "guide", self.project)
        move = project_skills._move_owned_directory

        def insert_foreign_copy(source, destination, identity):
            if source.name == "new":
                destination.mkdir()
                (destination / "SKILL.md").write_bytes(b"foreign copy")
            return move(source, destination, identity)

        with patch("p2a.project_skills._move_owned_directory", side_effect=insert_foreign_copy):
            with self.assertRaisesRegex(ManagerError, "保留的更新目录"):
                self._update(plan)
        self.assertEqual((self.destination / "SKILL.md").read_bytes(), b"foreign copy")
        self.assertEqual(self._status()["status"], "externally_modified")
        self.assertEqual(installations(self.manager), old_record)
        backups = list(self.destination.parents[1].glob(".p2a-update-*/old/SKILL.md"))
        self.assertEqual(len(backups), 1)
        self.assertEqual(backups[0].read_bytes(), old_document)

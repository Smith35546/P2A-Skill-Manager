"""Project filesystem operations against isolated trusted fixtures."""
from concurrent.futures import ThreadPoolExecutor
import hashlib
import os
from pathlib import Path
import subprocess
import tempfile
from threading import Barrier
import unittest
from unittest.mock import patch

from p2a.manager import Manager, ManagerError
from p2a import project_skills
from p2a.project_skills import install, install_plan, installations, uninstall


class ProjectInstallationTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.home = self.root / "manager"
        self.project = self.root / "project"
        self.source = self.project / "source"
        (self.source / "assets" / "nested").mkdir(parents=True)
        self.document = self.source / "SKILL.md"
        self.document.write_bytes(b"\xef\xbb\xbf---\r\nname: guide\r\ndescription: local guide\r\n---\r\nKeep the sample inert.\r\n")
        self.asset = self.source / "assets" / "nested" / "example.bin"
        self.asset.write_bytes(b"\x00\xff\x01\x7f")
        self.destination = self.project / ".agents" / "skills" / "guide"

    def _register_enabled(self, manager):
        manager.register(self.source)
        manager.enable("guide", True)

    def _install(self, manager):
        plan = install_plan(manager, "guide", self.project)
        return install(manager, "guide", self.project, confirmed=True, review_sha256=plan["review_sha256"])

    def test_preview_confirmation_persistence_and_exact_bytes(self):
        with Manager(self.home) as manager:
            with self.assertRaises(ManagerError):
                install_plan(manager, "guide", self.project)
            manager.register(self.source)
            with self.assertRaisesRegex(ManagerError, "禁用"):
                install_plan(manager, "guide", self.project)
            manager.enable("guide", True)
            plan = install_plan(manager, "GUIDE", self.project)
            self.assertEqual(Path(plan["destination"]), self.destination)
            self.assertEqual(installations(manager), [])
            self.assertFalse(self.destination.parent.parent.exists())
            for path in ("SKILL.md", "assets/nested/example.bin"):
                raw = (self.source / path).read_bytes()
                self.assertIn(dict(path=path, size=len(raw), sha256=hashlib.sha256(raw).hexdigest()), plan["files"])
            for arguments in ({}, {"confirmed": True}, {"confirmed": True, "review_sha256": "0" * 64}):
                with self.subTest(arguments=arguments), self.assertRaises(ManagerError):
                    install(manager, "guide", self.project, **arguments)
            self.assertFalse(self.destination.parent.parent.exists())
            self.assertEqual(install(manager, "guide", self.project, confirmed=True,
                                     review_sha256=plan["review_sha256"]), plan)
        with Manager(self.home) as manager:
            self.assertEqual(len(installations(manager, "GUIDE")), 1)
            self.assertEqual(installations(manager)[0]["files"], plan["files"])
            for item in plan["files"]:
                path = item["path"]
                self.assertEqual((self.destination / path).read_bytes(), (self.source / path).read_bytes())
            with self.assertRaises(ManagerError):
                manager.unregister("guide")
            manager.enable("guide", False)
            with self.assertRaises(ManagerError):
                uninstall(manager, "guide", self.project)
            result = uninstall(manager, "guide", self.project, confirmed=True)
            self.assertEqual(set(result["removed"]), {".", "SKILL.md", "assets", "assets/nested",
                                                      "assets/nested/example.bin"})
            self.assertEqual(result["preserved"] + result["missing"] + result["blocked"], [])
            self.assertFalse(self.destination.exists())
            self.assertTrue(self.document.is_file())
            self.assertEqual(installations(manager), [])
            manager.unregister("guide")

    def test_changed_source_stale_preview_and_changed_project(self):
        with Manager(self.home) as manager:
            self._register_enabled(manager)
            original_plan = install_plan(manager, "guide", self.project)
            self.asset.write_bytes(b"changed")
            with self.assertRaisesRegex(ManagerError, "来源已变更"):
                install(manager, "guide", self.project, confirmed=True, review_sha256=original_plan["review_sha256"])
            manager.refresh("guide", confirmed=True)
            with self.assertRaisesRegex(ManagerError, "预览已变化"):
                install(manager, "guide", self.project, confirmed=True, review_sha256=original_plan["review_sha256"])
            plan = install_plan(manager, "guide", self.project)
            separate = self.root / "separate"
            separate.mkdir()
            with self.assertRaisesRegex(ManagerError, "预览已变化"):
                install(manager, "guide", separate, confirmed=True, review_sha256=plan["review_sha256"])
            self.assertFalse((separate / ".agents").exists())
            self.assertFalse(self.destination.exists())

    def test_codex_incompatible_names_remain_locally_registered(self):
        with Manager(self.home) as manager:
            for name in ("中文名称", "with space", "Uppercase", "-start", "end-",
                         "two--hyphens", "underscore_name", "a" * 65):
                with self.subTest(name=name):
                    raw = f"---\nname: {name}\ndescription: Demo\n---\nDemo.\n".encode("utf-8")
                    folder = self.root / name
                    folder.mkdir()
                    document = folder / "SKILL.md"
                    document.write_bytes(raw)
                    self.assertEqual(manager.register(folder)["name"], name)
                    manager.enable(name, True)
                    with self.assertRaisesRegex(ManagerError, "示例：stock-note"):
                        install_plan(manager, name, self.project)
                    with self.assertRaisesRegex(ManagerError, "示例：stock-note"):
                        install(manager, name, self.project, confirmed=True, review_sha256="0" * 64)
                    self.assertEqual(manager.detail(name)["name"], name)
                    self.assertEqual(document.read_bytes(), raw)
            self.assertFalse((self.project / ".agents").exists())
            self.assertEqual(installations(manager), [])

    def test_approved_bytes_are_not_reread_during_copy(self):
        with Manager(self.home) as manager:
            self._register_enabled(manager)
            previous = self.asset.read_bytes()
            original_copy = project_skills._copy

            def change_after_review(*args):
                self.asset.write_bytes(b"changed after review")
                return original_copy(*args)

            with patch("p2a.project_skills._copy", side_effect=change_after_review):
                self._install(manager)
            self.assertEqual((self.destination / self.asset.relative_to(self.source)).read_bytes(), previous)

    def test_case_collision_and_unowned_destination_preserved(self):
        foreign = self.destination.with_name("GUIDE")
        foreign.mkdir(parents=True)
        unowned = foreign / "SKILL.md"
        unowned.write_bytes(b"unowned")
        with Manager(self.home) as manager:
            self._register_enabled(manager)
            with self.assertRaisesRegex(ManagerError, "大小写冲突"):
                install_plan(manager, "guide", self.project)
            with self.assertRaisesRegex(ManagerError, "没有受管安装记录"):
                uninstall(manager, "guide", self.project, confirmed=True)
        self.assertEqual(unowned.read_bytes(), b"unowned")

    def test_same_metadata_name_in_differently_named_folder_is_refused(self):
        manual = self.destination.with_name("manual")
        manual.mkdir(parents=True)
        (manual / "SKILL.md").write_bytes(self.document.read_bytes().replace(b"guide\r\n", b"GUIDE\r\n"))
        with Manager(self.home) as manager:
            self._register_enabled(manager)
            with self.assertRaisesRegex(ManagerError, "项目中已有同名 Skill"):
                install_plan(manager, "guide", self.project)
        self.assertTrue((manual / "SKILL.md").is_file())
        self.assertFalse(self.destination.exists())

    def test_unsafe_or_global_and_source_overlap_rejected(self):
        with Manager(self.home) as manager:
            self._register_enabled(manager)
            for root in (Path.home(), self.project / ".." / "project", self.home, self.source,
                         Path(self.root.anchor)):
                with self.subTest(root=root), self.assertRaises(ManagerError):
                    install_plan(manager, "guide", root)
            with patch.dict(os.environ, CODEX_HOME=str(self.project)):
                with self.assertRaises(ManagerError):
                    install_plan(manager, "guide", self.project)
        self.assertFalse(self.destination.parent.parent.exists())

    def test_uninstall_preserves_changed_same_bytes_replacement_and_added_files(self):
        extra = self.source / "assets" / "extra.txt"
        extra.write_bytes(b"delete me before uninstall")
        with Manager(self.home) as manager:
            self._register_enabled(manager)
            self._install(manager)
            edited = self.destination / "SKILL.md"
            edited.write_bytes(b"manually edited")
            same_bytes = self.destination / self.asset.relative_to(self.source)
            replacement = self.root / "same-bytes"
            replacement.write_bytes(same_bytes.read_bytes())
            os.replace(replacement, same_bytes)
            (self.destination / extra.relative_to(self.source)).unlink()
            added = self.destination / "user.txt"
            added.write_bytes(b"added by user")
            result = uninstall(manager, "guide", self.project, confirmed=True)
            self.assertEqual(result["blocked"], [])
            self.assertEqual(result["missing"], ["assets/extra.txt"])
            self.assertEqual(result["removed"], [])
            self.assertIn("SKILL.md", result["preserved"])
            self.assertIn("assets/nested/example.bin", result["preserved"])
            self.assertEqual(edited.read_bytes(), b"manually edited")
            self.assertEqual(same_bytes.read_bytes(), self.asset.read_bytes())
            self.assertEqual(added.read_bytes(), b"added by user")
            self.assertEqual(installations(manager), [])

    def test_replaced_destination_directory_preserved(self):
        with Manager(self.home) as manager:
            self._register_enabled(manager)
            self._install(manager)
            self.destination.rename(self.root / "original")
            self.destination.mkdir()
            replacement = self.destination / "SKILL.md"
            replacement.write_bytes(self.document.read_bytes())
            result = uninstall(manager, "guide", self.project, confirmed=True)
            self.assertEqual(result["removed"], [])
            self.assertEqual(result["blocked"], [])
            self.assertIn("SKILL.md", result["preserved"])
            self.assertEqual(replacement.read_bytes(), self.document.read_bytes())

    def test_reparse_parent_is_rejected_and_target_contents_preserved(self):
        outside = self.root / "outside"
        outside.mkdir()
        untouched = outside / "sample"
        untouched.write_bytes(b"outside the project")
        parent = self.project / ".agents"
        if os.name == "nt":
            result = subprocess.run(["cmd.exe", "/d", "/c", "mklink", "/J", str(parent), str(outside)],
                                    capture_output=True, check=False)
            if result.returncode and b"access is denied" in (result.stderr + result.stdout).lower():
                self.skipTest("Windows process denied junction creation")
            self.assertEqual(result.returncode, 0, result.stderr)
            self.addCleanup(parent.rmdir)
        else:
            parent.symlink_to(outside, target_is_directory=True)
        with Manager(self.home) as manager:
            self._register_enabled(manager)
            with self.assertRaisesRegex(ManagerError, "重解析点"):
                install_plan(manager, "guide", self.project)
        self.assertEqual(list(outside.iterdir()), [untouched])
        self.assertEqual(untouched.read_bytes(), b"outside the project")

    def test_local_links_stay_inside_selected_manifest(self):
        references = self.source / "references"
        references.mkdir()
        guide = references / "guide.md"
        guide.write_text("[asset](../assets/nested/example.bin) [external](https://example.com/docs)\n",
                         encoding="utf-8")
        with self.document.open("ab") as stream:
            stream.write(b"[guide][ref]\r\n\r\n[ref]: references/guide.md\r\n")
        with Manager(self.home) as manager:
            self._register_enabled(manager)
            plan = install_plan(manager, "guide", self.project)
            self.assertIn("references/guide.md", [item["path"] for item in plan["files"]])
            for link in ("[outside](../../private.txt)", "[outside](%2e%2e/%2e%2e/private.txt)",
                         "[outside]: file:///private.txt", "[outside](<C:\\private.txt>)", "[missing](absent.md)"):
                with self.subTest(link=link):
                    guide.write_text(link, encoding="utf-8")
                    manager.refresh("guide", confirmed=True)
                    with self.assertRaisesRegex(ManagerError, "引用"):
                        install_plan(manager, "guide", self.project)
            self.assertFalse(self.destination.exists())

    def test_missing_recorded_project_allows_ownership_cleanup_without_writes(self):
        renamed = self.root / "relocated-project"
        with Manager(self.home) as manager:
            self._register_enabled(manager)
            plan = self._install(manager)
            self.project.rename(renamed)
            result = uninstall(manager, "guide", self.project, confirmed=True)
            self.assertFalse(self.project.exists())
            self.assertEqual(result["removed"] + result["blocked"], [])
            self.assertTrue({item["path"] for item in plan["files"]}.issubset(result["missing"]))
            self.assertEqual(installations(manager), [])
            self.assertTrue((renamed / self.destination.relative_to(self.project) / "SKILL.md").is_file())
            manager.unregister("guide")

    def test_uninstall_sharing_failure_can_be_retried(self):
        with Manager(self.home) as manager:
            self._register_enabled(manager)
            self._install(manager)
            original_remove = project_skills._remove_file

            def fail_document(path, expected):
                if path.name == "SKILL.md":
                    raise PermissionError("test sharing violation")
                return original_remove(path, expected)

            with patch("p2a.project_skills._remove_file", side_effect=fail_document):
                result = uninstall(manager, "guide", self.project, confirmed=True)
            self.assertEqual(result["blocked"], ["SKILL.md"])
            self.assertEqual(len(installations(manager)), 1)
            with self.assertRaises(ManagerError):
                manager.unregister("guide")
            result = uninstall(manager, "guide", self.project, confirmed=True)
            self.assertEqual(result["blocked"], [])
            self.assertIn("SKILL.md", result["removed"])
            self.assertEqual(installations(manager), [])

    def test_stale_uninstall_confirmation_does_not_remove_reinstallation(self):
        with Manager(self.home) as manager:
            self._register_enabled(manager)
            self._install(manager)
            original = installations(manager)[0]["installation_id"]
            uninstall(manager, "guide", self.project, confirmed=True, installation_id=original)
            self._install(manager)
            current = installations(manager)[0]["installation_id"]
            self.assertNotEqual(original, current)
            with self.assertRaisesRegex(ManagerError, "安装记录已变化"):
                uninstall(manager, "guide", self.project, confirmed=True, installation_id=original)
            self.assertTrue((self.destination / "SKILL.md").exists())
            uninstall(manager, "guide", self.project, confirmed=True, installation_id=current)
            self.assertFalse(self.destination.exists())

    def test_failed_copy_rolls_back_new_files_and_leaves_no_installation(self):
        with Manager(self.home) as manager:
            self._register_enabled(manager)
            original_write = project_skills._write_new

            def fail_document(path, content, relative, ownership):
                if path.name == "SKILL.md":
                    raise OSError("test write failure")
                return original_write(path, content, relative, ownership)

            with patch("p2a.project_skills._write_new", side_effect=fail_document):
                with self.assertRaisesRegex(ManagerError, "test write failure"):
                    self._install(manager)
            self.assertFalse(self.destination.exists())
            self.assertEqual(installations(manager), [])
            self._install(manager)
            self.assertTrue(self.destination.is_dir())

    def test_two_requests_cannot_overwrite_destination(self):
        with Manager(self.home) as manager:
            self._register_enabled(manager)
        start = Barrier(2, timeout=10)

        def try_install():
            with Manager(self.home) as manager:
                plan = install_plan(manager, "guide", self.project)
                start.wait()
                try:
                    install(manager, "guide", self.project, confirmed=True, review_sha256=plan["review_sha256"])
                except ManagerError:
                    return False
                return True

        with ThreadPoolExecutor(max_workers=2) as pool:
            results = [pool.submit(try_install) for _ in range(2)]
            self.assertCountEqual([result.result(timeout=15) for result in results], [True, False])
        with Manager(self.home) as manager:
            self.assertEqual(len(installations(manager)), 1)
        self.assertEqual((self.destination / "SKILL.md").read_bytes(), self.document.read_bytes())

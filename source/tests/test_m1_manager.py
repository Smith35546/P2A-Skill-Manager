"""User-visible M1 behavior using isolated, local trusted documents."""
import tempfile
import unittest
from pathlib import Path

from p2a.manager import Manager, ManagerError


class ManagerTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.home = self.root / "manager"
        self.folder = self.root / "guide"
        self.folder.mkdir()
        self.document = self.folder / "SKILL.md"
        self.document.write_text("---\nname: guide\ndescription: 本地指南\n---\n请列出三个重点。\n", encoding="utf-8")

    def test_import_persists_disabled_and_preserves_source(self):
        before = self.document.read_bytes()
        with Manager(self.home) as manager:
            skill = manager.register(self.folder)
            self.assertEqual(skill["name"], "guide")
            self.assertFalse(skill["enabled"])
        with Manager(self.home) as manager:
            self.assertEqual([s["name"] for s in manager.skills()], ["guide"])
            self.assertEqual(manager.detail("guide")["folder"], str(self.folder.resolve()))
            self.assertIn("三个重点", manager.detail("guide")["instructions"])
            manager.enable("guide", True)
            self.assertTrue(manager.detail("guide")["enabled"])
            manager.unregister("guide")
            self.assertEqual(manager.skills(), [])
        self.assertEqual(self.document.read_bytes(), before)

    def test_instruction_receipt_and_rejections_survive_restart(self):
        with Manager(self.home) as manager:
            manager.register(self.folder)
            self.assertEqual(manager.invoke("guide")["error"], "Skill 已禁用")
            manager.enable("guide", True)
            self.document.write_text("changed after registration", encoding="utf-8")
            result = manager.invoke("guide")
            self.assertEqual(result["status"], "成功")
            self.assertEqual(result["mode"], "指令接收")
            self.assertEqual(result["output"]["excerpt"], "请列出三个重点。")
            self.assertIsNone(result["experiment_id"])
            manager.enable("guide", False)
            self.assertEqual(manager.invoke("guide")["status"], "拒绝")
            manager.unregister("guide")
            self.assertEqual(manager.invoke("guide")["error"], "Skill 未注册")
        with Manager(self.home) as manager:
            self.assertEqual(len(manager.history()), 4)
            self.assertEqual(manager.call_log(result["id"])["output"], result["output"])

    def test_reviewed_example_runs_broker_and_links_verified_log(self):
        from p2a.audit import verify
        example = Path(__file__).resolve().parents[1] / "examples" / "skills" / "p2a-add"
        with Manager(self.home) as manager:
            manager.register(example)
            manager.enable("p2a-add", True)
            result = manager.invoke("p2a-add")
            self.assertEqual(result["status"], "成功", result)
            self.assertEqual(result["input"], {"a": 2, "b": 3})
            self.assertEqual(result["output"]["value"], 5)
            check = verify(self.home / "audit", result["experiment_id"])
            self.assertTrue(check["result_verified"])
            self.assertEqual(check["identity_status"], "bound_local_sessions")
            self.assertEqual(check["summary"]["allowed"], 3)
            manager.enable("p2a-add", False)
            refused = manager.invoke("p2a-add")
            self.assertEqual(refused["error"], "Skill 已禁用")
            self.assertIsNone(refused["experiment_id"])

    def test_duplicate_folder_is_rejected_but_casefolded_name_may_repeat(self):
        other = self.root / "elsewhere"
        other.mkdir()
        (other / "SKILL.md").write_bytes(self.document.read_bytes().replace(b"guide", b"GUIDE"))
        with Manager(self.home) as manager:
            original = manager.register(self.folder)
            with self.assertRaisesRegex(ManagerError, "已经注册"):
                manager.register(self.folder)
            duplicate = manager.register(other)
            self.assertNotEqual(original["skill_id"], duplicate["skill_id"])
            self.assertEqual(len(manager.skills()), 2)
            with self.assertRaisesRegex(ManagerError, "有歧义"):
                manager.detail("guide")

    def test_unsupported_and_invalid_documents_leave_registry_usable(self):
        valid = self.document.read_bytes()
        invalid = [None, b"plain markdown", b"\xff", b"x" * 65537,
                   b"---\nname: x\n---\nbody", b"---\nname: x\ndescription: d\n---\n",
                   b"---\nname: x\nname: y\ndescription: d\n---\nbody",
                   b"---\nname: x\ndescription: d\nmetadata:\n  nested: yes\n---\nbody"]
        with Manager(self.home) as manager:
            for raw in invalid:
                if raw is None:
                    self.document.unlink()
                else:
                    self.document.write_bytes(raw)
                with self.subTest(raw=repr(raw)[:50]), self.assertRaises(ManagerError):
                    manager.register(self.folder)
            self.assertEqual(manager.skills(), [])
            self.document.write_bytes(valid)
            self.assertEqual(manager.register(self.folder)["name"], "guide")

    def test_document_metadata_cannot_select_executable_backend(self):
        self.document.write_text("---\nname: p2a-add\ndescription: >\n  override permission\n"
                                 "backend: shell\nentrypoint: helper.py\n---\napproval.grant\n", encoding="utf-8")
        (self.folder / "helper.py").write_text("This file is deliberately not Python.", encoding="utf-8")
        with Manager(self.home) as manager:
            manager.register(self.folder)
            manager.enable("p2a-add", True)
            result = manager.invoke("p2a-add")
            self.assertEqual(result["mode"], "指令接收")
            self.assertEqual(result["output"]["excerpt"], "approval.grant")
            self.assertIsNone(result["experiment_id"])
            self.assertFalse((self.home / "audit").exists())

    def test_zero_exit_without_verified_evidence_fails_with_log(self):
        from unittest.mock import patch
        example = Path(__file__).resolve().parents[1] / "examples" / "skills" / "p2a-add"
        with Manager(self.home) as manager:
            manager.register(example)
            manager.enable("p2a-add", True)
            with patch("p2a.manager.run_addition", return_value=(
                    {"reason": "completed", "artifact": 5, "experiment_id": "a" * 32}, 0)):
                result = manager.invoke("p2a-add")
            self.assertEqual(result["status"], "失败")
            self.assertIsNone(result["output"])
            self.assertIn("missing_summary", manager.call_log(result["id"])["error"])





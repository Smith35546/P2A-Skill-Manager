"""Drive the actual M2 terminal entry point from fresh processes."""
import hashlib
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import unittest


class M2MenuTests(unittest.TestCase):
    def test_search_review_install_disable_and_uninstall(self):
        source = Path(__file__).resolve().parents[1]
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp).resolve()
            store = root / "store"
            folder = root / "sample"
            project = root / "project"
            document = folder / "SKILL.md"
            resource = folder / "references" / "tip.txt"
            resource.parent.mkdir(parents=True)
            project.mkdir()
            raw = b"\xef\xbb\xbf" + ("---\r\nname: inventory\r\ndescription: 库存交接指南\r\n"
                                     "metadata:\r\n  provider: demo\r\n---\r\n请核对库存。\r\n").encode("utf-8")
            document.write_bytes(raw)
            resource.write_bytes(b"original\r\n")
            (folder / ".env").write_bytes(b"ignore")
            destination = project / ".agents" / "skills" / "inventory"
            command = [sys.executable, "-X", "utf8", "-I", "-S", str(source / "main.py"),
                       "manager", "--store", str(store)]

            def session(*steps):
                result = subprocess.run(command, input="\n".join(steps) + "\n", cwd=root,
                                        capture_output=True, encoding="utf-8", timeout=35,
                                        env={**os.environ, "PYTHONIOENCODING": "utf-8"})
                self.assertEqual(result.returncode, 0, result.stderr)
                return result.stdout

            first = session("1", str(folder), "9", "库存", "2", "1", "3", "10", "11", str(project), "12", "4", "0")
            for token in ("P2A M2", "搜索：库存", "references/tip.txt", "来源与登记快照一致", "Skill 已禁用", "已启用"):
                self.assertIn(token, first)
            self.assertIn(hashlib.sha256(raw).hexdigest(), first)
            self.assertFalse(destination.exists())

            resource.write_bytes(b"updated\r\n")
            refused = session("2", "1", "11", str(project), "12", "10", "否", "12", "0")
            self.assertGreaterEqual(refused.count("来源已变更"), 2, refused)
            self.assertIn("修改：references/tip.txt", refused)
            self.assertFalse(destination.exists())

            installed = session("2", "1", "10", "是", "11", str(project), "12", "否", "12", "是", "13", "0")
            self.assertNotIn("操作未完成", installed)
            self.assertIn("已更新登记快照", installed)
            self.assertEqual(len(re.findall(r"安装预览 SHA-256：[a-f0-9]{64}", installed)), 2)
            self.assertEqual(installed.count("已安装到所选项目"), 1)
            self.assertIn(str(destination), installed)
            self.assertEqual((destination / "SKILL.md").read_bytes(), raw)
            self.assertEqual((destination / "references" / "tip.txt").read_bytes(), b"updated\r\n")
            self.assertFalse((destination / ".env").exists())
            user_file = destination / "user-note.txt"
            user_file.write_bytes(b"user-owned\r\n")
            changed_installed_document = raw + b"\r\nlocally edited\r\n"
            (destination / "SKILL.md").write_bytes(changed_installed_document)

            disabled = session("2", "1", "7", "3", "0")
            self.assertIn("该 Skill 已在 P2A 中禁用，但仍存在已安装的 Codex 项目副本。"
                          "若希望 Codex 不再发现它，请进入项目安装记录并确认卸载。", disabled)
            for token in ("P2A 登记状态：已登记", "P2A 启用状态：已禁用", "Codex 项目受管副本",
                          str(destination), "当前 SKILL.md：存在", "14 确认卸载"):
                self.assertIn(token, disabled)
            self.assertEqual((destination / "SKILL.md").read_bytes(), changed_installed_document)

            saved_document = (destination / "SKILL.md").rename(root / "saved-skill.md")
            absent = session("2", "1", "4", "7", "3", "0")
            for token in ("P2A 启用状态：已禁用", "当前 SKILL.md：未找到", "仍有项目安装记录", "14 确认卸载"):
                self.assertIn(token, absent)
            self.assertNotIn("仍存在已安装的 Codex 项目副本", absent)
            self.assertFalse((destination / "SKILL.md").exists())
            self.assertEqual(saved_document.read_bytes(), changed_installed_document)
            saved_document.rename(destination / "SKILL.md")

            uninstalled = session("2", "1", "7", "8", "是", "14", "1", "否", "13", "14", "1", "是", "13", "8", "是", "0")
            for token in ("仍有项目安装记录", "请先卸载", "Codex 仍可能发现该 Skill", "卸载完成",
                          "暂无项目安装记录", "已取消注册"):
                self.assertIn(token, uninstalled)
            self.assertEqual(user_file.read_bytes(), b"user-owned\r\n")
            self.assertEqual((destination / "SKILL.md").read_bytes(), changed_installed_document)
            self.assertFalse((destination / "references" / "tip.txt").exists())
            self.assertEqual(document.read_bytes(), raw)
            self.assertEqual(resource.read_bytes(), b"updated\r\n")

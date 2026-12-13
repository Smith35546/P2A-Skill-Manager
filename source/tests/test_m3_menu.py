"""Verify project switching and the two update confirmations at the CLI."""
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


class M3MenuTests(unittest.TestCase):
    def test_two_projects_refresh_update_and_remove(self):
        source = Path(__file__).resolve().parents[1]
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp).resolve()
            folder = root / "origin"
            first_project, second_project = root / "project-a", root / "project-b"
            for directory in (folder, first_project, second_project):
                directory.mkdir()
            document = folder / "SKILL.md"
            initial = "---\nname: m3-demo\ndescription: 安装测试\n---\n旧指令。\n"
            revised = initial.replace("旧指令", "新指令")
            document.write_bytes(initial.encode())
            command = [sys.executable, "-X", "utf8", "-I", "-S", str(source / "main.py"),
                       "manager", "--store", str(root / "store")]

            def session(*steps):
                result = subprocess.run(command, input="\n".join(steps) + "\n", cwd=root,
                                        capture_output=True, encoding="utf-8", timeout=30)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertNotIn("操作未完成", result.stdout)
                return result.stdout

            installed = session("1", str(folder), "4", "11", str(first_project), "12", "是",
                                "15", "1", str(second_project), "11", "2", "12", "是", "0")
            self.assertEqual(installed.count("已安装到所选项目"), 2)
            first_copy = first_project / ".agents" / "skills" / "m3-demo" / "SKILL.md"
            second_copy = second_project / ".agents" / "skills" / "m3-demo" / "SKILL.md"
            self.assertEqual(first_copy.read_bytes(), initial.encode())
            self.assertEqual(second_copy.read_bytes(), initial.encode())

            document.write_bytes(revised.encode())
            declined = session("2", "1", "10", "否", "10", "是", "16", "否", "0")
            self.assertEqual(declined.count("已更新登记快照"), 1)
            self.assertIn("已安装但存在可用更新", declined)
            self.assertIn(str(second_copy.parent), declined)
            self.assertNotIn("已更新所选项目", declined)
            self.assertEqual(second_copy.read_bytes(), initial.encode())

            updated = session("11", "1", "2", "1", "16", "是",
                              "15", "2", "2", "3", "15", "3", "1", "是", "0")
            for token in ("已更新所选项目", str(first_copy.parent), "已修改：SKILL.md",
                          "已安装且与登记版本一致", "已安装但存在可用更新",
                          "已移出项目列表"):
                self.assertIn(token, updated)
            self.assertEqual(first_copy.read_bytes(), revised.encode())
            self.assertEqual(second_copy.read_bytes(), initial.encode())
            self.assertEqual(document.read_bytes(), revised.encode())

            retained = session("2", "1", "3", "11", "1", "14", "2", "是", "0")
            self.assertIn("卸载完成", retained)
            self.assertTrue(first_copy.exists())
            self.assertFalse(second_copy.exists())

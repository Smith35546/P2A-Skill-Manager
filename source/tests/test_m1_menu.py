"""Drive the actual Chinese menu from a fresh process with a disposable store."""
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


class ManagerMenuTests(unittest.TestCase):
    def test_chinese_console_end_to_end(self):
        root = Path(__file__).resolve().parents[1]
        with tempfile.TemporaryDirectory() as temp:
            command = [sys.executable, "-X", "utf8", "-I", "-S", str(root / "main.py"),
                       "manager", "--store", temp]
            def session(keys):
                result = subprocess.run(command, input=keys, cwd=temp, capture_output=True,
                                        encoding="utf-8", timeout=55,
                                        env={**os.environ, "PYTHONIOENCODING": "utf-8"})
                self.assertEqual(result.returncode, 0, result.stderr)
                return result.stdout
            first = session("1\n\n3\n4\n5\n6\n1\n7\n5\n0\n")
            for token in ("可信加法 Mock", "文件夹", "调用状态：成功", '"value": 5',
                          "request_allowed", "调用状态：拒绝", "Skill 已禁用"):
                self.assertIn(token, first)
            second = session("2\n1\n3\n8\n是\n0\n")
            for token in ("p2a-add", "已禁用", "已取消注册"):
                self.assertIn(token, second)


import os
from pathlib import Path
import subprocess
import sys
import unittest


@unittest.skipUnless(os.name == "nt", "Windows menu")
class Console(unittest.TestCase):
    def test_menu_readonly_check_and_exit_with_chinese(self):
        root = Path(__file__).resolve().parents[1]
        result = subprocess.run([sys.executable, "-X", "utf8", "-I", "-S", str(root / "main.py"), "menu"],
                                input="4\n0\n", capture_output=True, text=True, encoding="utf-8", timeout=5)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("透明宿主测试台", result.stdout)
        self.assertIn("系统级断网：未启用", result.stdout)


if __name__ == "__main__":
    unittest.main()

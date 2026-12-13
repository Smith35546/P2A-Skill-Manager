"""Exercise the release entry point without downloading or installing components."""
import hashlib
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from plugins import build_marketplace

SOURCE = Path(__file__).resolve().parents[1]


class OfflineBuild(unittest.TestCase):
    def build(self, source, dest):
        return subprocess.run([sys.executable, "-I", "-S", "-B",
                              str(source/"plugins/build_marketplace.py"), str(dest), "--with-tokenizer"],
                              capture_output=True, timeout=15)

    def test_incompatible_platform_refused_before_copy(self):
        with tempfile.TemporaryDirectory() as tmp, patch("sysconfig.get_platform", return_value="linux-x86_64"):
            dest = Path(tmp, "market")
            with self.assertRaisesRegex(ValueError, "CPython"):
                build_marketplace.build(dest, with_tokenizer=True)
            self.assertFalse(dest.exists())

    @unittest.skipUnless(sys.platform == "win32" and (SOURCE/"tokenizer").is_dir(), "offline Windows component")
    def test_complete_build_repeatable_and_verified(self):
        with tempfile.TemporaryDirectory() as tmp:
            a, b = Path(tmp, "a"), Path(tmp, "b")
            for dest in (a, b):
                proc = self.build(SOURCE, dest)
                self.assertEqual(proc.returncode, 0, proc.stderr)
            manifest = a/"SHA256SUMS.txt"
            self.assertEqual(manifest.read_bytes(), (b/manifest.name).read_bytes())
            entries = {path:digest for digest, path in
                       (line.split("  ", 1) for line in manifest.read_text(encoding="utf-8").splitlines())}
            self.assertEqual(entries, {p.relative_to(a).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest()
                                      for p in a.rglob("*") if p.is_file() and p != manifest})
            runtime = a/"plugins/p2a-skill-dispatch/runtime"
            proc = subprocess.run([sys.executable, "-I", "-S", "-B", "-c",
                                  "import sys;sys.path.insert(0,sys.argv[1]);"
                                  "from p2a.plugin_usage import count_tokens;"
                                  "print(count_tokens('{\"skills\":[]}'))", str(runtime)],
                                  capture_output=True, check=True, timeout=10)
            self.assertEqual(proc.stdout.strip(), b"4")

    @unittest.skipUnless(sys.platform == "win32" and (SOURCE/"tokenizer").is_dir(), "offline Windows component")
    def test_corrupt_or_missing_component_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp, "src")
            shutil.copytree(SOURCE/"plugins", root/"plugins")
            dest = Path(tmp, "out")
            self.assertNotEqual(self.build(root, dest).returncode, 0)
            self.assertFalse(dest.exists())
            shutil.copytree(SOURCE/"tokenizer", root/"tokenizer")
            (root/"tokenizer/tiktoken/_tiktoken.cp313-win_amd64.pyd").write_bytes(b"invalid")
            proc = self.build(root, dest)
            self.assertNotEqual(proc.returncode, 0)
            self.assertIn(b"SHA-256", proc.stderr)
            self.assertFalse(dest.exists())

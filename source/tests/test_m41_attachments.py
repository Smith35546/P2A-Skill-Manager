"""Expose only the requested UTF-8 bytes of a registered and eligible resource."""
from pathlib import Path
import tempfile
import unittest

from p2a.catalog import Catalog
from p2a.manager import Manager
from p2a.skill_document import DOCUMENT_LIMIT


class M41AttachmentTests(unittest.TestCase):
    def test_manifest_choices_and_verified_reads(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            store = root / "store"
            source = root / "receiving"
            refs = source / "references"
            refs.mkdir(parents=True)
            script = source / "scripts" / "example.py"
            script.parent.mkdir()
            script.write_text("raise RuntimeError('must remain inert')", encoding="utf-8")
            (source / "SKILL.md").write_text(
                "---\nname: receiving\ndescription: 交接说明\n---\n核对当班清单。\n", encoding="utf-8")
            guide = refs / "交接.md"
            guide.write_bytes("标准回执\r\n独立确认".encode("utf-8"))
            other = refs / "其他.txt"
            other.write_bytes(b"original")
            (refs / "binary.bin").write_bytes(b"\x00\x01")
            (refs / "invalid.txt").write_bytes(b"\xff")
            (refs / "large.txt").write_bytes(b"x" * (DOCUMENT_LIMIT + 1))
            with Manager(store) as manager:
                manager.register(source)
                manager.enable("receiving", True)
                (refs / "unregistered.md").write_text("not registered", encoding="utf-8")
                with Catalog(store, writable=True) as editor:
                    editor.admit("receiving", "仓库")
                with Catalog(store) as catalog:
                    detail = catalog.get_skill_content("receiving")
                    self.assertEqual({row["path"] for row in detail["attachments"]},
                                     {"references/交接.md", "references/其他.txt", "references/invalid.txt"})
                    self.assertTrue(all("text" not in row for row in detail["attachments"]))
                    attachment = catalog.get_skill_content("receiving", attachment="references/交接.md")
                    self.assertEqual(attachment["attachment"]["text"], "标准回执\n独立确认")
                    self.assertEqual(attachment["attachment"]["path"], "references/交接.md")
                    for choice in ("references/./交接.md", "references/../SKILL.md", str(guide),
                                   "references/unregistered.md", "references/binary.bin", "references/invalid.txt",
                                   "references/large.txt", "scripts/example.py", "SKILL.md"):
                        with self.subTest(choice=choice):
                            self.assertIsNone(catalog.get_skill_content("receiving", attachment=choice))

                    other.unlink()
                    guide.write_bytes("新版回执\r\n独立确认".encode("utf-8"))
                    self.assertIsNone(catalog.get_skill_content("receiving", attachment="references/其他.txt"))
                    self.assertIsNone(catalog.get_skill_content("receiving", attachment="references/交接.md"))
                    preview = manager.inspect_source("receiving")
                    manager.refresh_reviewed("receiving", confirmed=True, review_sha256=preview["review_sha256"])
                    updated = catalog.get_skill_content("receiving", attachment="references/交接.md")
                    self.assertEqual(updated["attachment"]["text"], "新版回执\n独立确认")
                    manager.enable("receiving", False)
                    self.assertIsNone(catalog.get_skill_content("receiving", attachment="references/交接.md"))

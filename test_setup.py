import tempfile, unittest
from pathlib import Path

import fury_setup as s


class T(unittest.TestCase):
    def test_server_install_is_idempotent(self):
        d = tempfile.mkdtemp()
        args = ("local", f"{d}/home", f"{d}/bin-fury", False)
        self.assertEqual(s.install_server(*args), "installed")
        self.assertEqual(s.install_server(*args), "unchanged")
        (Path(d) / "home/fury.py").write_text("old")  # 오래된 버전이면 갱신
        self.assertEqual(s.install_server(*args), "installed")
        self.assertTrue((Path(d) / "bin-fury").is_symlink())

    def test_inject_keeps_user_content_and_does_not_duplicate(self):
        f = Path(tempfile.mkdtemp()) / "AGENTS.md"
        f.write_text("# 내 지침\n내용\n")
        self.assertTrue(s.inject(f, "v1"))
        self.assertFalse(s.inject(f, "v1"))
        self.assertTrue(s.inject(f, "v2"))
        t = f.read_text()
        self.assertEqual(t.count(s.BEGIN), 1)
        self.assertIn("# 내 지침", t)
        self.assertIn("v2", t)
        self.assertNotIn("v1", t)


if __name__ == "__main__":
    unittest.main()

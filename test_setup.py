import tempfile, unittest
from pathlib import Path

import fury_setup as s


class T(unittest.TestCase):
    def test_server_install_is_idempotent(self):
        d = tempfile.mkdtemp()
        args = ("local", f"{d}/home", f"{d}/bin-fury")
        self.assertEqual(s.install_server(*args), "installed")
        self.assertEqual(s.install_server(*args), "unchanged")
        (Path(d) / "home/fury.py").write_text("old")  # 오래된 버전이면 갱신
        self.assertEqual(s.install_server(*args), "installed")
        self.assertTrue((Path(d) / "bin-fury").is_symlink())

    def test_ssh_hosts_parse(self):
        f = Path(tempfile.mkdtemp()) / "config"
        f.write_text("Host *\n  User x\nHost furiosa-npu1 other\n  HostName h\nhost jump\n")
        self.assertEqual(s.ssh_hosts(f), ["furiosa-npu1", "other", "jump"])
        g = f.parent / "main"
        g.write_text(f"Include {f}\nHost mine\n")
        self.assertEqual(s.ssh_hosts(g), ["furiosa-npu1", "other", "jump", "mine"])

    def test_uninstall_and_remove_block(self):
        d = Path(tempfile.mkdtemp())
        args = ("local", str(d / ".furyfriends"), str(d / "bin-fury"))
        s.install_server(*args)
        s.uninstall_server(*args)
        self.assertFalse((d / "bin-fury").exists() or (d / ".furyfriends/fury.py").exists())
        s.uninstall_server(*args, purge=True)  # 두 번 실행해도 안전
        self.assertFalse((d / ".furyfriends").exists())
        f = d / "AGENTS.md"
        f.write_text("# 내 지침\n")
        s.inject(f, "v1")
        self.assertTrue(s.remove_block(f))
        self.assertFalse(s.remove_block(f))
        self.assertEqual(f.read_text().strip(), "# 내 지침")

    def test_uninstall_refuses_while_held(self):
        d = Path(tempfile.mkdtemp())
        (d / ".furyfriends").mkdir()
        (d / ".furyfriends/state.json").write_text('{"holder": {"user": "a"}, "queue": []}')
        with self.assertRaises(SystemExit):
            s.uninstall_server("local", str(d / ".furyfriends"), str(d / "l"))

    def test_ssh_hang_times_out_and_errors_are_explained(self):
        rc, _, err = s.sh("local", "sleep 5", timeout=1)
        self.assertEqual(rc, 124)
        self.assertIn("시간 초과", err)
        self.assertIn("호스트 키", s.explain("WARNING: REMOTE HOST IDENTIFICATION HAS CHANGED!", "h"))
        self.assertIn("키 로그인", s.explain("root@h: Permission denied (publickey).", "h"))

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

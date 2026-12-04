import json, os, subprocess, sys, tempfile, time, unittest
from pathlib import Path

import fury

HERE = Path(__file__).parent


class T(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp()
        fury.HOME = Path(self.d)

    def test_decay_half_life(self):
        fury.log({"user": "a", "end": time.time() - fury.HALF_LIFE, "weight": 3600})
        self.assertAlmostEqual(fury.score("a"), 1800, delta=5)
        self.assertEqual(fury.score("b"), 0)

    def test_contested_weight(self):
        t = time.time()
        st = {"holder": {"user": "a", "t": t - 100, "cs": t - 60, "cmd": "x"}, "queue": []}
        fury.finish(st, "done")
        self.assertEqual(fury.records()[0]["weight"], 70)  # 60 + 40*0.25

    def test_stale_holder_released(self):
        p = subprocess.Popen(["true"]); p.wait()
        st = {"holder": {"user": "a", "pid": p.pid, "beat": time.time(), "t": time.time(), "cmd": "x"}, "queue": []}
        fury.tick(st)
        self.assertIsNone(st["holder"])
        self.assertEqual(fury.records()[0]["reason"], "stale")

    def test_lower_penalty_goes_first(self):
        fury.log({"user": "heavy", "end": time.time(), "weight": 7200})
        e = lambda u, pid, t: {"user": u, "pid": pid, "beat": time.time(), "t": t, "cmd": "x"}
        st = {"holder": None, "queue": [e("heavy", os.getpid(), 1), e("light", os.getppid(), 2)]}
        self.assertEqual(fury.pick(st)["user"], "light")

    def test_report(self):
        t = time.time()
        for u, dur, cs in (("a", 3600, 3600), ("b", 600, 0)):
            fury.log({"kind": "exclusive", "user": u, "start": t - dur, "end": t, "dur": dur, "contested": cs,
                      "weight": cs + (dur - cs) * 0.25, "cmd": "/x/furiosa-llm build m", "reason": "done"})
        r = fury.build_report()
        self.assertEqual([u["user"] for u in r["users"]], ["b", "a"])  # 덜 쓴 b가 우선
        self.assertGreater(r["users"][0]["credit_min"], 0)
        self.assertLess(r["users"][1]["credit_min"], 0)
        self.assertEqual(r["slow_jobs"][0]["user"], "a")
        self.assertEqual(r["by_command"][0]["cmd"], "furiosa-llm build")
        self.assertEqual(r["by_command"][0]["count"], 2)

    def test_long_session_overtime(self):
        t = time.time()
        fury.finish({"holder": {"user": "a", "t": t - 3600, "cmd": "x"}, "queue": []}, "done")
        self.assertEqual(fury.records()[0]["weight"], 990)  # 3600*0.25 * (1800+1.2*1800)/3600

    def test_quick_goes_first_but_not_if_abused(self):
        e = lambda u, pid, t, q: {"user": u, "pid": pid, "beat": time.time(), "t": t, "cmd": "x", "quick": q}
        st = {"holder": None, "queue": [e("slow", os.getpid(), 1, False), e("fast", os.getppid(), 2, True)]}
        self.assertEqual(fury.pick(st)["user"], "fast")
        fury.log({"user": "fast", "end": time.time(), "weight": 7200})  # 이미 많이 씀 -> quick 우선권 없음
        self.assertEqual(fury.pick(st)["user"], "slow")

    def test_yield_window(self):
        fury.YIELD = 1.5
        t0 = time.time()
        fury.acquire("a", "x")
        self.assertGreaterEqual(time.time() - t0, 1.4)
        fury.release(os.getpid(), "done")

    def test_snapshot_and_brief(self):
        s = fury.snapshot()
        self.assertTrue(s["free"])
        self.assertEqual(set(s["activity"]), {"compile", "serving"})
        self.assertEqual(len(s["hour_load"]), 24)

    def test_flag_dedupes_within_30_min(self):
        fury.flag("a", "x")
        fury.flag("a", "x")
        fury.flag("b", "x")
        self.assertEqual([r["user"] for r in fury.records()], ["a", "b"])

    def test_auto_audit_runs_once_a_minute(self):
        fury.auto_audit()
        t = (Path(self.d) / "audit.stamp").stat().st_mtime
        time.sleep(0.05)
        fury.auto_audit()
        self.assertEqual((Path(self.d) / "audit.stamp").stat().st_mtime, t)

    def test_memory_wait_and_peak(self):
        fury.YIELD = 0
        fury.cgroup_gib = lambda: 150.0  # 기준(120) 초과
        import threading
        done = []
        th = threading.Thread(target=lambda: (fury.acquire("a", "x"), done.append(1)), daemon=True)
        th.start()
        time.sleep(2.5)
        self.assertEqual(done, [])  # 거절이 아니라 대기
        fury.cgroup_gib = lambda: 50.0
        th.join(5)
        self.assertEqual(done, [1])
        fury.beat(os.getpid(), 1, 85.0)
        fury.beat(os.getpid(), 1, 10.0)
        fury.release(os.getpid(), "done")
        self.assertEqual(fury.records()[0]["peak_gib"], 85.0)
        self.assertEqual(fury.build_report()["heavy_mem_jobs"][0]["peak_gib"], 85.0)

    def test_tree_gib_counts_children(self):
        self.assertGreater(fury.tree_gib(os.getpid()) + (0 if os.path.isdir("/proc") else 1), 0)

    def test_say_keeps_last_and_snapshot_has_machine(self):
        import argparse
        os.environ["FURY_USER"] = "u1"
        for i in range(3):
            fury.say(argparse.Namespace(text=[f"hi {i}"]))
        s = fury.snapshot()
        self.assertEqual([c["text"] for c in s["chat"]], ["hi 0", "hi 1", "hi 2"])
        self.assertEqual(set(s["machine"]), {"cpu_pct", "cpu_cores_used", "cpus", "mem_gib", "mem_max_gib", "mem_free_gib", "online", "users", "compile", "npu", "npu_users", "npu_by_device"})

    def test_shared_run_logs_heavy_memory_without_penalty(self):
        fury.SHARED_LOG_GIB = 0  # 임계값을 0으로 낮춰 기록 경로를 검사
        fury.cgroup_gib = lambda: 1.0
        os.environ["FURY_USER"] = "u1"
        import argparse
        a = argparse.Namespace(exclusive=False, quick=False, pause_serving=False, no_queue=False, on_start=None, on_done=None, status_file=None, say=False, light=False, max=1, why="", cmd=["--", sys.executable, "-c", "b=bytearray(300<<20);import time;time.sleep(6)"])
        fury.BEAT = 1
        fury.tree_gib = lambda pid: 3.0  # /proc 이 없는 환경(mac)에서도 시험
        self.assertEqual(fury.run(a), 0)
        r = [x for x in fury.records() if x.get("kind") == "shared"]
        self.assertEqual(len(r), 1)
        self.assertNotIn("weight", r[0])
        self.assertEqual(fury.score("u1"), 0)
        self.assertEqual(fury.build_report()["heavy_mem_jobs"][0]["kind"], "shared")

    def test_same_user_compiles_run_one_at_a_time(self):
        env = {**os.environ, "FURY_HOME": self.d, "FURY_USER": "u1"}
        mark = Path(self.d) / "marks"
        script = f"echo start >> {mark}; sleep 2; echo end >> {mark}  # compile"
        cmd = [sys.executable, str(HERE / "fury.py"), "run", "--", "sh", "-c", script]
        ps = [subprocess.Popen(cmd, env=env, cwd=self.d, stderr=subprocess.DEVNULL) for _ in range(2)]
        for p in ps:
            self.assertEqual(p.wait(30), 0)
        self.assertEqual(mark.read_text().split(), ["start", "end", "start", "end"])  # 겹치지 않음
        self.assertEqual(fury.lanes_view(), [])

    def test_light_lane_one_at_a_time_and_separate_from_compile_lane(self):
        env = {**os.environ, "FURY_HOME": self.d, "FURY_USER": "u1"}
        mark = Path(self.d) / "lmarks"
        script = f"echo start >> {mark}; sleep 2; echo end >> {mark}"
        cmd = [sys.executable, str(HERE / "fury.py"), "run", "--light", "--", "sh", "-c", script]
        ps = [subprocess.Popen(cmd, env=env, cwd=self.d, stderr=subprocess.DEVNULL) for _ in range(2)]
        for p in ps:
            self.assertEqual(p.wait(30), 0)
        self.assertEqual(mark.read_text().split(), ["start", "end", "start", "end"])  # 가벼운 줄도 겹치지 않음
        self.assertEqual(fury.lanes_view(), [])
        # 컴파일 줄이 도는 동안에도 가벼운 줄은 기다리지 않는다
        slow = subprocess.Popen([sys.executable, str(HERE / "fury.py"), "run", "--", "sh", "-c", "sleep 4  # compile"], env=env, cwd=self.d, stderr=subprocess.DEVNULL)
        time.sleep(1.5)
        t = time.time()
        self.assertEqual(subprocess.run([sys.executable, str(HERE / "fury.py"), "run", "--light", "--", "true"], env=env, cwd=self.d).returncode, 0)
        self.assertLess(time.time() - t, 3)
        slow.wait(30)

    def test_light_over_limit_warns_and_logs_without_penalty(self):
        import argparse
        os.environ["FURY_USER"] = "u1"
        fury.LIGHT_GIB, fury.BEAT = 1, 1
        fury.tree_gib = lambda pid: 3.0
        a = argparse.Namespace(exclusive=False, quick=False, pause_serving=False, no_queue=False, light=True, on_start=None, on_done=None, status_file=None, say=False, max=1, why="", cmd=["--", sys.executable, "-c", "import time;time.sleep(3)"])
        self.assertEqual(fury.run(a), 0)
        r = [x for x in fury.records() if x.get("kind") == "light_over"]
        self.assertEqual(len(r), 1)
        self.assertEqual(fury.score("u1"), 0)

    def test_light_with_exclusive_is_refused(self):
        env = {**os.environ, "FURY_HOME": self.d, "FURY_USER": "u1"}
        r = subprocess.run([sys.executable, str(HERE / "fury.py"), "run", "-x", "--light", "--", "true"], env=env, cwd=self.d, capture_output=True, text=True)
        self.assertNotEqual(r.returncode, 0)

    def test_events_callbacks_status_file_and_say(self):
        env = {**os.environ, "FURY_HOME": self.d, "FURY_USER": "u1", "FURY_YIELD": "0"}
        out, sf = Path(self.d) / "cb.txt", Path(self.d) / "status.json"
        r = subprocess.run([sys.executable, str(HERE / "fury.py"), "run", "--say", "--status-file", str(sf),
                            "--on-start", f'echo "$FURY_EVENT" >> {out}',
                            "--on-done", f'echo "$FURY_EVENT rc=$FURY_RC ok=$FURY_OK $(cat | head -c 20)" >> {out}',
                            "--", "sh", "-c", "exit 3  # compile"], env=env, cwd=self.d, capture_output=True, text=True)
        self.assertEqual(r.returncode, 3)  # 콜백이 종료 코드를 바꾸지 않는다
        lines = out.read_text().splitlines()
        self.assertEqual(lines[0], "start")
        self.assertTrue(lines[1].startswith("done rc=3 ok=False"))
        self.assertEqual(json.loads(sf.read_text())["event"], "done")
        self.assertEqual(r.stderr.count("fury-event"), 2)
        self.assertEqual([c["text"].split()[-1] for c in fury.chat_recent()][-2:], ["시작", "3)"])

    def test_end_to_end(self):
        env = {**os.environ, "FURY_HOME": self.d, "FURY_USER": "u1", "FURY_YIELD": "0"}
        run = lambda *c: subprocess.run([sys.executable, str(HERE / "fury.py"), "run", *c], env=env, cwd=self.d).returncode
        self.assertEqual(run("-x", "--", "true"), 0)
        self.assertEqual(run("-x", "--", "sh", "-c", "exit 3"), 3)
        recs = fury.records()
        self.assertEqual([r["user"] for r in recs], ["u1", "u1"])
        self.assertIsNone(fury.load()["holder"])


if __name__ == "__main__":
    unittest.main()

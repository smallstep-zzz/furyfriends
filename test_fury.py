import os, signal, subprocess, sys, tempfile, time, unittest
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

    def test_end_to_end(self):
        env = {**os.environ, "FURY_HOME": self.d, "FURY_USER": "u1", "FURY_YIELD": "0"}
        run = lambda *c: subprocess.run([sys.executable, str(HERE / "fury.py"), "run", *c], env=env, cwd=self.d).returncode
        self.assertEqual(run("-x", "--", "true"), 0)
        self.assertEqual(run("-x", "--", "sh", "-c", "exit 3"), 3)
        recs = fury.records()
        self.assertEqual([r["user"] for r in recs], ["u1", "u1"])
        self.assertIsNone(fury.load()["holder"])

    # 시험이 go 파일을 만들 때까지 끝나지 않는 작업
    GATED = ["sh", "-c", "while [ ! -e go ]; do sleep 0.1; done"]

    def _wrapper(self, *args, **kw):
        self.addCleanup(Path(self.d, "go").touch)  # 시험이 실패해도 남은 작업이 끝나게
        env = {**os.environ, "FURY_HOME": self.d, "FURY_USER": "u1", "FURY_YIELD": "0"}
        return subprocess.Popen([sys.executable, str(HERE / "fury.py"), "run", "-x", *args], env=env, cwd=self.d, **kw)

    def _until(self, cond, what):
        for _ in range(100):
            if cond():
                return
            time.sleep(0.1)
        self.fail(what)

    def _job_started(self):
        self._until(lambda: (fury.load()["holder"] or {}).get("pgid"), "작업이 시작되지 않음")

    def _finish_job(self, w):
        Path(self.d, "go").touch()
        self.assertEqual(w.wait(timeout=15), 0)
        self.assertEqual(fury.records()[0]["reason"], "done")

    def test_hangup_keeps_running_job(self):
        w = self._wrapper("--", *self.GATED)
        self._job_started()
        w.send_signal(signal.SIGHUP)  # 터미널을 닫거나 SSH가 끊긴 경우
        time.sleep(0.5)
        self.assertIsNone(w.poll())
        self._finish_job(w)

    def test_hangup_still_cancels_waiting_request(self):
        with fury.locked():
            fury.save({"holder": {"user": "other", "pid": os.getpid(), "beat": time.time() + 60, "t": time.time(), "cmd": "x"},
                       "queue": []})
        w = self._wrapper("--", "true")
        self._until(lambda: fury.load()["queue"], "대기열에 들어가지 않음")
        w.send_signal(signal.SIGHUP)
        self.assertNotEqual(w.wait(timeout=10), 0)
        self.assertEqual(fury.load()["queue"], [])
        self.assertEqual(fury.records(), [])  # 작업은 시작되지 않았다

    def test_nohup_waiting_request_survives_hangup(self):
        with fury.locked():
            fury.save({"holder": {"user": "other", "pid": os.getpid(), "beat": time.time() + 60, "t": time.time(), "cmd": "x"},
                       "queue": []})
        nohup = lambda: signal.signal(signal.SIGHUP, signal.SIG_IGN)  # nohup fury run ... 과 같은 상태
        w = self._wrapper("--", "true", preexec_fn=nohup)
        self._until(lambda: fury.load()["queue"], "대기열에 들어가지 않음")
        w.send_signal(signal.SIGHUP)
        time.sleep(0.5)
        self.assertIsNone(w.poll())
        with fury.locked():
            fury.save({"holder": None, "queue": fury.load()["queue"]})
        self.assertEqual(w.wait(timeout=10), 0)

    def test_closed_stderr_keeps_running_job(self):
        r, wfd = os.pipe()
        os.close(r)  # 안내를 받을 쪽이 없는 상태 (SSH 끊김)
        w = self._wrapper("--max", "0", "--", *self.GATED, stderr=wfd)
        os.close(wfd)
        self._job_started()
        with fury.locked():  # 대기자가 생기면 예정 시간(0분)을 넘긴 작업에 "마무리를 부탁드려요"를 출력한다
            st = fury.load()
            st["queue"] = [{"user": "other", "pid": os.getpid(), "beat": time.time() + 60, "t": time.time(), "cmd": "x"}]
            fury.save(st)
        time.sleep(fury.BEAT + 1.5)  # 하트비트 한 번 뒤에 안내 출력을 시도한다
        self.assertIsNone(w.poll())
        self._finish_job(w)


if __name__ == "__main__":
    unittest.main()

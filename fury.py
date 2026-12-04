#!/usr/bin/env python3
"""FuryFriends: NPU 서버 공유 조정기. 상태는 $FURY_HOME(기본 /root/.furyfriends)에만 둔다. 표준 라이브러리만 사용."""
import argparse, contextlib, fcntl, json, os, re, shutil, signal, subprocess, sys, time
from pathlib import Path

HOME = Path(os.environ.get("FURY_HOME", "/root/.furyfriends"))
ROOT = os.environ.get("FURY_ROOT", "/root")  # 사용자 = /root/<이름>/ 의 <이름>
HALF_LIFE = 3 * 3600   # 페널티 반감기(초)
UNCONTESTED_W = 0.25   # 경합 없던 시간의 가중치
VIOLATION_SEC = float(os.environ.get("FURY_VIOLATION_SEC", 0))  # 배려 알림 1건의 페널티(초). 기본 0 = 기록만 (신뢰 기반)
STALE = 30             # 하트비트가 이 시간(초) 끊기면 점유 회수
BEAT = 5
YIELD = float(os.environ.get("FURY_YIELD", 5))  # 독점 시작 전, 다른 요청이 오는지 기다려 주는 시간(초)
LONG, LONG_W = 1800, 1.2  # 독점 30분 초과분은 페널티 1.2배
QUICK_MAX = 5          # --quick 독점의 최대 분
QUICK_PEN = 1800       # 페널티가 이 값(초) 이상이면 quick 우선권 없음(남용 방지)
COMPILE_RE = r"furiosa-compiler|furiosa-llm\s+build|compile"  # 환경변수 FURY_COMPILE_RE 로 변경
GIB = 1 << 30
MEM_START = float(os.environ.get("FURY_MEM_START_GIB", 120))  # 컨테이너 메모리가 이보다 크면 독점 시작을 기다린다
MEM_WARN = float(os.environ.get("FURY_MEM_WARN_GIB", 80))     # 내 작업 트리 RSS가 이보다 크면 본인에게 안내
MEM_ALL = float(os.environ.get("FURY_MEM_ALL_GIB", 180))      # 컨테이너 전체가 이보다 크면 대기자에게도 안내
LIGHT_GIB, LIGHT_MIN = 5, 5   # --light(가벼운 줄) 기준: 메모리 GiB, 시간(분). 넘기면 안내만 하고 기록(강제 종료 없음)
LIGHT_SUFFIX = ":light"       # 가벼운 줄은 컴파일 줄과 따로, 같은 사람 기준 키 뒤에 이 접미사를 붙여 구분
SHARED_LOG_GIB = 10  # 독점이 아닌 실행도 최대 메모리가 이 값 이상이면 기록
SERVE_RE = r"furiosa-llm\s+serve|furiosa-serve|vllm|api_server"   # 환경변수 FURY_SERVE_RE 로 변경


def now():
    return time.time()


@contextlib.contextmanager
def locked():
    HOME.mkdir(parents=True, exist_ok=True)
    with open(HOME / "lock", "a") as f:
        fcntl.flock(f, fcntl.LOCK_EX)
        yield


def load():
    try:
        return json.loads((HOME / "state.json").read_text())
    except (OSError, ValueError):
        return {"holder": None, "queue": []}


def save(st):
    tmp = HOME / "state.tmp"
    tmp.write_text(json.dumps(st))
    os.replace(tmp, HOME / "state.json")


def log(rec):
    with open(HOME / "log.jsonl", "a") as f:
        f.write(json.dumps(rec, ensure_ascii=False) + "\n")


def records():
    try:
        with open(HOME / "log.jsonl") as f:
            return [json.loads(l) for l in f if l.strip()]
    except OSError:
        return []


def cgroup_gib():
    """컨테이너(cgroup) 메모리 사용량(GiB). 회수 가능한 파일 캐시는 뺀다(memory.current 는 캐시를 포함해서 한도에 가깝게 보이지만, 부족하면 커널이 알아서 비운다).
    tmpfs(shmem)는 비워지지 않으므로 남긴다. 읽을 수 없으면 None."""
    for cur, stat, key in (("/sys/fs/cgroup/memory.current", "/sys/fs/cgroup/memory.stat", "file"),
                           ("/sys/fs/cgroup/memory/memory.usage_in_bytes", "/sys/fs/cgroup/memory/memory.stat", "total_cache")):
        try:
            used = int(Path(cur).read_text())
        except (OSError, ValueError):
            continue
        try:
            kv = dict(l.split()[:2] for l in Path(stat).read_text().splitlines() if l.strip())
            used -= max(int(kv[key]) - int(kv.get("shmem", kv.get("total_shmem", 0))), 0)
        except (OSError, ValueError, KeyError):
            pass
        return max(used, 0) / GIB
    return None


def tree_gib(root):
    """root 프로세스와 그 자손(같은 세션 포함)의 RSS 합계(GiB). /proc 이 없으면 0."""
    try:
        page, kids, sess, rss = os.sysconf("SC_PAGE_SIZE"), {}, {}, {}
        for d in os.listdir("/proc"):
            if not d.isdigit():
                continue
            try:
                f = Path(f"/proc/{d}/stat").read_text().rsplit(")", 1)[1].split()
                rss[int(d)] = int(Path(f"/proc/{d}/statm").read_text().split()[1]) * page
            except (OSError, IndexError, ValueError):
                continue
            kids.setdefault(int(f[1]), []).append(int(d))
            sess[int(d)] = int(f[3])
    except OSError:
        return 0.0
    seen, todo = set(), [root]
    while todo:
        x = todo.pop()
        if x not in seen:
            seen.add(x)
            todo += kids.get(x, [])
    seen |= {x for x, s in sess.items() if s == root}
    return sum(rss.get(x, 0) for x in seen) / GIB


def alive(e):
    if now() - e["beat"] > STALE:
        return False
    try:
        os.kill(e["pid"], 0)
        return True
    except OSError:
        return False


def score(user, recs=None, t=None):
    """최근 독점/위반 가중시간의 지수감쇠 합(초). 낮을수록 우선."""
    t = t or now()
    recs = records() if recs is None else recs
    return sum(r["weight"] * 0.5 ** ((t - r["end"]) / HALF_LIFE) for r in recs if r["user"] == user and "weight" in r)


def finish(st, reason):
    h, t = st["holder"], now()
    st["holder"] = None
    dur = t - h["t"]
    cont = t - h["cs"] if h.get("cs") else 0
    mult = (min(dur, LONG) + LONG_W * max(dur - LONG, 0)) / dur if dur else 1
    log({"kind": "exclusive", "user": h["user"], "start": h["t"], "end": t, "dur": round(dur),
         "contested": round(cont), "weight": round((cont + (dur - cont) * UNCONTESTED_W) * mult),
         "cmd": h["cmd"], "why": h.get("why", ""), "reason": reason, "peak_gib": h.get("peak", 0)})
    if reason == "stale" and h.get("pgid"):  # 래퍼가 죽었는데 자식이 남아 있으면 정리
        try:
            os.killpg(h["pgid"], signal.SIGKILL)
        except OSError:
            pass


def tick(st):
    """죽은 점유/대기 정리 + 경합 시작 시각 기록."""
    if st["holder"] and not alive(st["holder"]):
        finish(st, "stale")
    st["queue"] = [q for q in st["queue"] if alive(q)]
    h = st["holder"]
    if h and st["queue"] and not h.get("cs"):
        h["cs"] = now()


def pick(st, recs=None):
    """다음 순번: quick 요청(페널티 낮을 때) 먼저, 그다음 페널티 낮은 사람, 동점이면 먼저 온 사람."""
    recs = records() if recs is None else recs

    def key(x):
        s = score(x["user"], recs)
        return (not (x.get("quick") and s < QUICK_PEN), s, x["t"])
    return min(st["queue"], key=key)


def user_of(path):
    try:
        rel = os.path.relpath(os.path.realpath(path), ROOT).split(os.sep)
    except ValueError:
        return None
    return rel[0] if rel[0] not in ("", ".", "..") and not rel[0].startswith(".") else None


def whoami():
    u = user_of(os.getcwd()) or os.environ.get("FURY_USER")
    if not u:
        sys.exit(f"fury: 사용자를 알 수 없습니다. {ROOT}/<이름>/ 아래에서 실행하거나 FURY_USER=<이름> 을 지정하세요.")
    return u


def violation(user, why):
    t = now()
    log({"kind": "violation", "user": user, "end": t, "weight": VIOLATION_SEC, "why": why})
    print(f"fury: 참고 ({user}): {why}", file=sys.stderr)


def acquire(user, cmd, why="", quick=False):
    """독점 요청. 내 차례가 돼도 YIELD초 동안 더 급한 요청(quick/더 낮은 페널티)이 오는지 기다린 뒤 시작한다."""
    me = {"user": user, "pid": os.getpid(), "beat": now(), "t": now(), "cmd": cmd, "why": why, "quick": quick}
    n = 0
    while True:
        with locked():
            st = load()
            tick(st)
            me["beat"] = now()
            st["queue"] = [x for x in st["queue"] if x["pid"] != me["pid"]] + [me]
            if st["holder"] is None and pick(st)["pid"] == me["pid"]:
                me.setdefault("ready", now())
                mem = cgroup_gib()
                if mem is not None and mem > MEM_START:
                    if n % 15 == 0:
                        print(f"fury: 컨테이너 메모리 {mem:.0f} GiB (기준 {MEM_START:.0f} GiB 초과). 내려가면 자동으로 시작합니다.", file=sys.stderr)
                elif quick or now() - me["ready"] >= YIELD:
                    st["queue"] = [x for x in st["queue"] if x["pid"] != me["pid"]]
                    me["t"] = now()
                    st["holder"] = me
                    tick(st)
                    save(st)
                    return
            else:
                me.pop("ready", None)
            save(st)
            h, ahead = st["holder"], len(st["queue"])
        if n % 15 == 0:
            who = f"{h['user']}가 사용 중" if h else "순번 확인 중"
            print(f"fury: 대기 중 ({who}, 대기열 {ahead}명). 끝나면 자동으로 시작합니다.", file=sys.stderr)
            mem = cgroup_gib()
            if mem is not None and mem > MEM_ALL:
                print(f"fury: 참고: 컨테이너 메모리가 {mem:.0f} GiB로 한도(200 GiB)에 가까워요. 시작을 서두르지 마세요.", file=sys.stderr)
        n += 1
        time.sleep(1)


def lane_acquire(user, cmd):
    """내 컴파일 줄서기: 같은 사람의 컴파일은 여러 채팅창에서 시켜도 한 번에 하나씩, 먼저 시킨 순서대로 자동으로 이어진다."""
    me = {"user": user, "pid": os.getpid(), "beat": now(), "t": now(), "cmd": cmd}
    n = 0
    while True:
        with locked():
            st = load()
            lane = st.setdefault("lanes", {}).setdefault(user, {"holder": None, "queue": []})
            if lane["holder"] and not alive(lane["holder"]):
                lane["holder"] = None
            lane["queue"] = [x for x in lane["queue"] if alive(x) and x["pid"] != me["pid"]] + [me]
            me["beat"] = now()
            lane["queue"].sort(key=lambda x: x["t"])
            if lane["holder"] is None and lane["queue"][0]["pid"] == me["pid"]:
                lane["queue"].pop(0)
                me["t"] = now()
                lane["holder"] = me
                save(st)
                return
            save(st)
            ahead = len(lane["queue"]) - 1 + (1 if lane["holder"] else 0)
        if n % 15 == 0:
            print(f"fury: 내 컴파일 {ahead}개가 먼저 있어요. 끝나면 이 작업이 자동으로 시작합니다.", file=sys.stderr)
        n += 1
        time.sleep(1)


def lane_beat(user, pid):
    with locked():
        st = load()
        h = st.get("lanes", {}).get(user, {}).get("holder")
        if h and h["pid"] == pid:
            h["beat"] = now()
            save(st)


def lane_release(user, pid):
    with locked():
        st = load()
        lane = st.get("lanes", {}).get(user)
        if lane:
            lane["queue"] = [x for x in lane["queue"] if x["pid"] != pid]
            if lane["holder"] and lane["holder"]["pid"] == pid:
                lane["holder"] = None
            save(st)


def lanes_view():
    """snapshot 용: 사용자별로 지금 도는 컴파일과 기다리는 컴파일."""
    out = []
    for u, lane in load().get("lanes", {}).items():
        h = lane.get("holder")
        if h and not alive(h):
            h = None
        w = [x["cmd"][:60] for x in sorted(lane.get("queue", []), key=lambda x: x["t"]) if alive(x)]
        if h or w:
            out.append({"user": u, "running": h["cmd"][:60] if h else None, "min": round((now() - h["t"]) / 60, 1) if h else 0, "waiting": w})
    return out


def wait_memory():
    """컨테이너 메모리가 MEM_START 를 넘으면 내려갈 때까지 기다린다(거절하지 않는다)."""
    n = 0
    while (mem := cgroup_gib()) is not None and mem > MEM_START:
        if n % 15 == 0:
            print(f"fury: 컨테이너 메모리 {mem:.0f} GiB (기준 {MEM_START:.0f} GiB 초과). 내려가면 자동으로 시작합니다.", file=sys.stderr)
        n += 1
        time.sleep(1)


def beat(pid, pgid, gib=0):
    with locked():
        st = load()
        h = st["holder"]
        if not h or h["pid"] != pid:
            return False
        h["beat"], h["pgid"], h["peak"] = now(), pgid, round(max(h.get("peak", 0), gib), 1)
        tick(st)
        save(st)
        return True


def release(pid, reason):
    with locked():
        st = load()
        st["queue"] = [x for x in st["queue"] if x["pid"] != pid]
        if st["holder"] and st["holder"]["pid"] == pid:
            finish(st, reason)
        save(st)


def emit(a, ev, user, cmd, **kw):
    """작업 이벤트(queued/start/done)를 알린다: stderr 한 줄(`fury-event {JSON}`), --status-file, --on-start/--on-done, --say.
    알림이 실패해도 작업과 종료 코드에는 영향을 주지 않는다."""
    rec = {"event": ev, "user": user, "cmd": " ".join(cmd)[:200], "at": round(now()), **kw}
    try:
        if ev != "queued":
            print(f"fury-event {json.dumps(rec, ensure_ascii=False)}", file=sys.stderr)
        if a.status_file:
            tmp = a.status_file + ".tmp"
            Path(tmp).write_text(json.dumps(rec, ensure_ascii=False))
            os.replace(tmp, a.status_file)
        if ev == "done" and a.say or ev == "start" and a.say:
            head = " ".join(cmd)[:30]
            post_chat(user, f"{head} 시작" if ev == "start" else f"{head} 끝 ({round(rec['seconds'] / 60, 1)}분, {'성공' if rec['ok'] else '실패 ' + str(rec['rc'])})")
        hook = {"start": a.on_start, "done": a.on_done}.get(ev)
        if hook:
            env = {**os.environ, "FURY_EVENT": ev, "FURY_USER": user, "FURY_CMD": rec["cmd"],
                   **{f"FURY_{k.upper()}": str(v) for k, v in kw.items()}}
            subprocess.run(hook, shell=True, input=json.dumps(rec, ensure_ascii=False), text=True, env=env, timeout=60)
    except Exception as e:  # 알림은 부가 기능이라 실패해도 조용히 넘어간다
        print(f"fury: 알림을 보내지 못했어요 ({ev}): {str(e)[:100]}", file=sys.stderr)


def run(a):
    user = whoami()
    cmd = a.cmd[1:] if a.cmd[:1] == ["--"] else a.cmd
    if not cmd:
        sys.exit("사용법: fury run [-x] -- <명령>")
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(143))
    if (a.quick or a.pause_serving) and not a.exclusive:
        sys.exit("fury: --quick, --pause-serving 은 -x 와 함께 사용하세요.")
    sv = serve_cmds() if a.pause_serving else None
    if a.pause_serving and not sv:
        sys.exit(f'fury: {HOME}/serve.json 이 필요합니다. 예: {{"stop": "systemctl stop my-serve", "start": "systemctl start my-serve"}}')
    max_s = min(a.max, QUICK_MAX) * 60 if a.quick else a.max * 60
    if a.light and a.exclusive:
        sys.exit("fury: --light 는 -x 와 함께 쓸 수 없습니다.")
    pid, p, reason, rc, paused, peak, t0, lane = os.getpid(), None, "done", 0, False, 0.0, now(), False
    light = a.light
    key = user + LIGHT_SUFFIX if light else user  # 줄 키: 컴파일 줄은 사용자 이름, 가벼운 줄은 이름:light
    over = False
    try:
        lane = not a.exclusive and not a.no_queue and (light or bool(re.search(COMPILE_RE, " ".join(cmd))))
        if lane or a.exclusive:
            emit(a, "queued", user, cmd)
        if lane:
            lane_acquire(key, " ".join(cmd))
            if not light:  # 가벼운 줄은 작아서 컨테이너 메모리 대기를 하지 않는다
                wait_memory()  # 컴파일은 독점하지 않지만 컨테이너 메모리가 높으면 내려갈 때까지 기다린다
        if a.exclusive:
            acquire(user, " ".join(cmd), a.why, a.quick)
            if sv:
                subprocess.run(sv["stop"], shell=True)
                paused = True
            elif activity()["serving"]:
                print("fury: NPU 서빙이 켜져 있습니다. 측정에 영향이 있으면 --pause-serving 을 쓰세요.", file=sys.stderr)
        t0 = now()
        p = subprocess.Popen(cmd, start_new_session=True, env={**os.environ, "FURY_SESSION": "1"})
        emit(a, "start", user, cmd)
        if a.exclusive:
            beat(pid, p.pid)
        last_nudge, warned = 0, False
        while True:
            try:
                rc = p.wait(timeout=BEAT)
                break
            except subprocess.TimeoutExpired:
                pass
            gib = tree_gib(p.pid)
            peak = max(peak, gib)
            if lane:
                lane_beat(key, pid)
            if light and not over and (gib > LIGHT_GIB or now() - t0 > LIGHT_MIN * 60):
                over = True
                print(f"fury: 가벼운 줄 기준({LIGHT_GIB} GiB, {LIGHT_MIN}분)을 넘었어요(메모리 {gib:.1f} GiB, {round(now() - t0)}초). "
                      "강제 종료하지는 않지만 다음부터는 --light 없이 `fury run --`으로 시켜 주세요.", file=sys.stderr)
                log({"kind": "light_over", "user": user, "start": t0, "end": now(), "cmd": " ".join(cmd), "peak_gib": round(gib, 1)})
            if gib > MEM_WARN and not warned:
                warned = True
                print(f"fury: 참고: 이 작업이 메모리 {gib:.0f} GiB를 쓰고 있어요. 컨테이너 한도(200 GiB)를 넘으면 모두의 작업이 "
                      "종료될 수 있으니 동시에 여러 개를 돌리고 있다면 하나씩 돌려 주세요.", file=sys.stderr)
            if a.exclusive:
                if not beat(pid, p.pid, gib):
                    reason, rc = "revoked", 124
                    break
                if now() - t0 > max_s and now() - last_nudge > 60 and load()["queue"]:
                    last_nudge = now()
                    print(f"fury: 예정 시간({max_s // 60}분)을 넘겼고 {len(load()['queue'])}명이 기다리고 있어요. "
                          "마무리를 부탁드려요. (강제 종료하지 않습니다)", file=sys.stderr)
    except BaseException:
        reason = "interrupted"
        raise
    finally:
        if p and p.poll() is None:
            try:
                os.killpg(p.pid, signal.SIGKILL)
            except OSError:
                pass
        if paused:  # 서빙 재개는 점유를 반환하기 전에 해서, 다음 사용자와 NPU가 겹치지 않게 한다
            subprocess.run(sv["start"], shell=True)
        if lane:
            lane_release(key, pid)
        if a.exclusive:
            release(pid, reason)
        elif peak >= SHARED_LOG_GIB:  # 독점이 아니어도 메모리를 많이 쓴 작업은 기록(페널티 없음)
            log({"kind": "shared", "user": user, "start": t0, "end": now(), "dur": round(now() - t0),
                 "cmd": " ".join(cmd), "peak_gib": round(peak, 1), "reason": reason})
    if p is not None:
        emit(a, "done", user, cmd, rc=rc, reason=reason, ok=(rc == 0 and reason == "done"), seconds=round(now() - t0), peak_gib=round(peak, 1))
    if reason != "done":
        print(f"fury: 독점 종료({reason}).", file=sys.stderr)
    return rc


def status(a):
    with locked():
        st = load()
        tick(st)
        save(st)
    recs = records()
    h = st["holder"]
    print(f"독점 중: {h['user']} ({round(now() - h['t'])}초, {h['cmd'][:60]})" if h else "독점 중: 없음 (바로 -x 사용 가능)")
    for l in lanes_view():
        print(f"{'가벼운 줄' if l['user'].endswith(LIGHT_SUFFIX) else '컴파일 줄'}: {l['user'].removesuffix(LIGHT_SUFFIX)} 실행 {l['running'] or '없음'} ({l['min']}분), 대기 {len(l['waiting'])}개")
    for i, q in enumerate(sorted(st["queue"], key=lambda x: (score(x["user"], recs), x["t"])), 1):
        print(f"대기 {i}: {q['user']} ({q['cmd'][:60]})")
    print("페널티(분, 낮을수록 우선):")
    for u in sorted({r["user"] for r in recs} | {q["user"] for q in st["queue"]}, key=lambda u: score(u, recs)):
        print(f"  {u}: {score(u, recs) / 60:.1f}")
    return 0


def build_report(days=7, top=5):
    """사용 현황을 dict로 계산. 점수 계산은 모두 여기서 하므로 AI는 결과만 읽으면 된다."""
    t, recs = now(), records()
    since = t - days * 86400
    ex = [r for r in recs if r.get("kind") == "exclusive" and r["end"] >= since]
    vio = [r for r in recs if r.get("kind") == "violation" and r["end"] >= since]
    st = load()
    users = sorted({r["user"] for r in recs} | {q["user"] for q in st["queue"]})
    pen = {u: score(u, recs, t) for u in users}
    avg = sum(pen.values()) / len(pen) if pen else 0
    order = sorted(users, key=lambda u: pen[u])
    m = lambda s: round(s / 60, 1)
    rows = []
    for u in order:
        mine = [r for r in ex if r["user"] == u]
        rows.append({"user": u, "priority_rank": order.index(u) + 1, "penalty_min": m(pen[u]),
                     "credit_min": m(avg - pen[u]),  # +면 평균보다 덜 써서 혜택(우선권), -면 평균보다 많이 씀
                     "exclusive_min": m(sum(r["dur"] for r in mine)), "contested_min": m(sum(r["contested"] for r in mine)),
                     "sessions": len(mine), "violations": sum(v["user"] == u for v in vio),
                     "longest_min": m(max((r["dur"] for r in mine), default=0))})
    key = lambda c: " ".join(os.path.basename(x) for x in c.split()[:2])
    groups = {}
    for r in ex:
        groups.setdefault(key(r["cmd"]), []).append(r)
    by_cmd = sorted(({"cmd": k, "count": len(v), "total_min": m(sum(r["dur"] for r in v)), "avg_min": m(sum(r["dur"] for r in v) / len(v)),
                      "max_min": m(max(r["dur"] for r in v)), "users": sorted({r["user"] for r in v})} for k, v in groups.items()),
                    key=lambda g: -g["total_min"])
    slow = [{"user": r["user"], "cmd": r["cmd"][:100], "min": m(r["dur"]), "contested_min": m(r["contested"]),
             "reason": r["reason"], "start": time.strftime("%m-%d %H:%M", time.localtime(r["start"]))}
            for r in sorted(ex, key=lambda r: -r["dur"])[:top]]
    heavy = [{"user": r["user"], "cmd": r["cmd"][:100], "peak_gib": r["peak_gib"], "kind": r["kind"],
              "start": time.strftime("%m-%d %H:%M", time.localtime(r["start"]))}
             for r in sorted((r for r in recs if r.get("kind") in ("exclusive", "shared") and r["end"] >= since and r.get("peak_gib")), key=lambda r: -r["peak_gib"])[:top]]
    h = st["holder"]
    return {"days": days, "me": user_of(os.getcwd()) or os.environ.get("FURY_USER"),
            "holder": {"user": h["user"], "cmd": h["cmd"][:100], "min": m(t - h["t"])} if h else None,
            "queue": [{"user": q["user"], "cmd": q["cmd"][:100]} for q in sorted(st["queue"], key=lambda x: (pen.get(x["user"], 0), x["t"]))],
            "users": rows, "slow_jobs": slow, "heavy_mem_jobs": heavy, "by_command": by_cmd[:top]}


def report(a):
    r = build_report(a.days, a.top)
    if a.json:
        print(json.dumps(r, ensure_ascii=False, indent=1))
        return 0
    h = r["holder"]
    print(f"[최근 {a.days}일] 독점 중: {h['user'] + ' ' + str(h['min']) + '분 ' + h['cmd'] if h else '없음'} / 대기 {len(r['queue'])}명")
    print("사용자별 (우선순위순; credit +는 혜택, -는 평균보다 많이 씀)")
    for u in r["users"]:
        me = " <- 나" if u["user"] == r["me"] else ""
        print(f"  {u['priority_rank']}. {u['user']}: 페널티 {u['penalty_min']}분, credit {u['credit_min']:+}분, 독점 {u['exclusive_min']}분"
              f"(경합 {u['contested_min']}분), {u['sessions']}회, 알림 {u['violations']}회, 최장 {u['longest_min']}분{me}")
    print("오래 걸린 작업")
    for s in r["slow_jobs"]:
        print(f"  {s['min']}분 {s['user']} {s['start']} [{s['reason']}] {s['cmd']}")
    print("메모리 많이 쓴 작업 (작업 트리 RSS 최대)")
    for s in r["heavy_mem_jobs"]:
        print(f"  {s['peak_gib']} GiB {s['user']} {s['start']} {s['cmd']}")
    print("명령별 누적")
    for g in r["by_command"]:
        print(f"  {g['cmd']}: {g['count']}회, 합 {g['total_min']}분, 평균 {g['avg_min']}분, 최장 {g['max_min']}분 ({', '.join(g['users'])})")
    return 0


def serve_cmds():
    """HOME/serve.json {"stop": "...", "start": "..."} : 서빙을 잠시 내리고 다시 올리는 명령."""
    try:
        c = json.loads((HOME / "serve.json").read_text())
        return c if c.get("stop") and c.get("start") else None
    except (OSError, ValueError):
        return None


def activity():
    """지금 컴파일/NPU 서빙 프로세스가 도는지 ps로 확인."""
    out = subprocess.run(["ps", "-eo", "args="], capture_output=True, text=True).stdout
    hit = lambda rx: bool(re.search(os.environ.get(rx, globals()[rx[5:]]), out))
    return {"compile": hit("FURY_COMPILE_RE"), "serving": hit("FURY_SERVE_RE")}


def hour_load(recs, days=14):
    """시간대(0~23시)별 독점 사용 초. shortcut: 정시 경계는 UTC 기준으로 자르므로 30분 단위 시간대 서버면 약간 어긋남."""
    h, since = [0.0] * 24, now() - days * 86400
    for r in recs:
        if r.get("kind") != "exclusive" or r["end"] < since:
            continue
        s = r["start"]
        while s < r["end"]:
            nxt = min(r["end"], s - s % 3600 + 3600)
            h[time.localtime(s).tm_hour] += nxt - s
            s = nxt
    return h


def cwd_user(pid):
    try:
        return user_of(os.readlink(f"/proc/{pid}/cwd"))
    except OSError:
        return None


def proc_sample():
    """{pid: (cpu틱, rss바이트, 사용자, 부모pid, 명령줄)}. 사용자는 프로세스 작업 폴더(/root/<이름>/...)로 구분하고, 그 밖은 None."""
    page, out = os.sysconf("SC_PAGE_SIZE"), {}
    try:
        names = [d for d in os.listdir("/proc") if d.isdigit()]
    except OSError:
        return out
    for d in names:
        try:
            f = Path(f"/proc/{d}/stat").read_text().rsplit(")", 1)[1].split()
            rss = int(Path(f"/proc/{d}/statm").read_text().split()[1]) * page
        except (OSError, IndexError, ValueError):
            continue
        try:
            cmd = Path(f"/proc/{d}/cmdline").read_bytes().replace(b"\0", b" ").decode(errors="replace")
        except OSError:
            cmd = ""
        out[int(d)] = (int(f[11]) + int(f[12]), rss, cwd_user(d), int(f[1]), cmd, int(f[4]))
    return out


def npu_status():
    """furiosa-smi status 표를 파싱: [{device, alive, mem_used, mem_total, cores:[% 또는 None]}]. 도구가 없으면 []."""
    try:
        out = subprocess.run(["furiosa-smi", "status"], capture_output=True, text=True, timeout=5).stdout
    except (OSError, subprocess.SubprocessError):
        return []
    devs = []
    for blk in re.split(r"^\+[-+]*\+$", out, flags=re.M):  # 표의 한 칸(장치 하나)이 여러 줄이라 구분선 단위로 자른다
        m = re.search(r"\|\s*(\w+)\s*\|\s*(npu\d+)\s*\|\s*(\w+)\s*\|\s*([\d.]+)/([\d.]+) GiB", blk)
        if m:
            cores = [float(c[1]) if c[1] else None for c in re.finditer(r"Core \d+:\s*([\d.]+)?", blk)]
            devs.append({"device": m[2], "alive": m[3] == "alive", "mem_used": float(m[4]), "mem_total": float(m[5]), "cores": cores})
    return devs


def npu_users():
    """furiosa-smi ps 의 [(사용자, 장치번호 또는 None)]. 사용자는 PID의 작업 폴더 기준.
    shortcut: 'NPU core' 칸에 npu<N> 이 있다고 가정하고 읽는다(바쁠 때 형식은 미확인). 없으면 장치는 None."""
    try:
        out = subprocess.run(["furiosa-smi", "ps"], capture_output=True, text=True, timeout=5).stdout
    except (OSError, subprocess.SubprocessError):
        return []
    rows = []
    for m in re.finditer(r"^\|\s*(\d+)\s*\|([^|]*)\|", out, flags=re.M):
        d = re.search(r"npu(\d+)", m[2])
        rows.append((cwd_user(m[1]) or "?", f"npu{d[1]}" if d else None))
    return sorted(set(rows), key=str)


def cpu_limit():
    """이 컨테이너가 실제로 쓸 수 있는 코어 수: 할당된 코어(cpuset/affinity)와 cgroup 쿼터(cpu.max) 중 작은 값. top 의 전체 코어 수가 아니다."""
    n = len(os.sched_getaffinity(0)) if hasattr(os, "sched_getaffinity") else os.cpu_count()
    try:
        q, per = Path("/sys/fs/cgroup/cpu.max").read_text().split()
        if q.isdigit():
            n = min(n, max(1, round(int(q) / int(per))))
    except (OSError, ValueError):
        pass
    return n


def machine():
    """지금 서버를 누가 어떻게 쓰는지: CPU(코어 수), 메모리, 사용자별, NPU. 0.5초 간격 두 번 샘플링."""
    s0, w0 = proc_sample(), time.time()
    time.sleep(0.5)
    s1, dt = proc_sample(), max(time.time() - w0, 0.1)
    hz = os.sysconf("SC_CLK_TCK")
    users, comp = {}, {}
    rx = re.compile(os.environ.get("FURY_COMPILE_RE", COMPILE_RE))
    roots = {pid for pid, v in s1.items() if rx.search(v[4]) and "fury.py" not in v[4]}
    kids = {}
    for pid, v in s1.items():
        kids.setdefault(v[3], []).append(pid)
    todo, in_compile = list(roots), set()
    while todo:  # 컴파일러가 띄운 하위 프로세스(워커)까지 포함
        x = todo.pop()
        if x not in in_compile:
            in_compile.add(x)
            todo += kids.get(x, [])
    for pid, (tk, rss, u, _pp, _cmd, _tty) in s1.items():
        if pid in in_compile:
            c = comp.setdefault(u or "(기타)", {"user": u or "(기타)", "cpu_cores": 0.0, "mem_gib": 0.0, "procs": 0})
            c["cpu_cores"] += max(tk - s0.get(pid, (tk,))[0], 0) / hz / dt
            c["mem_gib"] += rss / GIB
            c["procs"] += 1
        e = users.setdefault(u or "(기타)", {"user": u or "(기타)", "cpu_cores": 0.0, "mem_gib": 0.0, "procs": 0})
        e["cpu_cores"] += max(tk - s0.get(pid, (tk,))[0], 0) / hz / dt
        e["mem_gib"] += rss / GIB
        e["procs"] += 1
    rows = sorted(users.values(), key=lambda e: -(e["cpu_cores"] + e["mem_gib"] / 20))
    crows = sorted(comp.values(), key=lambda e: -e["mem_gib"])
    for e in rows + crows:
        e["cpu_cores"], e["mem_gib"] = round(e["cpu_cores"], 1), round(e["mem_gib"], 1)
    try:
        lim = Path("/sys/fs/cgroup/memory.max").read_text().strip()
        mem_max = int(lim) / GIB if lim.isdigit() else None
    except OSError:
        mem_max = None
    cg = cgroup_gib()
    ncpu = cpu_limit()
    used = sum(e["cpu_cores"] for e in rows)  # 반올림 전 합계가 아니어도 코어 단위라 충분
    online = sorted({u for _, _, u, _, _, tty in s1.values() if u and tty})  # 터미널이 열려 있는 사용자
    npu_u = npu_users()
    return {"cpu_pct": round(100 * used / ncpu, 1) if ncpu else None, "cpu_cores_used": round(used, 1), "cpus": ncpu,
            "mem_gib": round(cg, 1) if cg is not None else None, "mem_max_gib": round(mem_max, 1) if mem_max else None,
            "mem_free_gib": round(mem_max - cg, 1) if mem_max and cg is not None else None, "online": online,
            "users": [e for e in rows if e["user"] != "(기타)" or e["cpu_cores"] >= 0.5 or e["mem_gib"] >= 2],
            "compile": crows, "npu": npu_status(), "npu_users": sorted({u for u, _ in npu_u}),
            "npu_by_device": {d: sorted(u for u, x in npu_u if x == d) for d in sorted({x for _, x in npu_u if x})}}


CHAT_KEEP, CHAT_MAX = 200, 200  # 보관 줄 수, 한 줄 최대 글자 수


def say(a):
    """워키토키: 한 줄 메시지를 남긴다. 다른 사람의 대시보드에 뜬다. '-' 이면 표준입력에서 읽는다."""
    text = (sys.stdin.read() if a.text == ["-"] else " ".join(a.text)).strip().replace("\n", " ")[:CHAT_MAX]
    if not text:
        sys.exit("사용법: fury say <한 줄 메시지>")
    user = whoami()
    post_chat(user, text)
    print(f"fury: 전달했어요. ({user}: {text})")
    return 0


def post_chat(user, text):
    with locked():
        f = HOME / "chat.jsonl"
        lines = (f.read_text().splitlines() if f.exists() else [])[-(CHAT_KEEP - 1):]
        lines.append(json.dumps({"t": round(now()), "user": user, "text": text[:CHAT_MAX]}, ensure_ascii=False))
        tmp = f.with_suffix(".tmp")
        tmp.write_text("\n".join(lines) + "\n")
        os.replace(tmp, f)


def chat_recent(n=15):
    try:
        return [json.loads(x) for x in (HOME / "chat.jsonl").read_text().splitlines()[-n:]]
    except (OSError, ValueError):
        return []


def snapshot():
    r = build_report()
    hl = hour_load(records())
    cur, avg = time.localtime().tm_hour, sum(hl) / 24
    ratio = hl[cur] / avg if avg else 0
    r.update(lanes=lanes_view(), free=r["holder"] is None and not r["queue"], activity=activity(), machine=machine(), chat=chat_recent(), hour=cur,
             hour_load=[round(x / 60, 1) for x in hl], congestion="자료부족" if sum(hl) < 3600 else "혼잡" if ratio >= 1.5 else "한산" if ratio < 0.5 else "보통")
    return r


def brief(a):
    """토큰을 아끼는 한 줄 요약. -s 는 Claude Code 상태줄용 초단문."""
    s = snapshot()
    h, q, act = s["holder"], len(s["queue"]), s["activity"]
    if a.short:
        head = "🟢FURY free" if s["free"] else f"🔴FURY {h['user']} {h['min']:.0f}m q{q}" if h else f"🟡FURY q{q}"
        print(head + (" ⚙" if act["compile"] else "") + (" 🌐" if act["serving"] else ""))
        return 0
    state = "FREE" if s["free"] else f"BUSY {h['user']} {h['min']:.0f}분 대기{q}명" if h else f"대기{q}명"
    yn = lambda b: "예" if b else "아니오"
    print(f"{state} | 시간대 {s['congestion']} | 컴파일 {yn(act['compile'])} 서빙 {yn(act['serving'])}"
          )
    return 0


def usage(a):
    """누가 얼마나 썼는지 한 줄씩. --user 로 한 명만."""
    for u in build_report(a.days)["users"]:
        if not a.user or u["user"] == a.user:
            print(f"{u['user']} 독점{u['exclusive_min']}분(경합{u['contested_min']}분) {u['sessions']}회 알림{u['violations']} "
                  f"페널티{u['penalty_min']}분 credit{u['credit_min']:+}분")
    return 0


def snap(a):
    """대시보드가 SSH로 호출하는 JSON 출력. AI 토큰과 무관."""
    print(json.dumps(snapshot(), ensure_ascii=False))
    return 0


def disk(a):
    u = shutil.disk_usage(ROOT)
    print(f"df 표시: 전체 {u.total / 2**40:.2f}TB, 사용 {u.used / 2**40:.2f}TB, 여유 {u.free / 2**40:.2f}TB")
    print("※ 가상화 환경이면 실제 사용 가능 용량은 이보다 훨씬 작을 수 있습니다. 폴더별 실사용:")
    for d in sorted(Path(ROOT).iterdir()):
        if d.is_dir() and not d.name.startswith("."):
            r = subprocess.run(["du", "-sk", str(d)], capture_output=True, text=True)
            print(f"  {d.name}: {int(r.stdout.split()[0]) / 2**20:.1f}GB" if r.stdout else f"  {d.name}: ?")
    return 0


def audit(a):
    do_audit()
    return 0


def flag(user, why):
    """같은 사용자는 30분에 한 번만 알림 기록 (한 번의 감시에서 프로세스가 여러 개여도 1건)."""
    with locked():
        if any(r.get("kind") == "violation" and r["user"] == user and now() - r["end"] < 1800 for r in records()):
            return
        violation(user, why)


def auto_audit():
    """cron 없이도 알림을 남기도록, fury 명령이 실행될 때 1분에 한 번만 audit 수행."""
    try:
        with locked():
            stamp = HOME / "audit.stamp"
            if stamp.exists() and now() - stamp.stat().st_mtime < 60:
                return
            stamp.touch()
        do_audit()
    except Exception:  # 감시 실패가 본 명령을 막으면 안 된다
        pass


def do_audit():
    """fury 밖에서 도는 무거운 프로세스를 찾아 알림 기록. shortcut: ps의 pcpu는 평균값, Linux /proc 전용."""
    cpu, mem = float(os.environ.get("FURY_CPU", 400)), float(os.environ.get("FURY_MEM_GB", 16)) * 2**20
    holder = load()["holder"]
    ps = subprocess.run(["ps", "-eo", "pid=,pcpu=,rss=,args="], capture_output=True, text=True).stdout
    for line in ps.splitlines():
        pid, c, rss, args = line.split(None, 3)
        if float(c) < cpu and float(rss) < mem:
            continue
        if re.search(os.environ.get("FURY_SERVE_RE", SERVE_RE), args):
            continue  # 팀 프로젝트용 NPU 서빙은 독점이 아니므로 위반 대상이 아니다
        try:
            if b"FURY_SESSION=1" in Path(f"/proc/{pid}/environ").read_bytes():
                continue
            user = user_of(os.readlink(f"/proc/{pid}/cwd"))
        except OSError:
            continue
        if not user or (holder and holder["user"] == user):
            continue
        flag(user, f"fury 없이 무거운 작업이 돌고 있는 것 같아요: {args[:80]}")


def main(argv=None):
    ap = argparse.ArgumentParser(prog="fury")
    ap.add_argument("--version", action="version", version="fury 0.2.0")
    sub = ap.add_subparsers(dest="c", required=True)
    r = sub.add_parser("run")
    r.add_argument("-x", "--exclusive", action="store_true", help="독점 모드 (컴파일, 성능측정, NPU 점유)")
    r.add_argument("--max", type=int, default=180, help="독점 예정 시간(분). 넘기고 대기자가 있으면 알림만 하고 강제 종료는 하지 않음")
    r.add_argument("-q", "--quick", action="store_true", help=f"짧은 독점(최대 {QUICK_MAX}분). 5초 양보 없이, 페널티가 낮으면 먼저 처리")
    r.add_argument("--why", default="", help="독점 사유(성능측정, 컴파일 등)")
    r.add_argument("--on-start", help="작업이 실제로 시작될 때 실행할 셸 명령 (환경변수 FURY_EVENT/USER/CMD, 표준입력으로 JSON)")
    r.add_argument("--on-done", help="작업이 끝났을 때 실행할 셸 명령 (FURY_RC, FURY_OK, FURY_SECONDS, FURY_REASON, FURY_PEAK_GIB 추가)")
    r.add_argument("--status-file", help="queued/start/done 상태를 이 경로에 JSON으로 계속 덮어쓴다(폴링용)")
    r.add_argument("--say", action="store_true", help="시작과 끝을 워키토키로 같이 쓰는 사람들에게 알린다")
    r.add_argument("--light", action="store_true", help=f"가벼운 작업(메모리 {LIGHT_GIB} GiB 이하, {LIGHT_MIN}분 이내, 예: 연산 하나짜리 점검 컴파일). 컴파일 줄과 따로, 같은 사람은 한 번에 하나씩")
    r.add_argument("--no-queue", action="store_true", help="컴파일이어도 내 줄서기(한 번에 하나씩)를 건너뜀")
    r.add_argument("--pause-serving", action="store_true", help="독점 동안 서빙을 내리고 끝나면 다시 올림 (serve.json 필요)")
    r.add_argument("cmd", nargs=argparse.REMAINDER)
    b = sub.add_parser("brief", help="한 줄 요약(토큰 절약)")
    b.add_argument("-s", "--short", action="store_true", help="상태줄용 초단문")
    u = sub.add_parser("usage", help="누가 얼마나 썼는지 한 줄씩")
    u.add_argument("--days", type=int, default=7)
    u.add_argument("--user")
    sub.add_parser("snapshot", help="현황 전체를 JSON으로 (fury_dashboard.py 가 사용)")
    s = sub.add_parser("say", help="한 줄 메시지를 남긴다(다른 사람 대시보드에 표시)")
    s.add_argument("text", nargs="+")
    for n in ("status", "disk", "audit"):
        sub.add_parser(n)
    p = sub.add_parser("report", help="사용자별 사용량/점수, 오래 걸린 작업")
    p.add_argument("--days", type=int, default=7)
    p.add_argument("--top", type=int, default=5)
    p.add_argument("--json", action="store_true", help="AI가 읽기 좋은 JSON 출력")
    a = ap.parse_args(argv)
    if a.c in ("run", "status", "brief", "snapshot"):
        auto_audit()
    return {"run": run, "status": status, "disk": disk, "audit": audit, "report": report,
            "brief": brief, "usage": usage, "snapshot": snap, "say": say}[a.c](a)


if __name__ == "__main__":
    sys.exit(main())

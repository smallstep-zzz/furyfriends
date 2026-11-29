#!/usr/bin/env python3
"""FuryFriends 설치기 (내 PC에서 실행). 여러 번, 여러 명이 실행해도 중복 설치되지 않는다.

  python3 fury_setup.py                                       # 인자 없이: 전부 자동 (서버 찾기, 스킬/지침 설치, 내 폴더 이름 추정)
  python3 fury_setup.py furiosa-npu1                       # 서버에 fury 설치/갱신
  python3 fury_setup.py furiosa-npu1 --claude-skill --codex # + 내 PC의 Claude Code 스킬, Codex 지침
  python3 fury_setup.py --agents-file ~/.openclaw/AGENTS.md    # 다른 AI 도구의 지침 파일에도 주입

서버: 내용(sha256)이 같으면 건너뛰고, 심볼릭 링크도 이미 맞으면 그대로 둔다. (cron은 쓰지 않는다: 위반 감지는 fury 실행 시 자동)
PC: 지침은 <!-- furyfriends:start/end --> 표시 구간만 교체하므로 기존 내용은 보존된다.
"""
import argparse, getpass, hashlib, json, re, shlex, subprocess, sys
from pathlib import Path

HERE = Path(__file__).parent
CONF = Path("~/.furyfriends.json").expanduser()  # {"host": ..., "user": ...} AI 스킬과 대시보드가 읽는다
BEGIN, END = "<!-- furyfriends:start -->", "<!-- furyfriends:end -->"


def sh(host, script, data=None, timeout=60):
    """원격(또는 local) 쉘 실행. SSH가 멈춰도 timeout 후 (124, "", 사유)를 돌려준다."""
    argv = ["sh", "-c", script] if host == "local" else [
        "ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=10", "-o", "ServerAliveInterval=5", "-o", "ServerAliveCountMax=3", host, script]
    try:
        r = subprocess.run(argv, capture_output=True, timeout=timeout,
                           **({"input": data} if data is not None else {"stdin": subprocess.DEVNULL}))
    except subprocess.TimeoutExpired:
        return 124, "", f"시간 초과({timeout}초): SSH 응답이 없습니다"
    return r.returncode, r.stdout.decode().strip(), r.stderr.decode().strip()


def conf():
    try:
        return json.loads(CONF.read_text())
    except (OSError, ValueError):
        return {}


def ssh_hosts(path="~/.ssh/config", depth=0):
    """ssh config 의 Host 별칭 목록 (와일드카드 제외, Include 따라감)."""
    try:
        lines = Path(path).expanduser().read_text().splitlines()
    except OSError:
        return []
    out = []
    for l in lines:
        w = l.split()
        if not w:
            continue
        if w[0].lower() == "host":
            out += [h for h in w[1:] if not set(h) & set("*?!")]
        elif w[0].lower() == "include" and depth < 3:
            for pat in w[1:]:
                base = Path(pat).expanduser()
                base = base if base.is_absolute() else Path("~/.ssh").expanduser() / base
                for f in sorted(base.parent.glob(base.name)):
                    out += ssh_hosts(f, depth + 1)
    return out


def guess_user(host):
    """서버 /root 아래 폴더 중 내 로컬 계정명과 같은 것을 내 이름으로 추정. (추정값, 폴더 목록)"""
    _, out, _ = sh(host, "ls -1 /root", timeout=30)
    dirs = [d for d in out.split() if not d.startswith(".") and d != "lost+found"]
    norm = lambda x: re.sub(r"[^a-z0-9]", "", x.lower())
    hit = [d for d in dirs if norm(d) == norm(getpass.getuser())]
    return (hit[0] if hit else None), dirs


def explain(err, host):
    """SSH 오류를 사람이 할 일로 풀어 쓴다."""
    if "HOST IDENTIFICATION HAS CHANGED" in err or "Host key verification failed" in err:
        return (f"서버의 SSH 호스트 키가 바뀌었습니다. 서버가 재설치된 것인지 관리자에게 확인한 뒤, 맞다면 "
                f"`ssh-keygen -R <호스트>` 로 옛 키를 지우고 `ssh {host}` 로 한 번 접속해 새 키를 수락하세요. (자동으로 우회하지 않습니다)")
    if "Permission denied" in err:
        return f"SSH 키 로그인이 되지 않습니다. `ssh {host}` 가 비밀번호 없이 접속되는지 확인하세요."
    if "시간 초과" in err or "timed out" in err or "refused" in err:
        return f"서버에 연결할 수 없습니다 ({err.splitlines()[-1] if err else ''}). 네트워크/VPN/서버 상태를 확인하세요."
    return err


def install_server(host, rdir, link):
    q, src = shlex.quote, (HERE / "fury.py").read_bytes()
    want, f = hashlib.sha256(src).hexdigest(), f"{rdir}/fury.py"
    rc, out, err = sh(host, "python3 -c 'import sys; print(sys.version_info >= (3, 8))'")
    if out != "True":
        sys.exit(f"서버 확인 실패: {explain(err, host) or 'python3 (3.8 이상)가 필요합니다'}")
    _, cur, _ = sh(host, f"( sha256sum {q(f)} || shasum -a 256 {q(f)} ) 2>/dev/null | cut -d' ' -f1")
    changed = cur != want
    if changed:  # 임시 파일에 쓰고 mv 하므로 동시에 설치해도 깨지지 않는다
        rc, _, err = sh(host, f"mkdir -p {q(rdir)} && cat > {q(f)}.$$ && chmod 755 {q(f)}.$$ && mv {q(f)}.$$ {q(f)}", src, timeout=120)
        if rc:
            sys.exit(f"업로드 실패: {explain(err, host)}")
    rc, _, err = sh(host, f"ln -sfn {q(f)} {q(link)}")
    if rc:
        sys.exit(f"링크 생성 실패({link}): {err}")
    _, ver, _ = sh(host, f"{q(link)} --version")
    _, sv, _ = sh(host, f"test -f {q(rdir)}/serve.json && echo yes")
    print(f"서버: {'설치/갱신됨' if changed else '이미 최신(변경 없음)'} - {ver}")
    print("  서버가 재시작되면 /usr/local/bin 링크가 사라질 수 있습니다. 그때는 이 명령을 다시 실행하세요.")
    if sv != "yes":
        print(f"  참고: NPU 서빙을 일시중지하려면 {rdir}/serve.json 이 필요합니다 (RULES.md 2-4).")
    return "installed" if changed else "unchanged"


def uninstall_server(host, rdir, link, purge=False, force=False):
    """fury 링크와 fury.py 제거. --purge 면 기록(log.jsonl 등)까지 폴더째 삭제. 누가 독점 중이면 --force 없이는 거부."""
    q = shlex.quote
    rc, held, _ = sh(host, f"grep -qs '\"holder\": {{' {q(rdir)}/state.json && echo held")
    if held == "held" and not force:
        sys.exit("누군가 독점 사용 중입니다. 끝난 뒤 다시 실행하거나 --force 를 쓰세요.")
    rc, _, err = sh(host, f"rm -f {q(link)} {q(rdir)}/fury.py {q(rdir)}/fury.py.*")
    if rc:
        sys.exit(f"제거 실패: {explain(err, host)}")
    if purge:
        if Path(rdir).name != ".furyfriends":
            sys.exit("--purge 는 이름이 .furyfriends 인 폴더에만 허용됩니다.")
        sh(host, f"rm -rf {q(rdir)}")
    print(f"서버: 제거됨 ({'기록까지 삭제' if purge else '기록은 ' + rdir + ' 에 보존'})")


def remove_block(path):
    p = Path(path).expanduser()
    old = p.read_text() if p.exists() else ""
    if BEGIN not in old or END not in old:
        print(f"지침: {p} 제거할 것 없음")
        return False
    a, b = old.index(BEGIN), old.index(END) + len(END)
    new = (old[:a].rstrip("\n") + "\n" + old[b:].lstrip("\n")).strip("\n")
    p.write_text(new + "\n" if new else "")
    print(f"지침: {p} 에서 FuryFriends 구간 제거됨")
    return True


def remove_skill(dest):
    d = Path(dest).expanduser()
    if not (d / "SKILL.md").exists():
        print(f"스킬: {d} 제거할 것 없음")
        return False
    (d / "SKILL.md").unlink()
    try:
        d.rmdir()
    except OSError:
        pass
    print(f"스킬: {d} 제거됨")
    return True


def inject(path, text):
    """path 의 furyfriends 표시 구간만 교체(없으면 끝에 추가). 변경 여부를 돌려준다."""
    p = Path(path).expanduser()
    old = p.read_text() if p.exists() else ""
    block = f"{BEGIN}\n{text.strip()}\n{END}\n"
    if BEGIN in old and END in old:
        a, b = old.index(BEGIN), old.index(END) + len(END)
        new = old[:a] + block.rstrip("\n") + old[b:]
    else:
        new = old + ("\n" if old and not old.endswith("\n\n") else "") + block
    if new == old:
        print(f"지침: {p} 이미 최신")
        return False
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(new)
    print(f"지침: {p} 갱신됨")
    return True


def install_skill(dest):
    s, d = (HERE / "skills/furyfriends/SKILL.md").read_text(), Path(dest).expanduser() / "SKILL.md"
    if d.exists() and d.read_text() == s:
        print(f"스킬: {d} 이미 최신")
        return False
    d.parent.mkdir(parents=True, exist_ok=True)
    d.write_text(s)
    print(f"스킬: {d} 설치됨")
    return True


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("host", nargs="?", help="~/.ssh/config 의 Host 별칭 또는 user@host (생략하면 서버 설치는 건너뜀)")
    ap.add_argument("--remote-dir", default="/root/.furyfriends")
    ap.add_argument("--link", default="/usr/local/bin/fury", help="서버의 fury 명령 위치")
    ap.add_argument("--claude-skill", action="store_true", help="~/.claude/skills/furyfriends 에 스킬 설치")
    ap.add_argument("--codex", action="store_true", help="~/.codex/AGENTS.md 에 지침 주입")
    ap.add_argument("--user", help="서버에서 내 폴더 이름 (/root/<이름>). 생략하면 추정")
    ap.add_argument("--uninstall", action="store_true", help="설치한 것을 제거 (host/--claude-skill/--codex/--agents-file 로 대상 선택)")
    ap.add_argument("--purge", action="store_true", help="--uninstall 과 함께: 서버의 기록(log.jsonl)까지 삭제")
    ap.add_argument("--force", action="store_true", help="--uninstall 을 누가 독점 중이어도 실행")
    ap.add_argument("--agents-file", action="append", default=[], help="지침을 주입할 파일(여러 번 가능)")
    a = ap.parse_args()
    files = a.agents_file + (["~/.codex/AGENTS.md"] if a.codex else [])
    if a.uninstall:
        if a.host:
            uninstall_server(a.host, a.remote_dir, a.link, a.purge, a.force)
        if a.claude_skill:
            remove_skill("~/.claude/skills/furyfriends")
        for path in files:
            remove_block(path)
        return
    auto = not (a.host or a.claude_skill or a.codex or a.agents_file or a.user)
    if auto:  # 인자 없이 실행: 있는 것만 알아서 설치
        a.host = conf().get("host")
        if not a.host:
            cand = [h for h in ssh_hosts() if re.search(r"furiosa|npu", h, re.I)]
            if len(cand) != 1:
                sys.exit("NPU 서버의 SSH 별칭을 알려 주세요: python3 fury_setup.py <별칭>\n"
                         + (f"~/.ssh/config 후보: {', '.join(cand or ssh_hosts()) or '없음'}"))
            a.host = cand[0]
        a.claude_skill, a.codex = Path("~/.claude").expanduser().is_dir(), Path("~/.codex").expanduser().is_dir()
    if a.host:
        install_server(a.host, a.remote_dir, a.link)
        user, dirs = (a.user or conf().get("user")), None
        if not user:
            user, dirs = guess_user(a.host)
        CONF.write_text(json.dumps({"host": a.host, "user": user}, ensure_ascii=False))
        print(f"내 설정: host={a.host} user={user or '미정'} ({CONF})")
        if not user:
            print(f"  내 폴더 이름을 모르겠습니다. 서버 폴더: {', '.join(dirs or [])}\n  python3 fury_setup.py --user <내 폴더 이름> 으로 알려 주세요.")
    elif a.user:
        CONF.write_text(json.dumps({**conf(), "user": a.user}, ensure_ascii=False))
        print(f"내 설정: user={a.user}")
    if a.claude_skill:
        install_skill("~/.claude/skills/furyfriends")
    agents = (HERE / "AGENTS.md").read_text()
    for path in files:
        inject(path, agents)
    if not (a.host or a.claude_skill or a.codex or a.agents_file):
        ap.print_help()
    else:
        print("끝. 서버에서는 /root/<내이름>/ 폴더에서 작업하거나 FURY_USER=<내이름> 을 지정하세요.")


if __name__ == "__main__":
    main()

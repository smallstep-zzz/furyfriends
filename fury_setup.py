#!/usr/bin/env python3
"""FuryFriends 설치기 (내 PC에서 실행). 여러 번, 여러 명이 실행해도 중복 설치되지 않는다.

  python3 fury_setup.py furiosa-npu1                       # 서버에 fury 설치/갱신
  python3 fury_setup.py furiosa-npu1 --claude-skill --codex # + 내 PC의 Claude Code 스킬, Codex 지침
  python3 fury_setup.py --agents-file ~/.openclaw/AGENTS.md    # 다른 AI 도구의 지침 파일에도 주입

서버: 내용(sha256)이 같으면 건너뛰고, 심볼릭 링크도 이미 맞으면 그대로 둔다. (cron은 쓰지 않는다: 위반 감지는 fury 실행 시 자동)
PC: 지침은 <!-- furyfriends:start/end --> 표시 구간만 교체하므로 기존 내용은 보존된다.
"""
import argparse, hashlib, shlex, subprocess, sys
from pathlib import Path

HERE = Path(__file__).parent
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
    if sv != "yes":
        print(f"  참고: NPU 서빙을 일시중지하려면 {rdir}/serve.json 이 필요합니다 (RULES.md 2-4).")
    return "installed" if changed else "unchanged"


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
    ap.add_argument("--agents-file", action="append", default=[], help="지침을 주입할 파일(여러 번 가능)")
    a = ap.parse_args()
    if a.host:
        install_server(a.host, a.remote_dir, a.link)
    if a.claude_skill:
        install_skill("~/.claude/skills/furyfriends")
    agents = (HERE / "AGENTS.md").read_text()
    for path in a.agents_file + (["~/.codex/AGENTS.md"] if a.codex else []):
        inject(path, agents)
    if not (a.host or a.claude_skill or a.codex or a.agents_file):
        ap.print_help()
    else:
        print("끝. 서버에서는 /root/<내이름>/ 폴더에서 작업하거나 FURY_USER=<내이름> 을 지정하세요.")


if __name__ == "__main__":
    main()

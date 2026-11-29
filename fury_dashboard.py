#!/usr/bin/env python3
"""FuryFriends 대시보드: 내 PC에서 실행한다. NPU 서버에는 아무것도 띄우지 않고,
SSH로 `fury snapshot`(JSON)만 주기적으로 실행해 로컬 브라우저에 보여준다. AI 토큰을 쓰지 않는다.

  python3 fury_dashboard.py furiosa-npu1            # 5초마다 조회, 브라우저 자동 열림
  python3 fury_dashboard.py furiosa-npu1 --interval 10
  python3 fury_dashboard.py local --cmd "python3 fury.py snapshot"   # 서버 자체에서 시험할 때
"""
import argparse, json, os, subprocess, threading, time, webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

PAGE = """<!doctype html><meta charset=utf-8><meta name=viewport content="width=device-width,initial-scale=1">
<title>FuryFriends</title>
<style>
:root{color-scheme:light dark;--g:#2e9e5b;--r:#d6453d;--y:#c98a12}
body{font:15px system-ui,sans-serif;max-width:860px;margin:24px auto;padding:0 16px}
.top{display:flex;align-items:center;gap:14px;padding:18px;border-radius:12px;border:1px solid #8884}
#info{margin-left:auto;align-self:flex-start;cursor:pointer;border:1px solid #8886;background:none;color:inherit;border-radius:99px;padding:3px 12px;font-size:13px}
#about{display:none;margin-top:10px;padding:12px 16px;border-radius:10px;background:#8881;font-size:14px}
.dot{width:20px;height:20px;border-radius:50%;flex:none}
#state{font-size:20px;font-weight:600}#sub{opacity:.7;font-size:13px;word-break:break-all}
.row{display:flex;gap:8px;flex-wrap:wrap;margin-top:12px}
.badge{padding:3px 12px;border-radius:99px;border:1px solid #8886;font-size:13px}.on{background:var(--y);color:#fff;border-color:transparent}
.hot{background:var(--r);color:#fff;border-color:transparent}.cool{background:var(--g);color:#fff;border-color:transparent}
table{width:100%;border-collapse:collapse}td,th{text-align:left;padding:6px 8px;border-bottom:1px solid #8883}
.bars{display:flex;align-items:flex-end;gap:3px;height:70px}.bars div{flex:1;background:#8886;border-radius:2px 2px 0 0;min-height:2px}.bars .cur{background:var(--r)}
h2{font-size:14px;margin:22px 0 6px;opacity:.7}
</style>
<div class=top><div class=dot id=dot></div><div><div id=state>...</div><div id=sub></div></div><button id=info aria-expanded=false>ⓘ info</button></div>
<div id=about>FuryFriends는 여러 명이 함께 쓰는 NPU 서버에서 컴파일·성능 측정 같은 무거운 작업을 순번제로 돌려, 서로 막히지 않고 공평하게 쓰도록 조율합니다.</div>
<div class=row id=badges></div>
<h2>시간대별 독점 사용량 (최근 14일, 빨강 = 지금)</h2><div class=bars id=bars></div>
<h2>사용자 (우선순위순, credit + = 혜택)</h2><table id=users></table>
<h2>대기열</h2><div id=queue></div>
<h2>오래 걸린 작업</h2><table id=slow></table>
<h2>메모리 많이 쓴 작업</h2><table id=heavy></table>
<div id=meta style="opacity:.6;font-size:12px;margin-top:14px"></div>
<script>
const $=s=>document.querySelector(s);
const el=(t,x,c)=>{const e=document.createElement(t);if(x!=null)e.textContent=x;if(c)e.className=c;return e};
const fill=(t,head,rows)=>{t.replaceChildren();const h=el('tr');head.forEach(x=>h.append(el('th',x)));t.append(h);
  rows.forEach(r=>{const tr=el('tr');r.forEach(x=>tr.append(el('td',x)));t.append(tr)})};
async function tick(){
  let r;try{r=await(await fetch('/api')).json()}catch(e){$('#state').textContent='대시보드 프로세스 연결 끊김';return}
  $('#meta').textContent=(r.error?'⚠ '+r.error+' · ':'')+(r.updated?'마지막 갱신 '+Math.round(Date.now()/1000-r.updated)+'초 전':'');
  const s=r.data;if(!s){$('#state').textContent='서버 조회 중...';$('#sub').textContent=r.error||'';return}
  const h=s.holder;
  $('#dot').style.background=s.free?'var(--g)':h?'var(--r)':'var(--y)';
  $('#state').textContent=s.free?'바로 사용 가능':h?h.user+' 독점 중 ('+h.min+'분)':'순번 정리 중';
  $('#sub').textContent=h?h.cmd:'대기 '+s.queue.length+'명';
  const b=$('#badges');b.replaceChildren(
    el('span','⚙ 컴파일 '+(s.activity.compile?'진행 중':'없음'),'badge'+(s.activity.compile?' on':'')),
    el('span','🌐 NPU 서빙 '+(s.activity.serving?'진행 중':'없음'),'badge'+(s.activity.serving?' on':'')),
    el('span','지금 시간대: '+s.congestion,'badge '+(s.congestion=='혼잡'?'hot':s.congestion=='한산'?'cool':'')));
  const mx=Math.max(1,...s.hour_load);$('#bars').replaceChildren(...s.hour_load.map((v,i)=>{
    const d=el('div',null,i==s.hour?'cur':'');d.style.height=(v/mx*100)+'%';d.title=i+'시: '+v+'분';return d}));
  fill($('#users'),['순위','사용자','페널티(분)','credit(분)','독점(분)','경합(분)','회','알림'],
    s.users.map(u=>[u.priority_rank,u.user,u.penalty_min,(u.credit_min>0?'+':'')+u.credit_min,u.exclusive_min,u.contested_min,u.sessions,u.violations]));
  $('#queue').textContent=s.queue.length?s.queue.map((q,i)=>(i+1)+'. '+q.user+' '+q.cmd).join(' / '):'없음';
  fill($('#heavy'),['GiB','사용자','시작','명령'],(s.heavy_mem_jobs||[]).map(j=>[j.peak_gib,j.user,j.start,j.cmd]));
  fill($('#slow'),['분','사용자','시작','종료','명령'],s.slow_jobs.map(j=>[j.min,j.user,j.start,j.reason,j.cmd]));
}
$('#info').onclick=()=>{const a=$('#about'),o=a.style.display!='block';a.style.display=o?'block':'none';$('#info').setAttribute('aria-expanded',o)};
tick();setInterval(tick,3000);
</script>"""

state = {"data": None, "updated": 0, "error": "첫 조회 중..."}


def poll(host, cmd, interval):
    argv = cmd.split() if host == "local" else [
        "ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=5", "-o", "ServerAliveInterval=5", "-o", "ServerAliveCountMax=3", "-o", "ControlMaster=auto",
        "-o", "ControlPath=~/.ssh/fury-%C", "-o", "ControlPersist=60", host, cmd]
    while True:
        try:
            r = subprocess.run(argv, capture_output=True, text=True, timeout=20, stdin=subprocess.DEVNULL)
            if r.returncode:
                raise RuntimeError((r.stderr.strip().splitlines() or [f"종료코드 {r.returncode}"])[-1])
            state.update(data=json.loads(r.stdout), updated=time.time(), error=None)
        except Exception as e:  # 실패해도 마지막 데이터는 유지하고 오류만 표시
            state["error"] = str(e)[:200]
        time.sleep(interval)


class H(BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path.startswith("/api"):
            body, ct = json.dumps(state, ensure_ascii=False).encode(), "application/json"
        else:
            body, ct = PAGE.encode(), "text/html; charset=utf-8"
        self.send_response(200)
        self.send_header("Content-Type", ct)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *_):
        pass


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("host", nargs="?", help="~/.ssh/config 의 Host 별칭 또는 user@host (또는 local). 생략하면 fury_setup.py 가 저장한 서버")
    ap.add_argument("--interval", type=float, default=5, help="조회 주기(초)")
    ap.add_argument("--port", type=int, default=8765)
    ap.add_argument("--cmd", default="fury snapshot", help="서버에서 실행할 명령")
    ap.add_argument("--no-open", action="store_true")
    a = ap.parse_args()
    if not a.host:
        try:
            a.host = json.loads(open(os.path.expanduser("~/.furyfriends.json")).read())["host"]
        except (OSError, ValueError, KeyError):
            ap.error("서버를 알 수 없습니다. 먼저 python3 fury_setup.py 를 실행하거나 호스트를 지정하세요.")
    threading.Thread(target=poll, args=(a.host, a.cmd, a.interval), daemon=True).start()
    url = f"http://127.0.0.1:{a.port}"
    print(f"FuryFriends 대시보드: {url}  ({a.interval}초마다 {a.host} 조회, Ctrl-C로 종료)")
    if not a.no_open:
        webbrowser.open(url)
    ThreadingHTTPServer(("127.0.0.1", a.port), H).serve_forever()

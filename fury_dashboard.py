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
<h2>지금 서버 사용 현황</h2><div class=row id=load></div><table id=who></table><div id=npu style="margin-top:8px"></div>
<h2>워키토키 (한 줄 메시지, 모두의 대시보드에 표시)</h2>
<form id=sayf style="display:flex;gap:6px"><input id=say maxlength=200 placeholder="예: 10분 뒤 컴파일 시작해요" style="flex:1;padding:7px;border-radius:8px;border:1px solid #8886;background:none;color:inherit"><button>보내기</button></form>
<div id=chat style="margin-top:8px;font-size:14px"></div>
<h2>시간대별 독점 사용량 (최근 14일, 빨강 = 지금)</h2><div class=bars id=bars></div>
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
    el('span','🌐 NPU 서빙 '+(s.activity.serving?'진행 중':'없음'),'badge'+(s.activity.serving?' on':'')),
    el('span','지금 시간대: '+s.congestion,'badge '+(s.congestion=='혼잡'?'hot':s.congestion=='한산'?'cool':'')));
  const m=s.machine||{},pc=(v,mx)=>v==null?'-':Math.round(v)+(mx?'/'+Math.round(mx):'');
  $('#load').replaceChildren(
    ...((m.compile||[]).length?m.compile.map(c=>el('span','⚙ '+c.user+' 컴파일: 메모리 '+c.mem_gib+' GiB · CPU '+c.cpu_cores+'코어','badge on')):[el('span','⚙ 컴파일 없음','badge')]),
    el('span','남은 메모리 '+(m.mem_free_gib==null?'-':Math.round(m.mem_free_gib))+' GiB ('+pc(m.mem_gib,m.mem_max_gib)+' 사용)','badge'+(m.mem_max_gib&&m.mem_gib/m.mem_max_gib>=.6?' hot':'')),
    el('span','CPU '+(m.cpu_pct==null?'-':m.cpu_pct+'%')+' ('+(m.cpu_cores_used||0)+'/'+(m.cpus||'?')+'코어, 할당분 기준)','badge'+(m.cpu_pct>=80?' hot':'')),
    ...(s.lanes||[]).map(l=>el('span','📋 '+l.user.replace(':light','')+(l.user.endsWith(':light')?' 가벼운 줄':' 컴파일 줄')+': 실행 1 · 대기 '+l.waiting.length+'개 ('+l.waiting.map(w=>w.slice(0,30)).join(' → ')+')','badge on')),
    el('span','접속 중: '+((m.online||[]).join(', ')||'없음'),'badge'));
  fill($('#who'),['사용자','CPU(코어)','메모리(GiB)','프로세스'],(m.users||[]).map(u=>[u.user,u.cpu_cores,u.mem_gib,u.procs]));
  $('#npu').replaceChildren(...(m.npu||[]).map(d=>{const c=d.cores.filter(x=>x!=null);
    const who=((m.npu_by_device||{})[d.device]||[]).join(', ');const busy=c.length||d.mem_used>0||who;
    return el('span',d.device+(d.alive?'':' ✖')+(busy?' 사용 중'+(who?' ('+who+')':''):' 유휴')+' · 메모리 '+d.mem_used+'/'+d.mem_total+' GiB'+(c.length?' · 코어 '+c.map(x=>x+'%').join(' '):''),'badge'+(busy?' on':''))}));
  $('#chat').replaceChildren(...(s.chat||[]).slice().reverse().map(c=>{const d=new Date(c.t*1000);
    return el('div',d.toTimeString().slice(0,5)+'  '+c.user+': '+c.text)}));
  const mx=Math.max(1,...s.hour_load);$('#bars').replaceChildren(...s.hour_load.map((v,i)=>{
    const d=el('div',null,i==s.hour?'cur':'');d.style.height=(v/mx*100)+'%';d.title=i+'시: '+v+'분';return d}));
  $('#queue').textContent=s.queue.length?s.queue.map((q,i)=>(i+1)+'. '+q.user+' '+q.cmd).join(' / '):'없음';
  fill($('#heavy'),['GiB','사용자','시작','명령'],(s.heavy_mem_jobs||[]).map(j=>[j.peak_gib,j.user,j.start,(j.kind=='shared'?'':'[독점] ')+j.cmd]));
  fill($('#slow'),['분','사용자','시작','종료','명령'],s.slow_jobs.map(j=>[j.min,j.user,j.start,j.reason,j.cmd]));
}
$('#sayf').onsubmit=async e=>{e.preventDefault();const i=$('#say'),v=i.value.trim();if(!v)return;i.value='';
  const r=await fetch('/say',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({text:v})});
  const j=await r.json();if(!j.ok)$('#meta').textContent='⚠ 전송 실패: '+j.error;};
$('#info').onclick=()=>{const a=$('#about'),o=a.style.display!='block';a.style.display=o?'block':'none';$('#info').setAttribute('aria-expanded',o)};
tick();setInterval(tick,3000);
</script>"""

state = {"data": None, "updated": 0, "error": "첫 조회 중..."}


def ssh_argv(host, cmd):
    return cmd.split() if host == "local" else [
        "ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=5", "-o", "ServerAliveInterval=5", "-o", "ServerAliveCountMax=3", "-o", "ControlMaster=auto",
        "-o", "ControlPath=~/.ssh/fury-%C", "-o", "ControlPersist=60", host, cmd]


def send_say(text):
    """한 줄 메시지를 서버의 fury say 로 보낸다(본문은 표준입력으로 넘겨 따옴표 문제가 없다)."""
    cfg = state["cfg"]
    cmd = f"cd /root/{cfg['user']} && fury say -" if cfg.get("user") else "fury say -"
    r = subprocess.run(ssh_argv(cfg["host"], cmd) if cfg["host"] != "local" else cfg["say"].split(),
                       input=text, capture_output=True, text=True, timeout=20)
    if r.returncode:
        raise RuntimeError((r.stderr.strip().splitlines() or [f"종료코드 {r.returncode}"])[-1])


def poll(host, cmd, interval):
    argv = ssh_argv(host, cmd)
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

    def do_POST(self):
        ok, err = False, "잘못된 요청"
        origin = self.headers.get("Origin")
        if self.path == "/say" and self.headers.get("Content-Type", "").startswith("application/json") \
                and origin in (None, f"http://127.0.0.1:{self.server.server_port}"):
            try:
                n = min(int(self.headers.get("Content-Length", 0)), 2000)
                text = str(json.loads(self.rfile.read(n))["text"]).strip()[:200]
                if text:
                    send_say(text)
                    ok, err = True, ""
            except Exception as e:
                err = str(e)[:150]
        body = json.dumps({"ok": ok, "error": err}, ensure_ascii=False).encode()
        self.send_response(200 if ok else 400)
        self.send_header("Content-Type", "application/json")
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
    saved = {}
    try:
        saved = json.loads(open(os.path.expanduser("~/.furyfriends.json")).read())
    except (OSError, ValueError):
        pass
    if not a.host:
        a.host = saved.get("host")
        if not a.host:
            ap.error("서버를 알 수 없습니다. 먼저 python3 fury_setup.py 를 실행하거나 호스트를 지정하세요.")
    state["cfg"] = {"host": a.host, "user": saved.get("user") if saved.get("host") == a.host else None,
                    "say": a.cmd.replace("snapshot", "say -")}
    threading.Thread(target=poll, args=(a.host, a.cmd, a.interval), daemon=True).start()
    url = f"http://127.0.0.1:{a.port}"
    print(f"FuryFriends 대시보드: {url}  ({a.interval}초마다 {a.host} 조회, Ctrl-C로 종료)")
    if not a.no_open:
        webbrowser.open(url)
    ThreadingHTTPServer(("127.0.0.1", a.port), H).serve_forever()

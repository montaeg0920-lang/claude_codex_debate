"""
Claude ↔ Codex 토론 — 브라우저 화면 버전

  ai-debate web        브라우저 화면으로 실행 (터미널 창 유지)
  ai-debate-app        창 없이 실행 (바탕화면 바로가기가 이걸 실행)
  ai-debate shortcut   바탕화면 / 시작 메뉴에 바로가기 만들기

이 컴퓨터(127.0.0.1)에서만 접속되며, 브라우저 탭을 닫고 진행 중인 토론이 없으면 잠시 후 자동 종료된다.
"""
import datetime as dt
import json
import os
import shutil
import socket
import subprocess
import sys
import threading
import time
import uuid
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, quote, urlparse

import debate as core

SAVE_DIR = Path.home() / "AI토론기록"
IDLE_EXIT_SEC = 60      # 브라우저가 닫힌 뒤 이만큼 지나면 종료
FIRST_GRACE_SEC = 180   # 처음 브라우저가 열리기까지 기다리는 시간


# ───────────────────────── 세션 ─────────────────────────
class Session:
    def __init__(self, cfg):
        self.id = uuid.uuid4().hex[:12]
        self.cfg = cfg
        self.events = []
        self.cond = threading.Condition()
        self.cancel = threading.Event()
        self.busy = False
        self.transcript = None
        self.saved_path = None
        self.backend = core.Backend(cfg.get("backend", "cli"),
                                    cfg.get("claude_model") or None,
                                    cfg.get("codex_model") or None)

    def emit(self, ev):
        with self.cond:
            ev["seq"] = len(self.events)
            self.events.append(ev)
            self.cond.notify_all()

    def _save(self):
        t = self.transcript
        if not t or not t.items:
            return
        if not self.saved_path:
            self.saved_path = SAVE_DIR / f"{self.cfg['mode']}_{dt.datetime.now():%Y%m%d_%H%M%S}.md"
        t.save(str(self.saved_path))

    def run(self, fn):
        """fn()을 백그라운드에서 실행하고 끝나면 'idle' 이벤트를 보낸다."""
        if self.busy:
            return False
        self.busy = True
        self.cancel.clear()

        def work():
            try:
                fn()
            except core.Stopped:
                self.emit({"type": "info", "text": "중지됨"})
            except Exception as e:  # noqa: BLE001
                self.emit({"type": "error", "text": str(e)})
            finally:
                self.busy = False
                self._save()
                self.emit({"type": "idle", "saved": str(self.saved_path) if self.saved_path else ""})

        threading.Thread(target=work, daemon=True).start()
        return True

    def start(self):
        c = self.cfg
        mode, first, lang = c["mode"], c.get("first", "claude"), c.get("lang") or "한국어"
        if mode == "debate":
            def fn():
                self.transcript = core.run_debate(self.backend, c["topic"], int(c.get("rounds", 3)),
                                                  c.get("judge") or None, first, lang, self.emit, self.cancel)
        elif mode == "chat":
            def fn():
                self.transcript = core.run_chat(self.backend, c["topic"], int(c.get("turns", 6)),
                                                first, lang, self.emit, self.cancel)
        else:
            self.transcript = core.Transcript("3자 대화", self.emit, self.cancel)
            if not c.get("topic"):
                self.emit({"type": "idle", "saved": ""})
                return True
            return self.say(c["topic"])
        return self.run(fn)

    def say(self, text):
        c = self.cfg
        return self.run(lambda: core.group_round(self.backend, self.transcript, c.get("first", "claude"),
                                                 c.get("lang") or "한국어", text))


SESSIONS = {}
STATE = {"last_ping": None, "started": time.time()}


# ───────────────────────── HTTP ─────────────────────────
class Handler(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def _send(self, code, body, ctype="application/json; charset=utf-8", extra=None):
        data = body if isinstance(body, bytes) else body.encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(data)

    def _json(self, obj, code=200):
        self._send(code, json.dumps(obj, ensure_ascii=False))

    def _body(self):
        n = int(self.headers.get("Content-Length") or 0)
        return json.loads(self.rfile.read(n) or b"{}")

    def _session(self, sid):
        s = SESSIONS.get(sid)
        if not s:
            self._json({"error": "세션이 없습니다"}, 404)
        return s

    def do_GET(self):
        u = urlparse(self.path)
        q = {k: v[0] for k, v in parse_qs(u.query).items()}
        STATE["last_ping"] = time.time()
        if u.path == "/":
            return self._send(200, PAGE, "text/html; charset=utf-8")
        if u.path == "/api/ping":
            return self._json({"ok": True})
        if u.path == "/api/check":
            return self._json({"claude": bool(shutil.which("claude")), "codex": bool(shutil.which("codex")),
                               "save_dir": str(SAVE_DIR)})
        if u.path == "/api/events":
            s = self._session(q.get("id"))
            return s and self._stream(s, int(q.get("since", 0)))
        if u.path == "/api/transcript":
            s = self._session(q.get("id"))
            if s:
                md = s.transcript.to_markdown() if s.transcript else ""
                name = quote(f"{s.cfg['mode']}_{dt.datetime.now():%Y%m%d_%H%M}.md")
                return self._send(200, md, "text/markdown; charset=utf-8",
                                  {"Content-Disposition": f"attachment; filename*=UTF-8''{name}"})
            return None
        if u.path == "/api/open-folder":
            SAVE_DIR.mkdir(parents=True, exist_ok=True)
            open_path(SAVE_DIR)
            return self._json({"ok": True})
        return self._send(404, "not found", "text/plain")

    def do_POST(self):
        u = urlparse(self.path)
        STATE["last_ping"] = time.time()
        try:
            b = self._body()
        except ValueError:
            return self._json({"error": "잘못된 요청"}, 400)
        if u.path == "/api/start":
            if b.get("mode") not in ("debate", "chat", "group"):
                return self._json({"error": "모드를 선택하세요"}, 400)
            if b["mode"] != "group" and not (b.get("topic") or "").strip():
                return self._json({"error": "주제를 입력하세요"}, 400)
            s = Session(b)
            SESSIONS[s.id] = s
            s.start()
            return self._json({"id": s.id})
        if u.path == "/api/say":
            s = self._session(b.get("id"))
            if s:
                ok = s.say((b.get("text") or "").strip())
                return self._json({"ok": ok} if ok else {"error": "아직 답변 중이에요"}, 200 if ok else 409)
            return None
        if u.path == "/api/stop":
            s = self._session(b.get("id"))
            if s:
                s.cancel.set()
                return self._json({"ok": True})
            return None
        if u.path == "/api/quit":
            self._json({"ok": True})
            threading.Thread(target=lambda: (time.sleep(0.3), os._exit(0)), daemon=True).start()
            return None
        return self._json({"error": "not found"}, 404)

    def _stream(self, s, since):
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Connection", "keep-alive")
        self.end_headers()
        i = since
        try:
            while True:
                with s.cond:
                    if len(s.events) <= i:
                        s.cond.wait(timeout=15)
                    new = s.events[i:]
                if not new:
                    self.wfile.write(b": keepalive\n\n")
                for ev in new:
                    self.wfile.write(f"data: {json.dumps(ev, ensure_ascii=False)}\n\n".encode("utf-8"))
                    i += 1
                self.wfile.flush()
                STATE["last_ping"] = time.time()
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, OSError):
            return


# ───────────────────────── 실행 ─────────────────────────
def open_path(p):
    try:
        if os.name == "nt":
            os.startfile(str(p))  # type: ignore[attr-defined]
        elif sys.platform == "darwin":
            subprocess.Popen(["open", str(p)])
        else:
            subprocess.Popen(["xdg-open", str(p)])
    except OSError:
        pass


def find_app_browser():
    """주소창 없는 '앱 창'으로 띄울 수 있는 브라우저(Edge/Chrome) 경로를 찾는다."""
    cands = []
    if os.name == "nt":
        for env in ("ProgramFiles(x86)", "ProgramFiles", "LOCALAPPDATA"):
            base = os.environ.get(env)
            if base:
                cands += [os.path.join(base, "Microsoft", "Edge", "Application", "msedge.exe"),
                          os.path.join(base, "Google", "Chrome", "Application", "chrome.exe")]
    elif sys.platform == "darwin":
        cands += ["/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
                  "/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge"]
    for name in ("msedge", "chrome", "google-chrome", "chromium", "chromium-browser"):
        w = shutil.which(name)
        if w:
            cands.append(w)
    return next((c for c in cands if os.path.isfile(c)), None)


def open_window(url):
    """프로그램 창처럼 연다. 실패하면 일반 브라우저 탭으로."""
    exe = find_app_browser()
    if exe:
        try:
            subprocess.Popen([exe, f"--app={url}", "--window-size=1200,860"],
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            return
        except OSError:
            pass
    webbrowser.open(url)


def free_port(start=8765):
    for port in range(start, start + 50):
        with socket.socket() as sk:
            if sk.connect_ex(("127.0.0.1", port)) != 0:
                return port
    return 0


def watchdog(server):
    while True:
        time.sleep(5)
        busy = any(s.busy for s in SESSIONS.values())
        last = STATE["last_ping"]
        now = time.time()
        if busy:
            continue
        if last is None and now - STATE["started"] > FIRST_GRACE_SEC:
            break
        if last is not None and now - last > IDLE_EXIT_SEC:
            break
    server.shutdown()


def serve(open_browser=True, tab=False):
    # pythonw(창 없는 실행)에서는 stdout이 없으므로 출력 무시
    if sys.stdout is None:
        sys.stdout = open(os.devnull, "w", encoding="utf-8")
        sys.stderr = sys.stdout
    port = free_port()
    server = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    server.daemon_threads = True
    url = f"http://127.0.0.1:{port}/"
    print(f"Claude ↔ Codex 토론 화면: {url}")
    print("브라우저 탭을 닫으면 잠시 후 자동으로 종료됩니다. (지금 끄려면 Ctrl+C)")
    threading.Thread(target=watchdog, args=(server,), daemon=True).start()
    if open_browser:
        threading.Timer(0.5, lambda: webbrowser.open(url) if tab else open_window(url)).start()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


def app():
    """창 없이 실행용 진입점 (ai-debate-app)."""
    serve(True)


def make_shortcut():
    if os.name != "nt":
        print("바로가기 자동 생성은 Windows에서만 지원합니다. 대신 터미널에서 `ai-debate web` 을 실행하세요.")
        return
    target = shutil.which("ai-debate-app")
    if target:
        args = ""
    else:  # 실행 파일을 못 찾으면 pythonw로 직접 실행
        pyw = Path(sys.executable).with_name("pythonw.exe")
        target, args = str(pyw if pyw.exists() else sys.executable), "-m debate_web"
    ps = f"""
$ws = New-Object -ComObject WScript.Shell
$dirs = @([Environment]::GetFolderPath('Desktop'), [Environment]::GetFolderPath('Programs'))
foreach ($d in $dirs) {{
  $lnk = $ws.CreateShortcut((Join-Path $d 'AI 토론 (Claude vs Codex).lnk'))
  $lnk.TargetPath = '{target}'
  $lnk.Arguments = '{args}'
  $lnk.WorkingDirectory = $env:USERPROFILE
  $lnk.IconLocation = "$env:SystemRoot\\System32\\imageres.dll,76"
  $lnk.Description = 'Claude와 Codex의 토론을 브라우저에서 봅니다'
  $lnk.Save()
  Write-Output $lnk.FullName
}}
"""
    r = subprocess.run(["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", ps],
                       capture_output=True, text=True, encoding="utf-8", errors="replace")
    if r.returncode == 0:
        print("바로가기를 만들었습니다:")
        print(r.stdout.strip())
        print("이제 바탕화면의 'AI 토론 (Claude vs Codex)' 아이콘을 더블클릭하세요.")
    else:
        print("바로가기 생성 실패:", r.stderr.strip())


# ───────────────────────── 화면 (HTML) ─────────────────────────
PAGE = r"""<!doctype html>
<html lang="ko">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>AI 토론</title>
<style>
:root{
  --bg:#f6f5f2; --panel:#ffffff; --line:#e4e1da; --text:#1d1c1a; --muted:#6f6b63;
  --claude:#c96442; --claude-bg:#fbeee8; --codex:#2b6fd6; --codex-bg:#e9f1fd;
  --user:#2f8a57; --user-bg:#e8f5ee; --judge:#a77a06; --judge-bg:#fbf3dc;
  --accent:#1d1c1a; --accent-text:#fff; --danger:#c2412d;
}
@media (prefers-color-scheme: dark){
  :root{
    --bg:#171614; --panel:#201f1c; --line:#34322e; --text:#ecebe7; --muted:#a19d94;
    --claude:#e08a68; --claude-bg:#33241d; --codex:#6ea1f0; --codex-bg:#1c2738;
    --user:#6cc495; --user-bg:#1b2c22; --judge:#e0b545; --judge-bg:#2f2814;
    --accent:#ecebe7; --accent-text:#171614; --danger:#ef7a66;
  }
}
*{box-sizing:border-box}
html,body{margin:0;height:100%}
body{background:var(--bg);color:var(--text);font:15px/1.6 system-ui,-apple-system,"Segoe UI","Malgun Gothic",sans-serif;display:flex;flex-direction:column}
header{display:flex;align-items:center;gap:12px;padding:12px 20px;border-bottom:1px solid var(--line);background:var(--panel)}
header h1{font-size:16px;margin:0;font-weight:650;letter-spacing:-.01em}
header h1 .c{color:var(--claude)} header h1 .x{color:var(--codex)}
#status{margin-left:auto;font-size:13px;color:var(--muted)}
.wrap{flex:1;display:flex;min-height:0}
aside{width:300px;flex-shrink:0;border-right:1px solid var(--line);background:var(--panel);padding:18px;overflow:auto}
main{flex:1;display:flex;flex-direction:column;min-width:0}
label{display:block;font-size:12.5px;color:var(--muted);margin:14px 0 6px;font-weight:550}
label:first-child{margin-top:0}
select,input,textarea{width:100%;font:inherit;color:var(--text);background:var(--bg);border:1px solid var(--line);border-radius:8px;padding:8px 10px}
textarea{resize:vertical;min-height:70px}
select:focus,input:focus,textarea:focus{outline:2px solid var(--codex);outline-offset:-1px}
.row{display:flex;gap:8px}.row>*{flex:1}
.seg{display:flex;border:1px solid var(--line);border-radius:8px;overflow:hidden}
.seg button{flex:1;border:0;background:var(--bg);color:var(--muted);padding:8px 0;font:inherit;font-size:13.5px;cursor:pointer}
.seg button.on{background:var(--accent);color:var(--accent-text);font-weight:600}
.btn{display:inline-flex;align-items:center;justify-content:center;gap:6px;border:1px solid var(--line);background:var(--panel);color:var(--text);border-radius:8px;padding:9px 14px;font:inherit;font-size:14px;cursor:pointer}
.btn:hover{border-color:var(--muted)}
.btn.primary{background:var(--accent);color:var(--accent-text);border-color:var(--accent);font-weight:600;width:100%;margin-top:18px;padding:11px}
.btn.danger{color:var(--danger)}
.btn:disabled{opacity:.45;cursor:default}
details{margin-top:16px;font-size:13px}
summary{cursor:pointer;color:var(--muted)}
.hint{font-size:12px;color:var(--muted);margin-top:6px}
.check{display:flex;align-items:center;gap:8px;margin-top:14px;font-size:14px}
.check input{width:auto}
#log{flex:1;overflow:auto;padding:24px clamp(16px,4vw,48px) 32px}
.empty{max-width:520px;margin:12vh auto 0;text-align:center;color:var(--muted)}
.empty .big{font-size:40px;margin-bottom:8px}
.msg{max-width:760px;margin:0 0 16px;display:flex;flex-direction:column}
.msg .who{font-size:12.5px;font-weight:650;margin:0 4px 4px}
.msg .bubble{padding:12px 16px;border-radius:14px;border:1px solid var(--line);overflow-wrap:anywhere}
.msg.claude .who{color:var(--claude)} .msg.claude .bubble{background:var(--claude-bg);border-color:transparent;border-top-left-radius:4px}
.msg.codex{margin-left:auto;align-items:flex-end} .msg.codex .who{color:var(--codex)} .msg.codex .bubble{background:var(--codex-bg);border-color:transparent;border-top-right-radius:4px}
.msg.user{margin-left:auto;margin-right:auto;align-items:center} .msg.user .who{color:var(--user)} .msg.user .bubble{background:var(--user-bg);border-color:transparent}
.msg.judge{margin-left:auto;margin-right:auto} .msg.judge .who{color:var(--judge)} .msg.judge .bubble{background:var(--judge-bg);border-color:transparent}
.bubble p{margin:0 0 .6em}.bubble p:last-child{margin:0}
.bubble ul,.bubble ol{margin:.2em 0 .6em;padding-left:1.3em}
.bubble h3,.bubble h4{margin:.4em 0 .3em;font-size:1em}
.bubble code{font-family:ui-monospace,Consolas,monospace;font-size:.9em;background:rgba(127,127,127,.15);padding:1px 5px;border-radius:4px}
.stage{display:flex;align-items:center;gap:12px;margin:28px auto 18px;max-width:760px;color:var(--muted);font-size:12.5px;font-weight:650;letter-spacing:.04em}
.stage::before,.stage::after{content:"";flex:1;height:1px;background:var(--line)}
.info{text-align:center;color:var(--muted);font-size:13px;margin:8px 0 16px}
.error{text-align:center;color:var(--danger);font-size:13px;margin:8px 0 16px}
.thinking{display:flex;align-items:center;gap:8px;color:var(--muted);font-size:13.5px;margin:4px 4px 16px;max-width:760px}
.thinking.codex{margin-left:auto;justify-content:flex-end}
.dots span{display:inline-block;width:6px;height:6px;border-radius:50%;background:currentColor;margin:0 1.5px;animation:b 1.2s infinite}
.dots span:nth-child(2){animation-delay:.15s}.dots span:nth-child(3){animation-delay:.3s}
@keyframes b{0%,80%,100%{opacity:.25}40%{opacity:1}}
footer{border-top:1px solid var(--line);background:var(--panel);padding:12px clamp(16px,4vw,48px);display:flex;gap:8px;align-items:center;flex-wrap:wrap}
#stopBtn{margin-left:auto}
#sayBox{display:none;flex:1 1 360px;gap:8px;min-width:0}
#sayBox input{flex:1}
@media (max-width:760px){
  .wrap{flex-direction:column}
  aside{width:auto;border-right:0;border-bottom:1px solid var(--line);max-height:46vh}
  .msg{max-width:100%}
}
</style>
</head>
<body>
<header>
  <h1><span class="c">Claude</span> vs <span class="x">Codex</span></h1>
  <span id="status">준비됨</span>
</header>
<div class="wrap">
<aside>
  <label>모드</label>
  <div class="seg" id="modeSeg">
    <button data-m="debate" class="on">토론</button>
    <button data-m="chat">대화</button>
    <button data-m="group">3자 대화</button>
  </div>
  <label id="topicLabel" for="topic">토론 주제</label>
  <textarea id="topic" placeholder="예: AI가 프로그래머를 대체할 것인가"></textarea>
  <div id="debateOpts">
    <div class="row">
      <div><label for="rounds">라운드</label><input id="rounds" type="number" min="1" max="10" value="3"></div>
      <div><label for="judge">심판</label>
        <select id="judge"><option value="claude">Claude</option><option value="codex">Codex</option><option value="">없음</option></select></div>
    </div>
  </div>
  <div id="chatOpts" style="display:none">
    <label for="turns">총 발언 수</label><input id="turns" type="number" min="2" max="30" value="6">
  </div>
  <label for="first" id="firstLabel">찬성 측 (먼저 발언)</label>
  <select id="first"><option value="claude">Claude</option><option value="codex">Codex</option></select>
  <details>
    <summary>고급 설정</summary>
    <label for="lang">대화 언어</label><input id="lang" value="한국어">
    <label for="claudeModel">Claude 모델 (비우면 기본값)</label><input id="claudeModel" placeholder="예: claude-sonnet-5-5">
    <label for="codexModel">Codex 모델 (비우면 기본값)</label><input id="codexModel">
    <label for="backend">연결 방식</label>
    <select id="backend"><option value="cli">CLI (claude / codex 로그인)</option><option value="api">API 키</option><option value="mock">테스트 (가짜 응답)</option></select>
  </details>
  <button class="btn primary" id="startBtn">시작하기</button>
  <div class="hint" id="checkHint"></div>
</aside>
<main>
  <div id="log"><div class="empty"><div class="big">🎙️</div>왼쪽에서 주제를 정하고 <b>시작하기</b>를 누르세요.<br>Claude와 Codex가 차례로 발언합니다.</div></div>
  <footer>
    <div id="sayBox"><input id="say" placeholder="두 AI에게 할 말을 입력하세요 (빈 칸으로 보내면 AI끼리 한 턴 더)"><button class="btn" id="sayBtn">보내기</button></div>
    <button class="btn danger" id="stopBtn" disabled>중지</button>
    <button class="btn" id="dlBtn" disabled>기록 다운로드</button>
    <button class="btn" id="folderBtn">기록 폴더</button>
    <button class="btn" id="quitBtn" title="프로그램 종료">종료</button>
  </footer>
</main>
</div>
<script>
const $ = s => document.querySelector(s);
const NAMES = {claude:"Claude", codex:"Codex", user:"나", judge:"심판"};
let mode = "debate", sid = null, es = null, busy = false, seen = 0, thinkingEl = null;

function setMode(m){
  mode = m;
  document.querySelectorAll("#modeSeg button").forEach(b => b.classList.toggle("on", b.dataset.m === m));
  $("#debateOpts").style.display = m === "debate" ? "" : "none";
  $("#chatOpts").style.display = m === "chat" ? "" : "none";
  $("#topicLabel").textContent = {debate:"토론 주제", chat:"대화 화두", group:"첫 메시지 (선택)"}[m];
  $("#firstLabel").textContent = m === "debate" ? "찬성 측 (먼저 발언)" : "먼저 말할 AI";
  $("#topic").placeholder = {debate:"예: AI가 프로그래머를 대체할 것인가", chat:"예: 좋은 코드란 무엇인지 서로 이야기해봐", group:"예: 주말 여행지 추천해줘"}[m];
}
document.querySelectorAll("#modeSeg button").forEach(b => b.onclick = () => setMode(b.dataset.m));

function esc(s){return s.replace(/[&<>"]/g, c => ({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;"}[c]))}
function inline(s){
  return esc(s).replace(/`([^`]+)`/g,"<code>$1</code>").replace(/\*\*([^*]+)\*\*/g,"<b>$1</b>").replace(/(^|[^*])\*([^*\n]+)\*/g,"$1<i>$2</i>");
}
function md(text){
  const out = []; let list = null, para = [];
  const flushP = () => { if(para.length){ out.push("<p>"+para.join("<br>")+"</p>"); para = []; } };
  const flushL = () => { if(list){ out.push(`<${list.t}>`+list.items.map(i=>"<li>"+i+"</li>").join("")+`</${list.t}>`); list = null; } };
  for(const raw of text.split("\n")){
    const line = raw.trimEnd();
    let m;
    if(!line.trim()){ flushP(); flushL(); continue; }
    if((m = line.match(/^#{1,6}\s+(.*)/))){ flushP(); flushL(); out.push("<h4>"+inline(m[1])+"</h4>"); continue; }
    if((m = line.match(/^\s*[-*•]\s+(.*)/))){ flushP(); if(!list||list.t!=="ul"){flushL(); list={t:"ul",items:[]};} list.items.push(inline(m[1])); continue; }
    if((m = line.match(/^\s*\d+[.)]\s+(.*)/))){ flushP(); if(!list||list.t!=="ol"){flushL(); list={t:"ol",items:[]};} list.items.push(inline(m[1])); continue; }
    flushL(); para.push(inline(line));
  }
  flushP(); flushL();
  return out.join("");
}

function nearBottom(){ const l = $("#log"); return l.scrollHeight - l.scrollTop - l.clientHeight < 120; }
function add(el){
  const l = $("#log"), stick = nearBottom();
  const empty = l.querySelector(".empty"); if(empty) empty.remove();
  if(thinkingEl && el !== thinkingEl){ thinkingEl.remove(); thinkingEl = null; }
  l.appendChild(el);
  if(stick) l.scrollTop = l.scrollHeight;
}
function div(cls, html){ const d = document.createElement("div"); d.className = cls; d.innerHTML = html; return d; }

function onEvent(ev){
  seen = ev.seq + 1;
  if(ev.type === "msg"){
    add(div("msg "+ev.who, `<div class="who">${NAMES[ev.who]}</div><div class="bubble">${md(ev.text)}</div>`));
  } else if(ev.type === "stage"){
    add(div("stage", esc(ev.text)));
  } else if(ev.type === "info"){
    add(div("info", esc(ev.text)));
  } else if(ev.type === "error"){
    add(div("error", "오류: "+esc(ev.text)));
  } else if(ev.type === "thinking"){
    const t = div("thinking "+ev.who, `<span class="dots"><span></span><span></span><span></span></span> ${NAMES[ev.who]} 생각 중`);
    add(t); thinkingEl = t;
    status(`${NAMES[ev.who]} 생각 중…`);
  } else if(ev.type === "idle"){
    if(thinkingEl){ thinkingEl.remove(); thinkingEl = null; }
    setBusy(false);
    status(ev.saved ? "완료 · 기록 저장됨" : "준비됨");
    if(mode === "group") $("#say").focus();
  }
}
function status(t){ $("#status").textContent = t; }
function setBusy(b){
  busy = b;
  $("#stopBtn").disabled = !b;
  $("#startBtn").disabled = b;
  $("#sayBtn").disabled = b;
  $("#dlBtn").disabled = !sid;
}
function listen(){
  if(es) es.close();
  es = new EventSource(`/api/events?id=${sid}&since=${seen}`);
  es.onmessage = e => onEvent(JSON.parse(e.data));
  es.onerror = () => { es.close(); setTimeout(() => sid && listen(), 1500); };
}

async function post(url, body){
  const r = await fetch(url, {method:"POST", headers:{"Content-Type":"application/json"}, body:JSON.stringify(body)});
  const j = await r.json().catch(() => ({}));
  if(!r.ok) throw new Error(j.error || r.statusText);
  return j;
}

$("#startBtn").onclick = async () => {
  const topic = $("#topic").value.trim();
  if(mode !== "group" && !topic){ $("#topic").focus(); status("주제를 입력하세요"); return; }
  $("#log").innerHTML = ""; seen = 0;
  try{
    const j = await post("/api/start", {
      mode, topic, rounds:+$("#rounds").value, turns:+$("#turns").value, judge:$("#judge").value,
      first:$("#first").value, lang:$("#lang").value, backend:$("#backend").value,
      claude_model:$("#claudeModel").value.trim(), codex_model:$("#codexModel").value.trim()
    });
    sid = j.id; setBusy(true); status("시작…");
    $("#sayBox").style.display = mode === "group" ? "flex" : "none";
    listen();
  }catch(e){ status(e.message); }
};
async function sendSay(){
  if(!sid || busy) return;
  const text = $("#say").value.trim(); $("#say").value = "";
  try{ setBusy(true); await post("/api/say", {id:sid, text}); }catch(e){ setBusy(false); status(e.message); }
}
$("#sayBtn").onclick = sendSay;
$("#say").addEventListener("keydown", e => { if(e.key === "Enter" && !e.isComposing) sendSay(); });
$("#stopBtn").onclick = () => sid && post("/api/stop", {id:sid}).then(() => status("중지하는 중… (현재 발언이 끝나면 멈춥니다)"));
$("#dlBtn").onclick = () => sid && (location.href = `/api/transcript?id=${sid}`);
$("#folderBtn").onclick = () => fetch("/api/open-folder");
$("#quitBtn").onclick = async () => {
  if(busy && !confirm("진행 중인 토론이 있습니다. 종료할까요?")) return;
  await post("/api/quit", {}).catch(()=>{});
  document.body.innerHTML = '<div class="empty" style="margin-top:30vh"><div class="big">👋</div>프로그램을 종료했습니다. 이 창을 닫아도 됩니다.</div>';
  setTimeout(() => window.close(), 800);
};
setInterval(() => fetch("/api/ping").catch(()=>{}), 10000);
fetch("/api/check").then(r => r.json()).then(c => {
  const miss = ["claude","codex"].filter(k => !c[k]);
  $("#checkHint").textContent = miss.length ? `⚠ ${miss.join(", ")} 명령을 찾을 수 없어요. 설치·로그인을 확인하세요.` : `기록은 ${c.save_dir} 에 자동 저장됩니다.`;
});
setMode("debate");
</script>
</body>
</html>
"""

if __name__ == "__main__":
    serve()

#!/usr/bin/env python3
"""
Claude ↔ Codex 대화/토론 프로그램

모드
  debate : 주제를 주면 Claude와 Codex가 찬/반으로 나뉘어 N 라운드 토론 (선택: 심판 판정)
  chat   : 두 AI가 자유롭게 서로 대화 (주제/첫 질문만 던져주면 됨)
  group  : 사용자 + Claude + Codex 3자 대화 (사용자가 입력하면 둘 다 차례로 답함)

백엔드
  cli (기본) : 설치된 `claude` CLI(Claude Code)와 `codex` CLI를 호출. 구독 로그인만 있으면 됨.
  api        : ANTHROPIC_API_KEY / OPENAI_API_KEY 로 HTTP API 직접 호출 (추가 패키지 불필요).
  mock       : 실제 호출 없이 흐름만 테스트.

예시
  ai-debate debate "AI가 프로그래머를 대체할 것인가" --rounds 3 --judge
  ai-debate chat "좋은 코드란 무엇인지 서로 의견을 나눠봐" --turns 6
  ai-debate group
"""
import argparse
import datetime as dt
import json
import time
import os
import shutil
import subprocess
import sys
import tempfile
import urllib.request

# ───────────────────────── 색상 ─────────────────────────
C = {"claude": "\033[38;5;208m", "codex": "\033[38;5;39m", "judge": "\033[38;5;220m",
     "user": "\033[38;5;120m", "dim": "\033[2m", "reset": "\033[0m", "bold": "\033[1m"}
if not sys.stdout.isatty():
    C = {k: "" for k in C}
elif os.name == "nt":
    os.system("")  # Windows 콘솔에서 ANSI 색상 활성화

NAMES = {"claude": "Claude", "codex": "Codex", "user": "사용자", "judge": "심판"}


# ───────────────────────── 백엔드 ─────────────────────────
class Backend:
    def __init__(self, kind, claude_model=None, codex_model=None, timeout=600):
        self.kind = kind
        self.claude_model = claude_model
        self.codex_model = codex_model
        self.timeout = timeout

    def ask(self, who, system, prompt):
        """who: 'claude' or 'codex'. 대화 기록이 포함된 prompt 전체를 보내고 답을 받는다(무상태)."""
        fn = getattr(self, f"_{self.kind}_{who}")
        return fn(system, prompt).strip()

    # ---- CLI ----
    @staticmethod
    def _exe(name):
        # Windows에서 npm 전역 설치 명령은 claude.cmd / codex.cmd 이므로 실제 경로를 찾아 쓴다
        path = shutil.which(name)
        if not path:
            raise RuntimeError(f"'{name}' 명령을 찾을 수 없습니다. 설치 후 터미널을 다시 열어보세요.")
        return path

    def _run(self, cmd, stdin):
        return subprocess.run(cmd, input=stdin, capture_output=True, text=True,
                              encoding="utf-8", errors="replace", timeout=self.timeout)

    def _cli_claude(self, system, prompt):
        # 지시사항도 stdin으로 보낸다 (Windows 명령줄 따옴표/특수문자 문제 회피)
        cmd = [self._exe("claude"), "-p"]
        if self.claude_model:
            cmd += ["--model", self.claude_model]
        r = self._run(cmd, f"[지시사항]\n{system}\n\n{prompt}")
        if r.returncode != 0:
            raise RuntimeError(f"claude CLI 오류: {r.stderr.strip() or r.stdout.strip()}")
        return r.stdout

    def _cli_codex(self, system, prompt):
        with tempfile.NamedTemporaryFile("r", suffix=".txt", delete=False) as f:
            out_path = f.name
        cmd = [self._exe("codex"), "exec", "--skip-git-repo-check", "-o", out_path]
        if self.codex_model:
            cmd += ["-m", self.codex_model]
        cmd.append("-")  # 프롬프트를 stdin으로
        full = f"[지시사항]\n{system}\n\n{prompt}"
        try:
            r = self._run(cmd, full)
            if r.returncode != 0:
                raise RuntimeError(f"codex CLI 오류: {r.stderr.strip()[-800:]}")
            with open(out_path, encoding="utf-8") as f:
                return f.read() or r.stdout
        finally:
            os.unlink(out_path)

    # ---- API ----
    def _post(self, url, headers, body):
        req = urllib.request.Request(url, data=json.dumps(body).encode(), method="POST",
                                     headers={"content-type": "application/json", **headers})
        with urllib.request.urlopen(req, timeout=self.timeout) as r:
            return json.load(r)

    def _api_claude(self, system, prompt):
        key = os.environ.get("ANTHROPIC_API_KEY") or sys.exit("ANTHROPIC_API_KEY 가 필요합니다.")
        data = self._post("https://api.anthropic.com/v1/messages",
                          {"x-api-key": key, "anthropic-version": "2023-06-01"},
                          {"model": self.claude_model or "claude-opus-5-5", "max_tokens": 2048,
                           "system": system, "messages": [{"role": "user", "content": prompt}]})
        return "".join(b.get("text", "") for b in data["content"] if b["type"] == "text")

    def _api_codex(self, system, prompt):
        key = os.environ.get("OPENAI_API_KEY") or sys.exit("OPENAI_API_KEY 가 필요합니다.")
        model = self.codex_model or os.environ.get("CODEX_MODEL") or sys.exit(
            "api 모드에서는 --codex-model (또는 CODEX_MODEL 환경변수)로 OpenAI 모델명을 지정하세요.")
        data = self._post("https://api.openai.com/v1/responses",
                          {"authorization": f"Bearer {key}"},
                          {"model": model, "instructions": system, "input": prompt})
        return "".join(c.get("text", "") for o in data.get("output", []) if o.get("type") == "message"
                       for c in o.get("content", []))

    # ---- MOCK ----
    def _mock_claude(self, system, prompt):
        time.sleep(0.4)
        return f"(Claude 모의 응답) 기록 {prompt.count('###')}개를 읽고 답합니다."

    def _mock_codex(self, system, prompt):
        time.sleep(0.4)
        return f"(Codex 모의 응답) 기록 {prompt.count('###')}개를 읽고 반박합니다."


# ───────────────────────── 이벤트 출력 ─────────────────────────
class Stopped(Exception):
    pass


def console_emit(ev):
    """터미널용 출력. 웹 버전은 이 대신 큐에 이벤트를 넣는 함수를 쓴다."""
    k = ev["type"]
    if k == "msg":
        sp = ev["who"]
        print(" " * 40, end="\r")
        print(f"\n{C.get(sp, '')}{C['bold']}▌{NAMES[sp]}{C['reset']}")
        print(f"{ev['text']}\n{C['dim']}{'─' * 60}{C['reset']}")
    elif k == "stage":
        print(f"\n{C['bold']}═══ {ev['text']} ═══{C['reset']}")
    elif k == "info":
        print(f"{C['bold']}{ev['text']}{C['reset']}")
    elif k == "thinking":
        print(f"{C['dim']}{NAMES[ev['who']]} 생각 중...{C['reset']}", end="\r", flush=True)


# ───────────────────────── 대화 기록 ─────────────────────────
class Transcript:
    def __init__(self, title, emit=None, cancel=None):
        self.title = title
        self.items = []  # (speaker, text)
        self.emit = emit or console_emit
        self.cancel = cancel  # threading.Event (웹에서 중지 버튼용)

    def check(self):
        if self.cancel is not None and self.cancel.is_set():
            raise Stopped()

    def add(self, speaker, text):
        self.items.append((speaker, text))
        self.emit({"type": "msg", "who": speaker, "text": text})

    def render(self, viewer=None):
        """viewer 시점에서 기록을 텍스트로. 자신의 발언은 '나'로 표시."""
        out = []
        for sp, tx in self.items:
            label = f"{NAMES[sp]}(나)" if sp == viewer else NAMES[sp]
            out.append(f"### {label}\n{tx}")
        return "\n\n".join(out) if out else "(아직 발언 없음)"

    def to_markdown(self):
        lines = [f"# {self.title}\n\n_{dt.datetime.now():%Y-%m-%d %H:%M}_\n"]
        for sp, tx in self.items:
            lines.append(f"## {NAMES[sp]}\n\n{tx}\n")
        return "\n".join(lines)

    def save(self, path):
        os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
        with open(path, "w", encoding="utf-8") as f:
            f.write(self.to_markdown())
        return path


def speak(backend, t, who, system, prompt):
    t.check()
    t.emit({"type": "thinking", "who": who})
    try:
        out = backend.ask(who, system, prompt)
    except Exception as e:  # noqa: BLE001
        out = f"[오류: {e}]"
    t.check()
    return out


# ───────────────────────── 모드: 토론 ─────────────────────────
def run_debate(be, topic, rounds, judge, first, lang, emit=None, cancel=None):
    t = Transcript(f"토론: {topic}", emit, cancel)
    second = "codex" if first == "claude" else "claude"
    sides = {first: "찬성", second: "반대"}
    t.emit({"type": "info", "text": f"주제: {topic}  ({NAMES[first]}=찬성, {NAMES[second]}=반대, {rounds}라운드)"})

    def sys_for(who):
        other = second if who == first else first
        return (f"당신은 {NAMES[who]}이고, 상대 AI {NAMES[other]}와 공개 토론 중입니다. "
                f"주제: '{topic}'. 당신의 입장: {sides[who]}. "
                f"상대 주장의 약점을 구체적으로 짚고, 근거와 예시로 자신의 입장을 강화하세요. "
                f"상대가 타당한 지적을 하면 인정하되 입장은 유지하세요. "
                f"한 번 발언은 250단어 이내. 파일을 만들거나 명령을 실행하지 말고 텍스트로만 답하세요. 언어: {lang}.")

    try:
        for r in range(1, rounds + 1):
            stage = "기조 발언" if r == 1 else ("최종 변론" if r == rounds else f"{r}라운드 반론")
            t.emit({"type": "stage", "text": stage})
            for who in (first, second):
                prompt = (f"지금까지의 토론 기록:\n\n{t.render(who)}\n\n"
                          f"이제 당신({NAMES[who]})의 '{stage}' 차례입니다. 발언 내용만 출력하세요.")
                t.add(who, speak(be, t, who, sys_for(who), prompt))

        if judge:
            t.emit({"type": "stage", "text": "판정"})
            jsys = (f"당신은 공정한 토론 심판입니다. 논리성, 근거, 반박의 질을 기준으로 판정하세요. "
                    f"두 참가자 모두 AI이며 당신 자신도 그중 하나일 수 있으니 편향을 경계하세요. 언어: {lang}.")
            jprompt = (f"주제: {topic}\n찬성: {NAMES[first]}, 반대: {NAMES[second]}\n\n{t.render()}\n\n"
                       "각 측의 강점/약점을 요약하고, 승자와 이유를 밝히세요.")
            who = judge if judge in ("claude", "codex") else "claude"
            t.add("judge", f"[{NAMES[who]}가 판정]\n" + speak(be, t, who, jsys, jprompt))
    except Stopped:
        t.emit({"type": "info", "text": "중지됨"})
    return t


# ───────────────────────── 모드: 자유 대화 ─────────────────────────
def run_chat(be, opener, turns, first, lang, emit=None, cancel=None):
    t = Transcript(f"대화: {opener}", emit, cancel)
    order = [first, "codex" if first == "claude" else "claude"]
    t.add("user", opener)
    try:
        for i in range(turns):
            who = order[i % 2]
            other = order[(i + 1) % 2]
            sysm = (f"당신은 {NAMES[who]}이며, 다른 AI인 {NAMES[other]}와 대화하고 있습니다. "
                    f"사용자가 던진 주제로 서로 의견을 주고받으며 생각을 발전시키세요. "
                    f"동의만 하지 말고 새로운 관점이나 질문을 더하세요. 200단어 이내. 텍스트로만 답하세요. 언어: {lang}.")
            prompt = f"대화 기록:\n\n{t.render(who)}\n\n당신({NAMES[who]}) 차례입니다. 발언만 출력하세요."
            t.add(who, speak(be, t, who, sysm, prompt))
    except Stopped:
        t.emit({"type": "info", "text": "중지됨"})
    return t


# ───────────────────────── 모드: 3자 대화 ─────────────────────────
def group_round(be, t, first, lang, user_msg=""):
    """사용자 메시지(없으면 생략) 뒤에 두 AI가 차례로 한 번씩 답한다."""
    order = [first, "codex" if first == "claude" else "claude"]
    if user_msg:
        t.add("user", user_msg)
    for who in order:
        other = order[1] if who == order[0] else order[0]
        sysm = (f"당신은 {NAMES[who]}입니다. 사용자, 그리고 다른 AI인 {NAMES[other]}와 셋이서 대화 중입니다. "
                f"사용자에게 답하되, {NAMES[other]}의 발언에 동의/반박/보완할 점이 있으면 언급하세요. "
                f"간결하게(150단어 이내), 텍스트로만. 언어: {lang}.")
        prompt = f"대화 기록:\n\n{t.render(who)}\n\n당신({NAMES[who]}) 차례입니다."
        t.add(who, speak(be, t, who, sysm, prompt))


def run_group(be, first, lang):
    t = Transcript("3자 대화")
    print(f"{C['dim']}메시지를 입력하세요. 빈 줄=AI끼리 한 턴 더, /quit=종료{C['reset']}")
    while True:
        try:
            msg = input(f"\n{C['user']}나 ▶ {C['reset']}").strip()
        except (EOFError, KeyboardInterrupt):
            break
        if msg in ("/quit", "/exit", "/q"):
            break
        group_round(be, t, first, lang, msg)
    return t


# ───────────────────────── main ─────────────────────────
def main():
    p = argparse.ArgumentParser(description="Claude ↔ Codex 대화/토론")
    p.add_argument("mode", choices=["debate", "chat", "group", "web", "shortcut"],
                   help="web=브라우저 화면으로 실행, shortcut=바탕화면 바로가기 만들기")
    p.add_argument("topic", nargs="?", help="토론 주제 또는 첫 화두 (group 모드에선 생략)")
    p.add_argument("--rounds", type=int, default=3, help="토론 라운드 수 (기본 3)")
    p.add_argument("--turns", type=int, default=6, help="chat 모드 총 발언 수 (기본 6)")
    p.add_argument("--judge", nargs="?", const="claude", choices=["claude", "codex"],
                   help="토론 후 판정 (기본 심판: claude)")
    p.add_argument("--first", choices=["claude", "codex"], default="claude",
                   help="먼저 말할 쪽 (debate에선 찬성 측)")
    p.add_argument("--backend", choices=["cli", "api", "mock"], default="cli")
    p.add_argument("--claude-model", help="예: claude-opus-5-5, claude-sonnet-5-5")
    p.add_argument("--codex-model", help="OpenAI/Codex 모델명 (cli에선 생략 시 codex 기본값)")
    p.add_argument("--lang", default="한국어")
    p.add_argument("--out", help="기록 저장 경로 (기본: transcripts/ 아래 자동)")
    a = p.parse_args()

    if a.mode in ("web", "shortcut"):
        import debate_web
        return debate_web.serve() if a.mode == "web" else debate_web.make_shortcut()
    if a.mode != "group" and not a.topic:
        p.error("debate/chat 모드에는 주제가 필요합니다.")

    be = Backend(a.backend, a.claude_model, a.codex_model)
    if a.mode == "debate":
        t = run_debate(be, a.topic, a.rounds, a.judge, a.first, a.lang)
    elif a.mode == "chat":
        t = run_chat(be, a.topic, a.turns, a.first, a.lang)
    else:
        t = run_group(be, a.first, a.lang)

    out = a.out or os.path.join(os.getcwd(), "transcripts",
                                f"{a.mode}_{dt.datetime.now():%Y%m%d_%H%M%S}.md")
    t.save(out)
    print(f"\n{C['dim']}대화 기록 저장: {out}{C['reset']}")


if __name__ == "__main__":
    main()

# claude-codex-debate

Claude와 OpenAI Codex가 서로 **대화하고 토론**하는 터미널 프로그램입니다.

- `debate` — 주제를 주면 찬/반으로 나뉘어 라운드별 토론, 선택적으로 심판 판정
- `chat` — 화두 하나로 두 AI가 자유롭게 대화
- `group` — 나 + Claude + Codex 3자 대화

## 준비물

- Python 3.8 이상 (추가 패키지 없음)
- 아래 둘 중 하나
  - **CLI 방식(기본)**: [Claude Code](https://claude.com/claude-code)의 `claude`, [Codex CLI](https://github.com/openai/codex)의 `codex` 명령이 설치·로그인되어 있을 것
    ```bash
    npm install -g @anthropic-ai/claude-code @openai/codex
    claude   # 한 번 실행해서 로그인
    codex    # 한 번 실행해서 로그인
    ```
  - **API 방식**: `ANTHROPIC_API_KEY`, `OPENAI_API_KEY` 환경변수

## 설치

```bash
pipx install git+https://github.com/montaeg0920-lang/claude_codex_debate.git
```

pipx가 없다면:

```bash
pip install --user git+https://github.com/montaeg0920-lang/claude_codex_debate.git
```

또는 직접 받아서:

```bash
git clone https://github.com/montaeg0920-lang/claude_codex_debate.git
cd claude_codex_debate
pip install .
```

설치하면 `ai-debate` 명령이 생깁니다.

## 브라우저 화면으로 쓰기 (추천)

```bash
ai-debate web
```

브라우저에 토론 화면이 열립니다. 주제를 입력하고 **시작하기**를 누르면 Claude와 Codex가 차례로 발언합니다.
기록은 `내 문서 폴더(사용자 폴더)\AI토론기록` 에 자동 저장되고, 탭을 닫으면 잠시 후 자동 종료됩니다.

### 바탕화면 아이콘 만들기 (Windows)

```bash
ai-debate shortcut
```

바탕화면과 시작 메뉴에 **AI 토론 (Claude vs Codex)** 아이콘이 생깁니다. 이후엔 더블클릭만 하면 됩니다.

### 휴대폰으로 보기 / 참여하기

1. 컴퓨터에서 프로그램을 연 뒤 오른쪽 위 **📱 휴대폰 연결** 버튼을 누릅니다.
2. 휴대폰 카메라로 QR코드를 찍으면 같은 화면이 휴대폰에 열립니다.
   - 휴대폰과 컴퓨터가 **같은 와이파이**에 있어야 합니다.
   - Windows 방화벽 창이 뜨면 **허용**을 누르세요.
3. 컴퓨터에서 진행 중인 토론을 휴대폰에서 이어 보고, 휴대폰에서 새 토론을 시작하거나 3자 대화에 참여할 수 있습니다.

링크에는 비밀 코드가 들어 있어 링크 없이는 접속할 수 없습니다. 실제 AI 호출은 컴퓨터에서 이뤄지므로 그동안 컴퓨터를 켜 두세요.

## 터미널에서 쓰기

```bash
ai-debate debate "AI가 프로그래머를 대체할 것인가" --rounds 3 --judge
ai-debate chat "좋은 코드란 무엇인가" --turns 6
ai-debate group
```

| 옵션 | 설명 |
|---|---|
| `--rounds N` | 토론 라운드 수 (기본 3) |
| `--turns N` | chat 모드 총 발언 수 (기본 6) |
| `--judge [claude\|codex]` | 토론 후 판정, 기본 심판은 claude |
| `--first codex` | Codex가 먼저 (토론에선 찬성 측) |
| `--backend cli\|api\|mock` | 호출 방식 (mock은 흐름 테스트용) |
| `--claude-model`, `--codex-model` | 모델 지정 (api 모드에선 `--codex-model` 필수) |
| `--lang English` | 대화 언어 |
| `--out 파일.md` | 기록 저장 위치 (기본: 현재 폴더의 `transcripts/`) |

group 모드: 빈 줄 입력 시 AI끼리 한 턴 더, `/quit`으로 종료.

# FuryFriends

여러 명이 한 대의 퓨리오사 NPU 서버를 같이 쓸 때, 서로 막히지 않게 **누가 지금 무엇을 쓰는지 보여 주고**, 컴파일은 한 사람당 하나씩 줄을 세워 주는 도구입니다. 가벼운 터미널 작업은 그대로 자유롭게 합니다.

- **현황 공유**: 컴파일러의 메모리·CPU, 남은 메모리, 할당된 코어 기준 CPU, 접속 중인 사용자, NPU별 상태를 대시보드와 Claude 입력창 위 한 줄로 보여 줍니다. 모두 코드로 조회해서 AI 토큰이 들지 않습니다.
- **내 컴파일 줄서기**: `fury run -- 컴파일 명령`을 여러 채팅창에서 시켜도 한 번에 하나씩, 시킨 순서대로 자동으로 이어집니다. 메모리가 많으면 안내만 합니다.
- **가벼운 줄**: 메모리 5 GiB 이하·5분 이내로 끝나는 작은 컴파일은 `fury run --light -- 명령`으로 시킵니다. 컴파일 줄과 따로 돌아서 긴 컴파일을 기다리지 않고, 같은 사람의 가벼운 작업끼리는 한 번에 하나씩 이어집니다.
- **워키토키**: `fury say "한 줄"`(Claude에서는 `/say`)로 같이 쓰는 사람의 화면에 메시지를 띄웁니다. 작업 시작·종료도 `--say`, `--on-start`, `--on-done`으로 알릴 수 있습니다.
- NPU 독점(`fury run -x`, 순번과 페널티)은 합의된 경우에만 쓰는 선택 기능입니다.
- Claude Code, Codex 등 AI 도구가 규칙을 읽고 스스로 `fury`를 쓰도록 지침/스킬을 제공합니다.
- 서버에 상주하는 프로세스가 없습니다. 상태는 `/root/.furyfriends/`의 파일뿐이고, 대시보드는 내 PC에서 SSH로 조회합니다.

감시나 강제가 아니라 **상호 신뢰와 배려를 위한 도움 장치**입니다. 아무것도 막거나 끊지 않고, 순서와 사용 기록을 정리해 줄 뿐입니다.

전체 규칙은 [RULES.md](RULES.md)를 보세요.

## 가장 쉬운 사용법: AI에게 주소만 주세요

Claude Code, Codex 같은 AI에게 이렇게만 말하면 됩니다.

> https://github.com/smallstep-zzz/furyfriends 를 설치해서 써줘

**AI 에이전트용 안내 (사람은 건너뛰어도 됩니다):**
1. 저장소를 clone한다: `git clone https://github.com/smallstep-zzz/furyfriends.git && cd furyfriends`
2. `python3 fury_setup.py`를 **인자 없이** 실행한다. `~/.ssh/config`에서 NPU 서버 별칭을 찾고, 서버에 `fury`를 설치하고, `~/.claude`/`~/.codex`가 있으면 스킬/지침을 설치하고, 서버의 내 폴더 이름을 추정해 `~/.furyfriends.json`에 저장한다. 이미 설치돼 있으면 건너뛴다.
3. 서버 별칭이나 내 폴더 이름을 못 찾았다고 나오면, 사용자에게 한 번만 물어 `python3 fury_setup.py <별칭> --user <폴더이름>`으로 다시 실행한다.
4. 이후 무거운 작업은 `ssh <host> 'cd /root/<user> && fury run -x --why "<사유>" -- <명령>'`으로 실행한다. 자세한 규칙은 [AGENTS.md](AGENTS.md).

## 직접 설치하는 사람 (5분)

필요한 것: 내 PC에서 서버로 **SSH 키 로그인**(아래 `furiosa-npu1`은 예시이고, 각자 `~/.ssh/config`에 만든 Host 별칭을 그대로 쓰면 됩니다), 서버에 `python3`(3.8+), 내 PC에 `python3`.

```bash
git clone https://github.com/smallstep-zzz/furyfriends.git && cd furyfriends
python3 fury_setup.py        # 인자 없이 실행하면 서버 찾기, 스킬/지침 설치까지 자동
# 직접 지정하려면: python3 fury_setup.py furiosa-npu1 --user <폴더이름> --claude-skill --codex
```

- 서버에 `fury`를 설치합니다 (`/root/.furyfriends/fury.py`, `/usr/local/bin/fury`). cron은 쓰지 않습니다.
- `--claude-skill`은 내 PC의 Claude Code에 스킬을, `--codex`는 `~/.codex/AGENTS.md`에 지침을 넣습니다. 다른 도구(OpenClaw, Hermes 등)는 `--agents-file <지침 파일 경로>`를 쓰세요. 이미 있던 내용은 보존됩니다.
- **이미 설치되어 있으면 건너뜁니다.** 누가 몇 번 실행해도 중복되지 않고, 내용이 달라졌을 때만 갱신합니다. 새 버전이 나오면 `git pull` 후 같은 명령을 다시 실행하면 됩니다.

### 서버에서 쓰는 법

```bash
cd /root/<내이름>                                   # 폴더 이름이 곧 사용자 이름
fury run -x --why "성능 측정" -- python bench.py  # 선택: 단독 측정이 필요할 때만 (순번 대기 후 자동 시작)
fury run -- furiosa-llm build ...                  # 컴파일: 독점 아님, 메모리 안내만
fury brief                                          # 한 줄 현황
fury usage --user <이름>                             # 누가 얼마나 썼는지
```

SSH로 AI가 원격 실행하는 경우에는 작업 폴더가 `/root`이므로 `ssh server 'cd /root/<내이름> && fury run -x -- ...'`처럼 폴더를 지정하거나 `FURY_USER=<내이름>`을 붙이세요.

### 내 PC 대시보드 (AI 토큰 0)

```bash
python3 fury_dashboard.py furiosa-npu1 --interval 5
```

![FuryFriends 대시보드 화면](docs/dashboard.png)

### 제거 / 문제 해결

```bash
python3 fury_setup.py furiosa-npu1 --uninstall --claude-skill --codex   # 서버 fury + 내 PC 스킬/지침 제거 (기록은 보존)
python3 fury_setup.py furiosa-npu1 --uninstall --purge                  # 서버 기록(log.jsonl)까지 삭제
```

- 누가 독점 사용 중이면 제거가 거부됩니다 (`--force`로 강행).
- 서버가 재시작되면 `/usr/local/bin/fury` 링크가 사라질 수 있습니다. `fury_setup.py`를 다시 실행하면 복구됩니다. 그 사이에는 `python3 /root/.furyfriends/fury.py ...`로 실행하면 됩니다. 기록은 `/root/.furyfriends`(영구 디스크)에 남습니다.

## AI 도구에 적용하는 방법

| 도구 | 방법 |
|---|---|
| Claude Code (스킬) | `fury_setup.py --claude-skill`, 또는 플러그인으로 설치 (아래) |
| Codex 등 `AGENTS.md`를 읽는 도구 | `fury_setup.py --codex` 또는 `--agents-file` |
| 프로젝트 단위로 강제하고 싶을 때 | 프로젝트의 `AGENTS.md`/`CLAUDE.md`에 [AGENTS.md](AGENTS.md) 내용을 복사 |

### Claude Code 플러그인으로 설치

```text
/plugin marketplace add smallstep-zzz/furyfriends
/plugin install furyfriends@furyfriends
```

플러그인은 스킬만 설치합니다. 서버 설치(`fury_setup.py`)는 별도로 한 번 필요합니다.

### Claude 입력창 위에 상태 줄 표시 (선택, 토큰 0)

Claude 입력창 바로 위에 `🟢 FuryFriends 바로 사용 가능 · 시간대 보통 · 나 1순위 credit +0분 ⓘ info` 같은 한 줄이 항상 표시됩니다. 모델을 호출하지 않고 10초마다 SSH로 서버를 읽기만 합니다.

```text
/plugin install furyfriends-band@furyfriends
```

먼저 `python3 fury_setup.py`로 서버 설치와 `~/.furyfriends.json` 저장이 끝나 있어야 합니다.

## 개발

```bash
python3 -m unittest
```

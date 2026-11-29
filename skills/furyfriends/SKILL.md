---
name: furyfriends
description: 공유 퓨리오사 NPU 서버에서 컴파일, NPU 실행, 성능 측정, 높은 CPU/메모리 사용 작업을 하기 전에 사용. fury run -x 로 순번을 지키며 실행한다.
---

# FuryFriends

**처음이거나 `fury`가 없으면:** 저장소(`https://github.com/smallstep-zzz/furyfriends`)를 clone해 `python3 fury_setup.py`를 인자 없이 실행한다. 서버 설치, 스킬/지침 설치, 내 폴더 이름 추정까지 알아서 한다. 이미 설치돼 있으면 건너뛰므로 여러 번 실행해도 안전하다. 서버 별칭이나 폴더 이름을 모르겠다고 하면 사용자에게 한 번만 물어서 `python3 fury_setup.py <별칭> --user <폴더이름>`으로 다시 실행한다.

**이 PC에서 서버 명령을 실행할 때:** `~/.furyfriends.json`의 `host`, `user`를 읽어 `ssh <host> 'cd /root/<user> && fury run -x --why "<사유>" -- <명령>'` 형태로 실행한다. 이미 NPU 서버의 셸 안이면 그냥 `fury ...`를 쓴다.

1. 무거운 작업(컴파일, NPU 점유, 벤치마크, 대량 메모리/CPU)은 항상 `fury run -x -- <명령>`으로 실행한다.
2. 가벼운 작업은 그냥 실행한다. 10분 넘게 돌 수 있으면 무거운 작업으로 본다.
3. 대기 메시지(`fury: 대기 중 ...`)가 나오면 사람에게 묻지 말고 기다린다. 긴 작업은 백그라운드로 돌려 완료를 출력 파일과 종료 코드로 확인한다.
4. 명령이 끝나면 점유는 자동 반환된다. 상태가 의심되면 `fury status`를 본다.
5. 독점 요청에는 사유를 붙인다(`--why`). 5분 이내 짧은 독점은 `-x -q`. 시작 전 5초 양보 대기는 정상이다.
6. 현황 조회는 작은 출력부터: `fury brief`(한 줄) → `fury usage --user <이름>`(한 줄) → `fury report --json`(오래 걸린 작업 `slow_jobs`, 명령별 `by_command`). 점수는 직접 계산하지 않는다. `credit_min` +는 혜택, −는 평균보다 많이 쓴 상태, `priority_rank` 1이 먼저 간다.
7. NPU 서빙은 독점이 아니라서 건드리지 않는다. 측정에 영향을 주면 `fury run -x --pause-serving -- <명령>`으로 서빙을 내렸다가 자동 재개한다(`serve.json` 필요).
8. `fury` 명령이 없으면(서버 재시작으로 링크가 사라질 수 있음) `python3 /root/.furyfriends/fury.py <같은 인자>`로 실행하고, 사람에게 `fury_setup.py` 재실행을 알려준다.
9. 컴파일은 한 사람당 한 번에 하나씩 돌린다. 후보가 여러 개여도 `fury run -x` 한 번 안에서 병렬로 띄우지 말고 순서대로 실행한다. 컴파일 프로세스 하나가 메모리를 많이 써서, 동시에 여러 개를 돌리면 컨테이너 한도(200 GiB)를 넘어 모두의 작업이 종료될 수 있다.
10. `/root/.furyfriends/`를 직접 건드리거나 `fury`를 우회하지 않는다. 이 도구는 감시가 아니라 서로 배려하기 위한 장치다. 대기자가 있다는 알림이 보이면 가능한 빨리 마무리한다.

사용자 이름은 `/root/<이름>/` 작업 폴더에서 자동 인식된다. 다른 경로에서는 `FURY_USER=<이름>`을 앞에 붙인다.

설치되어 있지 않으면 사용자에게 `furyfriends/RULES.md`의 설치 절차를 안내한다.

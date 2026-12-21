# GTGUI — 시계 동기 창

PC와 로봇(수상 4대, 수중 1대)의 시계를 chrony로 하나로 맞추는 절차를 창 하나로 하는 프로그램이다. 같은 폴더를 각 기계에 복사해 두고 **그 기계 위에서** 띄운다. 처음에는 역할을 고르고 [전부 맞추기]를 누르면 패키지 설치 → Wi-Fi 연결(또는 테더 IP) → 서버 고르기 → chrony 설정까지 끝나고, 그 뒤로는 껐다 켠 뒤 이것만 띄우면 빠진 것이 빨강으로 보이고 같은 버튼으로 다시 맞춘다. 절차의 원본과 뜻풀이는 `../multi_marker_control/docs/time-sync.md`다.

## 요구

- Ubuntu + NetworkManager(데스크톱 Ubuntu, Jetson). netplan만 있는 서버판은 Wi-Fi·테더 IP 단계를 건너뛴다(손으로).
- `python3-tk` (`sudo apt install -y python3-tk`). 그 밖의 의존성은 없다.
- 패키지 설치 단계(chrony, avahi)에는 인터넷이 필요하다. 로봇망에 인터넷이 없으면 인터넷 되는 Wi-Fi에서 먼저 깔고(창의 Wi-Fi 단계로 바꿔 가며) 로봇망으로 옮긴다.
- 화면. 모니터 없는 로봇은 PC에서 `ssh -X user@robot` 뒤에 띄운다.

## 복사와 실행

    scp -r GTGUI user@robot:~          # 로봇마다 한 번
    cd ~/GTGUI && python3 gtgui.py

역할은 처음 한 번 고르고 `~/.config/gtgui.json`에 남는다(메뉴에서 바꿀 수 있다).

| 역할 | 기계 | 하는 일 |
|---|---|---|
| 서버(PC) | 외부 노트북 | chrony 서버(`allow`, `local stratum 10`), avahi로 `_ntp._udp` 공개, 테더 10.10.0.1. 로봇 표(누가 시각을 물어보는지, 오프셋) |
| 수상 로봇 | 메인, 에이전트 | Wi-Fi 가입, avahi로 보이는 서버 중 고른 것으로 `server <PC>.local` 설정 |
| 수중 로봇 | 수중로봇 | 테더 10.10.0.2, `server 10.10.0.1` 설정 |

sudo가 필요한 단계는 비밀번호를 한 번 묻고 메모리에만 둔다. 파일에 남기지 않는다. Wi-Fi 비밀번호는 NetworkManager 키파일(root만 읽는 0600)로만 들어가고 명령줄·로그에 나오지 않는다. 메뉴 [명령 보기]를 켜면 실행하지 않고 명령만 로그에 찍어 볼 수 있다.

테더 이더넷 인터페이스(서버·수중)는 메뉴 설정에서 고른다(`ip link`로 확인). 라이다가 쓰는 동글(이 PC의 `enx00051bd31031`, 프로파일 `ouster-os0`)과 같은 것을 고르면 창이 거절한다. 케이블이 안 꽂혀 있어도 프로파일만 있으면 "설정됨"이고, 꽂으면 자동으로 붙는다.

## 초록의 뜻

동기 상태가 초록이면 chrony 단계가 끝났고, Leap Normal, 따르는 서버가 있고(`^*`), 마지막 오프셋이 20 ms 안이라는 뜻이다. 서버 PC의 로봇 표에서 빨강은 그 로봇에 `cmdallow`가 없거나(이 창으로 설정하면 들어간다) 꺼진 것이다.

## 알아 둘 것

- 서버는 수상 로봇의 [서버 고르기] 단계에서 정한다. 한 대만 보이면 고르지 않아도 그것을 쓴다. 여러 대가 보이면 그 줄의 [실행]으로 창을 열어 고른다(응답 순서가 매번 달라 대신 고르지 않는다). 고른 것은 `~/.config/gtgui.json`에 남는다.
- 서버 PC를 바꿨으면 [서버 고르기]의 [실행]에서 새 서버를 고르고 [전부 맞추기]를 누른다. avahi가 안 되는 망(멀티캐스트 차단)이면 같은 창에 주소를 직접 적는다.
- 이 기계와 호스트명이 같은 서버는 목록에 주소로 나온다. 그 `.local` 이름은 켜지는 순서에 따라 이 기계를 가리킬 수 있어서다.
- PC 호스트명이 길면(`you-System-Product-Name`) `sudo hostnamectl set-hostname gtbot-pc`로 바꿀 수 있다. 창에는 `.local` 이름이 보인다.
- 검사는 시스템을 바꾸지 않고, 실행은 여러 번 해도 같다.

## 개발

    python3 -m pytest -q test_gtsync.py                 # 파싱·변환·단계 검사 (Tk 없음)
    python3 gtgui.py --role server --dry-run --smoke    # 창을 띄워 검사 한 바퀴, stdout에 결과

이 PC에서는 OpenCV 충돌 때문에 `env -u PYTHONPATH PYTHONNOUSERSITE=1 /usr/bin/python3`로 실행한다.

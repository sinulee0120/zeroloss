# 09. 예외 상황 목록 (Exception Catalog)

> 목적: 코딩 중에 예외를 발견하고 덧대는 일을 없앤다. **여기 있는 모든 상황은 처음 구현할 때 함께 처리한다.**
> 새 예외를 발견하면 코드보다 **이 문서에 먼저 추가**하고 구현한다.

## 0. 공통 규칙 (모든 예외에 적용)

### 0.1 예외마다 정해야 하는 5가지
| 항목 | 내용 |
|------|------|
| **감지** | 무엇으로 알아채는가 (타임아웃, 카운터, 이벤트, 점검) |
| **처리** | 자동으로 무엇을 하는가 (재시도, 재시작, 정지, 원복) |
| **안내** | 화면에 무엇을 보여주는가 (What / Why / Fix 한 줄씩 + 해결 버튼) |
| **기록** | `events.log`에 오류 코드와 함께 남긴다 |
| **판정 영향** | 5분 칸 색·최종 판정에 어떻게 반영되는가 (`05-standards.md` 5.3~5.4) |

### 0.2 오류 코드
- 형식: `ZL-<영역>-<번호>` (예: `ZL-SND-004`). 영역: `INS`(설치), `DSC`(발견·연결), `SND`(송신), `NET`(네트워크·DUT), `RCV`(수신 PC), `TAB`(태블릿), `CTL`(Controller), `RUN`(시험 진행), `RPT`(보고서), `USR`(사용자 조작), `TIM`(시간), `SYS`(PC·태블릿 공통 자원·내부 결함, 7-1절)
- 화면 안내, 로그, 보고서, 설명서 문제 해결 장에서 **같은 코드**를 쓴다.

### 0.3 공통 처리 원칙
1. **조용히 넘어가지 않는다.** 모든 예외는 기록하고, 사용자에게 영향이 있으면 표시한다.
2. **재시도는 횟수와 간격을 정해서:** 기본 3회, 1초 → 2초 → 4초. 무한 재시도 금지. 재시도 중에도 상태창에 표시.
3. **모든 대기에는 타임아웃:** 기본값은 0.4 표. 타임아웃 없는 대기 금지.
4. **명령은 중복 실행돼도 안전하게:** 모든 명령에 시험 ID + 명령 ID. 같은 명령이 두 번 와도 한 번만 실행.
5. **시스템을 바꾼 상태로 방치 금지:** 예외로 멈출 때도 원복 절차(F13)를 밟고, 원복 실패는 따로 알린다.
6. **측정 자료는 예외보다 우선 보존:** 어떤 예외에서도 이미 받은 자료는 먼저 저장하고 처리한다.
7. **화면(UI)이 멈추면 안 된다:** 네트워크·파일·외부 프로그램 작업은 모두 UI 스레드 밖에서.
8. **숫자는 넘치지 않게:** 패킷 수 등 누적 카운터는 **64비트**. (100시간 × 3채널 × 초당 약 3,300패킷 ≈ 36억 → 32비트 한계 43억에 근접)
9. **시간은 두 가지로:** 간격 계산은 **단조 시계**(시계 변경에 영향 없음), 기록·표시는 **UTC 저장 + 현지 시각 표시**.

### 0.4 기본 타임아웃
| 대상 | 기본값 |
|------|--------|
| heartbeat 응답 | 1초 (3회 연속 실패 = 의심, 10회 = 사망) |
| 일반 제어 명령 응답 | 5초 |
| 송출 시작 → 송출 확인 | 10초 |
| 채널 가입 → 첫 패킷 | 5초 |
| 첫 패킷 → 첫 PAT | 2초 |
| 재생기 시작 → 첫 화면 | 10초 |
| 원복 한 단계 | 15초 |
| SSH 접속 | 15초 |
| 패키지 전달(10991) | 파일 크기 ÷ 1 MB/s + 30초 |
| adb 명령 | 10초 (설치는 120초) |

---

## 1. 설치·업데이트·제거 (INS)
| 코드 | 상황 | 감지 | 처리 | 안내 / 해결 버튼 | 판정 영향 |
|------|------|------|------|------------------|-----------|
| INS-001 | 관리자·root 권한 없음 | 설치 시작 점검 | 중단 | "Run as administrator" | - |
| INS-002 | 디스크 공간 부족 | 설치 전 점검 | 중단 | 필요 용량·현재 여유 표시 | - |
| INS-003 | 포트 10991/10992/10993 사용 중 | 포트 열기 실패 | 중단. 단 **발견용 UDP 10992**만 막히면 노드는 계속 돌고 ⚠만(Controller가 스캔·직접 입력으로 찾음, 2026-09-26) | 사용 중인 프로그램 이름·PID 표시 | - |
| INS-004 | **백신이 실행파일을 차단·격리** (PyInstaller 실행파일 오탐이 흔함) | 설치 후 파일 없음·실행 실패 | 중단, 설치 목록 기준 정리 | 차단된 파일 경로, 예외 등록 방법 안내 | - |
| INS-005 | 지원하지 않는 OS 버전·CPU 구조(예: ARM) | 설치 전 점검 | 중단 | 지원 목록 표시 | - |
| INS-006 | 패키지 해시 불일치·파일 누락 | 무결성 점검 | 설치 거부 | "Package damaged. Download again." | - |
| INS-007 | SSH 접속 실패: 인증 실패 | SSH 오류 | 재입력 요청(최대 3회) | 계정·비밀번호 확인 | - |
| INS-008 | SSH: root 비밀번호 로그인 막힘 | SSH 오류 내용 | sudo 계정 방식 안내 | "Use a sudo account" | - |
| INS-009 | SSH: 호스트 키가 이전과 다름(PC 재설치 등) | SSH 경고 | 중단, 사용자 확인 후 진행 | 이전·현재 키 지문 표시 | - |
| INS-010 | SSH: sudo가 비밀번호를 터미널에서만 받음 | 명령 실패 | sudo 비밀번호 전달 방식으로 재시도 | - | - |
| INS-011 | Linux 패키지 잠금(자동 업데이트가 apt 사용 중) | dpkg 잠금 | 30초 간격 최대 10분 대기 | 대기 중 표시, [Cancel] | - |
| INS-012 | 오프라인 묶음에 해당 OS 버전용 도구 없음 | 설치 전 점검 | 인터넷 설치 시도 → 불가 시 중단 | 필요한 묶음 이름 표시 | - |
| INS-013 | **업그레이드 도중 전원 꺼짐** | 다음 부팅 시 Deployer가 "진행 중" 표시 발견 | 백업으로 이전 버전 자동 복원 | 복원 결과 표시 | - |
| INS-014 | Deployer(10991) 응답 없음 | 연결 실패 | 재시도 3회 | Windows: 직접 재설치 안내 / Linux: SSH 복구 설치 | - |
| INS-015 | 구성 요소 간 버전 불일치 | 버전 조회 | 시험 시작 차단 | 업데이트할 장비 목록 + [Update] | - |
| INS-016 | APK 설치 실패: 서명 다름 | adb 결과 코드 | 중단 | "Remove old app first (app data will be deleted)" + 확인 | - |
| INS-017 | APK 설치 실패: 저장 공간 부족 | adb 결과 코드 | 중단 | 필요 용량 | - |
| INS-018 | APK 설치: 태블릿에서 설치 허용 팝업 필요(제조사별) | adb 대기·결과 | 120초 대기 | "Tap Allow on the tablet" | - |
| INS-019 | USB 디버깅 미허용(unauthorized) | adb 상태 | 대기 | "Tap Allow USB debugging on the tablet" + 그림 | - |
| INS-020 | 제거 중 파일 사용 중(잠김) | 삭제 실패 | 프로세스 종료 후 재시도 → 실패 시 재부팅 후 삭제 예약 | 남은 항목 목록 | - |
| INS-021 | 제거 후 남은 항목 | 제거 후 검증 | 실패 보고 | 남은 항목·수동 삭제 방법 | - |
| INS-022 | 시험 중 설치·업데이트·제거 요청 | 시험 상태 | 거부 | "Stop the test first" | - |
| INS-023 | Windows 설치 중 사용자가 취소 | 설치 프로그램 이벤트 | 그때까지 만든 항목 정리 | - | - |
| INS-024 | **모듈을 쓸 수 없음**(`module.json` 없음·깨짐·필드 누락, Core 버전 범위 밖, 진입점 불러오기 실패) | 노드 시작·모듈 목록 다시 읽기 | 그 모듈만 비활성, Core·다른 모듈은 정상 | Modules 목록에 이유 + [Update] | 그 모듈 시험 `NOT RUN` |
| INS-026 | **다운그레이드 요청**: 설치된 것보다 오래된 빌드를 보냄(06 6장·12장) | 설치 전 빌드 비교 | 거부(옵션으로만 허용, 1차는 옵션 없음) | "A newer build <빌드> is installed" + 두 빌드 | - |
| INS-027 | 다른 설치·제거·업데이트가 그 PC에서 이미 진행 중 | Deployer 작업 잠금 | 거부(동시에 하나만) | "Another install is in progress on <장비>" | - |
| INS-028 | **설치 명령 실패**(`dpkg -i`·`apt` 오류: 의존 패키지 없음, 스크립트 실패) | 명령 종료 코드·출력 | 설치를 되돌림(`dpkg -r`, 반쯤 설치된 것 정리) 후 중단, 임시 파일 지움 | "Install failed on <장비>" + dpkg 마지막 줄 | - |
| INS-029 | **시험에 필요한 외부 도구가 없음**(F17 2단계: 예 송신 PC에 `tsp`, 재생 켬 수신 PC에 VLC) | 장비 `/v1/info` `tools`와 모듈의 필요 도구 비교 | 시작 차단 | "<도구> is not installed on <장비>" + 설치 방법(보관소가 생기면 [Install]) | 시작 안 함 |
| INS-025 | **설정·DB 형식 변환 실패** 또는 파일이 프로그램보다 새 형식(`schema_version`이 더 큼, 이전 빌드로 되돌린 경우) | 시작 시 `schema_version` 비교·변환 예외 | 변환 전 사본(`*.bak-<빌드>`)으로 되돌리고 **시작을 막음**. 새 형식 파일은 건드리지 않음 | "Settings/DB format <n> cannot be used by build <빌드>" + [Update] | - |

## 2. 발견·연결 (DSC)
| 코드 | 상황 | 감지 | 처리 | 안내 / 해결 | 판정 영향 |
|------|------|------|------|-------------|-----------|
| DSC-001 | Agent를 하나도 못 찾음 | 발견 결과 0 | 스캔 → 직접 입력 순서로 안내 | 케이블·전원·방화벽 확인 | - |
| DSC-002 | 같은 이름의 Agent가 둘 | 발견 결과 | 둘 다 표시(IP 구분) | 어느 쪽인지 고르게 | - |
| DSC-003 | Agent가 **다른 Controller와 이미 연결됨** | 페어링 상태 | 가져오기 확인 | "Take over this agent?" | - — **나중(페어링·접근 제한 단계, 2026-09-26 사용자 결정)** |
| DSC-004 | **시험 중 Agent IP가 바뀜**(DHCP 갱신) | heartbeat 실패 + 발견 응답의 새 IP | 장비 고유 ID로 같은 장비 확인 후 새 IP로 재연결 | 이벤트 기록 | 끊긴 동안 회색 |
| DSC-005 | Controller IP가 바뀜 | Controller NIC 이벤트 | Agent 방화벽 허용 범위 갱신(연결된 경로로) | 이벤트 기록 | - — **나중(방화벽 IP 범위 제한을 만들 때, 지금 ufw 규칙은 포트만 엶, 2026-09-26)** |
| DSC-006 | NIC가 여러 개라 DUT 연결 카드가 애매함 | 후보 2개 이상(통신사 역할: 링크 UP·주소 없는 유선 카드 둘 이상, 07 3.2 B) | 추천 + 사용자 선택: 사건 `data.choices`로 카드마다 버튼(Action Required `human.pc.choose_wan_nic`, 20장 W-1) | 게이트웨이 기준 이유 표시 | - |
| DSC-007 | (쓰지 않음 — 사용자가 DUT 모드를 고르는 설정이 없음, 자동으로 알 수 있는 것은 묻지 않음(F14), 2026-09-26 사용자 결정 20장 W-5. 판별 결과는 보고서 `dut.mode_detected`에 기록만) NAT 판별 결과와 사용자가 고른 모드가 다름 | - | - | - | - |
| DSC-008 | 방화벽이 제어 포트를 막음 | 발견(UDP)은 되는데 TCP `/v1/health`가 2초 안에 안 닿음(`discover` 결과 `tcp_ok: false`) | 안내, 그 장비는 추가해도 연결 안 됨 | "<장비> answers discovery but its control port <포트> is closed" + Linux: SSH로 다시 설치(설치 스크립트가 방화벽 규칙을 다시 넣음, 06 4.3), Windows: 설치 파일 [Repair](V18) | - |
| DSC-009 | 장비 간 시계 차이가 큼(기본 2초 초과) | heartbeat offset | 보정 계속, 경고 | 차이 표시 | 보고서에 기록 |
| DSC-010 | 송신 PC 자동 시도 실패 | 권장 주소 응답 없음 | 직접 입력 요청 | "My IP" 위치 안내 | - |
| DSC-011 | **예전 generation의 명령**(Reset·재시작 전에 보낸 명령이 늦게 도착) | 요청 `generation` < 현재 값 | 실행하지 않고 거부, 기록 | - | - |
| DSC-012 | 형식이 틀린 요청(JSON 아님, 필수 필드 없음, 없는 경로) | 요청 검사 | 거부(HTTP 400/404), 기록 | [Show details]에 어느 필드인지 | - |
| DSC-013 | 프로토콜 버전이 다름(업데이트가 한쪽만 됨) | `health`의 `protocol_version` 비교 | 시험 시작 차단, 같은 빌드로 업데이트 안내 | "Update <장비> to build <빌드>" [Update] | - |
| DSC-014 | **노드에 제어 요청을 못 함**(연결 거부·시간 초과·연결 끊김) | 요청 실패(명령 5 s, heartbeat 1 s 제한) | 같은 명령 ID로 1회 다시 연결, 그래도 실패하면 이 오류. heartbeat는 F11 의심·사망 판단으로 넘김 | "Cannot reach <장비>" + PC·케이블·서비스 확인 | - |
| DSC-015 | (쓰지 않음 — NET-019로 합침: 같은 문제, Controller 시험망 카드가 기본 경로를 가져감. NET-019가 찾고 [Fix]까지 줌) | - | - | - | - |
| DSC-016 | **등록된 장비 주소에서 다른 PC가 답함**(2026-10-12 t460-rx가 송신 PC 주소 10.0.0.1에 저장돼, 그 이름으로 묻는 모든 요청에 송신 PC가 답함, 20장 GAP-155) | 답한 노드의 `device_id` ≠ 등록된 `device_id`(`/v1/info`·`/v1/health`) | 그 장비는 "응답 없음"으로 표시, 그 주소를 쓰지 않음. 사람이 고르거나 넣은 주소가 다른 PC면 거부(장비 목록은 바꾸지 않음) | "<다른 PC> answers at <주소>, not <장비>" + 장비 줄의 IP 선택 칸에서 그 PC의 My IP를 고르거나 입력 | - |
| DSC-017 | **PC 시계가 어긋났고 그 PC의 자동 시계 맞춤(NTP)이 꺼져 있음** — 2026-10-31 T460이 NTP 꺼진 채 약 10초 빠름, 사용자 "명령어로 나한테 시키지 말고 앱에 반영할수있나?" | 대기 중 점검·시작 점검의 시계 차이(DSC-009) + heartbeat `power.time_sync.ntp` = false | Action Required 버튼 "Turn on time sync on <PC>"(장비마다 한 번) → 노드 `POST /v1/time/sync`(SYS-012와 같은 polkit 권한, 시험 사이에만) | "<PC> clock … s off and its time sync is off" | - |

## 3. 송신 (SND)
| 코드 | 상황 | 감지 | 처리 | 안내 / 해결 | 판정 영향 |
|------|------|------|------|-------------|-----------|
| SND-001 | 영상 파일 없음·손상·읽기 실패 | 사전 점검 ffprobe | **자동 생성 영상으로 대체해 진행**(iptv 1-1), 보고서에 대체 기록 | "Source file missing — using generated video" + 파일 이름·이유 | - |
| SND-002 | 지원하지 않는 코덱 | ffprobe | 사전 준비 변환 제안 | [Convert] | - |
| SND-003 | 파일 비트레이트가 목표 CBR보다 높음 | ffprobe·변환 결과 | 재변환 제안 | 목표·실제 값 | - |
| SND-004 | **파일 반복(루프) 지점에서 TS 끊김** (연속성 카운터·PCR·타임스탬프가 처음으로 되돌아감) | 송신 자체 점검 | **반복 지점을 이음새 없이 처리**: 연속성 카운터 이어 붙이기, PCR·PTS를 이어지는 값으로 다시 찍기, 필요 시 discontinuity 표시 규칙 준수. 반복 시각 기록 | - | **반복 지점 때문에 수신 측이 CC 오류·재생 끊김을 보이면 도구 결함(보라)**. V10으로 사전 확인 |
| SND-005 | 송출 프로세스(tsp/ffmpeg) 비정상 종료 | 프로세스 감시 | 자동 재시작 1회, 재시작 시각 기록 → 또 죽으면 시험 정지(F11) | 상태창·송신 상태 창 🔴 | 끊긴 구간 **보라**(송신 원인) |
| SND-006 | 실시간 인코딩이 속도를 못 따라감 | 송출 속도 < 목표, 인코더 지연 | 경고, 사전 준비 파일 모드 권장 | [Switch to prepared file] | 해당 구간 보라 |
| SND-007 | 송신 PC CPU 과부하 | 1초 CPU 기록 | 경고 | - | 송출 간격 흔들리면 보라 |
| SND-008 | 송출 간격 불안정(버스트) | 송신 간격 편차 | 기록 | - | 보라 |
| SND-009 | (쓰지 않음 — 링크 끊김은 NET-015 하나로, 2026-09-26 GAP-68) 송신 NIC 링크 끊김 | - | - | - | 송신 PC면 끊긴 구간 보라(05 5.3) |
| SND-010 | 발신 IP가 DUT WAN 대역이 아님 | 사전 점검 3단계: NAT 뒤 장비가 본 Controller 주소(= 공유기 WAN IP)가 그 장비 NIC 대역 밖(07 3.3) | 시작 차단 | 두 값과 대역 표시, 권장 예 10.0.0.1/24·10.0.0.2/24 | - |
| SND-022 | **송신 PC가 아직 공유기 WAN 포트에 없음**: ① 역할을 **손으로 켰는데**(`--on`) 비어 있는 유선 NIC가 없거나 그 NIC 링크가 끊김(송신 노드가 알림, 장비 이름 있음) ② **자동 역할(기본)**: Controller가 장비 위치를 볼 때(설정 화면 10초마다·사전 점검·Start, 02 2-11) 공유기 WAN 쪽 PC가 하나도 없고 송신 PC를 손으로 고르지도 않았음(Controller가 한 번 알림, 장비 이름 없음 — 어느 PC인지 모름, 20장 W-2). 자동 역할의 노드 자신은 알리지 않음(공유기 WAN 포트가 아닌 PC는 그대로 두는 것이 정상) | 10초마다 다시 봄 | 기다림, 옮기면 스스로 계속 | Action Required `human.cable.move_sender_to_wan`, 준비되면 자동 완료 | - |
| SND-024 | **통신사 역할의 주소(10.0.0.100)를 다른 장비가 쓰고 있어 새 장비에게 못 줌**(2026-10-04 기준선 시험, 20장 GAP-112) | 임대 중 다른 MAC이 요청 → 송신 노드가 10.0.0.100에 ARP 확인(07 3.2 B), 답이 오거나 확인 불가 | 새 장비에게 답하지 않음(10초마다 다시 확인, 옛 장비가 사라지면 그때 줌), ⚠ 한 번. 주소가 옮겨지면 지움 | ⚠ "Another device holds 10.0.0.100 on <카드>" — Why: 임대 장비 <MAC>이 아직 답함(또는 확인 못 한 이유) — Fix: 그 카드에 한 장비만 연결(공유기 WAN 또는 기준선의 수신 PC) | 없음(시험 전, 사전 점검 3단계가 주소 없음을 잡음) |
| SND-025 | **송신 PC의 고른 간격 송신기(pacer)가 실시간보다 늦게 보냄**(그 초에 늦음 ≥ 50 ms, 2026-10-22: ProBook의 Wi-Fi 드라이버(ath9k) 리셋 폭주가 20초 동안 송신기를 굶겨 스트림이 4.8초 늦게 도착, 11개 손실 — 그동안 망 손실(빨강)로 판정됐음) | pacer의 1초 보고 `late_us`(core/blocks/udp_pacer) | 기록(늦은 초마다), 송신 장애 구간(05 5.3) | 송신 상태 ⚠ | 겹친 칸의 손실·Jitter는 송신 쪽(보라) "sender trouble" — 공유기 탓으로 세지 않음 |
| SND-026 | **송신 PC 자기 랜카드에 트래픽 조작(netem·tbf 등)이 걸림** — 2026-10-31 R20261031-205951: 송신 PC 카드에 3% netem 손실을 일부러 걸었더니 공유기 탓(빨강)으로 판정, 사용자 "지금은 라우터 문제가 아닌데" | 송신 중 1초마다 그 카드의 `tc qdisc show dev <card>`(읽기만), 기본(fq_codel·mq·noqueue·pfifo_fast·fq·cake) 외의 것 | 있는 동안 1초마다 알림 → 그 초는 송신 쪽 문제 구간(보라). 지우지 않음(우리가 건 것이 아님) | "CHn: a traffic shaper on the sender's card <card>: …" | 보라 |
| SND-027 | **송신 감시 중 예상 못 한 오류**(내부 결함) — 2026-11-21 검토: 감시 중 예상 못 한 오류(예: Windows에서 재시작 때 열린 pacer 기록을 못 지움)로 감시가 조용히 끝나, 그 뒤 tsp가 죽어도 재시작·알림이 없었음 | 송신 감시 한 번의 예외 | 송출은 건드리지 않고 1초 뒤 감시를 계속(Linux 동작 그대로), 한 번만 알림, 기록(개발 결함으로 보고) | Problems ⚠ "CHn sender watch: unexpected error, it goes on" | - |
| SND-028 | **공유기가 송신 PC의 WAN 대역을 자기도 씀** — 2026-11-26 새 공유기: WAN에 10.0.0.100을 받았지만 10.0.0.x를 다른 쪽(10.0.0.2, WAN 케이블 아님)에도 써서 10.0.0.1로 가는 것이 모두 그쪽으로 감("10.0.0.2 reports: Destination host unreachable") | 시험 사이, 송신 PC가 WAN 주소에서 답하지 않고 다른 카드에서 답할 때, 그 주소로 보낸 ping에 같은 대역의 다른 장비가 답함 | 송신 PC가 다음 대역(`core/blocks/wan_nets.py`: 10.0.0.0/24 → 100.64.0.0/24 → 172.31.250.0/24)으로 옮기고 WAN 링크를 3초 내렸다 올려 공유기가 새 주소를 받게 함. Controller는 새 대역 경로를 놓고 새 주소에서 답하면 저장(사람 손 없음) | Problems ⚠ "The router uses ... itself: <송신 PC> moved to <새 주소>" | 시험 사이만 |
| SND-029 | **송신 PC의 pacer가 한 초에 2 ms 이상 늦음, 손실 없음**(GAP-276, 2026-12-18 사용자 "수신기 송신기는 문제가 나오면 안돼": ProBook의 pacer 하나가 시험 두 번에 한 번꼴로 10~20 ms 늦었는데 원인을 말하는 기록이 없었음) | pacer의 1초 보고: `late_us` ≥ 2000이면 `send_max_us`(가장 긴 OS 전송 호출), `wake_late_us`(잠에서 늦게 깬 시간), `cpu_wait_us`·`pushed_off`(Linux schedstat·getrusage: 실행 준비된 채 CPU를 기다린 시간 — 그 초 깨어남 전부의 합이라 평소에도 ~15 ms, 그래서 제때 보낸 초들의 평소 값 `usual_wait_us`보다 많은 만큼만 원인으로 봄 — 다른 작업에 밀려난 횟수) | 기록(info, 그 초마다): 무엇이 붙잡았는지 — OS 전송 호출 / 위 우선순위 작업이 CPU를 가져감 / CPU가 비켜 주지 않음(커널 작업) / 타이머가 늦게 깨움 / 실행 중 붙잡힘(인터럽트·펌웨어) | — | 칸 색 변화 없음(원인을 찾아 없애기 위한 기록). SND-025(≥ 50 ms) 문구에도 같은 원인을 덧붙임 |
| SND-023 | **통신사 역할의 주소(10.0.0.1)가 다른 프로그램에 지워짐**(2026-10-02 첫 실기, 20장 GAP-98: NetworkManager의 그 카드 기본 프로필이 DHCP를 다시 시도할 때마다 지움) | 송신 노드가 역할 `ready` 동안 몇 초마다 카드의 IPv4 확인 | 다시 붙이고 ⚠. **10분에 세 번 넘게**면 역할 멈춤(`error`) + ✖, 다시 켜거나 노드가 다시 시작할 때까지 붙이지 않음(서로 지우고 붙이기를 끝없이 하지 않게) | ⚠ "10.0.0.1 was taken off <카드> by another program" / ✖ "Another program keeps taking 10.0.0.1 off <카드>" — Fix: 그 카드를 관리하는 NetworkManager 프로필의 자동 연결 끄기(`nmcli connection modify '<프로필>' connection.autoconnect no`) 또는 DHCP 클라이언트 멈춤 | 송신 쪽 문제(보라 구간, 05 5.3) — 주소가 없는 동안 공유기 WAN이 송신 PC에 닿지 않음 |
| SND-011 | 내장 DHCP: DUT가 IP를 요청하지 않음 | 시작 후 60초, 임대 기록도 없음(07 3.2) | 경고, 계속 기다림 | "Is the router WAN set to DHCP?" | - |
| SND-012 | 내장 DHCP: 다른 DHCP 서버 발견 | WAN 역할 시작 때 DHCPDISCOVER(3초)에 다른 서버가 답함(07 3.2) | 내장 DHCP를 켜지 않음(`state: conflict`) | 발견한 서버 주소 | - |
| SND-013 | WAN 쪽 IP 충돌 | ARP 점검: F17 3단계에서 공유기 뒤(WAN 쪽) PC가 자기 주소로 RFC 5227 ARP 탐색(보낸 주소 0.0.0.0, 3번) — 다른 MAC이 그 주소로 답하거나 알리면 충돌. 패킷 소켓 권한이 없으면 "점검 못 함"(막지 않음, 이유 표시) | 시작 차단 | 충돌 MAC·NIC 표시 | - |
| SND-014 | 송신 PC NIC 설정 원복 실패(통신사 역할을 끌 때 더한 10.0.0.1/24를 못 뺌, 07 3.2 B) | `ip addr del` 결과 확인 | 1초 뒤 한 번 더 → 실패하면 역할 상태 `error`(`GET /v1/wan`) + Problems ✖ | 손으로 빼는 명령(`sudo ip addr del … dev …`) | - |
| SND-018 | **송신 Agent 서비스 멈춤**(살아 있지만 응답 없음) | SYS-009와 같음(Deployer 10초), systemd WatchdogSec | SYS-009와 같음(자식 송출 함께 종료), 장애 정책(F11) | Problems, 송신 상태 창 | 보라/회색 |
| SND-016 | **송신 멈춤**(1초 이상 보낸 것 0), **목표보다 5% 넘게 낮음**(송신 불안정, 05 5.2) 또는 송신 NIC 드롭 | 송신 1초 기록·NIC 카운터 | 그 동안 **매초** 사건(구간을 알리려고, Problems는 한 줄 + 횟수), 원인 후보(CPU·디스크·프로세스) 수집, 계속되면 SND-005 처리 | 송신 상태 창 🔴, Problems | 그 구간 보라(05 5.3 문제 구간, 앞 1초~뒤 2초) |
| SND-017 | 송신 느려짐(목표 대비 −1% 초과, 공백 ≥ 50 ms) | 송신 1초 기록 | 기록(매초). 1초 늦게 알림: 다음 초가 모자람을 메우면(두 초 합이 목표 두 초의 1% 안) tsp 비트레이트 창의 흔들림이라 알리지 않음(2026-12-10 GAP-238). 속도가 다시 맞으면 INFO "rate right again"이 SND-016·017을 닫음(02 8 clears, 2026-11-27 GAP-190: 1초 느려짐이 끝까지 "open at the end") | 송신 상태 창 🟡 | 겹친 칸 노랑 "Sender slow"(05 5.3) |
| SND-015 | 상시 방송 중 Controller 끊김 | heartbeat 없음 10초 | 송출 정지(주인 없는 트래픽 금지) | 송신 상태 창 표시 | - |
| SND-019 | **송출이 안정되지 않음**: 시작 후 10초 안에 목표 속도 ±1% 3초 연속을 못 채움(05 2.1-2 규칙 1) | tsp 1초 속도(`bitrate_monitor`) | 송출 프로세스 정지·확인 후 시작 실패(되돌림) | "Sending did not reach <목표> Mbps" + 실제 값 | 시작 실패(판정 없음) |
| SND-021 | **프라임 방식에서 수신기의 프라임이 안 옴·끊김·출발 주소 바뀜**(iptv 4.5) | 송신 흐름의 Q 포트 | 처음: 기다림(수신 안정화가 실패하면 시작 실패) / 30초 없음: 그 흐름 멈춤(다시 오면 다시 보냄) / 주소 바뀜: 새 주소로 다시 보냄 | ⚠(주소 바뀜)·✖(끊김) "No prime from the receiver for 30 s" | 끊긴 동안 수신 쪽은 손실 → 규칙대로(원인 후보 R-20: NAT 만료·재시작) |
| SND-020 | **자동 생성 영상을 만들지 못함**(iptv 1-1-2): ffmpeg 오류로 끝남, 60초 동안 진행 없음, 4.3 검사 불합격(표식 검사 포함, 2026-09-26 W-7), 디스크 여유 < 예상 크기 + 1 GB | 준비 작업 감시 | 만들던 `.part` 파일 지움 → 시작 실패(되돌림). 이미 다 만든 채널 파일은 보관 | "Could not prepare the CH<n> video" + 이유(ffmpeg 마지막 줄·검사 항목·필요한 공간) | 시작 실패(판정 없음) |

## 4. 네트워크·DUT (NET)
| 코드 | 상황 | 감지 | 처리 | 안내 | 판정 영향 |
|------|------|------|------|------|-----------|
| NET-001 | **DUT 재부팅 의심** | 모든 수신기 동시 끊김 + 링크 끊김 + (DHCP 방식) 재요청 | 시험 계속(정책에 따라), 이벤트 기록 | "Router reboot suspected at …" | **빨강** (DUT 원인, 중요 발견) |
| NET-002 | DUT WAN IP 변경 | NAT 판별 재확인·DHCP | 기록, 송신 Agent 허용 범위 갱신 | - | 기록 |
| NET-003 | 수신 없음(처음부터), **채널 전환 뒤 가입 실패(F19)** | 가입 후 5초 안에 첫 패킷 없음 | 사전 점검에서 차단 / 시험 중이면 빨강 — 전환이면 1초 기록은 계속 쓰고(수신 0) 5분 요약 `channel.join_failures` + 칸 빨강(송신·링크 문제 구간이면 보라, 20 GAP-90) | IGMP 설정·TTL 안내 / "Join failed" | 빨강 |
| NET-004 | 가입 후 일정 시간 뒤 끊김(예: 약 125초·260초·270초, 05 1.11) | 끊김 시각 패턴 | 원인 분석 규칙 적용 | "IGMP membership timeout suspected" | 빨강 |
| NET-005 | Leave 후 이전 채널 계속 들어옴 | Leave 뒤 4초 동안 원시 소켓으로 이전 그룹:포트를 봐서 3초 넘게 옴 — 권한 없음·같은 노드 다른 수신기가 그 그룹을 받음이면 확인 안 함(`leave_check: "not_checked"`, 노랑 아님, 20 GAP-90) | 기록(`<회차>_zaps.jsonl`, 5분 요약 `channel.leave_not_processed`) | "Leave not processed by router" | 노랑 |
| NET-006 | **요청하지 않은 채널이 들어옴**(플러딩) | 가입하지 않은 그룹 주소 수신 | 기록(분석 소켓은 가입 그룹만 계측, 별도 카운터) | "Multicast flooding" | 노랑 |
| NET-007 | 중복 패킷 | RTP 순번 중복 | 따로 집계 | - | 기록(손실 아님) |
| NET-008 | 순서 뒤바뀜 | 순번 역행 | 정렬 창(기본 1,000 ms) 안에서 정리되면 정보로만 기록. 창을 넘기면 늦은 패킷 = 손실 | - | 창 안 정리: 영향 없음 / 늦음: 빨강 |
| NET-009 | **SSRC가 바뀜·순번 크게 점프**(송신 재시작) | RTP 헤더 | 새 스트림 구간으로 처리(수천 개 손실로 계산하지 않음), 송신 재시작 기록과 대조 | - | 송신 재시작이 맞으면 보라, 아니면 빨강 |
| NET-010 | IP 단편화된 패킷 도착 | IP 헤더 | 기록 | - | 노랑 |
| NET-011 | (쓰지 않음 — 링크 끊김은 NET-015 하나로, 2026-09-26 GAP-68) 수신 LAN 포트 링크 끊김 | - | - | - | 유선 수신 NIC면 끊긴 구간 회색(05 5.3) |
| NET-012 | **NIC 링크가 필요한 대역을 못 실음**(예: 100 Mbps 링크에 UHD 3채널) 또는 반이중 | 사전 점검: 송신 WAN NIC·유선 수신 NIC 링크 속도·이중 방식 | 링크 속도 < 필요 대역 × 1.1이면 **시작 차단**, 반이중은 경고(2026-09-24 결정, 05 1.8) | "<장비> link is <n> Mbps, needs <m> Mbps" + 케이블·포트 확인 | - |
| NET-013 | **시험 중 링크 속도가 필요 대역 아래로 떨어짐**(예: 2.5 Gbps → 100 Mbps·10 Mbps, 재협상) — 실제 사례 | 1초 링크 감시(05 1.8), 송신 WAN NIC·유선 수신 NIC | 계속 시험(판정 그대로), 변화 시각 기록, **Action Required**(케이블·포트 확인), 원인 후보 R-19 | Problems ✖ + 상태 줄 + 장비 줄 링크 표시 + 그래프 표식(11-ui 3 링크 알림) | 판정 영향 없음(손실은 규칙대로), 보고서에 링크 이력 |
| NET-014 | **링크 속도가 기준보다 낮지만 필요 대역은 됨**(예: 2.5 Gbps여야 하는데 1 Gbps) — 사전 점검 또는 시험 중 | 같음 + 장비 목록의 NIC별 최고 속도 기록 | 계속, 기록 | Problems ⚠ "enough for this test, but slower than usual — check cable/port" | 없음 |
| NET-015 | **링크 끊김·재연결**(carrier 변화) — 송신·수신·유선·무선 모두 이 코드 하나(NET-011·SND-009·RCV-011 대신) | `carrier_changes`·`operstate` / Windows 연결 상태 | 기록, 재연결 후 속도 다시 확인(NET-013/014), Action Required `human.cable.check` | Problems ✖ "Link down <n> s" (**시험에 쓰는 NIC만** 오류. PC의 인터넷용 Wi-Fi 같은 다른 NIC의 끊김은 `info`로 기록만, 2026-10-01 GAP-89) | **05 5.3 문제 구간**: 송신 PC면 보라, 유선 수신 PC면 회색, 무선 수신 PC면 규칙대로(2026-09-26 사용자 결정, GAP-68). 보고서에 이력 |
| NET-016 | **무선 수신기의 Wi-Fi 채널·대역폭·대역이 시험 중 바뀜**(공유기 채널 이동·DFS 이탈·대역 이동) — 무선 검증의 핵심 정보(2026-09-24 사용자) | 1초 Wi-Fi 상태(05 1.9). **끊겼다 붙은 경우 끊기기 전 마지막 값과 비교(2026-10-09 GAP-133: 9초 끊김 사이 153→40 이동이 안 잡힘)** | 계속, 변경 시각·전후 값 기록, 원인 후보 R-20 | 장비 줄 `⚠ Wi-Fi ch 36→149 · 80→40 MHz` + Problems ⚠ + 상태 줄 + 그래프 표식(11-ui 3) | 판정 영향 없음, 보고서 Wi-Fi 이력 |
| NET-017 | **무선 수신기가 다른 AP(BSSID)로 옮김**(로밍·대역 이동) | 1초 BSSID | 같음 | Problems ⚠ "Moved to another access point" | 같음 |
| NET-018 | **시험 PC가 시험망 밖으로도 연결됨**(2026-09-26 첫 실제 설치: 송신 PC가 집 Wi-Fi로 Controller와 연결돼 제어가 공유기를 거치지 않음, 20장 W-3) — ① Controller가 그 PC에 **Wi-Fi 카드로** 닿음(그 PC가 무선 수신 PC로 그 카드를 시험에 쓰는 경우는 제외) ② 통신사 역할이 준비된 송신 PC인데 Controller가 **NAT 없이** 닿음(공유기를 옆으로 돌아감) ③ 시험에 쓰지 않는 **Wi-Fi 카드에 주소**가 있음(다른 망·인터넷에도 붙음, 13 1장) | 사전 점검 3단계(F17): 노드 `links`(카드별 주소·무선)·`/v1/info` `reached_ip`·`seen_from_ip`·송신 `/v1/wan`. **Controller PC 자신은 제외**(인터넷용 카드가 원래 있음, 13 1장 — 지금처럼 수신과 한 PC여도) | **경고, 시작은 허용**(사용자 결정 W-3). 시작 때는 Problems에도 | ⚠ "<장비> is reached over Wi-Fi <카드>, not through the router" / "<장비> is also on another network (<카드> <주소>)" + 고칠 것: 그 Wi-Fi 끄기(또는 연결 잊기) | 보고서 경고만(판정 영향 없음) | **2026-10-15(GAP-155): 안내에서 "그 Wi-Fi를 끄거나 네트워크를 지우라"를 뺌** — 송신 PC가 그 안내대로 Wi-Fi를 꺼서 인터넷을 잃고 다시 켤 방법이 없었음. 이제 "아무것도 하지 않음, 그 네트워크는 켜 둠"(시험 영상은 시험 카드로 공유기를 지남).
| NET-019 | **Controller의 기본 경로가 시험망 카드로 나감**(2026-09-26 첫 실제 설치: 개발 PC에 시험망 선을 꽂자 인터넷이 끊김, 20장 GAP-73 ⑤) | 사전 점검 3단계(F17): Controller가 시험 장비에 닿는 카드(= 시험망 카드)가 기본 경로 카드이고, 주소가 있는 **다른 카드가 있음**(카드가 시험망 하나뿐이면 정상). Linux `/proc/net/route`(Windows는 V18) | **경고, 시작은 허용** + Action Required `human.pc.fix_test_route`의 [Fix] 버튼 → 그 카드의 NetworkManager 연결을 기본 경로·DNS 안 가져가게(`ipv4/ipv6.never-default`, `ignore-auto-dns`) 바꾸고 다시 적용(`nmcli device reapply`). 사람이 누를 때만 바꿈 | ⚠ "The test network card <카드> carries this PC's default route" | 없음 |
| NET-020 | **기준선 시험(S-54 Baseline)인데 공유기(NAT)가 사이에 있음**(2026-10-02, 20장 GAP-97) | 사전 점검 3단계(F17): NAT 판별(07 4)이 NAT를 찾음 | 시작 거부(아무것도 안 켬) | ✖ "Baseline test needs the sender and receivers on one switch without the router" — Fix: 공유기를 빼고 송신 PC와 수신 장비를 스위치 하나에 꽂거나, S-54를 Through the router로 | 없음(시험 안 함) |
| NET-021 | **계획의 시험 NIC 주소(`nics`)가 그 장비의 어느 카드에도 없음**(2026-10-02 첫 실기, 20장 GAP-99: 송신 PC에 10.0.0.1이 없는데 3단계 "links ok" → 5단계가 "tsp 확인"(SND-005)으로 엉뚱한 곳을 가리킴) | 사전 점검 3단계(F17): 장비 heartbeat `links[].ip`에 계획 `nics[장비]` 주소가 있는지(`wifi`는 제외 — 시험 Wi-Fi 연결이 따로 봄) | 시작 거부(아무것도 안 켬) | ✖ "<장비> has no network card with <주소>" — Fix: 그 PC의 시험 카드 주소 확인(송신 PC면 통신사 역할이 10.0.0.1을 붙였는지, SND-023), 또는 계획의 `nics` 고치기 | 없음(시험 안 함) |
| NET-022 | **시험이 공유기를 안 지날 수 있음**(2026-10-02 첫 실기, 20장 GAP-99 ②, 사용자 결정 "1") — 계획에 시험 카드(`nics`)가 없고 Controller가 채울 수도 없음: 송신은 통신사 역할이 `ready`가 아니고 Controller가 닿은 카드가 무선, 수신은 Controller가 닿은 카드가 무선(집 Wi-Fi 등) | 사전 점검 1단계: 장비 `/v1/info` `reached_ip`의 카드(heartbeat `links`)가 유선인지, 송신 `/v1/wan` | **멈추지 않음** ⚠ + 보고서 `dut.through_router: false`·`not_through_router_why`, 보고서 화면 맨 위 "Not through the router under test". 판정이 PASS면 **INCOMPLETE**로(FAIL은 그대로) | ⚠ "<장비>: the test may not go through the router: <이유>" — Fix: 장비를 시험망 주소로 등록(수신은 공유기 LAN 대역, 송신은 공유기 WAN 쪽) 또는 계획에 `nics` | PASS 금지(INCOMPLETE) |
| NET-023 | **LAN 쪽 PC에서 WAN 쪽 송신 PC로 가는 길을 못 만듦**(2026-10-15, 07 6-1, 20장 GAP-158) | 시작 때 송신 주소로 가는 길이 시험 카드로 안 나가고, 그 카드에 공유기 게이트웨이가 없거나 `nmcli device modify`가 실패, 또는 시험 뒤 그 경로를 못 뺌 | 경고만, 시험은 계속(프라임·iperf3가 실패하면 그 단계가 이유를 말함) | "Cannot route to the sender <주소> on <카드>: <이유>" — 그 PC의 시험 카드가 공유기에 붙어 주소·게이트웨이를 받았는지 확인 | - |
| NET-024 | **시험이 바꾼 카드 설정을 되돌리지 못함**(2026-10-22, 사용자 "설정 원복이 안되면 실패야", 규칙 5) — throughput의 유선 카드 속도·이중(WAN·LAN)이나 Wi-Fi 연결 | 단계가 끝날 때 원복 결과(`ok`/`back`), 정지·노드 재시작 때 남은 카드를 되돌린 결과 | 단계 중이면 그 목록이 SAFETY로 멈춤(다음 카드·밴드로 안 감), 정지·재시작 때면 사건 ✖. 화면 장비 줄에 매 원복 "put back: <카드> ✓ <값>" / "✖ NOT put back" | ✖ "<카드> could not be put back as it was: <이유>" — 그 카드의 선을 뺐다 꽂고 Reset All | 그 시험 FAIL |
| NET-025 | **송신 PC에 시험이 쓰지 않는 Wi-Fi가 켜져 있음**(2026-10-22: ProBook의 집 인터넷 Wi-Fi(ath9k) 드라이버 리셋 폭주가 송신을 20초 붙잡아 빨강 2칸, 사용자 "팝업만 띄워 툴이나 너가 하지말고 사용자가 끄고 싶으면 끄게") | Start 때 송신 PC의 `links`에 시험 주소가 아닌 Wi-Fi가 주소를 갖고 있음, 또는 시험 중 SND-025가 그런 송신 PC에서 옴 | **경고만, 시험은 계속.** Action Required `human.pc.consider_sender_wifi_off` 팝업(한 시험에 한 번). **2026-12-12 사용자 "앱이 끄고 켜게해"(GAP-253)**: 송신 PC가 송출을 시작할 때 그 Wi-Fi를 스스로 내리고(Linux `ip link set down`, Windows `netsh … admin=disabled`) 마지막 채널이 멈출 때·안전 정지·Reset All·노드 재시작 때 다시 올림(자기가 내린 것만, 기록 파일 `spare-wifi.json`). Controller PC가 송신이면 건드리지 않음. 이 경고는 내리지 못했을 때(송신 PC가 보냄) 또는 시험 중 다시 켜졌을 때(SND-025)만. 다시 못 올리면 NET-024(손으로 올리는 명령) | ⚠ "<송신 PC> has Wi-Fi on: <카드> … Turning it off during the test is advised" | - |
| NET-026 | **무선으로 정한 PC가 유선으로 받음**(2026-11-06: 공유기를 다시 켠 직후 T460의 시험 Wi-Fi 카드에 아직 주소가 없어 그 시험은 케이블로 받았는데 아무 말이 없었음, 사용자 "경고 추가해") | Start 때 행이 Wireless인 PC의 시험 카드(`nics`)가 그 PC `links`에서 유선 카드 | **경고만, 시험은 계속** | ⚠ "<PC> is set to Wireless but receives on its cable <카드> (<주소>): its Wi-Fi card has no address on the test router" | - |

## 5. 수신 PC (RCV)
| 코드 | 상황 | 감지 | 처리 | 안내 | 판정 영향 |
|------|------|------|------|------|-----------|
| RCV-001 | 수신 버퍼를 원하는 크기로 못 잡음(OS 최대값 제한) | 적용값 확인 | Linux: 설치 시 sysctl, 그래도 부족하면 경고 | 적용값 표시 | 보고서 기록 |
| RCV-002 | 수신 장비 자체 드롭 발생 | OS 카운터 | 기록, 손실 분류 규칙 적용 | - | 보라 |
| RCV-003 | **재생기 비정상 종료** | 프로세스 감시 | 자동 재시작(최대 3회/시간), 재생 이상으로 기록. **계측은 계속**(별도 소켓) | 상태 창 🟡 | 패킷 정상이면 보라(수신단), 패킷 이상이면 빨강 |
| RCV-004 | 사용자가 재생 창을 닫음 | 재생기가 **부르지 않았는데 정상 종료(종료 코드 0)** — 창을 닫으면 VLC가 끝나는지는 실제 화면에서 확인(◐, 15장 3.4) | 다시 열기(RCV-003과 같은 재시작 한도·기록 `prs`) | "Player window was closed — opening it again (the player is part of the test)" | 재생 이상 기록 |
| RCV-005 | UHD HEVC 디코딩 불가·매우 느림 | 사전 점검(짧은 디코딩 시험) | 시작 차단 또는 경고 | 장비 사양 안내 | - |
| RCV-006 | 화면 잠금·절전·화면 꺼짐 | Agent Desktop이 2초마다 세션의 화면 보호기 상태(`org.freedesktop.ScreenSaver.GetActive`, 03 F20). **오류 응답은 "모름"**(GNOME은 이 호출에 NotSupported로 답함 — 그 오류 글을 "잠김"으로 읽어 UHD 시험 내내 잠김으로 나왔음, 2026-10-10 GAP-152) → GNOME 자체 `org.gnome.ScreenSaver.GetActive`로 다시 물음 | Desktop이 떠 있는 동안 늘 화면 꺼짐·잠금을 막음(`Inhibit`, Windows는 화면 켜 둠; 2026-12-05 GAP-225 — 전에는 재생 작업이 있을 때만이라 밤새 잠긴 PC에서 다음 시험이 잠금 화면 뒤에서 재생됨, 절전은 SYS-005). 그래도 잠기면 기록, 풀리면 `clears` | Problems ⚠ "Screen locked or blanked on <PC> — the player may not show" | 겹친 칸 노랑 "screen locked"(05 5.3 문제 구간, 그 수신기만) |
| RCV-007 | **Windows 자동 업데이트 재부팅 예정** | 사전 점검(업데이트 대기 상태) | 경고, 시험 기간 동안 재부팅 연기 설정 안내 | [How to pause updates] | - |
| RCV-008 | 디스크 부족(기록 중) | 노드가 자기 데이터 폴더 디스크를 1분마다 봄(시험 중) | 여유 1 GB 미만 경고(다시 늘면 해결 신호 `clears`), **200 MB 미만이면 노드가 스스로 안전 정지**(Controller가 없어도 자료 보호) + 오류 사건. Controller는 이 오류를 받으면 **시험 전체를 정상 종료 절차로 멈추고 보고서**(`verdict_reason` = `disk_low: <장비>`, F10 자동 중단). 구현 2026-09-25 | Problems ⚠/✖ "Disk almost full on <장비>" | 이후 회색, INCOMPLETE |
| RCV-009 | 파일 쓰기 실패 | 쓰기 예외 | 다른 파일로 재시도(`<run>_h<시>_r<n>.jsonl`, ⚠), 새 파일도 실패하면 그 수신기 FAULT + Controller가 시험 정지(`verdict_reason` = `file_write_failed: <장비>`) | Problems ⚠/✖ + 파일 경로·이유 | 그 뒤는 회색(자료 없음), INCOMPLETE |
| RCV-010 | **재생 켬(S-49 On) 수신인데 그 PC에 Agent Desktop이 없음**(로그인 안 됨·자동 로그인 꺼짐·Desktop 꺼짐) | 시작 때 노드가 5초 동안 Desktop 연결(`/v1/desktop/jobs` 부름)을 못 봄(03 F20 구현 규칙) | **시작 실패 → 되돌림**(재생이 시작 조건, RCV-019와 같음. 2026-09-26 사용자 결정 — 전에는 "계측은 진행"이라 RCV-019와 어긋났음, 20 GAP-65). 시험 중에 Desktop이 없어지면 RCV-020(계측은 계속) | Action Required `human.os.check_auto_login` "Log in on the receiver PC"(Desktop이 붙으면 자동 완료) + 재생 끔 안내 | 시작 안 함 |
| RCV-024 | **프라임을 보낼 수 없음**(재생기 흐름의 raw 소켓 권한 `CAP_NET_RAW` 없음, 보내기 오류) | 수신 시작 | 시작 실패 | "Cannot send the prime for the player" + 서비스 권한·재생 끔 안내 | 시작 안 함 |
| RCV-023 | **무선 수신 PC가 시험 Wi-Fi에 연결되지 않음**(S-51 비었고 연결 없음, SSID 없음, 비밀번호 틀림, **공유기가 연결 요청에 답하지 않음(MAC 허용 목록·접속 수 제한 등, Open이면 비밀번호 안내 없음)**, **공유기 보안이 S-51과 다름**, NetworkManager 권한 없음, 30초 안에 IP 없음, Wi-Fi NIC 없음, 이 OS는 아직 안 됨 — 이유별 문구는 03 F17 "무선 수신 PC", GAP-101) | F17 3단계 `GET /v1/wifi`·`POST /v1/wifi/join` 결과 | 시작 차단 | Action Required `human.wifi.enter_password`: "Connect <PC> to Wi-Fi \"<SSID>\"" 또는 S-51 입력 안내 | 시작 안 함 |
| RCV-011 | (쓰지 않음 — NET-015 하나로, 2026-09-26 GAP-68) 무선 수신 PC의 Wi-Fi 끊김·재연결 | - | - | - | **규칙대로**(AP가 끊은 것은 DUT 결함일 수 있음, 사용자 결정), 사건·신호 기록 |
| RCV-012 | 분석기 CPU가 목표 초과 | 1초 CPU 기록 | 경고 | - | 노랑 |
| RCV-013 | 시험 PC에서 ZeroLoss가 띄우지 않은 캡처·분석 프로그램 실행(Wireshark 등) | 1분마다 프로세스 감지 | 기록, 그 구간 표시 | "External capture tool running — it can load this PC" | 노랑(자체 드롭이 늘면 보라) |
| RCV-014 | ZeroLoss 관리 캡처의 캡처 드롭·디스크 부족 | 캡처 통계·디스크 감시 | 캡처만 중지하고 시험은 계속, 기록 | "Packet capture incomplete" | 판정 영향 없음(캡처 불완전 표시) |
| RCV-015 | **PC 수신 시험: 수신 PC 성능 부족 의심** (하드웨어 해독 미지원, 10초 해독 시험이 실시간 1.5배 미만, CPU 여유 부족) | 시작 전 성능 점검(05 4.2-1) | ⚠ + 추천 설정 선택(재생 끄기·작은 창·HD — 이미 HD면 HD는 빼고, 2026-10-04 GAP-113), 시작은 막지 않음. CPU 여유는 점검마다 새로 읽음(05 4.2-1) | "Receiver PC may be too slow for UHD playback" + [Use recommended] | - (선택 기록) |
| RCV-016 | PC 수신 시험 중 CPU 포화(90% 이상 10초 넘게) | 1초 CPU 기록 | 분석기 우선순위를 재생기보다 올림, 기록 | Problems ⚠ "Receiver PC CPU busy — measurement protected" | 그 구간 재생 이상은 보라(수신단 원인), 손실이 생기면 원인 규칙대로 |
| RCV-017 | **수신 소켓 열기·그룹 가입 실패**(주소 형식 오류, NIC 없음·꺼짐, 권한) | 소켓 오류 | 이미 연 것 닫고 시작 실패(되돌림) | "Cannot join <그룹> on <NIC>" + OS 오류 | 시작 실패(판정 없음) |
| RCV-018 | **수신·계측 스레드 비정상 종료**(내부 결함) | 스레드 예외 | 그때까지 자료 저장·파일 마감 후 FAULT, 기록(개발 결함으로 보고) | Problems 🔴 "Receiver stopped unexpectedly" | 이후 회색, INCOMPLETE |
| RCV-019 | **PC 재생기가 켜지지 않음·첫 화면 없음**(실행 실패, 창 없음, 10초 안에 첫 프레임 표시 없음) — 분석기는 값을 계속 올려서 겉보기엔 정상처럼 보였던 실제 사례(이전 버전, 2026-09-24 사용자) | 재생기 **자체 보고**(표시 프레임 수·재생 위치)가 시작 후 10초 안에 늘지 않음. 프로세스가 살아 있는지만 보면 안 됨 | 시험 시작 단계면 **시작 실패 → 되돌림**(재생 켬 시험은 재생이 시작 조건). 시험 중이면 RCV-020 | Problems ✖ "Player did not start on <장비>" + [Retry] | 시작 실패 = 시험 안 함 |
| RCV-020 | **PC 재생기가 재생하지 않음**(프로세스는 있으나 프레임이 늘지 않음·창 사라짐·멈춤) — 분석기는 계속 값을 보냄 | 재생기 자체 보고의 표시 프레임 수가 멈춤(멈춤 기준은 iptv 3장 재생 이상 감지 값) | 재생기 종료 확인 후 재시작(RCV-003과 같은 한도), 재생 없는 시간 기록. **패킷이 안 들어오는 동안(노드가 알림, 02 2-12 `flowing`)은 프레임이 안 늘어도 재시작하지 않고, 그동안의 재시작은 한도에 세지 않는다. 한도로 멈춘 재생기는 패킷이 돌아오면 다시 켠다**(2026-10-24 GAP-181: 공유기를 껐다 켠 뒤 영상은 돌아왔는데 재생기는 "3회 — 멈춤"으로 남음). **장비 줄은 ▶ Playing을 끄고 "Not playing"**. **Agent Desktop 자체가 꺼졌으면**(노드와 안 붙음) 재생기를 다시 켤 수 없으므로 "Agent Desktop is not running"이라 쓰고 다시 켜라고 안내(로그인 때만 저절로 켜짐), Desktop이 다시 붙어 재생하면 RCV-020을 닫는다(2026-12-04 GAP-221) | Problems 🟡/✖ + 상태 창 | 패킷 정상이면 보라(수신단), 보고서 재생 항목에 "재생 없음 hh:mm" — 재생 항목은 OK가 될 수 없음 |
| RCV-022 | **들어오는 형식이 설정(S-10)과 다름**(RTP로 설정했는데 MPEG-TS/UDP가 옴, 또는 반대) | 첫 바이트 0x47 판별(05 2.2, TS 102 034 7.1.3) | 판정은 설정대로(RTP로 설정했으면 그 패킷은 이 채널로 세지 않음 → 안정화 실패로 시작 안 됨), 한 번 알림 | Problems ⚠ "Stream is MPEG-TS over UDP, but Transport (S-10) is RTP" + Fix "Set the sender to RTP, or change S-10" | - |
| RCV-021 | **증거 캡처가 재생·계측에 영향**(캡처를 켠 뒤 재생기 프레임 드롭 증가 또는 분석기 자체 드롭 발생) | 1초 프레임 드롭·자체 드롭 감시(F23 품질 보호 장치) | 캡처 빈도 절반 → 계속되면 순환 버퍼 끔, 기록 | Problems ⚠ "Evidence capture reduced to protect playback" | 없음(자체 드롭은 원래대로 보라) |

## 6. 태블릿 (TAB)
| 코드 | 상황 | 감지 | 처리 | 안내 | 판정 영향 |
|------|------|------|------|------|-----------|
| TAB-001 | USB 분리 | adb 장치 사라짐 | 앱은 계속 계측·저장, 재연결 시 자료 회수. F11 정책 적용 | "Tablet-2 USB disconnected" | 제어 끊긴 동안 회색(자료 회수되면 채움) |
| TAB-002 | adb 서버 재시작·다른 버전 adb | adb 오류 | ZeroLoss adb로 재연결, 충돌 프로그램 표시 | - | - |
| TAB-003 | 앱이 OS에 의해 종료 | heartbeat 없음, 프로세스 없음 | adb로 앱 재시작, 기록 | - | 끊긴 구간 회색, 재생 이상 기록 |
| TAB-004 | 앱 비정상 종료(crash) | 위와 같음 + 오류 로그 | 재시작 + 오류 로그 회수 | - | 회색 |
| TAB-005 | Wi-Fi 끊김·다른 SSID로 연결 | 앱 Wi-Fi 상태 | 기록, 원래 SSID 재연결 대기. 시작 때 어느 Wi-Fi에도 안 붙어 있고 시험 Wi-Fi가 없으면(그대로 둠) 경고 "not connected to any Wi-Fi … connect it on the tablet, or set the Test Wi-Fi"(2026-12-10 GAP-240) — 그 전에 **지난 시험에서 지킨 망**(TAB-019, 노드의 `data/tablet/wifi-last.json`)이 태블릿에 저장돼 있으면 설정 → Wi-Fi 목록에서 그 줄을 **한 번 누름**(2026-12-11 사용자 "다 해", GAP-242: Android가 인터넷 없는 시험망을 "Sign-in is required"로 영구 비활성 표시해 Wi-Fi를 껐다 켜도 안 돌아옴, `cmd wifi`에는 다시 켜는 명령이 없음). 태블릿이 아는 비밀번호로 붙고, 아무것도 입력하지 않음 — 비밀번호를 물으면 닫고 그 까닭을 경고에 붙임. 앱이 재생을 시작하기 전(시작 때)만, 끝나면 홈 화면. 붙으면 info "joined … again, the network of its last test" | SSID 표시 | 회색 |
| TAB-006 | Wi-Fi IP 변경(DHCP 갱신) | 앱 네트워크 이벤트 | 소켓 재가입 | - | 기록 |
| TAB-007 | **배터리 부족·과열(성능 제한)** | 배터리 잔량·온도 1분 기록 | 경고(충전 연결 권장), 과열 시 기록 | 온도·잔량 표시 | 노랑 |
| TAB-008 | 시스템 팝업이 앱을 가림(업데이트 알림 등) | 앱 전경 상태 | 기록, 앱 다시 앞으로 | - | 재생 이상이면 보라 |
| TAB-009 | 화면 회전·창 크기 변경 | 구성 변경 이벤트 | 재생·계측 유지(재생기 재생성 금지) | - | - |
| TAB-010 | 태블릿 재부팅 | adb 재연결 + 부팅 시각 | 이전 시험 자동 재개 안 함, 기록 | - | 회색 |
| TAB-011 | 저장 공간 부족 | 여유 공간 감시 | 경고 → 안전 정지 | - | INCOMPLETE |
| TAB-012 | 영상 외 Wi-Fi 트래픽 많음 | 앱별 트래픽 통계 | 기록 | 원인 앱 이름 | 노랑 |
| TAB-013 | MulticastLock·Wi-Fi Lock 풀림 | 앱 상태 점검 | 다시 획득, 기록 | - | 노랑 |
| TAB-014 | 태블릿 Wi-Fi 자동 연결 실패 (비밀번호 틀림, SSID 없음, Android 10 이하, 기기 정책이 막음) | adb 결과 + 30초 뒤 SSID·IP 확인 | 해당 태블릿 시작 차단, 다른 태블릿은 계속 가능 | Action Required(F22): "Connect Tablet-2 to Wi-Fi \"<SSID>\"" + 원인. 연결되면 자동 감지해 닫힘 | - |
| TAB-015 | **태블릿 재생기가 켜지지 않음·첫 화면 없음**(앱 서비스는 계측·보고 중) — 실제 사례(이전 버전) | 앱 재생기(Media3) **자체 보고**의 표시 프레임 수가 시작 후 10초 안에 늘지 않음 | 시작 단계면 시작 실패 → 되돌림, 시험 중이면 TAB-016 | Problems ✖ "Player did not start on <태블릿>" | 시작 실패 = 시험 안 함 |
| TAB-016 | **태블릿 재생기가 재생하지 않음**(화면 꺼짐·재생 화면이 가려짐·재생기 멈춤) — 계측은 계속 | 표시 프레임 수 멈춤(iptv 3장 기준), 앱 전경 상태 | 재생기 재시작, 재생 없는 시간 기록, 장비 줄 "Not playing" | Problems 🟡/✖ | RCV-020과 같음 |
| TAB-017 | 태블릿 조작 실패(앱 설치·시작·정지, adb forward) — 2026-10-23 | adb 결과(adb가 한 말 그대로) | 그 태블릿만 멈춤, 다른 태블릿·시험 장비는 그대로. 장비 줄에 이유와 할 일 | adb의 말 + 할 일(USB 디버깅 허용, 케이블 다시 꽂기, Update PCs) | - |
| TAB-018 | **태블릿이 정해진 시간마다 스스로 Wi-Fi를 스캔함** — 2026-10-24 실측: 삼성 Context Engine(`com.samsung.android.mcfds`)이 1,800초마다 스캔, 그동안 라디오가 채널을 떠나 S11 0.6초·S10 2초 손실(공유기·PC는 정상) | 시작 때 그 앱이 켜져 있음 | 시험 동안만 adb로 끔(`pm disable-user`), 시험 끝·Reset All·노드 재시작 때 다시 켬(`pm enable`, 무엇을 껐는지 PC에 기록 `data/tablet/scans-paused.json`). 끄지 못하면 경고만 하고 시험은 계속(사용자 결정 2026-10-24 "시험 중에만 끄고 끝나면 복구") | "timer Wi-Fi scan paused for the test" / 못 끄거나 못 되돌리면 경고 | 끄지 못한 태블릿은 30분마다 몇 초 손실 가능 |
| TAB-019 | **태블릿이 시험 중 정해진 Wi-Fi를 스스로 떠남** — 2026-10-31 사용자 "설정에서 내가 일부러 IPTV로 설정 바꿨으면 그대로 테스트동안 유지하도록 adb로 고쳐": TV 전용 SSID는 인터넷이 없고 게이트웨이가 응답하지 않을 수 있어 Android가 그 망을 끊고(ipreach disconnect) 다른 저장된 망으로 옮김 | 시작 때 `cmd wifi get-ipreach-disconnect`, 시험 중 10초마다 `cmd wifi status`의 SSID | 시험 동안만 `set-ipreach-disconnect disabled`(Android 17은 상태를 true/false로 말함)와 `set-network-selection-config enabled enabled -a 2`(붙어 있는 동안 다른 저장된 망으로 옮기지 않음; 읽는 명령이 없어 끝나면 `-a 0` = Android 기본으로) — 무엇을 바꿨는지 PC에 먼저 기록 `data/tablet/wifi-held.json`, 시험 끝·Reset All·노드 재시작 때 되돌림. 지킬 망 = 고른 Wi-Fi, 없으면("Wi-Fi: keep") 시작 때 붙어 있던 망. 떠나면 한 번 알리고 **직접 다시 붙임**(receiverPC 2026-10-31: Android가 TV SSID를 "인터넷 없음, 영구 비활성"으로 표시해 스스로는 돌아오지 않음; `connect-network … -r none`이 그 표시를 풂): ZeroLoss가 붙인 망, 또는 암호 없는(Open) 저장 망. 암호 있는 망을 사람이 붙였으면 비밀번호를 모르니 태블릿에서 직접 되돌리라고 안내. 다른 저장 망·암호 망은 건드리지 않고 지우지도 않음 | "kept on Wi-Fi <SSID> for the test" / "left Wi-Fi <SSID>, now on <다른 망>" / "back on Wi-Fi <SSID>" | 떠난 동안은 그 태블릿의 손실·끊김으로 기록됨 |
| TAB-020 | **태블릿이 무작위 MAC으로 Wi-Fi에 붙어 있음** — 2026-11-05 사용자 "앱이 알아서 tablet MAC으로 바꿔라, 매번 고치기 귀찮아": 사람이 태블릿에서 직접 붙인 망은 Android가 무작위 MAC을 씀. 등록된 MAC에만 영상을 주는 공유기에서는 그 태블릿이 아무것도 못 받음(T460은 받음) | 시작 때 `/sys/class/net/wlan0/address`와 공장 MAC(`dumpsys wifi` wifi_sta_factory_mac_address) 비교 | 고른 망이면 이미 붙어 있어도 `connect-network … -r none`으로 자기 MAC으로 다시 붙임. "Wi-Fi: keep"이고 암호 없는(Open) 망이면 같은 방법으로 다시 붙임. 암호 있는 망은 비밀번호를 모르니 한 번 알림: 태블릿 줄에서 그 망을 한 번 고르고 비밀번호를 넣으면(이 PC에 암호화 저장) 그다음부터 늘 자기 MAC으로 붙음 | "joined Wi-Fi <SSID> again with its own MAC" / "on Wi-Fi <SSID> with a random MAC, not its own" | 시험은 계속(영상이 오면 측정) |

## 7. Controller (CTL)
| 코드 | 상황 | 감지 | 처리 | 안내 | 판정 영향 |
|------|------|------|------|------|-----------|
| CTL-001 | Controller를 두 개 실행 | 잠금 파일 | 두 번째 실행 거부, 기존 창 앞으로 | - | - |
| CTL-002 | 시험 중 사용자가 Controller 창을 닫음 | 닫기 이벤트 | **화면만 닫힌다. 시험은 서비스에서 계속**(12-architecture 1-0). 처음 닫을 때 한 번 알림 | "The test keeps running in the background. Reopen ZeroLoss to see it." | 영향 없음 |
| CTL-003 | (구현 2026-09-25: `controller/run.py` `recover_unfinished`, 서비스 시작 때 백그라운드) Controller **노드 서비스** 비정상 종료(블루스크린·강제 재부팅 포함) | 다음 실행 시 run-state | **먼저 run-state의 장비에 연결해 남은 시험·송출 정지 + 자료 회수**, 그다음 복구 보고서(F10). 서비스는 OS가 자동 재시작 | - | INCOMPLETE |
| CTL-004 | Controller PC 절전·Windows 업데이트 재부팅 | 사전 점검 + 절전 방지 | SYS-005와 같은 방법으로 시험 중 자동 막기, 끝나면 원복 | - | - |
| CTL-005 | 화면(UI) 멈춤 위험(큰 작업) | - | 설계 규칙: 무거운 작업은 UI 밖에서 | - | - |
| CTL-006 | 결과 웹 포트 10993 사용 중 | 포트 열기 실패 | 웹 조회만 비활성, 시험은 가능. **30초마다 다시 열어 보고 열리면 해제(2026-10-09 GAP-133)** | 사용 중 프로그램 표시 | - |
| CTL-007 | 보고서 생성 실패 | 예외 | 원자료 보존, [Retry report] | - | 자료는 유지 |
| CTL-008 | **주인 없는 시험**: Controller가 없는데 Agent가 계속 송출·수신 | Agent: Controller 요청 10초 없음 또는 처음 보는 Controller boot_id | 스스로 안전 정지(F11). **단 Controller가 준 유지 시간 동안은 계속(2026-10-09 GAP-130, 사용자 "이어받기", S-56 기본):** 시험 중 Controller는 매 heartbeat에 `hold_s`(예정 끝까지 남은 시간 + 10분)를 실어 보내고, 노드는 Controller가 조용해도 그때까지 송출·측정을 계속(5분 요약은 노드에 쌓임). 유지 시간이 지나면 지금처럼 10초 규칙으로 정지 — Controller가 돌아오지 않아도 송출이 끝없이 가지 않음. Controller는 자기 1초 반복이 5초 넘게 멈췄던 것(잠듦)을 알아채면 그동안의 장비 침묵을 세지 않고 60초 동안 응답을 기다린 뒤 같은 시험을 이어받고, 쌓인 요약을 순서 번호로 가져옴. S-56 `Stop after 10 s`면 예전과 같음. 추가 수동 수단: ① Agent 상태 창(F20) [Stop] ② 그 PC에서 `zeroloss agent stop` ③ 아무 PC에서 `zeroloss stop --all --yes`(Deployer 10991로 전체 정지) ④ 최후: Agent 서비스 중지. Deployer가 Agent 멈춤도 감시 **Controller 쪽(2026-10-02 첫 실기, 20장 GAP-100):** 시험 중 그 장비 heartbeat `state`가 `IDLE`이면(노드가 스스로 안전 정지함 — 예: 다른 Controller의 요청을 "Controller restarted"로 봄) 장비 끊김처럼 안전 정지하고 회차는 INCOMPLETE(남은 시간을 PASS로 두지 않음) | 상태 창 "No controller — stopped safely" | INCOMPLETE |
| CTL-009 | Controller 화면 앱 비정상 종료·응답 없음 | 서비스와의 연결 끊김 / 화면 멈춤 감시 | 시험은 영향 없음. 화면 앱 자동 재시작, 다시 붙어 현재 상태 표시 | 다시 켜진 화면에 "Display restarted — test not affected" | 영향 없음 |
| CTL-010 | **시험 진행 루프 비정상 종료**(내부 결함) — 2026-11-21 검토: 한 바퀴 안의 예상 못 한 오류(노드의 이상한 자료, Controller 디스크 꽉 참으로 보고서 쓰기 실패 등)로 루프 스레드가 끝나고 시험이 영원히 RUNNING(계획 시간에 안 끝남, 보고서 없음, 각 PC는 자기 감시로 멈춤) | 루프 스레드 예외 | 알리고 장비 끊김과 같이 안전 정지: 그때까지 자료로 보고서(INCOMPLETE), 기록(개발 결함으로 보고) | Problems 🔴 "The test loop stopped unexpectedly" | INCOMPLETE |

## 7-1. PC·태블릿 공통 자원 (SYS)
| 코드 | 상황 | 감지 | 처리 | 안내 | 판정 영향 |
|------|------|------|------|------|-----------|
| SYS-001 | **메모리 부족** | 1분마다 여유 메모리 확인: 여유 15% 미만 경고, 5% 미만 위험 | 경고: 팝업 + 상태창 🟡 / 위험: 안전 정지(자료 먼저 저장) | 장비 이름, 여유 메모리, 메모리를 많이 쓰는 프로그램 상위 3개 | 경고 구간 노랑, 정지 시 INCOMPLETE |
| SYS-002 | **ZeroLoss 자체 메모리가 계속 늘어남**(100시간 동안 새는 경우) | 프로세스 메모리 1분 기록, 시작 대비 증가 추세 | 경고 + 기록(개발 결함으로 보고) | "ZeroLoss memory keeps growing" | 노랑 |
| SYS-003 | CPU 과부하(장비 전체) | 1초 CPU 기록, 10초 이상 90% 초과(시험 중만) | 경고, 90% 아래로 내려오면 풀림(`clears`) | 상위 프로그램 셋과 CPU % 표시 | 겹친 칸 노랑 "PC busy"(05 5.3 문제 구간: 송신 PC면 모든 수신기, 수신 PC면 그 수신기, 2026-09-26) |
| SYS-004 | 시작 전 자원 부족 | 사전 점검 F17 4단계: 장비마다 heartbeat 빈 메모리 %(디스크는 RCV-008, CPU·해독은 RCV-015가 봄) | 빈 메모리 **10% 미만 ⚠, 5% 미만 시작 차단**(2026-09-26 사용자 결정) | "Low memory on <장비>: n% free" + 닫을 프로그램 안내 | - |
| SYS-005 | **Agent·Controller PC 절전·OS 자동 업데이트 재부팅** (Windows Update, Linux unattended-upgrades·자동 재부팅, 화면 절전·suspend) | 사전 점검에서 절전·자동 재부팅 설정 확인 + 시험 중 OS 이벤트 | 시험 기간 동안 **자동으로 막고 끝나면 원복**(00-vision 표): Windows는 업데이트 일시 중지(시험 시간 + 여유, 방법은 P1 확인 ?)와 절전 막기(실행 상태 요청), Linux는 `systemd-inhibit` + unattended-upgrades 자동 재부팅 끄기. 막을 수 없으면 사전 점검 ⚠. **Linux 구현(2026-09-26 사용자 결정, 20 GAP-66):** ① 절전: 노드가 시험 동안(노드 상태 STARTING~STOPPING) `systemd-inhibit --what=sleep:idle --mode=block`을 process_runner로 띄워 두고 IDLE이면 끔(polkit 규칙이 계정 `zeroloss`에 login1 inhibit 두 가지 허용). 노드가 켜질 때 한 번 시험해 heartbeat `power.sleep_guard`로 알림 → F17 4단계 ⚠ ② 자동 업데이트: root인 Deployer가 1초 감시에서 노드가 시험 중이면 `/etc/apt/apt.conf.d/99zeroloss-test-hold`(자동 재부팅 끔 + 자동 업그레이드 멈춤)를 두고, 시험이 끝나면(IDLE 5초) 지움. Deployer 시작·패키지 제거 때 남은 것도 지움. health `updates_held` ③ **설치 때 절전 자체를 끔(2026-10-03 사용자 결정, GAP-107):** 노드 패키지가 sleep·suspend·hibernate·hybrid-sleep 대상을 mask(06 4.3) — inhibitor가 거부돼도(실측: ProBook "Failed to inhibit: Access denied") 잠들지 않음. 노드는 inhibitor가 안 될 때 절전 대상이 모두 mask인지 보고 그러면 `power.sleep_guard` = `off`(02 5) — F17 4단계 ⚠ 없음, 시험 중 inhibitor를 띄우지 않음(SYS-005 사건 없음) ④ **Controller PC(Windows, 2026-10-04 GAP-116):** 100시간 시험 중 Controller 노트북이 잠들어 10초 뒤 모든 PC가 안전 정지(CTL-008) — Controller 서비스는 시험(IDLE이 아닌 동안)·상시 방송 중 `SetThreadExecutionState(ES_CONTINUOUS \| ES_SYSTEM_REQUIRED \| ES_DISPLAY_REQUIRED)`를 잡는 스레드를 두고 끝나면 놓는다 — **화면도 켜 둔다(2026-10-09 GAP-128, 사용자 "동작 중엔 컨트롤러 컴퓨터가 화면이 꺼지거나 하면 안될거같은데"):** 이 Controller 노트북은 Modern Standby("대기 모드 S0 저전원 유휴", 화면·절전 30분)라 화면이 꺼지는 것이 대기로 들어가는 계기. 덮개 닫기·전원 버튼은 사람의 선택이라 막지 않는다 ⑤ **Windows 송신·수신 PC 업데이트 일시 중지(2026-11-28, 20 GAP-198):** LocalSystem인 Deployer가 1초 감시에서 노드가 시험 중이면 설정 앱의 "업데이트 일시 중지"와 같은 값(`HKLM\SOFTWARE\Microsoft\WindowsUpdate\UX\Settings`의 `Pause…StartTime`·`Pause…ExpiryTime`/`EndTime`, 210시간 한도)을 쓰고 IDLE 5초 뒤 지운다. 표시 파일(`<데이터>/deployer/windows-update-paused`)로 이 Deployer가 건 것만 풀고, 사람이 건 일시 중지(만료가 앞으로)·시험 중 사람이 바꾼 값은 그대로 둔다. 레지스트리가 거부하면 Deployer 로그 ZL-SYS-005, health `updates_held` false ⑥ **OS의 매일 작업 미루기(2026-12-18 사용자 결정 "미루게", 20 GAP-275):** 자정에 Ubuntu 타이머(logrotate가 cups 재시작, dpkg-db-backup 등)가 돌아 송신 PC 세 채널이 함께 6~8 ms 늦음 — root인 Deployer가 시험 중이면 정해 둔 시스템 타이머(logrotate·dpkg-db-backup·man-db·anacron·apt-daily·apt-daily-upgrade·fstrim·e2scrub_all·motd-news·update-notifier·fwupd-refresh·plocate-updatedb·sysstat-summary·systemd-tmpfiles-clean) 가운데 켜져 있는 것만 `systemctl stop`, **IDLE 5분 뒤** 같은 것만 `systemctl start`(대부분 Persistent라 놓친 작업은 다시 켠 직후 1분 안쪽에 돈다 — 2026-12-18 senderPC 실측 motd-news 49초 뒤. 5분을 기다리므로 바로 이어 시작한 시험은 그 작업을 만나지 않음. 자동 업데이트는 그대로 IDLE 5초 뒤 원복). 멈춘 목록은 표시 파일 `<데이터>/deployer/timers-held` — Deployer 재시작·정전 뒤 다음 시작 때 되돌림. 사람이 꺼 둔 타이머는 건드리지 않음. 거부되면 Deployer 로그 ZL-SYS-005 ⑦ **사용자 세션 타이머(GAP-278, 2026-12-18 사용자 "사용자 타이머도 미루기"):** R20261218-173832 18:00:35 사용자 세션의 snap firmware-notifier 타이머가 돌 때 세 송출이 함께 4~7 ms 늦음 — Deployer(root)는 사용자 세션 타이머(`systemctl --user`)에 닿지 않으므로 그 세션의 Agent Desktop이 시험 동안 켜진 사용자 타이머를 멈추고(`user-timers-held`에 적음) 시험이 끝나고 5분 뒤 같은 것만 다시 켠다. 충돌로 남은 표식은 다음 시작 때, Desktop을 끌 때는 바로 되돌림. desktop.log에 "user timers held for the test"/"back on" | "Could not pause updates on Sender PC" + [How to fix] | 발생 시 그 장비 구간 회색, 재부팅이면 INCOMPLETE |
| SYS-006 | **외부 프로그램이 멈추지 않음**(정상 멈춤 제한 시간 넘김 → 강제 종료 후에도 남음) | 멈춤 확인(프로세스 그룹 전체가 사라졌는지) | 정상 멈춤 → 제한 시간(기본 15초) 후 강제 종료 → 5초 안에 확인. 그래도 남으면 FAULT, 새 시작 거부 | Problems 🔴 "<도구> did not stop" + 사람 할 일(F22, PC 재시작) | 이미 끝난 측정에는 영향 없음 |
| SYS-007 | **재시작 후 이전 실행이 남긴 프로세스 발견**(Agent·Controller가 죽었을 때 손자 프로세스 등) | 노드 시작 때 `<데이터>/procs`의 실행 기록(이름·PID·실행 토큰)과 대조, 토큰이 같은 프로세스만(PID 재사용은 토큰으로 구분, 12 4-3) | ZeroLoss가 띄운 것만 종료, 기록 | Problems ⚠ "Leftover <도구> process stopped" | - |
| SYS-008 | **ZeroLoss 내부 결함**: 사건 구독자(로그 기록·화면 전달 등)가 예외를 냄 | 사건 흐름의 구독자 호출 예외 | 다른 구독자는 계속 받음, 이 사건 자체를 기록(개발 결함으로 보고) | Problems ⚠ "Internal error — please send logs" | - |
| SYS-009 | **노드 서비스 멈춤**(살아 있지만 `/v1/health` 응답 없음, 역할 무관) | 같은 PC의 Deployer가 1초마다 확인, 10초 동안 답 없음(02 15장). **켜진(다시 켜진) 뒤 아직 한 번도 답하지 않은 노드는 켜지는 중으로 보고 90초까지 기다림**(2026-12-03 receiverPC: T460 부팅 때 노드가 답하기까지 13~14초, Deployer가 12초에 죽임 — 11-26에도. 느린 PC면 죽이고 다시 켜기를 끝없이 반복할 수 있었음, 20장 GAP-212) | Deployer가 노드 서비스를 강제로 다시 시작(자식 프로세스 함께 종료, 12 4-3), 횟수 기록. 다시 켜진 노드는 이전 시험을 이어 하지 않음. 시험 중이었다면 Controller는 장애 정책(F11) | 다시 켜진 노드가 첫 사건으로 알림 → Problems ⚠ "<장비> service was not answering and was restarted" | 송신 PC면 SND-018(보라/회색) |
| SYS-010 | **결과 저장 공간 부족 안내**("Storage low", F15) — 어느 PC든 데이터 폴더 디스크 여유가 **20% 또는 50 GB 미만** | Controller가 1분마다 자기 노드와 등록된 장비의 `GET /v1/disk`(02 4)를 봄. 닿지 않는 장비는 건너뜀(연결 문제는 DSC-014가 맡음) | 장비마다 ⚠ 한 번(안내 단계, 시험 영향 없음), 여유가 다시 기준 이상이면 해결 신호(`clears`). 자동으로 지우지 않음(F15). 시험 중 기록이 위험한 수준은 RCV-008 | Problems ⚠ "Storage low on <장비>: n GB free (p%)" + 메인 위쪽 [Storage] 버튼 글자가 `⚠ Storage low`, Fix = [Storage]에서 지난 회차·원자료 지우기 | 없음 |
| SYS-011 | **설정 파일이 깨져 읽을 수 없음**(전원 차단·디스크 오류. 2026-10-08 GAP-117: `devices.json`이 깨지면 Controller 서비스가 아예 켜지지 않고 창은 "Reconnecting…"에 머묾) | 시작 때 JSON 읽기·항목 해석 실패 | 그 파일을 `<이름>.unreadable-<UTC>`로 옆에 두고 **그 파일 없이 시작**(장비 목록은 빈 목록). 형식 번호가 새 것인 경우는 INS-025(시작을 막음) | "A settings file could not be read" + 다시 추가하는 법(Find devices·`zeroloss discover`) | - |
| SYS-012 | **시험 중 PC 시계 자동 동기(NTP)를 멈추지 못함 / 끝나고 다시 켜지 못함**(2026-10-22: 100시간 시험의 노랑 8칸이 수신 PC의 NTP 시계 보정(slew)이 지연 변동으로 보인 것, 사용자 "다른 pc들로 새 환경에서 테스트할때도 문제가 나오지 않도록") | 노드가 시험에 들 때 `timedatectl set-ntp false`(켜져 있던 때만, `time-sync-held.json`에 적어 둠), 끝날 때·Reset All·노드 시작(크래시 뒤) `set-ntp true`. polkit `org.freedesktop.timedate1.set-ntp`(06 4.3). Windows는 관리자 권한이라 바꾸지 않고 상태만(heartbeat `power.time_sync`) | 못 멈추면 ⚠ 경고만, 시험은 계속(지연 변동 판정은 10초 창이라 느린 보정은 이미 빠짐, 05). 못 켜면 ✖ | ⚠ "Could not hold this PC's time sync during the test" — **손으로:** 시험 전 `sudo timedatectl set-ntp false`, 끝나고 `sudo timedatectl set-ntp true` / ✖ "…not turned back on" — `sudo timedatectl set-ntp true` | - |

## 8. 시험 진행 (RUN)
| 코드 | 상황 | 감지 | 처리 | 판정 영향 |
|------|------|------|------|-----------|
| RUN-001 | **RTP 타임스탬프 되돌아감**(32비트, 90 kHz → 약 13.25시간마다) | 값 역행 | 되돌아감 처리 후 Jitter 계산 | - |
| RUN-002 | RTP 순번 되돌아감(16비트) | 순번 | 확장 순번(RFC 3550 A.1) | - |
| RUN-003 | **PCR 되돌아감**(33비트, 약 26.5시간마다) | 값 역행 | 되돌아감 처리, 오류로 세지 않음 | - |
| RUN-004 | 누적 카운터 크기 | - | 64비트 사용(0.3-8) | - |
| RUN-005 | 날짜가 바뀜·시험이 여러 날 | - | UTC 저장, 경과 시간으로 5분 칸 구분 | - |
| RUN-006 | 10초처럼 짧은 시험(5분 칸 1개 미만) | 계획 시간 | 부분 칸 1개로 처리, 최소 패킷 기준 적용 | 기준 미달이면 FAIL |
| RUN-007 | 시험 중 설정 변경 시도 | UI | 시험 중 설정 잠금(채널 전환·Snapshot 제외) | - |
| RUN-008 | 계획 시간 도달과 Stop이 동시에 | 상태 전이 | 먼저 처리된 쪽 하나만, 나머지는 무시 | - |
| RUN-009 | 안정화 구간(warm-up) 시간 초과 | 가입 후 15초 안에 안정 조건 미충족 | 시작 실패 처리, 원인 단계 표시(첫 패킷 없음 / PAT 없음 / 손실 계속 / 화면 안 나옴) | 시작 실패(판정 없음) |
| RUN-010 | 시작 직후 정상 현상(첫 순번이 0 아님, 첫 CC, PAT 대기, 초기 Jitter) | 안정화 구간 안 | 오류로 세지 않음, Start-up 기록에만 | 영향 없음 |
| RUN-011 | 종료 중 송출 정지로 생긴 끊김 | 종료 절차 중 | 수신 마감 후 송출 정지 순서로 예방. 마감 뒤 값은 버림 | 영향 없음 |
| RUN-012 | **지금 상태에서 받을 수 없는 명령**(예: STOPPING 중 Start, IDLE에서 Stop) | 상태 흐름 검사 | 실행하지 않고 거부(상태 바뀌지 않음), 현재 상태를 응답 | 영향 없음 |
| RUN-013 | **이 빌드에 아직 없는 기능을 요청**(예: P2 빌드에서 태블릿 시험, 채널 자동 전환) | 계획 검사 | 시작 거부(종료 코드 3) | "<기능> is not available in build <빌드>" | - |
| RUN-014 | **계획 파일 값이 허용 범위 밖**(16-settings) 또는 채널 그룹 MAC 겹침·예약 MAC 겹침(05 3.3) | 계획 검사 | 시작 거부(종료 코드 6), 어느 값인지 표시 | "<설정> must be <허용 값>" | - |

## 9. 보고서·파일 (RPT)
| 코드 | 상황 | 감지 | 처리 | 안내 |
|------|------|------|------|------|
| RPT-001 | 사용자가 고른 보고서 위치가 OneDrive·네트워크 드라이브이거나 **서비스가 쓸 수 없음** | 경로·권한 확인 | 기본 로컬 폴더(`C:\ZeroLoss\Reports`) 사용 권장, 선택하게 함 | 대용량 동기화 경고 |
| RPT-002 | **사용자 이름·경로에 한글 등 비영어 문자** | - | 모든 경로 처리를 유니코드로(설계 규칙) | - |
| RPT-003 | Windows 경로 길이 제한(260자) | 경로 길이 | 폴더 이름 길이 제한, 초과 시 줄임 | - |
| RPT-004 | 원본 기록 파일 일부 손상 | 읽기 오류 | 읽을 수 있는 부분까지 사용, 손상 구간 회색 | 보고서에 표시 |
| RPT-005 | 일부 장비 자료 미회수 | 회수 실패(보고서 뒤 1초 기록 자동 회수 포함, 02 2-13) | 있는 자료로 보고서, 장비가 돌아오면 `zeroloss records --run <회차>`로 나머지를 가져옴(2026-09-27 GAP-80), 나중에 회수되면 [Update report] | "Data missing from Tablet-3" |
| RPT-006 | 보고서가 너무 큼 | 크기 | F16 방식(요약 내장 + 1시간 데이터 파일) | - |
| RPT-007 | 기본 브라우저 없음 | 열기 실패 | 폴더 열기로 대체 | - |
| RPT-008 | 요청한 회차의 보고서가 없음(회차 번호 틀림, 아직 끝나지 않음, 지워짐) | 보고서 폴더에 summary.json 없음 | 거부(CLI 종료 코드 3) | "No report for <회차>" + `zeroloss status`로 진행 중인지 확인 |

## 10. 사용자 조작 (USR)
| 코드 | 상황 | 처리 |
|------|------|------|
| USR-001 | 버튼 연타 | 상태 바뀔 때까지 잠금(F13) |
| USR-002 | 잘못된 입력(IP 형식, 범위 밖 값) | 입력칸 아래 한 줄 안내, 저장 불가 |
| USR-003 | 시험 중 케이블 뽑기 | 해당 장비 예외(NET/RCV/TAB)로 처리 |
| USR-004 | 시험 중 DUT 설정 변경(사람이) | 감지 불가 → 보고서 시작 화면에 "Do not change router settings during the test" 안내, 변경했다면 메모 입력란 |
| USR-005 | 설치 중 PC 강제 종료 | INS-013과 같은 복원 |
| USR-006 | **영상 만드는 중 Cancel**(iptv 1-1-2, 이때만 누를 수 있음) — 시작 절차의 영상 준비 단계에서 Cancel·`zeroloss stop` | 시작만 되돌림 → Start. **만들던 파일은 송신 PC가 계속 만든다(2026-10-04 GAP-116)**, 다 만든 채널 파일은 보관. 오류가 아니라 알림(info) |
| USR-007 | **이 PC에서 직접 멈춤**(`zeroloss agent stop`, Controller 없이도, 2026-09-26 20장 W-6) — 그 노드만 안전 정지(모듈 역순 정지·파일 마감), 사건 ⚠ "Stopped on this PC"를 남겨 Controller가 heartbeat로 받음. 시험 중이었으면 Controller는 장비가 멈춘 것으로 보고 장애 정책대로 끝냄(판정 INCOMPLETE, 절대 PASS 아님) |

## 11. 시간 (TIM)
| 코드 | 상황 | 처리 |
|------|------|------|
| TIM-001 | 시험 중 PC 시계 변경(수동·자동 동기화) | 간격 계산은 단조 시계라 영향 없음. 시계 점프를 기록하고 보고서 시각은 Controller 기준 보정 |
| TIM-002 | 시간대·서머타임 | UTC 저장, 표시만 현지 시각 |

## 12. 사전 확인 항목
- P1 확인 항목(V1~V19)은 **`04-phases.md` P1 표 한 곳**에 있다(V10 = SND-004, V11 = RUN-001·003). 2026-09-25 전체 검토에서 이 절·05 4.2.3·04가 따로 적혀 달랐던 것을 합침(20장 GAP-53).

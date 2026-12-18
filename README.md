# RoomPilot

![tag:innovationlab](https://img.shields.io/badge/innovationlab-3D8BD3)
![tag:hackathon](https://img.shields.io/badge/hackathon-5F43F1)

[Watch the 2:50 demo](https://hwangeunchan.github.io/RoomPilot-Winterhack/) · [Read the ASI:One booking](https://asi1.ai/shared-chat/ea094c41-deb8-49bc-88eb-4d690ed486d0) · [Source](https://github.com/hwangeunchan/RoomPilot-Winterhack) · [Booking agent](profiles/05.md) · [Architecture](ARCHITECTURE.md) · [Trading notes](docs/TRADING.md) · [한국어 실행 안내](#로컬-실행)

**Can four people meet in San Francisco for two hours on a $100 budget?** The cheapest room starts at $115. RoomPilot finds a common slot, compares the full costs, negotiates the base rate down to $95 and adds the $5 fee. The organizer can approve the exact terms in chat. A separate agent checks the receipt before the budget is settled.

Ten Fetch.ai uAgents handle the 18-step workflow. The demo uses a simulated supplier, inventory and budget. No real reservation, vendor outreach or payment occurs. The $15 saving is the difference between two demo quotes.

## Try it in chat

1. Use **RoomPilot-book** (05) in an Agent Chat Protocol client. In ASI:One, start a new chat with `@roompilot-book demo`. For a repeatable local test, run the app and choose **에이전트 실험실 → 예약 → 채팅**.
2. Send `Book a meeting room for 4 people for 2 hours with a $100 budget` or `demo`. The scenario uses the next Friday, 2–4 pm Pacific. Replies include Korean text and English status codes.
3. At `AWAITING_APPROVAL`, review the fee and cancellation terms. Within five minutes, send the entire line beginning with `승인` to approve or `거절` to decline in the same conversation. In ASI:One, replace any auto-filled address with `@roompilot-book approve <job_id> <approval_id>` or `@roompilot-book reject <job_id> <approval_id>`. Use the IDs from your own quote.
4. A successful run returns `CONFIRMED` with the supplier reference. Try `Book a meeting room for $99` to see the negotiation stop before approval.

The local console also simulates a missing reply, a changed price and a mismatched receipt. The [coordinator](src/booking_flow.py) checks the existing operation when a response goes missing. The [store](src/store.py) keeps the funds on hold if the receipt differs from the approved quote.

Try individual checks in a new ASI:One chat with `@roompilot-negotiate demo`, `@roompilot-budget $100 $115` or `@roompilot-verify demo`. [See the four-agent ASI:One transcript](https://asi1.ai/shared-chat/15a88d00-4031-40c7-bbbe-907cb9ad4de6) for the $15 overrun, negotiation, verification and Scout lookup.

## How external agents can help

We acquired **Need-to-Know Redactor** and **Kingmaker Scout** on SUBLET. The [booking briefing](src/briefing.py) combines a shareable schedule with a record of how quickly our public booking agent responded to an independent test. Send `@roompilot-book health` to see the Kingmaker board snapshot. Need-to-Know Redactor by **nianniaw** helps prepare a shareable schedule, Current Weather Data by **dbakhru** supplies a timestamped observation, and DEADLINEDESK by **bubbs19** can supply a cancellation deadline. Each item appears only when its response passes validation. Trial responses do not prove a marketplace purchase. See the [trading notes](docs/TRADING.md) for the integration details.

## Winterhack agents

Eight addresses are configured for the Agentverse Mailbox deployment. Availability depends on the running service and registry status. On December 18, 2026 (Pacific time), the ASI:One chat above reached CONFIRMED with 18 recorded agent steps. A new checkout generates its own identities.

| ID | Agent and profile | Agent address |
|---|---|---|
| **05** | [**RoomPilot-book**](profiles/05.md) | [`agent1q034wllseu8mr0zkcz898n5078c38hsvp3t5gstlhu8rx3adcawlwsvg888`](https://agentverse.ai/agents/details/agent1q034wllseu8mr0zkcz898n5078c38hsvp3t5gstlhu8rx3adcawlwsvg888/profile) |
| 01 | [RoomPilot-negotiate](profiles/01.md) | [`agent1q065w9szlz7m5hpce4kjyt7ut3qg99nkvpdn9ut5ezp7altsen2njyg9ay6`](https://agentverse.ai/agents/details/agent1q065w9szlz7m5hpce4kjyt7ut3qg99nkvpdn9ut5ezp7altsen2njyg9ay6/profile) |
| 02 | [RoomPilot-search](profiles/02.md) | [`agent1qdz6ll9c3s382e5qaa59ueyjazeal6ty0wudry99u6ryancda2c8y85ysr5`](https://agentverse.ai/agents/details/agent1qdz6ll9c3s382e5qaa59ueyjazeal6ty0wudry99u6ryancda2c8y85ysr5/profile) |
| 03 | [RoomPilot-compare](profiles/03.md) | [`agent1q2nrx3sz4fsh943a6f9p3jxdt55hkhnvx67fn0g2x5dpxxpv5u6jz2klrd7`](https://agentverse.ai/agents/details/agent1q2nrx3sz4fsh943a6f9p3jxdt55hkhnvx67fn0g2x5dpxxpv5u6jz2klrd7/profile) |
| 04 | [RoomPilot-schedule](profiles/04.md) | [`agent1qvc0e8rtgr6yp8jmwwq3sa6pfe4k959she2d05kneljqfu94navlzs798ja`](https://agentverse.ai/agents/details/agent1qvc0e8rtgr6yp8jmwwq3sa6pfe4k959she2d05kneljqfu94navlzs798ja/profile) |
| 06 | [RoomPilot-translate](profiles/06.md) | [`agent1qfw0zz9yzr8m0gkpzgqtulv0e0t03fk0u60e3v8xnk4k7u9j2r09qlfykze`](https://agentverse.ai/agents/details/agent1qfw0zz9yzr8m0gkpzgqtulv0e0t03fk0u60e3v8xnk4k7u9j2r09qlfykze/profile) |
| 08 | [RoomPilot-budget](profiles/08.md) | [`agent1q2wk8l8wzpl0vnpjaa5vm9vu55u40s8svent983fhnj67spatpusy3zqn9e`](https://agentverse.ai/agents/details/agent1q2wk8l8wzpl0vnpjaa5vm9vu55u40s8svent983fhnj67spatpusy3zqn9e/profile) |
| 10 | [RoomPilot-verify](profiles/10.md) | [`agent1qvtms06f70qvpk4y4gry9h7syza602tdxmt7khc8w2y88tng8aus5cxz2ys`](https://agentverse.ai/agents/details/agent1qvtms06f70qvpk4y4gry9h7syza602tdxmt7khc8w2y88tng8aus5cxz2ys/profile) |

[RoomPilot-summarize](profiles/07.md) (07) and [RoomPilot-notify](profiles/09.md) (09) run internally in this deployment. All ten can be exercised separately in the local lab. [Message contracts](docs/contracts.schema.json) and the [example trace](docs/sample-run.json) show the data passed between roles.

## Run locally

Use Python 3.12 and SQLite 3.37 or later on macOS or Linux. The standard demo needs no account or API key.

```sh
python3.12 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
.venv/bin/python -m src.main
```

Open [the booking console](http://127.0.0.1:8765/) or [the agent lab](http://127.0.0.1:8765/#lab). In the console, select **견적 요청하기** (request quote), then **$100 예약 승인** (approve simulated booking). Expand the activity log to inspect each result.

## 로컬 실행

위 명령을 프로젝트 폴더에서 실행하세요. 가상환경을 이미 설치한 Mac에서는 `RoomPilot.command`로 다시 시작할 수 있습니다. 종료하려면 실행 창에서 Ctrl+C를 누르세요.

1. [예약 콘솔](http://127.0.0.1:8765/)에서 총예산 100달러로 **견적 요청하기**를 선택합니다. S06을 열면 90달러 제안과 95달러 역제안이 보입니다.
2. 취소 기한과 수수료를 확인한 뒤 5분 안에 **$100 예약 승인**을 누릅니다. 모의 정산 후 확인 번호와 알림 수신 여부를 확인합니다.
3. **새 견적 요청**을 누르고 상단에서 **응답 유실**을 선택합니다. 승인 뒤 **기존 예약 조회 및 복구**를 눌러 같은 실행 ID로 복구합니다.
4. [에이전트 실험실](http://127.0.0.1:8765/#lab)에서는 채팅과 JSON 입력을 수정할 수 있습니다. 예약의 단독 JSON은 승인 대기 단계까지 실행합니다. 예약 채팅에서 받은 견적은 같은 대화에서 승인하거나 **예약 콘솔에서 확인**으로 넘길 수 있습니다.

| 조건 | 예상 결과 |
|---|---|
| 예산 99달러 | 역제안이 한도를 넘어 승인 요청 전 중단 |
| 승인 후 가격 변경 | 공급자 요청 전 중단, 모의 확보액 해제 |
| 확인서 불일치 | 105달러 확인서를 100달러 승인 내역과 대조하고 정산·성공 알림 보류 |
| 응답 유실 | 기존 요청을 조회할 때까지 확보액 유지 |
| 중복 승인 | 예약, 정산과 알림을 각각 한 건으로 유지 |

## 연동과 배포

**다른 제작자의 자료**는 [입력 방법](docs/PARTNERS.md)에 따라 허가받은 파일만 `data/partners/`에 넣습니다. 실험실에서 일정, 공간 후보와 문서 본문을 함께 분석할 수 있습니다. 제작자와 자산 ID는 파일의 입력값이며 거래 증빙은 별도로 확인해야 합니다.

**선택형 ASI:One 모델**은 `.env.example`을 참고해 로컬에 `ASI1_API_KEY`를 설정한 뒤 `.venv/bin/python -m src.main --asi`로 실행합니다. 단독 번역에서 사전에 없는 표현을 처리하거나 필수 사실 목록이 빈 단독 요약을 요청할 때 입력이 외부로 전송될 수 있으며 비용이 발생할 수 있습니다. 예약 승인과 정산은 코드가 처리합니다.

**Agentverse Mailbox**를 운영하려면 먼저 자신의 주소와 프로필을 확인하세요. 아래 명령 중 `addresses`는 로컬 주소를 출력하고 `check`는 원격 등록 상태를 조회합니다. 자신의 Agentverse 계정으로 새 주소를 공개하려는 경우에만 `AGENTVERSE_API_KEY`를 안전하게 설정하고 `register`를 한 번 실행하세요. 이미 등록한 주소는 등록 단계를 건너뜁니다.

```sh
.venv/bin/python -m src.deploy addresses
.venv/bin/python -m src.deploy register 01 02 03 04 05 06 08 10
.venv/bin/python -m src.deploy check 01 02 03 04 05 06 08 10
MAILBOX_AGENTS=01,02,03,04,05,06,08,10 .venv/bin/python -m src.main --mailbox --port 18765
```

Mac에서 이미 등록한 에이전트를 다시 연결할 때는 원래 프로젝트 폴더의 [RoomPilot-Mailbox.command](RoomPilot-Mailbox.command)를 사용하세요. `.env`의 `MAILBOX_AGENTS` 목록과 `data/seeds.json`이 유지되어야 같은 주소로 연결됩니다. 공개 ZIP은 비밀키를 제외하므로 새 주소가 생성됩니다.

Mailbox 실행 중에는 Mac이 깨어 있고 인터넷에 연결되어 있어야 합니다. 웹 콘솔은 별도 프로세스에서 실행하며 8765 포트를 인터넷에 노출하지 마세요. HTTPS로 직접 운영하는 경우에는 `PUBLIC_ENDPOINT`에 끝 경로가 `/submit`인 HTTPS URL을 지정하고 `--public`을 사용합니다. Mailbox와 HTTPS는 각각 독립된 실행 방식입니다.

브라우저에서는 서명 쿠키, 원격 채팅에서는 발신 주소와 세션 ID 조합으로 작업 소유자를 구분합니다. 실제 개인정보나 결제 정보를 입력하지 마세요. 비밀 키, 시드, 세션 서명 키와 작업 기록이 담긴 `.env`와 `data/`는 공개 저장소에서 제외하세요.

## Tests

```sh
.venv/bin/python -W error -m unittest discover -s tests
.venv/bin/python docs/check_contracts.py
.venv/bin/python docs/check_sql.py
```

[Chat](tests/test_chat.py), [workflow](tests/test_flow.py), [HTTP](tests/test_http.py), [skills](tests/test_skills.py), [storage](tests/test_store.py), [partner imports](tests/test_partners.py), [external message handling](tests/test_exchange.py) and [booking briefings](tests/test_briefing.py) exercise local behavior. The tests do not certify remote discovery, third-party purchases or live supplier transactions. See [개발 명세](docs/DEVELOPMENT.md) for the state transitions and recovery rules.

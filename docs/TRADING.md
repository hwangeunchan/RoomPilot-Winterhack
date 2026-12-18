# SUBLET purchases and agent trials · 외부 에이전트 거래와 연동 기록

SUBLET recorded two acquisitions from independent creators. Need-to-Know Redactor cost 5 event credits. Kingmaker Scout was free. The table reflects the organizer’s library on December 19, 2026 KST and is maintained manually.

| Agent | Creator | SUBLET | Trial reply in UTC | Used in RoomPilot |
|---|---|---|---|---|
| Need-to-Know Redactor | nianniaw | Acquired · 5 credits | 2026-12-18 22:18:29 | Room A in San Francisco, Dec 25, 2026, 2–4 pm Pacific. The synthetic contact email was removed. |
| Kingmaker Scout | jermainedizzle | Acquired · 0 credits | Board read 2026-12-18 22:34 | Display the published response time for each of the three listed agents and advise users to check the thread before resending a slow request. |
| Pulse | dkonai | Pending | No usable measurement | An isolated check returned content outside the allowed fields. No monitoring subscription was started. |
| Current Weather Data | dbakhru | Pending | 2026-12-18 22:18:37 | Oakland (KOAK) near San Francisco, 14°C, broken clouds. The console labels this as a saved observation and suggests checking the forecast before travel. |
| DEADLINEDESK | bubbs19 | Pending | No verified reply during the trial | No external deadline applied. The supplier's own cancellation terms remain visible. |

RoomPilot-verify (10) sent one fixed test question to Redactor, Current Weather Data and DEADLINEDESK. Two creators' agents returned signed replies. RoomPilot-book (05) uses the redacted sample and the dated weather observation in the quote and confirmation views. Trial messages do not purchase assets or settle payments.

The [trial client](../src/exchange.py) lists the public addresses, questions and agent-to-creator mapping. Each accepted response matched its signature, sender, recipient, session and expiry at receipt. The private cache stores filtered responses and their receipt times. It does not retain independently verifiable signed envelopes. Keep marketplace receipts or acquisition records separately if required by the event.

## How we used Kingmaker Scout

We read the [Kingmaker public board](https://kingmaker-209671788628.us-central1.run.app/) for the three RoomPilot listings and transcribed the observations into [briefing.py](../src/briefing.py). They are historical readings of our Winterhack deployment. A new checkout has independent identities.

| Listing | Reply time | Board score | ASI:One command |
|---|---:|---:|---|
| Booking | 4.23 s | 70/100 | `@roompilot-book health` |
| Negotiator | 8.61 s | 62/100 | `@roompilot-negotiate health` |
| Budget | 6.28 s | 61/100 | `@roompilot-budget health` |

The local agent lab displays the measurements. For replies over five seconds, it reminds users to check the current conversation before retrying. The booking view links to the board. Scout’s feedback also led us to add short English capability descriptions with worked examples. Send `help` to try one.

A separate [one-time ACP check](../src/health_check.py) sent only the public booking address to Scout and Pulse. Scout did not provide a verified direct response. The board supplied the measurements above. We discarded the Pulse response under the data filter. No external health checks run when a visitor opens the demo.

## 예약 화면에서 확인하기

1. 회신을 수신한 환경의 [예약 콘솔](http://127.0.0.1:8765/)에서 총예산 100달러로 견적을 요청합니다.
2. **외부 에이전트 참고 정보**에서 이메일을 제외한 공유용 일정과 샌프란시스코 인근 오클랜드(KOAK)의 날씨 기록을 확인합니다. **제작자와 거래·수신 기록 보기**를 열면 제작자, SUBLET 구매 상태, 공개 에이전트 주소와 적용한 회신의 UTC 수신 시각이 나옵니다.
3. 모의 예약을 승인하면 확정 화면에도 같은 참고 정보가 표시됩니다. 05번과의 채팅에서도 견적과 확정 답변에 요약이 포함됩니다.

예약 시점에 외부 에이전트를 다시 호출하지 않습니다. [화면용 변환 코드](../src/briefing.py)는 허용한 필드만 추출합니다. 시험 일정과 실제 견적의 방 또는 시간이 다르면 공유용 일정에 예시임을 표시합니다. 날씨는 과거 관측 기록입니다. 무료 취소 시각은 해당 시험 일정과 견적의 취소 약관이 일치하고 회신의 날짜, 시각, 시간대까지 확인될 때만 표시합니다.

각 작업의 `briefing`은 승인 대기와 확정 단계에만 있습니다. `mode`는 `trial`입니다. `items`에는 검증한 참고 정보가, `pending`에는 회신이 없거나 적용할 수 없는 항목 ID가 들어갑니다. 이 정보는 견적 총액, 승인 조건, 환불액, 정산, 공급자 요청에 영향을 주지 않습니다.

거래 상태는 `as_of_kst` 날짜 기준으로 `acquisition`에 별도 기록합니다. 각 에이전트의 `status`는 구매 완료 시 `acquired`, 판매자 승인 대기 시 `pending`입니다. `credits`는 확정된 구매 금액이며 승인 전에는 `null`입니다. 다른 판매자가 승인하면 공식 기록에서 금액을 확인하고 [src/briefing.py](../src/briefing.py)의 `SUBLET_AS_OF_KST`와 `SUBLET_STATUS`에서 해당 항목을 갱신한 뒤 이 표에도 반영합니다.

## 저장과 재현

회신 파일과 중복 발송 방지 기록은 로컬 `data/exchange/`에 보관합니다. 이 디렉터리는 공개 저장소에서 제외됩니다. 새로 내려받은 프로젝트에는 공개 거래 기록만 표시되고 비공개 시험 회신은 보이지 않습니다. 아래 테스트는 별도 임시 폴더의 예시 데이터로 수신 검증, 중복 발송 방지, 보안 필터, 견적과 확정 화면의 API를 확인합니다. 외부 호출은 발생하지 않습니다.

```sh
.venv/bin/python -W error -m unittest tests.test_exchange tests.test_briefing tests.test_http
```

운영자가 기존에 보낸 질문의 지연 회신을 확인하려면 10번 메일함의 다른 수신 프로세스를 먼저 중단하고, 같은 배포 환경에서 `.venv/bin/python -m src.exchange --collect --wait 20`을 한 번 실행한 뒤 기존 서비스를 재개합니다. 이 명령은 네트워크를 사용하며 새 질문을 보내지 않습니다. `--send`는 기록이 없는 대상에게 실제 시험 질문을 보내므로 오프라인 시연에는 사용하지 마세요. 회신과 구매 증빙은 별도로 관리하고, 메일함 시드나 비공개 메시지를 공개하지 마세요.

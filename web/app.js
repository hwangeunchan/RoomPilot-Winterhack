'use strict';

const $ = id => document.getElementById(id);
const text = (tag, value, css) => {
  const el = document.createElement(tag);
  if (value !== null && value !== undefined) el.textContent = value;
  if (css) el.className = css;
  return el;
};
const icon = id => {
  const ns = 'http://www.w3.org/2000/svg';
  const svg = document.createElementNS(ns, 'svg');
  const use = document.createElementNS(ns, 'use');
  svg.setAttribute('aria-hidden', 'true');
  use.setAttribute('href', '#' + id);
  svg.append(use);
  return svg;
};
const dollars = cents => (cents / 100).toLocaleString('en-US', {
  style: 'currency', currency: 'USD', minimumFractionDigits: cents % 100 ? 2 : 0,
});
const zone = 'America/Los_Angeles';
const day = d => d.toLocaleDateString('ko-KR', { timeZone: zone, month: 'long', day: 'numeric', weekday: 'short' });
const clock = d => d.toLocaleTimeString('en-GB', { timeZone: zone, hour: '2-digit', minute: '2-digit' });

function nextFriday() {
  const parts = new Intl.DateTimeFormat('en-US', { timeZone: zone, dateStyle: 'short' }).formatToParts(new Date());
  const read = type => Number(parts.find(p => p.type === type).value);
  const local = new Date(Date.UTC(2000 + read('year') % 100, read('month') - 1, read('day'), 12));
  local.setUTCDate(local.getUTCDate() + ((5 - local.getUTCDay() + 7) % 7 || 7));
  return local;
}

async function request(route, body) {
  let response;
  try {
    response = await fetch('/api/' + route, {
      method: body ? 'POST' : 'GET',
      headers: body ? { 'Content-Type': 'application/json' } : {},
      body: body ? JSON.stringify(body) : undefined,
      cache: 'no-store',
    });
  } catch {
    throw Error('서버에 연결하지 못했습니다. 새로고침해 이전 요청을 확인해 주세요.');
  }
  const data = await response.json().catch(() => null);
  if (!response.ok || !data) {
    const error = Error(data?.message || data?.error || '요청 처리 중 오류가 발생했습니다. 다시 시도해 주세요.');
    error.status = response.status;
    throw error;
  }
  return data;
}

function alertIn(el, message) {
  el.hidden = !message;
  el.textContent = message || '';
}

let job = null;
let bookingBusy = false;
let timer;
let agents = [];
let onlineText = false;
const states = {
  AWAITING_APPROVAL: ['승인 대기', 'blue'],
  APPROVED: ['승인 완료', 'blue'],
  HELD: ['예산 확보', 'blue'],
  SUBMITTING: ['예약 접수 중', 'blue'],
  VERIFYING: ['검증 중', 'blue'],
  UNKNOWN: ['결과 미확인', 'orange'],
  REVIEW_REQUIRED: ['검토 필요', 'orange'],
  FAILED: ['예약 중단', 'orange'],
  CONFIRMED: ['예약 확정', 'green'],
  REJECTED: ['승인 거절', ''],
};
const stages = [
  ['calendar', '일정 조율과 검색', '네 명의 공통 시간에 맞는 공간을 찾아요.'],
  ['compare', '번역과 비교', '취소 조건을 번역하고 총액을 비교해요.'],
  ['chat', '예산 검토와 협상', '예산 안에서 가능한 할인을 요청해요.'],
  ['verified', '검증과 예약', '견적을 검증하고 승인 후 예약해요.'],
  ['bell', '요약과 알림', '확정 번호와 이용 조건을 전달해요.'],
];
const agentIcons = ['chat', 'search', 'compare', 'calendar', 'door', 'globe', 'note', 'wallet', 'bell', 'verified'];
const descriptions = [
  '공급자와 할인액을 조율하고 새 견적을 받습니다.',
  '위치, 시간, 인원에 맞는 회의실 후보를 조회합니다.',
  '수수료와 세금을 포함한 실제 이용 요금으로 후보를 비교합니다.',
  '참석자들의 공통 일정과 준비 시간을 계산합니다.',
  '대화로 견적을 요청한 뒤 예약 콘솔에서 승인할 수 있습니다. JSON 실행은 승인 대기까지만 진행합니다.',
  '취소 조건을 번역하고 금액과 식별자를 대조합니다.',
  '확인서의 이용 시간, 가격과 예약 번호를 정리합니다.',
  '요청한 금액이 데모 예산 이내인지 확인합니다.',
  '현재 세션에서 데모 예약 확정 알림을 구독합니다.',
  '견적과 확인서를 원래 요청 조건과 대조합니다.',
];
const examples = [
  '회의실 A를 총 $100 이내로 협상해 줘',
  '샌프란시스코 4인 회의실 검색',
  '예산 $100으로 두 회의실 비교',
  '4명의 공통 일정 120분 찾아줘',
  '샌프란시스코 4인 회의실 $100 예약',
  '번역 Free cancellation until 24 hours before start.',
  '요약 CONF17, A, 2027-01-08 14:00-16:00 PST, USD 100. Free cancellation until 24 hours before start.',
  '예산 $100으로 총 $115 가능해?',
  '예약 확정 알림 신청',
  '총 $100 견적 검증',
];

function tile(name, index) {
  const shape = text('span', null, 'tile tone' + (index % 5));
  shape.append(icon(name));
  return shape;
}

function setStatus(name, tone = '') {
  $('status').className = 'pill ' + tone;
  $('status').textContent = name;
}

function stepLabel(action, p) {
  switch (action) {
    case 'schedule': return '공통 일정 ' + p.slots.length + '개';
    case 'search': return '조건에 맞는 공간 ' + p.candidates.length + '개';
    case 'translate': return p.translated_text;
    case 'compare': return p.ranking.map(c => c.resource_id + '실 ' + dollars(c.total_minor)).join(' · ') || '후보 없음';
    case 'budget.check': return dollars(p.total_minor) + (p.decision === 'ALLOW' ? ' · 예산 이내' : ' · 예산 초과');
    case 'negotiate': return p.quote ? '수수료 포함 ' + dollars(p.quote.total_minor) + ' 제안' : '협상 조건 미충족';
    case 'verify': return p.verdict === 'PASS' ? p.checks.length + '개 항목 통과' : '검증 보류 · ' + p.verdict;
    case 'book.prepare': return '승인 요청 생성';
    case 'book.decide': return p.state === 'APPROVED' ? '사용자 승인' : '사용자 거절';
    case 'budget.hold': return dollars(p.amount_minor) + ' 확보';
    case 'budget.commit': return '모의 정산 완료';
    case 'budget.release': return '확보한 예산 해제';
    case 'book.status': return states[p.state]?.[0] || p.state;
    case 'summarize': return '예약 확인서 요약';
    case 'notify.subscribe': return '확정 알림 구독';
    case 'notify.deliver': return job.delivery_status === 'SENT' ? '세션 수신 확인' : '세션 알림 등록';
    default: return action;
  }
}

function activity() {
  const list = text('ol');
  $('trace').replaceChildren(list);
  if (!job) {
    setStatus('대기 중');
    stages.forEach(([symbol, title, explanation], i) => {
      const li = text('li', null, 'stage');
      const copy = text('div');
      copy.append(text('h3', title), text('p', explanation));
      li.append(tile(symbol, i), copy, text('small', '0' + (i + 1)));
      list.append(li);
    });
    return;
  }

  setStatus(...(states[job.state] || ['진행 중', 'blue']));
  list.className = 'log';
  for (const step of [...job.steps].reverse()) {
    const index = Number(step.agent) - 1;
    const name = agents.find(a => a.id === step.agent)?.name || step.action;
    const entry = text('details', null, 'entry');
    const heading = text('summary');
    const label = text('div');
    const title = text('h3', name + ' 에이전트');
    title.prepend(text('small', step.step_id));
    const detail = text('p', stepLabel(step.action, step.payload));
    if (step.action === 'notify.deliver') detail.id = 'delivery';
    label.append(title, detail);
    heading.append(tile(agentIcons[index], index), label, icon('down'));
    entry.append(heading, text('pre', JSON.stringify(step, null, 2)));
    const li = text('li');
    li.append(entry);
    list.append(li);
  }
}

function remember(id) {
  try {
    if (id) sessionStorage.setItem('roompilot.job', id);
    else sessionStorage.removeItem('roompilot.job');
  } catch { /* Session storage can be disabled by browser preferences. */ }
}

function savedJobId() {
  try { return sessionStorage.getItem('roompilot.job'); }
  catch { return null; }
}

function detailsForJob() {
  const details = text('details');
  const data = text('dl');
  const q = job.quote;
  const info = {
    '요청 ID': job.job_id,
    '예산 ID': job.budget_id,
    '견적 ID': q?.quote_id,
    '승인 ID': job.approval_id,
    '실행 ID': job.operation_id,
    '공급자 번호': job.provider_ref,
    '업체': q?.provider_id,
    '시간대': zone,
    '통화': q?.currency,
    '총예산': dollars(job.limit_minor),
    '예산 처리': job.hold_state,
    '최대 인원': q?.capacity,
    '취소 조건 원문': q?.cancel_terms,
    '예상 환불액': q && dollars(q.refund_minor),
    '견적 기한': q && new Date(q.expires_at).toLocaleString('ko-KR', {timeZone:zone}),
    '승인 기한': job.expires_at && new Date(job.expires_at).toLocaleString('ko-KR', {timeZone:zone}),
  };
  for (const [key, value] of Object.entries(info)) {
    if (value === undefined || value === null) continue;
    const row = text('div', null, 'row');
    row.append(text('dt', key), text('dd', value));
    data.append(row);
  }
  details.append(text('summary', '요청 정보와 상세 조건'), data);
  return details;
}

function button(label, css, fn, symbol) {
  const b = text('button', label, css);
  b.type = 'button';
  if (symbol) b.append(icon(symbol));
  b.addEventListener('click', fn);
  return b;
}

function newButton() {
  return button('새 견적 요청', 'primary wide', () => {
    render(null);
    $('limit').focus();
  }, 'add');
}

function showBriefing(view, briefing) {
  if (!briefing?.items || !briefing.acquisition) return;
  const section = text('section', null, 'briefing');
  section.setAttribute('aria-label', '외부 에이전트 참고 정보');
  const header = text('div', null, 'row');
  header.append(text('h3', '외부 에이전트 참고 정보'),
    text('small', '테스트 회신 ' + briefing.items.length + '건', 'pill'));
  section.append(header);
  const sources = text('details');
  sources.append(text('summary', '제작자와 거래·수신 기록 보기'));
  for (const item of briefing.items) {
    const row = text('div', null, 'briefing-item');
    const symbol = {redactor:'note', weather:'globe', deadline:'time'}[item.id];
    const body = text('div');
    body.append(text('strong', item.title), text('p', item.text));
    row.append(icon(symbol), body);
    section.append(row);
  }
  const records = Object.entries(briefing.acquisition);
  const acquired = records.filter(([, agent]) => agent.status === 'acquired').length;
  section.append(text('small', 'SUBLET 구매 ' + acquired + '건 · 승인 대기 ' +
    (records.length - acquired) + '건 · ' + briefing.as_of_kst + ' KST 기준'));
  for (const [id, agent] of records) {
    const item = briefing.items.find(row => row.id === id);
    const source = text('div', null, 'briefing-source');
    const status = agent.status === 'acquired' ? '구매 완료 · ' + agent.credits + '크레딧' : '판매자 승인 대기';
    source.append(text('strong', agent.name + ' · ' + agent.creator), text('span', status));
    if (agent.board) {
      source.append(scoutRecord(agent.board));
    } else if (item) {
      const stamp = text('time', '테스트 회신 ' + item.received_at.replace('T',' ').replace('Z',' UTC'));
      stamp.dateTime = item.received_at;
      source.append(stamp);
    } else {
      source.append(text('small', '적용 가능한 테스트 회신 없음'));
    }
    source.append(text('code', agent.address));
    sources.append(source);
  }
  section.append(sources);
  view.append(section);
}

function approvalControls(buttons, deadline) {
  const decide = choice => bookingRequest('decide', {
    choice, job_id: job.job_id, quote_id: job.quote.quote_id, approval_id: job.approval_id,
  });
  buttons.append(button('거절', 'secondary', () => decide('reject')),
    button(dollars(job.quote.total_minor) + ' 예약 승인', 'primary', () => decide('approve'), 'check'));
  const tick = () => {
    const seconds = Math.ceil((Date.parse(job.expires_at) - Date.now()) / 1000);
    if (!(seconds > 0)) {
      clearInterval(timer);
      deadline.textContent = '승인 기한이 지났습니다. 새 견적을 요청해 주세요.';
      deadline.classList.add('timeout');
      setStatus('기한 만료', 'orange');
      buttons.replaceChildren(newButton());
      return;
    }
    deadline.textContent = '승인까지 ' + Math.floor(seconds / 60) + '분 ' + String(seconds % 60).padStart(2,'0') + '초 · 승인 시 이 세션에서 확정 알림을 받습니다.';
  };
  timer = setInterval(tick, 1000);
  tick();
}

function render(next) {
  clearInterval(timer);
  job = next;
  remember(job?.job_id);
  alertIn($('error'));
  $('plan').hidden = !!job;
  $('scenario').disabled = !!job;
  $('booking').classList.toggle('with-job', !!job);
  const q = job?.quote;
  $('date').textContent = day(q ? new Date(q.slot.start) : nextFriday());
  $('timeRange').textContent = q ? clock(new Date(q.slot.start)) + ' – ' + clock(new Date(q.slot.end)) : '14:00 – 16:00';
  activity();
  const view = $('outcome');
  view.replaceChildren();
  view.hidden = !job;
  if (!job) return;
  $('limit').value = job.limit_minor / 100;
  $('scenario').value = job.scenario;
  const pending = job.state === 'AWAITING_APPROVAL';
  const complete = job.state === 'CONFIRMED';
  const heading = text('h2', pending ? '회의실 ' + q.resource_id + ' · 신규 예약' : states[job.state]?.[0] || '예약 진행 중');
  heading.prepend(icon(complete ? 'verified' : pending ? 'door' : 'alert'));
  view.append(heading);
  if (q) {
    const row = text('div', null, 'row cost');
    row.append(text('strong', dollars(q.total_minor), 'amount'));
    const ranked = job.steps.find(s => s.action === 'compare')?.payload.ranking || [];
    const firstPrice = ranked.find(c => c.resource_id === q.resource_id)?.total_minor;
    if (firstPrice > q.total_minor) {
      row.append(text('del', dollars(firstPrice)));
      const discount = dollars(firstPrice - q.total_minor);
      row.append(text('span', discount + (complete ? ' 절약' : ' 할인 견적'), 'pill green'));
    }
    const cost = ['이용료 ' + dollars(q.base_minor), '수수료 ' + dollars(q.fee_minor), '세금 ' + dollars(q.tax_minor)];
    view.append(row, text('p', cost.join(' + ') + ' · 총예산 ' + dollars(job.limit_minor)));
    if (pending) {
      const terms = job.steps.find(s => s.action === 'translate')?.payload.translated_text || q.cancel_terms;
      view.append(text('p', '공급자 ' + q.provider_id + ' · ' + terms, 'notice'));
    }
  }
  if (!pending) {
    view.append(text('p', job.message));
    if (complete && job.summary) view.append(text('p', job.summary, 'notice receipt'));
    else if (complete && job.provider_ref) view.append(text('p', '확정 번호 ' + job.provider_ref, 'notice receipt'));
    if (job.state === 'REVIEW_REQUIRED') {
      const receipt = job.steps.find(s => s.action === 'book.status' && s.payload.confirmed)?.payload.confirmed;
      if (receipt) view.append(text('p', '승인 견적 ' + dollars(q.total_minor) + ' · 확인서 금액 ' + dollars(receipt.total_minor), 'notice'));
    }
  }
  showBriefing(view, job.briefing);
  view.append(detailsForJob());
  const buttons = text('div', null, 'buttons');
  if (pending) {
    const deadline = text('p');
    deadline.setAttribute('aria-live', 'off');
    view.append(deadline);
    approvalControls(buttons, deadline);
  } else if (['UNKNOWN', 'APPROVED', 'HELD', 'SUBMITTING', 'VERIFYING'].includes(job.state)) {
    buttons.append(button('기존 예약 조회 및 복구', 'primary wide', () => bookingRequest('recover', {job_id:job.job_id}), 'refresh'));
  } else {
    buttons.append(newButton());
  }
  view.append(buttons);
  acknowledgeIfVisible();
}

// Record delivery only after the confirmation is rendered in the active session.
const acknowledged = new Set();
function acknowledgeIfVisible() {
  if (document.hidden || $('booking').hidden || job?.state !== 'CONFIRMED' || !job.summary ||
      job.delivery_status === 'SENT' || acknowledged.has(job.job_id) || !$('delivery')) return;
  const id = job.job_id;
  acknowledged.add(id);
  request('ack', {job_id:id}).then(() => {
    if (job?.job_id === id && $('delivery')) {
      job.delivery_status = 'SENT';
      $('delivery').textContent = '세션 수신 확인';
    }
  }).catch(() => {
    acknowledged.delete(id);
    if (job?.job_id === id) alertIn($('error'), '예약은 확정됐지만 수신 확인을 기록하지 못했습니다. 새로고침하면 다시 시도합니다.');
  });
}
document.addEventListener('visibilitychange', acknowledgeIfVisible);

async function bookingRequest(route, data) {
  if (bookingBusy) return;
  bookingBusy = true;
  const controls = document.querySelectorAll('#booking input, #booking button, #scenario');
  controls.forEach(el => el.disabled = true);
  alertIn($('error'));
  setStatus('처리 중', 'blue');
  try {
    render(await request(route, data));
    if (!$('booking').hidden) $('outcome').scrollIntoView({ block:'nearest' });
  } catch (e) {
    if (route.startsWith('jobs/') && [403,404].includes(e.status)) remember(null);
    if (job) activity();
    else setStatus('요청 오류', 'orange');
    alertIn($('error'), e.message);
  } finally {
    bookingBusy = false;
    controls.forEach(el => el.disabled = false);
    $('scenario').disabled = !!job;
  }
}

$('plan').addEventListener('submit', event => {
  event.preventDefault();
  const limit_minor = Math.round($('limit').valueAsNumber * 100);
  bookingRequest('plan', {limit_minor, scenario:$('scenario').value});
});

let selected;
let chat = true;
let chatJob;
let laboratoryBusy = false;
function editExample() {
  $('result').hidden = true;
  alertIn($('labError'));
  $('tester').classList.toggle('chat', chat);
  $('chatMode').setAttribute('aria-pressed', chat);
  $('jsonMode').setAttribute('aria-pressed', !chat);
  $('inputLabel').textContent = chat ? '메시지' : '요청 데이터 · 금액 단위는 센트';
  $('payload').rows = chat ? 4 : 11;
  $('payload').wrap = chat ? 'soft' : 'off';
  $('payload').value = selected ? chat ? examples[Number(selected.id) - 1] : JSON.stringify(selected.payload, null, 2) : '';
  $('testButton').replaceChildren(icon(chat ? 'chat' : 'play'), chat ? '메시지 보내기' : '단독 실행');
}

function scoutRecord(card) {
  const body = text('span');
  const link = text('a', 'Kingmaker Scout');
  link.href = card.source;
  link.target = '_blank';
  link.rel = 'noopener noreferrer';
  body.append(link, ' · 대회 출품본 ' + card.observed.slice(0,10) + ' 관측 · 응답 ' +
    (card.latency_ms / 1000).toFixed(2) + '초 · ' + card.score + '/100점');
  if (card.slow) body.append(' · 응답에 5초 이상 걸렸습니다. 재전송 전에 기존 대화를 확인하세요.');
  return body;
}

function chooseAgent(agent) {
  selected = agent;
  $('agents').querySelectorAll('button').forEach(b => b.setAttribute('aria-pressed', b.dataset.id === agent.id));
  $('name').textContent = agent.name + ' 에이전트';
  $('action').textContent = agent.action;
  $('address').textContent = agent.address;
  $('scoutRecord').hidden = !agent.winterhack_check;
  $('scoutRecord').replaceChildren(...(agent.winterhack_check ? [scoutRecord(agent.winterhack_check)] : []));
  $('description').textContent = descriptions[Number(agent.id) - 1];
  $('asiNotice').hidden = !(onlineText && ['06','07'].includes(agent.id));
  $('testButton').disabled = false;
  editExample();
}
$('chatMode').onclick = () => { if (!chat) { chat = true; editExample(); } };
$('jsonMode').onclick = () => { if (chat) { chat = false; editExample(); } };
async function refreshExample() {
  if (laboratoryBusy || !selected) return;
  const current = selected;
  const before = $('payload').value;
  $('reset').disabled = true;
  try {
    const fresh = (await request('agents')).agents.find(a => a.id === current.id);
    if (fresh && !laboratoryBusy && current === selected && before === $('payload').value) {
      current.payload = fresh.payload;
      editExample();
    }
  } catch (e) {
    alertIn($('labError'), e.message);
  } finally {
    $('reset').disabled = false;
  }
}
$('reset').onclick = refreshExample;
$('openJob').onclick = () => {
  if (!chatJob || bookingBusy) return;
  location.hash = 'booking';
  bookingRequest('jobs/' + encodeURIComponent(chatJob.job_id));
};

$('tester').addEventListener('submit', async event => {
  event.preventDefault();
  if (!selected || laboratoryBusy) return;
  laboratoryBusy = true;
  const controls = document.querySelectorAll('#agents button, #tester button, #tester textarea');
  controls.forEach(el => el.disabled = true);
  alertIn($('labError'));
  $('result').hidden = true;
  const label = $('testButton').textContent;
  $('testButton').textContent = '응답 대기 중…';
  try {
    const value = $('payload').value.trim();
    if (!value) throw Error('내용을 입력해 주세요.');
    const response = chat ? await request('chat', {agent:selected.id, text:value}) :
      await request('run', {action:selected.action, payload:JSON.parse(value)});
    chatJob = chat && response.job;
    $('openJob').hidden = !chatJob;
    $('result').querySelector('h3').textContent = chat ? (response.ack ? '에이전트 응답 · 수신 확인' : '에이전트 응답') : '실행 결과';
    $('result').querySelector('pre').textContent = chat ? response.text : JSON.stringify(response.result, null, 2);
    $('result').hidden = false;
    if (!$('lab').hidden) $('result').scrollIntoView({block:'nearest'});
    // Quotes belong to a single job. Rotate only an untouched demo template.
    if (!chat && selected.action === 'book.prepare' && value === JSON.stringify(selected.payload, null, 2)) {
      const fresh = await request('agents').catch(() => null);
      const payload = fresh?.agents.find(a => a.id === selected.id)?.payload;
      if (payload) {
        selected.payload = payload;
        $('payload').value = JSON.stringify(payload, null, 2);
      }
    }
  } catch (e) {
    alertIn($('labError'), e instanceof SyntaxError ? 'JSON 형식을 확인해 주세요. ' + e.message : e.message);
  } finally {
    laboratoryBusy = false;
    controls.forEach(el => el.disabled = false);
    $('testButton').replaceChildren(icon(chat ? 'chat' : 'play'), label);
  }
});

function navigate() {
  const lab = location.hash === '#lab';
  $('booking').hidden = lab;
  $('lab').hidden = !lab;
  $(lab ? 'navLab' : 'navBooking').setAttribute('aria-current','page');
  $(lab ? 'navBooking' : 'navLab').removeAttribute('aria-current');
  document.title = 'RoomPilot · ' + (lab ? '에이전트 실험실' : '회의실 예약');
  window.scrollTo(0,0);
  acknowledgeIfVisible();
}
window.addEventListener('hashchange', navigate);

async function partnerOptions() {
  const { assets } = await request('partners');
  if (!assets.length) return;
  for (const [kind, label] of Object.entries({calendar:'일정',rooms:'회의실',document:'문서'})) {
    const options = assets.filter(asset => asset.kind === kind);
    if (!options.length) continue;
    const group = text('label', label);
    const input = text('select');
    input.add(new Option('선택 안 함', ''));
    for (const asset of options) input.add(new Option(asset.creator + ' · ' + asset.asset_id, asset.id));
    input.selectedIndex = 1;
    group.append(input);
    $('assetList').append(group);
  }
  $('partners').hidden = false;
}

$('partners').addEventListener('submit', async event => {
  event.preventDefault();
  const inputs = Array.from($('assetList').querySelectorAll('select'));
  const ids = inputs.map(input => input.value).filter(Boolean);
  $('partnerOutput').replaceChildren();
  if (!ids.length) return alertIn($('partnerError'), '분석할 자산을 선택해 주세요.');
  alertIn($('partnerError'));
  const controls = [...inputs, $('assetLimit'), $('partnerButton')];
  controls.forEach(el => el.disabled = true);
  try {
    const limit_minor = Math.round($('assetLimit').valueAsNumber * 100);
    const result = await request('partners/run', {ids, limit_minor});
    const info = '제작자 ' + result.creator_count + '명 · 자산 ' + result.assets.length + '개 · ' + result.steps.length + '단계';
    const out = $('partnerOutput');
    out.append(text('h3', info));
    for (const s of result.steps) {
      const name = agents.find(a => a.id === s.agent)?.name || s.action;
      const body = s.action === 'summarize' ? s.payload.summary : stepLabel(s.action, s.payload);
      out.append(text('p', name + ' · ' + body));
    }
    if (!result.steps.length) out.append(text('p', '분석할 수 있는 일정과 후보가 없습니다.'));
    const details = text('details');
    details.append(text('summary', '자산과 실행 결과 보기'), text('pre', JSON.stringify(result,null,2)));
    out.append(details);
    if (!$('lab').hidden) out.scrollIntoView({block:'nearest'});
  } catch (e) {
    alertIn($('partnerError'), e.message);
  } finally {
    controls.forEach(el => el.disabled = false);
  }
});

async function start() {
  const id = savedJobId();
  navigate();
  if (!id) render(null);
  else {
    $('date').textContent = day(nextFriday());
    bookingRequest('jobs/' + encodeURIComponent(id));
  }
  try {
    const config = await request('agents');
    agents = config.agents;
    onlineText = config.asi;
    for (const agent of agents) {
      const index = Number(agent.id) - 1;
      const item = button('', '', () => chooseAgent(agent));
      item.dataset.id = agent.id;
      const title = text('span', agent.name);
      title.append(text('small', agent.action));
      item.append(tile(agentIcons[index], index), title);
      $('agents').append(item);
    }
    chooseAgent(agents[0]);
    $('connection').textContent = '에이전트 ' + agents.length + '개 연결';
    $('connection').classList.add('connected');
    if (job) activity();
    partnerOptions().catch(error => {
      $('partners').hidden = false;
      $('partnerButton').disabled = true;
      alertIn($('partnerError'), error.message);
    });
  } catch (e) {
    $('connection').textContent = '연결 실패';
    $('name').textContent = '연결 실패';
    alertIn($('labError'), e.message);
    alertIn($('error'), e.message);
  }
}
start();

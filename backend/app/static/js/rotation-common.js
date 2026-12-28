'use strict';
// 轮岗页面（主管看板、个人页、休息室大屏）共用：接口、提示、弹窗、时钟、实时同步、线卡片。

const portalBasePath = location.pathname === '/recognition' || location.pathname.startsWith('/recognition/') ? '/recognition' : '';
function portalPath(path) {
  const value = String(path || '');
  if (!value.startsWith('/') || value.startsWith('//')) return value;
  if (!portalBasePath || value.startsWith(`${portalBasePath}/`)) return value;
  return `${portalBasePath}${value}`;
}

const esc = value => String(value ?? '').replace(/[&<>'"]/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', "'": '&#39;', '"': '&quot;' }[c]));
const pad2 = value => String(value).padStart(2, '0');
// Square optical bounds keep thin objects and broad silhouettes at the same apparent size.
const rotationDutyIcons = {
  rest: {
    ink: '#305d74', paper: '#ebf5fa', tone: '#91c3d6', viewBox: '0.17 -0.43 23.361 23.361',
    drawing: `<path fill="var(--tone)" d="M2.9 9.5c0-.8.6-1.3 1.4-1.3h10.3c.8 0 1.4.5 1.4 1.3v2.9H2.9z"/>
      <path d="M5 12.5v2.1m9-2.1v2.1"/>
      <rect x="1.8" y="14.5" width="15.8" height="2.4" rx="1.1" fill="#d1aa7b"/>
      <path d="m4.6 17.1-.9 3m10.7-3 .9 3M4.6 10h8.6" />
      <path d="M15.3 5.2h3.3l-3.2 3h3.2m.4-5.8h2.9l-2.8 2.5h2.8" stroke-width="1.35"/>`,
  },
  meal: {
    ink: '#86502e', paper: '#fdf2e4', tone: '#e9a563', viewBox: '0.61 0.01 22.78 22.78',
    drawing: `<path d="m15.1 8.9 4.1-6.4m-1.6 6.7 4-5.8" stroke="#835934"/>
      <path d="M5.8 7.4c-1.9-2.2 1.9-2.6.5-4.7m3.3 4.4c-1.5-1.7 1.7-2.4.7-3.9" stroke-width="1.25" stroke="#ad7950"/>
      <path d="M2.2 10.1h19.6c-.3 5.7-3.9 9.3-9.8 9.3s-9.5-3.6-9.8-9.3Z" fill="var(--tone)"/>
      <path d="M2.6 10.1q9.4 1.2 18.8 0" stroke="#fff4dc" stroke-width="1.1"/>
      <path d="M8.5 20.3h7" stroke-width="1.8"/>
      <g fill="#76462e" stroke="none">
      <ellipse cx="9" cy="13.4" rx=".75" ry=".85" transform="rotate(-24 9 13.4)"/>
      <circle cx="11" cy="12.7" r=".83"/>
      <circle cx="13.2" cy="12.7" r=".83"/>
      <ellipse cx="15" cy="13.6" rx=".75" ry=".85"/>
      <path d="M9.7 16c.4-1 1.4-2 2.4-2s2.2 1.1 2.4 2c.2 1.3-.9 1.4-2.3.9-1.7.5-2.9.3-2.5-.9Z"/>
      </g>`,
  },
  exception: {
    ink: '#84502a', paper: '#fff4d9', tone: '#e8b965', viewBox: '0.366 0.228 24.314 24.314',
    drawing: `<g transform="rotate(-8 11 13)">
      <path d="M5.9 8.5V2.8h2v5.4m5.1-.4V6h2.5v2"/>
      <rect x="4.3" y="7.9" width="13.7" height="14.1" rx="3.1" fill="var(--tone)"/>
      <rect x="6.9" y="10.4" width="8.2" height="4.6" rx="1" fill="#f9f6de"/>
      <path d="m8.1 12.9 1.4 0 1-1.1 1.4 2 1.1-1.1h1" stroke-width=".8"/>
      <circle cx="8" cy="17.5" r=".95" fill="currentColor" stroke="none"/>
      <path d="M11 17.6h3.6m-3.6 2h3.6" stroke-width="1.05"/>
      </g>
      <path d="m18 4 1-1.8m.9 4.1 2.2-1.1" stroke-width="1.4"/>`,
  },
  A1: {
    ink: '#794252', paper: '#fbf1ef', tone: '#e7a49e', viewBox: '0.959 0.559 22.082 22.082',
    drawing: `<path d="M8 20.8 9.1 12h5.8l1.1 8.8z" fill="var(--tone)"/>
      <path d="M3 6.6h18l-3.3 6.2H6.3z" fill="#b8d0d5"/>
      <path d="m4.1 6.5 3-2h10l2.9 2M12 4.1v-2m-3.4 5.1 1.1 4.9m5.4-4.9-1.1 4.9M6.8 21.1h10.4"/>
      <path d="M10.7 16.2h2.6" stroke-width="1.1"/>`,
  },
  A2: {
    ink: '#794252', paper: '#fbf1ef', tone: '#e7a49e', viewBox: '1.481 1.432 21.037 21.037',
    drawing: `<path d="M7 7.8h10v2.4l1 2v7.7A1.5 1.5 0 0 1 16.5 21h-9A1.5 1.5 0 0 1 6 19.9v-7.7l1-2z" fill="var(--tone)"/>
      <rect x="8.3" y="4.5" width="7.4" height="3.3" rx=".8"/>
      <path d="M10.2 4.2V2.9h3.6v1.3M12 12.2s-2.1 2.4-2.1 3.5a2.1 2.1 0 1 0 4.2 0c0-1.2-2.1-3.5-2.1-3.5z" fill="#fff"/>`,
  },
  B1: {
    ink: '#295f72', paper: '#e9f5f8', tone: '#8ac3d2', viewBox: '1.54 2.04 20.92 20.92',
    drawing: `<path d="m3 15.8 2.4-9.2h4.7l1.2 9.2m1.4 0 1.2-9.2h4.7l2.4 9.2" fill="var(--tone)"/>
      <circle cx="7.1" cy="16.1" r="4.1" fill="var(--tone)"/>
      <circle cx="16.9" cy="16.1" r="4.1" fill="var(--tone)"/>
      <path d="M10.5 10h3m-2.3 4h1.6M6.5 6.4V4.8h2.1v1.6m6.8 0V4.8h2.1v1.6M5.4 15.7q.4-1.6 1.9-1.7m7.9 1.7q.4-1.6 1.9-1.7"/>`,
  },
  B2: {
    ink: '#295f72', paper: '#e9f5f8', tone: '#8ac3d2', viewBox: '1.256 1.447 21.445 21.445',
    drawing: `<path d="M6.1 17.8c-.6-2.2 2.5-3.3 3.5-5.6 1-1.8 3.6-1.9 4.6 0s4.3 3.6 3.7 5.5c-.7 2.7-3.8 2.5-5.9 1.8-2.3.7-5 1.2-5.9-1.7Z" fill="var(--tone)"/>
      <ellipse cx="5" cy="10.4" rx="1.5" ry="2.1" transform="rotate(-25 5 10.4)"/>
      <ellipse cx="9.4" cy="6.9" rx="1.5" ry="2.2"/>
      <ellipse cx="14.6" cy="6.5" rx="1.5" ry="2.2"/>
      <ellipse cx="19" cy="10" rx="1.5" ry="2" transform="rotate(25 19 10)"/>`,
  },
  C1: {
    ink: '#316457', paper: '#edf7f1', tone: '#8ac3a4', viewBox: '1.539 1.589 20.223 20.223',
    drawing: `<path d="m3.1 7.1 16-4.1 1 3.4-16 4.1z" fill="var(--tone)"/>
      <rect x="4" y="10.7" width="16.2" height="9.7" rx="1.7" fill="var(--tone)"/>
      <path d="m6.7 6.2 2.8 2.9m2-4.2 2.8 2.7m2-4 2.6 2.7m-8.6 6.9 4 2.4-4 2.1z" fill="#fff"/>`,
  },
  C2: {
    ink: '#316457', paper: '#edf7f1', tone: '#8ac3a4', viewBox: '1.048 1.648 20.804 20.804',
    drawing: `<path d="M5.7 21V3.1m.2 1.5c4.5-3.7 7.9 2.7 13.2-.9l-2.3 4.5 2.3 3.6c-5.3 3.6-8.7-3-13.2.6" fill="var(--tone)"/>
      <path d="M3.8 21h4m3.8-5.4h6.3m-4.4 2.9h5.6"/>`,
  },
  D1: {
    ink: '#785528', paper: '#fcf3df', tone: '#e4b768', viewBox: '1.308 3.508 21.385 21.385',
    drawing: `<rect x="2.8" y="8.4" width="18.4" height="6.2" rx="1" fill="var(--tone)"/>
      <path d="m6.9 8.7-3.2 5.4m9-5.4-3.3 5.4m9.1-5.4-3.3 5.4M6.2 14.8v4.6m11.6-4.6v4.6M3.7 20h4.6m7.3 0h4.6"/>`,
  },
  D2: {
    ink: '#785528', paper: '#fcf3df', tone: '#e4b768', viewBox: '0.959 1.283 22.082 22.082',
    drawing: `<path d="M5.6 13V9.7c0-6.7 12.8-6.7 12.8-.2V13" fill="var(--tone)"/>
      <path d="M6.1 7.4C3.2 6.3 4 3 6.2 3.5q2.2.5 2.2 2.3m7.2 0q.2-2 2.1-2.3c2.3-.4 3 2.8.2 4" fill="var(--tone)"/>
      <rect x="2.5" y="11.1" width="19" height="8.5" rx="4.3" fill="#efd09b"/>
      <g fill="currentColor" stroke="none">
      <circle cx="8.4" cy="9.1" r="1"/>
      <circle cx="15.6" cy="9.1" r="1"/>
      <ellipse cx="6.5" cy="14.4" rx="1" ry=".78"/>
      <ellipse cx="17.4" cy="14.4" rx="1" ry=".78"/>
      </g>
      <path d="M5.4 21.2q2-1.1 4.2 0m4.4 0q2-1.1 4.2 0" stroke-width="1.1"/>`,
  },
  E: {
    ink: '#566370', paper: '#f2f3f3', tone: '#a8b3ba', viewBox: '0.747 -0.736 23.911 23.911',
    drawing: `<g transform="rotate(42 12 12)">
      <path d="M8.4 6.3h7.2V10l-1.3 2.2v8H9.7v-8L8.4 10z" fill="var(--tone)"/>
      <path d="M8.4 8.7h7.2m-3.6 5.5v2.3m0-12.7V1.7m-3.6 2.6L6.9 2.8m8.7 1.5 1.5-1.5"/>
      </g>`,
  },
};
function rotationDutyIcon(key, sizeClass = '') {
  if (!Object.hasOwn(rotationDutyIcons, key)) return '';
  const { ink, paper, tone, viewBox, drawing } = rotationDutyIcons[key];
  return `<span aria-hidden="true" class="duty-token ${sizeClass}" style="--ink:${ink};--paper:${paper};--tone:${tone}"><svg viewBox="${viewBox}" focusable="false" fill="none" stroke="currentColor" stroke-width="1.42" stroke-linecap="round" stroke-linejoin="round">${drawing}</svg></span>`;
}
function rotationPoolTitle(key, title) {
  const icon = rotationDutyIcon(key);
  return icon ? `<span class="duty-caption">${icon}${esc(title)}</span>` : esc(title);
}
for (const placeholder of document.querySelectorAll('[data-duty-icon]')) {
  placeholder.outerHTML = rotationDutyIcon(placeholder.dataset.dutyIcon, 'mini-glyph');
}

function hm(minute) {
  if (minute === null || minute === undefined) return '--:--';
  const m = ((Math.floor(minute) % 1440) + 1440) % 1440;
  return `${pad2(Math.floor(m / 60))}:${pad2(m % 60)}`;
}
function taskTime(minute) {
  if(minute===null||minute===undefined)return '--:--';
  const seconds=Math.floor((minute-Math.floor(minute))*60+1e-6);
  return hm(minute)+(seconds?':'+pad2(seconds):'');
}
function rotationEndLabel(day) {
  return Number.isFinite(day.rotationEnd)
    ? `<p class="field-hint">轮岗结束时间 ${day.rotationEnd === 1440 ? '24:00' : (day.rotationEnd>1440?'次日 ':'')+hm(day.rotationEnd)}</p>` : '';
}

function hms(minute) {
  const s = Math.max(0, Math.floor(minute * 60));
  return `${pad2(Math.floor(s / 3600) % 24)}:${pad2(Math.floor(s / 60) % 60)}:${pad2(s % 60)}`;
}

const STATE_NAME = {
  notyet: '未到班次', op: 'OP', pending: 'OP结束', onpost: '在岗', walkback: '下线途中', rest: '休息', meal: '吃饭',
  ready: '待出发', heading: '前往中', away: '暂离', done: '已下班', excluded: '不轮岗',
};

const formalRotation = document.body?.hasAttribute?.('data-formal-rotation')||false;
const screenRotation = document.body?.classList?.contains('rotation-screen') || false;
const rotationScreenApi = '/api/rotation-screen';
const personalRotation = formalRotation&&new URLSearchParams(location.search).get('personal')==='1';

const RT = {
  data: null,
  fetchedAt: 0,
  loading: false,
  queued: false,
  modalOpen: false,
  pressing: false,
  sync: 'connecting',
  lastSyncedAt: 0,
  submitting: false,
  pendingConfirmation: null,
  checkingConfirmation: false,
  render: () => {},
  load: async () => {},
};

function departureEarly() {
  return RT.data?.settings?.departEarly ?? 1;
}

function canDepartNow(p, n) {
  if(rotationTaskPaused(p)||p.entryHold)return false;
  if(rotationUsesTasks(p)&&!['assigned','forecast'].includes(p.task?.status))return false;
  if(p.task&&(!p.canDepart||n<p.task.allowedAt-1e-8||(Number.isFinite(p.task.deadlineAt)&&n>p.task.deadlineAt+1e-8)))return false;
  if(p.departureBlocked||p.assign?.blocked)return false;
  return departureTimeReady(p,n);
}

function rotationTaskPaused(p){return !!(p.timeoutCase||p.timeoutPending||p.task?.status==='exception_hold');}
function rotationUsesTasks(p){return !!(formalRotation||RT.data?.taskWorkflow||RT.data?.day?.taskWorkflow||p.task);}
function rotationAssignment(p){
  if(rotationTaskPaused(p)||p.entryHold)return null;
  return rotationUsesTasks(p)?(['assigned','forecast'].includes(p.task?.status)?p.assign:null):p.assign;
}

function departureTimeReady(p,n){
  return p.state === 'ready' && !!p.assign && n >= (p.readyAt ?? n) - 0.01
    && n >= (p.assign.notBefore ?? 0) - 0.01
    && n >= p.assign.departAt - departureEarly() - 0.01;
}

function poolState(p, n) {
  // A published task changes the display area, never the person's break state.
  if (!p.entryHold && p.task?.status === 'assigned' && ['rest','meal','ready'].includes(p.state)) return 'ready';
  if (waitingInitialRest(p)) return 'rest';
  // The board clock can reach the break end before the next server update.
  // This only moves the card. Confirmation still requires an issued task.
  if (rotationUsesTasks(p)) {
    if (['rest','meal'].includes(p.state) && p.readyAt != null && n >= p.readyAt) return 'ready';
    if (p.state === 'ready') return (p.readyAt ?? n) > n ? 'rest' : 'ready';
  }
  if (p.state === 'ready' && ((p.readyAt ?? n) > n + 0.01 || (p.assign && !departureTimeReady(p, n)))) return 'rest';
  return p.state;
}

function restUntil(p) {
  if (waitingInitialRest(p)) return p.scheduledRestStart;
  if(rotationUsesTasks(p))return p.readyAt??0;
  return Math.max(p.readyAt ?? 0, p.assign?.departAt ?? 0);
}

function waitingInitialRest(p) {
  return p.state === 'notyet' && p.scheduledRestStart !== null && p.scheduledRestStart !== undefined;
}
function openingShift(p){
  return p.role==='rotation'&&(p.start===420||p.start===435);
}
function plannedRestLabel(p){
  if(p.state!=='notyet')return null;
  if(p.plannedOther)return null;
  const opening=openingShift(p)&&!p.initialPool&&!p.manualPaused&&
    !(p.absences||[]).some(a=>a.start<=p.start&&p.start<a.end);
  return p.initialPool==='rest'||opening?`${hm(p.start)} 开始休息`:null;
}
function restSummary(people) {
  const waiting=people.filter(waitingInitialRest).length;
  return `休息中 ${people.length-waiting} 人 · 待开始 ${waiting} 人`;
}

function opWaiting(p){return p.role==='op'&&['op','notyet'].includes(p.state);}
function weeklyOffPeople(day){
  const participants=new Set(day.persons.map(p=>p.pid));
  return (day.off||[]).filter(p=>p.weeklyMark&&!participants.has(p.pid))
    .map(p=>({...p,state:'away',rosterAway:true}));
}
function rosterSickPeople(day){
  const live=new Set(day.persons.map(p=>p.pid));
  return (day.off||[]).filter(p=>!p.weeklyMark&&!live.has(p.pid)&&/(^SL\b|病假)/i.test(p.label||''))
    .map(p=>({...p,state:'sick',label:'病假',rosterSick:true}));
}
function sickLeaveLabel(p){
  return Number.isFinite(p.start)&&Number.isFinite(p.end)?`病假 · ${hm(p.start)}-${hm(p.end)}`:'病假';
}
function outsideKind(p){
  if(p.state==='sick'||p.initialPool==='sick'||p.state==='done'&&/病假/.test(p.leaveReason||''))return '病假';
  if(p.role==='excluded')return '不轮岗';
  return p.state==='away'||p.initialPool==='away'?'出圈':null;
}
function outsideRosterDetail(p){
  const kind=outsideKind(p);
  if(kind==='病假')return sickLeaveLabel(p);
  if(kind==='不轮岗')return [...new Set([kind,p.label||p.note,p.rosterNameRemark].filter(Boolean))].join(' · ');
  return p.away?.reason||p.weeklyMark||kind||'';
}
async function rtApi(path, options = {}) {
  if(!receiptSessionCurrent())throw new Error('登录身份已切换');
  const {timeoutMs=12000,preserveBoardOnForbidden=false,signal,...fetchOptions}=options;
  let res;
  const controller = new AbortController();
  const cancel = () => controller.abort();
  if(signal?.aborted)cancel();
  else signal?.addEventListener('abort',cancel,{once:true});
  const timeout = setTimeout(() => controller.abort(), timeoutMs);
  let body;
  try {
    res = await fetch(portalPath(path), { credentials: 'same-origin', ...fetchOptions, signal: controller.signal });
    body = await res.json().catch(error => {
      if (error.name !== 'SyntaxError') throw error;
    });
  } catch (_) {
    if(signal?.aborted)throw new DOMException('查询已取消','AbortError');
    const error = new Error(RT.pendingConfirmation ? '网络连接中断，正在核实确认结果' : '网络连接失败，恢复后将重新同步');
    error.uncertain = true;
    RT.sync = 'offline';
    renderSyncStatus();
    throw error;
  } finally {
    clearTimeout(timeout);
    signal?.removeEventListener('abort',cancel);
  }
  if(!receiptSessionCurrent())throw new Error('登录身份已切换');
  if (res.status === 401) {
    location.href = portalPath(document.body.classList.contains('rotation-screen') ? '/login' : '/');
    throw Object.assign(new Error('请重新进入轮岗'), {status: res.status});
  }
  if (!res.ok) {
    if(formalRotation&&res.status===403&&!preserveBoardOnForbidden){RT.data=null;const host=document.getElementById('rtApp');if(host)host.innerHTML='<section class="panel"><p role="alert">当前权限不允许执行此操作，请返回工作台或重新打开轮岗看板。</p></section>';}
    const detail = body?.detail;
    const message = typeof detail === 'string' ? detail : detail?.message;
    const error = new Error(message || (res.status >= 500 ? `轮岗服务响应异常（HTTP ${res.status}）` : '操作失败，请稍后重试'));
    error.status = res.status;
    error.detail = detail;
    error.uncertain = res.status >= 500;
    throw error;
  }
  if (body === undefined) {
    throw Object.assign(new Error('轮岗服务返回的数据无法读取'), {uncertain: true});
  }
  return body;
}
const rtPost = (path, body) => rtApi(path, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body || {}) });

let toastTimer = null;
function toast(message, bad = false) {
  const el = document.getElementById('toast');
  clearTimeout(toastTimer);
  el.textContent = message;
  el.classList.toggle('error', bad);
  el.setAttribute('role', bad ? 'alert' : 'status');
  el.classList.add('show');
  toastTimer = setTimeout(() => el.classList.remove('show'), bad ? 6000 : 2600);
}

// 当前分钟：模拟时钟按倍速走，暂停时不动。
function nowMin() {
  const clock = RT.data && RT.data.clock;
  if (!clock) return 0;
  if (clock.paused) return clock.minute;
  const minute=clock.minute + (Date.now() - RT.fetchedAt) / 60000 * (clock.speed || 1);
  return RT.data?.day?.ruleVersion===2?minute:Math.min(1440,minute);
}

function renderMode101Status(day, allowed) {
  const header = document.querySelector('.rt-top');
  if (!header) return;
  let banner = document.getElementById('rtMode101Status');
  if (!banner) {
    banner = document.createElement('aside');
    banner.id = 'rtMode101Status';
    banner.className = 'rt-mode101-status';
    banner.setAttribute('role', 'status');
    banner.setAttribute('aria-live', 'polite');
    banner.setAttribute('aria-atomic', 'true');
    header.appendChild(banner);
  }
  const available = allowed && day && !day.readOnly && day.status !== 'ended';
  const pending = available ? (day.lines || []).flatMap(line => line.posts || [])
    .filter(post => post.occ && post.mode101?.phase === 'return').length : 0;
  const active = available && day.mode101Active;
  const key = active ? `active:${day.date}` : pending ? `return:${day.date}:${pending}` : '';
  if (banner.dataset.mode101Key === key) return;
  banner.dataset.mode101Key = key;
  banner.hidden = !key;
  document.body.classList.toggle('rt-has-mode101-status', !!key);
  if (!key) { banner.replaceChildren(); return; }
  banner.classList.toggle('rt-mode101-returning', !active);
  const title = active ? '101 模式进行中' : `101 已结束 · 待恢复 ${pending} 人`;
  const hint = active ? '塔台、塔协暂停参与顺推' : '人员尚未完成恢复，等待后续推岗';
  banner.innerHTML = `<span class="rt-mode101-indicator" aria-hidden="true"></span><strong>${esc(title)}</strong><span class="rt-mode101-hint">${esc(day.date)} · ${hint}</span>`;
}

function renderClock() {
  const el = document.getElementById('rtClock');
  const clock = RT.data && RT.data.clock;
  if (!el || !clock) return;
  const sim = clock.mode === 'sim';
  el.innerHTML = `<span class="rt-date">${esc(clock.date)}</span><b>${hms(nowMin())}</b>${sim ? `<span class="rt-sim">${clock.paused ? '模拟 · 暂停' : `模拟 ×${clock.speed}`}</span>` : ''}`;
  renderMode101Status(RT.data.day, RT.mode101StatusAllowed);
}

// ---------------------------------------------------------------- 弹窗

let activeRotationConfirmation = null;
let cancelRotationModal = closeModal;

function closeModal() {
  activeRotationConfirmation = null;
  cancelRotationModal = closeModal;
  document.getElementById('rtModal').innerHTML = '';
  RT.modalOpen = false;
  RT.render();
}
function openModal(html, bind, cancel = closeModal) {
  activeRotationConfirmation = null;
  cancelRotationModal = cancel;
  const host = document.getElementById('rtModal');
  host.innerHTML = `<div class="modal-overlay rt-overlay"><section class="modal-card rt-card" role="dialog" aria-modal="true">${html}</section></div>`;
  RT.modalOpen = true;
  const overlay = host.querySelector('.rt-overlay');
  overlay.addEventListener('click', event => { if (event.target === overlay) cancel(); });
  host.querySelectorAll('[data-close]').forEach(button => { button.onclick = cancel; });
  if (bind) bind(host);
  const first = host.querySelector('input, select, textarea, button.primary, button');
  if (first) first.focus();
}
document.addEventListener('keydown', event => { if (event.key === 'Escape' && RT.modalOpen) cancelRotationModal(); });

function confirmBox(title, message, okText, run, { warn = false, autoCancel = 0, returnToForm, lockWhileSubmitting = false } = {}) {
  const previousOverlay = returnToForm?.closest('.rt-overlay');
  const previousConfirmation = activeRotationConfirmation;
  const previousFocus = document.activeElement;
  const previousCancel = cancelRotationModal;
  let timer = null;
  let ok;
  const cancel = previousOverlay ? () => {
    const host = document.getElementById('rtModal');
    if (!host.contains(ok) || ok.disabled) return;
    clearTimeout(timer);
    host.replaceChildren(previousOverlay);
    activeRotationConfirmation = previousConfirmation;
    cancelRotationModal = previousCancel;
    if (previousOverlay.contains(previousFocus)) previousFocus.focus();
  } : () => { if (!lockWhileSubmitting || !ok?.disabled) closeModal(); };
  openModal(`<h3>${title}</h3><div class="modal-message">${message}</div><div class="modal-actions"><button type="button" class="secondary" data-close>取消</button><button type="button" class="${warn ? 'danger' : 'primary'}" data-ok>${esc(okText)}</button></div>`, host => {
    ok = host.querySelector('[data-ok]');
    const isCurrent = () => RT.modalOpen && host.contains(ok);
    const startAutoCancel = () => {
      if (autoCancel) timer = setTimeout(() => {
        if (isCurrent()) closeModal();
      }, autoCancel);
    };
    ok.onclick = async () => {
      if (ok.disabled) return;
      clearTimeout(timer);
      ok.disabled = true;
      const cancelButton = host.querySelector('[data-close]');
      if (lockWhileSubmitting) cancelButton.disabled = true;
      const done = await run();
      if (!isCurrent()) return;
      if (done !== false) {
        closeModal();
        return;
      }
      ok.disabled = false;
      if (lockWhileSubmitting) cancelButton.disabled = false;
      startAutoCancel();
    };
    startAutoCancel();
  }, cancel);
  if (previousOverlay) activeRotationConfirmation = previousConfirmation;
}

function rotationPoolSummary(person,pool,planning){
  if(planning&&pool==='other')return `<p>${esc(person.name)} · ${esc(person.pid)} → 其他人员</p><p class="field-hint">清除原岗位预排，到班后按正常班次安排。</p>`;
  return `<p>${esc(person.name)} · ${esc(person.pid)} → ${esc(FORECAST_POOL_LABELS[pool])}</p>${planning?'<p class="field-hint">清除原岗位预排，按班次生效。</p>':''}`;
}
function rotationScheduleFields(offset,label='计划时间（留空立即生效）'){
  return `<label>计划日期<select name="day_offset">${['本工作日','次日','后日'].map((text,i)=>`<option value="${i}" ${i===offset?'selected':''}>${text}</option>`).join('')}</select></label>
    <label>${label}<input type="time" name="time" step="1"></label>`;
}
function rotationScheduleValue(form,value,offset=0){
  const [hours,...parts]=String(value||'').split(':');
  form.elements.day_offset.value=String(value?Math.floor(Number(hours)/24):offset);
  form.elements.time.value=value?[pad2(Number(hours)%24),...parts].join(':'):'';
}
function rotationDeletePostPicker(rows,choose){
  formBox('删除空岗',`<label>选择岗位<select name="post" required><option value="">请选择岗位</option>${rows.map(({key,post,i})=>{
    const time=rotationPostScheduleLabel(post);
    return `<option value="${esc(key)}">第 ${i+1} 岗 · ${esc(post.name)}${time?' · '+esc(time):''}</option>`;
  }).join('')}</select></label>`,(values,form)=>{
    const row=rows.find(item=>item.key===values.post);
    if(row)choose(row,form);
    return false;
  },{okText:'下一步'});
}
function rotationConfirmDeletePost(date,line,index,post,remove,returnToForm){
  const schedule=rotationPostScheduleLabel(post);
  confirmBox('删除空岗',`从 ${esc(date)} 的班表删除 ${esc(line)} 线第 ${index+1} 岗「${esc(post.name)}」。${schedule?'相关安排也会取消。'+esc(schedule):''}`,
    '确认删除',remove,{warn:true,lockWhileSubmitting:true,returnToForm});
}
function rotationConfirmCancelClose(post,save){
  confirmBox('取消待撤岗',`取消 ${esc(post.name)} 的 ${esc(post.closeAt)} 撤岗计划，保留开放安排。`,'确认取消',save,{lockWhileSubmitting:true});
}
function rotationCancelAddNotice(post,time){
  return `将取消 ${time} 的加岗计划和关联的撤岗时间，岗位保留。${post.occ?(post.occName||'预排人员')+' 将移回待安排区。':''}`;
}
function rotationTargetLabel(post,person,mode,planning=true){
  const seven=planning&&post.seven?'（7点岗位）':'';
  const identity=person?person.name+' · '+person.pid:'';
  if(mode==='posts')return post.name+seven+(identity?' · '+identity:'');
  if(mode==='exchange'&&person)return person.name+' · '+post.name+' · '+person.pid+seven;
  return post.name+' · '+(identity||'空岗')+seven;
}
function rotationTargetPicker(groups,title,label,exchange,choose,pools=new Set(),names={}){
  const {groupName='group',targetName='target',labels=new Map()}=names;
  if(!groups.size){toast('暂无可选目标',true);return;}
  const options=[true,false].map(pool=>{
    const items=[...groups.keys()].filter(key=>pools.has(key)===pool).map(g=>`<option value="${esc(g)}">${esc(labels.get(g)||g)}</option>`).join('');
    return items?`<optgroup label="${pool?'人员区域':'线路'}">${items}</optgroup>`:'';
  }).join('');
  formBox(title,`<p>${esc(label)}</p>
    <label>${exchange?'区域或线路':'目标线路'}<select name="${groupName}">${options}</select></label>
    <label>${exchange?'目标人员':'目标岗位'}<select name="${targetName}" required></select></label>`,
    choose,{okText:'下一步',onOpen:host=>{
      const elements=host.querySelector('form').elements;
      const group=elements[groupName],target=elements[targetName];
      group.onchange=()=>target.replaceChildren(new Option(exchange?'请选择人员':'请选择岗位',''),...groups.get(group.value).map(([key,label])=>new Option(label,key)));
      group.onchange();
    }});
}

function formBox(title, fields, run, { warn = false, okText = '确定', onOpen = null, returnToForm } = {}) {
  const previousOverlay = returnToForm?.closest('.rt-overlay');
  const previousFocus = document.activeElement, previousCancel = cancelRotationModal, previousConfirmation = activeRotationConfirmation;
  let saving = false;
  openModal(`<h3>${title}</h3><form class="form-stack" data-form>${fields}<div class="modal-actions"><button type="button" class="secondary" data-close>取消</button><button type="submit" class="${warn ? 'danger' : 'primary'}">${esc(okText)}</button></div></form>`, host => {
    host.querySelector('[data-form]').onsubmit = async event => {
      event.preventDefault();
      const form = event.currentTarget;
      if (saving || !form.isConnected) return;
      const values = Object.fromEntries(new FormData(form).entries());
      const controls = [...form.elements].map(element => [element, element.disabled]);
      const button = form.querySelector('[type=submit]'), label = button.textContent;
      saving = true;
      try {
        // Custom handlers inspect the submit button before their first await.
        const pending = run(values, form);
        if (form.isConnected) {
          for (const [element] of controls) element.disabled = true;
          button.textContent = '保存中…';
          form.setAttribute('aria-busy', 'true');
        }
        if (await pending !== false && form.isConnected && RT.modalOpen) closeModal();
      } catch (error) {
        if (form.isConnected) toast(error.message || '保存失败，请重试', true);
      } finally {
        saving = false;
        if (form.isConnected) {
          for (const [element, disabled] of controls) element.disabled = disabled;
          button.textContent = label;
          form.removeAttribute('aria-busy');
        }
      }
    };
    if (onOpen) onOpen(host);
  }, () => {
    if (saving) return;
    if (!previousOverlay) return closeModal();
    document.getElementById('rtModal').replaceChildren(previousOverlay);
    activeRotationConfirmation = previousConfirmation;
    cancelRotationModal = previousCancel;
    if (previousOverlay.contains(previousFocus)) previousFocus.focus();
  });
}

async function act(path, body, okMessage) {
  try {
    await rtPost(path, body);
    if (okMessage) toast(okMessage);
    await RT.load();
    return true;
  } catch (error) {
    toast(error.message, true);
    return false;
  }
}

// ---------------------------------------------------------------- 实时同步

function renderSyncStatus() {
  const stale = RT.lastSyncedAt && Date.now() - RT.lastSyncedAt > 20000;
  RT.renderScreenTicker?.(RT.sync === 'offline' || stale);
  const el = document.getElementById('rtSync');
  if (!el) return;
  const labels = {live: '实时同步', polling: '定时同步', connecting: '正在连接', offline: '连接中断'};
  el.className = `rt-sync ${RT.sync === 'offline' || stale ? 'offline' : ''}`;
  const last = RT.lastSyncedAt ? ` · ${new Date(RT.lastSyncedAt).toLocaleTimeString('zh-CN', {hour12:false})} 更新` : '';
  el.textContent = `${RT.submitting ? '正在提交' : RT.pendingConfirmation ? '正在核实确认结果' : stale ? '正在核实连接' : labels[RT.sync]}${last}`;
}

const retiredSyncEpochs = new Set();
function acceptLiveData(data) {
  // Versions are comparable only within one server runtime. A successful poll
  // can discover a restart even while the event stream remains disconnected.
  const previousEpoch = RT.data?.syncEpoch;
  const epochChanged = data.syncEpoch && data.syncEpoch !== previousEpoch;
  if (retiredSyncEpochs.has(data.syncEpoch)) return false;
  if (RT.data && !epochChanged && Number(data.version) < Number(RT.data.version)) return false;
  if (epochChanged && previousEpoch) retiredSyncEpochs.add(previousEpoch);
  if(formalRotation&&typeof me!=='undefined'&&me&&data.capabilities){
    const changed=JSON.stringify(me.capabilities)!==JSON.stringify(data.capabilities);
    Object.assign(me,data.identity||{},{capabilities:data.capabilities});
    if(changed){
      if(!me.capabilities.can_records&&typeof rotationReview!=='undefined')rotationReview.revoke();
      if(!me.capabilities.can_records&&typeof rotationAnalytics!=='undefined'){
        rotationAnalytics.revoke();
        rotationAnalytics.layout(false);
      }
      if(!me.capabilities.can_records&&tab==='records'){
        if(typeof leaveRotationRecords==='function')leaveRotationRecords();
        tab='board';
      }
      if(tab==='week'&&!me.capabilities.can_maintain_week){
        clearInterval(weekUI.timer);weekUI.load++;weekUI.token='';weekUI.edits.clear();weekUI.doc=null;
        $app.replaceChildren();
      }
      if(!me.capabilities.can_manage&&!(tab==='week'&&me.capabilities.can_maintain_week))tab='board';
      if(!me.capabilities.can_operate&&RT.modalOpen&&tab!=='week')closeModal();
      renderWho();renderTabs();
    }
  }
  RT.data = data;
  RT.fetchedAt = Date.now();
  RT.lastSyncedAt = Date.now();
  if (RT.sync === 'offline') RT.sync = 'polling';
  renderSyncStatus();
  if (RT.modalOpen && activeRotationConfirmation && !RT.submitting) {
    const step = activeRotationConfirmation;
    const person = data.person?.pid === step.pid ? data.person : data.day?.persons?.find(p => p.pid === step.pid);
    if (data.clock.date !== step.date || rotationTaskPaused(person || {})
        || person?.confirmationTokens?.[step.tokenAction] !== step.token) {
      closeModal();
      toast('轮岗安排已更新，请查看当前状态');
    } else if (step.tokenAction === 'arrive' && step.checkArrival) {
      step.outcome = person.arrivalOutcome ?? null;
      const message = document.querySelector?.('#rtModal [data-rt-arrival-outcome]');
      if (message) message.textContent = arrivalConfirmationText(step.outcome);
      const choices = document.querySelector?.('#rtModal [data-rt-arrival-meals]');
      if (choices) choices.hidden = step.outcome !== null;
    }
    if (RT.modalOpen && activeRotationConfirmation === step) step.refresh?.(person);
  }
  if (RT.modalOpen) {
    globalThis.refreshRotationBatchDetails?.();
    if (!RT.modalOpen) return true; // closeModal already rendered the accepted data.
    const list = document.querySelector?.('#rtModal [data-departure-person]');
    const person = list && data.day?.persons?.find(p => p.pid === list.dataset.departurePerson);
    if (person?.departureRoutes && person.confirmationTokens?.depart === list.dataset.departureToken) {
      const html = departureRouteItems(person.departureRoutes);
      if (list.innerHTML !== html) list.innerHTML = html;
    }
  }
  if (!RT.modalOpen && !RT.pressing) RT.render();
  return true;
}

let liveRequest = 0;
let acceptedRequest = 0;
async function loadLive(path) {
  const request = ++liveRequest;
  const data = await rtApi(path);
  if (request <= acceptedRequest) return;
  if (acceptLiveData(data)) acceptedRequest = request;
}

function confirmationBlocked() {
  return !!RT.data?.day?.readOnly || RT.submitting || !!RT.pendingConfirmation || RT.sync === 'offline'
    || !RT.lastSyncedAt || Date.now() - RT.lastSyncedAt > 20000;
}

function storePendingConfirmation(value) {
  RT.pendingConfirmation = value;
  try {
    if (value) sessionStorage.setItem(formalRotation?'formalRotation.pendingConfirmation':'rotation.pendingConfirmation', JSON.stringify(value));
    else sessionStorage.removeItem(formalRotation?'formalRotation.pendingConfirmation':'rotation.pendingConfirmation');
  } catch (_) { /* Memory still protects this page when browser storage is unavailable. */ }
  renderSyncStatus();
}

function showDepartureReceipt(receipt) {
  const content=RotationTaskPresentation.departureReceipt(receipt);
  if(!content)return false;
  openModal(`<h3>已确认上岗</h3>${content}<div class="modal-actions"><button type="button" class="primary" data-close>关闭</button></div>`);
  return true;
}

async function checkPendingConfirmation() {
  if (!RT.pendingConfirmation || RT.submitting || RT.checkingConfirmation) return;
  if (screenRotation && RT.data?.day?.readOnly) {
    storePendingConfirmation(null);
    toast('旧版记录已设为只读，请联系主管核对此前确认。', true);
    return;
  }
  if (RT.data?.clock.date && RT.pendingConfirmation.date !== RT.data.clock.date) {
    storePendingConfirmation(null);
    toast('此前轮岗确认已跨日，请联系主管核对当日记录。', true);
    return;
  }
  if (RT.data?.person && RT.pendingConfirmation.pid && RT.data.person.pid !== RT.pendingConfirmation.pid) {
    storePendingConfirmation(null);
    return;
  }
  RT.checkingConfirmation = true;
  try {
    const pending = RT.pendingConfirmation;
    const api = screenRotation ? rotationScreenApi : '/api/rotation-board';
    const out = await rtApi(`${api}/confirmation?token=${encodeURIComponent(pending.token)}&date=${encodeURIComponent(pending.date)}`);
    storePendingConfirmation(null);
    if(!showDepartureReceipt(out.result))toast(out.result?.status==='waiting'?'已核实本人安排确认，仍在等待同行人':out.result?.status==='superseded'?'此前同行安排已调整，请查看最新任务':out.confirmed ? '已核实：确认成功，画面已同步' : '本次未确认，请查看最新安排后重新确认', !out.confirmed);
    await RT.load();
  } catch (_) { /* Keep unresolved operations blocked until connectivity returns. */ }
  finally { RT.checkingConfirmation = false; }
}

function assignmentDescription(a) {
  if (!a) return '';
  const own = `进入 <b>${esc(a.line)}</b> 线 · <b>${esc(a.entryPost || '入口岗')}</b>`;
  const target = a.targetName ? `<br>${esc(a.why || (a.mode === 'push7' ? '推7点' : '替换'))}：${esc(a.targetName)}，原岗位 ${esc(a.targetLine || a.line)} · ${esc(a.targetPost || '待核实')}` : '';
  return `${own}${target}${a.mode === 'chain' ? '<br>从入口岗依次推进，推至目标人员所在岗位。' : ''}`;
}

function departureRouteItems(routes) {
  return routes.map(r => `<li>${esc(r.name)}：${esc(r.from)} → ${esc(r.to)}</li>`).join('');
}

function arrivalConfirmationText(outcome) {
  if (outcome === 'done') return '确认到达后结束当日轮岗。';
  if (outcome === 'away') return '确认到达后按当前安排转为圈外状态。';
  return '请确认本人已到达休息室。确认后按餐休安排开始计时。';
}

function confirmRotation(p, action, path) {
  if (confirmationBlocked()) { toast('请等待联网同步或确认结果核实后再操作', true); return; }
  const date = RT.data.clock.date;
  const token = p.confirmationTokens?.[action];
  if (!token) { toast('任务已变化，请等待最新画面', true); scheduleLoad(); return; }
  if (action === 'depart' && !canDepartNow(p, nowMin())) { toast('休息未结束或还没到出发时间', true); return; }
  const toMeal = action === 'rest_to_meal';
  let text = toMeal ? `<p>${esc(p.name)} · 已休息的时间计入本次餐休。</p>`
    : action === 'depart' ? assignmentDescription(p.assign) : '请确认本人已到达休息室，系统将安排休息、吃饭或结束轮岗。';
  if(action==='depart'){
    const routes=p.departureRoutes||[];
    const live=p.task?` data-departure-person="${esc(p.pid)}" data-departure-token="${esc(token)}" aria-live="polite"`:'';
    text+=`<h4>现场通知与接替去向</h4><ul${live}>${departureRouteItems(routes)}</ul>${p.task?workflowComparison(p):''}<p>确认后按以上路线通知并接替。</p>`;
  }
  const step = {pid:p.pid,date,token,tokenAction:action,checkArrival:action==='arrive'&&rotationUsesTasks(p),outcome:p.arrivalOutcome??null};
  if(action==='arrive'){
    if(step.checkArrival)text=`<p data-rt-arrival-outcome aria-live="polite">${arrivalConfirmationText(step.outcome)}</p>`;
    const choices=p.mealOptions?.canChoose?`<fieldset class="rt-meal-choice"><legend>本次选择</legend><label><input type="radio" name="rtMealChoice" value="rest" checked>去休息</label><label><input type="radio" name="rtMealChoice" value="meal">去吃饭</label></fieldset><p class="field-hint">${esc(p.mealOptions.reserveText||`轮岗储备 ${p.mealOptions.supply}人 / ${p.mealOptions.lines}条线`)}，提交时再次核对。</p>`:p.mealOptions?.forced?'<p>已到原有强制饭点，本次安排吃饭。</p>':'';
    if(choices)text+=`<div data-rt-arrival-meals ${step.checkArrival&&step.outcome!==null?'hidden':''}>${choices}</div>`;
  }
  const title = toMeal ? '确认转入吃饭区' : `${esc(p.name)} · ${action === 'depart' ? '去轮岗' : '到达休息室'}`;
  confirmBox(title, text, toMeal ? '确认移动' : action === 'depart' ? '确认去轮岗' : '确认已到达', async () => {
      if (RT.data?.clock.date !== date) { toast('轮岗日期已变化，请重新确认', true); return true; }
      if (confirmationBlocked()) { toast('当前连接不可用，请稍后确认', true); return false; }
      RT.submitting = true;
      storePendingConfirmation({token, pid:p.pid, date});
      let out;
      const expectedOutcome = step.outcome;
      try {
        out = await rtPost(path, {action, pid:p.pid, confirmation_token:token,
          ...(step.checkArrival?{expected_arrival_outcome:expectedOutcome}:{}),
          meal_choice:action==='arrive'?document.querySelector('[name=rtMealChoice]:checked')?.value||'rest':undefined});
      } catch (error) {
        if (!error.uncertain) storePendingConfirmation(null);
        RT.submitting = false;
        renderSyncStatus();
        toast(error.message, true);
        if (step.checkArrival && error.status === 409) {
          try {
            await RT.load();
            if (activeRotationConfirmation === step && step.outcome !== expectedOutcome) return false;
          } catch (_) { /* Fall through to the normal reconnection path. */ }
        }
        closeModal();
        scheduleLoad();
        return false;
      }
      RT.submitting = false;
      if (activeRotationConfirmation === step) activeRotationConfirmation = null;
      storePendingConfirmation(null);
      const success = toMeal ? '已转入吃饭区' : action === 'depart' ? `已进 ${out.result.line} 线 · ${out.result.post}` : '已确认到达休息室';
      toast(out.duplicate ? '已确认，无需重复操作' : success);
      // The mutation succeeded even if the subsequent view refresh fails.
      try { await RT.load(); } catch (_) { toast('确认成功，等待画面恢复同步'); }
      return true;
    }, {autoCancel: toMeal ? 0 : 8000, lockWhileSubmitting: toMeal});
  activeRotationConfirmation = step;
}

function scheduleLoad() {
  if (RT.loading) { RT.queued = true; return; }
  RT.loading = true;
  RT.load().then(() => checkPendingConfirmation()).catch(() => {
    RT.sync = 'offline'; renderSyncStatus();
  }).finally(() => {
    RT.loading = false;
    if (RT.queued) { RT.queued = false; scheduleLoad(); }
  });
}

const receiptSession=document.body?.dataset?.receiptSession;
let receiptSessionChanged=false;
function receiptSessionCurrent(){
  if(receiptSession===undefined)return true;
  if(receiptSessionChanged)return false;
  const marker=RotationTaskPresentation.sessionMarker();
  if(marker===receiptSession)return true;
  receiptSessionChanged=true;
  RT.data=null;
  document.getElementById('rtApp')?.replaceChildren();
  document.getElementById('rtModal')?.replaceChildren();
  location.reload();
  return false;
}
if(receiptSession!==undefined){
  if(window.BroadcastChannel){
    const notice=new BroadcastChannel('rotation-session-change');
    notice.onmessage=receiptSessionCurrent;
  }
  window.cookieStore?.addEventListener('change',receiptSessionCurrent);
  for(const event of ['pageshow','focus','storage'])window.addEventListener(event,receiptSessionCurrent);
  document.addEventListener('visibilitychange',receiptSessionCurrent);
  // Also covers browsers that do not deliver cookie events for a replaced cookie.
  setInterval(receiptSessionCurrent,500);
}
function connectLive() {
  let poll = null;
  try { RT.pendingConfirmation = JSON.parse(sessionStorage.getItem(formalRotation?'formalRotation.pendingConfirmation':'rotation.pendingConfirmation') || 'null'); } catch (_) { /* No persisted request. */ }
  const pollVisible = () => { if (!document.hidden && !RT.loading) scheduleLoad(); };
  const startPolling = () => { if (!poll) poll = setInterval(pollVisible, 5000); };
  if (!window.EventSource) { RT.sync = 'polling'; startPolling(); renderSyncStatus(); checkPendingConfirmation(); return; }
  const stream = screenRotation ? `${rotationScreenApi}/stream` : `/api/rotation-board/stream${personalRotation?'?personal=1':''}`;
  const source = new EventSource(portalPath(stream));
  source.onopen = () => {
    // Discard reads started before reconnect, even if their old version is higher.
    acceptedRequest = liveRequest;
    RT.sync = 'live';
    if (RT.data && !RT.data.syncEpoch) RT.data.version = -1;
    renderSyncStatus();
    scheduleLoad();
  };
  source.onmessage = event => {
    RT.sync = 'live';
    const version = Number(event.data);
    // Personal streams use epoch:personVersion; board/screen versions are global.
    if (!Number.isFinite(version) || !RT.data || version > Number(RT.data.version)) scheduleLoad();
    if (poll) { clearInterval(poll); poll = null; }
  };
  source.onerror = () => { RT.sync = 'offline'; renderSyncStatus(); startPolling(); };
  // Check the channel and request result even when no employee changes state.
  setInterval(pollVisible, 15000);
  document.addEventListener('visibilitychange', () => { if (!document.hidden) scheduleLoad(); });
  window.addEventListener('online', scheduleLoad);
  window.addEventListener('offline', () => { RT.sync = 'offline'; renderSyncStatus(); });
}

// A wheel scroll between pointerdown and dragstart can put a different card under the mouse.
let rotationMousePress=null;
function scrollRotationEdge(y){
  const edge=52;
  const distance=y<edge?y-edge:Math.max(0,y-(innerHeight-edge));
  if(!distance)return false;
  const previous=window.scrollY;
  window.scrollBy({top:Math.sign(distance)*Math.ceil(Math.abs(distance)/3),behavior:'instant'});
  return window.scrollY!==previous;
}
function rotationDragSource(element){
  if(!element)return null;
  if(element.matches('[data-daily-person],[data-daily-post]'))return dailyDragSource(element);
  return forecastDragSource(element);
}
function rotationDragSourceAtStart(event,element){
  const press=rotationMousePress;
  rotationMousePress=null;
  if(!press)return rotationDragSource(element);
  if(press.source&&press.element!==element&&press.element.isConnected){
    event.dataTransfer.setDragImage(press.element,0,0);
  }
  return press.source;
}
function clearRotationMousePress(event){
  if(event.pointerType!=='mouse')return;
  const press=rotationMousePress;
  rotationMousePress=null;
  // Scrolling before the first mousemove can suppress the browser's native dragstart.
  if(event.type!=='pointerup'||press?.source?.kind!=='daily'||!press.element.isConnected||
     Math.hypot(event.clientX-press.x,event.clientY-press.y)<=12)return;
  const pool=event.target.closest?.('[data-daily-return],[data-daily-pool]');
  if(pool)return dailyDropSource(press.source,'pool:'+(pool.dataset.dailyPool||'unseat'));
  const target=event.target.closest?.('[data-daily-slot]');
  if(target&&press.source.key!==target.dataset.dailySlot)dailyDropSource(press.source,target.dataset.dailySlot);
}
window.addEventListener('pointerup',clearRotationMousePress,true);
window.addEventListener('pointercancel',clearRotationMousePress,true);
window.addEventListener('blur',()=>{rotationMousePress=null;});

// 上次松手的延迟回调不能解除本次按压保护，否则刷新会替换正在点击的按钮。
let releasePressTimer;
document.addEventListener('pointerdown',event=>{
  clearTimeout(releasePressTimer);
  RT.pressing=true;
  if(event.pointerType!=='mouse'||event.button!==0)return;
  const element=event.target.closest?.('[data-f-post],[data-f-drag],[data-daily-person],[data-daily-post]');
  rotationMousePress={element,source:rotationDragSource(element),x:event.clientX,y:event.clientY};
},true);
document.addEventListener('pointerup', () => {
  clearTimeout(releasePressTimer);
  releasePressTimer = setTimeout(() => { RT.pressing = false; }, 150);
}, true);
document.addEventListener('pointercancel', () => {
  clearTimeout(releasePressTimer);
  RT.pressing = false;
}, true);

function startLocalTicker() {
  setInterval(() => {
    renderClock();
    renderSyncStatus();
    if (RT.modalOpen) globalThis.refreshRotationBatchDetails?.(true);
    else if (!RT.pressing) RT.render(true);
  }, 1000);
}

// ---------------------------------------------------------------- 线卡片

function personOf(pid) {
  return RT.data && RT.data.day ? RT.data.day.persons.find(p => p.pid === pid) : null;
}

function assignmentPlanText(p,n=nowMin()){
  if(!p.assign)return '';
  if(p.assign.blocked||p.departureBlocked)return '安排失效，待主管核对';
  if(p.assignmentLocked&&p.state!=='ready'&&(p.readyAt??n)-n>3)return '同行组合已固定';
  return p.assignmentLocked||p.state==='ready'||(p.readyAt??n)-n<=3+1e-9?'安排已固定':'预计安排 · 最后3分钟固定';
}
function departureForecast(people,n,compact=false){
  const list=people.filter(p=>['rest','meal'].includes(p.state)&&p.assign&&!p.entryHold).sort((a,b)=>a.assign.departAt-b.assign.departAt);
  if(!list.length)return '';
  return `<details class="rt-departure-preview" ${compact?'':'open'}><summary><span class="rt-forecast-full">餐休中的预计去向 · ${list.length}人（仅预告）</span><span class="rt-forecast-short">去向预告 ${list.length}人</span></summary><p class="field-hint">仍按原时间休息／吃饭，结束后才可确认。超过3分钟可调整，以出发前最新任务为准。</p><div class="rt-chips">${list.map(p=>`<div class="rt-chip dim"><span class="rt-nm">${esc(p.name)}</span><span class="rt-go">${goText(p)}</span><span class="rt-sub">${p.state==='meal'?'吃饭':p.breakKind==='meal_rest'?'饭后休息':'休息'}剩余 ${Math.max(0,Math.ceil((p.readyAt??n)-n))} 分钟 · ${assignmentPlanText(p,n)}</span></div>`).join('')}</div></details>`;
}

function goText(p) {
  const a = rotationAssignment(p);
  if (!a) return '';
  const destination=`→ ${esc(a.line)}${a.entryPost?' · '+esc(a.entryPost):''}`;
  if (a.mode === 'push7') return `${destination} <small>推7点 替 ${esc(a.targetName || '')}</small>`;
  if (a.mode === 'chain') return `${destination} <small>${esc(a.why || '推下班')} 替 ${esc(a.targetName || '')}</small>`;
  return destination;
}

function preparingText(kind) {
  return kind === '推7点' ? '准备休息' : kind === '推出圈' ? '准备出圈' : kind === '推病假' ? '准备病假' : kind ? '准备下班' : '';
}

function rotationMealBadge(p) {
  return p?.mealEligible && !p.ate ? '<span class="rt-badge meal">未休饭</span>' : '';
}

function badges(p) {
  const out = [];
  if(p.timingUnverified)out.push('<span class="rt-badge prep">历史时间待核实</span>');
  if(p.interruptedBreak&&['meal','meal_rest'].includes(p.interruptedBreak.kind))out.push('<span class="rt-badge meal">餐休曾中断</span>');
  const meal = rotationMealBadge(p);
  if (meal) out.push(meal);
  if (p.breakKind === 'meal_rest' && p.state === 'rest') out.push('<span class="rt-badge rest">饭后剩余休息时间</span>');
  if (p.preparing) out.push(`<span class="rt-badge prep">${preparingText(p.preparing)}</span>`);
  if (p.flags.includes('推7点下来')) out.push('<span class="rt-badge p7">推7点下来</span>');
  if (p.flags.includes('推7点') && p.state !== 'onpost') out.push('<span class="rt-badge p7">推7点</span>');
  if (p.flags.includes('送失物')) out.push('<span class="rt-badge lost">送失物</span>');
  if (p.tags.includes('嚎叫节')) out.push('<span class="rt-badge howl">嚎叫节</span>');
  return out.length ? `<span class="rt-badges">${out.join('')}</span>` : '';
}

function rotationPostRow(cls,attrs,label,person,meta){
  return `<div class="${cls}"${attrs}>${label}${person}<span class="rt-mins">${meta}</span></div>`;
}
function rotationPostShiftEnd(person){
  if(!Number.isFinite(person?.end))return '';
  const end=hm(person.end);
  return `<time class="rt-post-shift-end" datetime="${end}" title="下班时间">${end}</time>`;
}
function showsPostRotationTime(){
  return !screenRotation&&!personalRotation&&!!RT.data?.capabilities?.can_view_post_rotation_time;
}
function rotationPostEntryTime(person){
  if(!showsPostRotationTime()||!Number.isFinite(person?.entrySortAt))return '';
  const stamp=forecastClock(person.entrySortAt);
  return `<time class="rt-post-entry-time" datetime="${esc(stamp.split(' ').at(-1))}" title="排岗时记录的轮岗时间">轮岗 ${esc(stamp)}</time>`;
}
function rotationSevenBadge(person, planned = false){
  const flags = person?.flags || [];
  return (planned || flags.includes('7点岗')) && !flags.includes('推7点下来')
    ? '<span class="rt-badge p7">7点</span>' : '';
}
async function rotationSaveError(error,reload,owner){
  const conflict=error.status===409;
  const needsRead=!owner||(!owner.querySelector('form')&&(!error.status||error.status>=500));
  if(!conflict&&!needsRead){
    toast(error.message,true);
    return false;
  }
  if(owner?.isConnected)closeModal();
  toast(error.message+(conflict?'，请按最新安排重新选择':'，请核对最新安排'),true);
  try{await reload();}catch(refreshError){toast(refreshError.message,true);}
  return false;
}
function rotationDropAllowed(posts,sourcePool,targetPool,planning){
  if(targetPool&&sourcePool===targetPool&&(planning||targetPool==='other'))return false;
  if(posts.some(p=>p?.draftHold||p?.plannedHold||p?.hold)){
    toast('岗位不可调整，请先检查定岗状态',true);
    return false;
  }
  return true;
}
function rotationSevenReminder(posts){
  const names=posts.filter(p=>p?.seven).map(p=>esc(p.name));
  return names.length?`<p class="field-hint" role="status">提醒：${names.join('、')}为7点岗位，按实际班次生效，不提前计时。</p>`:'';
}
function pendingCloseTime(post){
  return post?.closedAuto?null:post?.closeAt;
}
function rotationPostScheduleLabel(post){
  const add=pendingAddTime(post);
  return [post.openExpired?'加岗已失效':post.openingStatus?'等待接替':add?'待加 '+add:'',
    pendingCloseTime(post)?post.closeAt+' 撤':''].filter(Boolean).join(' · ');
}
const ROTATION_DAY_ROLES={rotation:'轮岗',op:'OP',excluded:'不轮岗'};
function rotationRoleEditor(person,send){
  const roles=ROTATION_DAY_ROLES,pid=person.pid;
  formBox('修改当日角色',`<label>角色<select name="role">${Object.entries(roles).map(([value,label])=>`<option value="${value}" ${person.role===value?'selected':''}>${label}</option>`).join('')}</select></label><p class="field-hint">改为 OP 或不轮岗时，原岗位预排会清除。</p>`,values=>send({action:'draft_role',pid,role:values.role}),{okText:'保存角色'});
}
function rotationPlanPerson(person,post,editable){
  const held=!!(post?.draftHold||post?.plannedHold||post?.hold||post?.mode101);
  const assigned=!!post&&editable;
  return {
    movable:editable&&!held&&person.role==='rotation',
    unseat:assigned&&!held,
    hold:assigned&&!held&&post.open&&!post.closeAt,
    pool:outsideKind(person)==='病假'?'rest':'pending'
  };
}
function rotationConfirmUnseat(person,key,kind,send){
  confirmBox('移回待安排区',`清除 ${esc(person.name)} · ${esc(person.pid)} 的当日岗位预排。`,'确认移除',
    ()=>send({action:'draft_set',kind,key,pid:''}),{lockWhileSubmitting:true});
}
function rotationPostButtons({daily,post,person,pending,hold,canHold,swap,structural,closing=false}){
  const locked=hold||post.hold||post.mode101;
  const items=[];
  const add=(draft,board,label,style='secondary')=>{
    items.push(`<button type="button" class="${style}" data-${daily?draft:'f-'+board}>${label}</button>`);
  };
  add('daily-name','rename-post','修改岗位名称');
  if(!locked&&swap)add('swap-post','swap-post','交换岗位');
  if(person)add('daily-open-person','open-person','人员操作');
  if(canHold)add('daily-hold','plan-hold',hold?'取消预予定岗':'设置持续定岗');
  if(structural){
    add('daily-create-post','create-post','新建岗位');
    if(!person&&post.canDeletePost)add('daily-delete-post','delete-post','删除空岗','danger');
  }
  if(!locked&&!closing){
    if(pending){
      add('daily-open','edit-add','修改加岗时间');
      add('daily-close','plan-close','设置撤岗时间');
      add('cancel-add','schedule-post','取消待加岗','danger');
    }else if(post.open)add('daily-close','schedule-post',daily||pendingCloseTime(post)?'撤岗 / 修改撤岗时间':'撤岗','danger');
    else add('daily-open','schedule-post',daily?'加岗':'顺推加岗','primary');
    if(pendingCloseTime(post))add('daily-cancel-close','cancel-close','取消待撤岗');
  }
  return items.join('');
}
function pendingAddTime(post){
  return post.scheduledOpening!==false&&!post.openExpired&&!post.open&&!post.opened&&post.openAt?post.openAt:null;
}
function rotationLineCollapsed(line){
  return line.id==='E'&&!line.active;
}
function rotationMaxPosts(lines){
  return lines.reduce((max,line)=>line.id==='E'?max:Math.max(max,line.posts.length),0);
}
function rotationLineSpaces(line,maxPosts){
  // Only a visual divider. Never give these spaces a slot index, drop target or click action.
  if(line.id==='E'||!maxPosts||line.posts.length>=maxPosts)return '';
  return '<div class="rt-post-space" aria-hidden="true"></div>'.repeat(maxPosts-line.posts.length);
}
function lineCard(L, n, ops, view = {}) {
  if(!view.daily&&!view.readOnly)return forecastLineCard(L,n,ops,view);
  const persons = view.day?.persons || RT.data.day.persons;
  const lookup = pid => persons.find(p => p.pid === pid);
  const daily = !!view.daily, editable = daily && view.editable && !L.standby;
  const draftPosts = view.draft?.lines.find(line=>line.id===L.id)?.posts;
  const openIdx = L.posts.map((x, i) => (x.open ? i : -1)).filter(i => i >= 0);
  const exitIndex = openIdx.length ? openIdx[openIdx.length - 1] : -1;
  const collapsed = rotationLineCollapsed(L);
  const rows = collapsed ? '' : L.posts.map((x, i) => {
    let cls = 'rt-post', who, mins = '';
    if(daily){
      cls+=' rt-daily-slot'+(!x.open?' closed':'');
      const key=L.id+'#'+i,p=lookup(x.occ);
      const label=view.editable?`<button type="button" class="rt-pn rt-daily-post" data-daily-rename="${esc(key)}" ${editable?`draggable="true" data-daily-post="${esc(key)}"`:''} aria-label="${esc(x.name)}，岗位操作">${esc(x.name)}</button>`:`<span class="rt-pn">${esc(x.name)}</span>`;
      const plannedSeven=p?.start===420&&!p.sevenReplaced;
      const schedule=rotationPostScheduleLabel(x);
      let status=x.open?(p?'预排':'空岗'):p?'预排 · 未开岗':'';
      if(draftPosts?.[i]?.draftHold)status='预予定岗';
      else if(schedule){cls+=' rt-has-plan-time';status=esc(schedule);}
      else if(!x.open)cls+=p?' rt-unopened':' rt-unopened rt-unassigned';
      const who=p?.name||(status?'空岗':'未开岗');
      const personName=esc(who)+(p?.state==='onpost'?rotationPostEntryTime(p):'')+rotationPostShiftEnd(p)+rotationSevenBadge(p,plannedSeven);
      const person=view.editable?`<button type="button" class="rt-who-name rt-daily-person" draggable="${!!p&&!x.plannedHold}" data-daily-person="${esc(key)}" aria-label="${esc(who)}，${p?'人员操作':'岗位操作'}" aria-haspopup="dialog">${personName}</button>`:`<span class="rt-who-name">${personName}</span>`;
      return rotationPostRow(cls,editable?` data-daily-slot="${esc(key)}"`:'',label,person,status);
    }
    if (!L.active) { cls += ' closed'; who = '待命'; }
    else if(x.prearranged){const p=lookup(x.occ);who=esc(p?.name||x.occ)+rotationPostShiftEnd(p)+rotationSevenBadge(p,!!x.seven&&p?.start===420);mins=`${hm(p?.start)} 开始`;}
    else if (!x.open) { cls += ' closed'; who = x.openAt && !x.opened ? `${esc(x.openAt)} 开` : '未开'; }
    else if (!x.occ && x.openingStatus) { cls += ' pending-add'; who = x.openingStatus==='preparing'?'准备加岗':'匹配中'; }
    else if (!x.occ) { cls += ' vacant'; who = '空岗'; }
    else {
      const p = lookup(x.occ);
      who = esc(p ? p.name : x.occ);
      if (p?.state === 'onpost') who += rotationPostEntryTime(p)+rotationPostShiftEnd(p);
      who += rotationSevenBadge(p);
      if (p && p.preparing) { cls += ' prep'; who += `<span class="rt-badge prep">${preparingText(p.preparing)}</span>`; }
      if (p && p.state === 'notyet') mins = `${hm(p.start)} 开始`;
      if(p?.waitingReplacement)who+='<span class="rt-badge prep">待接替下班 · 留守</span>';
      if(p?.timingUnverified)who+='<span class="rt-badge prep">历史时间待核实</span>';
    }
    if(x.hold){cls+=' holding';who+=`<span class="rt-badge post-hold">${x.hold101?'101':'定岗'} · ${hm(Math.floor(x.hold.since))}起</span>`;}
    if (i === exitIndex) cls += ' exit';
    return rotationPostRow(cls+(x.hold101?' holding101':''),'',`<span class="rt-pn">${esc(x.name)}</span>`,`<span class="rt-who-name">${who}</span>`,mins);
  }).join('')+rotationLineSpaces(L,view.maxPosts);
  const occupied = L.posts.filter(x => x.open && x.occ).length;
  const opened = L.posts.filter(x => x.open).length;
  const head = daily&&view.editable ? ` data-daily-line="${esc(L.id)}" tabindex="0" role="button" aria-label="${esc(L.id)}线预排操作" title="点击或右键设置线路预排"` : '';
  const status = collapsed?'未开线':daily?`${opened}/${L.posts.length} 岗`:L.active?`${occupied}/${opened} 岗`:'待命线';
  if(head&&!collapsed){
    return `<div class="rt-line${L.active?'':' off'}"><div class="rt-line-head rt-phone-line-head g-${esc(L.group||'')}">
      <div class="rt-phone-line-menu"${head}><span class="rt-lid">${rotationDutyIcon(L.id,'line-glyph')}${esc(L.id)}</span><span>${status}</span></div>
      <button type="button" class="rt-phone-line-toggle" data-daily-toggle="${esc(L.id)}" aria-label="${esc(L.id)}线展开或收起" hidden></button>
    </div>${rows}</div>`;
  }
  return `<div class="rt-line${L.active ? '' : ' off'}${collapsed?' is-collapsed':''}"><div class="rt-line-head g-${esc(L.group || '')}"${head}><span class="rt-lid">${rotationDutyIcon(L.id, 'line-glyph')}${esc(L.id)}</span><span>${status}</span></div>${rows}</div>`;
}

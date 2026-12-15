import { api, json } from './api.js';
import { beginViewRequest } from './context.js';
import { esc } from './format.js';
import { gotoTab, menuItems, mickeyHeadPath, navIcon, refreshActionBadge } from './navigation.js';
import { backPersonal, personalEntry, pushPersonal, updatePersonal } from './personal-history.js';
import { app, state } from './state.js';
import { toast } from './toast.js';

export const guestLetterApi = '/api/guest-letters';
export const guestRewardLabels = {
  waiting_stock: '待补货', ready: '待抽奖', drawn: '待领取', issued: '已领取', cancelled: '已取消',
};

const awardLocks = new Set();
let nextPage = null;

export function guestScoreLabel(pr) {
  if (!pr) return '';
  if (pr.status === 'credited' || Number(pr.points) > 0) return `表扬信 +${Number(pr.points)} 分`;
  if (pr.status === 'monthly_limit') return pr.reason || '本月已有表扬信登记';
  return pr.reason || '本次未计入 PR';
}

export function guestStamp(value) {
  if (!value) return '—';
  const raw = String(value);
  if (/^\d{4}-\d{2}-\d{2}$/.test(raw)) return raw;
  const date = new Date(raw);
  if (Number.isNaN(date.valueOf())) return raw.slice(0, 16).replace('T', ' ');
  return new Intl.DateTimeFormat('sv-SE', {
    timeZone: 'Asia/Shanghai', year: 'numeric', month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit',
  }).format(date);
}

export function guestPager(data, target) {
  const totalPages = Math.ceil(Number(data.total || 0) / Number(data.page_size || 50));
  if (totalPages < 2) return '';
  const page = Number(data.page || 1);
  return `<div class="actions guest-page-controls" aria-label="翻页">
    <button type="button" class="secondary" ${target}="${page - 1}" ${page <= 1 ? 'disabled' : ''}>上一页</button>
    <span>${page} / ${totalPages}</span>
    <button type="button" class="secondary" ${target}="${page + 1}" ${page >= totalPages ? 'disabled' : ''}>下一页</button>
  </div>`;
}

export function openGuestLetters(page = 'all', returnTab = '') {
  if(returnTab==='home'){
    const selected=Number(page)||null;
    pushPersonal(selected?'guestLetter':'guestList',{pane:selected?'all':page,page:1,selected});
  }
  nextPage = { page, returnTab };
  gotoTab('guestLetters');
}

export async function mountGuestLetterHome(host, request) {
  if (!host || !state.me.guest_letter_access) return;
  const draw = (item, unreadCount) => {
    const latest = unreadCount && item?.is_read ? null : item;
    const note = latest?.title || (unreadCount ? '查看未读来信' : '阅读游客来信和我的收藏');
    host.innerHTML = `<button type="button" class="guest-home-entry">
      ${navIcon('guestLetters')}
      <span class="guest-home-copy"><strong>游客来信</strong><small>${esc(note)}</small></span>
      ${unreadCount ? `<span class="badge">${esc(unreadCount)} 封未读</span>` : ''}${navIcon('chevron')}
    </button>`;
    host.querySelector('button').onclick = () => openGuestLetters(latest ? latest.id : 'all', 'home');
  };
  draw();
  try {
    const data = await api(`${guestLetterApi}?page_size=1`);
    if (request.isCurrent() && host.isConnected) draw(data.items?.[0], data.unread_count);
  } catch (error) {
    if (error.name === 'AbortError') return;
    // The archive remains reachable if the summary request is unavailable.
  }
}

function rewardCard(reward, code) {
  const { id, title, status, prize_name: prize } = reward;
  const draw = status === 'ready' ? `<button type="button" class="primary" data-guest-draw="${esc(id)}">抽奖</button>` : '';
  const reveal = status === 'drawn' ? `<button type="button" class="${code ? 'secondary' : 'primary'}" data-guest-code="${esc(id)}">${code ? '更新领取码' : '出示领取码'}</button>` : '';
  const details = reward.pr?.status === 'credited' && reward.pr.record_id && menuItems().some(([tab]) => tab === 'home') ? `<button type="button" class="secondary" data-guest-pr-record="${esc(id)}">查看 PR 记录</button>` : '';
  const actions = draw + reveal + details;
  return `<article class="guest-card guest-reward" data-guest-reward-id="${esc(id)}">
    <div class="guest-card-head"><h3>游客来信奖励</h3><span class="badge ${status === 'waiting_stock' ? 'warn' : ''}">${esc(guestRewardLabels[status] || status)}</span></div>
    <p>${esc(title)}</p>
    <p class="guest-score-line">${esc(guestScoreLabel(reward.pr))}</p>
    ${prize ? `<p><strong>${esc(prize)}</strong>${status === 'drawn' ? '　领取地点 礼仪奖品仓库' : ''}</p>` : ''}
    ${status === 'waiting_stock' ? '<p class="field-hint">补货后会发放抽奖资格。</p>' : ''}
    ${status === 'cancelled' ? '<p class="field-hint">此奖励已取消，如需核对请联系礼仪 GSM。</p>' : ''}
    ${status === 'drawn' && code ? `<div class="guest-claim-code" role="status"><span>向礼仪 GSM 出示</span><strong>${esc(code.code)}</strong><small>有效至 ${esc(guestStamp(code.expires_at))}</small></div>` : ''}
    ${actions ? `<div class="actions">${actions}</div>` : ''}</article>`;
}

export function mountGuestRewards(host, request, { includeCompleted = false, showEmpty = false, initialPage = 1, onPage } = {}) {
  if (!host || !state.me.guest_letter_access) return;
  const codes = new Map();
  let sequence = 0;
  let page = initialPage;
  let items = [];
  let pagination = {};
  const alive = () => request.isCurrent() && host.isConnected;

  function paint(focusId) {
    if (!alive()) return;
    const visible = items.filter(row => includeCompleted || ['waiting_stock', 'ready', 'drawn'].includes(row.status));
    host.innerHTML = `<div class="guest-stack">${visible.map(row => rewardCard(row, codes.get(row.id))).join('') || (showEmpty ? '<p class="empty">暂无来信奖励</p>' : '')}${guestPager(pagination, 'data-guest-reward-page')}</div>`;
    if (focusId != null) {
      const card = [...host.querySelectorAll('[data-guest-reward-id]')].find(node => node.dataset.guestRewardId === String(focusId));
      card?.querySelector('button')?.focus({ preventScroll: true });
    }
  }

  async function load(focusId) {
    const serial = ++sequence;
    try {
      const data = await api(`${guestLetterApi}/me/rewards?page=${page}&page_size=20${includeCompleted ? '' : '&active=true'}`);
      if (!alive() || serial !== sequence) return;
      pagination = data;
      items = data.items || [];
      paint(focusId);
    } catch (error) {
      if (!alive() || error.name === 'AbortError' || serial !== sequence) return;
      host.innerHTML = `<div class="guest-card"><p class="error" role="alert">${esc(error.message)}</p><button type="button" class="secondary" data-guest-reward-retry>重试来信奖励</button></div>`;
    }
  }

  host.onclick = async event => {
    const button = event.target.closest('button');
    if (!button || !host.contains(button)) return;
    if (button.dataset.guestRewardPage) {
      page = Number(button.dataset.guestRewardPage);
      onPage?.(page);
      await load();
      return;
    }
    if ('guestRewardRetry' in button.dataset) {
      await load();
      return;
    }
    if (button.dataset.guestPrRecord) {
      const record = items.find(item => String(item.id) === button.dataset.guestPrRecord);
      if (record?.pr?.record_id) {
        state.guestRecognitionFocus = { id: record.pr.record_id, month: record.recognition_date?.slice(0, 7) };
        gotoTab('home');
      }
      return;
    }
    const { guestDraw, guestCode } = button.dataset;
    const id = guestDraw || guestCode;
    if (!id || awardLocks.has(id)) return;
    button.disabled = true;
    awardLocks.add(id);
    try {
      const result = await api(`${guestLetterApi}/me/rewards/${encodeURIComponent(id)}/${guestDraw ? 'draw' : 'code'}`, { method: 'POST' });
      if (guestDraw) {
        items = items.map(item => String(item.id) === id ? result : item);
        paint(id);
        void refreshActionBadge();
      } else if (alive()) {
        const item = items.find(row => String(row.id) === id);
        if (item && item.status === 'drawn') codes.set(item.id, result);
        paint(id);
      }
    } catch (error) {
      if (alive()) {
        toast(error.message, true);
        await load(id);
      }
    } finally {
      awardLocks.delete(id);
      button.disabled = false;
    }
  };
  return load();
}

function renderReceipts(items) {
  return items.map(row => `<article class="guest-card" data-guest-receipt="${esc(row.receipt_id || row.id)}">
    <div class="guest-card-head"><h3>${esc(row.prize_name)} × ${esc(row.quantity || 1)}</h3><span class="badge ok">已领取</span></div>
    <p>${esc(row.title)}</p><p class="field-hint">${esc(guestStamp(row.issued_at))}${row.receipt_no ? `　领取单号 ${esc(row.receipt_no)}` : ''}</p>
  </article>`).join('') || '<p class="empty">暂无已领取的奖品</p>';
}

function renderLetterList(items) {
  return items.map(item => `<button type="button" class="guest-list-entry" data-guest-letter-id="${esc(item.id)}">
    <span class="guest-entry-copy"><strong>${esc(item.title)}</strong><small>${item.teams?.length ? esc(item.teams.join('、')) + '　' : ''}${esc(guestStamp(item.published_at).slice(0, 10))}</small></span>
    ${item.is_read ? '' : '<span class="badge">未读</span>'}${navIcon('chevron')}</button>`).join('');
}

const letterEnvelopeBack = `<div class="guest-fold-envelope guest-fold-envelope-back" aria-hidden="true">
  <span class="guest-fold-envelope-lining"></span><span class="guest-fold-flap"></span>
</div>`;
const letterEnvelopeFront = `<div class="guest-fold-envelope guest-fold-envelope-front" aria-hidden="true">
  <span class="guest-fold-pocket"></span><span class="guest-fold-flap"></span>
  <span class="guest-fold-address">致 FZ 团队</span>
  <span class="guest-fold-stamp"><i></i></span><span class="guest-fold-seal"><i></i></span>
</div>`;

function renderLetterPaper(item, { opening, playback, staged }) {
  const body = item.body || '';
  const paragraphBreak = /\r?\n[\t ]*\r?\n/.exec(body);
  const firstParagraph = paragraphBreak ? body.slice(0, paragraphBreak.index) : body;
  const continuation = paragraphBreak ? body.slice(paragraphBreak.index + paragraphBreak[0].length) : '';

  const motionClass = staged ? ' guest-letter-staged' : (opening ? ' guest-letter-opening' : '');
  return `<article class="guest-paper guest-letter-detail${motionClass}${playback ? ' guest-letter-playback' : ''}" aria-label="游客来信原文">
    ${opening ? letterEnvelopeBack : ''}
    <div class="guest-fold-sheet">
      <div class="guest-fold-face guest-fold-first">
        ${item.teams?.length ? `<p class="guest-paper-meta">致谢团队　${esc(item.teams.join('、'))}</p>` : ''}
        <h3 class="guest-fold-title">${esc(item.title)}</h3>
      </div>
      <div class="guest-fold-hinge guest-fold-middle">
        <div class="guest-fold-face guest-fold-message"><p class="guest-paper-body">${esc(firstParagraph)}</p></div>
        <div class="guest-fold-hinge guest-fold-last">
          <div class="guest-fold-face guest-fold-signoff">
            ${continuation ? `<p class="guest-paper-body">${esc(continuation)}</p>` : ''}
            <p class="guest-paper-meta">${esc(guestStamp(item.published_at).slice(0, 10))}${item.publisher_name ? `　${esc(item.publisher_name)} 发布` : ''}</p>
          </div>
        </div>
      </div>
    </div>
    ${opening ? letterEnvelopeFront : ''}
  </article>`;
}

function renderLetter(item, { opening = false, playback = false, staged = false, justLiked = false } = {}) {
  return `<section class="guest-stack"><div class="actions">
    <button type="button" class="secondary" data-guest-letter-back>返回来信列表</button>
    <button type="button" class="secondary guest-letter-replay" data-guest-letter-replay>播放开信动画</button>
  </div>
    ${renderLetterPaper(item, { opening, playback, staged })}
    <div class="actions" aria-label="来信互动">
      <button type="button" class="secondary guest-letter-like${justLiked ? ' guest-like-celebrate' : ''}" data-guest-like aria-pressed="${item.liked ? 'true' : 'false'}">
        <svg class="guest-mickey" viewBox="0 0 36 36" aria-hidden="true" focusable="false">
          <path class="guest-mickey-outline" d="${mickeyHeadPath}"/>
          <path class="guest-mickey-pencil" d="M12.1 30.3Q17.3 32.8 23.4 30"/>
          <path class="guest-mickey-spark" d="m16.3 7-1.1-3m5.1 3 1.4-3"/>
        </svg>
        <span>${item.liked ? '已点赞' : '点赞'} ${esc(item.like_count || 0)}</span>
      </button>
      <button type="button" class="secondary" data-guest-save aria-pressed="${item.saved ? 'true' : 'false'}">${item.saved ? '已收藏' : '收藏'}</button>
    </div></section>`;
}

function scrollLetterIntoView(detail) {
  const { top, bottom, height } = detail.getBoundingClientRect();
  if (top >= 0 && bottom <= window.innerHeight) return;
  detail.scrollIntoView({ block: height < window.innerHeight ? 'center' : 'start', behavior: 'instant' });
}

function replayLetterOpening(detail) {
  if (!detail.querySelector('.guest-fold-envelope-back')) {
    detail.insertAdjacentHTML('afterbegin', letterEnvelopeBack);
    detail.insertAdjacentHTML('beforeend', letterEnvelopeFront);
  }
  scrollLetterIntoView(detail);
  detail.classList.remove('guest-letter-opening', 'guest-letter-playback', 'guest-letter-staged');
  // Flush the reset so a second click also starts at the sealed envelope.
  void detail.offsetWidth;
  detail.classList.add('guest-letter-opening', 'guest-letter-playback');
}

export async function renderGuestLetters() {
  const request = beginViewRequest();
  const saved = personalEntry();
  const tracked = saved?.screen==='guestList' || saved?.screen==='guestLetter';
  const launch = nextPage || { page: 'all', returnTab: tracked?'home':'' };
  nextPage = null;
  let pane = ['all', 'saved', 'rewards', 'receipts'].includes(launch.page) ? launch.page : 'all';
  let selected = Number.isSafeInteger(Number(launch.page)) && Number(launch.page) > 0 ? Number(launch.page) : null;
  let page = tracked ? saved.page : 1;
  if(tracked){pane=saved.pane;selected=saved.selected;}
  let sequence = 0;
  let activeItem = null;

  if (!request.write(`<div class="guest-workspace section-gap">
    <section class="panel guest-heading"><div><h2>游客来信</h2><p>来自游客的感谢，分享给每一位演职人员。</p></div>
      ${launch.returnTab ? `<button type="button" class="secondary" data-guest-return>${launch.returnTab === 'home' ? '返回个人中心' : '返回今日工作'}</button>` : ''}</section>
    <section class="panel guest-panel"><nav class="guest-tabs" aria-label="游客来信">
      <button type="button" data-guest-letter-tab="all">全部来信</button><button type="button" data-guest-letter-tab="saved">我的收藏</button>
      <button type="button" data-guest-letter-tab="rewards">我的奖励</button><button type="button" data-guest-letter-tab="receipts" data-guest-receipts>我的领取记录</button>
    </nav><div class="guest-pane" data-guest-letter-content></div></section></div>`)) return;
  if(state.me.admin_features){
    app.querySelectorAll('[data-guest-letter-tab="rewards"],[data-guest-letter-tab="receipts"]').forEach(el=>el.remove());
    if(!['all','saved'].includes(pane))pane='all';
  }
  const host = app.querySelector('[data-guest-letter-content]');
  const localTrial = ['local', 'test'].includes(document.body.dataset.runtimeEnvironment);
  const alive = serial => request.isCurrent() && host.isConnected && serial === sequence;
  app.querySelector('[data-guest-return]')?.addEventListener('click', () => {
    if(!tracked || !backPersonal('home'))gotoTab(launch.returnTab);
  });

  async function load() {
    const serial = ++sequence;
    activeItem = null;
    const currentHost = document.createElement('div');
    currentHost.innerHTML = '<p class="field-hint" role="status">正在加载…</p>';
    host.replaceChildren(currentHost);
    for (const tab of app.querySelectorAll('[data-guest-letter-tab]')) {
      const active = tab.dataset.guestLetterTab === pane;
      tab.className = active ? 'primary' : 'secondary';
      tab.setAttribute('aria-pressed', String(active));
    }
    try {
      if (pane === 'rewards') {
        await mountGuestRewards(currentHost, request, { includeCompleted: true, showEmpty: true, initialPage:page,
          onPage:value=>{page=value;updatePersonal('guestList',{page});} });
        return;
      }
      if (pane === 'receipts') {
        const data = await api(`${guestLetterApi}/me/receipts?page=${page}&page_size=20`);
        if (alive(serial)) currentHost.innerHTML = `<div class="guest-stack">${renderReceipts(data.items || [])}${guestPager(data, 'data-guest-list-page')}</div>`;
        return;
      }
      if (selected) {
        const path = `${guestLetterApi}/${encodeURIComponent(selected)}`;
        const item = await api(path);
        if (!alive(serial)) return;
        activeItem = item;
        const opening = !item.is_read;
        // In local trials, opening the unread letter is the playback gesture.
        const playback = opening && localTrial;
        const staged = opening && matchMedia('(max-width: 680px)').matches
          && (playback || !matchMedia('(prefers-reduced-motion: reduce)').matches);
        currentHost.innerHTML = renderLetter(item, { opening, playback, staged });
        if (playback) scrollLetterIntoView(currentHost.querySelector('.guest-letter-detail'));
        if (staged) {
          const detail = currentHost.querySelector('.guest-letter-detail');
          // Let the phone paint the closed envelope before starting the animation clock.
          requestAnimationFrame(() => requestAnimationFrame(() => {
            if (alive(serial)) detail.classList.replace('guest-letter-staged', 'guest-letter-opening');
          }));
        }
        if (opening) await api(`${path}/read`, { method: 'POST' });
        return;
      }
      const data = await api(`${guestLetterApi}?page=${page}&page_size=20${pane === 'saved' ? '&saved=true' : ''}`);
      if (alive(serial)) currentHost.innerHTML = `<div class="guest-stack">${renderLetterList(data.items || []) || `<p class="empty">${pane === 'saved' ? '暂无收藏的来信' : '暂无游客来信'}</p>`}${guestPager(data, 'data-guest-list-page')}</div>`;
    } catch (error) {
      if (!alive(serial) || error.name === 'AbortError') return;
      if (activeItem) toast(error.message, true);
      else currentHost.innerHTML = `<p class="error" role="alert">${esc(error.message)}</p><button type="button" class="secondary" data-guest-list-retry>重试</button>`;
    }
  }

  app.querySelectorAll('[data-guest-letter-tab]').forEach(button => {
    button.onclick = () => {
      const previous=selected?'guestLetter':'guestList';
      pane = button.dataset.guestLetterTab; selected = null; page = 1;
      updatePersonal(previous,{screen:'guestList',pane,selected,page});
      void load();
    };
  });
  host.addEventListener('click', async event => {
    const button = event.target.closest('button');
    if (!button || !host.contains(button)) return;
    if ('guestLetterReplay' in button.dataset) {
      const detail = host.querySelector('.guest-letter-detail');
      if (detail) replayLetterOpening(detail);
    } else if (button.dataset.guestLetterId) {
      selected = Number(button.dataset.guestLetterId);
      if(tracked)pushPersonal('guestLetter',{pane,selected,page});
      await load();
    } else if ('guestLetterBack' in button.dataset || 'guestListRetry' in button.dataset || button.dataset.guestListPage) {
      if ('guestLetterBack' in button.dataset) {
        if(tracked && backPersonal('guestList'))return;
        selected = null;
        updatePersonal('guestLetter',{screen:'guestList',pane,page,selected});
      }
      if (button.dataset.guestListPage) page = Number(button.dataset.guestListPage);
      if(!selected)updatePersonal('guestList',{page});
      await load();
    } else if (activeItem && ('guestLike' in button.dataset || 'guestSave' in button.dataset)) {
      const flag = 'guestLike' in button.dataset ? 'like' : 'save';
      const serial = sequence;
      const target = host.firstElementChild;
      target.querySelectorAll('[data-guest-like],[data-guest-save]').forEach(control => { control.disabled = true; });
      try {
        const result = await api(`${guestLetterApi}/${encodeURIComponent(activeItem.id)}/${flag}`, json('PUT', { active: !(flag === 'like' ? activeItem.liked : activeItem.saved) }));
        if (alive(serial)) {
          activeItem = result;
          target.innerHTML = renderLetter(result, { justLiked: flag === 'like' && result.liked });
          target.querySelector(`[data-guest-${flag}]`)?.focus({ preventScroll: true });
        }
      } catch (error) {
        if (alive(serial)) toast(error.message, true);
      } finally {
        target.querySelectorAll('[data-guest-like],[data-guest-save]').forEach(control => { control.disabled = false; });
      }
    }
  });
  await load();
}

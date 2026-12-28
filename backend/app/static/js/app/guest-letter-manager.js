import { api, json } from './api.js';
import { beginViewRequest } from './context.js';
import { confirmModal, promptModal } from './dialogs.js';
import { esc, portalPath, today } from './format.js';
import { guestLetterApi, guestPager, guestRewardLabels, guestScoreLabel, guestStamp } from './guest-letters.js';
import { newSubmissionKey, withSubmitLock } from './submission.js';
import { app, state } from './state.js';
import { toast } from './toast.js';

const base = `${guestLetterApi}/admin`;
const drafts = new Map();
const ledgerLabels = { ...guestRewardLabels, issued: '已核销出库' };

function statusBadge(status) {
  const tone = status === 'issued' ? 'ok' : status === 'waiting_stock' ? 'warn' : '';
  return `<span class="badge ${tone}">${esc(ledgerLabels[status] || status)}</span>`;
}

function draftForUser() {
  if (!drafts.has(state.me.id)) {
    drafts.set(state.me.id, { title: '', body: '', recognition_date: today(), occurred_attraction_id: '', teams: [], people: new Map(), key: newSubmissionKey(), pending: null });
  }
  return drafts.get(state.me.id);
}

function previewRows(rows) {
  if (!rows.length) return '<p>本封只展示团队荣誉。</p>';
  return `<div class="guest-stack">${rows.map(row => `<div class="guest-admin-row">
    <strong>${esc(row.employee_name)}　${esc(row.employee_no)}</strong>
    <span>${esc(guestScoreLabel(row.pr))}</span>${statusBadge(row.reward_status)}
  </div>`).join('')}</div>`;
}

function employeeLabel(person) {
  return `${esc(person.name)}　${esc(person.employee_no || '')}${person.team || person.role ? `<small>${esc(person.team || '')}${person.team && person.role ? '　' : ''}${esc(person.role || '')}</small>` : ''}`;
}

function bindingSearch(host, owner, path, draw) {
  let serial = 0;
  let timer;
  function search(event) {
    const key = event.target.value.trim().replace(/^[@＠]\s*/, '');
    const current = ++serial;
    clearTimeout(timer);
    if (!key) { draw([]); return; }
    timer = setTimeout(async () => {
      if (!owner() || !host.isConnected || serial !== current) return;
      try {
        const result = await api(`${path}?q=${encodeURIComponent(key)}`);
        if (owner() && host.isConnected && current === serial) draw(result.items || [], true);
      } catch (error) {
        if (owner() && host.isConnected && current === serial && error.name !== 'AbortError') draw([], true, error.message);
      }
    }, 180);
  }
  host.addEventListener('input', search);
}

function renderPublishForm(draft) {
  const options = (state.options.recognition_venues || []).map(item => `<option value="${esc(item.id)}" ${String(item.id) === draft.occurred_attraction_id ? 'selected' : ''}>${esc(item.name)}</option>`).join('');
  if (draft.pending) return `<section class="guest-card" aria-label="发布状态"><h3>发布结果待确认</h3><p>标题 ${esc(draft.pending.title)}</p>
    <div class="actions"><button type="button" class="primary" data-guest-publish-retry>核对发布结果</button></div></section>`;
  return `<form class="form-stack guest-admin-form" data-guest-publish-form>
    <div class="guest-paper guest-publish-paper">
      <h3>游客来信原文</h3>
      <label>标题<input name="title" value="${esc(draft.title)}" maxlength="100" required></label>
      <label>来信正文<textarea name="body" maxlength="4000" rows="5" required>${esc(draft.body)}</textarea></label>
    </div>
    <div class="grid two guest-field-grid">
      <label>认可日期<input type="date" name="recognition_date" value="${esc(draft.recognition_date)}" max="${today()}" required></label>
      <label>发生景点<select name="occurred_attraction_id"><option value="">请选择</option>${options}</select></label>
    </div>
    <section class="guest-card">
      <h3>致谢团队</h3><p class="field-hint">可添加多个团队，随来信展示。</p>
      <div class="guest-input-action"><input data-guest-team aria-label="团队名称" maxlength="100" placeholder="输入团队名称"><button type="button" class="secondary" data-guest-team-add>添加团队</button></div>
      <div class="guest-selected" data-guest-team-list></div>
    </section>
    <section class="guest-card">
      <h3>获认可人员</h3><p class="field-hint">按来信原文点选，可选多人；集体表扬可留空。</p>
      <label>姓名或员工号<input data-guest-candidate-search type="search" autocomplete="off" placeholder="例如 @姓名 或 员工号"></label>
      <div class="guest-candidate-list" data-guest-candidates></div>
      <div class="guest-selected" data-guest-nominees aria-live="polite"></div>
    </section>
    <div class="actions"><button type="submit" class="primary">预览发布</button></div>
  </form>`;
}

function publishSnapshot(draft) {
  return {
    title: draft.title.trim(), body: draft.body.trim(), teams: [...draft.teams],
    employee_ids: [...draft.people.keys()], recognition_date: draft.recognition_date,
    occurred_attraction_id: draft.occurred_attraction_id ? Number(draft.occurred_attraction_id) : null,
  };
}

function managerRows(rows, { allowCancel = true, showScore = false } = {}) {
  if (!rows.length) return '<p class="empty">没有符合条件的记录</p>';
  return `<div class="guest-stack">${rows.map(row => `<article class="guest-card" data-guest-ledger-row="${esc(row.id)}">
    <div class="guest-card-head"><h3>${esc(row.employee_name)}　<span class="field-hint">${esc(row.employee_no)}</span></h3>${statusBadge(row.status)}</div>
    <p>${esc(row.title)}</p>
    ${showScore && row.pr ? `<p class="guest-score-line">${esc(guestScoreLabel(row.pr))}</p>` : ''}
    <p class="field-hint">${row.prize_name ? `${esc(row.prize_name)} × ${esc(row.quantity || 1)}　` : ''}${row.issued_at || row.cancelled_at ? esc(guestStamp(row.issued_at || row.cancelled_at)) : ''}</p>
    ${row.receipt_no ? `<p>领取单号 ${esc(row.receipt_no)}</p>` : ''}
    ${row.cancel_reason ? `<p class="field-hint">取消原因 ${esc(row.cancel_reason)}</p>` : ''}
    ${row.receipt_id || (allowCancel && ['waiting_stock', 'ready', 'drawn'].includes(row.status)) ? `<div class="actions">
      ${row.receipt_id ? `<a class="download-link" download href="${esc(portalPath(`${base}/receipts/${encodeURIComponent(row.receipt_id)}.pdf`))}">下载 PDF 凭据</a>` : ''}
      ${allowCancel && ['waiting_stock', 'ready', 'drawn'].includes(row.status) ? `<button type="button" class="secondary" data-guest-cancel="${esc(row.id)}">取消奖励</button>` : ''}</div>` : ''}
  </article>`).join('')}</div>`;
}

export async function renderGuestLetterManage() {
  const request = beginViewRequest();
  const draft = draftForUser();
  const publish=!state.me.admin_features||state.me.admin_features.includes('publish');
  const reward=!state.me.admin_features||state.me.admin_features.includes('reward');
  let pane = publish?'publish':'warehouse';
  let requestSerial = 0;
  let writeBusy = false;
  let ledgerPage = 1;
  let lettersPage = 1;
  let ledgerFilters = { q: '', date: '', status: '' };
  let matched = null;
  let verifiedCode = '';
  let publishResult = null;

  if (!request.write(`<div class="guest-workspace section-gap">
    <section class="panel guest-heading"><div><h2>游客来信管理</h2><p>${state.me.admin_features?'ADMIN':'礼仪 GSM'}</p></div></section>
    <section class="panel guest-panel"><nav class="guest-tabs" aria-label="游客来信管理">
    <button type="button" data-guest-manage-tab="publish">来信发布</button>
    <button type="button" data-guest-manage-tab="warehouse">奖品仓库</button>
    <button type="button" data-guest-manage-tab="ledger">领取台账</button></nav>
    <div class="guest-pane" data-guest-manage-content></div></section></div>`)) return;
  if(!publish)app.querySelector('[data-guest-manage-tab="publish"]').remove();
  if(!reward)app.querySelector('[data-guest-manage-tab="warehouse"]').remove();
  const host = app.querySelector('[data-guest-manage-content]');
  const alive = () => request.isCurrent() && host.isConnected;

  function setWriteBusy(value) {
    writeBusy = value;
    if (alive()) app.querySelectorAll('[data-guest-manage-tab]').forEach(tab => { tab.disabled = value; });
  }

  function failure(error) {
    if (alive() && error.name !== 'AbortError') toast(error.message, true);
  }

  function showLoadError(error) {
    host.innerHTML = `<p class="error" role="alert">${esc(error.message)}</p><button type="button" class="secondary" data-guest-admin-retry>重试</button>`;
  }

  async function sendPublication(payload) {
    if (writeBusy) return;
    setWriteBusy(true);
    draft.pending = payload;
    try {
      const result = await api(`${base}/publish`, json('POST', payload));
      Object.assign(draft, { title: '', body: '', recognition_date: today(), occurred_attraction_id: '', teams: [], people: new Map(), key: newSubmissionKey(), pending: null });
      publishResult = result;
      if (alive()) toast(result.duplicate ? '已找到此前发布记录' : '来信已发布');
    } catch (error) {
      if (error.status) draft.pending = null;
      failure(error);
    } finally {
      setWriteBusy(false);
      if (alive() && pane === 'publish') paintPublish();
    }
  }

  function paintPublish() {
    if (publishResult) {
      const letter = publishResult.letter || {};
      host.innerHTML = `<section class="guest-card" aria-label="发布结果"><div class="guest-card-head"><h3>${esc(letter.title || '来信已发布')}</h3><span class="badge ok">全员可见</span></div>
      ${publishResult.rewards?.length ? managerRows(publishResult.rewards, { allowCancel: false, showScore: true }) : '<p>本封已发布团队荣誉。</p>'}<div class="actions"><button type="button" class="primary" data-guest-continue>继续写来信</button></div></section>`;
      return;
    }
    host.innerHTML = renderPublishForm(draft);
    const form = host.querySelector('[data-guest-publish-form]');
    if (!form) return;
    const teams = form.querySelector('[data-guest-team-list]');
    const nominees = form.querySelector('[data-guest-nominees]');
    const candidatesHost = form.querySelector('[data-guest-candidates]');
    let candidates = [];
    let queried = false;
    let candidateError = '';

    function paintSelections() {
      form.elements.occurred_attraction_id.required = draft.people.size > 0;
      teams.innerHTML = draft.teams.map((label, index) => `<button type="button" class="secondary" data-guest-team-remove="${index}" aria-label="移除团队 ${esc(label)}">${esc(label)} ×</button>`).join('');
      nominees.innerHTML = draft.people.size ? [...draft.people.values()].map(person => `<button type="button" class="secondary" data-guest-nominee-remove="${esc(person.id)}" aria-label="移除 ${esc(person.name)}">${esc(person.name)} ×</button>`).join('') : '<span class="field-hint">尚未点选员工</span>';
      candidatesHost.innerHTML = candidates.map(person => `<button type="button" class="secondary" data-guest-candidate-id="${esc(person.id)}" ${draft.people.has(Number(person.id)) ? 'disabled' : ''}>${employeeLabel(person)}</button>`).join('') || (queried ? `<p class="${candidateError ? 'error' : 'field-hint'}">${esc(candidateError || '没有找到符合条件的员工')}</p>` : '');
    }

    function addTeam() {
      const input = form.querySelector('[data-guest-team]');
      const label = input.value.trim();
      if (!label) return;
      if (draft.teams.includes(label)) { input.value = ''; input.focus(); return; }
      if (draft.teams.length === 20) { toast('最多添加 20 个致谢团队', true); return; }
      draft.teams.push(label);
      input.value = '';
      paintSelections();
      input.focus();
    }

    bindingSearch(form.querySelector('[data-guest-candidate-search]'), () => alive() && pane === 'publish', `${base}/candidates`, (rows, searched = false, error = '') => {
      candidates = rows;
      queried = searched;
      candidateError = error;
      paintSelections();
    });
    form.oninput = event => {
      const { name, value } = event.target;
      if (['title', 'body', 'recognition_date', 'occurred_attraction_id'].includes(name)) draft[name] = value;
    };
    form.querySelector('[data-guest-team]').onkeydown = event => {
      if (event.key === 'Enter' && !event.isComposing) { event.preventDefault(); addTeam(); }
    };
    form.onclick = event => {
      const button = event.target.closest('button');
      if (!button) return;
      const { guestTeamRemove, guestNomineeRemove, guestCandidateId } = button.dataset;
      if ('guestTeamAdd' in button.dataset) addTeam();
      if (guestTeamRemove != null) { draft.teams.splice(Number(guestTeamRemove), 1); paintSelections(); }
      if (guestNomineeRemove) { draft.people.delete(Number(guestNomineeRemove)); paintSelections(); }
      if (guestCandidateId) {
        if (draft.people.size === 50) { toast('最多点选 50 位员工', true); return; }
        const person = candidates.find(item => String(item.id) === guestCandidateId);
        if (person) draft.people.set(Number(person.id), person);
        paintSelections();
        form.querySelector('[data-guest-candidate-search]').focus();
      }
    };
    form.onsubmit = event => {
      event.preventDefault();
      if (writeBusy) return;
      void withSubmitLock(form, async () => {
        const payload = publishSnapshot(draft);
        if (!payload.title || !payload.body) { toast('请填写来信标题和正文', true); return; }
        try {
          const preview = await api(`${base}/preview`, json('POST', payload));
          if (!alive() || pane !== 'publish' || !form.isConnected) return;
          const confirm = await confirmModal('核对发布内容', `<p class="field-hint">全体演职人员可读来信。确认后按预览登记 PR，并按库存发放抽奖资格。</p><h4>${esc(payload.title)}</h4>${previewRows(preview.items || [])}`, '礼仪 GSM 确认发布', { onOpen: target => {
            target.closest('.modal-card')?.querySelector('[data-modal-confirm]')?.setAttribute('data-guest-publish', '');
          } });
          if (confirm && alive() && pane === 'publish' && form.isConnected) await sendPublication({ ...payload, request_id: draft.key, preview_token: preview.preview_token });
        } catch (error) { failure(error); }
      });
    };
    paintSelections();
  }

  function verificationMarkup(row) {
    return row ? `<div class="guest-card guest-verify-result" data-guest-verified>
      <div class="guest-card-head"><h3>${esc(row.employee_name)}　${esc(row.employee_no)}</h3>${statusBadge(row.status)}</div>
      <p><strong>${esc(row.prize_name)} × ${esc(row.quantity || 1)}</strong></p><p class="field-hint">关联来信　${esc(row.title)}</p>
      <div class="actions"><button type="button" class="primary" data-guest-issue="${esc(row.id)}">确认核销并出库</button></div></div>` : '';
  }

  async function paintWarehouse(serial) {
    const [letters, drawn] = await Promise.all([
      api(`${base}/letters?waiting_only=true&page=${lettersPage}&page_size=20`, {cache:'no-store'}),
      api(`${base}/ledger?status=drawn&page_size=10`),
    ]);
    if (!alive() || serial !== requestSerial) return;
    lettersPage = letters.page;
    const stock = letters.stock;
    const available = Math.max(0, Number(stock.available_stock));
    const waitingTotal = Number(letters.waiting_total);
    const shortage = Math.max(0, waitingTotal - available);
    const reminder = waitingTotal ? `<section class="guest-card" data-guest-restock-reminder>
      <div class="guest-card-head"><h3>${available?'有待补发的抽奖资格':'奖池待补货'}</h3>
        <span class="badge warn">${letters.total} 封 · ${waitingTotal} 份</span></div>
      <p role="status">最长已等 ${letters.oldest_days} 天，当前可用 ${available} 份。${shortage?`按待补发数量还差 ${shortage} 份。`:'库存已足够，请按封补发。'}</p>
      <div class="actions">${available?'<button type="button" class="primary" data-guest-jump="release">查看待补发来信</button>':''}
      ${shortage?'<button type="button" class="secondary" data-guest-jump="stock">登记补货</button>':''}</div>
    </section>` : '';
    const pending = draft.stockPending;
    const prizeNames = stock.items || [];
    const letterRows = (letters.items || []).map(letter => {
      const waiting = letter.waiting_count;
      return `<div class="guest-admin-row"><div><strong>${esc(letter.title)}</strong><p class="field-hint">${esc(guestStamp(letter.published_at))} · 已等 ${letter.waiting_days} 天 · 待补发 ${waiting} 份</p></div>
      <button type="button" class="secondary" data-guest-release="${esc(letter.id)}" ${!available ? 'disabled' : ''}>按封补发</button></div>`;
    }).join('');
    host.innerHTML = `<div class="guest-stack">
      ${reminder}
      <section class="guest-card" aria-label="领取码核销"><div class="guest-card-head"><h3>领取码核销</h3></div><p class="field-hint">核对领取人和奖品，交付实物后确认出库。</p>
        <form class="guest-input-action" data-guest-verify><label>员工出示的领取码<input name="code" value="${esc(verifiedCode)}" autocapitalize="characters" autocomplete="off" maxlength="18" placeholder="输入 8 位领取码" required></label><button type="submit" class="primary">核验领取码</button></form>
        <div data-guest-verification aria-live="polite">${verificationMarkup(matched)}</div>
      </section>
      <section class="guest-card" aria-label="感谢信奖池"><div class="guest-card-head"><h3>感谢信奖池</h3><span class="badge">可发 ${esc(stock.available_stock || 0)} 份</span></div>
        ${prizeNames.length ? `<div class="guest-stack">${prizeNames.map(prize => `<div class="guest-admin-row"><strong>${esc(prize.name)}</strong><small>在库 ${esc(prize.on_hand)}　已抽中待领取 ${esc(prize.reserved)}　未抽中 ${esc(prize.available)}</small></div>`).join('')}</div>` : '<p class="empty">奖池暂无库存</p>'}
        ${stock.held_qualifications ? `<p class="field-hint">未抽中的奖品中，已有 ${esc(stock.held_qualifications)} 份留给待抽奖员工，可新发 ${available} 份资格。</p>` : ''}
        <form class="guest-form-grid" data-guest-restock><label>奖品名称<input name="name" value="${esc(pending?.name || '')}" list="guest-prize-names" maxlength="100" ${pending ? 'readonly' : ''} required></label>
          <datalist id="guest-prize-names">${prizeNames.map(prize => `<option value="${esc(prize.name)}"></option>`).join('')}</datalist>
          <label>补货数量<input name="quantity" value="${esc(pending?.quantity || '')}" type="number" min="1" max="10000" step="1" ${pending ? 'readonly' : ''} required></label>
          <div class="actions"><button type="submit" class="primary">${pending ? '核对补货结果' : '确认补货'}</button></div></form>
      </section>
      <section class="guest-card" aria-label="待补货资格"><h3 tabindex="-1" data-guest-release-heading>按封补发抽奖资格</h3><p class="field-hint">按等待时间从长到短排列。补货后需手动补发，提交时会重新核对在职资格与可用库存。</p><div class="guest-stack">${letterRows || '<p class="empty">暂无待补发来信</p>'}</div>${guestPager(letters, 'data-guest-letter-admin-page')}</section>
      <section class="guest-card" aria-label="已抽中待领取"><div class="guest-card-head"><h3>已抽中待领取</h3><button class="secondary" type="button" data-guest-show-drawn>全部待领取</button></div>${managerRows(drawn.items || [])}</section>
    </div>`;
  }

  function ledgerQuery({ page = null } = {}) {
    const filters = new URLSearchParams();
    for (const [name, value] of Object.entries(ledgerFilters)) {
      if (value) filters.set(name, value);
    }
    if (page != null) {
      filters.set('page', page);
      filters.set('page_size', 20);
    }
    const query = filters.toString();
    return query ? `?${query}` : '';
  }

  async function paintLedger(serial) {
    const result = await api(`${base}/ledger${ledgerQuery({ page: ledgerPage })}`);
    if (!alive() || serial !== requestSerial) return;
    host.innerHTML = `<section class="guest-stack" aria-label="全员领取台账" data-guest-ledger>
      <div class="guest-card-head"><h3>全员领取台账</h3><a class="download-link" download href="${esc(portalPath(`${base}/ledger.xlsx${ledgerQuery()}`))}">导出 Excel 台账</a></div>
      <form class="guest-form-grid" data-guest-ledger-filters>
        <label>员工、工号、来信或单号<input type="search" name="q" value="${esc(ledgerFilters.q)}"></label>
        <label>记录日期<input type="date" name="date" value="${esc(ledgerFilters.date)}"></label>
        <label>状态<select name="status"><option value="">全部状态</option>${Object.entries(ledgerLabels).map(([value, label]) => `<option value="${value}" ${value === ledgerFilters.status ? 'selected' : ''}>${esc(label)}</option>`).join('')}</select></label>
        <div class="actions"><button type="submit" class="primary">查询</button><button type="button" class="secondary" data-guest-clear-ledger>清空筛选</button></div>
      </form>${managerRows(result.items || [])}${guestPager(result, 'data-guest-ledger-page')}
    </section>`;
  }

  async function show(next = pane) {
    pane = next;
    const serial = ++requestSerial;
    for (const tab of app.querySelectorAll('[data-guest-manage-tab]')) {
      const active = tab.dataset.guestManageTab === pane;
      tab.className = active ? 'primary' : 'secondary';
      tab.setAttribute('aria-pressed', String(active));
    }
    if (pane === 'publish') { paintPublish(); return; }
    host.innerHTML = '<p class="field-hint" role="status">正在加载…</p>';
    try {
      if (pane === 'warehouse') await paintWarehouse(serial);
      else await paintLedger(serial);
    } catch (error) {
      if (alive() && serial === requestSerial && error.name !== 'AbortError') showLoadError(error);
    }
  }

  async function warehouseWrite(button, action) {
    if (writeBusy) return;
    setWriteBusy(true);
    button.disabled = true;
    try { await action(); }
    catch (error) { failure(error); }
    finally { setWriteBusy(false); button.disabled = false; }
  }

  for (const tab of app.querySelectorAll('[data-guest-manage-tab]')) {
    tab.onclick = () => { if (!writeBusy) void show(tab.dataset.guestManageTab); };
  }

  host.addEventListener('input', event => {
    if (event.target.name !== 'code' || !event.target.closest('[data-guest-verify]')) return;
    matched = null;
    verifiedCode = event.target.value;
    host.querySelector('[data-guest-verification]').replaceChildren();
  });

  host.addEventListener('submit', event => {
    const form = event.target;
    if (form.matches('[data-guest-publish-form]')) return;
    event.preventDefault();
    if (writeBusy) return;
    const data = new FormData(form);
    if (form.matches('[data-guest-ledger-filters]')) {
      ledgerFilters = { q: data.get('q').trim(), date: data.get('date'), status: data.get('status') };
      ledgerPage = 1;
      void show();
      return;
    }
    if (form.matches('[data-guest-verify]')) {
      const code = data.get('code').toUpperCase().replace(/[\s-]/g, '');
      if (!/^[0-9A-Z]{8}$/.test(code)) { toast('请输入 8 位领取码', true); return; }
      const serial = requestSerial;
      const target = host.querySelector('[data-guest-verification]');
      void withSubmitLock(form, async () => {
        matched = null;
        target.replaceChildren();
        try {
          const result = await api(`${base}/verify`, json('POST', { code }));
          if (!alive() || serial !== requestSerial || form.elements.code.value.toUpperCase().replace(/[\s-]/g, '') !== code) return;
          matched = result;
          verifiedCode = code;
          target.innerHTML = verificationMarkup(matched);
          target.querySelector('[data-guest-issue]')?.focus({ preventScroll: true });
        } catch (error) {
          if (alive() && serial === requestSerial) target.innerHTML = `<p class="error" role="alert">${esc(error.message)}</p>`;
        }
      });
      return;
    }
    if (form.matches('[data-guest-restock]')) {
      const payload = draft.stockPending || { name: data.get('name').trim(), quantity: Number(data.get('quantity')), request_id: newSubmissionKey() };
      if (!payload.name || !Number.isInteger(payload.quantity) || payload.quantity < 1) { toast('请填写奖品名称和有效数量', true); return; }
      void warehouseWrite(form.querySelector('[type="submit"]'), async () => {
        draft.stockPending = payload;
        let saved = false;
        try {
          await api(`${base}/stock`, json('POST', payload));
          draft.stockPending = null;
          saved = true;
          lettersPage = 1;
          if (alive()) toast('补货已登记');
        } catch (error) {
          if (error.status) draft.stockPending = null;
          failure(error);
        }
        if (alive()) await show();
        if (saved && alive() && host.querySelector('[data-guest-restock-reminder]')) {
          host.querySelector('[data-guest-release-heading]')?.focus();
        }
      });
    }
  });

  host.addEventListener('click', event => {
    const button = event.target.closest('button');
    if (!button || !host.contains(button) || writeBusy) return;
    const data = button.dataset;
    if (data.guestJump) {
      const target = host.querySelector(data.guestJump==='release'?'[data-guest-release-heading]':'[data-guest-restock] [name=name]');
      target?.focus({preventScroll:true});
      target?.scrollIntoView({block:'center'});
      return;
    }
    if ('guestAdminRetry' in data) { void show(); return; }
    if ('guestPublishRetry' in data && draft.pending) { void sendPublication(draft.pending); return; }
    if ('guestContinue' in data) { publishResult = null; paintPublish(); return; }
    if ('guestShowDrawn' in data) { ledgerFilters = { q: '', date: '', status: 'drawn' }; ledgerPage = 1; void show('ledger'); return; }
    if ('guestClearLedger' in data) { ledgerFilters = { q: '', date: '', status: '' }; ledgerPage = 1; void show(); return; }
    if (data.guestLetterAdminPage) { lettersPage = Number(data.guestLetterAdminPage); void show(); return; }
    if (data.guestLedgerPage) { ledgerPage = Number(data.guestLedgerPage); void show(); return; }
    if (data.guestRelease) {
      void warehouseWrite(button, async () => {
        const result = await api(`${base}/letters/${encodeURIComponent(data.guestRelease)}/release`, { method: 'POST' });
        if (!alive()) return;
        toast(`已补发 ${Number(result.released || 0)} 份，仍待处理 ${Number(result.waiting || 0)} 份${result.ineligible ? `，其中 ${Number(result.ineligible)} 人当前不符合领取条件` : ''}`);
        await show();
      });
    }
    if (data.guestIssue && matched) {
      void warehouseWrite(button, async () => {
        const record = matched;
        const code = verifiedCode;
        const confirmed = await confirmModal('确认实物交付', `<p>请确认已向 ${esc(record.employee_name)} 交付 ${esc(record.prize_name)} × ${esc(record.quantity || 1)}。</p>`, '已交付，确认出库');
        if (!confirmed || !alive()) return;
        try {
          const result = await api(`${base}/rewards/${encodeURIComponent(record.id)}/issue`, json('POST', { code, delivered: true }));
          verifiedCode = '';
          if (alive()) toast(result.receipt_no ? `已核销出库。领取单号 ${result.receipt_no}` : '已核销出库');
        } finally {
          matched = null;
          if (alive()) await show();
        }
      });
    }
    if (data.guestCancel) {
      void warehouseWrite(button, async () => {
        const reason = await promptModal('取消来信奖励', '<p>确认后释放预留奖品、停用领取码，并保留取消原因。</p>', '填写取消原因', '确认取消奖励');
        if (!reason || !alive()) return;
        await api(`${base}/rewards/${encodeURIComponent(data.guestCancel)}/cancel`, json('POST', { reason }));
        if (!alive()) return;
        if (String(matched?.id) === data.guestCancel) { matched = null; verifiedCode = ''; }
        toast('奖励已取消');
        await show();
      });
    }
  });
  await show();
}

export async function renderGuestLetterManagers(firstRead) {
  const request = beginViewRequest();
  const result = await (firstRead??api(`${base}/managers`));
  if (!request.write(`<div class="guest-workspace section-gap">
    <section class="panel guest-heading"><div><h2>礼仪 GSM 授权</h2><p>仅向负责礼仪的正式 GSM 授予游客来信发布和领奖台账权限。</p></div></section>
    <section class="panel guest-panel guest-stack" aria-label="礼仪 GSM 名单"><h3>已授权人员</h3><div data-guest-manager-list></div></section>
    <section class="panel guest-panel guest-stack" aria-label="授权正式 GSM"><h3>添加授权</h3>
      <label>姓名或员工号<input type="search" data-guest-assign-search autocomplete="off" placeholder="搜索正式 GSM"></label>
      <div class="guest-candidate-list" data-guest-assign-results></div></section>
  </div>`)) return;
  const root = app.querySelector('.guest-workspace');
  const holder = root.querySelector('[data-guest-manager-list]');
  const input = root.querySelector('[data-guest-assign-search]');
  const output = root.querySelector('[data-guest-assign-results]');
  let managers = result.items || [];
  let candidates = [];
  let busy = false;
  const alive = () => request.isCurrent() && root.isConnected;

  function drawManagers() {
    holder.innerHTML = managers.map(row => `<div class="guest-admin-row"><strong>${employeeLabel(row)}</strong>
      ${row.active ? `<button type="button" class="secondary" data-guest-unassign-id="${esc(row.id)}">撤销授权</button>` : '<span class="badge warn">已停用</span>'}</div>`).join('') || '<p class="empty">暂无授权人员</p>';
  }

  function drawCandidates(rows, searched = false, error = '') {
    candidates = rows;
    output.innerHTML = rows.map(row => {
      const granted = managers.some(item => String(item.id) === String(row.id) && item.active);
      return `<button type="button" class="secondary" data-guest-assign-id="${esc(row.id)}" ${granted || row.eligible === false ? 'disabled' : ''}>${employeeLabel(row)}${granted ? '<small>已授权</small>' : ''}</button>`;
    }).join('') || (searched ? `<p class="${error ? 'error' : 'field-hint'}">${esc(error || '没有符合条件的正式 GSM')}</p>` : '');
  }

  bindingSearch(input, alive, `${base}/manager-candidates`, drawCandidates);
  drawManagers();
  root.addEventListener('click', async event => {
    const button = event.target.closest('button');
    if (!button || busy) return;
    const id = button.dataset.guestAssignId || button.dataset.guestUnassignId;
    if (!id) return;
    const active = Boolean(button.dataset.guestAssignId);
    const person = (active ? candidates : managers).find(row => String(row.id) === id);
    if (!person) return;
    busy = true;
    button.disabled = true;
    try {
      const confirmed = await confirmModal(active ? '确认礼仪 GSM 授权' : '确认撤销授权', `<p>${employeeLabel(person)}</p>`, active ? '确认授权' : '撤销授权');
      if (!confirmed || !alive()) return;
      await api(`${base}/managers/${encodeURIComponent(id)}`, json('PUT', { active }));
      if (!alive()) return;
      const fresh = await api(`${base}/managers`);
      if (!alive()) return;
      managers = fresh.items || [];
      drawManagers();
      drawCandidates(candidates, Boolean(input.value.trim()));
      toast(active ? '授权已保存' : '授权已撤销');
    } catch (error) {
      if (alive() && error.name !== 'AbortError') toast(error.message, true);
    } finally {
      busy = false;
      button.disabled = false;
    }
  });
}

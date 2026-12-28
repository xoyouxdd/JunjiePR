import {api as portalApi, json} from './api.js';
import {esc, portalPath} from './format.js';
import {newSubmissionKey} from './submission.js';
import {compressWarehousePhoto,warehousePhotoTime} from './warehouse-drafts.js';
import {renderWarehouseEntry} from './warehouse-entry.js';
import {warehouseNavigation} from './warehouse-navigation.js';
import {warehouseMatches, warehouseSuggestionButtons} from './warehouse-search.js';

const moduleActions = [['out','出库'],['in','入库'],['query','查物资'],['assessment','物资评估']];
const levels = {empty:'缺货', low:'缺少', healthy:'足量', unset:'未设最低线'};
const shortStock = level => level === 'low' || level === 'empty';
const visibleBalance = row => Number(row?.quantity ?? 0) > 0 || Boolean(row?.reported);
const numberFormat = new Intl.NumberFormat('zh-CN', {maximumFractionDigits:2});
const fmt = value => value === null || value === undefined ? '—' : numberFormat.format(value);
const key = value => String(value ?? '');
const same = (left, right) => key(left) === key(right);
const normalize = value => key(value).normalize('NFKC').toLowerCase().replace(/\s+/g, '');
const timeLabel = value => key(value).replace('T',' ').slice(0,16);
const actionAttrs = (action, id = '') => `data-wh-action="${esc(action)}" data-wh-id="${esc(id)}"`;
const button = (label, action, id = '', tone = 'plain') => `<button type="button" class="wh-button wh-button--${esc(tone)}" ${actionAttrs(action,id)}>${esc(label)}</button>`;
const ownerShortcut = (label, action) => `<button type="button" class="wh-owner-shortcut wh-owner-shortcut--${action}" ${actionAttrs(action)}><span class="wh-owner-shortcut-icon" aria-hidden="true"></span><strong>${esc(label)}</strong><span class="wh-owner-shortcut-arrow" aria-hidden="true">›</span></button>`;
const empty = (title, detail = '') => `<div class="wh-empty"><strong>${esc(title)}</strong>${detail ? `<p>${esc(detail)}</p>` : ''}</div>`;
const tag = (text, tone = 'neutral') => `<span class="wh-tag wh-tag--${esc(tone)}">${esc(text)}</span>`;
const queryIcons = {
  search:'M17 10a7 7 0 1 1-14 0 7 7 0 1 1 14 0Zm-2 5 6 6',
  filter:'M3 7h3m4 0h11M3 17h11m4 0h3M10 7a2 2 0 1 1-4 0 2 2 0 0 1 4 0Zm8 10a2 2 0 1 1-4 0 2 2 0 0 1 4 0Z',
  arrow:'m9 6 6 6-6 6', expand:'M9 4H4v5m11-5h5v5M4 15v5h5m11-5v5h-5',
  photo:'M3 4h18v16H3zM3 17l5-5 4 4 3-3 6 5M17 9a1.5 1.5 0 1 1-3 0 1.5 1.5 0 0 1 3 0Z',
  warning:'M12 3 2 21h20L12 3Zm0 6v5m0 3h.01',
};
const queryIcon = name => `<svg class="wh-query-icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="${queryIcons[name]}"/></svg>`;

function options(rows, current) {
  return rows.map(([value,label]) => `<option value="${esc(value)}"${same(value,current) ? ' selected' : ''}>${esc(label)}</option>`).join('');
}

function quantity(item, value) {
  return value == null ? '—' : `${fmt(value)}${item?.unit ? ` ${item.unit}` : ''}`;
}

function trustedPhotoPath(photo) {
  const url = typeof photo === 'string' ? photo : photo?.url;
  return typeof url === 'string' && /^\/api\/warehouse\/photos\/[a-zA-Z0-9_-]+(?:\?warehouse=[a-z0-9_-]+)?$/.test(url) ? portalPath(url) : '';
}

function photoMarkup(photo, alt, location) {
  const path = trustedPhotoPath(photo);
  if (!path) return '';
  const marker = location ? `<span class="wh-photo-position" aria-hidden="true">${esc(location.label)}</span>` : '';
  return `<a class="wh-photo" href="${esc(path)}" target="_blank" rel="noopener"${location ? ` ${actionAttrs('location-photo',location.id)} aria-label="${esc(alt)}"` : ''}><img src="${esc(path)}" alt="${esc(alt)}" loading="lazy" decoding="async">${marker}</a>`;
}

export async function renderWarehouse(root, context = {}) {
  const {api:request = portalApi, isCurrent = () => true, openTaskId, initialView, onChanged = () => {}} = context;
  const preference = 'fz.warehouse.' + context.userId;
  let selected = context.warehouseCode || context.warehouse?.warehouseCode || context.warehouse;
  try { selected ||= localStorage.getItem(preference); } catch {}
  const code = ['main','back','d23','drop'].includes(selected) ? selected : 'main';
  const scoped = (path, warehouse = code) => `/api/warehouse${path}${path.includes('?')?'&':'?'}warehouse=${encodeURIComponent(warehouse)}`;
  const api = (path, config) => request(scoped(path), config);
  const sites = () => state?.warehouses || [];
  const site = value => sites().find(row => row.code === value);
  const siteName = value => site(value)?.name || '原有仓库';
  const labelAt = place => siteName(code) + ' · ' + locationName(place);
  const exportLink = () => portalPath(scoped('/inventory/export.xlsx'));
  const shell = document.createElement('section');
  shell.className = 'warehouse-workbench';
  shell.innerHTML = '<div class="wh-site" hidden></div><header class="wh-header"></header><div class="wh-notice" role="status" hidden></div><div class="wh-body"></div><dialog class="wh-dialog"><div class="wh-dialog-body"></div></dialog>';
  root.replaceChildren(shell);
  const header = shell.querySelector('.wh-header');
  const body = shell.querySelector('.wh-body');
  const notice = shell.querySelector('.wh-notice');
  const dialog = shell.querySelector('dialog');
  const dialogBody = dialog.querySelector('.wh-dialog-body');
  let state;
  let view = 'home';
  let revision = 0;
  let entryCleanup;
  let navigation;
  let committing = false;
  let dialogRevision = 0;
  let quickLocation = '';
  let quickRequest = 0;
  const viewData = {};
  const finder = {word:'', category:'', shelf:'', location:'', item:'', selected:''};
  const active = () => isCurrent() && shell.isConnected;
  const receive = () => Boolean(state?.permissions?.receive);
  const manager = () => Boolean(state?.permissions?.manage_warehouse);
  const hr = () => Boolean(state?.permissions?.manage_assignments);
  const dispatch = () => Boolean(state?.permissions?.dispatch ?? manager());
  const canRead = () => Boolean(dispatch() || hr() || state?.permissions?.read_inventory);
  const operator = () => state?.operator ?? {};
  const catalog = () => state?.items ?? state?.catalog ?? [];
  const locations = () => state?.positions ?? [];
  const owners = () => state?.managers ?? state?.owners ?? [];
  const itemById = id => catalog().find(item => same(item.id ?? item.item_id,id));
  const locById = id => locations().find(location => same(location.id ?? location.location_id,id));
  const locationId = location => location.id ?? location.location_id;
  const itemId = item => item.id ?? item.item_id;
  const shelfOf = location => key(location.shelf ?? location.rack);
  const ground = location => location?.kind === 'ground';
  const locationName = location => location?.label || `${shelfOf(location)} 架第 ${location.layer ?? location.level} 层`;
  const photoOf = location => location?.photo ?? location?.latest_photo;
  const binsOf = item => (item.locations ?? item.bins ?? []).map(row => {
    const id = row.position_id;
    return {row, id, location:locById(id)};
  }).filter(entry => entry.location);
  const available = row => row.available ?? row.quantity;
  const heldNote = (item,row) => row.reserved ? '<small class="wh-annotation">调拨占用 '+esc(quantity(item,row.reserved))+' · 可领 '+esc(quantity(item,available(row)))+'</small>' : '';
  const stockOf = item => item.total ?? binsOf(item).reduce((total, entry) => total + Number(entry.row.quantity ?? 0), 0);
  const activeItems = () => catalog().filter(item => item.active !== false);
  const rowsAt = (place, items = activeItems()) => items.flatMap(item => {
    const row = item.locations?.find(balance => same(balance.position_id,locationId(place)));
    return visibleBalance(row) ? [{item,row}] : [];
  });

  function tell(message, type = 'ok') {
    notice.textContent = message;
    notice.dataset.type = type;
    notice.hidden = !message;
  }

  let expiryTimer, networkTimer;
  function scheduleExpiry(delay, cross=false) {
    clearTimeout(cross ? networkTimer : expiryTimer);
    if (!(delay > 0) || !Number.isFinite(delay)) return;
    const timer = setTimeout(async () => {
      if (!active() || (cross && !allSites)) return;
      const current = revision;
      try {
        if (!cross) await refresh();
        if (!active() || current !== revision) return;
        if (view==='out') {
          body.firstElementChild?.dispatchEvent(new CustomEvent('warehouse-balance',{detail:state}));
        } else if (view==='query') {
          if (allSites) {
            const data = await loadNetwork('query');
            if (!active() || current !== revision) return;
            network = data;
          }
          renderQueryResults();
        } else if (view==='home' && quickLocation) renderQuickLocation(locById(quickLocation));
        else if (view==='assessment') await renderAssessment(()=>active() && current===revision);
        else if (view==='tasks' && !dialog.open) await renderTasks(()=>active() && current===revision);
      } catch {
        if (active() && current===revision) scheduleExpiry(15000,cross);
      }
    }, delay + 200);
    if (cross) networkTimer = timer;
    else expiryTimer = timer;
  }

  let refreshSerial = 0;
  async function refresh() {
    const ticket = ++refreshSerial;
    const content = await api('/bootstrap');
    if (active() && ticket === refreshSerial) {
      state = content;
      scheduleExpiry(content.hold_ms);
      const bar = shell.querySelector('.wh-site');
      bar.hidden = !sites().length;
      bar.innerHTML = `<button type="button" ${actionAttrs('sites')}><span>当前仓库</span><strong>${esc(siteName(code))}</strong><span>${!selected ? "选择仓库" : "切换仓库"} ⌄</span></button>`;
    }
  }

  function releaseHold() {
    const held = dialogBody.querySelector('[data-reserved]');
    if (held) {
      delete held.dataset.reserved;
      api('/transfers/cancel',json('POST',{client_id:held.dataset.whClient}))
        .then(()=>scheduleExpiry(1)).catch(()=>{ if (active()) tell('取消结果未确认，请查看调拨记录。','error'); });
    }
  }
  dialog.addEventListener('cancel',event=>{
    if (dialogBody.querySelector('form[inert]')) event.preventDefault();
    else releaseHold();
  });

  function closeDialog() {
    releaseHold();
    dialogRevision += 1;
    if (dialog.open) dialog.close();
    dialogBody.replaceChildren();
  }

  function openDialog(title, content) {
    if (!dialog.open) navigation.enter('dialog');
    dialogRevision += 1;
    dialogBody.innerHTML = `<div class="wh-dialog-heading"><h3>${esc(title)}</h3><button type="button" class="wh-icon-button" aria-label="关闭" ${actionAttrs('close-dialog')}>×</button></div><div class="wh-dialog-error" role="alert" hidden></div>${content}`;
    if (!dialog.open) dialog.showModal();
    return dialogRevision;
  }

  function dialogError(message) {
    const box = dialogBody.querySelector('.wh-dialog-error');
    if (box) { box.textContent = message; box.hidden = !message; }
  }

  function heading(title, description, extras = '') {
    header.hidden = view === 'out' || view === 'in';
    header.classList.toggle('wh-header--query',view === 'query');
    header.classList.toggle('wh-header--catalog',view === 'catalog');
    const parent = navigation?.parent() === 'catalog' ? '物资档案与库存' : '物资管理';
    header.innerHTML = `<div class="wh-heading-text">${view === 'home' ? '' : button('‹ ' + parent,'home')}<h2>${esc(title)}</h2>${description ? `<p>${esc(description)}</p>` : ''}</div>${extras ? `<div class="wh-header-actions">${extras}</div>` : ''}`;
  }

  function renderHome() {
    header.hidden = true;
    const items = activeItems();
    const states = new Map(locations().map(place => {
      const stocked = rowsAt(place,items).filter(({row}) => row.quantity > 0);
      const level = stocked.some(({item}) => shortStock(item.stock_level)) ? 'low'
        : stocked.length && stocked.every(({item}) => item.stock_level === 'healthy') ? 'healthy'
        : stocked.length ? 'unset' : 'vacant';
      return [locationId(place),level];
    }));
    const locationsInUse = [...states.values()].filter(level => level !== 'vacant').length;
    const shelves = [...new Set(locations().filter(location => !ground(location)).map(shelfOf))].filter(Boolean).sort();
    const racks = shelves.map(shelf => {
      const layers = locations().filter(location => shelfOf(location) === shelf).sort((left,right) => right.level - left.level);
      const used = layers.filter(layer => states.get(locationId(layer)) !== 'vacant').length;
      return {zone:layers[0].zone, markup:`<li class="wh-rack" aria-label="${esc(shelf)} 架，${used} 层在用，共 ${layers.length} 层">
        <span class="wh-rack-label">${code==='back'?'储物柜':esc(shelf)+' 架'}</span>
        <span class="wh-rack-frame">${layers.map(layer => {
          const level = states.get(locationId(layer));
          return `<button type="button" data-wh-level="${layer.level}" data-stock-level="${level}" class="wh-rack-level" aria-label="${esc(locationName(layer))} · ${levels[level] || '空置'}" aria-controls="wh-quick-location" aria-expanded="false" ${actionAttrs('quick-location',locationId(layer))}>${code==='back'?'第 '+layer.level+' 层':layer.level}</button>`;
        }).join('')}</span>
      </li>`};
    });
    const floor = locations().find(ground);
    const floorLevel = floor ? states.get(locationId(floor)) : 'vacant';
    const outOfStock = items.filter(item => item.stock_level === 'empty');
    const layout = code !== 'main' ? racks.map(rack => `<div class="wh-rack-zone"><ul class="wh-rack-list">${rack.markup}</ul></div>`).join('') : ['左侧','中间','右侧'].map(zone => `<div class="wh-rack-zone"><span>${zone}</span><ul class="wh-rack-list" aria-label="${zone}货架">${racks.filter(rack => rack.zone === zone).map(rack => rack.markup).join('')}</ul></div>`).join('');
    body.innerHTML = `<section class="wh-overview">
      <div class="wh-overview-main"><h2>物资管理</h2>${state.permissions?.export_inventory&&!manager()?`<a class="wh-button wh-export" href="${esc(exportLink())}" download>导出库存 Excel</a>`:''}
        <dl class="wh-overview-stats"><div><dt>在库种类</dt><dd>${fmt(items.filter(item=>item.total>0).length)}</dd></div>
          <div><dt>在用层位</dt><dd>${fmt(locationsInUse)} <span>/ ${fmt(locations().length)}</span></dd></div></dl>
        <div class="wh-module-grid" aria-label="物资管理功能">${moduleActions.map(([action,title]) => {
          const authorized = action === 'in' ? receive() : action === 'out' ? dispatch() : canRead();
          return `<button type="button" class="wh-module wh-module--${action}" ${actionAttrs(action)}${authorized ? '' : ' disabled'}>
            <span class="wh-module-symbol" aria-hidden="true"><i></i></span>
            <span class="wh-module-name">${title}</span>
            ${authorized ? '' : `<span class="wh-module-description">${action === 'in' ? '负责人、GSM、AM、OM 可入库' : '需要仓储操作权限'}</span>`}
            <span class="wh-module-arrow" aria-hidden="true">↗</span></button>`;
        }).join('')}</div>
      </div>
      <div class="wh-layout"><div class="wh-rack-zones" data-site="${code}" aria-label="从左往右的货架布局">${layout}</div>
        ${floor ? `<button type="button" class="wh-floor-summary" data-stock-level="${floorLevel}" aria-controls="wh-quick-location" aria-expanded="false" ${actionAttrs('quick-location',locationId(floor))}><span>${esc(locationName(floor))}</span><span>${levels[floorLevel] || '空置'} <span aria-hidden="true">⌄</span></span></button>` : ''}
        <div class="wh-rack-legend" aria-label="货位颜色">${[['healthy','足量'],['low','缺少'],['unset','未设最低线'],['vacant','空置']].map(([level,label]) => `<span><i data-stock-level="${level}" aria-hidden="true"></i>${label}</span>`).join('')}</div>
        <section class="wh-quick-location" id="wh-quick-location" aria-label="货位快捷物资" aria-live="polite" hidden></section>
      </div>
    </section>
    ${outOfStock.length ? `<details class="wh-panel wh-home-short"><summary>本仓缺货 · ${outOfStock.length} 种</summary><ul>${outOfStock.map(item => `<li>${button(item.name,'query-stock-item',itemId(item))}<span>${esc(quantity(item,0))}</span></li>`).join('')}</ul></details>` : ''}
    ${ownerPanel()}`;
    if (manager()) {
      const ticket = revision;
      Promise.all([api('/issues'),api('/alerts'),api('/transfers')]).then(([issues,alerts,orders]) => {
        if (!active() || view !== 'home' || ticket !== revision) return;
        const count = (issues.items ?? []).filter(issue => issue.status !== 'closed').length +
          orders.task_ids.length +
          (alerts.items ?? []).length + Number(state.photo_task_count ?? 0);
        const label = body.querySelector('[data-wh-action="tasks"] strong');
        if (label) label.textContent = `负责人待办 ${count}`;
      }).catch(() => {});
    }
  }

  function ownerPanel() {
    const people = owners();
    return `<aside class="wh-owners wh-panel" aria-labelledby="wh-owner-title">
      <div class="wh-owner-heading"><h3 id="wh-owner-title">仓库负责人 <small>四仓通用</small></h3>${hr() ? `<button type="button" class="wh-icon-button wh-icon-button--accent" aria-label="添加仓库负责人" ${actionAttrs('owner-dialog')}>＋</button>` : `<small>${fmt(people.length)} 人</small>`}</div>
      ${people.length ? `<ul class="wh-owner-list">${people.map(owner => `<li><span class="wh-owner-avatar" aria-hidden="true">${esc(Array.from(owner.name || '人')[0])}</span><div class="wh-owner-identity"><strong>${esc(owner.name)}</strong>${owner.role ? `<small>${esc(owner.role)}</small>` : ''}</div>${hr() ? button('撤下','owner-remove',owner.id) : same(owner.id,operator().id) ? '<span class="wh-owner-self">本人</span>' : ''}</li>`).join('')}</ul>` : empty('尚未安排仓库负责人')}
      ${manager() ? `<div class="wh-owner-tools">${ownerShortcut('负责人待办','tasks')}${ownerShortcut('物资档案与库存','catalog')}</div>`
        : dispatch() && state.photo_task_count ? `<div class="wh-owner-tools">${ownerShortcut('货位待补照','tasks')}</div>` : ''}
    </aside>`;
  }

  function renderQuickLocation(place, loading = false) {
    const panel = body.querySelector('#wh-quick-location');
    if (!panel) return;
    for (const control of body.querySelectorAll('[data-wh-action="quick-location"]')) {
      control.setAttribute('aria-expanded', String(same(control.dataset.whId,quickLocation)));
    }
    panel.hidden = !place;
    if (!place) { panel.replaceChildren(); return; }
    panel.innerHTML = loading ? '<div class="wh-quick-heading"><h3>' + esc(locationName(place)) + '</h3></div><p>正在读取库存…</p>'
      : quickLocationDetails(place,rowsAt(place));
  }

  async function selectQuickLocation(id) {
    quickLocation = same(quickLocation,id) ? '' : id;
    const sequence = ++quickRequest;
    const current = () => active() && view === 'home' && sequence === quickRequest;
    tell('');
    renderQuickLocation(locById(quickLocation),true);
    if (!quickLocation) return;
    try {
      const latest = await api('/bootstrap');
      if (!current()) return;
      state = latest;
      renderQuickLocation(locById(quickLocation));
    } catch {
      if (!current()) return;
      renderQuickLocation(locById(quickLocation));
      tell('库存刷新失败，快捷列表为上次读取的账面余量。','error');
    }
  }

  let allSites = false;
  let network = [];
  const rangeButtons = () => sites().length > 1 ? `<div class="wh-range">${['当前仓库','全部仓库'].map((title,i) => button(title,'scope',i,Boolean(i)===allSites?'primary':'plain')).join('')}</div>` : '';

  async function loadNetwork(mode) {
    const result = await api((mode==='query'?'/bootstrap':'/assessment')+'?network=true');
    if (active()) scheduleExpiry(Math.min(...result.sites.map(row=>row.hold_ms).filter(Boolean)),true);
    return result.sites.map(snapshot => {
      const row = site(snapshot.warehouse);
      const items = new Map(snapshot.items.filter(item => mode==='assessment' || item.active !== false).map(item => [itemId(item),item]));
      return {...row,positions:snapshot.positions || row.positions,items,transit:result.transit,plans:result.plans};
    });
  }

  function networkQuery(item) {
    let total = 0;
    const transit = network[0]?.transit?.[itemId(item)] || 0;
    const rows = network.map(wh => {
      const entry = wh.items.get(itemId(item));
      if (!entry?.total) return '';
      total += entry.total;
      const bins = entry.locations.filter(row => row.quantity > 0).map(row => {
        const place = wh.positions.find(p => p.id===row.position_id);
        const photo = trustedPhotoPath(photoOf(place));
        return `<div class="wh-cross-bin">${photo?`<button type="button" ${actionAttrs('net-photo',wh.code)} data-wh-location="${place.id}"><img loading="lazy" src="${esc(photo)}" alt="${esc(wh.name+' · '+place.label)}"></button>`:''}
          <span>${esc(place.label)}<strong>${esc(quantity(item,row.quantity))}</strong>${heldNote(item,row)}</span>
          ${dispatch() && available(row)>0?`<button type="button" class="wh-button" ${actionAttrs('net-out',wh.code)} data-wh-item="${itemId(item)}" data-wh-location="${place.id}">去出库</button>`:''}</div>`;
      }).join('');
      return `<section class="wh-cross-stock"><strong>${esc(wh.name)}</strong>${wh.code===code?tag('当前仓库'):''}${bins}</section>`;
    }).join('');
    return `<article class="wh-panel"><div class="wh-task-title"><strong>${esc(item.name)} ${esc(item.spec)}</strong>${tag('四仓在库 '+quantity(item,total))}</div>${transit ? `<p class="wh-annotation">调拨在途 ${esc(quantity(item,transit))} · 库存合计 ${esc(quantity(item,total+transit))}</p>` : ""}${rows || '<small>暂无在库物资</small>'}</article>`;
  }

  function renderSupplyPlan(item,id,plan) {
    if (plan.review) return '<p class="wh-annotation">有待核对差异，暂不建议调拨或采购。</p>';
    const amount = count => esc(quantity(item,count));
    const moves = plan.moves.map(m => `<div class="wh-cross-bin"><span>建议内调 ${amount(m.quantity)}
      <small>${esc(siteName(m.source))} → ${esc(siteName(m.target))}</small></span>
      ${site(m.source)?.manage ? `<button type="button" class="wh-button" ${actionAttrs('offer',m.source)} data-wh-item="${id}" data-target="${m.target}" data-amount="${m.quantity}">发起调拨</button>` : ''}</div>`).join('');
    const buy = plan.purchase.map(m => esc(siteName(m.target))+' '+amount(m.quantity)).join('、');
    const total = plan.purchase.reduce((n,m)=>n+m.quantity,0);
    return (plan.incoming ? '<p>在途可补 '+amount(plan.incoming)+'</p>' : '') + moves +
      (total ? '<p>建议外购 '+amount(total)+'<small> · '+buy+'</small></p>' : '<p>暂不需外购</p>');
  }

  async function networkAssessment(stillHere) {
    const data = await loadNetwork('assessment');
    if (!stillHere()) return;
    const ids = new Set(data.flatMap(wh => Array.from(wh.items.keys())));
    const cards = Array.from(ids,id => {
      const entries = data.flatMap(wh => wh.items.has(id) ? [{wh,row:wh.items.get(id)}] : []);
      const item = entries[0].row;
      const need = entries.filter(({row}) => row.active && shortStock(row.level));
      const sum = field => quantity(item,entries.reduce((total,{row}) => total+(row[field]||0),0));
      const lines = entries.map(({wh,row}) => `<div class="wh-cross-bin"><span>${esc(wh.name)}<small>近 30 天领用 ${esc(quantity(item,row.usage_30))}</small></span>
        <strong>${esc(quantity(item,row.stock))}</strong>${row.active ? tag(levels[row.level],row.level) : tag('历史用量')}</div>`).join('');
      const plan = data[0]?.plans?.[id];
      const hints = plan ? renderSupplyPlan(item,id,plan) : '';
      return {risk:need.length,card:`<article class="wh-panel"><div class="wh-task-title"><strong>${esc(item.name)} ${esc(item.spec)}</strong>${tag('四仓在库 '+sum('stock'))}</div><small>近 7 天领用 ${esc(sum('usage_7'))} · 近 30 天领用 ${esc(sum('usage_30'))}</small>${lines}${hints}</article>`};
    });
    body.innerHTML = cards.length ? `<p class="wh-annotation">近 7 天、30 天均不含今日 · 未设最低线的仓不建议调出</p><div class="wh-results">${cards.sort((a,b)=>b.risk-a.risk).map(entry=>entry.card).join('')}</div>` : empty('暂无物资');
  }

  function renderQuery() {
    heading('查物资','',rangeButtons());
    body.innerHTML = `<div class="wh-query-filters">
      <div class="wh-query-name">${queryIcon('search')}
        <input type="search" aria-label="物资名称" autocomplete="off" data-wh-field="query-word" placeholder="搜索物资名称或关键词" value="${esc(finder.word)}">
        <button type="button" class="wh-query-clear" aria-label="清空搜索" ${actionAttrs('query-clear')}>×</button>
      </div>
      <button type="button" class="wh-button wh-filter-button" ${actionAttrs('query-filter')} aria-haspopup="dialog">${queryIcon('filter')}筛选<span data-wh-filter-count></span></button>
      <div class="wh-name-options" data-wh-query-options role="group" aria-label="已有物资建议" hidden></div>
    </div><div data-wh-query-results></div>`;
    renderQueryResults();
  }

  function filterOptions(field, choices, selected) {
    return choices.map(([value,label]) => `<label><input type="radio" class="wh-visually-hidden" name="${field}" value="${esc(value)}"${same(value,selected) ? ' checked' : ''}><span>${esc(label)}</span></label>`).join('');
  }

  function filterLayers(form, shelf, selected = '') {
    const layers = shelf ? locations().filter(place => same(shelfOf(place),shelf) && !ground(place)) : [];
    const group = form.querySelector('[data-wh-query-layers]');
    group.hidden = !layers.length;
    group.innerHTML = layers.length ? '<legend>层位</legend>' + filterOptions('location',
      [['','全部层位'],...layers.map(place => [locationId(place),`第 ${place.level} 层`])],selected) : '';
  }

  function queryFilterDialog() {
    const categories = Array.from(new Set(activeItems().map(item => item.category).filter(Boolean))).sort();
    const shelves = new Map(locations().map(place => [shelfOf(place), ground(place) ? locationName(place) : code==='back'?'储物柜':shelfOf(place) + ' 架']));
    openDialog('筛选物资',`<form class="wh-form wh-query-sheet wh-filter-form" data-wh-form="query-filter">
      <fieldset ${allSites || code==="drop" ? "hidden" : ""}><legend>货架</legend>${filterOptions('shelf',[['','全部货架'],...shelves],finder.shelf)}</fieldset>
      <fieldset data-wh-query-layers hidden></fieldset>
      <fieldset><legend>类目</legend>${filterOptions('category',[['','全部类目'],...categories.map(category => [category,category])],finder.category)}</fieldset>
      <div class="wh-filter-actions">${button('重置','query-reset','','secondary')}<button class="wh-button wh-button--primary">查看结果</button></div>
    </form>`);
    const form = dialogBody.querySelector('form');
    filterLayers(form,finder.shelf,finder.location);
    form.addEventListener('change',event => {
      if (event.target.name === 'shelf') filterLayers(form,event.target.value);
    });
  }

  function renderQueryResults() {
    const region = body.querySelector('[data-wh-query-results]');
    if (!region) return;
    const layer = locById(finder.location);
    const count = [finder.category,finder.shelf,layer && !ground(layer)].filter(Boolean).length;
    const counter = body.querySelector('[data-wh-filter-count]');
    counter.hidden = !count;
    counter.textContent = count || '';
    const activeLocations = locations().filter(place => layer ? place === layer : !finder.shelf || same(finder.shelf,shelfOf(place)));
    const term = normalize(finder.word);
    const source = allSites ? [...new Map(network.flatMap(wh=>[...wh.items])).values()] : catalog();
    const results = warehouseMatches(source,finder.word,finder.category).filter(item =>
      (!finder.selected || same(itemId(item),finder.selected)) && ((!finder.shelf && !finder.location) ||
      binsOf(item).some(entry => visibleBalance(entry.row) && activeLocations.includes(entry.location))));
    const suggestions = body.querySelector('[data-wh-query-options]');
    suggestions.hidden = !term || Boolean(finder.selected) || !results.length;
    suggestions.innerHTML = suggestions.hidden ? '' : warehouseSuggestionButtons(results,'data-wh-query-pick');
    if (allSites) {
      region.innerHTML = results.length ? `<div class="wh-results">${results.map(networkQuery).join('')}</div>` : empty('未找到匹配的物资');
      return;
    }
    if (layer && (!term || !results.length)) {
      region.innerHTML = queryLayer(layer,rowsAt(layer,results));
      return;
    }
    region.innerHTML = results.length ? '<div class="wh-results">' + results.map(item => queryItem(item,activeLocations,results.length === 1)).join('') + '</div>'
      : empty(term ? '未找到匹配的物资' : '此处暂无在库物资',term ? '换个关键词或清除筛选后再试。' : '');
  }

  function photoActions(location) {
    if (!dispatch()) return '';
    const id = locationId(location);
    return (location.needs_photo ? button('补拍','photo-complete',id) : '') +
      (photoOf(location)?.id ? button('照片报错','photo-report',id) : '');
  }

  function locationPhoto(location, heading = false) {
    const photo = photoOf(location);
    const image = photoMarkup(photo,locationName(location) + '现场照片',{id:locationId(location),label:labelAt(location)});
    const missing = '<p class="wh-location-empty-photo">暂无整层照</p>';
    if (!heading && !image && !location.needs_photo) return missing;
    const photoTime = photo?.updated_at ?? photo?.captured_at;
    const status = location.needs_photo ? tag('待补最新现场照','near') : photo?.stale ? tag('拍照后库存有变动','near') : '';
    const title = heading ? `<h3>${esc(locationName(location))}</h3>` : `<strong>${esc(locationName(location))}现场照片</strong>`;
    return '<div class="wh-location-photo"><div>' + title + status + (!image && !status ? missing : '') +
      (photoTime ? '<small>更新于 ' + esc(timeLabel(photoTime)) + (photo?.updated_by ? ' · ' + esc(photo.updated_by) : '') + '</small>' : '') +
      photoActions(location) + '</div>' + image + '</div>';
  }

  function receiptPhoto(item) {
    const photo = item.receipt_photo;
    const image = photoMarkup(photo,item.name + '最近入库照');
    if (!image) return '';
    const date = photo.captured_at ? '拍摄 ' + timeLabel(photo.captured_at) : '入库 ' + timeLabel(photo.posted_at);
    return '<div class="wh-receipt-photo">' + image + '<div><strong>最近入库照</strong><small>' + esc(date) + '</small></div></div>';
  }

  function binAction(item, place, label, action, tone = 'plain') {
    return `<button type="button" class="wh-button wh-button--${tone}" ${actionAttrs(action,itemId(item))} data-wh-location="${esc(locationId(place))}">${esc(label)}</button>`;
  }

  function outboundButton(item, place, row, label = '去出库') {
    return dispatch() && available(row) > 0 ? binAction(item,place,label,'out-bin','primary') : '';
  }

  function binMore(item, place, row, showReport = true) {
    const actions = [
      showReport && dispatch() ? binAction(item,place,'报错','report') : '',
      manager() && available(row) > 0 ? binAction(item,place,'移位','move') : '',
      manager() ? button('盘点与校准','calibrate',locationId(place)) : '',
    ].join('');
    return actions ? `<details class="wh-bin-more"><summary>更多</summary><div>${actions}</div></details>` : '';
  }

  function stockMinimum(item) {
    return shortStock(item.stock_level) && item.minimum != null ?
      `<small>本仓 ${esc(quantity(item,stockOf(item)))} · 最低 ${esc(quantity(item,item.minimum))}</small>` : '';
  }

  function quickLocationDetails(place, rows) {
    const id = locationId(place);
    const headerAction = button('查看详情','quick-query',id);
    const count = rows.slice(0,4);
    const items = count.map(({item,row}) => {
      return '<li class="wh-bin"><div class="wh-location-item-head"><div><strong>' + esc(item.name) + '</strong>' +
        (row.reported ? tag('待核对','near') : '') + (shortStock(item.stock_level) ? tag(levels[item.stock_level],item.stock_level) : '') + stockMinimum(item) +
        '</div><span class="wh-bin-stock"><small>' + (ground(place) ? '本区 ' : '本层 ') + '</small>' + queryQuantity(item,row.quantity) + '</span>' +
        '</div>' + heldNote(item,row) + receiptPhoto(item) +
        '<div class="wh-location-actions">' + outboundButton(item,place,row) + binMore(item,place,row) +
        '</div></li>';
    }).join('');
    const emptyAction = manager() && !rows.length ? button('盘点与校准','calibrate',id) : '';
    return '<div class="wh-quick-heading"><h3>' + esc(locationName(place)) + '</h3>' + headerAction + '</div>' +
      locationPhoto(place) + (items ? '<ul class="wh-location-list" aria-label="账面余量">' + items + '</ul>' :
        '<div class="wh-location-empty"><p>此处暂无在库物资</p>' + emptyAction + '</div>') +
      (rows.length > count.length ? '<p>共 ' + fmt(rows.length) + ' 种物资</p>' : '');
  }

  function queryQuantity(item, amount) {
    const number = fmt(amount);
    return `<strong class="wh-number${number.length > 6 ? ' wh-number--long' : ''}">${esc(number)}</strong>${item.unit && amount != null ? ' ' + esc(item.unit) : ''}`;
  }

  function stockList(rows, title, scope, renderRow) {
    const hasActions = dispatch() && rows.some(({row}) => row.quantity > 0);
    return `<div class="wh-stock-list${hasActions ? ' wh-stock-list--actions' : ''}">
      <div class="wh-stock-columns"><span>${title}</span><span>${scope}</span>${hasActions ? '<span>操作</span>' : ''}</div>
      <ul aria-label="货位清单">${rows.map(renderRow).join('')}</ul>
    </div>`;
  }

  function queryLayer(place, rows) {
    const id = locationId(place);
    const list = rows.length ? stockList(rows,'物资 / 最近入库照',ground(place) ? '本区余量' : '本层余量',({item,row}) => {
      const receipt = trustedPhotoPath(item.receipt_photo);
      return `<li class="wh-stock-row">
        <div class="wh-layer-item">
          ${receipt ? `<button type="button" class="wh-stock-thumb" ${actionAttrs('query-receipt',itemId(item))} aria-haspopup="dialog">
            <img src="${esc(receipt)}" alt="${esc(item.name)}最近入库照" loading="lazy" decoding="async">${queryIcon('expand')}</button>` : ''}
          <button type="button" class="wh-stock-place" ${actionAttrs('query-bin',itemId(item))} data-wh-location="${esc(id)}" aria-haspopup="dialog">
            <span class="wh-stock-label"><strong>${esc(item.name)}${queryIcon('arrow')}</strong>
              ${row.reported ? tag('待核对','near') : ''}${shortStock(item.stock_level) ? tag(levels[item.stock_level],item.stock_level) : ''}${stockMinimum(item)}
            </span>
          </button>
        </div>
        <span class="wh-stock-amount">${queryQuantity(item,row.quantity)}${heldNote(item,row)}</span>
        ${outboundButton(item,place,row,'出库')}
      </li>`;
    }) : `<div class="wh-location-empty"><p>${finder.word.trim() || finder.category ? '此处没有匹配的物资' : '此处暂无在库物资'}</p>
      ${manager() ? button('盘点与校准','calibrate',id) : ''}</div>`;
    return `<section class="wh-goods-main wh-query-layer">${locationPhoto(place,true)}${list}</section>`;
  }

  function queryBin(item, {location, row, id}) {
    const photo = photoOf(location);
    const path = trustedPhotoPath(photo);
    const label = locationName(location);
    const date = timeLabel(photo?.updated_at ?? photo?.captured_at);
    const warning = location.needs_photo ? '待补最新现场照' : photo?.stale ? '拍照后库存有变动' : '';
    const stamp = path ? (date ? date.slice(5,10).replace('-','/') + ' 更新' : '查看现场照') : '暂无整层照';
    const thumb = path ? `<img src="${esc(path)}" alt="${esc(label)}现场照片" loading="lazy" decoding="async">${queryIcon('expand')}` : queryIcon('photo');
    return `<li class="wh-stock-row">
      <button type="button" class="wh-stock-place" ${actionAttrs('query-bin',itemId(item))} data-wh-location="${esc(id)}" aria-haspopup="dialog">
        <span class="wh-stock-thumb">${thumb}</span>
        <span class="wh-stock-label"><strong>${esc(label)}${queryIcon('arrow')}</strong>
          ${row.reported ? tag('待核对','near') : ''}
          ${warning ? `<span class="wh-stock-warning">${queryIcon('warning')}${warning}</span>` : `<small>${esc(stamp)}</small>`}
        </span>
      </button>
      <span class="wh-stock-amount">${queryQuantity(item,row.quantity)}${heldNote(item,row)}</span>
      ${outboundButton(item,location,row,'出库')}
    </li>`;
  }

  function queryReceipt(item) {
    const photo = item.receipt_photo;
    const path = trustedPhotoPath(photo);
    if (!path) return '';
    const date = timeLabel(photo.captured_at || photo.posted_at).slice(5).replace('-','/');
    return `<button type="button" class="wh-query-receipt" ${actionAttrs('query-receipt',itemId(item))} aria-haspopup="dialog">
      <img src="${esc(path)}" alt="${esc(item.name)}最近入库照" loading="lazy" decoding="async">
      <strong>最近入库照</strong><small>${esc(date)}</small>${queryIcon('arrow')}
    </button>`;
  }

  function queryBinDialog(id, placeId) {
    const item = itemById(id);
    const bin = item && binsOf(item).find(entry => same(entry.id,placeId) && visibleBalance(entry.row));
    if (!bin) return;
    const {location, row} = bin;
    const label = locationName(location);
    const photo = photoOf(location);
    const path = trustedPhotoPath(photo);
    const date = timeLabel(photo?.updated_at ?? photo?.captured_at);
    const warning = location.needs_photo ? '待补最新现场照' : photo?.stale ? '拍照后库存有变动，请核对实物。' : '';
    openDialog(`${label} · 货位详情`,`<div class="wh-query-sheet wh-stock-detail">
      ${path ? `<a class="wh-photo-full" href="${esc(path)}" target="_blank" rel="noopener"><img src="${esc(path)}" alt="${esc(label)}现场照片"></a>
        <p class="wh-annotation">${date ? '更新于 ' + esc(date) : ''}${photo.updated_by ? ' · ' + esc(photo.updated_by) : ''}</p>` : '<p class="wh-location-empty-photo">暂无整层照</p>'}
      ${warning ? `<p class="wh-stock-warning">${queryIcon('warning')}${warning}</p>` : ''}
      <div class="wh-location-item-head"><div><strong>${esc(item.name)}</strong>${row.reported ? tag('待核对','near') : ''}${stockMinimum(item)}</div>
        <span class="wh-stock-amount">${ground(location) ? '本区' : '本层'} ${queryQuantity(item,row.quantity)}${heldNote(item,row)}</span></div>
      <div class="wh-location-actions">${photoActions(location)}${dispatch() ? binAction(item,location,'货位报错','report') : ''}${binMore(item,location,row,false)}</div>
      ${outboundButton(item,location,row)}
    </div>`);
  }

  function queryItem(item, activeLocations, onlyResult) {
    const id = itemId(item);
    const bins = binsOf(item).filter(entry => visibleBalance(entry.row) && activeLocations.includes(entry.location))
      .sort((a,b) => shelfOf(a.location).localeCompare(shelfOf(b.location)) || b.location.level - a.location.level);
    const isOpen = same(finder.item,id) || (finder.item === '' && onlyResult && !!finder.word.trim());
    const total = finder.shelf ? bins.reduce((sum,entry) => sum + Number(entry.row.quantity ?? 0),0) : stockOf(item);
    const stateLabel = levels[item.stock_level];
    const layer = locById(finder.location);
    const scope = layer ? (ground(layer) ? '本区余量' : '本层余量') : finder.shelf ? '本货架余量' : '本仓余量';
    const summary = layer ? '本仓共 ' + quantity(item,stockOf(item)) : `分布在 ${bins.length} 个货位`;
    const detail = isOpen && bins.length ? stockList(bins,'货位 / 现场照',
      bins.some(({location}) => ground(location)) ? '货位余量' : '本层余量',bin => queryBin(item,bin)) : '';
    return `<article class="wh-goods">
      <div class="wh-goods-main">
        <button type="button" class="wh-goods-summary" aria-expanded="${isOpen}" ${actionAttrs('query-item',id)}>
          <span><span class="wh-goods-name"><strong>${esc(item.name)}</strong>${stateLabel ? tag(stateLabel,item.stock_level) : ''}</span>
            ${isOpen && bins.length ? `<small>${esc(summary)}</small>` : ''}${isOpen ? stockMinimum(item) : ''}</span>
          <span class="wh-goods-quantity"><small>${scope}</small>${queryQuantity(item,total)}</span>
          <span class="wh-goods-arrow" aria-hidden="true">${queryIcon('arrow')}</span>
        </button>
        ${detail || (isOpen ? '<p class="wh-stock-empty">暂无在库货位</p>' : '')}
      </div>
      ${isOpen ? queryReceipt(item) : ''}
    </article>`;
  }

  function ownerDialog() {
    if (hr()) openDialog('添加仓库负责人 · 四仓通用','<form class="wh-form" data-wh-form="owner-search"><label>姓名或员工号<input type="search" name="query" autocomplete="off" required placeholder="输入姓名或员工号"></label><button class="wh-button wh-button--primary">搜索</button></form><div class="wh-person-results" data-wh-owner-results aria-live="polite"></div>');
  }

  function photoReportDialog(id) {
    const place = locById(id);
    const photo = photoOf(place);
    if (!dispatch() || !photo?.id) return;
    openDialog(`照片报错 · ${locationName(place)}`,`<form class="wh-form" data-wh-form="photo-report" data-wh-location="${esc(id)}" data-wh-photo="${esc(photo.id)}"><label>说明<textarea name="note" rows="2" maxlength="240" placeholder="例如：拍错了层位"></textarea></label><button class="wh-button wh-button--primary">提交报错</button></form>`);
  }

  function reportDialog(itemIdValue, locationIdValue) {
    const item = itemById(itemIdValue);
    const location = locById(locationIdValue);
    if (!dispatch() || !item || !location) return;
    openDialog('报告货位差异',`<form class="wh-form" data-wh-form="report" data-wh-item="${esc(itemIdValue)}" data-wh-location="${esc(locationIdValue)}" data-wh-photo="${esc(photoOf(location)?.id)}"><p>${esc(item.name)} · ${esc(locationName(location))}</p><label>问题<select name="reason"><option value="misplaced">位置不符</option><option value="missing">找不到货</option><option value="mismatch">数量不符</option><option value="map">图上位置有误</option>${photoOf(location) ? '<option value="photo">现场照不清楚或拍错</option>' : ''}</select></label><label>实见数量（如已清点）<input type="number" min="0" inputmode="numeric" step="1" name="observed_quantity"></label><label>说明<textarea name="note" rows="2" maxlength="240"></textarea></label><button class="wh-button wh-button--primary">提交报错</button></form>`);
  }

  async function renderAssessment(stillHere) {
    heading('物资评估','',rangeButtons());
    if (allSites) return networkAssessment(stillHere);
    const report = await api(manager() ? '/assessment?include_archived=true' : '/assessment');
    if (!stillHere()) return;
    const items = report.items ?? [];
    const archived = items.filter(row => row.active === false);
    const rows = items.filter(row => row.active !== false);
    const risk = {empty:0,low:1,healthy:2,unset:3};
    rows.sort((left,right) => (risk[left.level] ?? 4) - (risk[right.level] ?? 4) || left.name.localeCompare(right.name,'zh-CN'));
    const riskRows = rows.filter(row => shortStock(row.level));
    const suggestions = rows.filter(row => !riskRows.includes(row) && row.suggested_point != null && row.stock <= row.suggested_point);
    const rowMarkup = row => `<article class="wh-assessment-row wh-assessment-row--${esc(row.level)}"><div class="wh-assessment-head"><strong>${esc(row.name)}</strong>${tag(levels[row.level] || levels.unset,row.level || 'unset')}</div>
      <strong class="wh-assessment-stock">本仓剩 ${esc(quantity(row,row.stock))}</strong>
      <p>${row.minimum == null ? '未设最低线' : `最低库存线 ${esc(quantity(row,row.minimum))}`}</p>
      ${shortStock(row.level) ? '<small>已提醒仓库负责人</small>' : ''}
      ${row.suggested_point != null && row.stock <= row.suggested_point ? `<p class="wh-annotation">已到建议补货点${row.suggested_quantity != null ? ` · 建议补 ${esc(quantity(row,row.suggested_quantity))}` : ''}</p>` : ''}
      ${manager() ? `<div class="wh-row-end">${button('设置最低线','rule',row.item_id)}${row.stock === 0 ? button('归档物资','archive-item',row.item_id) : ''}</div>` : ''}</article>`;
    const counts = rows.reduce((totals,row) => {
      totals[row.level] = (totals[row.level] || 0) + 1;
      return totals;
    },{});
    const statusSummary = [['low','缺少',riskRows.length],['healthy','足量',counts.healthy || 0],['unset','未设最低线',counts.unset || 0]].map(([state,label,count]) =>
      `<div class="wh-stock-stat wh-stock-stat--${state}"><dt>${label}</dt><dd>${fmt(count)}</dd></div>`).join('');
    body.innerHTML = `${rows.length ? `<dl class="wh-stock-overview" aria-label="库存状态汇总">${statusSummary}</dl>` : ''}
      <section class="wh-alert-section"><div class="wh-section-heading"><h3>库存预警</h3><span>${riskRows.length} 项需关注</span></div>${riskRows.length ? `<div class="wh-assessment-grid">${riskRows.map(rowMarkup).join('')}</div>` : empty('暂无缺少或缺货')}</section>
      ${suggestions.length ? `<section class="wh-alert-section"><div class="wh-section-heading"><h3>补货参考</h3></div><div class="wh-assessment-grid">${suggestions.map(rowMarkup).join('')}</div></section>` : ''}
      <section class="wh-evaluation-section"><p class="wh-annotation">近 7 天、30 天均不含今日</p><div class="wh-section-heading"><h3>用量与补货依据</h3><span>${rows.length} 种物资</span></div>${rows.length ? `<div class="wh-results">${rows.map(row => usageDetails(row,manager())).join('')}</div>` : empty('完成建档和期初盘点后查看')}</section>
      ${archived.length ? `<details class="wh-archived"><summary>已归档物资的领用记录</summary><div class="wh-results">${archived.map(row => usageDetails(row,false)).join('')}</div></details>` : ''}`;
    viewData.assessment = rows;
  }

  function usageDetails(row, canManage) {
    const months = row.months ?? [];
    const peak = Math.max(1,...months.map(month => Number(month.usage ?? 0)));
    const usage = (title,value) => `<div><small>${title}</small><strong>${esc(quantity(row,value))}</strong></div>`;
    const point = row.suggested_point == null ? '待评估' : quantity(row,row.suggested_point);
    const active = row.active !== false;
    const estimate = active ? `<div class="wh-usage-notes"><span>近 30 天缺货 ${fmt(row.days_out_of_stock)} 天</span><span>日均领用 ${esc(quantity(row,row.daily_average))}</span><span>预计可用 ${fmt(row.predicted_days)} 天</span><span>建议补货点 ${esc(point)}</span><span>强提醒 ${row.minimum == null ? '未设置' : `低于 ${esc(quantity(row,row.minimum))}`}</span><span>建议补货量 ${esc(quantity(row,row.suggested_quantity))}</span></div>${row.estimate_reason ? `<p class="wh-annotation">${esc(row.estimate_reason)}</p>` : ''}` : '';
    return `<details class="wh-goods wh-usage"><summary><span><strong>${esc(row.name)}</strong>${active ? `<small>已记录 ${fmt(row.days_tracked)} 天 · 可领 ${esc(quantity(row,Math.max(0,row.stock-(row.reserved||0))))}</small>` : ''}</span>${active ? tag(levels[row.level] || levels.unset,row.level || 'unset') : tag('已归档')}</summary><div class="wh-usage-content"><div class="wh-usage-numbers">${usage('近 7 天领用',row.usage_7)}${usage('近 30 天领用',row.usage_30)}${usage('近 7 天直用',row.direct_7)}${usage('近 30 天直用',row.direct_30)}</div>${estimate}${months.length ? `<div class="wh-monthly" aria-label="月度领用">${months.map(month => `<div class="wh-month-row"><span>${esc(month.month)}</span><span class="wh-month-bar" aria-hidden="true" style="--wh-fill:${Math.max(0,Math.min(100,(Number(month.usage ?? 0) / peak) * 100))}%"></span><strong>${esc(quantity(row,month.usage))}</strong><small>直用 ${esc(quantity(row,month.direct))}</small></div>`).join('')}</div>` : ''}${canManage ? `<div class="wh-row-end">${button('设置预警与补货','rule',row.item_id)}</div>` : ''}</div></details>`;
  }

  function ruleDialog(id) {
    const row = viewData.assessment?.find(entry => same(entry.item_id,id));
    if (!row || !manager()) return;
    const field = (label,name,value) => `<label>${esc(label)}<input type="number" name="${name}" min="${name === 'safety_days' ? 0 : 1}" step="1" inputmode="numeric" value="${esc(value ?? '')}"></label>`;
    openDialog(`库存预警 · ${row.name}`,`<form class="wh-form" data-wh-form="rule" data-wh-item="${esc(id)}">
      ${field('最低库存线（' + row.unit + '）','minimum',row.minimum)}
      <div class="wh-rule-legend">${tag('达到最低线 · 足量','healthy')}${tag('低于最低线 · 缺少','low')}</div>
      <details class="wh-rule-more"><summary>补货估算</summary><div class="wh-form-grid">${field('补货到货天数','lead_days',row.lead_days)}${field('预留天数','safety_days',row.safety_days)}${field('目标可用天数','target_days',row.target_days)}</div></details>
      <button class="wh-button wh-button--primary">保存设置</button></form>`);
  }

  async function renderTasks(stillHere) {
    heading(manager() ? '负责人待办' : '货位待补照','');
    const [issues,alerts,photos,orders] = await Promise.all([manager() ? api('/issues') : {},manager() ? api('/alerts') : {},api('/photo-tasks'),manager()?api('/transfers'):{transfers:[]}]);
    if (!stillHere()) return;
    viewData.issues = issues.items ?? [];
    viewData.alerts = alerts.items ?? [];
    const outstanding = viewData.issues.filter(issue => issue.status !== 'closed');
    const completed = viewData.issues.filter(issue => issue.status === 'closed');
    const photoCards = (photos.items ?? []).map(task => {
      const reports = task.reports ?? [];
      const feedback = reports.length ? `<ul class="wh-photo-reports" aria-label="照片报错记录">${reports.map(report =>
        `<li><p>${esc(report.note || '报告现场照片有误')}</p><small>${esc(report.reporter_name)} · ${esc(timeLabel(report.reported_at))}</small></li>`
      ).join('')}</ul>` : '';
      return `<article class="wh-task-card"><div class="wh-task-title"><div><strong>${esc(locationName(locById(task.position_id)))}</strong><small>${task.owner_name ? `跟进人 ${esc(task.owner_name)} · ` : ''}${esc(timeLabel(task.requested_at))}</small></div>${manager() && task.handover_due ? tag('交班待跟进','near') : ''}</div>${feedback}<div class="wh-row-end">${button('补拍整层','photo-complete',task.position_id,'primary')}</div></article>`;
    });
    const photoSection = `<section class="wh-task-section"><div class="wh-section-heading"><h3>补拍货位现场照</h3><span>${photoCards.length} 个货位</span></div>${photoCards.length ? `<div class="wh-results">${photoCards.join('')}</div>` : empty('暂无待补照货位')}</section>`;
    viewData.transfers = orders.transfers;
    body.innerHTML = transferList(orders.transfers,orders.task_ids || []) + photoSection + (manager() ? `<section class="wh-task-section"><div class="wh-section-heading"><h3>货位异常</h3><span>${outstanding.length} 项待处理</span></div>${outstanding.length ? `<div class="wh-results">${outstanding.map(issueCard).join('')}</div>` : empty('暂无货位异常待办')}</section><section class="wh-task-section"><div class="wh-section-heading"><h3>库存预警</h3><span>${viewData.alerts.length} 项</span></div>${viewData.alerts.length ? `<div class="wh-results">${viewData.alerts.map(alertCard).join('')}</div>` : empty('暂无库存强提醒')}</section>${completed.length ? `<details class="wh-task-section"><summary>最近处理</summary><div class="wh-results">${completed.slice(0,10).map(issueCard).join('')}</div></details>` : ''}` : '');
    if (openTaskId) body.querySelector('[aria-current="true"]')?.scrollIntoView({block:'nearest'});
  }

  async function photoTaskDialog(id) {
    const place = locById(id);
    if (!dispatch() || !place) return;
    const currentView = revision;
    const ticket = dialogRevision;
    const result = await api('/photo-tasks');
    if (!active() || revision !== currentView || ticket !== dialogRevision) return;
    const task = result.items.find(row => same(row.position_id,id));
    if (!task) {
      await refresh();
      if (!active() || revision !== currentView || ticket !== dialogRevision) return;
      if (dialog.open) await navigation.back();
      await restorePage(snapshot());
      return;
    }
    openDialog(`补拍 · ${locationName(place)}`,`<form class="wh-form" data-wh-form="photo-task" data-wh-id="${esc(id)}" data-wh-version="${task.version}" data-wh-requested="${esc(task.requested_at)}">
      <p>拍清货位标识和整层现况。</p>
      <div class="wh-photo-picker" role="group" aria-label="现场照片">
        <input type="file" accept="image/*" capture="environment" name="file" hidden>
        <input type="file" accept="image/*" name="album" hidden>
        <button type="button" class="wh-button wh-take-photo" data-wh-pick="file">
          <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linejoin="round" aria-hidden="true"><path d="M3 7h4l2-3h6l2 3h4v13H3z"/><circle cx="12" cy="13" r="3.5"/></svg>
          <span>拍照</span>
        </button>
        <button type="button" class="wh-button" data-wh-pick="album">从相册选择</button>
      </div>
      <div class="wh-photo-preview" aria-live="polite"></div>
      <button type="submit" class="wh-button wh-button--primary" disabled>保存现场照</button>
    </form>`);
    const form = dialogBody.querySelector('form');
    for (const pick of form.querySelectorAll('[data-wh-pick]')) {
      pick.addEventListener('click',() => form.elements[pick.dataset.whPick].click());
    }
    form.addEventListener('change',event => {
      const input = event.target;
      const file = input.files?.[0];
      if (!file) return;
      const {file:camera,album} = form.elements;
      (input === camera ? album : camera).value = '';
      delete form.dataset.whPhotoId;
      dialogError('');
      const preview = form.querySelector('.wh-photo-preview');
      const image = new Image();
      image.alt = '待保存的现场照';
      const url = URL.createObjectURL(file);
      image.onload = image.onerror = () => URL.revokeObjectURL(url);
      image.src = url;
      preview.replaceChildren(image);
      form.querySelector('.wh-take-photo span').textContent = '重拍';
      form.querySelector('[type="submit"]').disabled = false;
    });
  }

  function issueCard(issue) {
    const {id,status,assignee_name,reporter_name,opened_at,transaction_status,transaction_id} = issue;
    const mine = same(issue.assignee_id,operator().id);
    const progress = status === 'closed' ? '已处理' : status === 'claimed' ? `${assignee_name || '负责人'}处理中` : '待接手';
    const controls = status === 'open' ? button('接手处理','issue-claim',id,'primary') : status === 'claimed' && mine ? `${button('复点并处理','issue-resolve',id,'primary')}${button('转交','issue-transfer',id)}` : '';
    return `<article class="wh-task-card" ${same(openTaskId,id) ? 'aria-current="true"' : ''}><div class="wh-task-title"><div><strong>${esc(issue.title || '货位异常')}</strong><small>${[reporter_name,timeLabel(opened_at),transaction_id ? `单据 ${transaction_id}` : ''].filter(Boolean).map(esc).join(' · ')}</small></div>${tag(progress,status === 'open' ? 'low' : status === 'closed' ? 'healthy' : 'near')}</div>${transaction_status === 'pending' ? '<p class="wh-annotation">实物已取走，原出库待补记。</p>' : ''}<div class="wh-task-lines">${(issue.lines ?? []).map(line => { const item = itemById(line.item_id); const place = locById(line.position_id); const seen = line.observed_quantity == null ? '' : ` · 实见 ${quantity(item,line.observed_quantity)}`; return `<span>${esc(item?.name || '物资')} · ${esc(place ? locationName(place) : '货位')} · 账面 ${esc(quantity(item,line.book_quantity))}${esc(seen)}</span>`; }).join('')}</div>${issue.note ? `<p translate="no">${esc(issue.note)}</p>` : ''}${issue.resolution ? `<p>${esc(issue.resolution)}</p>` : ''}${issue.photo_cleared ? '<small>照片已按保留规则清理</small>' : issue.photo_id ? photoMarkup(`/api/warehouse/photos/${issue.photo_id}?warehouse=${code}`,'报告现场照片') : ''}${controls ? `<div class="wh-row-end">${controls}</div>` : ''}</article>`;
  }

  function alertCard(alert) {
    const level = alert.level || alert.severity || 'low';
    const mine = same(alert.assignee_id,operator().id);
    const assigned = Boolean(alert.assignee_id);
    const waiting = alert.status === 'waiting_restock';
    const id = alert.item_id;
    const item = itemById(id);
    const controls = [!assigned ? button('接手处理','alert-claim',id,'primary') : '',mine && !waiting ? button('已核实，待补货','alert-wait',id,'primary') : '',mine ? button('转交','alert-transfer',id) : ''].filter(Boolean).join('');
    return `<article class="wh-task-card wh-task-card--${esc(level)}"><div class="wh-task-title"><div><strong>${esc(alert.name ?? item?.name ?? '物资')}</strong><small>可领 ${esc(quantity(item,Math.max(0,(alert.stock ?? item?.total)-(alert.reserved||0))))}${alert.assignee_name ? ` · ${esc(alert.assignee_name)}处理中` : ''}</small></div>${tag(waiting ? '已核实，待补货' : levels[level] || '低库存',level)}</div>${controls ? `<div class="wh-row-end">${controls}</div>` : ''}</article>`;
  }

  function transferDialog(kind,id) {
    const candidates = owners().filter(owner => !same(owner.id,operator().id));
    openDialog('转交负责人', candidates.length ? `<form class="wh-form" data-wh-form="${kind}-transfer" data-wh-id="${esc(id)}"><label>转交给<select name="employee_id" required>${options(candidates.map(owner => [owner.id,owner.name]))}</select></label><button class="wh-button wh-button--primary">确认转交</button></form>` : empty('暂无其他仓库负责人'));
  }

  async function resolveDialog(id) {
    const issue = viewData.issues?.find(entry => same(entry.id,id));
    if (!issue || !same(issue.assignee_id,operator().id)) return;
    await refresh();
    if (!active() || view !== 'tasks') return;
    const pending = issue.transaction_status === 'pending';
    const lines = issue.lines ?? [];
    const itemIds = Array.from(new Set(lines.map(line => line.item_id)));
    openDialog('复点并处理',`<form class="wh-form" data-wh-form="issue-resolve" data-wh-id="${esc(id)}">${pending ? '<p>核对已取走数量和期间收发，填写目前现场的实际剩余量，系统一起处理纠错与原单补记。</p>' : '<p>需要改账时填入各货位实盘余量。图上位置修正或经核实账实一致时，可直接记录处理结果。</p>'}<div class="wh-form" data-wh-observations>${lines.map(line => observationField(line,pending)).join('')}</div>${itemIds.length ? `<details class="wh-extra-observation"><summary>补充复点货位</summary><div class="wh-form-grid"><label>物资<select data-wh-extra-item>${options(itemIds.map(item => [item,itemById(item)?.name || '物资']))}</select></label><label>层位<select data-wh-extra-position>${options(locations().map(location => [locationId(location),locationName(location)]))}</select></label></div>${button('添加该货位','extra-observation')}</details>` : ''}<label>处理结果<textarea name="reason" required maxlength="240" rows="3"></textarea></label><button class="wh-button wh-button--primary">确认处理</button></form>`);
  }

  function observationField(line, required = false) {
    const item = itemById(line.item_id);
    const position = locById(line.position_id);
    const current = binsOf(item || {}).find(entry => same(entry.id,line.position_id))?.row.quantity ?? 0;
    return `<label class="wh-observation"><span>${esc(item?.name || '物资')} · ${esc(position ? locationName(position) : '货位')}<small>当前账面 ${esc(quantity(item,current))}${line.observed_quantity == null ? '' : ` · 报告实见 ${esc(quantity(item,line.observed_quantity))}`}</small></span><input type="number" min="0" step="1" inputmode="numeric" data-wh-observation data-wh-item="${esc(line.item_id)}" data-wh-position="${esc(line.position_id)}" data-wh-version="${esc(position?.version)}" aria-label="${esc(`${item?.name || '物资'} ${position ? locationName(position) : ''}实盘剩余量`)}"${required ? ' required' : ''}></label>`;
  }

  function addObservation(form) {
    const item = Number(form.querySelector('[data-wh-extra-item]').value);
    const position = Number(form.querySelector('[data-wh-extra-position]').value);
    const section = form.querySelector('[data-wh-observations]');
    const existing = Array.from(section.querySelectorAll('[data-wh-observation]')).find(input => same(input.dataset.whItem,item) && same(input.dataset.whPosition,position));
    if (existing) { existing.focus(); return; }
    section.insertAdjacentHTML('beforeend',observationField({item_id:item,position_id:position}));
    section.lastElementChild.querySelector('input')?.focus();
  }

  function renderCatalog() {
    const items = activeItems();
    const archived = catalog().filter(item => item.active === false);
    heading('物资档案与库存',`${fmt(items.length)} 种物资`,`<div class="wh-catalog-primary">
      <a class="wh-button wh-export" ${state.permissions?.export_inventory===false?'hidden':''} href="${esc(exportLink())}" download><span aria-hidden="true">↓</span> 导出库存 Excel</a>
      ${sites().filter(row => row.manage).length > 1 && state.permissions?.export_inventory ? `<a class="wh-button" href="${esc(portalPath(scoped('/inventory/export.xlsx?all_warehouses=true')))}" download>导出所管仓库</a>` : ''}
      ${button('盘点与校准','calibrate','','primary')}
    </div><div class="wh-catalog-utilities">${button('查收发记录','history')}${button('添加物资','new-item')}</div>`);
    const card = item => {
      const id = itemId(item);
      const bins = binsOf(item).filter(({row}) => visibleBalance(row));
      return `<article class="wh-item-card wh-catalog-card">
        <div class="wh-catalog-item"><h3>${esc(item.name)}</h3>${item.active === false ? tag(item.archived?'全仓已归档':'本仓已停用') : ''}<small>${[item.spec,item.category].filter(Boolean).map(esc).join(' · ')}</small></div>
        <div class="wh-catalog-places">${bins.length ? `<ul aria-label="货位余量">${bins.map(({location,row}) => `<li><span>${esc(locationName(location))}</span><strong>${esc(quantity(item,row.quantity))}</strong>${heldNote(item,row)}${row.reported ? '<span class="wh-catalog-review">待核对</span>' : ''}</li>`).join('')}</ul>` : '<small>暂无在库货位</small>'}</div>
        <div class="wh-catalog-stock"><small>账面库存</small><div>${queryQuantity(item,stockOf(item))}</div></div>
        <div class="wh-catalog-row-actions">${button('编辑资料','edit-item',id)}${item.active !== false && bins.some(({row}) => available(row) > 0) ? button('移位','move',id) : ''}
          ${item.active === false ? item.archived ? button('恢复全仓档案','restore-global',id) : button('恢复本仓使用','restore-local',id) : stockOf(item) === 0 ? (item.linked ? button('本仓停用','pause-item',id) : '') + button('归档物资','archive-item',id) : ''}</div>
      </article>`;
    };
    body.innerHTML = (items.length ? `<div class="wh-results">${items.map(card).join('')}</div>` : empty('暂无在用物资')) +
      (archived.length ? `<details class="wh-archived"><summary>已归档 · ${fmt(archived.length)}（含本仓停用） 种</summary><div class="wh-results">${archived.map(card).join('')}</div></details>` : '');
  }

  function itemDialog(id) {
    const item = id ? itemById(id) : null;
    if (!manager() || id && !item) return;
    openDialog(item ? `编辑 · ${item.name}` : '添加物资',`<form class="wh-form" data-wh-form="catalog" data-wh-item="${esc(id)}"><div class="wh-form-grid"><label>名称<input name="name" value="${esc(item?.name || '')}" required maxlength="100"></label><label>规格<input name="spec" value="${esc(item?.spec || '')}" maxlength="100"></label><label>类目<input name="category" value="${esc(item?.category || '')}" maxlength="50"></label><label>单位<input name="unit" value="${esc(item?.unit || '')}" required maxlength="20" placeholder="箱、个、件"></label></div><label>简称（用顿号分隔）<input name="aliases" value="${esc(item?.aliases?.join('、') ?? '')}" maxlength="240"></label><button class="wh-button wh-button--primary">保存物资</button></form>`);
  }

  async function archiveDialog(id,local=false) {
    if (!manager()) return;
    const source = revision;
    await refresh();
    if (!active() || source !== revision || !manager()) return;
    const item = itemById(id);
    if (!item || item.active === false) { tell('该物资已归档。'); return; }
    if (stockOf(item) !== 0) { tell('该物资仍有库存在货位，请核对全仓余量。','error'); return; }
    if (binsOf(item).some(({row}) => row.reported)) {
      openDialog(`归档 · ${item.name}`,`<p>该物资还有待核对差异或待补记出库。请在负责人待办结清后归档。</p>
        <div class="wh-row-end">${button('打开负责人待办','tasks','','primary')}</div>`);
      return;
    }
    openDialog(`${local?"本仓停用":"全仓归档"} · ${item.name}`,`<form class="wh-form" data-wh-form="${local?"pause":"archive"}" data-wh-item="${esc(id)}">
      <p>${local?"只停用"+esc(siteName(code))+"的物资及提醒，其他仓不变。":"影响所有仓库。须有各相关仓管理权限，且无库存、在途或待核对记录。"}历史记录保留。</p>
      <label>本人登录员工号<input name="employee_no" autocomplete="off" maxlength="40" required></label>
      <button class="wh-button wh-button--primary">${local?"确认停用":"确认归档"}</button></form>`);
  }

  const transferActions = {receive:'确认收货',reject:'拒收退回',return:'确认退回入库',loss:'核销损耗'};
  const transferStates = {transit:'在途',difference:'差异待核对',returning:'待退回',completed:'已签收',lost:'已核销',returned:'已退回'};
  function transferList(rows,taskIds) {
    if (!rows.length) return '';
    const card = row => {
      const actions = row.target===code && ['transit','difference'].includes(row.status) ? ['reject','receive'] :
        row.source===code && row.status==='returning' ? ['return'] :
        row.source===code && row.status==='difference' ? ['loss'] : [];
      return `<article class="wh-task-card"><div class="wh-task-title"><strong>#${row.id} · ${esc(row.name)} ${esc(quantity(row,row.quantity))}</strong>${tag((row.overdue?'超时 · ':'')+transferStates[row.status],row.overdue||row.status==='difference'?'low':row.remaining?'near':'healthy')}</div>
        <p>${esc(siteName(row.source))} → ${esc(siteName(row.target))}</p>
        <small>${esc(row.actor_name)} · ${esc(timeLabel(row.created_at))}</small>
        ${row.note?`<p translate="no">${esc(row.note)}</p>`:''}
        ${row.remaining?`<div class="wh-row-end">待处理 ${esc(quantity(row,row.remaining))}${actions.map(action=>button(transferActions[action],'settle',row.id+':'+action,action==='receive'||action==='return'?'primary':'plain')).join('')}</div>`:''}</article>`;
    };
    const pending = rows.filter(row=>taskIds.includes(row.id));
    const tracking = rows.filter(row=>row.remaining && !taskIds.includes(row.id));
    const done = rows.filter(row=>!row.remaining);
    return `<section class="wh-task-section"><div class="wh-section-heading"><h3>跨仓调拨</h3><span>${pending.length} 单待处理</span></div>
      <div class="wh-results">${pending.map(card).join('')}</div>
      ${tracking.length?`<details><summary>查看进度 · ${tracking.length} 单</summary>${tracking.map(card).join('')}</details>`:''}
      ${done.length?`<details><summary>最近完成</summary>${done.map(card).join('')}</details>`:''}</section>`;
  }

  const fileField = (name,label) => `<label>${esc(label)}<input required type="file" name="${name}" accept="image/*" capture="environment"></label>`;
  const placeField = places => `<label>到<select name="to" required>${places.length===1?'':'<option value="">请选择实际移入货位</option>'}${options(places.map(p=>[p.id,p.label]))}</select></label>`;
  function settlementDialog(value) {
    const [id,action] = value.split(':');
    const row = viewData.transfers.find(entry=>same(entry.id,id));
    if (!row?.remaining || !transferActions[action]) return;
    const stocking = ['receive','return'].includes(action);
    openDialog(transferActions[action]+' · '+row.name,`<form class="wh-form" data-wh-form="settle" data-wh-id="${id}" data-op="${action}" data-revision="${row.revision}" data-remaining="${row.remaining}" data-wh-client="${newSubmissionKey()}">
      <p>${esc(siteName(row.source))} → ${esc(siteName(row.target))} · 待处理 ${esc(quantity(row,row.remaining))}</p>
      ${row.note?`<p>最新说明 · ${esc(row.note)}</p>`:''}
      ${stocking?placeField(locations()):''}
      ${action==='receive'?`<label>实收数量（${esc(row.unit)}）<input name="received" required type="number" min="0" max="${row.remaining}" value="${row.remaining}"></label>`:''}
      ${stocking?fileField('evidence','拍摄放置后的货位'):''}
      ${action!=='return'?`<label>${stocking?'少收时填写差异':'原因'}<input name="reason" maxlength="300" ${stocking?'':'required'}></label>`:''}
      <button class="wh-button wh-button--primary">${transferActions[action]}</button></form>`);
  }

  function moveFields(form) {
    const target = form.elements.destination.value;
    const local = target===code;
    const direct = !local && site(target)?.manage;
    const from = locById(form.elements.from.value);
    form.querySelector('[data-wh-move-fields]').innerHTML = local ?
      '<small>移位后两个货位待补照。</small>'+placeField(locations()) :
      (direct?'':fileField('outPhoto',siteName(code)+' · '+(from?.label || '原货位')+' 剩余物资'))+
      (direct ? `<label>交接方式<select name="handoff"><option value="direct">本人搬运 · 同时入账</option><option value="transit">在途 · 等待对方签收</option></select></label>
      <div data-wh-arrival>${placeField(site(target).positions)}</div><div data-wh-evidence></div>` : '<small>调出后通知对方负责人签收。</small>');
    form.querySelector('button').textContent = local?'确认移位':direct?'下一步 · 拍照':'确认调出';
  }

  async function transferPhoto(form,name) {
    const field = form.elements[name];
    const siteCode = name==='inPhoto' ? form.elements.destination.value : code;
    const pid = name==='outPhoto' ? form.elements.from.value : form.elements.to.value;
    const binding = 'transfer:'+form.dataset.whClient+':'+pid;
    if (field.dataset.binding !== binding) {
      const file = field.files[0];
      const result = await uploadPositionPhoto(file,binding,siteCode);
      if (file !== field.files[0]) throw new Error('照片已更换，请重新提交。');
      field.dataset.upload = result.id;
      field.dataset.binding = binding;
    }
    return field.dataset.upload;
  }

  async function settle(form) {
    const {whId,op:action,whClient,revision,remaining} = form.dataset;
    const payload = {client_id:whClient,action,expected_remaining:Number(remaining),expected_revision:Number(revision),
      quantity:Number(form.elements.received?.value ?? remaining),note:form.elements.reason?.value.trim() || ''};
    if (payload.quantity<payload.expected_remaining && !payload.note) throw new Error('请填写少收原因。');
    if (form.elements.to && payload.quantity) {
      const place = locById(form.elements.to.value);
      Object.assign(payload,{position_id:place.id,version:place.version,photo_id:await transferPhoto(form,'evidence')});
    }
    try {
      return await commit('/transfers/'+whId,'POST',payload,result=>transferStates[result.status]);
    } catch (error) {
      const latest = error.detail?.transfer;
      if (error.status!==409 || !latest || !form.isConnected || !active()) throw error;
      const position = snapshot();
      form.replaceChildren();
      await refresh();
      if (!active() || !form.isConnected) return;
      await navigation.back();
      await restorePage(position);
      tell(`调拨已更新 · ${transferStates[latest.status]} · 待处理 ${quantity(latest,latest.remaining)}${latest.note?' · '+latest.note:''}。请核对后重新操作。`,'error');
    }
  }

  async function moveDialog(id, fromId,offer) {
    if (!manager()) return;
    const ticket = dialogRevision;
    await refresh();
    if (!active() || ticket !== dialogRevision) return;
    const item = itemById(id);
    if (!item) return;
    const stocked = binsOf(item).filter(({row}) => available(row) > 0);
    if (!stocked.length) return;
    openDialog(`移位 · ${item.name}`,`<form class="wh-form" data-wh-form="move" data-wh-item="${esc(id)}">
      <label>移入仓库<select name="destination">${options(sites().map(row=>[row.code,row.name]),code)}</select></label>
      <label>从<select name="from" required>${options([...stocked.length===1?[]:[['','请选择原货位']], ...stocked.map(({id:binId,location,row}) => [binId,`${locationName(location)} · 可移 ${quantity(item,available(row))}`])],fromId)}</select></label>
      <label>移位数量（${esc(item.unit)}）<input type="number" min="1" max="1000000" step="1" inputmode="numeric" name="quantity" required></label>
      <div class="wh-form" data-wh-move-fields></div>
      <button class="wh-button wh-button--primary">确认移位</button></form>`);
    const form = dialogBody.querySelector('[data-wh-form="move"]');
    form.dataset.whClient = newSubmissionKey();
    if (offer && site(offer.target)) {
      form.elements.destination.value = offer.target;
      form.elements.quantity.value = offer.amount;
    }
    moveFields(form);
  }

  async function calibrationDialog(id) {
    if (!manager()) return;
    const ticket = dialogRevision;
    await refresh();
    if (!active() || ticket !== dialogRevision) return;
    const choices = locations().map(place => [locationId(place),locationName(place)]);
    openDialog('盘点与校准',`<form class="wh-form" data-wh-form="calibration">
      <label>货位<select name="position_id" data-wh-field="calibration-position" required>${options([['','请选择实际货位'], ...choices],id)}</select></label>
      <div class="wh-form" data-wh-calibration-items></div>
      <label>最新现场照 <small>可选</small><input type="file" accept="image/*" capture="environment" name="file"></label><p class="wh-annotation">只登记实盘余量时，系统会生成该货位的补照待办。</p>
      <label>校准原因 <small>填写实盘数量时必填</small><textarea name="reason" rows="2" maxlength="240"></textarea></label>
      <button class="wh-button wh-button--primary">保存校准</button></form>`);
    const form = dialogBody.querySelector('[data-wh-form="calibration"]');
    form.dataset.whClient = newSubmissionKey();
    renderCalibrationItems(form, id);
  }

  function calibrationRow(item, position) {
    const balance = binsOf(item).find(entry => same(entry.id,position.id))?.row.quantity ?? 0;
    return `<label class="wh-observation"><span>${esc(item.name)}<small>账面 ${esc(quantity(item,balance))}</small></span>
      <input type="number" min="0" max="1000000" step="1" inputmode="numeric" data-wh-calibration-item="${esc(itemId(item))}" aria-label="${esc(item.name)}实盘余量" placeholder="实盘余量"></label>`;
  }

  function renderCalibrationItems(form, id) {
    const place = locById(id);
    const host = form.querySelector('[data-wh-calibration-items]');
    form.dataset.whVersion = place?.version ?? '';
    host.replaceChildren();
    if (!place) return;
    const items = catalog().filter(item => item.active !== false);
    const present = items.filter(item => binsOf(item).some(entry => same(entry.id,id)));
    const presentIds = new Set(present.map(itemId));
    const other = items.filter(item => !presentIds.has(itemId(item)));
    host.innerHTML = `<p class="wh-annotation">只填写已清点的物资，填 0 表示现场已清空。</p>
      <div class="wh-form" data-wh-calibration-rows>${present.map(item => calibrationRow(item,place)).join('')}</div>
      ${other.length ? `<div class="wh-form-grid"><label>同货位其他物资<select data-wh-calibration-choice>${options(other.map(item => [itemId(item),item.name]))}</select></label>${button('加入复点','calibration-add')}</div>` : ''}`;
  }

  async function renderHistory(stillHere) {
    heading('收发与调整记录','',navigation.parent() === 'catalog' ? '' : button('物资档案与库存','catalog'));
    const report = await api('/transactions');
    if (!stillHere()) return;
    const labels = {inbound:'入库',outbound:'出库',opening:'期初盘点',adjustment:'库存调整',correction:'单据纠错',calibration:'货位校准',photo:'更新现场照',move:'货位移位',transfer_in:'调入',transfer_out:'调出',transfer_return:'调拨退回'};
    const statuses = {posted:'已入账',pending:'待核对',draft:'待确认',closed:'已关闭'};
    const rows = report.items ?? [];
    body.innerHTML = rows.length ? `<div class="wh-results">${rows.map(row => `<article class="wh-item-card wh-history-card"><div class="wh-task-title"><div><strong>${labels[row.kind] || '仓储单据'} · ${esc(row.id)}</strong><small>${[row.actor_name,timeLabel(row.posted_at ?? row.created_at)].filter(Boolean).map(esc).join(' · ')}</small></div>${tag(statuses[row.status] || row.status,row.status === 'posted' ? 'healthy' : 'near')}</div><div class="wh-row-end">${button('查看单据','history-record',row.id)}</div></article>`).join('')}</div>` : empty('暂无出入库和调整记录');
  }

  async function historyDialog(id) {
    const version = openDialog('仓储单据',empty('正在载入单据'));
    const row = await api(`/transactions/${encodeURIComponent(id)}`);
    if (!active() || version !== dialogRevision || !dialog.open) return;
    const lines = row.lines ?? [];
    const receipts = row.receipts ?? [];
    const photos = row.photos ?? [];
    const movements = row.movements ?? [];
    viewData.historyRecord = row;
    const grouped = [...lines, ...receipts].map(line => {
      const item = itemById(line.item_id);
      const place = locById(line.position_id);
      const details = [];
      if (place) details.push(locationName(place));
      if (line.quantity !== undefined) details.push(quantity(item,line.quantity));
      const movement = movements.find(entry => same(entry.item_id,line.item_id) && same(entry.position_id,line.position_id));
      if (movement?.position_id != null && lines.includes(line)) details.push(`余量 ${fmt(movement.quantity_before)} → ${fmt(movement.quantity_after)}`);
      if (line.received != null && receipts.includes(line)) details.push(`实收 ${quantity(item,line.received)}`);
      if (line.damaged) details.push(`破损 ${quantity(item,line.damaged)}`);
      if (line.direct_quantity != null && (line.direct_quantity || row.kind === 'correction')) details.push(`直用 ${quantity(item,line.direct_quantity)}`);
      if (movement?.correction_version) details.push(`当前有效 ${quantity(item,movement.effective_quantity)}`);
      if (line.direct_destination) details.push(line.direct_destination);
      if (line.note && receipts.includes(line)) details.push(`收货说明 ${line.note}`);
      if (item?.active === false) details.push('请先恢复物资再纠正');
      const canCorrect = item?.active !== false && row.status === 'posted' && ['inbound','outbound'].includes(row.kind) && (lines.includes(line) || line.direct_quantity);
      return `<div class="wh-history-line"><div><strong>${esc(item?.name ?? line.item_name ?? '物资')}</strong><small>${details.map(esc).join(' · ')}</small></div>${canCorrect ? `<button type="button" class="wh-button wh-button--plain" ${actionAttrs('correct-record',line.item_id)} data-wh-location="${esc(line.position_id ?? '')}">${lines.includes(line) ? '纠正数量' : '纠正直用量'}</button>` : ''}</div>`;
    });
    const evidence = photos.map(photo => {
      if (!photo.cleared_at) return photoMarkup(photo,'本单照片');
      const place = locById(photo.position_id);
      const details = [place ? locationName(place) : '',photo.updated_by,timeLabel(photo.captured_at)].filter(Boolean);
      return `<div class="wh-cleared-photo"><strong>照片已按保留规则清理</strong><small>${details.map(esc).join(' · ')}</small></div>`;
    }).join('');
    openDialog(`单据 · ${row.id}`,`<p>${[row.actor_name,timeLabel(row.posted_at ?? row.created_at)].filter(Boolean).map(esc).join(' · ')}</p>${row.reason ? `<p>${esc(row.reason)}</p>` : ''}${row.related_id ? `<p>关联原单 ${esc(row.related_id)}</p>` : ''}<div class="wh-transaction-lines">${grouped.join('')}</div>${photos.length ? `<div class="wh-transaction-photos">${evidence}</div>` : ''}`);
  }

  async function correctDialog(itemValue, placeValue) {
    const row = viewData.historyRecord;
    const item = itemById(itemValue);
    if (!manager() || !row || !item || item.active === false) return;
    const place = locById(placeValue);
    const movement = row.movements?.find(m => same(m.item_id,itemValue) && same(m.position_id,placeValue));
    const position = row.positions?.find(p => same(p.id,placeValue));
    const effective = movement?.effective_quantity == null ? '' : ' · 当前有效 '+quantity(item,movement.effective_quantity);
    openDialog('纠正原单数量',`<form class="wh-form" data-wh-form="correct" data-wh-id="${esc(row.id)}" data-wh-item="${esc(itemValue)}" data-wh-location="${esc(placeValue)}" data-wh-version="${esc(position?.version ?? place?.version)}" data-wh-correction="${esc(movement?.correction_version ?? 0)}"><p>原单 ${esc(row.id)} · ${esc(item.name)} · ${esc(place ? locationName(place) : '到货直用')}${esc(effective)}</p><label>纠正后的单据总量（${esc(item.unit)}）<input type="number" name="quantity" min="0" step="1" inputmode="numeric" required></label><label>纠正原因<textarea name="reason" rows="3" required maxlength="240"></textarea></label><button class="wh-button wh-button--primary">确认纠错</button></form>`);
  }

  const scroller = shell.closest('.app-shell');

  function snapshot() {
    const details = Array.from(body.querySelectorAll('details'));
    return {
      view, allSites, quickLocation, finder:view === 'query' ? {...finder} : undefined,
      scroll:scroller?.scrollTop || 0, windowScroll:window.scrollY,
      expanded:details.flatMap((node,index) => node.open ? [index] : []),
    };
  }

  function restoreScroll(position) {
    const ticket = revision;
    const apply = () => {
      if (!active() || ticket !== revision) return;
      scroller?.scrollTo(0,position.scroll || 0);
      window.scrollTo(0,position.windowScroll || 0);
    };
    apply();
    requestAnimationFrame(apply);
  }

  async function restorePage(position) {
    if (position.finder) Object.assign(finder,position.finder);
    if (position.view === 'query' && position.allSites) {
      const ticket = revision;
      const loaded = await loadNetwork('query');
      if (!active() || ticket !== revision) return;
      network = loaded;
    }
    await show(position.view,{network:position.allSites});
    if (!active() || view !== position.view) return;
    if (view === 'home' && position.quickLocation && locById(position.quickLocation)) {
      quickLocation = position.quickLocation;
      renderQuickLocation(locById(quickLocation));
    }
    const details = body.querySelectorAll('details');
    for (const index of position.expanded ?? []) if (details[index]) details[index].open = true;
    restoreScroll(position);
  }

  async function returnLayer({kind,from}) {
    if (kind === 'dialog') {
      closeDialog();
      restoreScroll(from);
      return;
    }
    if (kind === 'step') {
      const done = body.querySelector('[data-we-complete]');
      if (done) { done.click(); return; }
      const edit = body.querySelector('[data-we-edit]');
      if (edit?.disabled) return navigation.back();
      edit?.click();
      restoreScroll(from);
      return;
    }
    await restorePage(from);
  }

  function visit(next, prefill) {
    if (next === 'home') return navigation.top() ? navigation.back() : show('home');
    navigation.enter('page',next);
    return show(next,prefill);
  }

  async function show(next, prefill) {
    if (!active()) return;
    if ((['catalog','history'].includes(next) && !manager()) || (next === 'in' && !receive())) next = 'home';
    if (next === 'tasks' && !dispatch()) next = 'home';
    if (next === 'out' && !dispatch() || ['query','assessment'].includes(next) && !canRead()) next = 'home';
    const previous = view;
    if (entryCleanup) { entryCleanup(); entryCleanup = undefined; }
    quickLocation = '';
    quickRequest += 1;
    closeDialog();
    if (view !== next) allSites = Boolean(prefill?.network);
    view = next;
    const renderId = ++revision;
    const stillHere = () => active() && renderId === revision;
    tell('');
    if (next==='out' || next==='query' && !allSites) {
      await refresh();
      if (!stillHere()) return;
    }
    if (previous !== next) {
      scroller?.scrollTo(0,0);
      window.scrollTo(0,0);
    }
    if (next === 'home') { renderHome(); return; }
    if (next === 'query') { renderQuery(); return; }
    heading({assessment:'物资评估',tasks:manager() ? '负责人待办' : '货位待补照',catalog:'物资档案与库存',history:'收发与调整记录',in:'入库',out:'出库'}[next] || '物资管理','');
    body.innerHTML = empty('正在载入');
    if (next === 'assessment') return renderAssessment(stillHere);
    if (next === 'tasks') return renderTasks(stillHere);
    if (next === 'catalog') { renderCatalog(); if (prefill?.offer) return moveDialog(prefill.offer,null,prefill); return; }
    if (next === 'history') return renderHistory(stillHere);
    if (next === 'out' || next === 'in') {
      header.querySelector('h2').classList.add('wh-visually-hidden');
      const host = document.createElement('div');
      body.replaceChildren(host);
      const leaveEntry = () => navigation.back(navigation.top() === 'step' ? 2 : 1);
      const clean = await renderWarehouseEntry(host,{mode:next,state,api,prefill,onNetwork:async item=>{
        try {
          const loaded = await loadNetwork('query');
          if (!stillHere()) return;
          network = loaded;
          Object.assign(finder,{word:item.name,selected:item.id,item:item.id,category:'',shelf:'',location:''});
          await visit('query',{network:true});
        } catch(error) {handleError(error);}
      },
        backLabel:previous === 'query' ? '查物资' : '物资管理',
        onBack:() => leaveEntry().catch(handleError),
        onCheckout:() => { if (stillHere()) navigation.enter('step'); },
        onEdit:() => { if (stillHere() && navigation.top() === 'step') navigation.back().catch(handleError); },
        onComplete:async result => {
          if (!stillHere()) return;
          const done = host.querySelector('[data-we-complete]');
          if (done.disabled) return;
          done.disabled = true;
          done.setAttribute('data-we-busy','');
          try {
            await refresh();
          } catch {
            if (stillHere()) tell('单据已提交，库存刷新失败。请点“完成”重新读取库存。','error');
            return;
          } finally {
            done.disabled = false;
            done.removeAttribute('data-we-busy');
          }
          if (!stillHere()) return;
          changed();
          await leaveEntry();
          if (!active()) return;
          tell(result?.status === 'pending' ? `已提交差异待办，原出库单 ${result.id} 待核对。` : result?.deferred_photo_positions?.length ? `已确认${next === 'out' ? '出库' : '入库'}，${result.deferred_photo_positions.length} 个货位待补照。` : result?.id ? `已确认单据 ${result.id}` : '单据已提交。');
        },
      });
      if (typeof clean === 'function') {
        if (stillHere()) entryCleanup = clean;
        else clean();
      }
    }
  }

  function changed() {
    Promise.resolve().then(onChanged).catch(() => {});
  }

  function handleError(error) {
    if (error?.name === 'AbortError' || !active()) return;
    if (dialog.open) dialogError(error?.message || '操作暂未完成，请重试。');
    else tell(error?.message || '操作暂未完成，请重试。','error');
  }

  async function commit(path, method, payload, message) {
    const result = await api(path,payload === undefined ? {method} : json(method,payload));
    if (!active()) return;
    if (path==='/transfers') dialogBody.querySelector('[data-reserved]')?.removeAttribute('data-reserved');
    const current = view;
    const position = snapshot();
    await refresh();
    if (!active() || view !== current) return;
    if (dialog.open) await navigation.back();
    if (!active() || view !== current) return;
    await restorePage(position);
    tell(typeof message === 'function' ? message(result) : message);
    changed();
  }

  async function changeSite(next, jump, prefill) {
    if (!active() || !site(next)) return;
    navigation.dispose();
    clearTimeout(expiryTimer);
    clearTimeout(networkTimer);
    try { localStorage.setItem(preference,next); } catch {}
    return renderWarehouse(root,{...context, warehouseCode:next, jump, prefill, openTaskId:null, initialView:null});
  }

  async function click(control) {
    const {whAction:action,whId:id,whLocation:locationIdValue} = control.dataset;
    if (action === 'scope') {
      const ticket = revision;
      if (id==='1' && view==='query') {
        const loaded = await loadNetwork('query');
        if (!active() || ticket!==revision) return;
        network = loaded;
      }
      allSites = id==='1';
      finder.shelf = finder.location = '';
      return show(view);
    }
    if (action === 'net-out') return changeSite(id,'out',{itemId:Number(control.dataset.whItem),locationId:Number(locationIdValue)});
    if (action === 'offer') return changeSite(id,'catalog',{offer:control.dataset.whItem,target:control.dataset.target,amount:control.dataset.amount});
    if (action === 'net-photo') {
      const place = network.find(wh=>wh.code===id)?.positions.find(p=>same(p.id,locationIdValue));
      const label = siteName(id)+' · '+place.label;
      return openDialog(label,`<figure class="wh-photo-full"><img src="${esc(trustedPhotoPath(photoOf(place)))}" alt="${esc(label)}"><figcaption class="wh-photo-position">${esc(label)}</figcaption></figure>`);
    }
    if (action === 'sites') return openDialog('切换仓库',`<div class="wh-site-list">${sites().map(row =>
      `<div class="wh-site-row"><button type="button" ${actionAttrs('site',row.code)} aria-pressed="${row.code===code}">${row.cover ? `<img class="wh-cover" alt="" src="${esc(portalPath(scoped('/cover?v='+row.cover_version,row.code)))}">` : `<b class="wh-cover" aria-hidden="true">${row.code==='drop'?'地':'架'}</b>`}<span>${esc(row.name)}<small>${row.positions.length} 个货位${row.manage?' · 负责人':''}</small></span>${row.code===code?'✓':'›'}</button>${row.manage ? button('编辑','cover',row.code) : ''}</div>`).join('')}</div>`);
    if (action==='cover' && site(id)?.manage) {
      const row=site(id);
      return openDialog('编辑仓库',`<form class="wh-form" data-wh-form="cover" data-wh-id="${esc(id)}" data-version="${row.cover_version}" data-original="${esc(row.name)}">
        <label>仓库名称<input name="name" maxlength="24" required value="${esc(row.name)}"></label>
        <img class="wh-cover-preview" ${row.cover ? 'src="'+esc(portalPath(scoped('/cover?v='+row.cover_version,id)))+'"' : 'hidden'} alt="仓库封面">
        <label>${row.cover?'更换':'添加'}封面（选填）<input type="file" name="file" accept="image/*"></label>
        <button class="wh-button wh-button--primary">保存修改</button></form>`);
    }
    if (action === 'site') return id===code ? navigation.back() : changeSite(id,view==='tasks'?'tasks':'home');
    if (['home','out','in','query','assessment','tasks','catalog','history'].includes(action)) return visit(action);
    if (action === 'quick-location' && canRead()) return selectQuickLocation(id);
    if (action === 'query-filter' && canRead()) return queryFilterDialog();
    if (action === 'query-clear') {
      const input = body.querySelector('[data-wh-field="query-word"]');
      input.value = '';
      input.dispatchEvent(new Event('input',{bubbles:true}));
      input.focus();
      return;
    }
    if (action === 'query-reset') {
      const form = control.form;
      for (const input of form.querySelectorAll('input[value=""]')) input.checked = true;
      filterLayers(form,'');
      return;
    }
    if (action === 'query-bin' && canRead()) return queryBinDialog(id,locationIdValue);
    if (action === 'query-receipt' && canRead()) {
      const item = itemById(id);
      const photo = item?.receipt_photo;
      const path = trustedPhotoPath(photo);
      if (!path) return;
      const date = photo.captured_at ? '拍摄于 ' + timeLabel(photo.captured_at) : '入库于 ' + timeLabel(photo.posted_at);
      openDialog(`${item.name} · 最近入库照`,`<div class="wh-query-sheet wh-stock-detail">
        <a class="wh-photo-full" href="${esc(path)}" target="_blank" rel="noopener"><img src="${esc(path)}" alt="${esc(item.name)}最近入库照"></a>
        <p class="wh-annotation">${esc(date)}</p>${button('返回货位','close-dialog','','secondary')}</div>`);
      return;
    }
    if (action === 'location-photo' && canRead()) {
      const place = locById(id);
      const photo = place && photoOf(place);
      const path = trustedPhotoPath(photo);
      if (!path) return;
      const label = labelAt(place);
      openDialog(label + '现场照片',`<figure class="wh-photo-full"><img src="${esc(path)}" alt="${esc(label)}现场照片"><figcaption class="wh-photo-position">${esc(label)}</figcaption></figure>
        <p class="wh-annotation">${photo.updated_at || photo.captured_at ? `更新于 ${esc(timeLabel(photo.updated_at || photo.captured_at))}` : ''}${photo.updated_by ? ` · ${esc(photo.updated_by)}` : ''}</p>`);
      return;
    }
    if (action === 'quick-query' && canRead()) {
      const place = locById(id);
      if (!place) return;
      Object.assign(finder,{word:'',category:'',shelf:shelfOf(place),location:id,item:'',selected:''});
      return visit('query');
    }
    if (action === 'query-stock-item' && canRead()) {
      const item = itemById(id);
      if (!item) return;
      Object.assign(finder,{word:item.name,category:'',shelf:'',location:'',item:id,selected:id});
      return visit('query');
    }
    if (action === 'out-bin') return visit('out',{itemId:Number(id),locationId:Number(locationIdValue)});
    if (action === 'query-item') { finder.item = control.getAttribute('aria-expanded') === 'true' ? null : id; renderQueryResults(); body.querySelector(`[data-wh-action="query-item"][data-wh-id="${CSS.escape(id)}"]`)?.focus(); return; }
    if (action === 'close-dialog' && !committing) return navigation.back();
    if (action === 'owner-dialog') { ownerDialog(); return; }
    if (action === 'owner-add' && hr()) return commit('/managers','POST',{employee_id:Number(id)},'已添加四仓负责人。');
    if (action === 'owner-remove' && hr()) {
      const owner = owners().find(person => same(person.id,id));
      if (owner) openDialog('撤下负责人',`<form class="wh-form" data-wh-form="owner-remove" data-wh-id="${esc(id)}"><p>确认撤下 ${esc(owner.name)} 在全部四仓的负责人权限。</p><button class="wh-button wh-button--primary">确认撤下</button></form>`);
      return;
    }
    if (action === 'report') { reportDialog(id,locationIdValue); return; }
    if (action === 'photo-report') return photoReportDialog(id);
    if (action === 'photo-complete') return photoTaskDialog(id);
    if (action === 'settle' && manager()) return settlementDialog(id);
    if (action === 'move') return moveDialog(id,locationIdValue);
    if (action === 'rule') { ruleDialog(id); return; }
    if (action === 'new-item' || action === 'edit-item') { itemDialog(id); return; }
    if (action === 'pause-item') return archiveDialog(id,true);
    if (action === 'archive-item') return archiveDialog(id);
    if (['restore-global','restore-local'].includes(action) && manager())
      return commit(`/items/${encodeURIComponent(id)}/${action}`,'POST',{},action==='restore-local'?'已恢复本仓使用。':'已恢复全仓档案，原有本仓停用设置保留。');
    if (action === 'calibrate') return calibrationDialog(id);
    if (action === 'calibration-add') {
      const form = control.form;
      const choice = form.querySelector('[data-wh-calibration-choice]');
      const item = itemById(choice.value);
      const place = locById(form.elements.position_id.value);
      if (item && place) {
        form.querySelector('[data-wh-calibration-rows]').insertAdjacentHTML('beforeend',calibrationRow(item,place));
        choice.selectedOptions[0].remove();
        if (!choice.options.length) choice.closest('.wh-form-grid').hidden = true;
      }
      return;
    }
    if (action === 'history-record') return historyDialog(id);
    if (action === 'correct-record') return correctDialog(id,locationIdValue);
    if (action === 'issue-claim') return commit(`/issues/${encodeURIComponent(id)}/claim`,'POST',{},'已接手待办。');
    if (action === 'issue-transfer' || action === 'alert-transfer') { transferDialog(action.split('-')[0],id); return; }
    if (action === 'issue-resolve') return resolveDialog(id);
    if (action === 'extra-observation') { addObservation(control.closest('form')); return; }
    if (action === 'alert-claim' || action === 'alert-wait') return commit(`/alerts/${encodeURIComponent(id)}`,'PATCH',{status:action === 'alert-claim' ? 'processing' : 'waiting_restock'},action === 'alert-claim' ? '已接手预警。' : '已标记待补货。');
  }

  const numeric = value => value == null || value === '' ? null : Number(value);

  async function submit(form) {
    const {whForm:type,whItem:item,whLocation:location,whId:id} = form.dataset;
    const fields = new FormData(form);
    const get = name => fields.get(name);
    if (type === 'cover' && site(id)?.manage) {
      const upload = new FormData();
      const name = get('name').trim();
      if (!name) throw new Error('请填写仓库名称');
      upload.append('name',name);
      upload.append('original',form.dataset.original);
      const file = form.elements.file.files[0];
      if (file) upload.append('file',await compressWarehousePhoto(file),'cover.jpg');
      upload.append('version',form.dataset.version);
      const saved = await request(scoped('/cover',id),{method:'PUT',body:upload});
      if (active()) {
        Object.assign(site(id),{name,cover:site(id).cover || Boolean(file),cover_version:saved.version});
        shell.querySelector('.wh-site strong').textContent = siteName(code);
        const cached = network.find(wh=>wh.code===id);
        if (cached) cached.name = name;
        if (view==='query' && allSites) renderQueryResults();
        if (view==='assessment' && allSites) await renderAssessment(()=>active() && view==='assessment' && allSites);
        if (view==='tasks') await renderTasks(()=>active() && view==='tasks');
        return click(shell.querySelector('[data-wh-action="sites"]'));
      }
    }
    if (type === 'query-filter') {
      const shelf = get('shelf') || '';
      const floor = locations().find(place => ground(place) && shelfOf(place) === shelf);
      finder.shelf = shelf;
      finder.location = floor ? key(locationId(floor)) : get('location') || '';
      finder.category = get('category') || '';
      finder.item = finder.selected || '';
      await navigation.back();
      if (!active() || view !== 'query') return;
      renderQueryResults();
      return;
    }
    if (type === 'owner-search') {
      const query = key(get('query')).trim();
      if (!query) return;
      const ticket = dialogRevision;
      const region = dialogBody.querySelector('[data-wh-owner-results]');
      region.innerHTML = '<p>正在查找…</p>';
      const result = await api(`/manager-candidates?q=${encodeURIComponent(query)}`);
      if (!active() || ticket !== dialogRevision || !dialog.open) return;
      const rows = result.items ?? [];
      region.innerHTML = rows.length ? `<ul class="wh-owner-list">${rows.map(person => `<li><div><strong>${esc(person.name)}</strong><small>${[person.employee_no,person.role].filter(Boolean).map(esc).join(' · ')}</small></div>${owners().some(owner => same(owner.id,person.id)) ? tag('已安排','healthy') : button('添加','owner-add',person.id,'primary')}</li>`).join('')}</ul>` : empty('未找到符合条件的账号');
      return;
    }
    if (type === 'owner-remove') return commit(`/managers/${encodeURIComponent(id)}`,'DELETE',undefined,'已撤下四仓负责人。');
    if (type === 'photo-report' || type === 'report' && get('reason') === 'photo') {
      return commit(`/positions/${encodeURIComponent(location)}/photo-task/report`,'POST',{photo_id:form.dataset.whPhoto,note:get('note')},'已报告，仓库负责人可在待办跟进。');
    }
    if (type === 'report') return commit('/issues','POST',{item_id:Number(item),position_id:Number(location),reason:get('reason'),observed_quantity:numeric(get('observed_quantity')),note:get('note')},'已报告，仓库负责人将收到待办。');
    if (type === 'rule') {
      const values = Object.fromEntries(['minimum','lead_days','safety_days','target_days'].map(name => [name,numeric(get(name))]));
      return commit(`/assessment/${encodeURIComponent(item)}`,'PUT',values,'已保存评估设置。');
    }
    if (type === 'catalog') {
      const payload = {name:get('name'),spec:get('spec'),category:get('category'),unit:get('unit'),aliases:key(get('aliases')).split(/[、,，]/).map(name => name.trim()).filter(Boolean)};
      return commit(item ? `/items/${encodeURIComponent(item)}` : '/items',item ? 'PUT' : 'POST',payload,'已保存物资档案。');
    }
    if (type === 'pause') return commit(`/items/${encodeURIComponent(item)}/pause`,'POST',{employee_no:get('employee_no')},'已在本仓停用。');
    if (type === 'archive') return commit(`/items/${encodeURIComponent(item)}/archive`,'POST',{employee_no:get('employee_no')},'已归档物资。');
    if (type==='settle' && manager()) return settle(form);
    if (type==='move' && manager() && get('destination')!==code) {
      const target = get('destination');
      const from = locById(get('from'));
      const payload = {client_id:form.dataset.whClient,item_id:Number(item),target,quantity:Number(get('quantity')),
        from_position_id:from.id,from_version:from.version};
      if (get('handoff')==='direct' && !form.dataset.reserved) {
        const to = site(target).positions.find(place=>same(place.id,get('to')));
        await api('/transfers/reserve',json('POST',payload));
        if (!form.isConnected) return api('/transfers/cancel',json('POST',{client_id:payload.client_id}));
        form.dataset.reserved = 'yes';
        form.querySelectorAll('select,input').forEach(el=>el.inert=true);
        form.querySelector('[data-wh-evidence]').innerHTML =
          '<small>已预留 10 分钟，关闭将释放。搬运后拍摄两处货位。</small>'+
          fileField('outPhoto',labelAt(from)+' 剩余物资')+
          fileField('inPhoto',siteName(target)+' · '+to.label+' 放置后货位');
        form.querySelector('button').textContent='确认调拨';
        return;
      }
      payload.from_photo_id = await transferPhoto(form,'outPhoto');
      if (get('handoff')==='direct') {
        const to = site(target).positions.find(place=>same(place.id,get('to')));
        Object.assign(payload,{to_position_id:to.id,to_version:to.version,to_photo_id:await transferPhoto(form,'inPhoto')});
      }
      const send = () => commit('/transfers','POST',payload,result=>result.remaining?'已调出，等待对方签收。':'调拨完成，两仓已入账。');
      try { return await send(); }
      catch (error) {
        if (error.detail?.code !== 'HOLD_EXPIRED' || !form.dataset.reserved) throw error;
        const {client_id,item_id,target,quantity,from_position_id,from_version} = payload;
        await api('/transfers/reserve',json('POST',{client_id,item_id,target,quantity,from_position_id,from_version}));
        return send();
      }
    }
    if (type === 'move' && manager()) {
      const from = locById(get('from'));
      const to = locById(get('to'));
      if (!from || !to || same(from.id,to.id)) throw new Error('请选择不同的原货位和实际移入货位。');
      return commit('/moves','POST',{client_id:form.dataset.whClient,item_id:Number(item),from_position_id:from.id,to_position_id:to.id,
        from_version:from.version,to_version:to.version,quantity:Number(get('quantity'))},'移位已登记，两个货位待补照。');
    }
    if (type === 'correct') {
      try {
        return await commit(`/transactions/${encodeURIComponent(id)}/correct`,'POST',{
          item_id:Number(item),position_id:numeric(location),quantity:Number(get('quantity')),
          version:numeric(form.dataset.whVersion),correction_version:Number(form.dataset.whCorrection),reason:get('reason')
        },'已保留原单并记录纠错。');
      } catch (error) {
        if (error.status === 409 && form.isConnected && active() && view === 'history') {
          await refresh();
          if (form.isConnected && active() && dialog.open) await historyDialog(id);
        }
        throw error;
      }
    }
    if (type === 'calibration' && manager()) {
      const positionId = Number(get('position_id'));
      const version = Number(form.dataset.whVersion);
      const counted = Array.from(form.querySelectorAll('[data-wh-calibration-item]')).filter(input => input.value !== '')
        .map(input => ({item_id:Number(input.dataset.whCalibrationItem),quantity:Number(input.value)}));
      const file = get('file');
      if (!counted.length && !file?.size) throw new Error('请填写实盘数量或上传现况照。');
      const reason = key(get('reason')).trim();
      if (counted.length && !reason) throw new Error('请填写数量校准原因。');
      if (file?.size && !form.dataset.whPhotoId) {
        const photo = await uploadPositionPhoto(file,`position:${positionId}`);
        form.dataset.whPhotoId = photo.id;
      }
      if (!counted.length && !reason) {
        return commit(`/positions/${positionId}/photo`,'PUT',{photo_id:form.dataset.whPhotoId},
          result => result.photo_reused ? '照片相同，已沿用当前现场照。' : '已更新货位照片。');
      }
      try {
        return await commit(`/positions/${positionId}/calibration`,'POST',{
          client_id:form.dataset.whClient, version,
          reason, items:counted, photo_id:form.dataset.whPhotoId || null,
        },'已保存货位校准。');
      } catch (error) {
        if (error.detail?.code !== 'STALE_POSITIONS') throw error;
        await refresh();
        if (form.isConnected) {
          resetCalibrationPhoto(form);
          renderCalibrationItems(form, positionId);
        }
        throw new Error('该货位刚有变动，已更新账面余量，请重新复点后保存。');
      }
    }
    if (type === 'photo-task') {
      const file = get('file')?.size ? get('file') : get('album');
      if (!file?.size) throw new Error('请先拍摄照片。');
      if (!form.dataset.whPhotoId) {
        const photo = await uploadPositionPhoto(file,`task:${id}:${form.dataset.whVersion}`);
        form.dataset.whPhotoId = photo.id;
      }
      return commit(`/positions/${encodeURIComponent(id)}/photo-task`,'PUT',{
        photo_id:form.dataset.whPhotoId,version:Number(form.dataset.whVersion),requested_at:form.dataset.whRequested,
      },'现场照已更新，补照待办已完成。');
    }
    if (type === 'issue-transfer') return commit(`/issues/${encodeURIComponent(id)}/transfer`,'POST',{employee_id:Number(get('employee_id'))},'已转交待办。');
    if (type === 'alert-transfer') {
      const state = viewData.alerts.find(alert => same(alert.item_id,id))?.status ?? 'processing';
      return commit(`/alerts/${encodeURIComponent(id)}`,'PATCH',{status:state,target_employee_id:Number(get('employee_id'))},'已转交预警。');
    }
    if (type === 'issue-resolve') {
      const observations = Array.from(form.querySelectorAll('[data-wh-observation]')).filter(input => input.value !== '').map(input => ({item_id:Number(input.dataset.whItem),position_id:Number(input.dataset.whPosition),quantity:Number(input.value),version:Number(input.dataset.whVersion)}));
      return commit(`/issues/${encodeURIComponent(id)}/resolve`,'POST',{reason:get('reason'),observations},'已记录复点结果并处理待办。');
    }
  }

  async function uploadPositionPhoto(file,binding,siteCode=code) {
    const [captured,capturedAt] = await Promise.all([compressWarehousePhoto(file),warehousePhotoTime(file)]);
    const upload = new FormData();
    upload.append('file',captured,'position.jpg');
    upload.append('captured_at',capturedAt);
    upload.append('binding',binding);
    return request(scoped('/photos',siteCode),{method:'POST',body:upload});
  }

  function resetCalibrationPhoto(form) {
    form.elements.file.value = '';
    delete form.dataset.whPhotoId;
  }

  shell.addEventListener('click',event => {
    const suggested = event.target.closest('[data-wh-query-pick]');
    if (suggested && view === 'query') {
      const id = suggested.dataset.whQueryPick;
      const item = itemById(id);
      if (!item) return;
      finder.word = item.name;
      finder.selected = finder.item = id;
      body.querySelector('[data-wh-field="query-word"]').value = item.name;
      renderQueryResults();
      body.querySelector(`[data-wh-action="query-item"][data-wh-id="${CSS.escape(id)}"]`)?.focus();
      return;
    }
    const control = event.target.closest('[data-wh-action]');
    if (!control || control.disabled) return;
    if (control.dataset.whAction === 'location-photo') event.preventDefault();
    control.disabled = true;
    Promise.resolve(click(control)).catch(handleError).finally(() => { control.disabled = false; });
  });
  shell.addEventListener('submit',event => {
    const form = event.target;
    if (!form.matches('[data-wh-form]')) return;
    event.preventDefault();
    dialogError('');
    const submitButton = form.querySelector('button:not([type="button"])');
    if (submitButton?.disabled) return;
    if (submitButton) submitButton.disabled = true;
    committing = true;
    const lockPhoto = ['calibration','photo-task','move','settle','cover'].includes(form.dataset.whForm);
    if (lockPhoto) form.inert = true;
    submit(form).catch(handleError).finally(() => {
      committing = false;
      if (lockPhoto) form.inert = false;
      if (submitButton) submitButton.disabled = false;
    });
  });
  shell.addEventListener('input',event => {
    if (event.target.name==='received' && event.target.form?.dataset.whForm==='settle') {
      const {to,evidence}=event.target.form.elements;
      to.disabled=evidence.disabled=event.target.value==='0';
    }
    if (event.target.dataset.whField === 'query-word') { finder.word = event.target.value; finder.item = finder.selected = ''; renderQueryResults(); }
  });
  shell.addEventListener('change',event => {
    const field = event.target.dataset.whField;
    const form = event.target.form;
    if (form?.dataset.whForm==='cover' && event.target.type==='file') {
      const preview = form.querySelector('img');
      const file = event.target.files[0];
      preview.hidden = true;
      if (file) {
        const url = URL.createObjectURL(file);
        const probe = new Image();
        probe.onload = probe.onerror = () => {
          if (event.target.files[0] === file && probe.naturalWidth) {
            preview.src = url;
            preview.hidden = false;
            preview.onload = preview.onerror = () => URL.revokeObjectURL(url);
          } else URL.revokeObjectURL(url);
        };
        probe.src = url;
      }
    }
    if (event.target.type==='file') {
      delete event.target.dataset.upload;
      delete event.target.dataset.binding;
    }
    if (form?.dataset.whForm==='settle' && event.target.name==='to') form.elements.evidence.value='';
    if (form?.dataset.whForm==='move') {
      if (['destination','from'].includes(event.target.name)) moveFields(form);
      if (event.target.name==='handoff') {
        const direct = event.target.value==='direct';
        const arrival = form.querySelector('[data-wh-arrival]');
        arrival.hidden = !direct;
        arrival.querySelectorAll('input,select').forEach(el=>el.disabled=!direct);
        form.querySelector('button').textContent=direct?'下一步 · 拍照':'确认调出';
        form.querySelector('[data-wh-evidence]').innerHTML=direct?'':fileField('outPhoto',siteName(code)+' · 原货位剩余物资');
      }
    }
    if (field === 'calibration-position') {
      resetCalibrationPhoto(event.target.form);
      renderCalibrationItems(event.target.form,event.target.value);
    }
    if (event.target.matches('[name="file"]') && event.target.form?.dataset.whForm === 'calibration') {
      delete event.target.form.dataset.whPhotoId;
    }
  });

  heading('物资管理','');
  body.innerHTML = empty('正在载入物资管理');
  try {
    await refresh();
    if (!active()) return;
    navigation = warehouseNavigation({
      owner:operator().id, active, capture:snapshot, restore:returnLayer,
      busy:() => committing || Boolean(body.querySelector('[data-we-busy]')),
      onError:handleError, cleanup:() => entryCleanup?.(),
    });
    dialog.addEventListener('cancel',event => {
      event.preventDefault();
      if (!committing) navigation.back().catch(handleError);
    });
    if (initialView === 'tasks' || openTaskId) await visit('tasks');
    else if (context.jump && context.jump !== 'home') await visit(context.jump,context.prefill);
    else if (!context.jump && navigation.initial?.view === 'query') await restorePage(navigation.initial);
    else await show('home');
  } catch (error) { body.replaceChildren(); handleError(error); }
}

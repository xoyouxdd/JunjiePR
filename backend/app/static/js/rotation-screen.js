'use strict';
// 休息室大屏使用正式轮岗状态和设备确认入口。

const $app = document.getElementById('rtApp');
const screenSummary = document.getElementById('rtScreenSummary');
const screenTotals = document.getElementById('rtScreenTotals');
const screenPriority = ['exception','pending'];
const screenSecondary = ['rest','meal','away','other'];
let expandedScreenEDate = null;

$app.addEventListener('click', event => {
  const toggle = event.target.closest('[data-screen-toggle-e]');
  if (!toggle) return;
  expandedScreenEDate = toggle.getAttribute('aria-expanded') === 'true' ? null : RT.data.day.date;
  RT.render();
});

function screenOrder(people, minute) {
  const number = value => Number.isFinite(value) ? value : Infinity;
  return people.sort((a,b) => number(minute(a))-number(minute(b)));
}

function screenSections(day, pools, expandE) {
  const sections = new Map(pools.map(([key,title,people]) => [key,{title,people}]));
  const peopleById = new Map(day.persons.map(p => [p.pid,p]));
  const signAtPost = new Set();
  for (const line of day.lines) {
    if (line.id === 'E' && !expandE) continue;
    for (const post of line.posts) {
      if (forecastPostCheckIn(post, peopleById.get(post.occ))) signAtPost.add(post.occ);
    }
  }
  for (const section of sections.values()) {
    section.people = section.people.filter(p => !signAtPost.has(p.pid));
  }
  const inPool = new Set([...sections.values()].flatMap(section => section.people.map(p => p.pid)));
  const rest = sections.get('rest'), meal = sections.get('meal');
  // A worker with a collapsed or otherwise hidden post still needs a visible arrival button.
  const signInWithoutCard = day.persons.filter(p => p.canBatchCheckIn && !signAtPost.has(p.pid) && !inPool.has(p.pid));
  const ready = [...new Map([...rest.people,...meal.people].filter(p => p.canDepart).map(p => [p.pid,p])).values()];
  const readyPeople = ready.some(p => p.boardingOrder != null)
    ? sortBoardingQueue(ready) : screenOrder(ready, p => p.task?.deadlineAt);
  const signingIn = rest.people.filter(p => !p.canDepart && p.canBatchCheckIn);
  const resting = rest.people.filter(p => !p.canDepart && !p.canBatchCheckIn);
  const restingPeople = resting.some(p => p.boardingOrder != null)
    ? sortBoardingQueue(resting) : screenOrder(resting,p => p.readyAt ?? p.start);
  rest.people = [...readyPeople,...screenOrder([...signingIn,...signInWithoutCard],p => p.start),...restingPeople];
  meal.people = screenOrder(meal.people.filter(p => !p.canDepart), p => p.readyAt ?? p.start);
  sections.set('pending', {title:'待确认休息',people:screenOrder(sections.get('pending').people,p => p.walkbackSince)});
  sections.set('exception', {title:'异常区',people:screenOrder(sections.get('exception').people,p => p.exception?.at)});
  return sections;
}

function renderScreenSummary(sections) {
  screenSummary.hidden = !sections;
  document.body.classList.toggle('rt-screen-has-summary', !!sections);
  if (!sections) return;
  for (const count of screenSummary.querySelectorAll('[data-screen-count]')) {
    const key = count.dataset.screenCount;
    const people = key === 'ready' ? sections.get('rest').people.filter(p => p.canDepart).length : sections.get(key).people.length;
    count.parentElement.classList.toggle('has-items', people > 0);
    if (count.textContent !== String(people)) count.textContent = people;
  }
}

screenSummary.addEventListener('click', event => {
  const link = event.target.closest('[data-screen-metric]');
  if (!link || event.ctrlKey || event.metaKey || event.shiftKey || event.altKey) return;
  const pool = document.getElementById(link.hash.slice(1));
  if (!pool) return;
  event.preventDefault();
  if (pool.matches('details')) pool.open = true;
  const top = screenSummary.closest('.rt-top');
  const offset = getComputedStyle(top).position === 'sticky' ? top.offsetHeight : 0;
  pool.querySelector('[data-screen-heading]').focus({preventScroll:true});
  window.scrollTo({top:window.scrollY+pool.getBoundingClientRect().top-offset-12});
});

function screenCards(key, people, n) {
  return `<div class="rt-chips${people.length?'':' empty'}">${people.map(p => forecastPoolCard(p,key,n,{screen:true})).join('')||'暂无'}</div>`;
}

function screenPool(key, {title,people}, n) {
  const attrs = `id="screen-pool-${key}" class="rt-sect${key==='other'?' rt-others':''}${people.length?'':' is-empty'}" data-f-pool="${key}"`;
  const heading = `${rotationPoolTitle(key, title)}<span class="rt-n">${people.length}</span>`;
  if (key !== 'other') {
    return `<section ${attrs}><h2 data-screen-heading="${key}" tabindex="-1">${heading}</h2>${screenCards(key,people,n)}</section>`;
  }
  const ended = people.filter(p => p.state === 'done').length;
  const waiting = people.filter(p => p.state === 'notyet').length;
  const remaining = people.length-ended-waiting;
  const description = [[waiting,'待到班'],[ended,'已下班'],[remaining,'其他']].filter(([count]) => count).map(([count,label]) => `${label} ${count}`).join(' · ');
  const contents = workflowShiftGroups(people,p=>forecastPoolCard(p,key,n,{screen:true}),RT.data.day);
  return `<section ${attrs}><h2 data-screen-heading="other" tabindex="-1">${heading}${description?`<small>${description}</small>`:''}</h2>${contents}</section>`;
}

function screenView(day, sections, n) {
  if (!day) return '<section class="panel rt-empty"><h2>今天的轮岗还没有开始</h2><p>主管发布后，这里会自动显示。</p></section>';
  if (day.readOnly) return `<section class="rt-workflow-board"><div class="rt-workflow-heading"><h1>${esc(day.date)} · 轮岗存档</h1></div><p class="field-hint" role="status">旧版记录，仅供查看。</p>${workflowBoardContent(day, n, false, {readOnly:true})}</section>`;
  if (day.status === 'ended') return '<section class="panel rt-empty"><h2>今天的轮岗已结束</h2></section>';
  if (!sections) return workflowBoardView(n, false);
  return `<section class="rt-workflow-board rt-screen-live">
    <header class="rt-workflow-heading rt-screen-heading"></header>
    <p class="field-hint rt-screen-prestart" hidden>首班到班前显示预排，实际占岗和计时从开班开始。</p>
    <div class="rt-screen-batch"></div>
    <div class="rt-board">
      <div class="rt-pool rt-screen-priority"></div>
      <div class="rt-lines"></div>
      <div class="rt-pool rt-screen-secondary"></div>
    </div>
  </section>`;
}

const renderedScreenRegions = new WeakMap();
const screenFocusKeys = ['data-screen-heading','data-screen-toggle-e','data-f-arrive','data-f-exception','data-f-board','data-f-check-in','data-f-correct-check-in','data-rotation-batch'];

function replaceScreenRegion(region, html) {
  if (renderedScreenRegions.get(region) === html) return false;
  renderedScreenRegions.set(region, html);
  const current = document.activeElement;
  const restoreShiftFocus = globalThis.preserveWorkflowShiftFocus?.(region);
  const active = region.contains(current) ? current : null;
  const detailKey = active?.closest('summary')?.parentElement.dataset.screenDetail;
  const controlKey = screenFocusKeys.find(key => active?.hasAttribute(key));
  const controlId = controlKey ? active.getAttribute(controlKey) : null;
  const open = new Set([...region.querySelectorAll('[data-screen-detail][open]')].map(el => el.dataset.screenDetail));
  region.innerHTML = html;
  for (const details of region.querySelectorAll('[data-screen-detail]')) {
    if (open.has(details.dataset.screenDetail)) details.open = true;
    if (detailKey === details.dataset.screenDetail) details.querySelector('summary').focus({preventScroll:true});
  }
  if (controlKey) {
    const next = [...region.querySelectorAll(`[${controlKey}]`)].find(el => el.getAttribute(controlKey) === controlId);
    next?.focus({preventScroll:true});
  }
  restoreShiftFocus?.();
  return true;
}

function renderScreenCountdowns(n) {
  let refresh = false;
  for (const button of $app.querySelectorAll('[data-screen-board-button]')) {
    const allowedAt = Number(button.dataset.screenBoardAt);
    const deadline = Number(button.dataset.screenBoardDeadline);
    const hasTask = button.hasAttribute('data-f-board');
    const waiting = Number.isFinite(allowedAt) && n < allowedAt - 1e-8;
    const expired = Number.isFinite(deadline) && n >= deadline - 1e-8;
    const boarding = hasTask && !waiting;
    const limit = boarding ? deadline : allowedAt;
    const seconds = Number.isFinite(limit) ? Math.max(0,Math.ceil((limit-n)*60-1e-6)) : null;
    const label = button.querySelector('.rt-screen-board-label');
    const action = boarding ? '上岗' : button.hasAttribute('data-meal-break')
      ? `${hm(allowedAt)}可上岗` : `休息至 ${hm(allowedAt)}`;
    button.classList.toggle('is-rest-countdown', !boarding);
    const countdown = button.querySelector('.rt-screen-countdown');
    const text = boarding ? globalThis.RotationTaskPresentation.boardingCountdown(seconds,true)
      : globalThis.RotationTaskPresentation.boardingCountdown(seconds,false).replace(/s$/, '秒');
    if (!hasTask && !waiting && seconds === 0 && Number(countdown.dataset.seconds)>0) refresh = true;
    if (label.textContent !== action) label.textContent = action;
    if (countdown.textContent !== text) countdown.textContent = text;
    countdown.dataset.seconds = seconds ?? '';
    button.disabled = !boarding || expired;
  }
  if (refresh) scheduleLoad();
}

// The server supplies only public dispatch messages. Use its wall clock so a
// paused rotation clock cannot keep an expired message on a shared display.
function initScreenTicker() {
  const ticker = document.getElementById('rtScreenTicker');
  if (!ticker) return;
  const track = ticker.querySelector('.rt-ticker-track');
  const toggle = ticker.querySelector('button');
  function pause(paused) {
    ticker.classList.toggle('is-paused', paused);
    toggle.title = paused ? '继续滚动' : '暂停滚动';
    toggle.setAttribute('aria-label', toggle.title);
  }
  toggle.addEventListener('click', () => pause(!ticker.classList.contains('is-paused')));
  RT.renderScreenTicker = stale => {
    const feed = RT.data?.screenTicker;
    const now = RT.data?.clock?.server_ts + (Date.now() - RT.fetchedAt) / 1000;
    const items = stale ? [] : (feed?.items || []).filter(item =>
      item.text?.trim() && item.postedAt <= now && now < item.expiresAt);
    if (!items.length) {
      if (!ticker.hidden) {
        ticker.hidden = true;
        replaceScreenRegion(track, '');
        pause(false);
      }
      return;
    }
    const html = items.map(item =>
      `<li><span>${esc(item.label)}</span><strong>${esc(item.name)}</strong>${esc(item.text)}<small>${esc(item.author)} · ${esc(item.time)}</small></li>`
    ).join('');
    // Keep the track mounted across clock ticks and equal server snapshots.
    replaceScreenRegion(track, `<ul>${html}</ul><ul aria-hidden="true">${html}</ul>`);
    ticker.style.setProperty('--ticker-duration', `${feed.seconds}s`);
    ticker.hidden = false;
  };
}
initScreenTicker();

function alignScreenRows(lines) {
  // Subgrid aligns adjacent lines at the same index only. Measure again after
  // badges, check-in controls or viewport changes so shorter rows can shrink too.
  const heading = '--screen-fallback-heading-height';
  const postHeight = '--screen-row-height';
  lines.style.removeProperty(postHeight);
  lines.style.removeProperty(heading);
  const tallest = selector => {
    let height = 0;
    for (const node of lines.querySelectorAll(selector)) {
      height = Math.max(height, node.getBoundingClientRect().height);
    }
    return Math.ceil(height);
  };
  const rowHeight = tallest('.rt-post');
  if (getComputedStyle(lines).getPropertyValue('--screen-fallback-rows').trim() === '1') {
    lines.style.setProperty(heading, `${tallest('.rt-line-head')}px`);
  }
  if (rowHeight) lines.style.setProperty(postHeight, `${rowHeight}px`);
}

RT.render = () => {
  if (!RT.data||RT.editingPost||RT.dragging) return;
  RT.mode101StatusAllowed = true;
  renderClock();
  const day = RT.data.day;
  const expandScreenE = !!day && expandedScreenEDate === day.date;
  document.body.classList.toggle('rt-screen-flow', !!day && (day.readOnly || day.status !== 'ended'));
  const pools = day?.ruleVersion === 2 && !day.readOnly && day.status !== 'ended' ? forecastPoolData(day) : null;
  const sections = pools ? screenSections(day, pools, expandScreenE) : null;
  const n = nowMin();
  renderScreenSummary(sections);
  renderRotationTotals(screenTotals, day, n, pools);
  replaceScreenRegion($app,screenView(day,sections,n));
  if (!sections) return;
  const prestart = day.persons.length > 0 && day.persons.every(p => n < p.start);
  const heading = $app.querySelector('.rt-screen-heading');
  heading.classList.toggle('rt-screen-prestart-heading',prestart);
  replaceScreenRegion(heading,`<h1>${prestart?'预排看板':'轮岗看板'}</h1>${rotationEndLabel(day)}`);
  const prestartBanner = $app.querySelector('.rt-screen-prestart');
  const prestartChanged = prestartBanner.hidden === prestart;
  prestartBanner.hidden = !prestart;
  const lines = $app.querySelector('.rt-lines');
  const maxPosts = rotationMaxPosts(day.lines);
  lines.style.setProperty('--screen-line-rows',String(maxPosts + 1));
  const linesChanged = replaceScreenRegion(lines,day.lines.map(line => forecastLineCard(line,n,false,{expandScreenE,maxPosts})).join(''));
  if (linesChanged) {
    for (const badge of lines.querySelectorAll('.rt-screen-slot-marks .rt-badge')) {
      badge.style.setProperty('--screen-mark-length',String(Math.max(1,Array.from(badge.textContent.trim()).length)));
    }
  }
  if (linesChanged || prestartChanged) alignScreenRows(lines);
  replaceScreenRegion($app.querySelector('.rt-screen-priority'),screenPriority.map(key => screenPool(key,sections.get(key),n)).join(''));
  replaceScreenRegion($app.querySelector('.rt-screen-secondary'),screenSecondary.map(key => screenPool(key,sections.get(key),n)).join(''));
  renderScreenCountdowns(n);
  // Older cached workflow scripts may not include the batch notice yet.
  const batchNotice=typeof rotationBatchNotice==='function'?rotationBatchNotice(day,n):'';
  replaceScreenRegion($app.querySelector('.rt-screen-batch'),batchNotice);
};

let resizeFrame;
window.addEventListener('resize', () => {
  cancelAnimationFrame(resizeFrame);
  resizeFrame = requestAnimationFrame(() => {
    const lines = $app.querySelector('.rt-screen-live .rt-lines');
    if (lines) alignScreenRows(lines);
  });
});

RT.load = async () => {
  await loadLive(`${rotationScreenApi}/state`);
  if (RT.data?.day?.readOnly && RT.modalOpen) closeModal();
};

(async () => {
  try {
    await RT.load();
  } catch (error) {
    $app.innerHTML = `<section class="panel rt-empty"><h2>无法加载大屏</h2><p>${esc(error.message)}</p></section>`;
    if (error.status === 401 || error.status === 403) return;
  }
  connectLive();
  startLocalTicker();
})();

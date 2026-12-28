const assert = require('node:assert/strict');
const {loadAppModules} = require('./support/esm-loader.cjs');

function deferred() {
  let resolve, reject;
  const promise = new Promise((yes, no) => { resolve = yes; reject = no; });
  return {promise, resolve, reject};
}
const tick = async () => { for (let i = 0; i < 8; i++) await Promise.resolve(); };
const hrData = {items: [{employee_id: 7, login_account: 'HR1', name: 'HR甲', attraction_name: '热力追踪', account_enabled: true, password_status: '已修改'}]};
const resetResult = {employee_name: 'HR甲', temporary_password: '4321', message: '原会话已失效'};

async function harness(tab = 'circleHrAccounts') {
  const calls = [], notices = [], elements = new Map();
  const button = {dataset: {circleHrReset: '7', circleHrName: 'HR甲'}};
  const reviewButton = {dataset: {review: '9', action: 'reject'}};
  const withdrawButton = {dataset: {entryWithdraw: '9'}, hasAttribute: () => false};
  function addElements(markup) {
    for (const id of markup.matchAll(/id="([^"]+)"/g)) {
      elements.set(id[1], {
        set innerHTML(value) { this.markup = value; addElements(value); },
        get innerHTML() { return this.markup || ''; },
        querySelector() { return null; },
        querySelectorAll(selector) {
          if(selector!=='.pagination button:enabled')return [];
          return ['entryPrev','entryNext'].map(id=>elements.get(id)).filter(button=>button&&!button.disabled);
        },
        setAttribute(name,value) { this[name]=value; },
        removeAttribute(name) { delete this[name]; },
        isConnected: true,
        addEventListener() {},
      });
    }
  }
  const app = {
    _html: '',
    get innerHTML() { return this._html; },
    set innerHTML(value) {
      this._html = value;
      for (const element of elements.values()) element.isConnected = false;
      elements.clear();
      addElements(value);
    },
    contains(node) { return node?.isConnected === true; },
    querySelector(selector) {
      if (selector === '[data-retry-page]') return button;
      return null;
    },
    querySelectorAll(selector) {
      if (selector === '[data-circle-hr-reset]' && this._html.includes('circleHrResetResult')) return [button];
      if (selector === '[data-review]' && this._html.includes('data-review="9"')) return [reviewButton];
      if (selector === '[data-review="9"]' && this._html.includes('data-review="9"')) return [reviewButton];
      return [];
    }
  };
  const context = {
    AbortController, URLSearchParams, FormData: class extends FormData {constructor() {super();}}, console, setTimeout, clearTimeout,
    location: {pathname: '/', search: ''},
    window: {matchMedia: () => ({matches: false, addEventListener() {}, removeEventListener() {}})},
    document: {
      getElementById: id => id === 'app' ? app : id === 'tabs' ? {innerHTML: ''} : elements.get(id),
      querySelector: () => null,
      querySelectorAll: selector => selector === '[data-entry-withdraw]' && elements.get('entryResults')?.innerHTML.includes('data-entry-withdraw="9"') ? [withdrawButton] : [],
    },
    confirmModal: async () => true, promptModal: async () => '原因',
    toast: (...args) => notices.push(args),
    fetch(url, options) {
      const completion = deferred();
      calls.push({url, options, completion});
      // Deliberately ignore abort: ownership checks must also cover an already-delivered response.
      return completion.promise;
    }
  };
  const noop = () => {};
  const mocks = {
    'dialogs.js': {confirmModal: (...args) => context.confirmModal(...args), promptModal: (...args) => context.promptModal(...args), bindDialogLayer: noop, formModal: noop, showSaveWarnings: noop, selectModal: noop},
    'files.js': {attachmentControl: noop, bindFilePreviews: noop, imagePreviewButton: noop},
    'navigation.js': {gotoTab: noop, menuItems: noop, refreshActionBadge: noop, renderTabs: noop},
    'recognition-grid.js': {mountRecognitionGrid: noop},
    'toast.js': {toast: context.toast, scopedErrorToast:()=>({show:message=>context.toast(message,true),clear:noop})},
  };
  const names = ['context.js', 'api.js', 'state.js', 'accounts.js', 'hr.js', 'hr-employees.js', 'reviews.js', 'entries.js'];
  Object.assign(context, ...Object.values(await loadAppModules(names, context, mocks)));
  Object.assign(context.state, {tab, me: {role_code: 'SYSTEM_ADMIN', permissions: []}, options: {}});
  context.configureViews({
    circleHrAccounts: context.renderCircleHrAccounts, logs: context.renderLogs,
    hrEmployees: context.renderHrEmployees, circleTransfers: context.renderCircleTransfers,
    review: context.renderFrontlineReview, supervisorReview: context.renderSupervisorReview,
    home: () => {}, entries: context.renderEntries,
  });
  const reply = (call, value, status = 200) => call.completion.resolve({status, ok: status >= 200 && status < 300, text: async () => JSON.stringify(value)});
  const navigate = async nextTab => {
    context.state.tab = nextTab;
    const pending = context.render();
    await tick();
    return {pending, call: calls.at(-1)};
  };
  const requestContext = () => context.captureViewContext();
  return {context, app, calls, elements, notices, button, reviewButton, withdrawButton, reply, navigate, requestContext};
}

async function initialHr(h) {
  const pending = h.context.render();
  h.reply(h.calls[0], hrData);
  await pending;
  assert.equal(typeof h.button.onclick, 'function');
}

async function postSurvivesNavigation() {
  const h = await harness();
  await initialHr(h);
  const mutation = h.button.onclick();
  await tick();
  const post = h.calls[1];
  assert.equal(post.options.method, 'POST');
  assert.equal(post.options.signal, undefined, 'Writes must complete even after the page is left');
  const logs = await h.navigate('logs');
  const currentId = h.requestContext();
  assert.equal(logs.call.options.signal.aborted, false, 'The destination read remains active');
  h.reply(post, resetResult);
  await mutation;
  assert.equal(h.calls.length, 3, 'Old POST completion must not reload its former page');
  assert(currentId.isCurrent(), 'Old callback must not invalidate the new page request');
  assert(h.app.innerHTML.includes('正在加载'));
  h.reply(logs.call, []);
  await logs.pending;
  assert(h.app.innerHTML.includes('审计日志'));
  assert(!h.app.innerHTML.includes('4321'));
  assert(h.notices.some(([text]) => text.includes('已重置')), 'Completed write still reports success');
}

async function oldGetCannotOverwriteNewView() {
  for (const renderer of ['renderCircleHrAccounts','renderHrEmployees','renderCircleTransfers']) {
    const h = await harness(renderer === 'renderHrEmployees' ? 'hrEmployees' : renderer === 'renderCircleTransfers' ? 'circleTransfers' : 'circleHrAccounts');
    const oldPending = h.context[renderer]();
    const oldCalls = h.calls.slice();
    const logs = await h.navigate('logs');
    const id = h.requestContext();
    for (const call of oldCalls) h.reply(call, renderer === 'renderCircleTransfers' ? (call.url.includes('group-options') ? [] : {items: []}) : hrData);
    await oldPending;
    assert(id.isCurrent(), 'Old completion must leave the current page request valid');
    assert(h.app.innerHTML.includes('正在加载'), renderer);
    h.reply(logs.call, []);
    await logs.pending;
    assert(h.app.innerHTML.includes('审计日志'), renderer);
  }
}

async function sameTabRefreshInvalidatesOldMutation() {
  const h = await harness();
  await initialHr(h);
  const mutation = h.button.onclick();
  await tick();
  const post = h.calls[1];
  const fresh = h.context.renderCircleHrAccounts();
  const freshCall = h.calls.at(-1), id = h.requestContext();
  h.reply(post, resetResult);
  await mutation;
  assert.equal(h.calls.length, 3);
  assert(id.isCurrent(), 'Old completion must leave the current page request valid');
  h.reply(freshCall, hrData);
  await fresh;
  assert(h.app.innerHTML.includes('景点圈HR账号'));
  assert(!h.app.innerHTML.includes('4321'));
}

async function olderRenderErrorCannotReplaceNewRefresh() {
  const h = await harness();
  const oldRender = h.context.render();
  const oldCall = h.calls[0];
  const fresh = h.context.renderCircleHrAccounts(), freshCall = h.calls[1];
  const id = h.requestContext();
  oldCall.completion.reject(new Error('Old response failed'));
  await oldRender;
  assert(id.isCurrent(), 'Old completion must leave the current page request valid');
  assert(h.app.innerHTML.includes('正在加载'), 'An old same-tab failure must not replace a newer pending view');
  h.reply(freshCall, hrData);
  await fresh;
  assert(h.app.innerHTML.includes('景点圈HR账号'));
}

async function refreshResultRemainsPageBound() {
  for (const leaveDuringRefresh of [false, true]) {
    const h = await harness();
    await initialHr(h);
    const mutation = h.button.onclick();
    await tick();
    h.reply(h.calls[1], resetResult);
    await tick();
    const refresh = h.calls[2];
    assert.equal(refresh.url, '/api/admin/circle-hr-accounts');
    let logs;
    if (leaveDuringRefresh) logs = await h.navigate('logs');
    h.reply(refresh, hrData);
    await mutation;
    if (logs) {
      assert(h.app.innerHTML.includes('正在加载'));
      h.reply(logs.call, []);
      await logs.pending;
      assert(h.app.innerHTML.includes('审计日志'));
      assert(!h.app.innerHTML.includes('4321'));
    } else {
      assert(h.app.innerHTML.includes('4321'), 'Still-present page must display the completed reset result');
    }
  }
}

async function oldReviewRetainsQueueAndCannotRepaint() {
  const h = await harness('review'), note = deferred();
  const queue = h.context.renderFrontlineReview();
  h.reply(h.calls[0], {items: [{id: 9, status: 'pending'}]});
  await queue;
  h.context.promptModal = () => note.promise;
  const mutation = h.reviewButton.onclick();
  const supervisor = await h.navigate('supervisorReview');
  const logs = await h.navigate('logs');
  const id = h.requestContext();
  note.resolve('实际原因');
  await tick();
  const post = h.calls.at(-1);
  assert.equal(post.url, '/api/reviews/9', 'A prompted action must retain its original review queue');
  h.reply(post, {record: {id: 9, status: 'rejected'}});
  await mutation;
  assert(id.isCurrent(), 'Old completion must leave the current page request valid');
  h.reply(supervisor.call, {items: []});
  await supervisor.pending;
  h.reply(logs.call, []);
  await logs.pending;
  assert(h.app.innerHTML.includes('审计日志'));
}

async function oldEntryRefreshCannotClaimNewRequest() {
  const h = await harness('entries');
  const entries = h.context.renderEntries();
  h.reply(h.calls[0], {items: [{id: 9, status: 'pending', record_type: 'recognition', available_actions: ['withdraw']}], page: 1, page_size: 100, total: 1});
  await entries;
  const mutation = h.withdrawButton.onclick();
  await tick();
  const post = h.calls[1];
  assert.equal(post.url, '/api/recognitions/9');
  assert.equal(post.options.method, 'DELETE');
  const logs = await h.navigate('logs'), id = h.requestContext();
  h.reply(post, {});
  await mutation;
  assert.equal(h.calls.length, 3, 'An old withdrawal must not reload the former entries page');
  assert(id.isCurrent(), 'Old completion must leave the current page request valid');
  h.reply(logs.call, []);
  await logs.pending;
  assert(h.app.innerHTML.includes('审计日志'));
}

async function entryPagingRecovery() {
  for(const total of [101,201]){
    const h=await harness('entries');
    const initial=h.context.renderEntries();
    const rows=page=>({items:[],page,page_size:100,total});
    h.reply(h.calls[0],rows(1));await initial;
    const next=h.elements.get('entryNext');
    const first=next.onclick();
    assert(next.disabled);
    h.reply(h.calls[1],{detail:'分页暂时不可用'},503);
    await first;
    assert(!next.disabled);
    assert.deepEqual(h.notices,[['分页暂时不可用',true]]);
    const retry=next.onclick();
    assert.equal(h.calls[2].url,h.calls[1].url);
    assert.equal(new URL(h.calls[2].url,'http://fixture.test').searchParams.get('page'),'2');
    h.reply(h.calls[2],rows(2));await retry;
    const prev=h.elements.get('entryPrev');
    const back=prev.onclick();
    h.reply(h.calls[3],{detail:'返回失败'},503);await back;
    const again=prev.onclick();
    assert.equal(h.calls[4].url,h.calls[3].url);
    h.reply(h.calls[4],rows(1));await again;
    assert.match(h.elements.get('entryResults').innerHTML,/第1页/);
  }
}

async function concurrentOptionsLifecycle() {
  const h = await harness('learningShares');
  const {state, render, configureViews, api, beginViewRequest} = h.context;
  const loads = [], opened = [];
  configureViews({
    home: () => beginViewRequest().write('首页'),
    learningShares: {
      destination:'learningApprovals',
      start: () => api('/api/learning/options'),
      load() {
        const chunk=deferred();
        loads.push(chunk);
        return chunk.promise;
      }
    }
  });
  const display=async read=>{
    const request=beginViewRequest();
    opened.push(state.learningApprovals);
    state.learningApprovals=false;
    const data=await read;
    request.write(data.label);
  };
  state.learningApprovals=true;
  const old=render();
  assert.equal(h.calls.length,1);
  state.tab='home';
  await render();
  assert(h.calls[0].options.signal.aborted);
  h.reply(h.calls[0],{label:'迟到的审批'});
  loads[0].resolve(display);
  await old;
  assert.deepEqual(opened,[]);
  assert.equal(state.learningApprovals,null);
  state.tab='learningShares';
  const failed=render();
  loads[1].reject(new Error('加载失败'));
  await failed;
  assert(h.calls[1].options.signal.aborted);
  h.reply(h.calls[1],{label:'旧列表'});
  const refused=h.button.onclick();
  h.reply(h.calls[2],{detail:'拒绝读取'},403);
  await tick();
  loads[2].resolve(display);
  await refused;
  assert.match(h.app.innerHTML,/拒绝读取/);
  const fresh=h.button.onclick();
  loads[3].resolve(display);
  h.reply(h.calls[3],{label:'新列表'});
  await fresh;
  assert.equal(h.calls.length,4);
  assert.deepEqual(opened,[null,null]);
  assert.equal(h.app.innerHTML,'新列表');
}

async function deferredPageLifecycle() {
  const h = await harness('activities');
  const {state, render, configureViews, beginViewRequest} = h.context;
  state.me.id = 11;
  const loads = [], started = [];
  configureViews({
    home: () => beginViewRequest().write('首页'),
    activities: {
      destination: 'activityDestination',
      load() {
        const item = deferred();
        loads.push(item);
        return item.promise;
      },
    },
  });
  const display = async () => {
    const request = beginViewRequest();
    started.push(state.activityDestination);
    state.activityDestination=null;
    request.write('活动');
  };
  state.activityDestination = {eventId:1};
  const old = render();
  state.tab = 'home';
  await render();
  assert.equal(state.activityDestination, null);
  state.tab = 'activities';
  const target = {eventId:2};
  state.activityDestination = target;
  const current = render();
  loads[0].resolve(display);
  await old;
  assert.equal(started.length,0,'Prior A must not start during A → B → A');
  loads[1].reject(new Error('模块下载失败'));
  await current;
  assert.match(h.app.innerHTML,/模块下载失败/);
  const retry = h.button.onclick();
  loads[2].resolve(async () => {await display();throw new Error('页面读取失败');});
  await retry;
  assert.match(h.app.innerHTML,/页面读取失败/);
  const retried = h.button.onclick();
  loads[3].resolve(display);
  await retried;
  assert.deepEqual(started,[target,target]);
  assert.equal(h.app.innerHTML,'活动');
  const other = render();
  state.me.id = 12;
  loads[4].resolve(display);
  await other;
  assert.equal(started.length,2,'A pending import cannot display for a different account');
  const superseded = render();
  state.tab = 'home';
  await render();
  loads[5].reject(new Error('迟到失败'));
  await superseded;
  assert.equal(h.app.innerHTML,'首页');
}

(async () => {
  await concurrentOptionsLifecycle();
  await deferredPageLifecycle();
  await postSurvivesNavigation();
  await oldGetCannotOverwriteNewView();
  await sameTabRefreshInvalidatesOldMutation();
  await olderRenderErrorCannotReplaceNewRefresh();
  await refreshResultRemainsPageBound();
  await oldReviewRetainsQueueAndCannotRepaint();
  await oldEntryRefreshCannotClaimNewRequest();
  await entryPagingRecovery();
  console.log('View lifecycle: real ES-module GET/POST races, same-tab refresh, queue identity and completed writes passed.');
})().catch(error => { console.error(error); process.exitCode = 1; });

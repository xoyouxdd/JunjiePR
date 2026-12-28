'use strict';
// The real rest-room renderer with an isolated HTTP fixture and synthetic people.
const assert = require('node:assert/strict');
const {chromium, webkit} = require('./support/browser-runtime.cjs');
const {createScreenFixture} = require('./support/rotation-screen-fixture.cjs');

const date = '2026-10-11';
const day = {
  date, ruleVersion:2, taskWorkflow:2, status:'live', rotationEnd:1080,
  lines:[{id:'A1', group:'A', active:true, posts:[{key:'A1#0', name:'塔台', occ:'1', open:true}]}],
  persons:[
    {pid:'1', name:'小林', state:'onpost', line:'A1', note:'班表备注'},
    {pid:'2', name:'阿雨', state:'ready', canDepart:true, readyAt:480, task:{deadlineAt:483}},
    {pid:'3', name:'小周', state:'walkback', canArrive:true, walkbackSince:479},
    {pid:'4', name:'小陆', state:'notyet', start:485, canBatchCheckIn:true},
    {pid:'5', name:'小陈', state:'exception', exception:{at:478,reason:'个人原因'}},
  ].map(p => ({start:420, end:1080, role:'rotation', flags:[], tags:[], ...p})),
};
const clock = {date, minute:480, mode:'sim', paused:true, server_ts:12000};
const message = {label:'待接替出圈', name:'小林', author:'培训师甲', text:'支援 <A区> & 入口', time:'08:00',
  postedAt:11995, expiresAt:12055};
const snapshot = (items, seconds=30) => ({day, clock, settings:{}, screenTicker:{seconds,items}});

async function run(engine, options) {
  const screen = createScreenFixture({version:1, ...snapshot([])});
  const origin = await screen.start();
  let browser;
  try {
    browser = await engine.launch({...options, headless:true});
    const page = await browser.newPage({viewport:{width:1024, height:768}, reducedMotion:'no-preference'});
    const errors = [], writes = [];
    page.on('pageerror', e => errors.push(e.message));
    page.on('request', r => { if (r.method() !== 'GET') writes.push(r.url()); });
    await page.goto(origin+'/rotation/screen');
    await page.locator('.rt-screen-live').waitFor();
    const ticker = page.locator('#rtScreenTicker');
    const list = ticker.locator('ul').first();
    const show = async (items, seconds) => {
      screen.updateState(snapshot(items, seconds));
      await page.evaluate(() => RT.load());
    };
    assert.equal(await ticker.isVisible(), false, 'ordinary tasks never trigger a message');
    await show([{...message, text:'   '}, {...message, postedAt:12090}, {...message, expiresAt:11999}]);
    assert.equal(await ticker.isVisible(), false, 'blank, future and expired remarks stay hidden');
    await show([message]);
    assert.equal(await ticker.getByRole('listitem').count(), 1, 'only one accessible copy');
    assert.match(await list.textContent(), /待接替出圈小林支援 <A区> & 入口培训师甲/);
    assert.doesNotMatch(await ticker.textContent(), /班表备注|个人原因|阿雨|小周|小陆|小陈/);
    await page.waitForFunction(() => document.querySelector('.rt-ticker-track ul').getAnimations()[0]?.currentTime > 100);
    assert(await list.evaluate(async el => {
      const animation = el.getAnimations()[0];
      renderSyncStatus();
      await RT.load();
      return el.isConnected && animation === el.getAnimations()[0];
    }), 'clock and identical snapshots must not restart scrolling');
    await ticker.getByRole('button', {name:'暂停滚动'}).click();
    const motion = () => list.evaluate(el => getComputedStyle(el).animationPlayState);
    assert.equal(await motion(), 'paused');
    await ticker.getByRole('button', {name:'继续滚动'}).click();
    assert.equal(await motion(), 'running');
    await show([{...message,label:'已出圈'}, {...message, name:'小吴', label:'持续定岗', text:'请在塔台协助交接'.repeat(12),
      postedAt:11998, expiresAt:12058}], 45);
    assert.equal(await list.evaluate(el => getComputedStyle(el).animationDuration), '45s');
    assert.match(await list.textContent(), /^已出圈/);
    assert.equal(await ticker.getByRole('listitem').count(), 2);
    for (const width of [1920, 1024, 390]) {
      await page.setViewportSize({width, height:844});
      assert(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth + 1));
      assert(await ticker.evaluate(el => el.getBoundingClientRect().bottom <= document.getElementById('rtApp').getBoundingClientRect().top));
    }
    await page.emulateMedia({reducedMotion:'reduce'});
    await ticker.locator('button').waitFor({state:'hidden'});
    assert(await ticker.locator('.rt-ticker-window').evaluate(el => {
      el.scrollLeft = 120;
      return el.scrollLeft > 0 && !el.querySelector('ul').getAnimations().length;
    }), 'reduced motion allows manual reading');
    await page.emulateMedia({reducedMotion:'no-preference'});
    await page.evaluate(() => { RT.sync = 'offline'; renderSyncStatus(); });
    assert.equal(await ticker.isVisible(), false);
    await show([message]);
    assert.equal(await ticker.isVisible(), true);
    await page.evaluate(() => { RT.lastSyncedAt -= 21000; renderSyncStatus(); });
    assert.equal(await ticker.isVisible(), false, 'stale data does not keep scrolling');
    await show([message]);
    await page.evaluate(() => { RT.data.clock.server_ts = 12055; renderSyncStatus(); });
    assert.equal(await ticker.isVisible(), false, 'expire at the boundary even with a paused shift clock');
    await show([message]);
    await show([]);
    assert.equal(await ticker.locator('li').count(), 0);
    assert.equal(await ticker.isVisible(), false);
    assert.deepEqual(writes, []);
    assert.deepEqual(errors, []);
    console.log('PASS', engine.name(), 'screen dispatch messages, motion, clock, cancellation, recovery');
  } finally {
    try { await browser?.close(); } finally { await screen.close(); }
  }
}

(async () => {
  await run(chromium, {channel:'msedge'});
  await run(webkit, {});
})().catch(error => { console.error(error); process.exitCode = 1; });

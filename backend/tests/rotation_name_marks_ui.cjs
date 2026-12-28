'use strict';

const assert = require('node:assert/strict');
const fs = require('node:fs');
const net = require('node:net');
const os = require('node:os');
const path = require('node:path');
const {spawn} = require('node:child_process');
const {setTimeout: delay} = require('node:timers/promises');
const {chromium} = require('./support/browser-runtime.cjs');

async function ok(request) {
  const response = await request;
  assert(response.ok(), `${response.status}: ${await response.text()}`);
  return response.json();
}

async function main() {
  const socket = net.createServer();
  await new Promise(resolve => socket.listen(0, '127.0.0.1', resolve));
  const port = socket.address().port;
  await new Promise(resolve => socket.close(resolve));
  const root = path.resolve(__dirname, '../..');
  const work = fs.mkdtempSync(path.join(os.tmpdir(), 'rotation-name-marks-'));
  const server = spawn(path.join(root, 'backend/.venv/Scripts/python.exe'),
    [path.join(__dirname, 'rotation_daily_fixture.py'), work, String(port)], {
      cwd: path.join(root, 'backend'), windowsHide: true,
      env: {...process.env, PYTHONUTF8: '1', ROTATION_FORECAST_FIXTURE: '1'},
    });
  let serverLog = '';
  let browser;
  server.stdout.on('data', data => { serverLog += data; });
  server.stderr.on('data', data => { serverLog += data; });
  const base = `http://127.0.0.1:${port}`;
  try {
    for (let attempt = 0; ; attempt++) {
      try { if ((await fetch(`${base}/health`)).ok) break; } catch {}
      assert(attempt < 110 && server.exitCode === null, serverLog);
      await delay(300);
    }
    browser = await chromium.launch({channel: 'msedge', headless: true});
    const mobile = await browser.newContext({viewport: {width: 390, height: 844}});
    const desktop = await browser.newContext({viewport: {width: 1440, height: 1000}});
    const display = await browser.newContext({viewport: {width: 1024, height: 768}});
    for (const context of [mobile, desktop]) {
      await ok(context.request.post(`${base}/api/login`, {
        data: {employee_no: 'GSMTEST01', password: 'daily-fixture-2026'},
      }));
    }
    await ok(display.request.post(`${base}/api/login`, {data: {employee_no: '6666666', password: '1243'}}));
    const phone = await mobile.newPage();
    const board = await desktop.newPage();
    const screen = await display.newPage();
    const errors = [];
    for (const page of [phone, board, screen]) page.on('pageerror', error => errors.push(error.message));

    const state = await ok(desktop.request.get(`${base}/api/rotation-board/board`));
    const person = state.day.persons.find(p => p.state === 'onpost' && p.canMarkUnclaimedMeal);
    assert(person, 'Expected an on-post employee with the default meal badge');
    await Promise.all([phone.goto(`${base}/rotation-board`), board.goto(`${base}/rotation-board`),
      screen.goto(`${base}/rotation/screen`)]);
    const name = page => page.locator(`[data-f-person="${person.pid}"]`);
    const card = page => page.locator('.rt-post, .rt-chip').filter({
      has: page === screen ? page.getByText(person.name, {exact: true}) : name(page),
    });
    const badge = (page, mark) => card(page).locator(`[data-f-name-mark-badge="${mark}"]`);
    const waitForBadge = (mark, visible) => Promise.all([phone, board, screen].map(page =>
      badge(page, mark).waitFor({state: visible ? 'visible' : 'hidden'})));
    const dialog = page => page.getByRole('dialog');
    const action = (page, label) => dialog(page).getByRole('button', {name: label, exact: true});
    async function change(page, label) {
      await name(page).click();
      await dialog(page).locator('.rt-person-menu-status').getByRole('button', {name: label, exact: true}).click();
      await dialog(page).waitFor({state: 'detached'});
    }

    const previewDir = process.env.ROTATION_PERSON_MENU_PREVIEW;
    const capture = async (page, filename) => {
      if (!previewDir) return;
      const viewport = page.viewportSize();
      const box = await dialog(page).boundingBox();
      const margin = viewport.width > 760 ? 80 : 0;
      const clip = margin ? {x: Math.floor(box.x - margin), y: Math.floor(box.y - margin),
        width: Math.ceil(box.width + 2 * margin), height: Math.ceil(box.height + 2 * margin)} : undefined;
      await page.screenshot({path: path.join(previewDir, filename), clip});
    };
    if (previewDir) fs.mkdirSync(previewDir, {recursive: true});
    const close = async page => {
      await action(page, '关闭').click();
      await dialog(page).waitFor({state: 'detached'});
    };
    await name(board).click();
    await action(board, '删除未休饭').waitFor();
    assert(await action(board, '修改当天班次').isVisible());
    assert(await action(board, '设置持续定岗').isVisible());
    assert(await action(board, '病假').isVisible());
    assert.equal(await dialog(board).getByText('更多操作', {exact: true}).count(),0);
    assert.deepEqual(await dialog(board).getByRole('group', {name: '现场操作'}).getByRole('button').allTextContents(),
      ['出圈', '移动到人员池', '交换人员', '安排到岗位']);
    assert.deepEqual(await dialog(board).getByRole('group', {name: '次要操作'}).getByRole('button').allTextContents(),
      ['修改当天班次', '设置持续定岗', '病假']);
    await capture(board, '姓名弹窗-桌面.png');
    await close(board);
    await phone.setViewportSize({width: 320, height: 760});
    await name(phone).click();
    await action(phone, '删除未休饭').waitFor();
    const layout = await dialog(phone).evaluate(element => {
      const bounds = selector => element.querySelector(selector).getBoundingClientRect();
      const exit = bounds('[data-f-operation="away"]');
      const move = bounds('[data-f-operation="pool"]');
      const meal = bounds('[data-f-meal-mark]');
      const shift = bounds('[data-f-operation="shift"]');
      const hold = bounds('[data-f-operation="post_hold"]');
      const sick = bounds('[data-f-operation="sick"]');
      return {exitTop: exit.top, moveTop: move.top, exitWidth: exit.width, mealWidth: meal.width,
        exitHeight:exit.height, shiftTop:shift.top, holdTop:hold.top, sickTop:sick.top,
        shiftHeight:shift.height, holdHeight:hold.height, sickHeight:sick.height};
    });
    assert.equal(layout.exitTop, layout.moveTop);
    assert(layout.mealWidth < layout.exitWidth, JSON.stringify(layout));
    assert.equal(layout.shiftTop,layout.holdTop);
    assert.equal(layout.shiftTop,layout.sickTop);
    assert([layout.shiftHeight,layout.holdHeight,layout.sickHeight].every(height=>height<layout.exitHeight),JSON.stringify(layout));
    await capture(phone, '姓名弹窗-手机.png');
    const narrow = await dialog(phone).boundingBox();
    assert(narrow && narrow.x >= 0 && narrow.x + narrow.width <= 320);
    await close(phone);
    await phone.setViewportSize({width: 390, height: 844});

    await waitForBadge('meal', true);
    await change(phone, '删除未休饭');
    await waitForBadge('meal', false);
    await board.reload();
    await name(board).click();
    await action(board, '添加未休饭').waitFor();
    await capture(board, '姓名弹窗-添加未休饭.png');
    await close(board);
    await change(board, '添加未休饭');
    await waitForBadge('meal', true);

    await name(board).click();
    await action(board, '移动到人员池').click();
    assert.equal(await dialog(board).locator('option[value="away"]').count(), 0);
    await action(board, '取消').click();
    await name(board).click();
    await action(board, '出圈').click();
    const reason = page => dialog(page).getByLabel('出圈理由（选填）');
    await reason(board).fill('临时支援');
    await capture(board, '出圈-填写理由.png');
    await action(board, '确认等待接替').click();
    await dialog(board).waitFor({state: 'detached'});
    const currentPerson = async () => (await ok(desktop.request.get(`${base}/api/rotation-board/board`)))
      .day.persons.find(p => p.pid === person.pid);
    const pending = await currentPerson();
    assert.equal(pending.state, 'onpost');
    assert.equal(pending.requestedExit, 'out');
    const ticker = screen.locator('#rtScreenTicker');
    await ticker.waitFor();
    const firstMessage = ticker.locator('ul').first();
    assert.match(await firstMessage.textContent(), /待接替出圈.*临时支援/);
    await phone.locator('[data-tab="settings"]').click();
    const playback = phone.locator('#screenTickerForm');
    await playback.locator('[name="minutes"]').fill('20');
    await playback.locator('[name="seconds"]').fill('45');
    await playback.getByRole('button', {name:'保存播放设置'}).click();
    await screen.waitForFunction(() => getComputedStyle(document.querySelector('#rtScreenTicker ul')).animationDuration === '45s');
    assert.equal(await screen.evaluate(() => {
      const item = RT.data.screenTicker.items[0];
      return item.expiresAt - item.postedAt;
    }), 20*60);
    await phone.locator('[data-tab="board"]').click();
    assert.equal(await board.locator('[data-rotation-total="away"]').textContent(), '0');
    await name(board).click();
    await dialog(board).getByText('等待接替出圈', {exact: true}).waitFor();
    assert.equal(await action(board, '出圈').count(), 0);
    await action(board, '取消等待接替出圈').click();
    await dialog(board).waitFor({state: 'detached'});
    const cancelled = await currentPerson();
    await ticker.waitFor({state:'hidden'});
    assert.equal(cancelled.state, 'onpost');
    assert.equal(cancelled.line, pending.line);
    assert.equal(cancelled.postIndex, pending.postIndex);
    assert.equal(cancelled.requestedExit ?? null, null);
    await screen.waitForFunction(pid=>RT.data.day.persons.find(p=>p.pid===pid)?.requestedExit==null,person.pid);
    await name(board).click();
    assert.equal(await action(board, '取消等待接替出圈').count(),0);
    assert(await action(board, '出圈').isVisible());
    await close(board);

    await name(board).click();
    await action(board, '病假').click();
    await action(board, '确认').click();
    await dialog(board).waitFor({state: 'detached'});
    for (const page of [phone, screen]) {
      await page.waitForFunction(pid=>RT.data.day.persons.find(p=>p.pid===pid)?.requestedExit==='sick',person.pid);
    }
    await name(phone).click();
    await dialog(phone).getByText('等待接替休病假', {exact: true}).waitFor();
    await dialog(phone).locator('.rt-person-menu-status').getByRole('button', {
      name: '取消等待接替休病假', exact: true,
    }).click();
    await dialog(phone).waitFor({state: 'detached'});
    const afterSick = await currentPerson();
    assert.deepEqual([afterSick.state, afterSick.line, afterSick.postIndex], ['onpost', pending.line, pending.postIndex]);
    assert.equal(afterSick.requestedExit ?? null, null);
    for (const page of [board, screen]) {
      await page.waitForFunction(pid=>RT.data.day.persons.find(p=>p.pid===pid)?.requestedExit==null,person.pid);
    }

    await name(board).click();
    await action(board, '设置持续定岗').click();
    const holding = board.waitForResponse(response=>response.url().endsWith('/api/rotation-board/act')
      && response.request().postDataJSON()?.action==='post_hold');
    await action(board, '确认').click();
    const held = await holding;
    assert(held.ok(), await held.text());
    await dialog(board).waitFor({state: 'detached'});
    await name(board).click();
    await dialog(board).getByText('持续定岗', {exact: true}).waitFor();
    const hold = await currentPerson();
    assert(hold.postHold);
    const stale = await desktop.request.post(`${base}/api/rotation-board/act`, {
      data: {action: 'post_hold', pid: person.pid, line: hold.line, i: hold.postIndex, on: false,
        expected_hold: {...hold.postHold, reason: '旧定岗'}},
    });
    assert.equal(stale.status(), 409);
    await dialog(board).locator('.rt-person-menu-status').getByRole('button', {
      name: '取消持续定岗', exact: true,
    }).click();
    await action(board, '确认').click();
    await dialog(board).waitFor({state: 'detached'});
    const afterHold = await currentPerson();
    assert.equal(afterHold.postHold, null);
    assert.deepEqual([afterHold.state, afterHold.line, afterHold.postIndex], ['onpost', pending.line, pending.postIndex]);

    await ok(desktop.request.post(`${base}/api/rotation-board/act`, {
      data: {action: 'pool', pid: person.pid, pool: 'rest'},
    }));
    await board.locator(`[data-f-pool="rest"] [data-f-person="${person.pid}"]`).waitFor();
    await name(board).click();
    await action(board, '出圈').click();
    assert.equal(await reason(board).inputValue(), '');
    await action(board, '确认出圈').click();
    await dialog(board).waitFor({state: 'detached'});
    assert.equal((await currentPerson()).state, 'away');
    await card(screen).getByText('出圈', {exact: true}).waitFor();
    assert.equal(await ticker.isVisible(), false, '出圈未填写理由不播报');
    assert.equal(await board.locator('[data-rotation-total="away"]').textContent(), '1');
    await name(board).click();
    await dialog(board).getByText('已出圈', {exact: true}).waitFor();
    assert.equal(await action(board, '添加未休饭').count(), 0);
    assert.equal(await action(board, '删除未休饭').count(), 0);
    await action(board, '回圈').click();
    await action(board, '确认回圈').click();
    await dialog(board).waitFor({state: 'detached'});
    assert.equal((await currentPerson()).state, 'rest');

    await change(board, '删除未休饭');
    const clock = date => ok(desktop.request.post(`${base}/__fixture/rotation-clock`, {
      data: {action: 'set', date, time: '07:30'},
    }));
    await clock('2026-10-05');
    await board.waitForFunction(() => RT.data.clock.date === '2026-10-05' && !RT.data.day);
    await clock('2026-10-06');
    for (const page of [phone, board, screen]) {
      await page.waitForFunction(() => RT.data.day?.date === '2026-10-06');
    }
    await waitForBadge('meal', true);
    assert.deepEqual(errors, []);
    console.log('Rotation person menu: narrow layout, screen sync, pending sick and exit cancellation, hold removal, return and date rollover passed');
  } catch (error) {
    if (serverLog) console.error(serverLog);
    throw error;
  } finally {
    if (browser) await browser.close();
    server.kill();
  }
}

main().catch(error => { console.error(error); process.exitCode = 1; });

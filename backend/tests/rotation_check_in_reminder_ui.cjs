'use strict';

// Runs a real employee workbench against a disposable rotation database.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const net = require('node:net');
const { spawn } = require('node:child_process');
const { chromium, webkit } = require('./support/browser-runtime.cjs');
const { resetAndPublish } = require('./support/rotation-daily-fixture.cjs');

const date = '2026-10-04';
const password = 'daily-fixture-2026';
const fixtureRoot = process.env.ROTATION_REMINDER_TEST_ROOT || os.tmpdir();
const pause = ms => new Promise(resolve => setTimeout(resolve, ms));

async function ok(response) {
  assert(response.ok(), await response.text());
  return response.json();
}

async function main() {
  const socket = net.createServer();
  await new Promise(resolve => socket.listen(0, '127.0.0.1', resolve));
  const port = socket.address().port;
  await new Promise(resolve => socket.close(resolve));
  const backend = path.resolve(__dirname, '..');
  const work = fs.mkdtempSync(path.join(fixtureRoot, 'rotation-check-in-reminder-'));
  const base = 'http://127.0.0.1:' + port;
  const server = spawn(path.join(backend, '.venv/Scripts/python.exe'),
    [path.join(__dirname, 'rotation_daily_fixture.py'), work, String(port)],
    { cwd: backend, windowsHide: true, env: { ...process.env, ROTATION_FORECAST_FIXTURE: '1', PYTHONUTF8: '1' } });
  let log = '', browser, passed = false;
  server.stdout.on('data', data => log += data);
  server.stderr.on('data', data => log += data);
  try {
    let ready = false;
    for (let i = 0; i < 100 && server.exitCode === null; i++) {
      try { if ((await fetch(base + '/health')).ok) { ready = true; break; } } catch {}
      await pause(300);
    }
    assert(ready, log);
    browser = process.env.ROTATION_CHECK_IN_ENGINE === 'webkit'
      ? await webkit.launch({ headless: true })
      : await chromium.launch({ channel: 'msedge', headless: true });
    const manager = await browser.newContext();
    const login = (context, employee_no, credential = password) =>
      context.request.post(base + '/api/login', { data: { employee_no, password: credential } }).then(ok);
    await login(manager, 'GSMTEST01');
    const clock = async (time, workDate = date) => {
      const url = base + '/__fixture/rotation-clock';
      await ok(await manager.request.post(url, { data: { action: 'set', date: workDate, time: time.slice(0, 5) } }));
      const seconds = Number(time.slice(6));
      if (seconds) await ok(await manager.request.post(url, { data: { action: 'jump', minutes: seconds / 60 } }));
    };
    await clock('13:14:59');
    for (const pid of ['CMTEST01', 'CMTEST02', 'TRTEST01']) {
      await ok(await manager.request.post(base + '/api/rotation-board/act', {
        data: { action: 'add_person', pid, start: '13:30', end: '22:00' }
      }));
    }

    const errors = [];
    const employee = async pid => {
      const context = await browser.newContext({ viewport: { width: 390, height: 844 } });
      await login(context, pid);
      const releaseUrl = base + '/api/changelog/announcement';
      const announcement = await ok(await context.request.get(releaseUrl));
      if (!announcement.read && announcement.release?.items?.length) {
        await ok(await context.request.post(releaseUrl + '/read', { data: { version: announcement.release.version } }));
      }
      const page = await context.newPage();
      if (pid === 'CMTEST01') {
        // Only add a second choice. The selected circle, real SSE updates and
        // batch destinations still come from the disposable HTTP server.
        await page.route(/\/api\/rotation-board\/me(?:[?].*)?$/, async route => {
          const response = await route.fetch();
          const data = await response.json();
          if (data.rotation_circles?.length === 1) data.rotation_circles.push({id:9999,name:'支援圈'});
          await route.fulfill({response, json:data});
        });
      }
      page.on('pageerror', error => errors.push(error.message));
      await page.goto(base + '/?view=actionCenter');
      await page.locator('.rt-personal-task').waitFor();
      return {
        context, page,
        banner: page.locator('.rt-shift-reminder'),
        sign: page.getByRole('button', { name: '已到', exact: true }),
        member: () => context.request.get(base + '/api/rotation-board/me').then(ok),
      };
    };
    const expectCount = async (member, count) => {
      await member.page.waitForFunction(expected => {
        const todo = document.querySelector('[data-action-center-todo-count]');
        const total = document.querySelector('[data-action-center-total-count]');
        const nav = [...document.querySelectorAll('[data-action-center-badge]')];
        return todo?.textContent === expected && total?.textContent === expected && nav.length > 0 &&
          nav.every(badge => badge.textContent === expected && badge.hidden === (expected === '0'));
      }, String(count));
      const queue = await ok(await member.context.request.get(base + '/api/action-center'));
      assert.equal(queue.total, count);
      assert.equal(queue.items.find(item => item.type === 'rotation_step')?.count ?? 0, count);
    };
    const first = await employee('CMTEST01');
    assert.equal(await first.banner.isVisible(), false);
    await expectCount(first, 0);
    await clock('13:15:00');
    await first.banner.getByText('请确认已到', { exact: true }).waitFor();
    await first.banner.getByText('13:30 班 · 13:29 截止').waitFor();
    await first.banner.getByText('14:00', { exact: true }).waitFor();
    await expectCount(first, 1);
    await clock('13:27:35');
    // The paused fixture jumps without changing this employee's task or SSE version.
    await first.page.reload();
    await first.banner.getByText('签到即将截止').waitFor();
    await first.banner.getByText('01:25', { exact: true }).waitFor();
    assert(await first.banner.evaluate(node => node.classList.contains('rt-shift-reminder-urgent')));

    const post = '**/api/rotation-board/me/act';
    const picker = first.page.locator('[data-personal-circle]');
    const selected = await picker.inputValue();
    let selectionDuringCheckIn;
    await first.page.route(post, async route => {
      // A selection made during a pending submission cannot change the card's scope.
      await picker.selectOption('9999');
      selectionDuringCheckIn = await picker.inputValue();
      await route.fulfill({ status: 409, json: { detail: '模拟提交未成功' } });
    }, { times: 1 });
    await first.sign.click();
    await first.page.getByText('模拟提交未成功', { exact: true }).waitFor();
    assert.equal(selectionDuringCheckIn, selected);
    assert.equal(await picker.inputValue(), selected);
    assert.equal((await first.member()).person.batchCheckedIn, false);
    assert.equal(await first.banner.getByText('上班卡打了吗？').count(), 0);
    await expectCount(first, 1);
    const signStart = performance.now();
    await first.sign.click();
    await first.banner.getByText('上班卡打了吗？').waitFor();
    const signVisible = performance.now();
    assert.equal((await first.member()).person.batchCheckedIn, true);
    // The preview arrives through the normal personal update channel, without a reload.
    await first.page.locator('[data-batch-preview]').waitFor({timeout:10000});
    console.log('Local first check-in, click to confirmation / preview (ms)',
      Math.round(signVisible - signStart), Math.round(performance.now() - signStart));
    assert.equal(await first.page.locator('[data-rotation-task=depart]').count(),0);
    await expectCount(first, 0);
    await first.page.reload();
    await first.banner.getByText('上班卡打了吗？').waitFor();
    for (const width of [320, 390, 768, 1440]) {
      await first.page.setViewportSize({ width, height: 900 });
      assert(await first.banner.evaluate(node => node.scrollWidth <= node.clientWidth + 1), 'reminder overflow at ' + width);
    }
    await first.banner.getByRole('button', { name: '已打卡', exact: true }).click();
    await first.banner.waitFor({ state: 'hidden' });
    await first.page.reload();
    await first.page.getByText(/已到确认成功 · 等待排岗/).waitFor();
    assert.equal(await first.banner.isVisible(), false);

    // A focused circle picker must not freeze the rest of the personal card.
    const initial = (await first.member()).person.batchPreview;
    const live = (await ok(await manager.request.get(base + '/api/rotation-board/board'))).day;
    const line = live.lines.find(l => l.id === initial.line);
    const index = line.posts.findIndex(p => p.key === initial.postKey);
    assert(index >= 0 && line.posts[index].occ);
    await picker.focus();
    for (const on of [true, false]) {
      const update = first.page.waitForResponse(async response => {
        if (!/\/api\/rotation-board\/me(?:[?].*)?$/.test(response.url()) || !response.ok()) return false;
        const preview = (await response.json()).person?.batchPreview;
        return !!preview && (preview.postKey !== initial.postKey) === on;
      }, {timeout:10000});
      await ok(await manager.request.post(base + '/api/rotation-board/act', {data:{
        action:'post_hold', pid:line.posts[index].occ, line:line.id, i:index, on, reason:'现场'
      }}));
      const preview = (await (await update).json()).person.batchPreview;
      await first.page.locator('[data-batch-preview]').filter({
        hasText:preview.line+'线 · '+preview.entryPost
      }).waitFor({timeout:5000});
      assert.equal(await picker.inputValue(), selected);
      assert(await picker.evaluate(el => el === document.activeElement));
    }
    await picker.blur();

    const second = await employee('CMTEST02');
    // The database commits, but the response is lost. The existing receipt recovery must show exactly one prompt.
    await second.page.route(post, async route => {
      const response = await route.fetch();
      assert(response.ok(), await response.text());
      await route.abort('connectionreset');
    }, { times: 1 });
    await clock('13:28:59');
    await second.sign.click();
    await second.banner.getByText('上班卡打了吗？').waitFor();
    assert.equal((await second.member()).person.batchCheckedIn, true);
    await expectCount(second, 0);
    await second.banner.getByRole('button', { name: '稍后处理', exact: true }).click();
    await second.banner.waitFor({ state: 'hidden' });
    await second.page.reload();
    await second.page.getByText(/已到确认成功 · 等待排岗/).waitFor();
    assert.equal(await second.banner.isVisible(), false);

    const third = await employee('TRTEST01');
    await third.sign.waitFor();
    await expectCount(third, 1);
    const lateToken = (await third.member()).person.confirmationTokens.batch_check_in;
    const expected = new Map();
    await second.page.locator('[data-batch-preview]').waitFor();
    for (const signed of [first, second]) {
      const {person} = await signed.member();
      const preview = person.batchPreview;
      assert(preview?.entryPost && !person.canDepart && !person.batchResult);
      await signed.page.locator('[data-batch-preview]').filter({hasText:preview.entryPost}).waitFor();
      expected.set(person.pid, [preview.line, preview.postKey, preview.entryPost]);
    }
    assert.notDeepEqual(...expected.values());
    assert(!(await third.member()).person.batchPreview);
    const board = await manager.newPage();
    board.on('pageerror', error => errors.push(error.message));
    await board.goto(base + '/rotation-board');
    await board.locator('.rt-board').waitFor();
    const display = await browser.newContext();
    await login(display, '6666666', '1243');
    const screen = await display.newPage();
    screen.on('pageerror', error => errors.push(error.message));
    await screen.goto(base + '/rotation/screen');
    await screen.locator('#rtScreenTotals').waitFor();
    for (const side of [board, screen]) {
      assert.equal(await side.locator('.rt-shift-reminder').count(), 0);
      for (const [line,,post] of expected.values()) {
        const label = side.locator('[data-batch-preview]').filter({hasText:line+'线 · '+post}).first();
        await label.waitFor();
        assert(await label.evaluate(el => el.getBoundingClientRect().right <= el.closest('.rt-chip').getBoundingClientRect().right + 1));
      }
    }
    const dispatchStart = performance.now();
    await clock('13:29:00');
    await third.banner.waitFor({ state: 'hidden' });
    await expectCount(third, 0);
    const late = await third.context.request.post(base + '/api/rotation-board/me/act', {
      data: { action: 'batch_check_in', pid: 'TRTEST01', confirmation_token: lateToken },
    });
    assert.equal(late.status(), 400);
    assert.match((await late.json()).detail, /签到时间内/);
    assert.equal((await third.member()).person.batchCheckedIn, false);
    for (const signed of [first, second]) {
      const { person, confirmations } = await signed.member();
      assert.equal(person.state, 'onpost', person.pid + ' was not assigned by the batch');
      assert(person.line && person.post);
      assert.deepEqual([person.line,person.batchResult.postKey,person.post],expected.get(person.pid));
      assert(!person.batchPreview);
      assert.equal(confirmations.filter(receipt => receipt.action === 'batch_check_in').length, 1);
      assert.equal(await signed.banner.isVisible(), false);
    }

    for (const side of [board, screen]) {
      await side.waitForFunction(() => !document.querySelector('[data-batch-preview]'));
    }
    console.log('Local dispatch, clock change to completed UI and receipt checks (ms)',
      Math.round(performance.now() - dispatchStart));
    // End the three afternoon sessions before logging the same workers in on another date.
    await Promise.all([first, second, third].map(member => member.context.close()));

    const earlyClock = time => clock(time, '2026-10-06');
    await earlyClock('06:44:00');
    await resetAndPublish(manager.request, base, '2026-10-06', ok);
    const readBoard = async () => (await ok(await manager.request.get(base + '/api/rotation-board/board'))).day;
    const slots = (await readBoard()).lines.filter(line => line.active)
      .flatMap(line => line.posts.flatMap((post, i) => post.open ? [{line: line.id, i}] : []));
    assert(slots.length >= 4);
    const earlyWorkers = [['CMTEST01', '07:00'], ['CMTEST02', '07:00'], ['TRTEST01', '07:15'], ['SUPTEST01', '07:15']];
    const act = data => manager.request.post(base + '/api/rotation-board/act', {data}).then(ok);
    for (const [i, [pid, start]] of earlyWorkers.entries()) {
      await act({action: 'add_person', pid, start, end: '16:00'});
      await act({action: 'place', pid, ...slots[i], place_mode: 'swap', expected_snapshot: (await readBoard()).forecastSnapshot});
    }
    const positions = day => day.lines.map(line => [line.id, line.sortAt, line.previousSortAt,
      line.posts.map(post => [post.name, post.occ])]);
    const checkEarly = async (pid, unsignedPid, opens, cutoff, correctionSource) => {
      await earlyClock(opens);
      await board.evaluate(() => RT.load());
      const employeePost = board.locator(`.rt-post [data-f-person="${pid}"]`);
      const unsignedPost = board.locator(`.rt-post [data-f-person="${unsignedPid}"]`);
      await employeePost.getByText('未签到', {exact: true}).waitFor();
      await unsignedPost.getByText('未签到', {exact: true}).waitFor();
      const member = await employee(pid);
      const original = (await member.member()).person;
      assert.equal(original.state, 'onpost');
      await expectCount(member, 1);
      await member.sign.click();
      await member.banner.getByText('上班卡打了吗？').waitFor();
      await expectCount(member, 0);
      const signed = (await member.member()).person;
      assert(signed.batchCheckedIn);
      assert.deepEqual([signed.state, signed.line, signed.post], [original.state, original.line, original.post]);
      await board.evaluate(() => RT.load());
      await employeePost.getByText('未签到', {exact: true}).waitFor({state: 'hidden'});
      await employeePost.waitFor();
      assert.equal(await employeePost.getByText('已签到', {exact: true}).count(), 0);
      await unsignedPost.getByText('未签到', {exact: true}).waitFor();
      const unsignedMember = await employee(unsignedPid);
      const memberCorrection = unsignedMember.page.getByRole('button', {name: '未答到', exact: true});
      assert.equal(await memberCorrection.count(), 0);
      await earlyClock(cutoff);
      await board.evaluate(() => RT.load());
      const boardCorrection = board.locator(`[data-f-correct-check-in="${unsignedPid}"]`);
      const screenCorrection = screen.locator(`[data-f-correct-check-in="${unsignedPid}"]`);
      await boardCorrection.waitFor();
      await screenCorrection.waitFor();
      await memberCorrection.waitFor();
      assert.equal(await employeePost.locator('..').getByText('未答到', {exact: true}).count(), 0);
      const before = await readBoard();
      const waiting = (await unsignedMember.member()).person;
      const token = waiting.confirmationTokens.correct_check_in;
      const correction = {action: 'correct_check_in', pid: unsignedPid, confirmation_token: token};
      const wrongPerson = await member.context.request.post(base + '/api/rotation-board/me/act', {data: correction});
      assert.equal(wrongPerson.status(), 403);
      await boardCorrection.click();
      await board.getByRole('button', {name: '取消', exact: true}).click();
      await boardCorrection.waitFor();
      const [button, page] = correctionSource === 'member'
        ? [memberCorrection, unsignedMember.page] : [screenCorrection, screen];
      await button.click();
      await page.getByRole('button', {name: '确认已到', exact: true}).click();
      await memberCorrection.waitFor({state: 'hidden'});
      await screenCorrection.waitFor({state: 'hidden'});
      await boardCorrection.waitFor({state: 'hidden'});
      const corrected = await unsignedMember.member();
      assert.equal(corrected.person.missedCheckIn, false);
      assert.equal(corrected.person.batchCheckedIn, false);
      assert.equal(corrected.confirmations.find(receipt => receipt.action === 'correct_check_in')?.source, correctionSource);
      assert.equal(await unsignedMember.banner.isVisible(), false);
      await expectCount(unsignedMember, 0);
      assert.deepEqual(positions(await readBoard()), positions(before));
      assert.equal((await act(correction)).duplicate, true);
      await member.context.close();
      await unsignedMember.context.close();
    };
    await checkEarly('CMTEST01', 'CMTEST02', '06:45:00', '06:57:00', 'member');
    await checkEarly('TRTEST01', 'SUPTEST01', '07:00:00', '07:14:00', 'screen');
    assert.deepEqual(errors, []);
    console.log('Employee check-in reminder: live todo counts, batch assignment, 07:00/07:15 corrections from employee and screen PASS');
    passed = true;
  } finally {
    if (browser) await browser.close();
    if (server.exitCode === null) {
      const exited = new Promise(resolve => server.once('exit', resolve));
      server.kill();
      await Promise.race([exited, pause(2500)]);
    }
    if (passed) {
      const resolved = fs.realpathSync(work);
      assert.equal(path.dirname(resolved), fs.realpathSync(fixtureRoot));
      fs.rmSync(resolved, { recursive: true, force: true, maxRetries: 4, retryDelay: 150 });
    } else {
      fs.writeFileSync(path.join(work, 'server.log'), log);
      console.error('Fixture retained:', work);
    }
  }
}

main().catch(error => { console.error(error); process.exitCode = 1; });

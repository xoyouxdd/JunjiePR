'use strict';

const assert = require('node:assert/strict');
const fs = require('node:fs');
const net = require('node:net');
const os = require('node:os');
const path = require('node:path');
const {spawn} = require('node:child_process');
const {chromium} = require('./support/browser-runtime.cjs');

const backend = path.resolve(__dirname, '..');
const prefix = '/api/guest-letters';
const title = '浏览器验证游客来信';
const pause = duration => new Promise(resolve => setTimeout(resolve, duration));

async function localPort() {
  const socket = net.createServer();
  await new Promise(resolve => socket.listen(0, '127.0.0.1', resolve));
  const port = socket.address().port;
  await new Promise(resolve => socket.close(resolve));
  return port;
}

async function json(response) {
  assert(response.ok(), await response.text());
  return response.json();
}

async function changeThroughUI(page, method, endpoint, action) {
  const [response] = await Promise.all([
    page.waitForResponse(candidate => candidate.request().method() === method
      && new URL(candidate.url()).pathname === prefix + endpoint),
    action(),
  ]);
  return json(response);
}

async function main() {
  const port = await localPort();
  const base = `http://127.0.0.1:${port}`;
  const testDir = path.join(os.tmpdir(), 'guest-letter-data');
  const server = spawn(path.join(backend, '.venv/Scripts/python.exe'), [
    path.join(__dirname, 'scoring_config_fixture.py'), String(port),
  ], {cwd: backend, windowsHide: true, env: {
    ...process.env,
    RECOGNITION_ENVIRONMENT: 'test',
    RECOGNITION_V2_DATA_DIR: testDir,
    RECOGNITION_BACKUP_HEALTH_STATUS_FILE: path.join(testDir, 'backup-health-status.json'),
    RECOGNITION_ENABLE_TEST_ACCOUNTS: '1',
    RECOGNITION_TEST_DEFAULT_PASSWORD: '1234',
    RECOGNITION_TEST_ADMIN_PASSWORD: 'HR123',
  }});
  const stopped = new Promise(resolve => server.once('close', resolve));
  let serverLog = '';
  server.stdout.on('data', chunk => { serverLog += chunk; });
  server.stderr.on('data', chunk => { serverLog += chunk; });
  let browser;
  try {
    let health;
    for (let attempt = 0; attempt < 140 && server.exitCode === null; attempt += 1) {
      try {
        const response = await fetch(base + '/health');
        if (response.ok) { health = await response.json(); break; }
      } catch {}
      await pause(250);
    }
    assert(health, serverLog);
    browser = await chromium.launch({channel: 'msedge', headless: true});
    const errors = [];

    async function login(employeeNo, width = 1280) {
      const context = await browser.newContext({viewport: {width, height: 850}, hasTouch: width < 500});
      await json(await context.request.post(`${base}/api/login`, {data: {
        employee_no: employeeNo, password: employeeNo === 'HR01' ? 'HR123' : '1234',
      }}));
      await context.request.post(`${base}/api/changelog/announcement/read`, {data: {version: health.version}});
      const page = await context.newPage();
      page.setDefaultTimeout(10000);
      page.on('pageerror', error => errors.push(error.message));
      return {context, page};
    }

    const admin = await login('HR01');
    const manager = await login('GSMTEST01');
    const employee = await login('CMTEST01', 390);
    const other = await login('CMTEST02', 390);
    const managerIdentity = await json(await manager.context.request.get(base + '/api/me'));
    assert.equal(managerIdentity.guest_letter_manage, false);
    await manager.page.goto(base + '/');
    await manager.page.locator('.tabs-desktop [data-tab="actionCenter"]').waitFor();
    assert.equal(await manager.page.locator('.tabs-desktop [data-tab="guestLetterManage"]').count(), 0);

    await admin.page.goto(base + '/');
    await admin.page.locator('.tabs-desktop [data-tab="guestLetterManagers"]').click();
    await admin.page.locator('[data-guest-assign-search]').fill('GSMTEST01');
    await admin.page.locator(`[data-guest-assign-id="${managerIdentity.id}"]`).click();
    await changeThroughUI(admin.page, 'PUT', `/admin/managers/${managerIdentity.id}`, () =>
      admin.page.getByRole('dialog').getByRole('button', {name: '确认授权', exact: true}).click());
    await admin.page.locator(`[data-guest-unassign-id="${managerIdentity.id}"]`).waitFor();

    await manager.page.reload();
    await manager.page.locator('[data-workbench-tab="guestLetterManage"]').click();
    await manager.page.locator('[data-guest-manage-tab="warehouse"]').click();
    const stockForm = manager.page.locator('[data-guest-restock]');
    await stockForm.locator('[name="name"]').fill('浏览器测试纪念本');
    await stockForm.locator('[name="quantity"]').fill('1');
    const previousStockForm = await stockForm.elementHandle();
    await changeThroughUI(manager.page, 'POST', '/admin/stock', () => stockForm.locator('button[type="submit"]').click());
    await manager.page.waitForFunction(node => !node.isConnected, previousStockForm);
    await stockForm.waitFor();

    await manager.page.locator('[data-guest-manage-tab="publish"]').click();
    const form = manager.page.locator('[data-guest-publish-form]');
    await form.locator('[name="title"]').fill(title);
    await form.locator('[name="body"]').fill('感谢当班伙伴帮游客领回遗失的书包。');
    const options = await json(await manager.context.request.get(base + '/api/options'));
    const venue = options.recognition_venues.find(row => row.name === '热力追踪');
    assert(venue, '测试数据须有热力追踪认可景点');
    await form.locator('[name="occurred_attraction_id"]').selectOption(String(venue.id));
    await form.locator('[data-guest-team]').fill('热力追踪B组');
    await form.locator('[data-guest-team-add]').click();
    await form.locator('[data-guest-candidate-search]').fill('@CMTEST01');
    await form.locator('[data-guest-candidate-id]').filter({hasText: 'CMTEST01'}).click();
    await form.locator('[data-guest-candidate-search]').fill('SUPTEST01');
    await form.locator('[data-guest-candidate-id]').filter({hasText: 'SUPTEST01'}).click();
    await changeThroughUI(manager.page, 'POST', '/admin/preview', () => form.locator('button[type="submit"]').click());
    const publication = await changeThroughUI(manager.page, 'POST', '/admin/publish', () => manager.page.locator('[data-guest-publish]').click());
    const reward = publication.rewards.find(row => row.employee_no === 'CMTEST01');
    assert.equal(reward.pr.points, 3);
    assert.equal(reward.status, 'ready');
    assert.equal(publication.rewards.find(row => row.employee_no === 'SUPTEST01').status, 'waiting_stock');

    await employee.page.goto(base + '/');
    const homeEntry = employee.page.locator('#guestLetterHomeEntry button').filter({hasText: title});
    await homeEntry.waitFor();
    await employee.page.setViewportSize({width: 320, height: 850});
    assert(await employee.page.evaluate(() => document.documentElement.scrollWidth <= innerWidth + 1), '员工首页在 320px 上溢出');
    await homeEntry.click();
    await employee.page.getByText('感谢当班伙伴帮游客领回遗失的书包。').waitFor();
    await changeThroughUI(employee.page, 'PUT', `/${publication.id}/like`, () => employee.page.locator('[data-guest-like]').click());
    await changeThroughUI(employee.page, 'PUT', `/${publication.id}/save`, () => employee.page.locator('[data-guest-save]').click());

    const scoreMonth = reward.recognition_date.slice(0, 7);
    await employee.page.locator('.tabs-mobile [data-tab="home"]').click();
    const monthSelect = employee.page.locator('#homeMonthSelect');
    await monthSelect.waitFor();
    const alternateMonth = await monthSelect.locator('option').evaluateAll((options, current) =>
      options.find(option => option.value !== current)?.value, scoreMonth);
    assert(alternateMonth, '测试必须能先切到另一个绩效月份');
    await monthSelect.selectOption(alternateMonth);
    await employee.page.locator('.tabs-mobile [data-tab="actionCenter"]').click();
    const drawAction = employee.page.locator('[data-guest-draw]');
    await drawAction.waitFor();
    await employee.page.getByText(/\+3\s*分/).first().waitFor();
    await employee.page.locator('[data-guest-pr-record]').click();
    await employee.page.locator('.personal-records details[open] .record-card').getByText('游客来信表扬').first().waitFor();
    assert.equal(await monthSelect.inputValue(), scoreMonth);
    await employee.page.locator('.tabs-mobile [data-tab="actionCenter"]').click();
    const drawn = await changeThroughUI(employee.page, 'POST', `/me/rewards/${reward.id}/draw`, () => drawAction.click());
    assert.equal(drawn.prize_name, '浏览器测试纪念本');
    const code = await changeThroughUI(employee.page, 'POST', `/me/rewards/${reward.id}/code`, () => employee.page.locator('[data-guest-code]').click());
    await employee.page.getByText(code.code, {exact: true}).waitFor();
    for (const width of [390, 320]) {
      await employee.page.setViewportSize({width, height: 850});
      assert(await employee.page.evaluate(() => document.documentElement.scrollWidth <= innerWidth + 1), `领取码页面在 ${width}px 上溢出`);
    }

    await manager.page.locator('[data-guest-manage-tab="warehouse"]').click();
    const reminder=manager.page.locator('[data-guest-restock-reminder]');
    await reminder.getByText(/还差 1 份/).waitFor();
    await manager.page.getByText(/已抽中待领取 1/).waitFor();
    assert(await manager.page.locator('[data-guest-release]').isDisabled());
    await manager.page.setViewportSize({width:320,height:850});
    assert(await manager.page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth+1));
    await reminder.locator('[data-guest-jump="stock"]').click();
    await stockForm.locator('[name="name"]').fill('浏览器测试补货');
    await stockForm.locator('[name="quantity"]').fill('1');
    await changeThroughUI(manager.page,'POST','/admin/stock',()=>stockForm.locator('button[type="submit"]').click());
    await reminder.getByText(/库存已足够/).waitFor();
    await reminder.locator('[data-guest-jump="release"]').click();
    const sent=await changeThroughUI(manager.page,'POST',`/admin/letters/${publication.id}/release`,
      ()=>manager.page.locator('[data-guest-release]').click());
    assert.equal(sent.released,1);
    await manager.page.getByText('暂无待补发来信').waitFor();
    await manager.page.getByText(/已有 1 份留给待抽奖员工，可新发 0 份资格/).waitFor();
    assert.equal(await reminder.count(),0);
    await manager.page.setViewportSize({width:1280,height:850});
    const verify = manager.page.locator('[data-guest-verify]');
    await verify.locator('[name="code"]').fill(code.code);
    await changeThroughUI(manager.page, 'POST', '/admin/verify', () => verify.locator('button[type="submit"]').click());
    await manager.page.locator('[data-guest-issue]').click();
    const receipt = await changeThroughUI(manager.page, 'POST', `/admin/rewards/${reward.id}/issue`, () => manager.page.getByRole('dialog').getByRole('button', {name: '已交付，确认出库', exact: true}).click());
    assert.equal(receipt.status, 'issued');
    assert(receipt.receipt_no);
    await manager.page.locator('[data-guest-issue]').waitFor({state: 'hidden'});
    await verify.waitFor();
    await manager.page.locator('[data-guest-manage-tab="ledger"]').click();
    const ledger = manager.page.locator('[data-guest-ledger]');
    await ledger.getByText(receipt.receipt_no).first().waitFor();
    for (const [label, suffix, magic] of [
      [/导出 Excel 台账/, '.xlsx', 'PK'], [/PDF/, '.pdf', '%PDF'],
    ]) {
      const [download] = await Promise.all([
        manager.page.waitForEvent('download'), ledger.getByRole('link', {name: label}).click(),
      ]);
      assert(download.suggestedFilename().endsWith(suffix), download.suggestedFilename());
      const saved = path.join(os.tmpdir(), 'guest-ledger' + suffix);
      await download.saveAs(saved);
      assert(fs.readFileSync(saved).subarray(0, magic.length).toString('ascii') === magic);
    }

    await employee.page.reload();
    await employee.page.locator('.tabs-mobile [data-tab="actionCenter"]').click();
    await employee.page.locator('[data-guest-receipts]').click();
    await employee.page.getByText(receipt.receipt_no).first().waitFor();
    assert.equal(await employee.page.getByRole('link', {name: /Excel|PDF/}).count(), 0);
    assert((await json(await other.context.request.get(base + prefix + '/me/receipts'))).items.length === 0);
    assert.deepEqual(errors, []);
    console.log('PASS guest letters real workbench: admin UI grant, stock, publish, mobile reading/like/save, PR +3, draw, issue, Excel and PDF, private receipt at 390/320px');
  } catch (error) {
    console.error(serverLog.slice(-4000));
    throw error;
  } finally {
    if (browser) await browser.close();
    if (server.exitCode === null && server.signalCode === null) server.kill();
    await stopped;
  }
}

main().catch(error => {
  console.error(error);
  process.exitCode = 1;
});

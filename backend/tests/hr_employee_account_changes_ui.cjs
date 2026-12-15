'use strict';

const assert = require('node:assert/strict');
const { spawn } = require('node:child_process');
const net = require('node:net');
const path = require('node:path');
const { chromium } = require('./support/browser-runtime.cjs');

async function run() {
  const socket = net.createServer();
  await new Promise(resolve => socket.listen(0, '127.0.0.1', resolve));
  const port = socket.address().port;
  await new Promise(resolve => socket.close(resolve));
  const base = `http://127.0.0.1:${port}`;
  const cwd = path.resolve(__dirname, '..');
  const server = spawn(path.join(cwd, '.venv/Scripts/python.exe'), [path.join(__dirname, 'employee_types_fixture.py'), String(port)],
    { cwd, windowsHide: true });
  let log = '';
  server.stdout.on('data', data => { log += data; });
  server.stderr.on('data', data => { log += data; });
  let browser;
  try {
    let health;
    for (let index = 0; index < 80 && !health && server.exitCode === null; index++) {
      try { health = await fetch(`${base}/health`).then(response => response.json()); } catch {}
      if (!health) await new Promise(resolve => setTimeout(resolve, 400));
    }
    assert(health, log);
    browser = await chromium.launch({ channel: 'msedge', headless: true });
    const context = await browser.newContext({ viewport: { width: 1440, height: 900 }, reducedMotion: 'reduce' });
    const page = await context.newPage();
    const errors = [];
    page.on('pageerror', error => errors.push(error.message));
    assert((await context.request.post(`${base}/api/login`, { data: { employee_no: 'HR01', password: 'type-admin-only' } })).ok());
    await context.request.post(`${base}/api/changelog/announcement/read`, { data: { version: health.version } });
    const options = await context.request.get(`${base}/api/options`).then(result => result.json());
    const circle = String(options.employee_circles.find(item => item.name === '热力追踪').id);
    const name = '界面顺序合成员工';
    const source = await context.request.post(`${base}/api/hr/employees`, { data: {
      employee_no: '9781101', name, role_code: 'CM', attraction_id: circle, employee_type: 'Intern',
    } }).then(result => result.json()).then(result => result.employee);

    await page.goto(`${base}/`);
    await page.locator('.tabs-desktop [data-tab=hrEmployees]').click();
    await page.locator('.hr-create-panel>summary').click();
    const form = page.locator('#newEmployee');
    await form.locator('[name=employee_no]').fill('9781102');
    await form.locator('[name=name]').fill(name);
    await form.locator('[name=role_code]').selectOption('CM');
    await form.locator('[name=attraction_id]').selectOption(circle);

    const dialog = page.getByRole('dialog');
    const click = name => dialog.getByRole('button', { name, exact: true }).click();
    await form.locator('[type=submit]').click();
    await click('核对转正');
    await dialog.locator('[name=employee_id]').selectOption(String(source.id));
    await dialog.locator('[name=old_employee_no]').fill('09781101');
    await dialog.locator('[name=employee_type]').fill('Comp40');
    await dialog.locator('[name=account_enabled]').selectOption('true');
    await dialog.locator('[name=reason]').fill('浏览器测试单据');
    await click('查看转正预览');
    await page.getByRole('dialog', { name: '确认实习转正' }).waitFor();
    for (const width of [320, 390, 1440]) {
      await page.setViewportSize({ width, height: 850 });
      assert.equal(await dialog.evaluate(element => element.scrollWidth > element.clientWidth + 1), false, `dialog at ${width}px`);
    }
    await click('上一步');
    assert.equal(await dialog.locator('[name=reason]').inputValue(), '浏览器测试单据');
    await click('上一步');
    await click('核对转正');
    assert.equal(await dialog.locator('[name=old_employee_no]').inputValue(), '09781101');
    await click('取消');
    await dialog.waitFor({ state: 'detached' });
    assert.equal(await form.locator('[name=employee_no]').inputValue(), '9781102');
    const people = () => context.request.get(`${base}/api/hr/employees`).then(result => result.json());
    assert.equal((await people()).find(item => item.id === source.id).employee_no, '9781101');
    assert(!(await people()).some(item => item.employee_no === '9781102'));

    await form.locator('[type=submit]').click();
    await click('核对转正');
    await dialog.locator('[name=employee_id]').selectOption(String(source.id));
    await dialog.locator('[name=old_employee_no]').fill('9781101');
    await dialog.locator('[name=employee_type]').fill('Comp40');
    await dialog.locator('[name=account_enabled]').selectOption('true');
    await dialog.locator('[name=reason]').fill('浏览器测试单据');
    await click('查看转正预览');
    await click('确认转正');
    const panel = page.locator('#hrAccountChanges');
    await panel.locator('.form-stack').filter({ hasText: `${name} · 转正` }).getByRole('button', { name: '撤销操作' }).click();
    assert.equal((await people()).find(item => item.id === source.id).employee_no, '9781102');
    await dialog.locator('[name=reason]').fill('浏览器撤销测试');
    await click('确认撤销');
    await panel.getByText(/已撤销/).waitFor();
    assert.equal((await people()).find(item => item.id === source.id).employee_no, '9781101');
    assert.deepEqual(errors, []);
    console.log('Edge: same-name modal, back twice, draft preservation, cancel, confirm and undo passed');
  } finally {
    if (browser) await browser.close();
    server.kill();
  }
}

run().catch(error => { console.error(error); process.exitCode = 1; });

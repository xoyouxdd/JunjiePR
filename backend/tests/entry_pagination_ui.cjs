'use strict';
// Run the real entries page with controlled, read-only responses for both lists.
const assert = require('node:assert/strict');
const {chromium, webkit, firefox} = require('./support/browser-runtime.cjs');
const {routeFrontend} = require('./support/frontend-page.cjs');

async function check(engine, browser) {
  const page = await browser.newPage({viewport:{width:390,height:844}});
  const html = '<!doctype html><meta charset="utf-8"><div id="app"></div><div id="toast"></div>';
  const errors = [], pages = [], materials = [];
  page.on('pageerror', error => errors.push(error.message));
  let block, release;
  const held = new Promise(resolve => { release = resolve; });
  await page.route('**/api/**', async route => {
    const url = new URL(route.request().url());
    const number = Number(url.searchParams.get('page'));
    const pending = url.pathname === '/api/deductions/pending-materials';
    assert(pending || url.pathname === '/api/my-entries');
    assert.equal(route.request().method(), 'GET');
    const history = pending ? materials : pages;
    history.push(number);
    if (number === 2 && history.filter(n => n === 2).length === 1) {
      return route.fulfill({status:503,json:{detail:'临时读取失败'}});
    }
    if (!pending && block) await held;
    const items = pending ? [{id:number,employee_name:'测试材料',status:'pending_material'}] : [];
    return route.fulfill({json:{items,page:number,page_size:pending?50:100,total:pending?51:201}});
  });
  await page.goto(await routeFrontend(page,{html}));
  await page.evaluate(async () => {
    const {state} = await import('/static/js/app/state.js');
    state.me = {id:1,role_code:'SUPERVISOR',permissions:[]};
    state.tab = 'entries';
    const {renderEntries} = await import('/static/js/app/entries.js');
    await renderEntries();
  });
  const next = page.locator('#entryNext');
  const nextMaterial = page.locator('[data-material-next]');
  const error = page.locator('#toast.error.show');
  const pager = page.locator('.entry-records .pagination');
  await next.click();
  await error.waitFor();
  assert.match(await pager.innerText(), /第1页/);
  assert(await next.isEnabled());
  assert(await page.locator('#entryPrev').isDisabled());
  block = true;
  try {
    const started = page.waitForRequest(r => r.url().includes('/api/my-entries?'));
    await next.click();
    await started;
    assert(await next.isDisabled());
    assert(await nextMaterial.isDisabled());
    await next.evaluate(el => el.click());
  } finally {
    block = false;
    release();
  }
  await pager.filter({hasText:'第2页'}).waitFor();
  assert.equal(await error.count(), 0);
  assert.deepEqual(pages, [1,2,2]);
  await page.locator('.entry-materials summary').click();
  await nextMaterial.click();
  await error.waitFor();
  assert.match(await pager.innerText(), /第2页/);
  assert.match(await page.locator('.entry-materials .pagination').innerText(), /第1页/);
  await nextMaterial.click();
  await page.locator('.entry-materials .pagination').filter({hasText:'第2页'}).waitFor();
  assert.deepEqual(materials.slice(-2), [2,2]);
  assert.deepEqual(pages.slice(-2), [2,2]);
  assert(await nextMaterial.isDisabled());
  assert.equal(await error.count(), 0);
  const setLanguage = language => page.evaluate(async value => {
    await import('/static/js/language.js');
    const key = 'junjiepr.language';
    localStorage.setItem(key, value);
    window.dispatchEvent(new StorageEvent('storage', {key}));
  }, language);
  const materialPager = page.locator('.entry-materials .pagination');
  const reads = () => [pages.length, materials.length];
  const beforeSwitch = reads();
  await page.evaluate(() => {
    const samples = document.createElement('section');
    samples.id = 'paging-samples';
    samples.innerHTML = '<div class="pagination"><span>第1页，共0条</span><span>第1页，共1条</span><span>第2页，共21项</span></div><p>第1页，共1条</p>';
    document.body.appendChild(samples);
  });
  await setLanguage('en');
  await pager.getByText('Page 2 · 201 items', {exact:true}).waitFor();
  await materialPager.getByText('Page 2 · 51 items', {exact:true}).waitFor();
  const samples = page.locator('#paging-samples span, #paging-samples p');
  assert.deepEqual(await samples.allTextContents(), ['Page 1 · 0 items','Page 1 · 1 item','Page 2 · 21 items','第1页，共1条']);
  assert.deepEqual(reads(), beforeSwitch);
  await page.locator('#entryPrev').click();
  await pager.getByText('Page 1 · 201 items', {exact:true}).waitFor();
  await materialPager.getByText('Page 2 · 51 items', {exact:true}).waitFor();
  const afterPaging = reads();
  await setLanguage('zh-CN');
  await pager.getByText('第1页，共201条', {exact:true}).waitFor();
  await materialPager.getByText('第2页，共51条', {exact:true}).waitFor();
  assert.deepEqual(await samples.allTextContents(), ['第1页，共0条','第1页，共1条','第2页，共21项','第1页，共1条']);
  assert.deepEqual(reads(), afterPaging);
  await page.evaluate(async () => {
    const {toast, scopedErrorToast} = await import('/static/js/app/toast.js');
    const first = scopedErrorToast();
    first.show('之前的提交失败');
    toast('另一项操作失败', true);
    first.clear();
  });
  assert.equal(await error.innerText(), '另一项操作失败');
  assert.deepEqual(errors, []);
  console.log(engine, 'entries and materials retry, in-flight buttons and independent error notices passed');
}

(async () => {
  for (const [engine, runtime] of Object.entries({edge:chromium, webkit, firefox})) {
    const browser = await runtime.launch({headless:true,...(engine==='edge'?{channel:'msedge'}:{})});
    try { await check(engine, browser); }
    finally { await browser.close(); }
  }
})().catch(error => {console.error(error);process.exitCode=1;});

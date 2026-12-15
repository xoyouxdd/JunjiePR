'use strict';

const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const {chromium, webkit} = require('./support/browser-runtime.cjs');
const {routeFrontend, staticRoot} = require('./support/frontend-page.cjs');

const html = fs.readFileSync(path.join(staticRoot, 'index.html'), 'utf8')
  .replaceAll('__STATIC_CACHE_VERSION__', 'personal-history-test');
const origin = 'http://fixture.test';

async function check(engine, options) {
  const browser = await engine.launch({...options, headless:true});
  try {
    const page = await browser.newPage({viewport:{width:375,height:667}, reducedMotion:'reduce'});
    const errors = [];
    page.on('pageerror', error => errors.push(error.message));
    const me = {id:7, employee_no:'DEMO', name:'小林', role_code:'TR', base_role_code:'TR',
      role_name:'TR', attraction_name:'热力追踪', guest_letter_access:true, permissions:[]};
    const inbox = [1,2].map(id => ({id, unread:true, recognition_type:'安全',
      recognition_month:'2026-12', submitted_at:'2026-12-01T10:00:00', credited_score:1}));
    let directGuest = false, delayInbox;
    await page.route('**/api/**', async route => {
      const url = new URL(route.request().url()), p = url.pathname;
      const n = Number(url.searchParams.get('page')) || 1;
      const guest = {id:n, title:'游客来信 '+n, is_read:true, body:'谢谢'};
      const event = {id:n, title:'活动 '+n, kind:'draw', state:'published', circle_ids:[]};
      const list = items => ({items, page:n, page_size:1, total:2});
      let result = list([]);
      if (p === '/api/me') result = me;
      if (p === '/api/options') result = {attractions:[],employee_circles:[]};
      if (p === '/api/dashboard') result = {month:url.searchParams.get('month'),records:[],category_scores:{}};
      if (p === '/api/recognition-inbox') {
        if(delayInbox){
          const delay=delayInbox;
          delayInbox=null;
          await delay();
        }
        result = {...list(inbox.slice(n-1,n)), total:inbox.length, unread_count:inbox.filter(i=>i.unread).length};
      }
      if (p.startsWith('/api/recognition-inbox/') && p.endsWith('/read')) {
        result = inbox.find(i=>i.id===Number(p.split('/').at(-2)));
        result.unread = false;
      }
      if (p === '/api/guest-letters') {
        const homepage = url.searchParams.get('page_size')==='1';
        result = {...list(homepage && !directGuest ? [] : [guest]),unread_count:0};
      }
      if (/^\/api\/guest-letters\/\d+$/.test(p)) result = {...guest,id:Number(p.split('/').pop())};
      if (p === '/api/activity-points/me') result = {...list([]),eligible:true,earned:100};
      if (p === '/api/activities') result = {...list([event]),balance:{available:100,frozen:0}};
      if (/^\/api\/activities\/\d+$/.test(p)) result = {...event,id:Number(p.split('/').pop()),lots:[],my_awards:[]};
      return route.fulfill({json:result});
    });
    await page.route(origin+'/?*', route=>route.fulfill({contentType:'text/html; charset=utf-8',body:html}));
    await page.route(origin+'/prior', route=>route.fulfill({contentType:'text/html',body:'Previous page'}));
    const home = await routeFrontend(page,{html});
    await page.goto(origin+'/prior');
    await page.goto(home);
    const click = selector => page.locator(selector).click();
    const visible = selector => page.locator(selector).waitFor({state:'visible'});
    const back = () => page.goBack();
    const forward = () => page.goForward();
    await visible('[data-inbox-entry]');
    const month = await page.locator('#homeMonthSelect option').nth(1).getAttribute('value');
    await page.locator('#homeMonthSelect').selectOption(month);
    const checkHome = async () => {
      await visible('[data-inbox-entry]');
      assert.equal(await page.locator('#homeMonthSelect').inputValue(), month);
    };
    await checkHome();
    let release;
    const started=new Promise(resolve=>{
      delayInbox=()=>new Promise(finish=>{release=finish;resolve();});
    });
    await click('[data-inbox-entry]');
    await started;
    await back();
    await checkHome();
    release();
    await page.waitForLoadState('networkidle');
    assert(await page.locator('[data-inbox-entry]').isVisible());
    await click('.tabs-mobile [data-open-more]');
    await click('.mobile-more-drawer [data-tab="guestLetters"]');
    await visible('[data-guest-return]');
    await back();
    await checkHome();
    await click('[data-inbox-entry]');
    await click('[data-inbox-page="2"]');
    await click('[data-letter-id="2"]');
    await back();
    await visible('[data-letter-id="2"]');
    await forward();
    await visible('[data-unseal]');
    await click('[data-inbox-list]');
    await visible('[data-letter-id="2"]');
    await back();
    await checkHome();

    await click('.guest-home-entry');
    await click('[data-guest-list-page="2"]');
    await click('[data-guest-letter-id="2"]');
    await back();
    await visible('[data-guest-letter-id="2"]');
    await forward();
    await visible('[data-guest-letter-back]');
    await page.reload();
    await click('[data-guest-letter-back]');
    await visible('[data-guest-letter-id="2"]');
    await click('[data-guest-return]');
    await checkHome();

    await click('.points-detail > summary');
    await click('[data-points-next]');
    await visible('[data-points-prev]');
    await click('[data-points-destination=all]');
    await click('[data-page-kind=list][data-page="2"]');
    await click('[data-event="2"] > summary');
    await back();
    await visible('[data-event="2"]:not([open])');
    await forward();
    await visible('[data-event="2"][open]');
    await click('[data-activity-back]');
    await checkHome();
    assert(await page.locator('.points-detail').evaluate(el=>el.open));
    assert.equal(await page.locator('#activityPoints').getAttribute('data-page'),'2');
    await forward();
    await visible('[data-event="2"]:not([open])');
    await back();
    await checkHome();

    // A shortcut straight to one letter has only the home page behind it.
    directGuest = true;
    inbox.splice(1);
    await page.reload();
    await checkHome();
    await click('.guest-home-entry');
    await visible('[data-guest-letter-back]');
    await back();
    await checkHome();
    await click('[data-inbox-entry]');
    await visible('[data-unseal]');
    await back();
    await checkHome();
    await back();
    assert.equal(page.url(), origin+'/prior');
    assert.deepEqual(errors,[]);
    console.log(engine.name()+' 375x667 personal history passed');
  } finally {
    await browser.close();
  }
}

(async()=>{
  await check(chromium,{channel:'msedge'});
  await check(webkit,{});
})().catch(error=>{console.error(error);process.exitCode=1;});

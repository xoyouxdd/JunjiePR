'use strict';
const assert=require('node:assert/strict');
const fs=require('node:fs');
const path=require('node:path');
const engines=require('./support/browser-runtime.cjs');
const {routeFrontend,staticRoot}=require('./support/frontend-page.cjs');

async function verifyAnnouncementActions(browser){
  const {server,setRole}=require('./announcement_layout_ui.cjs');
  setRole('GSM');
  await new Promise(resolve=>server.listen(0,'127.0.0.1',resolve));
  try{
    const page=await browser.newPage({viewport:{width:1440,height:920}});
    page.setDefaultTimeout(18000);
    const scripts=[],errors=[],writes=[];
    page.on('pageerror',e=>errors.push(e.message));
    page.on('request',r=>{
      const p=new URL(r.url()).pathname;
      if(p.endsWith('.js'))scripts.push(p.split('/').pop());
      if(p.startsWith('/api/announc')&&r.method()!=='GET')writes.push(p);
    });
    await page.goto('http://127.0.0.1:'+server.address().port+'/');
    await page.locator('.tabs-desktop [data-tab=announcements]').first().click();
    await page.locator('[data-ann-open]').first().waitFor();
    const submodules=['announcement-editor.js','announcement-media.js','announcement-management.js','announcement-detail.js'];
    assert(!scripts.some(s=>submodules.includes(s)));
    await page.locator('[data-ann-view=manage]').first().evaluate(button=>button.click());
    await page.locator('[data-ann-records]').first().click();
    await page.locator('.announcement-record-toolbar').waitFor();
    assert(scripts.includes('announcement-management.js'));
    assert(!scripts.includes('announcement-editor.js'));
    await page.locator('[data-ann-new]').click();
    const title=page.locator('#announcementPublishForm [name=title]');
    await title.fill('保留草稿');
    assert(scripts.includes('announcement-editor.js'));
    assert(!scripts.includes('announcement-media.js'));
    const poster=page.locator('[data-ann-poster]');
    await poster.evaluate(button=>{const details=button.closest('details');if(details)details.open=true;});
    await poster.click();
    const original=page.locator('#announcementPosterForm [name=title]');
    await original.waitFor();
    assert.equal(await original.inputValue(),'保留草稿');
    await page.locator('[data-poster-back]').click();
    assert.equal(await title.inputValue(),'保留草稿');
    assert.equal(scripts.filter(s=>s==='announcement-media.js').length,1);
    assert.deepEqual(writes,[]);
    assert.deepEqual(errors,[]);
    await page.close();
  }finally{
    server.closeAllConnections();
    await new Promise(resolve=>server.close(resolve));
  }
}

async function verify(engine){
  const browser=await engines[engine].launch({headless:true,...(engine==='chromium'?{channel:'msedge'}:{})});
  try{
    const page=await browser.newPage({viewport:{width:1360,height:920}});
    page.setDefaultTimeout(18000);
    const html=fs.readFileSync(path.join(staticRoot,'index.html'),'utf8').replaceAll('__STATIC_CACHE_VERSION__','management-test');
    const url=await routeFrontend(page,{html});
    const user={id:18,employee_no:'TEST',name:'测试HR',role_code:'HR_CIRCLE',base_role_code:'HR_CIRCLE',
      role_name:'景点圈HR',attraction_id:2,attraction_name:'二圈',permissions:['DATA_VIEW','DECLARATION_STATS_VIEW']};
    const circles=[{id:1,name:'一圈'},{id:2,name:'二圈'}];
    const data={'/api/me':user,'/api/options':{attractions:circles,employee_circles:circles},
      '/api/action-center':{month:'2026-12',total:0,items:[]}};
    const errors=[],requests=[],scripts=[];
    page.on('pageerror',e=>errors.push(e.message));
    page.on('request',r=>{
      const path=new URL(r.url()).pathname;
      if(path.endsWith('.js'))scripts.push(path.split('/').pop());
    });
    await page.route('**/api/**',route=>{
      const req=route.request(),u=new URL(req.url());
      requests.push(u);
      if(/^\/api\/(month-closes|hr\/organization|pr-rankings|hr\/scoring-config|declaration-statistics)/.test(u.pathname)){
        return route.fulfill({status:403,json:{detail:'模拟拒绝访问'}});
      }
      return route.fulfill({json:data[u.pathname]||{items:[]}});
    });
    const count=prefix=>requests.filter(u=>u.pathname.startsWith('/api/'+prefix));
    const landing=()=>page.locator('[data-action-center-total-count]').filter({hasText:/^0$/}).waitFor();
    const button=tab=>page.locator('.tabs-desktop [data-tab="'+tab+'"]').first();
    await page.goto(url);
    await landing();
    await page.evaluate(async()=>{
      const map=JSON.parse(document.querySelector('script[type=importmap]').textContent).imports;
      const {state}=await import(map['./static/js/app/state.js']);
      const {render}=await import(map['./static/js/app/context.js']);
      window.visit=tab=>{state.tab=tab;return render();};
      window.fixtureState=state;
    });
    assert(!scripts.includes('hr.js'));
    const loading=page.waitForRequest('**/app/month-close.js*');
    await button('monthClose').hover();
    await loading;
    assert(!scripts.some(s=>['hr.js','hr-employees.js','score-settings.js','hr-account-changes.js'].includes(s)));
    assert.equal(count('month-closes').length+count('hr/').length,0);
    await page.evaluate(()=>{
      window.fixtureState.monthCloseFilters={owner:'TEST:HR_CIRCLE',month:'2025-03',circle:'1'};
      return window.visit('monthClose');
    });
    await page.locator('#monthCloseResult .error').waitFor();
    assert.deepEqual(count('month-closes').map(u=>u.pathname+u.search),['/api/month-closes/2025-03?attraction_id=2']);
    await page.evaluate(()=>window.visit('prRankings'));
    await page.locator('#prResults .error').waitFor();
    assert.equal(count('pr-rankings').length,1);
    const filters=count('pr-rankings')[0].searchParams;
    assert.equal(filters.get('attraction_id'),'2');
    assert.equal(filters.get('population'),'frontline');
    assert(await page.locator('#prFilter [name=population]').isDisabled());

    // A menu entry may disappear between the intent and the completed import.
    await page.evaluate(()=>window.visit('guestLetterManagers'));
    await page.getByRole('alert').filter({hasText:'无权访问'}).waitFor();
    assert(!scripts.includes('guest-letter-manager.js'));
    assert.equal(count('guest-letters').length,0);
    let release;
    const gate=new Promise(resolve=>{release=resolve;});
    await page.route('**/app/score-settings.js*',async route=>{await gate;await route.fallback();});
    const score=page.waitForRequest('**/api/hr/scoring-config');
    await page.evaluate(()=>{window.pendingView=window.visit('hrScores');});
    try{
      await score;
      await page.evaluate(()=>{window.fixtureState.me.must_change_password=true;});
    }finally{release();}
    await page.evaluate(()=>window.pendingView);
    await page.getByRole('alert').filter({hasText:'访问权限已更新'}).waitFor();
    assert.equal(count('hr/scoring-config').length,1);
    await page.evaluate(()=>{window.fixtureState.me.must_change_password=false;});

    // No aggregate or error from the previous generation may replace the workbench.
    let resume;
    const wait=new Promise(resolve=>{resume=resolve;});
    await page.route('**/app/hr-employees.js*',async route=>{await wait;await route.fallback();});
    const org=page.waitForRequest('**/api/hr/organization');
    await page.evaluate(()=>{window.pendingView=window.visit('hrEmployees');});
    try{
      await org;
      await page.evaluate(()=>window.visit('actionCenter'));
      await landing();
    }finally{resume();}
    await page.evaluate(()=>window.pendingView);
    await landing();
    assert.equal(count('hr/organization').length,1);

    // An import failure may not lose a one-shot link or reuse a failed request.
    await page.route('**/app/declarations.js*',route=>route.abort(),{times:1});
    await page.evaluate(()=>{
      window.fixtureState.declarationRecordFocus={id:73,month:'2025-04'};
      return window.visit('declarationStatistics');
    });
    await page.locator('[data-retry-page]').click();
    await page.locator('#app .error').filter({hasText:'模拟拒绝访问'}).waitFor();
    const reads=count('declaration-statistics');
    assert(reads.length===1||reads.length===2); // The first fetch can be cancelled before dispatch.
    assert.equal(scripts.filter(s=>s==='declarations.js').length,2);
    for(const req of reads){
      assert.deepEqual(Object.fromEntries(req.searchParams),{month:'2025-04',status:'',keyword:'#73'});
    }
    assert.deepEqual(errors,[]);
    await page.close();
    await verifyAnnouncementActions(browser);
    console.log('PASS',engine,'management intent, scoped reads, permission change, late import, focused retry, announcement records and poster draft');
  }finally{await browser.close();}
}

(async()=>{
  for(const engine of process.argv.slice(2).length?process.argv.slice(2):['chromium','webkit','firefox'])await verify(engine);
})().catch(error=>{console.error(error);process.exitCode=1;});

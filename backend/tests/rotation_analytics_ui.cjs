'use strict';
const assert=require('node:assert/strict'),fs=require('node:fs'),path=require('node:path'),net=require('node:net');
const {spawn}=require('node:child_process'),{chromium}=require('./support/browser-runtime.cjs');
const root=path.resolve(__dirname,'../..'),out=path.join(root,'.handover_review/rotation-analytics');
fs.mkdirSync(out,{recursive:true});
let browser,server,log='';
async function main(){
  try{
    let port=Number(process.env.ROTATION_ANALYTICS_FIXTURE_PORT);
    if(!port){
      const socket=net.createServer();await new Promise(r=>socket.listen(0,'127.0.0.1',r));
      port=socket.address().port;await new Promise(r=>socket.close(r));
      server=spawn(path.join(root,'backend/.venv/Scripts/python.exe'),[path.join(__dirname,'rotation_analytics_fixture.py'),String(port)],{cwd:path.join(root,'backend'),windowsHide:true});
      server.stderr.on('data',d=>log+=d);server.stdout.on('data',d=>log+=d);
    }
    const base='http://127.0.0.1:'+port;
    for(let i=0;i<300;i++){
      try{if((await fetch(base+'/health')).ok)break;}catch{}
      if(server?.exitCode!=null)throw Error(log);
      await new Promise(r=>setTimeout(r,250));
    }
    browser=await chromium.launch({channel:'msedge',headless:true});
    const context=await browser.newContext({viewport:{width:1440,height:1060}});
    const page=await context.newPage(), errors=[];
    page.setDefaultTimeout(7000);
    page.on('pageerror',e=>{console.error(e.message);errors.push(e.message);});
    const response=await context.request.post(base+'/api/login',{data:{employee_no:'9710020',password:'formal-fixture-2026'}});
    assert(response.ok(),await response.text());
    const q=selector=>page.locator(selector);
    const shot=async(name,width,height=1050)=>{
      await page.setViewportSize({width,height});
      await page.evaluate(()=>{window.scrollTo(0,0);return new Promise(r=>requestAnimationFrame(()=>requestAnimationFrame(()=>r())));});
      assert.deepEqual(await q('.ra-stat,.ra-cap,.ra-reading,.ra-meta,.ra-hrow button,.ra-breakdown button,.ra-commands,.rr-view-nav').evaluateAll(nodes=>nodes
        .filter(n=>n.scrollWidth>n.clientWidth+1).map(n=>[n.className,n.clientWidth,n.scrollWidth,n.innerText.slice(0,42)])),[],'content clipped '+name);
      assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth>innerWidth+1),false,'overflow '+name);
      assert(await q('[data-area]').evaluateAll(nodes=>nodes.every(n=>n.scrollWidth<=n.clientWidth+1)), 'section labels clipped '+name);
      if(width<=768)assert.deepEqual(await q('.ra-scroll:has(table):visible').evaluateAll(nodes=>nodes
        .filter(n=>n.scrollWidth>n.clientWidth+1).map(n=>[n.className,n.clientWidth,n.scrollWidth,n.innerText.slice(0,32)])),[],'mobile metric not in view '+name);
      await page.screenshot({path:path.join(out,name+'.png'),animations:'disabled',fullPage:true});
    };
    const load=async fn=>{
      const [reply]=await Promise.all([page.waitForResponse(r=>r.url().endsWith('/analytics')&&r.request().method()==='POST'),fn()]);
      assert(reply.ok(),await reply.text());
      const data=await reply.json();await q('.ra-stats').waitFor();return data;
    };
    await page.goto(base+'/rotation-board');
    await q('[data-tab=records]').click();
    const overview=await load(()=>q('[data-review-view=analytics]').click());
    assert.equal(overview.coverage.length,7);assert.equal(overview.compare.coverage.length,7);
    assert.equal(overview.total.rate,100*overview.total.timeout/overview.total.opportunities);
    console.log(JSON.stringify({period:overview.total,previous:overview.compare.total}));
    assert.equal(await q('.ra-full').count(),1);
    assert.match(await q('.ra-stats [data-drill=work] .ra-sample').innerText(),new RegExp(String(overview.total.workN)));
    await shot('overview',1440);await shot('laptop',1024);await shot('phone',390,844);await shot('small',320,680);
    await q('.ra-menu').click();
    assert(await q('.rt-top #rtTabs').isVisible());
    assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth>innerWidth+1),false);
    await page.keyboard.press('Escape');
    assert(!await q('#rtTabs').isVisible());
    await q('.ra-menu').click();await q('.ra-heading').click();
    assert(!await q('#rtTabs').isVisible());
    await page.setViewportSize({width:1366,height:1050});
    await q('[data-area=timeout]').click();
    await q('[data-sort=rate]').click();
    await shot('timeouts',1366);
    await load(()=>q('[data-bins="30"]').click());
    assert.equal(await q('.ra-recovery .ra-last').count(),4);
    await shot('timeouts-small',320,680);await shot('timeouts-phone',390,844);
    await q('.ra-breakdown [data-drill=self]').click();
    await q('.ra-events article').first().waitFor();
    assert.equal(await q('.ra-events article').count(),overview.total.self);
    await page.screenshot({path:path.join(out,'detail-phone.png')});await q('[data-dismiss]').click();
    assert.equal(await q('[data-column]').isVisible(),true);
    assert.equal(await q('.ra-scroll table thead th:visible').count(),2);
    await q('[data-column]').selectOption('handled');
    assert.equal(await q('[data-sort=handled]').isVisible(),true);
    await page.setViewportSize({width:1366,height:1100});
    await q('.ra-hrow button').first().click();await q('.ra-events').waitFor();
    await q('[data-dismiss]').click();
    await q('.ra-stats [data-drill=timeouts]').first().click();
    await q('.ra-events article').first().waitFor();
    assert.equal(await q('.ra-events article').count(),Math.min(50,overview.total.timeout));
    await page.screenshot({path:path.join(out,'detail.png')});
    await q('[data-jump-analysis]').first().click();
    await q('[data-review-slider]').waitFor();
    assert.equal(await q('.ra-menu,.rt-top #rtTabs').count(),0);
    assert(await q('#rtClockBar + #rtTabs').isVisible());
    assert.match(await q('[data-review-summary]').innerText(),/事件核查/);
    await q('[data-review-view=analytics]').click();
    await q('[data-area=line]').click();await q('.ra-lines').waitFor();
    await shot('lines',1440);await shot('lines-phone',390,844);await shot('lines-small',320,680);await shot('lines-tablet',768);
    await q('[data-column]').selectOption('manualFill');
    assert.equal(await q('.ra-lines thead th:visible').count(),2);
    assert.equal(await q('.ra-lines tbody tr').count(),8);
    await q('[data-mode=moves]').click();await shot('routes',1440);
    await q('[data-mode=pace]').click();await q('[data-trend]').selectOption('intervalAvg');
    await q('[data-series-toggle]').last().click();await shot('pace',1440);
    await q('[data-expand]').click();
    await q('input[name=lines]').first().check();await q('input[name=weekdays]').first().check();
    await q('[data-find-person]').fill('98400');
    await shot('filters-phone',390);
    const filtered=await load(()=>q('.ra-more [type=submit]').click());
    assert.equal(filtered.lines.length,1);assert.equal(filtered.requested,1);
    await q('[data-area=overview]').click();await q('[data-expand]').click();
    await load(()=>q('[data-clear]').click());
    const month=await load(()=>q('[name=preset]').selectOption('30'));
    assert.equal(month.requested,30);assert.equal(month.coverage.length,14);
    assert.equal(await q('.ra-partial').count(),1);await shot('partial-phone',390,844);
    await load(()=>q('select[name=compare]').selectOption('none'));
    assert.equal(await q('.ra-change').count(),0);
    await q('select[name=compare]').selectOption('custom');
    await q('input[name=refFrom]').fill(overview.coverage[0]);await q('input[name=refTo]').fill(overview.coverage[6]);
    await load(()=>q('.ra-more [type=submit]').click());
    await q('[name=preset]').selectOption('custom');
    await q('[name=mainFrom]').fill('2001-02-01');await q('[name=mainTo]').fill('2001-02-03');
    await q('.ra-more [type=submit]').click();await page.getByText(/所选范围没有可统计/).waitFor();
    await q('[data-review-view=records]').click();
    await q('[data-record-section=history]').click();
    await q('#personHistoryQuery').waitFor();
    const mobile=await browser.newContext({viewport:{width:390,height:844},isMobile:true,hasTouch:true,deviceScaleFactor:2,
      storageState:await context.storageState()});
    const phone=await mobile.newPage();
    phone.on('pageerror',e=>errors.push(e.message));phone.setDefaultTimeout(7000);
    await phone.goto(base+'/rotation-board');
    await phone.locator('[data-tab=records]').tap();
    await phone.locator('[data-review-view=analytics]').tap();
    await phone.locator('.ra-chart').waitFor();
    assert.equal(await phone.evaluate(()=>innerWidth),390);
    assert.equal(await phone.locator('.ra-menu').isVisible(),true);
    await phone.evaluate(()=>window.scrollTo(0,0));
    await phone.screenshot({path:path.join(out,'mobile-overview.png'),fullPage:true});
    await phone.screenshot({path:path.join(out,'mobile-screen.png')});
    await phone.locator('.ra-chart .ra-hit').nth(2).tap();
    await phone.locator('.ra-events article').first().waitFor();
    await phone.locator('[data-dismiss]').tap();
    await phone.locator('[data-area=timeout]').tap();
    await phone.locator('.ra-hrow button').first().tap();
    await phone.locator('.ra-events article').first().waitFor();
    await phone.locator('[data-dismiss]').tap();
    await phone.locator('[data-area=line]').tap();
    await phone.locator('[data-series-toggle]').last().tap();
    assert.equal(await phone.locator('[data-series-toggle][aria-pressed=true]').count(),5);
    await phone.locator('.ra-menu').tap();
    await phone.locator('.rt-top [data-tab=board]').tap();
    await phone.locator('[data-analytics-root]').waitFor({state:'detached'});
    assert.equal(await phone.locator('.ra-menu').count(),0);
    await mobile.close();
    assert.deepEqual(errors,[]);
    console.log('Analytics page, intervals, privacy, dates, grids, drilldown, review, filters and mobile layouts PASS');
  }finally{
    await browser?.close();
    if(server&&server.exitCode===null)server.kill();
  }
}
main().catch(e=>{console.error(e,log.slice(-600));process.exitCode=1;});

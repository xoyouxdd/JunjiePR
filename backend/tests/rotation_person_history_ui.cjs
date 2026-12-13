'use strict';
const assert=require('node:assert/strict'),fs=require('node:fs'),path=require('node:path'),net=require('node:net');
const {spawn}=require('node:child_process'),{chromium,webkit}=require('./support/browser-runtime.cjs');
const root=path.resolve(__dirname,'../..'),out=path.join(root,'.handover_review/rotation-person-history');fs.mkdirSync(out,{recursive:true});
let server,browser,log='';
async function ok(r){assert(r.ok(),await r.text());return r.json();}
async function checkRecordSections(page,recordRequests){
  const section=name=>page.locator('[data-record-section="'+name+'"]');
  const ready=()=>page.locator('[data-record-result][aria-busy="false"]').waitFor();
  const result=page.locator('[data-record-result]');
  await page.locator('[data-tab=records]').click();
  await ready();
  assert.equal(await section('events').getAttribute('aria-current'),'page');
  await section('posts').click();
  const postReads=()=>recordRequests.filter(path=>path.endsWith('/records/posts')).length;
  assert.equal(postReads(),0);
  await page.locator('#logLoad').click();
  await result.locator('.rr-post-groups table').first().waitFor({timeout:10000});
  const filters=page.locator('.rr-post-filters');
  await filters.locator('[data-line]').selectOption('A');
  await filters.locator('summary').click();
  const boxes=filters.getByRole('checkbox');
  await boxes.nth(0).check();
  await boxes.nth(1).check();
  assert.equal(await result.locator('table').count(),2);
  await boxes.nth(2).check();
  assert.equal(await result.locator('table').count(),3);
  const download=page.waitForEvent('download');
  await filters.locator('[data-export]').click();
  await (await download).saveAs(path.join(out,'post-history.pdf'));
  await filters.locator('[data-mode]').selectOption('point');
  const pointTime=filters.locator('[data-start]');
  await pointTime.fill('07:19:59');
  assert.match(await result.innerText(),/07:00:00[\s\S]*07:20:00/);
  await pointTime.fill('07:20:00');
  assert.equal(await result.locator('tbody tr').count(),1);
  assert.match(await result.innerText(),/07:20:00[\s\S]*07:40:00[\s\S]*00:20:00/);
  await filters.locator('[data-clear]').click();
  await boxes.nth(1).uncheck();
  await boxes.nth(2).uncheck();
  await page.locator('[data-start]').fill('07:05');
  await page.locator('[data-end]').fill('07:15');
  assert.equal(await result.locator('tbody tr').count(),1);
  assert.match(await result.innerText(),/07:00[\s\S]*07:20/);
  await page.setViewportSize({width:320,height:844});
  assert(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth+1),'岗位交接横向溢出');
  assert.equal(postReads(),1);
  await page.setViewportSize({width:1440,height:1100});
  await section('events').click();
  await ready();
  await page.locator('#recordFilter').fill('10000');
  await page.locator('[data-record-option="9710000"]').click();await ready();
  assert.match(await result.innerText(),/上岗超时/);
  await section('accounts').click();await ready();
  assert.equal(await page.locator('#logDate').count(),0);
  assert(await result.locator('tbody tr').count()>0);
  await page.locator('#recordFilter').fill('10040');
  await page.getByRole('option').filter({hasText:'9710040'}).click();await ready();
  const move=result.locator('tbody tr').filter({hasText:'移入人员池'}).first();
  assert.match(await move.locator('[data-label="操作账号"]').innerText(),/9710040/);
  assert.match(await move.locator('[data-label="涉及对象"]').innerText(),/9710000/);
  await section('exceptions').click();await ready();
  await page.locator('[data-record-status]').selectOption('manager_resolved');await ready();
  const group=result.locator('.rr-person-cases').filter({hasText:'9710000'});
  const item=group.locator('details').first();
  await item.locator('summary').click();
  assert.match(await item.innerText(),/08:18/);assert.match(await item.innerText(),/08:20/);
  assert.match(await item.innerText(),/9710040/);
  await section('events').click();await ready();
  for(const width of [390,768]){
    await page.setViewportSize({width,height:844});
    assert(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth+1),'流水横向溢出 '+width);
  }
  await page.locator('[data-tab=board]').click();
  const previous=recordRequests.length;
  await page.evaluate(()=>RT.load());
  assert.equal(recordRequests.length,previous,'Leaving records must restore board-only reads');
  await page.setViewportSize({width:1440,height:1100});
}
(async()=>{try{
  const socket=net.createServer();await new Promise(r=>socket.listen(0,'127.0.0.1',r));const port=socket.address().port;await new Promise(r=>socket.close(r));
  server=spawn(path.join(root,'backend/.venv/Scripts/python.exe'),[path.join(__dirname,'rotation_person_history_fixture.py'),String(port)],{cwd:path.join(root,'backend'),windowsHide:true});
  server.stdout.on('data',d=>log+=d);server.stderr.on('data',d=>log+=d);
  const base=`http://127.0.0.1:${port}`;let ready=false;
  for(let i=0;i<100;i++){try{if((await fetch(base+'/health')).ok){ready=true;break;}}catch{}if(server.exitCode!==null)break;await new Promise(r=>setTimeout(r,250));}assert(ready,log);
  for(const engine of (process.env.ROTATION_HISTORY_ENGINES||'edge,webkit').split(',')){
    browser=await(engine==='webkit'?webkit:chromium).launch(engine==='edge'?{channel:'msedge',headless:true}:{headless:true});
    const context=await browser.newContext({viewport:{width:1440,height:1100}}),request=context.request;
    await ok(await request.post(base+'/api/login',{data:{employee_no:'9710040',password:'formal-fixture-2026'}}));
    const board=async()=>(await ok(await request.get(base+'/api/rotation-board/board'))).day;
    const before=await board(),date=before.date;
    const page=await context.newPage(),errors=[];page.on('pageerror',e=>errors.push(e.message));
    const recordRequests=[];
    page.on('request',r=>{
      const pathname=new URL(r.url()).pathname;
      if(/\/api\/rotation-board\/(records\/|record-people|person-insights)|\/rotation-(records|record-picker|person-history)\.(js|css)$/.test(pathname))recordRequests.push(pathname);
    });
    await page.goto(base+'/rotation-board');await page.locator('[data-tab=records]').waitFor();
    assert.deepEqual(recordRequests,[],'The ordinary board must not load record assets or queries');
    await checkRecordSections(page,recordRequests);
    await page.locator('[data-tab=records]').click();
    await page.locator('[data-record-section=history]').click();
    await page.locator('#personHistoryQuery').fill('接班测试员工');
    await page.locator('[data-record-option="9710000"]').click();
    await page.locator('.rt-history-identity').waitFor();
    assert.match(await page.locator('.rt-history-metrics').innerText(),/55分/);
    assert.match(await page.locator('.rt-history-metrics').innerText(),/20分/);
    assert.match(await page.locator('.rt-history-day').first().innerText(),/休息前 1时/);
    assert.match(await page.locator('.rt-history-day').first().innerText(),/实休 20分/);
    assert.match(await page.locator('.rt-history-day').first().innerText(),/含异常等岗/);
    assert.match(await page.locator('.rt-history-day').first().innerText(),/吃饭/);
    const bars=await page.locator('.rt-history-bar i').evaluateAll(nodes=>nodes.map(n=>({missing:n.classList.contains('is-missing'),h:n.getBoundingClientRect().height,w:n.getBoundingClientRect().width})));assert(bars.filter(b=>b.missing).every(b=>b.h<=3));assert(bars.some(b=>!b.missing&&b.h>5&&b.w>5),JSON.stringify(bars));
    await page.screenshot({path:path.join(out,engine+'-desktop.png'),fullPage:true,animations:'disabled'});
    await page.locator('[data-history-span]').selectOption('30');
    await page.waitForFunction(()=>personnelHistory.record?.start===historyRange().start&&!personnelHistory.loading);
    assert.equal(await page.locator('.rt-history-day').count(),2);
    await page.locator('.rt-history-day').first().locator('summary').click();
    await page.waitForFunction(()=>!document.querySelector('.rt-history-day').open);
    await page.evaluate(()=>{document.activeElement.blur();RT.render();});
    assert.equal(await page.locator('.rt-history-day').first().evaluate(el=>el.open),false,'Live sync preserves collapsed details');
    for(const width of [320,390,768,1440]){
      await page.setViewportSize({width,height:1000});
      assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth>innerWidth+1),false,'overflow '+width);
    }
    await page.setViewportSize({width:390,height:1000});assert((await page.locator('#personHistoryQuery').boundingBox()).width>120);assert((await page.locator('#recordForm [type=submit]').boundingBox()).width<110);await page.locator('.rt-history-day').first().locator('summary').click();await page.evaluate(()=>{for(let el=document.querySelector('.rt-person-history');el;el=el.parentElement)el.scrollTop=0;window.scrollTo(0,0);const chart=document.querySelector('.rt-history-trend');chart.scrollLeft=chart.scrollWidth;});await page.waitForTimeout(200);await page.screenshot({path:path.join(out,engine+'-mobile.png'),fullPage:true,animations:'disabled'});
    // Failed analytics read stays in its own panel, without breaking the board.
    await page.route('**/api/rotation-board/person-insights?**',r=>r.fulfill({status:500,contentType:'application/json',body:JSON.stringify({detail:'记录暂不可用'})}),{times:1});
    await page.locator('#recordForm [type=submit]').click();
    await page.locator('[data-history-result] [role=alert]').waitFor();
    assert.match(await page.locator('[data-history-result]').innerText(),/记录暂不可用/);
    assert.equal(await page.locator('[data-tab=board]').count(),1);
    await page.locator('#recordForm [type=submit]').click();await page.locator('.rt-history-identity').waitFor();
    assert.deepEqual((await board()).lines,before.lines,'Analytics reads never change assignments');
    assert.equal((await board()).forecastSnapshot,before.forecastSnapshot);
    for(const employee_no of ['9710020','9710010','9710000']){
      const role=await browser.newContext();await ok(await role.request.post(base+'/api/login',{data:{employee_no,password:'formal-fixture-2026'}}));
      const response=await role.request.get(base+`/api/rotation-board/person-insights?employee_no=9710000&start=${date}&end=${date}`);
      assert.equal(response.status(),employee_no==='9710020'?200:403);
      const posts=await role.request.get(base+'/api/rotation-board/records/posts?date='+date);
      assert.equal(posts.status(),employee_no==='9710020'?200:403);
      const suggestions=await role.request.get(base+`/api/rotation-board/record-people?q=接班&start=${date}&end=${date}`);
      assert.equal(suggestions.status(),employee_no==='9710020'?200:403);await role.close();
    }
    assert.deepEqual(errors,[]);await context.close();await browser.close();browser=null;
    console.log(engine+': name lookup, work/rest/line durations, trends, 30 days, narrow widths, preserved expansion, failure recovery, manager permissions, read-only PASS');
  }
}finally{await browser?.close();if(server&&server.exitCode===null){server.kill();await new Promise(r=>server.once('exit',r));}fs.writeFileSync(path.join(out,'server.log'),log);}})().catch(e=>{console.error(e);console.error(log.slice(-2500));process.exitCode=1;});

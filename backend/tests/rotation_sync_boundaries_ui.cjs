// Real private HTTP fixture: fallback request counts and paused-owner recovery.
const assert=require('node:assert/strict'),fs=require('node:fs'),path=require('node:path'),net=require('node:net');
const {spawn}=require('node:child_process'),{chromium}=require('./support/browser-runtime.cjs');
const root=path.resolve(__dirname,'../..'),pause=ms=>new Promise(r=>setTimeout(r,ms));
let server,browser,log='';
(async()=>{try{
  const socket=net.createServer();await new Promise(r=>socket.listen(0,'127.0.0.1',r));
  const port=socket.address().port;await new Promise(r=>socket.close(r));
  server=spawn(path.join(root,'backend/.venv/Scripts/python.exe'),[path.join(__dirname,'rotation_notification_fixture.py'),String(port)],
    {cwd:path.join(root,'backend'),windowsHide:true});
  server.stdout.on('data',d=>log+=d);server.stderr.on('data',d=>log+=d);
  const base=`http://127.0.0.1:${port}`;
  let ready=false;
  for(let i=0;i<100;i++){try{if((await fetch(base+'/health')).ok){ready=true;break;}}catch{}if(server.exitCode!==null)break;await pause(300);}
  assert(ready,log);
  browser=await chromium.launch({channel:'msedge',headless:true});
  const seed=await browser.newContext();
  assert((await seed.request.post(base+'/api/login',{data:{employee_no:'9710000',password:'formal-fixture-2026'}})).ok());
  const health=await seed.request.get(base+'/health').then(r=>r.json());
  await seed.request.post(base+'/api/changelog/announcement/read',{data:{version:health.version}});
  const results={polling:[],lifecycle:null};
  async function context(){
    const c=await browser.newContext({viewport:{width:390,height:844}});await c.addCookies(await seed.cookies());return c;
  }
  {
    await seed.request.post(base+'/__fixture/prepare-batch');
    const c=await context(),page=await c.newPage();
    let release;
    const waiting=new Promise(resolve=>{release=resolve;});
    await c.route(url=>url.pathname==='/api/action-center',async route=>{await waiting;await route.continue();});
    try{
      await page.goto(base+'/?view=actionCenter');
      await page.locator('.rt-personal-identity').waitFor({timeout:5000});
      assert(await page.getByRole('button',{name:'刷新轮岗',exact:true}).isEnabled());
      assert.equal(await page.locator('.workbench-updated[hidden]').count(),1);
      const card=await page.locator('[data-formal-rotation-todo]').elementHandle();
      release();
      await page.locator('.workbench-updated:not([hidden])').waitFor({state:'attached'});
      assert(await card.evaluate(node=>node.isConnected),'Finishing other todos must preserve the live rotation card');
      results.otherTodosDidNotBlockRotation=true;
    }finally{release();await c.close();}
  }
  {
    // A read started just before confirmation must not hold up the new
    // task or restore a stale badge when that old response finally arrives.
    for(const action of ['prepare-batch','trigger-batch','push-to-rest']){
      assert((await seed.request.post(base+'/__fixture/'+action)).ok());
    }
    const c=await context(),page=await c.newPage(),errors=[];
    page.on('pageerror',error=>errors.push(error.message));
    let release,started,returned;
    const delay=new Promise(resolve=>{release=resolve;});
    const waiting=new Promise(resolve=>{started=resolve;});
    const finished=new Promise(resolve=>{returned=resolve;});
    try{
      await page.goto(base+'/?view=actionCenter');
      const arrive=page.locator('[data-rotation-task=arrive]');
      await arrive.waitFor();
      await page.waitForFunction(()=>Number(document.querySelector('[data-action-center-todo-count]')?.textContent)===1);
      await page.route(url=>url.pathname==='/api/rotation-board/me',async route=>{
        const response=await route.fetch();
        started();await delay;
        await route.fulfill({response});returned();
      },{times:1});
      await page.getByRole('button',{name:'刷新轮岗',exact:true}).click();
      await Promise.race([waiting,pause(5000).then(()=>assert.fail('No pre-click read'))]);
      await arrive.click();
      const saved=page.waitForResponse(r=>new URL(r.url()).pathname==='/api/rotation-board/me/act');
      await page.getByRole('dialog',{name:'确认已到休息室',exact:true}).locator('[data-modal-confirm]').click();
      assert((await saved).ok());
      await page.waitForFunction(()=>Number(document.querySelector('[data-action-center-todo-count]')?.textContent)===0,
        {},{timeout:4500});
      await arrive.waitFor({state:'detached',timeout:3000});
      release();
      await Promise.race([finished,pause(4000).then(()=>assert.fail('No old response'))]);
      await pause(250);
      assert.equal(await arrive.count(),0);
      assert.equal(Number(await page.locator('[data-action-center-todo-count]').textContent()),0);
      assert.deepEqual(errors,[]);
      results.preClickResponseIgnored=true;
    }finally{release();await c.close();}
  }
  for(const mode of ['unsupported','disconnected']){
    await seed.request.post(base+'/__fixture/prepare-batch');
    const c=await context(),page=await c.newPage(),errors=[],calls=[];let fullTodoReads=0;
    page.on('pageerror',e=>errors.push(e.message));
    if(mode==='unsupported')await c.addInitScript(()=>Object.defineProperty(navigator,'locks',{value:undefined}));
    else await c.route(url=>url.pathname==='/api/rotation-board/stream',route=>route.abort('failed'));
    page.on('request',r=>{
      const path=new URL(r.url()).pathname;
      if(path==='/api/rotation-board/me')calls.push(performance.now());
      if(path==='/api/action-center')fullTodoReads++;
    });
    await page.goto(base+'/?view=actionCenter');await page.locator('.rt-personal-identity').waitFor();await pause(300);
    assert.equal(fullTodoReads,1,'Opening the workbench loads its full list once');
    const initial=calls.length,started=performance.now();await pause(11000);
    const offsets=calls.slice(initial).map(t=>Math.round(t-started));
    assert.equal(offsets.length,2,`${mode}: expected only the personal 5-second timer, got ${offsets}`);
    // Versions are unavailable, so both the task and badge must still recover by polling.
    await seed.request.post(base+'/__fixture/trigger-batch');
    await page.locator('[data-formal-rotation-todo]').getByText('已自动排岗，直接出发',{exact:true}).waitFor({timeout:9000});
    await seed.request.post(base+'/__fixture/push-to-rest');
    await page.locator('[data-rotation-task=arrive]').waitFor({timeout:9000});
    await page.waitForFunction(()=>Number(document.querySelector('[data-action-center-todo-count]')?.textContent)===1,{},{timeout:9000});
    const todoReadsBefore=fullTodoReads;
    const refreshed=page.waitForResponse(r=>new URL(r.url()).pathname==='/api/rotation-board/me'&&r.ok());
    await page.getByRole('button',{name:'刷新轮岗',exact:true}).click();
    await refreshed;
    assert.equal(fullTodoReads,todoReadsBefore,'Manual rotation refresh must not load all todos');
    assert.deepEqual(errors,[]);results.polling.push({mode,readsIn11Seconds:offsets.length,offsets,taskAndBadgeRecovered:true});
    await c.close();
  }

  await seed.request.post(base+'/__fixture/prepare-batch');
  const c=await context(),errors=[];
  await c.addInitScript(()=>{
    window.testHidden=false;
    Object.defineProperty(document,'hidden',{get:()=>window.testHidden,configurable:true});
  });
  const counts=new Map();
  async function tab(){
    const page=await c.newPage();counts.set(page,0);page.on('pageerror',e=>errors.push(e.message));
    page.on('request',r=>{if(new URL(r.url()).pathname==='/api/rotation-board/stream')counts.set(page,counts.get(page)+1);});
    await page.goto(base+'/?view=actionCenter');await page.locator('.rt-personal-identity').waitFor();return page;
  }
  const left=await tab(),right=await tab();await pause(1200);
  const owner=counts.get(left)?left:right,follower=owner===left?right:left;
  assert.equal(counts.get(left)+counts.get(right),1,'Two live tabs share one stream');
  await owner.evaluate(()=>{window.testHidden=true;dispatchEvent(new PageTransitionEvent('pagehide',{persisted:true}));});
  await pause(2300);
  assert.equal(counts.get(owner),1,'Paused owner must not create another stream');
  assert.equal(counts.get(follower),1,'Follower must take over');
  await seed.request.post(base+'/__fixture/trigger-batch');
  await follower.locator('[data-formal-rotation-todo]').getByText('已自动排岗，直接出发',{exact:true}).waitFor({timeout:5000});
  const resumed=performance.now();
  await owner.evaluate(()=>{window.testHidden=false;dispatchEvent(new PageTransitionEvent('pageshow',{persisted:true}));});
  await owner.locator('[data-formal-rotation-todo]').getByText('已自动排岗，直接出发',{exact:true}).waitFor({timeout:5000});
  const restoredTaskMs=performance.now()-resumed;
  await pause(1200);assert.equal(counts.get(owner),1,'Restored follower must not steal the stream');
  results.lifecycle={pausedOwnerStreams:counts.get(owner),followerStreams:counts.get(follower),restoredTaskMs};

  const personalRoute=url=>url.pathname==='/api/rotation-board/me';
  let personalReads=0;
  await follower.route(personalRoute,async route=>{
    personalReads++;
    if(new URL(route.request().url()).searchParams.has('attraction_id')){
      await route.fulfill({status:403,json:{detail:'该景点圈没有本人当日轮岗安排'}});
      return;
    }
    const response=await route.fetch(),data=await response.json();
    data.clock={...data.clock,speed:60,paused:false};
    data.person={...data.person,state:'rest',readyAt:data.clock.minute+3,canArrive:false,
      confirmationTokens:{},batchResult:null,batchPresentation:null,assign:null,task:null};
    data.confirmations=[];
    await route.fulfill({response,json:data});
  });
  await follower.getByRole('button',{name:'刷新轮岗',exact:true}).click();
  const countdown=follower.locator('[data-rotation-countdown]');
  await countdown.waitFor();
  await follower.waitForFunction(()=>document.querySelector('[data-rotation-countdown]')?.textContent==='0',{},{timeout:5500});
  assert.equal(personalReads,2,'An unavailable circle is retried once and the countdown keeps ticking locally');
  assert.deepEqual(errors,[]);await c.close();

  const navContext=await context(),nav=await navContext.newPage();
  await nav.addInitScript(()=>{window.EventSource=class{constructor(){window.testStream=this;}close(){}};});
  let readStarted,finishRead;
  const started=new Promise(resolve=>{readStarted=resolve;});
  const release=new Promise(resolve=>{finishRead=resolve;});
  await nav.route(url=>url.pathname==='/api/rotation-board/todo-count',async route=>{
    readStarted();await release;
    await route.fulfill({json:{rotation_todo_count:7}});
  });
  const fullBadge=nav.waitForResponse(r=>new URL(r.url()).pathname==='/api/action-center'&&r.ok());
  await nav.goto(base+'/?view=home');await fullBadge;
  await nav.waitForFunction(()=>typeof window.testStream?.onmessage==='function');await pause(250);
  const oldCount=await nav.evaluate(async()=>(await import('/static/js/app/state.js')).state.actionBadgeTotal);
  const originalRotation=(await seed.request.get(base+'/api/rotation-board/todo-count').then(r=>r.json())).rotation_todo_count;
  await nav.evaluate(()=>window.testStream.onmessage({data:'test:1'}));
  await Promise.race([started,pause(4000).then(()=>assert.fail('Navigation badge did not request the rotation count'))]);
  await nav.evaluate(async()=>{
    const {configureViews,render}=await import('/static/js/app/context.js');
    configureViews({home:()=>{}});
    await render();
  });
  finishRead();
  await nav.waitForFunction(async expected=>(await import('/static/js/app/state.js')).state.actionBadgeTotal===expected,
    oldCount-originalRotation+7,{timeout:5000});
  await navContext.close();await seed.close();
  if(process.env.FZ_ROTATION_SYNC_OUTPUT)fs.writeFileSync(process.env.FZ_ROTATION_SYNC_OUTPUT,JSON.stringify(results,null,2));
  console.log(JSON.stringify(results,null,2));
}finally{
  if(browser)await browser.close();
  if(server){server.kill();await Promise.race([new Promise(r=>server.once('exit',r)),pause(3000)]);}
}})().catch(e=>{console.error(e,log);process.exitCode=1;});

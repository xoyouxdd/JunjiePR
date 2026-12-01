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
  for(const mode of ['unsupported','disconnected']){
    await seed.request.post(base+'/__fixture/prepare-batch');
    const c=await context(),page=await c.newPage(),errors=[],calls=[];
    page.on('pageerror',e=>errors.push(e.message));
    if(mode==='unsupported')await c.addInitScript(()=>Object.defineProperty(navigator,'locks',{value:undefined}));
    else await c.route('**/api/rotation-board/stream',route=>route.abort('failed'));
    page.on('request',r=>{if(new URL(r.url()).pathname==='/api/rotation-board/me')calls.push(performance.now());});
    await page.goto(base+'/?view=actionCenter');await page.locator('.rt-personal-identity').waitFor();await pause(300);
    const initial=calls.length,started=performance.now();await pause(11000);
    const offsets=calls.slice(initial).map(t=>Math.round(t-started));
    assert.equal(offsets.length,2,`${mode}: expected only the personal 5-second timer, got ${offsets}`);
    // Versions are unavailable, so both the task and badge must still recover by polling.
    await seed.request.post(base+'/__fixture/trigger-batch');
    await page.waitForFunction(()=>document.querySelector('[data-formal-rotation-todo]')?.textContent.includes('批量上岗'),{},{timeout:9000});
    await seed.request.post(base+'/__fixture/push-to-rest');
    await page.locator('[data-rotation-task=arrive]').waitFor({timeout:9000});
    await page.waitForFunction(()=>Number(document.querySelector('[data-action-center-todo-count]')?.textContent)===1,{},{timeout:9000});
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
  await follower.waitForFunction(()=>document.querySelector('[data-formal-rotation-todo]')?.textContent.includes('批量上岗'),{},{timeout:5000});
  const resumed=performance.now();
  await owner.evaluate(()=>{window.testHidden=false;dispatchEvent(new PageTransitionEvent('pageshow',{persisted:true}));});
  await owner.waitForFunction(()=>document.querySelector('[data-formal-rotation-todo]')?.textContent.includes('批量上岗'),{},{timeout:5000});
  const restoredTaskMs=performance.now()-resumed;
  await pause(1200);assert.equal(counts.get(owner),1,'Restored follower must not steal the stream');
  results.lifecycle={pausedOwnerStreams:counts.get(owner),followerStreams:counts.get(follower),restoredTaskMs};
  assert.deepEqual(errors,[]);await c.close();await seed.close();
  if(process.env.FZ_ROTATION_SYNC_OUTPUT)fs.writeFileSync(process.env.FZ_ROTATION_SYNC_OUTPUT,JSON.stringify(results,null,2));
  console.log(JSON.stringify(results,null,2));
}finally{
  if(browser)await browser.close();
  if(server){server.kill();await Promise.race([new Promise(r=>server.once('exit',r)),pause(3000)]);}
}})().catch(e=>{console.error(e,log);process.exitCode=1;});

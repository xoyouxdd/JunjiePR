// End-to-end comparison with private fixture data and optional saved old sources/assets.
const assert=require('node:assert/strict'),fs=require('node:fs'),path=require('node:path'),net=require('node:net');
const {spawn}=require('node:child_process'),{chromium}=require('./support/browser-runtime.cjs');
const root=path.resolve(__dirname,'../..');
let server,browser,log='';
const pause=ms=>new Promise(r=>setTimeout(r,ms));
(async()=>{try{
  const socket=net.createServer();await new Promise(r=>socket.listen(0,'127.0.0.1',r));
  const port=socket.address().port;await new Promise(r=>socket.close(r));
  server=spawn(path.join(root,'backend/.venv/Scripts/python.exe'),[path.join(__dirname,'rotation_notification_fixture.py'),String(port)],
    {cwd:path.join(root,'backend'),windowsHide:true,env:process.env});
  server.stdout.on('data',d=>log+=d);server.stderr.on('data',d=>log+=d);
  const base=`http://127.0.0.1:${port}`;
  let ready=false;
  for(let i=0;i<100;i++){try{if((await fetch(base+'/health')).ok){ready=true;break;}}catch{}if(server.exitCode!==null)break;await pause(300);}
  assert(ready,log);
  browser=await chromium.launch({channel:'msedge',headless:true});
  const context=await browser.newContext({viewport:{width:390,height:844}});
  assert((await context.request.post(base+'/api/login',{data:{employee_no:'9710000',password:'formal-fixture-2026'}})).ok());
  const health=await context.request.get(base+'/health').then(r=>r.json());
  await context.request.post(base+'/api/changelog/announcement/read',{data:{version:health.version}});
  const baselineRoutes=async target=>{if(process.env.FZ_ROTATION_BASELINE_WEB){
    for(const name of ['navigation.js','rotation.js'])await target.route(`**/static/js/app/${name}*`,route=>
      route.fulfill({contentType:'text/javascript',body:fs.readFileSync(path.join(process.env.FZ_ROTATION_BASELINE_WEB,name),'utf8')}));
  }};
  await baselineRoutes(context);
  const results=[],clients=Number(process.env.FZ_ROTATION_NOTIFICATION_CLIENTS||1),independent=process.env.FZ_ROTATION_NOTIFICATION_INDEPENDENT==='1';
  for(let sample=0;sample<Number(process.env.FZ_ROTATION_NOTIFICATION_SAMPLES||5);sample++){
    assert((await context.request.post(base+'/__fixture/prepare-batch')).ok());
    const errors=[],clientContexts=[],streamRequests=[];
    const pages=await Promise.all(Array.from({length:clients},async(_,clientIndex)=>{
      let target=context;
      if(independent){
        target=await browser.newContext({viewport:{width:390,height:844}});clientContexts.push(target);
        const employee_no=clientIndex===0?'9710000':`9721${String(clientIndex).padStart(4,'0')}`;
        assert((await target.request.post(base+'/api/login',{data:{employee_no,password:'formal-fixture-2026'}})).ok());
        await target.request.post(base+'/api/changelog/announcement/read',{data:{version:health.version}});
        await baselineRoutes(target);
      }
      const page=await target.newPage(),responses=[];page.on('pageerror',e=>errors.push(e.message));
      page.on('request',r=>{if(new URL(r.url()).pathname==='/api/rotation-board/stream')streamRequests.push(clientIndex);});
      page.on('response',r=>{if(r.url().includes('/api/'))responses.push([new URL(r.url()).pathname,r.status()]);});
      page.on('requestfailed',r=>responses.push([new URL(r.url()).pathname,r.failure()?.errorText]));
      const initial=page.waitForResponse(r=>new URL(r.url()).pathname==='/api/rotation-board/me'&&r.status()===200);
      await page.goto(base+'/?view=actionCenter');
      try{await initial;}catch(error){console.error('Client initialization',clientIndex,responses,await page.locator('body').innerText());throw error;}
      await page.locator('.rt-personal-identity').waitFor();return page;
    }));
    const page=pages[0];
    await pause(250);
    if(!process.env.FZ_ROTATION_BASELINE_WEB&&!independent)assert.equal(streamRequests.length,1,'Same-browser tabs must share one long connection');
    const before=await context.request.get(base+'/api/action-center').then(r=>r.json());
    // Keep fixture work and transport in the end-to-end time, not just the client refresh.
    const started=performance.now();
    const committed=await context.request.post(base+'/__fixture/trigger-batch').then(async r=>{assert(r.ok(),await r.text());return r.json();});
    await Promise.all(pages.map(p=>p.waitForFunction(()=>/已自动排岗|批量上岗/.test(document.querySelector('[data-formal-rotation-todo]')?.textContent),{},{timeout:12000})));
    const cardMs=performance.now()-started;
    const after=await context.request.get(base+'/api/action-center').then(r=>r.json());
    if(!process.env.FZ_ROTATION_BASELINE_WEB){
      await page.waitForFunction(expected=>Number(document.querySelector('[data-action-center-todo-count]')?.textContent)===expected,after.total,{timeout:6000});
    }
    const pendingStarted=performance.now();
    assert((await context.request.post(base+'/__fixture/push-to-rest')).ok());
    await Promise.all(pages.map(p=>p.locator('[data-rotation-task=arrive]').waitFor({timeout:12000})));
    const pending=await context.request.get(base+'/api/action-center').then(r=>r.json());
    assert(pending.total>after.total,'The actionable rest confirmation must increase the todo count');
    if(!process.env.FZ_ROTATION_BASELINE_WEB)await Promise.all(pages.map(p=>p.waitForFunction(expected=>
      Number(document.querySelector('[data-action-center-todo-count]')?.textContent)===expected,pending.total,{timeout:6000})));
    const displayed=Number(await page.locator('[data-action-center-todo-count]').textContent());
    results.push({card_ms:cardMs,server_commit_ms:committed.commit_ms,
      before_total:before.total,batch_total:after.total,after_total:pending.total,
      badge_ms:displayed===pending.total?performance.now()-pendingStarted:null,displayed_total:displayed});
    assert.deepEqual(errors,[]);await Promise.all(pages.map(p=>p.close()));
    await Promise.all(clientContexts.map(c=>c.close()));
  }
  const output=process.env.FZ_ROTATION_NOTIFICATION_OUTPUT;
  if(output)fs.writeFileSync(output,JSON.stringify(results,null,2));
  console.log(JSON.stringify({baseline:!!process.env.FZ_ROTATION_BASELINE_WEB,clients,independent,samples:results},null,2));
  await context.close();
}finally{
  if(browser)await browser.close();
  if(server){server.kill();await Promise.race([new Promise(r=>server.once('exit',r)),pause(3000)]);}
}})().catch(e=>{console.error(e,log);process.exitCode=1;});

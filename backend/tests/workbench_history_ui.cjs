'use strict';
// Real HTTP and browser history with a new test database, no response interception.
const assert = require('node:assert/strict');
const path = require('node:path');
const net = require('node:net');
const {spawn} = require('node:child_process');
const {once} = require('node:events');
const {setTimeout:delay} = require('node:timers/promises');
const {chromium,webkit,firefox} = require('./support/browser-runtime.cjs');

async function check(base, engine, width){
  const browser=await engine.launch({headless:true,...(engine===chromium?{channel:'msedge'}:{})});
  try{
    const phone=width<761;
    const ctx=await browser.newContext({viewport:{width,height:844},hasTouch:phone,reducedMotion:'reduce'});
    const p=await ctx.newPage(),errors=[],writes=[],reads=[];
    p.setDefaultTimeout(7000);
    p.on('pageerror',e=>errors.push(e.message));
    p.on('response',r=>{
      const route=new URL(r.url()).pathname;
      if(r.status()>=500)errors.push(route+' '+r.status());
      if(!route.startsWith('/api/'))return;
      if(r.request().method()==='GET')reads.push(route);
      else if(!['/api/login','/api/changelog/announcement/read','/api/logout'].includes(route))writes.push(route);
    });
    const el=selector=>p.locator(selector).first();
    const ready=async(tab,selector)=>{
      await el('#app[data-view="'+tab+'"] '+selector).waitFor().catch(async error=>{
        console.error(engine.name(),p.url(),await el('#app').getAttribute('data-view'),errors,(await el('#app').innerText()).slice(0,180));
        throw error;
      });
      assert.equal(new URL(p.url()).searchParams.get('view'),tab);
    };
    async function choose(id){
      const button=el((phone?'.tabs-mobile':'.tabs-desktop')+' [data-tab="'+id+'"]');
      if(await button.isVisible())return button.click();
      await el('[data-open-more]').click();
      await el('.mobile-more-drawer [data-tab="'+id+'"]').click();
    }
    await p.goto(base+'/login');
    await el('[name=employee_no]').fill('GSMTEST01');
    await el('[name=password]').fill('1234');
    const release=p.waitForResponse(r=>new URL(r.url()).pathname==='/api/changelog/announcement');
    await el('#loginForm [type=submit]').click();
    const notice=await (await release).json();
    if(!notice.read&&notice.release?.items?.length)await el('[data-announcement-close]').click();
    await el('#refreshActionCenter').waitFor();
    await choose('activities');await ready('activities','.activity-toolbar');
    const length=await p.evaluate(()=>history.length);
    await choose('activities');await ready('activities','.activity-toolbar');
    assert.equal(await p.evaluate(()=>history.length),length);
    await choose('learningShares');await ready('learningShares','.learning-search');
    const count=reads.filter(r=>r==='/api/activities').length;
    await p.goBack();await ready('activities','.activity-toolbar');
    assert.equal(reads.filter(r=>r==='/api/activities').length,count+1);
    await p.goForward();await ready('learningShares','.learning-search');
    await p.reload();await ready('learningShares','.learning-search');
    await p.goBack();await ready('activities','.activity-toolbar');
    await p.goBack();await el('#refreshActionCenter').waitFor();
    assert.equal(new URL(p.url()).pathname,'/');

    // Both panels above the mobile shortcuts load after the workbench shell.
    await p.locator('[data-workbench-month]').filter({hasText:/\d{4}-\d{2}/}).waitFor();
    await el('[data-formal-rotation-todo][data-rotation-circle]').waitFor({state:'attached'});
    await el('[data-workbench-tab=register]').click();await ready('register','#recognitionForm');
    const field=el('#recognitionForm [name=content]');
    await field.fill('未保存的登记内容');
    await p.goBack();await el('[data-modal-cancel]').click();await p.waitForURL('**/?view=register');
    assert.equal(await field.inputValue(),'未保存的登记内容');
    await p.goBack();await el('[data-modal-confirm]').click();
    await el('#refreshActionCenter').waitFor();
    await p.goForward();await ready('register','#recognitionForm');
    assert.equal(await field.inputValue(),'');
    await choose('activities');await ready('activities','.activity-toolbar');
    await p.reload();await ready('activities','.activity-toolbar');
    await p.goBack();await ready('register','#recognitionForm');
    await field.fill('取消前进');
    await p.goForward();await el('[data-modal-cancel]').click();await p.waitForURL('**/?view=register');
    assert.equal(await field.inputValue(),'取消前进');
    await p.goForward();await el('[data-modal-confirm]').click();await ready('activities','.activity-toolbar');
    if(phone){
      await el('[data-open-more]').click();
      await p.goBack();
      await p.waitForURL('**/?view=activities');
      await el('.mobile-more-drawer').waitFor({state:'hidden'});
      assert.equal(await el('#app').evaluate(e=>e.inert),false);
    }
    await p.goBack();await ready('register','#recognitionForm');
    await choose('entries');await ready('entries','#entryResults .entry-records');
    assert.equal(await p.goForward(),null);
    await p.goto(base+'/?view=register');
    await ready('register','#recognitionForm');
    await choose('activities');await p.reload();await ready('activities','.activity-toolbar');
    await p.goto(base+'/?view=operations');
    await el('#refreshActionCenter').waitFor();
    assert.equal(await p.locator('[data-tab=operations]').count(),0);
    assert(!reads.includes('/api/admin/operations-health'));
    assert.deepEqual(writes,[]);
    assert.deepEqual(errors,[]);
    console.log(engine.name(),width,'menu, shortcut, back/forward, reload, draft guard, permission fallback passed');
  }finally{await browser.close()}
}

(async()=>{
  const socket=net.createServer();
  socket.listen(0,'127.0.0.1');await once(socket,'listening');
  const port=socket.address().port;
  await new Promise(resolve=>socket.close(resolve));
  const base='http://127.0.0.1:'+port,backend=path.resolve(__dirname,'..');
  const server=spawn(path.join(backend,'.venv/Scripts/python.exe'),[path.join(__dirname,'recognition_photo_fixture.py'),String(port)],{
    cwd:backend,windowsHide:true,env:{...process.env,RECOGNITION_ENVIRONMENT:'test',PYTHONUTF8:'1'}
  });
  let log='';
  server.stderr.on('data',d=>log+=d);
  try{
    let ok=false;
    for(let i=0;i<100&&server.exitCode===null;i++){
      try{const r=await fetch(base+'/health');if(r.ok&&(await r.json()).environment==='test'){ok=true;break}}catch{}
      await delay(250);
    }
    assert(ok,log);
    for(const [engine,width] of [[chromium,1366],[webkit,390],[firefox,390]]){
      if(!process.env.HISTORY_ENGINE||process.env.HISTORY_ENGINE===engine.name())await check(base,engine,width);
    }
  }finally{
    if(server.exitCode===null){const closed=once(server,'close');server.kill();await closed}
  }
})().catch(error=>{console.error(error);process.exitCode=1});

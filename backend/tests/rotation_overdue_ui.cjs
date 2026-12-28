'use strict';
const {resetAndPublish}=require('./support/rotation-daily-fixture.cjs');
const assert=require('node:assert/strict'),fs=require('node:fs'),os=require('node:os'),path=require('node:path'),net=require('node:net');
const {spawn}=require('node:child_process');const {chromium,webkit,firefox}=require('./support/browser-runtime.cjs');
const root=path.resolve(__dirname,'../..'),work=fs.mkdtempSync(path.join(os.tmpdir(),'rotation-overdue-'));
const report=path.join(root,'.handover_review/rotation-overdue');fs.mkdirSync(report,{recursive:true});
let server,browser,log='';const sleep=ms=>new Promise(r=>setTimeout(r,ms));
async function ok(response){assert(response.ok(),await response.text());return response.json();}
async function main(){try{
  const socket=net.createServer();await new Promise(r=>socket.listen(0,'127.0.0.1',r));const port=socket.address().port;await new Promise(r=>socket.close(r));
  server=spawn(path.join(root,'backend/.venv/Scripts/python.exe'),[path.join(__dirname,'rotation_daily_fixture.py'),work,String(port)],{cwd:path.join(root,'backend'),windowsHide:true,env:{...process.env,ROTATION_FORECAST_FIXTURE:'1',PYTHONUTF8:'1'}});
  server.stdout.on('data',d=>log+=d);server.stderr.on('data',d=>log+=d);
  const base='http://127.0.0.1:'+port;let ready=false;
  for(let i=0;i<120;i++){try{if((await fetch(base+'/health')).ok){ready=true;break;}}catch{}if(server.exitCode!==null)break;await sleep(250);}assert(ready,log);
  for(const engine of (process.env.ROTATION_OVERDUE_ENGINES||'edge,webkit,firefox').split(',')){
    browser=await(engine==='webkit'?webkit:engine==='firefox'?firefox:chromium).launch(engine==='edge'?{channel:'msedge',headless:true}:{headless:true});
    const context=await browser.newContext({viewport:{width:1280,height:900}}),request=context.request;
    await ok(await request.post(base+'/api/login',{data:{employee_no:'GSMTEST01',password:'daily-fixture-2026'}}));
    const clock=async data=>ok(await request.post(base+'/__fixture/rotation-clock',{data}));
    await clock({action:'set',date:'2026-10-04',time:'07:15'});
    await resetAndPublish(request,base,'2026-10-04',ok);
    const board=async()=>(await ok(await request.get(base+'/api/rotation-board/board'))).day;
    const post=async data=>ok(await request.post(base+'/api/rotation-board/act',{data}));
    let day=await board();const ids=day.persons.filter(p=>p.state==='onpost').slice(0,3).map(p=>p.pid);assert.equal(ids.length,3);
    const rest=async(pid,remaining=0)=>{await post({action:'pool',pid,pool:'rest'});await post({action:'break_time',pid,remaining});};
    await rest(ids[0]);await clock({action:'jump',minutes:10/60});await rest(ids[1]);await clock({action:'jump',minutes:34/60});await rest(ids[2],11);
    const page=await context.newPage(),errors=[];page.on('pageerror',e=>errors.push(e.message));await page.goto(base+'/rotation-board');
    const elapsed=pid=>page.locator('[data-f-person="'+pid+'"]').locator('..').locator('.rt-forecast-overdue');
    await elapsed(ids[0]).waitFor();assert.equal(await elapsed(ids[0]).innerText(),'超时0分44秒');assert.equal(await elapsed(ids[1]).innerText(),'超时0分34秒');
    assert.match(await elapsed(ids[0]).getAttribute('title'),/满1分钟进入异常池/);
    assert.equal(await elapsed(ids[2]).count(),0);
    await page.waitForFunction(pid=>{const el=document.querySelector('[data-f-person="'+pid+'"]')?.parentElement.querySelector('.rt-forecast-overdue');return el?.isConnected&&getComputedStyle(el).color==='rgb(180, 35, 24)';},ids[0]);
    await sleep(1100);assert.equal(await elapsed(ids[0]).innerText(),'超时0分44秒','paused clock must freeze the display');
    for(const width of [320,390,1280]){
      await page.setViewportSize({width,height:900});assert(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth+1));
      assert(await elapsed(ids[0]).evaluate(el=>el.scrollWidth<=el.clientWidth+1));
      await page.locator('[data-f-pool=rest]').evaluate(el=>el.scrollIntoView({block:'nearest'}));
      await page.screenshot({path:path.join(report,engine+'-'+width+'.png'),animations:'disabled'});
    }
    // A paused-closure allowance must come from the adjusted deadline rather
    // than counting all wall time since the original break ended.
    assert.match(await page.evaluate(()=>forecastOverdue({canDepart:true,state:'rest',readyAt:600,task:{deadlineAt:631,timeoutWindowMinutes:1}},630.5)),/超时0分30秒/);
    const exceptionBadges=await page.evaluate(()=>{
      const person={state:'exception',readyAt:600,exception:{deadlineAt:601,timeoutWindowMinutes:1}};
      return [forecastOverdue(person,601),forecastOverdue(person,780)];
    });
    assert.match(exceptionBadges[0],/已超时/);assert.equal(exceptionBadges[1],exceptionBadges[0]);
    await clock({action:'jump',minutes:16/60});await page.evaluate(()=>RT.load());
    assert.equal((await board()).persons.find(p=>p.pid===ids[0]).state,'exception');assert.equal(await elapsed(ids[0]).innerText(),'已超时');
    await page.locator('[data-f-pool=exception] [data-f-person="'+ids[0]+'"]').locator('../..').getByText(/07:16:00进异常池/).waitFor();
    assert.equal(await page.locator('[data-f-board="'+ids[0]+'"]').count(),0);
    await post({action:'break_time',pid:ids[1],remaining:5});await page.evaluate(()=>RT.load());assert.equal(await elapsed(ids[1]).count(),0);
    // Keep the assessment window open through midnight, then close during a live handoff.
    await post({action:'set_close',close:'00:30'});
    await post({action:'shift',pid:ids[2],start:'07:15',end:'01:30'});await clock({action:'set',date:'2026-10-04',time:'23:59'});
    await clock({action:'jump',minutes:0.5});await rest(ids[2]);
    await clock({action:'set',date:'2026-10-05',time:'00:00'});await clock({action:'jump',minutes:0.25});await page.evaluate(()=>RT.load());
    assert.equal(await elapsed(ids[2]).innerText(),'超时0分45秒');assert.equal(await page.evaluate(()=>RT.data.clock.date),'2026-10-04');
    await post({action:'set_close',close:'00:00'});
    await clock({action:'jump',minutes:2});await page.evaluate(()=>RT.load());
    const closing=(await board()).persons.find(p=>p.pid===ids[2]);
    assert(closing.canDepart);assert.equal(closing.task.deadlineAt,null);
    assert.equal(await elapsed(ids[2]).count(),0);
    assert.deepEqual(errors,[]);await context.close();await browser.close();browser=null;
    console.log(engine+': red elapsed minutes/seconds, paused display, one-minute exception, rest edit, adjusted deadline, midnight and 320/390/1280px PASS');
  }
}finally{if(browser)await browser.close();if(server&&server.exitCode===null){server.kill();await new Promise(r=>server.once('exit',r));}fs.writeFileSync(path.join(report,'server.log'),log);}}
main().catch(error=>{console.error(error);console.error(log.slice(-3000));process.exitCode=1;});

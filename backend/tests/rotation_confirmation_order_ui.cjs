'use strict';
const {checkDepartureClicks}=require('./support/rotation-departure-clicks.cjs');
const {checkReceiptRecovery}=require('./support/rotation-receipt-recovery.cjs');
const {resetAndPublish}=require('./support/rotation-daily-fixture.cjs');
const assert=require('node:assert/strict'),fs=require('node:fs'),os=require('node:os'),path=require('node:path'),net=require('node:net');
const {spawn}=require('node:child_process');
const {chromium,webkit,firefox}=require('./support/browser-runtime.cjs');
const root=path.resolve(__dirname,'../..'),work=fs.mkdtempSync(path.join(os.tmpdir(),'rotation-confirm-order-'));
const report=path.join(root,'.handover_review/rotation-confirm-order');fs.mkdirSync(report,{recursive:true});
let server,browser,log='';
const sleep=ms=>new Promise(r=>setTimeout(r,ms));
async function ok(response){assert(response.ok(),await response.text());return response.json();}
async function main(){try{
  const socket=net.createServer();await new Promise(r=>socket.listen(0,'127.0.0.1',r));const port=socket.address().port;await new Promise(r=>socket.close(r));
  server=spawn(path.join(root,'backend/.venv/Scripts/python.exe'),[path.join(__dirname,'rotation_daily_fixture.py'),work,String(port)],{cwd:path.join(root,'backend'),windowsHide:true,env:{...process.env,ROTATION_FORECAST_FIXTURE:'1',PYTHONUTF8:'1'}});
  server.stdout.on('data',d=>log+=d);server.stderr.on('data',d=>log+=d);
  const base='http://127.0.0.1:'+port;
  let ready=false;for(let i=0;i<120;i++){try{if((await fetch(base+'/health')).ok){ready=true;break;}}catch{}if(server.exitCode!==null)break;await sleep(250);}assert(ready,log);
  for(const engine of (process.env.ROTATION_CONFIRMATION_ORDER_ENGINES||'edge,webkit,firefox').split(',')){
    browser=await(engine==='webkit'?webkit:engine==='firefox'?firefox:chromium).launch(engine==='edge'?{channel:'msedge',headless:true}:{headless:true});
    const context=await browser.newContext({viewport:{width:1280,height:900}}),request=context.request;
    await ok(await request.post(base+'/api/login',{data:{employee_no:'GSMTEST01',password:'daily-fixture-2026'}}));
    await ok(await request.post(base+'/__fixture/rotation-clock',{data:{action:'set',date:'2026-10-04',time:'07:15'}}));
    await resetAndPublish(request,base,'2026-10-04',ok);
    await ok(await request.post(base+'/__fixture/rotation-clock',{data:{action:'set',date:'2026-10-04',time:'07:30'}}));
    const post=async data=>ok(await request.post(base+'/api/rotation-board/act',{data}));
    const board=async()=>(await ok(await request.get(base+'/api/rotation-board/board'))).day;
    for(let i=0;i<2;i++){
      const name='顺序验证'+i;
      await post({action:'add_person',temporary:true,name,start:'07:15',end:'20:00'});
      const pid=(await board()).persons.find(p=>p.name===name).pid;
      await post({action:'pool',pid,pool:'rest'});await post({action:'break_time',pid,remaining:0});
    }
    await post({action:'sort_time',line:'A',time:'07:15:00'});await post({action:'sort_time',line:'B',time:'07:16:00'});
    let day=await board();
    const ordered=day.persons.filter(p=>p.canDepart&&p.assign?.kind==='push').sort((a,b)=>a.readyAt-b.readyAt||(a.forecastOrder<b.forecastOrder?-1:a.forecastOrder>b.forecastOrder?1:0));
    const first=ordered[0];
    const later=day.persons.find(p=>p.canDepart&&p.assign?.line==='B');
    assert(first&&later,'Both independent forecast lines must exist');
    let page=await context.newPage();const errors=[];page.on('pageerror',e=>errors.push(e.message));
    await page.goto(base+'/rotation-board');
    const options={statePath:'/api/rotation-board/board',actionPath:'/api/rotation-board/act',later,first};
    const mode=process.env.ROTATION_RECEIPT_RECOVERY;
    let receipts;
    if(mode){
      assert(['reopen','retry401'].includes(mode));
      const delivery=await browser.newContext({storageState:await context.storageState()});
      try{
        const recovered=await checkReceiptRecovery(page,{...options,mode,login:'GSMTEST01',password:'daily-fixture-2026',
          deliver:body=>delivery.request.post(base+options.actionPath,{data:body}).then(ok)});
        page=recovered.page;receipts=recovered.results;
      }finally{await delivery.close();}
    }else receipts=await checkDepartureClicks(page,options);
    await page.screenshot({path:path.join(report,'confirm-'+engine+'.png')});
    day=await board();
    for(const p of [later,first]){
      const receipt=receipts.get(p.pid);
      assert.equal(day.lines.find(l=>l.id===receipt.line).posts.find(post=>post.occ===p.pid).name,receipt.post);
    }
    assert.equal(receipts.get(later.pid).line,'A');
    assert.equal(receipts.get(first.pid).line,'B');
    const retry=await post({action:'depart',pid:later.pid,confirmation_token:later.confirmationTokens.depart,expected_line:'A'});
    assert(retry.duplicate);
    assert.deepEqual(errors,[]);await context.close();await browser.close();browser=null;
    console.log(engine+': later person confirms first -> actual oldest header, single-click reroute, refresh and duplicate protection PASS');
  }
}finally{if(browser)await browser.close();if(server&&server.exitCode===null){server.kill();await new Promise(r=>server.once('exit',r));}fs.writeFileSync(path.join(report,'confirmation-ui-server.log'),log);}}
main().catch(error=>{console.error(error);console.error(log.slice(-3000));process.exitCode=1;});

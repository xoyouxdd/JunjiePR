'use strict';
// Real private API and independent manager/screen sessions; never connects to 8011.
const assert=require('node:assert/strict'),fs=require('node:fs'),path=require('node:path'),os=require('node:os'),net=require('node:net');
const {spawn}=require('node:child_process'),{chromium}=require('./support/browser-runtime.cjs');
const root=path.resolve(__dirname,'../..'),work=fs.mkdtempSync(path.join(os.tmpdir(),'rotation-cross-boards-'));
const sleep=ms=>new Promise(resolve=>setTimeout(resolve,ms));
const results={};let server,browser,log='';
async function ok(response){response=await response;assert(response.ok(),response.status()+': '+await response.text());return response.json();}
(async()=>{try{
  const socket=net.createServer();await new Promise(resolve=>socket.listen(0,'127.0.0.1',resolve));
  const port=socket.address().port;await new Promise(resolve=>socket.close(resolve));
  server=spawn(path.join(root,'backend/.venv/Scripts/python.exe'),[path.join(__dirname,'rotation_daily_fixture.py'),work,String(port)],
    {cwd:path.join(root,'backend'),windowsHide:true,env:{...process.env,PYTHONUTF8:'1'}});
  server.stdout.on('data',data=>log+=data);server.stderr.on('data',data=>log+=data);
  const base='http://127.0.0.1:'+port;
  for(let i=0;;i++){try{if((await fetch(base+'/health')).ok)break;}catch{}assert(i<110&&server.exitCode===null,log);await sleep(300);}
  browser=await chromium.launch({channel:'msedge',headless:true});
  const a=await browser.newContext({viewport:{width:390,height:844}}),b=await browser.newContext({viewport:{width:1440,height:1000}});
  const s=await browser.newContext({viewport:{width:1920,height:1080}});
  for(const context of[a,b])await ok(context.request.post(base+'/api/login',{data:{employee_no:'GSMTEST01',password:'daily-fixture-2026'}}));
  await ok(s.request.post(base+'/api/login',{data:{employee_no:'6666666',password:'1243'}}));
  const pa=await a.newPage(),pb=await b.newPage(),ps=await s.newPage(),errors=[];
  for(const page of[pa,pb,ps])page.on('pageerror',error=>errors.push(error.message));
  const dailyUrl=base+'/api/rotation-board/daily/2026-10-06';
  for(const page of[pa,pb]){
    await page.goto(base+'/rotation-board');await page.locator('[data-tab=draft]').click();
    await page.locator('[data-daily-date]').selectOption('2026-10-06');
    await page.waitForFunction(()=>daily.data?.date==='2026-10-06'&&!daily.loading&&!daily.busy);
    await page.locator('[data-daily-person="A#0"]').waitFor();
  }
  const swap=()=>pb.evaluate(()=>dailySend({action:'draft_swap_people',source:'A#0',target:'B#0'}));
  const waitRevision=(page,revision)=>page.waitForFunction(revision=>daily.data?.revision===revision&&!daily.loading,revision);
  let before=await ok(b.request.get(dailyUrl));
  await swap();let fresh=await ok(b.request.get(dailyUrl));
  assert(fresh.revision>before.revision);await waitRevision(pa,fresh.revision);
  assert.deepEqual(await pa.evaluate(()=>daily.data.draft.plan),fresh.draft.plan);
  results.futureAutoSync=true;

  // Version signals must not destroy the active input or pending drag selection.
  await pa.locator('#draftClose').evaluate(element=>{for(let parent=element.parentElement;parent;parent=parent.parentElement)if(parent.tagName==='DETAILS')parent.open=true;});
  await pa.locator('#draftClose').focus();
  await pa.evaluate(()=>window.editProbe=document.querySelector('#draftClose'));
  assert(await pa.evaluate(()=>document.activeElement===editProbe));
  before=fresh;await swap();fresh=await ok(b.request.get(dailyUrl));
  await pa.waitForFunction(version=>RT.data.version>=version,await pb.evaluate(()=>RT.data.version));
  await pa.evaluate(()=>RT.load());
  assert.equal(await pa.evaluate(()=>daily.data.revision),before.revision);
  assert(await pa.evaluate(()=>editProbe.isConnected&&document.activeElement===editProbe));
  await pa.evaluate(()=>document.activeElement.blur());await pa.evaluate(()=>RT.load());await waitRevision(pa,fresh.revision);
  await pa.evaluate(()=>dailyChoose('A#0','people'));
  before=fresh;await swap();fresh=await ok(b.request.get(dailyUrl));await pa.evaluate(()=>RT.load());
  assert.equal(await pa.evaluate(()=>daily.source),'A#0');
  assert.equal(await pa.evaluate(()=>daily.data.revision),before.revision);
  await pa.evaluate(()=>{daily.source=null;});await pa.evaluate(()=>RT.load());await waitRevision(pa,fresh.revision);
  results.editAndSelectionProtected=true;

  await pa.route(dailyUrl,route=>route.fulfill({status:503,contentType:'application/json',body:JSON.stringify({detail:'隔离读取失败'})}),{times:1});
  await swap();fresh=await ok(b.request.get(dailyUrl));
  await pa.waitForFunction(()=>!!daily.error&&!daily.loading);
  assert(await pa.locator('[data-daily-person="A#0"]').isVisible());
  assert(await pa.locator('[data-daily-person="A#0"]').isDisabled());
  await pa.locator('[data-daily-reload]').click();await waitRevision(pa,fresh.revision);
  assert.equal(await pa.evaluate(()=>daily.error),'');results.failedReadRecovered=true;

  await ps.goto(base+'/rotation/screen');await ps.waitForFunction(()=>!!RT.data);
  const clock=data=>ok(b.request.post(base+'/__fixture/rotation-clock',{data}));
  await clock({action:'set',date:'2026-10-06',time:'03:30'});
  for(const page of[pa,pb])await page.waitForFunction(()=>daily.data?.prestart_live&&!daily.loading&&RT.data.clock.date==='2026-10-06');
  await ps.waitForFunction(()=>RT.data?.day?.date==='2026-10-06');
  before=await ok(b.request.get(dailyUrl));
  const assigned=new Set([...Object.values(before.draft.plan.crew),...Object.values(before.draft.plan.seven)]);
  const person=Object.values(before.draft.persons).find(person=>person.role==='rotation'&&!assigned.has(person.pid)&&person.start===435);
  assert(person);const pid=person.pid;
  const staleBody={action:'draft_person',pid,revision:before.revision,plan_revision:before.plan_revision};
  await ok(b.request.post(dailyUrl,{data:{...staleBody,operation:'away'}}));
  const changed=await ok(b.request.get(dailyUrl));assert.notEqual(changed.plan_revision,before.plan_revision);
  const stale=await a.request.post(dailyUrl,{data:{...staleBody,operation:'back'}});
  assert.equal(stale.status(),409);assert.deepEqual((await ok(b.request.get(dailyUrl))).draft,changed.draft);
  results.stalePoolEditRejected=true;

  await ok(b.request.post(dailyUrl,{data:{action:'draft_person',pid,operation:'sick',revision:changed.revision,plan_revision:changed.plan_revision}}));
  const sick=await ok(b.request.get(dailyUrl));await pb.evaluate(()=>RT.load());await waitRevision(pb,sick.revision);
  // Once today's plan is enabled, its daily tab is a mirror; place from the board.
  await pb.locator('[data-tab=board]').click();
  await pb.evaluate(pid=>forecastPlace(pid,'A',0),pid);
  assert.match(await pb.locator('#rtModal').innerText(),/安排到岗后恢复轮岗。/);
  await pb.getByRole('button',{name:'确认调整',exact:true}).click();
  await pb.waitForFunction(()=>!RT.submitting&&!RT.modalOpen);
  fresh=await ok(b.request.get(dailyUrl));assert.equal(fresh.draft.persons[pid].initialPool,undefined);
  await pb.locator('[data-tab=draft]').click();await waitRevision(pb,fresh.revision);
  await waitRevision(pa,fresh.revision);
  const normalized=day=>day.lines.map(line=>({id:line.id,sortAt:line.sortAt,posts:line.posts.map(post=>({name:post.name,occ:post.occ,open:post.open}))}));
  let board=await ok(b.request.get(base+'/api/rotation-board/board'));
  await ps.waitForFunction(version=>RT.data.version>=version,board.version);
  assert.deepEqual(normalized(await ps.evaluate(()=>RT.data.day)),normalized(board.day));
  assert.deepEqual(normalized(await pa.evaluate(()=>daily.data.day)),normalized(board.day));
  assert(board.day.lines.every(line=>line.sortAt===0));results.prestartViewsConsistent=true;

  await clock({action:'set',date:'2026-10-06',time:'07:15'});
  for(const page of[pa,pb])await page.waitForFunction(()=>daily.data?.frozen&&!daily.loading);
  const frozen=await pa.evaluate(()=>daily.data.day);
  board=await ok(b.request.get(base+'/api/rotation-board/board'));
  assert.equal(board.day.persons.find(person=>person.pid===pid).state,'onpost');
  assert.equal(board.day.lines.find(line=>line.id==='A').posts[0].occ,pid);
  results.sicknessClearedAtOpening=true;
  await ok(b.request.post(base+'/api/rotation-board/act',{data:{action:'pool',pid,pool:'rest'}}));
  await ps.waitForFunction(pid=>RT.data.day.persons.find(person=>person.pid===pid)?.state==='rest',pid);
  assert.deepEqual((await ok(a.request.get(dailyUrl))).day,frozen);results.openingSnapshotPreserved=true;
  await ok(b.request.post(base+'/api/rotation-board/act',{data:{action:'break_time',pid,remaining:0}}));
  board=await ok(b.request.get(base+'/api/rotation-board/board'));
  const ready=board.day.persons.find(person=>person.pid===pid),task=ready.task;assert(ready.canDepart);
  const body={action:'depart',pid,confirmation_token:ready.confirmationTokens.depart,accept_latest_route:true,expected_line:task.line,
    expected_push7:task.push7Route??null,expected_opening:task.openingRoute??null,expected_kind:task.kind,expected_route:task.routeSignature};
  const confirmations=await Promise.all([ok(b.request.post(base+'/api/rotation-board/act',{data:body})),ok(s.request.post(base+'/api/rotation-screen/act',{data:body}))]);
  assert.equal(confirmations.filter(result=>result.duplicate).length,1);
  assert.deepEqual(confirmations[0].result,confirmations[1].result);
  assert(confirmations[0].result.task.routes.length);
  board=await ok(b.request.get(base+'/api/rotation-board/board'));
  assert.equal(board.day.lines.flatMap(line=>line.posts).filter(post=>post.occ===pid).length,1);
  await ps.waitForFunction(pid=>RT.data.day.persons.find(person=>person.pid===pid)?.state==='onpost',pid);
  results.concurrentConfirmationExecutedOnce=true;
  assert.deepEqual(errors,[]);results.pageErrors=errors;
  if(process.env.ROTATION_CROSS_BOARD_REPORT)fs.writeFileSync(process.env.ROTATION_CROSS_BOARD_REPORT,JSON.stringify(results,null,2));
  console.log(JSON.stringify(results));
}catch(error){console.error(log.slice(-5000));throw error;}
finally{await browser?.close();if(server){server.kill();await Promise.race([new Promise(resolve=>server.once('exit',resolve)),sleep(5000)]);}}
})().catch(error=>{console.error(error);process.exitCode=1;});

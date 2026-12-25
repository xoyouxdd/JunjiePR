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
  await pa.locator('.rt-daily-settings > summary').click();
  await pa.locator('#draftClose').focus();
  await pa.evaluate(()=>window.editProbe=document.querySelector('#draftClose'));
  assert(await pa.evaluate(()=>document.activeElement===editProbe));
  before=fresh;await swap();fresh=await ok(b.request.get(dailyUrl));
  await pa.waitForFunction(version=>RT.data.version>=version,await pb.evaluate(()=>RT.data.version));
  await pa.evaluate(()=>RT.load());
  assert.equal(await pa.evaluate(()=>daily.data.revision),before.revision);
  assert(await pa.evaluate(()=>editProbe.isConnected&&document.activeElement===editProbe));
  await pa.evaluate(()=>document.activeElement.blur());await pa.evaluate(()=>RT.load());await waitRevision(pa,fresh.revision);
  await pa.locator('[data-daily-person="A#0"]').click();
  await pa.locator('[data-daily-exchange]').click();
  await pa.locator('#rtModal [name=group]').selectOption({label:'线路 B'});
  await pa.locator('#rtModal [name=target]').selectOption('B#0');
  before=fresh;await swap();fresh=await ok(b.request.get(dailyUrl));await pa.evaluate(()=>RT.load());
  assert.equal(await pa.locator('#rtModal [name=target]').inputValue(),'B#0');
  assert.equal(await pa.evaluate(()=>daily.data.revision),before.revision);
  await pa.locator('#rtModal [data-close]').click();await pa.evaluate(()=>RT.load());await waitRevision(pa,fresh.revision);
  results.editAndSelectionProtected=true;

  await pa.route(dailyUrl,route=>route.fulfill({status:503,contentType:'application/json',body:JSON.stringify({detail:'隔离读取失败'})}),{times:1});
  await swap();fresh=await ok(b.request.get(dailyUrl));
  await pa.waitForFunction(()=>daily.retryAt>Date.now());
  assert(await pa.locator('[data-daily-person="A#0"]').isEnabled());
  await waitRevision(pa,fresh.revision);
  // Explicit reload failures still protect the stale form until refreshed.
  await pa.route(dailyUrl,route=>route.fulfill({status:503,json:{detail:'隔离读取失败'}}),{times:1});
  await pa.locator('[data-daily-reload]').click();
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
  await pb.evaluate(pid=>forecastPerson(personOf(pid)),pid);
  await pb.locator('[data-f-operation=plan_back]').waitFor();
  assert.equal(await pb.locator('[data-f-operation=sick],[data-f-operation=away]').count(),0);
  await pb.locator('[data-f-operation=pool]').click();
  assert.equal(await pb.locator('#rtModal [name=pool]').inputValue(),'rest');
  await pb.locator('#rtModal [data-close]').click();
  await pb.evaluate(pid=>forecastPlace(pid,'A',0),pid);
  assert.match(await pb.locator('#rtModal').innerText(),/安排到岗后恢复轮岗。/);
  await pb.getByRole('button',{name:'确认交换',exact:true}).click();
  await pb.waitForFunction(()=>!RT.submitting&&!RT.modalOpen);
  fresh=await ok(b.request.get(dailyUrl));assert.equal(fresh.draft.persons[pid].initialPool,undefined);
  const seated=pb.locator('[data-f-slot="A#0"] [data-f-person]');
  const actUrl=base+'/api/rotation-board/act';
  const originalEnd=await pb.evaluate(pid=>hm(personOf(pid).end),pid);
  await seated.click();
  await pb.locator('[data-f-operation=shift]').click();
  await pb.locator('#rtModal [name=end]').fill('17:10');
  const snapshot=await pb.evaluate(()=>RT.data.day.forecastSnapshot);
  await ok(a.request.post(actUrl,{data:{action:'shift',pid,start:'07:15',end:'17:25',expected_snapshot:snapshot}}));
  const [conflict]=await Promise.all([pb.waitForResponse(r=>r.url()===actUrl&&r.request().method()==='POST'),
    pb.locator('#rtModal [type=submit]').click()]);
  assert.equal(conflict.status(),409);
  await pb.waitForFunction(()=>!RT.modalOpen&&!RT.loading);
  assert.equal((await ok(b.request.get(dailyUrl))).draft.persons[pid].end,1045);
  await seated.click();
  await pb.locator('[data-f-operation=shift]').click();
  await pb.locator('#rtModal [name=end]').fill(originalEnd);
  const [corrected]=await Promise.all([pb.waitForResponse(r=>r.url()===actUrl&&r.request().method()==='POST'),
    pb.locator('#rtModal [type=submit]').click()]);
  assert.equal(corrected.status(),200);
  await pb.waitForFunction(()=>!RT.modalOpen&&!RT.loading);
  results.staleShiftRejected=true;
  const swapReserved=async()=>{
    const current=await ok(b.request.get(dailyUrl));
    await ok(a.request.post(dailyUrl,{data:{action:'draft_swap_people',source:'A#0',target:'B#0',plan_revision:current.plan_revision}}));
    await pb.evaluate(()=>RT.load());
  };
  await pb.evaluate(()=>{
    window.originalGesture=forecastDragSource(document.querySelector('[data-f-slot="A#0"] [data-f-drag]'));
    RT.dragging=true;
  });
  await swapReserved();
  assert.equal(await pb.evaluate(()=>{
    RT.dragging=false;
    forecastDropGesture(originalGesture,originalGesture.pid,document.querySelector('[data-f-pool=rest]'));
    return RT.modalOpen;
  }),false);
  assert.match(await pb.locator('#toast').innerText(),/重新拖拽/);
  assert.equal((await ok(b.request.get(dailyUrl))).draft.plan.crew['B#0'],pid);
  await swapReserved();
  for(const action of ['exchange','place']){
    await seated.click();
    await pb.locator('[data-f-operation=plan_role]').waitFor();
    await swapReserved();
    await pb.locator('[data-f-operation='+action+']').click();
    assert.equal(await pb.evaluate(()=>RT.modalOpen),false);
    assert.match(await pb.locator('#toast').innerText(),/重新选择/);
    assert.equal((await ok(b.request.get(dailyUrl))).draft.plan.crew['B#0'],pid);
    await swapReserved();
  }
  await seated.dragTo(pb.locator('[data-f-pool=unseat]'));
  await pb.getByRole('button',{name:'确认移除',exact:true}).waitFor();
  await pb.keyboard.press('Escape');
  await pb.waitForFunction(()=>!RT.modalOpen);
  results.stalePrestartSeatRejected=true;
  const planOpen=async time=>{
    const current=await ok(b.request.get(dailyUrl));
    await ok(b.request.post(dailyUrl,{data:{action:'draft_post',post:'A#0',change:'open',time,plan_revision:current.plan_revision}}));
    await pb.evaluate(()=>RT.load());
  };
  await planOpen('07:10');
  const postLabel=pb.locator('[data-f-post="A#0"]');
  await postLabel.click();
  await pb.locator('[data-f-plan-close]').click();
  await pb.locator('#rtModal [name=time]').fill('10:30:00');
  await pb.locator('#rtModal [type=submit]').click();
  await pb.waitForFunction(()=>!RT.modalOpen&&!RT.loading);
  const planned=(await ok(b.request.get(dailyUrl))).draft.lines[0].posts[0];
  assert.equal(planned.openAt,'07:10');assert.match(planned.closeAt,/^10:30/);
  assert.match(await pb.locator('[data-f-slot="A#0"]').innerText(),/07:10.*10:30.*撤/);
  for(const width of [390,1280]){
    await pb.setViewportSize({width,height:844});
    await pb.evaluate(()=>RT.render());
    assert(await pb.locator('[data-f-slot="A#0"] .rt-plan-time').evaluate(el=>el.scrollWidth<=el.clientWidth+1));
  }
  await postLabel.click();
  await pb.locator('[data-f-plan-close]').click();
  await planOpen('07:11');
  const [staleClose]=await Promise.all([pb.waitForResponse(r=>r.url()===actUrl&&r.request().method()==='POST'),
    pb.locator('#rtModal [type=submit]').click()]);
  assert.equal(staleClose.status(),409);
  await pb.waitForFunction(()=>!RT.modalOpen&&!RT.loading);
  assert.equal((await ok(b.request.get(dailyUrl))).draft.lines[0].posts[0].openAt,'07:11');
  results.staleCloseDismissed=true;
  await postLabel.click();
  await pb.locator('[data-f-rename-post]').click();
  await pb.locator('#rtModal [name=name]').fill('并发改名测试');
  await planOpen('07:12');
  const [staleRename]=await Promise.all([pb.waitForResponse(r=>r.url()===actUrl&&r.request().method()==='POST'),
    pb.locator('#rtModal [type=submit]').click()]);
  assert.equal(staleRename.status(),409);
  await pb.waitForFunction(()=>!RT.modalOpen&&!RT.loading);
  const preserved=(await ok(b.request.get(dailyUrl))).draft.lines[0].posts[0];
  assert.equal(preserved.openAt,'07:12');
  assert.equal(preserved.name,planned.name);
  results.staleRenameRejected=true;
  await postLabel.click();
  await pb.locator('[data-f-cancel-close]').click();
  await pb.getByRole('button',{name:'确认取消',exact:true}).click();
  await pb.waitForFunction(()=>!RT.modalOpen&&!RT.loading);
  await planOpen('');
  results.reservedPostSchedule=true;
  const desktop=pb.viewportSize();
  await pb.setViewportSize({width:390,height:844});
  await postLabel.click();
  await pb.locator('[data-f-plan-hold]').waitFor();
  await pb.locator('[data-f-create-post]').waitFor();
  await pb.locator('[data-f-open-person]').click();
  await pb.locator('[data-f-operation=plan_unseat]').click();
  await pb.getByRole('button',{name:'确认移除',exact:true}).click();
  await pb.waitForFunction(()=>!RT.modalOpen&&!RT.loading);
  const cleared=(await ok(b.request.get(dailyUrl))).draft.plan;
  assert(!cleared.seven['A#0']&&!cleared.crew['A#0']);
  await pb.setViewportSize(desktop);
  await pb.evaluate(()=>RT.render());
  assert.equal(await pb.evaluate(pid=>{
    const element=document.querySelector('[data-f-pool=rest] [data-f-drag="'+pid+'"]');
    if(!element)return 'missing';
    const gesture=forecastDragSource(element);
    forecastDropGesture(gesture,pid,element);
    return RT.modalOpen;
  },pid),false);
  await pb.locator('[data-f-pool=rest] [data-f-drag="'+pid+'"]').dragTo(pb.locator('[data-f-pool=other] h2'),{targetPosition:{x:10,y:8}});
  assert(await pb.evaluate(()=>RT.modalOpen),await pb.locator('#toast').innerText());
  await pb.getByRole('button',{name:'确认移动',exact:true}).click();
  await pb.waitForFunction(()=>!RT.modalOpen&&!RT.loading);
  await pb.locator('[data-f-pool=other] [data-f-drag="'+pid+'"]').waitFor({state:'attached'});
  assert.equal(await pb.locator('[data-f-pool=rest] [data-f-drag="'+pid+'"]').count(),0);
  results.otherPoolVisible=true;
  await planOpen('07:10');
  const currentEmpty=await ok(b.request.get(dailyUrl));
  await ok(b.request.post(dailyUrl,{data:{action:'draft_post',post:'A#0',change:'close',time:'10:30',plan_revision:currentEmpty.plan_revision}}));
  await pb.evaluate(()=>RT.load());
  await postLabel.click();
  await pb.locator('[data-f-edit-add]').waitFor();
  await pb.locator('[data-f-cancel-close]').click();
  await pb.getByRole('button',{name:'确认取消',exact:true}).click();
  await pb.waitForFunction(()=>!RT.modalOpen&&!RT.loading);
  assert.equal((await ok(b.request.get(dailyUrl))).draft.lines[0].posts[0].openAt,'07:10');
  await planOpen('');
  results.emptyDoubleSchedule=true;
  const setSeat=async change=>{
    const current=await ok(b.request.get(dailyUrl));
    await ok(b.request.post(dailyUrl,{data:{action:'draft_post',post:'A#0',change,plan_revision:current.plan_revision}}));
    await pb.evaluate(()=>RT.load());
  };
  await setSeat('close');
  await pb.evaluate(pid=>forecastPlace(pid,'A',0),pid);
  assert.equal(await pb.evaluate(()=>RT.modalOpen),false);
  await setSeat('open');
  await pb.evaluate(pid=>forecastPlace(pid,'A',0),pid);
  await pb.getByRole('button',{name:'确认交换',exact:true}).click();
  await pb.waitForFunction(()=>!RT.modalOpen&&!RT.loading);
  results.phoneUnseat=true;
  await seated.click();
  await pb.locator('[data-f-operation=exchange]').click();
  assert.equal(await pb.locator('#rtModal [name=choice]').inputValue(),'');
  await pb.locator('#rtModal [data-close]').click();
  await seated.click();
  await pb.locator('[data-f-operation=place]').click();
  await pb.locator('#rtModal [name=choice]').waitFor();
  await pb.locator('#rtModal [data-close]').click();
  await seated.click();
  await pb.locator('[data-f-operation=plan_hold]').click();
  await pb.locator('#rtModal [name=reason]').fill('预排检查');
  await pb.getByRole('button',{name:'保存定岗预排',exact:true}).click();
  await pb.waitForFunction(()=>!RT.modalOpen&&!RT.loading);
  assert.equal((await ok(b.request.get(dailyUrl))).draft.lines[0].posts[0].draftHold.reason,'预排检查');
  await pb.evaluate(()=>RT.load());
  await pb.waitForFunction(()=>RT.data.day.lines.find(l=>l.id==='A').posts[0].plannedHold);
  assert.equal(await pb.evaluate(()=>{
    const g=forecastDragSource(document.querySelector('[data-f-post="B#0"]'));
    forecastDropGesture(g,null,document.querySelector('[data-f-slot="A#0"]'));
    return RT.modalOpen;
  }),false);
  await postLabel.click();
  assert.equal(await pb.locator('[data-f-plan-hold]').innerText(),'取消预予定岗');
  assert.match(await pb.locator('#rtModal').innerText(),/预排检查/);
  assert(!JSON.stringify(await ps.evaluate(()=>RT.data.day.lines)).includes('plannedHoldReason'));
  await pb.locator('#rtModal [data-close]').click();
  await pb.evaluate(pid=>forecastPerson(personOf(pid)),pid);
  assert.equal(await pb.locator('[data-f-operation=shift],[data-f-operation=away],[data-f-operation=sick]').count(),0);
  await pb.getByRole('button',{name:'取消预予定岗',exact:true}).click();
  await pb.getByRole('button',{name:'确认取消',exact:true}).click();
  await pb.waitForFunction(()=>!RT.modalOpen&&!RT.loading);
  fresh=await ok(b.request.get(dailyUrl));
  assert.equal(fresh.draft.lines.find(l=>l.id==='A').posts[0].draftHold,undefined);
  results.cancelPlannedHoldOnBoard=true;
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

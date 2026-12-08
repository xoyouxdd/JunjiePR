'use strict';
// Real private HTTP/Edge cases for drag races, modal ownership and withdrawal choices.
const assert=require('node:assert/strict'),fs=require('node:fs'),path=require('node:path'),os=require('node:os'),net=require('node:net'),{spawn}=require('node:child_process');
const {chromium}=require('./support/browser-runtime.cjs');
const root=path.resolve(__dirname,'../..'),work=fs.mkdtempSync(path.join(os.tmpdir(),'rotation-interaction-boundaries-'));
const sleep=ms=>new Promise(resolve=>setTimeout(resolve,ms));let server,browser,log='';const results={};
async function ok(response){response=await response;assert(response.ok(),response.status()+': '+await response.text());return response.json();}
(async()=>{try{
  const socket=net.createServer();await new Promise(resolve=>socket.listen(0,'127.0.0.1',resolve));const port=socket.address().port;await new Promise(resolve=>socket.close(resolve));
  server=spawn(path.join(root,'backend/.venv/Scripts/python.exe'),[path.join(__dirname,'rotation_daily_fixture.py'),work,String(port)],
    {cwd:path.join(root,'backend'),windowsHide:true,env:{...process.env,ROTATION_FORECAST_FIXTURE:'1',PYTHONUTF8:'1'}});
  server.stdout.on('data',data=>log+=data);server.stderr.on('data',data=>log+=data);const base='http://127.0.0.1:'+port;
  for(let i=0;;i++){try{if((await fetch(base+'/health')).ok)break;}catch{}assert(i<120&&server.exitCode===null,log);await sleep(300);}
  browser=await chromium.launch({channel:'msedge',headless:true});const a=await browser.newContext(),b=await browser.newContext();
  for(const context of[a,b])await ok(context.request.post(base+'/api/login',{data:{employee_no:'GSMTEST01',password:'daily-fixture-2026'}}));
  const board=async()=>(await ok(b.request.get(base+'/api/rotation-board/board'))).day;
  const act=data=>ok(b.request.post(base+'/api/rotation-board/act',{data}));
  const clock=time=>ok(b.request.post(base+'/__fixture/rotation-clock',{data:{action:'set',date:'2026-10-04',time}}));
  let day=await board();const pid=day.persons.find(person=>person.start<=450&&person.role==='rotation'&&person.state!=='onpost').pid;
  await act({action:'pool',pid,pool:'rest'});
  const page=await a.newPage(),errors=[],writes=[];page.on('pageerror',error=>errors.push(error.message));
  page.on('request',request=>{if(request.method()==='POST'&&request.url().endsWith('/api/rotation-board/act'))writes.push(request.postDataJSON());});
  await page.goto(base+'/rotation-board');await page.locator(`[data-f-drag="${pid}"]`).first().waitFor();
  // After scrolling, a browser can deliver dragstart on a different card from pointerdown.
  const captured=await page.evaluate(pid=>{
    const pressed=document.querySelector(`[data-f-drag="${pid}"]`);
    const neighbor=[...document.querySelectorAll('[data-f-drag]')].find(card=>card.dataset.fDrag!==pid);
    pressed.dispatchEvent(new PointerEvent('pointerdown',{bubbles:true,pointerType:'mouse',button:0}));
    const transfer=new DataTransfer();
    neighbor.dispatchEvent(new DragEvent('dragstart',{bubbles:true,cancelable:true,dataTransfer:transfer}));
    const identity=JSON.parse(transfer.getData('application/x-rotation-person-context'));
    neighbor.dispatchEvent(new DragEvent('dragend',{bubbles:true,dataTransfer:transfer}));
    return [transfer.getData('application/x-rotation-person'),identity.pid,identity.context.state];
  },pid);
  assert.deepEqual(captured,[pid,pid,'rest']);results.scrolledDragKeepsPressedPerson=true;
  const begin=async()=>{await page.evaluate(()=>RT.load());await page.locator(`[data-f-drag="${pid}"]`).first().waitFor();await page.evaluate(pid=>{
    window.gesture=new DataTransfer();window.dragSource=document.querySelector(`[data-f-drag="${pid}"]`);
    dragSource.dispatchEvent(new DragEvent('dragstart',{bubbles:true,cancelable:true,dataTransfer:gesture}));
  },pid);};
  const drop=selector=>page.evaluate(selector=>{
    document.querySelector(selector).dispatchEvent(new DragEvent('drop',{bubbles:true,cancelable:true,dataTransfer:gesture}));
    dragSource.dispatchEvent(new DragEvent('dragend',{bubbles:true,dataTransfer:gesture}));
  },selector);
  const moveConfirmation=page.getByRole('dialog').filter({has:page.getByRole('heading',{name:'确认移入人员池',exact:true})});
  const confirmMove=()=>moveConfirmation.getByRole('button',{name:'确认移动',exact:true}).click();
  const place=async()=>{const day=await board();await act({action:'place',pid,line:'A',i:0,place_mode:'swap',expected_snapshot:day.forecastSnapshot});};
  await begin();await place();await page.evaluate(()=>RT.load());
  assert(await page.evaluate(()=>RT.dragging&&dragSource.isConnected));
  let count=writes.length;await drop('[data-f-pool=rest]');
  assert.equal(writes.length,count);assert.equal((await board()).persons.find(person=>person.pid===pid).state,'onpost');
  assert.match(await page.locator('#toast').innerText(),/重新拖拽/);results.staleDragRejectedLocally=true;

  await begin();await drop('[data-f-pool=rest]');
  const beforeCancel=(await board()).persons.find(person=>person.pid===pid);
  await moveConfirmation.getByText(`${beforeCancel.name} → 休息区`,{exact:true}).waitFor();
  await page.setViewportSize({width:320,height:844});
  assert(await moveConfirmation.evaluate(element=>element.scrollWidth<=element.clientWidth+1));
  await moveConfirmation.getByRole('button',{name:'取消',exact:true}).click();
  await moveConfirmation.waitFor({state:'hidden'});
  assert.equal(writes.length,count);
  assert.equal((await board()).persons.find(person=>person.pid===pid).state,'onpost');
  await page.setViewportSize({width:1280,height:900});
  results.poolDragRequiresConfirmation=true;

  // The server must reject the race even before the originating page receives it.
  await act({action:'pool',pid,pool:'rest'});await begin();let releaseRead;
  const readGate=new Promise(resolve=>releaseRead=resolve);
  await page.route('**/api/rotation-board/board',async route=>{await readGate;await route.continue();});
  await drop('[data-f-pool=rest]');await moveConfirmation.waitFor();
  await place();const rejected=page.waitForResponse(response=>response.url().endsWith('/api/rotation-board/act')&&response.request().postDataJSON()?.action==='pool');
  await confirmMove();assert.equal((await rejected).status(),409);
  assert.equal((await board()).persons.find(person=>person.pid===pid).state,'onpost');
  await moveConfirmation.getByRole('button',{name:'取消',exact:true}).click();
  releaseRead();await page.unrouteAll({behavior:'wait'});await page.evaluate(()=>RT.load());results.staleDragRejectedByServer=true;
  // Serialized metadata permits an actual current gesture without relying on a local variable.
  await begin();await page.evaluate(()=>{forecastDrag=null;});
  const moved=page.waitForResponse(response=>response.url().endsWith('/api/rotation-board/act')&&response.request().postDataJSON()?.action==='pool');
  await drop('[data-f-pool=rest]');await confirmMove();assert.equal((await moved).status(),200);
  await moveConfirmation.waitFor({state:'hidden'});
  assert.equal(writes.at(-1).person_context.date,'2026-10-04');
  assert.equal((await board()).persons.find(person=>person.pid===pid).state,'rest');results.currentSerializedDragWorks=true;
  for(const mode of ['bad-json','old-date','missing-context']){
    await begin();await page.evaluate(mode=>{
      forecastDrag=null;
      const type='application/x-rotation-person-context';
      if(mode==='bad-json')gesture.setData(type,'invalid');
      if(mode==='old-date'){const data=JSON.parse(gesture.getData(type));data.date='2026-10-03';gesture.setData(type,JSON.stringify(data));}
      if(mode==='missing-context')gesture.clearData(type);
    },mode);
    count=writes.length;await drop('[data-f-pool=rest]');assert.equal(writes.length,count);
    assert(await page.evaluate(()=>!RT.dragging&&!RT.pressing));
  }
  results.invalidAndOldDateGesturesRejected=true;
  await begin();day=await board();const changed=day.lines.find(line=>line.id==='B').posts[0];
  await act({action:'rename_post',post_key:changed.key,expected_name:changed.name,name:'隔离改名'});
  await page.evaluate(()=>RT.load());count=writes.length;await drop('[data-f-slot="A#0"]');
  assert.equal(writes.length,count);assert.equal(await page.locator('#rtModal [data-form]').count(),0);results.staleSlotRejected=true;
  // An unrelated line change need not invalidate a person's pool movement.
  await begin();day=await board();const other=day.lines.find(line=>line.id==='B').posts[1];
  await act({action:'rename_post',post_key:other.key,expected_name:other.name,name:'隔离另一岗'});
  await page.evaluate(()=>RT.load());
  const unrelated=page.waitForResponse(response=>response.url().endsWith('/api/rotation-board/act')&&response.request().postDataJSON()?.action==='pool');
  await drop('[data-f-pool=rest]');await confirmMove();assert.equal((await unrelated).status(),200);
  await moveConfirmation.waitFor({state:'hidden'});results.unrelatedLineChangeAllowsPoolDrag=true;
  await place();await begin();await act({action:'sick',pid});await page.evaluate(()=>RT.load());
  count=writes.length;await drop('[data-f-pool=rest]');assert.equal(writes.length,count);
  assert.equal((await board()).persons.find(person=>person.pid===pid).requestedExit,'sick');
  await act({action:'pool',pid,pool:'rest'});results.newSickRequestPreserved=true;
  await page.evaluate(()=>RT.load());

  let releaseSave,started;const saveGate=new Promise(resolve=>releaseSave=resolve),saving=new Promise(resolve=>started=resolve);
  await page.route('**/api/rotation-board/act',async route=>{if(route.request().postDataJSON()?.action==='post_create'){started();await saveGate;}await route.continue();});
  await page.evaluate(()=>forecastPostSchedule('A',true));await page.locator('#rtModal [name=i]').selectOption('new');
  await page.locator('#rtModal [name=name]').fill('隔离新增岗位');count=writes.length;
  await page.getByRole('button',{name:'确定',exact:true}).click();await saving;
  assert(await page.getByRole('button',{name:'取消',exact:true}).isDisabled());
  assert(await page.locator('#rtModal [name=name]').isDisabled());
  await page.keyboard.press('Escape');assert(await page.getByRole('heading',{name:'顺推加岗',exact:true}).isVisible());
  await page.evaluate(()=>document.querySelector('#rtModal [data-form]').dispatchEvent(new Event('submit',{bubbles:true,cancelable:true})));
  assert.equal(writes.length,count+1);
  for(const width of [320,390,1280]){
    await page.setViewportSize({width,height:844});
    assert(await page.getByRole('dialog').evaluate(element=>element.scrollWidth<=element.clientWidth+1));
  }
  // Forced replacement (for example permission loss) still cannot be closed by the old save.
  await page.evaluate(()=>{closeModal();forecastHead('B');});await page.locator('[data-f-sort]').click();
  await page.locator('#rtModal [name=time]').fill('08:12:00');
  const saved=page.waitForResponse(response=>response.url().endsWith('/api/rotation-board/act')&&response.request().postDataJSON()?.action==='post_create');
  releaseSave();await ok(saved);await page.evaluate(()=>RT.load());await sleep(100);
  assert(await page.getByRole('heading',{name:'修改排序时间',exact:true}).isVisible());
  assert.match(await page.locator('#rtModal [name=time]').inputValue(),/^08:12/);
  assert((await board()).lines.some(line=>line.posts.some(post=>post.name==='隔离新增岗位')));
  results.singleSaveAndModalOwnership=true;await page.unroute('**/api/rotation-board/act');
  await page.evaluate(()=>{closeModal();window.attempts=0;formBox('失败重试','<input name="value" value="保留内容">',async()=>{
    if(++window.attempts===1)throw new Error('隔离保存失败');return false;
  });});
  await page.getByRole('button',{name:'确定',exact:true}).click();
  assert.match(await page.locator('#toast').innerText(),/隔离保存失败/);
  assert(await page.getByRole('button',{name:'确定',exact:true}).isEnabled());
  assert.equal(await page.locator('#rtModal [name=value]').inputValue(),'保留内容');
  await page.getByRole('button',{name:'确定',exact:true}).click();assert.equal(await page.evaluate(()=>attempts),2);
  await page.getByRole('button',{name:'取消',exact:true}).click();results.failedSaveCanRetry=true;

  await ok(b.request.put(base+'/api/rotation-board/config',{data:{work_date:'2026-10-04',late_shifts:[43200]}}));
  await clock('07:15');await ok(b.request.post(base+'/__fixture/rotation-draft',{data:{date:'2026-10-04'}}));
  const plan=await ok(b.request.get(base+'/api/rotation-board/daily/2026-10-04'));
  await ok(b.request.post(base+'/api/rotation-board/daily/2026-10-04',{data:{action:'publish',revision:plan.revision}}));
  day=await board();const later=day.lines.find(line=>line.id==='A').posts[1].occ;
  const earlier=day.persons.find(person=>person.start===435&&person.state!=='onpost').pid;
  await clock('07:25');day=await board();await act({action:'place',pid:earlier,line:'A',i:2,place_mode:'swap',expected_snapshot:day.forecastSnapshot});
  await act({action:'shift',pid:later,start:'07:15',end:'08:00',start_day_offset:0});
  await act({action:'shift',pid:earlier,start:'07:15',end:'07:50',start_day_offset:0});
  await clock('07:35');day=await board();const line=day.lines.find(line=>line.id==='A');
  assert.equal(day.closurePreviews[line.posts[0].key].push_off.target,earlier);
  const postName=page.locator('[data-f-post="A#0"]'),postDialog=page.getByRole('dialog');
  await page.evaluate(()=>RT.load());
  await postName.click();
  await postDialog.getByRole('heading',{name:'撤岗',exact:true}).waitFor();
  await postDialog.getByText(`A 线 · ${line.posts[0].name}`,{exact:true}).waitFor();
  assert.equal(await postDialog.locator('select[name=i]').count(),0);
  await page.locator('#rtModal [name=push_destination]').selectOption('push_off');
  assert((await page.locator('[data-f-close-summary]').innerText()).includes(day.persons.find(person=>person.pid===earlier).name));
  await page.getByRole('button',{name:'确定',exact:true}).click();await page.waitForFunction(()=>!RT.modalOpen);
  assert.equal(writes.at(-1).post_key,line.posts[0].key);
  day=await board();assert.equal(day.persons.find(person=>person.pid===earlier).state,'done');
  assert.equal(day.persons.find(person=>person.pid===later).state,'onpost');
  assert.equal(day.lines.find(line=>line.id==='A').sortAt,455);results.earliestFinisherWithdrawn=true;

  await postName.press('Enter');
  await postDialog.getByRole('heading',{name:'顺推加岗',exact:true}).waitFor();
  assert.equal(await postDialog.locator('select[name=i]').count(),0);
  await postDialog.locator('[name=time]').fill('07:36:00');
  await postDialog.getByRole('button',{name:'确定',exact:true}).click();
  await postDialog.waitFor({state:'hidden'});
  assert.equal(writes.at(-1).post_key,line.posts[0].key);
  assert.equal(writes.at(-1).open,true);
  await page.setViewportSize({width:390,height:844});
  await page.locator('[data-f-head=A]').click();
  await page.getByRole('button',{name:'撤岗',exact:true}).click();
  const postChoices=page.getByRole('dialog').getByLabel('岗位');
  assert.match(await postChoices.locator('option[value="0"]').innerText(),/待加岗/);
  await postChoices.selectOption('0');
  assert(await page.locator('[data-f-close-options]').isHidden());
  assert.match(await page.locator('[data-f-close-summary]').innerText(),/07:36:00/);
  await postChoices.selectOption('1');
  assert(await page.locator('[data-f-close-options]').isVisible());
  await postDialog.getByRole('button',{name:'取消',exact:true}).click();
  await postName.click();
  await postDialog.getByRole('button',{name:'取消待加岗',exact:true}).click();
  await postDialog.getByRole('heading',{name:'取消待加岗',exact:true}).waitFor();
  assert.equal(await postDialog.locator('select[name=i]').count(),0);
  assert.match(await postDialog.locator('[data-f-close-summary]').innerText(),/07:36:00/);
  assert(await postDialog.evaluate(element=>element.scrollWidth<=element.clientWidth+1));
  await postDialog.getByRole('button',{name:'取消待加岗',exact:true}).click();
  await page.waitForFunction(()=>!RT.modalOpen);
  assert.equal(writes.at(-1).cancel_opening,true);
  assert.equal(writes.at(-1).close_mode,undefined);
  await clock('07:36');
  const afterCancel=(await board()).lines.find(line=>line.id==='A');
  assert.equal(afterCancel.posts[0].key,line.posts[0].key);
  assert.equal(afterCancel.posts[0].openAt,null);
  assert.equal(afterCancel.posts[0].open,false);
  assert.equal(afterCancel.sortAt,455);results.pendingOpeningCanBeCancelled=true;results.postNameOpensItsOwnForm=true;
  assert.deepEqual(errors,[]);results.pageErrors=errors;
  if(process.env.ROTATION_INTERACTION_REPORT)fs.writeFileSync(process.env.ROTATION_INTERACTION_REPORT,JSON.stringify(results,null,2));
  console.log(JSON.stringify(results));
}catch(error){console.error(log.slice(-5000));throw error;}
finally{await browser?.close();if(server){server.kill();await Promise.race([new Promise(resolve=>server.once('exit',resolve)),sleep(5000)]);}}
})().catch(error=>{console.error(error);process.exitCode=1;});

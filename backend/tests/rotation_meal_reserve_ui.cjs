'use strict';
const assert=require('node:assert/strict'),fs=require('node:fs'),os=require('node:os'),path=require('node:path'),net=require('node:net');
const {spawn}=require('node:child_process');const {chromium,webkit,firefox}=require('./support/browser-runtime.cjs');
const root=path.resolve(__dirname,'../..'),work=fs.mkdtempSync(path.join(os.tmpdir(),'rotation-meal-reserve-'));
const report=path.join(root,'.handover_review/rotation-meal-reserve');fs.mkdirSync(report,{recursive:true});
const sleep=ms=>new Promise(r=>setTimeout(r,ms));
async function ok(response){assert(response.ok(),await response.text());return response.json();}

async function checkQuickMealDrop(screen,source,target,confirm){
  // Cross into the meal pool in the last mouse move. WebKit can skip dragover
  // when the mouse is released immediately, even though dragenter fired.
  const center=async locator=>{
    const box=await locator.boundingBox();
    assert(box,'drag endpoint must be visible');
    return {x:box.x+box.width/2,y:box.y+box.height/2};
  };
  const writes=[];
  const record=request=>{
    if(request.method()==='POST'&&request.url().endsWith('/api/rotation-screen/act'))writes.push(request.url());
  };
  screen.on('request',record);
  try{
    const start=await center(source),end=await center(target);
    await screen.mouse.move(start.x,start.y);
    await screen.mouse.down();
    try{
      await screen.mouse.move((start.x+end.x)/2,(start.y+end.y)/2);
      await screen.mouse.move(end.x,end.y);
    }finally{await screen.mouse.up();}
    await confirm.waitFor();
    assert.equal(await confirm.count(),1,'one quick drag must open one confirmation');
    await screen.getByRole('button',{name:'取消',exact:true}).click();
    await confirm.waitFor({state:'hidden'});
    assert.deepEqual(writes,[],'cancelling a quick drag must not submit a move');
  }finally{screen.off('request',record);}
}

async function checkParameterEditsSurviveLiveUpdate(manager, base, clock) {
  const config = base + '/api/rotation-board/config';
  const {settings} = await ok(await manager.request.get(config));
  const page = await manager.newPage();
  try {
    await page.setViewportSize({width: 390, height: 844});
    await page.goto(base + '/rotation-board?tab=settings');
    const walk = page.locator('#settingsForm [name=walkMin]');
    const earliest = page.locator('#settingsForm [name=mealEarliest]');
    const save = page.locator('#settingsForm button[type=submit]');
    const draft = {walkMin: settings.walkMin + 1, mealEarliest: '09:31'};
    await walk.fill(String(draft.walkMin));
    await earliest.fill(draft.mealEarliest);
    await page.evaluate(() => document.activeElement.blur());

    await clock({action: 'set', date: '2026-11-05', time: '09:59:00'});
    await page.waitForFunction(() => RT.data?.clock.minute === 599);
    assert.equal(await walk.inputValue(), String(draft.walkMin));
    assert.equal(await earliest.inputValue(), draft.mealEarliest);

    const [saved] = await Promise.all([
      page.waitForResponse(r => r.url() === config && r.request().method() === 'PUT'),
      save.click(),
    ]);
    await ok(saved);
    const committed = (await ok(await manager.request.get(config))).settings;
    assert.equal(committed.walkMin, draft.walkMin);
    assert.equal(committed.mealEarliest, draft.mealEarliest);
  } finally {
    await page.close();
    await ok(await manager.request.put(config, {data: {settings}}));
  }
}

async function checkMorningRest(member,base,source){
  const phone=await member.newPage();
  try{
    await phone.setViewportSize({width:320,height:700});
    const data=structuredClone(source);
    data.clock={...data.clock,minute:435,paused:false,speed:1};
    Object.assign(data.person,{state:'rest',start:435,readyAt:450,breakKind:'rest',morningRest:true,
      morningRestBatchAt:449,batchCheckedIn:true,canDepart:false,confirmationTokens:{},assign:null,task:null});
    data.confirmations=[];
    // A live refresh can arrive after networkidle. Its server time must
    // advance with the simulated client instead of resetting to 07:15:00.
    let seconds=0;
    await phone.route('**/api/rotation-board/me*',route=>route.fulfill({
      json:{...data,clock:{...data.clock,minute:data.clock.minute+seconds/60}}
    }));
    await phone.addInitScript(()=>{window.elapsed=0;performance.now=()=>window.elapsed;});
    await phone.goto(base+'/?view=actionCenter');
    const panel=phone.locator('[data-formal-rotation-todo]');
    await panel.getByText('休息至 07:30',{exact:true}).waitFor();
    await panel.getByText('15分00秒',{exact:true}).waitFor();
    await phone.waitForLoadState('networkidle');
    for(const expected of ['14分59秒','14分58秒']){
      seconds++;
      await phone.evaluate(value=>{window.elapsed=value;},seconds*1000);
      await panel.getByText(expected,{exact:true}).waitFor({timeout:4000});
    }
    assert.match(await panel.innerText(),/系统将在 07:29 安排岗位/);
    assert.equal(await panel.locator('[data-rotation-task=depart]').count(),0);
    assert(await panel.locator('.rt-morning-rest').evaluate(el=>{
      const [top,bottom]=[...el.children].map(node=>node.getBoundingClientRect());
      return top.bottom<=bottom.top&&el.scrollWidth<=el.clientWidth+1;
    }));
  }finally{await phone.close();}
}

let server,browser,log='';
async function main(){try{
  const socket=net.createServer();await new Promise(r=>socket.listen(0,'127.0.0.1',r));const port=socket.address().port;await new Promise(r=>socket.close(r));
  server=spawn(path.join(root,'backend/.venv/Scripts/python.exe'),[path.join(root,'local_tools/rotation_clock/run.py'),'--demo','--data-dir',path.join(work,'data'),'--port',String(port)],{cwd:root,windowsHide:true,env:{...process.env,PYTHONUTF8:'1'}});
  server.stdout.on('data',d=>log+=d);server.stderr.on('data',d=>log+=d);const base='http://127.0.0.1:'+port;
  let ready=false;for(let i=0;i<300;i++){try{if((await fetch(base+'/health')).ok){ready=true;break;}}catch{}if(server.exitCode!==null)break;await sleep(250);}assert(ready,log||'The isolated rotation simulator did not start within 75 seconds');
  for(const engine of (process.env.ROTATION_MEAL_ENGINES||'edge,webkit,firefox').split(',')){
    browser=await(engine==='webkit'?webkit:engine==='firefox'?firefox:chromium).launch(engine==='edge'?{channel:'msedge',headless:true}:{headless:true});
    const manager=await browser.newContext({viewport:{width:1280,height:900}}),request=manager.request,errors=[];
    await ok(await request.post(base+'/api/login',{data:{employee_no:'GSMTEST01',password:'rotation-local-2026'}}));
    const clock=async data=>ok(await request.post(base+'/__local/rotation-clock',{data}));
    const reset=await clock({action:'restart-preview'});await clock({action:'restart',confirm_date:reset.date,restart_token:reset.restart_token});
    await ok(await request.put(base+'/api/rotation-board/config',{data:{settings:{mealReserveMinPeople:5,mealReserveLeft:20}}}));
    await clock({action:'set',date:'2026-11-05',time:'09:58:00'});
    await checkParameterEditsSurviveLiveUpdate(manager, base, clock);
    await clock({action:'set',date:'2026-11-05',time:'10:00:00'});
    const post=async data=>ok(await request.post(base+'/api/rotation-board/act',{data}));
    const board=async()=>(await ok(await request.get(base+'/api/rotation-board/board'))).day;
    const pid='9720001',reserves=['9720002','9720003','9720004','9720005','9720006'];
    await post({action:'pool',pid,pool:'pending'});
    for(const id of reserves){await post({action:'pool',pid:id,pool:'rest'});await post({action:'break_time',pid:id,remaining:20});}
    assert.equal((await board()).persons.find(p=>p.pid===pid).mealOptions.supply,5);
    const member=await browser.newContext({viewport:{width:390,height:844}});
    await ok(await member.request.post(base+'/api/login',{data:{employee_no:pid,password:'rotation-local-2026'}}));
    const announcement=await ok(await member.request.get(base+'/api/changelog/announcement'));
    if(announcement.release&&!announcement.read)await ok(await member.request.post(base+'/api/changelog/announcement/read',{data:{version:announcement.release.version}}));
    const display=await browser.newContext({viewport:{width:1280,height:900}});
    await ok(await display.request.post(base+'/api/login',{data:{employee_no:'6666666',password:'1243'}}));
    const roomPost=async data=>ok(await display.request.post(base+'/api/rotation-screen/act',{data}));
    const own=async()=>ok(await member.request.get(base+'/api/rotation-board/me'));
    const page=await manager.newPage(),phone=await member.newPage(),screen=await display.newPage();
    for(const view of [page,phone,screen])view.on('pageerror',e=>errors.push(e.message));
    await Promise.all([page.goto(base+'/rotation-board'),phone.goto(base+'/?view=actionCenter'),screen.goto(base+'/rotation/screen')]);
    const initialMember=await own();
    const mealCandidate=initialMember.person;
    await checkMorningRest(member,base,initialMember);
    const personCard=(view,pool)=>view.locator(`[data-f-pool="${pool}"] .rt-chip`).filter({
      has:view===screen?view.getByTitle(mealCandidate.name,{exact:true}):view.locator(`[data-f-person="${pid}"]`),
    });
    for(const view of [page,screen])await personCard(view,'pending').getByText('未休饭',{exact:true}).waitFor();
    await phone.locator('[data-formal-rotation-todo]').getByText('未休饭',{exact:true}).waitFor();
    await page.locator('[data-tab=settings]').click();
    assert.equal(await page.locator('[name=mealReserveMinPeople]').inputValue(),'5');
    assert.equal(await page.locator('[name=mealReserveLeft]').inputValue(),'20');
    const setCount=async count=>{
      await page.locator('[name=mealReserveMinPeople]').fill(String(count));
      const [saved]=await Promise.all([page.waitForResponse(r=>r.url().endsWith('/api/rotation-board/config')&&r.request().method()==='PUT'),page.getByRole('button',{name:'保存参数',exact:true}).click()]);
      assert(saved.ok(),await saved.text());await page.waitForFunction(n=>view.config?.settings.mealReserveMinPeople===n,count);
    };
    await setCount(6);
    await screen.waitForFunction(pid=>RT.data.day.persons.find(p=>p.pid===pid).mealOptions.required===6,pid);
    await phone.locator('[data-formal-rotation-todo]').getByText(/可选吃饭储备 5 \/ 6 人/).waitFor();
    assert.equal(await phone.locator('[name=formalRotationMeal][value=meal]').count(),0);
    await screen.locator('[data-f-arrive="'+pid+'"]').click();
    assert.equal(await screen.locator('[name=kind] option[value=meal]').count(),0);
    await setCount(5);await screen.waitForFunction(()=>!RT.modalOpen);
    await phone.locator('[name=formalRotationMeal][value=meal]').waitFor();
    await screen.locator('[data-f-arrive="'+pid+'"]').click();await screen.locator('[name=kind]').selectOption('meal');
    await phone.locator('[name=formalRotationMeal][value=meal]').check();await phone.locator('[data-rotation-task=arrive]').click();
    await phone.getByRole('dialog',{name:'确认已到休息室',exact:true}).waitFor();
    const stale=(await own()).person;
    assert.equal((await display.request.post(base+'/api/rotation-screen/act',{data:{action:'pool',pid:reserves.at(-1),pool:'away'}})).status(),403);
    await post({action:'pool',pid:reserves.at(-1),pool:'away'});
    await screen.waitForFunction(()=>!RT.modalOpen);
    await phone.getByRole('dialog',{name:'确认已到休息室',exact:true}).waitFor({state:'detached'});
    const rejected=await member.request.post(base+'/api/rotation-board/me/act',{data:{action:'arrive',meal_choice:'meal',confirmation_token:stale.confirmationTokens.arrive}});
    assert.equal(rejected.status(),400);assert.match(await rejected.text(),/储备不足/);
    assert.equal((await own()).person.state,'pending');assert.equal((await own()).person.ate,false);
    await setCount(4);await phone.locator('[name=formalRotationMeal][value=meal]').waitFor();
    await phone.locator('[data-formal-rotation-todo]').getByText(/可选吃饭储备 4 \/ 4 人/).waitFor();
    await phone.screenshot({path:path.join(report,'phone-'+engine+'.png'),animations:'disabled'});
    await page.screenshot({path:path.join(report,'settings-'+engine+'.png'),animations:'disabled'});
    await phone.locator('[name=formalRotationMeal][value=meal]').check();await phone.locator('[data-rotation-task=arrive]').click();
    await phone.getByRole('dialog',{name:'确认已到休息室',exact:true}).locator('[data-modal-confirm]').click();
    for(const view of [page,screen])await view.waitForFunction(pid=>RT.data.day.persons.find(p=>p.pid===pid).state==='meal',pid);
    let person=(await own()).person;assert.equal(person.state,'meal');assert.equal(person.readyAt,645);assert(person.task&&person.assign);
    await phone.locator('[data-formal-rotation-todo]').getByText('未休饭',{exact:true}).waitFor({state:'detached'});
    const mealPerson=personCard(screen,'meal');
    await mealPerson.waitFor();
    const phoneDepart=phone.locator('[data-rotation-task=depart]');
    async function checkPhoneWait(label,time){
      await phoneDepart.getByText(label,{exact:true}).waitFor();
      await phoneDepart.getByText(time,{exact:true}).waitFor();
      assert(await phoneDepart.isDisabled());
      assert(await phoneDepart.evaluate(button=>{
        const [top,bottom]=[...button.children].map(el=>el.getBoundingClientRect());
        const box=button.getBoundingClientRect();
        return top.bottom<=bottom.top && bottom.bottom<=box.bottom && button.scrollWidth<=button.clientWidth+1
          && document.documentElement.scrollWidth<=innerWidth;
      }));
    }
    await checkPhoneWait('用餐中 · 10:45可上岗','45分00秒');
    assert.match(await mealPerson.locator('[data-screen-board-button]').innerText(),/10:45可上岗\s+\d+分\d{2}秒/);
    assert.equal(await mealPerson.getByText('未休饭',{exact:true}).count(),0);
    const extra=reserves.at(-1);await post({action:'pool',pid:extra,pool:'pending'});
    await screen.locator('[data-f-arrive="'+extra+'"]').click();await screen.locator('[name=kind]').selectOption('rest');
    await screen.getByRole('button',{name:'确定',exact:true}).click();
    await page.waitForFunction(pid=>RT.data.day.persons.find(p=>p.pid===pid).state==='rest',extra);
    assert.equal((await board()).persons.find(p=>p.pid===extra).readyAt,615);
    await clock({action:'set',date:'2026-11-05',time:'10:24:59'});
    assert.equal((await own()).person.state,'meal');
    await checkPhoneWait('用餐中 · 10:45可上岗','20分01秒');
    assert.match(await mealPerson.innerText(),/用餐中/);
    assert(await mealPerson.getByRole('button',{name:'10:45可上岗 20分01秒',exact:true}).isDisabled());
    await clock({action:'set',date:'2026-11-05',time:'10:25:00'});
    const restCard=personCard(screen,'rest');
    assert.match(await restCard.innerText(),/饭后休息/);
    assert(await restCard.getByRole('button',{name:'10:45可上岗 20分00秒',exact:true}).isDisabled());
    assert.equal(await restCard.locator('[data-f-board]').count(),0);
    person=(await own()).person;assert.equal(person.breakKind,'meal_rest');assert.equal(person.readyAt,645);
    await phone.setViewportSize({width:320,height:700});
    await checkPhoneWait('饭后休息 · 10:45可上岗','20分00秒');
    await phone.setViewportSize({width:390,height:844});
    await phone.locator('.rt-personal-boarding').screenshot({path:path.join(report,'phone-rest-'+engine+'.png')});
    await clock({action:'set',date:'2026-11-05',time:'10:44:59'});
    await checkPhoneWait('饭后休息 · 10:45可上岗','0分01秒');
    assert(await restCard.getByRole('button',{name:'10:45可上岗 0分01秒',exact:true}).isDisabled());
    await clock({action:'set',date:'2026-11-05',time:'10:45:00'});
    await phone.locator('[data-rotation-task=depart]:enabled').waitFor();
    assert.match(await phoneDepart.innerText(),/^确认出发 \d+s$/);
    for(const view of [page,screen])await view.waitForFunction(pid=>RT.data.day.persons.find(p=>p.pid===pid).canDepart,pid);
    assert(await screen.locator(`[data-f-board="${pid}"]`).isEnabled());
    assert.equal((await own()).person.state,'rest','Finishing a meal still requires manual confirmation');
    const a=(await own()).person.task,managerTask=(await board()).persons.find(p=>p.pid===pid).task;
    assert.deepEqual(a.routes,managerTask.routes);
    await phone.locator('[data-rotation-task=depart]').click();
    await phone.locator('[data-formal-rotation-todo]').getByText('已手动确认，请出发',{exact:true}).waitFor();
    for(const view of [page,screen])await view.waitForFunction(pid=>RT.data.day.persons.find(p=>p.pid===pid).state==='onpost',pid);
    person=(await own()).person;const final=await board();assert.equal(final.lines.find(l=>l.id===person.line).posts[0].occ,pid);assert.equal(final.lines.find(l=>l.id===person.line).sortAt,645);
    for(const id of reserves.slice(0,4))assert.equal(final.persons.find(p=>p.pid===id).state,'exception');
    await setCount(1);
    await post({action:'pool',pid:reserves[0],pool:'pending'});
    const roomWorker=reserves[1];
    await post({action:'pool',pid:roomWorker,pool:'rest'});
    await post({action:'pool',pid:extra,pool:'rest'});
    await clock({action:'set',date:'2026-11-05',time:'10:55:00'});
    const openShift=screen.locator('#screen-pool-other .rt-shift-group').first();
    await openShift.locator('summary').click();
    const roomSource=screen.locator(`[data-f-pool=rest] [data-f-drag="${roomWorker}"]`);
    const roomTarget=screen.locator('[data-f-pool=meal] > h2');
    await roomSource.waitFor();
    await screen.waitForFunction(()=>nowMin()===655);
    const roomConfirm=screen.getByRole('button',{name:'确认移动',exact:true});
    await checkQuickMealDrop(screen,roomSource,roomTarget,roomConfirm);
    assert.equal((await board()).persons.find(p=>p.pid===roomWorker).state,'rest');
    console.log(engine+': quick rest-to-meal drop, single confirmation, cancel without write PASS');
    await roomSource.dragTo(roomTarget);
    await roomConfirm.waitFor();
    await screen.getByRole('button',{name:'取消',exact:true}).click();
    assert.equal((await board()).persons.find(p=>p.pid===roomWorker).state,'rest');
    await roomSource.dragTo(screen.locator('[data-f-pool=away] > h2'));
    assert.equal(await roomConfirm.count(),0);
    await roomSource.dragTo(roomTarget);
    await roomConfirm.waitFor();
    await setCount(30);
    await roomConfirm.click();
    await screen.getByText(/轮岗储备不足，继续原休息/).waitFor();
    assert.equal((await board()).persons.find(p=>p.pid===roomWorker).state,'rest');
    await roomConfirm.waitFor({state:'hidden'});
    await setCount(1);

    // A touch drag uses the same scoped action as the mouse gesture.
    await roomSource.scrollIntoViewIfNeeded();
    await roomTarget.scrollIntoViewIfNeeded();
    await screen.evaluate(worker=>{
      const source=document.querySelector(`[data-f-pool=rest] [data-f-drag="${worker}"]`);
      const target=document.querySelector('[data-f-pool=meal] > h2');
      const send=(type, element)=>{
        const box=element.getBoundingClientRect();
        const touch={identifier:1,target:source,clientX:box.x+box.width/2,clientY:box.y+box.height/2};
        const event=new Event(type,{bubbles:true,cancelable:true});
        Object.defineProperties(event,{changedTouches:{value:[touch]},touches:{value:type==='touchend'?[]:[touch]}});
        source.dispatchEvent(event);
      };
      send('touchstart',source);send('touchmove',target);send('touchend',target);
    },roomWorker);
    let pendingWhilePosting=false;
    await screen.route('**/api/rotation-screen/act',async route=>{
      const body=route.request().postDataJSON();
      assert.equal(body.action,'rest_to_meal');
      pendingWhilePosting=await screen.evaluate(token=>RT.pendingConfirmation?.token===token,body.confirmation_token);
      assert((await route.fetch()).ok());
      await route.abort('connectionreset');
    },{times:1});
    await roomConfirm.click();
    await screen.waitForFunction(id=>personOf(id)?.state==='meal',roomWorker);
    assert(pendingWhilePosting,'The screen must record the pending request before sending it');
    await screen.getByText('已核实：确认成功，画面已同步',{exact:true}).waitFor();
    const roomMoved=(await board()).persons.find(p=>p.pid===roomWorker);
    assert.equal(roomMoved.readyAt,690);
    assert(roomMoved.ate);
    assert.equal(await openShift.evaluate(group=>group.open),true);

    await page.locator('[data-tab=board]').click();
    const resting=page.locator('[data-f-pool=rest] [data-f-drag="'+extra+'"]');
    await resting.waitFor();
    await page.waitForFunction(()=>nowMin()===655);
    await page.evaluate(pid=>{
      // Resolve both nodes during the same render, before dispatching the drag.
      const source=document.querySelector('[data-f-pool=rest] [data-f-drag="'+pid+'"]');
      const target=document.querySelector('[data-f-pool=meal] > h2');
      if(!source||!target)throw new Error('Meal-pool drag elements missing');
      const dataTransfer=new DataTransfer();
      source.dispatchEvent(new DragEvent('dragstart',{bubbles:true,cancelable:true,dataTransfer}));
      if(dataTransfer.getData('application/x-rotation-person')!==pid)throw new Error('Drag did not identify the resting person');
      target.dispatchEvent(new DragEvent('dragover',{bubbles:true,cancelable:true,dataTransfer}));
      target.dispatchEvent(new DragEvent('drop',{bubbles:true,cancelable:true,dataTransfer}));
      source.dispatchEvent(new DragEvent('dragend',{bubbles:true,dataTransfer}));
    },extra);
    const [moved]=await Promise.all([
      page.waitForResponse(r=>r.request().method()==='POST'&&r.url().endsWith('/api/rotation-board/act')&&r.request().postDataJSON()?.pid===extra),
      page.getByRole('button',{name:'确认移动',exact:true}).click(),
    ]);
    assert(moved.ok(),await moved.text());
    const mealCard=page.locator('[data-f-pool=meal] [data-f-drag="'+extra+'"]');
    await mealCard.getByText('35分钟 · 11:30:00可上岗',{exact:true}).waitFor();
    assert.equal((await member.request.put(base+'/api/rotation-board/config',{data:{settings:{mealReserveMinPeople:1}}})).status(),403);
    assert([401,403].includes((await display.request.put(base+'/api/rotation-board/config',{data:{settings:{mealReserveMinPeople:1}}})).status()));
    assert.equal(await phone.evaluate(()=>document.documentElement.scrollWidth>innerWidth),false);
    assert.deepEqual(errors,[]);await display.close();await member.close();await manager.close();await browser.close();browser=null;
    console.log(engine+': editable default5/20min; manager-room-phone sync; invalidated open dialogs; stale meal rejected; personal meal and room rest; meal end preview and manual confirmation; shared header; other timeouts; permissions PASS');
  }
}finally{if(browser)await browser.close();if(server&&server.exitCode===null){server.kill();await new Promise(r=>server.once('exit',r));}fs.writeFileSync(path.join(report,'server.log'),log);}}
main().catch(error=>{console.error(error);console.error(log.slice(-2500));process.exitCode=1;});

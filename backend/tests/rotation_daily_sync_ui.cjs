'use strict';
// Two independent manager sessions and a live board on a disposable API.
const assert=require('node:assert/strict'),fs=require('node:fs'),os=require('node:os'),net=require('node:net'),path=require('node:path');
const {spawn}=require('node:child_process');
const {chromium,webkit,firefox}=require('./support/browser-runtime.cjs');
const root=path.resolve(__dirname,'../..'),future='2026-10-06',today='2026-10-04';
const planPath='/api/rotation-board/daily/'+future;
async function ok(response){assert(response.ok(),await response.text());return response.json();}

async function check(browser,base,work){
  const errors=[];
  async function session(employee_no){
    const context=await browser.newContext({viewport:{width:1580,height:930}});
    await ok(await context.request.post(base+'/api/login',{data:{employee_no,password:'daily-fixture-2026'}}));
    return context;
  }
  async function open(context,plan){
    const page=await context.newPage();
    page.on('pageerror',e=>errors.push(e.message));
    await page.goto(base+'/rotation-board?tab=board');
    await page.waitForFunction(()=>RT.sync==='live'&&RT.data?.day?.status==='live');
    if(plan){
      await page.locator('[data-tab=draft]').click();
      await page.locator('[data-daily-date]').selectOption(future);
      await page.waitForFunction(date=>daily.data?.date===date&&daily.data.can_edit&&!daily.loading,future);
    }
    return page;
  }
  const a=await session('GSMTEST01'),b=await session('SUPTEST01');
  const first=await open(a,true),second=await open(b,true),board=await open(b,false);
  const read=async()=>ok(await a.request.get(base+planPath));
  const save=(ctx,revision,close)=>ctx.request.post(base+planPath,{data:{action:'draft_close',revision,close}});
  const clock=(time,date=today)=>a.request.post(base+'/__fixture/rotation-clock',{data:{action:'set',date,time}}).then(ok);
  const waitVersion=(page,version)=>page.waitForFunction(v=>RT.data.version>=v,version,{timeout:10000});
  const currentVersion=async()=> (await ok(await a.request.get(base+'/api/rotation-board/board'))).version;
  const synced=(page,rev)=>page.waitForFunction(v=>daily.data?.revision===v&&!daily.loading&&!daily.busy,rev,{timeout:10000});
  const views=[first,second];
  // Regeneration is destructive. Cancel must send nothing, and a second
  // manager's change while the dialog is open must invalidate the request.
  const regenerate=async()=>{
    const button=first.locator('[data-d=generate]');
    if(!await button.isVisible())await first.locator('.rt-daily-settings > summary').click();
    await button.click();
    const dialog=first.locator('#rtModal .rt-overlay');
    await dialog.waitFor();
    const warning=await dialog.innerText();
    assert(warning.includes(future)&&warning.includes('手动调整')&&warning.includes('覆盖'));
    return dialog;
  };
  const generations=[];
  first.on('request',r=>{
    if(r.method()==='POST'&&r.url().endsWith(planPath)&&r.postDataJSON().action==='draft_generate')generations.push(r.postDataJSON());
  });
  const saved=await read();
  await ok(await save(b,saved.revision,'20:05'));
  const edited=await read();
  await synced(first,edited.revision);
  // An old tab without the dialog must not replace the plan, even at the current revision.
  assert.equal((await a.request.post(base+planPath,{data:{action:'draft_generate',revision:edited.revision}})).status(),409);
  assert.equal((await a.request.post(base+planPath,{data:{action:'draft_generate',revision:0}})).status(),409);
  await first.setViewportSize({width:390,height:844});
  const dialog=await regenerate();
  assert(await dialog.locator('[data-ok]').isVisible());
  assert(await dialog.evaluate(el=>el.scrollWidth<=el.clientWidth+1));
  await dialog.locator('[data-close]').click();
  assert.equal(generations.length,0);
  assert.deepEqual((await read()).draft,edited.draft);
  await first.setViewportSize({width:1580,height:930});
  await regenerate();
  await ok(await save(b,edited.revision,'20:06'));
  const concurrent=await read();
  const staleGeneration=first.waitForResponse(r=>r.request().method()==='POST'&&r.url().endsWith(planPath));
  await dialog.locator('[data-ok]').click();
  assert.equal((await staleGeneration).status(),409);
  await synced(first,concurrent.revision);
  assert.deepEqual((await read()).draft,concurrent.draft);
  await regenerate();
  // Even an identical workbook uploaded again has a new roster identity.
  const upload=fields=>b.request.post(base+'/api/rotation-board/roster/upload',{multipart:{
    file:{name:'回归班表.xlsx',mimeType:'application/octet-stream',buffer:fs.readFileSync(path.join(work,'reupload.xlsx'))},
    scope:'day',date:future,...fields,
  }}).then(ok);
  const preview=await upload({preview:'true'});
  await upload({expected_digest:preview.digest,confirm_exceptions:'true'});
  const changed=await read();
  assert.equal(changed.revision,concurrent.revision);
  assert.notEqual(changed.roster.revision,concurrent.roster.revision);
  const staleRoster=first.waitForResponse(r=>r.request().method()==='POST'&&r.url().endsWith(planPath));
  await dialog.locator('[data-ok]').click();
  assert.equal((await staleRoster).status(),409);
  await first.waitForFunction(v=>daily.data.roster.revision===v&&!daily.loading&&!daily.busy,changed.roster.revision);
  assert.deepEqual((await read()).draft,concurrent.draft);
  await regenerate();
  const confirmed=first.waitForResponse(r=>r.request().method()==='POST'&&r.url().endsWith(planPath));
  await dialog.locator('[data-ok]').click();
  await ok(await confirmed);
  const fresh=await read();
  assert(fresh.revision>concurrent.revision);
  assert.deepEqual(generations.map(p=>p.revision),[edited.revision,concurrent.revision,changed.revision]);
  assert.deepEqual(generations.map(p=>p.roster_revision),[edited,concurrent,changed].map(d=>d.roster.revision));
  assert(generations.every(p=>p.confirm_regenerate===true));
  await Promise.all(views.map(page=>synced(page,fresh.revision)));
  if(await first.locator('.rt-daily-settings').evaluate(el=>el.open))await first.locator('.rt-daily-settings > summary').click();
  // Both runs have one close-time edit. A focused old input must not write
  // into the replacement even when the old per-row counters would coincide.
  const initial=await read();
  await ok(await save(b,initial.revision,'20:10'));
  const prior=await read();
  await synced(first,prior.revision);
  await first.locator('.rt-daily-settings > summary').click();
  await first.locator('#draftClose').focus();
  await ok(await b.request.post(base+planPath,{data:{action:'draft_discard',revision:prior.revision}}));
  await ok(await b.request.post(base+planPath,{data:{action:'draft_generate',revision:0}}));
  const rebuilt=await read();
  assert(rebuilt.revision>prior.revision);
  await ok(await save(b,rebuilt.revision,'20:15'));
  const replacement=await read();
  await waitVersion(first,await currentVersion());
  await synced(second,replacement.revision);
  assert.equal(await first.locator('#draftClose').inputValue(),'20:10');
  const rejection=first.waitForResponse(r=>r.request().method()==='POST'&&r.url().endsWith(planPath));
  await first.locator('#draftClose').evaluate(input=>{
    input.value='22:00';input.dispatchEvent(new Event('change',{bubbles:true}));
  });
  assert.equal((await rejection).status(),409);
  await synced(first,replacement.revision);
  assert.equal(await first.locator('#draftClose').inputValue(),'20:15');
  assert.equal((await read()).revision,replacement.revision);
  await first.locator('.rt-daily-settings > summary').click();
  await first.locator('[data-daily-reload]').click();
  await first.waitForFunction(()=>!daily.loading&&!document.querySelector('#draftClose'));
  let reads=0;
  for(const page of views){
    await page.evaluate(()=>{
      document.activeElement.blur();
      window.savedPlan=document.querySelector('[data-daily-date]');
      window.busyCount=0;
      new MutationObserver(()=>{if($app.getAttribute('aria-busy')==='true')busyCount++;})
        .observe($app,{attributes:true,attributeFilter:['aria-busy']});
    });
    page.on('request',r=>{if(new URL(r.url()).pathname===planPath&&r.method()==='GET')reads++;});
  }
  const pid=await board.evaluate(()=>RT.data.day.persons.find(p=>p.state==='onpost').pid);
  for(const remaining of [15,12,10]){
    const data=remaining===15?{action:'pool',pid,pool:'rest'}:{action:'break_time',pid,remaining};
    await ok(await b.request.post(base+'/api/rotation-board/act',{data}));
    const version=await currentVersion();
    await Promise.all([...views,board].map(p=>waitVersion(p,version)));
    assert(await board.evaluate(({pid,remaining})=>{
      const worker=RT.data.day.persons.find(p=>p.pid===pid);
      return worker.state==='rest'&&worker.readyAt===450+remaining;
    },{pid,remaining}));
  }
  await board.locator('[data-f-pool=rest] [data-f-person="'+pid+'"]').first().waitFor();
  assert.equal(reads,0,'live work must not reload future plans');
  // A broad invalidation warrants a read, but the untouched plan must stay mounted.
  await clock('07:31');
  const version=await currentVersion();
  for(const page of views){
    await page.waitForFunction(v=>daily.liveVersion>=v,version,{timeout:10000});
    assert(await page.evaluate(()=>savedPlan.isConnected&&busyCount===0));
  }

  const original=await read();
  const settings='.rt-daily-settings > summary',lineA='[data-draft-line="A"] > summary';
  const slotA='[data-draft][data-key="A#0"]';
  for(const page of views)assert.equal(await page.locator('.rt-daily-settings select, #draftClose').count(),0);
  // Collapse immediately after the first paint's rows are mounted. No more
  // controls should appear until the next open, even after several frames.
  const firstCount=await second.evaluate(async()=>{
    const panel=document.querySelector('.rt-daily-settings');
    const mounted=new Promise(resolve=>panel.addEventListener('toggle',()=>{
      const count=panel.querySelectorAll('[data-role]').length;
      panel.open=false;
      resolve(count);
    },{once:true}));
    panel.open=true;
    const count=await mounted;
    for(let i=0;i<4;i++)await new Promise(requestAnimationFrame);
    return [count,panel.querySelectorAll('[data-role]').length];
  });
  assert(firstCount[0]>0&&firstCount[0]<Object.keys(original.draft.persons).length);
  assert.equal(firstCount[1],firstCount[0]);
  await second.locator(settings).click();
  await second.locator('#draftClose').waitFor();
  await second.waitForFunction(()=>!document.querySelector('[data-draft-roles]').hasAttribute('aria-busy'));
  const roles=await second.locator('[data-role]').evaluateAll(nodes=>nodes.map(n=>[n.dataset.role,n.value]));
  assert.equal(roles.length,Object.keys(original.draft.persons).length);
  assert.equal(new Set(roles.map(([id])=>id)).size,roles.length);
  for(const [id,value] of roles)assert.equal(value,original.draft.persons[id].role);
  assert.equal(await second.locator('[data-draft]').count(),0);
  await second.locator(lineA).click();
  assert.equal(await second.locator(slotA).inputValue(),original.draft.plan.crew['A#0']);
  await second.evaluate(()=>{
    window.previousSlot=document.querySelector('[data-draft][data-key="A#0"]');
    window.previousRole=document.querySelector('.rt-daily-settings [data-role]');
  });
  assert.equal(await second.locator('[data-draft-line="B"] select').count(),0);
  await ok(await b.request.post(base+planPath,{data:{action:'draft_swap_people',source:'A#0',target:'B#0',revision:original.revision}}));
  const swapped=await read();
  for(const page of views){
    await synced(page,swapped.revision);
    assert.equal(await page.evaluate(()=>daily.data.draft.plan.crew['A#0']),original.draft.plan.crew['B#0']);
  }
  assert(await second.locator(slotA).isVisible());
  assert(await second.evaluate(()=>previousSlot.isConnected&&previousRole.isConnected),'a swap must preserve the open settings');
  assert.equal(await second.locator(slotA).inputValue(),swapped.draft.plan.crew['A#0']);
  assert.equal(await second.locator('[data-draft-line="B"] select').count(),0);
  await second.locator('[data-draft-line="B"] > summary').click();
  assert.equal(await second.locator('[data-draft][data-key="B#0"]').inputValue(),swapped.draft.plan.crew['B#0']);
  await second.locator(settings).click();
  const race=await Promise.all([save(a,swapped.revision,'20:10'),save(b,swapped.revision,'20:15')]);
  assert.deepEqual(race.map(r=>r.status()).sort(),[200,409]);
  const winner=await read();
  for(const page of views){
    await synced(page,winner.revision);
    assert.equal(await page.locator('.rt-daily-settings select, #draftClose').count(),0);
    await page.locator(settings).click();
    assert.equal(await page.locator('#draftClose').inputValue(),winner.draft.closeAt);
    await page.locator(settings).click();
  }

  // Hold an old response while another manager saves again and the observer starts editing.
  let release,arrived;
  const gate=new Promise(resolve=>release=resolve),started=new Promise(resolve=>arrived=resolve);
  await first.route('**'+planPath,async route=>{
    const response=await route.fetch();
    arrived();await gate;await route.fulfill({response});
  },{times:1});
  await ok(await save(b,winner.revision,'20:20'));
  await Promise.race([started,first.waitForTimeout(10000).then(()=>assert.fail('missing automatic draft refresh'))]);
  const mid=await read();
  await ok(await save(b,mid.revision,'20:25'));
  const latest=await read();
  await first.locator('.rt-daily-settings > summary').click();
  await first.locator('#draftClose').focus();
  assert(await first.locator('#draftClose').evaluate(input=>input===document.activeElement));
  release();
  await first.waitForFunction(()=>!daily.checking);
  assert.equal(await first.locator('#draftClose').inputValue(),winner.draft.closeAt);
  await first.evaluate(()=>document.activeElement.blur());
  await synced(first,latest.revision);
  assert.equal(await first.locator('#draftClose').inputValue(),'20:25');

  // Reject a known stale response even when the page is idle. A live update
  // may overtake both edits before the browser gets to read the latest plan.
  let resume,received;
  const blocked=new Promise(resolve=>resume=resolve),held=new Promise(resolve=>received=resolve);
  await first.route('**'+planPath,async route=>{
    const response=await route.fetch();
    received();await blocked;await route.fulfill({response});
  },{times:1});
  await first.evaluate(()=>{
    window.renderedPlans=[];
    new MutationObserver(()=>renderedPlans.push(daily.data.revision))
      .observe($app,{childList:true});
  });
  await ok(await save(b,latest.revision,'20:30'));
  await Promise.race([held,first.waitForTimeout(10000).then(()=>assert.fail('missing delayed response'))]);
  const stale=await read();
  await ok(await save(b,stale.revision,'20:35'));
  await ok(await b.request.post(base+'/api/rotation-board/act',{data:{action:'break_time',pid,remaining:8}}));
  const liveVersion=await currentVersion();
  await Promise.all([first,board].map(page=>waitVersion(page,liveVersion)));
  assert(await board.evaluate(pid=>RT.data.day.persons.find(p=>p.pid===pid).readyAt===459,pid));
  resume();
  const final=await read();
  await synced(first,final.revision);
  assert(!await first.evaluate(revision=>renderedPlans.includes(revision),stale.revision));
  assert.equal(await first.locator('#draftClose').inputValue(),'20:35');

  // No extra SSE event or manual refresh is needed after a temporary outage.
  await first.route('**'+planPath,route=>route.fulfill({status:503,json:{detail:'temporary outage'}}),{times:1});
  await ok(await save(b,final.revision,'20:40'));
  await first.waitForFunction(()=>daily.retryAt>Date.now(),null,{timeout:10000});
  assert.equal(await first.locator('#draftClose').inputValue(),'20:35');
  assert(await first.locator('[data-daily-reload]').isEnabled());
  await synced(first,(await read()).revision);
  assert.equal(await first.locator('#draftClose').inputValue(),'20:40');
  assert.equal(await first.evaluate(()=>busyCount),0);
  await first.locator('[data-daily-reload]').click();
  await first.waitForFunction(()=>!daily.loading&&!daily.error);
  // A re-opened section binds a single save to the current revision.
  assert(await first.locator('#draftClose').isVisible());
  await first.locator(settings).click();
  await first.locator(settings).click();
  const beforeSave=await read();
  let posts=0;
  first.on('request',r=>{if(r.method()==='POST'&&new URL(r.url()).pathname===planPath)posts++;});
  await first.locator('#draftClose').evaluate(input=>{
    input.value='20:45';input.dispatchEvent(new Event('change',{bubbles:true}));
  });
  await first.waitForFunction(rev=>daily.data.revision>rev&&!daily.busy&&!daily.loading,beforeSave.revision);
  await synced(second,(await read()).revision);
  assert.equal(posts,1);
  assert.equal(await second.locator('#draftClose').count(),0);
  await second.locator(settings).click();
  assert.equal(await second.locator('#draftClose').inputValue(),'20:45');

  // Save twice from the lazily mounted line, with the peer viewing that line.
  for(const page of views)await page.locator(lineA).click();
  const assigned=await first.locator(slotA).inputValue();
  assert(assigned);
  for(const value of ['',assigned]){
    const before=await read();
    await first.locator(slotA).selectOption(value);
    await first.waitForFunction(rev=>daily.data.revision>rev&&!daily.busy&&!daily.loading,before.revision);
    const saved=await read();
    assert.equal(saved.draft.plan.crew['A#0']||'',value);
    await synced(second,saved.revision);
    for(const page of views){
      assert(await page.locator(slotA).isVisible());
      assert.equal(await page.locator(slotA).inputValue(),value);
    }
  }
  assert.equal(posts,3);

  // A role change invalidates eligibility and must rebuild even an already
  // expanded line. The previous assignment and both open panels stay intact.
  const crew=(await read()).draft.plan.crew;
  const candidate=crew['B#0'];
  assert(candidate&&candidate!==assigned);
  const candidateOption=slotA+' option[value="'+candidate+'"]';
  const role='[data-role="'+candidate+'"]';
  assert.equal(await second.locator(candidateOption).count(),1);
  // A rejected selection must roll back even if the server revision is unchanged.
  const unchanged=(await read()).revision;
  await first.route('**'+planPath,route=>route.request().method()==='POST'
    ?route.fulfill({status:409,json:{detail:'rejected role edit'}}):route.continue(),{times:1});
  const recovery=first.waitForResponse(r=>new URL(r.url()).pathname===planPath&&r.request().method()==='GET');
  await first.locator(role).selectOption('excluded');
  await recovery;
  await first.waitForFunction(()=>!daily.loading&&!daily.busy);
  assert.equal(await first.locator(role).inputValue(),'rotation');
  assert.equal((await read()).revision,unchanged);
  await second.evaluate(()=>{window.oldRoleTable=document.querySelector('.rt-daily-settings table');});
  for(const value of ['excluded','rotation']){
    const before=await read();
    await ok(await b.request.post(base+planPath,{data:{action:'draft_role',pid:candidate,role:value,revision:before.revision}}));
    const changed=await read();
    for(const page of views){
      await synced(page,changed.revision);
      assert.equal(await page.locator(role).inputValue(),value);
      assert.equal(await page.locator(candidateOption).count(),value==='rotation'?1:0);
      assert(await page.locator(slotA).isVisible());
      assert.equal(await page.locator(slotA).inputValue(),assigned);
    }
  }
  assert(await second.evaluate(()=>!oldRoleTable.isConnected));

  // A control created in the last batch saves exactly once and synchronizes.
  const tail=roles.at(-1)[0];
  const lateRole='[data-role="'+tail+'"]';
  await second.locator(settings).click();
  await second.locator('[data-daily-reload]').click();
  await second.waitForFunction(()=>!daily.loading&&!document.querySelector('#draftClose'));
  await second.locator(settings).click();
  await second.locator(lateRole).waitFor({state:'attached'});
  let roleWrites=0;
  second.on('request',r=>{if(r.method()==='POST'&&new URL(r.url()).pathname===planPath)roleWrites++;});
  for(const value of ['excluded','rotation']){
    const before=await read();
    await second.locator(lateRole).selectOption(value);
    await second.waitForFunction(rev=>daily.data.revision>rev&&!daily.busy&&!daily.loading,before.revision);
    const latest=await read();
    assert.equal(latest.draft.persons[tail].role,value);
    await synced(first,latest.revision);
    assert.equal(await first.locator(lateRole).inputValue(),value);
  }
  assert.equal(roleWrites,2);

  // Switch dates during the first batch. The retired table must not receive
  // the remaining rows or leak controls into the read-only daily view.
  await second.locator(settings).click();
  await second.locator('[data-daily-reload]').click();
  await second.waitForFunction(()=>!daily.loading&&!document.querySelector('#draftClose'));
  const retired=await second.evaluate(async date=>{
    const panel=document.querySelector('.rt-daily-settings');
    const switched=new Promise(resolve=>panel.addEventListener('toggle',async()=>{
      const body=panel.querySelector('[data-draft-roles]');
      const count=body.rows.length;
      await loadDaily(date,'',false);
      for(let i=0;i<4;i++)await new Promise(requestAnimationFrame);
      resolve([count,body.rows.length,body.isConnected]);
    },{once:true}));
    panel.open=true;
    return switched;
  },today);
  assert.deepEqual(retired,[firstCount[0],firstCount[0],false]);
  assert.equal(await second.locator('[data-role]').count(),0);
  await second.locator('[data-daily-date]').selectOption(future);
  await second.waitForFunction(date=>daily.data?.date===date&&!daily.loading,future);

  // Leave both plans open across automatic publication and the first shift.
  await clock('03:30',future);
  for(const page of views){
    await page.waitForFunction(date=>daily.data.today===date&&daily.data.prestart_live&&daily.data.can_edit,future,{timeout:10000});
    assert(await page.locator('[data-daily-open-board]').isVisible());
    assert.equal(await page.evaluate(()=>daily.data.draft.closeAt),'20:45');
  }
  await clock('07:15',future);
  await board.waitForFunction(date=>RT.data.day?.date===date&&RT.data.day.status==='live',future,{timeout:10000});
  for(const page of views){
    await page.waitForFunction(()=>daily.data.frozen&&!daily.data.can_edit&&!daily.loading,null,{timeout:10000});
    assert.equal(await page.locator('[data-daily-person]').count(),0);
  }
  assert.deepEqual(errors,[]);
}

(async()=>{
  const socket=net.createServer();await new Promise(r=>socket.listen(0,'127.0.0.1',r));
  const port=socket.address().port;await new Promise(r=>socket.close(r));
  const base='http://127.0.0.1:'+port,work=fs.mkdtempSync(path.join(os.tmpdir(),'daily-sync-'));
  const server=spawn(path.join(root,'backend/.venv/Scripts/python.exe'),[path.join(__dirname,'rotation_daily_fixture.py'),work,String(port)],
    {cwd:path.join(root,'backend'),windowsHide:true,env:{...process.env,ROTATION_FORECAST_FIXTURE:'1',ROTATION_ROLE_FIXTURE:'1',ROTATION_REUPLOAD_FIXTURE:'1'}});
  let log='';server.stdout.on('data',d=>log+=d);server.stderr.on('data',d=>log+=d);
  try{
    for(let i=0;;i++){
      try{if((await fetch(base+'/health')).ok)break;}catch{}
      assert(i<120&&server.exitCode===null,log);await new Promise(r=>setTimeout(r,400));
    }
    const engine=process.env.ROTATION_DAILY_ENGINE||'edge';
    const browser=await (engine==='webkit'?webkit:engine==='firefox'?firefox:chromium).launch(engine==='edge'?{channel:'msedge',headless:true}:{headless:true});
    try{await check(browser,base,work);}finally{await browser.close();}
    console.log(engine+': live delivery, quiet draft sync, two managers, conflict, delayed read, retry and opening passed');
  }finally{server.kill();}
})().catch(e=>{console.error(e);process.exitCode=1;});

'use strict';
const assert=require('node:assert/strict'),path=require('node:path'),fs=require('node:fs'),os=require('node:os'),net=require('node:net');
const {spawn}=require('node:child_process'),{chromium,webkit}=require('./support/browser-runtime.cjs');
const root=path.resolve(__dirname,'../..'),sleep=ms=>new Promise(r=>setTimeout(r,ms));let server,browser,log='';
(async()=>{try{
 const socket=net.createServer();await new Promise(r=>socket.listen(0,'127.0.0.1',r));const port=socket.address().port;await new Promise(r=>socket.close(r));
 server=spawn(path.join(root,'backend/.venv/Scripts/python.exe'),[path.join(__dirname,'rotation_daily_fixture.py'),fs.mkdtempSync(path.join(os.tmpdir(),'rotation-early-')),String(port)],{cwd:path.join(root,'backend'),windowsHide:true,env:{...process.env,ROTATION_EARLY_POST_FIXTURE:'1'}});
 server.stdout.on('data',d=>log+=d);server.stderr.on('data',d=>log+=d);const base='http://127.0.0.1:'+port;
 for(let i=0;;i++){try{if((await fetch(base+'/health')).ok)break;}catch{}assert(i<100&&server.exitCode===null,log);await sleep(300);}
 for(const name of (process.env.ROTATION_EARLY_POST_ENGINES||'edge,webkit').split(',')){
  const [type,options]=name==='webkit'?[webkit,{}]:[chromium,{channel:'msedge'}];
  browser=await type.launch({...options,headless:true});const context=await browser.newContext({viewport:{width:390,height:844}}),page=await context.newPage();const errors=[];page.on('pageerror',e=>errors.push(e.message));
  const ok=async response=>{assert(response.ok(),await response.text());return response.json();};
  await ok(await context.request.post(base+'/api/login',{data:{employee_no:'GSMTEST01',password:'daily-fixture-2026'}}));
  await ok(await context.request.put(base+'/api/rotation-board/config',{data:{lines:[{id:'A',posts:[{name:'小C'},{name:'普通岗1'},{name:'普通岗2'}]},{id:'B',posts:[{name:'普通岗3'},{name:'快迎'},{name:'普通岗4'}]},...['D2','E'].map(id=>({id,standby:true,posts:Array.from({length:5},(_,i)=>({name:'备用'+i}))}))]}}));
  const date='2026-10-06',url=base+'/api/rotation-board/daily/'+date;
  const before=await ok(await context.request.get(url));await ok(await context.request.post(url,{data:{action:'draft_generate',revision:before.revision,confirm_regenerate:true,roster_revision:before.roster.revision}}));
  await page.goto(base+'/rotation-board');await page.locator('[data-tab=draft]').click();
  await page.locator('[data-daily-date]').selectOption(date);await page.waitForFunction(date=>daily.data?.date===date&&!daily.loading,date);
  const initial=await ok(await context.request.get(url)),pid=initial.draft.plan.crew['B#0'];assert(pid);assert.equal(initial.draft.persons[pid].start,435);
  assert(initial.draft.plan.seven['A#0']);
  const openingBadge=page.locator('[data-daily-person="A#0"] .rt-badge.p7');
  await openingBadge.waitFor({timeout:10000}).catch(async error=>{
    console.error(await page.locator('body').innerText(),errors);
    throw error;
  });
  assert.equal(await openingBadge.innerText(),'7点');
  const liveBadges=await page.evaluate(()=>{
    const post={name:'小C',open:true,seven:1,occ:'early'};
    const line={id:'A',active:true,posts:[post]};
    const person={pid:'early',name:'早班测试',start:420,end:960,state:'onpost',flags:['7点岗']};
    const saved=RT.data.day;
    RT.data.day={persons:[person]};
    try{
      const before=forecastLineCard(line,435,false).includes('rt-badge p7');
      person.flags=[];
      return [before,forecastLineCard(line,436,false).includes('rt-badge p7')];
    }finally{RT.data.day=saved;}
  });
  assert.deepEqual(liveBadges,[true,false]);
  await page.setViewportSize({width:1280,height:900});
  await page.waitForFunction(()=>document.querySelector('[data-daily-post]').draggable);
  await page.locator('[data-daily-person="B#0"]').dragTo(page.locator('[data-daily-person="A#0"]'));
  await page.getByRole('button',{name:'确认交换',exact:true}).waitFor();assert((await page.locator('#rtModal').innerText()).includes('为7点岗位'));
  await page.getByRole('button',{name:'确认交换',exact:true}).click();
  await page.waitForFunction(pid=>!daily.busy&&daily.data?.draft?.plan.crew['A#0']===pid,pid);
  const after=await ok(await context.request.get(url));assert.equal(after.draft.plan.crew['A#0'],pid);assert(!after.draft.plan.seven['A#0']);assert.equal(after.draft.persons[pid].start,435);
  await page.locator('.rt-daily-settings > summary').click();
  await page.locator('[data-draft-line="A"] > summary').click();
  assert.equal(await page.locator('[data-draft=seven][data-key="A#0"]').inputValue(),pid);
  assert(await page.locator('[data-draft=seven][data-key="A#0"] option').count()>2);
  assert.equal(await page.locator('[data-daily-rename="A#0"]').innerText(),'小C');
  assert.equal(await page.locator('[data-daily-slot="A#0"] .rt-badge.p7').count(),0);
  await page.locator('[data-daily-line="D2"]').click({button:'right'});
  await page.locator('[data-line-enable]').click();
  await page.getByRole('button',{name:'启用线路',exact:true}).waitFor();
  assert((await page.locator('#rtModal').innerText()).includes('不提前开始计时'));
  await page.getByRole('button',{name:'启用线路',exact:true}).click();
  await page.waitForFunction(()=>!daily.busy&&daily.data?.draft?.lines.find(l=>l.id==='D2')?.standby===false);
  assert.equal(await page.locator('[data-daily-person="D2#0"]').getAttribute('draggable'),'false');
  const assignedBefore=await ok(await context.request.get(url)),moved=assignedBefore.draft.plan.crew['B#1'];assert(moved);
  await page.locator('[data-daily-person="B#1"]').dragTo(page.locator('[data-daily-person="D2#0"]'));
  await page.getByRole('button',{name:'确认交换',exact:true}).click();
  await page.waitForFunction(pid=>!daily.busy&&daily.data?.draft?.plan.crew['D2#0']===pid,moved);
  await page.locator('[data-daily-line="D2"]').click({button:'right'});
  await page.locator('[data-line-disable]').click();
  await page.getByRole('button',{name:'停用线路',exact:true}).click();
  await page.waitForFunction(()=>!daily.busy&&daily.data?.draft?.lines.find(l=>l.id==='D2')?.standby===true);
  const disabled=await ok(await context.request.get(url));assert(!Object.values(disabled.draft.plan.crew).includes(moved));
  const standbySeat=page.locator('[data-daily-person="D2#0"]');
  assert.equal(await standbySeat.getAttribute('draggable'),'false');
  await standbySeat.click();
  await page.locator('[data-daily-open]').waitFor();
  assert.equal(await page.locator('[data-swap-post]').count(),0);
  await page.locator('#rtModal [data-close]').click();
  await page.locator('[data-daily-line="A"]').click();
  await page.locator('[data-line-action=transfer]').click();
  await page.locator('#rtModal [name=post_key]').selectOption(await page.evaluate(()=>daily.data.draft.lines.find(l=>l.id==='A').posts[0].key));
  await page.locator('#rtModal [name=target_line]').selectOption('E');
  await page.waitForFunction(()=>!document.querySelector('#rtModal [type=submit]').disabled);
  assert.match(await page.locator('[data-transfer-note]').innerText(),/将移回待安排区/);
  await page.locator('#rtModal [name=target_i]').selectOption('0');
  await page.waitForFunction(()=>!document.querySelector('#rtModal [type=submit]').disabled);
  assert.match(await page.locator('[data-daily-preview] .rt-transfer-moved:visible').innerText(),/未开线/);
  await page.getByRole('button',{name:'取消',exact:true}).click();
  await page.locator('[data-daily-line="E"]').click();
  await page.locator('[data-line-action=delete]').click();
  await page.locator('#rtModal [name=post]').selectOption({index:1});
  await page.getByRole('button',{name:'下一步',exact:true}).click();
  await page.getByRole('button',{name:'确认删除',exact:true}).waitFor();
  await page.getByRole('button',{name:'取消',exact:true}).click();
  assert.equal(await page.locator('#rtModal [name=post]').inputValue(),'E#0');
  await page.getByRole('button',{name:'取消',exact:true}).click();
  await page.locator('[data-daily-line="E"]').click();
  await page.locator('[data-line-enable]').click();
  await page.getByRole('button',{name:'启用线路',exact:true}).click();
  await page.waitForFunction(()=>!daily.busy&&daily.data?.draft?.lines.find(l=>l.id==='E')?.standby===false);
  await page.locator('[data-daily-line="E"]').press('Enter');
  await page.getByRole('button',{name:'停用线路',exact:true}).waitFor();await page.locator('#rtModal [data-close]').click();
  await page.locator('[data-daily-rename="A#0"]').dblclick();await page.locator('.rt-inline-post-name').fill('小C改名');await page.locator('.rt-inline-post-name').press('Enter');
  await page.waitForFunction(()=>daily.data?.draft?.lines[0].posts[0].name==='小C改名'&&!RT.editingPost);
  assert.equal(await page.locator('[data-daily-slot="A#0"] .rt-badge.p7').count(),0);
  for(const width of [320,390,1024]){await page.setViewportSize({width,height:900});assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth>innerWidth+1),false);}
  assert.deepEqual(errors,[]);console.log(name+': cross-shift early-post swap, reminder, dropdown, rename, right-click/click/keyboard line enable and disable, and narrow layout passed');await browser.close();browser=null;
 }
}finally{if(browser)await browser.close();if(server&&server.exitCode===null){server.kill();await new Promise(r=>{server.once('exit',r);setTimeout(r,4000);});}}
})().catch(e=>{console.error(e,log.slice(-2500));process.exitCode=1;});

'use strict';
// Real isolated API + browser: no production data, service or credentials.
const assert=require('node:assert/strict'),fs=require('node:fs'),path=require('node:path'),os=require('node:os'),net=require('node:net');
const {spawn}=require('node:child_process');
const {chromium,webkit,firefox}=require('./support/browser-runtime.cjs');
const root=path.resolve(__dirname,'../..');const work=fs.mkdtempSync(path.join(os.tmpdir(),'daily-ui-'));
const shots=process.env.ROTATION_DAILY_SCREENSHOTS;
let server,browser,log='';
const sleep=ms=>new Promise(r=>setTimeout(r,ms));
async function main(){try{
  const socket=net.createServer();await new Promise(r=>socket.listen(0,'127.0.0.1',r));const port=socket.address().port;await new Promise(r=>socket.close(r));
  server=spawn(path.join(root,'backend/.venv/Scripts/python.exe'),[path.join(__dirname,'rotation_daily_fixture.py'),work,String(port)],{cwd:path.join(root,'backend'),windowsHide:true,env:{...process.env,ROTATION_STANDBY_E_FIXTURE:'1'}});
  server.stdout.on('data',d=>log+=d);server.stderr.on('data',d=>log+=d);
  const base='http://127.0.0.1:'+port;
  let ready=false;for(let i=0;i<90;i++){try{if((await fetch(base+'/health')).ok){ready=true;break;}}catch{}if(server.exitCode!==null)break;await sleep(500);}assert(ready,log);
  for(const engine of (process.env.ROTATION_DAILY_ENGINES||'edge').split(',')){
    browser=await(engine==='webkit'?webkit:engine==='firefox'?firefox:chromium).launch(engine==='edge'?{channel:'msedge',headless:true}:{headless:true});
    // Reset this isolated simulator for every browser; previous runs may have advanced it.
    const context=await browser.newContext({viewport:{width:390,height:844},hasTouch:true});
    assert((await context.request.post(base+'/api/login',{data:{employee_no:'GSMTEST01',password:'daily-fixture-2026'}})).ok());
    assert((await context.request.post(base+'/__fixture/rotation-clock',{data:{action:'set',date:'2026-10-05',time:'03:30'}})).ok());
    if(engine!=='edge'){assert((await context.request.post(base+'/__fixture/rotation-draft',{data:{date:'2026-10-06'}})).ok());const fresh=await context.request.get(base+'/api/rotation-board/daily/2026-10-06').then(r=>r.json());assert((await context.request.post(base+'/api/rotation-board/daily/2026-10-06',{data:{action:'draft_generate',revision:fresh.revision,confirm_regenerate:true,roster_revision:fresh.roster.revision}})).ok());}
    const page=await context.newPage(),errors=[];page.on('pageerror',e=>errors.push(e.message));
    await page.goto(base+'/rotation-board');await page.locator('[data-tab=draft]').click();
    await page.locator('[data-daily-date]').selectOption('2026-10-06');
    await page.locator('[data-daily-person="A#0"]').waitFor({timeout:10000}).catch(async e=>{console.error(await page.locator('body').innerText(),errors);throw e;});
    async function data(){const r=await context.request.get(base+'/api/rotation-board/daily/2026-10-06');assert(r.ok());return r.json();}
    const dialog=page.getByRole('dialog');
    const firstPost=page.locator('[data-daily-person="A#0"]');
    const firstShiftEnd=firstPost.locator('time[title="下班时间"]');
    const firstPlan=(await data()).draft;
    const end=firstPlan.persons[firstPlan.plan.crew['A#0']].end;
    const endText=[Math.floor(end/60),end%60].map(value=>String(value).padStart(2,'0')).join(':');
    assert.equal(await firstShiftEnd.textContent(),endText);
    const postName=page.locator('[data-daily-post="A#0"]');
    assert.equal(await postName.evaluate(el=>el.draggable),false);
    await postName.tap();
    await dialog.locator('[data-daily-name]').waitFor();
    assert(await dialog.locator('[data-daily-open-person]').isVisible());
    assert(await dialog.locator('[data-daily-hold]').isVisible());
    await dialog.locator('[data-close]').click();
    const setOpening=async time=>{
      const before=await data();
      const res=await context.request.post(base+'/api/rotation-board/daily/2026-10-06',
        {data:{action:'draft_post',post:'A#0',change:'open',time,revision:before.revision}});
      assert(res.ok(),await res.text());
      await page.evaluate(()=>loadDaily('2026-10-06',''));
    };
    await setOpening('07:10');
    assert.match(await page.locator('[data-daily-slot="A#0"] .rt-mins').innerText(),/07:10/);
    await postName.press('Enter');
    await dialog.locator('[data-daily-close]').click();
    assert(await dialog.locator('[name=time]').evaluate(el=>el.required&&!el.checkValidity()));
    await dialog.locator('[type=submit]').click();
    assert(await dialog.isVisible());
    await dialog.locator('[data-close]').click();
    assert.equal((await data()).draft.plan.crew['A#0'],firstPlan.plan.crew['A#0']);
    await setOpening('');
    const fold=page.locator('[data-daily-toggle="A"]');
    await fold.tap();assert(!await firstPost.isVisible());
    assert.equal(await fold.getAttribute('aria-label'),'展开 A 线路');
    await fold.tap();
    assert.equal(await fold.getAttribute('aria-label'),'收起 A 线路');
    await firstShiftEnd.click();
    await dialog.getByRole('button',{name:'修改当日角色',exact:true}).waitFor();
    assert.equal(await dialog.locator('[data-daily-person-back]').count(),0);
    await dialog.locator('[data-daily-person-away]').click();
    assert.equal(await dialog.locator('[name=reason]').getAttribute('maxlength'),'500');
    await dialog.getByRole('button',{name:'取消',exact:true}).click();
    await firstShiftEnd.click();
    await dialog.locator('[data-daily-person-sick]').click();
    await dialog.getByRole('button',{name:'确认病假'}).waitFor();
    await dialog.getByRole('button',{name:'取消'}).click();
    assert.equal((await data()).draft.plan.crew['A#0'],firstPlan.plan.crew['A#0']);
    await firstPost.click();
    await dialog.getByRole('button',{name:'设置持续定岗',exact:true}).click();
    await dialog.locator('[name=reason]').fill('预排测试');
    await dialog.getByRole('button',{name:'保存定岗预排',exact:true}).click();
    await page.locator('[data-daily-slot="A#0"]').getByText('预予定岗',{exact:true}).waitFor();
    assert.equal((await data()).draft.lines[0].posts[0].draftHold.reason,'预排测试');
    const settings=page.locator('.rt-daily-settings > summary');
    const openLineA=async()=>{
      await settings.click();
      await page.locator('[data-draft-line="A"] > summary').click();
    };
    await openLineA();
    assert(await page.locator('[data-draft][data-key="A#0"]').isDisabled());
    await settings.click();
    await firstPost.click();
    assert.equal(await dialog.locator('[data-daily-person-away],[data-daily-shift],[data-daily-person-sick],[data-daily-role],[data-daily-unseat]').count(),0);
    await dialog.getByRole('button',{name:'取消预予定岗',exact:true}).click();
    await dialog.getByRole('button',{name:'确认取消',exact:true}).click();
    await page.waitForFunction(()=>!daily.busy&&!daily.loading&&!RT.loading&&!RT.modalOpen);
    const selected=(await data()).draft.plan.crew['A#0'];
    await firstPost.click();
    await dialog.getByRole('button',{name:'移回待安排区',exact:true}).click();
    await dialog.getByRole('button',{name:'确认移除',exact:true}).click();
    await page.waitForFunction(()=>!daily.busy&&!daily.loading&&!RT.loading&&!RT.modalOpen);
    assert.equal((await data()).draft.plan.crew['A#0'],undefined);
    assert.equal(await firstShiftEnd.count(),0);
    await firstPost.click();
    await dialog.getByRole('button',{name:'撤岗 / 修改撤岗时间',exact:true}).click();
    await dialog.locator('[name=time]').fill('15:00');
    await dialog.getByRole('button',{name:'保存撤岗预排',exact:true}).click();
    await page.locator('[data-daily-slot="A#0"]').getByText('15:00 撤',{exact:true}).waitFor();
    await firstPost.click();
    await dialog.getByRole('button',{name:'取消待撤岗',exact:true}).click();
    await dialog.getByRole('button',{name:'确认取消',exact:true}).click();
    await page.waitForFunction(()=>!daily.busy&&!daily.loading&&!RT.loading&&!RT.modalOpen);
    const rightPerson=page.locator(`[data-daily-pid="${selected}"]`);
    async function openRightPerson(){
      await rightPerson.evaluate(button=>{const group=button.closest('details');if(group)group.open=true;});
      await rightPerson.click();
    }
    for(const role of ['op','rotation']){
      await openRightPerson();
      await dialog.getByRole('button',{name:'修改当日角色',exact:true}).click();
      await dialog.locator('[name=role]').selectOption(role);
      await dialog.getByRole('button',{name:'保存角色',exact:true}).click();
      await page.waitForFunction(()=>!daily.busy&&!daily.loading&&!RT.loading&&!RT.modalOpen);
      assert.equal((await data()).draft.persons[selected].role,role);
    }
    await openRightPerson();
    await dialog.getByRole('button',{name:'安排到岗位',exact:true}).click();
    assert.equal(await dialog.locator('[name=target]').inputValue(),'');
    await dialog.locator('[name=target]').selectOption('A#0');
    await dialog.locator('[name=group]').selectOption({label:'线路 B'});
    assert.equal(await dialog.locator('[name=target]').inputValue(),'');
    await dialog.locator('[name=group]').selectOption({label:'线路 A'});
    await dialog.locator('[name=target]').selectOption('A#0');
    await dialog.getByRole('button',{name:'下一步',exact:true}).click();
    await dialog.getByRole('button',{name:'取消',exact:true}).click();
    assert.equal(await dialog.locator('[name=target]').inputValue(),'A#0');
    await dialog.getByRole('button',{name:'下一步',exact:true}).click();
    await dialog.getByRole('button',{name:'确认交换',exact:true}).click();
    await page.waitForFunction(()=>!daily.busy&&!daily.loading&&!RT.loading&&!RT.modalOpen);
    assert.equal((await data()).draft.plan.crew['A#0'],selected);
    await page.setViewportSize({width:1440,height:900});
    await page.waitForFunction(()=>document.querySelector('[data-daily-post]').draggable);
    await postName.click();await dialog.getByRole('heading',{name:'预排撤岗'}).waitFor();
    await dialog.locator('[data-close]').click();
    await postName.press('F2');await page.locator('.rt-inline-post-name').press('Escape');
    async function choose(a,b){
      await page.waitForFunction(()=>!daily.busy&&!daily.loading&&!RT.loading&&!RT.modalOpen);
      await page.evaluate(()=>new Promise(resolve=>requestAnimationFrame(()=>requestAnimationFrame(resolve))));
      const source=page.locator(`[data-daily-person="${a}"]`),target=page.locator(`[data-daily-person="${b}"]`);
      assert(await source.isEnabled()&&await target.isEnabled(),'Swap controls must be ready after the date/board refresh');
      await source.dragTo(target);
      await page.getByRole('button',{name:'确认交换',exact:true}).click();
      await page.waitForFunction(()=>!daily.busy&&!daily.loading&&!RT.loading);
    }
    // Post clicks remain available for drag; double-click enters inline rename,
    // without accidentally opening a swap dialog on the second click.
    let renameWrites=0;
    page.on('request',request=>{if(request.method()==='POST'&&request.postDataJSON()?.action==='draft_rename_post')renameWrites++;});
    const originalName=await page.locator('[data-daily-rename="A#0"]').textContent();
    await page.locator('[data-daily-rename="A#0"]').dblclick();
    await page.getByRole('textbox',{name:'岗位名称',exact:true}).fill('预排入口新名称');
    assert.equal(await page.locator('#rtModal [role=dialog]').count(),0);
    await page.getByRole('textbox',{name:'岗位名称',exact:true}).press('Enter');
    await page.waitForFunction(()=>!daily.busy&&!daily.loading&&!RT.editingPost&&document.querySelector('[data-daily-rename="A#0"]')?.textContent==='预排入口新名称');
    assert.equal((await data()).draft.lines[0].posts[0].name,'预排入口新名称');
    assert.equal(renameWrites,1,'Enter/blur submitted the same rename twice');
    await page.locator('[data-daily-rename="A#0"]').dblclick();
    await page.getByRole('textbox',{name:'岗位名称',exact:true}).fill('不保存的名称');
    await page.getByRole('textbox',{name:'岗位名称',exact:true}).press('Escape');
    assert.equal(await page.locator('[data-daily-rename="A#0"]').textContent(),'预排入口新名称');
    assert.equal(renameWrites,1,'Escape saved a cancelled edit');
    await page.locator('[data-daily-rename="A#0"]').dblclick();
    await page.getByRole('textbox',{name:'岗位名称',exact:true}).fill(originalName);
    await page.locator('.rt-daily h2').click();
    await page.waitForFunction(name=>!daily.busy&&!daily.loading&&!RT.editingPost&&document.querySelector('[data-daily-rename="A#0"]')?.textContent===name,originalName);
    assert.equal(renameWrites,2,'blur must save exactly once');
    let before=await data();await choose('A#0','B#0');
    await openLineA();
    await page.waitForFunction(pid=>document.querySelector('[data-draft][data-key="A#0"]')?.value===pid,before.draft.plan.crew['B#0']);
    await settings.click();
    let after=await data();assert.equal(after.draft.plan.crew['A#0'],before.draft.plan.crew['B#0']);
    assert.equal(after.draft.plan.crew['B#0'],before.draft.plan.crew['A#0']);
    if(engine==='edge'){
      await page.locator('[data-daily-post="A#0"]').dragTo(page.locator('[data-daily-post="A#1"]'));
      await dialog.locator('[name=swapMode]').selectOption('with_people');
      await page.getByRole('button',{name:'确认交换',exact:true}).click();
      await page.waitForFunction(()=>document.querySelector('[data-daily-post="A#0"]')?.textContent==='安全观察');
      await page.waitForFunction(()=>!daily.busy&&!daily.loading&&!RT.loading);
      // Real touch events with pointer capture and drop hit testing.
      await page.setViewportSize({width:390,height:1200});
      const source=page.locator('[data-daily-person="A#0"]'),target=page.locator('[data-daily-person="A#1"]');
      await source.evaluate(el=>el.scrollIntoView({block:'center',behavior:'instant'}));
      const start=await source.boundingBox(),point=await target.boundingBox();
      const cdp=await context.newCDPSession(page);
      const beforeTouch=await data();
      await cdp.send('Input.dispatchTouchEvent',{type:'touchStart',touchPoints:[{x:start.x+20,y:start.y+20}]});
      for(let step=1;step<=5;step++){
        const x=start.x+20+(point.x-start.x)*step/5,y=start.y+20+(point.y-start.y)*step/5;
        await cdp.send('Input.dispatchTouchEvent',{type:'touchMove',touchPoints:[{x,y}]});
      }
      await cdp.send('Input.dispatchTouchEvent',{type:'touchEnd',touchPoints:[]});
      assert.equal(await dialog.count(),0);
      assert.equal((await data()).revision,beforeTouch.revision);
      await source.tap();
      await dialog.locator('[data-daily-exchange]').tap();
      await dialog.locator('[name=group]').selectOption({label:'线路 A'});
      await dialog.locator('[name=target]').selectOption('A#1');
      await dialog.getByRole('button',{name:'下一步'}).tap();
      const confirm=page.getByRole('button',{name:'确认交换',exact:true});
      const [saved]=await Promise.all([
        page.waitForResponse(r=>r.request().method()==='POST'&&r.url().endsWith('/daily/2026-10-06')&&r.request().postDataJSON()?.action==='draft_swap_people'),
        confirm.tap()
      ]);
      assert(saved.ok());await page.waitForFunction(()=>!daily.busy&&!daily.loading&&!RT.loading&&!RT.modalOpen);
      const afterTouch=await data();
      assert.equal(afterTouch.revision,beforeTouch.revision+1);
      assert.equal(afterTouch.draft.plan.crew['A#0'],beforeTouch.draft.plan.crew['A#1']);
      assert.equal(afterTouch.draft.plan.crew['A#1'],beforeTouch.draft.plan.crew['A#0']);
      await cdp.detach();
    }
    for(const width of [320,360,390,430,768,1440]){
      await page.setViewportSize({width,height:900});
      assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth>innerWidth+1),false,engine+' overflow '+width);
      assert(await page.locator('.rt-daily-slot button,[data-daily-date]').evaluateAll(nodes=>nodes.every(n=>n.getBoundingClientRect().height>=43)),engine+' touch target '+width);
    }
    if(shots){fs.mkdirSync(shots,{recursive:true});await page.setViewportSize({width:390,height:844});await page.locator('#toast').evaluate(el=>el.classList.remove('show'));await page.screenshot({path:path.join(shots,engine+'-daily-mobile.png'),fullPage:true});await page.locator('.rt-daily').screenshot({path:path.join(shots,engine+'-daily-calendar.png')});await page.setViewportSize({width:1440,height:1000});await page.screenshot({path:path.join(shots,engine+'-daily-desktop.png'),fullPage:true});}
    // A stale editor must not overwrite another operator's saved plan.
    before=await data();
    const staleWrite=page.waitForResponse(response=>response.url().endsWith('/daily/2026-10-06')&&
      response.request().method()==='POST'&&response.request().postDataJSON()?.action==='draft_swap_people');
    const conflictRoute=async route=>{
      if(route.request().method()!=='POST'||route.request().postDataJSON()?.action!=='draft_swap_people')return route.fallback();
      const payload=route.request().postDataJSON();
      assert.equal(payload.revision,before.revision);
      assert((await context.request.post(base+'/api/rotation-board/daily/2026-10-06',{data:{action:'draft_close',revision:before.revision,close:'20:00'}})).ok());
      await route.continue();
    };
    await page.route('**/daily/2026-10-06',conflictRoute);
    await choose('A#0','B#0');
    assert.equal((await staleWrite).status(),409);
    await page.unroute('**/daily/2026-10-06',conflictRoute);
    await page.waitForFunction(()=>daily.data?.draft?.closeAt==='20:00'&&!daily.loading&&!daily.busy);
    await settings.click();
    assert.equal(await page.locator('#draftClose').inputValue(),'20:00');
    await settings.click();
    after=await data();assert.deepEqual(after.draft.plan,before.draft.plan,'stale write changed assignments');
    const originalPosts=after.draft.lines[0].posts.map(post=>post.key);
    const vacantIndex=originalPosts.length;
    assert((await context.request.post(base+'/api/rotation-board/daily/2026-10-06',{data:{action:'draft_post_create',line:'A',i:vacantIndex,name:'机动引导',revision:after.revision}})).ok());
    await page.locator('[data-daily-reload]').click();
    const vacant=page.locator(`[data-daily-person="A#${vacantIndex}"]`);
    await vacant.waitFor();
    assert.equal(await vacant.evaluate(el=>el.draggable),false);
    await vacant.click();
    await dialog.getByRole('button',{name:'删除空岗',exact:true}).click();
    assert.match(await dialog.innerText(),/机动引导/);
    await dialog.getByRole('button',{name:'确认删除',exact:true}).click();
    await page.waitForFunction(()=>!daily.busy&&!daily.loading&&!RT.modalOpen);
    assert.deepEqual((await data()).draft.lines[0].posts.map(post=>post.key),originalPosts);
    // Execute both transfer directions through the line menu and verify stable post identities.
    const waitSaved=()=>page.waitForFunction(()=>!daily.busy&&!daily.loading&&!RT.modalOpen);
    async function transfer(from,to){
      await page.locator(`[data-daily-line="${from}"]`).click();
      await dialog.locator('[data-line-action=transfer]').click();
      const current=await data();
      await dialog.locator('[name=post_key]').selectOption(current.draft.lines.find(l=>l.id===from).posts[0].key);
      await dialog.locator('[name=target_line]').selectOption(to);
      await dialog.locator('[name=target_i]').selectOption('0');
      await page.waitForFunction(()=>!document.querySelector('#rtModal [type=submit]').disabled);
      assert.equal((await data()).revision,current.revision);
      assert.equal(await dialog.locator('[data-daily-preview] .rt-task-line').count(),4);
      assert.equal(await dialog.locator('[data-daily-preview] .rt-transfer-moved:visible').count(),1);
      await dialog.getByRole('button',{name:'确认移岗'}).click();
      await waitSaved();
    }
    const original=(await data()).draft;
    await transfer('A','B');
    const moved=(await data()).draft;
    assert.equal(moved.lines[1].posts[0].key,original.lines[0].posts[0].key);
    assert.equal(moved.plan.crew['B#0'],original.plan.crew['A#0']);
    await transfer('B','A');
    assert.deepEqual((await data()).draft.plan,original.plan);
    await firstPost.dragTo(page.locator('[data-daily-return]'));
    await dialog.getByRole('button',{name:'确认移除',exact:true}).waitFor();
    await dialog.getByRole('button',{name:'取消',exact:true}).click();
    await firstPost.dragTo(page.locator('[data-daily-pool=meal]'));
    await dialog.getByRole('button',{name:'确认移动'}).click();
    await waitSaved();
    const mealPid=original.plan.crew['A#0'];
    assert.equal((await data()).draft.persons[mealPid].initialPool,'meal');
    await page.locator('[data-daily-pool=meal] [data-daily-pid="'+mealPid+'"]').dragTo(firstPost);
    await dialog.getByRole('button',{name:'确认交换'}).click();
    await waitSaved();
    assert.equal((await data()).draft.plan.crew['A#0'],mealPid);
    await firstPost.dragTo(page.locator('.rt-daily-board .rt-others'));
    await dialog.getByRole('button',{name:'确认移动',exact:true}).click();
    await waitSaved();
    assert.equal((await data()).draft.plan.crew['A#0'],undefined);
    await page.locator('[data-daily-pool=other] [data-daily-pid="'+mealPid+'"]').waitFor({state:'attached'});
    await page.locator('[data-daily-post="A#0"]').dragTo(page.locator('[data-daily-post="A#1"]'));
    assert.equal(await dialog.locator('[name=swapMode]').inputValue(),'posts');
    await dialog.getByRole('button',{name:'确认交换'}).click();
    await waitSaved();
    const onlyPosts=(await data()).draft;
    assert.equal(onlyPosts.lines[0].posts[1].key,original.lines[0].posts[0].key);
    assert.equal(onlyPosts.plan.crew['A#1'],original.plan.crew['A#1']);
    // Empty slot: desktop click withdraws, Enter reopens, a pending addition can be cancelled.
    await firstPost.click();
    await dialog.locator('[data-swap-post]').click();
    await dialog.locator('[name=target]').waitFor();
    await dialog.locator('[data-close]').click();
    await postName.click();
    await dialog.getByRole('button',{name:'保存撤岗预排'}).click();
    await waitSaved();
    assert((await data()).draft.lines[0].posts[0].draftClosed);
    await page.locator('[data-daily-line="A"]').click();
    await dialog.locator('[data-line-action=open]').click();
    await dialog.locator('[name=post]').selectOption('create');
    assert(await dialog.locator('[name=name]').isVisible());
    await dialog.locator('[name=post]').selectOption('A#0');
    assert(await dialog.locator('[name=name]').isHidden());
    assert.equal(await dialog.locator('[name=day_offset] option').count(),3);
    await dialog.getByRole('button',{name:'取消',exact:true}).click();
    await postName.press('Enter');
    await dialog.locator('[name=time]').fill('23:59');
    const [invalid]=await Promise.all([
      page.waitForResponse(r=>r.request().method()==='POST'&&r.url().endsWith('/daily/2026-10-06')),
      dialog.getByRole('button',{name:'保存加岗预排'}).click()
    ]);
    assert.equal(invalid.status(),400);
    await page.waitForFunction(()=>!daily.busy);
    assert.match(await dialog.locator('[name=time]').inputValue(),/^23:59(:00)?$/);
    await dialog.locator('[name=time]').fill('08:20');
    await dialog.getByRole('button',{name:'保存加岗预排'}).click();
    await waitSaved();
    await postName.click();
    assert.match(await dialog.innerText(),/关联的撤岗时间/);
    await dialog.getByRole('button',{name:'确认取消'}).click();
    await waitSaved();
    assert.equal((await data()).draft.lines[0].posts[0].openAt,null);
    await postName.click();
    await dialog.getByRole('button',{name:'保存加岗预排'}).click();
    await waitSaved();
    const unseated=original.plan.crew['A#0'];
    assert(unseated);
    const reserve=page.locator(`[data-daily-pid="${unseated}"]`);
    await reserve.evaluate(el=>{const group=el.closest('details');if(group)group.open=true;});
    await reserve.dragTo(firstPost);
    await dialog.getByRole('button',{name:'确认交换'}).click();
    await waitSaved();
    assert.equal((await data()).draft.plan.crew['A#0'],unseated);
    const historicalBefore=await context.request.get(base+'/api/rotation-board/daily/2026-10-04').then(r=>r.json());
    await page.locator('[data-daily-date]').selectOption('2026-10-04');await page.getByRole('heading',{name:'2026-10-04 · 开班安排回顾'}).waitFor();
    await page.getByRole('heading',{name:'2026-10-04 · 开班安排回顾'}).waitFor();assert.equal(await page.locator('[data-daily-person]').count(),0);
    assert.equal(await page.locator('[data-daily-pid]').count(),0);
    const historicalAfter=await context.request.get(base+'/api/rotation-board/daily/2026-10-04').then(r=>r.json());
    assert.equal(historicalBefore.revision,historicalAfter.revision,'history modified live state');
    // Today's enabled plan mirrors the live board. Edits go through the board.
    assert((await context.request.post(base+'/__fixture/rotation-clock',{data:{action:'set',date:'2026-10-06',time:'00:55'}})).ok());
    await page.evaluate(()=>RT.load());
    await page.locator('[data-daily-date]').selectOption('2026-10-06');
    await page.locator('[data-daily-person="A#0"]').waitFor();
    assert((await context.request.post(base+'/__fixture/rotation-clock',{data:{action:'set',date:'2026-10-06',time:'01:00'}})).ok());
    await page.evaluate(()=>RT.load());
    await page.locator('[data-daily-open-board]').waitFor();
    before=await data();assert(before.can_edit&&before.prestart_live);
    const dailyLines=await page.locator('.rt-lines .rt-line').allTextContents();
    const pools=()=>page.locator('.rt-pool .rt-sect').evaluateAll(sections=>sections.map(section=>[
      section.querySelector('h2').firstChild.textContent.trim(),
      section.querySelector('.rt-n').textContent,
      [...section.querySelectorAll('.rt-chip')].map(chip=>chip.querySelector('.rt-forecast-name')?.textContent),
    ]));
    const dailyPools=await pools();
    const boardControls=await page.locator('.rt-board [draggable],.rt-board [data-f-head],.rt-board button')
      .evaluateAll(controls=>controls.map(control=>control.outerHTML));
    assert.deepEqual(boardControls,[]);
    await page.locator('[data-daily-open-board]').click();
    await page.locator('[data-f-head="B"]').waitFor();
    assert.deepEqual(await page.locator('.rt-lines .rt-line').allTextContents(),dailyLines);
    assert.deepEqual(await pools(),dailyPools);
    const eHead=page.locator('[data-f-head="E"]');
    const ePosts=page.locator('[data-f-slot^="E#"] .rt-pn');
    assert.match(await eHead.innerText(),/未开线/);
    assert.equal(await ePosts.count(),0);
    await eHead.press('Enter');
    await dialog.getByRole('button',{name:'启用线路',exact:true}).click();
    await dialog.getByRole('button',{name:'启用',exact:true}).click();
    await ePosts.first().waitFor();
    assert.deepEqual(await ePosts.allTextContents(),['队末','城内巡视']);
    const opened=(await data()).day.lines.find(line=>line.id==='E');
    assert(opened.active&&opened.posts.every(post=>post.open&&!post.occ));
    await eHead.click();
    await dialog.getByRole('button',{name:'停用线路',exact:true}).click();
    await dialog.getByRole('button',{name:'停用',exact:true}).click();
    await eHead.getByText('未开线',{exact:true}).waitFor();
    assert.equal(await ePosts.count(),0);
    await page.evaluate(()=>{
      const transfer=new DataTransfer();
      const source=document.querySelector('[data-f-slot="A#0"] [data-f-drag]');
      const target=document.querySelector('[data-f-slot="B#0"]');
      source.dispatchEvent(new DragEvent('dragstart',{bubbles:true,cancelable:true,dataTransfer:transfer}));
      target.dispatchEvent(new DragEvent('drop',{bubbles:true,cancelable:true,dataTransfer:transfer}));
    });
    await page.getByRole('button',{name:'确认交换',exact:true}).click();
    await page.waitForFunction(()=>!RT.modalOpen);
    after=await data();
    const liveBoard=await context.request.get(base+'/api/rotation-board/board').then(r=>r.json());
    assert.deepEqual(after.day,liveBoard.day);
    assert.equal(after.draft.plan.crew['B#0'],before.draft.plan.crew['A#0']);
    assert.equal(after.draft.plan.crew['A#0'],before.draft.plan.crew['B#0']);
    assert(after.day.persons.every(person=>person.lineStart==null));
    await page.locator('[data-opening-settings]').click();
    await dialog.locator('#draftClose').evaluate(input=>{input.value='21:05';input.dispatchEvent(new Event('change',{bubbles:true}));});
    await page.waitForFunction(()=>!RT.modalOpen);
    assert.equal((await data()).day.closeAt,'21:05');
    await page.locator('[data-opening-settings]').click();
    await dialog.locator('[data-opening-post]').selectOption('A#0');
    await dialog.getByRole('button',{name:'设置持续定岗',exact:true}).click();
    await dialog.getByRole('button',{name:'保存定岗预排',exact:true}).click();
    await page.waitForFunction(()=>!RT.modalOpen);
    assert.equal((await data()).day.lines[0].posts[0].plannedHold,true);
    await page.locator('[data-tab=draft]').click();
    await page.locator('[data-daily-open-board]').waitFor();
    await page.waitForFunction(()=>!daily.loading);
    assert.equal(await page.locator('.rt-lines .rt-line').first().locator('.rt-post-name').first().innerText(),after.day.lines[0].posts[0].occName);
    assert.equal(await page.locator('.rt-lines').getByText('预予定岗',{exact:true}).count(),1);
    await page.locator('[data-daily-open-board]').click();
    await page.locator('[data-opening-settings]').click();
    await dialog.locator('[data-opening-post]').selectOption('A#0');
    await dialog.getByRole('button',{name:'取消预予定岗',exact:true}).click();
    await dialog.getByRole('button',{name:'确认取消',exact:true}).click();
    await page.waitForFunction(()=>!RT.modalOpen);
    assert.equal((await data()).day.lines[0].posts[0].plannedHold,undefined);
    await page.locator('[data-f-head="B"]').click();
    await page.getByRole('button',{name:'停用线路',exact:true}).click();
    const stop=page.getByRole('button',{name:'停用',exact:true});
    await stop.waitFor();
    assert.match(await page.locator('#rtModal').innerText(),/当天的预排人员/);
    assert((await context.request.post(base+'/__fixture/rotation-clock',{data:{action:'set',date:'2026-10-06',time:'07:15'}})).ok());
    const rejected=page.waitForResponse(r=>new URL(r.url()).pathname==='/api/rotation-board/act'&&r.request().method()==='POST');
    await stop.click();
    assert.equal((await rejected).status(),409);
    await page.evaluate(()=>closeModal());
    const startedBoard=await context.request.get(base+'/api/rotation-board/board').then(r=>r.json());
    assert.equal(startedBoard.day.lines.find(l=>l.id==='B').active,true);
    await page.locator('[data-tab=draft]').click();
    await page.evaluate(async()=>{await RT.load();RT.render(true);});
    await page.getByRole('heading',{name:'2026-10-06 · 开班安排回顾'}).waitFor();
    const frozen=await data();assert(frozen.frozen&&!frozen.can_edit);assert.equal(frozen.opening_source,'opening');
    assert.equal(await page.locator('[data-daily-person]').count(),0);
    assert.equal(await page.locator('.rt-daily-board [draggable=true]').count(),0);
    assert.equal(await page.locator('[data-daily-rename]').count(),0);
    assert.equal(await page.locator('.rt-daily-board [data-f-person]').count(),0);
    assert((await context.request.post(base+'/__fixture/rotation-clock',{data:{action:'set',date:'2026-10-06',time:'12:30'}})).ok());
    await context.request.get(base+'/api/rotation-board/board');
    assert.deepEqual((await data()).day,frozen.day,'opening changed after later shift');
    // Frozen live history ignores later live-board version changes.
    let dailyReads=0;
    page.on('request',request=>{if(request.method()==='GET'&&new URL(request.url()).pathname==='/api/rotation-board/daily/2026-10-06')dailyReads++;});
    const frozenReads=dailyReads;
    await page.evaluate(()=>{RT.data.version++;RT.render(false);});
    await page.waitForFunction(()=>!daily.loading);
    assert.equal(dailyReads,frozenReads);
    // An unpublished draft can still be reviewed and published after the first start.
    assert((await context.request.post(base+'/__fixture/rotation-draft',{data:{date:'2026-10-06'}})).ok());
    await page.locator('[data-daily-reload]').click();
    await page.waitForFunction(()=>daily.data?.can_edit&&daily.data.can_publish&&!daily.data.frozen&&!daily.loading);
    await page.evaluate(async()=>{await RT.load();});
    await page.waitForFunction(()=>!daily.loading);
    assert(await page.evaluate(()=>nowMin()>=daily.data.first_start));
    assert(await page.locator('[data-daily-person]').count()>0);
    const draftReads=dailyReads;
    for(let i=0;i<4;i++){
      await page.evaluate(()=>RT.render(true));
      await page.waitForFunction(()=>!daily.loading);
      assert.equal(dailyReads,draftReads,'unpublished draft refetched on a clock render');
      assert(await page.locator('.rt-daily-board').isVisible());
      assert.equal(await page.getByText('正在读取班表…',{exact:true}).count(),0);
    }
    // A formal board member can read the board, while planning is manager-only.
    await context.request.post(base+'/api/logout');
    assert((await context.request.post(base+'/api/login',{data:{employee_no:'CMTEST01',password:'daily-fixture-2026'}})).ok());
    assert((await context.request.get(base+'/api/rotation-board/board')).ok());
    assert.equal((await context.request.get(base+'/api/rotation-board/daily?month=2026-10')).status(),403);
    assert.equal((await context.request.post(base+'/api/rotation-board/daily/2026-10-06',{data:{action:'draft_generate',revision:after.revision}})).status(),403);
    assert.deepEqual(errors,[]);console.log(engine+': daily calendar, future plan, swaps, stale editor, history, automatic opening freeze, unpublished-draft refresh stability, permission and six widths passed');
    await browser.close();browser=null;
  }
}finally{if(browser)await browser.close();if(server){server.kill();await Promise.race([new Promise(r=>server.once('exit',r)),sleep(5000)]);}/* Keep the isolated DB as diagnostic evidence; never delete across shells. */}}
main().catch(e=>{console.error(e);process.exitCode=1;});

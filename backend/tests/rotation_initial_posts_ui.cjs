'use strict';
// Daily generation, supervisor board and lounge display against one isolated HTTP fixture.
const assert=require('node:assert/strict'),fs=require('node:fs'),path=require('node:path');
const net=require('node:net'),os=require('node:os'),{spawn}=require('node:child_process');
const {chromium}=require('./support/browser-runtime.cjs');
const backend=path.resolve(__dirname,'..');
const out=process.env.ROTATION_INITIAL_SCREENSHOTS;
const layoutErrors=[];
const sleep=ms=>new Promise(resolve=>setTimeout(resolve,ms));
async function ok(response){
  response=await response;
  assert(response.ok(),(await response.text()).slice(0,300));
  return response.json();
}
async function check(page,label,width,height){
  await page.setViewportSize({width,height});
  await page.waitForFunction(()=>document.querySelectorAll('.rt-lines .rt-post').length===37);
  if(label==='board')await page.waitForFunction(()=>!!document.querySelector('[data-f-toggle-line]')===forecastPhoneBoard());
  await page.evaluate(async()=>{await document.fonts.ready;await new Promise(r=>requestAnimationFrame(()=>requestAnimationFrame(r)));});
  const metrics=await page.evaluate(()=>{
    const root=document.querySelector('.rt-lines');
    const rect=node=>node.getBoundingClientRect(),errors=[],cards=[];
    for(const line of root.querySelectorAll('.rt-line')){
      const id=line.querySelector('.rt-lid').textContent.trim();
      const posts=[...line.querySelectorAll('.rt-post')];
      const spaces=[...line.querySelectorAll('.rt-post-space')];
      if(id==='E'){
        if(spaces.length||posts.length)errors.push('collapsed E');
        continue;
      }
      const rows=[...posts,...spaces],first=rect(rows[0]);
      if(rows.length!==5||spaces.length!==Number(['A1','D1','D2'].includes(id)))errors.push(id+' count');
      if(id==='D2'&&innerWidth>=1600){
        const label=posts.at(-1).querySelector('.rt-pn'),range=document.createRange();
        range.selectNodeContents(label);
        if(label.textContent!=='商店大出口'||range.getClientRects().length!==1)errors.push('D2 last label');
      }
      for(const row of rows){
        const box=rect(row);
        if(!box.width||!box.height||Math.abs(box.width-first.width)>1||Math.abs(box.height-first.height)>1)errors.push([id,'size',first.height,box.height]);
        if(getComputedStyle(row).borderBottomWidth!=='1px')errors.push(id+' divider');
        if(row.scrollWidth>row.clientWidth+1||row.scrollHeight>row.clientHeight+1)errors.push([id,'overflow',row.innerText]);
        if(row.matches('.rt-post-space')&&(row.hasAttribute('data-f-slot')||row.hasAttribute('data-daily-slot')||
              row.children.length||getComputedStyle(row).pointerEvents!=='none'||row.getAttribute('aria-hidden')!=='true'))errors.push(id+' interactive blank');
        const timing=row.querySelector('.rt-mins');
        if(timing&&timing.textContent.startsWith('待加')){
          const person=rect(row.querySelector('.rt-who-name')),time=rect(timing);
          if(person.right>time.left+1||Math.abs(person.y+person.height/2-time.y-time.height/2)>1)errors.push(id+' schedule');
        }
      }
      const top=rect(line).top,bottom=rect(rows.at(-1)).bottom;
      const adjacent=cards.find(card=>Math.abs(top-card.top)<1);
      if(adjacent&&Math.abs(adjacent.bottom-bottom)>1)errors.push([id,'baseline',bottom,adjacent.bottom]);
      cards.push({id,top,bottom,height:first.height});
    }
    if(document.documentElement.scrollWidth>innerWidth+1)errors.push('horizontal scrollbar');
    const {left,top,width,height}=rect(root);
    return {cards,errors,clip:{x:left+scrollX,y:top+scrollY,width,height}};
  });
  if(out&&width>=1280){
    fs.mkdirSync(out,{recursive:true});
    await page.screenshot({path:path.join(out,label+'-'+width+'.png'),clip:metrics.clip,fullPage:true,animations:'disabled'});
  }
  console.log(label,width,metrics.cards.map(x=>Math.round(x.height)).join(','));
  if(metrics.errors.length)console.error(metrics.errors);
  assert.equal(metrics.cards.length,8);
  if(metrics.errors.length)layoutErrors.push([label,width,metrics.errors]);
}
async function main(){
  const socket=net.createServer();
  await new Promise(r=>socket.listen(0,'127.0.0.1',r));
  const port=socket.address().port;await new Promise(r=>socket.close(r));
  const base='http://127.0.0.1:'+port;
  const work=fs.mkdtempSync(path.join(os.tmpdir(),'rotation-initial-'));
  const server=spawn(path.join(backend,'.venv/Scripts/python.exe'),[path.join(__dirname,'rotation_daily_fixture.py'),work,String(port)],
      {cwd:backend,windowsHide:true,env:{...process.env,PYTHONUTF8:'1',ROTATION_INITIAL_POSTS_FIXTURE:'1'}});
  let log='',browser;
  server.stdout.on('data',b=>log+=b);server.stderr.on('data',b=>log+=b);
  try{
    for(let i=0;;i++){
      try{if((await fetch(base+'/health')).ok)break;}catch{}
      assert(i<125&&server.exitCode===null,log.slice(-1500));await sleep(300);
    }
    browser=await chromium.launch({channel:'msedge',headless:true});
    const manager=await browser.newContext({viewport:{width:1600,height:1100}});
    const lounge=await browser.newContext({viewport:{width:1920,height:1080}});
    await ok(manager.request.post(base+'/api/login',{data:{employee_no:'GSMTEST01',password:'daily-fixture-2026'}}));
    await ok(lounge.request.post(base+'/api/login',{data:{employee_no:'6666666',password:'1243'}}));
    const daily=await manager.newPage(),board=await manager.newPage(),screen=await lounge.newPage(),errors=[];
    for(const page of [daily,board,screen])page.on('pageerror',e=>errors.push(e.message));
    await daily.goto(base+'/rotation-board');
    await daily.locator('[data-tab=draft]').click();
    await daily.locator('[data-daily-slot="A1#4"]').waitFor();
    await daily.locator('[data-daily-date]').selectOption('2026-12-30');
    await daily.waitForFunction(()=>daily.data?.date==='2026-12-30'&&!daily.loading);
    await check(daily,'migrated',1600,1100);
    assert.equal(await daily.locator('[data-daily-post="D2#0"]').innerText(),'河马池');
    assert.equal(await daily.locator('[data-daily-post="D1#0"]').innerText(),'铁A');
    assert.equal(await daily.locator('[data-daily-post="D1#2"]').innerText(),'下客1');
    assert.match(await daily.locator('[data-daily-slot="D1#0"]').innerText(),/示例40/);
    assert.match(await daily.locator('[data-daily-slot="D2#0"]').innerText(),/示例38/);
    for(const pid of ['9500036','9500038']){
      assert.equal(await daily.locator(`.rt-others [data-daily-pid="${pid}"]`).count(),1);
    }
    await daily.locator('[data-daily-date]').selectOption('2026-12-29');
    await daily.waitForFunction(()=>daily.data?.date==='2026-12-29'&&!daily.loading);
    const url=base+'/api/rotation-board/daily/2026-12-29';
    assert.deepEqual(await daily.locator('.rt-lines .rt-has-plan-time .rt-mins').allTextContents(),['待加 08:30','待加 08:30','待加 08:15']);
    assert.equal(await daily.locator('[data-daily-post="D2#3"]').innerText(),'商店大出口');
    for(const [w,h] of [[1600,1100],[1440,900],[1280,900],[1024,768],[768,1024],[390,844],[320,700]])await check(daily,'daily',w,h);
    const toggle=daily.locator('[data-daily-toggle=A1]');
    await toggle.click();
    assert.equal(await daily.locator('.rt-daily-folded :is(.rt-post,.rt-post-space):visible').count(),0);
    await toggle.click();
    const revision=(await ok(manager.request.get(url))).revision;
    await ok(manager.request.post(url,{data:{revision,action:'draft_post',post:'B1#4',change:'close',cancel_opening:true}}));
    const next=await ok(manager.request.get(url));
    assert(next.draft.plan.crew['C1#3']);
    await ok(manager.request.post(url,{data:{revision:next.revision,action:'draft_post',post:'C1#3',change:'close'}}));
    await daily.locator('[data-daily-reload]').click();
    await daily.locator('[data-daily-slot="B1#4"].rt-unopened').waitFor();
    await daily.locator('[data-daily-slot="C1#3"].rt-unopened').waitFor();
    await daily.waitForFunction(()=>!daily.loading&&!daily.busy);
    await check(daily,'withdrawn',1600,1100);
    await daily.close();
    const priorUrl=base+'/api/rotation-board/daily/2026-12-28';
    const prior=await ok(manager.request.get(priorUrl));
    await ok(manager.request.post(priorUrl,{data:{revision:prior.revision,action:'publish'}}));
    const clock=time=>ok(manager.request.post(base+'/__fixture/rotation-clock',{data:{action:'set',date:'2026-12-29',time}}));
    await clock('01:00');
    await board.goto(base+'/rotation-board?tab=board');await screen.goto(base+'/rotation/screen');
    for(const page of [board,screen]){
      await page.waitForFunction(()=>RT.data?.day?.date==='2026-12-28'&&RT.data.day.rotationEnd===1590);
      await page.locator('[data-f-slot="A1#4"]').waitFor();
    }
    await clock('02:29');
    for(const page of [board,screen]){
      await page.waitForFunction(()=>RT.data?.clock?.minute===1589);
      assert.equal(await page.evaluate(()=>RT.data.day.date),'2026-12-28');
    }
    await clock('02:30');
    for(const [page,label] of [[board,'board'],[screen,'screen']]){
      await page.waitForFunction(()=>RT.data?.day?.date==='2026-12-29'&&RT.data.clock.minute===150);
      await page.locator('[data-f-slot="B1#4"].rt-unopened').waitFor();
      for(const [w,h] of [[1920,1080],[1280,800],[1024,768],[768,1024],[390,844]])await check(page,label,w,h);
    }
    await board.locator('[data-f-toggle-line=A1]').click();
    assert.equal(await board.locator('.is-collapsed :is(.rt-post,.rt-post-space):visible').count(),0);
    await board.locator('[data-f-toggle-line=A1]').click();
    await board.setViewportSize({width:1600,height:1100});
    await board.locator('[data-tab=draft]').click();
    await board.locator('[data-daily-open-board]').waitFor();
    await check(board,'prestart',1600,1100);
    for(const time of ['08:14','08:15','08:29','08:30']){
      await clock(time);
      const day=(await ok(manager.request.get(base+'/api/rotation-board/board'))).day;
      const opened=name=>day.lines.flatMap(line=>line.posts).find(post=>post.name===name).open;
      assert.equal(opened('单人迎宾'),time>='08:15',time);
      assert.equal(opened('快速汇合'),time>='08:30',time);
      assert.equal(opened('快迎2'),false,'Cancelled post must remain closed');
    }
    await board.locator('[data-daily-reload]').click();
    await board.locator('.rt-daily-board').waitFor();
    await check(board,'history',1600,1100);
    const staff=await browser.newContext();
    await ok(staff.request.post(base+'/api/login',{data:{employee_no:'CMTEST01',password:'daily-fixture-2026'}}));
    const member=await staff.newPage();
    member.on('pageerror',e=>errors.push(e.message));
    await member.goto(base+'/rotation-board');
    await board.locator('[data-tab=board]').click();
    await screen.reload();
    for(const [page,label] of [[board,'live'],[member,'member'],[screen,'lounge']]){
      await page.waitForFunction(()=>RT.data?.clock.minute>=510);
      await page.locator('[data-f-slot="C1#3"].rt-unopened').waitFor();
      for(const [w,h] of [[1600,1050],[390,844]])await check(page,label,w,h);
    }
    // Keep the same 37 positions, including withdrawn posts. Simulate the
    // display immediately after the last check-in without changing the roster.
    await screen.evaluate(()=>{
      const day=RT.data.day;
      for(const line of day.lines)for(const post of line.posts){
        const p=day.persons.find(person=>person.pid===post.occ);
        if(!p)continue;
        Object.assign(post,{missedCheckIn:false,pendingCheckIn:false});
        Object.assign(p,{state:'onpost',canBatchCheckIn:false,canCorrectCheckIn:false,
          missedCheckIn:false,mealEligible:false,canMarkUnclaimedMeal:false,flags:[],note:''});
        if(post.name==='小C')Object.assign(p,{flags:['7点岗'],note:'早班轮岗备注'});
      }
      RT.render();
    });
    assert.equal(await screen.locator('.rt-lines .rt-post-check-in').count(),0);
    assert.equal(await screen.locator('.rt-lines .p7').count(),1);
    for(const [w,h] of [[1920,1080],[1280,800],[768,1024],[390,844]]){
      await check(screen,'checked-in',w,h);
      const heights=await screen.locator('.rt-lines :is(.rt-post,.rt-post-space)').evaluateAll(
        rows=>rows.map(row=>row.getBoundingClientRect().height));
      assert(Math.max(...heights)-Math.min(...heights)<1,`unequal row heights after check-in at ${w}`);
    }
    assert.equal(await member.locator('[data-f-person],[data-f-post],[data-daily-slot]').count(),0);
    assert.deepEqual(errors,[]);
    assert.deepEqual(layoutErrors,[]);
    console.log('PASS: 12/28–29, daily, 02:30 overnight handoff, archived opening, screen, phone folds and 08:15/08:30 transitions');
  }finally{
    if(browser)await browser.close();
    if(server.exitCode===null){server.kill();await Promise.race([new Promise(resolve=>server.once('exit',resolve)),sleep(2500)]);}
  }
}
main().catch(error=>{console.error(error);process.exitCode=1;});

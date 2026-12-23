// Reproduce tall workflow content through the real screen startup and renderer.
const assert=require('node:assert/strict');
const {chromium,webkit}=require('./support/browser-runtime.cjs');
const {createScreenFixture}=require('./support/rotation-screen-fixture.cjs');
const date='2026-10-11';
const persons=[];
const lines=Array.from({length:12},(_,i)=>({id:`A${i+1}`,group:'A',active:true,posts:Array.from({length:8},(_,j)=>{
 const pid=`post-${i}-${j}`;
 persons.push({pid,name:'测试员工',state:'onpost',start:420,end:1080,lineStart:470,flags:[],tags:[]});
 return {name:`岗位 ${j+1}`,occ:pid,open:true};
})}));
lines[0].sortAt=1440+1/60;
lines[0].previousSortAt=1439+58/60;
for(const state of ['ready','pending','rest','meal','away'])for(let i=0;i<20;i++){
 persons.push({pid:`${state}-${i}`,name:`测试人员 ${i+1}`,state,start:420,end:1080,readyAt:state==='ready'?480:510,canDepart:state==='ready',flags:[],tags:[],...(state==='ready'?{task:{deadlineAt:i===0?480.5:483}}:{})});
}
persons.push({pid:'done',name:'已下班测试',state:'done',start:360,end:480,flags:[],tags:[]});
persons.push({pid:'oncoming',name:'待到班测试',state:'notyet',start:960,end:1350,flags:[],tags:[]});
persons.push({pid:'future-board',name:'定时加岗前休息测试',state:'rest',start:420,end:1080,readyAt:481,
 canDepart:false,assign:{line:'A1',notBefore:481.5},task:{allowedAt:481,deadlineAt:482.5,routes:[{name:'测试员工',from:'休息室',to:'岗位 1'}]},flags:[],tags:[]});
const day={date,status:'live',ruleVersion:2,taskWorkflow:2,rotationEnd:1080,lines,persons};
(async()=>{for(const engine of (process.env.ROTATION_SCROLL_ENGINES||'edge,webkit').split(',')){
 const [type,options]={edge:[chromium,{channel:'msedge'}],webkit:[webkit,{}]}[engine];
 const browser=await type.launch({...options,headless:true});try{
 for(const [width,height] of [[390,844],[1024,768],[1180,620],[1920,1080]]){
  const screen=createScreenFixture({version:1,clock:{date,minute:480,paused:true,mode:'sim'},settings:{},day});
  const origin=await screen.start();
  const page=await browser.newPage({viewport:width===1180?{width:620,height:1180}:{width,height},hasTouch:true});
  try{
  await page.goto(`${origin}/rotation/screen`);
  await page.locator('.rt-lines .rt-line').first().waitFor();
  if(width===1180)await page.setViewportSize({width,height});
  const head=page.locator('[data-f-head=A1]');
  const currentTime=head.locator('.rt-sort-time'),previousTime=head.locator('.rt-previous-sort-time');
  assert.equal(await currentTime.innerText(),'次日 00:00:01');
  assert.equal(await previousTime.innerText(),'上次 23:59:58');
  assert((await currentTime.boundingBox()).y<=(await previousTime.boundingBox()).y+1);
  assert.equal(await page.locator('[data-f-head=A2] .rt-previous-sort-time').innerText(),'上次 —');
  assert(await page.locator('body').evaluate(el=>el.classList.contains('rt-screen-flow')));
  const before=await page.evaluate(()=>scrollY);
  const summary=await page.locator('#rtScreenSummary').boundingBox();
  await page.mouse.move(summary.x+summary.width/2,summary.y+summary.height/2);
  await page.mouse.wheel(0,650);
  await page.waitForFunction(previous=>scrollY>previous+100,before,{timeout:3000});
  // A real touch pan on the tablet-sized viewport must scroll too.
  if(engine==='edge'&&width===1180){
   await page.evaluate(()=>scrollTo(0,0));
   const cdp=await page.context().newCDPSession(page);
   await cdp.send('Input.dispatchTouchEvent',{type:'touchStart',touchPoints:[{x:500,y:410}]});
   for(const y of [360,310,260,210,160]){
    await cdp.send('Input.dispatchTouchEvent',{type:'touchMove',touchPoints:[{x:500,y}]});
    await page.evaluate(()=>RT.render());
   }
   await cdp.send('Input.dispatchTouchEvent',{type:'touchEnd',touchPoints:[]});
   await page.waitForFunction(()=>scrollY>100,{timeout:3000});
   await cdp.detach();
   // Edge can commit another inertial scroll more than 150 ms after touchEnd.
   await page.waitForFunction(()=>{const y=scrollY,t=performance.now();if(!window.scrollRest||window.scrollRest.y!==y){window.scrollRest={y,t};return false;}return t-window.scrollRest.t>500;},null,{timeout:5000});
  }
  // Let the compositor commit the jump after the preceding touch/wheel gesture.
  const offset=await page.evaluate(async()=>{
   scrollTo({top:600,behavior:'instant'});
   await new Promise(resolve=>requestAnimationFrame(()=>requestAnimationFrame(resolve)));
   return scrollY;
  });
  assert(await page.evaluate(()=>{
   const before=document.querySelector('.rt-lines .rt-line');
   RT.render();
   return document.querySelector('.rt-lines .rt-line')===before;
  }),'clock refresh must retain the current touch target');
  const refreshed=lines.map((line,i)=>i?line:{...line,posts:line.posts.map((post,j)=>j?post:{...post,name:'已更新岗位'})});
  screen.updateDay({...day,lines:refreshed});
  await page.evaluate(()=>RT.load());
  assert.match(await page.locator('.rt-lines .rt-line').first().innerText(),/已更新岗位/);
  const afterRefresh=await page.evaluate(()=>scrollY);
  assert(Math.abs(afterRefresh-offset)<=2,`refresh must retain page position at ${width}×${height}: ${offset} → ${afterRefresh}`);
  const pending=page.locator('#screen-pool-pending');
  assert.equal(await pending.locator(':scope > .rt-chips [data-f-arrive]:visible').count(),20);
  const other=page.locator('#screen-pool-other');
  const ended=other.locator('.rt-shift-group').filter({hasText:'06:00–08:00'});
  const oncoming=other.locator('.rt-shift-group').filter({hasText:'16:00–22:30'});
  const end=ended.locator('summary');
  await end.scrollIntoViewIfNeeded();
  const geometry=await end.boundingBox();assert(geometry.y+geometry.height<=height+1,'bottom must be reachable');
  assert(!await page.evaluate(()=>document.documentElement.scrollWidth>innerWidth+1));
  assert.equal(await other.locator('.rt-shift-group[open]').count(),0);
  await end.click();
  assert(await other.getByText('已下班测',{exact:true}).isVisible());
  await oncoming.locator('summary').click();
  await end.focus();
  const changedOther=persons.map(p=>p.pid==='done'?{...p,name:'更新后的已下班人员'}:p);
  screen.updateDay({...day,lines:refreshed,persons:[...changedOther,{pid:'new-timeout',name:'上岗超时测试',state:'exception',start:420,end:1080,flags:[],tags:[],exception:{assignment:{line:'A1'},allowedAt:473,at:476,deadlineAt:476}}]});
  await page.evaluate(()=>RT.load());
  await page.locator('[data-f-pool="exception"]').getByText('上岗超时',{exact:true}).waitFor();
  assert.equal(await page.locator('[data-screen-count="exception"]').innerText(),'1');
  assert.equal(await pending.locator(':scope > .rt-chips [data-f-arrive]:visible').count(),20);
  assert.equal(await pending.locator('details').count(),0);
  assert.equal(await other.locator('.rt-shift-group[open]').count(),2,'server refresh must keep the open shifts expanded');
  assert(await end.evaluate(el=>el===document.activeElement),'server refresh must preserve disclosure focus');
  assert(await other.locator('[title="更新后的已下班人员"]').isVisible());
  assert(await other.getByText('待到班测',{exact:true}).isVisible());
  assert.equal(await other.locator('[draggable=true]').count(),0);
  await end.click();
  assert.equal(await ended.evaluate(el=>el.open),false);
  await end.evaluate(summary=>{
   summary.parentElement.open=true;
   const current=RT.data.day.persons;
   RT.data.day.persons=current.filter(p=>!['done','oncoming'].includes(p.pid));
   RT.render();
   RT.data.day.persons=current;
   RT.render();
  });
  assert.equal(await ended.evaluate(el=>el.open),true,'screen group must keep a toggle through a brief empty refresh');
  if(width===1920){
   const jump=page.locator('[data-screen-metric="ready"]');
   const heading=page.locator('[data-screen-heading="rest"]');
   await jump.click();
   assert(await heading.evaluate(el=>el===document.activeElement),'summary shortcut should focus its section');
   const rest=page.locator('[data-f-pool="rest"]');
   const button=rest.locator('[data-f-board="ready-0"]');
   const card=rest.locator('.rt-chip').filter({has:page.locator('[data-f-board="ready-0"]')});
   const timerText=async locator=>(await locator.innerText()).replace(/\s+/g,' ');
   assert.equal(await timerText(button),'上岗 30s');
   assert(await button.isEnabled());
   await button.focus();
   await page.evaluate(()=>{RT.data.clock.minute=480+1/60;RT.render();});
   assert.equal(await timerText(button),'上岗 29s');
   assert(await button.evaluate(el=>el===document.activeElement),'countdown must preserve the focused action');
   const changed=persons.map(p=>p.pid==='ready-0'?{...p,name:'更新后的待上岗人员'}:p);
   screen.updateDay({...day,rotationEnd:1090,lines:refreshed,persons:changed});
   await page.evaluate(()=>RT.load());
   await card.locator('[title="更新后的待上岗人员"]').waitFor();
   assert(await button.evaluate(el=>el===document.activeElement),'server refresh must preserve focus on a remaining action');
   const exceptionsBefore=await page.locator('[data-screen-count="exception"]').innerText();
   await page.evaluate(()=>{RT.data.clock.minute=480.5;RT.render();});
   assert.equal(await timerText(button),'上岗 0s');
   assert(await button.isDisabled());
   assert.equal(await page.locator('[data-screen-count="exception"]').innerText(),exceptionsBefore,'the browser clock cannot create a server exception');
   const expired=changed.map(p=>p.pid==='ready-0'?{...p,state:'exception',canDepart:false,task:null,exception:{at:480.5}}:p);
   screen.updateDay({...day,lines:refreshed,persons:expired});
   await page.evaluate(()=>RT.load());
   await page.locator('[data-f-pool="exception"] [title="更新后的待上岗人员"]').waitFor();
   assert.equal(await page.locator('[data-screen-count="exception"]').innerText(),'1');
   assert.equal(await page.locator('[data-screen-count="ready"]').innerText(),'19');
   const future=rest.locator('.rt-chip').filter({has:page.locator('[title="定时加岗前休息测试"]')});
   const futureButton=future.locator('[data-screen-board-button]');
   await page.evaluate(()=>{RT.data.clock.minute=480;RT.render();});
   assert.equal(await timerText(futureButton),'休息至 08:01 1分30秒');
   await page.evaluate(()=>{RT.data.clock.minute=480+1/60;RT.render();});
   assert.equal(await timerText(futureButton),'休息至 08:01 1分29秒');
   assert(await futureButton.isDisabled());
   assert.equal(await future.getByText('预计路线',{exact:true}).count(),0);
   await page.evaluate(()=>{RT.data.clock.minute=481;RT.render();});
   assert.equal(await timerText(futureButton),'休息至 08:01 0分30秒');
   assert(await futureButton.isDisabled(),'rest ends before the scheduled post opens');
   const refreshes=await page.evaluate(()=>{
    const refresh=scheduleLoad;
    let count=0;
    scheduleLoad=()=>{count++;};
    try{
     RT.data.clock.minute=481.5;
     RT.render();
     RT.render();
     return count;
    }finally{scheduleLoad=refresh;}
   });
   assert.equal(refreshes,1,'reaching zero from a sub-minute countdown refreshes the board once');
   assert.equal(await timerText(futureButton),'休息至 08:01 0分00秒');
   assert(await futureButton.isDisabled());
   await page.evaluate(()=>{
    RT.data.clock.minute=481.5;
    RT.data.day.persons.find(p=>p.pid==='future-board').canDepart=true;
    RT.render();
   });
   assert(await futureButton.isEnabled());
   assert.equal(await timerText(futureButton),'上岗 60s');
   assert.equal(await future.locator('.is-rest-countdown').count(),0);
  }
  if(width===1920){
   const makePost=(key,occ)=>({key,name:key,occ,occName:occ,open:true});
   const before=[makePost('a','原甲'),makePost('b','原乙')];
   const first=[makePost('a','新甲'),before[1]],last=[first[0],makePost('b','新乙')];
   const worker=(pid,at,from,to,idx)=>({pid,name:pid,state:'onpost',start:435,end:1080,
    flags:[],tags:[],line:'A1',batchOnPost:435,
    batchResult:{line:'A1',start:435,dispatchedAt:at,beforePosts:from,afterPosts:to,
     departures:[{pid:from[idx].occ,outcome:'pending'}],handoffChain:[{postKey:from[idx].key,kind:'push7'}]}});
   const a=worker('新甲',434,before,first,0),b=worker('新乙',434.2,first,last,1);
   const show=async(minute,people,posts=last)=>{
    screen.updateState({clock:{date,minute,paused:true,mode:'sim'},settings:{},day:{...day,
     lines:[{...lines[0],posts}],persons:people,completedShiftBatches:{26100:434}}});
    await page.evaluate(async()=>{await RT.load();if(!RT.modalOpen)RT.render();});
   };
   const notice=page.getByRole('region',{name:'批量上岗通知'});
   const dialog=page.getByRole('dialog');
   const names=side=>dialog.locator(`.rt-task-columns > div:nth-child(${side}) .rt-task-person strong`).allTextContents();
   const close=()=>dialog.getByRole('button',{name:'关闭'}).click();
   for(const people of [[b,a],[a,b]]){
    await show(434.5,people);
    assert.equal(await page.locator('.rt-batch-on-post').count(),2);
    assert.equal(await page.locator('.rt-batch-continued').count(),0);
    await notice.getByRole('button').click();
    assert.deepEqual(await names(2),['新甲','新乙']);
    assert.deepEqual(await names(1),['原甲','原乙']);
    assert.equal(await dialog.locator('.rt-movement-row').count(),2);
    await close();
   }
   await show(434,[a],first);
   await notice.getByRole('button').click();
   assert.deepEqual(await names(2),['新甲','原乙']);
   await show(434.2,[b,a]);
   assert.deepEqual(await names(2),['新甲','新乙']);
   // Keep a valid receipt open, then dismiss it when the last placement is withdrawn.
   await show(434.3,[a,{...b,batchPresentation:{current:false}}],first);
   assert.deepEqual(await names(2),['新甲','原乙']);
   await show(434.4,[{...a,state:'notyet',batchPresentation:{current:false,notice:false}}],[makePost('a',null),before[1]]);
   assert.equal(await dialog.count(),0);
   assert.equal(await notice.count(),0);
   await show(434.5,[a],first);
   assert.equal(await dialog.count(),0,'a new notice must not reopen the dialog');
   await notice.getByRole('button').click();
   await show(434.55,[b]);
   assert.deepEqual(await names(1),['新甲','原乙'],'same count, different receipt');
   await show(434.58,[a],first);
   assert.deepEqual(await names(2),['新甲','原乙']);
   await show(434.6,[{...a,batchResult:{...a.batchResult,superseded:true}}],before);
   assert.equal(await dialog.count(),0);
   await show(434.7,[a],first);
   await notice.getByRole('button').click();
   await page.evaluate(()=>{
    const date='2026-10-12';
    acceptLiveData({...RT.data,clock:{...RT.data.clock,date},day:{...RT.data.day,date}});
   });
   assert.equal(await dialog.count(),0,'a matching shift on another day is a different batch');
   assert.equal(await notice.count(),1);
   await show(438.9,[a,b]);
   await notice.getByRole('button').click();
   // Cross both expiry boundaries on the local ticker without a server update.
   await page.evaluate(()=>{RT.data.clock.minute=439;});
   await page.waitForFunction(()=>document.querySelectorAll('[data-batch-details] .rt-movement-row').length===1,null,{timeout:4000});
   assert.deepEqual(await names(1),['新甲','原乙']);
   await page.evaluate(()=>{RT.data.clock.minute=439.2;});
   await dialog.waitFor({state:'detached',timeout:4000});
   assert.equal(await notice.count(),0);
   await page.evaluate(()=>openModal('<p>其他操作</p><button data-close>关闭</button>'));
   await show(439.3,[a,b]);
   assert.match(await dialog.innerText(),/其他操作/);
   await close();
   await show(439,[b,a]);
   assert.match(await notice.innerText(),/07:14:12.*1 人上岗/s);
   await notice.getByRole('button').click();
   assert.deepEqual(await names(1),['新甲','原乙']);
   assert.deepEqual(await names(2),['新甲','新乙']);
   await close();
   await show(439.2,[a,b]);
   assert.equal(await notice.count(),0);
   await show(434.5,[a,{...b,batchPresentation:{current:false}}]);
   assert.match(await notice.innerText(),/07:14:00.*1 人上岗/s);
   await show(434.5,[{...a,batchResult:{...a.batchResult,superseded:true}},b]);
   assert.match(await notice.innerText(),/07:14:12.*1 人上岗/s);
   delete a.batchResult.dispatchedAt;
   await show(438.99,[a],first);
   assert.match(await notice.innerText(),/07:14:00/);
   await show(439,[a],first);
   assert.equal(await notice.count(),0);
  }
  if(width===390){
   const operationRequests=[];
   page.on('request',request=>{
    const endpoint=new URL(request.url()).pathname;
    if(['/api/rotation-screen/act','/api/rotation-screen/confirmation'].includes(endpoint))operationRequests.push(endpoint);
   });
   await page.evaluate(date=>sessionStorage.setItem('rotation.pendingConfirmation',JSON.stringify({date,pid:'pending-0',token:'a'.repeat(64)})),date);
   screen.updateDay({...day,ruleVersion:1,readOnly:true,taskWorkflow:false});
   await page.reload();
   await page.getByRole('heading',{name:/轮岗存档/}).waitFor();
   await page.getByText('旧版记录，仅供查看。',{exact:true}).waitFor();
   await page.waitForFunction(()=>!sessionStorage.getItem('rotation.pendingConfirmation'));
   assert.equal(await page.locator('#rtApp button,[draggable=true]').count(),0);
   assert.match(await page.locator('.rt-lines').innerText(),/测试员工/);
   assert.match(await page.locator('.rt-pool').innerText(),/测试人员/);
   assert.deepEqual(operationRequests,[]);
  }
  console.log('PASS',engine,width+'x'+height,'formal screen scroll, refresh and archive');
  }finally{try{await page.close();}finally{await screen.close();}}
 }
}finally{await browser.close();}}})().catch(e=>{console.error(e);process.exitCode=1;});

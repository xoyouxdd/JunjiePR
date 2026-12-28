'use strict';
const assert=require('node:assert/strict'),fs=require('node:fs'),os=require('node:os'),path=require('node:path'),net=require('node:net');
const {spawn}=require('node:child_process');
const {chromium,webkit,firefox}=require('./support/browser-runtime.cjs');
const root=path.resolve(__dirname,'../..'),work=fs.mkdtempSync(path.join(os.tmpdir(),'rotation-route-comparison-'));
const report=path.join(root,'.handover_review/rotation-route-comparison');fs.mkdirSync(report,{recursive:true});
let server,browser,log='';
const sleep=ms=>new Promise(r=>setTimeout(r,ms));
async function ok(response){assert(response.ok(),await response.text());return response.json();}
async function comparison(scope){
  const card=scope.locator('.rt-task-comparison');await card.waitFor();
  assert.equal(await card.locator('.rt-task-columns').count(),0,'Ordinary pushes use one movement list');
  const rows=await card.locator('.rt-movement-row').evaluateAll(nodes=>nodes.map(node=>({pid:node.dataset.movementPid,name:node.querySelector('strong').textContent,from:node.querySelector('.rt-movement-from').textContent,to:node.querySelector('b').textContent})));
  assert(rows.length>0);
  assert(rows.some(row=>row.from==='待上岗'),'Include the incoming employee');
  assert.equal(new Set(rows.map(row=>row.pid)).size,rows.length,'A person has exactly one destination');
  return rows;
}
async function comparisonRows(card){
  return card.locator('.rt-task-line').evaluateAll(lines=>lines.map(line=>[...line.querySelectorAll('.rt-task-slot')].map(row=>{
    const name=row.querySelector('strong');
    return {post:row.querySelector('span').textContent,name:name.textContent,changed:row.classList.contains('changed'),
      newWorker:row.classList.contains('new-worker'),color:getComputedStyle(name).color,background:getComputedStyle(row).backgroundColor};
  })));
}
function assertComparisonColors([before,after]){
  const original=new Map(before.map(row=>[row.name,row]));
  for(const [i,row] of after.entries()){
    if(row.changed)assert.notEqual(row.background,before[i].background,'A changed position must have a visible background');
    const stillOnLine=original.get(row.name);
    if(stillOnLine){
      assert(!row.newWorker);
      assert.equal(row.color,stillOnLine.color,'Existing workers keep their name color after moving');
    }else if(row.newWorker){
      const [r,g,b]=row.color.match(/\d+/g).slice(0,3).map(Number);
      assert(b>r&&b>g,'New workers are shown in blue');
    }
  }
}
async function redNotice(dialog,previous,destination){
  const notice=dialog.locator('.rt-route-change');await notice.waitFor();
  assert.equal(await notice.innerText(),`预计 ${previous}，已调整至 ${destination}。`);
  const [r,g,b]=await notice.evaluate(n=>getComputedStyle(n).color.match(/\d+/g).slice(0,3).map(Number));
  assert(r>g&&r>b,'Route-change notice must be red');
}
async function main(){try{
  const socket=net.createServer();await new Promise(r=>socket.listen(0,'127.0.0.1',r));const port=socket.address().port;await new Promise(r=>socket.close(r));
  server=spawn(path.join(root,'backend/.venv/Scripts/python.exe'),[path.join(root,'local_tools/rotation_clock/run.py'),'--demo','--data-dir',path.join(work,'data'),'--port',String(port)],{cwd:root,windowsHide:true,env:{...process.env,PYTHONUTF8:'1'}});
  server.stdout.on('data',d=>log+=d);server.stderr.on('data',d=>log+=d);
  const base='http://127.0.0.1:'+port;
  let ready=false;for(let i=0;i<120;i++){try{if((await fetch(base+'/health')).ok){ready=true;break;}}catch{}if(server.exitCode!==null)break;await sleep(250);}assert(ready,log);
  for(const engine of (process.env.ROTATION_COMPARISON_ENGINES||'edge,webkit,firefox').split(',')){
    browser=await(engine==='webkit'?webkit:engine==='firefox'?firefox:chromium).launch(engine==='edge'?{channel:'msedge',headless:true}:{headless:true});
    const context=await browser.newContext({viewport:{width:1280,height:900}}),request=context.request;
    await ok(await request.post(base+'/api/login',{data:{employee_no:'GSMTEST01',password:'rotation-local-2026'}}));
    const clock=async data=>ok(await request.post(base+'/__local/rotation-clock',{data}));
    const post=async data=>ok(await request.post(base+'/api/rotation-board/act',{data}));
    const board=async()=>(await ok(await request.get(base+'/api/rotation-board/board'))).day;
    async function prepareReroute(){
      const reset=await clock({action:'restart-preview'});await clock({action:'restart',confirm_date:reset.date,restart_token:reset.restart_token});
      await clock({action:'set',date:'2026-11-05',time:'07:30:00'});
      const ids=(await board()).persons.filter(p=>p.state!=='onpost'&&p.start<=450).slice(0,2).map(p=>p.pid);
      assert.equal(ids.length,2,'Use spare crew so both actual lines remain fully occupied');
      for(const pid of ids){await post({action:'pool',pid,pool:'rest'});await post({action:'break_time',pid,remaining:0});}
      await post({action:'sort_time',line:'A',time:'07:15:00'});await post({action:'sort_time',line:'B',time:'07:16:00'});
      const {persons}=await board();
      const first=persons.find(p=>p.canDepart&&p.assign?.line==='A'),later=persons.find(p=>p.canDepart&&p.assign?.line==='B');
      assert(first&&later,'Two independent forecasts must exist');
      return {first,later};
    }
    let {first,later}=await prepareReroute();
    const page=await context.newPage(),errors=[];page.on('pageerror',e=>errors.push(e.message));
    await page.goto(base+'/rotation-board');await page.locator('[data-f-board="'+later.pid+'"]').click();
    const screenContext=await browser.newContext({viewport:{width:1920,height:1080}});
    await ok(await screenContext.request.post(base+'/api/login',{data:{employee_no:'6666666',password:'1243'}}));
    const screen=await screenContext.newPage();screen.on('pageerror',e=>errors.push(e.message));
    await screen.goto(base+'/rotation/screen');
    await screen.locator('[data-f-board="'+later.pid+'"]').click();
    const screenDialog=screen.getByRole('dialog'),boardDialog=page.getByRole('dialog');
    assert.deepEqual(await comparison(screenDialog),await comparison(boardDialog));
    assert.deepEqual(await comparisonRows(screenDialog),await comparisonRows(boardDialog));
    await screenDialog.getByRole('button',{name:'取消',exact:true}).click();
    await screen.locator('[data-f-board="'+later.pid+'"]').click();
    let screenWrites=0;
    await screen.route('**/api/rotation-screen/state*',route=>route.fulfill({status:503,body:'unavailable'}));
    const failedRefresh=screen.waitForResponse(response=>new URL(response.url()).pathname==='/api/rotation-screen/state'&&response.status()===503);
    let releaseScreenPost;
    const screenPostHeld=new Promise(resolve=>{releaseScreenPost=resolve;});
    await screen.route('**/api/rotation-screen/act',async route=>{screenWrites++;await screenPostHeld;await route.continue();});
    try{
      await screenDialog.getByRole('button',{name:'确认上岗',exact:true}).click();
      assert(await screenDialog.getByRole('button',{name:'取消',exact:true}).isDisabled());
      await screen.keyboard.press('Escape');
      assert(await screenDialog.isVisible());
    }finally{releaseScreenPost();}
    await screen.getByRole('heading',{name:'已确认上岗',exact:true}).waitFor();
    await redNotice(screenDialog,'B','A');
    const screenRoute=await screenDialog.locator('[data-departure-receipt] li').allTextContents();
    assert(screenRoute[0].includes(later.name));
    assert(screenRoute.at(-1).includes('回休息室'));
    await failedRefresh;
    await screenDialog.getByRole('button',{name:'关闭',exact:true}).click();
    assert.equal(screenWrites,1);
    assert.equal((await board()).lines.find(l=>l.id==='A').posts[0].occ,later.pid);
    await screen.unroute('**/api/rotation-screen/state*');
    await screen.unroute('**/api/rotation-screen/act');
    ({first,later}=await prepareReroute());
    await page.reload();await page.locator('[data-f-board="'+later.pid+'"]').click();
    await page.getByRole('button',{name:'确认上岗',exact:true}).click();
    await page.getByRole('heading',{name:'已确认上岗',exact:true}).waitFor();
    const dialog=page.getByRole('dialog');await redNotice(dialog,'B','A');
    const desktop=await dialog.locator('[data-departure-receipt] li').allTextContents();
    assert.deepEqual(desktop,screenRoute);
    await page.screenshot({path:path.join(report,'desktop-'+engine+'.png'),animations:'disabled'});
    await page.getByRole('button',{name:'关闭',exact:true}).click();
    ({first,later}=await prepareReroute());
    const member=await browser.newContext({viewport:{width:390,height:844}});
    await ok(await member.request.post(base+'/api/login',{data:{employee_no:later.pid,password:'rotation-local-2026'}}));
    const announcement=await ok(await member.request.get(base+'/api/changelog/announcement'));
    if(announcement.release&&!announcement.read){
      await ok(await member.request.post(base+'/api/changelog/announcement/read',{data:{version:announcement.release.version}}));
    }
    const mobile=await member.newPage();mobile.on('pageerror',e=>errors.push(e.message));
    await mobile.addInitScript(()=>{
      const now=performance.now.bind(performance);
      window.standingsTestOffset=0;
      performance.now=()=>(window.standingsTestNow??now())+window.standingsTestOffset;
      // A version notification after departure can start a background GET.
      // Track outstanding bodies so the cache exercise starts with idle reads.
      const original=window.fetch;
      const reads=window.standingsReads={pending:0,count:0,restore:()=>{window.fetch=original;}};
      window.fetch=(input,options)=>{
        const result=original.call(window,input,options);
        if(new URL(input.url??input,location.href).pathname==='/api/rotation-board/me'){
          reads.count++;
          reads.pending++;
          reads.last=result;
          const done=()=>{reads.pending--;};
          result.then(res=>res.clone().arrayBuffer()).then(done,done);
        }
        return result;
      };
    });
    await mobile.goto(base+'/?view=actionCenter');
    await mobile.locator('.rt-boarding-route [data-movement-pid="'+later.pid+'"]').waitFor();
    const depart=mobile.locator('[data-rotation-task=depart]');
    assert.match(await depart.innerText(),/^确认出发 \d+s$/);
    assert.equal(await mobile.locator('.rt-onpost-badge').count(),0);
    assert(await depart.evaluate(button=>!!button.closest('.rt-confirm-depart-action').nextElementSibling?.matches('.rt-boarding-route')));
    await depart.click();
    const reroute=mobile.getByRole('dialog',{name:'已确认上岗',exact:true});
    assert.match(await reroute.locator('.rt-route-change').innerText(),/线路已调整.*B.*A/);
    const mobileReceipt=reroute.locator('[data-departure-receipt]');
    assert.equal(await mobileReceipt.locator('.rt-boarding-own strong').innerText(),'本人');
    assert.deepEqual(await mobileReceipt.locator('li b').allTextContents(),desktop.map(row=>row.split(' → ').at(-1)),'Mobile and board show identical actual destinations in order');
    assert.equal(await mobile.evaluate(()=>document.documentElement.scrollWidth>innerWidth),false);
    await mobile.screenshot({path:path.join(report,'mobile-'+engine+'.png'),animations:'disabled'});
    await mobile.setViewportSize({width:320,height:700});
    assert.equal(await mobile.evaluate(()=>document.documentElement.scrollWidth>innerWidth),false);
    await reroute.getByRole('button',{name:'关闭',exact:true}).click();
    await mobile.locator('[data-formal-rotation-todo]').getByText('已手动确认，请出发',{exact:true}).waitFor();
    assert.equal(await mobile.getByRole('button',{name:'已确认上岗安排',exact:true}).count(),0);
    // Start the freshness check with a completed personal read. Screenshots and
    // viewport changes above may have taken longer than the real cache lifetime.
    await mobile.evaluate(()=>{window.standingsTestNow=performance.now();});
    const refresh=mobile.getByRole('button',{name:'刷新轮岗',exact:true});
    await Promise.all([
      mobile.waitForResponse(r=>new URL(r.url()).pathname==='/api/rotation-board/me'&&r.ok()),
      refresh.click(),
    ]);
    await mobile.waitForFunction(()=>[...document.querySelectorAll('button')].some(b=>b.textContent==='刷新轮岗'&&!b.disabled));
    // The click handler starts fetch synchronously. Sample all three clicks in
    // one browser task: SSE, polling and the real response cannot interleave.
    const probe=await mobile.waitForFunction(()=>{
      const reads=window.standingsReads,live=document.querySelector('[data-live-posts]');
      if(reads.pending||!live)return false;
      const summary=live.querySelector('summary'),before=reads.count;
      const visible=selector=>{
        const node=live.querySelector(selector);
        return !!node?.getClientRects().length&&getComputedStyle(node).visibility==='visible';
      };
      summary.click();
      const fresh=reads.count-before,position=live.querySelector('.rt-live-position').innerText;
      const shown=visible('.rt-onpost-badge')&&visible('.rt-post.me');
      summary.click();
      window.standingsTestOffset=26000;
      summary.click();
      const stale=reads.count-before,retained=visible('.rt-post.me');
      summary.click();summary.click();
      const reopened=reads.count-before;
      window.standingsTestOffset=0;delete window.standingsTestNow;
      reads.restore();
      return {fresh,shown,position,stale,retained,reopened};
    });
    const check=await probe.jsonValue();
    assert.equal(check.fresh,0,'Fresh standings open without calling the server');
    assert(check.shown,'Fresh standings show my position and on-post badge');
    assert.equal(check.stale,1,'Stale expand starts a personal read');
    assert(check.retained,'Stale expand shows the existing positions before the response');
    assert.equal(check.reopened,1,'Reopening merges with the pending read');
    assert(await mobile.evaluate(async()=>(await window.standingsReads.last).ok));
    const initialPosition=check.position;
    const mobileTask=mobile.locator('[data-formal-rotation-todo] .rt-boarding-task');
    const originalTask=await mobileTask.innerText();
    let day=await board();assert.equal(day.lines.find(l=>l.id==='A').posts[0].occ,later.pid);assert.equal(day.persons.find(p=>p.pid===first.pid).state,'rest');
    // A header edit is a different cause and must never name a waiting person.
    await page.evaluate(()=>RT.load());await page.locator('[data-f-board="'+first.pid+'"]').click();
    const expected=(await board()).persons.find(p=>p.pid===first.pid).assign.line;
    const other=expected==='A'?'B':'A';await post({action:'sort_time',line:other,time:'07:00:00'});
    await page.getByRole('button',{name:'确认上岗',exact:true}).click();await page.getByRole('heading',{name:'已确认上岗',exact:true}).waitFor();
    await redNotice(page.getByRole('dialog'),expected,other);
    await page.getByRole('button',{name:'关闭',exact:true}).click();
    const moved=(await board()).persons.find(p=>p.pid===later.pid);
    assert.equal(moved.state,'onpost');
    assert.notEqual(`${moved.line} 线 · ${moved.post}`,initialPosition);
    await mobile.waitForFunction(position=>document.querySelector('.rt-live-position')?.textContent===position,`${moved.line} 线 · ${moved.post}`);
    assert.equal(await mobileTask.innerText(),originalTask);
    await member.close();
    // Complete a real opening from the board: its marker/task clears, its
    // actual and virtual ordering clocks stay unchanged until an ordinary push.
    await clock({action:'set',date:'2026-11-05',time:'08:53:00'});
    day=await board();const a=day.lines.find(l=>l.id==='A');
    await post({action:'post',line:'A',i:2,post_key:a.posts[2].key,open:false,expected_snapshot:day.forecastSnapshot});
    await post({action:'sort_time',line:'A',time:'08:38:00'});await post({action:'sort_time',line:'B',time:'08:45:00'});
    day=await board();const crew=day.persons.filter(p=>p.state!=='onpost'&&p.start<=533).slice(0,3);assert.equal(crew.length,3);
    for(const p of crew){await post({action:'pool',pid:p.pid,pool:'rest'});await post({action:'break_time',pid:p.pid,remaining:0});}
    await page.evaluate(()=>RT.load());await page.locator('[data-f-head=A]').click();await page.locator('[data-f-open]').click();
    await page.getByRole('button',{name:'确定',exact:true}).click();
    await page.waitForFunction(()=>!RT.modalOpen&&RT.data.day.lines.find(l=>l.id==='A').adding);
    day=await board();assert.equal(day.lines.find(l=>l.id==='A').sortAt,518);
    const opening=day.persons.find(p=>p.assign?.kind==='opening');assert(opening);
    assert(day.persons.some(p=>p.assign?.kind==='push'&&p.assign.line==='A'),'Virtual opening keeps the same oldest header');
    await page.locator('[data-f-board="'+opening.pid+'"]').click();await comparison(page.getByRole('dialog'));
    await page.getByRole('button',{name:'确认上岗',exact:true}).click();
    await page.locator('[data-departure-receipt]').waitFor();await page.getByRole('button',{name:'关闭',exact:true}).click();
    await page.waitForFunction(pid=>!RT.modalOpen&&RT.data.day.lines.find(l=>l.id==='A').posts[0].occ===pid,opening.pid);
    day=await board();const completed=day.persons.find(p=>p.pid===opening.pid),line=day.lines.find(l=>l.id==='A');
    assert.equal(line.sortAt,518);assert.equal(line.adding,false);assert.equal(line.posts[0].since,533);
    assert.equal(completed.assign,null);assert.equal(completed.task,null);
    assert(!day.persons.some(p=>p.assign?.line==='A'&&p.assign.kind==='opening'));
    await page.screenshot({path:path.join(report,'opening-'+engine+'.png'),animations:'disabled'});
    const ordinary=day.persons.find(p=>p.assign?.line==='A'&&p.assign.kind==='push');assert(ordinary);
    await page.locator('[data-f-board="'+ordinary.pid+'"]').click();await page.getByRole('button',{name:'确认上岗',exact:true}).click();
    await page.locator('[data-departure-receipt]').waitFor();await page.getByRole('button',{name:'关闭',exact:true}).click();
    await page.waitForFunction(()=>RT.data.day.lines.find(l=>l.id==='A').sortAt===533);
    const setLine=async active=>{
      const data=await board(),line=data.lines.find(l=>l.id==='A');
      await post({action:'line',line:'A',active,line_context:{date:data.date,active:line.active,planRevision:data.prestartPlanRevision??null}});
      await page.evaluate(()=>RT.load());
    };
    await setLine(false);
    await page.locator('[data-f-head=A]').click();await page.locator('[data-f-open]').click();
    await page.locator('[name=i]').selectOption('2');await page.locator('[name=time]').fill('09:00:00');
    await page.getByRole('button',{name:'确定',exact:true}).click();
    await page.waitForFunction(()=>!RT.modalOpen&&RT.data.day.lines.find(l=>l.id==='A').posts[2].openAt);
    await clock({action:'set',date:'2026-11-05',time:'09:00:00'});await page.evaluate(()=>RT.load());
    const missed=page.locator('[data-f-slot="A#2"]');
    await missed.getByText('加岗已失效',{exact:true}).waitFor();
    await setLine(true);
    assert.equal(await missed.getByText('加岗已失效',{exact:true}).count(),1);
    day=await board();assert.equal(day.lines.find(l=>l.id==='A').posts[2].open,false);
    // Let a real signed-in shift dispatch, then compare the notifications and on-post styling.
    await clock({action:'set',date:'2026-11-05',time:'15:45:00'});
    const checkingIn=(await board()).persons.filter(p=>p.start===960&&p.canBatchCheckIn);
    assert.equal(checkingIn.length,2);
    for(const p of checkingIn)await post({action:'batch_check_in',pid:p.pid,confirmation_token:p.confirmationTokens.batch_check_in});
    await clock({action:'set',date:'2026-11-05',time:'15:59:05'});
    await Promise.all([page.evaluate(()=>RT.load()),screen.evaluate(()=>RT.load())]);
    const notice=side=>side.getByRole('region',{name:'批量上岗通知'});
    assert.match(await notice(screen).innerText(),/16:00 班批量排岗.*15:59:05/s);
    assert.equal(await notice(screen).innerText(),await notice(page).innerText());
    // Select and measure in one task so a ticker redraw cannot detach the rows.
    const postColors=side=>side.evaluate(()=>Array.from(document.querySelectorAll('.rt-batch-on-post'),row=>{
      const style=getComputedStyle(row);
      return [row.dataset.fSlot,style.backgroundColor,style.borderInlineStartColor,getComputedStyle(row.querySelector('.rt-post-name')).color];
    }));
    const boarded=await postColors(screen);
    assert(boarded.length>0);
    assert.deepEqual(boarded,await postColors(page));
    for(const [_,background,border,name] of boarded)assert.deepEqual([background,border,name],['rgb(215, 232, 255)','rgb(34, 105, 210)','rgb(16, 75, 158)']);
    await notice(screen).getByRole('button',{name:'查看安排'}).click();
    await notice(page).getByRole('button',{name:'查看安排'}).click();
    const batchRows=await comparisonRows(screenDialog);
    assert(batchRows.length>=2);
    assert.deepEqual(batchRows,await comparisonRows(boardDialog));
    for(let i=0;i<batchRows.length;i+=2)assertComparisonColors(batchRows.slice(i,i+2));
    await screen.screenshot({path:path.join(report,'batch-screen-'+engine+'.png'),animations:'disabled'});
    const batchMember=await browser.newContext({viewport:{width:390,height:844}});
    const dispatched=await board();
    const batchIds=new Set(checkingIn.map(person=>person.pid));
    const batchSlot=dispatched.lines.flatMap(line=>line.posts.filter(post=>post.open).slice(0,-1))
      .find(post=>batchIds.has(post.occ));
    assert(batchSlot,'The fixture must provide a batch worker with a downstream post');
    const batchPerson=dispatched.persons.find(person=>person.pid===batchSlot.occ);
    await ok(await batchMember.request.post(base+'/api/login',{data:{employee_no:batchPerson.pid,password:'rotation-local-2026'}}));
    const announcementBatch=await ok(await batchMember.request.get(base+'/api/changelog/announcement'));
    if(announcementBatch.release&&!announcementBatch.read)await ok(await batchMember.request.post(base+'/api/changelog/announcement/read',{data:{version:announcementBatch.release.version}}));
    const employeeBatch=await batchMember.newPage();employeeBatch.on('pageerror',e=>errors.push(e.message));
    await employeeBatch.goto(base+'/?view=actionCenter');
    await employeeBatch.getByText('已自动排岗，直接出发',{exact:true}).waitFor();
    assert.equal(await employeeBatch.locator('[data-rotation-task=depart]').count(),0);
    const employeeComparison=employeeBatch.locator('[data-formal-rotation-todo] .rt-boarding-task');await employeeComparison.waitFor();
    const lineComparison=screenDialog.locator('.rt-batch-comparison').filter({has:screen.locator('header').getByText(batchPerson.batchResult.line,{exact:true})});
    const [,after]=await comparisonRows(lineComparison);
    for(const row of await employeeComparison.locator('.rt-movement-row').evaluateAll(rows=>rows.map(row=>({
      name:row.querySelector('strong').textContent,to:row.querySelector('b').textContent,
    })))){
      const onPost=after.find(post=>post.name===(row.name==='本人'?batchPerson.name:row.name));
      if(onPost)assert.equal(row.to,onPost.post,'Employee route uses the batch destination shown on the screen');
    }
    assert.equal(await employeeComparison.locator('.rt-boarding-own b').innerText(),batchPerson.batchResult.post);
    await employeeBatch.screenshot({path:path.join(report,'batch-employee-'+engine+'.png'),fullPage:true,animations:'disabled'});
    await employeeBatch.setViewportSize({width:320,height:700});
    assert.equal(await employeeBatch.evaluate(()=>document.documentElement.scrollWidth>innerWidth),false);
    await employeeBatch.setViewportSize({width:390,height:844});
    await employeeBatch.screenshot({path:path.join(report,'batch-home-after-'+engine+'.png'),fullPage:true,animations:'disabled'});
    if(process.env.ROTATION_BATCH_BEFORE_SOURCE){
      const oldPage=await batchMember.newPage();
      await oldPage.route('**/static/js/app/rotation.js*',route=>route.fulfill({contentType:'text/javascript',body:fs.readFileSync(process.env.ROTATION_BATCH_BEFORE_SOURCE,'utf8')}));
      await oldPage.goto(base+'/?view=actionCenter');
      await oldPage.locator('[data-formal-rotation-todo] .rt-batch-comparison').waitFor();
      const oldHeight=await oldPage.locator('.rt-personal-task').evaluate(el=>el.getBoundingClientRect().height);
      const newHeight=await employeeBatch.locator('.rt-personal-task').evaluate(el=>el.getBoundingClientRect().height);
      assert(newHeight<oldHeight*.65,JSON.stringify({oldHeight,newHeight}));
      await oldPage.screenshot({path:path.join(report,'batch-home-before-'+engine+'.png'),fullPage:true,animations:'disabled'});
      fs.writeFileSync(path.join(report,'batch-home-heights-'+engine+'.json'),JSON.stringify({oldHeight,newHeight},null,2));
      await oldPage.close();
    }
    await employeeBatch.reload();await employeeBatch.locator('.rt-boarding-task .rt-boarding-route').waitFor();
    assert.equal(await employeeBatch.locator('[data-live-posts][open]').count(),0);
    await screen.setViewportSize({width:390,height:844});
    assert.equal(await screen.evaluate(()=>document.documentElement.scrollWidth>innerWidth),false);
    await screenDialog.getByRole('button',{name:'关闭',exact:true}).click();
    await boardDialog.getByRole('button',{name:'关闭',exact:true}).click();
    await clock({action:'set',date:'2026-11-05',time:'16:04:05'});
    await Promise.all([page.evaluate(()=>RT.load()),screen.evaluate(()=>RT.load())]);
    await Promise.all([
      notice(screen).waitFor({state:'hidden'}),
      notice(page).waitFor({state:'hidden'}),
    ]);
    await employeeBatch.reload();await employeeBatch.locator('.rt-boarding-task .rt-boarding-route').waitFor();
    assert.equal(await employeeBatch.locator('.rt-batch-summary').count(),0,'Five-minute expiry removes the notification');
    assert.equal(await employeeBatch.getByText('已自动排岗，直接出发',{exact:true}).count(),1,'The current system assignment remains labelled');
    const batchTask=employeeBatch.locator('.rt-boarding-task');
    const batchSnapshot=await batchTask.innerText();
    const lineId=batchPerson.batchResult.line;
    const batchDay=await board();
    const incoming=batchDay.persons.find(p=>['rest','ready','pending','exception'].includes(p.state)&&p.start<=964);
    assert(incoming,'The batch fixture provides another worker for a later push');
    const batchLine=batchDay.lines.find(l=>l.id===lineId);
    await employeeBatch.locator('[data-live-posts] summary').click();
    await post({action:'place',pid:incoming.pid,line:lineId,i:0,post_key:batchLine.posts[0].key,
      place_mode:'push',expected_snapshot:batchDay.forecastSnapshot});
    const shifted=(await board()).persons.find(p=>p.pid===batchPerson.pid);
    assert.equal(shifted.state,'onpost');
    assert.notEqual(shifted.post,batchPerson.batchResult.post);
    await employeeBatch.waitForFunction(position=>document.querySelector('.rt-live-position')?.textContent===position,`${shifted.line} 线 · ${shifted.post}`);
    assert.equal(await batchTask.innerText(),batchSnapshot,'The batch task remains visible at its original starting post');
    // Leaving the old post supersedes its batch result even if the clock is paused.
    await post({action:'pool',pid:batchPerson.pid,pool:'pending'});
    await employeeBatch.reload();await employeeBatch.locator('[data-rotation-task=arrive]').waitFor();
    assert.equal(await employeeBatch.locator('.rt-boarding-task,.rt-batch-summary').count(),0);
    await employeeBatch.screenshot({path:path.join(report,'batch-next-arrival-'+engine+'.png'),fullPage:true,animations:'disabled'});
    await employeeBatch.locator('[data-rotation-task=arrive]').click();
    await employeeBatch.getByRole('dialog',{name:'确认已到休息室',exact:true}).locator('[data-modal-confirm]').click();
    await employeeBatch.waitForFunction(()=>!document.querySelector('[data-rotation-task=arrive]'));
    let next=(await board()).persons.find(p=>p.pid===batchPerson.pid);
    assert(['rest','meal'].includes(next.state));
    const seconds=Math.round(next.readyAt*60),time=[Math.floor(seconds/3600)%24,Math.floor(seconds/60)%60,seconds%60].map(v=>String(v).padStart(2,'0')).join(':');
    await clock({action:'set',date:'2026-11-05',time});
    await employeeBatch.reload();await employeeBatch.locator('[data-rotation-task=depart]:not([disabled])').waitFor();
    assert.equal(await employeeBatch.locator('.rt-batch-summary,.rt-direct-departure').count(),0,'Only the new assignment is displayed');
    assert.equal(await employeeBatch.locator('[data-formal-rotation-todo] .rt-boarding-route').count(),1);
    await employeeBatch.screenshot({path:path.join(report,'batch-next-task-'+engine+'.png'),fullPage:true,animations:'disabled'});
    await employeeBatch.locator('[data-rotation-task=depart]').click();
    await employeeBatch.locator('[data-formal-rotation-todo] .rt-direct-departure').getByText('已手动确认，请出发').waitFor();
    assert.equal((await board()).persons.find(p=>p.pid===batchPerson.pid).state,'onpost');
    assert.equal(await employeeBatch.getByText('已自动排岗，直接出发',{exact:true}).count(),0);
    await batchMember.close();
    const relogin=await browser.newContext({viewport:{width:390,height:844}});
    await ok(await relogin.request.post(base+'/api/login',{data:{employee_no:batchPerson.pid,password:'rotation-local-2026'}}));
    const restored=await relogin.newPage();restored.on('pageerror',e=>errors.push(e.message));await restored.goto(base+'/?view=actionCenter');
    await restored.getByText('已手动确认，请出发',{exact:true}).waitFor();
    assert.equal(await restored.getByText('已自动排岗，直接出发',{exact:true}).count(),0,'Old batch does not return after a new login');
    await relogin.close();
    await screenContext.close();
    assert.deepEqual(errors,[]);await context.close();await browser.close();browser=null;
    console.log(engine+': manual and batch comparison colors match on board/screen; live batch highlight, notice expiry, mobile layout and route checks PASS');
  }
}finally{if(browser)await browser.close();if(server&&server.exitCode===null){server.kill();await new Promise(r=>server.once('exit',r));}fs.writeFileSync(path.join(report,'server.log'),log);}}
main().catch(error=>{console.error(error);console.error(log.slice(-2500));process.exitCode=1;});

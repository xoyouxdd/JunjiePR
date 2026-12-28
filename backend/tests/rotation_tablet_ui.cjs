'use strict';
// Actual screen templates, renderer and CSS; synthetic data, no business writes.
const assert=require('node:assert/strict'),fs=require('node:fs'),path=require('node:path');
const {chromium}=require('./support/browser-runtime.cjs');
const {createScreenFixture}=require('./support/rotation-screen-fixture.cjs');
const out=path.resolve(__dirname,'../../.handover_review');
const postStress={
  label:'上协轮岗主通道入口与准备区联合协助岗位',
  name:'司马晓筠·高峰期主通道与备用岗联合支援伙伴',
  note:'Trainer Fundamental@DU · 班表安排请联系当天协调人员 <&>',
};
function fixture(){
  const persons=[],names=['林晓晨','陈雨欣','李佳宁','王思远','周乐怡','张明轩','黄子涵','许嘉宁','赵雨桐','杨文昊'];let seq=0;
  const person=(state,extra={})=>{const p={pid:String(++seq),name:names[(seq-1)%names.length][0]+names[Math.floor((seq-1)/names.length)%names.length].slice(1),state,role:'rotation',flags:[],tags:[],start:420,end:1080,lineStart:480-(seq%9)*3,...extra};persons.push(p);return p;};
  const definitions=[['A1','A',['塔台','上客1','上协1','下协','大出口商店']],['A2','A',['饮水童车','小C','核销','身高墙','分组1']],['B1','B',['塔台协助','上客2','上协2','分组2','快迎2']],['B2','B',['迎宾童车','迎宾','豹协','汇合','快速汇合']],['C1','C',['上客3','上协3','预演','预演协助','单人队末']],['C2','C',['快迎1','单人迎宾','分组3','上客4','上协4']],['D1','D',['河马池','铁出口','迎宾协助','下客1','下客2']],['D2','D',['铁A','铁B','铁C']],['E','E',['队末','城内巡视']]];
  const lines=definitions.map(([id,group,posts],j)=>({id,group,active:j<7,posts:Array.from({length:id==='E'?2:6},(_,i)=>{
    const stress=j===0&&i===3;
    const name=stress?postStress.label:posts[i]??(i===5?'末端备用岗':'巡游交接岗位');
    const scheduled=j===0&&i===4,standby=j>=7,vacant=j===1&&i===5;
    const p=scheduled||vacant||id==='E'?null:person(standby?'notyet':'onpost',{
      line:id,post:name,...(i===2?{name:'欧阳沐辰·现场支援',mealEligible:true,preparing:standby?null:'推下班'}:{}),
      ...(i===3?{name:'司马晓筠·轮岗伙伴',flags:['7点岗'],mealEligible:true,preparing:standby?null:'推病假'}:{}),
      ...(stress?{name:postStress.name,note:postStress.note,missedCheckIn:true}:{}),
      ...(j===0&&i===0?{entrySortAt:450+5/60}:{}),
    });
    return {name,key:`${id}#${i}`,open:!scheduled&&!standby,opened:!scheduled,openAt:scheduled?'09:00':null,
      closeAt:j===1&&i===3?'08:45':null,occ:p?.pid||null,...(stress?{plannedHold:true}:{})};
  })}));
  for(const [i,deadlineAt] of [483,482,481.2,481.1,480.5].entries())person('ready',{
    pid:`priority-${i}`,name:`待上岗测试 ${i+1}`,readyAt:480,canDepart:true,breakKind:i===2?'meal':'rest',
    task:{deadlineAt,routes:i===4?[{name:'测试伙伴',from:'休息室',to:'上客1'}]:[]},
    assign:{line:['A1','C2','D1'][i%3],departAt:480,why:'正常轮岗'},
  });
  for(let i=0;i<14;i++)person('walkback',{pid:`waiting-${i}`,walkbackSince:475-i,after:'rest',mealEligible:i%2===0});
  const samples=[['王晓峰','off'],['陆燕','opening'],['欧阳明远','out'],['司马若云清','sick']];
  for(let i=15;i>=0;i--){
    const [name,kind]=samples[i]||[`休息伙伴 ${i+1}`];
    const assign=kind||i%3===0?{line:'B1',kind:kind||'push',mode:'push',departAt:484+i}:null;
    person('rest',{pid:`rest-${i}`,name,readyAt:484+i,assign,breakKind:i===2?'meal_rest':'rest'});
  }
  for(let i=5;i>=0;i--)person('meal',{pid:`meal-${i}`,name:`餐休伙伴 ${i+1}`,readyAt:506+i*3});
  person('done',{pid:'sick',name:'病假测试',leaveReason:'病假'});
  person('away',{pid:'outside',name:'出圈测试',away:{reason:'专项任务'}});
  person('notyet',{pid:'future-outside',name:'待出圈测试',initialPool:'away',start:900});
  person('excluded',{pid:'ojt',name:'OJT测试',role:'excluded',label:'OJT D3',rosterNameRemark:'新人复训'});
  person('done',{pid:'ended',name:'已下班测试'});
  person('notyet',{pid:'later',name:'待到班测试',start:900});
  for(let i=0;i<46;i++)person('done',{name:`下班人员 ${i+1}`});
  person('notyet',{pid:'check-in',name:'可签到测试',upcomingShift:true,start:485,canBatchCheckIn:true});
  person('exception',{pid:'timeout',name:'上岗超时测试',exception:{assignment:{line:'A1'},allowedAt:470,at:473,deadlineAt:473}});
  for(let i=1;i<=3;i++)person('exception',{name:`超时伙伴 ${i}`,exception:{assignment:{line:'A1'},allowedAt:470-i,at:473-i,deadlineAt:473-i}});
  const off=[
    {pid:'sick-shift',name:'当前班次病假',label:'病假',start:470,end:500},
    {pid:'sick-later',name:'后续班次病假',label:'病假',start:510,end:600},
    {pid:'sick-ended',name:'已结束班次病假',label:'病假',start:450,end:480},
    {pid:'sick-all-day',name:'未标时间的病假',label:'病假'},
  ];
  const date='2026-10-11';
  return {version:1,clock:{date,minute:480,paused:true,mode:'sim'},settings:{departEarly:0},day:{date,status:'live',ruleVersion:2,taskWorkflow:2,lines,persons,off}};
}
async function testScreenWithOlderSharedScripts(browser,origin){
  const page=await browser.newPage({viewport:{width:2000,height:1200}});
  try{
    const scripts=[['rotation-common.js','rotationLineCollapsed'],['rotation-workflow.js','rotationBatchNotice']];
    for(const [file,fn] of scripts){
      const current=fs.readFileSync(path.resolve(__dirname,'../app/static/js',file),'utf8');
      const older=current.replace(`function ${fn}(`,`function legacy${fn}(`);
      assert.notEqual(older,current);
      await page.route(url=>url.pathname.endsWith('/'+file),route=>route.fulfill({contentType:'text/javascript',body:older}));
    }
    await page.goto(`${origin}/`);
    await page.locator('.rt-screen-live [data-f-slot], #rtApp .rt-empty').first().waitFor();
    assert.equal(await page.locator('#rtApp .rt-empty').count(),0,await page.locator('#rtApp .rt-empty').allTextContents());
    assert(await page.locator('.rt-screen-live [data-f-slot]').count()>0);
  }finally{await page.close();}
}
async function testScreenWithoutSubgrid(browser,origin){
  const page=await browser.newPage({viewport:{width:2000,height:1200},hasTouch:true,isMobile:true});
  try{
    await page.route('**/rotation-screen-tablet.css*',async route=>{
      const response=await route.fetch();
      const body=(await response.text())
        .replaceAll('@supports (grid-template-rows: subgrid)','@supports (display: invalid-test-value)')
        .replaceAll('@supports not (grid-template-rows: subgrid)','@supports (display: grid)');
      await route.fulfill({response,body});
    });
    await page.goto(`${origin}/`);
    const lines=page.locator('.rt-lines');
    await lines.locator('.rt-post').first().waitFor();
    const aligned=async()=>{
      const layout=await lines.evaluate(group=>{
        const rows=[...group.querySelectorAll('.rt-post')];
        const heights=rows.map(row=>row.offsetHeight);
        const firstPosts=[...group.querySelectorAll('.rt-line')].slice(0,4)
          .map(line=>line.querySelector('.rt-post').getBoundingClientRect().top);
        return {heights,firstPosts,bottom:Math.max(...rows.map(row=>row.getBoundingClientRect().bottom))};
      });
      assert.equal(layout.heights.length,48);
      assert.equal(new Set(layout.heights).size,1,`Unequal fallback post heights: ${layout.heights}`);
      assert(Math.max(...layout.firstPosts)-Math.min(...layout.firstPosts)<1,'Post rows must start at the same height');
      return layout.bottom;
    };
    const bottom=await aligned();
    assert(bottom<=1200,`All 48 posts should fit in the iPad viewport; bottom ${bottom}`);
    await page.setViewportSize({width:1700,height:1050});
    await page.evaluate(()=>new Promise(resolve=>requestAnimationFrame(()=>requestAnimationFrame(resolve))));
    await aligned();
    await page.evaluate(()=>{
      const seen=new Set();
      RT.data.day.persons=RT.data.day.persons.filter(person=>{
        if(!['rest','meal'].includes(person.state))return true;
        if(seen.has(person.state))return false;
        seen.add(person.state);
        return true;
      });
      RT.render();
    });
    const rest=await page.locator('#screen-pool-rest').boundingBox();
    const meal=await page.locator('#screen-pool-meal').boundingBox();
    assert(rest.y+rest.height<=meal.y,'Small rest and meal pools must remain stacked in that order');
  }finally{await page.close();}
}
async function testScreenRecoversFromInitialFailure(browser,origin){
  const page=await browser.newPage();
  let release, first=true;
  const retry=new Promise(resolve=>{release=resolve;});
  try{
    await page.route('**/api/rotation-screen/state',async route=>{
      if(first){first=false;return route.fulfill({status:500,contentType:'text/plain',body:'Internal Server Error'});}
      await retry;
      return route.continue();
    });
    await page.goto(`${origin}/`);
    await page.getByRole('heading',{name:'无法加载大屏'}).waitFor();
    assert.match(await page.locator('#rtApp').innerText(),/HTTP 500/);
    release();
    await page.locator('.rt-screen-live .rt-line').first().waitFor();
    assert.equal(await page.locator('#rtApp .rt-empty').count(),0);
  }finally{release();await page.close();}
}
async function testAssignedMorningCheckIn(browser){
  for(const start of [420,435]){
    const state=fixture();
    const original=state.day.lines[0].posts[0];
    const worker=state.day.persons.find(p=>p.pid===original.occ);
    const line=start===420?state.day.lines[0]:state.day.lines.find(line=>line.id==='E');
    const post=line.posts[0];
    if(post!==original){
      original.occ=null;
      line.active=true;
      Object.assign(post,{occ:worker.pid,open:true,opened:true});
    }
    const token='b'.repeat(64);
    state.clock.minute=start-10;
    Object.assign(worker,{start,line:line.id,state:'notyet',canBatchCheckIn:true,confirmationTokens:{batch_check_in:token}});
    Object.assign(post,{prearranged:true,pendingCheckIn:true});
    const screen=createScreenFixture(state);
    const origin=await screen.start();
    const page=await browser.newPage({viewport:{width:1000,height:600}});
    try{
      let requestBody;
      await page.route('**/api/rotation-screen/act',async route=>{
        requestBody=route.request().postDataJSON();
        Object.assign(worker,{canBatchCheckIn:false,batchCheckedIn:true,confirmationTokens:{}});
        delete post.pendingCheckIn;
        screen.updateDay(state.day);
        await route.fulfill({json:{executed:true}});
      });
      await page.goto(origin+'/rotation/screen');
      const slot=page.locator(`[data-f-slot="${line.id}#0"]`);
      const atPost=slot.getByRole('button',{name:worker.name+'签到'});
      const inRest=page.locator(`[data-f-pool="rest"] [data-f-check-in="${worker.pid}"]`);
      await page.locator('.rt-screen-live').waitFor();
      if(line.id==='E'){
        await inRest.waitFor();
        await page.locator('[data-screen-toggle-e]').click();
        await atPost.waitFor();
        assert.equal(await inRest.count(),0);
        await page.locator('[data-screen-toggle-e]').click();
      }
      const action=line.id==='E'?inRest:atPost;
      await action.waitFor();
      assert.equal(await action.innerText(),'已到');
      assert.equal(await page.locator(`[data-f-check-in="${worker.pid}"]`).count(),1);
      assert.equal(await page.locator('[data-f-pool="checkin"]').count(),0);
      await action.click();
      await action.waitFor({state:'detached'});
      assert.equal(requestBody.action,'batch_check_in');
      assert.equal(requestBody.pid,worker.pid);
      assert.equal(requestBody.confirmation_token,token);
      assert.equal(await page.locator('[data-f-check-in="'+worker.pid+'"]').count(),0);
      if(line.id!=='E')assert.equal(await slot.locator('.rt-post-name').innerText(),worker.name);
    }finally{await page.close();await screen.close();}
  }
}
async function main(){
  const screen=createScreenFixture(fixture(), {demo:true});
  const preview=process.argv.includes('--serve');
  const origin=await screen.start(preview?18112:0);
  if(preview){console.log(`Tablet layout preview: ${origin}/`);return;}
  let browser;
  try{browser=await chromium.launch({channel:'msedge',headless:true});await testAssignedMorningCheckIn(browser);await testScreenWithOlderSharedScripts(browser,origin);await testScreenWithoutSubgrid(browser,origin);await testScreenRecoversFromInitialFailure(browser,origin);fs.mkdirSync(out,{recursive:true});for(const [width,height] of [[2000,1200],[1920,1080],[1280,800],[1366,1024],[1180,820],[1024,768],[1000,600],[800,1280],[600,1000],[390,844]]){
    const scenario=fixture();
    screen.updateState(scenario);
    const page=await browser.newPage({viewport:{width,height}}),errors=[];page.on('pageerror',e=>errors.push(e.message));await page.goto(`${origin}/`);
    // Countdown expiry, reconnect and polling must all read the scenario under test.
    async function showScenario(snapshot) {
      screen.updateState(snapshot);
      await page.evaluate(()=>RT.load());
    }
    await page.locator('.rt-screen-live .rt-line').first().waitFor();
    assert.equal(await page.locator('.rt-line').count(),9);
    const toggleE=page.locator('[data-screen-toggle-e]');
    assert.match(await toggleE.innerText(),/未开线/);
    assert.equal(await toggleE.getAttribute('aria-expanded'),'false');
    assert.equal(await page.locator('[data-f-slot^="E#"]').count(),0);
    assert.equal(await page.locator('.rt-post-entry-time').count(),0);
    const firstPost=page.locator('[data-f-slot="A1#0"]');
    const timeText=await firstPost.locator('.rt-screen-post-meta').textContent();
    assert.equal(timeText,'下班 18:00');
    assert.match(await page.locator('[data-f-slot="A1#4"]').innerText(),/待加岗\s+09:00/);
    const longPost=page.locator('[data-f-slot="A1#3"]');
    for(const [selector,value] of [['.rt-pn',postStress.label],['.rt-post-name',postStress.name],['.rt-screen-post-note',postStress.note]]){
      const field=longPost.locator(selector);
      assert.equal(await field.textContent(),value);
      if(selector==='.rt-pn'){
        assert(await field.evaluate(el=>el.scrollWidth<=el.clientWidth+1 && el.scrollHeight<=el.clientHeight+1 && getComputedStyle(el).whiteSpace==='normal'));
        continue;
      }
      assert(await field.evaluate(el=>el.scrollWidth>el.clientWidth&&getComputedStyle(el).textOverflow==='ellipsis'),
        `${width}: ${selector} should truncate at the assigned width`);
    }
    const postSizes=await page.locator('.rt-lines .rt-post').evaluateAll(posts=>
      posts.map(post=>{const r=post.getBoundingClientRect();return [r.width,r.height];}));
    const minPostHeight=width>=1600&&height>=900&&width>height?38:width>=900&&width>height?40:49;
    assert(postSizes.every(([w,h])=>Math.abs(w-postSizes[0][0])<1&&h>=minPostHeight),
      `${width}: post cards should keep their column width and minimum height`);
    assert(postSizes.every(([,h])=>Math.abs(h-postSizes[0][1])<1),
      `${width}: marked, scheduled, inactive and ordinary posts must all have equal heights`);
    const longPostMarks=longPost.locator('.rt-screen-slot-marks .rt-badge');
    assert.equal(await longPostMarks.count(),5);
    assert(await longPostMarks.evaluateAll(items=>items.every(el=>{
      const card=el.closest('.rt-post').getBoundingClientRect(),mark=el.getBoundingClientRect();
      const note=el.closest('.rt-post').querySelector('.rt-screen-post-note').getBoundingClientRect();
      const clearOfNote=note.bottom<=mark.top||note.right<=mark.left;
      return clearOfNote&&mark.bottom<=card.bottom-1&&mark.right<=card.right-1;
    })),`${width}: badges should fit beside or below the roster note`);
    if(width===2000){
      assert(await longPostMarks.evaluateAll(items=>items.every(el=>el.scrollWidth<=el.clientWidth+1)),
        'All five badges should remain readable beside a long note on the large screen');
    }
    assert.equal(await page.locator('.rt-screen-live [data-f-pool]').count(),6);
    const pool=key=>page.locator(`[data-f-pool="${key}"]`);
    const count=key=>page.locator(`[data-screen-count="${key}"]`).innerText();
    const total=key=>page.locator(`[data-rotation-total="${key}"]`).innerText();
    assert(await page.locator('#rtScreenSummary').isVisible());
    assert.deepEqual(await Promise.all(['pending','ready','exception'].map(count)),['14','5','4']);
    assert.match(await page.locator('[data-screen-metric="exception"]').innerText(),/异常区/);
    assert.match(await pool('exception').locator('h2').innerText(),/异常区/);
    const totals=()=>Promise.all(['posts','rest','sick','away'].map(total));
    assert.deepEqual(await totals(),['41','30','3','1']);
    const totalsBox=await page.locator('#rtScreenTotals').boundingBox();
    assert(totalsBox.x+totalsBox.width<=width);
    if(width>1040){
      const summaryBox=await page.locator('#rtScreenSummary').boundingBox();
      assert(totalsBox.x>=summaryBox.x+summaryBox.width);
    }
    assert.equal(await pool('ready').count(),0);
    assert.equal(await pool('rest').locator('[data-f-board]').count(),5);
    assert.equal(await page.locator('[data-f-board]').count(),5);
    assert.equal(await pool('rest').locator('[data-f-board]').first().getAttribute('data-f-board'),'priority-4');
    assert.equal((await pool('rest').locator('[data-f-board="priority-0"]').innerText()).replace(/\s+/g,' '),'上岗 180s');
    assert.equal(await pool('pending').locator('[data-f-arrive]').count(),14);
    assert.equal(await pool('pending').locator('[data-f-arrive]').first().getAttribute('data-f-arrive'),'waiting-13');
    assert.equal(await pool('checkin').count(),0);
    const checkInAction=pool('rest').locator('[data-f-check-in="check-in"]');
    assert.equal(await checkInAction.count(),1);
    assert(await checkInAction.isVisible());
    if(width>=900&&width>height){
      const restAction=pool('pending').locator('[data-f-arrive]').first();
      assert.equal((await checkInAction.boundingBox()).height,(await restAction.boundingBox()).height);
    }
    await page.evaluate(()=>RT.render());
    assert(await checkInAction.isVisible());
    assert.equal(await pool('rest').locator('[data-f-check-in]').count(),1);
    const restNames=pool('rest').locator('.rt-screen-person-name');
    const samples=['王晓峰','陆燕','欧阳明远','司马若云'];
    const sampleCards=samples.map(name=>pool('rest').locator('.rt-chip').filter({has:page.getByText(name,{exact:true})}));
    const nameSizes=await Promise.all(sampleCards.map(card=>card.locator('.rt-screen-person-name').evaluate(el=>parseFloat(getComputedStyle(el).fontSize))));
    assert.equal(nameSizes[0],nameSizes[1]);
    assert.equal(nameSizes[2],nameSizes[3]);
    assert(nameSizes[2]<nameSizes[0]);
    assert.equal(await restNames.filter({hasText:'司马若云'}).getAttribute('title'),'司马若云清');
    for(const [i, label] of ['推下班','加岗','推出圈','推病假'].entries()){
      const card=sampleCards[i];
      assert.equal(await card.locator('.rt-screen-board-label').innerText(),i===2?'08:06可上岗':`休息至 08:0${4+i}`);
      assert.equal(await card.locator('.rt-go').innerText(),'预计 B1');
      assert.equal(await card.locator('.rt-screen-task-badge').innerText(),label);
      assert(await card.evaluate(element=>{
        const size=()=>[element.getBoundingClientRect().width,element.getBoundingClientRect().height].join(' ');
        const before=size(),badge=element.querySelector('.rt-screen-task-badge');
        const name=element.querySelector('.rt-screen-person-name'),line=element.querySelector('.rt-go');
        const range=document.createRange();range.selectNodeContents(name);
        const fits=!element.querySelector('.rt-screen-person-end') && name.scrollWidth<=name.clientWidth+1
          &&line.getBoundingClientRect().right<=badge.getBoundingClientRect().left+1
          &&badge.getBoundingClientRect().right<=element.querySelector('.rt-screen-assignment').getBoundingClientRect().right+1
          &&getComputedStyle(name).textOverflow==='clip';
        badge.hidden=true;
        const sameSize=size()===before;
        badge.hidden=false;
        return fits&&sameSize;
      }),`${width}: ${label} must fit without changing the card size`);
    }
    const mealCard=pool('meal').locator('.rt-chip').first();
    assert.match(await mealCard.innerText(),/用餐中/);
    assert.match(await mealCard.innerText(),/08:26可上岗\s+26分00秒/);
    for(const region of ['rest','meal']){
      const buttons=pool(region).locator('[data-screen-board-button]');
      assert(await buttons.evaluateAll(items=>items.every(button=>{
        const box=button.getBoundingClientRect();
        if(button.classList.contains('is-rest-countdown')){
          const [top,bottom]=[...button.children].map(el=>el.getBoundingClientRect());
          if(top.bottom>bottom.top || Math.abs((top.left+top.right)-(bottom.left+bottom.right))>2)return false;
        }else if(getComputedStyle(button).textAlign!=='left')return false;
        return [...button.children].every(span=>{
          const range=document.createRange();
          range.selectNodeContents(span);
          const text=range.getBoundingClientRect();
          return text.left>=box.left && text.right<=box.right+1 && text.top>=box.top-1 && text.bottom<=box.bottom+1;
        });
      })),`${width}: ${region} button text should fit within the confirmation box`);
    }
    assert(await pool('exception').getByText('上岗超时',{exact:true}).isVisible());
    assert.equal(await pool('exception').locator('.rt-chip:visible').count(),4);
    assert(await pool('exception').locator('.rt-chip').first().getByText('超时伙伴',{exact:true}).isVisible());
    const exceptionBox=await pool('exception').boundingBox();
    assert(exceptionBox.y<=(await pool('rest').boundingBox()).y);
    assert(exceptionBox.y<=(await pool('meal').boundingBox()).y);
    const restBox=await pool('rest').boundingBox();
    assert(restBox.y+restBox.height<=(await pool('meal').boundingBox()).y,`${width}: rest must appear above the meal pool`);
    for(const [region,name] of [['away','病假测试'],['away','出圈测试'],['away','OJT测']]){
      assert.equal(await pool(region).getByText(name,{exact:true}).count(),1);
      assert.equal(await page.locator('.rt-pool').getByText(name,{exact:true}).count(),1);
    }
    assert(await pool('away').getByText('不轮岗 · OJT D3 · 新人复训',{exact:true}).isVisible());
    const other=pool('other');
    const ended=other.locator('.rt-shift-group').filter({hasText:'07:00–18:00'});
    const later=other.locator('.rt-shift-group').filter({hasText:'15:00–18:00'});
    assert.equal(await other.locator('.rt-shift-group').count(),2);
    assert.equal(await other.locator('.rt-shift-group[open]').count(),0);
    assert.equal(await other.getByText('已下班测',{exact:true}).isVisible(),false);
    await ended.locator('summary').click();
    assert(await other.getByText('已下班测',{exact:true}).isVisible());
    assert.equal(await other.getByText('待到班测',{exact:true}).isVisible(),false);
    assert(await other.locator('[title="下班人员 46"]').isVisible());
    await later.locator('summary').click();
    assert(await other.getByText('待到班测',{exact:true}).isVisible());
    await ended.locator('summary').click();
    await later.locator('summary').click();
    assert(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth),`${width}: horizontal overflow`);
    const pending=pool('pending'),pendingCards=pending.locator(':scope > .rt-chips');
    const arrivals=pending.locator('[data-f-arrive]');
    const rowsFit=list=>list.evaluate(el=>{
      const box=el.getBoundingClientRect(), cards=[...el.querySelectorAll('.rt-chip')];
      return el.scrollHeight<=el.clientHeight+1&&cards.every(card=>{
        const bounds=card.getBoundingClientRect(), button=card.querySelector('button').getBoundingClientRect();
        return bounds.top>=box.top-1&&bounds.bottom<=box.bottom+1&&button.bottom<=bounds.bottom+1;
      });
    });
    const actionsAligned=(list,selector)=>list.locator(selector).evaluateAll(buttons=>{
      const bounds=buttons.map(button=>({row:button.parentElement.getBoundingClientRect().top,
        bottom:button.getBoundingClientRect().bottom}));
      return bounds.every(a=>bounds.every(b=>Math.abs(a.row-b.row)>1||Math.abs(a.bottom-b.bottom)<1));
    });
    assert.equal(await pendingCards.locator('[data-f-arrive]:visible').count(),14);
    assert.equal(await pending.locator('details').count(),0);
    assert.equal(await pool('rest').locator('[data-f-board]:visible').count(),5);
    const columns=list=>list.evaluate(el=>getComputedStyle(el).gridTemplateColumns.trim().split(/\s+/).length);
    if(width>=560){
      const lines=await page.locator('.rt-lines').boundingBox();
      for(const region of ['exception','pending','rest']){
        const section=await pool(region).boundingBox();
        assert(section.x>=lines.x+lines.width-1 && section.x+section.width<=width+1,
          `${width}: ${region} must fit to the right of the posts`);
      }
      const cardWidth=(await pending.locator('.rt-chip').first().boundingBox()).width;
      if(width<=height){
        assert.equal(await columns(pending.locator(':scope > .rt-chips')),2);
        assert.equal(await columns(page.locator('.rt-lines')),width<740?2:3);
      }
      if(width>height){
        assert.equal(await columns(page.locator('.rt-lines')),4);
        assert.equal(await columns(pending.locator(':scope > .rt-chips')),5);
        const board=await page.locator('.rt-board').boundingBox();
        const sidebar=await page.locator('.rt-screen-priority').boundingBox();
        assert(Math.abs((board.width-8)*.43-sidebar.width-96/2.54)<3);
        for(const action of [arrivals.first(),pool('rest').locator('[data-f-board]').first()]){
          const {height:buttonHeight}=await action.boundingBox();
          assert(buttonHeight>=24&&buttonHeight<=30,`${width}: compact personnel action height`);
        }
        assert(cardWidth<180,`${width}: landscape person cards should stay compact`);
      }
    }else{
      assert.equal(await columns(pending.locator(':scope > .rt-chips')),2);
    }
    assert(await rowsFit(pendingCards),`${width}: pending cards and buttons must all be visible in one grid`);
    assert(await actionsAligned(pendingCards,'[data-f-arrive]'),`${width}: arrival buttons in each row should share a baseline`);
    assert(await actionsAligned(pool('rest'),'[data-screen-board-button]'),`${width}: rest and boarding buttons in each row should share a baseline`);
    const lastArrival=arrivals.last();
    await lastArrival.scrollIntoViewIfNeeded();
    assert(await lastArrival.evaluate(el=>{
      const {top,bottom}=el.getBoundingClientRect();
      const list=el.closest('.rt-chips').getBoundingClientRect();
      return top>=Math.max(0,list.top)-1&&bottom<=Math.min(innerHeight,list.bottom)+1;
    }));
    assert.equal(await page.locator('.pending-add').count(),1);assert.deepEqual(errors,[]);
    if(width===390){
      await lastArrival.click();
      assert.match(await page.locator('#toast').innerText(),/布局演示，仅展示排版/);
      assert.equal(await page.getByRole('dialog').count(),0);
    }
    await page.evaluate(()=>scrollTo(0,0));
    const largeScreen=width>=1920;
    await page.screenshot({path:path.join(out,`rotation-tablet-${width}x${height}.png`),fullPage:!largeScreen});
    if(largeScreen){
      const slots=page.locator('.rt-lines [data-f-slot]');
      assert.equal(await slots.count(),48);
      const bottom=await slots.evaluateAll(items=>Math.max(...items.map(node=>node.getBoundingClientRect().bottom)));
      if(bottom>height+1){
        const lines=await page.locator('.rt-lines .rt-line').evaluateAll(items=>items.map(node=>({top:Math.round(node.getBoundingClientRect().top),postHeights:[...node.querySelectorAll('[data-f-slot]')].map(post=>Math.round(post.getBoundingClientRect().height))})));
        assert.fail(`8 lines × 6 posts must fit the ${width}x${height} opening viewport, bottom ${bottom}. ${JSON.stringify(lines)}`);
      }
      if(width===2000){
        const {y,height:buttonHeight}=await toggleE.boundingBox();
        assert(y+buttonHeight<=height+1,'The E line toggle should also fit in the 2000×1200 opening viewport');
      }
    }
    await page.evaluate(()=>{
      const e=RT.data.day.lines.find(line=>line.id==='E');
      e.active=true;e.posts.forEach(post=>{post.open=true;});RT.render();
    });
    assert.equal(await page.locator('[data-f-slot^="E#"]').count(),0);
    await toggleE.click();
    await page.evaluate(()=>{RT.data.day.lines[0].sortAt=467;RT.render();});
    assert.equal(await toggleE.getAttribute('aria-expanded'),'true');
    assert.deepEqual(await page.locator('[data-f-slot^="E#"] .rt-pn').allTextContents(),['队末','城内巡视']);
    if(width===1000){
      const marks=page.locator('.rt-screen-slot-marks');
      const occupiedMarks=marks.filter({hasText:'准备下班'}).first();
      assert(await occupiedMarks.evaluate(el=>{
        const marks=el.getBoundingClientRect(),post=el.closest('.rt-post');
        const label=post.querySelector('.rt-pn').getBoundingClientRect();
        const main=post.querySelector('.rt-post-person-main').getBoundingClientRect();
        return Math.abs(marks.left-label.left)<1&&marks.top>=main.bottom;
      }));
      const two=await marks.locator('.p7').first().evaluate(el=>parseFloat(getComputedStyle(el).fontSize));
      const four=await marks.getByText('准备下班',{exact:true}).first().evaluate(el=>parseFloat(getComputedStyle(el).fontSize));
      assert(two>four);
    }
    await toggleE.click();
    await page.evaluate(()=>{
      const e=RT.data.day.lines.find(line=>line.id==='E');
      e.active=false;e.posts.forEach(post=>{post.open=false;});RT.render();
    });
    assert.equal(await page.locator('[data-f-slot^="E#"]').count(),0);
    scenario.clock.minute=431;
    scenario.day.persons.push(
      {pid:'waiting715',name:'待开始休息测试',state:'notyet',role:'rotation',canBatchCheckIn:true,start:435,end:975,flags:[],tags:[]},
      {pid:'op-before',name:'待到班OP测试',state:'notyet',role:'op',start:300,end:780,flags:[],tags:[]},
    );
    await showScenario(scenario);
    const unopened=page.locator('[data-f-pool="rest"] .rt-chip').filter({has:page.locator('[title="待开始休息测试"]')});
    assert.match(await unopened.innerText(),/07:15 开始休息/);
    assert.equal(await unopened.locator('[data-f-check-in="waiting715"]').count(),1);
    const waitingWorker=scenario.day.persons.find(p=>p.pid==='waiting715');
    Object.assign(waitingWorker,{initialPool:'rest',upcomingShift:true,batchCheckedIn:true,canBatchCheckIn:false,
      previewAssign:{line:'B1',kind:'push7',departAt:435}});
    await showScenario(scenario);
    assert.match(await unopened.innerText(),/推7点/);
    assert.match(await unopened.innerText(),/已签到/);
    assert.doesNotMatch(await unopened.innerText(),/开始休息/);
    waitingWorker.previewAssign.departAt=450;
    await showScenario(scenario);
    assert.match(await unopened.innerText(),/07:15 开始休息/);
    for(const field of ['initialPool','upcomingShift','batchCheckedIn','previewAssign'])delete waitingWorker[field];
    const pendingOP=pool('pending').locator('.rt-chip').filter({has:page.locator('[title="待到班OP测试"]')});
    assert.match(await pendingOP.textContent(),/OP · 05:00到班/);
    assert.equal(await pendingOP.locator('button').count(),0);
    assert.deepEqual(await totals(),['41','30','2','1']);
    scenario.clock.minute=435;
    Object.assign(scenario.day.persons.find(p=>p.pid==='waiting715'),{state:'rest',canBatchCheckIn:false,readyAt:450});
    await showScenario(scenario);
    const waitingBoardButton=unopened.getByRole('button',{name:'休息至 07:30 15分00秒',exact:true});
    assert(await waitingBoardButton.isDisabled());
    scenario.clock.minute=500;
    scenario.day.persons=scenario.day.persons.filter(p=>p.pid!=='waiting715');
    Object.assign(scenario.day.persons.find(p=>p.pid==='outside'),{state:'rest',away:null,readyAt:525});
    await showScenario(scenario);
    assert.deepEqual(await totals(),['41','31','2','0']);
    scenario.clock.minute=510;
    await showScenario(scenario);
    assert.equal(await total('sick'),'3');
    const single=fixture();
    const timeout=single.day.persons.find(p=>p.pid==='timeout');
    Object.assign(timeout,{canReportException:true,canResolveException:true,confirmationTokens:{resolve_exception:'a'.repeat(64)}});
    single.day.persons=single.day.persons.filter(p=>p.pid==='timeout'||p.pid==='rest-0'||!['exception','rest','ready','meal','notyet'].includes(p.state));
    await showScenario(single);
    await page.evaluate(()=>RT.load());
    assert.equal(await count('exception'),'1');
    for(const region of ['exception','rest']){
      const section=pool(region),card=section.locator('.rt-chip');
      assert.equal(await card.count(),1);
      assert.equal(await section.locator('h2 .rt-n').innerText(),'1');
      const area=await section.boundingBox(),box=await card.boundingBox();
      assert(box.x-area.x<18,`${width}: the only card in ${region} should align to the left`);
      assert(box.x+box.width<=area.x+area.width+1,`${width}: the only card in ${region} should fit`);
    }
    const exceptionAction=pool('exception').getByRole('button',{name:'填写原因并结束异常'});
    const exceptionHeight=(await exceptionAction.boundingBox()).height;
    assert(exceptionHeight<=50,`${width}: an exception action should stay on at most two lines`);
    if(width>=1920){
      assert(Math.abs(exceptionHeight-(await arrivals.first().boundingBox()).height)<1,`${width}: exception and arrival buttons should have the same height`);
    }
    if(width===2000){
      const longName='欧阳沐辰（休息区长姓名排版测试）';
      const longNote='需要交接的备注 <&>，用于检查长内容是否会把卡片撑开';
      const longReason='正常轮岗，需要完成交接后再前往指定岗位';
      const person=single.day.persons.find(p=>p.pid==='rest-0');
      Object.assign(person,{
        name:longName,note:longNote,mealEligible:true,breakKind:'meal_rest',
        assign:{...person.assign,why:longReason},
      });
      single.day.persons.find(p=>p.pid==='outside').away.reason='专项任务\n'+longNote;
      await showScenario(single);
      const restCard=pool('rest').locator('.rt-chip');
      const arrivalCard=pool('pending').locator('.rt-chip').first();
      const restSize=await restCard.boundingBox();
      assert(restSize.height<125,'Two-line countdown should fit the compact card');
      for(const card of [arrivalCard,pool('exception').locator('.rt-chip'),pool('away').locator('.rt-chip').first()]){
        const size=await card.boundingBox();
        assert(Math.abs(size.width-restSize.width)<1,'person cards should keep the same width across pools');
      }
      assert((await arrivalCard.boundingBox()).height<70,'A pending card should not reserve space for other pools');
      assert((await pool('away').locator('.rt-chip').first().boundingBox()).height<60,
        'An away card should not reserve space for an action button');
      const outsideCard=pool('away').locator('.rt-chip').filter({hasText:'出圈测试'}).filter({hasNotText:'待出圈测试'});
      assert.equal(await restCard.locator('strong').textContent(),'欧阳沐辰');
      assert.equal(await restCard.locator('strong').getAttribute('title'),longName);
      assert.equal(await restCard.locator('.rt-go').textContent(),'预计 B1');
      for(const [line,value] of [
        [restCard.locator('.rt-screen-person-note'),longNote],
        [outsideCard.locator('.rt-sub'),'专项任务 '+longNote],
      ]){
        assert.equal(await line.textContent(),value);
        const metrics=await line.evaluate(el=>{
          const style=getComputedStyle(el);
          return {
            horizontalOverflow:el.scrollWidth-el.clientWidth,
            verticalOverflow:el.scrollHeight-el.clientHeight,
            textOverflow:style.textOverflow,whiteSpace:style.whiteSpace,
          };
        });
        assert(metrics.horizontalOverflow>0&&metrics.verticalOverflow<=1&&metrics.textOverflow==='ellipsis'&&metrics.whiteSpace==='nowrap',
          `${value} should truncate horizontally while keeping a readable line: ${JSON.stringify(metrics)}`);
      }
      assert.equal(await restCard.getByRole('button',{name:/^\d{2}:\d{2}可上岗 \d+分\d{2}秒$/}).isDisabled(),true);
      assert(await restCard.evaluate(card=>{
        const button=card.querySelector('button').getBoundingClientRect();
        const meta=card.querySelector('.rt-go').getBoundingClientRect();
        return meta.bottom<=button.top&&button.bottom<=card.getBoundingClientRect().bottom;
      }));
      await page.evaluate(()=>scrollTo(0,0));
      await page.screenshot({path:path.join(out,'rotation-tablet-2000x1200-single-cards.png')});
    }
    single.day.persons=single.day.persons.filter(p=>p.state==='onpost');
    single.day.off=[];
    single.day.lines[0].posts[0].open=false;
    single.day.lines[1].active=false;
    await showScenario(single);
    assert.equal(await page.locator('[data-f-pool].is-empty').count(),6);
    assert.deepEqual(await Promise.all(['pending','ready','exception'].map(count)),['0','0','0']);
    assert.deepEqual(await totals(),['34','0','0','0']);
    assert.equal(await page.locator('[data-screen-count="checkin"]').count(),0);
    assert.equal(await pool('checkin').count(),0);
    const emptyHeight=(await pool('pending').boundingBox()).height;
    assert(emptyHeight<=48,`${width}: empty region must stay within one compact row`);
    // Once the extra text and badges disappear, release the previous measured height.
    single.day.lines=single.day.lines.map(line=>({...line,active:true,
      posts:line.posts.map((post,i)=>({key:post.key,name:'岗'+i,open:true,opened:true,occ:null}))}));
    await showScenario(single);
    const compact=await page.locator('.rt-lines .rt-post').evaluateAll(rows=>rows.map(row=>row.offsetHeight));
    assert.equal(compact.length,48);
    assert(compact.every(h=>h===minPostHeight),`${width}: ordinary posts return to ${minPostHeight}px`);
    single.day=null;
    await showScenario(single);
    assert.match(await page.locator('#rtApp').innerText(),/没有开始/);
    assert.equal(await page.locator('#rtScreenSummary').isVisible(),false);
    assert.equal(await page.locator('#rtScreenTotals').isVisible(),false);
    assert(!await page.locator('.rt-top').evaluate(el=>getComputedStyle(el).gridTemplateAreas.includes('metrics')));
    await page.close();console.log(`PASS ${width}x${height}: populated, empty and unstarted display`);
  }}finally{try{await browser?.close();}finally{await screen.close();}}
}
main().catch(e=>{console.error(e);process.exitCode=1;});

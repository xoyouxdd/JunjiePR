// Real shared renderer/CSS, isolated people; no backend or production connection.
const assert=require('node:assert/strict'),fs=require('node:fs'),path=require('node:path');
const {chromium}=require('./support/browser-runtime.cjs');
(async()=>{const browser=await chromium.launch({channel:'msedge',headless:true});try{
 const page=await browser.newPage({viewport:{width:1440,height:900}}),errors=[];page.on('pageerror',e=>errors.push(e.message));
 await page.setContent('<body class="rotation-page"><main id="rtApp" class="rt-workflow-board"></main><div id="rtModal"></div></body>');
 await page.addStyleTag({content:fs.readFileSync(path.resolve(__dirname,'../app/static/css/rotation.css'),'utf8')});
 const common=fs.readFileSync(path.resolve(__dirname,'../app/static/js/rotation-common.js'),'utf8');
 await page.addScriptTag({content:common});
 await page.evaluate(()=>{RT.data={attraction_name:'示例圈',day:{date:'2026-10-30',lines:[],persons:Array.from({length:22},(_,i)=>({pid:String(i),name:'示例人员'+i,role:'rotation',state:'notyet',flags:[],tags:[],start:i<20?555:i===20?540:600,end:i<21?1335:1080}))}};});
 await page.addScriptTag({content:fs.readFileSync(path.resolve(__dirname,'../app/static/js/rotation-workflow.js'),'utf8')});
 await page.addScriptTag({content:fs.readFileSync(path.resolve(__dirname,'../app/static/js/rotation-forecast.js'),'utf8')});
 await page.evaluate(()=>document.dispatchEvent(new Event('DOMContentLoaded')));
 {
  await page.evaluate(()=>{window.drawShiftTest=()=>document.getElementById('rtApp').innerHTML=workflowPools(540,{day:RT.data.day,daily:true,editable:true});drawShiftTest();});
  const groups=page.locator('.rt-others .rt-shift-group');assert.equal(await groups.count(),3);
  const large=groups.filter({has:page.getByText('09:15–22:15',{exact:true})});
  assert.match(await large.locator('summary').innerText(),/20 人/);
  assert.equal(await large.evaluate(el=>el.open),false);
  await large.locator('summary').click();await page.waitForFunction(()=>document.querySelectorAll('.rt-shift-group[open]').length===1);
  assert.equal(await large.locator('.rt-chip:visible').count(),20);
  assert.equal(await large.locator('.rt-chip[draggable=true]').count(),20);
  assert((await large.locator('.rt-name-row small').allTextContents()).every(t=>t==='22:15'));
  await page.evaluate(()=>drawShiftTest());assert.equal(await large.evaluate(el=>el.open),true,'expanded state lost on refresh');
  assert.equal(await large.locator('.rt-chips').evaluate(el=>getComputedStyle(el).maxHeight),'none');
  for(const width of [320,1440]){await page.setViewportSize({width,height:900});assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth>innerWidth+1),false);const rects=await large.locator('.rt-chip').evaluateAll(xs=>xs.map(x=>{const r=x.getBoundingClientRect();return {top:r.top,bottom:r.bottom,left:r.left,right:r.right,height:r.height}}));assert(rects.every(r=>r.height>=30));assert(!rects.some((a,i)=>rects.slice(i+1).some(b=>Math.min(a.right,b.right)>Math.max(a.left,b.left)+1&&Math.min(a.bottom,b.bottom)>Math.max(a.top,b.top)+1)),'cards overlap');}
  await large.locator('summary').click();await page.waitForFunction(()=>document.querySelectorAll('.rt-shift-group[open]').length===0);await page.evaluate(()=>drawShiftTest());assert.equal(await large.evaluate(el=>el.open),false,'collapsed state lost on refresh');
  // A redraw in the same turn must preserve the state before the toggle event runs.
  const toggleAndRefresh=()=>large.locator('summary').evaluate(summary=>{summary.click();drawShiftTest();});
  await toggleAndRefresh();assert.equal(await large.evaluate(el=>el.open),true);
  await toggleAndRefresh();assert.equal(await large.evaluate(el=>el.open),false);
  await large.locator('summary').click();
 }
 await page.evaluate(()=>{
  window.isManager=()=>true;
  RT.data.day.ruleVersion=2;
  RT.data.day.persons.push({pid:'overnight',name:'夜班测试',role:'rotation',state:'notyet',flags:[],tags:[],start:1140,end:1560});
  window.drawShiftTest=()=>{
   const root=document.getElementById('rtApp');
   const restore=preserveWorkflowShiftFocus(root);
   root.innerHTML=forecastPools(480,{day:RT.data.day});
   restore?.();
  };
  drawShiftTest();
 });
 const live=page.locator('[data-f-pool=other]');
 const liveLarge=live.locator('.rt-shift-group').filter({hasText:'09:15–22:15'});
 const night=live.locator('.rt-shift-group').filter({hasText:'19:00–次日 02:00'});
 assert.equal(await live.locator('.rt-shift-group').count(),4);
 assert.equal(await live.locator('.rt-shift-group[open]').count(),0);
 assert(await night.locator('summary').isVisible());
 const focus=liveLarge.locator('summary');
 await focus.press('Enter');
 await page.evaluate(()=>drawShiftTest());
 assert(await focus.evaluate(el=>el===document.activeElement));
 assert.equal(await liveLarge.locator('.rt-chip[draggable=true]:visible').count(),20);
 assert.equal(await night.locator('.rt-chip:visible').count(),0);
 await focus.click();
 assert.equal(await liveLarge.evaluate(el=>el.open),false);
 await focus.evaluate(summary=>{
  summary.click();
  const people=RT.data.day.persons;
  RT.data.day.persons=[];
  drawShiftTest();
  RT.data.day.persons=people;
  drawShiftTest();
 });
 assert.equal(await liveLarge.evaluate(el=>el.open),true,'live group must retain a toggle when a refresh briefly empties the pool');
 const samePoolDrop=await page.evaluate(()=>{
  const source=document.querySelector('[data-f-pool=other] [data-f-drag="0"]');
  const target=[...document.querySelectorAll('[data-f-pool=other] .rt-shift-group > summary')]
   .find(summary=>summary.textContent.includes('19:00'));
  const dataTransfer=new DataTransfer();
  source.dispatchEvent(new DragEvent('dragstart',{bubbles:true,cancelable:true,dataTransfer}));
  const dragged=dataTransfer.getData('application/x-rotation-person');
  target.dispatchEvent(new DragEvent('drop',{bubbles:true,cancelable:true,dataTransfer}));
  return {dragged,modalOpen:RT.modalOpen};
 });
 assert.deepEqual(samePoolDrop,{dragged:'0',modalOpen:false},'dropping over another shift header in the same pool must cancel');
 assert.deepEqual(errors,[]);console.log('PASS: daily and live-board shift groups, collapsed defaults, refresh and keyboard focus, overnight labels and drag handles');
}finally{await browser.close();}})().catch(e=>{console.error(e);process.exitCode=1;});

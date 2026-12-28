// Real role menus and local API responses. All writes are confined to the
// disposable database created by language_roles_fixture.py.
'use strict';

const assert = require('node:assert/strict');
const {spawn} = require('node:child_process');
const fs = require('node:fs');
const path = require('node:path');
const {chromium} = require('./support/browser-runtime.cjs');

const accounts = {
  CM:'CMTEST01', TR:'TRTEST01', TA_SUPERVISOR:'TATEST01', SUPERVISOR:'SUPTEST01',
  TA_GSM:'TAGSMTEST01', GSM:'GSMTEST01', AM:'AMTEST01', OM:'OMTEST01',
  HR_ADMIN:'9974101', HR_CIRCLE:'9974100', ADMIN:'9974102', SYSTEM_ADMIN:'HR01',
};

async function startFixture() {
  const root = path.resolve(__dirname, '../..');
  const executable = process.platform==='win32'?'Scripts/python.exe':'bin/python';
  const python = process.env.PYTHON || ['backend/.venv','.venv']
    .map(dir=>path.join(root,dir,executable)).find(file=>fs.existsSync(file)) || 'python';
  const child = spawn(python, ['-X','utf8',path.join(__dirname,'language_roles_fixture.py')], {
    cwd:root, windowsHide:true, stdio:['pipe','pipe','pipe'],
  });
  let log='', error;
  child.stdout.on('data',data=>{log+=data;});
  child.stderr.on('data',data=>{log+=data;});
  child.on('error',err=>{error=err;});
  try {
    const deadline=Date.now()+120000;
    while(!error && child.exitCode===null && Date.now()<deadline) {
      const port=log.match(/PORT (\d+)/), roles=log.match(/ROLES (\[.*?\])/);
      if(port && roles) {
        const base='http://127.0.0.1:'+port[1];
        assert.deepEqual(JSON.parse(roles[1]).sort(),Object.keys(accounts).sort());
        if(await fetch(base+'/health').then(r=>r.ok).catch(()=>false))return {child,base};
      }
      await new Promise(resolve=>setTimeout(resolve,400));
    }
    throw error||Error('Language fixture failed to start: '+log);
  } catch(e) {child.stdin.end();throw e;}
}

async function checkView(page,id) {
  const result=await page.evaluate(()=>{
    const host=document.getElementById('app') || document.body;
    const findings=new Set();
    // These are the actual names in this fixture, including shortened team
    // names. Never ignore Chinese just because it appears in a table.
    const data=/测试(?:CM甲|CM乙|TR甲|TA主管|主管|TA ?GSM|GSM|AM|OM)|合成(?:HR_ADMIN|HR_CIRCLE|ADMIN|测试)|热力追踪(?:[AB]组|专属HR)?|矮人迷宫(?:专属HR)?|小熊罐子(?:专属HR)?|七个小矮人矿山车|爱丽丝梦游仙境迷宫|小熊维尼历险记|旋转疯蜜罐|原有仓库|临时测试员?|[AB]组/g;
    function check(value){
      if(!value)return;
      const s=value.trim().replace(data,'');
      if(/[一-龥]/.test(s))findings.add(value.trim().slice(0,160));
    }
    const walker=document.createTreeWalker(host,NodeFilter.SHOW_TEXT);
    while(walker.nextNode()){
      const node=walker.currentNode,el=node.parentElement;
      if(el.closest('style,script,textarea,[translate=no],[contenteditable],.changelog-items,.rt-pn,.rt-who-name,.personal-profile-avatar,.identity-portrait,.hr-person-name,.identity-name,.screen-watermark'))continue;
      if(el.matches('option'))check(el.label);
      else check(node.data);
    }
    for(const el of document.querySelectorAll('[aria-label],[placeholder],[title],[data-label],[alt]')){
      if(el.closest('[translate=no],.rt-pn,.changelog-items'))continue;
      for(const key of ['aria-label','placeholder','title','data-label','alt']){
        let value=el.getAttribute(key);
        if(el.id==='userBadge')value=value?.replace(el.dataset.employeeName,'');
        check(value);
      }
    }
    const failure=host.querySelector('[data-retry-page]')?.parentElement.innerText;
    return {failure,findings:[...findings],overflow:document.documentElement.scrollWidth-innerWidth};
  });
  assert(!result.failure,id+' '+result.failure);
  assert.deepEqual(result.findings,[],id+' untranslated UI');
  assert(result.overflow<=1,id+' overflows viewport');
}

async function checkReport(page) {
  // Preview data arrives after the menu view itself has rendered.
  const slides=page.locator('#hrReportSlide');
  let total=0;
  for(const mode of ['brief','detail','minimal','warm']){
    if(mode==='detail')await page.selectOption('select[name=mode]',mode);
    if(mode==='minimal'||mode==='warm')await page.selectOption('select[name=template]',mode);
    await slides.waitFor();
    const count=await slides.locator('option').count();
    assert(count>1,mode);
    if(mode==='brief')assert.equal(count,6);
    for(let i=0;i<count;i++){
      await slides.selectOption(String(i));
      await checkView(page,'HR report '+mode+' '+(i+1));
      total++;
    }
    if(mode==='brief'){
      // Release announcements keep the workbench inert until acknowledged.
      const acknowledge=page.locator('[data-announcement-close]');
      if(await acknowledge.isVisible()){
        await acknowledge.click();
        await acknowledge.waitFor({state:'detached'});
      }
      await page.fill('#hrReportMeetingNotes','保存\n提交');
      assert.equal(await page.inputValue('#hrReportMeetingNotes'),'保存\n提交');
      await page.locator('.hr-brief-rows[translate=no]').waitFor();
      assert.deepEqual(await page.locator('.hr-brief-row').allTextContents(),['保存','提交']);
    }
  }
  console.log('PASS HR report slides',total);
}

async function visit(browser,base,role,account) {
  const page=await browser.newPage({viewport:{width:1440,height:950},reducedMotion:'reduce'});
  const errors=[];
  page.on('pageerror',e=>errors.push(e.message));
  try {
    const response=await page.request.post(base+'/api/login',{
      data:{employee_no:account,password:'language-fixture'}, headers:{Origin:base},
    });
    assert(response.ok(),role+' login '+response.status());
    await page.addInitScript(()=>localStorage.setItem('junjiepr.language','en'));
    await page.goto(base+(role==='SCREEN'?'/rotation/screen':''));
    await page.locator('html[lang=en]').waitFor();
    if(role==='SCREEN'||role==='TEMP'){
      await page.locator(role==='SCREEN'?'.rt-screen-summary':'#rotationPersonalTasks').waitFor({state:'attached'});
      await page.waitForTimeout(600);
      await checkView(page,role);
      return 1;
    }
    await page.waitForSelector('#tabs [data-tab]',{state:'attached'});
    const me=await page.evaluate(async()=>{
      const map=JSON.parse(document.querySelector('script[type=importmap]').textContent).imports;
      const {menuItems}=await import(map['./static/js/app/navigation.js']);
      const {state}=await import(map['./static/js/app/state.js']);
      const {render}=await import(map['./static/js/app/context.js']);
      window.openRoleView=async tab=>{state.tab=tab;await render();};
      return {role:state.me.role_code, tabs:[...new Set(menuItems().map(([id])=>id))]};
    });
    assert.equal(me.role,role);
    assert(me.tabs.length>0);
    const links={rotationTest:'/rotation-board',recap:'/recap'};
    for(const tab of me.tabs.filter(t=>!(t in links))){
      await page.evaluate(tab=>window.openRoleView(tab),tab);
      if(tab==='hrMonthlyReport')await page.locator('#hrReportSlide').waitFor();
      await page.waitForTimeout(160);
      await checkView(page,role+'/'+tab);
      if(tab==='hrMonthlyReport'&&role==='ADMIN')await checkReport(page);
      if(tab==='hrEmployees'&&role==='HR_ADMIN') {
        assert.equal(await page.locator('#employeeNumberChangeForm').count(),0);
        assert.equal(await page.locator('#hrAccountChanges').count(),1);
      }
      if(tab==='home'&&role==='CM'){
        const entries=await page.locator('#app [translate=no]').allTextContents();
        for(const original of ['保存','提交','搜索','取消'])assert(entries.includes(original),original);
        await page.locator('#homeMemoryView').evaluate(b=>b.click());
        await page.locator('.mm-facts').first().waitFor();
        // Only the confirmed entry belongs on the card. 保存 is pending.
        assert.equal(await page.locator('.mm-facts').first().textContent(),'Recognition received this month: “提交”');
        await page.keyboard.press('Escape');
      }
      if(tab==='review'&&role==='SUPERVISOR'){
        const row=page.locator('#app [data-action="reject"]').first();
        await row.evaluate(b=>b.click());
        const dialog=page.locator('[role=dialog]').last();
        await dialog.waitFor();
        assert.match(await dialog.innerText(),/reason for rejection/i);
        await page.keyboard.press('Escape');
      }
    }
    for(const tab of me.tabs.filter(t=>t in links)){
      await page.goto(base+links[tab]);
      await page.locator('html[lang=en]').waitFor();
      await page.waitForTimeout(900);
      await checkView(page,role+'/'+tab);
    }
    assert.deepEqual(errors,[],role);
    return me.tabs.length;
  } finally {await page.close();}
}

(async()=>{
  const {child,base}=await startFixture();
  let browser;
  try {
    browser=await chromium.launch({channel:'msedge',headless:true});
    const roles=Object.entries({...accounts,TEMP:'9974103',SCREEN:'9974104'});
    const failures=[];
    let count=0;
    async function run() {
      while(roles.length) {
        const [role,account]=roles.shift();
        try {
          const total=await visit(browser,base,role,account);
          count+=total;
          console.log('PASS',role,total);
        } catch(e) {failures.push(role+' '+e.message);}
      }
    }
    await Promise.all([run(),run()]);
    assert.deepEqual(failures,[]);
    console.log('PASS English role views',count);
  } finally {
    child.stdin.end();
    await browser?.close();
  }
})().catch(e=>{console.error(e);process.exitCode=1;});

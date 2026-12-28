'use strict';
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const engines = require('./support/browser-runtime.cjs');
const {routeFrontend, staticRoot} = require('./support/frontend-page.cjs');

async function verifyPicker(page){
  await page.evaluate(async()=>{
    const map=JSON.parse(document.querySelector('script[type=importmap]').textContent).imports;
    const {employeePicker,bindEmployeeSearches}=await import(map['./static/js/app/employee-picker.js']);
    const {state,app}=await import(map['./static/js/app/state.js']);
    state.me={id:12,role_code:'GSM',permissions:['DEDUCTION_ALL']};
    state.options={employee_circles:[{id:1,name:'测试一圈'},{id:2,name:'测试二圈'}]};
    app.innerHTML=employeePicker('扣减员工','unit','deduction');
    bindEmployeeSearches(app);
    // Intentionally deliver old responses even after the signal was aborted.
    window.pendingQueries=[];
    const native=window.fetch;
    window.fetch=(url,opts)=>{
      if(!String(url).includes('/employee-targets?'))return native(url,opts);
      return new Promise(resolve=>window.pendingQueries.push({
        query:Object.fromEntries(new URL(url,location.href).searchParams),signal:opts.signal,
        finish(id){resolve(new Response(JSON.stringify({items:[{id,employee_no:'000000'+id,
          name:'测试'+id,role_name:'CM',attraction_id:id,is_intern:true}],total:1})));},
      }));
    };
  });
  const input=page.locator('#unitSearch'),results=page.locator('.employee-search-result');
  await input.fill('ts');
  await page.waitForFunction(()=>window.pendingQueries.length===1);
  await input.fill('csm');
  assert(await page.evaluate(()=>window.pendingQueries[0].signal.aborted));
  await page.waitForFunction(()=>window.pendingQueries.length===2);
  await page.locator('[data-employee-attraction]').selectOption('2');
  assert(await page.evaluate(()=>window.pendingQueries[1].signal.aborted));
  await page.waitForFunction(()=>window.pendingQueries.length===3);
  const query=await page.evaluate(()=>{window.pendingQueries[2].finish(2);return window.pendingQueries[2].query;});
  assert.deepEqual(query,{usage:'deduction',keyword:'csm',limit:'30',attraction_id:'2'});
  await results.filter({hasText:'测试2'}).waitFor();
  await page.evaluate(async()=>{
    window.pendingQueries[1].finish(1);window.pendingQueries[0].finish(3);
    await new Promise(resolve=>setTimeout(resolve,30));
  });
  assert.equal(await page.locator('#unitValue').inputValue(),'');
  assert.match(await results.innerText(),/测试2/);
  await results.click();
  assert.equal(await page.locator('#unitValue').inputValue(),'2');
  assert.equal(await page.locator('#unitValue').getAttribute('data-is-intern'),'1');
  await page.locator('[data-employee-attraction]').selectOption('1');
  assert.equal(await page.locator('#unitValue').getAttribute('data-is-intern'),null);
  assert.equal(await page.locator('#unitValue').inputValue(),'');
}

async function verifyStartup(browser,html){
  const page=await browser.newPage({viewport:{width:1280,height:900}});
  page.setDefaultTimeout(12000);
  const url=await routeFrontend(page,{html});
  const errors=[],queries=[],scripts=[];
  let user={id:18,employee_no:'TEST',name:'模拟主管',role_code:'GSM',base_role_code:'GSM',
    role_name:'GSM',attraction_id:1,attraction_name:'测试',permissions:['HR_MONTHLY_REPORT']};
  const relevant=()=>queries.filter(path=>/^\/api\/(activities|learning|hr-monthly-reports|video-learning)(\/|$)/.test(path));
  page.on('pageerror',e=>errors.push(e.message));
  page.on('request',request=>{
    const name=new URL(request.url()).pathname.split('/').pop();
    if(['activities.js','monthly-report.js','video-learning.js','learning-shares.js'].includes(name))scripts.push(name);
  });
  await page.route('**/api/**',route=>{
    const path=new URL(route.request().url()).pathname;
    queries.push(path);
    const data={'/api/me':user,'/api/options':{attractions:[],employee_circles:[]},
      '/api/action-center':{month:'2026-12',total:0,items:[]}};
    return path.endsWith('/options')&&!data[path]
      ? route.fulfill({status:403,json:{detail:'模拟拒绝访问'}})
      : route.fulfill({json:data[path]||{items:[]}});
  });
  const landing=()=>page.locator('[data-action-center-total-count]').filter({hasText:/^0$/}).waitFor();
  const button=tab=>page.locator('.tabs-desktop [data-tab="'+tab+'"]');
  try{
    // Delay one ordinary business module. Identity and options should already be running.
    let release;
    const blocked=new Promise(resolve=>{release=resolve;});
    await page.route('**/app/operations.js*',async route=>{await blocked;await route.fallback();},{times:1});
    const options=page.waitForResponse('**/api/options');
    await page.goto(url,{waitUntil:'commit'});
    try{await options;assert.deepEqual(queries,['/api/me','/api/options']);}finally{release();}
    await page.waitForLoadState('load');
    await landing();
    assert.deepEqual(scripts,[]);
    await page.waitForRequest('**/app/activities.js*');
    assert.deepEqual(scripts,['monthly-report.js','activities.js']);
    assert.deepEqual(relevant(),[]);
    assert.equal(queries.filter(q=>q==='/api/me').length,1);
    assert.equal(queries.filter(q=>q==='/api/options').length,1);

    // Hovering is script-only. A real click may start options even while the import is pending.
    let resume;
    const gate=new Promise(resolve=>{resume=resolve;});
    await page.route('**/app/video-learning.js*',async route=>{await gate;await route.fallback();});
    const started=page.waitForRequest('**/app/video-learning.js*');
    await button('videoLearning').hover();
    await started;
    assert.deepEqual(relevant(),[]);
    const read=page.waitForRequest(request=>request.url().endsWith('/api/video-learning/options?initial=true'));
    await button('videoLearning').click();
    await read;
    await button('actionCenter').click();
    await landing();
    resume();
    await page.waitForTimeout(200);
    assert.equal(scripts.filter(s=>s==='video-learning.js').length,1);
    assert.deepEqual(relevant(),['/api/video-learning/options']);
    assert.equal(await page.locator('#app [role=alert]').count(),0);

    // A disabled network hint must suppress both speculative paths, never deliberate navigation.
    await page.addInitScript(()=>Object.defineProperty(navigator,'connection',{value:{saveData:true}}));
    user={...user,permissions:[]};
    scripts.length=queries.length=0;
    await page.goto(url);await landing();
    assert.equal(await button('hrMonthlyReport').count(),0);
    await button('learningShares').focus();
    await page.waitForTimeout(2200);
    assert.deepEqual(scripts,[]);assert.deepEqual(relevant(),[]);
    await button('learningShares').click();
    await page.locator('#app [role=alert]').filter({hasText:'模拟拒绝访问'}).waitFor();
    assert.deepEqual(scripts,['learning-shares.js']);
    assert.deepEqual(relevant(),['/api/learning/options']);

    user={...user,must_change_password:true};
    scripts.length=queries.length=0;
    await page.goto(url);await page.locator('#requiredPasswordForm').waitFor();
    assert(!queries.includes('/api/options'));
    assert.deepEqual(relevant(),[]);assert.deepEqual(scripts,[]);
    assert.deepEqual(errors,[]);
  }finally{await page.close();}
}

async function verify(engine) {
  const browser = await engines[engine].launch({headless:true, ...(engine==='chromium'?{channel:'msedge'}:{})});
  try {
    const page = await browser.newPage({viewport:{width:390,height:844}});
    page.setDefaultTimeout(9000);
    const errors=[], modules=[], api=[];
    page.on('pageerror', error=>errors.push(error.message));
    const html=fs.readFileSync(path.join(staticRoot,'index.html'),'utf8').replaceAll('__STATIC_CACHE_VERSION__','deferred-test');
    const url=await routeFrontend(page,{html});
    await page.route('**/api/**',route=>{
      api.push(new URL(route.request().url()).pathname);
      return route.fulfill({status:503,json:{detail:'读取失败 '+api.length}});
    });
    await page.route('**/app/monthly-report.js*',route=>{
      modules.push(route.request().url());
      return modules.length===1 ? route.fulfill({status:503,body:'offline'}) : route.fallback();
    });
    await page.goto(url);
    await page.locator('#retryInitialize').waitFor();
    assert.deepEqual(modules,[]);
    await page.evaluate(async()=>{
      const modules=JSON.parse(document.querySelector('script[type=importmap]').textContent).imports;
      const {state}=await import(modules['./static/js/app/state.js']);
      const {render}=await import(modules['./static/js/app/context.js']);
      state.me={id:1,role_code:'SYSTEM_ADMIN',permissions:[]};
      window.fixtureState=state;
      window.visit=tab=>{state.tab=tab;return render();};
      await window.visit('hrMonthlyReport');
    });
    const retry=page.locator('[data-retry-page]');
    await retry.click();
    await page.locator('#app').getByText('无HR月报制作权限').waitFor();
    assert.deepEqual(api,['/api/me']);
    assert.equal(modules.length,2);
    assert(modules.every(url=>new URL(url).searchParams.get('v')==='deferred-test'));
    await page.evaluate(()=>{
      window.fixtureState.me.permissions=['HR_MONTHLY_REPORT'];
      return window.visit('hrMonthlyReport');
    });
    await page.getByRole('alert').filter({hasText:'读取失败 2'}).waitFor();
    await retry.click();
    await page.getByRole('alert').filter({hasText:'读取失败 3'}).waitFor();
    assert.equal(modules.length,2);
    let release;
    const blocked=new Promise(resolve=>{release=resolve;});
    await page.route('**/app/video-learning.js*',async route=>{await blocked;await route.fallback();});
    const requested=page.waitForRequest('**/app/video-learning.js*');
    await page.evaluate(()=>{window.oldVisit=window.visit('videoLearning');});
    await requested;
    await page.evaluate(()=>window.visit('hrMonthlyReport'));
    release();
    await page.evaluate(()=>window.oldVisit);
    assert(!api.some(path=>path.includes('video-learning')));
    assert.match(await page.locator('#app').textContent(),/读取失败 4/);
    await verifyPicker(page);
    await verifyStartup(browser,html);
    console.log('PASS',engine,'overlapped auth, two script-only warmups, focus/hover, late options, data saving and required password');
    assert.deepEqual(errors,[]);
    console.log('PASS',engine,'deferred import and API retry, permission denial, late module/keyword/circle responses');
  }finally{await browser.close();}
}
(async()=>{
  for(const engine of process.argv.slice(2).length?process.argv.slice(2):['chromium','firefox','webkit'])await verify(engine);
})().catch(error=>{console.error(error);process.exitCode=1;});

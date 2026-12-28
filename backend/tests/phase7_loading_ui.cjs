'use strict';
const assert=require('node:assert/strict');
const fs=require('node:fs'),path=require('node:path');
const engines=require('./support/browser-runtime.cjs');
const {routeFrontend,staticRoot}=require('./support/frontend-page.cjs');
const html=fs.readFileSync(path.join(staticRoot,'index.html'),'utf8').replaceAll('__STATIC_CACHE_VERSION__','phase7');

async function check(browser,scenario){
  const page=await browser.newPage({viewport:{width:390,height:844},hasTouch:true});
  const errors=[],scripts=[],visits=[];
  try{
    page.setDefaultTimeout(15000);
    const url=await routeFrontend(page,{html,pathname:'/?view=actionCenter'});
    page.on('pageerror',e=>errors.push(e.message));
    page.on('request',r=>{
      const u=new URL(r.url());
      if(/\/(activities|activity-editor|activity-photo|activity-details)\.js$/.test(u.pathname)){
        assert.equal(u.searchParams.get('v'),'phase7');
        scripts.push(u.pathname.split('/').pop());
      }
    });
    await page.addInitScript(s=>Object.defineProperty(navigator,'connection',{
      configurable:true,value:{effectiveType:s==='2g'?'2g':'4g',saveData:s==='save'}
    }),scenario);
    const role=scenario==='restricted'?'CM':'GSM';
    const user={id:17,employee_no:'TEST',name:'体验',role_code:role,base_role_code:role,role_name:role,
      attraction_id:2,attraction_name:'二圈',permissions:['DATA_VIEW']};
    await page.route('**/api/**',route=>{
      const u=new URL(route.request().url()),p=u.pathname;
      if(p.startsWith('/api/activities')){
        visits.push([route.request().method(),u.searchParams.get('view')]);
        return route.fulfill({json:{balance:{available:15,frozen:0},can_create:role==='GSM',
          eligible:true,items:[],total:0,page:1,page_size:10}});
      }
      const data={'/api/me':user,'/api/options':{attractions:[],employee_circles:[]},
        '/api/action-center':{month:'2026-12',total:0,items:[]}};
      return route.fulfill({json:data[p]||{items:[]}});
    });
    await page.goto(url);
    await page.locator('[data-action-center-total-count]').filter({hasText:/^0$/}).waitFor();
    const destination=page.locator('.mobile-more-drawer [data-tab=activities]');
    if(scenario==='cancel'){
      // Cancel in the same event turn, before the visibility timer can elapse.
      await page.evaluate(()=>{
        document.querySelector('[data-open-more]').dispatchEvent(new PointerEvent('pointerdown',{bubbles:true}));
        document.querySelector('[data-open-more]').click();
        document.querySelector('[data-close-more]').click();
      });
    }else{
      await page.locator('[data-open-more]').tap();
      await destination.scrollIntoViewIfNeeded();
    }
    await page.waitForTimeout(420);
    assert.deepEqual(visits,[]);
    if(['save','2g','cancel'].includes(scenario)){
      assert.deepEqual(scripts,[]);
      return;
    }
    assert.deepEqual(scripts,['activities.js']);
    await destination.tap();
    await page.locator('.activity-tabs').waitFor();
    assert.deepEqual(visits,[['GET','all']]);
    assert.deepEqual(scripts,['activities.js']);
    if(scenario==='restricted'){
      assert.equal(await page.locator('#activitiesPage [data-filter=manage]').count(),0);
      return;
    }
    // A failed manager-only warmup must be silent. Explicit clicks still
    // report a failure and can retry without duplicating the photo module.
    await page.route('**/app/activity-editor.js*',route=>route.abort(),{times:2});
    await page.locator('#activitiesPage [data-filter=manage]').click();
    const create=page.locator('#activitiesPage [data-create=ichiban]');
    await create.waitFor();
    await page.waitForFunction(()=>performance.getEntriesByType('resource').some(e=>e.name.includes('activity-photo.js')));
    assert.deepEqual([...scripts].sort(),['activities.js','activity-editor.js','activity-photo.js']);
    assert.equal(await page.getByText(/页面资源加载失败/).count(),0);
    await create.click();
    await page.getByText(/页面资源仍无法加载/).first().waitFor();
    await create.click();
    await page.getByRole('dialog').locator('[name=title]').waitFor();
    assert.equal(scripts.filter(x=>x==='activity-editor.js').length,3);
    assert.equal(scripts.filter(x=>x==='activity-photo.js').length,1);
    assert.deepEqual(visits,[['GET','all'],['GET','manage']]);
  }finally{
    await page.close();
    assert.deepEqual(errors,[]);
  }
}

(async()=>{
  for(const name of process.argv.slice(2).length?process.argv.slice(2):['chromium','webkit','firefox']){
    const browser=await engines[name].launch({headless:true,...(name==='chromium'?{channel:'msedge'}:{})});
    try{
      for(const scenario of ['cancel','save','2g','restricted','editor']){
        await check(browser,scenario);
        console.log('PASS',name,scenario);
      }
    }finally{await browser.close();}
  }
})().catch(e=>{console.error(e);process.exitCode=1;});

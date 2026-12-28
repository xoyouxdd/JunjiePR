'use strict';
const assert=require('node:assert/strict');
const engines=require('./support/browser-runtime.cjs');
const {routeFrontend,staticRoot}=require('./support/frontend-page.cjs');
const fs=require('node:fs'),path=require('node:path');
const html=fs.readFileSync(path.join(staticRoot,'index.html'),'utf8').replaceAll('__STATIC_CACHE_VERSION__','phase8');

async function check(browser,scenario){
  const page=await browser.newPage({viewport:{width:390,height:844},hasTouch:true});
  const scripts=[],errors=[],calls=[];
  const creator=scenario!=='helper';
  let reads=0;
  try{
    page.setDefaultTimeout(20000);
    const url=await routeFrontend(page,{html,pathname:'/?view=actionCenter'});
    page.on('pageerror',e=>errors.push(e.message));
    page.on('request',r=>{
      const u=new URL(r.url());
      if(/\/activity-(details|editor|photo)\.js$/.test(u.pathname)){
        assert.equal(u.searchParams.get('v'),'phase8');
        scripts.push(u.pathname.split('/').pop());
      }
    });
    await page.addInitScript(mode=>Object.defineProperty(navigator,'connection',{
      configurable:true,value:{saveData:mode==='save',effectiveType:mode==='2g'?'2g':'4g'}
    }),scenario);
    const summary={id:1,title:'核对草稿',state:'draft',kind:'draw',circle_ids:[]};
    await page.route('**/api/**',route=>{
      const r=route.request(),u=new URL(r.url()),p=u.pathname;
      if(p.startsWith('/api/activities'))calls.push([r.method(),p,u.searchParams.get('view')]);
      if(p==='/api/activities')return route.fulfill({json:{can_create:creator,can_manage:true,
        items:[summary],total:1,page:1,page_size:10,balance:{available:10,frozen:0}}});
      if(p==='/api/activities/1'){
        ++reads;
        return route.fulfill({json:{...summary,owner:creator,manager:true,lots:[],
          draft_revision:creator&&reads===1?'initial':null}});
      }
      const data={'/api/me':{id:17,name:'测试',role_code:'GSM',base_role_code:'GSM',attraction_id:2,permissions:['DATA_VIEW']},
        '/api/options':{attractions:[],employee_circles:[]},'/api/action-center':{total:0,items:[]}};
      return route.fulfill({json:data[p]||{items:[],counts:{},total:0,page_size:10}});
    });
    await page.goto(url);
    await page.waitForSelector('[data-action-center-total-count]');
    await page.locator('[data-open-more]').tap();
    await page.locator('.mobile-more-drawer [data-tab=activities]').tap();
    await page.waitForSelector('#activitiesPage [data-filter=manage]');
    assert.deepEqual(calls,[['GET','/api/activities','all']]);
    assert.deepEqual(scripts,[]);
    await page.locator('#activitiesPage [data-filter=manage]').click();
    await page.waitForSelector('.activity-manage-bar');
    assert.deepEqual(scripts,[]);
    if(!creator)assert.equal(await page.locator('[data-create]').count(),0);
    if(scenario==='helper')await page.route('**/app/activity-details.js*',r=>r.abort(),{times:1});
    await page.locator('.activity-event summary').click();
    if(scenario==='helper'){
      await page.getByText(/页面资源加载失败/).first().waitFor();
      await page.locator('[data-detail-retry]').click();
    }
    await page.waitForSelector('[data-record-search]');
    const edit=page.locator('[data-action=edit-draft]');
    if(creator){
      const next=calls.length;
      await edit.click();
      await page.getByText(/此活动已无法编辑/).first().waitFor();
      assert.deepEqual(calls[next],['GET','/api/activities/1',null]);
      assert.equal(await page.getByRole('dialog').count(),0);
    }else assert.equal(await edit.count(),0);
    assert.deepEqual(scripts,Array(creator?1:2).fill('activity-details.js'));
    assert(calls.every(([method])=>method==='GET'));
  }finally{await page.close();assert.deepEqual(errors,[]);}
}

(async()=>{
  for(const name of process.argv.slice(2).length?process.argv.slice(2):['chromium','webkit','firefox']){
    const browser=await engines[name].launch({headless:true,...(name==='chromium'?{channel:'msedge'}:{})});
    try{
      for(const scenario of ['helper','save','2g']){
        await check(browser,scenario);
        console.log('PASS',name,scenario);
      }
    }finally{await browser.close();}
  }
})().catch(e=>{console.error(e);process.exitCode=1;});

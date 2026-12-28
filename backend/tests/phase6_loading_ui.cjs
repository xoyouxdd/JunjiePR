'use strict';
const assert=require('node:assert/strict');
const fs=require('node:fs'),path=require('node:path');
const engines=require('./support/browser-runtime.cjs');
const {routeFrontend,staticRoot}=require('./support/frontend-page.cjs');
const html=fs.readFileSync(path.join(staticRoot,'index.html'),'utf8').replaceAll('__STATIC_CACHE_VERSION__','phase6');

async function check(browser,scenario){
  const mobile=scenario.startsWith('bottom'),account=mobile||scenario==='library'?'GSM':'HR_CIRCLE';
  const page=await browser.newPage({viewport:mobile?{width:390,height:844}:{width:1440,height:920}});
  const events=[],scripts=[],errors=[];
  let release;
  try{
    page.setDefaultTimeout(15000);
    const url=await routeFrontend(page,{html});
    page.on('pageerror',e=>errors.push(e.message));
    page.on('request',r=>{
      const u=new URL(r.url());
      if(u.pathname.endsWith('.js'))scripts.push(u.pathname.split('/').pop()+u.search);
    });
    await page.addInitScript(saveData=>Object.defineProperty(navigator,'connection',{
      configurable:true,value:{effectiveType:'4g',saveData}
    }),scenario==='bottom-save'||scenario==='retry');
    const role={id:18,name:'测试',employee_no:'TEST',role_code:account,role_name:account,base_role_code:account,
      attraction_id:2,attraction_name:'二圈',permissions:['DATA_VIEW'],announcement_counts:{pending:2}};
    const rule={name:'规则',mode:'fixed',code:'A',score:1,count:null,cap:null,active:true};
    const config={date:'2026-12-01',can_edit:scenario!=='readonly',revision:5,editor_protocol:1,recognition:{frontline:[rule],supervisor:[rule]},
      roles:{frontline:Array(6).fill(rule),supervisor:Array(4).fill(rule)},deduction:[],
      levels:['STATEMENT','MEMO','WARNING_1','WARNING_2'].map(code=>({code,score:1}))};
    const library={circles:[{id:2,name:'二圈',own:true,readable:true},{id:3,name:'三圈',readable:false}],categories:[]};
    let mismatch=false;
    await page.route('**/api/**',route=>{
      const request=route.request(),u=new URL(request.url()),p=u.pathname;
      if(/^\/api\/(learning|announcements|hr\/scoring)/.test(p))events.push(request.method()+' '+p+u.search);
      const values={'/api/me':role,'/api/options':{attractions:[{id:2,name:'二圈'}]},
        '/api/action-center':{announcement_counts:{pending:2},month:'2026-12',total:0,items:[]},'/api/hr/scoring-config':config,
        '/api/learning/options':u.search?{...library,initial_circle_id:mismatch?3:2,initial_page:{items:[],pages:1}}:library};
      return route.fulfill({json:values[p]||{items:[],pages:1}});
    });
    const gate=new Promise(done=>{release=done;});
    await page.route('**/app/score-editor.js*',async route=>{
      if(scenario==='retry'&&!route.request().url().includes('retry='))return route.abort();
      if(scenario==='race')await gate;
      await route.fallback();
    });
    await page.goto(url);
    await page.locator('[data-action-center-total-count]').filter({hasText:/^0$/}).first().waitFor();
    await page.evaluate(async()=>{
      const map=JSON.parse(document.querySelector('script[type=importmap]').textContent).imports;
      const {state}=await import(map['./static/js/app/state.js']);
      const {render}=await import(map['./static/js/app/context.js']);
      window.visit=(tab,approvals=false)=>{state.tab=tab;state.learningApprovals=approvals;return render();};
    });
    const count=name=>scripts.filter(s=>s.startsWith(name+'.js')).length;
    events.length=0;
    if(mobile){
      await page.locator('.tabs-mobile > [data-tab=announcements]').waitFor();
      await page.evaluate(()=>{
        document.dispatchEvent(new Event('touchstart'));
        document.dispatchEvent(new Event('scroll'));
      });
      if(scenario==='bottom'&&!count('announcements'))await page.waitForRequest('**/app/announcements.js*');
      await page.waitForTimeout(700);
      assert.equal(count('announcements'),scenario==='bottom'?1:0);
      assert.equal(count('announcement-actions-ui'),0);
      assert.deepEqual(events.filter(e=>e.includes('/api/announcements/options')),[]);
    }else if(scenario==='library'){
      const open=approvals=>page.evaluate(approvals=>window.visit('learningShares',approvals),approvals);
      const reads=()=>events.splice(0).filter(s=>s.includes('/api/learning'));
      await open(false);
      await page.locator('.learning-search').waitFor();
      assert.deepEqual(reads(),['GET /api/learning/options?initial=true']);
      await page.locator('[data-circle="3"]').click();
      await page.locator('[data-learning-apply]').waitFor();
      assert.deepEqual(reads(),['GET /api/learning/options','GET /api/learning?circle_id=3&view=circle&page=1&keyword=']);
      await open(true);
      await page.locator('[data-learning-back]').waitFor();
      assert.deepEqual(reads().sort(),['GET /api/learning/grants','GET /api/learning/options','GET /api/learning/requests']);
      mismatch=true;
      await open(false);
      assert.deepEqual(reads(),['GET /api/learning/options?initial=true','GET /api/learning?circle_id=2&view=circle&page=1&keyword=']);
    }else{
      await page.evaluate(()=>window.visit('hrScores'));
      const edit=page.locator('#sr-panel [data-edit]').first();
      await edit.waitFor();
      assert.equal(count('score-editor'),0);
      if(scenario==='readonly'){
        await edit.hover();
        await page.waitForTimeout(200);
        assert.equal(count('score-editor'),0);
        await edit.click();
        await page.locator('.sr-editor').waitFor();
        assert.equal(count('score-editor'),0);
        assert.equal(await page.locator('.sr-editor input:enabled,.sr-editor select:enabled,#sr-panel [type=submit]:visible').count(),0);
      }else if(scenario==='retry'){
        await page.locator('.sr-role-rates summary').click();
        const rate=page.locator('[data-role-rate]').first();
        await rate.fill('12');
        const save=page.locator('[data-save-rates]');
        await save.click();
        await page.locator('.ss-message').filter({hasText:'重试'}).waitFor();
        assert.equal(await rate.inputValue(),'12');
        await save.click();
        await page.locator('[data-commit]').waitFor();
        assert.equal(count('score-editor'),2);
        assert(scripts.some(s=>s.includes('score-editor.js')&&s.includes('retry=1')));
      }else{
        const request=page.waitForRequest('**/app/score-editor.js*');
        await edit.evaluate(el=>el.click());
        await request;
        await page.locator('.sr-editor [name=name]').fill('新规则');
        await page.locator('.sr-editor [type=submit]').click();
        await page.locator('#sr-supervisor').click();
        const done=page.waitForResponse('**/app/score-editor.js*');
        release();
        await done;
        await page.waitForTimeout(150);
        assert.equal(await page.locator('.sr-editor,[data-commit]').count(),0);
        await edit.click();
        await page.locator('.sr-editor').waitFor();
        assert.equal(count('score-editor'),1);
      }
      assert.deepEqual(events.filter(e=>e.includes('/api/hr/')),['GET /api/hr/scoring-config']);
    }
    assert.deepEqual(errors,[]);
  }finally{release?.();await page.close();}
}

(async()=>{
  for(const engine of process.argv.length>2?process.argv.slice(2):['chromium','webkit','firefox']){
    const browser=await engines[engine].launch({headless:true,...(engine==='chromium'?{channel:'msedge'}:{})});
    try{
      for(const scenario of ['race','retry','readonly','library','bottom','bottom-save']){
        await check(browser,scenario);
        console.log('PASS',engine,scenario);
      }
    }finally{await browser.close();}
  }
})().catch(error=>{console.error(error);process.exitCode=1;});

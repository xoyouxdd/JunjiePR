'use strict';
const assert=require('node:assert/strict');
const fs=require('node:fs');
const path=require('node:path');
const engines=require('./support/browser-runtime.cjs');
const {routeFrontend,staticRoot}=require('./support/frontend-page.cjs');
const html=fs.readFileSync(path.join(staticRoot,'index.html'),'utf8').replaceAll('__STATIC_CACHE_VERSION__','settlement-test');

async function check(browser,{mobile=false,saveData=false,success=false,role='HR_CIRCLE'}={}){
  const page=await browser.newPage({viewport:mobile?{width:390,height:844}:{width:1440,height:920}});
  try{
    page.setDefaultTimeout(20000);
    const url=await routeFrontend(page,{html});
    const scripts=[],reads=[],errors=[];
    page.on('pageerror',e=>errors.push(e.message));
    page.on('request',r=>{
      const name=new URL(r.url()).pathname.split('/').pop();
      if(['hr.js','score-settings.js','month-close.js'].includes(name))scripts.push(name);
    });
    await page.addInitScript(saveData=>Object.defineProperty(navigator,'connection',{
      configurable:true,value:{effectiveType:'4g',saveData}
    }),saveData);
    const user={id:18,employee_no:'TEST',name:'测试',role_code:role,base_role_code:role,
      role_name:role,attraction_id:2,attraction_name:'二圈',permissions:['DATA_VIEW']};
    await page.route('**/api/**',route=>{
      const req=route.request(),p=new URL(req.url()).pathname;
      if(/^\/api\/(month-closes|hr\/|admin\/logs)/.test(p)){
        if(success&&p.startsWith('/api/month-closes/')){
          reads.push([req.method(),p]);
          return route.fulfill({json:{attraction_name:'测试圈',month:p.split('/').pop(),checklist:[]}});
        }
        reads.push([req.method(),p]);
        return route.fulfill({status:403,json:{detail:'模拟拒绝访问'}});
      }
      const data={'/api/me':user,'/api/options':{attractions:[{id:2,name:'二圈'}]},
        '/api/action-center':{month:'2026-12',total:0,items:[]}};
      return route.fulfill({json:data[p]||{items:[]}});
    });
    await page.goto(url);
    await page.locator('[data-open-more]').waitFor({state:'attached'});
    const month=page.locator('.tabs-desktop [data-tab=monthClose]');
    const score=page.locator('.mobile-more-drawer [data-tab=hrScores]');
    if(role==='CM'){
      assert.equal(await page.locator('[data-tab=monthClose],[data-tab=hrScores]').count(),0);
      await page.evaluate(()=>{
        const section=document.createElement('section');
        section.innerHTML='<p class="nav-group-label">结算</p><button data-tab="monthClose">月结</button>';
        document.body.append(section);
        section.firstChild.dispatchEvent(new PointerEvent('pointerover',{bubbles:true}));
      });
    }else{
      await page.locator('[data-action-center-total-count]').filter({hasText:/^0$/}).waitFor();
      assert.deepEqual(scripts,[]);
      if(mobile){
        await page.locator('[data-open-more]').click();
        await score.scrollIntoViewIfNeeded();
      }else{
        const label=page.locator('.tabs-desktop .nav-group').filter({has:page.locator('[data-tab=monthClose]')}).locator('.nav-group-label');
        await label.evaluate(el=>{
          el.dispatchEvent(new PointerEvent('pointerover',{bubbles:true}));
          el.dispatchEvent(new PointerEvent('pointerout',{bubbles:true,relatedTarget:document.body}));
        });
        await page.waitForTimeout(220);
        assert.deepEqual(scripts,[]);
        await label.hover();
      }
    }
    if(saveData||role==='CM'){
      await page.waitForTimeout(400);
      assert.deepEqual(scripts,[]);
      assert.deepEqual(reads,[]);
    }else{
      const script=mobile?'score-settings.js':'month-close.js';
      if(!scripts.includes(script))await page.waitForRequest('**/app/'+script+'*');
      assert.deepEqual(scripts,[script]);
      assert.deepEqual(reads,[]);
      const response=page.waitForResponse(r=>/\/api\/(month-closes|hr\/scoring-config)/.test(r.url()));
      await (mobile?score:month).click();
      assert.equal((await response).status(),success?200:403);
      assert.deepEqual(scripts,[script]);
      if(success){
        await page.locator('#monthCloseResult h2').waitFor();
        if(!scripts.includes('hr.js'))await page.waitForRequest('**/app/hr.js*');
        assert.deepEqual(scripts,[script,'hr.js']);
      }else{
        await page.waitForTimeout(500);
        assert.deepEqual(scripts,[script]);
      }
      assert.equal(reads.length,1);
      assert.equal(reads[0][0],'GET');
    }
    assert.deepEqual(errors,[]);
  }finally{await page.close();}
}

(async()=>{
  for(const engine of process.argv.slice(2).length?process.argv.slice(2):['chromium','webkit','firefox']){
    const browser=await engines[engine].launch({headless:true,...(engine==='chromium'?{channel:'msedge'}:{})});
    try{
      for(const options of [{},{success:true},{mobile:true},{mobile:true,saveData:true},{role:'CM'}])await check(browser,options);
      console.log('PASS',engine,'settlement intent, cancelled hover, visible More, no speculative reads, permission and saveData guards');
    }finally{await browser.close();}
  }
})().catch(e=>{console.error(e);process.exitCode=1;});

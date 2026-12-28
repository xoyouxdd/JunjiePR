'use strict';
// Signed-in shell with local assets and synthetic data only.
const assert=require('node:assert/strict');
const fs=require('node:fs');
const path=require('node:path');
const {chromium,webkit}=require('./support/browser-runtime.cjs');
const {routeFrontend,staticRoot}=require('./support/frontend-page.cjs');
const html=fs.readFileSync(path.join(staticRoot,'index.html'),'utf8')
  .replaceAll('__STATIC_CACHE_VERSION__','workbench-navigation')
  .replace(/<script type="module"[^>]*><\/script>/g,'');

async function verify(engine,options){
  const browser=await engine.launch({headless:true,...options});
  try{
    const page=await browser.newPage({viewport:{width:390,height:844},reducedMotion:'reduce'});
    const errors=[],requests=[];
    page.on('pageerror',e=>errors.push(e.message));
    await page.route('**/*',route=>route.abort());
    await page.route('**/api/**',route=>{
      const url=new URL(route.request().url());
      requests.push(url.pathname);
      const result=url.pathname==='/api/action-center'
        ?{month:'2026-12',total:3,items:[{type:'recognition_review',count:3,severity:'warning',title:'待复核签卡',description:'核对签卡内容',tab:'review'}]}
        :{items:[],reviewers:[],total:0};
      return route.fulfill({json:result});
    });
    await page.goto(await routeFrontend(page,{html}));
    await page.evaluate(async()=>{
      const {state}=await import('/static/js/app/state.js');
      const {configureViews,render}=await import('/static/js/app/context.js');
      const {renderActionCenter}=await import('/static/js/app/operations.js');
      const nav=await import('/static/js/app/navigation.js');
      state.options={attractions:[],employee_circles:[]};
      configureViews({actionCenter:renderActionCenter,register:()=>{document.querySelector('#app').textContent='绩效登记'}});
      window.showRole=async(role,base,board)=>{
        const admin=role==='ADMIN';
        state.me={id:1,role_code:role,base_role_code:base,name:'测试用户',employee_no:'DEMO',
          role_name:role,member_count:12,attraction_name:'热力追踪',rotation_entry:board,
          warehouse_entry:true,permissions:['DATA_VIEW','LOA_REGISTER','SICK_LEAVE_IMPORT'],
          admin_features:['employees','live'],admin_menu:[['hrEmployees','员工管理'],['rotationTest','轮岗看板'],['warehouse','物资管理']]};
        state.tab=admin?'hrEmployees':board?'announcements':'actionCenter';
        nav.renderUserBadge();
        nav.renderTabs();
        const items=nav.menuItems(),ids=items.map(([id])=>id);
        const buttons=sel=>[...document.querySelectorAll(sel+' [data-tab]')].map(el=>el.dataset.tab);
        const desktop=buttons('.tabs-desktop'),primary=buttons('.tabs-mobile'),overflow=buttons('.mobile-more-drawer');
        let originalSlot;
        if(board){
          state.tab='rotationTest';
          nav.renderTabs();
          originalSlot=buttons('.tabs-desktop').indexOf('rotationTest');
          state.tab=admin?'hrEmployees':'announcements';
          nav.renderTabs();
        }else await render();
        return {ids,primary,overflow,desktop,originalSlot,expected:nav.mobilePrimaryIds(items)};
      };
    });
    for(const role of ['CM','TR','TA_SUPERVISOR','SUPERVISOR','TA_GSM','GSM','AM','OM','HR_CIRCLE','HR_ADMIN','SYSTEM_ADMIN','ADMIN']){
      for(const board of (role==='ADMIN'?[true]:[true,false])){
        const menu=await page.evaluate(([r,b])=>showRole(r,r,b),[role,board]);
        const {ids,primary,overflow,desktop,originalSlot,expected}=menu;
        assert.deepEqual(primary,expected);
        assert.deepEqual([...primary,...overflow].sort(),[...ids].sort(),role+' phone');
        assert.deepEqual([...desktop].sort(),[...ids].sort(),role+' desktop');
        if(board){
          assert.equal(desktop.indexOf('rotationTest'),originalSlot);
          assert.equal(overflow.indexOf('rotationTest'),ids.filter(id=>!primary.includes(id)).indexOf('rotationTest'));
        }else{
          const shortcuts=await page.locator('[data-workbench-tab]').evaluateAll(nodes=>nodes.map(n=>n.dataset.workbenchTab));
          assert(shortcuts.every(id=>ids.includes(id)));
          if(role==='SUPERVISOR')assert.deepEqual(shortcuts.slice(0,3),['register','members','entries']);
        }
      }
    }
    const acting=await page.evaluate(()=>showRole('TA_SUPERVISOR','CM',false));
    assert(acting.primary.includes('home'));
    await page.evaluate(()=>showRole('SUPERVISOR','SUPERVISOR',false));
    const reads=requests.length;
    for(const width of [320,390,768,1366]){
      await page.setViewportSize({width,height:width===320?640:844});
      assert(await page.locator('.action-card').first().evaluate(el=>el.getBoundingClientRect().top<250));
      assert(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth));
      if(width>760)continue;
      await page.locator('[data-open-more]').click();
      const drawer=page.locator('.mobile-more-drawer-panel');
      assert(await drawer.evaluate(el=>el.scrollWidth<=el.clientWidth));
      assert(await drawer.locator('.drawer-group').filter({hasText:'视频学习'}).getByText('岗位知识库').isVisible());
      await page.keyboard.press('Escape');
      await page.locator('.mobile-more-drawer').waitFor({state:'hidden'});
    }
    const toggle=page.locator('[data-workbench-wish-toggle]');
    await toggle.click();
    await page.locator('[data-wish-reveal]').click();
    await toggle.click();
    assert.equal(requests.length,reads,'No business reads from resizing, opening the drawer or using the wish');
    await page.locator('[data-workbench-tab="register"]').click();
    assert.equal(await page.locator('#app').innerText(),'绩效登记');
    assert(await page.locator('#themeStory').isHidden());
    assert.deepEqual(errors,[]);
    console.log(engine.name()+': authorized destinations, board positions, shortcuts, narrow layouts and local interactions passed');
  }finally{await browser.close()}
}
(async()=>{await verify(chromium,{channel:'msedge'});await verify(webkit,{})})().catch(error=>{console.error(error);process.exitCode=1});

'use strict';
// Real dialogs with local board data. The formal fixture also submits an actual 103 relief.
const assert=require('node:assert/strict');
const {chromium}=require('./support/browser-runtime.cjs');
const {openRotationPage}=require('./support/rotation-browser.cjs');

(async()=>{
  const browser=await chromium.launch({channel:'msedge',headless:true});
  try{
    const page=await browser.newPage(),errors=[];
    page.on('pageerror',error=>errors.push(error.message));
    await openRotationPage(page,'/rotation-board');
    const dialog=page.getByRole('dialog');
    for(const width of [390,1440]){
      await page.setViewportSize({width,height:844});
      for(const [kind,outcome,text] of [
        ['sick','sick','下岗休病假'],['off','done','下班'],['out','away','出圈'],
        ['push7','away','出圈'],['mode101_exit','rest','待确定休息'],['swap','sick','下岗休病假']
      ]){
        await page.evaluate(({kind,outcome})=>{
          const fixed=kind==='swap';
          const worker={pid:'incoming',name:'接替人',state:'rest'};
          const old={pid:'old',name:'原员工',state:'onpost',towerRelief:{kind,outcome}};
          const post={key:'tower',name:'塔台',occ:old.pid,open:true,mode101:{phase:fixed?'fixed':'return',target:null}};
          const line={id:'A',active:true,posts:[post]};
          RT.data.day={status:'live',forecastSnapshot:'before',persons:[old,worker],lines:[line]};
          if(!forecastMode101Drop(worker,'A',0,'before'))forecastPlace(worker.pid,'A',0);
        },{kind,outcome});
        await dialog.waitFor();
        assert((await dialog.innerText()).includes('原员工 → '+text));
        assert.equal(await dialog.locator('[name=update_sort_time],[name=place_mode]').count(),0);
        if(kind!=='swap'){
          assert.equal(await dialog.locator('[data-ok]').innerText(),'直接接替');
          assert((await dialog.innerText()).includes('表头时间不变'));
          assert.equal((await dialog.innerText()).includes('推7点'),kind==='push7');
        }
        await dialog.locator('[data-close]').click();
        await dialog.waitFor({state:'hidden'});
      }
      await page.evaluate(()=>{
        delete RT.data.day.lines[0].posts[0].mode101;
        delete RT.data.day.persons[0].towerRelief;
        forecastPlace('incoming','A',0);
      });
      assert.equal(await dialog.locator('[name=place_mode] option').count(),2);
      assert(await dialog.locator('[name=update_sort_time]').isVisible());
      await dialog.locator('[data-close]').first().click();
    }
    assert.deepEqual(errors,[]);
    console.log('Tower relief outcomes and ordinary placement controls at 390 and 1440 px PASS');
  }finally{
    await browser.close();
  }
})().catch(error=>{console.error(error);process.exitCode=1;});

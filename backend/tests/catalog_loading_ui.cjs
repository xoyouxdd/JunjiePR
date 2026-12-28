'use strict';
const assert=require('node:assert/strict');
const engines=require('./support/browser-runtime.cjs');
const {server,setRole}=require('./announcement_layout_ui.cjs');

async function verify(engine,url){
  const browser=await engines[engine].launch({headless:true,...(engine==='chromium'?{channel:'msedge'}:{})});
  try{
    const page=await browser.newPage({viewport:{width:1440,height:920}});
    page.setDefaultTimeout(18000);
    const errors=[],requests=[],writes=[];
    page.on('pageerror',e=>errors.push(e.message));
    page.on('request',req=>{
      const u=new URL(req.url());
      if(!/^\/api\/(video-learning|announcements)(\/|$)/.test(u.pathname))return;
      if(req.method()!=='GET')writes.push(u.pathname);
      if(!u.pathname.endsWith('/summary')&&!u.pathname.endsWith('/cache-worker.js'))requests.push(u.pathname+u.search);
    });
    const pending=await (await page.request.get(url+'/api/announcements?view=pending&page=1')).json();
    const options=await (await page.request.get(url+'/api/announcements/options')).json();
    await page.route('**/api/announcements/options*',route=>{
      const initial=new URL(route.request().url()).searchParams.has('initial');
      return route.fulfill({json:initial?{...options,initial_page:pending}:options});
    });
    const library={items:[{id:1,title:'课程',status:'published',duration:60,position:0,
      attraction_name:'测试',published_at:'2026-12-01',cover_url:''}],total:1,next_offset:null};
    await page.route('**/api/video-learning/**',route=>{
      const u=new URL(route.request().url());
      const json=u.pathname.endsWith('/options')?
        {circles:[],...(u.searchParams.has('initial')?{initial_page:library}:{})}:library;
      return route.fulfill({json});
    });
    await page.goto(url+'/');
    const tab=name=>page.locator('.tabs-desktop [data-tab="'+name+'"]').first();
    const ann=tab('announcements'),video=tab('videoLearning');
    await ann.hover();
    await video.hover();
    assert.deepEqual(requests,[]);
    await ann.click();
    const article=page.locator('[data-ann-open]').first();
    await article.waitFor();
    assert.deepEqual(requests.splice(0),['/api/announcements/options?initial=true']);
    await page.locator('#announcementContent input[name=q]').fill('培训');
    await page.locator('#announcementContent input[name=q]').press('Enter');
    await article.waitFor();
    assert.equal(requests.length,1);
    const query=requests.shift();
    assert.equal(new URL(query,url).searchParams.get('q'),'培训');
    await video.click();
    const card=page.locator('.video-card');
    await card.waitFor();
    assert.deepEqual(requests.splice(0),['/api/video-learning/options?initial=true']);
    const search=page.locator('#videoSearch input[name=keyword]');
    await search.fill('课程');
    await search.press('Enter');
    await card.waitFor();
    assert.equal(requests.length,1);
    const videoQuery=requests.shift();
    assert.equal(new URL(videoQuery,url).searchParams.get('keyword'),'课程');
    await ann.click();
    await article.waitFor();
    assert.deepEqual(requests.splice(0),['/api/announcements/options',query]);
    await video.click();
    await card.waitFor();
    assert.deepEqual(requests.splice(0),['/api/video-learning/options',videoQuery]);
    assert.deepEqual(errors,[]);
    assert.deepEqual(writes,[]);
    console.log('PASS',engine,'authorized first page, no hover reads or writes, restored search filters');
  }finally{await browser.close();}
}

(async()=>{
  setRole('GSM');
  await new Promise(resolve=>server.listen(0,'127.0.0.1',resolve));
  try{
    for(const engine of process.argv.slice(2).length?process.argv.slice(2):['chromium','webkit','firefox']){
      await verify(engine,'http://127.0.0.1:'+server.address().port);
    }
  }finally{
    server.closeAllConnections();
    await new Promise(resolve=>server.close(resolve));
  }
})().catch(error=>{console.error(error);process.exitCode=1;});

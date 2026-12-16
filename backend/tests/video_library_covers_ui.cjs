'use strict';
// Exercise the real library with 24 distinct local covers and no video server.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const {chromium, webkit} = require('./support/browser-runtime.cjs');
const {routeFrontend, staticRoot} = require('./support/frontend-page.cjs');
const html = fs.readFileSync(path.join(staticRoot,'index.html'),'utf8')
  .replaceAll('__STATIC_CACHE_VERSION__','library-covers');
const videos = Array.from({length:24},(_,i)=>({
  id:i+1, title:'岗位学习 '+(i+1), status:'published', duration:300, position:120,
  attraction_name:'测试景点', published_at:'2026-12-01', cover_url:'/api/video-learning/videos/'+(i+1)+'/cover'
}));

async function check(browser,width,fallback=false){
  const page=await browser.newPage({viewport:{width,height:844},reducedMotion:'reduce'});
  const errors=[],covers=[];
  page.on('pageerror',error=>errors.push(error.message));
  if(fallback)await page.addInitScript(()=>{window.IntersectionObserver=undefined});
  const fixtures={
    '/api/me':{id:1,role_code:'CM',base_role_code:'CM',name:'测试员工',employee_no:'DEMO',permissions:[]},
    '/api/options':{attractions:[],employee_circles:[]},
    '/api/video-learning/options':{circles:[]},
    '/api/video-learning/videos':{items:videos,total:videos.length,next_offset:null}
  };
  await page.route('**/*',route=>route.abort());
  await page.route('**/api/**',route=>{
    const url=new URL(route.request().url());
    if(url.pathname.endsWith('/cover')){
      covers.push(url.pathname);
      return route.fulfill({path:path.join(staticRoot,'images/fzpr-icon.png'),contentType:'image/png'});
    }
    return route.fulfill({json:fixtures[url.pathname]||{items:[],total:0}});
  });
  await page.goto(await routeFrontend(page,{html,pathname:'/?view=videoLearning'}));
  const images=page.locator('.video-thumb img');
  const loaded=i=>page.waitForFunction(index=>document.querySelectorAll('.video-thumb img')[index]?.naturalWidth>0,i,{timeout:5000});
  await loaded(0);
  assert.equal(await images.count(),videos.length);
  assert.equal(await page.locator('.video-card-copy progress').first().evaluate(p=>p.position),0.4);
  if(!fallback){
    assert(await images.evaluateAll(imgs=>imgs.some(img=>img.getBoundingClientRect().top>innerHeight+5)));
    assert(await images.evaluateAll(imgs=>imgs.every(img=>img.getBoundingClientRect().top<=innerHeight+5||!img.hasAttribute('src'))));
  }
  for(let i=0;i<videos.length;i++){
    await images.nth(i).scrollIntoViewIfNeeded();
    await loaded(i);
  }
  await images.first().scrollIntoViewIfNeeded();
  await loaded(0);
  assert.deepEqual(covers.sort(),videos.map(v=>v.cover_url).sort());
  assert.deepEqual(errors,[]);
  await page.close();
  console.log(width, fallback?'native fallback':'visible covers', 'all 24 loaded once');
}

(async()=>{
  for(const engine of [chromium,webkit]){
    const browser=await engine.launch({headless:true,...(engine===chromium?{channel:'msedge'}:{})});
    try{
      await check(browser,390);
      await check(browser,1366);
      await check(browser,390,true);
    }finally{await browser.close()}
  }
})().catch(error=>{console.error(error);process.exitCode=1});

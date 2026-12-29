'use strict';
// Real login and workbench documents, with synthetic responses only.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const engines = require('./support/browser-runtime.cjs');
const {routeFrontend, staticRoot} = require('./support/frontend-page.cjs');

const read = file => fs.readFileSync(path.join(staticRoot,file),'utf8').replaceAll('__STATIC_CACHE_VERSION__','mobile-startup');
const shell = read('index.html');
const data = {
  '/api/login':{ok:true},
  '/api/me':{id:8,name:'模拟员工',employee_no:'TEST8',role_code:'CM',base_role_code:'CM',role_name:'CM',
    permissions:['SELF_RECOGNITION'],attraction_id:1,attraction_name:'测试'},
  '/api/options':{attractions:[],employee_circles:[]},
  '/api/dashboard':{records:[],category_scores:{}},
  '/api/activity-points/me':{earned:0,total:0,items:[]},
  '/api/recognition-inbox':{unread_count:0,items:[],total:0,page:1,page_size:10},
  '/api/action-center':{month:'2026-12',items:[],total:0},
  '/api/changelog/announcement':{read:true},
};

async function mobile(browser,width) {
  const page = await browser.newPage({isMobile:true,hasTouch:true,viewport:{width,height:width===320?568:844},
    reducedMotion:width===320?'reduce':'no-preference'});
  page.setDefaultTimeout(10000);
  const requests=[];
  await page.route('**/api/**',route=>{
    const req=route.request(), url=new URL(req.url()).pathname;
    requests.push(req.method()+' '+url);
    return route.fulfill({json:data[url]||{items:[]}});
  });
  return {page,requests};
}

async function legacyLogin(browser,lang) {
  // Modern WebKit understands lookbehind. Guard the syntax itself as well as
  // exercising the module URLs and missing APIs of older Safari versions.
  assert.doesNotMatch(read('js/language.js'),/\(\?<[!=]/);
  const {page,requests}=await mobile(browser,390);
  const errors=[];
  page.on('pageerror',error=>errors.push(error.message));
  await page.addInitScript(lang=>{
    HTMLScriptElement.supports=undefined;
    Object.hasOwn=undefined;
    delete Array.prototype.at;
    localStorage.setItem('junjiepr.language',lang);
  },lang);
  const root=await routeFrontend(page,{html:shell.replace('type="importmap"','type="application/json"')});
  await page.route(root+'login',route=>route.fulfill({contentType:'text/html',body:read('login.html')}));
  await page.goto(root+'login');
  await page.locator('[name=employee_no]').fill('TEST8');
  await page.locator('[name=password]').fill('fixture-only');
  await page.locator('#loginForm [type=submit]').click();
  await page.locator('.personal-center').waitFor();
  await page.locator('html[lang="'+lang+'"] .personal-score-main h2')
    .filter({hasText:lang==='en'?'Recognition this month':'本月认可'}).waitFor();
  assert.deepEqual(requests.filter(r=>r.startsWith('POST ')||/^GET \/api\/(me|options)$/.test(r)),
    ['POST /api/login','GET /api/me','GET /api/options']);
  assert.equal(await page.locator('.startup-help').count(),0);
  assert.deepEqual(errors,[]);
  await page.close();
}

async function missingModule(browser) {
  const {page,requests}=await mobile(browser,320);
  const url=await routeFrontend(page,{html:shell,pathname:'/?view=actionCenter'});
  await page.route('**/js/language.js*',route=>route.abort(),{times:1});
  await page.goto(url);
  const help=page.locator('.startup-help'), retry=help.locator('a');
  assert.equal(await retry.isVisible(),false);
  // Advance only the CSS delay. Recovery cannot depend on the failed modules.
  await help.evaluate(node=>node.getAnimations()[0].finish());
  await retry.waitFor();
  assert(await retry.evaluate(a=>a.offsetHeight>=44&&document.documentElement.scrollWidth<=innerWidth));
  await retry.click();
  await page.locator('[data-action-center-total-count]').waitFor({state:'attached'});
  assert.equal(new URL(page.url()).searchParams.get('view'),'actionCenter');
  assert.equal(await help.count(),0);
  assert(!requests.some(r=>r.startsWith('POST ')));
  await page.close();
}

(async()=>{
  for(const engine of process.argv.length>2?process.argv.slice(2):['webkit']){
    const browser=await engines[engine].launch({headless:true,...(engine==='chromium'?{channel:'msedge'}:{})});
    try {
      for(const lang of ['zh-CN','en'])await legacyLogin(browser,lang);
      await missingModule(browser);
      console.log('PASS',engine,'mobile login in Chinese and English without import maps, single session and native reload after a failed module');
    } finally {await browser.close();}
  }
})().catch(error=>{console.error(error);process.exitCode=1;});

// Actual FastAPI + SQLite + browser; uses a new isolated fixture directory.
const fs=require('node:fs'),path=require('node:path'),os=require('node:os'),net=require('node:net'),crypto=require('node:crypto');
const {spawn}=require('node:child_process'),assert=require('node:assert/strict');
const {chromium}=require('./support/browser-runtime.cjs');
const backend=path.resolve(__dirname,'..'),output=path.resolve(backend,'../output/avatar-live-acceptance');
fs.mkdirSync(output,{recursive:true});
const sleep=ms=>new Promise(r=>setTimeout(r,ms));
async function freePort(){const socket=net.createServer();await new Promise(r=>socket.listen(0,'127.0.0.1',r));const port=socket.address().port;await new Promise(r=>socket.close(r));return port;}
(async()=>{
 const port=await freePort(),base='http://127.0.0.1:'+port,password='Fixture-'+crypto.randomBytes(16).toString('hex');
 const data=fs.mkdtempSync(path.join(os.tmpdir(),'avatar-live-'));
 const service=spawn(path.join(backend,'.venv/Scripts/python.exe'),['-m','uvicorn','app.main:app','--host','127.0.0.1','--port',String(port)],{cwd:backend,windowsHide:true,env:{...process.env,RECOGNITION_ENVIRONMENT:'test',RECOGNITION_V2_DATA_DIR:data,RECOGNITION_BACKUP_HEALTH_STATUS_FILE:path.join(data,'backups/backup-health-status.json'),RECOGNITION_ENABLE_TEST_ACCOUNTS:'1',RECOGNITION_TEST_DEFAULT_PASSWORD:password,RECOGNITION_TEST_ADMIN_PASSWORD:password}});
 let log='';service.stderr.on('data',c=>{log=(log+c).slice(-10000);});service.stdout.on('data',()=>{});
 let browser;
 try{
  let ready=false;for(let i=0;i<125;i++){try{const r=await fetch(base+'/health');if(r.ok){ready=true;break;}}catch{}if(service.exitCode!==null)throw Error('Fixture startup failed: '+log);await sleep(200);}assert(ready,'Fixture startup timeout: '+log);
  browser=await chromium.launch({channel:'msedge',headless:true});const errors=[],apiErrors=[];
  async function login(account){const context=await browser.newContext({viewport:{width:1280,height:1000}});const page=await context.newPage();page.on('pageerror',e=>errors.push(e.message));page.on('response',r=>{if(r.url().includes('/api/')&&r.status()>=500)apiErrors.push(r.url());});await page.goto(base+'/login');await page.locator('[name=employee_no]').fill(account);await page.locator('[name=password]').fill(password);await page.locator('#loginForm button[type=submit]').click();await page.waitForURL(base+'/');
    await page.locator('#appearanceBtn[data-avatar-settings]').waitFor();
    const response=await context.request.get(base+'/api/changelog/announcement');
    assert(response.ok(),await response.text());
    const release=await response.json();
    if(release.release&&!release.read){
      const button=page.locator('[data-announcement-close]');
      await button.waitFor();
      await page.waitForFunction(()=>!document.querySelector('[data-announcement-close]').disabled);
      await button.click();
      await button.waitFor({state:'detached'});
    }
    return{context,page};}
  async function openHomeAvatar(page){
    const profile=page.locator('.personal-profile-details');
    assert(!await profile.evaluate(el=>el.open));
    await profile.locator(':scope > summary').click();
    await page.locator('.personal-avatar-settings > summary').click();
    await page.locator('#homeAvatar [data-avatar-open]').waitFor();
  }
  const employee=await login('CMTEST02'),page=employee.page;
  await page.locator('#tabs [data-tab=home]:visible').click();await openHomeAvatar(page);
  assert(await page.locator('#homeRankContent').evaluate(e=>e.hidden));assert(!await page.locator('.personal-records details').evaluate(e=>e.open));
  await page.locator('[data-avatar-open]').click();await page.locator('[data-avatar-group-select]').selectOption({label:'疯狂动物城 · 新伙伴与装扮'});await page.locator('[data-avatar-choice=zoo-gary]').click();await page.locator('[data-avatar-tab=frames]').click();await page.locator('[data-avatar-frame=ocean]').click();await page.locator('[data-avatar-save]').click();await page.waitForFunction(()=>document.querySelector('.avatar-wardrobe').hidden);
  const me=await (await employee.context.request.get(base+'/api/me')).json();assert.equal(me.avatar_key,'zoo-gary');assert.equal(me.avatar_frame,'ocean');
  await page.reload();if(await page.locator('[data-announcement-close]').count())throw Error('Read announcement returned');await page.locator('#tabs [data-tab=home]:visible').click();await openHomeAvatar(page);await page.waitForFunction(()=>document.querySelector('[data-avatar-profile] img')?.naturalWidth===64);assert((await page.locator('[data-avatar-profile] img').getAttribute('src')).includes('zoo-gary-64.webp'));
  const chosen=await employee.context.request.get(base+'/static/images/avatars/zoo-gary-64.webp');assert.equal(chosen.status(),200);assert.equal(chosen.headers()['cache-control'],'public, max-age=3600');const etag=chosen.headers().etag;assert(etag);assert.equal((await employee.context.request.get(base+'/static/images/avatars/zoo-gary-64.webp',{headers:{'If-None-Match':etag}})).status(),304);
  assert.equal((await employee.context.request.get(base+'/static/images/avatars/catalog.json')).headers()['cache-control'],'no-cache');
  await page.locator('[data-avatar-open]').click();await page.locator('[data-avatar-group-select]').selectOption({label:'疯狂动物城 · 新伙伴与装扮'});await page.screenshot({path:path.join(output,'employee-desktop.png'),fullPage:true});await page.setViewportSize({width:390,height:1000});assert(!await page.evaluate(()=>document.documentElement.scrollWidth>innerWidth));assert(await page.locator('[data-avatar-group-select]').isVisible());assert((await page.locator('.avatar-wardrobe-heading').boundingBox()).height<70);await page.locator('[data-avatar-group-select]').selectOption({label:'七个小矮人矿山车'});assert.equal(await page.locator('[data-avatar-choice]').count(),7);await page.locator('[data-avatar-group-select]').selectOption({label:'疯狂动物城 · 新伙伴与装扮'});await page.screenshot({path:path.join(output,'employee-mobile.png'),fullPage:true});
  await page.locator('[data-avatar-group-select]').selectOption({label:'疯狂动物城 · 手绘新造型'});await Promise.all([page.waitForResponse(r=>r.url().endsWith('/api/self-avatar-wardrobe')&&r.request().method()==='PUT'),page.locator('[data-favorite=new-zoo-flash]').click()]);await page.locator('[data-avatar-tab=outfits]').click();await Promise.all([page.waitForResponse(r=>r.url().endsWith('/api/self-avatar-wardrobe')&&r.request().method()==='PUT'),page.locator('[data-preset-store]').click()]);await page.locator('[data-preset-name]').fill('今日营业');await Promise.all([page.waitForResponse(r=>r.url().endsWith('/api/self-avatar-wardrobe')&&r.request().method()==='PUT'),page.locator('[data-preset-rename]').click()]);const savedWardrobe=await(await employee.context.request.get(base+'/api/self-avatar-wardrobe')).json();assert.equal(savedWardrobe.presets[0].name,'今日营业');assert(savedWardrobe.favorites.includes('new-zoo-flash'));assert.equal(savedWardrobe.presets[0].avatar_key,'zoo-gary');
  const leader=await login('SUPTEST01');assert.deepEqual((await(await leader.context.request.get(base+'/api/self-avatar-wardrobe')).json()).favorites,[]);await leader.page.locator('#tabs [data-tab=members]:visible').click();const member=leader.page.locator(`[data-member-row="${me.id}"]`);await member.waitFor();await leader.page.waitForFunction(id=>document.querySelector(`[data-member-row="${id}"] img`)?.naturalWidth===64,me.id);assert.equal(await member.locator('.avatar-frame-medal').count(),0);const summary=await(await leader.context.request.get(base+'/api/member-score-summary')).json();const row=summary.rows.find(r=>r.employee_id===me.id);assert.equal(row.avatar_key,'zoo-gary');assert(!('avatar_frame' in row));await leader.page.screenshot({path:path.join(output,'leader-members.png'),fullPage:true});
  for(const [account,entry] of [['SUPTEST01','home'],['TATEST01','home'],['TAGSMTEST01','home'],['GSMTEST01','profile'],['AMTEST01','profile'],['OMTEST01','profile']]){
    const actor=account==='SUPTEST01'?leader:await login(account);
    if(entry==='home'){await actor.page.locator('#tabs .tabs-desktop [data-tab=home]').click();await openHomeAvatar(actor.page);}
    else{assert.equal(await actor.page.locator('#tabs [data-tab=profile]').count(),0);assert.equal(await actor.page.locator('#homeRankView,.member-score-items').count(),0);}
    await actor.page.locator('#appearanceBtn[data-avatar-settings]').click();await actor.page.locator('[data-avatar-dialog] [data-avatar-open]').click();await actor.page.locator('[data-avatar-dialog] [data-avatar-group-select]').waitFor();await actor.page.locator('[data-avatar-dialog-close]').click();await actor.page.locator('[data-avatar-dialog]').waitFor({state:'detached'});
    await actor.page.setViewportSize({width:390,height:1000});if(entry==='profile'||account==='TAGSMTEST01')assert(await actor.page.locator('.tabs-mobile [data-tab=register]').isVisible());else assert(await actor.page.locator('.tabs-mobile [data-tab=home]').isVisible());await actor.page.locator('[data-open-more]').click();await actor.page.locator('.mobile-identity-card [data-avatar-settings]').click();const dialog=actor.page.locator('[data-avatar-dialog]');await dialog.locator('[data-avatar-open]').click();await dialog.locator('[data-avatar-group-select]').waitFor();await dialog.locator('[data-avatar-tab=frames]').click();await dialog.locator('[data-avatar-frame=forest]').click();await dialog.locator('[data-avatar-save]').click();await actor.page.waitForFunction(()=>document.querySelector('[data-avatar-dialog] .avatar-wardrobe').hidden);assert.equal((await(await actor.context.request.get(base+'/api/me')).json()).avatar_frame,'forest');await dialog.locator('[data-avatar-open]').click();await dialog.locator('[data-avatar-group-select]').waitFor();await actor.page.screenshot({path:path.join(output,account+'-personal-mobile.png'),fullPage:true});await actor.page.keyboard.press('Escape');await dialog.waitFor({state:'detached'});
  }
  const admin=await login('HR01');assert.equal(await admin.page.locator('#tabs [data-tab=profile]').count(),0);assert(await admin.page.locator('#appearanceBtn[data-avatar-settings]').isVisible());assert.equal((await admin.context.request.get(base+'/api/self-avatar')).status(),200);await admin.page.locator('#tabs [data-tab=hrEmployees]:visible').click();const person=admin.page.locator(`[data-hr-person="${me.id}"]`);await person.waitFor({state:'attached'});const avatar=person.locator('.employee-avatar-small');assert.equal(await avatar.getAttribute('src'),null);await person.locator('xpath=ancestor::details[1]').locator(':scope > summary').click();await admin.page.waitForFunction(id=>document.querySelector(`[data-hr-person="${id}"] img`)?.naturalWidth===64,me.id);assert.equal(await person.locator('.avatar-frame-medal').count(),0);await admin.page.screenshot({path:path.join(output,'hr-organization.png'),fullPage:true});
  assert.deepEqual(errors,[]);assert.deepEqual(apiErrors,[]);const report={result:'PASS',database:'new disposable SQLite',avatars:65,checks:['real login','real home renders','HR and medal default collapsed','save and reload via real API','shared image cache and ETag','390px layout','leader member avatar without frame','HR branch lazy image without frame','no browser errors or API 5xx']};fs.writeFileSync(path.join(output,'result.json'),JSON.stringify(report,null,2));console.log(JSON.stringify(report));
 }finally{if(browser)await browser.close();service.kill();await new Promise(resolve=>{if(service.exitCode!==null)resolve();else{service.once('exit',resolve);setTimeout(resolve,5000);}});}
})().catch(error=>{console.error(error);process.exitCode=1;});

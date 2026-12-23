'use strict';

const assert = require('node:assert/strict');
const fs = require('node:fs');
const net = require('node:net');
const path = require('node:path');
const {spawn,spawnSync} = require('node:child_process');
const {chromium} = require('./support/browser-runtime.cjs');

const backend = path.resolve(__dirname, '..');
const artifacts = path.resolve(backend, process.env.WAREHOUSE_UI_ARTIFACTS || '../output/warehouse-multi');
const wait = ms => new Promise(resolve => setTimeout(resolve, ms));
const prefix = '/api/warehouse';

async function json(response) {
  assert(response.ok(), await response.text());
  return response.json();
}

async function reservePort() {
  const server = net.createServer();
  await new Promise(resolve => server.listen(0, '127.0.0.1', resolve));
  const port = server.address().port;
  await new Promise(resolve => server.close(resolve));
  return port;
}

async function main() {
  const port = await reservePort();
  const base = 'http://127.0.0.1:' + port;
  const dataDir = path.join(process.env.TEMP, 'warehouse-data');
  const server = spawn(path.join(backend, '.venv/Scripts/python.exe'),
    ['-m', 'uvicorn', 'app.main:app', '--host', '127.0.0.1', '--port', String(port)], {
      cwd: backend, windowsHide: true,
      env: {
        ...process.env, RECOGNITION_ENVIRONMENT:'test', RECOGNITION_V2_DATA_DIR:dataDir,
        RECOGNITION_BACKUP_HEALTH_STATUS_FILE:path.join(dataDir,'backups','health.json'),
        RECOGNITION_ENABLE_TEST_ACCOUNTS:'1', RECOGNITION_TEST_DEFAULT_PASSWORD:'1234',
        RECOGNITION_TEST_ADMIN_PASSWORD:'HR123',
      },
    });
  let log = '';
  server.stdout.on('data', chunk => { log += chunk; });
  server.stderr.on('data', chunk => { log += chunk; });
  let browser;
  try {
    let health;
    for (let attempt = 0; attempt < 120; attempt++) {
      try {
        const response = await fetch(base + '/health');
        if (response.ok) { health = await response.json(); break; }
      } catch { /* the process is starting */ }
      assert(server.exitCode === null, log);
      await wait(250);
    }
    assert(health, log);
    browser = await chromium.launch({channel:'msedge',headless:true});
    fs.mkdirSync(artifacts,{recursive:true});
    const errors = [];

    async function signIn(employee, password = '1234', viewport = {width:390,height:844}) {
      const context = await browser.newContext({viewport, deviceScaleFactor:1, isMobile:true, hasTouch:true});
      await json(await context.request.post(base + '/api/login',{data:{employee_no:employee,password}}));
      await context.request.post(base + '/api/changelog/announcement/read',{data:{version:health.version}});
      const page = await context.newPage();
      page.on('pageerror', error => errors.push(error.message));
      return {context, page, request:context.request};
    }
    const hr=await signIn('HR01','HR123');
    const owner=await signIn('SUPTEST01');
    const page=owner.page;
    page.setDefaultTimeout(18000);
    page.on('pageerror',err=>console.error(err));
    const act=(action,id)=>page.locator('[data-wh-action="'+action+'"]'+(id?'[data-wh-id="'+id+'"]':'')).first();
    const field=name=>page.locator('dialog [name="'+name+'"]');
    const submit=()=>page.locator('dialog form button').last().click();
    const endpoint=(code,href)=>base+prefix+href+'?warehouse='+code;
    const candidate=(await json(await hr.request.get(base+prefix+'/manager-candidates?q=SUPTEST01'))).items[0];
    await json(await hr.request.post(endpoint('drop','/managers'),{data:{employee_id:candidate.id}}));
    for (const code of ['main','d23','back','drop']) {
      const snapshot=await json(await owner.request.get(endpoint(code,'/bootstrap')));
      assert(snapshot.permissions.manage_warehouse && snapshot.permissions.receive);
      assert.equal(snapshot.managers.length,1);
    }
    const item=await json(await owner.request.post(endpoint('main','/items'),{data:{name:'厕所卡',unit:'箱',category:'卡片'}}));
    await json(await owner.request.post(endpoint('main','/adjustments'),{data:{item_id:item.id,position_id:1,version:0,quantity:10,kind:'opening',reason:'隔离验收'}}));
    const snapshot=async name=>{
      await page.screenshot({path:path.join(artifacts,name+'.png'),fullPage:true});
      assert(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth),name+' overflow');
    };
    const swap=async code=>{
      await act('sites').click(); await act('site',code).click();
      await page.locator('.wh-rack-zones[data-site="'+code+'"]').waitFor({state:'attached'});
    };
    await page.goto(base+'/?view=warehouse');
    await act('out').click();
    await page.locator('[data-we-add-item]').first().click();
    await page.locator('[data-we-allocation="0"]').fill('2');
    for(const [code,count,floor] of [['d23',12,1],['back',3,0],['drop',0,1],['main',24,1]]) {
      await swap(code);
      assert.equal(await page.locator('.wh-rack-level').count(),count);
      assert.equal(await page.locator('.wh-floor-summary').count(),floor);
      await snapshot(code);
      if(code==='d23'){
        await page.reload(); await act('out').click();
        await page.locator('[data-we-search]').waitFor();
        assert.equal(await page.locator('[data-we-item]').count(),0);
        await page.locator('[data-we-network]').first().click();
        await page.locator('.wh-cross-bin').first().waitFor();
        await page.getByText('四仓在库 10 箱').waitFor();
      }
    }
    await act('out').click(); assert.equal(await page.locator('[data-we-allocation="0"]').inputValue(),'2');
    await page.locator('[data-we-back]').click();
    let n=0;
    const upload=async name=>{
    const photo=Buffer.from(await page.evaluate(i=>{
      const c=document.createElement('canvas'); c.width=800;c.height=600;
      const ctx=c.getContext('2d'); ctx.fillStyle='#ccc'; ctx.fillRect(0,0,800,600); ctx.fillStyle='#247ead'; ctx.fillRect(60*i,30,660,420);
      return c.toDataURL('image/jpeg').split(',')[1];
    },++n),'base64');
    await field(name).setInputFiles({name:'fixture.jpg',mimeType:'image/jpeg',buffer:photo});
    };
    const initiate=async (target,qty)=>{
      await act('catalog').click(); await act('move').click();
      await field('destination').selectOption(target);
      await field('quantity').fill(String(qty));
    };
    await act('sites').click();
    await act('cover','d23').click();
    await field('name').fill('新仓 D23');
    await upload('file');
    await page.locator('.wh-cover-preview').waitFor();
    await submit();
    await page.waitForFunction(()=>document.querySelector('[data-wh-action=site][data-wh-id=d23] img')?.naturalWidth > 0);
    assert.match(await act('site','d23').innerText(),/新仓 D23/);
    await act('cover','d23').click();
    await field('name').fill('热力追踪D23仓库');
    await submit();
    await act('site','d23').getByText(/热力追踪D23仓库/).waitFor();
    await page.waitForFunction(()=>document.querySelector('[data-wh-action=site][data-wh-id=d23] img')?.naturalWidth > 0);
    await snapshot('cover');
    await act('site','main').click();
    await initiate('d23',3);
    await field('to').selectOption({index:1});
    await submit(); await upload('outPhoto'); await upload('inPhoto');
    await snapshot('hold');
    const check = await owner.context.newPage();
    // Shorten only the isolated fixture's clock, leaving browser and API logic unchanged.
    const expiry = spawnSync(path.join(backend,'.venv/Scripts/python.exe'),['-c',`
import sqlite3,sys
from datetime import datetime,timedelta,timezone
with sqlite3.connect(sys.argv[1]) as db:
    end=datetime.now(timezone(timedelta(hours=8))).replace(tzinfo=None)+timedelta(seconds=5)
    assert db.execute("UPDATE warehouse_transfer_reservations SET expires_at=? WHERE quantity=3",(end.isoformat(' '),)).rowcount==1
`,path.join(dataDir,'recognition_v2.db')],{windowsHide:true,encoding:'utf8'});
    assert.equal(expiry.status,0,expiry.stderr);
    await check.goto(base+'/?view=warehouse');
    await check.locator('[data-wh-action=out]').first().click();
    await check.locator('[data-we-add-item]').first().click();
    await check.locator('option').filter({hasText:'可领 7 箱 · 调拨占用 3'}).first().waitFor({state:'attached',timeout:7000});
    await check.locator('option').filter({hasText:/可领 10 箱$/}).first().waitFor({state:'attached',timeout:9000});
    await check.close();
    await submit();
    await page.locator('dialog').waitFor({state:'hidden'});
    const total=async code=>(await json(await owner.request.get(endpoint(code,'/bootstrap')))).items[0].total;
    assert.equal(await total('main'),7);
    assert.equal(await total('d23'),3);
    await act('home').click();
    await initiate('drop',2);
    await field('handoff').selectOption('transit'); await upload('outPhoto'); await submit();
    await page.locator('dialog').waitFor({state:'hidden'});
    await act('home').click();
    await act('query').click(); await act('scope','1').click();
    await page.getByText('调拨在途 2 箱 · 库存合计 10 箱').waitFor();
    await snapshot('in-transit');
    await swap('drop');
    await act('tasks').click();
    await page.locator('[data-wh-id$=":reject"]').click();
    const staleForm = page.locator('dialog form[data-wh-form="settle"]');
    const transferId = await staleForm.getAttribute('data-wh-id');
    assert.equal(await staleForm.getAttribute('data-revision'),'1');
    const missing = await json(await owner.request.post(endpoint('drop','/transfers/'+transferId),{data:{
      client_id:'report-missing', action:'receive', quantity:0, expected_remaining:2, expected_revision:1, note:'尚未送达'
    }}));
    assert.equal(missing.revision,2);
    await field('reason').fill('旧页面拒收');
    await submit();
    await page.locator('dialog').waitFor({state:'hidden'});
    await page.getByText(/调拨已更新.*差异待核对.*尚未送达/).waitFor();
    await page.locator('[data-wh-id$=":receive"]').click();
    assert.equal(await staleForm.getAttribute('data-revision'),'2');
    await page.locator('dialog').getByText('最新说明 · 尚未送达').waitFor();
    await upload('evidence'); await submit();
    await page.locator('dialog').waitFor({state:'hidden'});
    assert.equal(await total('drop'),2);
    await act('home').click();
    await act('query').click(); await act('scope','1').click();
    await page.locator('.wh-cross-bin').first().waitFor();
    assert.equal(await page.locator('[data-wh-action="net-out"]').count(),3);
    await page.getByText('四仓在库 10 箱').waitFor();
    await snapshot('query');
    await act('home').click();
    for (const [code,minimum] of [['main',4],['d23',3],['drop',6]]) {
      await json(await owner.request.put(endpoint(code,'/assessment/'+item.id),{data:{minimum}}));
    }
    await page.reload();
    await act('assessment').click(); await act('scope','1').click();
    await page.getByText(/建议内调 1 箱/).first().waitFor();
    await page.getByText(/建议外购 3 箱/).first().waitFor();
    await page.getByText(/均不含今日/).first().waitFor();
    await snapshot('recommendations');
    await act('offer').click();
    assert.equal(await field('destination').inputValue(),'drop');
    assert.equal(await field('quantity').inputValue(),'1');
    await page.reload();
    await page.setViewportSize({width:1280,height:900});
    await act('assessment').click(); await act('scope','1').click();
    await page.locator('.wh-cross-bin').first().waitFor();
    await page.getByText('四仓在库 10 箱').waitFor();
    await snapshot('assessment');
    assert.deepEqual(errors,[]);
    console.log('PASS warehouse multi UI: four layouts, drafts, direct and two-stage transfers, global search, assessment');
  } catch(err){
    const page=browser?.contexts()[1]?.pages()[0];
    if(page)console.error((await page.innerText('body')).slice(-600));
    console.error(log.slice(-1300)); throw err;
  } finally {await browser?.close(); if(server.exitCode===null) server.kill();}
}
main().catch(err=>{ console.error(err); process.exitCode=1; });

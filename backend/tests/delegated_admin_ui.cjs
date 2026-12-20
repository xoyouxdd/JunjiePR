'use strict';
// Real grant API, disposable test-only accounts and a loopback server.
const assert = require('node:assert/strict');
const path = require('node:path');
const os = require('node:os');
const net = require('node:net');
const {spawn} = require('node:child_process');
const {chromium} = require('./support/browser-runtime.cjs');
const backend = path.resolve(__dirname, '..');
const pause = ms => new Promise(resolve => setTimeout(resolve, ms));

async function main(){
  const socket=net.createServer();
  await new Promise(resolve=>socket.listen(0,'127.0.0.1',resolve));
  const port=socket.address().port;
  await new Promise(resolve=>socket.close(resolve));
  const base='http://127.0.0.1:'+port;
  const dir=path.join(os.tmpdir(),'delegated-admin-data');
  const server=spawn(path.join(backend,'.venv/Scripts/python.exe'),
    [path.join(__dirname,'scoring_config_fixture.py'),String(port)],{
      cwd:backend,windowsHide:true,env:{...process.env,RECOGNITION_ENVIRONMENT:'test',
        RECOGNITION_V2_DATA_DIR:dir,RECOGNITION_BACKUP_HEALTH_STATUS_FILE:path.join(dir,'backup-health-status.json'),
        RECOGNITION_ENABLE_TEST_ACCOUNTS:'1',RECOGNITION_TEST_DEFAULT_PASSWORD:'1234',RECOGNITION_TEST_ADMIN_PASSWORD:'HR123'}
    });
  const stopped=new Promise(resolve=>server.once('close',resolve));
  let log='',browser;
  server.stdout.on('data',d=>log+=d);server.stderr.on('data',d=>log+=d);
  try{
    let health;
    for(let i=0;i<120&&server.exitCode===null;i++){
      try{const r=await fetch(base+'/health');if(r.ok){health=await r.json();break;}}catch{}
      await pause(250);
    }
    assert(health,log);
    browser=await chromium.launch({channel:'msedge',headless:true});
    const context=await browser.newContext({viewport:{width:1280,height:900}});
    const api=context.request;
    assert((await api.post(base+'/api/login',{data:{employee_no:'HR01',password:'HR123'}})).ok());
    await api.post(base+'/api/changelog/announcement/read',{data:{version:health.version}});
    const circles=(await (await api.get(base+'/api/options')).json()).employee_circles;
    for(const [no,features,scope] of [['9311001',['staff'],[circles[0].id]],['9311002',['report','staff'],null]]){
      const response=await api.post(base+'/api/hr/employees',{data:{employee_no:no,name:'授权核对'+no,
        role_code:'ADMIN',admin_grant:{features,circles:scope}}});
      assert(response.ok(),await response.text());
    }
    const page=await context.newPage(),errors=[];
    let reads=0,writes=0;
    page.setDefaultTimeout(10000);
    page.on('pageerror',e=>errors.push(e.message));
    page.on('request',r=>{
      if(r.url().includes('/api/admin/delegated-accounts'))r.method()==='GET'?reads++:writes++;
    });
    await page.goto(base);
    await page.locator('.tabs-desktop [data-tab="circleHrAccounts"]').click();
    await page.locator('[data-admin-list]').click();
    const rows=page.locator('.admin-row');
    await rows.nth(1).waitFor();
    await page.locator('[data-filter-range]').selectOption(String(circles[0].id));
    assert.equal(await rows.count(),2);
    await page.locator('[data-filter-range]').selectOption(String(circles[1].id));
    assert.equal(await rows.count(),1);
    await page.locator('[data-filter-range]').selectOption('');
    await page.locator('[data-filter-feature]').selectOption('report');
    assert.equal(await rows.count(),1);
    await rows.locator('summary').click();
    assert.match(await rows.innerText(),/HR月报制作及导出/);
    assert.match(await rows.innerText(),/全局/);
    assert.deepEqual([reads,writes],[1,0]);
    for(const width of [320,390,1280]){
      await page.setViewportSize({width,height:850});
      assert(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth+1),'overview '+width);
    }
    await page.locator('[data-filter-feature]').selectOption('');
    const target=rows.filter({hasText:'9311002'});
    await target.locator('[data-action="grant"]').click();
    const dialog=page.getByRole('dialog');
    await dialog.locator('[data-range]').selectOption('some');
    await dialog.locator('[data-circle]').first().check();
    assert.match(await dialog.locator('[data-grant-changes]').innerText(),/移除 1 项.*HR月报制作及导出/);
    assert.match(await dialog.locator('[data-grant-changes]').innerText(),/原范围.*全部景点圈/);
    await page.setViewportSize({width:320,height:850});
    assert(await dialog.evaluate(el=>el.scrollWidth<=el.clientWidth+1),'grant modal overflow');
    await dialog.locator('[data-modal-cancel]').click();
    await dialog.waitFor({state:'detached'});
    assert.equal(writes,0);
    await target.locator('[data-action="grant"]').click();
    await dialog.locator('[data-code="create"]').check();
    assert.match(await dialog.locator('[data-grant-changes]').innerText(),/新增 1 项.*新建员工/);
    await dialog.locator('[type=submit]').click();
    await target.locator('summary').filter({hasText:'3 项'}).waitFor();
    assert.deepEqual([reads,writes],[2,1]);
    assert.deepEqual(errors,[]);
    console.log('PASS delegated admin: scoped and global filters, preview, cancel and save, 320/390/1280px');
  }finally{
    if(browser)await browser.close();
    if(server.exitCode===null&&server.signalCode===null)server.kill();
    await stopped;
  }
}
main().catch(e=>{console.error(e);process.exitCode=1;});

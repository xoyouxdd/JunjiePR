'use strict';
const assert=require('node:assert/strict');
const path=require('node:path');
const net=require('node:net');
const {spawn}=require('node:child_process');
const {chromium}=require('./support/browser-runtime.cjs');
const backend=path.resolve(__dirname,'..');
const sleep=ms=>new Promise(resolve=>setTimeout(resolve,ms));

async function run(){
  const socket=net.createServer();
  await new Promise(resolve=>socket.listen(0,'127.0.0.1',resolve));
  const port=socket.address().port;
  await new Promise(resolve=>socket.close(resolve));
  const base=`http://127.0.0.1:${port}`;
  const server=spawn(path.join(backend,'.venv/Scripts/python.exe'),[path.join(__dirname,'legacy_points_fixture.py'),String(port)],{cwd:backend,windowsHide:true});
  let log='',browser;
  server.stderr.on('data',data=>log+=data);
  server.stdout.on('data',data=>log+=data);
  try{
    let version;
    for(let i=0;i<120;i++){
      try{const response=await fetch(`${base}/health`);if(response.ok){version=(await response.json()).version;break;}}catch{}
      await sleep(250);
    }
    assert(version,log);
    browser=await chromium.launch({channel:'msedge',headless:true});
    const errors=[];
    async function signIn(employee_no,password){
      const context=await browser.newContext({viewport:{width:1280,height:950}});
      const response=await context.request.post(`${base}/api/login`,{data:{employee_no,password}});
      assert(response.ok(),await response.text());
      await context.request.post(`${base}/api/changelog/announcement/read`,{data:{version}});
      const page=await context.newPage();
      page.on('pageerror',error=>errors.push(error.message));
      await page.goto(base);
      return {page,context};
    }

    const admin=await signIn('HR01','HR123');
    const page=admin.page;
    await page.locator('.tabs-desktop [data-tab="activityPointsGrant"]').click();
    const form=page.locator('#activityPointsGrantForm');
    const search=form.getByRole('textbox',{name:'搜索员工'});
    await search.fill('测试CM甲');
    await form.getByRole('button',{name:/测试CM甲/}).click();
    await form.getByRole('button',{name:'重新选择'}).click();
    await search.fill('CMTEST01');
    await form.getByRole('button',{name:/测试CM甲/}).click();
    await form.getByLabel('补录点数').fill('18');
    await form.getByLabel('备注').fill('补录纸卡积点');
    for(const width of [320,390,1280]){
      await page.setViewportSize({width,height:950});
      assert(await form.isVisible());
      assert(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth),`Layout overflow at ${width}px`);
    }
    await form.getByRole('button',{name:'补录积点'}).click();
    await page.getByRole('dialog').getByRole('button',{name:'确认补录'}).click();
    await page.getByRole('status').filter({hasText:'已为 测试CM甲 · CMTEST01 补入 18 点。'}).waitFor();
    assert.equal(await form.getByLabel('补录点数').inputValue(),'');
    assert.equal(await form.getByLabel('备注').inputValue(),'');
    assert.equal(await search.inputValue(),'');
    await admin.context.close();

    const manager=await signIn('GSMTEST01','1234');
    await manager.page.locator('.tabs-desktop [data-tab="activityPoints"]').click();
    await manager.page.getByRole('heading',{name:'我的积点卡'}).waitFor();
    assert.equal(await manager.page.locator('[data-tab="activityPointsGrant"]').count(),0);
    assert.equal(await manager.page.getByText('补录与核对',{exact:true}).count(),0);
    await manager.context.close();

    const member=await signIn('CMTEST01','1234');
    const card=await (await member.context.request.get(`${base}/api/activity-points/me`)).json();
    assert.equal(card.earned,18);
    assert.equal(card.available,18);
    await member.context.close();
    assert.deepEqual(errors,[]);
    console.log('PASS: admin-only entry, employee search, grant, mobile layout, employee balance');
  }finally{
    if(browser)await browser.close();
    server.kill();
  }
}

run().catch(error=>{console.error(error);process.exitCode=1;});

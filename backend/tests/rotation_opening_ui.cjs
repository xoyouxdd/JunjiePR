'use strict';
// Real private API and independent manager/screen sessions; never connects to 8011.
const assert=require('node:assert/strict'),fs=require('node:fs'),path=require('node:path'),os=require('node:os'),net=require('node:net');
const {spawn}=require('node:child_process'),{chromium}=require('./support/browser-runtime.cjs');
const root=path.resolve(__dirname,'../..'),work=fs.mkdtempSync(path.join(os.tmpdir(),'rotation-cross-boards-'));
const sleep=ms=>new Promise(resolve=>setTimeout(resolve,ms));
const results={};let server,browser,log='';
async function ok(response){response=await response;assert(response.ok(),response.status()+': '+await response.text());return response.json();}
(async()=>{try{
  const socket=net.createServer();await new Promise(resolve=>socket.listen(0,'127.0.0.1',resolve));
  const port=socket.address().port;await new Promise(resolve=>socket.close(resolve));
  server=spawn(path.join(root,'backend/.venv/Scripts/python.exe'),[path.join(__dirname,'rotation_daily_fixture.py'),work,String(port)],
    {cwd:path.join(root,'backend'),windowsHide:true,env:{...process.env,PYTHONUTF8:'1',ROTATION_OP_FIXTURE:'1'}});
  server.stdout.on('data',data=>log+=data);server.stderr.on('data',data=>log+=data);
  const base='http://127.0.0.1:'+port;
  for(let i=0;;i++){try{if((await fetch(base+'/health')).ok)break;}catch{}assert(i<110&&server.exitCode===null,log);await sleep(300);}
  browser=await chromium.launch({channel:'msedge',headless:true});
  const a=await browser.newContext({viewport:{width:390,height:844}}),b=await browser.newContext({viewport:{width:1440,height:1000}});
  const s=await browser.newContext({viewport:{width:1920,height:1080}});
  for(const context of[a,b])await ok(context.request.post(base+'/api/login',{data:{employee_no:'GSMTEST01',password:'daily-fixture-2026'}}));
  await ok(s.request.post(base+'/api/login',{data:{employee_no:'6666666',password:'1243'}}));
  const pa=await a.newPage(),pb=await b.newPage(),ps=await s.newPage(),errors=[];
  for(const page of[pa,pb,ps])page.on('pageerror',error=>errors.push(error.message));
  const dailyUrl=base+'/api/rotation-board/daily/2026-10-06';

  for(const page of [pa,pb])page.setDefaultTimeout(6000);
  await pb.goto(base+'/rotation-board');
  await pb.locator('[data-tab=week]').click();
  await pb.locator('#wk-lock').click();
  await pb.locator('#wk-save').waitFor();
  const cell=pb.locator('[data-wcell]').filter({has:pb.locator('[data-duty=OP1]')});
  const pid=(await cell.getAttribute('data-wcell')).split('|')[0];
  await cell.click();
  await pb.locator('[data-week-op]').selectOption('OP2');
  await pb.locator('#wk-save').click();
  await pb.locator('#wk-lock').waitFor();
  assert.equal((await ok(b.request.get(dailyUrl))).draft.openingOp[pid],'OP2');
  await pa.goto(base+'/rotation-board');
  await pa.locator('[data-tab=draft]').click();
  await pa.locator('[data-daily-date]').selectOption('2026-10-06');
  const button=pa.locator('.rt-opening-list [data-op-pid="'+pid+'"]');
  await button.click();
  await pa.locator('select[name=duty]').selectOption('OP3');
  await pa.locator('[data-form] [type=submit]').click();
  await button.locator('[data-duty=OP3]').waitFor();
  const chip=pa.locator('[data-daily-pid="'+pid+'"]');
  assert.match(await chip.textContent(),/OP3/);
  await chip.click();
  await pa.locator('[data-daily-op]').click();
  await pa.locator('select[name=duty]').selectOption('');
  await pa.locator('[data-form] [type=submit]').click();
  await button.locator('[data-duty=""]').waitFor();
  assert.equal((await ok(a.request.get(dailyUrl))).draft.openingOp[pid],'');
  assert(await pa.locator('.rt-opening-list').evaluate(el=>el.scrollWidth<=el.clientWidth));
  assert.deepEqual(errors,[]);
  console.log('Weekly swap, mobile daily swap and draft cancellation passed');
}catch(error){console.error(log.slice(-5000));throw error;}
finally{await browser?.close();if(server){server.kill();await Promise.race([new Promise(resolve=>server.once('exit',resolve)),sleep(5000)]);}}
})().catch(error=>{console.error(error);process.exitCode=1;});

// Real local API and board scripts, synthetic accounts and roster only.
const assert=require('node:assert/strict'),path=require('node:path'),fs=require('node:fs'),net=require('node:net');
const {spawn}=require('node:child_process'),{chromium,webkit,firefox}=require('./support/browser-runtime.cjs');
const root=path.resolve(__dirname,'../..'),out=path.join(root,'.handover_review/rotation-post-holds-20261024');
fs.mkdirSync(out,{recursive:true});let server,browser,log='';
const sleep=ms=>new Promise(r=>setTimeout(r,ms));
(async()=>{try{
  const socket=net.createServer();await new Promise(r=>socket.listen(0,'127.0.0.1',r));const port=socket.address().port;await new Promise(r=>socket.close(r));
  server=spawn(path.join(root,'backend/.venv/Scripts/python.exe'),[path.join(__dirname,'rotation_formal_fixture.py'),String(port)],{cwd:path.join(root,'backend'),windowsHide:true});
  server.stdout.on('data',d=>log+=d);server.stderr.on('data',d=>log+=d);const base='http://127.0.0.1:'+port;
  for(let i=0;i<100;i++){try{if((await fetch(base+'/health')).ok)break;}catch{}if(server.exitCode!==null)throw new Error(log);await sleep(300);}
  for(const name of (process.env.ROTATION_HOLD_ENGINES||'edge,webkit,firefox').split(',')){
    browser=await({edge:chromium,webkit,firefox}[name]).launch({headless:true,...(name==='edge'?{channel:'msedge'}:{})});
    const context=await browser.newContext({viewport:{width:390,height:844}}),page=await context.newPage(),errors=[];page.on('pageerror',e=>errors.push(e.message));
    assert((await context.request.post(base+'/api/login',{data:{employee_no:'9710010',password:'formal-fixture-2026'}})).ok());
    await page.goto(base+'/rotation-board');
    const post=page.locator('[data-f-slot="A1#0"]');
    for(const note of ['', '合成测试定岗说明']){
      await post.locator('[data-f-person]').click();
      await page.getByRole('button',{name:'设置持续定岗'}).click();
      const form=page.locator('#rtModal form[data-form]');
      const reason=form.locator('input[name=reason]');
      assert.equal(await reason.inputValue(),'');
      if(note)await reason.fill(note);
      await form.getByRole('button',{name:'确认',exact:true}).click();
      await post.locator('.post-hold').waitFor();
      const readHold=async()=>{
        const res=await context.request.get(base+'/api/rotation-board/board');
        assert(res.ok());
        return (await res.json()).day.lines[0].posts[0].hold;
      };
      assert.equal((await readHold())?.reason,note||'现场持续定岗');
      const watcher=await browser.newContext({viewport:{width:390,height:844}}),cm=await watcher.newPage();
      assert((await watcher.request.post(base+'/api/login',{data:{employee_no:'9710000',password:'formal-fixture-2026'}})).ok());
      await cm.goto(base+'/rotation-board');await cm.locator('.rt-post .post-hold').waitFor();
      assert.equal(await cm.locator('[data-f-person]').count(),0);
      if(!note)for(const width of [320,390,430,768,1440]){
        await page.setViewportSize({width,height:900});assert(!await page.evaluate(()=>document.documentElement.scrollWidth>innerWidth+1));
        if(width===390||width===1440)await page.screenshot({path:path.join(out,name+'-'+width+'.png'),fullPage:true});
      }
      await post.locator('[data-f-person]').click();
      await page.getByRole('button',{name:'取消持续定岗'}).click();await page.locator('#rtModal [data-ok]').click();
      await post.locator('.post-hold').waitFor({state:'detached'});
      await cm.locator('.rt-post .post-hold').waitFor({state:'detached',timeout:15000});
      assert(!(await readHold()));
      assert.deepEqual(errors,[]);
      await watcher.close();
      console.log(name+': reason='+(note?'custom':'default')+', set/read-only sync/cancel PASS');
    }
    await context.close();await browser.close();browser=null;
    console.log(name+': TR set/cancel, CM read-only shared state, five widths, actual API passed');
  }
}finally{
  if(browser)await browser.close();
  if(server&&server.exitCode===null){await new Promise(resolve=>{const kill=spawn('taskkill',['/PID',String(server.pid),'/T','/F'],{windowsHide:true});kill.on('exit',resolve);});}
}})().catch(error=>{console.error(error);process.exitCode=1;});

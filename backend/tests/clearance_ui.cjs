'use strict';
const assert=require('node:assert/strict');
const net=require('node:net');
const path=require('node:path');
const fs=require('node:fs');
const {spawn}=require('node:child_process');
const {chromium}=require('./support/browser-runtime.cjs');
const backend=path.resolve(__dirname,'..');
const pause=ms=>new Promise(r=>setTimeout(r,ms));

async function run(){
  const socket=net.createServer();await new Promise(r=>socket.listen(0,'127.0.0.1',r));
  const port=socket.address().port;await new Promise(r=>socket.close(r));
  const base='http://127.0.0.1:'+port;
  const server=spawn(path.join(backend,'.venv/Scripts/python.exe'),[path.join(__dirname,'activities_fixture.py'),String(port)],{cwd:backend,windowsHide:true});
  let log='',browser;server.stdout.on('data',d=>log+=d);server.stderr.on('data',d=>log+=d);
  const output=path.resolve(backend,'../output/clearance-ui');fs.mkdirSync(output,{recursive:true});
  try{
    let health;for(let i=0;i<120;i++){try{const r=await fetch(base+'/health');if(r.ok){health=await r.json();break;}}catch{}await pause(250);}assert(health,log);
    browser=await chromium.launch({channel:'msedge',headless:true});
    const errors=[];
    async function session(no){
      const context=await browser.newContext({viewport:{width:1280,height:1000},hasTouch:no==='CMTEST02'});
      // LAN HTTP browsers may expose crypto without secure-context randomUUID.
      await context.addInitScript(()=>Object.defineProperty(Crypto.prototype,'randomUUID',{value:undefined,configurable:true}));
      const r=await context.request.post(base+'/api/login',{data:{employee_no:no,password:'1234'}});assert(r.ok(),await r.text());
      await context.request.post(base+'/api/changelog/announcement/read',{data:{version:health.version}});
      const page=await context.newPage();page.on('pageerror',e=>errors.push(e.message));
      page.setDefaultTimeout(6500);page.on("response",res=>{if(res.status()>=400&&res.url().includes("/api/activities"))console.error(res.status(),res.url());});const announcement=page.waitForResponse(base+'/api/changelog/announcement');
      await page.goto(base+'/');
      await (await announcement).finished();
      await page.locator('[data-tab="activities"]:visible').first().click();
      await page.locator('#activitiesPage h2').waitFor();return {page,context};
    }

    const gsm=await session('GSMTEST01'),g=gsm.page;
    const view=async(p,width)=>p.setViewportSize({width,height:930});
    const checkWidth=async(p,selector)=>{
      const bad=await p.locator(selector).evaluate(el=>[el,...el.querySelectorAll('input,button,section,article,div')].filter(n=>n.clientWidth&&n.scrollWidth>n.clientWidth+4&&n.tagName!=='INPUT').map(n=>[n.className,n.clientWidth,n.scrollWidth]));
      assert.deepEqual(bad,[]);
    };
    const shot=async(p,name)=>p.screenshot({path:path.join(output,name+'.png')});
    const submit=async p=>{
      const d=p.getByRole('dialog');
      await d.locator('button[type=submit]').click();
      await d.waitFor({state:'hidden'});
    };
    try{
      await view(g,390);await g.locator('[data-filter=manage]').click();await g.locator('[data-create=clearance]').click();
      const form=g.locator('[data-clearance-editor]');
      await form.locator('[name=location]').fill('南侧领取台');
      await form.locator('[name=title]').fill('疯狂动物城三周年狂欢 · 积点竞拍');
      const at=ms=>new Date(Date.now()+28800000+ms).toISOString().slice(0,16);
      await form.locator('[name=end0]').fill(at(120000));
      await form.locator('[name=end1]').fill(at(240000));
      await form.locator('[name=prize_name]').fill('保温杯');
      await form.locator('[name=zone]').selectOption('1');
      await form.locator('[name=qty]').fill('139');
      await form.locator('[data-photo-file=album]').setInputFiles(path.join(backend,'app/static/images/activity-clearance.jpg'));
      await form.locator('.prize-photo-result img').waitFor();
      await form.locator('[data-add-group]').click();
      const group=form.locator('.cs-group').last();
      await group.locator('[name=prize_name]').fill('星星钥匙扣');
      await group.locator('[name=zone]').selectOption('3');
      await checkWidth(g,'[data-clearance-editor]');await shot(g,'editor');
      await submit(g);
      const card=g.locator('.cs-event');await card.locator(':scope > summary').click();
      await card.locator('[data-action=publish]').click();await submit(g);
      await card.locator('[data-cs=helpers]').waitFor();
      const eid=await card.getAttribute('data-event');
      const read=async()=>gsm.context.request.get(base+'/api/activities/'+eid).then(r=>r.json());
      const draft=await read();assert.equal(draft.lots.length,140);
      await view(g,1280);await checkWidth(g,'.cs-event');await shot(g,'management');
      assert.equal(await card.locator('progress').count(),2);
      await card.locator('[data-cs=unbid]').click();
      assert.equal(await card.locator('[data-cs="filter:5"]').getAttribute('aria-pressed'),'true');
      await card.locator('[data-cs="filter:5"]').click();
      const rival=await session('CMTEST02');
      const compete=async amount=>{
        const r=await rival.context.request.post(base+'/api/activities/lots/'+draft.lots[0].id+'/bid',{
          data:{amount,accepted_default_terms:true,request_key:'test-rival-'+amount}
        });
        assert(r.ok(),await r.text());
      };
      const cm=await session('CMTEST01'),p=cm.page;
      try{
        await view(p,390);await p.locator('.cs-event > summary').click();
        await p.locator('.cs-product').first().waitFor();await checkWidth(p,'.cs-event');await shot(p,'employee');
        const clockSelector='.cs-product [data-clock]';
        const clock=p.locator(clockSelector).first();
        const deadline=await clock.getAttribute('data-clock');
        const before=await clock.textContent();
        assert.match(before,/^剩余 \d\d:\d\d$/);
        // The first page tick can occur less than a second after the card mounts.
        await p.waitForFunction(({selector,before})=>{
          const text=document.querySelector(selector)?.textContent;
          return /^剩余 \d\d:\d\d$/.test(text)&&text<before;
        },{selector:clockSelector,before},{timeout:3000});
        const after=await clock.textContent();
        assert.equal(await clock.getAttribute('data-clock'),deadline);
        assert.match(after,/^剩余 \d\d:\d\d$/);
        assert.notEqual(after,before);
        assert(after<before,'The displayed minutes and seconds must count down');
        await p.locator('.cs-shelf').scrollIntoViewIfNeeded();await shot(p,'shelf');
        await p.locator('[data-cs="expand:1"]').click();await p.locator('[data-cs="next:1"]').click();
        await p.getByText('11号 · 暂无出价',{exact:true}).waitFor();
        await checkWidth(p,'.cs-event');await p.locator('[data-cs="expand:1"]').click();
        await view(p,320);await checkWidth(p,'.cs-event');await view(p,390);
        const bid=async(lot,first)=>{
          await p.locator('[data-cs="bid:'+lot.id+'"]').first().click();
          if(first){await p.locator('[name=accepted]').check();await p.locator('[data-cs="quick:5"]').click();}
          else assert.equal(await p.locator('[name=accepted]').count(),0);
          await submit(p);
        };
        await p.route('**/api/activities/lots/*/bid',async route=>{await pause(450);await route.continue();},{times:1});
        await p.locator('[data-cs="bid:'+draft.lots[0].id+'"]').first().click();
        await p.locator('[name=accepted]').check();await p.locator('[data-cs="quick:5"]').click();
        await p.getByRole('dialog').locator('[type=submit]').click();
        assert(await p.getByRole('button',{name:'正在出价…'}).isDisabled());
        await p.getByRole('dialog').waitFor({state:'hidden'});
        await p.getByText('领先 01号',{exact:true}).waitFor();
        await p.locator('[data-cs="bid:'+draft.lots[0].id+'"]').first().click();
        await compete(16);
        await p.getByRole('dialog').locator('[type=submit]').click();
        await p.locator('[data-reprice]').getByText(/有人抢先出价/).waitFor();
        assert.equal(await p.locator('[name=amount]').inputValue(),'17');
        await submit(p);
        await p.getByText('领先 01号',{exact:true}).waitFor();
        await compete(18);
        await p.locator('.cs-notice').getByText(/已解锁 17 积点/).waitFor();
        assert.equal(await p.locator('.cs-badge').innerText(),'1');
        await p.locator('.cs-notice').scrollIntoViewIfNeeded();await shot(p,'outbid');
        await p.locator('[data-cs=closest]').click();
        assert.equal(await p.locator('.cs-product .cs-price b').first().innerText(),'19');
        await p.locator('[data-cs="bid:'+draft.lots[0].id+'"]').first().click();
        await submit(p);
        await p.locator('[data-cs="filter:0"]').click();
        await p.getByText('领先 01号',{exact:true}).waitFor();
        assert.equal(await p.locator('.cs-notice').count(),0);
        await card.locator('[data-cs=unbid]').getByText(/139 件/).waitFor();
        await card.locator('.cs-summary').scrollIntoViewIfNeeded();await shot(g,'progress');
        await bid(draft.lots[139],false);
        await p.getByText('领先 01号',{exact:true}).nth(1).waitFor();
        for(const i of [0,139])await gsm.context.request.post(base+'/__fixture/end/'+draft.lots[i].id);
        await g.locator('[data-refresh]').click();await card.getByText(/成交 2 件/).waitFor();
        await card.locator('[data-cs=pickup]').click();await card.locator('.cs-search input').fill('CMTEST01');
        assert.equal(await card.locator('[data-pick]:checked').count(),2);
        await shot(g,'issue');await card.locator('[data-cs^="issue:"]').click();await submit(g);
        await p.locator('[data-refresh]').click();
        await p.locator('[data-cs=pickup]').click();
        await p.locator('[data-cs=sign]').waitFor();await p.locator('[data-cs=sign]').scrollIntoViewIfNeeded();await shot(p,'pickup');
        await p.locator('[data-cs=sign]').click();
        const pad=p.locator('.receipt-signature-pad');await pad.scrollIntoViewIfNeeded();
        const box=await pad.boundingBox();
        await p.mouse.move(box.x+14,box.y+30);await p.mouse.down();
        for(const [x,y] of [[.3,.6],[.6,.3],[.7,.7],[.9,.5]])await p.mouse.move(box.x+x*box.width,box.y+y*box.height,{steps:8});
        await p.mouse.up();await p.locator('[name=accepted]').check();await submit(p);
        await p.locator('[data-action=view_receipt]').first().waitFor();
        await card.locator('[data-cs=helpers]').click();await g.locator('[name=lookup]').fill('CMTEST01');
        await g.locator('[data-find]').click();await g.locator('[data-helper]').click();await submit(g);
        await card.getByText('协办人管理（1）').waitFor();
        await card.getByText('已完成 1 人',{exact:true}).waitFor();
        assert.equal(await card.locator('.cs-person').count(),0);
        await card.locator('[data-cs="claims:done"]').click();
        assert.equal(await card.locator('.cs-person').count(),1);
        assert.deepEqual(errors,[]);console.log('Clearance UI passed: 140 units, photo, consent, issue, group sign, helper, 320/390/1280.');
      }catch(e){await shot(p,'error-employee');throw e;}
    }catch(e){await shot(g,'error-admin');console.error(errors,log.slice(-1000));throw e;}
  }finally{if(browser)await browser.close();server.kill();}
}
run().catch(e=>{console.error(e);process.exitCode=1;});

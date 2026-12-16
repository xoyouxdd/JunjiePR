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
  const output=path.resolve(backend,'../output/activities-ui');fs.mkdirSync(output,{recursive:true});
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
      const announcement=page.waitForResponse(base+'/api/changelog/announcement');
      await page.goto(base+'/');
      await (await announcement).finished();
      await page.locator('[data-tab="activities"]:visible').first().click();
      await page.locator('#activitiesPage h2').waitFor();return {page,context};
    }
    const gsm=await session('GSMTEST01');
    async function create(kind,title){
      await gsm.page.setViewportSize({width:390,height:950});
      if(await gsm.page.locator('[data-filter="manage"]').getAttribute('aria-pressed')!=='true')await gsm.page.locator('[data-filter="manage"]').click();
      await gsm.page.getByRole('button',{name:'创建活动',exact:true}).click();
      const modal=gsm.page.getByRole('dialog');await modal.locator('[name=title]').fill(title);
      await modal.locator('[name=kind]').selectOption(kind);
      await modal.locator('[name=description]').fill('参与必得，缺货可退回对应积点。');
      await modal.locator('[name=location]').fill('测试领取处，联系活动发起人');
      const lot=modal.locator('.activity-lot-editor').first();
      await lot.locator('[name=lot_name]').fill(kind==='draw'?'欢乐20点奖池':'精品礼盒竞拍');
      await lot.locator('[name=prize_name]').fill('纪念礼盒');
      const photoEditor=lot.locator('[data-prize-photo-editor]');
      assert.equal(await photoEditor.locator('[data-photo-file="camera"]').getAttribute('capture'),'environment');
      const photoBytes=Buffer.from(await gsm.page.evaluate(()=>{
        const canvas=document.createElement('canvas');canvas.width=2400;canvas.height=1800;const ctx=canvas.getContext('2d');
        for(const [index,color] of ['rgb(200,30,30)','rgb(30,180,70)','rgb(30,80,200)'].entries()){ctx.fillStyle=color;ctx.fillRect(index*800,0,800,1800);}
        return canvas.toDataURL('image/png').split(',')[1];
      }),'base64');
      // Capture and album use separate native pickers but the same editor pipeline.
      await photoEditor.locator(`[data-photo-file="${kind==='draw'?'camera':'album'}"]`).setInputFiles({name:'camera-original.png',mimeType:'image/png',buffer:photoBytes});
      await photoEditor.locator('[data-photo-edit-panel]').waitFor({state:'visible'});
      assert.equal(await photoEditor.locator('[data-photo-name]').textContent(),'纪念礼盒');
      const setRange=async(name,value)=>photoEditor.locator(`[data-photo-control="${name}"]`).evaluate((node,value)=>{node.value=String(value);node.dispatchEvent(new Event('input',{bubbles:true}));},value);
      const centerPixel=()=>photoEditor.locator('canvas').evaluate(canvas=>Array.from(canvas.getContext('2d').getImageData(Math.floor(canvas.width/2),Math.floor(canvas.height/2),1,1).data));
      if(kind==='draw'){
        await setRange('zoom',2);await setRange('x',0);let pixel=await centerPixel();assert(pixel[0]>pixel[2]+100,'left crop must show red area');
        await setRange('x',100);pixel=await centerPixel();assert(pixel[2]>pixel[0]+100,'right crop must show blue area');
        await photoEditor.locator('.prize-photo-adjust summary').click();await setRange('brightness',110);await setRange('saturation',80);
        assert((await centerPixel())[0]>pixel[0],'optional color/brightness adjustment changes pixels');
      }else{await photoEditor.locator('[data-photo-control="ratio"]').selectOption('1.3333333333');}
      assert(await gsm.page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth),'photo editor must fit phone');
      await photoEditor.locator('canvas').scrollIntoViewIfNeeded();
      await gsm.page.screenshot({path:path.join(output,`photo-editor-${kind}-390.png`)});
      await photoEditor.getByRole('button',{name:'确认照片并压缩'}).click();
      await photoEditor.locator('[data-photo-edit-panel]').waitFor({state:'hidden'});
      assert((await photoEditor.locator('[data-photo-size]').textContent()).includes('KB'));
      const confirmedUrl=await photoEditor.locator('.prize-photo-result img').getAttribute('src');
      await photoEditor.getByRole('button',{name:'重新裁剪'}).click();await setRange('x',0);
      await photoEditor.getByRole('button',{name:'取消裁剪'}).click();
      assert.equal(await photoEditor.locator('.prize-photo-result img').getAttribute('src'),confirmedUrl,'cancel preserves the confirmed photo');
      if(kind==='draw'){
        await lot.locator('[name=prize_quantity]').fill('2');await lot.locator('[name=per_person]').fill('2');
        await modal.getByRole('button',{name:'增加奖池 / 拍品'}).click();
        const second=modal.locator('.activity-lot-editor').nth(1);
        await second.locator('[name=lot_name]').fill('精品50点奖池');await second.locator('[name=price]').fill('50');
        await second.locator('[name=prize_name]').fill('高级礼品');
      }else{await lot.locator('[name=step]').fill('5');}
      await modal.getByRole('button',{name:'保存草稿',exact:true}).click();await modal.waitFor({state:'hidden'});
      const data=await gsm.context.request.get(base+'/api/activities').then(r=>r.json());const summary=data.items.find(e=>e.title===title);assert(summary);
      const event=await gsm.context.request.get(base+`/api/activities/${summary.id}`).then(r=>r.json());
      assert(event.lots[0].prizes[0].photo_url,'photo must bind to the saved prize');
      const savedPhoto=await gsm.context.request.get(base+event.lots[0].prizes[0].photo_url);
      assert(savedPhoto.ok());assert.equal(savedPhoto.headers()['content-type'],'image/jpeg');assert((await savedPhoto.body()).length<=500*1024);
      const card=gsm.page.locator(`details[data-event="${event.id}"]`);await card.locator(':scope > summary').click();
      await card.getByRole('button',{name:'核对并发布'}).click();
      await gsm.page.getByRole('dialog').getByRole('button',{name:'确认',exact:true}).click();
      await gsm.page.getByRole('dialog').waitFor({state:'hidden'});
      return event;
    }
    const draw=await create('draw','多奖池必得抽奖界面验证');
    const cm=await session('CMTEST01');
    let card=cm.page.locator(`details[data-event="${draw.id}"]`);await card.locator(':scope > summary').click();
    const pools=card.locator('.activity-lot');
    await pools.first().locator('.activity-prize-photo img').evaluate(image=>image.decode());
    assert.equal(await pools.first().locator('.activity-prize-photo img').getAttribute('alt'),'纪念礼盒');
    await pools.first().getByRole('button',{name:'查看纪念礼盒照片'}).click();
    await cm.page.getByRole('dialog').locator('.activity-photo-full').evaluate(image=>image.decode());
    await cm.page.getByRole('dialog').getByRole('button',{name:'关闭预览',exact:true}).click();
    assert.equal(await pools.count(),2);
    assert(await pools.nth(1).getByRole('button',{name:'可用积点不足，还差5点'}).isDisabled());
    assert((await pools.nth(1).textContent()).includes('高级礼品'));
    // Simulate a successful charge whose response is lost, then retry the same form.
    let lostResponse=false;
    await cm.page.route('**/api/activities/lots/*/join',async route=>{
      if(lostResponse){await route.continue();return;}
      lostResponse=true;
      const committed=await route.fetch();assert(committed.ok(),await committed.text());
      await route.abort('failed');
    });
    await pools.first().getByRole('button',{name:'消耗积点参与'}).click();
    await cm.page.getByRole('dialog').getByRole('button',{name:'确认消耗积点'}).click();
    await cm.page.getByText(/提交结果暂未确认/).last().waitFor();
    await cm.page.getByRole('dialog').getByRole('button',{name:'确认消耗积点'}).click();
    await cm.page.getByRole('dialog').waitFor({state:'hidden'});
    await cm.page.locator('.activity-wallet').getByText('25',{exact:false}).waitFor();
    await gsm.context.request.post(base+`/__fixture/end/${draw.lots[0].id}`);
    const pointCardPage=await cm.context.newPage();
    await pointCardPage.goto(base+'/');
    await pointCardPage.locator('.tabs-desktop [data-tab="activityPoints"]').click();
    const pointCard=pointCardPage.locator('#personalActivityPoints .activity-points-card');
    await pointCard.getByText('已支出 20 点 · 奖品待领取',{exact:true}).waitFor();
    assert.equal(await pointCard.locator('.points-amount strong').textContent(),'45');
    for(const width of [320,390,1280]){
      await pointCardPage.setViewportSize({width,height:1000});
      assert(await pointCardPage.evaluate(()=>document.documentElement.scrollWidth<=innerWidth),`point card overflow ${width}`);
      await pointCard.screenshot({path:path.join(output,`points-pending-${width}.png`)});
    }
    await pointCard.getByRole('button',{name:/查看领取/}).click();
    const direct=pointCardPage.locator(`details[data-event="${draw.id}"][open]`);
    await direct.getByText('我的号码与奖品').waitFor();
    assert.equal(await pointCardPage.locator('details[data-event]').count(),1);
    for(const width of [390,1280]){
      await pointCardPage.setViewportSize({width,height:1400});
      assert(await pointCardPage.evaluate(()=>document.documentElement.scrollWidth<=innerWidth));
      await direct.screenshot({path:path.join(output,`redemption-direct-${width}.png`)});
    }
    await pointCardPage.getByRole('button',{name:/返回积点卡/}).click();
    await pointCard.getByRole('button',{name:/去活动中心/}).click();
    await pointCardPage.locator('[data-filter=all][aria-pressed=true]').waitFor();
    await pointCardPage.getByRole('button',{name:/返回积点卡/}).click();
    await pointCard.getByRole('button',{name:/去活动中心/}).waitFor();
    await pointCardPage.close();
    await gsm.page.getByRole('button',{name:'刷新',exact:true}).click();
    const gmCard=gsm.page.locator(`details[data-event="${draw.id}"]`);
    if(!await gmCard.evaluate(n=>n.open))await gmCard.locator(':scope > summary').click();
    await gmCard.getByRole('button',{name:'缺货退款'}).click();
    const refund=gsm.page.getByRole('dialog');await refund.locator('[name=reason]').fill('现场清点少一份奖品');
    await refund.getByRole('button',{name:'确认',exact:true}).click();await refund.waitFor({state:'hidden'});
    await gmCard.locator('[data-record-state="refunded"]').click();
    await gmCard.locator('.activity-record-list').getByText('已退款',{exact:false}).waitFor();
    await cm.page.getByRole('button',{name:'刷新',exact:true}).click();
    await cm.page.locator('.activity-wallet').getByText('45',{exact:false}).waitFor();
    const auction=await create('auction','积点拍卖界面验证');
    await cm.page.getByRole('button',{name:'刷新',exact:true}).click();
    const ac=cm.page.locator(`details[data-event="${auction.id}"]`);await ac.locator(':scope > summary').click();
    await ac.getByRole('button',{name:'我要出价'}).click();
    await cm.page.getByRole('dialog').getByRole('button',{name:'确认出价并冻结'}).click();await cm.page.getByRole('dialog').waitFor({state:'hidden'});
    await cm.page.locator('.activity-wallet .activity-frozen').filter({hasText:/^冻结 20 点/}).waitFor();
    assert((await cm.page.locator('.activity-wallet').textContent()).includes('冻结 20'));
    const cm2=await session('CMTEST02');const ac2=cm2.page.locator(`details[data-event="${auction.id}"]`);await ac2.locator(':scope > summary').click();
    await ac2.getByRole('button',{name:'我要出价'}).click();await cm2.page.getByRole('dialog').locator('[name=amount]').fill('30');
    await cm2.page.getByRole('dialog').getByRole('button',{name:'确认出价并冻结'}).click();await cm2.page.getByRole('dialog').waitFor({state:'hidden'});
    await cm.page.getByRole('button',{name:'刷新',exact:true}).click();
    await cm.page.locator('.activity-frozen').waitFor({state:'hidden'});
    await gsm.context.request.post(base+`/__fixture/end/${auction.lots[0].id}`);
    await gsm.page.getByRole('button',{name:'刷新',exact:true}).click();
    const ga=gsm.page.locator(`details[data-event="${auction.id}"]`);
    if(!await ga.evaluate(n=>n.open))await ga.locator(':scope > summary').click();
    await ga.getByRole('button',{name:'已发放，等待本人签收'}).click();
    await gsm.page.getByRole('dialog').getByRole('button',{name:'确认',exact:true}).click();await gsm.page.getByRole('dialog').waitFor({state:'hidden'});
    await cm2.page.setViewportSize({width:390,height:1000});
    await cm2.page.getByRole('button',{name:'刷新',exact:true}).click();
    await ac2.getByRole('button',{name:'本人签字确认领取'}).click();
    const signing=cm2.page.getByRole('dialog');
    await signing.locator('[name=accepted]').check();
    await signing.getByRole('button',{name:'提交签收并归档'}).click();
    await cm2.page.getByText('请手写签名后提交',{exact:true}).waitFor();
    const pad=signing.locator('canvas');await pad.scrollIntoViewIfNeeded();
    let box=await pad.boundingBox();
    const touch=await cm2.context.newCDPSession(cm2.page);
    await touch.send('Input.dispatchTouchEvent',{type:'touchStart',touchPoints:[{x:box.x+35,y:box.y+box.height*.6}]});
    for(let i=0;i<20;i++)await touch.send('Input.dispatchTouchEvent',{type:'touchMove',touchPoints:[{x:box.x+35+i*(box.width-70)/20,y:box.y+box.height*(.5+.25*Math.sin(i*.8))}]});
    await touch.send('Input.dispatchTouchEvent',{type:'touchEnd',touchPoints:[]});await touch.detach();
    assert(await cm2.page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth),'signature modal overflow');
    await cm2.page.screenshot({path:path.join(output,'signature-390.png'),animations:'disabled'});
    await signing.getByRole('button',{name:'提交签收并归档'}).click();await signing.waitFor({state:'hidden'});
    await ac2.getByRole('button',{name:'查看本人签收档案'}).waitFor();
    await ac2.getByRole('button',{name:'查看本人签收档案'}).click();
    await cm2.page.getByRole('dialog').locator('.receipt-signature-image').evaluate(image=>image.decode());
    await cm2.page.screenshot({path:path.join(output,'signature-archive-390.png'),animations:'disabled'});
    await cm2.page.getByRole('dialog').getByRole('button',{name:'关闭档案'}).click();
    await gsm.page.getByRole('button',{name:'刷新',exact:true}).click();
    await ga.locator('[data-record-state="signed"]').click();
    await ga.locator('.activity-record-list').getByText('已签收',{exact:false}).waitFor();
    // Actual downloads, including on the narrow GSM layout, must produce XLSX files.
    await gsm.page.setViewportSize({width:390,height:950});
    for(const [name,eventCard] of [['auction',ga],['draw',gmCard]]){
      if(!await eventCard.evaluate(node=>node.open))await eventCard.locator(':scope > summary').click();
      await eventCard.getByRole('link',{name:'导出核销Excel',exact:true}).waitFor();
      const [download]=await Promise.all([
        gsm.page.waitForEvent('download'),
        eventCard.getByRole('link',{name:'导出核销Excel',exact:true}).click(),
      ]);
      assert(download.suggestedFilename().endsWith('.xlsx'));
      const target=path.join(output,`receipt-${name}.xlsx`);
      await download.saveAs(target);assert.equal(await download.failure(),null);
      assert.equal(fs.readFileSync(target).subarray(0,2).toString(),'PK');
    }
    assert.equal(await cm.page.locator('[data-activity-export]').count(),0,'participants cannot export the full recipient list');
    await cm.page.getByRole('button',{name:'刷新',exact:true}).click();
    await cm.page.locator(`details[data-event="${auction.id}"]`).getByRole('button',{name:'已开奖 / 成交',exact:true}).waitFor();
    for(const width of [320,390,1280]){
      for(const [name,session] of [['employee',cm],['manager',gsm]]){
        await session.page.setViewportSize({width,height:1100});
        assert(await session.page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth),`${name} overflow ${width}`);
        await session.page.locator('#activitiesPage').screenshot({path:path.join(output,`${name}-${width}.png`)});
      }
    }
    // The creation dialog must also fit a narrow phone.
    await gsm.page.setViewportSize({width:320,height:900});await gsm.page.locator('[data-filter="manage"]').click();await gsm.page.getByRole('button',{name:'创建活动',exact:true}).click();
    await gsm.page.getByRole('dialog').locator('[name=kind]').selectOption('auction');
    assert(await gsm.page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth),'creation modal overflow');
    await gsm.page.getByRole('dialog').screenshot({path:path.join(output,'create-320.png')});
    await gsm.page.getByRole('dialog').getByRole('button',{name:'取消',exact:true}).click();
    assert((await cm.context.request.post(base+'/__fixture/pending-redemptions')).ok());
    const pendingPage=await cm.context.newPage({viewport:{width:1280,height:1200}});
    await pendingPage.goto(base+'/');
    await pendingPage.locator('.tabs-desktop [data-tab="activityPoints"]').click();
    const multiCard=pendingPage.locator('#personalActivityPoints .activity-points-card');
    await multiCard.getByRole('button',{name:/3 笔活动待完成.*查看待处理/}).waitFor();
    const pendingList=pendingPage.locator('.activity-pending');
    for(const width of [320,390,1280]){
      await pendingPage.setViewportSize({width,height:1200});
      await multiCard.screenshot({path:path.join(output,`redemption-multiple-${width}.png`)});
      await multiCard.getByRole('button',{name:/查看待处理/}).click();
      await pendingList.getByRole('heading',{name:'我的待处理活动'}).waitFor();
      const statuses=await pendingList.locator('li small').allTextContents();
      assert.deepEqual(statuses,['待签收 · 已支出 12 点','待领取 · 已支出 8 点','待开奖 · 已支出 5 点']);
      assert(await pendingPage.evaluate(()=>document.documentElement.scrollWidth<=innerWidth),`pending list overflow ${width}`);
      await pendingList.screenshot({path:path.join(output,`redemption-list-${width}.png`)});
      await pendingList.getByRole('button',{name:/查看签收/}).click();
      await pendingPage.locator('details[data-event][open]').getByRole('button',{name:'本人签字确认领取'}).waitFor();
      await pendingPage.getByRole('button',{name:/返回待处理活动/}).click();
      await pendingList.getByRole('button',{name:/返回积点卡/}).click();
      await multiCard.getByRole('button',{name:/查看待处理/}).waitFor();
    }
    const otherPending=await cm2.context.request.get(base+'/api/activities/pending-redemptions').then(res=>res.json());
    assert.equal(otherPending.total,0);
    await pendingPage.close();
    // Complete the flow with real join, settlement, issue, signature and refund endpoints.
    async function postJson(context, route, body={}){
      const response=await context.request.post(base+route,{data:{request_key:require('node:crypto').randomUUID(),...body}});
      assert(response.ok(),await response.text());
      return response.json();
    }
    async function prepareAward(title, cost, issue){
      const current=Date.now();
      const stamp=offset=>new Date(current+offset+8*3600000).toISOString().slice(0,19);
      const event=await postJson(gsm.context,'/api/activities',{
        title,kind:'draw',description:'领取测试纪念礼盒',location:'员工服务台',
        starts_at:stamp(-3600000),ends_at:stamp(3600000),claim_until:stamp(86400000),
        lots:[{name:'纪念礼盒',price:cost,per_person:1,prizes:[{name:'纪念礼盒',quantity:1}]}]
      });
      await postJson(gsm.context,`/api/activities/${event.id}/publish`);
      const detail=await gsm.context.request.get(base+`/api/activities/${event.id}`).then(response=>response.json());
      const lotId=detail.lots[0].id;
      const joined=await postJson(cm2.context,`/api/activities/lots/${lotId}/join`,{count:1});
      await postJson(gsm.context,`/__fixture/end/${lotId}`);
      const awardId=joined.numbers[0];
      if(issue)await postJson(gsm.context,`/api/activities/awards/${awardId}/fulfill`,{action:'issue',reason:'已交付测试奖品'});
      return {eventId:event.id,awardId};
    }
    const lifecycle=await cm2.context.newPage({viewport:{width:1280,height:1100}});
    lifecycle.on('pageerror',error=>errors.push(error.message));
    await lifecycle.goto(base+'/');
    await lifecycle.locator('.tabs-desktop [data-tab="activityPoints"]').click();
    const lifecycleCard=lifecycle.locator('#personalActivityPoints .activity-points-card');
    await lifecycleCard.getByRole('heading',{name:'我的积点卡'}).waitFor();
    for(const width of [390,1280]){
      const pickup=await prepareAward('秋日伙伴活动 · 待领取',8,false);
      const signature=await prepareAward('周末礼盒活动 · 待签收',12,true);
      await lifecycle.setViewportSize({width,height:1100});
      // Reopen the card after creating test awards. All later transitions use the page's back buttons.
      await lifecycle.reload();
      if(width<768)await lifecycle.locator('[data-open-more]').click();
      await lifecycle.locator('[data-tab="activityPoints"]:visible').first().click();
      await lifecycleCard.getByRole('button',{name:/2 笔活动待完成.*已支出 20 点/}).click();
      const pending=lifecycle.locator('.activity-pending');
      await pending.getByRole('button',{name:/查看签收/}).click();
      const issued=lifecycle.locator(`details[data-event="${signature.eventId}"][open]`);
      await issued.getByRole('button',{name:'本人签字确认领取'}).click();
      const dialog=lifecycle.getByRole('dialog');
      await dialog.locator('[name=accepted]').check();
      const canvas=dialog.locator('canvas');
      await canvas.scrollIntoViewIfNeeded();
      const box=await canvas.boundingBox();
      if(width<768){
        const touch=await cm2.context.newCDPSession(lifecycle);
        const point=(x,y)=>({x:box.x+box.width*x,y:box.y+box.height*y});
        await touch.send('Input.dispatchTouchEvent',{type:'touchStart',touchPoints:[point(.16,.65)]});
        for(let i=1;i<=12;i++)await touch.send('Input.dispatchTouchEvent',{
          type:'touchMove',touchPoints:[point(.16+i*.05,.5+.18*Math.sin(i*.6))]
        });
        await touch.send('Input.dispatchTouchEvent',{type:'touchEnd',touchPoints:[]});
        await touch.detach();
      }else{
        await lifecycle.mouse.move(box.x+box.width*.16,box.y+box.height*.65);
        await lifecycle.mouse.down();
        for(let i=1;i<=12;i++)await lifecycle.mouse.move(box.x+box.width*(.16+i*.05),box.y+box.height*(.5+.18*Math.sin(i*.6)));
        await lifecycle.mouse.up();
      }
      await dialog.getByRole('button',{name:'提交签收并归档'}).click();
      await issued.getByRole('button',{name:'查看本人签收档案'}).waitFor();
      await lifecycle.getByRole('button',{name:/返回待处理活动/}).click();
      await pending.getByRole('button',{name:/查看领取/}).waitFor();
      assert.equal(await pending.locator('.activity-pending-row').count(),1);
      await pending.getByRole('button',{name:/返回积点卡/}).click();
      const remaining=lifecycleCard.getByRole('button',{name:/秋日伙伴活动.*已支出 8 点.*查看领取/});
      await remaining.waitFor();
      assert.equal(await lifecycleCard.locator('.points-amount strong').textContent(),'100');
      await lifecycleCard.screenshot({path:path.join(output,`redemption-after-sign-${width}.png`)});
      await remaining.click();
      await lifecycle.locator(`details[data-event="${pickup.eventId}"][open]`).getByText('我的号码与奖品').waitFor();
      assert.equal(await lifecycle.locator('details[data-event]').count(),1);
      await postJson(gsm.context,`/api/activities/awards/${pickup.awardId}/fulfill`,{action:'refund',reason:'测试缺货退回'});
      await lifecycle.getByRole('button',{name:/返回积点卡/}).click();
      await lifecycleCard.getByRole('heading',{name:'我的积点卡'}).waitFor();
      assert.equal(await lifecycleCard.locator('.points-redemption').count(),0);
      assert.equal(await lifecycleCard.locator('.points-amount strong').textContent(),'100');
      assert(await lifecycle.evaluate(()=>document.documentElement.scrollWidth<=innerWidth));
      await lifecycleCard.screenshot({path:path.join(output,`redemption-after-refund-${width}.png`)});
    }
    await lifecycle.close();
    await gsm.page.locator('[data-filter="manage"]').click();
    await gsm.page.getByRole('button',{name:'使用一番赏模板'}).click();
    const templateDialog=gsm.page.getByRole('dialog');
    assert.equal(await templateDialog.locator('[name=title]').inputValue(),'年末一番赏');
    assert.equal(await templateDialog.locator('[name=price]').inputValue(),'15');
    assert.equal(await templateDialog.locator('[name=per_person]').inputValue(),'1');
    assert.deepEqual(await templateDialog.locator('[name=prize_quantity]').evaluateAll(inputs=>inputs.map(input=>input.value)),['1','4','20','75']);
    const dates=await templateDialog.locator('[type=datetime-local]').evaluateAll(inputs=>inputs.map(input=>Date.parse(input.value)));
    assert.equal(dates[1]-dates[0],4*86400000);
    assert(await gsm.page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth));
    await templateDialog.locator('[name=location]').fill('员工服务台，联系活动发起人');
    const demoPrizes=['年末精选礼盒','随行保温杯','日用礼袋','年末纪念小礼'];
    for(const [index,name] of demoPrizes.entries())await templateDialog.locator('[name=prize_name]').nth(index).fill(name);
    const creatingA=templateDialog.locator('[data-ichiban-tier="A"]');
    await creatingA.getByRole('button',{name:'添加 A 档奖品'}).click();
    await creatingA.getByRole('button',{name:'移除此奖品'}).last().click();
    assert.equal(await creatingA.locator('[name=prize_name]').count(),1);
    const creatingB=templateDialog.locator('[data-ichiban-tier="B"]');
    await creatingB.getByRole('button',{name:'添加 B 档奖品'}).click();
    await creatingB.locator('[name=prize_name]').last().fill('帆布袋');
    await creatingB.locator('[name=prize_quantity]').last().fill('2');
    assert.equal(await templateDialog.locator('[data-pool-total]').textContent(),'奖池合计 102 份');
    await templateDialog.getByRole('button',{name:'保存草稿'}).click();
    await templateDialog.waitFor({state:'hidden'});
    const manageList=await gsm.context.request.get(base+'/api/activities?view=manage').then(r=>r.json());
    const ichiban=manageList.items.find(event=>event.template_key==='ichiban');
    assert(ichiban);
    const draft=gsm.page.locator(`details[data-event="${ichiban.id}"]`);
    await draft.locator(':scope > summary').click();
    await draft.getByRole('button',{name:'编辑草稿'}).click();
    const edit=gsm.page.getByRole('dialog',{name:'编辑草稿'});
    assert.equal(await edit.locator('[name=title]').inputValue(),'年末一番赏');
    assert.equal(await edit.locator('[name=prize_name]').first().inputValue(),demoPrizes[0]);
    assert.equal(await edit.locator('[name=price]').inputValue(),'15');
    const oldEnd=await edit.locator('[name=ends_at]').inputValue();
    const newEnd=new Date(Date.parse(oldEnd+'Z')+3600000).toISOString().slice(0,16);
    await edit.locator('[name=title]').fill('年末一番赏 · 草稿编辑验证');
    await edit.locator('[name=price]').fill('18');
    await edit.locator('[name=ends_at]').fill(newEnd);
    await edit.locator('[name=prize_name]').first().fill('精选礼盒升级款');
    await edit.locator('[name=prize_quantity]').first().fill('2');
    const editingB=edit.locator('[data-ichiban-tier="B"]');
    assert.deepEqual(await editingB.locator('[name=prize_name]').evaluateAll(inputs=>inputs.map(input=>input.value)),['日用礼袋','帆布袋']);
    await editingB.getByRole('button',{name:'移除此奖品'}).first().click();
    await editingB.getByRole('button',{name:'添加 B 档奖品'}).click();
    await editingB.locator('[name=prize_name]').last().fill('折叠伞');
    await editingB.locator('[name=prize_quantity]').last().fill('7');
    assert.equal(await editingB.locator('[data-tier-total]').textContent(),'2 种，共 9 份');
    assert.equal(await edit.locator('[data-pool-total]').textContent(),'奖池合计 90 份');
    assert(await gsm.page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth));
    await edit.getByRole('button',{name:'保存草稿'}).click();
    await edit.waitFor({state:'hidden'});
    await draft.getByText('年末一番赏 · 草稿编辑验证',{exact:true}).waitFor();
    await draft.getByRole('button',{name:'编辑草稿'}).click();
    assert.equal(await edit.locator('[name=price]').inputValue(),'18');
    assert.equal(await edit.locator('[name=prize_quantity]').first().inputValue(),'2');
    assert.equal(await edit.locator('[name=ends_at]').inputValue(),newEnd);
    assert.deepEqual(await editingB.locator('[name=prize_name]').evaluateAll(inputs=>inputs.map(input=>input.value)),['帆布袋','折叠伞']);
    await edit.getByRole('button',{name:'取消',exact:true}).click();
    await edit.waitFor({state:'hidden'});
    await draft.getByRole('button',{name:'核对并发布'}).click();
    await gsm.page.getByRole('dialog').getByRole('button',{name:'确认',exact:true}).click();
    await gsm.page.getByRole('dialog').waitFor({state:'hidden'});
    await draft.getByText('已发布',{exact:true}).waitFor();
    await draft.getByRole('button',{name:'编辑草稿'}).waitFor({state:'hidden'});

    const preview=await session('CMTEST02');
    const ichibanCard=preview.page.locator(`details[data-event="${ichiban.id}"]`);
    await ichibanCard.locator(':scope > summary').click();
    await ichibanCard.getByRole('button',{name:'报名抽奖'}).waitFor();
    assert.equal(await ichibanCard.locator('.activity-lot').count(),1);
    assert.deepEqual(await ichibanCard.locator('.activity-ichiban-tier').allTextContents(),['S 档','A 档','B 档','B 档','C 档']);
    assert.deepEqual(await ichibanCard.locator('.activity-ichiban-quantity').allTextContents(),['2 份','4 份','2 份','7 份','75 份']);
    await ichibanCard.getByText('精选礼盒升级款',{exact:true}).waitFor();
    const background=await ichibanCard.locator(':scope > summary').evaluate(node=>getComputedStyle(node).backgroundImage);
    assert(background.includes('activity-ichiban.webp'));
    assert((await preview.context.request.get(base+'/static/images/activity-ichiban.webp')).ok());
    for(const width of [1280,390,320]){
      await preview.page.setViewportSize({width,height:1240});
      assert(await preview.page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth));
      await ichibanCard.screenshot({path:path.join(output,`ichiban-multiple-prizes-${width}.png`)});
    }
    const wallet=preview.page.locator('.activity-wallet-total strong');
    const startingBalance=Number(await wallet.textContent());
    await ichibanCard.getByRole('button',{name:'报名抽奖'}).click();
    const registration=preview.page.getByRole('dialog');
    assert.equal(await registration.locator('[name=count]').count(),0);
    await registration.getByRole('button',{name:'确认消耗积点'}).click();
    await ichibanCard.getByRole('button',{name:'已达到参与上限'}).waitFor();
    assert.equal(Number(await wallet.textContent()),startingBalance-18);

    await gsm.page.getByRole('button',{name:'使用拍卖模板'}).click();
    const auctionEditor=gsm.page.getByRole('dialog');
    await auctionEditor.locator('[name=title]').fill('冬日积点拍卖');
    await auctionEditor.locator('[name=location]').fill('员工服务台');
    const auctionLots=auctionEditor.locator('.activity-lot-editor');
    async function configureAuctionLot(lot,name,price,step,title){
      await lot.locator('[name=prize_name]').fill(name);
      await lot.locator('[name=price]').fill(String(price));
      await lot.locator('[name=step]').fill(String(step));
      await lot.getByRole('checkbox',{name:'全选四类'}).uncheck();
      await lot.locator(`[name=lot_title][value="${title}"]`).check();
    }
    assert.equal(await auctionLots.first().locator('[name=lot_title]:checked').count(),4);
    await configureAuctionLot(auctionLots.first(),'户外折叠椅',10,2,'CM');
    await auctionEditor.getByRole('button',{name:'添加拍品'}).click();
    await configureAuctionLot(auctionLots.nth(1),'员工旅行杯',10,2,'CM');
    await auctionEditor.getByRole('button',{name:'添加拍品'}).click();
    await configureAuctionLot(auctionLots.nth(2),'LEAD 专场拍品',50,5,'LEAD');
    assert(await auctionLots.nth(2).locator('[name=lot_circle_mode]').isHidden());
    await auctionLots.nth(2).locator('[name=lot_title][value="TR"]').check();
    await auctionLots.nth(2).locator('[name=lot_circle_mode]').selectOption('selected');
    await auctionLots.nth(2).locator('[name=lot_circle_id]').first().check();
    await auctionEditor.getByRole('button',{name:'保存草稿'}).click();
    await auctionEditor.waitFor({state:'hidden'});
    const auctionSummary=await gsm.context.request.get(base+'/api/activities?view=manage').then(r=>r.json()).then(data=>data.items.find(row=>row.template_key==='auction'));
    assert(auctionSummary);
    const auctionDraft=gsm.page.locator(`details[data-event="${auctionSummary.id}"]`);
    await auctionDraft.locator(':scope > summary').click();
    await auctionDraft.getByRole('button',{name:'编辑草稿'}).click();
    assert.equal(await auctionLots.first().locator('[name=price]').inputValue(),'10');
    assert(await auctionLots.nth(2).locator('[name=lot_title][value="LEAD"]').isChecked());
    assert.equal(await auctionLots.nth(2).locator('[name=lot_circle_id]:checked').count(),1);
    await auctionLots.first().locator('[name=price]').fill('14');
    await auctionLots.nth(1).getByRole('button',{name:'移除此拍品'}).click();
    await auctionEditor.getByRole('button',{name:'添加拍品'}).click();
    await configureAuctionLot(auctionLots.last(),'双层保温杯',10,3,'CM');
    await auctionEditor.getByRole('button',{name:'保存草稿'}).click();
    await auctionEditor.waitFor({state:'hidden'});
    await auctionDraft.getByRole('heading',{name:'双层保温杯'}).waitFor();
    await auctionDraft.getByRole('button',{name:'核对并发布'}).click();
    await gsm.page.getByRole('dialog').getByRole('button',{name:'确认',exact:true}).click();
    await gsm.page.getByRole('dialog').waitFor({state:'hidden'});
    await auctionDraft.getByText('已发布',{exact:true}).waitFor();

    await preview.page.locator('[data-refresh]').click();
    const auctionCard=preview.page.locator(`details[data-event="${auctionSummary.id}"]`);
    await auctionCard.locator(':scope > summary').click();
    const chair=auctionCard.locator('.activity-auction-lot').filter({hasText:'户外折叠椅'});
    const cup=auctionCard.locator('.activity-auction-lot').filter({hasText:'双层保温杯'});
    await cup.getByRole('button',{name:'我要出价'}).waitFor();
    assert.equal(await auctionCard.locator('.activity-auction-lot').count(),2);
    assert.equal(await auctionCard.getByText('LEAD 专场拍品').count(),0);
    assert.equal(await auctionCard.getByText('员工旅行杯').count(),0);
    const art=await auctionCard.locator(':scope > summary').evaluate(node=>getComputedStyle(node).backgroundImage);
    assert(art.includes('activity-auction.webp'));
    assert((await preview.context.request.get(base+'/static/images/activity-auction.webp')).ok());
    for(const width of [1280,320,390]){
      await preview.page.setViewportSize({width,height:1240});
      assert(await preview.page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth));
      await auctionCard.screenshot({path:path.join(output,`auction-template-${width}.png`)});
    }

    const beforeBid=Number(await wallet.textContent());
    await chair.getByRole('button',{name:'我要出价'}).click();
    const bidDialog=preview.page.getByRole('dialog');
    await bidDialog.getByText('成交违约扣除 25%',{exact:true}).waitFor();
    await bidDialog.getByText('若按当前出价成交，违约将扣除 4 积点。').waitFor();
    assert(await bidDialog.getByRole('button',{name:'确认出价并冻结'}).isDisabled());
    await bidDialog.getByRole('checkbox',{name:'我已了解本拍品的成交和违约规则'}).check();
    // The previous dialog remains in the DOM during its exit animation.
    await bidDialog.getByRole('button',{name:'确认出价并冻结'}).click();
    await bidDialog.waitFor({state:'hidden'});
    await chair.getByText('你的出价领先').waitFor();
    await chair.getByRole('button',{name:'我要出价'}).click();
    await bidDialog.getByRole('heading',{name:'我要出价',exact:true}).waitFor();
    assert.equal(await bidDialog.locator('[name=accepted_default_terms]').count(),0);
    await bidDialog.getByRole('button',{name:'取消',exact:true}).click();
    await bidDialog.waitFor({state:'hidden'});
    await cup.getByRole('button',{name:'我要出价'}).click();
    await bidDialog.getByText('成交违约扣除 25%',{exact:true}).waitFor();
    await bidDialog.getByRole('button',{name:'取消',exact:true}).click();
    await bidDialog.waitFor({state:'hidden'});
    const chairId=Number(await chair.locator('[data-action=bid]').getAttribute('data-lot'));
    await postJson(gsm.context,`/__fixture/end/${chairId}`);
    await preview.page.locator('[data-refresh]').click();
    await chair.getByRole('button',{name:'放弃成交'}).click();
    await bidDialog.locator('[name=reason]').fill('测试放弃领取');
    await bidDialog.locator('[name=accepted_default]').check();
    await bidDialog.getByRole('button',{name:'确认放弃并处理积点'}).click();
    await chair.getByText('扣除 4 积点，退回 10 积点。').waitFor();
    assert.equal(Number(await wallet.textContent()),beforeBid-4);
    assert.deepEqual(errors,[]);
    console.log('Activities UI passed at 320/390/1280px, including sign → two pending become one → direct open → refund → no pending note on both phone and desktop.');
  }finally{if(browser)await browser.close();server.kill();}
}
run().catch(e=>{console.error(e);process.exitCode=1;});

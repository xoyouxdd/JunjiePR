'use strict';
const {resetAndPublish}=require('./support/rotation-daily-fixture.cjs');
const assert=require('node:assert/strict'),fs=require('node:fs'),os=require('node:os'),path=require('node:path'),net=require('node:net');
const {spawn}=require('node:child_process');const {chromium,webkit,firefox}=require('./support/browser-runtime.cjs');
const root=path.resolve(__dirname,'../..'),work=fs.mkdtempSync(path.join(os.tmpdir(),'rotation-post-edit-'));
const report=path.join(root,'.handover_review/rotation-post-edit');fs.mkdirSync(report,{recursive:true});
let server,browser,log='';const sleep=ms=>new Promise(r=>setTimeout(r,ms));
async function ok(response){assert(response.ok(),await response.text());return response.json();}
async function main(){try{
  const socket=net.createServer();await new Promise(r=>socket.listen(0,'127.0.0.1',r));const port=socket.address().port;await new Promise(r=>socket.close(r));
  server=spawn(path.join(root,'backend/.venv/Scripts/python.exe'),[path.join(__dirname,'rotation_daily_fixture.py'),work,String(port)],{cwd:path.join(root,'backend'),windowsHide:true,env:{...process.env,ROTATION_FORECAST_FIXTURE:'1',PYTHONUTF8:'1'}});
  server.stdout.on('data',d=>log+=d);server.stderr.on('data',d=>log+=d);const base='http://127.0.0.1:'+port;
  let ready=false;for(let i=0;i<120;i++){try{if((await fetch(base+'/health')).ok){ready=true;break;}}catch{}if(server.exitCode!==null)break;await sleep(250);}assert(ready,log);
  for(const engine of (process.env.ROTATION_POST_EDIT_ENGINES||'edge,webkit,firefox').split(',')){
    browser=await(engine==='webkit'?webkit:engine==='firefox'?firefox:chromium).launch(engine==='edge'?{channel:'msedge',headless:true}:{headless:true});
    const context=await browser.newContext({viewport:{width:1280,height:900}}),request=context.request;
    await ok(await request.post(base+'/api/login',{data:{employee_no:'GSMTEST01',password:'daily-fixture-2026'}}));
    await ok(await request.post(base+'/__fixture/rotation-clock',{data:{action:'set',date:'2026-10-04',time:'07:15'}}));
    await resetAndPublish(request,base,'2026-10-04',ok);
    const board=async()=>(await ok(await request.get(base+'/api/rotation-board/board'))).day;
    const page=await context.newPage(),errors=[];page.on('pageerror',e=>errors.push(e.message));let renameWrites=0;
    page.on('request',r=>{if(r.method()==='POST'&&r.postDataJSON()?.action==='rename_post')renameWrites++;});
    await page.goto(base+'/rotation-board');await page.locator('[data-f-post="A#0"]').waitFor();
    const original=(await board()).lines[0].posts[0],name='新入口<&>';
    await page.locator('[data-f-post="A#0"]').dblclick();await page.getByRole('textbox',{name:'岗位名称',exact:true}).fill(name);
    await page.getByRole('textbox',{name:'岗位名称',exact:true}).press('Enter');
    await page.waitForFunction(name=>RT.data.day.lines[0].posts[0].name===name&&!RT.editingPost,name);
    assert.equal(renameWrites,1);assert.equal(await page.locator('[data-f-post="A#0"]').innerText(),name);
    assert.equal((await board()).lines[0].posts[0].key,original.key);assert.equal((await board()).lines[0].posts[0].occ,original.occ);
    await page.locator('[data-f-post="A#0"]').dblclick();await page.getByRole('textbox',{name:'岗位名称',exact:true}).fill('取消的名字');await page.getByRole('textbox',{name:'岗位名称',exact:true}).press('Escape');
    assert.equal(renameWrites,1);assert.equal((await board()).lines[0].posts[0].name,name);
    await page.locator('[data-f-post="A#0"]').dblclick();await page.getByRole('textbox',{name:'岗位名称',exact:true}).press('Enter');assert.equal(renameWrites,1);
    await page.locator('[data-f-post="A#0"]').press('F2');await page.getByRole('textbox',{name:'岗位名称',exact:true}).press('Escape');
    const dropOnSlot=async(sourceSelector,slot)=>{
      await page.waitForFunction(()=>!RT.loading&&!RT.modalOpen&&!RT.editingPost&&!RT.dragging&&!RT.submitting);
      const snapshot=(await board()).forecastSnapshot;
      await page.evaluate(()=>RT.load());
      await page.waitForFunction(value=>!RT.loading&&RT.data.day.forecastSnapshot===value,snapshot);
      const target='[data-f-slot="'+slot+'"]';
      // WebKit may replace board nodes between Playwright's pointer events.
      // Dispatch on one render there, retaining native pointer coverage on Edge and Firefox.
      if(engine==='webkit'){
        await page.evaluate(({sourceSelector,targetSelector})=>{
          const element=document.querySelector(sourceSelector),destination=document.querySelector(targetSelector),dataTransfer=new DataTransfer();
          if(!element||!destination)throw new Error('Drag endpoints unavailable: '+sourceSelector+' → '+targetSelector);
          element.dispatchEvent(new DragEvent('dragstart',{bubbles:true,cancelable:true,dataTransfer}));
          destination.dispatchEvent(new DragEvent('dragover',{bubbles:true,cancelable:true,dataTransfer}));
          destination.dispatchEvent(new DragEvent('drop',{bubbles:true,cancelable:true,dataTransfer}));
          element.dispatchEvent(new DragEvent('dragend',{bubbles:true,dataTransfer}));
        },{sourceSelector,targetSelector:target});
        return;
      }
      await page.locator(sourceSelector).first().dragTo(page.locator(target));
    };
    // The post label and person drag must open different dialogs.
    const drag=async(source,target)=>{
      await dropOnSlot('[data-f-post="'+source+'"]',target);
      await page.getByRole('heading',{name:'选择岗位交换方式',exact:true}).waitFor();
      assert.equal(await page.locator('[name=place_mode]').count(),0);
      assert.equal(await page.locator('[name=swapMode] option').count(),2);
    };
    const save=async mode=>{await page.locator('[name=swapMode]').selectOption(mode);await page.getByRole('button',{name:'确定',exact:true}).click();await page.waitForFunction(()=>!RT.modalOpen);};
    let before=await board();await drag('A#0','A#1');
    for(const width of [390,1280]){await page.setViewportSize({width,height:900});assert(await page.getByRole('dialog').evaluate(el=>el.scrollWidth<=el.clientWidth+1));await page.screenshot({path:path.join(report,engine+'-'+width+'.png'),animations:'disabled'});}
    await save('posts');let after=await board();assert.equal(after.lines[0].posts[1].name,name);assert.equal(after.lines[0].posts[0].occ,before.lines[0].posts[0].occ);assert.equal(after.lines[0].posts[1].occ,before.lines[0].posts[1].occ);
    before=after;await drag('A#0','A#1');await save('with_people');after=await board();
    assert.equal(after.lines[0].posts[0].key,before.lines[0].posts[1].key);assert.equal(after.lines[0].posts[0].occ,before.lines[0].posts[1].occ);
    before=after;await drag('A#0','B#1');await save('with_people');after=await board();
    assert.equal(after.lines[0].posts[0].key,before.lines[1].posts[1].key);assert.equal(after.lines[0].posts[0].occ,before.lines[1].posts[1].occ);assert.equal(after.lines[1].posts[1].occ,before.lines[0].posts[0].occ);
    before=after;await drag('A#1','B#0');await save('posts');after=await board();
    assert.equal(after.lines[0].posts[1].key,before.lines[1].posts[0].key);assert.equal(after.lines[0].posts[1].occ,before.lines[0].posts[1].occ);assert.equal(after.lines[1].posts[0].occ,before.lines[1].posts[0].occ);
    // Dragging a person remains the separate push/person-swap operation.
    const pid=after.lines[0].posts[0].occ;
    await dropOnSlot('[data-f-drag="'+pid+'"]','B#0');
    await page.getByRole('heading',{name:'现场安排',exact:true}).waitFor();assert.equal(await page.locator('[name=place_mode]').count(),1);assert.equal(await page.locator('[name=swapMode]').count(),0);
    await page.getByRole('button',{name:'取消',exact:true}).click();
    {
      const touchContext=await browser.newContext({viewport:{width:390,height:844},...(engine==='edge'?{isMobile:true,hasTouch:true}:{})});
      try{
        await ok(await touchContext.request.post(base+'/api/login',{data:{employee_no:'GSMTEST01',password:'daily-fixture-2026'}}));
        const mobile=await touchContext.newPage();mobile.on('pageerror',e=>errors.push(e.message));
        await mobile.goto(base+'/rotation-board');
        const left=mobile.locator('[data-f-slot="A#0"]');
        const dialog=mobile.getByRole('dialog'),input=engine==='edge'?await touchContext.newCDPSession(mobile):null;
        const click=locator=>input?locator.tap():locator.click();
        const toggle=mobile.locator('[data-f-toggle-line=A]');
        await click(toggle);
        assert.equal(await toggle.getAttribute('aria-label'),'展开 A 线路');
        assert(!await left.isVisible());
        await mobile.evaluate(()=>RT.render());
        assert(!await left.isVisible());
        assert(await mobile.evaluate(()=>{
          const day=RT.data.day;
          const html=forecastLineCard(day.lines[0],nowMin(),true,{day:{...day,date:'2099-01-02'}});
          return html.includes('aria-expanded="true"');
        }));
        await mobile.evaluate(()=>RT.render());
        await left.waitFor();
        await click(left.locator('[data-f-post]'));
        await click(dialog.locator('[data-f-swap-post]'));
        const target=dialog.locator('[name=target]');
        assert.equal(await target.inputValue(),'');
        await target.selectOption({index:1});
        const choice=await target.inputValue();
        await click(dialog.getByRole('button',{name:'下一步',exact:true}));
        await dialog.locator('[name=swapMode]').waitFor();
        await click(dialog.getByRole('button',{name:'取消',exact:true}));
        assert.equal(await target.inputValue(),choice);
        await click(dialog.getByRole('button',{name:'取消',exact:true}));
        await click(left.locator('[data-f-post]'));
        await click(dialog.getByRole('button',{name:'撤岗',exact:true}));
        await dialog.getByRole('heading',{name:'撤岗',exact:true}).waitFor();
        assert.equal(await dialog.locator('select[name=i]').count(),0);
        await click(dialog.getByRole('button',{name:'取消',exact:true}));
        await click(left.locator('[data-f-post]'));
        await click(dialog.getByRole('button',{name:'修改岗位名称',exact:true}));
        await dialog.getByRole('textbox',{name:'岗位名称',exact:true}).fill('手机改名测试');
        await click(dialog.getByRole('button',{name:'保存',exact:true}));
        await dialog.waitFor({state:'hidden'});
        assert.equal((await board()).lines[0].posts[0].name,'手机改名测试');
        assert.equal(await mobile.locator('#rtApp :is([data-f-post],[data-f-drag])[draggable=true]').count(),0);
        async function fingerDrag(handle,{hold=0,cancel=false}={}){
          const source=left.locator(handle);
          await source.waitFor();
          await source.evaluate(el=>el.scrollIntoView({block:'center',behavior:'instant'}));
          const positions=await mobile.waitForFunction(handle=>{
            const elements=['A#0','A#1'].map(slot=>document.querySelector('[data-f-slot="'+slot+'"] '+handle));
            if(elements.some(el=>!el))return false;
            const points=elements.map(el=>{
              const box=el.getBoundingClientRect();
              return {x:Math.round(box.left+box.width/2),y:Math.round(box.top+box.height/2)};
            });
            if(elements.every((el,i)=>el.contains(document.elementFromPoint(points[i].x,points[i].y))))return points;
            elements[0].scrollIntoView({block:'center',behavior:'instant'});
            return false;
          },handle);
          const [start,end]=await positions.jsonValue();await positions.dispose();
          await input.send('Input.dispatchTouchEvent',{type:'touchStart',touchPoints:[start]});
          if(hold)await sleep(hold);
          await input.send('Input.dispatchTouchEvent',{type:'touchMove',touchPoints:[end]});
          await input.send('Input.dispatchTouchEvent',{type:cancel?'touchCancel':'touchEnd',touchPoints:[]});
        }
        const original=await board();let placeWrites=0;
        mobile.on('request',r=>{if(r.method()==='POST'&&r.url().endsWith('/act')&&r.postDataJSON()?.action==='place')placeWrites++;});
        if(input){
          await fingerDrag('[data-f-person]');
          await fingerDrag('[data-f-post]',{cancel:true});
          assert.equal(await dialog.count(),0);
          assert(await mobile.evaluate(()=>!RT.dragging&&!document.querySelector('.rt-touch-target')));
          assert.equal((await board()).forecastSnapshot,original.forecastSnapshot);
        }
        const choose=async(scope,target)=>{
          await click(left.locator('[data-f-person]'));
          await click(dialog.getByRole('button',{name:'交换人员',exact:true}));
          await dialog.locator('[name=scope]').selectOption(scope);
          await dialog.locator('[name=choice]').selectOption(target);
          await click(dialog.getByRole('button',{name:'下一步',exact:true}));
          await dialog.getByRole('heading',{name:'确认交换人员',exact:true}).waitFor();
          assert(await dialog.evaluate(el=>el.scrollWidth<=el.clientWidth+1));
        };
        for(let i=1;i<=2;i++){
          await choose('line:A',original.lines[0].posts[1].key);
          await Promise.all([mobile.waitForResponse(r=>r.url().endsWith('/act')&&r.ok()&&r.request().postDataJSON()?.action==='place',{timeout:4500}),
            click(dialog.getByRole('button',{name:'确认交换',exact:true}))]);
          await dialog.waitFor({state:'hidden'});assert.equal(placeWrites,i);
          const saved=await board();
          assert.equal(saved.lines[0].posts[0].occ,original.lines[0].posts[i%2].occ);
          assert.equal(saved.lines[0].posts[1].occ,original.lines[0].posts[(i+1)%2].occ);
        }
        const across=original.lines.find(line=>line.id==='B').posts[0];
        for(let i=1;i<=2;i++){
          await choose('line:B',across.key);
          await click(dialog.getByRole('button',{name:'确认交换',exact:true}));
          await dialog.waitFor({state:'hidden'});
          const saved=await board();
          assert.equal(saved.lines[0].posts[0].occ,i===1?across.occ:original.lines[0].posts[0].occ);
          assert.equal(saved.lines.find(line=>line.id==='B').posts[0].occ,i===1?original.lines[0].posts[0].occ:across.occ);
        }
        const resting=(await board()).lines.find(line=>line.id==='B').posts[1].occ;
        await ok(await request.post(base+'/api/rotation-board/act',{data:{action:'pool',pid:resting,pool:'rest'}}));
        await mobile.evaluate(()=>RT.load());
        await choose('pool:rest',resting);
        await click(dialog.getByRole('button',{name:'确认交换',exact:true}));
        await dialog.waitFor({state:'hidden'});
        const replaced=await board();
        assert.equal(replaced.lines[0].posts[0].occ,resting);
        assert.equal(replaced.persons.find(p=>p.pid===original.lines[0].posts[0].occ).state,'pending');
        await choose('pool:pending',original.lines[0].posts[0].occ);
        await click(dialog.getByRole('button',{name:'确认交换',exact:true}));
        await dialog.waitFor({state:'hidden'});
        assert.equal((await board()).lines[0].posts[0].occ,original.lines[0].posts[0].occ);
        await click(mobile.locator(`[data-f-pool=pending] [data-f-person="${resting}"]`));
        await click(dialog.getByRole('button',{name:'安排到岗位',exact:true}));
        await dialog.locator('[name=scope]').selectOption('line:B');
        await dialog.locator('[name=choice]').selectOption(original.lines.find(line=>line.id==='B').posts[1].key);
        await click(dialog.getByRole('button',{name:'下一步',exact:true}));
        await dialog.locator('[name=place_mode]').selectOption('swap');
        await click(dialog.getByRole('button',{name:'确定',exact:true}));
        await dialog.waitFor({state:'hidden'});
        assert.equal((await board()).lines.find(line=>line.id==='B').posts[1].occ,resting);
      }finally{await touchContext.close();}
    }
    const vacancy=after.lines[0].posts[1];
    await ok(await request.post(base+'/api/rotation-board/act',{data:{action:'pool',pid:vacancy.occ,pool:'rest'}}));
    await page.evaluate(()=>RT.load());
    const vacant=page.locator('[data-f-vacant="A#1"]');
    await vacant.click();
    await page.locator('[data-f-create-post]').click();
    assert.equal(await page.locator('#rtModal [name=i]').inputValue(),'new');
    await page.locator('#rtModal [name=name]').fill('新增临时岗');
    await page.locator('#rtModal [name=time]').fill('10:30:15');
    await page.locator('#rtModal [type=submit]').click();
    await page.waitForFunction(()=>!RT.modalOpen);
    const added=page.locator('[data-f-vacant="A#'+after.lines[0].posts.length+'"]');
    await added.click();
    await page.locator('[data-f-plan-close]').click();
    await page.locator('#rtModal [name=time]').fill('12:30:15');
    await page.locator('#rtModal [type=submit]').click();
    await page.waitForFunction(()=>!RT.modalOpen);
    const timed=(await board()).lines[0].posts.at(-1);
    assert.equal(timed.openAt,'10:30:15');
    assert.equal(timed.closeAt,'12:30:15');
    await page.locator('[data-f-head=A]').click();
    await page.locator('[data-f-delete-post]').click();
    const deletion=page.locator('#rtModal [name=post]');
    assert(await deletion.evaluate(el=>!el.value&&!el.checkValidity()));
    await deletion.selectOption(timed.key);
    await page.getByRole('button',{name:'下一步',exact:true}).click();
    assert.match(await page.locator('#rtModal').innerText(),/新增临时岗.*10:30:15.*12:30:15/);
    await page.getByRole('button',{name:'取消',exact:true}).click();
    assert.equal(await deletion.inputValue(),timed.key);
    await page.locator('#rtModal [data-close]').click();
    await added.click();
    await page.locator('[data-f-delete-post]').click();
    await page.getByRole('button',{name:'确认删除',exact:true}).click();
    await page.waitForFunction(()=>!RT.modalOpen);
    assert.equal((await board()).lines[0].posts.length,after.lines[0].posts.length);
    await vacant.click();
    await page.locator('[data-f-schedule-post]').click();
    await page.locator('#rtModal [name=time]').fill('12:15:30');
    await page.locator('#rtModal [type=submit]').click();
    await page.waitForFunction(()=>!RT.modalOpen);
    assert.equal((await board()).lines[0].posts[1].closeAt,'12:15:30');
    await page.locator('[data-f-post="A#1"]').click();
    await page.locator('[data-f-cancel-close]').click();
    await page.getByRole('button',{name:'确认取消',exact:true}).click();
    await page.waitForFunction(()=>!RT.modalOpen);
    assert.equal((await board()).lines[0].posts[1].closeAt,null);
    await page.locator('[data-f-head="A"]').click();
    await page.getByRole('button',{name:'删除空岗',exact:true}).click();
    const options=page.getByRole('dialog').locator('select[name=post] option');
    assert.deepEqual(await options.allTextContents(),['请选择岗位',`第 2 岗 · ${vacancy.name}`]);
    await deletion.selectOption(vacancy.key);
    await page.getByRole('button',{name:'下一步',exact:true}).click();
    await page.getByRole('button',{name:'确认删除',exact:true}).click();
    await page.waitForFunction(()=>!RT.modalOpen);
    const remaining=(await board()).lines[0].posts;
    assert.deepEqual(remaining.map(post=>post.key),after.lines[0].posts.filter(post=>post.key!==vacancy.key).map(post=>post.key));
    assert.deepEqual(errors,[]);await context.close();await browser.close();browser=null;
    console.log(engine+': desktop drag, phone tap exchange by line/area, phone rename, vacancy deletion and 390/1280px PASS');
  }
}finally{if(browser)await browser.close();if(server&&server.exitCode===null){server.kill();await new Promise(r=>server.once('exit',r));}fs.writeFileSync(path.join(report,'server.log'),log);}}
main().catch(error=>{console.error(error);console.error(log.slice(-4000));process.exitCode=1;});

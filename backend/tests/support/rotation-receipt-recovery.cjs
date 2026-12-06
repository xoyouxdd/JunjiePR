'use strict';
const assert=require('node:assert/strict');

async function checkReceiptRecovery(page,{mode,statePath,actionPath,first,later,login,password,deliver}){
  const context=page.context(),url=page.url(),base=new URL(url).origin;
  const posts=[],errors=[],results=new Map();
  const watch=p=>p.on('pageerror',error=>errors.push(error.message));
  watch(page);
  let online=false,allowBoard=false,failedBoards=0,retryStatus;
  let release;const disconnect=new Promise(resolve=>release=resolve);
  let received;const accepted=new Promise(resolve=>received=resolve);
  let buffered;const inTransit=new Promise(resolve=>buffered=resolve);
  const endpoint='**'+actionPath,board='**'+statePath,queries='**'+actionPath.replace(/act$/,'confirmation')+'?*';
  const row=p=>page.locator('[data-receipt-token="'+p.confirmationTokens.depart+'"]');
  const button=p=>page.locator('[data-f-board="'+p.pid+'"]');
  await button(later).waitFor();await button(first).waitFor();
  await context.route(board,async route=>{
    if(allowBoard)return route.continue();
    await disconnect;failedBoards++;await route.abort('failed');
  });
  await context.route(queries,route=>online?route.continue():route.abort('connectionreset'));
  await context.route(endpoint,async route=>{
    const body=route.request().postDataJSON();posts.push(body);
    if(posts.length===1){
      const out=await (await route.fetch()).json();assert(out.executed);
      results.set(later.pid,out.result);received();
    }else if(posts.length===2)buffered();
    else{
      // The retry reaches the real endpoint after the browser loses its login.
      await context.clearCookies();
      const response=await context.request.post(base+actionPath,{data:body,maxRedirects:0});
      retryStatus=response.status();await route.fulfill({response});return;
    }
    await disconnect;await route.abort('connectionreset');
  });
  try{
    await button(later).click();await button(first).click();
    await Promise.all([accepted,inTransit]);
    assert.deepEqual(posts.map(p=>p.pid),[later.pid,first.pid]);
    await context.setOffline(true);release();
    await page.waitForFunction(()=>RT.sendingDepartures.size===0);
    if(mode==='reopen'){
      await page.close();page=await context.newPage();watch(page);
      await context.setOffline(false);online=true;
      await page.goto(url);
    }else{
      await context.setOffline(false);online=true;allowBoard=true;
      await page.evaluate(()=>window.dispatchEvent(new Event('online')));
    }
    await row(later).getByText(/已上岗/).waitFor();
    await row(first).getByText(/回执待核实/).waitFor();
    if(mode==='retry401'){
      await button(first).filter({hasText:'重试本次上岗'}).waitFor();
      await page.waitForFunction(()=>RT.sync!=='offline'&&Date.now()-RT.lastSyncedAt<20000);
      await button(first).click();await page.waitForURL(u=>u.pathname!==new URL(url).pathname);
      assert.equal(retryStatus,401);assert.equal(posts[2].confirmation_token,posts[1].confirmation_token);
      await page.goto(base+'/login');
    }
    // Release a delayed authenticated request; deliver it twice to test server idempotency.
    const replies=await Promise.all([deliver(posts[1]),deliver(posts[1])]);
    assert.equal(replies.filter(r=>r.executed).length,1);assert.equal(replies.filter(r=>r.duplicate).length,1);
    assert.deepEqual(replies[0].result,replies[1].result);results.set(first.pid,replies[0].result);
    if(mode==='retry401'){
      await page.locator('[name=employee_no]').fill(login);await page.locator('[name=password]').fill(password);
      const authenticated=page.waitForResponse(r=>r.url()===base+'/api/login'&&r.request().method()==='POST');
      await page.locator('button[type=submit]').click();assert((await authenticated).ok());
      await page.waitForURL(u=>u.pathname!=='/login');
      allowBoard=false;
      await page.goto(url);
    }
    await row(first).getByText(/已上岗/).waitFor({timeout:35000});
    await row(later).getByText(/已上岗/).waitFor();
    for(const person of [later,first]){
      const receipt=results.get(person.pid),line=row(person),message=await line.innerText();
      assert(message.includes(person.name)&&message.includes(receipt.line+'线 · '+receipt.post),message);
      const change=receipt.task.routeChange,warning=line.locator('.rt-route-change');
      assert(change&&change.previous_line!==change.line);
      assert((await warning.innerText()).includes('原预计 '+change.previous_line+'，现调整为 '+change.line));
      const [r,g,b]=await warning.evaluate(el=>getComputedStyle(el).color.match(/\d+/g).slice(0,3).map(Number));
      assert(r>g&&r>b);
    }
    assert(failedBoards>0);assert.equal(await page.locator('[data-receipt-token]').count(),2);
    assert.equal(await page.evaluate(()=>RT.pendingConfirmations.size),0);
    assert.equal(posts.length,mode==='retry401'?3:2);assert.deepEqual(errors,[]);
    return {page,results};
  }finally{
    release();await context.unroute(endpoint);await context.unroute(board);await context.unroute(queries);
  }
}
module.exports={checkReceiptRecovery};

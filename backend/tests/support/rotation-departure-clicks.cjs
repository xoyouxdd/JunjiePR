'use strict';
const assert=require('node:assert/strict');

async function checkDepartureClicks(page,{statePath,actionPath,later,first}){
  const receipts=new Map(),posts=[],lookups=[];
  const stateRoute='**'+statePath,actionRoute='**'+actionPath,statusRoute='**'+actionPath.replace(/act$/,'confirmation')+'?*';
  let release,failedReads=0,online=false;
  const disconnect=new Promise(resolve=>{release=resolve;});
  const row=p=>page.locator('[data-receipt-token="'+p.confirmationTokens.depart+'"]');
  const button=p=>page.locator('[data-f-board="'+p.pid+'"]');
  await button(later).waitFor();await button(first).waitFor();
  await page.route(stateRoute,async route=>{await disconnect;failedReads++;await route.abort('failed');});
  await page.route(statusRoute,async route=>{
    if(!online){await route.abort('connectionreset');return;}
    const response=await route.fetch(),out=await response.json();
    lookups.push(out);
    await route.fulfill({response});
  });
  await page.route(actionRoute,async route=>{
    const body=route.request().postDataJSON();
    assert.equal(body.action,'depart');posts.push(body);
    if(body.pid===later.pid){
      const response=await route.fetch(),out=await response.json();
      assert(out.executed);receipts.set(body.pid,out.result);
    }
    // The second request is buffered in transit. Neither browser gets a POST response.
    await disconnect;
    await route.abort('connectionreset');
  });
  try{
    await button(later).click();
    await page.waitForFunction(()=>RT.sendingDepartures.size===1);
    assert(await button(later).isDisabled());
    await button(first).click();
    await page.waitForFunction(()=>RT.sendingDepartures.size===2);
    release();
    await page.waitForFunction(()=>RT.sync==='offline'&&RT.sendingDepartures.size===0);
    online=true;
    await page.evaluate(()=>window.dispatchEvent(new Event('online')));
    await row(later).getByText(/已上岗/).waitFor();
    await row(first).getByText(/回执待核实/).waitFor();
    await page.waitForFunction(()=>[...RT.pendingConfirmations.values()].some(entry=>entry.retryable));
    assert(lookups.some(out=>out.status==='pending'));
    assert(lookups.some(out=>out.confirmed));
    assert(failedReads>0);
    if(statePath.includes('screen')){
      // The first person's receipt must also survive a reload during recovery.
      await page.reload();await row(later).getByText(/已上岗/).waitFor();
    }
    assert.deepEqual(posts.map(body=>body.pid),[later.pid,first.pid]);
    const url=new URL(actionPath,page.url()).href;
    const replies=await Promise.all([0,1].map(async()=> (await page.request.post(url,{data:posts[1]})).json()));
    assert.equal(replies.filter(out=>out.executed).length,1);
    assert.equal(replies.filter(out=>out.duplicate).length,1);
    assert.deepEqual(replies[0].result,replies[1].result);
    receipts.set(first.pid,replies[0].result);
    // Allow ordinary polling to discover the late commit while all board reads still fail.
    await row(first).getByText(/已上岗/).waitFor({timeout:35000});
    for(const p of [later,first]){
      const receipt=receipts.get(p.pid),line=row(p),text=await line.innerText();
      assert(text.includes(p.name)&&text.includes(receipt.line+'线 · '+receipt.post),text);
      const change=receipt.task.routeChange;
      assert(change);
      const warning=line.locator('.rt-route-change');
      assert((await warning.innerText()).includes('原预计 '+change.previous_line+'，现调整为 '+change.line));
      const [r,g,b]=await warning.evaluate(el=>getComputedStyle(el).color.match(/\d+/g).slice(0,3).map(Number));
      assert(r>g&&r>b);
    }
    assert.equal(await page.locator('[data-receipt-token]').count(),2);
    assert.equal(await page.evaluate(()=>RT.pendingConfirmations.size),0);
    assert.equal(posts.length,2,'Recovery only queries receipts');
    assert.equal(await page.getByRole('dialog').count(),0);
    return receipts;
  }finally{
    release();
    await page.unroute(stateRoute);await page.unroute(actionRoute);await page.unroute(statusRoute);
  }
}
module.exports={checkDepartureClicks};

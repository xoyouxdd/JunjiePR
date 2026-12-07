const assert=require('node:assert/strict');
const {environment,flush}=require('./support/rotation-update-harness.cjs');
async function check(name,run){
  let deadline;
  try{
    await Promise.race([run(),new Promise((_,reject)=>{deadline=setTimeout(()=>reject(Error('Unsettled operation')),5000);})]);
    console.log('PASS '+name);
  }catch(error){console.error('FAIL '+name,error);process.exitCode=1;}
  finally{clearTimeout(deadline);}
}
(async()=>{
  await check('Each caller finishes while later updates continue',async()=>{
    const {ctx}=environment().surface(),pending=[];
    let reads=0,finished=false;
    const refresh=ctx.coalescedRefresh(()=>{reads++;return new Promise(resolve=>pending.push(resolve));});
    const first=refresh().then(value=>{finished=true;return value;});
    const later=refresh();pending.shift()({total:1});await flush();
    assert(finished,'First caller must not wait for a later refresh');
    assert.equal((await first).total,1);assert.equal(reads,2);
    const latest=refresh();pending.shift()({total:2});await flush();
    assert.equal((await later).total,2);assert.equal(reads,3);
    pending.shift()({total:3});assert.equal((await latest).total,3);
  });
  await check('Busy callers coalesce into one follow-up and errors settle their batch',async()=>{
    const {ctx}=environment().surface(),pending=[];
    const refresh=ctx.coalescedRefresh(()=>new Promise((resolve,reject)=>pending.push({resolve,reject})));
    const first=refresh(),next=Array.from({length:20},()=>refresh());
    pending.shift().reject(Error('offline'));assert.equal(await first,undefined);await flush();
    assert.equal(pending.length,1);
    pending.shift().resolve({total:9});assert((await Promise.all(next)).every(v=>v.total===9));
    const again=refresh();pending.shift().resolve({total:10});assert.equal((await again).total,10);
  });
  await check('pagehide suspends transport until pageshow',async()=>{
    const env=environment(),tab=env.surface();let updates=0;
    const stop=tab.ctx.subscribeRotationUpdates(()=>updates++);await flush();
    assert.equal(env.streams.length,1);
    const oldMessage=env.streams[0].onmessage,oldChannel=[...env.channels][0];
    tab.pageEvents.get('pagehide')({persisted:true});await flush();
    assert(env.streams[0].closed);assert.equal(env.streams.length,1,'Hidden page must not reelect');
    assert.equal(tab.timers.size,0,'Suspended transport has no timers');
    oldMessage({data:'stale'});assert.equal(updates,0);
    tab.pageEvents.get('pageshow')({persisted:true});await flush();
    assert.equal(env.streams.length,2);assert.equal(updates,1,'Resume must refresh even without a version change');
    oldChannel.onmessage({data:{type:'version',connected:true,version:'stale'}});
    assert.equal(updates,1,'An old channel cannot update a restored page');
    stop();await flush();assert.equal(tab.pageEvents.size,0);assert.equal(env.held.size,0);
  });
  await check('Another tab takes over; resumed follower does not reclaim ownership',async()=>{
    const env=environment(),left=env.surface(),right=env.surface();let l=0,r=0;
    const a=left.ctx.subscribeRotationUpdates(()=>l++),b=right.ctx.subscribeRotationUpdates(()=>r++);
    await flush();env.streams[0].onmessage({data:'10'});await flush();
    left.pageEvents.get('pagehide')();await flush();
    [...right.timers.values()][0]();await flush();
    assert.equal(env.streams.length,2);assert(env.streams[0].closed);
    env.streams[1].onmessage({data:'11'});await flush();assert.equal(l,1);assert.equal(r,2);
    left.pageEvents.get('pageshow')();await flush();assert.equal(env.streams.length,2);assert.equal(l,2);
    a();b();await flush();assert.equal(env.channels.size,0);assert.equal(env.held.size,0);
  });
  await check('Last unsubscribe while suspended cannot strand a future subscription',async()=>{
    const env=environment(),tab=env.surface();
    const stop=tab.ctx.subscribeRotationUpdates(()=>{});await flush();
    tab.pageEvents.get('pagehide')();stop();await flush();
    tab.pageEvents.get('pageshow')();await flush();
    assert.equal(tab.pageEvents.size,0);
    const again=tab.ctx.subscribeRotationUpdates(()=>{});await flush();assert.equal(env.streams.length,2);
    again();await flush();assert.equal(tab.timers.size,0);assert.equal(tab.events.size,0);
  });
  await check('Fallback and visible signals have distinct causes',async()=>{
    const tab=environment().surface(),causes=[];tab.ctx.EventSource=undefined;
    const stop=tab.ctx.subscribeRotationUpdates(reason=>causes.push(reason));
    for(const tick of tab.timers.values())tick();
    assert.deepEqual(causes,['poll']);
    tab.events.get('visibilitychange')();assert.deepEqual(causes,['poll','visible']);stop();
  });
  await check('A follower polls when the owner stops sending heartbeats',async()=>{
    const env=environment(),owner=env.surface(),follower=env.surface(),causes=[];
    const a=owner.ctx.subscribeRotationUpdates(()=>{}),b=follower.ctx.subscribeRotationUpdates(reason=>causes.push(reason));
    await flush();env.streams[0].onmessage({data:'1'});await flush();
    assert(follower.ctx.rotationUpdatesConnected());
    env.advance(5000);
    assert.equal(follower.ctx.rotationUpdatesConnected(),false);
    assert(owner.ctx.rotationUpdatesConnected());
    for(const tick of follower.timers.values())tick();
    assert.deepEqual(causes,['version','poll']);
    for(const tick of owner.timers.values())tick();await flush();
    assert(follower.ctx.rotationUpdatesConnected());
    a();b();await flush();
  });
  await check('A pending lock grant cannot reopen a suspended generation',async()=>{
    const env=environment(),tab=env.surface(),pending=[],locks=tab.ctx.navigator.locks;
    tab.ctx.navigator={locks:{request:(...args)=>new Promise(resolve=>pending.push(()=>resolve(locks.request(...args))))}};
    const stop=tab.ctx.subscribeRotationUpdates(()=>{});await flush();assert.equal(pending.length,1);
    tab.pageEvents.get('pagehide')();pending.shift()();await flush();assert.equal(env.streams.length,0);
    tab.pageEvents.get('pageshow')();await flush();assert.equal(pending.length,1);
    pending.shift()();await flush();assert.equal(env.streams.length,1);
    stop();await flush();assert.equal(env.held.size,0);
  });
  await check('Resume before an old lock callback and subscribe while paused stay isolated',async()=>{
    const env=environment(),tab=env.surface(),pending=[],locks=tab.ctx.navigator.locks;
    tab.ctx.navigator={locks:{request:(...args)=>new Promise(resolve=>pending.push(()=>resolve(locks.request(...args))))}};
    const first=tab.ctx.subscribeRotationUpdates(()=>{});await flush();
    tab.pageEvents.get('pagehide')();first();
    const next=tab.ctx.subscribeRotationUpdates(()=>{});assert.equal(env.streams.length,0);
    tab.pageEvents.get('pageshow')();pending.shift()();await flush();
    assert.equal(env.streams.length,0,'The old generation must not start a source after resume');
    assert.equal(pending.length,1);pending.shift()();await flush();assert.equal(env.streams.length,1);
    tab.pageEvents.get('pageshow')();await flush();assert.equal(env.streams.length,1);
    next();await flush();assert.equal(env.held.size,0);assert.equal(tab.pageEvents.size,0);
  });
})().catch(error=>{console.error(error);process.exitCode=1;});

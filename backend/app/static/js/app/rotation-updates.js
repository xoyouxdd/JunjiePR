// Share one version-only stream across tasks, badges and same-origin tabs.
import { portalPath } from './format.js';

export function coalescedRefresh(refresh){
  let running=false,waiting=[];
  async function drain(){
    try{
      while(waiting.length){
        // A caller waits for its own read, not for the entire stream to go quiet.
        const batch=waiting;waiting=[];
        let result;
        try{result=await refresh();}catch{/* Existing readers own their error presentation. */}
        for(const resolve of batch)resolve(result);
      }
    }finally{running=false;}
  }
  return function request(){
    const result=new Promise(resolve=>waiting.push(resolve));
    if(!running){running=true;void drain();}
    return result;
  };
}

const listeners=new Set();
let source=null,fallback=null,heartbeat=null,channel=null,connected=false;
let owner=null,release=null,electing=false,generation=0,lastSignal=0,lastVersion=null;
let suspended=false;
const personalStream=portalPath('/api/rotation-board/stream?personal=1');
const channelName='fz-personal-rotation-version:'+personalStream;
const notify=reason=>{
  if(suspended||document.hidden)return;
  for(const listener of [...listeners]){
    try{listener(reason);}catch{/* One consumer cannot interrupt the others. */}
  }
};
const visible=()=>{if(!document.hidden)notify('visible');};

const broadcast=type=>channel?.postMessage({type,connected,version:lastVersion});
function stopLeader(){
  if(owner){connected=false;broadcast('closed');}
  source?.close();source=null;owner=null;
  release?.();release=null;
}

function elect(){
  if(suspended||electing||owner||!listeners.size||!channel)return;
  electing=true;
  const epoch=generation;
  // No queued lock requests: closing a tab releases ownership immediately.
  Promise.resolve().then(()=>navigator.locks.request(channelName,{ifAvailable:true},async lock=>{
    if(suspended||!lock||epoch!==generation||!listeners.size)return;
    const token={};owner=token;
    try{
      const stream=new EventSource(personalStream);source=stream;
      stream.onmessage=event=>{
        if(suspended||owner!==token)return;
        connected=true;lastVersion=event.data;lastSignal=Date.now();
        broadcast('version');notify('version');
      };
      stream.onerror=()=>{if(owner===token){connected=false;broadcast('heartbeat');}};
      await new Promise(resolve=>{release=resolve;});
    }finally{
      if(owner===token)stopLeader();
    }
  })).catch(()=>{/* Polling stays available when browser policy denies locks. */})
    .finally(()=>{electing=false;if(!suspended&&epoch!==generation&&listeners.size)elect();});
}

function stopTransport(){
  generation++;stopLeader();connected=false;lastSignal=0;
  channel?.close();channel=null;
  clearInterval(fallback);fallback=null;
  clearInterval(heartbeat);heartbeat=null;
}

function startTransport(){
  if(suspended||!listeners.size)return;
  const epoch=++generation;
  // No per-tab streams when coordination is unavailable: polling avoids the
  // browser's finite HTTP/1 connection pool being consumed by inactive tabs.
  if(typeof EventSource!=='undefined'&&typeof BroadcastChannel!=='undefined'&&globalThis.navigator?.locks){
    try{
      const current=new BroadcastChannel(channelName);channel=current;
      current.onmessage=event=>{
        if(suspended||channel!==current)return;
        const message=event.data;
        if(!message||!['version','heartbeat','closed'].includes(message.type))return;
        lastSignal=Date.now();connected=!!message.connected;
        const changed=lastVersion!==message.version;lastVersion=message.version;
        if(message.type==='closed'){connected=false;elect();}
        else if(connected&&(changed||message.type==='version'))notify('version');
      };
      elect();
    }catch{channel?.close();channel=null;}
  }
  heartbeat=setInterval(()=>{
    if(suspended||epoch!==generation)return;
    if(owner)broadcast('heartbeat');
    else if(!rotationUpdatesConnected())elect();
  },1000);
  fallback=setInterval(()=>{
    if(!suspended&&epoch===generation&&!rotationUpdatesConnected())notify('poll');
  },5000);
}

function detachLifecycle(){
  globalThis.removeEventListener?.('pagehide',pageHide);
  globalThis.removeEventListener?.('pageshow',pageShow);
}
function pageHide(){
  if(suspended)return;
  suspended=true;stopTransport();
}
function pageShow(){
  if(!suspended)return;
  suspended=false;
  if(listeners.size){startTransport();notify('visible');}
  else detachLifecycle();
}

export function rotationUpdatesConnected(){return !suspended&&connected&&(!!owner||Date.now()-lastSignal<=3500);}

export function subscribeRotationUpdates(listener){
  const subscription=reason=>listener(reason);
  listeners.add(subscription);
  if(listeners.size===1){
    startTransport();
    document.addEventListener('visibilitychange',visible);
    globalThis.addEventListener?.('pagehide',pageHide);
    globalThis.addEventListener?.('pageshow',pageShow);
  }
  let closed=false;
  return ()=>{
    if(closed)return;
    closed=true;listeners.delete(subscription);
    if(!listeners.size){
      stopTransport();lastVersion=null;
      document.removeEventListener('visibilitychange',visible);
      // Keep the resume observer only while paused, so a later subscriber on
      // a restored page cannot remain permanently suspended.
      if(!suspended)detachLifecycle();
    }
  };
}

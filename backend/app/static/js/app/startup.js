// Also loaded as an async module by the shell. Both references have the same
// versioned URL, so a single session request can overlap the larger page graph.
import { api } from './api.js';
import { logout } from './auth.js';
import { installSecurityEvents } from './security.js';
import { installFormProtection } from './submission.js';

installSecurityEvents();
installFormProtection();
document.getElementById('logoutBtn').onclick=logout;

async function readSession(){
  const me=await api('/api/me');
  if(me.rotation_temporary||me.must_change_password)return {me};
  return {me,options:await api('/api/options')};
}

let initial=readSession();
// A fast rejection can arrive before app.js has finished loading.
initial.catch(()=>{});
export function takeSession(){
  const session=initial || readSession();
  initial=null;
  return session;
}

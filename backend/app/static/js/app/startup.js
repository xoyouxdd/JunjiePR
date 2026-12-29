// The shell also loads this module asynchronously to overlap the page graph.
import { api } from './api.js';
import { logout } from './auth.js';
import { installSecurityEvents } from './security.js';
import { installFormProtection } from './submission.js';

let started=false;
async function readSession(){
  if(!started){
    installSecurityEvents();
    installFormProtection();
    document.getElementById('logoutBtn').onclick=logout;
    started=true;
  }
  const me=await api('/api/me');
  if(me.rotation_temporary||me.must_change_password)return {me};
  return {me,options:await api('/api/options')};
}

// Without import maps, the async script and app.js use distinct module URLs.
// Let only app.js start the session there, including its one-time listeners.
let initial=HTMLScriptElement.supports?.('importmap') ? readSession() : null;
// A fast rejection can arrive before app.js has finished loading.
initial?.catch(()=>{});
export function takeSession(){
  const session=initial || readSession();
  initial=null;
  return session;
}

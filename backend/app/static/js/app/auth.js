// Logout and authenticated portal redirect.
import { api } from './api.js';
import { clearPageResources } from './context.js';
import { portalPath } from './format.js';

async function logout(){
  await api('/api/logout',{method:'POST'});
  // Detach this page's session watcher before notifying other tabs and navigating.
  clearPageResources();
  if(window.BroadcastChannel){
    const notice=new BroadcastChannel('rotation-session-change');
    notice.postMessage('logout');notice.close();
  }
  location.href=portalPath('/login');
}

export { logout };

'use strict';
(() => {
  const button = document.querySelector('#logout');
  if (!button) return;
  let csrf = '', busy = false;
  async function status() {
    const response = await fetch('./api/auth/status', {credentials:'same-origin', cache:'no-store'});
    if (!response.ok) throw new Error();
    const data = await response.json();
    if (!data.authenticated) { location.replace('./auth.html'); return; }
    if (typeof data.csrf !== 'string' || !data.csrf) throw new Error();
    csrf = data.csrf;
    button.disabled = false;
  }
  button.addEventListener('click', async () => {
    if (busy || !csrf) return;
    busy = true; button.disabled = true; button.textContent = '正在退出…';
    try {
      const response = await fetch('./api/auth/logout', {method:'POST', credentials:'same-origin', cache:'no-store', headers:{'Content-Type':'application/json','X-CSRF-Token':csrf},body:'{}'});
      const data = await response.json();
      if (!response.ok || data.ok !== true) throw new Error();
      location.replace('./auth.html');
    } catch {
      button.textContent = '退出未确认，重试'; button.disabled = false; busy = false;
    }
  });
  status().catch(() => { button.textContent = '登录状态暂不可用'; });
})();

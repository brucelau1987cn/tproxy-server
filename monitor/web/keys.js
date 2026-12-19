(() => {
  'use strict';
  const $ = id => document.getElementById(id);
  const panel = $('keys-dialog');
  const list = $('keys-list');
  const status = $('keys-status');
  const created = new Intl.DateTimeFormat('zh-CN', {timeZone:'Asia/Shanghai', dateStyle:'medium', timeStyle:'short'});
  const count = value => Number.isFinite(value) && value >= 0 ? value.toLocaleString('zh-CN') : '—';
  const validId = id => typeof id === 'string' && /^k\d{2}$/.test(id);
  const nameField = $('key-name');
  const secretDialog = $('key-secret-dialog');
  const confirmDialog = $('key-disable-dialog');
  let snapshot, active, timer, draftRevision, pendingDisable, returnId;
  const full = () => snapshot && snapshot.items.filter(i => i.id !== 'default').length >= snapshot.capacity;
  function controls(writing = false) {
    $('keys-refresh').disabled = !!active;
    $('key-create').disabled = !!active || !snapshot || full();
    nameField.disabled = (!snapshot && !nameField.value) || !!full();
    nameField.readOnly = writing;
    list.querySelectorAll('button').forEach(button => { button.disabled = !!active || !snapshot; });
  }
  function actionButton(action, label) {
    const button = element('button',label,'button');
    button.type = 'button'; button.dataset.action = action;
    return button;
  }

  function bytes(n) {
    if (!Number.isFinite(n) || n < 0) return '—';
    const units = ['B','KiB','MiB','GiB','TiB','PiB'];
    let i = 0;
    while (n >= 1024 && i < units.length-1) { n /= 1024; i++; }
    return `${n.toFixed(i ? 2 : 0)} ${units[i]}`;
  }
  function element(tag, text, className) {
    const el = document.createElement(tag);
    if (className) el.className = className;
    if (text !== undefined) el.textContent = text;
    return el;
  }
  function row(item) {
    const block = element('article', undefined, 'key-row');
    block.dataset.keyId = item.id;
    const identity = element('div');
    const state = element('span', item.enabled ? '已启用' : '已停用', item.enabled ? 'enabled' : 'disabled');
    identity.append(element('h3',item.name), state);
    if (!item.synced) identity.append(element('span','同步中','syncing'));
    if (item.id === 'default') identity.append(element('span','受保护'));
    identity.append(element('small',item.created > 0 ? `创建于 ${created.format(item.created*1000)}` : '原有接入'));
    const traffic = element('div');
    traffic.append(element('div',`下行 ${bytes(item.down)}`,'down-text'),element('div',`上行 ${bytes(item.up)}`,'up-text'));
    const usage = element('div');
    usage.append(element('strong',`会话 ${count(item.sessions)}`), element('small',`直连 ${count(item.direct)} · CDN ${count(item.cdn)}`));
    block.append(identity,traffic,usage);
    if (item.id !== 'default') {
      const actions = element('div',undefined,'key-actions');
      actions.append(actionButton('reveal','查看 Key'), item.enabled ? actionButton('disable','停用') : actionButton('enable','启用'));
      block.append(actions);
    }
    return block;
  }
  function render(data) {
    if (!Number.isSafeInteger(data.revision) || !Number.isSafeInteger(data.capacity) || !Array.isArray(data.items) ||
        !data.items.every(i => (i.id === 'default' || validId(i.id)) && typeof i.name === 'string' && typeof i.enabled === 'boolean')) throw new Error();
    const rows = data.items.map(row);
    if (!rows.length) rows.push(element('p','暂无接入记录'));
    list.replaceChildren(...rows);
    snapshot = data;
    const used = data.items.filter(i => i.id !== 'default').length;
    $('keys-count').textContent = `自建接入 ${used} / ${data.capacity}${full() ? ' · 已满' : ''}`;
  }
  // Readback replaces the original buttons. Restore focus by stable key ID.
  function restoreFocus() {
    if (!returnId || !panel.open || active || secretDialog.open) return;
    const target = list.querySelector(`[data-key-id="${returnId}"] button:enabled`);
    (target || $('keys-refresh')).focus();
    returnId = null;
  }
  function hideSecret() {
    $('key-secret').textContent = '';
    $('copy-status').textContent = '';
    $('key-secret-title').textContent = '查看 Key';
    if (secretDialog.open) secretDialog.close();
    restoreFocus();
  }
  function showSecret(name, secret) {
    $('key-secret-title').textContent = `${name} · 接入密钥`;
    $('key-secret').textContent = secret;
    secretDialog.showModal();
  }
  $('key-secret-close').addEventListener('click', hideSecret);
  secretDialog.addEventListener('close', () => { if (!secretDialog.open) hideSecret(); });
  secretDialog.addEventListener('cancel', event => { event.preventDefault(); hideSecret(); });
  for (const button of secretDialog.querySelectorAll('[data-copy]')) {
    button.addEventListener('click', async () => {
      if (!secretDialog.open) return;
      const secret = $('key-secret').textContent;
      const host = {direct:'proxy.example.com',cdn:'cdn.example.com'}[button.dataset.copy];
      try {
        await navigator.clipboard.writeText(host ? `https://t.me/webproxy?server=${host}&secret=${secret}` : secret);
        if (secretDialog.open) $('copy-status').textContent = `${button.textContent.slice(2)}已复制。`;
      } catch {
        if (secretDialog.open) $('copy-status').textContent = '无法写入剪贴板，请允许复制或手动选择密钥。';
      }
    });
  }
  function cancelDisable() {
    pendingDisable = null;
    $('key-disable-name').textContent = '';
    if (confirmDialog.open) confirmDialog.close();
  }
  $('key-cancel').addEventListener('click', cancelDisable);
  confirmDialog.addEventListener('close', () => {
    if (confirmDialog.open) return;
    cancelDisable();
    schedule();
  });
  $('key-disable-confirm').addEventListener('click', () => {
    if (!confirmDialog.open || !pendingDisable) return;
    const payload = pendingDisable;
    cancelDisable();
    submit(payload);
  });
  function reset() {
    returnId = null;
    cancelDisable();
    hideSecret();
    draftRevision = null; nameField.value = ''; $('key-error').textContent = '';
    clearTimeout(timer);
    active?.abort(); active = null; snapshot = null;
    list.replaceChildren(); status.textContent = ''; $('keys-count').textContent = '';
    if (panel.open) panel.close();
  }
  async function request(path, controller, options) {
    const timeout = setTimeout(() => controller.abort(), 8000);
    try {
      const res = await fetch(`./api/${path}`, {mode:'same-origin', credentials:'same-origin', cache:'no-store',
        redirect:'error', signal:controller.signal, ...options});
      if (active !== controller || !panel.open) throw new Error();
      if (res.status === 401 || res.status === 403) {
        reset(); location.replace('./auth.html'); throw new Error();
      }
      if (res.status !== 200) throw new Error(String(res.status));
      const data = await res.json();
      if (controller.signal.aborted || active !== controller || !panel.open) throw new Error();
      return data;
    } finally { clearTimeout(timeout); }
  }
  function schedule() {
    clearTimeout(timer);
    if (panel.open && !active && !confirmDialog.open && snapshot?.items.some(i => !i.synced)) {
      timer = setTimeout(refresh, 1000);
    }
  }
  async function refresh() {
    if (!panel.open || active) return;
    clearTimeout(timer);
    const controller = active = new AbortController();
    controls();
    status.textContent = '正在读取接入记录…';
    try {
      render(await request('keys', controller));
      const pending = snapshot.items.some(i => !i.synced);
      status.textContent = pending ? '正在同步，稍后自动更新。' : '';

    } catch {
      if (controller === active) {
        snapshot = null;
        status.textContent = '未能更新接入记录，请刷新重试。';
      }
    } finally {
      if (controller === active) { active = null; controls(); schedule(); restoreFocus(); }
    }
  }
  async function submit(payload, name) {
    if (active || !snapshot || !panel.open || secretDialog.open) return;
    clearTimeout(timer);
    const controller = active = new AbortController();
    status.textContent = '正在提交…';
    controls(true);
    let sent = false;
    try {
      const auth = await request('auth/status', controller);
      if (auth.authenticated === false) { reset(); location.replace('./auth.html'); return; }
      if (!auth.authenticated || typeof auth.csrf !== 'string' || !auth.csrf) throw new Error();
      sent = true;
      const result = await request('keys', controller, {
        method:'POST', headers:{'Content-Type':'application/json','X-CSRF-Token':auth.csrf},
        body:JSON.stringify(payload)
      });
      if (!validId(result.id) || (payload.id && payload.id !== result.id) || !Number.isSafeInteger(result.revision)) throw new Error();
      returnId = result.id;
      if (payload.action === 'create' || payload.action === 'reveal') {
        if (typeof result.secret !== 'string' || !/^[0-9a-f]{32}$/i.test(result.secret)) throw new Error();
        showSecret(name, result.secret);
        if (payload.action === 'create') { nameField.value = ''; draftRevision = null; }
      }
      active = null;
      refresh();
    } catch (error) {
      if (active !== controller) return;
      returnId = null; active = null; snapshot = null; controls();
      status.textContent = error.message === '409' ? '记录已变化、名称重复或名额已满。请刷新后再操作。'
        : !sent ? '无法确认登录状态，请刷新重试。'
        : '操作结果未知，请刷新核对后再操作。';
    }
  }
  nameField.addEventListener('input', () => {
    draftRevision = nameField.value ? snapshot?.revision : null;
    $('key-error').textContent = '';
  });
  $('key-form').addEventListener('submit', event => {
    event.preventDefault();
    if (!snapshot || active || full()) return;
    const name = nameField.value;
    const error = !/^[\u3400-\u9fffA-Za-z0-9 _-]{1,24}$/.test(name) || name !== name.trim() ? '请按格式填写名称。'
      : snapshot.items.some(item => item.name.toLowerCase() === name.toLowerCase()) ? '名称已使用，请换一个。'
      : draftRevision !== snapshot.revision ? '记录已更新，请重新编辑名称。' : '';
    $('key-error').textContent = error;
    if (error) { nameField.focus(); return; }
    submit({action:'create',name,revision:draftRevision}, name);
  });
  list.addEventListener('click', event => {
    const button = event.target.closest('button[data-action]');
    if (!button || !snapshot || active) return;
    const id = button.closest('[data-key-id]').dataset.keyId;
    const item = snapshot.items.find(i => i.id === id);
    if (!item || !validId(id)) return;
    const action = button.dataset.action;
    const payload = {action,id,revision:snapshot.revision};
    if (action === 'disable' && item.enabled) {
      clearTimeout(timer);
      pendingDisable = payload;
      $('key-disable-name').textContent = item.name;
      confirmDialog.showModal();
    } else if (action === 'reveal' || (action === 'enable' && !item.enabled)) {
      submit(payload, item.name);
    }
  });
  $('keys-open').addEventListener('click', () => {
    panel.showModal();
    refresh();
  });
  $('keys-refresh').addEventListener('click', refresh);
  $('keys-close').addEventListener('click', reset);
  panel.addEventListener('close', () => { if (!panel.open) reset(); });
  window.addEventListener('pagehide', reset);
  $('logout').addEventListener('click', reset);
})();

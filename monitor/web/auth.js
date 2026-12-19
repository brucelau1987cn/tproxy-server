/* TProxy authentication UI. Credentials stay in this document only. */
'use strict';
(() => {
  const $ = id => document.getElementById(id);
  let csrf = '', busy = false, secret = '', recoveryCodes = [], epoch = 0, recoveryDownloaded = false;
  const activeRequests = new Set();
  const publicErrors = Object.freeze({
    invalid: '验证未通过，请使用当前验证码；若使用恢复码，请确认尚未使用。',
    expired: '绑定二维码已过期，请重新开始绑定，并删除验证器中未完成的旧账号。',
    forbidden: '验证会话已失效或当前绑定入口不可用。请重新连接后重试。',
    conflict: '安全状态已变化，请重新连接确认当前状态。',
    limited: '尝试次数过多，请稍后再试。',
    unavailable: '连接暂不可用，请检查网络后重试。',
    uncertain: '无法确认绑定结果，请先重新连接检查状态；不要反复提交。若已绑定但恢复码未显示，请使用验证器登录，恢复码需要后续安全重置。'
  });
  function clearSetup() {
    secret = ''; $('secret-value').textContent = ''; $('qr-wrap').replaceChildren();
    $('setup-code').value = ''; $('secret-block').hidden = true;
    $('reveal-secret').setAttribute('aria-expanded', 'false');
    $('reveal-secret').textContent = '显示手动密钥'; $('copy-notice').textContent = '';
  }
  function drawQR(uri) {
    const parsed = new URL(uri);
    if (parsed.protocol !== 'otpauth:' || parsed.hostname !== 'totp' || parsed.searchParams.get('secret') !== secret) throw new Error('invalid QR');
    // Preserve the exact provisioning URI, including already percent-encoded labels.
    qrcode.stringToBytes = text => Array.from(new TextEncoder().encode(text));
    const qr = qrcode(0, 'M'); qr.addData(uri, 'Byte'); qr.make();
    const size = qr.getModuleCount(), scale = 5, margin = 4;
    const canvas = document.createElement('canvas'); canvas.id = 'qr-canvas';
    canvas.width = canvas.height = (size + margin * 2) * scale;
    const ctx = canvas.getContext('2d'); ctx.fillStyle = '#ffffff'; ctx.fillRect(0, 0, canvas.width, canvas.height);
    ctx.fillStyle = '#000000';
    for (let row = 0; row < size; row++) for (let col = 0; col < size; col++) {
      if (qr.isDark(row, col)) ctx.fillRect((col + margin) * scale, (row + margin) * scale, scale, scale);
    }
    $('qr-wrap').replaceChildren(canvas);
  }
  function message(text) { $('notice').textContent = text; }
  function error(text) { $('error-box').hidden = !text; $('error-message').textContent = text; }
  function lock(value) {
    busy = value;
    document.querySelectorAll('button,input').forEach(el => { el.disabled = value; });
    $('enter-panel').disabled = value || !recoveryDownloaded;
    $('main').setAttribute('aria-busy', String(value));
  }
  async function request(endpoint, body) {
    const controller = new AbortController(), generation = epoch;
    const timer = setTimeout(() => controller.abort(), 15000);
    activeRequests.add(controller);
    try {
      const response = await fetch('./api/auth/' + endpoint, {
        method: body === undefined ? 'GET' : 'POST', credentials: 'same-origin', cache: 'no-store',
        headers: body === undefined ? {} : {'Content-Type': 'application/json', 'X-CSRF-Token': csrf},
        body: body === undefined ? undefined : JSON.stringify(body), signal: controller.signal
      });
      const data = await response.json();
      if (generation !== epoch) throw new Error('stale');
      if (!response.ok) {
        // Compare exact known codes, never show or substring-match a server error body.
        const expired = endpoint === 'setup/confirm' && (response.status === 410 || data.error === 'setup expired');
        throw new Error(expired ? 'expired' : ({401:'invalid',403:'forbidden',409:'conflict',429:'limited'})[response.status] || 'unavailable');
      }
      return data;
    } catch (e) {
      if (endpoint === 'setup/confirm' && !['invalid','expired','forbidden','conflict','limited','stale'].includes(e.message)) throw new Error('uncertain');
      throw e;
    } finally { clearTimeout(timer); activeRequests.delete(controller); }
  }
  async function run(action) {
    if (busy) return;
    const generation = epoch;
    lock(true); error(''); $('retry-status').hidden = true; message('正在处理，请稍候…');
    try { await action(); } catch (e) {
      if (generation !== epoch) return;
      if (e.message === 'expired') {
        clearSetup(); $('setup-start').hidden = false; $('setup-pending').hidden = true;
      }
      if (e.message === 'uncertain') { clearSetup(); $('setup-view').hidden = true; }
      if (!csrf || ['forbidden','conflict','uncertain'].includes(e.message)) $('retry-status').hidden = false;
      error(publicErrors[e.message] || publicErrors.unavailable); message('');
    } finally { if (generation === epoch) lock(false); }
  }
  async function getStatus() {
    const data = await request('status');
    if (typeof data.enrolled !== 'boolean' || typeof data.authenticated !== 'boolean' || typeof data.csrf !== 'string' || !data.csrf) throw new Error('invalid status');
    csrf = data.csrf;
    return data;
  }
  async function loadStatus() {
    const data = await getStatus();
    $('authenticated-view').hidden = !data.authenticated;
    $('login-view').hidden = data.authenticated || !data.enrolled;
    $('setup-view').hidden = data.authenticated || data.enrolled;
    $('recovery-view').hidden = true;
    clearSetup(); $('setup-start').hidden = false; $('setup-pending').hidden = true;
    $('page-title').firstChild.textContent = data.authenticated ? '验证已完成' : data.enrolled ? '验证身份' : '绑定 Google Authenticator';
    $('intro').textContent = data.authenticated ? '可以继续进入运行概览。' : data.enrolled ? '使用 Google Authenticator 验证后，进入运行概览。' : '先添加验证器，再验证一次，完成面板安全绑定。';
    message('');
  }
  function beginSetup() {
    run(async () => {
      clearSetup();
      const data = await request('setup/begin', {});
      if (typeof data.secret !== 'string' || !/^[A-Z2-7]{16,128}$/.test(data.secret) || typeof data.otpauth_uri !== 'string' || data.otpauth_uri.length > 2048) throw new Error('invalid setup');
      secret = data.secret;
      try { drawQR(data.otpauth_uri); } catch (e) { clearSetup(); throw e; }
      $('setup-start').hidden = true; $('setup-pending').hidden = false;
      message('二维码仅在本页生成。请尽快完成验证，过期后可重新开始。');
    });
  }
  $('begin-setup').addEventListener('click', beginSetup);
  $('restart-setup').addEventListener('click', beginSetup);
  $('reveal-secret').addEventListener('click', () => {
    const show = $('secret-block').hidden;
    $('secret-block').hidden = !show; $('secret-value').textContent = show ? secret : '';
    $('reveal-secret').setAttribute('aria-expanded', String(show));
    $('reveal-secret').textContent = show ? '隐藏手动密钥' : '显示手动密钥';
  });
  $('copy-secret').addEventListener('click', async () => {
    try { if (!navigator.clipboard) throw new Error(); await navigator.clipboard.writeText(secret); $('copy-notice').textContent = '密钥已复制，请仅粘贴到验证器。'; }
    catch { $('copy-notice').textContent = '无法自动复制，请选中上方密钥手动复制。'; }
  });
  $('setup-form').addEventListener('submit', event => {
    event.preventDefault();
    if (!$('setup-form').reportValidity()) return;
    run(async () => {
      const data = await request('setup/confirm', {code: $('setup-code').value});
      if (data.ok !== true || !Array.isArray(data.recovery_codes) || !data.recovery_codes.length || !data.recovery_codes.every(code => typeof code === 'string' && code.length > 0 && code.length < 128)) throw new Error('uncertain');
      recoveryCodes = data.recovery_codes; recoveryDownloaded = false;
      clearSetup(); $('setup-view').hidden = true; $('recovery-view').hidden = false;
      $('page-title').firstChild.textContent = '最后一步'; $('intro').textContent = '验证器已绑定。请先保存恢复码，再进入面板。';
      $('recovery-codes').textContent = recoveryCodes.join('\n');
      $('recovery-title').focus(); message('');
      // Confirmation rotates session/CSRF. Keep recovery codes visible if readback fails.
      try { await getStatus(); } catch { error('绑定已确认，但会话状态暂不可用。请先保存恢复码，再进入面板重试。'); }
    });
  });
  $('download-recovery').addEventListener('click', () => {
    if (!recoveryCodes.length) return;
    const url = URL.createObjectURL(new Blob(['TProxy 一次性恢复码\n请安全保存，每个恢复码仅限使用一次。\n\n' + recoveryCodes.join('\n') + '\n'], {type:'text/plain;charset=utf-8'}));
    const anchor = document.createElement('a'); anchor.href = url; anchor.download = 'tproxy-recovery-codes.txt';
    anchor.click(); setTimeout(() => URL.revokeObjectURL(url), 1000);
    recoveryDownloaded = true; $('enter-panel').disabled = false;
    message('已发起下载，请确认恢复码文件已保存，再点击进入面板。');
  });
  $('enter-panel').addEventListener('click', () => { if (recoveryDownloaded) location.assign('./'); });
  $('login-form').addEventListener('submit', event => {
    event.preventDefault();
    if (!$('login-form').reportValidity()) return;
    run(async () => {
      const data = await request('login', {code: $('login-code').value});
      if (data.ok !== true) throw new Error('invalid response');
      $('login-code').value = '';
      location.assign('./');
    });
  });
  $('toggle-recovery').addEventListener('click', () => {
    const recovery = $('recovery-form').hidden;
    $('recovery-form').hidden = !recovery; $('login-form').hidden = recovery;
    $('login-code').value = ''; $('recovery-code').value = ''; error(''); message('');
    $('toggle-recovery').setAttribute('aria-expanded', String(recovery));
    $('toggle-recovery').textContent = recovery ? '返回动态验证码登录' : '使用恢复码登录';
    $(recovery ? 'recovery-code' : 'login-code').focus();
  });
  $('recovery-form').addEventListener('submit', event => {
    event.preventDefault();
    if (!$('recovery-form').reportValidity()) return;
    run(async () => {
      const data = await request('login', {recovery_code: $('recovery-code').value});
      if (data.ok !== true) throw new Error('invalid response');
      $('recovery-code').value = ''; location.assign('./');
    });
  });
  $('retry-status').addEventListener('click', () => run(loadStatus));
  $('open-panel').addEventListener('click', () => location.assign('./'));
  window.addEventListener('pagehide', () => {
    epoch++;
    for (const controller of activeRequests) controller.abort();
    activeRequests.clear(); clearSetup(); csrf = ''; recoveryCodes = [];
    $('recovery-codes').textContent = ''; $('login-code').value = ''; $('recovery-code').value = '';
    lock(false);
  });
  window.addEventListener('pageshow', event => { if (event.persisted) run(loadStatus); });
  run(loadStatus);
})();

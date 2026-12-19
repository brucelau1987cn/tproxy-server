(() => {
  'use strict';
  const key = 'tproxy.theme';
  const media = window.matchMedia('(prefers-color-scheme: dark)');
  const root = document.documentElement;
  let preference = 'system';
  function apply(value) {
    preference = ['light', 'dark'].includes(value) ? value : 'system';
    const theme = preference === 'system' ? (media.matches ? 'dark' : 'light') : preference;
    root.dataset.theme = theme;
    document.querySelector('meta[name="theme-color"]').content = theme === 'dark' ? '#101f26' : '#ffffff';
    const control = document.getElementById('theme-select');
    if (control) control.value = preference;
  }
  // Apply before the body paints, even when persistent storage is blocked.
  try { apply(localStorage.getItem(key)); } catch { apply('system'); }
  const follow = () => { if (preference === 'system') apply(preference); };
  if (media.addEventListener) media.addEventListener('change', follow);
  else media.addListener(follow);
  window.addEventListener('storage', event => {
    if (event.key === key || event.key === null) apply(event.newValue);
  });
  document.addEventListener('DOMContentLoaded', () => {
    const control = document.getElementById('theme-select');
    control.value = preference;
    control.addEventListener('change', () => {
      apply(control.value);
      try { localStorage.setItem(key, preference); } catch { /* Page-only preference */ }
    });
  });
})();

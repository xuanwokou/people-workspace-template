'use strict';
(function () {
  const originalFetch = window.fetch.bind(window);
  let csrfToken = document.querySelector('meta[name="csrf-token"]')?.content || null;
  let csrfRequest = null;
  const publicPage = /^\/(login|setup)\/?$/.test(window.location.pathname);
  async function ensureCsrf() {
    if (csrfToken) return csrfToken;
    if (!csrfRequest) csrfRequest = originalFetch('/api/auth/csrf', {credentials:'same-origin',cache:'no-store'})
      .then(async response => {
        const data = await response.json().catch(() => ({}));
        if (!response.ok || !data.csrf_token) throw new Error('Unable to prepare a secure form. Reload this page.');
        csrfToken = data.csrf_token; return csrfToken;
      }).finally(() => { csrfRequest = null; });
    return csrfRequest;
  }
  function integrationUnavailable() {
    let panel = document.getElementById('staffServiceStatus');
    if (!panel) {
      panel = document.createElement('section'); panel.id = 'staffServiceStatus'; panel.className = 'integration-status integration-unavailable'; panel.setAttribute('role','alert');
      const heading = document.createElement('strong'); heading.textContent = 'Staff workspace is temporarily unavailable';
      const text = document.createElement('p'); text.textContent = 'Employee references could not be loaded. Check that the Staff workspace is running, then retry.';
      const retry = document.createElement('button'); retry.type = 'button'; retry.className = 'button button-secondary'; retry.textContent = 'Retry connection'; retry.addEventListener('click', () => window.location.reload());
      panel.append(heading,text,retry); (document.querySelector('.main-content') || document.body).prepend(panel);
    }
    panel.hidden = false;
  }
  window.fetch = async function (input, options) {
    const config = {...(options || {})}; const request = input instanceof Request ? input : null;
    const target = new URL(request ? request.url : input, window.location.href);
    const sameOriginApi = target.origin === window.location.origin && target.pathname.startsWith('/api/');
    const method = String(config.method || request?.method || 'GET').toUpperCase();
    if (sameOriginApi && !['GET','HEAD','OPTIONS'].includes(method)) {
      const headers = new Headers(config.headers || request?.headers || {}); headers.set('X-CSRF-Token', await ensureCsrf()); config.headers = headers; config.credentials = 'same-origin';
    }
    const response = await originalFetch(input, config);
    if (sameOriginApi && response.status === 401 && target.pathname !== '/api/auth/login' && !publicPage) window.location.replace('/login');
    if (sameOriginApi && response.status === 503) {
      integrationUnavailable(); const error = new Error('Staff service unavailable. Check the Staff workspace and use Retry connection.'); error.status = 503; throw error;
    }
    return response;
  };
  function applyPermissions(user) {
    if (user.role === 'Admin' || user.role === 'HR') return;
    const hide = () => {
      document.querySelectorAll('.manage-only, #uploadButton, #downloadButton, #removeFileButton, #deleteButton, #editButton, #contractFile, #quickAddContract, #quickUploadDocument').forEach(element => {element.hidden = true; element.classList.add('permission-hidden');});
      document.querySelectorAll('a[href="/contracts/add"],a[href^="/documents"],a[href^="/api/documents"],a[href$="/download"],a[href$="/edit"]').forEach(element => {element.hidden = true; element.classList.add('permission-hidden');});
      document.getElementById('employeeDocuments')?.closest('.module-card')?.classList.add('permission-hidden');
    };
    hide(); new MutationObserver(hide).observe(document.body,{childList:true,subtree:true});
  }
  function renderUserPanel(user) {
    if (document.getElementById('globalUserPanel')) return;
    const panel = document.createElement('section'); panel.id = 'globalUserPanel'; panel.className = 'global-user-panel';
    const name = document.createElement('strong'); name.textContent = user.full_name || user.username;
    const role = document.createElement('p'); role.textContent = user.role + ' · ' + user.username;
    const logout = document.createElement('button'); logout.type = 'button'; logout.className = 'global-logout-button'; logout.textContent = 'Sign out';
    logout.addEventListener('click',async () => {
      logout.disabled = true;
      try {const response = await fetch('/api/auth/logout',{method:'POST'}); if (!response.ok && response.status !== 401) throw new Error('Unable to sign out. Try again.'); window.location.replace('/login');}
      catch(error) {logout.disabled = false; const notice = document.createElement('p'); notice.textContent = error.message; notice.setAttribute('role','alert'); panel.appendChild(notice);}
    });
    panel.append(name,role,logout);document.querySelector('.sidebar')?.appendChild(panel);
  }
  async function initialize() {
    if (publicPage) return null;
    try {
      const response = await fetch('/api/auth/me',{credentials:'same-origin',cache:'no-store'});
      if (!response.ok) throw new Error('Your session could not be verified. Sign in again.');
      const data = await response.json(); if (!data.authenticated || !data.user) {window.location.replace('/login');return null;}
      csrfToken = data.csrf_token || csrfToken; renderUserPanel(data.user);applyPermissions(data.user);return data.user;
    } catch(error) {
      if (error.status !== 503) {const panel = document.createElement('p');panel.className = 'integration-status';panel.setAttribute('role','alert');panel.textContent = error.message;document.querySelector('.main-content')?.prepend(panel);}
      return null;
    }
  }
  if (document.body.dataset.userRole) applyPermissions({role:document.body.dataset.userRole});
  window.ContractsAuthReady = document.readyState === 'loading' ? new Promise(resolve => document.addEventListener('DOMContentLoaded',() => initialize().then(resolve),{once:true})) : initialize();
})();

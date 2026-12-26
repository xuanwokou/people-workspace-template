'use strict';
(function () {
  const form = document.getElementById('bulk-import-form');
  if (!form) return;
  const fileInput = document.getElementById('bulk-import-file');
  const previewButton = document.getElementById('bulk-preview-button');
  const clearButton = document.getElementById('bulk-clear-button');
  const commitButton = document.getElementById('bulk-commit-button');
  const status = document.getElementById('bulk-import-status');
  const statusText = document.getElementById('bulk-import-status-text');
  const results = document.getElementById('bulk-import-results');
  const confirmation = document.getElementById('bulk-confirmation');
  const issueBody = document.getElementById('bulk-issues-body');
  const recovery = document.getElementById('bulk-recovery-actions');
  const success = document.getElementById('bulk-import-success');
  let revision = 0;
  let previewToken = '';
  let previewFile = null;
  let previewRows = 0;
  let expiresAt = 0;
  let expiryTimer = null;
  let previewRequest = null;
  let busy = false;
  let committing = false;

  const count = value => Number.isSafeInteger(value) && value >= 0 ? value : null;
  function message(text, kind = 'info', focus = false) {
    statusText.textContent = text;
    status.className = 'notice bulk-status notice-' + kind;
    status.setAttribute('role', kind === 'error' ? 'alert' : 'status');
    status.hidden = false;
    if (focus) status.focus();
  }
  function controls() {
    previewButton.disabled = busy || !fileInput.files.length;
    clearButton.disabled = committing;
    fileInput.disabled = committing;
    commitButton.disabled = busy || !previewToken || !previewFile || Date.now() >= expiresAt;
    form.setAttribute('aria-busy', String(busy));
  }
  function invalidate() {
    previewToken = '';previewFile = null;previewRows = 0;expiresAt = 0;
    if (expiryTimer) clearTimeout(expiryTimer);
    expiryTimer = null;confirmation.hidden = true;commitButton.disabled = true;
  }
  function resetResults() {
    results.hidden = true;success.hidden = true;recovery.hidden = true;
    issueBody.replaceChildren();document.getElementById('bulk-issues-container').hidden = true;
    document.getElementById('bulk-issues-note').hidden = true;
  }
  function selectedFile() {
    const file = fileInput.files[0];
    if (!file) throw new Error('Choose a CSV or XLSX file to preview.');
    if (!/\.(csv|xlsx)$/i.test(file.name)) throw new Error('Choose a CSV or XLSX file. Other file formats are not supported.');
    if (!file.size) throw new Error('The selected file is empty. Add the column names and at least one employee row.');
    if (file.size > 2 * 1024 * 1024) throw new Error('The file is larger than 2 MiB. Choose a smaller file with no more than 500 employees.');
    return file;
  }
  function renderReport(data) {
    const rows = count(data.row_count);const totalIssues = count(data.issue_count);
    document.getElementById('bulk-row-count').textContent = rows === null ? '—' : String(rows);
    document.getElementById('bulk-issue-count').textContent = totalIssues === null ? '—' : String(totalIssues);
    issueBody.replaceChildren();
    const issues = Array.isArray(data.issues) ? data.issues : [];
    issues.slice(0,200).forEach(issue => {
      if (!issue || typeof issue !== 'object') return;
      const row = document.createElement('tr');
      const values = [count(issue.row) === null ? 'File' : String(issue.row), typeof issue.field === 'string' ? issue.field : 'File', typeof issue.message === 'string' ? issue.message : 'Review this row before importing.'];
      values.forEach(value => {const cell = document.createElement('td');cell.textContent = value;row.appendChild(cell);});
      issueBody.appendChild(row);
    });
    document.getElementById('bulk-issues-container').hidden = !issueBody.children.length;
    const note = document.getElementById('bulk-issues-note');
    note.hidden = !(totalIssues !== null && totalIssues > issueBody.children.length);
    note.textContent = note.hidden ? '' : 'Showing ' + issueBody.children.length + ' of ' + totalIssues + ' issues. Correct the file and preview it again.';
    results.hidden = false;
    return {rows,totalIssues,issues};
  }
  async function request(url, data, signal) {
    let response;
    try {response = await fetch(url,{method:'POST',body:data,credentials:'same-origin',headers:{'Accept':'application/json'},signal});}
    catch(problem) {if (problem.name === 'AbortError') throw problem;const error = new Error('Network connection unavailable.');error.network = true;throw error;}
    const type = response.headers.get('content-type') || '';
    if (response.redirected || !type.includes('application/json')) {
      const error = new Error(response.status === 413 ? 'The upload was too large. Choose a file no larger than 2 MiB.' : 'Your secure form may have expired. Reload the page and sign in if requested, then select the file again.');
      error.reload = response.status !== 413;error.uncertain = response.status >= 500;throw error;
    }
    let payload;
    try {payload = await response.json();}
    catch (_) {const error = new Error('The server response could not be read. Reload the page before trying again.');error.uncertain = true;throw error;}
    if (!payload || typeof payload !== 'object' || Array.isArray(payload)) {const error = new Error('The server returned an unexpected response. Reload the page before trying again.');error.uncertain = true;throw error;}
    if ([401,403].includes(response.status)) {
      const error = new Error('Your session or permission has changed. Reload the secure form and sign in if requested.');error.reload = true;throw error;
    }
    if (response.status === 413) throw new Error('The upload was too large. Choose a file no larger than 2 MiB.');
    if (response.status === 429) throw new Error('Too many requests. Wait a moment, then preview the file again.');
    if (!response.ok || payload.ok !== true) {const error = new Error(typeof payload.message === 'string' && payload.message ? payload.message : 'The file could not be accepted. Review the validation result and preview again.');error.report = payload;error.uncertain = response.status >= 500;throw error;}
    return payload;
  }
  function upload(file, token = '') {
    const data = new FormData();data.append('file',file);data.append('csrf_token',form.querySelector('[name="csrf_token"]').value);
    if (token) data.append('preview_token',token);
    return data;
  }
  function fileChanged() {
    if (committing) return;
    revision += 1;previewRequest?.abort();previewRequest = null;busy = false;
    invalidate();resetResults();status.hidden = true;previewButton.textContent = 'Preview and validate';
    if (fileInput.files.length) message('File selected. Preview and validate it before creating any staff profiles.');
    controls();
  }
  fileInput.addEventListener('change',fileChanged);
  clearButton.addEventListener('click',() => {fileInput.value = '';fileChanged();fileInput.focus();});

  form.addEventListener('submit',async event => {
    event.preventDefault();if (busy) return;
    invalidate();resetResults();
    let file;
    try {file = selectedFile();} catch(problem) {message(problem.message,'error',true);controls();return;}
    const currentRevision = ++revision;busy = true;controls();previewButton.textContent = 'Validating…';message('Validating the file. No profiles are being created.');
    const controller = new AbortController();previewRequest = controller;
    try {
      const data = await request(form.dataset.previewUrl,upload(file),controller.signal);
      if (currentRevision !== revision || fileInput.files[0] !== file) return;
      const report = renderReport(data);
      if (!report.rows || report.rows > 500 || report.totalIssues !== 0 || report.issues.length || typeof data.preview_token !== 'string' || !data.preview_token) {
        message(!report.rows ? 'No employee rows were found. Add at least one employee row below the first-row column names, then preview again.' : 'The file is not ready to import. Resolve every issue and preview again.','error',true);return;
      }
      previewToken = data.preview_token;previewFile = file;previewRows = report.rows;expiresAt = Date.now() + 15*60*1000;
      commitButton.textContent = 'Create ' + previewRows + ' staff profile' + (previewRows === 1 ? '' : 's');confirmation.hidden = false;
      expiryTimer = setTimeout(() => {invalidate();message('This preview has expired. Preview the selected file again before creating profiles.','warning');controls();},15*60*1000);
      message('Validation passed for ' + previewRows + ' employee row' + (previewRows === 1 ? '' : 's') + '. No profiles have been created. Review the count and confirm below.','success');
      document.getElementById('bulk-result-title').focus();
    } catch(problem) {
      if (problem.name === 'AbortError' || currentRevision !== revision) return;
      if (problem.report) renderReport(problem.report);
      recovery.hidden = !problem.reload;
      message(problem.network ? 'The preview could not connect to the server. No creation request was sent. Check your connection and preview again.' : problem.message,'error',true);
    } finally {
      if (currentRevision === revision) {busy = false;previewRequest = null;previewButton.textContent = 'Preview and validate';controls();}
    }
  });

  commitButton.addEventListener('click',async () => {
    if (busy) return;
    if (!previewToken || !previewFile || fileInput.files[0] !== previewFile || Date.now() >= expiresAt) {
      invalidate();message('A current preview of the selected file is required. Preview the file again before creating profiles.','warning',true);controls();return;
    }
    const file = previewFile;const token = previewToken;const expectedRows = previewRows;
    if (expiryTimer) clearTimeout(expiryTimer);expiryTimer = null;
    busy = true;committing = true;controls();commitButton.textContent = 'Creating staff profiles…';message('Creating the validated staff profiles. Wait for the confirmation before leaving this page.');
    try {
      const data = await request(form.dataset.commitUrl,upload(file,token));
      const created = count(data.created_count);
      if (created === null || created < 1 || created !== expectedRows) {const error = new Error('The server returned an unexpected creation count. Check the staff directory before making another attempt.');error.uncertain = true;throw error;}
      invalidate();results.hidden = true;recovery.hidden = true;fileInput.value = '';success.hidden = false;
      const text = created + ' staff profile' + (created === 1 ? ' was' : 's were') + ' created successfully.';
      document.getElementById('bulk-success-description').textContent = text;
      const link = document.getElementById('bulk-directory-link');link.href = form.dataset.directoryUrl;
      if (typeof data.directory_url === 'string') {try {const destination = new URL(data.directory_url,window.location.origin);if (destination.origin === window.location.origin && /^\/staff\/?$/.test(destination.pathname)) link.href = destination.href;}catch (_) { /* Keep the verified local fallback. */ }}
      message(text,'success');document.getElementById('bulk-success-title').focus();
    } catch(problem) {
      invalidate();if (problem.report) renderReport(problem.report);
      recovery.hidden = false;
      message(problem.network || problem.uncertain ? 'Creation could not be confirmed. Check the staff directory before trying again; the server may already have created the profiles. A new preview is required for another attempt.' : problem.message,'error',true);
    } finally {busy = false;committing = false;controls();}
  });
  controls();
})();

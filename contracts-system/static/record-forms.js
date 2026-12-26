'use strict';
(function () {
  const contractForm = document.getElementById('contractForm');
  const documentForm = document.getElementById('documentForm');
  if (!contractForm && !documentForm) return;
  const employeeSelect = document.getElementById('staffId');
  const errorBox = document.getElementById('errorMessage');
  const successBox = document.getElementById('successMessage');
  let ready = false;
  let saving = false;
  const button = document.getElementById(contractForm ? 'saveButton' : 'uploadButton');
  const contractId = document.body.dataset.contractId || '';
  const editing = Boolean(contractId);
  const buttonLabel = contractForm ? (editing ? 'Update Contract' : 'Save Contract') : 'Upload Document';

  function error(message) {errorBox.textContent = message;errorBox.hidden = false;successBox.hidden = true;}
  function availability() {button.disabled = !ready || saving || !employeeSelect.value;}
  async function json(url, options) {
    const response = await fetch(url, options);
    const data = await response.json().catch(() => ({}));
    if (!response.ok) throw new Error(data.error || 'The request could not be completed.');
    return data;
  }
  async function employees() {
    const records = await json('/api/employees');
    if (!Array.isArray(records)) throw new Error('Employee references could not be loaded.');
    employeeSelect.replaceChildren(new Option('Select employee', ''));
    records.forEach(employee => {
      employeeSelect.add(new Option([employee.staff_id, employee.name, employee.department].filter(Boolean).join(' · '),employee.id));
    });
    if (!records.length) throw new Error('There are no staff profiles to select. Create the employee in the Staff workspace first.');
  }
  employeeSelect.addEventListener('change',availability);

  async function initialize() {
    try {
      await employees();
      const requested = new URLSearchParams(window.location.search).get('staff_uuid');
      if (requested) employeeSelect.value = requested;
      if (contractForm) {
        if (editing) {
          const record = await json('/api/contracts/'+encodeURIComponent(contractId));
          document.getElementById('contractNumber').value = record.contract_number || '';
          employeeSelect.value = record.staff_uuid || '';
          const types = document.getElementById('contractType');
          if (record.contract_type && ![...types.options].some(option => option.value === record.contract_type)) types.add(new Option(record.contract_type,record.contract_type));
          types.value = record.contract_type || '';
          document.getElementById('startDate').value = record.start_date || '';
          document.getElementById('endDate').value = record.end_date || '';
          document.getElementById('endDate').min = record.start_date || '';
          document.getElementById('notes').value = record.notes || '';
          if (!record.staff_uuid || record.employee_resolved === false) error('This historical contract has no confirmed employee link. Review the record and explicitly select the correct staff profile before saving.');
          else if (!employeeSelect.value) throw new Error('The linked employee is not currently available from the Staff workspace. Retry when it is available; no alternative employee was selected.');
        }
      } else {
        const categories = await json('/api/document-types');
        const select = document.getElementById('documentType');
        select.replaceChildren(new Option('Select document category', ''));
        categories.forEach(category => select.add(new Option(category,category)));
        if (!categories.length) throw new Error('Document categories are not available.');
      }
      ready = true;button.textContent = buttonLabel;availability();
    } catch(problem) {ready = false;error(problem.message);availability();}
  }

  if (contractForm) {
    const start = document.getElementById('startDate');const end = document.getElementById('endDate');
    start.addEventListener('change',() => {end.min = start.value;});
    contractForm.addEventListener('submit',async event => {
      event.preventDefault();if (!ready || saving || !employeeSelect.value) return;
      errorBox.hidden = true;successBox.hidden = true;
      const data = {contract_number:document.getElementById('contractNumber').value.trim(),staff_uuid:employeeSelect.value,contract_type:document.getElementById('contractType').value,start_date:start.value,end_date:end.value || null,notes:document.getElementById('notes').value.trim()};
      if (data.end_date && data.end_date < data.start_date) {error('End date cannot be earlier than start date.');return;}
      saving = true;availability();button.textContent = 'Saving…';
      try {
        const result = await json(editing ? '/api/contracts/'+encodeURIComponent(contractId) : '/api/contracts',{method:editing ? 'PUT' : 'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(data)});
        successBox.textContent = editing ? 'Contract updated.' : 'Contract created.';successBox.hidden = false;
        window.location.assign(result.contract?.id ? '/contracts/'+encodeURIComponent(result.contract.id) : '/contracts');
      } catch(problem) {error(problem.message);saving = false;button.textContent = buttonLabel;availability();}
    });
  } else {
    const fileInput = document.getElementById('documentFile');
    function validateFile(file) {
      if (!file) throw new Error('Choose a PDF file.');
      if (!file.name.toLowerCase().endsWith('.pdf')) throw new Error('Only PDF files are allowed.');
      if (!file.size || file.size > 10*1024*1024) throw new Error('Choose a non-empty PDF no larger than 10 MiB.');
    }
    fileInput.addEventListener('change',() => {
      const info = document.getElementById('fileInfo');info.textContent = '';errorBox.hidden = true;
      try {const file = fileInput.files[0];if (!file) return;validateFile(file);info.textContent = file.name+' · '+(file.size/(1024*1024)).toFixed(2)+' MiB';}
      catch(problem) {error(problem.message);fileInput.value = '';}
    });
    documentForm.addEventListener('submit',async event => {
      event.preventDefault();if (!ready || saving || !employeeSelect.value) return;
      try {validateFile(fileInput.files[0]);} catch(problem) {error(problem.message);return;}
      errorBox.hidden = true;saving = true;availability();button.textContent = 'Uploading…';
      const data = new FormData(documentForm);data.set('staff_uuid',employeeSelect.value);data.delete('staff_id');
      try {await json('/api/documents',{method:'POST',body:data});successBox.textContent = 'Personnel document uploaded.';successBox.hidden = false;window.location.assign('/documents?staff_uuid='+encodeURIComponent(employeeSelect.value));}
      catch(problem) {error(problem.message);saving = false;button.textContent = buttonLabel;availability();}
    });
  }
  initialize();
})();

'use strict';
(function () {
  function guardEmployeeLink(link, record) {
    if (record.staff_uuid && record.employee_resolved !== false) {
      link.href = '/employees/' + encodeURIComponent(record.staff_uuid);
      return;
    }
    link.removeAttribute('href');
    link.classList.add('unlinked-employee');
    link.title = 'This historical record needs an explicit employee-identity review.';
    queueMicrotask(() => { link.textContent = 'Employee link needs review'; });
  }
  function populateStatuses(select, employees) {
    if (!select || select.dataset.statusesLoaded) return;
    const labels = new Map();
    employees.forEach(employee => {
      const label = String(employee.status || '').trim();
      if (label) labels.set(label, label);
    });
    const selected = select.value;
    select.replaceChildren(new Option('All statuses', ''));
    [...labels.keys()].sort().forEach(label => select.add(new Option(label, label)));
    select.value = selected;
    select.dataset.statusesLoaded = 'true';
  }
  window.IntegrationUI = {guardEmployeeLink, populateStatuses};
})();

// This view formats the server's result. Date and policy decisions belong to
// ContractPolicy on the server, so the browser's clock cannot change status.
class ContractView {
  static statuses = new Map([
    ['Active',        {css: 'status-active',   color: '#11724f'}],
    ['Expiring Soon', {css: 'status-expiring', color: '#b25d0a'}],
    ['Expired',       {css: 'status-expired',  color: '#b32636'}],
    ['Pending',       {css: 'status-pending',  color: '#65778b'}],
  ]);

  constructor(record) {
    this.label = record.status;
    this.style = ContractView.statuses.get(this.label) || ContractView.statuses.get('Pending');
    this.days = record.days_remaining;
  }

  renderBadge(element) {
    element.className = 'badge ' + this.style.css;
    element.textContent = this.label;
  }

  remainingText(emptyText = '—', includeOverdue = true) {
    if (this.days == null) return emptyText;
    const total = Math.abs(this.days);
    const unit = total === 1 ? ' day' : ' days';
    return total + unit + (includeOverdue && this.days < 0 ? ' overdue' : '');
  }
}

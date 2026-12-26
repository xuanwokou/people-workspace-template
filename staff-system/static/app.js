'use strict';

document.addEventListener('DOMContentLoaded', () => {
  const sidebarToggle = document.querySelector('[data-sidebar-toggle]');
  const backdrop = document.querySelector('[data-sidebar-close]');
  const sidebar = document.getElementById('main-sidebar');
  const setSidebar = (open) => {
    const focusWasInside = sidebar?.contains(document.activeElement);
    document.body.classList.toggle('sidebar-is-open', open);
    if (sidebarToggle) sidebarToggle.setAttribute('aria-expanded', String(open));
    if (backdrop) backdrop.hidden = !open;
    if (open) sidebar?.querySelector('a')?.focus();
    else if (focusWasInside) sidebarToggle?.focus();
  };
  sidebarToggle?.addEventListener('click', () => setSidebar(!document.body.classList.contains('sidebar-is-open')));
  backdrop?.addEventListener('click', () => setSidebar(false));
  document.addEventListener('keydown', (event) => {
    if (event.key === 'Escape') {
      setSidebar(false);
      document.querySelectorAll('.account-menu[open]').forEach((menu) => menu.removeAttribute('open'));
    }
  });
  document.querySelectorAll('[data-password-toggle]').forEach((button) => {
    button.addEventListener('click', () => {
      const input = document.getElementById(button.dataset.passwordToggle);
      if (!input) return;
      const show = input.type === 'password';
      input.type = show ? 'text' : 'password';
      button.setAttribute('aria-pressed', String(show));
      button.setAttribute('aria-label', show ? 'Hide password' : 'Show password');
    });
  });
  document.querySelectorAll('[data-filter-toggle]').forEach((button) => {
    button.addEventListener('click', () => {
      const filters = document.getElementById(button.getAttribute('aria-controls'));
      if (!filters) return;
      const open = button.getAttribute('aria-expanded') === 'true';
      button.setAttribute('aria-expanded', String(!open));
      filters.hidden = open;
    });
  });
  document.querySelectorAll('form[data-confirm]').forEach((form) => {
    form.addEventListener('submit', (event) => {
      if (!window.confirm(form.dataset.confirm)) event.preventDefault();
    });
  });
});

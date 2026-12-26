'use strict';

document.getElementById('login-form').addEventListener('submit', async event => {
  event.preventDefault();
  const button = document.getElementById('login-button');
  const error = document.getElementById('login-error');
  const {username, password} = event.currentTarget.elements;
  button.disabled = true;
  error.hidden = true;
  try {
    const response = await fetch('/api/auth/login', {
      method: 'POST',
      headers: {'Content-Type': 'application/json'},
      credentials: 'same-origin',
      body: JSON.stringify({username: username.value, password: password.value})
    });
    const data = await response.json();
    if (!response.ok) throw new Error(data.error || 'Unable to sign in.');
    password.value = '';
    window.location.assign('/');
  } catch (problem) {
    error.textContent = problem.message || 'Unable to sign in.';
    error.hidden = false;
  } finally {
    button.disabled = false;
  }
});

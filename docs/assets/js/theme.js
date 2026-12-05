(function () {
  'use strict';
  var button = document.getElementById('theme-toggle');
  if (!button) { return; }

  var label = button.querySelector('.theme-label');
  var states = ['system', 'light', 'dark'];
  var names = { system: 'System', light: 'Light', dark: 'Dark' };
  var current = document.documentElement.dataset.theme || 'system';
  if (states.indexOf(current) === -1) { current = 'system'; }

  function show(state) {
    document.documentElement.dataset.theme = state;
    button.setAttribute('aria-label', 'Theme: ' + state + '. Activate to change.');
    if (label) { label.textContent = names[state]; }
  }

  show(current);

  button.addEventListener('click', function () {
    var index = states.indexOf(document.documentElement.dataset.theme || 'system');
    var next = states[(index + 1) % states.length];
    show(next);
    try { localStorage.setItem('opensuite-theme', next); } catch (e) {}
  });
})();

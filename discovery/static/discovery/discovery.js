(() => {
  const results = document.getElementById('job-results');
  if (!results) return;
  const filters = document.getElementById('job-filters');
  const error = document.getElementById('job-error');
  const find = document.getElementById('find-jobs');
  let poll, debounce, revision = 0;
  let currentUrl = new URL(location.href);

  function showError(message) {
    error.textContent = message;
    error.hidden = false;
  }

  function schedulePoll() {
    clearTimeout(poll);
    if (results.querySelector('[data-pending]')) {
      poll = setTimeout(() => refresh(currentUrl), 2500);
    }
  }

  async function refresh(url) {
    const requestId = ++revision;
    try {
      const mode = results.querySelector('[data-search]') ? 'search' : '1';
      const response = await fetch(url, {headers: {'X-Results': mode}, cache: 'no-store'});
      if (!response.ok) throw new Error();
      const html = await response.text();
      if (requestId !== revision) return;

      // Only server-rendered, autoescaped fragments from the same Django view.
      results.innerHTML = html;
      const choices = results.querySelector('#new-choices')?.content;
      if (choices) {
        const publisher = filters.elements.publisher;
        const value = publisher.value;
        publisher.replaceChildren(...choices.querySelector('select').children);
        publisher.value = value;
        document.getElementById('companies').replaceChildren(...choices.querySelector('datalist').children);
      }
      if (find && find.dataset.configured === 'yes') {
        find.disabled = !!results.querySelector('[data-search]');
      }
    } catch {
      if (requestId === revision) showError('Could not refresh results. Check your connection and reload.');
    } finally {
      if (requestId === revision) schedulePoll();
    }
  }

  document.querySelectorAll('#search-shortcuts button').forEach(button => {
    button.addEventListener('click', () => {
      const fields = button.form.elements;
      const remote = button.dataset.field === 'location' && button.textContent.toLowerCase() === 'remote';
      fields[button.dataset.field].value = remote ? '' : button.textContent;
      if (remote) fields.work_style.value = 'remote';
      fields[button.dataset.field].focus();
    });
  });

  if (filters) {
    function toggleDates() {
      const custom = filters.elements.age.value === 'custom';
      document.getElementById('date-fields').hidden = !custom;
      filters.elements.start.disabled = filters.elements.end.disabled = !custom;
    }
    function applyFilters() {
      const url = new URL(location.pathname, location.origin);
      for (const [key, value] of new FormData(filters)) {
        if (value) url.searchParams.set(key, value);
      }
      currentUrl = url;
      history.replaceState(null, '', url);
      refresh(url);
    }
    toggleDates();
    filters.addEventListener('input', () => {
      toggleDates();
      clearTimeout(debounce);
      debounce = setTimeout(applyFilters, 250);
    });
    filters.addEventListener('submit', event => {
      event.preventDefault();
      clearTimeout(debounce);
      applyFilters();
    });
  }

  async function submitForm(form, report, done) {
    const button = form.querySelector('button');
    button.disabled = true;
    try {
      const response = await fetch(form.action, {
        method: 'POST', body: new FormData(form), headers: {'X-Results': '1'}
      });
      const data = await response.json();
      if (!response.ok) report(data.error || 'Could not complete this request.');
      else await done();
    } catch {
      report('Could not confirm the request. Reload to see its status.');
    } finally {
      button.disabled = false;
    }
  }

  results.addEventListener('submit', event => {
    if (!event.target.matches('.score-form')) return;
    event.preventDefault();
    error.hidden = true;
    submitForm(event.target, showError, () => refresh(currentUrl));
  });

  const panel = document.getElementById('job-panel');
  if (panel) {
    const body = document.getElementById('panel-body');
    const panelError = document.getElementById('panel-error');
    let opener, jobId, panelUrl = null, panelPoll, panelRevision = 0;

    function showPanelError(message) {
      panelError.textContent = message;
      panelError.hidden = false;
    }

    async function loadPanel() {
      const requestId = ++panelRevision;
      clearTimeout(panelPoll);
      try {
        const response = await fetch(panelUrl, {headers: {'X-Results': 'panel'}, cache: 'no-store'});
        if (!response.ok) throw new Error();
        const html = await response.text();
        if (requestId !== panelRevision) return;
        const hadFocus = body.contains(document.activeElement);
        const scroll = panel.scrollTop;
        // Server-rendered, autoescaped fragment from the details view.
        body.innerHTML = html;
        panel.scrollTop = scroll;
        panelError.hidden = true;
        if (hadFocus) body.querySelector('h2').focus({preventScroll: true});
      } catch {
        if (requestId === panelRevision) showPanelError('Could not load this job. Check your connection and try again.');
      } finally {
        if (requestId === panelRevision && body.querySelector('[data-pending]')) {
          panelPoll = setTimeout(loadPanel, 2500);
        }
      }
    }

    function closePanel() {
      panelRevision++;
      clearTimeout(panelPoll);
      panelUrl = null;
      panel.close();
      // Polling may have replaced the link that opened the panel.
      const target = opener.isConnected ? opener : results.querySelector(`[data-panel="${jobId}"]`);
      target?.focus({preventScroll: true});
    }

    results.addEventListener('click', event => {
      const link = event.target.closest('a[data-panel]');
      // Leave modified clicks to the browser, for example Cmd-click for a new tab.
      if (!link || event.button || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
      event.preventDefault();
      opener = link;
      jobId = link.dataset.panel;
      panelUrl = link.href;
      panelError.hidden = true;
      body.textContent = 'Loading…';
      panel.scrollTop = 0;
      if (!panel.open) panel.show();
      document.getElementById('panel-close').focus();
      loadPanel();
    });
    document.getElementById('panel-close').addEventListener('click', closePanel);
    document.addEventListener('keydown', event => {
      if (event.key === 'Escape' && panel.open) closePanel();
    });
    panel.addEventListener('submit', event => {
      if (!event.target.matches('.score-form, .save-form')) return;
      event.preventDefault();
      panelError.hidden = true;
      const url = panelUrl;
      submitForm(event.target, message => { if (panelUrl === url) showPanelError(message); }, () => {
        refresh(currentUrl);
        if (panelUrl === url) return loadPanel();
      });
    });
  }
  schedulePoll();
})();

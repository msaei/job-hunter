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

  results.addEventListener('submit', async event => {
    const form = event.target;
    if (!form.matches('.score-form')) return;
    event.preventDefault();
    error.hidden = true;
    const button = form.querySelector('button');
    button.disabled = true;
    try {
      const response = await fetch(form.action, {
        method: 'POST', body: new FormData(form), headers: {'X-Results': '1'}
      });
      const data = await response.json();
      if (!response.ok) showError(data.error || 'Could not queue this job.');
      else await refresh(currentUrl);
    } catch {
      showError('Could not confirm the score request. Reload to see its status.');
    } finally {
      button.disabled = false;
    }
  });
  schedulePoll();
})();

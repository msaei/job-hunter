(() => {
  const results = document.getElementById('job-results');
  if (!results) return;
  const filters = document.getElementById('job-filters');
  const error = document.getElementById('job-error');
  const find = document.getElementById('find-jobs');
  let poll, debounce, revision = 0;
  let currentUrl = new URL(location.href);
  // Kept outside the page fragment, which is replaced while work is pending.
  const picked = new Set();

  function syncPicks() {
    const boxes = [...results.querySelectorAll('.pick')];
    const visible = new Set(boxes.map(box => box.value));
    for (const id of picked) if (!visible.has(id)) picked.delete(id);
    boxes.forEach(box => { box.checked = picked.has(box.value); });
    const all = results.querySelector('#pick-all');
    if (!all) return;
    all.closest('label').hidden = false;
    all.checked = picked.size === boxes.length;
    all.indeterminate = picked.size > 0 && !all.checked;
    results.querySelector('#pick-count').textContent = picked.size ? `${picked.size} selected` : '';
    results.querySelectorAll('#bulk-form button').forEach(button => { button.disabled = !picked.size; });
  }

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
      syncPicks();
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
      picked.clear();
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

  const notice = document.getElementById('job-notice');
  if (notice) {
    const undo = document.getElementById('notice-undo');
    let undoData;

    async function postBulk(data) {
      error.hidden = true;
      try {
        const response = await fetch(undo.dataset.url, {method: 'POST', body: data, headers: {'X-Results': '1'}});
        const reply = await response.json();
        if (response.ok) return reply;
        showError(reply.error || 'Could not update these jobs.');
      } catch {
        showError('Could not confirm the change. Reload to see the current list.');
      }
      error.scrollIntoView({block: 'nearest'});
    }

    function showNotice(message, undoable) {
      notice.querySelector('[role=status]').textContent = message;
      undo.hidden = !undoable;
      notice.hidden = false;
    }

    results.addEventListener('change', event => {
      const box = event.target;
      if (box.id === 'pick-all') {
        results.querySelectorAll('.pick').forEach(item => picked[box.checked ? 'add' : 'delete'](item.value));
      } else if (box.matches('.pick')) {
        picked[box.checked ? 'add' : 'delete'](box.value);
      } else return;
      syncPicks();
    });
    // Enter on a checkbox would otherwise trigger the first bulk action.
    results.addEventListener('keydown', event => {
      if (event.key === 'Enter' && event.target.matches('.pick, #pick-all')) event.preventDefault();
    });

    results.addEventListener('submit', async event => {
      const form = event.target;
      const button = event.submitter;
      if (form.id !== 'bulk-form' || !button) return;
      event.preventDefault();
      const row = button.matches('.remove-job');
      const index = [...results.querySelectorAll('.remove-job')].indexOf(button);
      const data = new FormData(form);
      data.append(button.name, button.value);
      const previous = {archived: 'archive', removed: 'remove'}[currentUrl.searchParams.get('show')] || 'restore';
      button.disabled = true;
      const reply = await postBulk(data);
      if (!reply) {
        button.disabled = false;
        return;
      }
      if (row) picked.delete(button.value); else picked.clear();
      undoData = new FormData();
      undoData.append('csrfmiddlewaretoken', data.get('csrfmiddlewaretoken'));
      undoData.append('action', previous);
      reply.ids.forEach(id => undoData.append('posting', id));
      showNotice(reply.message, button.value !== 'save');
      await refresh(currentUrl);
      // The clicked control is gone; keep keyboard users near where they were.
      const rows = results.querySelectorAll('.remove-job');
      const next = row && rows[Math.min(index, rows.length - 1)];
      (next || document.getElementById('notice-close')).focus({preventScroll: true});
    });

    undo.addEventListener('click', async () => {
      undo.disabled = true;
      const reply = await postBulk(undoData);
      undo.disabled = false;
      if (!reply) return;
      showNotice('Undone.', false);
      document.getElementById('notice-close').focus({preventScroll: true});
      await refresh(currentUrl);
    });
    document.getElementById('notice-close').addEventListener('click', () => { notice.hidden = true; });
    syncPicks();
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

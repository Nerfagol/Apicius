(() => {
  "use strict";
  function setup(root) {
    const form = root.closest('form');
    const trigger = form.querySelector('[data-editor-cover-open]');
    const dialog = root.querySelector('[data-editor-cover-dialog]');
    const tokenInput = root.querySelector('[data-editor-cover-token]');
    const title = form.querySelector('[name="title"]');
    const file = root.querySelector('[data-editor-cover-file]');
    const upload = root.querySelector('[data-editor-cover-upload]');
    const generate = root.querySelector('[data-editor-cover-generate]');
    const use = root.querySelector('[data-editor-cover-use]');
    const preview = root.querySelector('[data-editor-cover-preview]');
    const thumbnail = root.querySelector('[data-editor-cover-thumbnail]');
    const selection = root.querySelector('[data-editor-cover-selection]');
    const undo = root.querySelector('[data-editor-cover-undo]');
    const hint = root.querySelector('[data-editor-cover-hint]');
    const status = root.querySelector('[data-editor-cover-status]');
    const error = root.querySelector('[data-editor-cover-error]');
    const savedUrl = root.dataset.savedCoverUrl || '';
    const available = root.dataset.generationAvailable === 'true';
    let candidate = null;
    let busy = false;
    let sequence = 0;
    let controller = null;

    const pendingSelection = () => tokenInput.value ? {
      token: tokenInput.value,
      preview_url: `/api/recipes/cover/preview?token=${encodeURIComponent(tokenInput.value)}`,
    } : null;
    function refresh() {
      const named = Boolean(title.value.trim());
      generate.disabled = busy || !available || !named;
      upload.disabled = busy;
      file.disabled = busy;
      use.disabled = busy || !candidate;
      hint.textContent = !available ? 'Gemini image generation is not configured.' : !named
        ? 'Enter a recipe name to generate an image.'
        : 'Uses your recipe name and any ingredients and instructions entered.';
      dialog.setAttribute('aria-busy', String(busy));
      root.querySelector('[data-editor-cover-spinner]').hidden = !busy;
    }
    function renderPreview() {
      const url = candidate?.preview_url || savedUrl;
      preview.hidden = !url;
      if (url) preview.src = url;
      else preview.removeAttribute('src');
      root.querySelector('[data-editor-cover-placeholder]').hidden = Boolean(url);
      refresh();
    }
    function renderSelection() {
      const pending = pendingSelection();
      const url = pending?.preview_url || savedUrl;
      selection.hidden = !url;
      thumbnail.hidden = !url;
      if (url) thumbnail.src = url;
      else thumbnail.removeAttribute('src');
      trigger.querySelector('span').textContent = url ? 'Change image' : 'Add image';
      undo.hidden = !pending;
      root.querySelector('[data-editor-cover-caption]').textContent = pending
        ? 'Image ready · saved with recipe' : 'Current recipe image';
    }
    function discard(token) {
      if (!token || token === tokenInput.value) return;
      fetch('/api/recipes/cover/discard', { method: 'POST', keepalive: true,
        headers: { 'Content-Type': 'application/json', 'X-CSRF-Token': form.querySelector('[name="csrf_token"]').value },
        body: JSON.stringify({ token }),
      }).catch(() => {});
    }
    function stop() {
      sequence += 1;
      controller?.abort();
      controller = null;
      busy = false;
      file.value = '';
      status.textContent = '';
      refresh();
    }
    async function requestImage(url, options, message) {
      stop();
      const current = ++sequence;
      const requestTitle = title.value.trim();
      controller = new AbortController();
      const activeController = controller;
      busy = true;
      error.hidden = true;
      status.textContent = message;
      refresh();
      const timeout = window.setTimeout(() => activeController.abort(), 130000);
      try {
        const response = await fetch(url, {
          ...options, signal: activeController.signal,
          headers: { ...options.headers, 'X-CSRF-Token': form.querySelector('[name="csrf_token"]').value },
        });
        const result = await response.json();
        if (current !== sequence || !dialog.open) { discard(result.token); return; }
        if (!response.ok) throw new Error(typeof result.detail === 'string' ? result.detail : 'Check the recipe details and try again.');
        if (url.endsWith('/generate') && title.value.trim() !== requestTitle) { discard(result.token); return; }
        discard(candidate?.token);
        candidate = result;
        renderPreview();
        status.textContent = 'Image ready. Choose Use image to add it to this recipe.';
      } catch (failure) {
        if (current !== sequence || !dialog.open) return;
        error.textContent = failure.name === 'AbortError'
          ? 'This is taking too long. Please try again.'
          : failure.message || 'The image could not be prepared. Please try again.';
        error.hidden = false;
        status.textContent = '';
      } finally {
        window.clearTimeout(timeout);
        if (current === sequence) {
          busy = false;
          controller = null;
          file.value = '';
          refresh();
        }
      }
    }
    trigger.disabled = false;
    trigger.addEventListener('click', () => {
      candidate = pendingSelection();
      error.hidden = true;
      status.textContent = '';
      renderPreview();
      dialog.showModal();
      upload.focus();
    });
    root.querySelectorAll('[data-editor-cover-close]').forEach(button => button.addEventListener('click', () => dialog.close()));
    dialog.addEventListener('close', () => { stop(); discard(candidate?.token); candidate = null; trigger.focus({ preventScroll: true }); });
    dialog.addEventListener('click', event => { if (event.target === dialog) dialog.close(); });
    upload.addEventListener('click', () => file.click());
    file.addEventListener('change', () => {
      const image = file.files?.[0];
      if (!image) return;
      if (!['image/jpeg', 'image/png', 'image/webp'].includes(image.type) || image.size > 10 * 1024 * 1024) {
        error.textContent = 'Choose a JPEG, PNG or WebP image up to 10 MB.';
        error.hidden = false;
        file.value = '';
        return;
      }
      const body = new FormData();
      body.append('photo', image);
      requestImage('/api/recipes/cover/upload', { method: 'POST', body }, 'Preparing image…');
    });
    generate.addEventListener('click', () => {
      if (!title.value.trim() || !available || busy) return;
      const ingredients = Array.from(form.querySelectorAll('[data-ingredient-row]')).flatMap(row => {
        const name = row.querySelector('[data-selected-food-name]')?.textContent.trim();
        const mass = Number.parseFloat(row.querySelector('[name="masses_g"]')?.value);
        return name && Number.isFinite(mass) && mass > 0 ? [{ name, mass_g: String(mass) }] : [];
      });
      requestImage('/api/recipes/cover/generate', {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ title: title.value.trim(), category: form.querySelector('[name="category"]').value,
          ingredients, cooking_instructions: form.querySelector('[name="cooking_instructions"]')?.value || null }),
      }, 'Generating image with Gemini…');
    });
    use.addEventListener('click', () => {
      if (!candidate || busy) return;
      const previous = tokenInput.value;
      tokenInput.value = candidate.token;
      discard(previous);
      renderSelection();
      form.dispatchEvent(new Event('draftchange', { bubbles: true }));
      dialog.close();
    });
    undo.addEventListener('click', () => {
      const previous = tokenInput.value;
      tokenInput.value = '';
      discard(previous);
      candidate = null;
      renderSelection();
      form.dispatchEvent(new Event('draftchange', { bubbles: true }));
      trigger.focus();
    });
    title.addEventListener('input', () => { if (busy) stop(); refresh(); });
    // A modal request must not race with the recipe's save handler.
    form.addEventListener('submit', event => {
      if (busy) { event.preventDefault(); event.stopImmediatePropagation(); }
    }, true);
    renderSelection();
    refresh();
  }
  document.addEventListener('DOMContentLoaded', () => document.querySelectorAll('[data-editor-cover]').forEach(setup));
})();

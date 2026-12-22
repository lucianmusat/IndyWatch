(() => {
  const statusEl = document.querySelector('#system-status');
  const cameraMessage = document.querySelector('#camera-message');
  const offline = document.querySelector('#offline-overlay');
  const image = document.querySelector('#live-feed');
  const overlay = document.querySelector('#overlay-layer');
  const overlayButton = document.querySelector('#toggle-overlay');
  let showOverlay = false;
  let retryDelay = 1000;
  let running = true;

  async function pollStatus() {
    if (!running || document.hidden) return;
    try {
      const response = await fetch('/camera/status', {cache: 'no-store'});
      const state = await response.json();
      const healthy = response.ok && state.connected && !state.stale;
      statusEl.textContent = healthy ? `Camera online · ${state.activity}` : 'Camera offline / stale';
      statusEl.className = `status-chip ${healthy ? 'online' : 'offline'}`;
      if (cameraMessage) cameraMessage.textContent = healthy ? `Frame age ${Number(state.frame_age_seconds).toFixed(1)} s · ${state.activity}` : 'No fresh camera frame. Reconnecting…';
      if (offline) offline.classList.toggle('hidden', healthy);
      if (overlay && showOverlay) drawDetections(state.detections || []);
      const zoneSvg = document.querySelector('#overlay-layer');
      if (zoneSvg && showOverlay && state.zones) drawZones(zoneSvg, state.zones);
      retryDelay = 1000;
    } catch (_) {
      statusEl.textContent = 'Camera status unavailable';
      statusEl.className = 'status-chip offline';
      if (offline) offline.classList.remove('hidden');
      retryDelay = Math.min(15000, retryDelay * 2);
    }
    window.setTimeout(pollStatus, retryDelay);
  }

  function drawDetections(items) {
    overlay.replaceChildren();
    for (const detection of items) {
      const [x1, y1, x2, y2] = detection.bbox;
      const rect = document.createElementNS('http://www.w3.org/2000/svg', 'rect');
      rect.setAttribute('x', x1); rect.setAttribute('y', y1);
      rect.setAttribute('width', x2 - x1); rect.setAttribute('height', y2 - y1);
      rect.setAttribute('fill', 'none'); rect.setAttribute('stroke', '#83ed9a'); rect.setAttribute('stroke-width', '0.004');
      overlay.append(rect);
    }
  }

  function drawZones(svg, zones) {
    svg.querySelectorAll('[data-zone]').forEach(polygon => polygon.remove());
    for (const zone of zones) {
      const polygon = document.createElementNS('http://www.w3.org/2000/svg', 'polygon');
      polygon.dataset.zone = zone.id;
      polygon.setAttribute('points', zone.polygon.map(point => point.join(',')).join(' '));
      polygon.setAttribute('fill', 'rgba(255,210,122,.12)');
      polygon.setAttribute('stroke', '#ffd27a');
      polygon.setAttribute('stroke-width', '0.003');
      svg.append(polygon);
    }
  }

  if (overlayButton) overlayButton.addEventListener('click', () => {
    showOverlay = !showOverlay;
    overlayButton.setAttribute('aria-pressed', String(showOverlay));
    overlayButton.textContent = showOverlay ? 'Hide detections' : 'Show detections';
    overlay.classList.toggle('hidden', !showOverlay);
  });
  const fullscreen = document.querySelector('#fullscreen');
  if (fullscreen) fullscreen.addEventListener('click', () => document.querySelector('#camera-frame').requestFullscreen?.());

  document.querySelectorAll('.review-toggle').forEach(button => button.addEventListener('click', () => {
    document.querySelector(`#review-${button.dataset.id}`)?.classList.toggle('hidden');
  }));
  const selectAllEvents = document.querySelector('#select-all-events');
  const eventSelections = [...document.querySelectorAll('.event-select')];
  const deleteSelected = document.querySelector('#delete-selected');
  if (selectAllEvents && deleteSelected) {
    const updateEventSelection = () => {
      const selected = eventSelections.filter(checkbox => checkbox.checked);
      deleteSelected.disabled = selected.length === 0;
      deleteSelected.classList.toggle('danger', selected.length > 0);
      deleteSelected.textContent = selected.length > 0 ? `Delete (${selected.length})` : 'Delete';
      const selectable = eventSelections.filter(checkbox => !checkbox.disabled);
      selectAllEvents.checked = selectable.length > 0 && selectable.every(checkbox => checkbox.checked);
      selectAllEvents.indeterminate = selectable.some(checkbox => checkbox.checked) && !selectAllEvents.checked;
    };
    selectAllEvents.addEventListener('change', () => {
      eventSelections.forEach(checkbox => { if (!checkbox.disabled) checkbox.checked = selectAllEvents.checked; });
      updateEventSelection();
    });
    eventSelections.forEach(checkbox => checkbox.addEventListener('change', updateEventSelection));
    deleteSelected.addEventListener('click', async () => {
      const eventIds = eventSelections.filter(checkbox => checkbox.checked).map(checkbox => checkbox.value);
      if (!eventIds.length || !window.confirm(`Permanently delete ${eventIds.length} selected event${eventIds.length === 1 ? '' : 's'} and their files?`)) return;
      deleteSelected.disabled = true;
      try {
        const response = await fetch('/api/v1/events/bulk-delete', {
          method: 'POST', headers: {'Content-Type': 'application/json', 'X-CSRF-Token': window.INDYWATCH_CSRF},
          body: JSON.stringify({event_ids: eventIds})
        });
        if (!response.ok) {
          const error = await response.json().catch(() => ({}));
          throw new Error(error.detail || `Delete failed (${response.status})`);
        }
        const result = await response.json();
        if (result.cleanup_pending?.length) alert(`Event records were deleted, but files for ${result.cleanup_pending.length} event(s) could not be removed.`);
        location.reload();
      } catch (error) {
        alert(error.message || 'Delete failed');
        deleteSelected.disabled = false;
      }
    });
    updateEventSelection();
  }
  document.querySelectorAll('.review-form').forEach(form => form.addEventListener('submit', async event => {
    event.preventDefault();
    const data = new FormData(form);
    const response = await fetch(`/api/v1/events/${form.dataset.id}/review`, {
      method: 'PUT', headers: {'Content-Type': 'application/json', 'X-CSRF-Token': window.INDYWATCH_CSRF},
      body: JSON.stringify({label: data.get('label'), note: data.get('note') || null, pet_id: data.get('pet_id') || null})
    });
    if (response.ok) location.reload(); else alert(`Review failed (${response.status})`);
  }));
  const detailReview = document.querySelector('#detail-review');
  if (detailReview) detailReview.addEventListener('submit', async event => {
    event.preventDefault();
    const data = new FormData(detailReview);
    const response = await fetch(`/api/v1/events/${detailReview.dataset.id}/review`, {
      method: 'PUT', headers: {'Content-Type': 'application/json', 'X-CSRF-Token': window.INDYWATCH_CSRF},
      body: JSON.stringify({label: data.get('label'), note: data.get('note') || null, pet_id: data.get('pet_id') || null})
    });
    if (response.ok) location.reload(); else alert(`Review failed (${response.status})`);
  });

  const petList = document.querySelector('#pet-list');
  if (petList) {
    const petStatus = document.querySelector('#pet-status');
    const petHeaders = {'Content-Type': 'application/json', 'X-CSRF-Token': window.INDYWATCH_CSRF};
    const loadPets = () => fetch('/api/v1/pets').then(response => response.json())
      .then(pets => {
        petList.replaceChildren();
        for (const pet of pets) {
          const item = document.createElement('li');
          item.className = 'pet-row';
          const label = document.createElement('span');
          label.textContent = `${pet.name}${pet.species ? ` · ${pet.species}` : ''}`;
          const rename = document.createElement('button');
          rename.className = 'text-button'; rename.type = 'button'; rename.textContent = 'Rename';
          rename.addEventListener('click', async () => {
            const name = window.prompt('Pet name', pet.name);
            if (!name || name === pet.name) return;
            const response = await fetch(`/api/v1/pets/${pet.id}`, {
              method: 'PUT', headers: petHeaders,
              body: JSON.stringify({name, species: pet.species, notes: pet.notes})
            });
            if (response.ok) loadPets(); else alert(`Rename failed (${response.status})`);
          });
          const remove = document.createElement('button');
          remove.className = 'text-button'; remove.type = 'button'; remove.textContent = 'Delete';
          remove.addEventListener('click', async () => {
            if (!window.confirm(`Delete ${pet.name}? Assigned events become unassigned.`)) return;
            const response = await fetch(`/api/v1/pets/${pet.id}`, {method: 'DELETE', headers: {'X-CSRF-Token': window.INDYWATCH_CSRF}});
            if (response.ok) loadPets(); else alert(`Delete failed (${response.status})`);
          });
          item.append(label, rename, remove);
          petList.append(item);
        }
        if (!pets.length) {
          const item = document.createElement('li');
          item.textContent = 'No pets yet. Add one above.';
          petList.append(item);
        }
      })
      .catch(() => { petStatus.textContent = 'Pets unavailable.'; });
    document.querySelector('#pet-form').addEventListener('submit', async event => {
      event.preventDefault();
      const response = await fetch('/api/v1/pets', {
        method: 'POST', headers: petHeaders,
        body: JSON.stringify({name: document.querySelector('#pet-name').value, species: document.querySelector('#pet-species').value || null})
      });
      if (response.ok) {
        document.querySelector('#pet-name').value = '';
        document.querySelector('#pet-species').value = '';
        petStatus.textContent = 'Pet added.';
        loadPets();
      } else {
        const error = await response.json().catch(() => ({}));
        petStatus.textContent = error.detail || `Add failed (${response.status}).`;
      }
    });
    loadPets();
  }

  const zoneFrame = document.querySelector('#zone-frame');
  const zoneSvg = document.querySelector('#zone-svg');
  if (zoneFrame && zoneSvg) {
    const cameraId = window.INDYWATCH_CAMERA_ID || 'hallway';
    let points = [];
    let existingId = null;
    const status = document.querySelector('#zone-status');
    const render = () => {
      zoneSvg.replaceChildren();
      if (points.length) {
        const polygon = document.createElementNS('http://www.w3.org/2000/svg', 'polygon');
        polygon.setAttribute('points', points.map(point => point.join(',')).join(' '));
        polygon.setAttribute('fill', 'rgba(255,210,122,.15)'); polygon.setAttribute('stroke', '#ffd27a'); polygon.setAttribute('stroke-width', '0.003');
        zoneSvg.append(polygon);
      }
      for (const [x, y] of points) {
        const circle = document.createElementNS('http://www.w3.org/2000/svg', 'circle');
        circle.setAttribute('cx', x); circle.setAttribute('cy', y); circle.setAttribute('r', '0.008'); circle.setAttribute('fill', '#ffd27a'); zoneSvg.append(circle);
      }
    };
    zoneFrame.addEventListener('click', event => {
      if (event.target.closest('button')) return;
      const box = zoneFrame.getBoundingClientRect();
      points.push([Math.min(1, Math.max(0, (event.clientX - box.left) / box.width)), Math.min(1, Math.max(0, (event.clientY - box.top) / box.height))]);
      render();
    });
    document.querySelector('#undo-point').addEventListener('click', () => { points.pop(); render(); });
    document.querySelector('#clear-points').addEventListener('click', () => { points = []; render(); });
    document.querySelector('#save-zone').addEventListener('click', async () => {
      if (points.length < 3) { status.textContent = 'Place at least three points.'; return; }
      existingId ||= crypto.randomUUID();
      const response = await fetch(`/api/v1/zones/${existingId}`, {
        method: 'PUT', headers: {'Content-Type': 'application/json', 'X-CSRF-Token': window.INDYWATCH_CSRF},
        body: JSON.stringify({camera_id: cameraId, name: document.querySelector('#zone-name').value, polygon: points})
      });
      status.textContent = response.ok ? 'Zone saved.' : `Save failed (${response.status}).`;
    });
    fetch('/api/v1/zones').then(response => response.json()).then(zones => {
      const list = document.querySelector('#saved-zones');
      for (const zone of zones) {
        const item = document.createElement('li'); item.textContent = `${zone.name} · revision ${zone.revision}`; list.append(item);
        if (zone.camera_id === cameraId) { existingId = zone.id; points = zone.polygon; document.querySelector('#zone-name').value = zone.name; }
      }
      render();
    }).catch(() => { status.textContent = 'Saved zones unavailable.'; });
  }

  document.querySelectorAll('form[action="/camera/snapshot"]').forEach(form => form.addEventListener('submit', async event => {
    event.preventDefault();
    const response = await fetch(form.action, {method: 'POST', body: new FormData(form)});
    const result = await response.json();
    if (response.ok) alert(`Snapshot saved: ${result.path}`); else alert(`Snapshot failed: ${result.detail || response.status}`);
  }));

  document.addEventListener('visibilitychange', () => {
    if (document.hidden && image) image.src = '';
    else if (!document.hidden && image) image.src = '/camera/live?overlay=false';
    if (!document.hidden) pollStatus();
  });
  window.addEventListener('pagehide', () => { running = false; if (image) image.src = ''; });
  pollStatus();
})();

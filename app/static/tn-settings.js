'use strict';
// Conexiunea la baza TN (serviciul Firebird local). Parola nu este niciodată afișată.
(() => {
  const $ = id => document.getElementById(id);
  let token = null;
  let busy = false;

  async function csrf() {
    if (token) return token;
    const response = await fetch('/api/session', { cache: 'no-store' });
    token = (await response.json()).csrf_token;
    return token;
  }

  async function request(path, body) {
    const options = { cache: 'no-store', headers: {} };
    if (body !== undefined) {
      options.method = 'POST';
      options.headers['Content-Type'] = 'application/json';
      options.headers['X-CSRF-Token'] = await csrf();
      options.body = JSON.stringify(body);
    }
    let response;
    try { response = await fetch(path, options); }
    catch { throw new Error('Aplicația locală nu răspunde. Repornește MiniVerificări de pe desktop.'); }
    const data = await response.json().catch(() => ({}));
    if (!response.ok) throw new Error(data.error || 'Operația nu a reușit.');
    return data;
  }

  function show(kind, text) {
    $('settings-message').hidden = kind !== 'ok' || !text;
    $('settings-error').hidden = kind !== 'error' || !text;
    if (kind === 'ok') $('settings-message').textContent = text;
    if (kind === 'error') $('settings-error').textContent = text;
  }

  function setBusy(value) {
    busy = value;
    $('tn-progress').hidden = !value;
    for (const id of ['tn-import-ini', 'tn-test', 'save-settings']) $(id).disabled = value;
  }

  function fill(connection) {
    const tn = connection?.tn || {};
    $('tn-folder').value = tn.folder || '';
    $('tn-database-path').value = tn.database_path || tn.discovery?.selected || '';
    $('tn-ini-path').value = tn.ini_path || '';
    $('tn-host').value = tn.host || '127.0.0.1';
    $('tn-port').value = tn.port || 3050;
    $('tn-user').value = tn.username || '';
    $('tn-alias').value = tn.database || '';
    $('tn-password').value = '';
    $('tn-candidates').replaceChildren(...(tn.discovery?.candidates || []).map(path => {
      const option = document.createElement('option'); option.value = path; return option;
    }));
    const status = $('tn-status');
    if (connection?.configured) {
      status.className = 'tn-status ok';
      status.textContent = `Conectat la ${tn.database_path || tn.discovery?.selected || 'baza TN'} (utilizator ${tn.username}).`;
    } else {
      status.className = 'tn-status warn';
      const many = tn.discovery?.status === 'ambiguous' ? ' În folder sunt mai multe baze: alege fișierul corect.' : '';
      status.textContent = 'Baza TN nu este conectată încă. Apasă „Preia automat din Tn.ini”.' + many;
    }
  }

  function target() {
    const tn = { folder: $('tn-folder').value.trim(), database_path: $('tn-database-path').value.trim() };
    return tn;
  }

  function manual() {
    const tn = { ...target(), host: $('tn-host').value.trim() || '127.0.0.1', port: Number($('tn-port').value) || 3050,
      database: $('tn-alias').value.trim(), username: $('tn-user').value.trim() };
    if ($('tn-password').value) tn.password = $('tn-password').value;
    return tn;
  }

  async function open() {
    show('', ''); setBusy(false);
    if (!$('settings-dialog').open) $('settings-dialog').showModal();
    try { fill(await request('/api/tn-connection')); }
    catch (error) { show('error', error.message); }
  }

  async function afterChange(message) {
    show('ok', message);
    try { await window.MiniVerificariApp?.settingsChanged(); window.MiniVerificariApp?.toast(message); }
    catch (error) { show('error', error.message); }
  }

  $('tn-import-ini').addEventListener('click', async () => {
    if (busy) return;
    show('', ''); setBusy(true);
    try {
      const result = await request('/api/tn-connection/import-tn-ini', { ini_path: $('tn-ini-path').value.trim() || null, tn: target() });
      fill(result.connection);
      if (!result.ok) { show('error', result.message); return; }
      await afterChange(result.message);
    } catch (error) { show('error', error.message); }
    finally { setBusy(false); }
  });

  $('tn-test').addEventListener('click', async () => {
    if (busy) return;
    show('', ''); setBusy(true);
    try {
      const result = await request('/api/tn-connection/test', { tn: manual() });
      show(result.ok ? 'ok' : 'error', result.message);
    } catch (error) { show('error', error.message); }
    finally { setBusy(false); }
  });

  $('settings-form').addEventListener('submit', async event => {
    event.preventDefault();
    if (busy) return;
    show('', ''); setBusy(true);
    try {
      const result = await request('/api/settings', { tn: manual() });
      fill(result.connection);
      await afterChange(result.message);
    } catch (error) { show('error', error.message); }
    finally { setBusy(false); }
  });

  window.MiniVerificariSettings = { open };
})();

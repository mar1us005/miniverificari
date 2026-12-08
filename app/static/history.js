'use strict';
// Istoricul înregistrărilor în TN și exportul Excel al verificării curente.
(() => {
  const $ = id => document.getElementById(id);
  const money = value => value == null || value === '' ? '—' : Number(value).toLocaleString('ro-RO', { minimumFractionDigits: 2, maximumFractionDigits: 2 });
  const statuses = { applied: 'Înregistrat', failed: 'Eșuat (nimic modificat)', applying: 'În curs' };

  function cell(text, className) {
    const td = document.createElement('td');
    td.textContent = text == null ? '' : String(text);
    if (className) td.className = className;
    return td;
  }

  async function refresh() {
    const app = window.MiniVerificariApp;
    if (!app) return;
    let data;
    try { data = await app.api('/api/imports'); } catch { return; }
    const items = data.imports || [];
    $('import-history').hidden = !items.length;
    $('import-history-body').replaceChildren(...items.map(item => {
      const row = document.createElement('tr');
      const check = item.balance_check;
      const when = item.started_at ? new Date(item.started_at).toLocaleString('ro-RO') : '';
      row.append(cell(when), cell(`${item.supplier || ''} · ${item.filename || ''}`),
        cell(statuses[item.status] || item.status), cell(item.documents, 'num'), cell(item.products, 'num'),
        cell(check ? money(check.projected_usd) : '—', 'num'), cell(check ? money(check.report_usd) : '—', 'num'));
      const balance = cell(!check ? (item.error ? item.error.slice(0, 120) : '—') : check.matches ? '✓ coincide' : `✗ diferență ${money(check.difference_usd)}`);
      if (check) balance.classList.add(check.matches ? 'history-ok' : 'history-bad');
      const backup = cell((item.backup_path || '').split(/[\\/]/).pop(), 'history-path');
      backup.title = item.backup_path || '';
      row.append(balance, backup);
      return row;
    }));
  }

  $('export-run').addEventListener('click', async () => {
    const app = window.MiniVerificariApp, id = app?.currentRunId();
    if (!id) return;
    try { await app.saveDraft(); } catch (error) { app.showError(error.message); return; }
    const link = document.createElement('a');
    link.href = `/api/runs/${encodeURIComponent(id)}/export.xlsx`;
    link.download = '';
    document.body.append(link); link.click(); link.remove();
    app.toast('Raportul Excel se descarcă în folderul Descărcări.');
  });

  window.MiniVerificariHistory = { refresh };
})();

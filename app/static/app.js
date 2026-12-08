'use strict';

const $ = id => document.getElementById(id);
const state = { bootstrap: null, run: null, file: null, activeDocumentId: null, filter: 'actions',
  search: '', busy: false, applying: false, dirty: false, saveTimer: null, savePromise: null,
  refreshRequired: false, mapping: null, toastTimer: null,
  mappingFolder: null, browserFolder: null, collapsedFolders: new Set(), catalogEditor: null, catalogSaving: false,
  activeModule: 'suppliers', moduleSwitching: false, analyzedFile: null };
const applicationModules = new Map();
const kindLabels = { receipt: 'Intrare de marfă', payment: 'Plată furnizor', return: 'Retur furnizor' };
const shortKinds = { receipt: 'Intrare', payment: 'Plată', return: 'Retur' };
const statusLabels = { new: 'De adăugat', update: 'De redactat', matched: 'Există în TN', review: 'De verificat' };
const esc = value => String(value ?? '').replace(/[&<>"']/g, char => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[char]));
const dateLabel = value => value ? String(value).slice(0, 10).split('-').reverse().join('.') : '';
const money = value => Number(value || 0).toLocaleString('ro-RO', { minimumFractionDigits: 2, maximumFractionDigits: 2 });
function cents(value) {
  const text = String(value ?? '0').trim().replace(',', '.');
  if (!/^-?\d+(?:\.\d+)?$/.test(text)) return NaN;
  return Math.round(Number(text) * 100);
}
const amountString = value => (value / 100).toFixed(2);
const signedAmount = doc => (doc.kind === 'payment' || doc.kind === 'return' ? -1 : 1) * cents(doc.amount_usd);
const selectedDocuments = () => (state.run?.documents || []).filter(doc => doc.selected && ['new', 'update'].includes(doc.status));
const productById = id => state.bootstrap?.products.find(product => String(product.id) === String(id));
const getDocument = id => state.run?.documents.find(doc => doc.id === id);
const getLine = (docId, lineId) => getDocument(docId)?.lines?.find(line => line.id === lineId);
// A TN document holding several invoices can be completed only as a whole: invoices
// already joined into this document (joined_into) are part of it, not a conflict.
const isGrouped = doc => doc.existing_id != null && state.run.documents.filter(item =>
  item.kind === doc.kind && String(item.existing_id) === String(doc.existing_id) &&
  !(item !== doc && item.joined_into && item.joined_into === doc.source_number)).length > 1;

async function api(path, options = {}, retryAuthentication = true) {
  if (window.MiniTNNetwork) await window.MiniTNNetwork.ready();
  const headers = { ...options.headers };
  if (options.body != null) headers['Content-Type'] = 'application/json';
  const networkMode = window.MiniTNNetwork?.isNetwork();
  if (options.method && options.method !== 'GET') {
    const token = networkMode ? window.MiniTNNetwork.csrfToken() : state.bootstrap?.csrf_token;
    if (token) headers['X-CSRF-Token'] = token;
  }
  if (networkMode && options.body && state.run?._revision != null) {
    try {
      const payload = JSON.parse(options.body);
      const target = /^\/api\/runs\/([a-f0-9]{32})\/(?:draft|apply)$/.exec(path)?.[1] || payload.run_id;
      if (target === state.run.id) options = {...options,body:JSON.stringify({...payload,revision:state.run._revision})};
    } catch { /* Non-JSON payloads retain their existing transport behavior. */ }
  }
  let response;
  try { response = await fetch(path, { ...options, headers, credentials: 'same-origin' }); }
  catch { throw new Error(networkMode ? 'Serverul MiniTN nu răspunde. Verifică legătura și reîncearcă.' : 'Aplicația locală nu răspunde. Verifică dacă este pornită și reîncearcă.'); }
  if (response.status === 401 && networkMode) {
    const authentication = window.MiniTNNetwork.expired();
    if (retryAuthentication && (!options.method || options.method === 'GET')) {
      await authentication;
      return api(path, options, false);
    }
  }
  let data;
  try { data = await response.json(); }
  catch { throw new Error('Serverul a trimis un răspuns care nu poate fi citit.'); }
  if (!response.ok || data.success === false) {
    const message = typeof data.error === 'string' ? data.error : data.error?.message || data.message || data.detail;
    const error = new Error(typeof message === 'string' ? message : `Operația nu a reușit (${response.status}).`);
    error.status = response.status;
    if (networkMode && response.status === 409 && state.run) window.MiniTNNetwork.conflict(async () => {
      const latest = await api(`/api/runs/${encodeURIComponent(state.run.id)}`);
      await loadBootstrap(); setRun(latest.run || latest); clearError();
    });
    throw error;
  }
  const updated = data?.run || data;
  if (networkMode && updated?.id === state.run?.id && updated._revision != null) state.run._revision = updated._revision;
  return data;
}

function showError(message) { $('global-error').textContent = message; $('global-error').hidden = false; }
function clearError() { $('global-error').hidden = true; }
function toast(message) {
  clearTimeout(state.toastTimer); $('toast').textContent = message; $('toast').hidden = false;
  state.toastTimer = setTimeout(() => $('toast').hidden = true, 6500);
}
function normalizeProduct(product) {
  return { ...product, id: product.id ?? product.CODE, code: product.code ?? product.PRODUCTCODE ?? '',
    name: product.name ?? product.NAME ?? '', parent_id: product.parent_id ?? product.PARENTCODE,
    unit_id: product.unit_id ?? product.UNITOFMEASURE };
}
const folderById = id => (state.bootstrap?.product_folders || []).find(folder => String(folder.id) === String(id));
const folderPath = folder => folder?.full_path || folder?.path || (folder?.path_names || []).join(' / ') || folder?.name || '';
function productFolderPath(product) {
  return product.folder_path || folderPath(folderById(product.parent_id)) || 'Fără grupă';
}
function catalogueTree() {
  if (state.bootstrap?.catalog_tree) return state.bootstrap.catalog_tree;
  const folders = state.bootstrap?.product_folders || [];
  const nodes = new Map(folders.map(folder => [String(folder.id), { ...folder, children: [] }]));
  const roots = [];
  for (const folder of nodes.values()) {
    const parent = nodes.get(String(folder.parent_id));
    if (parent && parent.id !== folder.id) parent.children.push(folder); else roots.push(folder);
  }
  return roots;
}
function descendantIds(folderId) {
  const result = new Set([String(folderId)]), pending = [folderId];
  while (pending.length) {
    const id = pending.shift();
    for (const folder of state.bootstrap?.product_folders || []) {
      if (String(folder.parent_id) === String(id) && !result.has(String(folder.id))) {
        result.add(String(folder.id)); pending.push(folder.id);
      }
    }
  }
  return result;
}
function productsInFolder(folderId, query = '') {
  const ids = folderId != null && folderId !== 'unfiled' ? descendantIds(folderId) : null;
  return (state.bootstrap?.products || []).filter(product =>
    (folderId == null || folderId === 'unfiled' ? folderId == null || product.parent_id == null : ids.has(String(product.parent_id))) &&
    (!query || `${product.code} ${product.name} ${productFolderPath(product)}`.toLocaleLowerCase().includes(query)));
}
function renderCategoryTree(elementId, selectedId, onSelect) {
  const count = state.bootstrap?.products.length || 0;
  let html = `<div class="tree-row${selectedId == null ? ' active' : ''}"><span class="tree-spacer"></span><button class="tree-label" data-folder-id="all" role="treeitem" aria-selected="${selectedId == null}"><span class="folder-icon"></span><span>Toate produsele</span><span class="tree-count">${count}</span></button></div>`;
  const walk = (nodes, depth = 0, visited = new Set()) => {
    for (const node of nodes) {
      if (visited.has(String(node.id))) continue;
      const nextVisited = new Set(visited); nextVisited.add(String(node.id));
      const children = node.children || [], collapsed = state.collapsedFolders.has(String(node.id));
      const total = node.product_count_total ?? productsInFolder(node.id).length;
      html += `<div class="tree-row${String(selectedId) === String(node.id) ? ' active' : ''}" data-depth="${depth}">${children.length ? `<button class="tree-toggle" data-toggle-folder="${esc(node.id)}" aria-label="${collapsed ? 'Extinde' : 'Restrânge'} ${esc(node.name)}" aria-expanded="${!collapsed}">${collapsed ? '▸' : '▾'}</button>` : '<span class="tree-spacer"></span>'}<button class="tree-label" data-folder-id="${esc(node.id)}" role="treeitem" aria-level="${depth + 1}" aria-selected="${String(selectedId) === String(node.id)}" title="${esc(folderPath(node))}"><span class="folder-icon"></span><span>${esc(node.name)}</span><span class="tree-count">${total}</span></button></div>`;
      if (!collapsed) walk(children, depth + 1, nextVisited);
    }
  };
  walk(catalogueTree());
  const unfiled = state.bootstrap?.products.filter(product => product.parent_id == null).length || 0;
  if (unfiled) html += `<div class="tree-row${selectedId === 'unfiled' ? ' active' : ''}"><span class="tree-spacer"></span><button class="tree-label" data-folder-id="unfiled" role="treeitem" aria-selected="${selectedId === 'unfiled'}"><span class="folder-icon"></span><span>Fără grupă</span><span class="tree-count">${unfiled}</span></button></div>`;
  const element = $(elementId), scroll = element.scrollTop;
  element.innerHTML = html; element.scrollTop = scroll;
  element.querySelectorAll('[data-depth]').forEach(row => row.style.paddingLeft = `${Number(row.dataset.depth) * 13}px`);
  element.querySelectorAll('[data-folder-id]').forEach(button => button.addEventListener('click', () => {
    const key = button.dataset.folderId;
    onSelect(key === 'all' ? null : key);
    $(elementId).querySelector(`[data-folder-id="${key}"]`)?.focus({ preventScroll: true });
  }));
  element.querySelectorAll('[data-toggle-folder]').forEach(button => button.addEventListener('click', () => {
    const key = button.dataset.toggleFolder;
    if (state.collapsedFolders.has(key)) state.collapsedFolders.delete(key); else state.collapsedFolders.add(key);
    renderCategoryTree(elementId, selectedId, onSelect);
  }));
  element.onkeydown = event => {
    const focused = document.activeElement;
    if (!focused?.hasAttribute('data-folder-id')) return;
    const labels = [...element.querySelectorAll('[data-folder-id]')], index = labels.indexOf(focused);
    if (event.key === 'ArrowDown' || event.key === 'ArrowUp') {
      event.preventDefault();
      labels[Math.max(0, Math.min(labels.length - 1, index + (event.key === 'ArrowDown' ? 1 : -1)))]?.focus();
    } else if (event.key === 'ArrowRight' || event.key === 'ArrowLeft') {
      const key = focused.dataset.folderId, toggle = focused.closest('.tree-row')?.querySelector('[data-toggle-folder]');
      if (!toggle) return;
      const collapsed = state.collapsedFolders.has(key);
      if (event.key === 'ArrowRight' && collapsed || event.key === 'ArrowLeft' && !collapsed) {
        event.preventDefault(); toggle.click();
        element.querySelector(`[data-folder-id="${key}"]`)?.focus();
      }
    }
  };
}
function selectedFolderLabel(id) { return id == null ? 'Toate produsele' : id === 'unfiled' ? 'Fără grupă' : folderPath(folderById(id)); }
function renderCatalogueStatus() {
  const integrity = state.bootstrap?.catalog_integrity || {};
  const productCount = integrity.product_count ?? state.bootstrap?.products?.length ?? 0;
  const folderCount = integrity.folder_count ?? state.bootstrap?.product_folders?.length ?? 0;
  const text = `${productCount} produse · ${folderCount} categorii`;
  $('catalog-source-label').textContent = `${state.bootstrap?.database?.label || 'Baza TN'} · ${text}`;
  if ($('dashboard-products')) $('dashboard-products').textContent = productCount;
  if ($('dashboard-categories')) $('dashboard-categories').textContent = folderCount;
  if ($('dashboard-suppliers')) $('dashboard-suppliers').textContent = state.bootstrap?.suppliers?.length || 0;
  const errors = integrity.errors || [];
  $('catalog-integrity-warning').hidden = !errors.length;
  $('catalog-integrity-warning').textContent = errors.map(error => typeof error === 'string' ? error : error.message || JSON.stringify(error)).join(' ');
}
function refreshProductCreationOptions() {
  const folderValue = $('new-product-folder').value, unitValue = $('new-product-unit').value, typeValue = $('new-product-type').value;
  const folders = state.bootstrap?.product_folders || [];
  const choices = folders.filter(folder => !folder.disabled && folder.hierarchy_valid !== false || String(folder.id) === folderValue);
  $('new-product-folder').innerHTML = '<option value="">Fără grupă</option>' + choices.map(folder =>
    `<option value="${esc(folder.id)}">${esc(folderPath(folder))}${folder.disabled ? ' · dezactivată' : ''}</option>`).join('');
  $('new-product-folder').value = folderValue || '';
  const units = state.bootstrap?.units?.length ? state.bootstrap.units : [{ id: 1, name: 'buc.' }];
  $('new-product-unit').innerHTML = units.map(unit => `<option value="${esc(unit.id ?? unit.CODE)}">${esc(unit.name ?? unit.NAME)}</option>`).join('');
  $('new-product-unit').value = unitValue || '1';
  $('new-product-type').innerHTML = '<option value="">Implicit pentru grupa TN</option>' + (state.bootstrap?.product_types || []).map(type =>
    `<option value="${esc(type.id ?? type.CODE)}">${esc(type.name ?? type.NAME)}</option>`).join('');
  $('new-product-type').value = typeValue || '';
}
function mergeCatalogData(catalog) {
  if (!catalog || !state.bootstrap) return;
  for (const key of ['products', 'product_folders', 'catalog_tree', 'catalog_integrity', 'unfiled_products', 'product_types', 'vat_percents'])
    if (catalog[key] != null) state.bootstrap[key] = key === 'products' ? catalog[key].map(normalizeProduct) : catalog[key];
  refreshProductCreationOptions(); renderCatalogueStatus();
  if ($('catalog-dialog').open) renderCatalogBrowser();
  if ($('product-dialog').open) renderCatalog();
}
async function loadBootstrap() {
  const boot = await api('/api/bootstrap');
  boot.products = (boot.products || []).map(normalizeProduct);
  boot.suppliers = (boot.suppliers || []).map(supplier => ({ ...supplier,
    id: supplier.id ?? supplier.CODE, name: supplier.name ?? supplier.NAME }));
  state.bootstrap = boot;
  const selectedSupplier = $('supplier-input').value;
  $('supplier-input').innerHTML = '<option value="">Detectare automată</option>' + boot.suppliers.map(supplier =>
    `<option value="${esc(supplier.id)}">${esc(supplier.name)}</option>`).join('');
  $('supplier-input').value = selectedSupplier;
  $('cash-label').textContent = boot.config?.cash_account_name || 'Casa USD';
  const isCopy = boot.database?.is_working_copy !== false;
  const label = isCopy ? 'Copie de lucru' : (boot.database?.label || 'Bază TN selectată');
  $('database-label').textContent = label;
  $('database-label').parentElement.title = boot.database?.path || label;
  document.querySelectorAll('.database-dot').forEach(dot => dot.classList.toggle('live', !isCopy));
  renderRecentRuns();
  window.MiniVerificariHistory?.refresh();
  refreshProductCreationOptions();
  $('new-product-code').maxLength = boot.config?.product_code_max_length || 25;
  $('new-product-name').maxLength = boot.config?.product_name_max_length || 250;
  $('analyze-button').disabled = !state.file || state.busy;
  renderCatalogueStatus();
  if ($('catalog-dialog').open) renderCatalogBrowser();
  return boot;
}

function renderRecentRuns() {
  const runs = state.bootstrap?.runs || [];
  $('recent-section').hidden = !runs.length;
  $('recent-runs').innerHTML = runs.slice(0, 6).map(run => {
    const supplier = typeof run.supplier === 'object' ? run.supplier.name : run.supplier;
    let timestamp = '';
    if (run.created_at) {
      const time = new Date(run.created_at);
      if (!Number.isNaN(time.getTime())) timestamp = time.toLocaleString('ro-RO', { day: '2-digit', month: '2-digit', hour: '2-digit', minute: '2-digit' });
    }
    return `<button class="recent-run" data-run-id="${esc(run.id)}"><strong>${esc(run.filename || run.source?.filename || 'Bilanț')}</strong><small>${esc([supplier, timestamp].filter(Boolean).join(' · '))}</small></button>`;
  }).join('');
  $('recent-runs').querySelectorAll('[data-run-id]').forEach(button => button.addEventListener('click', async () => {
    try {
      clearError(); await saveDraft(false);
      const run = await api(`/api/runs/${encodeURIComponent(button.dataset.runId)}`);
      setRun(run.run || run);
    } catch (error) { showError(error.message); }
  }));
}

function setFile(file) {
  if (!file) return;
  if (!/\.(xls|xlsx)$/i.test(file.name)) { showError('Alege un fișier Excel cu extensia .xls sau .xlsx.'); return; }
  if (file.size > 20 * 1024 * 1024) { showError('Fișierul depășește limita de 20 MB.'); return; }
  clearError(); state.file = file;
  $('file-name').textContent = file.name;
  $('file-meta').textContent = `${Math.max(1, Math.ceil(file.size / 1024))} KB · apasă pentru a schimba`;
  $('dropzone').classList.add('has-file');
  $('analyze-button').disabled = state.busy || !state.bootstrap;
}
async function fileToBase64(file) {
  if (file.content_base64) return file.content_base64;
  const bytes = new Uint8Array(await file.arrayBuffer());
  let binary = '';
  for (let index = 0; index < bytes.length; index += 32768)
    binary += String.fromCharCode(...bytes.subarray(index, index + 32768));
  return btoa(binary);
}
async function chooseStatementFile() {
  if (window.pywebview?.api?.choose_statement) {
    try {
      const chosen = await window.pywebview.api.choose_statement();
      if (chosen) setFile({ name: chosen.filename, size: Math.floor(chosen.content_base64.length * .75), content_base64: chosen.content_base64 });
    } catch (error) { showError(error.message || 'Fișierul nu a putut fi ales.'); }
  } else $('file-input').click();
}
async function analyzeFile() {
  if (!state.file || state.busy) return;
  const selectedFile = state.file;
  state.busy = true; clearError(); $('analyze-button').disabled = true; $('analyze-progress').hidden = false;
  try {
    await saveDraft(false);
    const run = await api('/api/analyze', { method: 'POST', body: JSON.stringify({ filename: selectedFile.name,
      content_base64: await fileToBase64(selectedFile), supplier_id: $('supplier-input').value ? Number($('supplier-input').value) : null }) });
    setRun(run.run || run); state.analyzedFile = selectedFile; await loadBootstrap(); toast('Bilanțul a fost analizat. Verifică documentele și produsele propuse.');
  } catch (error) { showError(error.message); }
  finally { state.busy = false; $('analyze-button').disabled = !state.file; $('analyze-progress').hidden = true; }
}

function setRun(run) {
  if (!run || !Array.isArray(run.documents)) throw new Error('Analiza nu conține lista de documente așteptată.');
  clearTimeout(state.saveTimer); state.run = run; state.dirty = false; state.refreshRequired = Boolean(run.refresh_required); state.filter = 'actions'; state.search = '';
  run.documents.forEach(doc => {
    doc.lines ||= []; doc.notes ||= [];
    if (!['new', 'update'].includes(doc.status)) doc.selected = false;
    doc.lines.forEach(line => { line.unit_factor ||= '1'; line.create_product ||= null; });
  });
  state.activeDocumentId = run.documents.find(doc => ['new', 'update', 'review'].includes(doc.status))?.id || run.documents[0]?.id || null;
  $('document-search').value = ''; $('welcome').hidden = true; $('analysis').hidden = false;
  setNavigation('nav-import');
  $('save-state').textContent = state.refreshRequired ? 'Reanalizare necesară' : 'Pregătire salvată';
  renderAnalysis();
}

function selectionStats() {
  const docs = selectedDocuments();
  let projection = cents(state.run?.summary?.current_balance_usd || 0), incoming = 0, payments = 0, correction = 0;
  const counts = { new: 0, update: 0, receipt: 0, payment: 0, return: 0 };
  for (const doc of docs) {
    counts[doc.status]++; counts[doc.kind]++;
    const signed = signedAmount(doc);
    if (doc.status === 'update') {
      const old = cents(doc.existing_amount_usd || 0) * (doc.kind === 'receipt' ? 1 : -1);
      correction += signed - old; projection += signed - old;
    } else {
      projection += signed;
      if (doc.kind === 'receipt') incoming += signed;
      else if (doc.kind === 'payment') payments += -signed;
    }
  }
  return { docs, projection, incoming, payments, correction, counts,
    difference: projection - cents(state.run?.source?.closing_usd ?? state.run?.summary?.expected_balance_usd ?? 0),
    pendingLines: docs.flatMap(doc => doc.lines).filter(line => !line.product_id && !line.create_product),
    newProducts: new Map(docs.flatMap(doc => doc.lines).filter(line => line.create_product).map(line => [String(line.create_product.code).toLocaleLowerCase(), line.create_product])) };
}

function documentIssues(doc) {
  const issues = [];
  if (!doc.date || !/^\d{4}-\d{2}-\d{2}$/.test(doc.date)) issues.push('Alege data documentului.');
  if (!Number.isFinite(cents(doc.amount_usd)) || cents(doc.amount_usd) <= 0) issues.push('Suma documentului trebuie să fie pozitivă.');
  if (doc.kind === 'return' && doc.status === 'new') issues.push('Returul nou necesită verificare separată înainte de import.');
  if (doc.kind !== 'payment') {
    if (!doc.lines.length) issues.push('Documentul nu are produse.');
    let total = 0;
    for (const [index, line] of doc.lines.entries()) {
      if (!Number.isFinite(Number(line.quantity)) || Number(line.quantity) <= 0) issues.push(`Poziția ${index + 1}: cantitate invalidă.`);
      if (!Number.isFinite(Number(line.unit_factor)) || Number(line.unit_factor) <= 0) issues.push(`Poziția ${index + 1}: coeficient invalid.`);
      const amount = cents(line.amount_usd);
      if (!Number.isFinite(amount) || amount < 0) issues.push(`Poziția ${index + 1}: sumă invalidă.`);
      else total += amount;
      if (!line.product_id && !line.create_product) issues.push(`Poziția ${index + 1}: alege produsul din nomenclator.`);
      if (line.create_product && (!line.create_product.code?.trim() || !line.create_product.name?.trim()))
        issues.push(`Poziția ${index + 1}: produsul nou nu are cod și denumire.`);
    }
    if (total !== cents(doc.amount_usd)) issues.push(`Suma pozițiilor (${money(total / 100)} USD) diferă de suma documentului (${money(doc.amount_usd)} USD).`);
  }
  if (doc.status === 'update' && doc.existing_id == null) issues.push('Nu este identificat documentul TN de redactat.');
  if (doc.status === 'update' && isGrouped(doc)) issues.push('Documentul TN grupează mai multe facturi; redactarea izolată nu poate fi aplicată.');
  return [...new Set(issues)];
}

function renderAnalysis() {
  const run = state.run;
  $('analysis-period').textContent = `${dateLabel(run.source.period_start)} — ${dateLabel(run.source.period_end)}`;
  $('analysis-title').textContent = run.supplier?.name || 'Bilanț furnizor';
  $('analysis-file').textContent = `${run.source.filename} · ${run.documents.length} documente · ${state.bootstrap?.config?.cash_account_name || 'Casa USD'}`;
  renderWarnings(); renderSummary(); renderTabs(); renderDocuments(); renderDetail();
}
function renderWarnings() {
  const warnings = state.run.warnings || [];
  $('warnings').hidden = !warnings.length && !state.refreshRequired;
  $('warnings').innerHTML = `${state.refreshRequired ? '<p><strong>Reanalizare necesară.</strong> Reîncarcă bilanțul pentru a verifica baza actualizată.</p>' : ''}${warnings.length ? `<details><summary>${warnings.length} observații de verificat</summary><ul>${warnings.map(warning => `<li>${esc(typeof warning === 'string' ? warning : warning.message)}</li>`).join('')}</ul></details>` : ''}`;
}
function renderSummary() {
  const stats = selectionStats();
  const target = state.run.source.closing_usd ?? state.run.summary.expected_balance_usd;
  $('summary-strip').innerHTML = `<div class="summary-cell"><span class="label">Sold în TN</span><span class="value">${money(state.run.summary.current_balance_usd)} <small>USD</small></span></div><div class="summary-cell"><span class="label">Sold bilanț</span><span class="value">${money(target)} <small>USD</small></span></div><div class="summary-cell"><span class="label">După import</span><span class="value">${money(stats.projection / 100)} <small>USD</small></span></div><div class="summary-cell difference-cell ${stats.difference === 0 ? 'good' : 'warn'}"><span class="label">Diferență</span><span class="value">${money(stats.difference / 100)} <small>USD</small></span><span class="caption">${stats.difference === 0 ? 'Sold verificat' : 'De reconciliat'}</span></div>`;
  $('selection-summary').textContent = stats.docs.length ? `${stats.docs.length} documente selectate: ${stats.counts.new} noi, ${stats.counts.update} de redactat` : 'Niciun document selectat pentru import';
  const pending = stats.pendingLines.length;
  $('selection-detail').textContent = pending ? `${pending} ${pending === 1 ? 'poziție fără produs' : 'poziții fără produs'}` : `Intrări ${money(stats.incoming / 100)} USD · Plăți ${money(stats.payments / 100)} USD${stats.newProducts.size ? ` · ${stats.newProducts.size} produse noi` : ''}`;
  if (state.refreshRequired) {
    $('selection-summary').textContent = 'Reanalizare necesară';
    $('selection-detail').textContent = 'Reîncarcă bilanțul pentru lista actualizată.';
  }
  $('apply-button').disabled = !stats.docs.length || state.applying || state.catalogSaving || state.refreshRequired;
}
function renderTabs() {
  const docs = state.run.documents;
  const options = [{ id: 'actions', label: 'De operat', count: docs.filter(doc => ['new', 'update', 'review'].includes(doc.status)).length },
    { id: 'new', label: 'Noi', count: docs.filter(doc => doc.status === 'new').length },
    { id: 'update', label: 'Redactări', count: docs.filter(doc => doc.status === 'update').length },
    { id: 'review', label: 'De verificat', count: docs.filter(doc => doc.status === 'review').length },
    { id: 'matched', label: 'Existente', count: docs.filter(doc => doc.status === 'matched').length },
    { id: 'all', label: 'Toate', count: docs.length }];
  $('status-tabs').innerHTML = options.map(option => `<button role="tab" class="tab${state.filter === option.id ? ' active' : ''}" aria-selected="${state.filter === option.id}" data-filter="${option.id}">${option.label}<strong>${option.count}</strong></button>`).join('');
  $('status-tabs').querySelectorAll('[data-filter]').forEach(button => button.addEventListener('click', () => {
    state.filter = button.dataset.filter; renderTabs(); renderDocuments();
  }));
}
function visibleDocuments() {
  return state.run.documents.filter(doc => {
    if (state.filter === 'actions' && !['new', 'update', 'review'].includes(doc.status)) return false;
    if (!['all', 'actions'].includes(state.filter) && doc.status !== state.filter) return false;
    if (!state.search) return true;
    return [doc.source_number, doc.date, doc.amount_usd, ...doc.lines.flatMap(line => [line.name, line.article,
      line.create_product?.name, productById(line.product_id)?.name, productById(line.product_id)?.code])]
      .filter(Boolean).join(' ').toLocaleLowerCase().includes(state.search);
  });
}
function renderDocuments() {
  const docs = visibleDocuments();
  $('visible-count').textContent = `${docs.length} documente`;
  $('filter-empty').hidden = docs.length !== 0;
  $('document-body').innerHTML = docs.map(doc => `<tr tabindex="0" class="document-row${doc.id === state.activeDocumentId ? ' active' : ''}" data-document-id="${esc(doc.id)}" aria-selected="${doc.id === state.activeDocumentId}"><td class="checkbox-cell"><input type="checkbox" data-select-id="${esc(doc.id)}" aria-label="Selectează ${esc(shortKinds[doc.kind])} ${esc(doc.source_number)}" ${doc.selected ? 'checked' : ''} ${!['new', 'update'].includes(doc.status) ? 'disabled' : ''}></td><td><span class="doc-number">${esc(shortKinds[doc.kind] || doc.kind)} ${esc(doc.source_number)}</span><span class="doc-secondary">${dateLabel(doc.date)}${doc.existing_id != null ? ` · TN #${esc(doc.existing_id)}` : ''}</span></td><td class="num">${doc.kind === 'payment' || doc.kind === 'return' ? '−' : ''}${money(doc.amount_usd)}</td><td><span class="status-label ${esc(doc.status)}">${esc(statusLabels[doc.status] || doc.status)}</span></td></tr>`).join('');
  $('document-body').querySelectorAll('[data-document-id]').forEach(row => {
    const activate = () => { state.activeDocumentId = row.dataset.documentId; renderDocuments(); renderDetail(); };
    row.addEventListener('click', event => { if (event.target.tagName !== 'INPUT') activate(); });
    row.addEventListener('keydown', event => { if (event.target.tagName !== 'INPUT' && (event.key === 'Enter' || event.key === ' ')) { event.preventDefault(); activate(); } });
  });
  $('document-body').querySelectorAll('[data-select-id]').forEach(input => input.addEventListener('change', () => {
    getDocument(input.dataset.selectId).selected = input.checked; changed(); renderSummary(); updateSelectAll();
  }));
  updateSelectAll();
}
function updateSelectAll() {
  const eligible = visibleDocuments().filter(doc => ['new', 'update'].includes(doc.status));
  const count = eligible.filter(doc => doc.selected).length;
  $('select-all').disabled = !eligible.length;
  $('select-all').checked = !!eligible.length && count === eligible.length;
  $('select-all').indeterminate = count > 0 && count < eligible.length;
}

function renderDetail() {
  const doc = getDocument(state.activeDocumentId);
  if (!doc) { $('document-detail').innerHTML = '<div class="detail-empty">Alege un document din listă pentru a vedea produsele și valorile lui.</div>'; return; }
  const editable = ['new', 'update'].includes(doc.status);
  const grouped = isGrouped(doc);
  const notes = [...(doc.notes || [])];
  if (doc.status === 'update') notes.unshift(doc.kind === 'receipt'
    ? 'Cantitățile recepționate se păstrează. Completează valorile și pozițiile lipsă.'
    : 'Se modifică valoarea; data existentă se păstrează.');
  if (doc.status === 'matched' && grouped) notes.unshift('TN grupează mai multe facturi în această intrare.');
  if (doc.status === 'matched' && doc.kind === 'payment') notes.unshift('Plată deja înregistrată în TN.');
  if (doc.existing_date && doc.existing_date !== doc.date) notes.push(`Data existentă în TN este ${dateLabel(doc.existing_date)}. Schimbarea datei poate modifica istoricul stocului.`);
  const headerAction = doc.status === 'matched' && !grouped ? '<button id="edit-existing" class="button">Redactează</button>' : doc.status === 'update' && doc._original_status === 'matched' && doc.selected ? '<button id="cancel-edit-existing" class="button">Exclude redactarea</button>' : '';
  const issueMessages = editable ? documentIssues(doc) : [];
  $('document-detail').innerHTML = `<div class="detail-header"><div><span class="status-label ${esc(doc.status)}">${esc(statusLabels[doc.status])}</span><h3>${esc(kindLabels[doc.kind] || doc.kind)} ${esc(doc.source_number)}</h3><span class="small">${doc.existing_id != null ? `Document TN #${esc(doc.existing_id)}` : 'Document nou propus'}</span></div>${headerAction}</div>${notes.length ? `<div class="detail-note${doc.status === 'matched' ? ' info' : ''}">${notes.map(note => `<p>${esc(typeof note === 'object' ? note.message : note)}</p>`).join('')}</div>` : ''}${doc.status === 'review' ? `<div class="review-choice">${doc.existing_id != null && !grouped ? '<button id="review-as-update" class="button">Redactează documentul existent</button>' : ''}<button id="review-as-new" class="button">Pregătește ca document nou</button></div>` : ''}<div class="detail-fields"><label>${doc.status === 'update' ? 'Data în TN (se păstrează)' : 'Data documentului'}<input type="date" id="document-date" value="${esc(doc.status === 'update' && doc.existing_date ? doc.existing_date : doc.date)}" ${!editable || doc.status === 'update' ? 'disabled' : ''}></label><label>${doc.kind === 'payment' ? 'Ieșire din Casa USD' : 'Suma documentului'}<input type="number" id="document-amount" value="${esc(doc.amount_usd)}" min="0.01" step="0.01" ${!editable || doc.kind !== 'payment' ? 'disabled' : ''}></label></div>${doc.kind === 'payment' ? `<div class="detail-note info">Plata se înregistrează în USD din <strong>${esc(state.bootstrap?.config?.cash_account_name || 'Casa USD')}</strong>.</div>` : `<div class="detail-heading"><span>PRODUSE DIN DOCUMENT</span><span>${doc.lines.length} poziții</span></div>${doc.lines.map((line, index) => lineMarkup(doc, line, index, editable)).join('')}<div class="detail-total"><span>Total produse</span><span>${money(doc.lines.reduce((sum, line) => sum + cents(line.amount_usd), 0) / 100)} USD</span></div>`}${issueMessages.length ? `<div class="detail-validation">${esc(issueMessages[0])}${issueMessages.length > 1 ? ` (+${issueMessages.length - 1} verificări)` : ''}</div>` : ''}<div class="detail-source">${esc(state.run.source.filename)} · rând ${esc(doc.source_row)}${doc.contract_id != null ? ` · contract TN ${esc(doc.contract_id)}` : ''}</div>`;
  $('document-date').addEventListener('change', event => { doc.date = event.target.value; changed(); renderDocuments(); renderSummary(); });
  $('document-amount').addEventListener('change', event => { doc.amount_usd = canonicalMoney(event.target.value); changed(); renderSummary(); renderDocuments(); renderDetail(); });
  if ($('edit-existing')) $('edit-existing').addEventListener('click', () => activateUpdate(doc));
  if ($('cancel-edit-existing')) $('cancel-edit-existing').addEventListener('click', () => {
    doc.selected = false; changed(); renderAnalysis();
  });
  if ($('review-as-update')) $('review-as-update').addEventListener('click', () => activateUpdate(doc));
  if ($('review-as-new')) $('review-as-new').addEventListener('click', () => {
    doc._original_status = 'review'; doc._review_existing_id = doc.existing_id;
    doc.status = 'new'; doc.existing_id = null; doc.existing_journal_id = null; doc.selected = true;
    doc.lines.forEach(line => line.existing_line_no = null); changed(); renderAnalysis();
  });
  $('document-detail').querySelectorAll('[data-line-field]').forEach(input => input.addEventListener('change', () => {
    const line = getLine(doc.id, input.dataset.lineId);
    line[input.dataset.lineField] = input.dataset.lineField === 'amount_usd' ? canonicalMoney(input.value) : input.value.replace(',', '.');
    const localQty = Number(line.quantity) * Number(line.unit_factor || 1);
    line.unit_price_usd = localQty > 0 ? (Number(line.amount_usd) / localQty).toFixed(8) : '0';
    if (input.dataset.lineField === 'amount_usd') doc.amount_usd = amountString(doc.lines.reduce((sum, item) => sum + cents(item.amount_usd), 0));
    changed(); renderSummary(); renderDocuments(); renderDetail();
  }));
  $('document-detail').querySelectorAll('[data-map-line]').forEach(button => button.addEventListener('click', () => openMapping(doc.id, button.dataset.mapLine)));
}

function canonicalMoney(value) {
  const number = cents(value);
  return Number.isFinite(number) ? amountString(number) : String(value);
}
function activateUpdate(doc) {
  doc._original_status ||= doc.status; doc.status = 'update'; doc.selected = true;
  if (doc.existing_amount_usd == null) doc.existing_amount_usd = doc.amount_usd;
  changed(); renderAnalysis();
}
function lineMarkup(doc, line, index, editable) {
  const existingLineLocked = doc.status === 'update' && line.existing_line_no != null;
  const product = productById(line.product_id);
  const pending = line.create_product;
  const label = pending ? `${pending.code} · ${pending.name}` : product ? `${product.code} · ${product.name}` : 'Alege produsul';
  const totalQuantity = Number(line.quantity) * Number(line.unit_factor || 1);
  const price = totalQuantity > 0 ? Number(line.amount_usd) / totalQuantity : 0;
  const factor = Number(line.unit_factor || 1);
  return `<div class="product-line"><div class="source-line-meta"><span class="code">${index + 1}. ${esc(line.article)}</span>${pending ? '<span class="new-product-tag">Produs nou pregătit</span>' : line.existing_line_no != null ? '<span class="readonly-badge">Poziție TN existentă</span>' : ''}</div><p class="source-name">${esc(line.name)}</p><div class="line-amounts"><label>Cantitate<input type="number" min="0.000001" step="any" value="${esc(line.quantity)}" data-line-field="quantity" data-line-id="${esc(line.id)}" ${!editable || existingLineLocked ? 'disabled' : ''}></label><label>Sumă USD<input type="number" min="0" step="0.01" value="${esc(line.amount_usd)}" data-line-field="amount_usd" data-line-id="${esc(line.id)}" ${!editable ? 'disabled' : ''}></label><label>Coef. unitate<input type="number" min="0.000001" step="any" value="${esc(line.unit_factor || '1')}" data-line-field="unit_factor" data-line-id="${esc(line.id)}" ${!editable || existingLineLocked ? 'disabled' : ''}></label></div><div class="line-unitprice">${factor !== 1 ? `${money(totalQuantity)} unități TN · ` : ''}Preț calculat: ${price.toLocaleString('ro-RO', { minimumFractionDigits: 2, maximumFractionDigits: 6 })} USD</div><button class="product-map-button${!product && !pending ? ' unmapped' : ''}" data-map-line="${esc(line.id)}" ${!editable || existingLineLocked ? 'disabled' : ''}><span class="map-label"><strong>${esc(label)}</strong><small>${pending ? 'Se va crea la aplicare' : existingLineLocked ? 'Produs deja recepționat; se păstrează' : product ? 'Produs ales din nomenclatorul TN' : 'Asociere necesară înainte de aplicare'}</small></span><span class="map-chevron" aria-hidden="true">⌕</span></button>${factor !== 1 ? '<p class="receipt-note">Coeficientul transformă cantitatea din bilanț în unitatea produsului TN.</p>' : ''}</div>`;
}

function changed() {
  state.dirty = true; $('save-state').textContent = 'Modificări nesalvate';
  clearTimeout(state.saveTimer);
  state.saveTimer = setTimeout(() => saveDraft(false).catch(() => {}), 1100);
}
async function saveDraft(showToast = true) {
  if (state.savePromise) {
    try { await state.savePromise; } catch { /* A later save may safely retry the latest draft. */ }
  }
  if (!state.run || !state.dirty) { if (showToast && state.run) toast('Pregătirea este deja salvată.'); return; }
  clearTimeout(state.saveTimer);
  const runId = state.run.id;
  const serialized = JSON.stringify({ documents: state.run.documents });
  $('save-state').textContent = 'Se salvează…'; $('save-draft').disabled = true;
  try {
    state.savePromise = api(`/api/runs/${encodeURIComponent(runId)}/draft`, { method: 'POST', body: serialized });
    await state.savePromise;
    if (state.run?.id === runId && JSON.stringify({ documents: state.run.documents }) === serialized) {
      state.dirty = false; $('save-state').textContent = 'Pregătire salvată';
    }
    if (showToast) toast('Selecția și asocierile de produse au fost salvate.');
  } catch (error) {
    $('save-state').textContent = 'Salvarea nu a reușit';
    if (showToast) showError(error.message);
    throw error;
  } finally { state.savePromise = null; $('save-draft').disabled = false; }
}

function openMapping(docId, lineId) {
  const line = getLine(docId, lineId);
  if (!line) return;
  state.mapping = { docId, lineId, suggestionRequest: 0, suggestionsLoaded: !!line.create_product,
    codeEdited: false, nameEdited: !!line.create_product, codeVersion: 0, nameVersion: 0,
    folderEdited: !!line.create_product || line.product_id != null, folderVersion: 0,
    autoCode: line.create_product?.auto_code ?? !line.create_product };
  state.mappingFolder = line.create_product?.parent_id ?? productById(line.product_id)?.parent_id ?? null;
  $('mapping-source-article').textContent = line.article;
  $('mapping-source-name').textContent = line.name;
  $('product-search').value = '';
  $('new-product-code').value = line.create_product?.code || '';
  $('new-product-name').value = line.create_product?.name || '';
  $('new-product-folder').value = line.create_product?.parent_id ?? state.mappingFolder ?? '';
  $('new-product-unit').value = line.create_product?.unit_id || 1;
  $('new-product-type').value = line.create_product?.product_type ?? '';
  $('new-product-serial').checked = line.create_product?.with_serial ?? true;
  $('product-suggestion-status').textContent = '';
  $('new-product-code-hint').textContent = state.mapping.autoCode ? 'Următorul cod liber · PRO0652…' : 'Cod pregătit';
  $('prepare-new-product').disabled = false;
  $('new-product-error').hidden = true; $('repeat-mapping').checked = true;
  updateGroupDefaults(!line.create_product); updateNameLength(); showProductPane('catalog'); renderCatalog();
  $('product-dialog').showModal(); $('product-search').focus();
}
function showProductPane(name) {
  $('catalog-pane').hidden = name !== 'catalog'; $('new-product-pane').hidden = name !== 'new';
  $('catalog-tab').classList.toggle('active', name === 'catalog'); $('new-product-tab').classList.toggle('active', name === 'new');
  if (name === 'new' && state.mapping && !state.mapping.suggestionsLoaded && !state.mapping.suggestionPending)
    requestProductSuggestion();
}

async function requestProductSuggestion({ forceName = false, refreshCode = false, preserveName = false } = {}) {
  const mapping = state.mapping;
  const line = getLine(mapping?.docId, mapping?.lineId);
  if (!mapping || !line || !$('product-dialog').open) return;
  const request = ++mapping.suggestionRequest;
  const codeVersion = mapping.codeVersion, nameVersion = mapping.nameVersion, folderVersion = mapping.folderVersion;
  const updateCode = refreshCode || !$('new-product-code').value.trim();
  const updateName = !preserveName && (forceName || !mapping.nameEdited);
  const replaced = new Set(mappingTargets());
  const reserved = (state.run?.documents || []).flatMap(doc => doc.lines || [])
    .filter(item => !replaced.has(item)).map(item => item.create_product?.code).filter(Boolean);
  mapping.suggestionPending = true;
  $('product-suggestion-status').textContent = 'Se generează propunerea…';
  $('new-product-error').hidden = true;
  $('prepare-new-product').disabled = true;
  try {
    const proposal = await api('/api/products/suggest', { method: 'POST', body: JSON.stringify({
      source_name: line.name,
      parent_id: $('new-product-folder').value ? Number($('new-product-folder').value) : null,
      infer_category: !mapping.folderEdited,
      reserved_codes: reserved,
    }) });
    if (state.mapping !== mapping || request !== mapping.suggestionRequest || !$('product-dialog').open) return;
    if (!mapping.folderEdited && mapping.folderVersion === folderVersion) {
      const categoryId = proposal.parent_id ?? proposal.category?.parent_id ?? null;
      const folder = folderById(categoryId);
      if (folder && !folder.disabled && folder.hierarchy_valid !== false) {
        $('new-product-folder').value = folder.id; state.mappingFolder = folder.id;
        updateGroupDefaults(true);
        $('new-product-category-path').textContent = `Categorie propusă: ${folderPath(folder)}`;
        renderCatalog();
      } else if (!categoryId) {
        $('new-product-category-path').textContent = proposal.category_reason || proposal.category?.reason || 'Alege categoria potrivită sau creează una nouă.';
      }
    }
    if (updateCode && mapping.codeVersion === codeVersion) {
      $('new-product-code').value = proposal.code;
      mapping.autoCode = true; mapping.codeEdited = false;
      $('new-product-code-hint').textContent = 'Cod automat';
    }
    if (updateName && mapping.nameVersion === nameVersion) {
      $('new-product-name').value = String(proposal.name || '').slice(0, $('new-product-name').maxLength);
      mapping.nameEdited = false;
    }
    mapping.suggestionsLoaded = true;
    updateNameLength();
    $('product-suggestion-status').textContent = '';
  } catch (error) {
    if (state.mapping !== mapping || request !== mapping.suggestionRequest || !$('product-dialog').open) return;
    $('product-suggestion-status').textContent = '';
    $('new-product-error').textContent = `Propunerea nu a putut fi generată. ${error.message}`;
    $('new-product-error').hidden = false;
  } finally {
    if (state.mapping === mapping && request === mapping.suggestionRequest) {
      mapping.suggestionPending = false;
      $('prepare-new-product').disabled = false;
    }
  }
}

function refreshProductNameForGroup() {
  if (state.mapping) { state.mapping.folderEdited = true; state.mapping.folderVersion++; }
  state.mappingFolder = $('new-product-folder').value ? Number($('new-product-folder').value) : null;
  updateGroupDefaults(true);
  if (state.mapping && !state.mapping.nameEdited && !$('new-product-pane').hidden)
    requestProductSuggestion();
}
function renderCatalog() {
  const line = getLine(state.mapping?.docId, state.mapping?.lineId);
  if (!line) return;
  const query = $('product-search').value.trim().toLocaleLowerCase();
  const candidates = new Set((line.candidates || []).map(candidate => String(candidate.product_id)));
  let products = productsInFolder(state.mappingFolder, query).filter(product => !product.disabled);
  if (!query) products = [...products].sort((a, b) => Number(candidates.has(String(b.id))) - Number(candidates.has(String(a.id))) || a.name.localeCompare(b.name));
  const shown = products.slice(0, 120);
  $('catalog-results').innerHTML = shown.length ? shown.map(product => `<button class="catalog-result${candidates.has(String(product.id)) ? ' suggested' : ''}" data-product-id="${esc(product.id)}" role="listitem"><small>${esc(product.code)}${candidates.has(String(product.id)) ? ' · posibilă asociere' : ''}</small><strong>${esc(product.name)}</strong><span class="catalog-path">${esc(productFolderPath(product))} · ${esc(product.unit_name || 'unitate TN')}</span></button>`).join('') : '<p class="catalog-no-results">Niciun produs în selecția curentă. Alege „Toate produsele” din arbore pentru a căuta în întregul nomenclator.</p>';
  $('catalog-count').textContent = products.length > shown.length ? `${shown.length} din ${products.length} produse. Restrânge căutarea pentru alte rezultate.` : `${products.length} produse`;
  $('mapping-breadcrumb').textContent = selectedFolderLabel(state.mappingFolder);
  renderCategoryTree('mapping-category-tree', state.mappingFolder, id => {
    state.mappingFolder = id;
    if (id != null && id !== 'unfiled') {
      $('new-product-folder').value = id;
      refreshProductNameForGroup();
    }
    renderCatalog();
  });
  $('catalog-results').querySelectorAll('[data-product-id]').forEach(button => button.addEventListener('click', () => {
    applyMapping({ product_id: Number(button.dataset.productId), create_product: null });
  }));
}
function registerApplicationModule(module) {
  if (!module || !/^[a-z][a-z0-9-]*$/.test(module.id || '') || typeof module.label !== 'string' || !module.label.trim() ||
      typeof module.rootId !== 'string' || !module.rootId.trim() || !$(module.rootId) ||
      $(module.rootId).getAttribute('data-application-module') !== module.id)
    throw new Error('Modulul trebuie să aibă identificator, denumire și un ecran propriu.');
  for (const hook of ['canLeave', 'beforeLeave', 'beforeEnter'])
    if (module[hook] != null && typeof module[hook] !== 'function') throw new Error('Acțiunile modulului trebuie să fie funcții.');
  if (applicationModules.has(module.id) || [...applicationModules.values()].some(item => item.rootId === module.rootId))
    throw new Error('Modulul sau ecranul său este deja înregistrat.');
  applicationModules.set(module.id, { ...module });
  $(module.rootId).hidden = module.id !== state.activeModule;
  renderModuleNavigation();
}
function renderModuleNavigation() {
  $('module-navigation').innerHTML = [...applicationModules.values()].map(module =>
    `<button class="application-module-button${module.id === state.activeModule ? ' active' : ''}" type="button" data-open-module="${esc(module.id)}" ${module.id === state.activeModule ? 'aria-current="page"' : ''} ${state.moduleSwitching ? 'disabled' : ''}><span class="application-module-dot" aria-hidden="true"></span>${esc(module.label)}</button>`).join('');
  $('module-navigation').querySelectorAll('[data-open-module]').forEach(button => button.addEventListener('click', () =>
    setActiveModule(button.dataset.openModule)));
}
async function setActiveModule(id) {
  const next = applicationModules.get(id), current = applicationModules.get(state.activeModule);
  if (!next || id === state.activeModule || state.moduleSwitching || current?.canLeave?.() === false) return false;
  state.moduleSwitching = true; renderModuleNavigation();
  try {
    await current?.beforeLeave?.();
    await next.beforeEnter?.();
    for (const module of applicationModules.values()) $(module.rootId).hidden = module.id !== id;
    state.activeModule = id;
    window.scrollTo?.({ top: 0, behavior: 'instant' });
    return true;
  } catch (error) { showError(error.message); return false; }
  finally {
    state.moduleSwitching = false; renderModuleNavigation();
    $('module-navigation').querySelector(`[data-open-module="${state.activeModule}"]`)?.scrollIntoView?.({block:'nearest',inline:'nearest'});
  }
}
function setNavigation(id) {
  for (const key of ['nav-dashboard', 'nav-import', 'open-catalog']) {
    const button = $(key);
    if (!button) continue;
    button.classList.toggle('active', key === id);
    if (key === id) button.setAttribute('aria-current', 'page'); else button.removeAttribute('aria-current');
  }
}
async function showDashboard() {
  if (state.busy || state.applying || state.catalogSaving) return;
  try { await saveDraft(false); }
  catch (error) { showError(error.message); return; }
  if ($('catalog-dialog').open) $('catalog-dialog').close();
  $('welcome').hidden = false; $('analysis').hidden = true; setNavigation('nav-dashboard');
  window.scrollTo?.({ top: 0, behavior: 'instant' });
}
function openImportWorkspace() {
  if (state.busy || state.applying || state.catalogSaving) return;
  if ($('catalog-dialog').open) $('catalog-dialog').close();
  $('welcome').hidden = !!state.run; $('analysis').hidden = !state.run;
  if (state.run) renderAnalysis();
  setNavigation('nav-import');
  window.scrollTo?.({ top: 0, behavior: 'instant' });
}
function openCatalogBrowser() {
  if (state.busy || state.applying || state.catalogSaving) return;
  if (!state.bootstrap) { showError('Nomenclatorul se încarcă. Încearcă din nou în câteva momente.'); return; }
  state.browserFolder = null; $('catalog-browser-search').value = '';
  renderCatalogueStatus(); renderCatalogBrowser(); $('catalog-dialog').showModal();
  setNavigation('open-catalog');
  $('catalog-browser-search').focus();
}
function renderCatalogBrowser() {
  const query = $('catalog-browser-search').value.trim().toLocaleLowerCase();
  const products = productsInFolder(state.browserFolder, query).filter(product => $('catalog-show-disabled').checked || !product.disabled);
  $('catalog-browser-breadcrumb').textContent = selectedFolderLabel(state.browserFolder);
  $('catalog-browser-body').innerHTML = products.map(product => `<tr${product.disabled ? ' class="inactive-product"' : ''}><td><span class="catalog-code">${esc(product.code || 'Fără cod')}${product.disabled ? ' · dezactivat' : ''}</span><span class="catalog-name">${esc(product.name)}</span></td><td class="catalog-folder-path">${esc(productFolderPath(product))}</td><td>${esc(product.unit_name || '—')}</td><td><button class="catalog-row-edit" type="button" data-edit-product="${esc(product.id)}" aria-label="Editează ${esc(product.name)}">Editează</button></td></tr>`).join('');
  $('catalog-edit-folder').disabled = !folderById(state.browserFolder);
  $('catalog-browser-count').textContent = `${products.length} produse afișate din ${state.bootstrap?.products.length || 0}`;
  renderCategoryTree('catalog-category-tree', state.browserFolder, id => { state.browserFolder = id; renderCatalogBrowser(); });
  $('catalog-browser-body').querySelectorAll('[data-edit-product]').forEach(button => button.addEventListener('click', () =>
    openCatalogEditor('product', Number(button.dataset.editProduct))));
}

function catalogParentChoices(kind, id) {
  const excluded = kind === 'folder' && id != null ? descendantIds(id) : new Set();
  return (state.bootstrap?.product_folders || []).filter(folder => !excluded.has(String(folder.id)) && folder.hierarchy_valid !== false);
}
function catalogEditorRestrictions() {
  const editor = state.catalogEditor;
  if (!editor) return;
  const waiting = editor.busy || editor.loading;
  $('catalog-edit-form').querySelectorAll('input,select,textarea,button').forEach(input => { input.disabled = waiting; });
  $('catalog-edit-close').disabled = !!editor.busy;
  $('catalog-edit-save').disabled = waiting || !!editor.suggestionPending;
  const locked = editor.kind === 'product' && editor.usage?.structural_fields_locked;
  for (const id of ['catalog-edit-unit', 'catalog-edit-type', 'catalog-edit-serial']) $(id).disabled = waiting || !!locked;
  $('catalog-edit-delete').hidden = editor.id == null;
  $('catalog-edit-delete').disabled = waiting || !editor.usage?.can_delete;
  $('catalog-edit-progress').hidden = !(editor.busy || editor.loading);
  if ($('catalog-edit-progress-text')) $('catalog-edit-progress-text').textContent = editor.loading ? 'Se încarcă datele…' : 'Se salvează nomenclatorul…';
}
function fillCatalogEditor(item = {}) {
  const editor = state.catalogEditor, folder = editor.kind === 'folder';
  $('catalog-edit-title').textContent = `${editor.id == null ? 'Creează' : 'Editează'} ${folder ? 'categoria' : 'produsul'}`;
  $('catalog-edit-code-caption').textContent = folder ? 'Cod categorie (opțional)' : 'Cod produs';
  $('catalog-edit-parent-caption').textContent = folder ? 'Categorie părinte' : 'Categorie';
  $('catalog-edit-auto-code').hidden = folder;
  $('catalog-edit-suggest-name').hidden = folder;
  $('catalog-edit-code').required = !folder;
  $('catalog-edit-name').value = item.name || '';
  $('catalog-edit-code').value = item.code || '';
  const parent = item.parent_id ?? editor.initialParent ?? null;
  $('catalog-edit-parent').innerHTML = `<option value="">${folder ? 'La rădăcină' : 'Fără grupă'}</option>` + catalogParentChoices(editor.kind, editor.id).map(group =>
    `<option value="${esc(group.id)}">${esc(folderPath(group))}${group.disabled ? ' · dezactivată' : ''}</option>`).join('');
  $('catalog-edit-parent').value = parent ?? '';
  $('catalog-edit-unit').innerHTML = '<option value="">Moștenită / nespecificată</option>' + (state.bootstrap?.units || []).map(unit =>
    `<option value="${esc(unit.id ?? unit.CODE)}">${esc(unit.name ?? unit.NAME)}</option>`).join('');
  $('catalog-edit-unit').value = item.unit_id ?? (folder ? '' : 1);
  $('catalog-edit-type').innerHTML = '<option value="">Implicit pentru categorie</option>' + (state.bootstrap?.product_types || []).map(type =>
    `<option value="${esc(type.id)}">${esc(type.name)}</option>`).join('');
  $('catalog-edit-type').value = item.product_type ?? (folder ? '' : state.bootstrap?.product_types?.[0]?.id ?? '');
  const vats = state.bootstrap?.vat_percents || ['0', '8', '20'];
  $('catalog-edit-vat').innerHTML = '<option value="">Moștenită</option>' + vats.map(value => `<option value="${esc(value)}">${esc(value)}%</option>`).join('');
  $('catalog-edit-vat').value = item.vat_percent ?? (folder ? '' : '20');
  $('catalog-edit-serial-field').hidden = folder;
  $('catalog-edit-serial-default-field').hidden = !folder;
  $('catalog-text-product-fields').hidden = folder;
  $('catalog-edit-serial').checked = editor.id == null ? true : !!item.with_serial;
  $('catalog-edit-serial-default').value = item.with_serial == null ? '' : item.with_serial ? 'true' : 'false';
  $('catalog-edit-disabled').checked = !!item.disabled;
  $('catalog-edit-order').value = item.sort_order ?? '';
  for (const [id, field] of [['vendor-code', 'vendor_product_code'], ['barcode', 'barcode'], ['part-number', 'part_number'], ['article', 'article'], ['short-name', 'short_name'], ['description', 'description']])
    $(`catalog-edit-${id}`).value = item[field] || '';
  const usage = editor.usage || {};
  let notice = '';
  if (usage.structural_fields_locked) notice = 'Produs utilizat în documente. Unitatea, tipul și evidența seriilor se păstrează; poți modifica celelalte date.';
  else if (usage.child_count) notice = `Categoria are ${usage.child_count} produse sau subcategorii. Mută-le înainte de a șterge categoria.`;
  else if (usage.reference_count) notice = `Poziția este utilizată în ${usage.reference_count} legături. Poți să o dezactivezi.`;
  $('catalog-edit-usage').textContent = notice; $('catalog-edit-usage').hidden = !notice;
  $('catalog-edit-category-hint').textContent = '';
  $('catalog-edit-target').textContent = `Salvare în ${state.bootstrap?.database?.label || 'baza selectată'}`;
  catalogEditorRestrictions();
}
async function openCatalogEditor(kind, id = null, origin = 'browser') {
  if (state.catalogSaving || state.applying) return;
  const selected = origin === 'mapping' ? $('new-product-folder').value : state.browserFolder;
  const parent = folderById(selected);
  const editor = { kind, id, origin, revision: null, usage: {}, item: {}, busy: false, loading: id != null,
    initialParent: parent && !parent.disabled ? parent.id : null, parentEdited: id != null,
    nameVersion: 0, codeVersion: 0, parentVersion: 0, suggestionRequest: 0, mapping: state.mapping };
  state.catalogEditor = editor;
  $('catalog-edit-error').hidden = true;
  const preview = id == null ? null : [...(state.bootstrap?.products || []), ...(state.bootstrap?.product_folders || [])].find(item => String(item.id) === String(id));
  fillCatalogEditor(preview || {}); $('catalog-edit-dialog').showModal();
  try {
    if (id != null) {
      const response = await api(`/api/catalog/item/${encodeURIComponent(id)}`);
      if (state.catalogEditor !== editor || !$('catalog-edit-dialog').open) return;
      editor.item = response.item; editor.revision = response.item.revision; editor.usage = response.usage || {};
      editor.loading = false; fillCatalogEditor(response.item);
    } else if (kind === 'product') {
      await requestCatalogEditorSuggestion({ refreshCode: true, inferCategory: false });
    }
    if (state.catalogEditor === editor && $('catalog-edit-dialog').open) $('catalog-edit-name').focus();
  } catch (error) {
    if (state.catalogEditor !== editor) return;
    $('catalog-edit-error').textContent = error.message; $('catalog-edit-error').hidden = false;
  }
}
async function requestCatalogEditorSuggestion({ refreshCode = false, styleName = false, inferCategory = true } = {}) {
  const editor = state.catalogEditor;
  if (!editor || editor.kind !== 'product' || editor.busy || editor.loading) return;
  const request = ++editor.suggestionRequest, codeVersion = editor.codeVersion, nameVersion = editor.nameVersion, parentVersion = editor.parentVersion;
  const name = $('catalog-edit-name').value.trim();
  if (!name && !refreshCode) return;
  editor.suggestionPending = true;
  const pendingHint = 'Se pregătește propunerea…';
  $('catalog-edit-category-hint').textContent = pendingHint;
  catalogEditorRestrictions();
  try {
    const response = await api('/api/products/suggest', { method: 'POST', body: JSON.stringify({ source_name: name || 'Produs nou',
      parent_id: $('catalog-edit-parent').value ? Number($('catalog-edit-parent').value) : null,
      infer_category: inferCategory && !editor.parentEdited,
      reserved_codes: (state.run?.documents || []).flatMap(doc => doc.lines || []).map(line => line.create_product?.code).filter(Boolean) }) });
    if (state.catalogEditor !== editor || request !== editor.suggestionRequest || !$('catalog-edit-dialog').open) return;
    if (refreshCode && editor.codeVersion === codeVersion) $('catalog-edit-code').value = response.code;
    if (styleName && editor.nameVersion === nameVersion) $('catalog-edit-name').value = response.name;
    if (inferCategory && !editor.parentEdited && editor.parentVersion === parentVersion && editor.nameVersion === nameVersion) {
      const folder = folderById(response.parent_id);
      if (folder && !folder.disabled && folder.hierarchy_valid !== false) {
        $('catalog-edit-parent').value = folder.id;
        $('catalog-edit-category-hint').textContent = `Categorie propusă: ${folderPath(folder)}`;
      } else {
        $('catalog-edit-parent').value = '';
        $('catalog-edit-category-hint').textContent = response.category_reason || 'Alege categoria potrivită din nomenclator.';
      }
    }
  } catch (error) {
    if (state.catalogEditor !== editor || request !== editor.suggestionRequest) return;
    $('catalog-edit-error').textContent = error.message; $('catalog-edit-error').hidden = false;
  } finally {
    if (state.catalogEditor === editor && request === editor.suggestionRequest) {
      editor.suggestionPending = false;
      if ($('catalog-edit-category-hint').textContent === pendingHint) $('catalog-edit-category-hint').textContent = '';
      catalogEditorRestrictions();
    }
  }
}
function readCatalogEditorValues() {
  const editor = state.catalogEditor, folder = editor.kind === 'folder';
  const number = id => $(id).value === '' ? null : Number($(id).value);
  const serialDefault = $('catalog-edit-serial-default').value;
  const values = { code: $('catalog-edit-code').value.trim(), name: $('catalog-edit-name').value.trim(), parent_id: number('catalog-edit-parent'),
    unit_id: number('catalog-edit-unit'), product_type: number('catalog-edit-type'), vat_percent: $('catalog-edit-vat').value || null,
    with_serial: folder ? serialDefault === '' ? null : serialDefault === 'true' : $('catalog-edit-serial').checked,
    disabled: $('catalog-edit-disabled').checked, sort_order: number('catalog-edit-order') };
  if (!values.name) throw new Error('Completează denumirea.');
  if (!folder && !values.code) throw new Error('Completează codul produsului sau folosește „Cod automat”.');
  if (values.sort_order != null && !Number.isInteger(values.sort_order)) throw new Error('Ordinea trebuie să fie un număr întreg.');
  if (editor.usage.structural_fields_locked) {
    values.unit_id = editor.item.unit_id; values.product_type = editor.item.product_type; values.with_serial = !!editor.item.with_serial;
  }
  for (const [id, field] of [['vendor-code', 'vendor_product_code'], ['barcode', 'barcode'], ['part-number', 'part_number'], ['article', 'article'], ['short-name', 'short_name'], ['description', 'description']])
    if (!folder || field === 'description') values[field] = $(`catalog-edit-${id}`).value.trim();
  return values;
}
function applyCatalogResponse(response, editor, deleted = false) {
  if (deleted && String(state.browserFolder) === String(editor.id)) state.browserFolder = editor.item.parent_id ?? null;
  mergeCatalogData(response.catalog);
  if (typeof window.dispatchEvent === 'function' && typeof CustomEvent === 'function')
    window.dispatchEvent(new CustomEvent('minitn-catalog-saved', { detail: { item: response.item, deleted } }));
  if (state.run && response.run && response.run.id === state.run.id) {
    // Keep the operator's current documents and form inputs; only server-owned
    // catalog metadata is refreshed after the saved draft has been rebased.
    if (response.run._catalog_identities) state.run._catalog_identities = response.run._catalog_identities;
  }
  if (response.requires_reanalysis) { state.refreshRequired = true; if (state.run) state.run.refresh_required = true; }
  const removedFromDraft = deleted && state.run?.documents.some(doc => doc.lines.some(line =>
    String(line.product_id) === String(editor.id) || String(line.create_product?.parent_id) === String(editor.id)));
  if (removedFromDraft) { state.refreshRequired = true; state.run.refresh_required = true; }
  if (editor.origin === 'mapping' && !deleted && response.item?.is_folder && state.mapping === editor.mapping) {
    const mapping = state.mapping;
    mapping.folderEdited = true; mapping.folderVersion++; mapping.suggestionRequest++; mapping.suggestionPending = false;
    $('new-product-folder').value = response.item.id; state.mappingFolder = response.item.id;
    $('prepare-new-product').disabled = false; updateGroupDefaults(true); renderCatalog();
    if (!$('new-product-code').value || !$('new-product-name').value)
      requestProductSuggestion({ preserveName: !!$('new-product-name').value });
  }
  if (state.run) { renderSummary(); renderDetail(); }
  if (response.warning || response.requires_reanalysis || removedFromDraft)
    showError(response.warning || 'Nomenclatorul a fost salvat. Reanalizează bilanțul pentru a verifica documentele și asocierile.');
}
async function saveCatalogEntry(event) {
  event.preventDefault();
  const editor = state.catalogEditor;
  if (!editor || editor.busy || editor.loading || editor.suggestionPending || state.catalogSaving) return;
  $('catalog-edit-error').hidden = true;
  try {
    const values = readCatalogEditorValues();
    editor.busy = true; state.catalogSaving = true; editor.suggestionRequest++; catalogEditorRestrictions();
    await saveDraft(false);
    const response = await api('/api/catalog/save', { method: 'POST', body: JSON.stringify({ kind: editor.kind, id: editor.id,
      values, expected: editor.revision, run_id: state.run?.id || null }) });
    applyCatalogResponse(response, editor);
    $('catalog-edit-dialog').close();
    toast(editor.kind === 'folder' ? 'Categoria a fost salvată în nomenclator.' : 'Produsul a fost salvat în nomenclator.');
  } catch (error) {
    $('catalog-edit-error').textContent = error.message; $('catalog-edit-error').hidden = false;
  } finally {
    editor.busy = false; state.catalogSaving = false;
    if (state.catalogEditor === editor) catalogEditorRestrictions();
  }
}
function requestCatalogDelete() {
  const editor = state.catalogEditor;
  if (!editor || editor.busy || editor.loading || editor.id == null || !editor.usage.can_delete) return;
  $('catalog-delete-description').textContent = `Ștergi ${editor.kind === 'folder' ? 'categoria' : 'produsul'} „${editor.item.name}” din ${state.bootstrap?.database?.label || 'baza selectată'}?`;
  $('catalog-delete-error').hidden = true; $('catalog-delete-dialog').showModal();
}
async function confirmCatalogDelete() {
  const editor = state.catalogEditor;
  if (!editor || editor.busy || editor.id == null || !editor.usage.can_delete || !$('catalog-delete-dialog').open) return;
  editor.busy = true; state.catalogSaving = true; catalogEditorRestrictions();
  for (const id of ['catalog-delete-confirm', 'catalog-delete-cancel', 'catalog-delete-close']) $(id).disabled = true;
  try {
    await saveDraft(false);
    const response = await api('/api/catalog/delete', { method: 'POST', body: JSON.stringify({ id: editor.id,
      expected: editor.revision, run_id: state.run?.id || null }) });
    applyCatalogResponse(response, editor, true);
    $('catalog-delete-dialog').close(); $('catalog-edit-dialog').close(); toast('Poziția neutilizată a fost ștearsă din nomenclator.');
  } catch (error) {
    $('catalog-delete-error').textContent = error.message; $('catalog-delete-error').hidden = false;
  } finally {
    editor.busy = false; state.catalogSaving = false;
    for (const id of ['catalog-delete-confirm', 'catalog-delete-cancel', 'catalog-delete-close']) $(id).disabled = false;
    if (state.catalogEditor === editor) catalogEditorRestrictions();
  }
}
function updateGroupDefaults(applyDefaults = true) {
  const folder = folderById($('new-product-folder').value);
  const defaults = folder?.defaults || folder || {};
  $('new-product-category-path').textContent = folder ? `Grupă TN: ${folderPath(folder)}` : 'Produsul va fi creat la rădăcina nomenclatorului.';
  if (applyDefaults) {
    if (defaults.unit_id != null) $('new-product-unit').value = defaults.unit_id;
    if (defaults.product_type != null) $('new-product-type').value = defaults.product_type;
  }
}
function mappingTargets() {
  const sourceLine = getLine(state.mapping?.docId, state.mapping?.lineId);
  if (!sourceLine) return [];
  const repeat = $('repeat-mapping').checked;
  return (state.run?.documents || []).filter(doc => ['new', 'update'].includes(doc.status))
    .flatMap(doc => (doc.lines || []).filter(line => !(doc.status === 'update' && line.existing_line_no != null) &&
      (line === sourceLine || repeat && String(line.article) === String(sourceLine.article))));
}
function applyMapping(mapping) {
  const targets = mappingTargets();
  if (!targets.length) return;
  for (const line of targets) {
    line.product_id = mapping.product_id;
    line.create_product = mapping.create_product ? { ...mapping.create_product } : null;
    line.mapping_confidence = 'manual';
  }
  changed(); $('product-dialog').close(); renderSummary(); renderDetail();
}
function updateNameLength() { $('name-length').textContent = $('new-product-name').value.length; }
function prepareNewProduct(event) {
  event.preventDefault();
  if (state.mapping?.suggestionPending) return;
  const code = $('new-product-code').value.trim(), name = $('new-product-name').value.trim();
  let error = '';
  if (!code || !name) error = 'Completează codul și denumirea produsului.';
  else if (state.bootstrap.products.some(product => String(product.code).toLocaleLowerCase() === code.toLocaleLowerCase()))
    error = 'Acest cod există deja în nomenclator. Alege produsul existent sau folosește alt cod.';
  else {
    const targets = new Set(mappingTargets());
    const pending = state.run.documents.flatMap(doc => doc.lines).find(line => !targets.has(line) && line.create_product &&
      line.create_product.code.toLocaleLowerCase() === code.toLocaleLowerCase() &&
      (line.create_product.name !== name || Number(line.create_product.unit_id || 1) !== Number($('new-product-unit').value || 1)));
    if (pending) error = 'Codul este folosit de un produs nou cu altă denumire sau unitate în acest import.';
  }
  if (error) { $('new-product-error').textContent = error; $('new-product-error').hidden = false; return; }
  applyMapping({ product_id: null, create_product: { code, name, auto_code: !!state.mapping?.autoCode,
    parent_id: $('new-product-folder').value ? Number($('new-product-folder').value) : null,
    unit_id: Number($('new-product-unit').value || 1),
    product_type: $('new-product-type').value ? Number($('new-product-type').value) : null,
    with_serial: $('new-product-serial').checked } });
}

function adoptServerRun(run) {
  // Keep the operator's place in the list while taking the server's resolved products.
  const active = state.activeDocumentId, filter = state.filter, search = state.search;
  run.documents.forEach(doc => { doc.lines ||= []; doc.notes ||= []; doc.lines.forEach(line => { line.unit_factor ||= '1'; line.create_product ||= null; }); });
  state.run = run; state.dirty = false;
  state.activeDocumentId = run.documents.some(doc => doc.id === active) ? active : state.activeDocumentId;
  state.filter = filter; state.search = search;
  renderAnalysis();
}
function balanceBlock(balance, title, note) {
  const ok = balance.matches;
  return `<section class="change-balance ${ok ? 'ok' : 'bad'}"><div class="change-balance-title">${esc(title)}</div>
    <div class="change-balance-grid"><div><span>Sold TN acum</span><strong>${money(balance.current_usd)} USD</strong></div>
    <div><span>${esc(note)}</span><strong>${money(balance.projected_usd)} USD</strong></div>
    <div><span>Sold în raportul agentului</span><strong>${money(balance.report_usd)} USD</strong></div>
    <div><span>Diferență</span><strong>${money(balance.difference_usd)} USD</strong></div></div>
    <p>${ok ? '✓ Soldul în dolari din TN coincide cu raportul agentului.' : '⚠ Soldul în dolari din TN NU coincide cu raportul agentului.'}</p></section>`;
}
function renderChangeList(preview) {
  const changes = preview.changes, kinds = { receipt: 'Intrare', payment: 'Plată', return: 'Retur' };
  const docs = changes.documents.map(doc => `<tr><td>${esc(kinds[doc.kind] || doc.kind)} ${esc(doc.number || '')}</td><td>${esc(doc.date || '')}</td>
    <td>${doc.action === 'update' ? `Completare doc. TN ${esc(doc.existing_document_number || '')} (${money(doc.existing_amount_usd)} → ${money(doc.amount_usd)})` : 'Document nou'}</td>
    <td class="num">${money(doc.amount_usd)}</td><td class="num">${doc.lines.length || '—'}</td></tr>
    ${doc.lines.map(line => `<tr class="change-line"><td colspan="2">${esc(line.article || '')} · ${esc(line.source_name || '')}</td>
      <td>${line.product.new ? '<span class="tag new">nou</span> ' : line.product.auto ? '<span class="tag auto">găsit automat</span> ' : ''}${esc(line.product.code || '')} ${esc(line.product.name || '')}</td>
      <td class="num">${money(line.amount_usd)}</td><td class="num">${esc(line.quantity)}</td></tr>`).join('')}`).join('');
  const created = changes.new_products.map(item => `<tr><td>${esc(item.code)}</td><td>${esc(item.name)}</td><td>${esc(item.category)}</td><td class="num">${item.lines}</td></tr>`).join('');
  const reused = changes.reused.map(item => `<li><strong>${esc(item.source_name || item.article || '')}</strong>: produsul există deja în TN → se folosește <strong>${esc(item.product_code)}</strong> ${esc(item.product_name || '')} (nu se mai creează ${esc(item.planned_code)}).</li>`).join('');
  const merged = changes.merged.map(item => `<li>${esc(item.name)}: pregătit de mai multe ori → se creează o singură dată ca <strong>${esc(item.code)}</strong> (în loc de ${esc(item.dropped_code)}).</li>`).join('');
  const recoded = changes.recoded.map(item => `<li>${esc(item.name)}: codul ${esc(item.old_code)} a fost ocupat între timp → cod nou <strong>${esc(item.code)}</strong>.</li>`).join('');
  const paired = (changes.paired || []).filter(item => item.changed).map(item => `<li>Act ${esc(item.document)} · <strong>${esc(item.source_name || item.article || '')}</strong> → linia ${esc(item.line_no)} a intrării TN ${esc(item.tn_document || '')}: <strong>${esc(item.product_code)}</strong> ${esc(item.product_name || '')}, cant. ${esc(item.quantity)} (${esc(item.how)}).</li>`).join('');
  const added = (changes.added_lines || []).map(item => `<li>Act ${esc(item.document)} · ${esc(item.source_name || '')}: linie nouă adăugată la intrarea TN existentă.</li>`).join('');
  const joined = (changes.joined_documents || []).map(item => `<li>Factura <strong>${esc(item.document)}</strong> (${money(item.amount_usd)} USD) este deja recepționată în intrarea TN <strong>${esc(item.tn_document || '')}</strong> împreună cu actul ${esc(item.into)} → se completează acolo, nu se creează intrare nouă.</li>`).join('');
  const automatic = joined + reused + merged + recoded + paired + added;
  const issues = preview.issues || [];
  const mismatch = !changes.balance.matches;
  $('confirmation-content').innerHTML = `
    ${balanceBlock(changes.balance, `Verificare sold USD la ${changes.period_end || 'sfârșitul perioadei'}`, 'Sold TN după înregistrare')}
    <div class="confirmation-target"><strong>Se scrie în baza TN</strong><code>${esc(changes.database_path || '')}</code></div>
    ${automatic ? `<section class="change-section"><h3>Rezolvat automat</h3><ul class="change-auto">${automatic}</ul></section>` : ''}
    <section class="change-section"><h3>Documente (${changes.documents.length})</h3><div class="change-table-wrap"><table class="change-table"><thead><tr><th>Document</th><th>Data</th><th>Acțiune / produs TN</th><th class="num">USD</th><th class="num">Poz. / cant.</th></tr></thead><tbody>${docs}</tbody></table></div></section>
    ${created ? `<section class="change-section"><h3>Produse noi în nomenclator (${changes.new_products.length})</h3><div class="change-table-wrap"><table class="change-table"><thead><tr><th>Cod</th><th>Denumire</th><th>Categorie</th><th class="num">Poz.</th></tr></thead><tbody>${created}</tbody></table></div></section>` : ''}
    ${issues.length ? `<ul class="confirmation-issues">${issues.map(message => `<li>${esc(message)}</li>`).join('')}</ul>` : ''}
    ${mismatch && !issues.length ? `<label class="checkbox-label change-ack"><input type="checkbox" id="balance-ack"> Înregistrez totuși, deși soldul TN nu va coincide cu raportul (diferență ${money(changes.balance.difference_usd)} USD).</label>` : ''}
    <p class="confirmation-note">Înainte de scriere se face automat copia de siguranță a bazei TN. Totul se înregistrează într-o singură tranzacție.</p>`;
  const sync = () => { $('confirm-apply').disabled = !!issues.length || (mismatch && !$('balance-ack')?.checked); };
  $('balance-ack')?.addEventListener('change', sync); sync();
}
async function openConfirmation() {
  if (state.catalogSaving || state.applying) return;
  const stats = selectionStats();
  if (!stats.docs.length) return;
  const issues = stats.docs.flatMap(doc => documentIssues(doc).map(message => `${shortKinds[doc.kind]} ${doc.source_number}: ${message}`));
  $('apply-error').hidden = true; $('apply-progress').hidden = true; $('confirm-apply').disabled = true;
  if (issues.length) {
    $('confirmation-content').innerHTML = `<ul class="confirmation-issues">${issues.slice(0, 12).map(message => `<li>${esc(message)}</li>`).join('')}${issues.length > 12 ? `<li>Și încă ${issues.length - 12} verificări de rezolvat.</li>` : ''}</ul>`;
    $('confirm-dialog').showModal(); return;
  }
  $('confirmation-content').innerHTML = '<div class="progress-message"><span class="spinner"></span><span>Se pregătește lista tuturor schimbărilor…</span></div>';
  $('confirm-dialog').showModal();
  try {
    await saveDraft(false);
    const preview = await api(`/api/runs/${encodeURIComponent(state.run.id)}/preview`, { method: 'POST', body: JSON.stringify({ documents: state.run.documents }) });
    adoptServerRun(preview.run);
    state.preview = preview;
    renderChangeList(preview);
  } catch (error) {
    $('confirmation-content').innerHTML = '';
    $('apply-error').textContent = error.message; $('apply-error').hidden = false;
  }
}
function showApplyResult(result) {
  const check = result.balance_check, created = result.result?.documents || [], products = result.result?.created_products || [];
  const kinds = { receipt: 'Intrare', payment: 'Plată', return: 'Retur' };
  $('apply-result-content').innerHTML = `
    ${check ? balanceBlock({ ...check, projected_usd: check.projected_usd }, 'Verificare sold USD după înregistrare (citit din TN)', 'Sold TN după înregistrare') : '<p class="detail-note">Soldul nu a putut fi recitit. Reanalizează bilanțul.</p>'}
    ${check && !check.as_planned ? `<p class="detail-note">Soldul real din TN (${money(check.projected_usd)} USD) diferă de cel planificat (${money(check.planned_usd)} USD). Verifică documentele în TN.</p>` : ''}
    <section class="change-section"><h3>Înregistrat în TN (${created.length})</h3><ul class="change-auto">${created.map(doc => `<li>${esc(kinds[doc.kind] || doc.kind)} — ${doc.action === 'created' ? 'creat' : 'completat'}, nr. TN <strong>${esc(doc.number || doc.code)}</strong></li>`).join('')}</ul></section>
    ${products.length ? `<section class="change-section"><h3>Produse create (${products.length})</h3><ul class="change-auto">${products.map(item => `<li><strong>${esc(item.code)}</strong> ${esc(item.name)}</li>`).join('')}</ul></section>` : ''}
    <p class="small muted">Copia de siguranță: <code>${esc(result.backup_path || '')}</code></p>`;
  $('apply-result-dialog').showModal();
}
async function applyDocuments() {
  if (state.applying || state.catalogSaving) return;
  const issues = selectedDocuments().flatMap(documentIssues);
  if (issues.length) { $('apply-error').textContent = issues[0]; $('apply-error').hidden = false; return; }
  if (!state.preview || (state.preview.issues || []).length) { $('apply-error').textContent = 'Deschide din nou lista schimbărilor.'; $('apply-error').hidden = false; return; }
  if (!state.preview.changes.balance.matches && !$('balance-ack')?.checked) { $('apply-error').textContent = 'Confirmă înregistrarea cu diferență de sold.'; $('apply-error').hidden = false; return; }
  state.applying = true; $('confirm-apply').disabled = true; $('apply-button').disabled = true; $('apply-progress').hidden = false;
  $('apply-error').hidden = true;
  $('confirm-dialog').querySelectorAll('[data-close]').forEach(button => button.disabled = true);
  let committed = false;
  try {
    await saveDraft(false);
    const result = await api(`/api/runs/${encodeURIComponent(state.run.id)}/apply`, { method: 'POST', body: JSON.stringify({ documents: state.run.documents }) });
    committed = true;
    const refreshed = result.run || result.analysis || await api(`/api/runs/${encodeURIComponent(state.run.id)}`);
    const updatedRun = refreshed.run || refreshed;
    if (result.refresh_required) updatedRun.refresh_required = true;
    setRun(updatedRun); $('confirm-dialog').close(); showApplyResult(result);
    try { await loadBootstrap(); }
    catch { showError('Importul a fost aplicat. Lista produselor nu s-a reîncărcat; reîmprospătează pagina înainte de alt import.'); }
    toast(`Documentele au fost aplicate în ${state.bootstrap?.database?.is_working_copy !== false ? 'copia de lucru' : 'baza TN selectată'}. ${state.refreshRequired ? 'Reanalizează bilanțul înainte de altă aplicare.' : 'Analiza a fost actualizată.'}`);
  } catch (error) {
    if (committed) {
      state.refreshRequired = true;
      $('confirm-dialog').close();
      showError('Importul a fost aplicat, însă analiza actualizată nu a putut fi încărcată. Reanalizează bilanțul înainte de altă aplicare.');
    } else { $('apply-error').textContent = error.message; $('apply-error').hidden = false; }
  }
  finally {
    state.applying = false; state.preview = null; $('confirm-apply').disabled = true; $('apply-progress').hidden = true;
    $('confirm-dialog').querySelectorAll('[data-close]').forEach(button => button.disabled = false);
    renderSummary();
  }
}

async function openSettings() {
  // The TN connection dialog lives in tn-settings.js.
  return window.MiniVerificariSettings?.open();
}
async function settingsChanged() {
  await saveDraft(false).catch(() => {});
  await loadBootstrap(); state.run = null; state.activeDocumentId = null;
  $('analysis').hidden = true; $('welcome').hidden = false; setNavigation('nav-dashboard');
}
window.MiniVerificariApp = { api, loadBootstrap, settingsChanged, toast, showError, currentRunId: () => state.run?.id, saveDraft: () => saveDraft(false) };

$('file-input').addEventListener('change', event => setFile(event.target.files[0]));
$('dropzone').addEventListener('click', event => { if (window.pywebview?.api?.choose_statement) { event.preventDefault(); chooseStatementFile(); } });
$('dropzone').addEventListener('keydown', event => { if (event.key === 'Enter' || event.key === ' ') { event.preventDefault(); chooseStatementFile(); } });
['dragenter', 'dragover'].forEach(name => $('dropzone').addEventListener(name, event => { event.preventDefault(); $('dropzone').classList.add('dragover'); }));
['dragleave', 'drop'].forEach(name => $('dropzone').addEventListener(name, event => { event.preventDefault(); $('dropzone').classList.remove('dragover'); }));
$('dropzone').addEventListener('drop', event => setFile(event.dataTransfer.files[0]));
$('analyze-button').addEventListener('click', analyzeFile);
$('save-draft').addEventListener('click', () => saveDraft(true).catch(() => {}));
$('document-search').addEventListener('input', event => { state.search = event.target.value.trim().toLocaleLowerCase(); renderDocuments(); });
$('select-all').addEventListener('change', event => {
  visibleDocuments().filter(doc => ['new', 'update'].includes(doc.status)).forEach(doc => doc.selected = event.target.checked);
  changed(); renderSummary(); renderDocuments();
});
$('product-search').addEventListener('input', renderCatalog);
$('open-catalog').addEventListener('click', openCatalogBrowser);
$('nav-dashboard')?.addEventListener('click', showDashboard);
$('nav-import').addEventListener('click', openImportWorkspace);
$('catalog-browser-search').addEventListener('input', renderCatalogBrowser);
$('catalog-show-disabled').addEventListener('change', renderCatalogBrowser);
$('catalog-add-product').addEventListener('click', () => openCatalogEditor('product'));
$('catalog-add-folder').addEventListener('click', () => openCatalogEditor('folder'));
$('catalog-edit-folder').addEventListener('click', () => {
  const folder = folderById(state.browserFolder);
  if (folder) openCatalogEditor('folder', folder.id);
});
$('new-product-add-folder').addEventListener('click', () => openCatalogEditor('folder', null, 'mapping'));
$('catalog-edit-form').addEventListener('submit', saveCatalogEntry);
$('catalog-edit-name').addEventListener('input', () => { if (state.catalogEditor) state.catalogEditor.nameVersion++; });
$('catalog-edit-name').addEventListener('change', () => {
  if (state.catalogEditor?.id == null && !state.catalogEditor?.parentEdited) requestCatalogEditorSuggestion();
});
$('catalog-edit-code').addEventListener('input', () => { if (state.catalogEditor) state.catalogEditor.codeVersion++; });
$('catalog-edit-parent').addEventListener('change', () => {
  const editor = state.catalogEditor;
  if (!editor) return;
  editor.parentEdited = true; editor.parentVersion++;
  $('catalog-edit-category-hint').textContent = 'Categorie aleasă manual.';
});
$('catalog-edit-suggest-name').addEventListener('click', () => requestCatalogEditorSuggestion({ styleName: true }));
$('catalog-edit-auto-code').addEventListener('click', () => requestCatalogEditorSuggestion({ refreshCode: true, inferCategory: false }));
$('catalog-edit-delete').addEventListener('click', requestCatalogDelete);
$('catalog-delete-confirm').addEventListener('click', confirmCatalogDelete);
$('catalog-edit-dialog').addEventListener('cancel', event => { if (state.catalogSaving) event.preventDefault(); });
$('catalog-edit-dialog').addEventListener('close', () => { state.catalogEditor = null; });
$('catalog-delete-dialog').addEventListener('cancel', event => { if (state.catalogSaving) event.preventDefault(); });
$('catalog-dialog').addEventListener('close', () => setNavigation($('analysis').hidden ? 'nav-dashboard' : 'nav-import'));
$('catalog-tab').addEventListener('click', () => { showProductPane('catalog'); $('product-search').focus(); });
$('new-product-tab').addEventListener('click', () => { showProductPane('new'); $('new-product-name').focus(); });
$('new-product-code').addEventListener('input', () => {
  if (state.mapping) { state.mapping.codeEdited = true; state.mapping.codeVersion++; state.mapping.autoCode = false; }
  $('new-product-code-hint').textContent = 'Cod editat manual';
});
$('new-product-name').addEventListener('input', () => {
  if (state.mapping) { state.mapping.nameEdited = true; state.mapping.nameVersion++; }
  updateNameLength();
});
$('new-product-folder').addEventListener('change', refreshProductNameForGroup);
$('regenerate-product-name').addEventListener('click', () => requestProductSuggestion({ forceName: true }));
$('regenerate-product-code').addEventListener('click', () => requestProductSuggestion({ refreshCode: true }));
$('product-dialog').addEventListener('close', () => { state.mapping = null; });
$('new-product-pane').addEventListener('submit', prepareNewProduct);
$('apply-button').addEventListener('click', openConfirmation);
$('confirm-apply').addEventListener('click', applyDocuments);
$('open-settings').addEventListener('click', openSettings);
document.querySelectorAll('[data-close]').forEach(button => button.addEventListener('click', () => $(button.dataset.close).close()));
$('confirm-dialog').addEventListener('cancel', event => { if (state.applying) event.preventDefault(); });
window.addEventListener('beforeunload', event => { if (state.dirty || state.applying || state.catalogSaving) { event.preventDefault(); event.returnValue = ''; } });

registerApplicationModule({ id: 'suppliers', label: 'Furnizori', rootId: 'suppliers-module', contextLabel: 'USD · Casa USD',
  canLeave: () => !state.busy && !state.applying && !state.catalogSaving &&
    !['product-dialog', 'catalog-dialog', 'catalog-edit-dialog', 'catalog-delete-dialog', 'confirm-dialog', 'settings-dialog'].some(id => $(id).open),
  beforeLeave: () => saveDraft(false) });
setNavigation('nav-dashboard');
if (window.MiniTNNetwork) {
  window.MiniTNNetwork.canApplyUpdate = () => !state.busy && !state.applying && !state.catalogSaving &&
    !state.dirty && !state.savePromise &&
    (!window.MiniTNEFactura || window.MiniTNEFactura.canApplyUpdate()) &&
    (!window.MiniTNInventory || window.MiniTNInventory.canApplyUpdate());
  window.MiniTNNetwork.canReloadForUpdate = () => !state.busy && !state.applying && !state.catalogSaving &&
    !state.dirty && !state.savePromise && !(state.file && state.analyzedFile !== state.file) &&
    !['product-dialog', 'catalog-dialog', 'catalog-edit-dialog', 'catalog-delete-dialog', 'confirm-dialog',
      'settings-dialog', 'network-settings-dialog', 'network-auth-dialog'].some(id => $(id)?.open) &&
    (!window.MiniTNEFactura || window.MiniTNEFactura.canReloadForUpdate()) &&
    (!window.MiniTNInventory || window.MiniTNInventory.canReloadForUpdate());
  window.MiniTNNetwork.beforeLogout = async () => {
    if (state.applying || state.busy || state.catalogSaving) throw new Error('Așteaptă finalizarea operației în curs.');
    await saveDraft(false);
    await window.MiniTNInventory?.beforeLogout?.();
  };
  window.MiniTNNetwork.beforeSettingsSave = async () => {
    if (state.applying || state.busy || state.catalogSaving) throw new Error('Așteaptă finalizarea operației în curs.');
    await saveDraft(false);
  };
  window.MiniTNNetwork.settingsSaved = async () => {
    await loadBootstrap(); state.run = null; state.activeDocumentId = null; state.dirty = false;
    $('analysis').hidden = true; $('welcome').hidden = false; setNavigation('nav-dashboard');
    toast('Setările serverului au fost salvate. Analizează din nou bilanțul.');
  };
}
window.MiniTNCatalogActions = {
  open: () => openCatalogBrowser(),
  createProduct: () => openCatalogEditor('product'),
  editProduct: id => openCatalogEditor('product', id),
  createCategory: () => openCatalogEditor('folder'),
  editCategory: id => openCatalogEditor('folder', id)
};
loadBootstrap().catch(error => { $('database-label').textContent = 'TN neconectat'; showError(error.message); setTimeout(() => openSettings(), 0); });

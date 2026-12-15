function escapeHtml(value) {
    return String(value ?? '').replace(/[&<>"']/g, c => ({'&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'}[c]));
}

// The list only lists: every action on a contract happens on its own page. Ctrl/⌘-click opens it in a new tab.
function openContract(id, event = null, versionId = null, replace = false) {
    const url = `/contracts/${encodeURIComponent(id)}/` + (versionId ? `?version_id=${encodeURIComponent(versionId)}` : '');
    if (event && (event.ctrlKey || event.metaKey)) window.open(url, '_blank', 'noopener');
    else if (replace) location.replace(url);
    else location.assign(url);
}

document.addEventListener('DOMContentLoaded', () => {
    const listContainer = document.getElementById('contracts-list-container');
    
    // Modal Elements
    const uploadModal = document.getElementById('upload-modal');
    const openUploadBtn = document.getElementById('btn-open-upload');
    const closeUploadBtn = document.getElementById('btn-close-upload');
    const cancelUploadBtn = document.getElementById('btn-cancel-upload');
    const uploadForm = document.getElementById('upload-form');
    const scannerLoader = document.getElementById('scanner-loader');
    const fileInput = document.getElementById('file-input');
    const fileDropZone = document.getElementById('file-drop-zone');
    const fileDropText = document.getElementById('file-drop-text');

    let currentContractId = null;
    let allContracts = [];

    const canManage = document.querySelector('.app-container').dataset.canManage === '1';
    const STATUS_LABELS = {DRAFT: 'Bản nháp', ANALYZING: 'Đang phân tích', ANALYZED: 'Đã phân tích', APPROVED: 'Đã duyệt'};
    const statusLabel = status => STATUS_LABELS[status] || status;
    const PAGE_SIZE = 60;  // cards drawn at once; the rest come with "show more", so a long registry stays quick
    let shownCount = PAGE_SIZE;
    let renderedKey = '';
    let selecting = false;
    const selected = new Set();
    const searchInput = document.getElementById('contract-search-input');
    const clearSearchBtn = document.getElementById('btn-clear-search');
    const filterSelect = document.getElementById('contract-filter');
    const sortSelect = document.getElementById('contract-sort');
    const countLine = document.getElementById('contract-count');
    const bulkBar = document.getElementById('bulk-bar');

    // Load Contracts list
    async function loadContracts(selectedId = null) {
        try {
            const res = await fetch('/api/contracts/');
            if (!res.ok) throw new Error("Không tải được danh sách hợp đồng");
            allContracts = await res.json();
            renderStats(allContracts);
            applyFilters(selectedId || currentContractId);
        } catch (err) {
            console.error(err);
            countLine.textContent = '';
            listContainer.innerHTML = `<div class="list-empty" style="color: var(--risk-high)">
                <i class="fa-solid fa-triangle-exclamation"></i>
                <p>Không tải được danh sách hợp đồng.</p>
                <button type="button" class="btn btn-quiet" id="btn-retry-list">Thử lại</button>
            </div>`;
            document.getElementById('btn-retry-list').addEventListener('click', () => loadContracts(selectedId));
        }
    }

    const riskLevel = c => c.risk_score === null || c.risk_score === undefined ? null
        : ['HIGH', 'MEDIUM', 'LOW'].includes(c.risk_level) ? c.risk_level : c.risk_score >= 80 ? 'HIGH' : c.risk_score >= 50 ? 'MEDIUM' : 'LOW';
    const overviewOf = c => (summaryOverview.contracts || {})[c.id] || {};
    const endOf = c => overviewOf(c).end_date || c.end_date || '';
    const FILTERS = {
        all: () => true,
        high: c => riskLevel(c) === 'HIGH',
        unanalyzed: c => riskLevel(c) === null,
        expiring: c => { const days = overviewOf(c).days_left; return days !== null && days !== undefined && days <= 30; },
        nosummary: c => !overviewOf(c).has_summary,
        draft: c => c.status === 'DRAFT',
        approved: c => c.status === 'APPROVED',
    };
    const SORTS = {
        newest: null,  // the order the server sends
        oldest: (a, b) => String(a.created_at).localeCompare(String(b.created_at)),
        title: (a, b) => (a.title || '').localeCompare(b.title || '', 'vi'),
        value: (a, b) => (b.contract_value || 0) - (a.contract_value || 0),
        ending: (a, b) => (endOf(a) || '9999').localeCompare(endOf(b) || '9999'),  // no end date goes last
    };
    const usesOverview = () => ['expiring', 'nosummary'].includes(filterSelect.value) || sortSelect.value === 'ending';

    function visibleContracts() {
        const query = searchInput.value.toLowerCase().trim();
        const matches = FILTERS[filterSelect.value] || FILTERS.all;
        const rows = allContracts.filter(c => matches(c) && (!query
            || [c.contract_code, c.title, c.contract_type, c.status, statusLabel(c.status)].some(value => (value || '').toLowerCase().includes(query))));
        const order = SORTS[sortSelect.value];
        return order ? [...rows].sort(order) : rows;
    }

    // keepShown: a background refresh; the list is only drawn again when what it shows actually changed.
    function applyFilters(selectedId = currentContractId, keepShown = false) {
        if (!keepShown) shownCount = PAGE_SIZE;
        clearSearchBtn.style.display = searchInput.value ? 'block' : 'none';
        const rows = visibleContracts();
        const key = `${rows.map(c => c.id).join(',')}|${shownCount}|${selecting}`;
        if (keepShown && key === renderedKey) return;
        renderedKey = key;
        renderContractsList(rows, selectedId);
    }

    function resetFilters() {
        searchInput.value = '';
        filterSelect.value = 'all';
        applyFilters();
    }

    function riskDisplay(c) {
        const level = riskLevel(c);
        if (level === null) return {riskClass: 'score-low', indicatorClass: 'bg-low', riskLabel: c.status === 'ANALYZING' ? 'Đang phân tích…' : 'Chưa phân tích rủi ro'};
        const name = {HIGH: 'cao', MEDIUM: 'trung bình', LOW: 'thấp'}[level];
        return {riskClass: `score-${level.toLowerCase()}`, indicatorClass: `bg-${level.toLowerCase()}`, riskLabel: `Rủi ro ${name} · ${c.risk_score}%`};
    }

    function renderContractsList(contracts, selectedId = null) {
        const total = allContracts.length;
        countLine.textContent = !total ? '' : contracts.length === total ? `${total} hợp đồng` : `${contracts.length} / ${total} hợp đồng`;
        [...selected].forEach(id => { if (!allContracts.some(c => c.id === id)) selected.delete(id); });
        updateBulkBar();

        if (contracts.length === 0) {
            // Nothing yet and nothing matching are different situations with different next steps.
            listContainer.innerHTML = total === 0
                ? `<div class="list-empty">
                    <i class="fa-regular fa-folder-open"></i>
                    <p>Chưa có hợp đồng nào.</p>
                    ${canManage ? '<button type="button" class="btn" id="btn-empty-add"><i class="fa-solid fa-plus"></i> Thêm hợp đồng đầu tiên</button>' : ''}
                </div>`
                : `<div class="list-empty">
                    <i class="fa-solid fa-magnifying-glass"></i>
                    <p>Không có hợp đồng nào khớp với tìm kiếm và bộ lọc.</p>
                    <button type="button" class="btn btn-quiet" id="btn-reset-filters">Xóa tìm kiếm và bộ lọc</button>
                </div>`;
            document.getElementById('btn-empty-add')?.addEventListener('click', () => openUploadBtn.click());
            document.getElementById('btn-reset-filters')?.addEventListener('click', resetFilters);
            return;
        }

        // The selected contract is always among the cards drawn.
        const selectedIndex = contracts.findIndex(c => c.id == selectedId);
        if (selectedIndex >= shownCount) shownCount = selectedIndex + 1;
        const scrollTop = listContainer.scrollTop;
        listContainer.innerHTML = '';
        contracts.slice(0, shownCount).forEach(c => {
            const card = document.createElement('div');
            card.className = `contract-card ${selectedId == c.id ? 'active' : ''} ${selected.has(c.id) ? 'picked' : ''}`;
            card.dataset.id = c.id;
            card.tabIndex = 0;
            card.setAttribute('role', 'button');
            const {riskClass, indicatorClass, riskLabel} = riskDisplay(c);
            card.setAttribute('aria-label', `${c.contract_code}, ${c.title}, ${statusLabel(c.status)}, ${riskLabel}`);

            card.innerHTML = `
                <div class="card-top">
                    <span class="card-code">${selecting ? `<input type="checkbox" class="card-pick" tabindex="-1" aria-hidden="true" ${selected.has(c.id) ? 'checked' : ''}> ` : ''}${escapeHtml(c.contract_code)}</span>
                    <span class="status-badge status-${escapeHtml(String(c.status).toLowerCase())}">${escapeHtml(statusLabel(c.status))}</span>
                </div>
                <div class="card-title">${escapeHtml(c.title)}</div>
                <div class="card-footer">
                    <span>${escapeHtml(ContractActions.money(c.contract_value))}</span>
                    <div class="card-score ${riskClass}">
                        <div class="score-indicator ${indicatorClass}"></div>
                        <span>${escapeHtml(riskLabel)}</span>
                    </div>
                </div>
            `;

            const open = event => {
                if (selecting) {
                    selected.has(c.id) ? selected.delete(c.id) : selected.add(c.id);
                    card.classList.toggle('picked', selected.has(c.id));
                    card.querySelector('.card-pick').checked = selected.has(c.id);
                    updateBulkBar();
                    return;
                }
                openContract(c.id, event);
            };
            card.addEventListener('click', open);
            card.addEventListener('keydown', event => {
                if (event.target !== card || (event.key !== 'Enter' && event.key !== ' ')) return;
                event.preventDefault();
                open(event);
            });

            listContainer.appendChild(card);
        });

        if (contracts.length > shownCount) {
            const more = document.createElement('button');
            more.type = 'button';
            more.className = 'btn btn-quiet list-more';
            more.textContent = `Hiện thêm ${Math.min(PAGE_SIZE, contracts.length - shownCount)} trong ${contracts.length - shownCount} hợp đồng còn lại`;
            more.addEventListener('click', () => {
                shownCount += PAGE_SIZE;
                applyFilters(currentContractId, true);
            });
            listContainer.appendChild(more);
        }

        SummaryPanel.decorateCards(summaryOverview);
        listContainer.scrollTop = scrollTop;

        // Auto-select active if set
        if (selectedId) {
            const activeCard = listContainer.querySelector(`[data-id="${selectedId}"]`);
            if (activeCard) activeCard.scrollIntoView({ behavior: 'smooth', block: 'nearest' });
        }
    }

    searchInput.addEventListener('input', () => applyFilters());
    filterSelect.addEventListener('change', () => applyFilters());
    sortSelect.addEventListener('change', () => applyFilters());
    clearSearchBtn.addEventListener('click', () => {
        searchInput.value = '';
        applyFilters();
        searchInput.focus();
    });

    // Selecting several contracts (managers): the cards toggle instead of opening.
    function updateBulkBar() {
        if (!bulkBar) return;
        bulkBar.hidden = !selecting;
        document.getElementById('bulk-count').textContent = `Đã chọn ${selected.size}`;
        document.getElementById('btn-bulk-delete').disabled = selected.size === 0;
    }

    function setSelecting(on) {
        selecting = on;
        if (!on) selected.clear();
        document.getElementById('btn-select-mode')?.classList.toggle('active', on);
        applyFilters(currentContractId, true);
    }

    function afterContractsChanged(removedIds = []) {
        if (removedIds.some(id => id == currentContractId)) currentContractId = null;
        loadContracts(currentContractId);
    }

    // The list as it is filtered and sorted now. Excel reads the UTF-8 marker; a cell is never taken for a formula.
    function exportCsv() {
        const rows = visibleContracts();
        const cell = value => {
            let text = value === null || value === undefined ? '' : String(value);
            if (typeof value === 'string' && /^[=+\-@\t\r]/.test(text)) text = `'${text}`;
            return `"${text.replace(/"/g, '""')}"`;
        };
        const lines = [['Mã hợp đồng', 'Tiêu đề', 'Loại', 'Trạng thái', 'Ngày bắt đầu', 'Ngày kết thúc', 'Giá trị (đ)', 'Điểm rủi ro (%)', 'Mức rủi ro', 'Ngày tạo']];
        rows.forEach(c => lines.push([c.contract_code, c.title, c.contract_type, statusLabel(c.status), c.start_date, endOf(c), c.contract_value,
                                      c.risk_score, {HIGH: 'Cao', MEDIUM: 'Trung bình', LOW: 'Thấp'}[riskLevel(c)] || '', String(c.created_at || '').slice(0, 10)]));
        const blob = new Blob(['﻿' + lines.map(line => line.map(cell).join(',')).join('\r\n')], {type: 'text/csv;charset=utf-8'});
        const link = document.createElement('a');
        link.href = URL.createObjectURL(blob);
        link.download = `hop-dong-${new Date().toISOString().slice(0, 10)}.csv`;
        document.body.append(link);
        link.click();
        link.remove();
        setTimeout(() => URL.revokeObjectURL(link.href), 1000);
        ContractActions.toast(`Đã xuất ${rows.length} hợp đồng ra file CSV.`, {tone: 'ok', timeout: 4000});
    }

    document.getElementById('btn-export-csv').addEventListener('click', exportCsv);
    document.getElementById('btn-open-trash')?.addEventListener('click', event =>
        ContractActions.trash({opener: event.currentTarget, onRestored: data => loadContracts(data.contract_id)}));
    document.getElementById('btn-select-mode')?.addEventListener('click', () => setSelecting(!selecting));
    document.getElementById('btn-bulk-done')?.addEventListener('click', () => setSelecting(false));
    document.getElementById('btn-bulk-all')?.addEventListener('click', () => {
        visibleContracts().slice(0, shownCount).forEach(c => selected.add(c.id));
        renderedKey = '';  // the same cards, now ticked
        applyFilters(currentContractId, true);
    });
    document.getElementById('btn-bulk-delete')?.addEventListener('click', event => {
        const chosen = allContracts.filter(c => selected.has(c.id));
        if (!chosen.length) return;
        ContractActions.removeMany(chosen, {opener: event.currentTarget, onDone: changed => {
            changed.forEach(c => selected.delete(c.id));
            afterContractsChanged(changed.map(c => c.id));
        }});
    });

    // Stats calculator
    async function refreshSummaryOverview() {
        try {
            summaryOverview = await SummaryPanel.overview();
            if (usesOverview()) applyFilters(currentContractId, true);
            SummaryPanel.decorateCards(summaryOverview);
            SummaryPanel.renderExpiring(document.getElementById('expiring-strip'), summaryOverview, id => openContract(id));
        } catch (error) {
            console.warn('summary overview:', error.message);  // the list itself still works
        }
    }
    // A hidden tab does not poll (each poll checks every contract's text); it catches up as soon as it is shown again.
    setInterval(() => { if (!document.hidden) refreshSummaryOverview(); }, 30000);
    document.addEventListener('visibilitychange', () => { if (!document.hidden) refreshSummaryOverview(); });

    function renderStats(contracts) {
        refreshSummaryOverview();
        const total = contracts.length;
        let highRiskCount = 0;
        let pendingCount = 0;

        contracts.forEach(c => {
            if (c.risk_level === 'HIGH' || (!c.risk_level && c.risk_score >= 80)) highRiskCount++;
            if (c.status === 'ANALYZED') pendingCount++;
        });

        document.getElementById('stat-total').innerText = total;
        document.getElementById('stat-high-risk').innerText = highRiskCount;
        document.getElementById('stat-pending').innerText = pendingCount;
    }

    let activeDetailTab = {contractId: null, name: 'summary'};
    let summaryOverview = {contracts: {}, expiring: []};

    // Load single contract details

    // Modal Interactions
    openUploadBtn?.addEventListener('click', () => {  // only managers get the button
        uploadForm.reset();
        pageImages.clear();
        lastSelected = null;
        fileDropText.innerHTML = 'Kéo thả file vào đây, hoặc bấm để chọn file';
        showUploadError('');
        clearReadValues();
        inputChanged();
        document.getElementById('upload-file-hint').hidden = true;
        uploadModal.classList.add('active');
    });

    const uploadError = document.getElementById('upload-error');
    function showUploadError(message) {
        uploadError.textContent = message || '';
        uploadError.hidden = !message;
        if (message) uploadError.scrollIntoView({behavior: 'smooth', block: 'nearest'});
    }

    function closeModal() {
        uploadModal.classList.remove('active');
        SummaryPanel.clearQuick(document.getElementById('upload-quick-summary'));
    }

    const quickSummaryBtn = document.getElementById('btn-quick-summary');
    const quickSummaryBox = document.getElementById('upload-quick-summary');
    const fileWarning = document.getElementById('upload-file-warning');

    // The selection lives in pageImages (a drop never reaches fileInput.files); several photos are one document
    // that only the server can read, so the summary tools work on a single chosen file.
    const selectedFile = () => { const files = pageImages.files(); return files.length === 1 ? files[0] : null; };
    let lastSelected = null;

    function inputChanged() {
        SummaryPanel.clearQuick(quickSummaryBox);
        const problem = SummaryPanel.fileProblem(selectedFile());
        fileWarning.textContent = problem;
        fileWarning.hidden = !problem;
    }

    // Value and term are read from the document and shown for the person to confirm: each box gets the sentence it
    // was read from, or a note that the document does not state it. Nothing here calls the model.
    const READ_FIELDS = ['contract_code', 'title', 'contract_type', 'contract_value', 'start_date', 'end_date'];
    const TERM_FIELDS = ['contract_value', 'start_date', 'end_date'];
    const sourceNote = name => uploadForm.querySelector(`.upload-source[data-for="${name}"]`);

    function clearReadValues() {
        READ_FIELDS.forEach(name => { delete uploadForm.elements[name].dataset.auto; });
        TERM_FIELDS.forEach(name => { const note = sourceNote(name); note.hidden = true; note.textContent = ''; });
    }

    // A box the person typed in is theirs; a box this form filled from an earlier file or text may be refilled.
    const fillable = input => !input.value || input.value === input.dataset.auto;

    let readToken = 0;
    async function prefillFromDocument() {
        const file = selectedFile();
        const text = file ? '' : uploadForm.raw_content.value.trim();
        const hint = document.getElementById('upload-file-hint');
        hint.hidden = true;
        if (file ? SummaryPanel.fileProblem(file) : text.length < 40) return;
        const token = ++readToken;
        try {
            const values = await SummaryPanel.suggest(file, text);
            if (token !== readToken) return;  // the person chose another file or kept typing
            const sources = values.sources || {};
            let filled = 0;
            READ_FIELDS.forEach(name => {
                const input = uploadForm.elements[name];
                const value = values[name] === null || values[name] === undefined ? '' : String(values[name]);
                if (!fillable(input)) return;
                input.value = value;
                if (value) { input.dataset.auto = value; filled++; } else delete input.dataset.auto;
            });
            TERM_FIELDS.forEach(name => {
                const note = sourceNote(name);
                const found = values[name] !== null && values[name] !== undefined && values[name] !== '';
                note.textContent = found ? `Đọc từ: “${sources[name] || ''}”` : 'Không thấy trong văn bản: nhập tay nếu biết, hoặc để trống.';
                note.classList.toggle('missing', !found);
                note.hidden = false;
            });
            hint.textContent = filled ? `Đã điền sẵn ${filled} ô từ nội dung hợp đồng. Hãy kiểm tra lại trước khi lưu.` : '';
            hint.hidden = !filled;
        } catch (error) {
            console.warn('upload prefill:', error.message);  // the form still works by hand
        }
    }

    let typingTimer = null;
    uploadForm.raw_content.addEventListener('input', () => {
        inputChanged();
        clearTimeout(typingTimer);
        typingTimer = setTimeout(prefillFromDocument, 800);
    });
    quickSummaryBtn.addEventListener('click', async () => {
        const file = selectedFile();
        const text = uploadForm.raw_content.value.trim();
        if (!file && !text) {
            showUploadError('Chọn file hoặc dán nội dung hợp đồng trước.');
            return;
        }
        quickSummaryBtn.disabled = true;
        try {
            await SummaryPanel.quick(quickSummaryBox, file ? {file} : {text});
        } finally {
            quickSummaryBtn.disabled = false;
        }
    });

    closeUploadBtn.addEventListener('click', closeModal);
    cancelUploadBtn.addEventListener('click', closeModal);

    // Several photos are one document: numbered thumbnails let the user set the page order.
    const showSelection = (files) => {
        const chosen = files.length === 1 ? files[0] : null;
        if (chosen !== lastSelected || !files.length) {
            lastSelected = chosen;
            inputChanged();
            prefillFromDocument();
        }
        if (!files.length) return;
        fileDropText.innerHTML = files.length > 1
            ? `<strong>${files.length} ảnh</strong> sẽ được ghép thành một văn bản theo thứ tự bên dưới`
            : `<strong>File đã chọn:</strong> ${escapeHtml(files[0].name)}`;
    };
    const pageImages = window.PageImages.attach(fileInput, document.getElementById('page-image-list'), showSelection);

    fileDropZone.addEventListener('dragover', (e) => {
        e.preventDefault();
        fileDropZone.classList.add('dragover');
    });

    fileDropZone.addEventListener('dragleave', () => {
        fileDropZone.classList.remove('dragover');
    });

    fileDropZone.addEventListener('drop', (e) => {
        e.preventDefault();
        fileDropZone.classList.remove('dragover');
        if (e.dataTransfer.files.length > 0) {
            fileInput.files = e.dataTransfer.files;
            pageImages.set(e.dataTransfer.files);
        }
    });

    // Form Submit
    uploadForm.addEventListener('submit', async (e) => {
        e.preventDefault();
        
        const fileSelected = pageImages.files().length > 0;
        const pageError = pageImages.error();
        showUploadError('');
        if (pageError) {
            showUploadError(pageError);
            return;
        }
        const rawContentVal = uploadForm.raw_content.value.trim();
        
        if (!fileSelected && !rawContentVal) {
            showUploadError('Hãy tải file hợp đồng lên hoặc dán nội dung hợp đồng.');
            return;
        }

        const formData = pageImages.appendTo(new FormData(uploadForm));
        // An unchecked box is not sent at all; say no explicitly so the server default does not apply.
        formData.set('summarize', uploadForm.summarize && uploadForm.summarize.checked ? 'true' : 'false');
        // Show AI Scanner loader
        scannerLoader.classList.add('active');
        
        try {
            const res = await fetch('/api/contracts/', {
                method: 'POST',
                headers: {
                    'X-CSRFToken': getCookie('csrftoken')
                },
                body: formData
            });
            
            const data = await res.json();
            
            scannerLoader.classList.remove('active');
            if (res.ok && data.success) {
                const code = uploadForm.elements.contract_code.value;
                closeModal();
                currentContractId = data.contract_id;  // the new contract stays highlighted at the top of the list
                loadContracts(data.contract_id);
                showToast(`Đã tải lên hợp đồng ${code}. Bấm vào thẻ để mở chi tiết.`, 'success');
            } else {
                showUploadError(data.error || 'Không tải lên được. Hãy thử lại.');
            }

        } catch (err) {
            scannerLoader.classList.remove('active');
            console.error(err);
            showUploadError('Không kết nối được máy chủ. Kiểm tra mạng rồi thử lại.');
        }
    });

    // Master Risks Management Modal Interactions
    const openRisksBtn = document.getElementById('btn-open-risks-mgmt');
    const risksModal = document.getElementById('risks-modal');
    const closeRisksBtn = document.getElementById('btn-close-risks');
    const risksContainer = document.getElementById('modal-risks-container');
    const addRiskForm = document.getElementById('add-risk-form');

    async function loadMasterRisks() {
        risksContainer.innerHTML = `
            <div style="text-align: center; padding: 20px; color: var(--text-muted);">
                <i class="fa-solid fa-circle-notch fa-spin" style="font-size: 20px; margin-bottom: 8px;"></i>
                <p style="font-size: 12px;">Đang tải danh mục rủi ro...</p>
            </div>
        `;
        try {
            const res = await fetch('/api/risks/');
            if (!res.ok) throw new Error("Không tải được danh mục rủi ro");
            const data = await res.json();
            
            if (data.length === 0) {
                risksContainer.innerHTML = `<p style="color: var(--text-muted); font-style: italic; text-align: center; padding: 20px;">Chưa có loại rủi ro nào.</p>`;
                return;
            }
            
            let html = '';
            data.forEach(r => {
                let badgeClass = 'badge-medium';
                if (r.severity_level === 'HIGH' || r.severity_level === 'CRITICAL') {
                    badgeClass = 'badge-high';
                } else if (r.severity_level === 'LOW') {
                    badgeClass = 'badge-low';
                }
                
                let contractsHTML = '';
                if (r.contracts && r.contracts.length > 0) {
                    contractsHTML += `
                        <div style="margin-top: 8px; border-top: 1px dashed var(--panel-border); padding-top: 8px;">
                            <span style="font-size: 10.5px; color: var(--text-muted); display: block; margin-bottom: 6px;"><i class="fa-solid fa-link"></i> Hợp đồng liên quan:</span>
                            <div style="display: flex; flex-wrap: wrap; gap: 6px;">
                    `;
                    r.contracts.forEach(c => {
                        contractsHTML += `
                            <a href="#" onclick="event.preventDefault(); selectContractFromModal(${c.id})" style="font-size: 11px; background: rgba(37, 99, 235, 0.12); border: 1px solid rgba(37, 99, 235, 0.25); color: #05359d; padding: 3px 8px; border-radius: 4px; text-decoration: none; display: inline-flex; align-items: center; gap: 4px; transition: var(--transition);">
                                <i class="fa-solid fa-file-signature" style="font-size: 10px;"></i>
                                <span>${escapeHtml(c.contract_code)}</span>
                            </a>
                        `;
                    });
                    contractsHTML += `
                            </div>
                        </div>
                    `;
                } else {
                    contractsHTML += `
                        <div style="margin-top: 8px; border-top: 1px dashed var(--panel-border); padding-top: 6px; font-size: 10.5px; color: var(--text-muted); font-style: italic;">
                            Chưa có hợp đồng nào bị gắn rủi ro này.
                        </div>
                    `;
                }
                
                html += `
                    <div style="background: rgba(15, 23, 42, 0.027); border: 1px solid var(--panel-border); border-radius: 8px; padding: 12px; display: flex; flex-direction: column; gap: 6px;">
                        <div style="display: flex; justify-content: space-between; align-items: center;">
                            <strong style="color: #171a21; font-size: 13.5px;">${escapeHtml(r.risk_name)}</strong>
                            <span class="risk-badge ${badgeClass}" style="font-size: 10px; padding: 2px 6px;">${escapeHtml(r.severity_level)}</span>
                        </div>
                        <p style="font-size: 12px; color: var(--text-secondary); line-height: 1.4; margin: 0;">${escapeHtml(r.description || 'No description provided.')}</p>
                        ${contractsHTML}
                    </div>
                `;
            });
            risksContainer.innerHTML = html;
        } catch (err) {
            console.error(err);
            risksContainer.innerHTML = `<p style="color: var(--risk-high); font-size: 12px; text-align: center; padding: 20px;">Không tải được danh mục rủi ro.</p>`;
        }
    }

    const isAdmin = document.querySelector('.app-container').dataset.isAdmin === '1';
    const proposedSection = document.getElementById('proposed-risks-section');
    const proposedContainer = document.getElementById('modal-proposed-risks');

    async function loadProposedRisks() {
        if (!isAdmin) return;
        try {
            const res = await fetch('/api/risks/proposed/');
            if (!res.ok) throw new Error(`HTTP ${res.status}`);
            const data = await res.json();
            proposedSection.style.display = data.length ? 'flex' : 'none';
            proposedContainer.innerHTML = data.map((p, i) => `
                <div data-index="${i}" style="background: rgba(217, 119, 6, 0.06); border: 1px solid rgba(217, 119, 6, 0.3); border-radius: 8px; padding: 12px; display: flex; flex-direction: column; gap: 8px;">
                    <div style="display: flex; justify-content: space-between; gap: 8px; align-items: center;">
                        <input class="form-control proposed-name" value="${escapeHtml(p.name)}" style="font-weight: 600; font-size: 13px; padding: 6px 8px;">
                        <span style="font-size: 11px; color: var(--text-muted); white-space: nowrap;">${p.count} lần · ${p.contracts.map(c => escapeHtml(c.contract_code)).join(', ')}</span>
                    </div>
                    <p style="font-size: 12px; color: var(--text-secondary); margin: 0; line-height: 1.4;">${escapeHtml(p.example)}</p>
                    <div style="display: flex; gap: 8px; align-items: center; flex-wrap: wrap;">
                        <select class="form-control proposed-severity" style="width: auto; padding: 5px 8px; font-size: 12px;">
                            ${['LOW', 'MEDIUM', 'HIGH'].map(l => `<option value="${l}" ${l === p.severity_level ? 'selected' : ''}>${l}</option>`).join('')}
                        </select>
                        <button class="btn proposed-approve" type="button"><i class="fa-solid fa-check"></i> Duyệt thành danh mục</button>
                        <span class="proposed-status" style="font-size: 12px; color: var(--text-muted);"></span>
                    </div>
                </div>`).join('');
            proposedContainer.querySelectorAll('.proposed-approve').forEach(btn => btn.addEventListener('click', async () => {
                const card = btn.closest('[data-index]');
                const p = data[Number(card.dataset.index)];
                const status = card.querySelector('.proposed-status');
                btn.disabled = true;
                try {
                    const res = await fetch('/api/risks/proposed/', {
                        method: 'POST',
                        headers: {'Content-Type': 'application/json', 'X-CSRFToken': getCookie('csrftoken')},
                        body: JSON.stringify({name: p.name, rule_name: card.querySelector('.proposed-name').value.trim(),
                            severity_level: card.querySelector('.proposed-severity').value})
                    });
                    const out = await res.json().catch(() => ({}));
                    if (!res.ok) throw new Error(out.error || `HTTP ${res.status}`);
                    loadProposedRisks();
                    loadMasterRisks();
                } catch (err) {
                    status.textContent = `Không duyệt được: ${err.message}`;
                    btn.disabled = false;
                }
            }));
        } catch (err) {
            console.error(err);
        }
    }

    if (openRisksBtn) {
        openRisksBtn.addEventListener('click', () => {
            addRiskForm?.reset();  // managers only
            risksModal.classList.add('active');
            loadMasterRisks();
            loadProposedRisks();
        });
    }

    if (closeRisksBtn) {
        closeRisksBtn.addEventListener('click', () => {
            risksModal.classList.remove('active');
        });
    }

    if (addRiskForm) {
        addRiskForm.addEventListener('submit', async (e) => {
            e.preventDefault();
            const risk_name = addRiskForm.risk_name.value.trim();
            const severity_level = addRiskForm.severity_level.value;
            const description = addRiskForm.description.value.trim();
            
            try {
                const res = await fetch('/api/risks/', {
                    method: 'POST',
                    headers: {
                        'Content-Type': 'application/json',
                        'X-CSRFToken': getCookie('csrftoken')
                    },
                    body: JSON.stringify({ risk_name, severity_level, description })
                });
                const data = await res.json();
                if (data.success) {
                    addRiskForm.reset();
                    loadMasterRisks();
                } else {
                    alert("Không thêm được rủi ro: " + (data.error || "lỗi không rõ"));
                }
            } catch (err) {
                console.error(err);
                alert("Lỗi mạng: không thêm được loại rủi ro.");
            }
        });
    }

    // Init load
    const urlParams = new URLSearchParams(window.location.search);
    const initialContractId = urlParams.get('contract_id');
    const initialVersionId = urlParams.get('version_id');
    if (openUploadBtn && urlParams.get('upload') === '1') {
        openUploadBtn.click();
        uploadForm.elements.contract_code.focus();
    }
    if (initialContractId) {  // old links to /?contract_id=… now open the contract's own page
        openContract(initialContractId, null, initialVersionId, true);
        return;
    }
    loadContracts();
    if (canManage) ContractActions.showAnnouncedDeletion(restored => loadContracts(restored[0].id));
});

// Global handler to navigate to a contract from the risks modal
window.selectContractFromModal = function(id) {
    const risksModal = document.getElementById('risks-modal');
    if (risksModal) {
        risksModal.classList.remove('active');
    }
    
    openContract(id);
};

// Toast notification helper
window.showToast = function(message, type = 'error') {
    if (!document.getElementById('toast-styles')) {
        const style = document.createElement('style');
        style.id = 'toast-styles';
        style.innerHTML = `
            .toast-container {
                position: fixed;
                top: 24px;
                right: 24px;
                z-index: 9999;
                display: flex;
                flex-direction: column;
                gap: 12px;
                pointer-events: none;
            }
            .toast-card {
                background: #f4f6fa;
                border: 1px solid rgba(239, 68, 68, 0.2);
                border-left: 4px solid #ef4444;
                color: #171a21;
                padding: 16px 20px;
                border-radius: 12px;
                box-shadow: 0 10px 25px -5px rgba(15, 23, 42, 0.1), 0 8px 10px -6px rgba(15, 23, 42, 0.1);
                backdrop-filter: none;
                display: flex;
                align-items: center;
                gap: 16px;
                min-width: 320px;
                max-width: 450px;
                transform: translateX(120%);
                transition: transform 0.3s cubic-bezier(0.175, 0.885, 0.32, 1.275), opacity 0.3s ease;
                pointer-events: auto;
                opacity: 0;
            }
            .toast-card.show {
                transform: translateX(0);
                opacity: 1;
            }
            .toast-card.warning {
                border-left-color: #f59e0b;
                border-color: rgba(245, 158, 11, 0.2);
            }
            .toast-icon {
                font-size: 20px;
                color: #8d0c0c;
                flex-shrink: 0;
            }
            .toast-card.warning .toast-icon {
                color: #d48809;
            }
            .toast-card.success {
                border-left-color: #16a34a;
                border-color: rgba(22, 163, 74, 0.2);
            }
            .toast-card.success .toast-icon {
                color: #16a34a;
            }
            .toast-content {
                display: flex;
                flex-direction: column;
                gap: 4px;
            }
            .toast-title {
                font-family: 'Inter', sans-serif;
                font-weight: 600;
                font-size: 14.5px;
            }
            .toast-desc {
                font-size: 12.5px;
                color: rgba(23, 26, 33, 0.7);
                line-height: 1.4;
            }
            .toast-close {
                margin-left: auto;
                background: none;
                border: none;
                color: rgba(23, 26, 33, 0.4);
                cursor: pointer;
                padding: 4px;
                transition: color 0.2s;
            }
            .toast-close:hover {
                color: #171a21;
            }
        `;
        document.head.appendChild(style);
    }

    let container = document.querySelector('.toast-container');
    if (!container) {
        container = document.createElement('div');
        container.className = 'toast-container';
        document.body.appendChild(container);
    }

    const toast = document.createElement('div');
    toast.className = `toast-card ${type}`;
    
    const iconClass = type === 'warning' ? 'fa-solid fa-triangle-exclamation'
        : type === 'success' ? 'fa-solid fa-circle-check' : 'fa-solid fa-circle-exclamation';
    const titleText = type === 'warning' ? 'Cảnh Báo Hệ Thống'
        : type === 'success' ? 'Thành Công' : 'Lỗi Hệ Thống';

    toast.innerHTML = `
        <i class="${iconClass} toast-icon"></i>
        <div class="toast-content">
            <div class="toast-title">${titleText}</div>
            <div class="toast-desc">${escapeHtml(message)}</div>
        </div>
        <button class="toast-close"><i class="fa-solid fa-xmark"></i></button>
    `;

    container.appendChild(toast);

    setTimeout(() => {
        toast.classList.add('show');
    }, 10);

    const closeBtn = toast.querySelector('.toast-close');
    const dismiss = () => {
        toast.classList.remove('show');
        setTimeout(() => {
            toast.remove();
        }, 300);
    };

    closeBtn.addEventListener('click', dismiss);
    setTimeout(dismiss, 8000);
};

// Helper function to extract CSRF token from cookies
function getCookie(name) {
    let cookieValue = null;
    if (document.cookie && document.cookie !== '') {
        const cookies = document.cookie.split(';');
        for (let i = 0; i < cookies.length; i++) {
            const cookie = cookies[i].trim();
            if (cookie.substring(0, name.length + 1) === (name + '=')) {
                cookieValue = decodeURIComponent(cookie.substring(name.length + 1));
                break;
            }
        }
    }
    return cookieValue;
}


function escapeHtml(value) {
    return String(value ?? '').replace(/[&<>"']/g, c => ({'&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'}[c]));
}

const ENTITY_LABELS = {PARTY_A: 'Bên A', PARTY_B: 'Bên B', PARTY: 'Bên ký kết'};

// OCR can misread a digit silently, so numbers stay visibly tied to the original page.
function ocrNumbersHTML(text) {
    return String(text ?? '').split(/(\p{Nd}[\p{Nd}.,]*)/u).map((part, index) => index % 2
        ? `<mark title="Số do OCR đọc, hãy đối chiếu với ảnh gốc" style="background: rgba(245, 158, 11, 0.22); color: inherit; border-radius: 3px; padding: 0 2px;">${escapeHtml(part)}</mark>`
        : escapeHtml(part)).join('');
}

function sourcePagesHTML(contractId, versionId, pages) {
    if (!pages || !pages.length) return '';
    return `<div class="clause-source-pages" style="font-size: 12px; color: var(--text-muted); margin-bottom: 12px;">Số tô vàng do OCR đọc, hãy đối chiếu ảnh gốc: ${pages.map(page =>
        `<a href="/ai-extract/contracts/${encodeURIComponent(contractId)}/pages/${encodeURIComponent(page)}/?version_id=${encodeURIComponent(versionId)}" target="_blank" rel="noopener" style="color: #05359d;">Trang ${escapeHtml(page)}</a>`).join(', ')}</div>`;
}

function partiesHTML(parties) {
    if (!parties || !parties.length) return '';
    return `<div class="contract-parties" style="display: flex; gap: 12px; margin-bottom: 16px; flex-wrap: wrap;">${parties.map(p => `
        <div style="flex: 1; min-width: 200px; background: rgba(15, 23, 42, 0.027); border: 1px solid rgba(15, 23, 42, 0.112); border-radius: 10px; padding: 10px 14px;">
            <div style="font-size: 11px; color: var(--text-muted); text-transform: uppercase; letter-spacing: .5px;">${escapeHtml(p.label)}</div>
            <div style="font-size: 13.5px; color: #171a21; font-weight: 600;">${escapeHtml(p.name)}</div>
        </div>`).join('')}</div>`;
}

document.addEventListener('DOMContentLoaded', () => {
    const listContainer = document.getElementById('contracts-list-container');
    const detailPanel = document.getElementById('analysis-detail-panel');
    
    // Modal Elements
    const uploadModal = document.getElementById('upload-modal');
    const openUploadBtn = document.getElementById('btn-open-upload');
    const closeUploadBtn = document.getElementById('btn-close-upload');
    const cancelUploadBtn = document.getElementById('btn-cancel-upload');
    const uploadForm = document.getElementById('upload-form');
    // The amount read back in đồng under its box (also cleared when the form is reset).
    const uploadValue = document.getElementById('upload-value');
    if (uploadValue) {
        uploadValue.after(ContractActions.amountEcho(uploadValue));
        uploadForm.addEventListener('reset', () => setTimeout(() => uploadValue.dispatchEvent(new Event('input'))));
    }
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
            if (!res.ok) throw new Error("Failed to fetch contracts");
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

            const open = () => {
                if (selecting) {
                    selected.has(c.id) ? selected.delete(c.id) : selected.add(c.id);
                    card.classList.toggle('picked', selected.has(c.id));
                    card.querySelector('.card-pick').checked = selected.has(c.id);
                    updateBulkBar();
                    return;
                }
                document.querySelectorAll('.contract-card').forEach(cc => cc.classList.remove('active'));
                card.classList.add('active');
                showContractDetail(c.id);
            };
            card.addEventListener('click', open);
            card.addEventListener('keydown', event => {
                if (event.target !== card || (event.key !== 'Enter' && event.key !== ' ')) return;
                event.preventDefault();
                open();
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
        if (removedIds.some(id => id == currentContractId)) {
            currentContractId = null;
            detailPanel.innerHTML = `<div class="empty-state"><i class="fa-regular fa-file-lines" style="font-size: 64px;"></i>
                <h2>Chọn một hợp đồng</h2><p>Chọn hợp đồng trong danh sách bên trái để xem tóm tắt, rủi ro và điều khoản.</p></div>`;
        }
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
            SummaryPanel.renderExpiring(document.getElementById('expiring-strip'), summaryOverview, id => {
                document.querySelectorAll('.contract-card').forEach(card => card.classList.toggle('active', card.dataset.id == id));
                showContractDetail(id);
            });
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
    async function showContractDetail(id, versionId = null) {
        currentContractId = id;
        detailPanel.innerHTML = `
            <div style="display: flex; align-items: center; justify-content: center; height: 100%; color: var(--text-muted);">
                <i class="fa-solid fa-circle-notch fa-spin" style="font-size: 32px; margin-bottom: 12px;"></i>
            </div>
        `;

        try {
            const apiUrl = versionId ? `/api/contracts/${id}/?version_id=${versionId}` : `/api/contracts/${id}/`;
            const res = await fetch(apiUrl);
            if (!res.ok) {
                const errJson = await res.json().catch(() => ({}));
                throw new Error(errJson.error || "Failed to fetch contract details");
            }
            const data = await res.json();

            // Render risk assessment tab content
            let aiScanHTML = '';
            
            // 1. AI Analysis Status (Gauge & Findings or Pending message)
            if (data.status === 'ANALYZING') {
                aiScanHTML += `
                    <div style="text-align: center; color: var(--text-muted); padding: 32px 24px; display: flex; flex-direction: column; align-items: center; gap: 12px; background: rgba(15, 23, 42, 0.025); border: 1px dashed rgba(15, 23, 42, 0.112); border-radius: 12px; margin-bottom: 24px;">
                        <i class="fa-solid fa-circle-notch fa-spin" style="font-size: 36px; color: var(--accent-primary);"></i>
                        <h3 style="color: #171a21; font-family: 'Inter', sans-serif; font-size: 16px; margin: 0;">AI Scanning in Progress</h3>
                        <p style="max-width: 320px; font-size: 13px; color: var(--text-secondary); margin: 0;">Extracting agreement clauses and analyzing legal language...</p>
                    </div>
                `;
            } else if (data.analysis && data.analysis.model_name !== 'N/A') {
                const score = data.analysis.overall_score;
                let strokeColor = '#10b981';
                let scoreStatus = 'Low Risk';
                let scoreStatusClass = 'score-low';
                
                const level = ['HIGH', 'MEDIUM', 'LOW'].includes(data.analysis.risk_level) ? data.analysis.risk_level : score >= 80 ? 'HIGH' : score >= 50 ? 'MEDIUM' : 'LOW';
                if (level === 'HIGH') {
                    strokeColor = '#ef4444';
                    scoreStatus = 'High Risk';
                    scoreStatusClass = 'score-high';
                } else if (level === 'MEDIUM') {
                    strokeColor = '#f97316';
                    scoreStatus = 'Medium Risk';
                    scoreStatusClass = 'score-medium';
                }

                const r = 36;
                const circumference = 2 * Math.PI * r;
                const dashoffset = circumference - (score / 100) * circumference;

                let findingsHTML = '';
                if (data.findings && data.findings.length > 0) {
                    data.findings.forEach((f, i, all) => {
                        findingsHTML += `
                            ${f.is_suggestion && !(i > 0 && all[i - 1].is_suggestion) ? '<h5 class="section-title" style="margin-top: 18px; font-size: 14px;"><i class="fa-solid fa-pen-to-square"></i> Gợi ý soạn thảo <span style="font-weight: 400; color: var(--text-muted);">(không có điều luật làm căn cứ, không tính vào điểm rủi ro)</span></h5>' : ''}
                            <div class="finding-item">
                                <div class="finding-header" onclick="toggleFinding(this)">
                                    <div class="finding-left">
                                        ${f.is_suggestion ? '<span class="risk-badge badge-low">GỢI Ý</span>' : `<span class="risk-badge badge-${escapeHtml(f.risk_level.toLowerCase())}">${escapeHtml(f.risk_level)}</span>`}
                                        <span>${escapeHtml(f.risk_name)}</span>
                                    </div>
                                    <i class="fa-solid fa-chevron-down" style="color: var(--text-muted); font-size: 12px; transition: transform 0.2s;"></i>
                                </div>
                                <div class="finding-body" style="display: none;">
                                    <div class="finding-block">
                                        <div class="block-label">Điều khoản liên quan</div>
                                        <div class="block-text" style="font-weight: 500; color: #171a21;">${escapeHtml(f.clause_title || 'Toàn bộ hợp đồng')}</div>
                                    </div>
                                    <div class="finding-block">
                                        <div class="block-label">Risk Explanation</div>
                                        <div class="block-text">${escapeHtml(f.explanation)}</div>
                                    </div>
                                    ${f.disadvantaged_party ? `
                                    <div class="finding-block" style="margin-top: 8px;">
                                        <div class="block-label" style="color: #8d0c0c;"><i class="fa-solid fa-triangle-exclamation"></i> Bên gặp bất lợi / Disadvantaged Party</div>
                                        <div class="block-text" style="font-weight: 600; color: #9f0808;">${escapeHtml(f.disadvantaged_party)}</div>
                                    </div>` : ''}
                                    ${f.recommendation ? `
                                    <div class="rec-box">
                                        <div class="block-label" style="color: var(--risk-low);"><i class="fa-solid fa-lightbulb"></i> AI Recommendation</div>
                                        <div class="block-text">${escapeHtml(f.recommendation)}</div>
                                    </div>` : ''}
                                </div>
                            </div>
                        `;
                    });
                } else {
                    findingsHTML = `<p style="color: var(--text-muted); font-style: italic;">No specific risks identified.</p>`;
                }

                aiScanHTML += `
                    <h4 class="section-title"><i class="fa-solid fa-chart-line"></i> Risk Assessment Summary</h4>
                    <div class="gauge-area" style="margin-bottom: 20px;">
                        <div class="gauge-circle">
                            <svg>
                                <circle class="bg-circle" cx="40" cy="40" r="${r}"></circle>
                                <circle class="val-circle" cx="40" cy="40" r="${r}" style="stroke-dashoffset: ${dashoffset}; stroke: ${strokeColor};"></circle>
                            </svg>
                            <div class="gauge-text">${score}%</div>
                        </div>
                        <div class="gauge-desc">
                            <div class="gauge-label">Overall AI Threat Level</div>
                            <div class="gauge-status ${scoreStatusClass}">${scoreStatus}</div>
                        </div>
                    </div>

                    <div class="summary-box">
                        ${escapeHtml(data.analysis.summary)}
                    </div>

                    <h4 class="section-title"><i class="fa-solid fa-magnifying-glass-warning"></i> Detected Clause Violations</h4>
                    <div class="findings-list" style="margin-bottom: 24px;">
                        ${findingsHTML}
                    </div>
                `;
            } else {
                aiScanHTML += `
                    <div style="text-align: center; color: var(--text-muted); padding: 32px 24px; display: flex; flex-direction: column; align-items: center; gap: 12px; background: rgba(15, 23, 42, 0.025); border: 1px dashed rgba(15, 23, 42, 0.112); border-radius: 12px; margin-bottom: 24px;">
                        <i class="fa-solid fa-wand-magic-sparkles" style="font-size: 36px; color: var(--accent-primary);"></i>
                        <h3 style="color: #171a21; font-family: 'Inter', sans-serif; font-size: 16px; margin: 0;">Run AI Risk Scanner</h3>
                        <p style="max-width: 320px; font-size: 13px; line-height: 1.4; color: var(--text-secondary); margin: 0;">Click below to run the AI risk scanner to extract clauses and flag violations.</p>
                        <button class="btn btn-trigger-analysis" style="margin-top: 4px; background: #2563eb; border: none;">
                            <i class="fa-solid fa-play"></i> Phân tích rủi ro hợp đồng
                        </button>
                    </div>
                `;
            }

            let analysisHTML = `<div id="ai-scanner-results-container">${aiScanHTML}</div>`;

            // 2. Legal Expert Review Section (Always shown at the bottom)
            let reviewsHTML = '';
            if (data.reviews && data.reviews.length > 0) {
                data.reviews.forEach(r => {
                    reviewsHTML += `
                        <div class="review-card">
                            <div class="review-header">
                                <div class="reviewer-info">
                                    <i class="fa-solid fa-user-tie" style="color: var(--accent-primary);"></i>
                                    <span>${escapeHtml(r.reviewer)}</span>
                                </div>
                                <span class="risk-badge badge-${escapeHtml(String(r.final_risk_level).toLowerCase())}">Kết luận: ${escapeHtml(r.final_risk_level)}</span>
                            </div>
                            <div class="review-comment">"${escapeHtml(r.comment)}"</div>
                        </div>
                    `;
                });
            }

            const showReviewForm = Boolean(data.analysis) && (!data.reviews || data.reviews.length === 0) && data.status !== 'APPROVED';

            analysisHTML += `
                <div class="reviews-section">
                    <h4 class="section-title"><i class="fa-solid fa-user-shield"></i> Nhận xét kết quả phân tích AI</h4>
                    ${reviewsHTML}
                    
                    ${showReviewForm ? `
                    <form class="review-form" id="submit-review-form">
                        <div class="form-group">
                            <label class="form-label">Kết luận về mức rủi ro *</label>
                            <select class="form-control" name="final_risk_level" required>
                                <option value="LOW">Rủi ro thấp — chấp thuận hợp đồng</option>
                                <option value="MEDIUM" selected>Rủi ro trung bình — cần sửa trước khi ký</option>
                                <option value="HIGH">Rủi ro cao — từ chối hoặc đàm phán lại</option>
                            </select>
                        </div>
                        <div class="form-group">
                            <label class="form-label">Nhận xét về toàn bộ lần phân tích *</label>
                            <textarea class="form-control" name="comment" placeholder="Kết quả AI có đúng không, thiếu rủi ro nào, cần làm gì tiếp…" required></textarea>
                        </div>
                        <button type="submit" class="btn" style="align-self: flex-end; margin-top: 8px;">
                            <i class="fa-solid fa-signature"></i> Gửi nhận xét
                        </button>
                    </form>
                    ` : `
                    <div style="display: flex; gap: 8px; align-items: center; color: var(--risk-low); font-size: 13.5px; background: rgba(16, 185, 129, 0.05); padding: 12px; border-radius: 8px; border: 1px dashed rgba(16, 185, 129, 0.2);">
                        <i class="fa-solid fa-circle-check"></i>
                        <span>Expert review has been successfully submitted and the contract status has been marked as <strong>Approved</strong>.</span>
                    </div>
                    `}

                    <!-- Workflow Approval Block at the very bottom -->
                    <div class="workflow-section" style="margin-top: 24px; padding-top: 20px; border-top: 1px dashed rgba(15, 23, 42, 0.14);">
                        <h4 class="section-title"><i class="fa-solid fa-diagram-project"></i> Workflow Approval System</h4>
                        <div style="display: flex; justify-content: space-between; align-items: center; background: rgba(15, 23, 42, 0.025); padding: 16px 20px; border-radius: 12px; border: 1px solid rgba(15, 23, 42, 0.112); gap: 16px; flex-wrap: wrap;">
                            <div>
                                <h5 style="margin: 0 0 4px 0; color: #171a21; font-size: 14px; font-weight: 600;">Khởi tạo quy trình phê duyệt (Workflow)</h5>
                                <p style="margin: 0; color: var(--text-secondary); font-size: 12.5px; line-height: 1.4;">Đẩy hợp đồng và đánh giá rủi ro sang dịch vụ Workflow Service để khởi tạo luồng duyệt.</p>
                            </div>
                            <div style="display: flex; align-items: center; gap: 10px; flex-wrap: wrap;">
                                ${data.has_workflow && data.workflow_id ? `
                                <a href="/board/${data.workflow_id}/" target="_blank" style="color: #05359d; text-decoration: none; font-size: 12.5px; font-weight: 600; background: rgba(37, 99, 235, 0.12); padding: 8px 14px; border-radius: 8px; border: 1px solid rgba(37, 99, 235, 0.3); display: inline-flex; align-items: center; gap: 6px;" title="Mở trang chi tiết quy trình phê duyệt">
                                    <i class="fa-solid fa-route"></i> Xem chi tiết Workflow <i class="fa-solid fa-up-right-from-square" style="font-size: 11px;"></i>
                                </a>` : ''}
                                ${data.legal ? '<span style="font-size: 13px; color: var(--text-secondary);">Văn bản pháp luật không cần ký hay trình duyệt.</span>' : `<button class="btn btn-push-workflow" data-contract-id="${data.id}" style="background: #059669; color: #ffffff; border: none; font-weight: 600; padding: 10px 22px; font-size: 13.5px; display: flex; align-items: center; gap: 8px; box-shadow: 0 4px 14px rgba(16, 185, 129, 0.105); cursor: pointer; white-space: nowrap; border-radius: 8px;">
                                    ${data.has_workflow ? '<i class="fa-solid fa-arrows-rotate"></i> Re-push to Workflow' : '<i class="fa-solid fa-paper-plane"></i> Push to Workflow'}
                                </button>`}
                            </div>
                        </div>
                    </div>
                </div>
            `;

            // Render original clauses list HTML
            let clausesHTML = `
                ${partiesHTML(data.parties)}
            `;

            if (data.clauses && data.clauses.length > 0) {
                data.clauses.forEach(cl => {
                    clausesHTML += `
                        <div class="clause-item">
                            <div class="clause-title-text">
                                <i class="fa-solid fa-paragraph" style="color: var(--accent-primary);"></i>
                                <span>${escapeHtml(cl.title)}</span>
                            </div>
                            <div class="clause-body-text">${ocrNumbersHTML(cl.content).replace(/\n/g, '<br>')}</div>
                            ${sourcePagesHTML(data.id, data.active_version_id, cl.source_pages)}
                        </div>
                    `;
                });
            } else {
                clausesHTML += `
                    <div style="text-align: center; padding: 40px 24px; background: rgba(15, 23, 42, 0.025); border: 1px dashed rgba(15, 23, 42, 0.112); border-radius: 12px; display: flex; flex-direction: column; align-items: center; gap: 10px;">
                        <i class="fa-solid fa-file-circle-exclamation" style="font-size: 36px; color: var(--text-muted);"></i>
                        <h4 style="color: #171a21; font-family: 'Inter', sans-serif; font-size: 15px; margin: 0;">Chưa tìm thấy điều khoản (No Clauses Extracted)</h4>
                        <p style="max-width: 440px; font-size: 13px; color: var(--text-secondary); margin: 0; line-height: 1.5;">Bấm <strong>Trích xuất AI</strong> để tách điều khoản và các bên. Hệ thống chỉ tách khi tài liệu có số điều và nêu ít nhất hai bên ký kết.</p>
                    </div>
                `;
            }

            // Render the full detail panel structure
            detailPanel.innerHTML = `
                <div class="analysis-header">
                    <div class="analysis-title-area">
                        <h2 class="analysis-title">${escapeHtml(data.title)}</h2>
                        <div class="analysis-meta">
                            <div class="meta-tag"><i class="fa-solid fa-barcode"></i> ${escapeHtml(data.contract_code)}</div>
                            ${data.contract_type ? `<div class="meta-tag"><i class="fa-solid fa-tag"></i> ${escapeHtml(data.contract_type)}</div>` : ''}
                            <div class="meta-tag"><i class="fa-solid fa-coins"></i> ${escapeHtml(ContractActions.money(data.contract_value))}</div>
                            ${ContractActions.period(data.start_date, data.end_date) ? `<div class="meta-tag"><i class="fa-solid fa-calendar-days"></i> ${escapeHtml(ContractActions.period(data.start_date, data.end_date))}</div>` : ''}
                        </div>
                    </div>
                    <div style="display: flex; gap: 8px; flex-wrap: wrap; justify-content: flex-end;">
                        <button class="btn btn-trigger-analysis" data-contract-id="${data.id}" style="background: #2563eb; color: #ffffff; border: none; font-weight: 600; display: flex; align-items: center; gap: 6px; box-shadow: 0 4px 12px rgba(37, 99, 235, 0.105); cursor: pointer;">
                            <i class="fa-solid fa-wand-magic-sparkles"></i> Phân tích rủi ro hợp đồng
                        </button>
                        <a href="/contracts/${data.id}/" class="btn" style="background: var(--accent-primary); color: #ffffff; text-decoration: none;">
                            <i class="fa-solid fa-expand"></i> Mở trang đầy đủ
                        </a>
                        ${data.file_path ? `
                        <a href="${data.file_path}" target="_blank" download class="btn" style="background: rgba(15, 23, 42, 0.045); border: 1px solid rgba(15, 23, 42, 0.14); color: var(--text-main); box-shadow: none; text-decoration: none;">
                            <i class="fa-solid fa-file-pdf"></i> Tải file gốc
                        </a>` : ''}
                        <button type="button" class="btn btn-quiet" id="btn-dash-history" aria-haspopup="dialog"><i class="fa-solid fa-clock-rotate-left"></i> Lịch sử</button>
                        ${canManage ? `
                        <button type="button" class="btn btn-quiet" id="btn-dash-edit" aria-haspopup="dialog"><i class="fa-solid fa-pen"></i> Sửa</button>
                        <button type="button" class="btn btn-quiet btn-danger-quiet" id="btn-dash-delete" aria-haspopup="dialog"><i class="fa-solid fa-trash"></i> Xóa</button>` : ''}
                    </div>
                </div>

                <div class="tabs-header">
                    <button class="tab-btn active" id="btn-tab-summary"><i class="fa-solid fa-wand-magic-sparkles"></i> Tóm tắt</button>
                    <button class="tab-btn" id="btn-tab-analysis"><i class="fa-solid fa-chart-line"></i> Đánh giá rủi ro</button>
                    <button class="tab-btn" id="btn-tab-clauses"><i class="fa-solid fa-file-invoice"></i> Điều khoản (${data.clauses ? data.clauses.length : 0})</button>
                    <button class="tab-btn" id="btn-tab-fulltext"><i class="fa-solid fa-file-lines"></i> Toàn văn</button>
                </div>

                <div id="tab-summary" class="tab-content active">
                    <div id="dashboard-summary-panel"></div>
                </div>

                <div id="tab-analysis" class="tab-content">
                    ${analysisHTML}
                </div>

                <div id="tab-clauses" class="tab-content">
                    <div class="clauses-list">
                        ${clausesHTML}
                    </div>
                </div>

                <div id="tab-fulltext" class="tab-content">
                    <pre class="doc-preview-container">${escapeHtml(data.raw_content || 'Chưa có nội dung.')}</pre>
                </div>
            `;

            SummaryPanel.mount(document.getElementById('dashboard-summary-panel'),
                               {contractId: data.id, versionId: data.active_version_id});

            document.getElementById('btn-dash-history').addEventListener('click', event =>
                ContractActions.history(data, {opener: event.currentTarget}));
            document.getElementById('btn-dash-edit')?.addEventListener('click', event =>
                ContractActions.edit(data, {opener: event.currentTarget, versionId: data.active_version_id, onSaved: () => {
                    loadContracts(data.id);
                    showContractDetail(data.id, versionId);
                }}));
            document.getElementById('btn-dash-delete')?.addEventListener('click', event =>
                ContractActions.remove(data, {opener: event.currentTarget, onDeleted: () => afterContractsChanged([data.id]),
                                              onRestored: () => loadContracts(data.id)}));

            // Bind Tab Navigation Events
            const tabSummaryBtn = document.getElementById('btn-tab-summary');
            const tabSummaryContent = document.getElementById('tab-summary');
            const tabAnalysisBtn = document.getElementById('btn-tab-analysis');
            const tabClausesBtn = document.getElementById('btn-tab-clauses');
            const tabFulltextBtn = document.getElementById('btn-tab-fulltext');
            
            const tabAnalysisContent = document.getElementById('tab-analysis');
            const tabClausesContent = document.getElementById('tab-clauses');
            const tabFulltextContent = document.getElementById('tab-fulltext');

            function rememberTab(name) {
                activeDetailTab = {contractId: data.id, name};
            }

            function deactivateAllTabs() {
                tabSummaryBtn.classList.remove('active');
                tabSummaryContent.classList.remove('active');
                tabAnalysisBtn.classList.remove('active');
                tabClausesBtn.classList.remove('active');
                tabFulltextBtn.classList.remove('active');
                
                tabAnalysisContent.classList.remove('active');
                tabClausesContent.classList.remove('active');
                tabFulltextContent.classList.remove('active');
            }

            tabSummaryBtn.addEventListener('click', () => {
                deactivateAllTabs();
                tabSummaryBtn.classList.add('active');
                tabSummaryContent.classList.add('active');
                rememberTab('summary');
            });

            tabAnalysisBtn.addEventListener('click', () => {
                deactivateAllTabs();
                tabAnalysisBtn.classList.add('active');
                tabAnalysisContent.classList.add('active');
                rememberTab('analysis');
            });

            tabClausesBtn.addEventListener('click', () => {
                deactivateAllTabs();
                tabClausesBtn.classList.add('active');
                tabClausesContent.classList.add('active');
                rememberTab('clauses');
            });

            tabFulltextBtn.addEventListener('click', () => {
                deactivateAllTabs();
                tabFulltextBtn.classList.add('active');
                tabFulltextContent.classList.add('active');
                rememberTab('fulltext');
            });

            if (activeDetailTab.contractId === data.id && activeDetailTab.name !== 'summary') {
                document.getElementById(`btn-tab-${activeDetailTab.name}`).click();
            }


            // Bind Run AI Analysis Event if present
            const triggerAnalysisBtns = document.querySelectorAll('.btn-trigger-analysis, #btn-trigger-analysis');
            triggerAnalysisBtns.forEach(btn => {
                btn.addEventListener('click', async (e) => {
                    e.preventDefault();
                    e.stopPropagation();

                    const targetContractId = btn.dataset.contractId || data.id;
                    rememberTab('analysis');

                    // 1. Ensure Risk Assessment tab is active
                    const tabAnalysisBtn = document.getElementById('btn-tab-analysis');
                    const tabAnalysisContent = document.getElementById('tab-analysis');
                    if (tabAnalysisBtn && tabAnalysisContent) {
                        document.querySelectorAll('.tab-btn').forEach(b => b.classList.remove('active'));
                        document.querySelectorAll('.tab-content').forEach(c => c.classList.remove('active'));
                        tabAnalysisBtn.classList.add('active');
                        tabAnalysisContent.classList.add('active');
                    }
                    
                    // 2. Disable trigger buttons to prevent duplicate clicks
                    triggerAnalysisBtns.forEach(b => {
                        b.disabled = true;
                        b.style.opacity = '0.7';
                        b.innerHTML = `<i class="fa-solid fa-circle-notch fa-spin"></i> Đang phân tích…`;
                    });

                    // 3. Render inline loading indicator strictly inside AI scanner section (keeping Legal Expert Review intact)
                    const scannerContainer = document.getElementById('ai-scanner-results-container') || tabAnalysisContent;
                    if (scannerContainer) {
                        scannerContainer.innerHTML = `
                            <div class="risk-loading-card" style="text-align: center; color: var(--text-muted); padding: 50px 24px; display: flex; flex-direction: column; align-items: center; justify-content: center; gap: 16px; background: rgba(37, 99, 235, 0.04); border: 1px dashed rgba(37, 99, 235, 0.3); border-radius: 12px; margin: 12px 0;">
                                <div style="position: relative; width: 64px; height: 64px; display: flex; align-items: center; justify-content: center;">
                                    <i class="fa-solid fa-wand-magic-sparkles" style="font-size: 28px; color: #05359d;"></i>
                                    <div style="position: absolute; top:0; left:0; width:64px; height:64px; border:3px solid rgba(37, 99, 235, 0.15); border-top-color:#2563eb; border-radius:50%; animation:spin 1s linear infinite;"></div>
                                </div>
                                <div>
                                    <h3 style="color: #171a21; font-family: 'Inter', sans-serif; font-size: 17px; margin: 0 0 6px 0; font-weight: 700;">Đang phân tích rủi ro hợp đồng</h3>
                                    <p id="dash-risk-progress" style="max-width: 400px; font-size: 13px; color: var(--text-secondary); margin: 0; line-height: 1.5;">Từng điều khoản được đối chiếu với văn bản pháp luật và danh mục rủi ro của hệ thống…</p>
                                </div>
                            </div>
                        `;
                    }
                    
                    try {
                        const runRes = await fetch(`/api/contracts/${targetContractId}/analyze/`, {
                            method: 'POST',
                            headers: {
                                'X-CSRFToken': getCookie('csrftoken')
                            }
                        });
                        const runData = await runRes.json();
                        
                        if (runData.success) {
                            // The analysis runs as a background job: follow it until it ends.
                            let job = null;
                            for (;;) {
                                await new Promise(resolve => setTimeout(resolve, 4000));
                                job = (await (await fetch(`/api/ai/bulk/${runData.job_id}/`)).json()).job;
                                const item = job && job.items && job.items[0];
                                const line = document.getElementById('dash-risk-progress');
                                if (line && item && item.progress) {
                                    const p = item.progress;
                                    line.textContent = p.stage === 'clauses' ? `Đã phân tích ${p.done}/${p.total} điều khoản…`
                                        : p.stage === 'whole_contract' ? 'Đang đánh giá rủi ro chung của toàn hợp đồng…' : 'Đang tìm văn bản pháp luật liên quan…';
                                }
                                if (!job || ['complete', 'partial', 'failed'].includes(job.status)) break;
                            }
                            await showContractDetail(targetContractId);
                            await loadContracts(targetContractId);
                            if (job && job.status === 'complete') {
                                showToast("Phân tích rủi ro hoàn tất.", "success");
                            } else {
                                showToast((job && job.items && job.items[0] && job.items[0].error) || "Chưa phân tích được hợp đồng.", "error");
                            }
                        } else {
                            const errorMsg = runData.error || "Unknown error";
                            const isModelError = errorMsg.includes("503") || errorMsg.includes("communication failed") || errorMsg.includes("not loaded");
                            if (isModelError) {
                                showToast("Hệ thống chưa kết nối được với mô hình AI. Vui lòng tải mô hình hoặc kích hoạt GPU để tiến hành phân tích hợp đồng.", "warning");
                            } else {
                                showToast(errorMsg, "error");
                            }
                            await showContractDetail(targetContractId);
                        }
                    } catch (err) {
                        console.error(err);
                        showToast("Lỗi kết nối: Không thể gửi yêu cầu phân tích tới hệ thống.", "error");
                        await showContractDetail(targetContractId);
                    }
                });
            });

            // Bind Push to Workflow Event
            detailPanel.querySelectorAll('.btn-push-workflow').forEach(btn => {
                btn.addEventListener('click', async () => {
                    const targetContractId = btn.getAttribute('data-contract-id') || currentContractId;
                    btn.disabled = true;
                    btn.innerHTML = '<i class="fa-solid fa-circle-notch fa-spin"></i> Pushing...';

                    try {
                        const wfRes = await fetch(`/api/contracts/${targetContractId}/workflow/`, {
                            method: 'POST',
                            headers: {
                                'Content-Type': 'application/json',
                                'X-CSRFToken': getCookie('csrftoken')
                            },
                            body: JSON.stringify({ version_id: data.active_version_id || null })
                        });
                        const wfData = await wfRes.json();
                        if (wfData.sign_url) { location.href = wfData.sign_url; return; }  // the version must be signed first
                        
                        if (wfData.success) {
                            showToast("Đã đẩy hợp đồng lên quy trình phê duyệt Workflow thành công!", "success");
                            await showContractDetail(targetContractId);
                            await loadContracts(targetContractId);
                        } else {
                            showToast("Lỗi đẩy Workflow: " + (wfData.error || "Không thể đẩy workflow"), "error");
                        }
                    } catch (err) {
                        console.error(err);
                        showToast("Không thể kết nối với dịch vụ Workflow.", "error");
                    } finally {
                        btn.disabled = false;
                        btn.innerHTML = '<i class="fa-solid fa-paper-plane"></i> Push to Workflow';
                    }
                });
            });

            // Bind Review Form Event if present
            const reviewForm = document.getElementById('submit-review-form');
            if (reviewForm) {
                reviewForm.addEventListener('submit', async (e) => {
                    e.preventDefault();
                    const final_risk_level = reviewForm.final_risk_level.value;
                    const comment = reviewForm.comment.value;
                    
                    const analysisId = (data.analysis && data.analysis.id) ? data.analysis.id : null;
                    if (!analysisId) {
                        showToast("Chưa có kết quả phân tích AI để tiến hành ký duyệt.", "warning");
                        return;
                    }
                    
                    try {
                        const rRes = await fetch(`/api/analyses/${analysisId}/review/`, {
                            method: 'POST',
                            headers: {
                                'Content-Type': 'application/json',
                                'X-CSRFToken': getCookie('csrftoken')
                            },
                            body: JSON.stringify({ final_risk_level, comment })
                        });
                        
                        const rData = await rRes.json();
                        if (rData.success) {
                            // Reload details and list to update status
                            showContractDetail(currentContractId);
                            loadContracts(currentContractId);
                        } else {
                            showToast("Lỗi gửi đánh giá: " + (rData.error || "Unknown error"), "error");
                        }
                    } catch (err) {
                        console.error(err);
                        showToast("Không thể gửi yêu cầu đánh giá.", "error");
                    }
                });
            }

        } catch (err) {
            console.error(err);
            detailPanel.innerHTML = `
                <div class="empty-state" style="color: var(--risk-high)">
                    <i class="fa-solid fa-triangle-exclamation" style="font-size: 64px;"></i>
                    <h2>Không tải được hợp đồng</h2>
                    <p>${escapeHtml(err.message || 'Không tải được dữ liệu của hợp đồng này.')}</p>
                </div>
            `;
        }
    }

    // Modal Interactions
    openUploadBtn?.addEventListener('click', () => {  // only managers get the button
        uploadForm.reset();
        pageImages.clear();
        lastSelected = null;
        fileDropText.innerHTML = 'Kéo thả file vào đây, hoặc bấm để chọn file';
        showUploadError('');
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

    // Prefill only what the person has not typed; they review it before saving.
    async function prefillFromFile() {
        const file = selectedFile();
        const hint = document.getElementById('upload-file-hint');
        hint.hidden = true;
        if (!file || SummaryPanel.fileProblem(file)) return;
        try {
            const values = await SummaryPanel.suggest(file);
            if (selectedFile() !== file) return;
            const filled = Object.entries(values).filter(([name, value]) => {
                const input = uploadForm.elements[name];
                if (!input || !value || input.value) return false;
                input.value = value;
                return true;
            });
            hint.textContent = filled.length ? `Đã gợi ý ${filled.length} ô từ nội dung file. Hãy kiểm tra lại trước khi lưu.` : '';
            hint.hidden = !filled.length;
        } catch (error) {
            console.warn('upload prefill:', error.message);  // the form still works by hand
        }
    }

    uploadForm.raw_content.addEventListener('input', inputChanged);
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
            prefillFromFile();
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
        const startDate = uploadForm.elements.start_date.value, endDate = uploadForm.elements.end_date.value;
        if (startDate && endDate && endDate < startDate) {
            showUploadError('Ngày kết thúc phải sau ngày bắt đầu.');
            return;
        }
        if (Number(uploadForm.elements.contract_value.value) < 0) {
            showUploadError('Giá trị hợp đồng phải là số không âm.');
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
                closeModal();
                loadContracts(data.contract_id);
                showContractDetail(data.contract_id);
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
                <p style="font-size: 12px;">Loading risk categories...</p>
            </div>
        `;
        try {
            const res = await fetch('/api/risks/');
            if (!res.ok) throw new Error("Failed to load risks");
            const data = await res.json();
            
            if (data.length === 0) {
                risksContainer.innerHTML = `<p style="color: var(--text-muted); font-style: italic; text-align: center; padding: 20px;">No risk definitions found.</p>`;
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
                            <span style="font-size: 10.5px; color: var(--text-muted); display: block; margin-bottom: 6px;"><i class="fa-solid fa-link"></i> Associated Contracts:</span>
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
                            No contracts currently flagged with this risk.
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
            risksContainer.innerHTML = `<p style="color: var(--risk-high); font-size: 12px; text-align: center; padding: 20px;">Error loading risks.</p>`;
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
                        <button class="btn proposed-approve" type="button" style="padding: 6px 12px; font-size: 12px;"><i class="fa-solid fa-check"></i> Duyệt thành danh mục</button>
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
                    alert("Failed to add risk: " + (data.error || "Unknown error"));
                }
            } catch (err) {
                console.error(err);
                alert("Network error: Failed to add new risk category.");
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
    loadContracts(initialContractId);
    if (canManage) ContractActions.showAnnouncedDeletion(restored => loadContracts(restored[0].id));
    if (initialContractId) {
        showContractDetail(initialContractId, initialVersionId);
    }
});

// Toggle Clause finding details open/close (Global handler)
window.toggleFinding = function(header) {
    const item = header.parentElement;
    item.classList.toggle('active');
    
    const body = item.querySelector('.finding-body');
    const icon = header.querySelector('i');
    
    if (item.classList.contains('active')) {
        body.style.display = 'flex';
        icon.style.transform = 'rotate(180deg)';
    } else {
        body.style.display = 'none';
        icon.style.transform = 'rotate(0deg)';
    }
};

// Global handler to navigate to a contract from the risks modal
window.selectContractFromModal = function(id) {
    const risksModal = document.getElementById('risks-modal');
    if (risksModal) {
        risksModal.classList.remove('active');
    }
    
    // Find contract card in the registry list, highlight it and click it
    const card = document.querySelector(`.contract-card[data-id="${id}"]`);
    if (card) {
        card.click();
        card.scrollIntoView({ behavior: 'smooth', block: 'nearest' });
    }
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
    
    const iconClass = type === 'warning' ? 'fa-solid fa-triangle-exclamation' : 'fa-solid fa-circle-exclamation';
    const titleText = type === 'warning' ? 'Cảnh Báo Hệ Thống' : 'Lỗi Hệ Thống';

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


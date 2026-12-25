function escapeHtml(value) {
    return String(value ?? '').replace(/[&<>"']/g, c => ({'&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'}[c]));
}

const ENTITY_LABELS = {PARTY_A: 'Bên A', PARTY_B: 'Bên B', PARTY: 'Bên ký kết', CLAUSE_HEADING: 'Điều khoản', ENTITY: 'Thực thể'};

// OCR can misread a digit silently, so numbers stay visibly tied to the original page.
function ocrNumbersHTML(text) {
    return String(text ?? '').split(/(\p{Nd}[\p{Nd}.,]*)/u).map((part, index) => index % 2
        ? `<mark title="Số do OCR đọc, hãy đối chiếu với ảnh gốc" style="background: rgba(245, 158, 11, 0.22); color: inherit; border-radius: 3px; padding: 0 2px;">${escapeHtml(part)}</mark>`
        : escapeHtml(part)).join('');
}

// Extracted entities and linked references are marked where they occur; stored quotes have their line breaks folded
// into spaces. A reference opens the clause it points to.
function clauseTextHTML(text, entities, links) {
    const fold = s => String(s || '').split(/\s+/).filter(Boolean).join(' ');
    const refs = {};
    (links || []).filter(l => l.kind.startsWith('reference') && fold(l.quote)).forEach(l => { refs[fold(l.quote)] = refs[fold(l.quote)] || l; });
    // Entities that actually link this clause to others: name -> the clauses that also mention it.
    const bridges = {};
    (links || []).filter(l => l.kind === 'entity' && fold(l.quote)).forEach(l => (bridges[fold(l.quote).toLowerCase()] = bridges[fold(l.quote).toLowerCase()] || []).push(l));
    // What each value is in the text ("ngày sinh của …"), from the model review; shown in the mark's tooltip.
    const roles = {};
    (entities || []).filter(e => e.role).forEach(e => { roles[fold(e.entity_value).toLowerCase()] = roles[fold(e.entity_value).toLowerCase()] || e.role; });
    const roleText = part => roles[fold(part).toLowerCase()] ? '. Vai trò: ' + roles[fold(part).toLowerCase()] : '';
    const names = [...new Set((entities || []).map(e => fold(e.entity_value)).filter(Boolean)
        .concat(Object.keys(refs), (links || []).filter(l => l.kind === 'entity').map(l => fold(l.quote)).filter(Boolean)))]
        .sort((a, b) => b.length - a.length);
    if (!names.length) return ocrNumbersHTML(text);
    const pattern = new RegExp(`(${names.map(n => n.replace(/[.*+?^${}()|[\]\\]/g, '\\$&').replace(/ /g, '\\s+')).join('|')})`, 'u');
    return String(text ?? '').split(pattern).map((part, index) => {
        if (!(index % 2)) return ocrNumbersHTML(part);
        const ref = refs[fold(part)];
        const bridge = !ref && bridges[fold(part).toLowerCase()];
        if (bridge) {
            const first = bridge.find(l => l.target_id);
            const open = first ? ` onclick="openLinkedClause(${Number(first.target_id)}); return false;" role="button" tabindex="0"` : '';
            return `<mark title="${escapeHtml('Thực thể dùng để nối. Cũng có ở: ' + bridge.map(l => l.target_title).join(', ') + roleText(part))}"${open} style="background: rgba(147, 51, 234, 0.16); color: inherit; border-radius: 3px; padding: 0 2px; cursor: ${first ? 'pointer' : 'default'}; border-bottom: 1.5px solid rgba(147, 51, 234, 0.7);">${ocrNumbersHTML(part)}</mark>`;
        }
        if (!ref) return `<mark title="${escapeHtml('Thực thể đã trích, không nối sang điều khoản khác' + roleText(part))}" style="background: rgba(37, 99, 235, 0.15); color: inherit; border-radius: 3px; padding: 0 2px;">${ocrNumbersHTML(part)}</mark>`;
        const sure = ref.kind === 'reference';
        const title = `${sure ? 'Tham chiếu' : 'Tham chiếu chưa chắc'} → ${ref.target_title}`;
        const open = ref.target_id ? ` onclick="openLinkedClause(${Number(ref.target_id)}); return false;" role="button" tabindex="0"` : '';
        return `<mark title="${escapeHtml(title)}"${open} style="background: rgba(22, 163, 74, 0.16); color: inherit; border-radius: 3px; padding: 0 2px; cursor: ${ref.target_id ? 'pointer' : 'default'}; border-bottom: 1.5px ${sure ? 'solid' : 'dashed'} rgba(22, 163, 74, 0.7);">${ocrNumbersHTML(part)}</mark>`;
    }).join('');
}

function sourcePagesHTML(contractId, versionId, pages) {
    if (!pages || !pages.length) return '';
    return `<div class="clause-source-pages" style="font-size: 12px; color: var(--text-muted); margin-bottom: 12px;">Tô tím: thực thể dùng để nối sang điều khoản khác (di chuột để xem, bấm để mở). Tô xanh dương: thực thể đã trích nhưng không nối. Tô xanh lá: đoạn dẫn chiếu tới điều khoản khác (bấm để mở; gạch đứt là chưa chắc). Số tô vàng do OCR đọc, hãy đối chiếu ảnh gốc: ${pages.map(page =>
        `<a href="/ai-extract/contracts/${encodeURIComponent(contractId)}/pages/${encodeURIComponent(page)}/?version_id=${encodeURIComponent(versionId)}" target="_blank" rel="noopener" style="color: #05359d;">Trang ${escapeHtml(page)}</a>`).join(', ')}</div>`;
}

// The scan replaces the analysis tab, so its result is shown on a fresh page.
// The badge states the analysis's own level (a single HIGH finding is a high-risk contract); the score only sets it
// when no level was stored.
function gaugeLevel(score, level) {
    const key = ['HIGH', 'MEDIUM', 'LOW'].includes(level) ? level : score >= 80 ? 'HIGH' : score >= 50 ? 'MEDIUM' : 'LOW';
    return {HIGH: ['#ef4444', 'High Risk', 'score-high'], MEDIUM: ['#f97316', 'Medium Risk', 'score-medium'],
            LOW: ['#10b981', 'Low Risk', 'score-low']}[key];
}

function reloadWithToast(message, type) {
    try {
        sessionStorage.setItem('contract-detail-toast', JSON.stringify({message, type}));
    } catch (err) {
        console.error(err);
    }
    window.location.reload();
}

document.addEventListener('DOMContentLoaded', () => {
    try {
        const pending = JSON.parse(sessionStorage.getItem('contract-detail-toast') || 'null');
        sessionStorage.removeItem('contract-detail-toast');
        if (pending) showToast(pending.message, pending.type);
    } catch (err) {
        console.error(err);
    }

    // 0. Auto Initial AJAX Fetch on page load
    const pathParts = window.location.pathname.split('/').filter(Boolean);
    const contractId = pathParts[1];
    const urlParams = new URLSearchParams(window.location.search);
    const versionId = urlParams.get('version_id');
    if (contractId && window.refreshContractDetailViaAjax) {
        window.refreshContractDetailViaAjax(contractId, versionId);
    }
    // 1. Gauge Animation
    const gauge = document.getElementById('gauge-val');
    const gaugeStatus = document.getElementById('gauge-status');
    
    if (gauge) {
        const score = parseFloat(gauge.dataset.score);
        const r = 36;
        const circumference = 2 * Math.PI * r;
        const offset = circumference - (score / 100) * circumference;
        
        // Trigger stroke offset transition
        setTimeout(() => {
            gauge.style.strokeDashoffset = offset;
        }, 100);
        
        // Color the circle and update status text
        const [color, label, cls] = gaugeLevel(score, gauge.dataset.level);
        gauge.style.stroke = color;
        gaugeStatus.innerHTML = label;
        gaugeStatus.className = 'gauge-status ' + cls;
    }

    // 2. Expert Review Form Handling
    const reviewForm = document.getElementById('detail-review-form');
    if (reviewForm) {
        reviewForm.addEventListener('submit', async (e) => {
            e.preventDefault();
            const analysisId = reviewForm.dataset.analysisId;
            const final_risk_level = reviewForm.final_risk_level.value;
            const comment = reviewForm.comment.value;
            
            try {
                const res = await fetch(`/api/analyses/${analysisId}/review/`, {
                    method: 'POST',
                    headers: {
                        'Content-Type': 'application/json',
                        'X-CSRFToken': getCookie('csrftoken')
                    },
                    body: JSON.stringify({ final_risk_level, comment })
                });
                
                const data = await res.json();
                if (data.success) {
                    // The review section is drawn by the page, not by the data refresh: reload to show it.
                    reloadWithToast("Đã gửi nhận xét.", "success");
                } else {
                    alert("Không gửi được yêu cầu duyệt: " + (data.error || "lỗi không rõ"));
                }
            } catch (err) {
                console.error(err);
                alert("Không gửi được yêu cầu duyệt.");
            }
        });
    }

    // 3. Run/Re-run AI Analysis Trigger (Detailed Page)
    const triggerButtons = document.querySelectorAll('#btn-detail-trigger-analysis, #btn-detail-reanalyze');
    
    const analysisTab = document.getElementById('analysis-tab');

    const setAnalyzing = () => triggerButtons.forEach(b => {
        b.disabled = true;
        b.style.opacity = '0.7';
        b.innerHTML = `<i class="fa-solid fa-circle-notch fa-spin"></i> Đang phân tích…`;
    });

    // A progress card inside the Risk Assessment section, updated from the background job
    const showRiskProgress = text => {
        if (!analysisTab) return;
        analysisTab.innerHTML = `
            <div class="risk-loading-card" style="text-align: center; color: var(--text-muted); padding: 50px 24px; display: flex; flex-direction: column; align-items: center; justify-content: center; gap: 16px; background: rgba(37, 99, 235, 0.04); border: 1px dashed rgba(37, 99, 235, 0.3); border-radius: 12px; margin: 12px 0;">
                <div style="position: relative; width: 64px; height: 64px; display: flex; align-items: center; justify-content: center;">
                    <i class="fa-solid fa-wand-magic-sparkles" style="font-size: 28px; color: #05359d;"></i>
                    <div style="position: absolute; top:0; left:0; width:64px; height:64px; border:3px solid rgba(37, 99, 235, 0.15); border-top-color:#2563eb; border-radius:50%; animation:spin 1s linear infinite;"></div>
                </div>
                <div>
                    <h3 style="color: #171a21; font-family: 'Inter', sans-serif; font-size: 17px; margin: 0 0 6px 0; font-weight: 700;">Đang phân tích rủi ro hợp đồng</h3>
                    <p id="risk-progress-text" style="max-width: 420px; font-size: 13px; color: var(--text-secondary); margin: 0; line-height: 1.5;"></p>
                </div>
            </div>`;
        const line = document.getElementById('risk-progress-text');
        if (line) line.textContent = text;
    };
    const stageText = item => {
        const p = item && item.progress;
        if (!item || item.status === 'waiting') return 'Đang chờ trong hàng đợi (mỗi lúc xử lý một tài liệu)…';
        if (!p) return 'Đang chuẩn bị các điều khoản…';
        if (p.stage === 'retrieving_law') return `Đang tìm văn bản pháp luật cho ${p.total} điều khoản…`;
        if (p.stage === 'clauses') return `Đã phân tích ${p.done}/${p.total} điều khoản, đối chiếu với luật và các điều khoản liên quan…`;
        if (p.stage === 'whole_contract') return 'Đang đánh giá rủi ro chung của toàn hợp đồng…';
        return 'Đang phân tích…';
    };

    // The analysis runs as a background job, started by the button or by the end of the extraction. One the user did not
    // start never reloads the page by itself: something may be half typed in it.
    const followRisk = async (contractId, automatic) => {
        try {
            const job = (await (await fetch(`/api/ai/contracts/${contractId}/extraction-status/`)).json()).risk;
            if (job && !['waiting', 'running'].includes(job.status)) {
                const done = job.status === 'complete';
                const text = done ? 'Phân tích rủi ro hoàn tất.' : job.error || 'Chưa phân tích được hợp đồng.';
                if (!automatic) { reloadWithToast(text, done ? 'success' : 'error'); return; }
                document.getElementById('extraction-progress-label').textContent = `Đã trích xuất xong. ${text}`;
                analysisTab.innerHTML = `<div style="text-align: center; padding: 40px 24px;"><button type="button" class="btn" onclick="location.reload()">${done ? 'Xem kết quả phân tích rủi ro' : 'Tải lại trang để phân tích lại'}</button></div>`;
                // The spinner and the ANALYZING badge would otherwise stay until a reload.
                triggerButtons.forEach(b => {
                    b.disabled = false;
                    b.style.opacity = '1';
                    b.title = '';
                    b.innerHTML = '<i class="fa-solid fa-wand-magic-sparkles"></i> Phân tích rủi ro hợp đồng';
                });
                window.refreshContractDetailViaAjax(contractId, new URL(location.href).searchParams.get('version_id'));
                showToast(text, done ? 'success' : 'error');
                return;
            }
            showRiskProgress(stageText(job));
        } catch (err) {
            console.error(err);
        }
        setTimeout(() => followRisk(contractId, automatic), 4000);
    };

    triggerButtons.forEach(btn => {
        btn.addEventListener('click', async () => {
            const contractId = btn.dataset.contractId;

            // 1. Ensure Risk Analysis tab is active
            const panelTabBtns = document.querySelectorAll('.panel-tab-btn');
            panelTabBtns.forEach(b => {
                b.classList.remove('active');
                if (b.dataset.target === 'analysis-tab') {
                    b.classList.add('active');
                }
            });
            const panes = document.querySelectorAll('.tab-content-wrapper > .tab-pane');
            panes.forEach(pane => {
                if (pane.id === 'analysis-tab') {
                    pane.style.display = 'block';
                    pane.classList.add('active');
                } else {
                    pane.style.display = 'none';
                    pane.classList.remove('active');
                }
            });

            setAnalyzing();
            showRiskProgress('Đang gửi yêu cầu…');

            try {
                const res = await fetch(`/api/contracts/${contractId}/analyze/`, {
                    method: 'POST',
                    headers: {
                        'X-CSRFToken': getCookie('csrftoken')
                    }
                });
                const data = await res.json();
                if (!data.success) {
                    reloadWithToast(data.error || "Chưa phân tích được hợp đồng.", "error");
                    return;
                }
                followRisk(contractId, false);
            } catch (err) {
                console.error(err);
                reloadWithToast("Lỗi kết nối: Không thể gửi yêu cầu phân tích tới hệ thống.", "error");
            }
        });
    });

    // 3b. Extraction progress: an uploaded document extracts in the background; the risk analysis opens when it is done.
    const extraction = document.getElementById('extraction-progress');
    if (extraction) {
        const label = document.getElementById('extraction-progress-label');
        const percent = document.getElementById('extraction-progress-percent');
        const fill = document.getElementById('extraction-progress-fill');
        const bar = document.getElementById('extraction-progress-bar');
        // Every stage the pipeline reports (inference_runtime_service); the page stages also show which page.
        const pageStages = {render: 'Đang chụp ảnh trang', surya: 'Đang OCR (Surya) trang', structure: 'Đang đọc bố cục trang',
            table_cells: 'Đang đọc bảng ở trang'};
        const stages = {queued: 'Đang chờ trong hàng đợi', pipeline: 'Đang chuẩn bị', ...pageStages,
            pregraph_source_reading: 'Đang sắp thứ tự đọc', chunking: 'Đang chia đoạn', whole_document_entities: 'Đang trích thực thể (GLiNER)',
            layout_references: 'Đang nối dẫn chiếu bảng, hình, điều khoản', graph_index: 'Đang dựng đồ thị',
            cross_document_links: 'Đang nối với văn bản khác', bge_batch: 'Đang tính vector', qdrant_dense_write: 'Đang lưu chỉ mục vector',
            neo4j_cleanup: 'Đang dọn đồ thị cũ', artifact_cleanup: 'Đang dọn dữ liệu tạm',
            pregraph_identity: 'Đang ghép thực thể', contract_clauses: 'Đang tách điều khoản', heading_hierarchy: 'Đang dựng cây mục',
            document_references: 'Đang tìm dẫn chiếu trong hợp đồng', related_passages: 'Đang nối đoạn liên quan',
            dense_index: 'Đang đánh chỉ mục vector', neo4j_final: 'Đang lưu đồ thị', neo4j_entities: 'Đang lưu đồ thị',
            retrieval_index: 'Đang hoàn tất chỉ mục tìm kiếm'};
        const setButtons = ready => triggerButtons.forEach(b => {
            if (b.innerHTML.includes('fa-spin')) return;
            b.disabled = !ready;
            b.style.opacity = ready ? '1' : '.55';
            b.title = ready ? '' : 'Chờ trích xuất xong';
        });
        let extracting = false;
        // Extraction rewrites the document's data: managers only (the server checks too).
        const retry = document.getElementById('btn-retry-extraction');
        const canRetry = document.body.dataset.summaryRerun === '1';
        let completedRun = false;
        retry.addEventListener('click', async () => {
            // A finished extraction is rewritten (clauses, entities, graph): the first click only asks.
            if (completedRun && retry.dataset.armed !== '1') {
                retry.dataset.armed = '1';
                label.textContent = 'Trích xuất lại sẽ ghi đè điều khoản, thực thể và đồ thị hiện có và đọc lại toàn bộ các trang từ đầu. Bấm “Trích xuất lại” lần nữa để xác nhận.';
                return;
            }
            delete retry.dataset.armed;
            retry.disabled = true;
            try {
                const res = await fetch('/api/ai/bulk/', {
                    method: 'POST',
                    headers: {'Content-Type': 'application/json', 'X-CSRFToken': getCookie('csrftoken')},
                    body: JSON.stringify({contract_ids: [Number(extraction.dataset.contractId)], mode: 'extract'})
                });
                const data = await res.json().catch(() => ({}));
                if (!res.ok) throw new Error(data.error || `HTTP ${res.status}`);
                retry.style.display = 'none';
                label.textContent = 'Đang chờ trong hàng đợi…';
                setTimeout(poll, 4000);
            } catch (err) {
                label.textContent = `Không trích xuất lại được: ${err.message}`;
            } finally {
                retry.disabled = false;
            }
        });
        const cancelBox = document.getElementById('extraction-cancel-box');
        const cancelBtn = document.getElementById('btn-cancel-extraction');
        const confirmBox = document.getElementById('extraction-cancel-confirm');
        const showCancel = on => {
            cancelBox.style.display = on && canRetry ? 'inline-flex' : 'none';
            if (!on) confirmBox.style.display = 'none';
        };
        cancelBtn.addEventListener('click', () => { confirmBox.style.display = 'inline-flex'; });
        document.getElementById('btn-cancel-extraction-no').addEventListener('click', () => { confirmBox.style.display = 'none'; });
        document.getElementById('btn-cancel-extraction-yes').addEventListener('click', async () => {
            confirmBox.style.display = 'none';
            cancelBtn.disabled = true;
            try {
                const res = await fetch(`/api/ai/contracts/${extraction.dataset.contractId}/extraction/cancel/`, {
                    method: 'POST', headers: {'X-CSRFToken': getCookie('csrftoken')}
                });
                const data = await res.json().catch(() => ({}));
                if (!res.ok) throw new Error(data.error || `HTTP ${res.status}`);
                label.textContent = 'Đang dừng trích xuất…';
            } catch (err) {
                label.textContent = `Không hủy được: ${err.message}`;
            } finally {
                cancelBtn.disabled = false;
            }
        });
        const poll = async () => {
            let again = true;
            try {
                const state = await (await fetch(`/api/ai/contracts/${extraction.dataset.contractId}/extraction-status/`)).json();
                const p = state.progress || {};
                const value = Math.max(0, Math.min(100, p.percent || 0));
                fill.style.width = `${value}%`;
                bar.setAttribute('aria-valuenow', String(value));
                percent.textContent = `${value}%`;
                if (state.status === 'COMPLETED') {
                    const contractId = extraction.dataset.contractId, risk = state.risk;
                    if (extracting) {  // finished while the page was open: show the clauses it produced
                        extracting = false;
                        window.refreshContractDetailViaAjax(contractId, new URL(location.href).searchParams.get('version_id'));
                    }
                    if (risk && ['waiting', 'running'].includes(risk.status)) {
                        label.textContent = 'Đã trích xuất xong. Đang tự động phân tích rủi ro…';
                        setAnalyzing();
                        followRisk(contractId, true);
                        return;
                    }
                    // Without the trigger button in the page, an analysis is already shown.
                    label.textContent = risk && risk.status === 'failed' && document.getElementById('btn-detail-trigger-analysis')
                        ? `Đã trích xuất xong nhưng chưa phân tích được rủi ro: ${risk.error || 'lỗi không rõ'}. Bấm nút phân tích để thử lại.`
                        : 'Đã trích xuất xong. Có thể phân tích rủi ro hợp đồng.';
                    setButtons(!state.queued);
                    showCancel(state.queued);
                    completedRun = true;
                    retry.style.display = canRetry && !state.queued ? '' : 'none';
                    again = state.queued;
                } else if ((state.status === 'FAILED' || state.status === 'PARTIAL') && !state.queued) {
                    label.textContent = `Trích xuất chưa hoàn tất. ${canRetry ? 'Bấm “Trích xuất lại” để chạy lại từ đầu.' : 'Hãy nhờ quản lí trích xuất lại.'}`;
                    retry.style.display = canRetry ? '' : 'none';
                    completedRun = false;
                    showCancel(false);
                    setButtons(false);
                    again = false;
                } else if (state.status === 'NOT_STARTED') {
                    label.textContent = canRetry ? 'Chưa trích xuất.' : 'Chưa trích xuất. Hãy nhờ quản lí trích xuất.';
                    retry.style.display = canRetry ? '' : 'none';
                    percent.textContent = '';
                    showCancel(false);
                    setButtons(false);
                    again = false;
                } else {
                    extracting = true;
                    retry.style.display = 'none';
                    if (cancelBox.style.display === 'none') showCancel(true);
                    const name = stages[p.stage] || 'Đang trích xuất';
                    label.textContent = p.stage in pageStages && p.total_pages ? `${name} ${p.page || 0}/${p.total_pages}` : `${name}…`;
                    setButtons(false);
                }
            } catch (err) {
                console.error(err);
            }
            if (again) setTimeout(poll, 4000);
        };
        poll();
    }

    // 4. Push to Workflow button
    const btnPushWorkflow = document.getElementById('btn-push-workflow');
    if (btnPushWorkflow) {
        btnPushWorkflow.addEventListener('click', async () => {
            const contractId = btnPushWorkflow.dataset.contractId;
            btnPushWorkflow.disabled = true;
            btnPushWorkflow.innerHTML = '<i class="fa-solid fa-spinner fa-spin"></i> Đang gửi...';

            try {
                const res = await fetch(`/api/contracts/${contractId}/workflow/`, {
                    method: 'POST',
                    headers: {
                        'X-CSRFToken': getCookie('csrftoken')
                    }
                });
                const data = await res.json();
                if (data.sign_url) { location.href = data.sign_url; return; }  // the version must be signed first

                if (data.success) {
                    showToast('Contract đã được đẩy lên workflow thành công! Đang tải lại...', 'success');
                    setTimeout(() => window.location.reload(), 1800);
                } else {
                    btnPushWorkflow.disabled = false;
                    btnPushWorkflow.innerHTML = '<i class="fa-solid fa-paper-plane"></i> Gửi vào quy trình';
                    const msg = data.error || 'Không thể đẩy lên workflow.';
                    showToast(msg.includes('already active') ? 'Workflow đã tồn tại cho contract này.' : msg, 'warning');
                }
            } catch (err) {
                btnPushWorkflow.disabled = false;
                btnPushWorkflow.innerHTML = '<i class="fa-solid fa-paper-plane"></i> Gửi vào quy trình';
                console.error(err);
                showToast('Lỗi kết nối: Không thể kết nối tới workflow service.', 'error');
            }
        });
    }

    // 4b. Re-push to Workflow button (Force recreate)
    const btnRepushWorkflow = document.getElementById('btn-repush-workflow');
    if (btnRepushWorkflow) {
        btnRepushWorkflow.addEventListener('click', async () => {
            if (!confirm('Bạn có chắc chắn muốn reset và tạo lại quy trình phê duyệt (Workflow) cho hợp đồng này không? Toàn bộ các bước ký kết và chữ ký cũ sẽ bị xóa.')) {
                return;
            }
            
            const contractId = btnRepushWorkflow.dataset.contractId;
            btnRepushWorkflow.disabled = true;
            btnRepushWorkflow.innerHTML = '<i class="fa-solid fa-spinner fa-spin"></i> Đang đặt lại...';

            try {
                const res = await fetch(`/api/contracts/${contractId}/workflow/`, {
                    method: 'POST',
                    headers: {
                        'X-CSRFToken': getCookie('csrftoken')
                    }
                });
                const data = await res.json();
                if (data.sign_url) { location.href = data.sign_url; return; }  // the version must be signed first

                if (data.success) {
                    showToast('Đã xóa và tái tạo workflow mới thành công! Đang tải lại...', 'success');
                    setTimeout(() => window.location.reload(), 1800);
                } else {
                    btnRepushWorkflow.disabled = false;
                    btnRepushWorkflow.innerHTML = '<i class="fa-solid fa-arrows-rotate"></i> Gửi lại vào quy trình';
                    showToast(data.error || 'Không thể tạo lại workflow.', 'warning');
                }
            } catch (err) {
                btnRepushWorkflow.disabled = false;
                btnRepushWorkflow.innerHTML = '<i class="fa-solid fa-arrows-rotate"></i> Gửi lại vào quy trình';
                console.error(err);
                showToast('Lỗi kết nối: Không thể kết nối tới workflow service.', 'error');
            }
        });
    }

    // 5. Auto-load workflow status
    // Is the stored file still the one whose hash is on Fabric? Checked on every visit; the badge opens the full verification.
    const integrityBadge = document.getElementById('integrity-badge');
    if (integrityBadge) {
        const integrityTexts = {
            intact: ['✓ Nguyên vẹn', 'File đang lưu khớp với hash đã ghi trên Fabric'],
            changed: ['⚠ File đã bị sửa', 'File đang lưu không khớp với hash đã ghi trên Fabric'],
            unreadable: ['⚠ File bị mất, hỏng hoặc đã bị sửa', 'Không đọc được file đang lưu để đối chiếu với Fabric'],
            none: ['Chưa ghi hash', 'Chưa có hash trên Fabric để đối chiếu'],
            pending: ['Đang ghi hash…', 'Hash đang chờ ghi lên Fabric'],
            unknown: ['Chưa kiểm tra được', 'Không đọc được bằng chứng trên Fabric lúc này'],
        };
        const checkIntegrity = async () => {
            const res = await fetch('/api/ledger/integrity/' + new URL(integrityBadge.href).search);
            if (!res.ok) return; // e.g. a contract of another company: nothing to verify with this account
            const data = await res.json();
            const [text, title] = integrityTexts[data.state];
            integrityBadge.textContent = text + (data.block_number != null ? ` · Block #${data.block_number}` : '');
            integrityBadge.title = title + '. Bấm để xem chi tiết.';
            integrityBadge.className = 'integrity-badge ' + data.state;
            integrityBadge.hidden = false;
            if (data.state === 'pending') setTimeout(() => checkIntegrity().catch(() => {}), 5000);
        };
        checkIntegrity().catch(() => {});
    }

    const workflowContainer = document.getElementById('workflow-steps-container');
    if (workflowContainer) {
        const contractId = workflowContainer.dataset.contractId;
        (async () => {
            try {
                const res = await fetch(`/api/contracts/${contractId}/workflow/status/`);
                const data = await res.json();
                const wf = data.workflow;
                if (!wf) {
                    const pushContainer = document.getElementById('workflow-push-container');
                    const statusContainer = document.getElementById('workflow-status-container');
                    if (pushContainer && statusContainer) {
                        pushContainer.style.display = 'block';
                        statusContainer.style.display = 'none';
                    } else {
                        workflowContainer.innerHTML = '<p style="color:var(--text-muted);font-size:13px;">Chưa có workflow nào được tạo.</p>';
                    }
                    return;
                }
                const statusColor = { PENDING: '#2563eb', IN_PROGRESS: '#f59e0b', COMPLETED: '#10b981', REJECTED: '#ef4444' };
                const stepStatusIcon = { PENDING: 'fa-clock', APPROVED: 'fa-circle-check', REJECTED: 'fa-circle-xmark' };
                const stepStatusColor = { PENDING: '#6b7280', APPROVED: '#10b981', REJECTED: '#ef4444' };

                // A signing step is signed with the user's RSA key, once every earlier step is approved; a signed one can be verified.
                const signingLink = st => {
                    const signed = st.status !== 'PENDING';
                    if (!signed && wf.status === 'REJECTED') return '';
                    if (!signed && !st.can_sign)
                        return '<span style="margin-left:auto;font-size:11.5px;color:var(--text-muted);">Chờ các bước trước</span>';
                    return `<a href="/contract-ledger/?version_id=${wf.version_id}&step_id=${st.id}" class="cg-btn cg-btn-sm ${signed ? 'cg-btn-success' : 'cg-btn-primary'}" style="margin-left:auto;"><i class="fa-solid ${signed ? 'fa-shield-halved' : 'fa-signature'}"></i> ${signed ? 'Kiểm chứng' : st.requires_signature ? 'Ký hợp đồng' : 'Ký duyệt'}</a>`;
                };
                workflowContainer.innerHTML = `
                    <div style="margin-bottom:12px;display:flex;align-items:center;justify-content:space-between;gap:8px;">
                        <div style="display:flex;align-items:center;gap:8px;">
                            <span style="font-size:12px;font-weight:600;background:${statusColor[wf.status]||'#2563eb'}22;color:${statusColor[wf.status]||'#2563eb'};padding:4px 10px;border-radius: 12px;">${wf.status}</span>
                            <span style="font-size:12px;color:var(--text-muted);">${escapeHtml(wf.workflow_name)}</span>
                        </div>
                        <a href="/contract-ledger/?version_id=${wf.version_id}" class="cg-btn cg-btn-sm" style="margin-left:auto;"><i class="fa-solid fa-shield-halved"></i> Kiểm chứng</a>
                        <a href="/board/${wf.workflow_id}/" target="_blank" class="cg-btn cg-btn-sm" title="Mở trang chi tiết quy trình">
                            <i class="fa-solid fa-route"></i> Chi tiết quy trình <i class="fa-solid fa-up-right-from-square" style="font-size:10px;"></i>
                        </a>
                    </div>
                    <div style="display:flex;flex-direction:column;gap:8px;">
                        ${wf.steps.map(st => `
                        <div style="display:flex;align-items:center;gap:10px;padding:10px 14px;background:rgba(15, 23, 42, 0.027);border-radius:8px;border:1px solid rgba(15, 23, 42, 0.098);">
                            <i class="fa-solid ${stepStatusIcon[st.status]||'fa-clock'}" style="color:${stepStatusColor[st.status]||'#6b7280'};font-size:15px;"></i>
                            <div>
                                <div style="font-size:13px;font-weight:600;color:#171a21;">${escapeHtml(st.step_order)}. ${escapeHtml(st.step_name)}</div>
                                <div style="font-size:11.5px;color:var(--text-muted);">${st.status}${st.completed_at ? ' · ' + new Date(st.completed_at).toLocaleDateString('vi-VN') : ''}</div>
                            </div>
                            ${signingLink(st)}
                        </div>`).join('')}
                    </div>
                `;
            } catch (e) {
                workflowContainer.innerHTML = '<p style="color:#8d0c0c;font-size:13px;">Không tải được trạng thái workflow.</p>';
            }
        })();
    }

    // 6. Version switcher dropdown event
    const versionSelect = document.getElementById('version-select');
    if (versionSelect) {
        versionSelect.addEventListener('change', (e) => {
            const versionId = e.target.value;
            const contractId = window.location.pathname.split('/')[2];
            if (window.refreshContractDetailViaAjax) {
                window.refreshContractDetailViaAjax(contractId, versionId);
            } else {
                const url = new URL(window.location.href);
                url.searchParams.set('version_id', versionId);
                window.location.href = url.toString();
            }
        });
    }

    // 5. Upload new version modal logic
    // Value and term: the boxes start with what the contract stores; the new document's values replace them once read,
    // each with the sentence it was read from, and the person confirms before saving (the server stores what is sent).
    const versionTerms = (() => {
        const form = document.getElementById('upload-version-form');
        const meta = document.getElementById('contract-meta');
        const FIELDS = ['contract_value', 'start_date', 'end_date'];
        if (!form || !meta || !form.elements.contract_value) return {reset() {}, read() {}};
        let saved = {};
        const note = name => form.querySelector(`.upload-source[data-for="${name}"]`);
        const shown = (name, value) => !value ? '' : name === 'contract_value'
            ? Number(value).toLocaleString('vi-VN') : value.split('-').reverse().join('/');  // the label says (đ)
        let token = 0, timer = null;
        function reset() {
            token++;
            saved = {contract_value: meta.dataset.value ? String(Number(meta.dataset.value)) : '',
                     start_date: meta.dataset.start || '', end_date: meta.dataset.end || ''};
            FIELDS.forEach(name => {
                const input = form.elements[name];
                input.value = saved[name];
                input.dataset.auto = saved[name];
                note(name).hidden = true;
                note(name).textContent = '';
            });
        }
        async function read() {
            const textTab = form.querySelector('.tab-pane.active')?.id === 'text-tab';
            let files = [];
            try { files = versionPages ? versionPages.files() : []; } catch (error) { return; }  // not set up yet
            const file = !textTab && files.length === 1 ? files[0] : null;
            const text = textTab ? (form.raw_content.value || '').trim() : '';
            if (file ? SummaryPanel.fileProblem(file) : text.length < 40) return;
            const mine = ++token;
            try {
                const found = await SummaryPanel.suggest(file, text);
                if (mine !== token) return;
                const sources = found.sources || {};
                FIELDS.forEach(name => {
                    const input = form.elements[name];
                    const value = found[name] === null || found[name] === undefined ? '' : String(found[name]);
                    const own = input.value && input.value !== input.dataset.auto;  // typed by the person: theirs
                    const box = note(name);
                    if (value) {
                        if (!own) { input.value = value; input.dataset.auto = value; }
                        box.textContent = Number(value) === Number(saved[name]) || value === saved[name] ? 'Khớp với văn bản mới.'
                            : saved[name] ? `Văn bản mới ghi: ${shown(name, value)} (đang lưu: ${shown(name, saved[name])}). Đọc từ: “${sources[name] || ''}”`
                            : `Văn bản mới ghi: ${shown(name, value)} (hợp đồng chưa có). Đọc từ: “${sources[name] || ''}”`;
                    } else {
                        if (!own) { input.value = saved[name]; input.dataset.auto = saved[name]; }
                        box.textContent = 'Văn bản mới không ghi; đang giữ thông tin lưu trên hợp đồng.';
                    }
                    box.classList.toggle('missing', !value);
                    box.hidden = false;
                });
            } catch (error) {
                console.warn('version prefill:', error.message);  // the boxes keep the saved values
            }
        }
        form.raw_content?.addEventListener('input', () => { clearTimeout(timer); timer = setTimeout(read, 800); });
        return {reset, read};
    })();

    const btnUploadNew = document.getElementById('btn-upload-new-version');
    const uploadModal = document.getElementById('upload-version-modal');
    const btnCloseModal = document.getElementById('modal-close-btn');
    const btnCancelUpload = document.getElementById('btn-cancel-upload');
    
    if (btnUploadNew && uploadModal) {
        // Open Modal
        btnUploadNew.addEventListener('click', () => {
            versionTerms.reset();
            versionTerms.read();  // a file or text still in the form is read again, so its notes and values come back
            uploadModal.classList.add('active');
        });
        
        // Close Modal helpers
        const closeModal = () => {
            uploadModal.classList.remove('active');
            document.getElementById('upload-version-form').reset();
            if (typeof versionPages !== "undefined" && versionPages) versionPages.clear();
            const selectedFile = document.getElementById('selected-file-name');
            if (selectedFile) {
                selectedFile.style.display = 'none';
                selectedFile.innerHTML = '';
            }
        };
        
        if (btnCloseModal) btnCloseModal.addEventListener('click', closeModal);
        if (btnCancelUpload) btnCancelUpload.addEventListener('click', closeModal);
        
        // Close on clicking overlay background
        uploadModal.addEventListener('click', (e) => {
            if (e.target === uploadModal) {
                closeModal();
            }
        });
    }

    // Tab switcher in upload modal
    const tabBtns = document.querySelectorAll('.modal-tab-btn');
    tabBtns.forEach(btn => {
        btn.addEventListener('click', () => {
            tabBtns.forEach(b => {
                b.classList.remove('active');
            });
            btn.classList.add('active');
            
            const targetTab = btn.dataset.tab;
            const uploadModal = document.getElementById('upload-version-modal');
            const panes = uploadModal ? uploadModal.querySelectorAll('.tab-pane') : document.querySelectorAll('#upload-version-modal .tab-pane');
            panes.forEach(pane => {
                if (pane.id === targetTab) {
                    pane.style.display = 'block';
                    pane.classList.add('active');
                } else {
                    pane.style.display = 'none';
                    pane.classList.remove('active');
                }
            });
        });
    });

    // File selection handling
    const fileZone = document.getElementById('file-upload-zone');
    const fileInput = document.getElementById('version_file_input');
    const selectedFileName = document.getElementById('selected-file-name');
    
    // Several photos are one document: numbered thumbnails let the user set the page order.
    const showSelection = (files) => {
        if (!selectedFileName) return;
        selectedFileName.style.display = files.length ? 'block' : 'none';
        selectedFileName.innerHTML = !files.length ? '' : files.length > 1
            ? `<i class="fa-solid fa-images"></i> ${files.length} ảnh sẽ được ghép thành một văn bản theo thứ tự bên dưới`
            : `<i class="fa-solid fa-file-circle-check"></i> Đã chọn: ${files[0].name}`;
        versionTerms.read();
    };
    const versionPages = fileInput && window.PageImages
        ? window.PageImages.attach(fileInput, document.getElementById('version-page-image-list'), showSelection) : null;

    if (fileZone && fileInput) {
        
        // Drag and drop events
        ['dragenter', 'dragover'].forEach(eventName => {
            fileZone.addEventListener(eventName, (e) => {
                e.preventDefault();
                fileZone.style.borderColor = 'var(--accent-primary)';
                fileZone.style.background = 'rgba(37, 99, 235, 0.08)';
            }, false);
        });
        
        ['dragleave', 'drop'].forEach(eventName => {
            fileZone.addEventListener(eventName, (e) => {
                e.preventDefault();
                fileZone.style.borderColor = 'rgba(37, 99, 235, 0.3)';
                fileZone.style.background = 'rgba(37, 99, 235, 0.02)';
            }, false);
        });
        
        fileZone.addEventListener('drop', (e) => {
            const dt = e.dataTransfer;
            const files = dt.files;
            if (files.length > 0) {
                fileInput.files = files;
                if (versionPages) versionPages.set(files);
            }
        });
    }

    // Submit new version form via AJAX
    const uploadForm = document.getElementById('upload-version-form');
    if (uploadForm) {
        uploadForm.addEventListener('submit', async (e) => {
            e.preventDefault();
            
            const contractId = uploadForm.dataset.contractId || (document.getElementById('btn-detail-reanalyze') || document.getElementById('btn-detail-trigger-analysis') || {}).dataset?.contractId;
            if (!contractId) {
                showToast("Không tìm thấy ID hợp đồng trên trang.", "error");
                return;
            }

            const activeTabPane = uploadForm.querySelector('.tab-pane.active');
            const isFileTab = activeTabPane && activeTabPane.id === 'file-tab';
            
            const formData = new FormData(uploadForm);
            // An unchecked box is not sent at all; say no explicitly so the server default does not apply.
            formData.set('summarize', uploadForm.summarize && uploadForm.summarize.checked ? 'true' : 'false');
            if (isFileTab) {
                formData.delete('raw_content');
                if (versionPages) {
                    const pageError = versionPages.error();
                    if (pageError) {
                        showToast(pageError, "warning");
                        return;
                    }
                    versionPages.appendTo(formData);
                }
                if (!formData.getAll('file').some(f => f && f.size !== undefined && f.name)) {
                    showToast("Vui lòng chọn một tập tin hợp đồng (.pdf, .docx, .txt).", "warning");
                    return;
                }
            } else {
                formData.delete('file');
                const rawContentVal = (uploadForm.raw_content ? uploadForm.raw_content.value : '').trim();
                if (!rawContentVal) {
                    showToast("Vui lòng nhập nội dung văn bản hợp đồng.", "warning");
                    return;
                }
            }
            
            if (uploadModal) uploadModal.classList.remove('active');
            
            if (scannerLoader) {
                scannerLoader.classList.add('active');
                const scannerText = scannerLoader.querySelector('.scanner-text');
                if (scannerText) scannerText.innerHTML = "ĐANG TẢI LÊN VÀ QUÉT PHIÊN BẢN MỚI...";
            }
            
            try {
                const res = await fetch(`/api/contracts/${contractId}/versions/`, {
                    method: 'POST',
                    body: formData
                });
                const data = await res.json();
                
                // A version that was made leaves a clean form for the next one; a refused one (for example an end date
                // before the start date) opens the form again as the person left it, so only the wrong box needs fixing.
                const clearForm = () => {
                    uploadForm.reset();
                    if (versionPages) versionPages.clear();
                    const chosen = document.getElementById('selected-file-name');
                    if (chosen) { chosen.style.display = 'none'; chosen.innerHTML = ''; }
                };
                setTimeout(() => {
                    if (scannerLoader) scannerLoader.classList.remove('active');
                    if (data.success) {
                        clearForm();
                        showToast("Phiên bản mới đã được tải lên thành công!", "success");
                        if (window.refreshContractDetailViaAjax) {
                            window.refreshContractDetailViaAjax(contractId, data.version_id);
                        }
                    } else {
                        const errorMsg = data.error || "Lỗi không rõ";
                        const isModelError = errorMsg.includes("503") || errorMsg.includes("communication failed") || errorMsg.includes("not loaded");
                        if (isModelError) {
                            clearForm();
                            showToast("Phiên bản mới đã được tải lên, nhưng hệ thống chưa kết nối được với mô hình AI để phân tích ngay.", "warning");
                            if (window.refreshContractDetailViaAjax) {
                                window.refreshContractDetailViaAjax(contractId, data.version_id);
                            }
                        } else {
                            showToast(errorMsg, "error");
                            if (uploadModal) uploadModal.classList.add('active');
                        }
                    }
                }, 3000);
            } catch (err) {
                if (scannerLoader) scannerLoader.classList.remove('active');
                if (uploadModal) uploadModal.classList.add('active');
                console.error(err);
                showToast("Lỗi kết nối: Không thể tải lên phiên bản mới.", "error");
            }
        });
    }

    // Panel Tabs Switcher
    const panelTabBtns = document.querySelectorAll('.panel-tab-btn');
    panelTabBtns.forEach(btn => {
        btn.addEventListener('click', () => {
            panelTabBtns.forEach(b => {
                b.classList.remove('active');
            });
            btn.classList.add('active');
            
            const targetTab = btn.dataset.target;
            const panes = document.querySelectorAll('.tab-content-wrapper > .tab-pane');
            panes.forEach(pane => {
                if (pane.id === targetTab) {
                    pane.style.display = 'block';
                    pane.classList.add('active');
                } else {
                    pane.style.display = 'none';
                    pane.classList.remove('active');
                }
            });
        });
    });

    // Used by the new-version upload above (its handler runs after this line).
    const scannerLoader = document.getElementById('scanner-loader');
});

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
            .toast-card.success {
                border-left-color: #10b981;
                border-color: rgba(16, 185, 129, 0.2);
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
    
    const iconClass = type === 'warning' ? 'fa-solid fa-triangle-exclamation' : type === 'success' ? 'fa-solid fa-circle-check' : 'fa-solid fa-circle-exclamation';
    const titleText = type === 'warning' ? 'Cảnh Báo Hệ Thống' : type === 'success' ? 'Thành Công' : 'Lỗi Hệ Thống';

    toast.innerHTML = `
        <i class="${iconClass} toast-icon"></i>
        <div class="toast-content">
            <div class="toast-title">${titleText}</div>
            <div class="toast-desc">${message}</div>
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

// Side-by-side split view is the default so clicking any clause or finding highlights the contract beside it.
const DetailMode = (function () {
    const grid = document.querySelector('.detail-grid.single');
    const buttons = [...document.querySelectorAll('.detail-mode')];
    const hint = document.getElementById('mode-document-hint');
    const MODES = ['split', 'analysis', 'document'];
    const HASH = {split: '#song-song', document: '#van-ban', analysis: '#phan-tich'};
    let pendingClause = null;  // a clause opened in analysis-only mode, shown once document becomes visible

    function set(mode, {focus = false} = {}) {
        if (!grid) return;
        grid.dataset.mode = mode;
        const hasDoc = mode === 'document' || mode === 'split';
        const tools = document.getElementById('doc-tools');
        if (tools) tools.hidden = !hasDoc;
        buttons.forEach(button => {
            const on = button.dataset.mode === mode;
            button.setAttribute('aria-selected', on);
            button.tabIndex = on ? 0 : -1;
            if (on && focus) button.focus();
        });
        if (location.hash !== HASH[mode]) history.replaceState(null, '', HASH[mode]);
        if (hasDoc && pendingClause) {
            const item = pendingClause;
            pendingClause = null;
            hint.hidden = true;
            showClauseInDocument(item);
        }
    }

    buttons.forEach(button => {
        button.addEventListener('click', () => set(button.dataset.mode));
        button.addEventListener('keydown', event => {
            if (!['ArrowLeft', 'ArrowRight'].includes(event.key)) return;
            event.preventDefault();
            const i = MODES.indexOf(button.dataset.mode);
            const next = MODES[(i + (event.key === 'ArrowRight' ? 1 : -1) + MODES.length) % MODES.length];
            set(next, {focus: true});
        });
    });
    const initial = location.hash === HASH.document ? 'document' : (location.hash === HASH.analysis ? 'analysis' : 'split');
    set(initial);

    return {
        isDocument: () => !grid || grid.dataset.mode === 'document' || grid.dataset.mode === 'split',
        remember(item) {
            pendingClause = item;
            const title = item.querySelector('.clause-item-header > span');
            hint.textContent = title ? title.textContent.trim().slice(0, 30) : 'điều khoản đang mở';
            hint.hidden = false;
        },
    };
})();

// The document pane goes to the part of the page a clause was extracted from.
async function showClauseInDocument(item) {
    const regions = JSON.parse(item.dataset.regions || '[]');
    const blocks = JSON.parse(item.dataset.blocks || '[]');
    const found = await window.DocumentViewer.show(regions, item.querySelector('.clause-text').textContent, blocks);
    if (!found) window.showToast('Không có vị trí của điều khoản này trong tài liệu.');
}

const BLOCK_LAYOUT_LABELS = {
    title: 'Tiêu đề', section_header: 'Tiêu đề mục', paragraph: 'Đoạn văn',
    text: 'Đoạn văn', table: 'Bảng', list_item: 'Danh sách', footnote: 'Chú thích', figure: 'Hình ảnh',
};
const TEXT_SOURCE_LABELS = {
    surya_ocr: 'Surya OCR', surya_table_cell_ocr: 'Table Cell OCR', pdf_text_layer: 'PDF Text', vietocr: 'VietOCR',
};

function clauseBlocksHTML(blocks) {
    if (!blocks || !blocks.length) return '';
    const cards = blocks.map(b => {
        const layout = BLOCK_LAYOUT_LABELS[b.layout_type] || b.layout_type || 'Khối';
        const src = TEXT_SOURCE_LABELS[b.text_source] || b.text_source || '';
        const rows = Array.isArray(b.table_rows) ? b.table_rows : [];
        let body = '';
        if (b.layout_type === 'table' && rows.length) {
            const head = rows[0].map(cell => `<th>${escapeHtml(String(cell ?? ''))}</th>`).join('');
            const trs = rows.slice(1).map(r => `<tr>${r.map(cell => `<td>${escapeHtml(String(cell ?? ''))}</td>`).join('')}</tr>`).join('');
            body = `<div class="extracted-table-wrap"><table class="extracted-table"><thead><tr>${head}</tr></thead><tbody>${trs}</tbody></table></div>`;
        } else {
            body = `<div class="extracted-block-text">${escapeHtml(b.text || '')}</div>`;
        }
        return `<div class="extracted-block extracted-block-${escapeHtml(b.layout_type || 'text')}">
            <div class="extracted-block-meta">
                <span class="extracted-badge">${escapeHtml(layout)}</span>
                ${src ? `<span class="extracted-src">${escapeHtml(src)}</span>` : ''}
                <span class="extracted-id">${escapeHtml(b.id || '')}${b.page ? ` · Trang ${Number(b.page)}` : ''}</span>
            </div>
            ${body}
        </div>`;
    }).join('');
    return `<div class="extracted-blocks">
        <h5 class="extracted-blocks-title">Cấu trúc đã trích xuất (${blocks.length} khối)</h5>
        ${cards}
    </div>`;
}

function setOpen(item, open) {
    item.classList.toggle('active', open);
    item.querySelector('.clause-item-body, .finding-body').style.display = open ? 'block' : 'none';
    item.querySelector('i.fa-chevron-down').style.transform = open ? 'rotate(180deg)' : '';
}

// Opens a clause, closing the one opened before, and shows it in the document.
window.toggleClause = function(header) {
    const item = header.parentElement, open = !item.classList.contains('active');
    document.querySelectorAll('.clause-item-container.active').forEach(other => setOpen(other, false));
    if (!open) return;
    setOpen(item, true);
    header.scrollIntoView({block: 'nearest'});
    // The document is its own view: the clause is marked there when the person opens it.
    if (DetailMode.isDocument()) showClauseInDocument(item);
    else DetailMode.remember(item);
};

// A link opens the clause it points to, as clicking that clause would.
window.openLinkedClause = function(id) {
    const header = document.querySelector(`.clause-item-container[data-clause-id="${CSS.escape(String(id))}"] .clause-item-header`);
    if (header && !header.parentElement.classList.contains('active')) toggleClause(header);
};

// References first (each to the region it names), then the entities this clause shares with others, one row per entity.
function clauseLinksHTML(links) {
    if (!links || !links.length) return '';
    const target = l => l.target_id
        ? `<a href="#" onclick="openLinkedClause(${Number(l.target_id)}); return false;" style="color: #05359d;">${escapeHtml(l.target_title)}</a>`
        : escapeHtml(l.target_title);
    // Each link says why it exists: the cited number, the similar wording, or the name both clauses mention.
    const why = text => `<div style="font-size: 11.5px; color: var(--text-muted); margin-left: 4px;">Lý do: ${text}</div>`;
    const refs = links.filter(l => l.kind.startsWith('reference')).map(l => `
        <div style="font-size: 12.5px; line-height: 1.5;">
            <span class="entity-type-badge" title="${l.kind === 'reference' ? 'Nối theo số hiệu' : 'Nối theo độ giống nội dung, chưa được xác nhận'}">${l.kind === 'reference' ? 'Tham chiếu' : 'Tham chiếu chưa chắc'}</span>
            “${escapeHtml(l.quote)}” → ${target(l)}
            ${why(l.kind === 'reference'
                ? `đoạn này ghi “${escapeHtml(l.quote)}”, cùng số hiệu với đoạn “${escapeHtml(l.target_quote || l.target_title)}”.`
                : `“${escapeHtml(l.quote)}” không ghi số; hệ thống đoán là đoạn “${escapeHtml(l.target_quote || l.target_title)}” vì nội dung giống nhau. Chưa được xác nhận, hãy tự đối chiếu.`)}</div>`);
    const shared = {};
    links.filter(l => l.kind === 'entity').forEach(l => (shared[l.quote] = shared[l.quote] || []).push(l));
    const ents = Object.entries(shared).map(([name, ls]) => `
        <div style="font-size: 12.5px; line-height: 1.5;">
            <span class="entity-type-badge" title="Cùng một thực thể xuất hiện ở điều khoản khác">Thực thể chung</span>
            “${escapeHtml(name)}”${ls[0].role ? ` <span style="color: var(--text-muted);">(${escapeHtml(ls[0].role)})</span>` : ''} cũng có ở: ${ls.map(target).join(', ')}
            ${why(`cả hai điều khoản cùng nhắc “${escapeHtml(name)}”. Ở điều khoản kia: ${ls.map(l => `<i>${escapeHtml(l.target_title)}</i>: “${escapeHtml(l.target_quote)}”`).join('; ')}`)}</div>`);
    const body = refs.concat(ents);
    if (!body.length) return '';
    return `
        <div style="border-top: 1px dashed rgba(15, 23, 42, 0.112); padding-top: 12px; margin-top: 12px;">
            <h5 style="margin: 0 0 10px 0; font-family: 'Inter', sans-serif; font-size: 11px; text-transform: uppercase; color: var(--accent-primary); letter-spacing: 0.5px;">Liên kết với vùng khác</h5>
            <div style="display: flex; flex-direction: column; gap: 6px;">${body.join('')}</div>
        </div>`;
}

window.toggleFinding = function(header) {
    const item = header.parentElement, open = !item.classList.contains('active');
    setOpen(item, open);
    const clause = open && item.dataset.clauseId && document.querySelector(`.clause-item-container[data-clause-id="${item.dataset.clauseId}"]`);
    if (!clause) return;
    if (DetailMode.isDocument()) showClauseInDocument(clause);
    else DetailMode.remember(clause);
};

function filterClauses() {
    const wanted = document.getElementById('clause-filter').value.trim().toLowerCase();
    document.querySelectorAll('.clause-item-container').forEach(item => {
        item.hidden = !item.querySelector('.clause-item-header span').textContent.toLowerCase().includes(wanted);
    });
}
document.getElementById('clause-filter')?.addEventListener('input', filterClauses);

// Pure AJAX refresh of Contract Detail page without full browser reload
window.refreshContractDetailViaAjax = async function(contractId, versionId = null) {
    const apiUrl = versionId ? `/api/contracts/${contractId}/?version_id=${versionId}` : `/api/contracts/${contractId}/`;
    try {
        const res = await fetch(apiUrl);
        if (!res.ok) return;
        const contract = await res.json();
        
        if (versionId) {
            const currentUrl = new URL(window.location.href);
            currentUrl.searchParams.set('version_id', versionId);
            window.history.pushState({}, '', currentUrl.toString());
        }

        // 1. Update Version Select dropdown options
        const versionSelect = document.getElementById('version-select');
        if (versionSelect && contract.versions) {
            versionSelect.innerHTML = contract.versions.map(v => `
                <option value="${v.id}" ${v.id == contract.active_version_id ? 'selected' : ''}>
                    v${v.version_number} · ${escapeHtml(v.created_label || '')} · ${v.overall_score ? 'rủi ro ' + Math.round(v.overall_score) + '%' : 'chưa phân tích'}
                </option>
            `).join('');
        }

        // 2. Update Status badge
        const statusBadges = document.querySelectorAll('.status-badge');
        statusBadges.forEach(badge => {
            badge.className = `status-badge status-${(contract.status || '').toLowerCase()}`;
            badge.textContent = statusLabel(contract.status);
        });

        // 3. Update Document raw content
        const docPre = document.querySelector('.doc-content-pre');
        if (docPre) docPre.textContent = contract.raw_content || '';
        window.DocumentViewer.load(contract.id, contract.active_version_id || '');

        // 5. Update Metadata cards (Code, Type, Value)
        const metaVals = document.querySelectorAll('.meta-val');
        if (metaVals.length >= 3) {
            metaVals[0].textContent = contract.contract_code || 'N/A';
            metaVals[1].textContent = contract.contract_type || 'Chưa nhập';
            metaVals[2].textContent = ContractActions.money(contract.contract_value);
        }
        // A new version may have changed value and term: the Sửa dialog and the next version form read them from here.
        const metaBox = document.getElementById('contract-meta');
        if (metaBox && 'contract_value' in contract) {
            metaBox.dataset.value = contract.contract_value === null || contract.contract_value === undefined ? '' : String(contract.contract_value);
            metaBox.dataset.start = contract.start_date || '';
            metaBox.dataset.end = contract.end_date || '';
            metaBox.dataset.type = contract.contract_type || '';
            const period = document.getElementById('meta-period');
            if (period) period.textContent = ContractActions.period(contract.start_date, contract.end_date) || 'Chưa nhập';
        }

        // 6. Update Gauge & Risk Score
        const gauge = document.getElementById('gauge-val');
        const gaugeText = document.querySelector('.gauge-text');
        const gaugeStatus = document.getElementById('gauge-status');
        if (gauge && contract.analysis && contract.analysis.overall_score !== undefined) {
            const score = parseFloat(contract.analysis.overall_score);
            gauge.dataset.score = score;
            if (gaugeText) gaugeText.textContent = Math.round(score) + '%';
            const r = 36;
            const circumference = 2 * Math.PI * r;
            const offset = circumference - (score / 100) * circumference;
            gauge.style.strokeDashoffset = offset;
            gauge.dataset.level = contract.analysis.risk_level || '';
            const [color, label, cls] = gaugeLevel(score, contract.analysis.risk_level);
            gauge.style.stroke = color;
            if (gaugeStatus) { gaugeStatus.innerHTML = label; gaugeStatus.className = 'gauge-status ' + cls; }
        }

        // 7. Update AI Summary Box
        const summaryBox = document.querySelector('.summary-box');
        if (summaryBox && contract.analysis && contract.analysis.summary) {
            summaryBox.textContent = contract.analysis.summary;
        }

        // 8. Update Findings List
        const findingsList = document.querySelector('.findings-list');
        if (findingsList) {
            if (contract.findings && contract.findings.length > 0) {
                findingsList.innerHTML = contract.findings.map((f, i, all) => `
                    ${f.is_suggestion && !(i > 0 && all[i - 1].is_suggestion) ? '<h5 class="section-title" style="margin-top: 18px; font-size: 14px;"><i class="fa-solid fa-pen-to-square"></i> Gợi ý soạn thảo <span style="font-weight: 400; color: var(--text-muted);">(không có điều luật làm căn cứ, không tính vào điểm rủi ro)</span></h5>' : ''}
                    <div class="finding-item" data-clause-id="${f.clause_id || ''}">
                        <div class="finding-header" onclick="toggleFinding(this)">
                            <div class="finding-left">
                                ${f.is_suggestion ? '<span class="risk-badge badge-low">GỢI Ý</span>' : `<span class="risk-badge badge-${escapeHtml((f.risk_level || '').toLowerCase())}">${escapeHtml(f.risk_level)}</span>`}
                                <span>${escapeHtml(f.risk_name)}</span>
                                ${f.clause_id
                                    ? `<span class="stage-badge stage-clause" title="Giai đoạn 1: phân tích từng điều khoản đối chiếu với luật">GĐ1 · ${escapeHtml((f.clause_title || 'Theo điều khoản').slice(0, 26))}${(f.clause_title || '').length > 26 ? '…' : ''}</span>`
                                    : '<span class="stage-badge stage-overall" title="Giai đoạn 2: tổng hợp liên điều khoản toàn hợp đồng và đã qua kiểm chứng vòng 2">GĐ2 · Liên điều khoản</span>'}
                            </div>
                            <i class="fa-solid fa-chevron-down" style="color: var(--text-muted); font-size: 12px; transition: transform 0.2s;"></i>
                        </div>
                        <div class="finding-body" style="display: none;">
                            <div class="finding-block">
                                <div class="block-label">Điều khoản liên quan</div>
                                <div class="block-text" style="font-weight: 500; color: #171a21;">${escapeHtml(f.clause_title || 'Toàn bộ hợp đồng')}</div>
                            </div>
                            ${f.rule_name ? `
                            <div class="finding-block">
                                <div class="block-label">Nhóm rủi ro phân loại</div>
                                <div class="block-text">${escapeHtml(f.rule_name)}${f.rule_code ? ` (<code>${escapeHtml(f.rule_code)}</code>)` : ''}</div>
                            </div>` : ''}
                            <div class="finding-block">
                                <div class="block-label">Giải thích rủi ro</div>
                                <div class="block-text" style="white-space: pre-line;">${escapeHtml(f.explanation)}</div>
                            </div>
                            ${f.disadvantaged_party ? `
                            <div class="finding-block" style="margin-top: 8px;">
                                <div class="block-label" style="color: #8d0c0c;"><i class="fa-solid fa-triangle-exclamation"></i> Bên gặp bất lợi</div>
                                <div class="block-text" style="font-weight: 600; color: #9f0808;">${escapeHtml(f.disadvantaged_party)}</div>
                            </div>` : ''}
                            ${f.recommendation ? `
                            <div class="rec-box">
                                <div class="block-label" style="color: var(--risk-low);"><i class="fa-solid fa-lightbulb"></i> Khuyến nghị của AI</div>
                                <div class="block-text">${escapeHtml(f.recommendation)}</div>
                            </div>` : ''}
                        </div>
                    </div>
                `).join('');
            } else {
                findingsList.innerHTML = '<p style="color: var(--text-muted); font-style: italic;">No specific risks identified.</p>';
            }
        }

        // 9. Update Clauses List
        const clausesList = document.querySelector('.clauses-list');
        // The parties box is the editable form the user fills; it is not redrawn from the refreshed data.
        if (clausesList) {
            document.getElementById('clause-count').textContent = (contract.clauses || []).length;
            const openId = clausesList.querySelector('.clause-item-container.active')?.dataset.clauseId, scrolled = clausesList.scrollTop;
            if (contract.clauses && contract.clauses.length > 0) {
                clausesList.innerHTML = contract.clauses.map(cl => `
                    <div class="clause-item-container" data-clause-id="${cl.id}" data-regions="${escapeHtml(JSON.stringify(cl.regions || []))}" data-blocks="${escapeHtml(JSON.stringify(cl.blocks || []))}" style="background: rgba(15, 23, 42, 0.025); border: 1px solid rgba(15, 23, 42, 0.09); border-radius: 10px; overflow: hidden; transition: all 0.2s;">
                        <div class="clause-item-header" style="padding: 12px 16px; cursor: pointer; display: flex; justify-content: space-between; align-items: center;" onclick="toggleClause(this)">
                            <span style="font-family: 'Inter', sans-serif; font-weight: 600; font-size: 14px; color: #171a21;">${escapeHtml(cl.title)}</span>
                            <div style="display: flex; align-items: center; gap: 8px;">
                                ${(cl.blocks && cl.blocks.length) ? `<span style="font-size: 11px; background: rgba(16, 185, 129, 0.14); color: #065f46; padding: 2px 8px; border-radius: 12px;">${cl.blocks.length} khối</span>` : ''}
                                <span style="font-size: 11px; background: rgba(37, 99, 235, 0.15); color: #083492; padding: 2px 8px; border-radius: 12px;">${cl.entities ? cl.entities.length : 0} thực thể</span>
                                <i class="fa-solid fa-chevron-down" style="color: var(--text-muted); font-size: 12px; transition: transform 0.2s;"></i>
                            </div>
                        </div>
                        <div class="clause-item-body" style="display: none; padding: 16px; border-top: 1px solid rgba(15, 23, 42, 0.09); background: rgba(15, 23, 42, 0.045);">
                            <p class="clause-text" style="font-size: 13px; line-height: 1.6; color: var(--text-secondary); white-space: pre-wrap; margin-top: 0; margin-bottom: 16px;">${clauseTextHTML(cl.content, cl.entities, cl.links)}</p>
                            ${sourcePagesHTML(contract.id, contract.active_version_id, cl.source_pages)}
                            ${clauseBlocksHTML(cl.blocks)}
                            ${cl.entities && cl.entities.length > 0 ? `
                            <div style="border-top: 1px dashed rgba(15, 23, 42, 0.112); padding-top: 12px;">
                                <h5 style="margin: 0 0 10px 0; font-family: 'Inter', sans-serif; font-size: 11px; text-transform: uppercase; color: var(--accent-primary); letter-spacing: 0.5px;">Extracted Entities</h5>
                                <div style="display: flex; flex-direction: column; gap: 8px;">
                                    ${cl.entities.map(ee => `
                                    <div style="display: flex; justify-content: space-between; align-items: center; background: rgba(15, 23, 42, 0.025); padding: 8px 12px; border-radius: 6px; border: 1px solid rgba(15, 23, 42, 0.09);">
                                        <div style="display: flex; align-items: center; gap: 8px;">
                                            <span class="entity-type-badge entity-type-${escapeHtml((ee.entity_type || '').toLowerCase())}">${escapeHtml(ENTITY_LABELS[ee.entity_type] || ee.entity_type)}</span>
                                            <span style="font-size: 12.5px; color: #171a21; font-weight: 500;">${ee.role ? `<span style="font-weight: 400; color: var(--text-muted);">${escapeHtml(ee.role)}:</span> ` : ''}${escapeHtml(ee.entity_value)}</span>
                                        </div>
                                        <span style="font-size: 11px; color: var(--text-muted);">Độ tin cậy: ${ee.confidence_score ? Number(ee.confidence_score).toFixed(2) : '1.00'}</span>
                                    </div>
                                    `).join('')}
                                </div>
                            </div>` : '<p style="font-size: 12px; color: var(--text-muted); font-style: italic; margin: 0;">Thực thể khác được lưu trong Neo4j.</p>'}
                            ${clauseLinksHTML(cl.links)}
                        </div>
                    </div>
                `).join('');
            } else {
                clausesList.innerHTML = '<p style="color: var(--text-muted); font-style: italic; text-align: center; padding: 20px 0;">Chưa trích xuất được điều khoản nào.</p>';
            }
            filterClauses();
            const reopened = openId && clausesList.querySelector(`.clause-item-container[data-clause-id="${openId}"]`);
            if (reopened) setOpen(reopened, true);
            clausesList.scrollTop = scrolled;
        }

        // 10. Show the summary of the version now on screen
        if (window.summaryPanel) window.summaryPanel.load(contract.active_version_id);
    } catch (err) {
        console.error("AJAX contract refresh error:", err);
    }
};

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

// Parties the user enters (the AI does not guess them) and tags from the administrator's list.
document.addEventListener('DOMContentLoaded', () => {
    const box = document.getElementById('contract-parties');
    if (!box) return;
    const rows = document.getElementById('party-rows');
    const status = document.getElementById('party-status');
    const contractId = box.dataset.contractId;
    const newRow = () => {
        const row = document.createElement('div');
        row.className = 'party-row';
        row.style.cssText = 'display: grid; grid-template-columns: 110px 1.6fr 1fr 1fr 1fr 32px; gap: 6px;';
        row.innerHTML = '<select class="form-control" name="party_type" aria-label="Vai trò"><option>Bên A</option><option>Bên B</option><option>Bên khác</option></select>' +
            '<input class="form-control" name="party_name" placeholder="Tên tổ chức / cá nhân" aria-label="Tên">' +
            '<input class="form-control" name="tax_code" placeholder="Mã số thuế" aria-label="Mã số thuế">' +
            '<input class="form-control" name="email" placeholder="Email" aria-label="Email">' +
            '<input class="form-control" name="phone" placeholder="Điện thoại" aria-label="Điện thoại">' +
            '<button type="button" class="btn btn-secondary party-remove" aria-label="Xóa bên">×</button>';
        const taken = [...rows.querySelectorAll('select[name=party_type]')].map(s => s.value);
        row.querySelector('select').value = !taken.includes('Bên A') ? 'Bên A' : !taken.includes('Bên B') ? 'Bên B' : 'Bên khác';
        rows.appendChild(row);
    };
    if (!rows.children.length) { newRow(); newRow(); }
    document.getElementById('party-add').addEventListener('click', newRow);
    rows.addEventListener('click', event => {
        if (event.target.classList.contains('party-remove')) event.target.closest('.party-row').remove();
    });
    document.getElementById('party-save').addEventListener('click', async () => {
        const parties = [...rows.querySelectorAll('.party-row')].map(row => Object.fromEntries(
            [...row.querySelectorAll('select, input')].map(field => [field.name, field.value.trim()]))).filter(p => p.party_name);
        const tagIds = [...document.querySelectorAll('.tag-pick:checked')].map(box => Number(box.value));
        status.textContent = 'Đang lưu…';
        try {
            const send = (path, body) => fetch(`/api/contracts/${contractId}/${path}/`, {method: 'POST',
                headers: {'Content-Type': 'application/json', 'X-CSRFToken': getCookie('csrftoken')}, body: JSON.stringify(body)}).then(r => r.json());
            const [saved, tagged] = await Promise.all([send('parties', {parties}), send('tags', {tag_ids: tagIds})]);
            if (!saved.success) throw new Error(saved.error || 'Không lưu được các bên.');
            if (!tagged.success) throw new Error(tagged.error || 'Không lưu được tag.');
            status.textContent = `Đã lưu ${saved.parties.length} bên và ${tagIds.length} tag.`;
        } catch (error) {
            status.textContent = error.message;
        }
    });
});

// The contract itself: its change history for everyone, editing and deleting for managers (their buttons are not
// rendered otherwise). The dialogs live in contract_actions.js, shared with the dashboard.
document.addEventListener('DOMContentLoaded', () => {
    const meta = document.getElementById('contract-meta');
    if (!meta || !window.ContractActions) return;
    // Read when a dialog opens: a new version uploaded on this page may have changed value and term since.
    const current = () => ({
        id: Number(meta.dataset.id), contract_code: meta.dataset.code, title: meta.dataset.title, contract_type: meta.dataset.type,
        start_date: meta.dataset.start || null, end_date: meta.dataset.end || null,
        contract_value: meta.dataset.value === '' ? null : Number(meta.dataset.value),
    });
    const contract = current();
    // Dates and the amount the way people here write them.
    document.getElementById('meta-value').textContent = ContractActions.money(contract.contract_value);
    document.getElementById('meta-period').textContent = ContractActions.period(contract.start_date, contract.end_date) || 'Chưa nhập';

    ContractActions.showAnnounced();
    document.getElementById('btn-history-contract')?.addEventListener('click', event =>
        ContractActions.history(contract, {opener: event.currentTarget}));
    document.getElementById('btn-edit-contract')?.addEventListener('click', event =>
        ContractActions.edit(current(), {opener: event.currentTarget, versionId: meta.dataset.versionId, onSaved: () => {
            ContractActions.announce('Đã lưu thay đổi.');  // the reload takes the first message away with it
            window.location.reload();
        }}));
    document.getElementById('btn-delete-contract')?.addEventListener('click', event =>
        ContractActions.remove(contract, {opener: event.currentTarget, onDeleted: deleted => {
            // The dashboard shows the confirmation, with Undo.
            ContractActions.announceDeleted(deleted);
            window.location.href = meta.dataset.dashboardUrl || '/';
        }}));
});

// Q&A on this contract: the question is answered in the background job queue, the tab follows it.
(function () {
    const form = document.getElementById('contract-qa-form');
    if (!form) return;
    const status = document.getElementById('contract-qa-status');
    const answer = document.getElementById('contract-qa-answer');
    const sources = document.getElementById('contract-qa-sources');
    const stages = {queued: 'Đang chờ xử lý', retrieving: 'Đang tìm trong hợp đồng và kho tri thức', reranking: 'Đang xếp hạng nguồn',
        reading_graph: 'Đang đọc cấu trúc hợp đồng', planning_questions: 'Đang phân tích câu hỏi',
        generating: 'Đang soạn câu trả lời', repairing_citations: 'Đang kiểm tra trích dẫn', verifying: 'Đang rà soát câu trả lời'};
    async function call(url, body) {
        const response = await fetch(url, body ? {method: 'POST', headers: {'Content-Type': 'application/json',
            'X-CSRFToken': getCookie('csrftoken')}, body: JSON.stringify(body)} : {});
        const data = await response.json().catch(() => ({}));
        if (!response.ok || data.success === false) throw new Error(data.error || 'Không thực hiện được yêu cầu.');
        return data;
    }
    form.addEventListener('submit', async event => {
        event.preventDefault();
        const query = document.getElementById('contract-qa-question').value.trim();
        if (!query) { status.textContent = 'Nhập câu hỏi trước.'; return; }
        const button = form.querySelector('button');
        button.disabled = true;
        answer.textContent = '';
        sources.replaceChildren();
        status.textContent = stages.queued;
        try {
            const job = await call('/api/legal-ai/jobs/', {query, version_id: Number(form.dataset.versionId), generate: true, scope: 'contract_knowledge', corpus: 'knowledge'});
            let result = null;
            for (let attempt = 0; attempt < 300 && !result; attempt++) {
                await new Promise(resolve => setTimeout(resolve, 2000));
                const receipt = await call(`/api/legal-ai/jobs/?id=${job.search_id}`);
                if (receipt.status === 'COMPLETED') result = receipt.result.response || {};
                else if (receipt.status === 'FAILED') throw new Error(receipt.result.error || 'Không trả lời được câu hỏi.');
                else status.textContent = stages[(receipt.result.progress || {}).stage] || stages.queued;
            }
            if (!result) throw new Error('Câu hỏi vẫn đang được xử lý, hãy thử lại sau.');
            status.textContent = '';
            answer.textContent = result.answer_text || result.answer || 'Chưa tìm được bằng chứng đủ để trả lời.';
            // Only the sources the answer cites; an answer without citations keeps the full list.
            const cited = new Set(result.answer_source_ids || []);
            (result.citations || []).filter(source => !cited.size || cited.has(source.evidence_id)).forEach(source => {
                const row = document.createElement('div');
                row.style.cssText = 'border-left: 3px solid rgba(37, 99, 235, 0.6); padding: 6px 10px; background: rgba(15, 23, 42, 0.025); border-radius: 4px; font-size: 13px;';
                const head = document.createElement(source.source_url ? 'a' : 'strong');
                const origin = source.evidence_kind === 'contract_under_review' ? 'Hợp đồng' : (source.evidence_kind === 'legal_provision' ? 'Pháp lý' : 'Kho tri thức');
                head.textContent = `[${source.evidence_id} · ${origin}] ${source.original_name || ''} ${source.source_location || ''}`.trim();
                if (source.source_url) { head.href = source.source_url; head.target = '_blank'; head.rel = 'noopener'; head.style.color = '#05359d'; }
                const text = document.createElement('p');
                text.textContent = source.text || '';
                text.style.margin = '4px 0 0';
                row.append(head, text);
                sources.append(row);
            });
        } catch (error) {
            status.textContent = error.message;
        } finally {
            button.disabled = false;
        }
    });
})();

// Legal text mark: the user says whether this document is law, and its number, status and effective date.
(function () {
    const box = document.getElementById('contract-legal');
    if (!box) return;
    const flag = document.getElementById('legal-flag');
    const fields = document.getElementById('legal-fields');
    const message = document.getElementById('legal-status-msg');
    const inputs = ['legal-number', 'legal-status', 'legal-effective', 'legal-title'].map(id => document.getElementById(id));
    const sync = () => {
        inputs.forEach(input => { input.disabled = !flag.checked; });
        fields.style.opacity = flag.checked ? '1' : '.5';
    };
    flag.addEventListener('change', sync);
    document.getElementById('legal-save').addEventListener('click', async () => {
        const [number, status, effective, title] = inputs;
        message.textContent = 'Đang lưu...';
        try {
            const response = await fetch(`/api/contracts/${box.dataset.contractId}/legal/`, {
                method: 'POST',
                headers: {'Content-Type': 'application/json', 'X-CSRFToken': getCookie('csrftoken')},
                body: JSON.stringify({is_legal: flag.checked, number: number.value, status: status.value,
                                      effective_on: effective.value, title: title.value}),
            });
            const data = await response.json().catch(() => ({}));
            if (!response.ok || !data.success) throw new Error(data.error || 'Không lưu được đánh dấu.');
            message.textContent = data.extraction_job_id
                ? 'Đã lưu. Tài liệu đang được trích xuất lại để AI đọc đúng các điều.'
                : 'Đã lưu.';
        } catch (error) {
            message.textContent = error.message;
        }
    });
})();

// Contract status codes stay in English in the database; the page shows them in Vietnamese.
function statusLabel(status) {
    return {DRAFT: 'Bản nháp', ANALYZING: 'Đang phân tích', ANALYZED: 'Đã phân tích', APPROVED: 'Đã duyệt'}[status] || status || '';
}

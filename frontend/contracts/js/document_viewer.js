/* The document on the contract page: its pages as images, with the part a clause was extracted from marked on them.
 * A document without pages (pasted text, Word) stays as text, and the clause is found in that text. */
window.DocumentViewer = (function () {
    const reader = document.querySelector('.doc-reader-body');
    const text = reader.querySelector('.doc-content-pre');
    const pages = document.createElement('div');
    pages.className = 'doc-pages';
    reader.append(pages);
    const toggle = document.getElementById('doc-view-toggle');
    let current = '', loading = Promise.resolve();

    /* Zoom, as document viewers do it. 'auto' (the default) fills the pane's width up to the real size, so the text
       is readable on any screen; 'page' fits one whole page; 'width' fills the width at any size; 'custom' is a scale
       of the real size (96 dpi = 100%). Pasted text and Word files sit on the same kind of sheet as PDF pages, so
       one zoom serves both. The choice is kept between visits. */
    const bar = document.getElementById('doc-zoom');
    const level = document.getElementById('doc-zoom-level');
    const pageNo = document.getElementById('doc-page-no');
    const fullButton = document.getElementById('doc-fullscreen');
    const panel = reader.closest('.doc-panel');
    const MIN = 0.25, MAX = 4, STEP = 1.2, SHEET = 794;  // an A4 sheet is 794 px wide at 100%
    let pageSize = null;  // {width, height} of the first page, in points
    let zoom = {mode: 'auto', scale: 1};
    try { zoom = {...zoom, ...JSON.parse(localStorage.getItem('docZoom2') || '{}')}; } catch (error) { /* defaults */ }
    const clamp = value => Math.min(MAX, Math.max(MIN, value));
    const showingText = () => pages.hidden || !pages.childElementCount;
    const naturalWidth = () => (!showingText() && pageSize ? pageSize.width * 96 / 72 : SHEET);

    function fitScale(kind) {
        const style = getComputedStyle(reader);
        const width = reader.clientWidth - parseFloat(style.paddingLeft) - parseFloat(style.paddingRight);
        // the page's shadow and bottom margin also take room, or the page would end just below the fold
        const height = reader.clientHeight - parseFloat(style.paddingTop) - parseFloat(style.paddingBottom) - 18;
        const ratio = pageSize ? pageSize.width / pageSize.height : 595 / 842;
        const fitted = (kind === 'page' && !showingText() ? Math.min(width, height * ratio) : width) / naturalWidth();
        return kind === 'auto' ? Math.min(1, fitted) : fitted;
    }
    const currentScale = () => clamp(zoom.mode === 'custom' ? zoom.scale : fitScale(zoom.mode));

    function applyZoom() {
        if (!bar || !reader.clientHeight) return;  // the document view is hidden: fitted again once it is shown
        const asText = showingText();
        bar.querySelector('[data-zoom="page"]').hidden = asText;  // a sheet of text has no page height to fit
        bar.querySelectorAll('[data-zoom="page"], [data-zoom="width"]').forEach(button =>
            button.setAttribute('aria-pressed', zoom.mode === button.dataset.zoom));
        const keep = reader.scrollHeight > reader.clientHeight ? reader.scrollTop / reader.scrollHeight : 0;
        const scale = currentScale();
        if (asText) {
            text.style.width = Math.round(SHEET * scale) + 'px';
            text.style.setProperty('--sheet-scale', scale);
        } else {
            pages.style.width = Math.round(naturalWidth() * scale) + 'px';
        }
        level.textContent = Math.round(scale * 100) + '%';
        level.title = zoom.mode === 'auto' ? 'Tự động: vừa chiều rộng, tối đa 100%' : '';
        bar.querySelector('[data-zoom="out"]').disabled = scale <= MIN + 0.001;
        bar.querySelector('[data-zoom="in"]').disabled = scale >= MAX - 0.001;
        reader.scrollTop = keep * reader.scrollHeight;  // stay on the same part of the document
        showPageNumber();
    }

    function setZoom(action) {
        if (action === 'page' || action === 'width') {
            zoom.mode = zoom.mode === action ? 'auto' : action;  // a second click goes back to automatic
        } else if (action === 'auto') {
            zoom.mode = 'auto';
        } else {
            const now = currentScale();
            zoom = {mode: 'custom', scale: clamp(action === 'in' ? now * STEP : now / STEP)};
        }
        try { localStorage.setItem('docZoom2', JSON.stringify(zoom)); } catch (error) { /* private mode */ }
        applyZoom();
    }

    // "Trang 2/5": the page that fills the middle of the pane
    function showPageNumber() {
        if (!pageNo) return;
        const all = showingText() ? [] : [...pages.children];
        pageNo.hidden = !all.length;
        if (!all.length) return;
        const box = reader.getBoundingClientRect(), middle = box.top + box.height / 2;
        const index = Math.max(0, all.findIndex(page => page.getBoundingClientRect().bottom >= middle));
        pageNo.textContent = `Trang ${index + 1}/${all.length}`;
    }

    if (bar) {
        bar.addEventListener('click', event => {
            const button = event.target.closest('[data-zoom]');
            if (button) setZoom(button.dataset.zoom);
        });
        level.addEventListener('dblclick', () => setZoom('auto'));
        // Ctrl + wheel zooms the document instead of the whole browser page
        reader.addEventListener('wheel', event => {
            if (!event.ctrlKey) return;
            event.preventDefault();
            setZoom(event.deltaY < 0 ? 'in' : 'out');
        }, {passive: false});
        reader.addEventListener('scroll', showPageNumber, {passive: true});
        // A fitted page follows the pane: window resized, full screen, or the view opened after being hidden
        new ResizeObserver(() => { if (zoom.mode !== 'custom') applyZoom(); else showPageNumber(); }).observe(reader);
    }

    // Full screen shows only the document; Esc leaves it (the browser handles that key)
    if (fullButton && panel && panel.requestFullscreen) {
        fullButton.addEventListener('click', () => (document.fullscreenElement ? document.exitFullscreen() : panel.requestFullscreen()));
        document.addEventListener('fullscreenchange', () => {
            const on = document.fullscreenElement === panel;
            fullButton.setAttribute('aria-label', on ? 'Thoát toàn màn hình' : 'Toàn màn hình');
            fullButton.title = on ? 'Thoát toàn màn hình (Esc)' : 'Toàn màn hình';
            fullButton.querySelector('i').className = on ? 'fa-solid fa-compress' : 'fa-solid fa-expand';
        });
    } else if (fullButton) {
        fullButton.hidden = true;
    }

    function showText(asText) {
        text.hidden = !asText;
        pages.hidden = asText;
        toggle.textContent = asText ? 'Xem PDF' : 'Xem văn bản';
        applyZoom();
    }

    // Word and pasted text often put an empty line after every paragraph; on a sheet that reads as double spacing.
    // When most breaks are doubled, show them single (display only: the stored text is unchanged).
    function tidyText() {
        const raw = text.textContent, breaks = (raw.match(/\n/g) || []).length;
        const doubled = (raw.match(/\n[ \t]*\n/g) || []).length;
        if (doubled && doubled * 4 >= breaks) text.textContent = raw.replace(/\n[ \t]*\n/g, '\n').trim();
    }

    async function fetchPages(contractId, versionId) {
        tidyText();  // before the same-version check: a data refresh puts the raw text back without a new version
        const key = contractId + ':' + versionId;
        if (key === current) return;
        current = key;
        const base = `/api/contracts/${encodeURIComponent(contractId)}/pages/`, query = `?version_id=${encodeURIComponent(versionId)}`;
        let list = [];
        try {
            const response = await fetch(base + query);
            if (response.ok) list = (await response.json()).pages;
        } catch (error) { /* the text is shown instead */ }
        if (key !== current) return;  // another version was chosen meanwhile
        pageSize = list.length ? {width: list[0].width, height: list[0].height} : null;
        pages.replaceChildren(...list.map(page => {
            const box = document.createElement('div');
            box.className = 'doc-page';
            box.dataset.page = page.number;
            box.style.aspectRatio = `${page.width} / ${page.height}`;
            const image = document.createElement('img');
            image.loading = 'lazy';
            image.alt = `Trang ${page.number}/${list.length}`;
            image.src = base + page.number + '/' + query;
            box.append(image);
            return box;
        }));
        toggle.hidden = !list.length;
        showText(!list.length);
    }

    function markText(content) {
        const start = text.textContent.indexOf(content.trim().split('\n')[0]);
        if (start < 0 || !text.firstChild) return false;
        const range = document.createRange();
        range.setStart(text.firstChild, start);
        range.setEnd(text.firstChild, Math.min(text.textContent.length, start + content.trim().length));
        const selection = getSelection();
        selection.removeAllRanges();
        selection.addRange(range);
        reader.scrollTop += range.getBoundingClientRect().top - reader.getBoundingClientRect().top - 40;
        return true;
    }

    toggle.addEventListener('click', () => showText(text.hidden));

    const LAYOUT_LABELS = {
        title: 'Tiêu đề', section_header: 'Tiêu đề mục', paragraph: 'Đoạn văn',
        text: 'Đoạn văn', table: 'Bảng', list_item: 'Danh sách', footnote: 'Chú thích', figure: 'Hình ảnh',
    };

    return {
        load(contractId, versionId) { return loading = fetchPages(contractId, versionId); },
        /* Goes to a clause: regions are [page, x0, y0, x1, y1] in thousandths; blocks adds layout_type/text_source labels. */
        async show(regions, content, blocks = []) {
            await loading;
            pages.querySelectorAll('.doc-mark, .doc-mark-cell').forEach(mark => mark.remove());
            if (!pages.childElementCount) return markText(content);
            let first = null;
            const items = (blocks && blocks.length)
                ? blocks.map(b => ({ page: b.page, bbox: b.bbox, layout: b.layout_type || 'text', id: b.id || '', cells: b.table_cells || [] }))
                : (regions || []).map(([page, x0, y0, x1, y1]) => ({ page, bbox: [x0, y0, x1, y1], layout: '', id: '', cells: [] }));
            for (const item of items) {
                if (!item.bbox || item.bbox.length !== 4) continue;
                const [x0, y0, x1, y1] = item.bbox;
                const page = pages.querySelector(`[data-page="${item.page}"]`);
                if (!page) continue;
                const mark = document.createElement('div');
                mark.className = 'doc-mark';
                if (item.layout) mark.dataset.layout = item.layout;
                Object.assign(mark.style, { left: x0 / 10 + '%', top: y0 / 10 + '%', width: (x1 - x0) / 10 + '%', height: (y1 - y0) / 10 + '%' });
                if (item.layout) {
                    const tag = document.createElement('span');
                    tag.className = 'doc-mark-label';
                    const suffix = item.layout === 'table' && item.cells.length ? ` (${item.cells.length} ô)` : '';
                    tag.textContent = (LAYOUT_LABELS[item.layout] || item.layout) + suffix;
                    mark.append(tag);
                }
                page.append(mark);
                first = first || mark;
                for (const cell of item.cells) {
                    if (!cell.bbox || cell.bbox.length !== 4) continue;
                    const [cx0, cy0, cx1, cy1] = cell.bbox;
                    const cEl = document.createElement('div');
                    cEl.className = 'doc-mark-cell' + (cell.header ? ' is-header' : '');
                    cEl.title = `r${cell.row}c${cell.column}${cell.header ? ' [Tiêu đề cột]' : ''}: ${cell.text || ''}`;
                    Object.assign(cEl.style, { left: cx0 / 10 + '%', top: cy0 / 10 + '%', width: (cx1 - cx0) / 10 + '%', height: (cy1 - cy0) / 10 + '%' });
                    page.append(cEl);
                }
            }
            if (!first) return false;
            showText(false);
            first.scrollIntoView({ block: 'start' });
            return true;
        },
    };
})();

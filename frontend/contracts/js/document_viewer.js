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

    function showText(asText) {
        text.hidden = !asText;
        pages.hidden = asText;
        toggle.textContent = asText ? 'Xem PDF' : 'Xem văn bản';
    }

    async function fetchPages(contractId, versionId) {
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

    return {
        load(contractId, versionId) { return loading = fetchPages(contractId, versionId); },
        /* Goes to a clause: regions are [page, x0, y0, x1, y1] in thousandths of the page. */
        async show(regions, content) {
            await loading;
            pages.querySelectorAll('.doc-mark').forEach(mark => mark.remove());
            if (!pages.childElementCount) return markText(content);
            let first = null;
            for (const [number, x0, y0, x1, y1] of regions) {
                const page = pages.querySelector(`[data-page="${number}"]`);
                if (!page) continue;
                const mark = document.createElement('div');
                mark.className = 'doc-mark';
                Object.assign(mark.style, { left: x0 / 10 + '%', top: y0 / 10 + '%', width: (x1 - x0) / 10 + '%', height: (y1 - y0) / 10 + '%' });
                page.append(mark);
                first = first || mark;
            }
            if (!first) return false;
            showText(false);
            first.scrollIntoView({ block: 'start' });
            return true;
        },
    };
})();

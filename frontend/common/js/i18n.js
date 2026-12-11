/* Interface language: Vietnamese (the source text of every page) or English (window.CG_I18N_EN, from i18n_en.js).
   The choice is kept in localStorage. The page is translated in place: text nodes, placeholders, titles,
   alert/confirm/prompt messages, and whatever the scripts add later (a MutationObserver). Switching reloads the page.
   In Vietnamese only what arrives in English is translated (server messages, status and role codes: i18n_vi.js). */
(function () {
    const KEY = 'cg-lang';
    let stored = 'vi';
    try { stored = localStorage.getItem(KEY) === 'en' ? 'en' : 'vi'; } catch (e) { /* storage blocked: stay in Vietnamese */ }
    const lang = stored;
    const dict = (lang === 'en' ? window.CG_I18N_EN : window.CG_I18N_VI) || {exact: {}, patterns: []};
    // status and role codes the server sends as they are stored
    const CODES = {
        vi: {ADMIN: 'Quản trị', MANAGER: 'Quản lý', STAFF: 'Nhân viên', EXPERT: 'Chuyên gia', VIEWER: 'Người xem',
             LEGAL_EXPERT: 'Chuyên gia pháp lý', FINANCE: 'Tài chính', TECHNICAL: 'Kỹ thuật', SECURITY: 'An ninh',
             COMPLIANCE: 'Tuân thủ', PROCUREMENT: 'Mua sắm', EXECUTIVE: 'Ban điều hành', NO_ROLE: 'Chưa có vai trò',
             ACTIVE: 'Hoạt động', PENDING: 'Chờ duyệt', ERROR: 'Lỗi', APPROVED: 'Đã duyệt', REJECTED: 'Từ chối',
             COMPLETED: 'Hoàn tất', IN_PROGRESS: 'Đang duyệt', DRAFT: 'Bản nháp', CONFIRMED: 'Đã xác nhận',
             REVOKED: 'Đã thu hồi', ROTATED: 'Đã thay', FAILED: 'Thất bại', SUBMITTED: 'Đã gửi', QUEUED: 'Đang chờ'},
        en: {ADMIN: 'Admin', MANAGER: 'Manager', STAFF: 'Staff', EXPERT: 'Expert', VIEWER: 'Viewer',
             LEGAL_EXPERT: 'Legal expert', FINANCE: 'Finance', TECHNICAL: 'Technical', SECURITY: 'Security',
             COMPLIANCE: 'Compliance', PROCUREMENT: 'Procurement', EXECUTIVE: 'Executive', NO_ROLE: 'No role',
             ACTIVE: 'Active', PENDING: 'Pending', ERROR: 'Error', APPROVED: 'Approved', REJECTED: 'Rejected',
             COMPLETED: 'Completed', IN_PROGRESS: 'In progress', DRAFT: 'Draft', CONFIRMED: 'Confirmed',
             REVOKED: 'Revoked', ROTATED: 'Rotated', FAILED: 'Failed', SUBMITTED: 'Submitted', QUEUED: 'Queued'},
    };
    const exact = Object.assign({}, CODES[lang], dict.exact);
    const patterns = dict.patterns.map(([rx, to]) => [new RegExp(rx), to]);
    // content, not interface: never translated
    const SKIP = 'script, style, textarea, pre, code, [translate="no"], .notranslate, .cg-lang';
    const ATTRS = ['placeholder', 'title', 'aria-label', 'alt'];

    const has = key => Object.prototype.hasOwnProperty.call(exact, key);
    const VIETNAMESE = /[àáạảãâầấậẩẫăằắặẳẵèéẹẻẽêềếệểễìíịỉĩòóọỏõôồốộổỗơờớợởỡùúụủũưừứựửữỳýỵỷỹđ]/i;

    function single(text) {
        if (has(text)) return exact[text];
        for (const [rx, to] of patterns) {
            if (rx.test(text)) {
                const out = text.replace(rx, to);
                if (out !== text) return out;
            }
        }
        return null;
    }

    // a part that may stay as it is: in English, any part without Vietnamese; in Vietnamese, any part
    const settled = piece => lang !== 'en' || !VIETNAMESE.test(piece);

    // a text built from parts: translate each part; succeed only when no part is left in the other language
    function parts(pieces, glue) {
        let changed = false;
        const out = pieces.map(piece => {
            const found = single(piece) || (piece.endsWith('.') && single(piece.slice(0, -1)) != null ? single(piece.slice(0, -1)) + '.' : null);
            if (found != null) { changed = true; return found; }
            return settled(piece) ? piece : null;
        });
        return changed && !out.includes(null) ? out.join(glue) : null;
    }

    function lookup(text) {
        const found = single(text);
        if (found != null) return found;
        // "Label: detail" where only the label is interface text (a server message or a value follows)
        const colon = text.indexOf(': ');
        if (colon > 0) {
            const label = text.slice(0, colon + 1);
            const rest = text.slice(colon + 2);
            const restOut = lookup(rest);
            const labelOut = single(label);
            if (labelOut != null || restOut != null) return (labelOut != null ? labelOut : label) + ' ' + (restOut != null ? restOut : rest);
        }
        if (text.includes(' · ')) {
            const joined = parts(text.split(' · '), ' · ');
            if (joined) return joined;
        }
        const sentences = text.split(/(?<=[.!?])\s+/);
        if (sentences.length > 1) return parts(sentences, ' ');
        return null;
    }

    function translate(text) {
        if (!text || !/[^\s\d.,:;%/()–—·•-]/.test(text)) return null;
        const core = text.replace(/\s+/g, ' ').trim();
        const found = lookup(core);
        if (found == null || found === core) return null;
        const lead = text.match(/^\s*/)[0] ? ' ' : '';
        const tail = text.match(/\s*$/)[0] ? ' ' : '';
        return lead + found + tail;
    }

    function skipped(el) {
        return !el || (el.closest && el.closest(SKIP));
    }

    function textNode(node) {
        if (skipped(node.parentElement)) return;
        const out = translate(node.nodeValue);
        if (out != null) node.nodeValue = out;
    }

    function attrs(el) {
        if (skipped(el)) return;
        for (const name of ATTRS) {
            const value = el.getAttribute(name);
            if (value) {
                const out = translate(value);
                if (out != null) el.setAttribute(name, out.trim());
            }
        }
        if (el.tagName === 'INPUT' && /^(button|submit|reset)$/i.test(el.type) && el.value) {
            const out = translate(el.value);
            if (out != null) el.value = out.trim();
        }
    }

    function walk(root) {
        if (!root) return;
        if (root.nodeType === Node.TEXT_NODE) { textNode(root); return; }
        if (root.nodeType !== Node.ELEMENT_NODE && root.nodeType !== Node.DOCUMENT_FRAGMENT_NODE) return;
        if (root.nodeType === Node.ELEMENT_NODE) {
            if (skipped(root)) return;
            attrs(root);
        }
        const walker = document.createTreeWalker(root, NodeFilter.SHOW_TEXT | NodeFilter.SHOW_ELEMENT);
        for (let node = walker.nextNode(); node; node = walker.nextNode()) {
            if (node.nodeType === Node.TEXT_NODE) textNode(node);
            else attrs(node);
        }
    }

    function t(text) {
        if (typeof text !== 'string') return text;
        // multi-line messages: translate line by line
        return text.split('\n').map(line => translate(line) || line).join('\n').replace(/^ | $/gm, '');
    }

    function set(next) {
        try { localStorage.setItem(KEY, next === 'en' ? 'en' : 'vi'); } catch (e) { return; }
        location.reload();
    }

    window.cgI18n = {lang, t, set};
    document.documentElement.lang = lang;

    function mountSwitch() {
        if (document.querySelector('.cg-lang')) return;
        const style = document.createElement('style');
        style.textContent = `
.cg-lang { display: inline-flex; padding: 2px; gap: 2px; border-radius: 8px; background: rgba(15, 23, 42, .06); border: 1px solid rgba(15, 23, 42, .12); font: 600 11.5px/1 'Inter', system-ui, sans-serif; }
.cg-lang button { height: 24px; min-width: 34px; padding: 0 8px; border: 0; border-radius: 6px; background: transparent; color: #475569; font: inherit; cursor: pointer; }
.cg-lang button:hover { color: #0f172a; }
.cg-lang button[aria-pressed="true"] { background: #2563eb; color: #fff; }
.cg-sidebar .cg-lang-row { display: flex; align-items: center; justify-content: space-between; gap: 8px; padding: 0 16px 12px; color: #8da0bf; font: 600 11px 'Inter', sans-serif; letter-spacing: .06em; text-transform: uppercase; }
.cg-sidebar .cg-lang { background: rgba(255, 255, 255, .06); border-color: rgba(255, 255, 255, .12); }
.cg-sidebar .cg-lang button { color: #b6c3d8; }
.cg-sidebar .cg-lang button:hover { color: #fff; }
.cg-sidebar .cg-lang button[aria-pressed="true"] { color: #fff; }
.cg-lang.floating { position: fixed; top: 14px; right: 16px; z-index: 1000; background: #fff; box-shadow: 0 1px 3px rgba(15, 23, 42, .1); }
@media (max-width: 1099px) and (min-width: 641px) { .cg-sidebar .cg-lang-row span { display: none; } .cg-sidebar .cg-lang-row { justify-content: center; padding: 0 6px 12px; } }`;
        document.head.appendChild(style);
        const box = document.createElement('div');
        box.className = 'cg-lang';
        box.setAttribute('role', 'group');
        box.setAttribute('aria-label', lang === 'en' ? 'Language' : 'Ngôn ngữ');
        for (const [code, label, name] of [['vi', 'VI', 'Tiếng Việt'], ['en', 'EN', 'English']]) {
            const button = document.createElement('button');
            button.type = 'button';
            button.textContent = label;
            button.title = name;
            button.setAttribute('aria-pressed', String(code === lang));
            button.addEventListener('click', () => { if (code !== lang) set(code); });
            box.appendChild(button);
        }
        const sidebar = document.querySelector('.cg-sidebar');
        const anchor = sidebar && sidebar.querySelector('.cg-user');
        if (anchor) {
            const row = document.createElement('div');
            row.className = 'cg-lang-row';
            const label = document.createElement('span');
            label.textContent = lang === 'en' ? 'Language' : 'Ngôn ngữ';
            row.append(label, box);
            anchor.parentNode.insertBefore(row, anchor);
        } else {
            box.classList.add('floating');
            document.body.appendChild(box);
        }
    }

    {
        const nativeAlert = window.alert.bind(window);
        const nativeConfirm = window.confirm.bind(window);
        const nativePrompt = window.prompt.bind(window);
        window.alert = message => nativeAlert(t(String(message)));
        window.confirm = message => nativeConfirm(t(String(message)));
        window.prompt = (message, value) => nativePrompt(t(String(message)), value);
    }

    function start() {
        try {
            mountSwitch();
            const title = translate(document.title);
            if (title) document.title = title.trim();
            walk(document.body);
            new MutationObserver(records => {
                for (const record of records) {
                    if (record.type === 'characterData') textNode(record.target);
                    else if (record.type === 'attributes') attrs(record.target);
                    else record.addedNodes.forEach(walk);
                }
            }).observe(document.body, {childList: true, subtree: true, characterData: true, attributes: true, attributeFilter: [...ATTRS, 'value']});
        } finally {
            document.documentElement.classList.remove('cg-i18n-pending');
        }
    }

    if (lang === 'en') {
        // hide the Vietnamese text until it is translated, so the page does not flash
        document.documentElement.classList.add('cg-i18n-pending');
        const hide = document.createElement('style');
        hide.textContent = 'html.cg-i18n-pending body { visibility: hidden; }';
        document.head.appendChild(hide);
    }
    if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', start);
    else start();
})();

// Copyright (c) 2026 OpenStorey LLC. All rights reserved.
// Licensed under the AutoYou Source-Available License.
// Canonical browser renderer. Run scripts/sync_chat_assets.py in the parent checkout.
(() => {
    "use strict";
    const limit = 128 * 1024;
    const safeLink = (url) => {
        if (!/^https?:\/\/[^\s\\]+$/i.test(url)) return false;
        try {
            const parsed = new URL(url);
            return !parsed.username && !parsed.password;
        } catch { return false; }
    };

    // Bounded matches keep malformed and still-arriving delimiters literal.
    function tokenizeInlineMarkdown(value) {
        const source = String(value ?? "");
        const tokens = [];
        const pattern = /\n|`([^`\n]+)`|(!?)\[([^\]\n]{1,512})\]\(([^)\s]{1,2048})\)|(\*\*|__|~~)([^\n]{1,2048}?)\5|\*([^*\n]+)\*/g;
        let cursor = 0;
        for (const m of source.matchAll(pattern)) {
            let token;
            if (m[1]) token = { type: "code", value: m[1] };
            else if (m[4]) {
                if (!safeLink(m[4])) continue;
                token = { type: m[2] ? "image" : "link", label: m[3], url: m[4] };
            } else if (m[5]) token = { type: m[5] === "~~" ? "del" : "strong", value: m[6] };
            else if (m[7]) token = { type: "em", value: m[7] };
            else token = { type: "break" };
            if (m.index > cursor) tokens.push({ type: "text", value: source.slice(cursor, m.index) });
            tokens.push(token);
            cursor = m.index + m[0].length;
        }
        if (cursor < source.length) tokens.push({ type: "text", value: source.slice(cursor) });
        return tokens;
    }

    function render(value, doc = document) {
        const el = (tag, text) => {
            const node = doc.createElement(tag);
            if (text != null) node.textContent = text;
            return node;
        };
        function inline(node, text, depth = 0) {
            if (depth >= 4) { node.append(text); return; }
            for (const t of tokenizeInlineMarkdown(text)) {
                if (t.type === "text") node.append(t.value);
                else if (t.type === "break") node.append(el("br"));
                else if (t.type === "code") node.append(el("code", t.value));
                else if (t.type === "image" || t.type === "link") {
                    const link = el("a", t.label);
                    link.href = t.url;
                    link.target = "_blank";
                    link.rel = "noopener noreferrer";
                    link.title = t.url;
                    // Do not let a message silently call a tracking pixel or a LAN service.
                    if (t.type === "image" && t.url.startsWith("https://")) {
                        link.dataset.rich = "image";
                        link.textContent = "Load image - " + t.label + " (" + new URL(t.url).hostname + ")";
                    }
                    node.append(link);
                } else {
                    const child = el(t.type);
                    inline(child, t.value, depth + 1);
                    node.append(child);
                }
            }
        }
        const body = el("div");
        body.className = "ay-rich";
        body.dir = "auto";
        const source = String(value ?? "").replace(/\r\n?/g, "\n");
        const lines = source.slice(0, limit).split("\n");
        const block = /^(?: {0,3}(#{1,6})\s+| {0,3}(>)\s?|(\s*)([-+*]|\d{1,9}[.)])\s+| {0,3}(`{3,}|~{3,})| {0,3}([-*_])\6{2,}\s*$)/;
        const cells = line => line.trim().replace(/^\||\|$/g, "").split("|").map(s => s.trim());
        const tableAt = i => lines[i].includes("|") && lines[i + 1]?.includes("|")
            && cells(lines[i + 1]).every(c => /^:?-{3,}:?$/.test(c));
        let i = 0;
        let budget = 2400;
        while (i < lines.length && budget-- > 0) {
            const line = lines[i++];
            if (!line.trim()) continue;
            const m = block.exec(line);
            if (m?.[5]) {
                const panel = el("div");
                panel.className = "ay-code";
                const bar = el("div", line.slice(m[0].length).trim().slice(0, 48) || "Code");
                const copy = el("button", "Copy code");
                copy.type = "button";
                copy.dataset.rich = "code";
                bar.append(copy);
                const start = i;
                while (i < lines.length && !lines[i].trimStart().startsWith(m[5])) i++;
                const pre = el("pre");
                pre.append(el("code", lines.slice(start, i++).join("\n")));
                panel.append(bar, pre);
                body.append(panel);
            } else if (m?.[6]) body.append(el("hr"));
            else if (m?.[4]) {
                const ordered = /\d/.test(m[4]);
                const list = el(ordered ? "ol" : "ul");
                if (ordered) list.start = parseInt(m[4], 10);
                let item = m;
                while (item?.[4] && /\d/.test(item[4]) === ordered) {
                    const li = el("li");
                    const text = lines[i - 1].slice(item[0].length);
                    inline(li, text);
                    list.append(li);
                    item = block.exec(lines[i] || "");
                    if (!item?.[4] || /\d/.test(item[4]) !== ordered || --budget <= 0) break;
                    i++;
                }
                body.append(list);
            } else if (m) {
                const para = el(m[1] ? "h" + m[1].length : "blockquote");
                inline(para, line.slice(m[0].length));
                body.append(para);
            } else if (tableAt(i - 1)) {
                const wrap = el("div");
                wrap.className = "ay-table";
                wrap.tabIndex = 0;
                const table = el("table");
                const add = (row, tag) => {
                    const tr = el("tr");
                    for (const value of cells(row)) {
                        const cell = el(tag);
                        inline(cell, value);
                        tr.append(cell);
                    }
                    table.append(tr);
                };
                add(line, "th");
                i++;
                while (lines[i]?.includes("|") && --budget > 0) add(lines[i++], "td");
                wrap.append(table);
                body.append(wrap);
            } else {
                const start = i - 1;
                while (lines[i]?.trim() && !block.test(lines[i]) && !tableAt(i)) i++;
                const p = el("p");
                inline(p, lines.slice(start, i).join("\n"));
                body.append(p);
            }
        }
        const rest = lines.slice(i).join("\n") + source.slice(limit);
        if (rest) body.append(el("p", rest));
        return body;
    }

    function actions(text, doc = document) {
        const menu = doc.createElement("details");
        menu.className = "ay-actions";
        const trigger = doc.createElement("summary");
        trigger.textContent = "...";
        trigger.setAttribute("aria-label", "Message actions");
        trigger.title = "Message actions";
        const options = doc.createElement("div");
        menu.append(trigger, options);
        for (const name of ["Copy", "Select", ...(globalThis.navigator?.share ? ["Share"] : [])]) {
            const button = doc.createElement("button");
            button.type = "button";
            button.dataset.rich = name.toLowerCase();
            button.textContent = name;
            options.append(button);
        }
        // The original Markdown survives serialization by the admin shell.
        const raw = doc.createElement("span");
        raw.hidden = true;
        raw.textContent = text;
        menu.append(raw);
        return menu;
    }

    function file(name, url, doc = document) {
        if (!/\.(md|markdown|txt|csv|json|log)$/i.test(name || "") || !url) return null;
        const details = doc.createElement("details");
        details.className = "ay-file";
        const trigger = doc.createElement("summary");
        trigger.dataset.rich = "file";
        trigger.dataset.url = url;
        trigger.dataset.filename = name;
        trigger.textContent = "Preview";
        details.append(trigger);
        return details;
    }

    async function preview(summary) {
        const details = summary.parentElement;
        if (details.childElementCount > 1) return;
        const status = document.createElement("div");
        status.textContent = "Loading...";
        details.append(status);
        try {
            const url = new URL(summary.dataset.url, location.href);
            const desktopFile = globalThis.__TAURI__ && url.protocol === "http:" &&
                url.hostname === "127.0.0.1" && url.pathname.startsWith("/api/file/") && url.searchParams.has("token");
            if (!(desktopFile || url.origin === location.origin || url.protocol === "blob:" ||
                  (url.protocol === "data:" && url.href.length < limit * 2))) throw Error();
            const res = await fetch(url, { redirect: "error" });
            if (!res.ok) throw Error();
            const reader = res.body.getReader();
            const bytes = new Uint8Array(limit + 1);
            let n = 0;
            try {
                while (n <= limit) {
                    const { value, done } = await reader.read();
                    if (done) break;
                    const chunk = value.subarray(0, bytes.length - n);
                    bytes.set(chunk, n);
                    n += chunk.length;
                }
            } finally { await reader.cancel(); }
            const text = new TextDecoder().decode(bytes.subarray(0, Math.min(n, limit)));
            if (/\.m(d|arkdown)$/i.test(summary.dataset.filename)) status.replaceChildren(render(text));
            else { const pre = document.createElement("pre"); pre.textContent = text; status.replaceChildren(pre); }
            if (n > limit) status.append("Preview limited to 128 KB. Open the file to read more.");
        } catch { status.textContent = "Preview unavailable. Save the file to open it."; }
    }

    function closeMenu(menu) {
        if (!menu?.open) return;
        const ownsFocus = menu.contains(document.activeElement);
        menu.open = false;
        if (ownsFocus) menu.querySelector("summary")?.focus({ preventScroll: true });
    }

    async function interact(event) {
        const target = event.target.closest?.("[data-rich]");
        const current = event.target.closest?.(".ay-actions");
        for (const other of document.querySelectorAll(".ay-actions[open]")) {
            if (other !== current) other.open = false;
        }
        if (!target) {
            if (current) {
                const rect = current.getBoundingClientRect();
                current.classList.toggle("ay-above", rect.bottom + 180 > innerHeight && rect.top > 180);
                current.classList.toggle("ay-start", rect.right < 126);
            }
            return;
        }
        const action = target.dataset.rich;
        if (action === "file") { await preview(target); return; }
        event.preventDefault();
        if (action === "image") {
            if (target.protocol !== "https:") return;
            const image = document.createElement("img");
            image.referrerPolicy = "no-referrer";
            image.alt = target.textContent;
            image.src = target.href;
            target.removeAttribute("data-rich");
            target.replaceChildren(image);
            return;
        }
        const menu = target.closest(".ay-actions");
        const code = action === "code";
        const text = code ? target.closest(".ay-code").querySelector("code").textContent
            : menu?.querySelector("span[hidden]")?.textContent;
        if (!text) return;
        const original = target.originalLabel ||= target.textContent;
        try {
            if (action === "select") {
                const row = menu.closest("article, .msg, .bubble, .message");
                const range = document.createRange();
                range.selectNodeContents(row.querySelector(".ay-rich") || row);
                closeMenu(menu);
                const selection = getSelection();
                selection.removeAllRanges();
                selection.addRange(range);
                return;
            }
            if (action === "share") {
                await navigator.share({ text });
                closeMenu(menu);
                return;
            }
            if (navigator.clipboard?.writeText) await navigator.clipboard.writeText(text);
            else {
                const input = document.createElement("textarea");
                input.style.cssText = "position:fixed;opacity:0";
                input.value = text;
                document.body.append(input);
                input.select();
                try { if (!document.execCommand("copy")) throw Error(); }
                finally { input.remove(); target.focus({ preventScroll: true }); }
            }
            target.textContent = "Copied";
        } catch (err) {
            if (err.name !== "AbortError") target.textContent = "Unavailable";
        }
        clearTimeout(target.feedbackTimer);
        target.feedbackTimer = setTimeout(() => {
            target.textContent = original;
            if (menu && document.activeElement === target) closeMenu(menu);
        }, 1100);
    }
    globalThis.document?.addEventListener("keydown", event => {
        if (event.key !== "Escape" || event.isComposing) return;
        const menu = event.target.closest?.(".ay-actions[open]");
        if (menu) {
            event.preventDefault();
            closeMenu(menu);
        }
    }, true);
    globalThis.document?.addEventListener("click", interact, true);
    globalThis.AutoYouRich = { render, actions, file, tokenizeInlineMarkdown };
})();

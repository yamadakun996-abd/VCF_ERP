/* ====================================================================
   V.C.F — ui-polish.js  (Phase 8 : passe UI/UX premium)
   Couche d'amélioration PROGRESSIVE : aucune logique métier, aucun appel API
   propre, aucune modification des handlers existants. Si ce fichier n'est pas
   chargé, l'application fonctionne exactement comme avant.
   Idempotent : chaque amélioration vérifie son état avant d'agir.
   ==================================================================== */
(function () {
    "use strict";
    if (window.__uiPolish) return;
    window.__uiPolish = true;

    const $ = (s, r) => (r || document).querySelector(s);
    const $$ = (s, r) => Array.from((r || document).querySelectorAll(s));
    let uid = 0;
    const nextId = (p) => p + (++uid);

    /* ---------------------------------------------------------------
       1. Suivi des requêtes réseau (lecture seule : le fetch d'origine
          est appelé tel quel, la réponse n'est jamais modifiée).
          Sert à : état « chargement » des boutons, skeletons, état d'erreur.
       --------------------------------------------------------------- */
    let pending = 0, failed = false, lastBtn = null, lastBtnT = 0;
    const loadingBtns = new Set();

    function markButtonLoading() {
        if (!lastBtn || !lastBtn.isConnected || Date.now() - lastBtnT > 500) return;
        if (lastBtn.matches(".modal-close,.act-menu-toggle,.filters-toggle,.es-retry,.pagination-footer button")) return;
        lastBtn.classList.add("is-loading");
        lastBtn.setAttribute("aria-busy", "true");
        loadingBtns.add(lastBtn);
        setTimeout(() => releaseButton(lastBtn), 20000); // garde-fou
    }
    function releaseButton(b) {
        if (!b) return;
        b.classList.remove("is-loading");
        b.removeAttribute("aria-busy");
        loadingBtns.delete(b);
    }
    function onIdle() { loadingBtns.forEach(releaseButton); }

    if (typeof window.fetch === "function") {
        const nativeFetch = window.fetch.bind(window);
        window.fetch = function (input) {
            const url = String((input && input.url) || input || "");
            const noisy = /\/api\/(notifications|search|global_search)/.test(url);
            pending++;
            markButtonLoading();
            let p;
            try { p = nativeFetch.apply(null, arguments); }
            catch (e) { pending = Math.max(0, pending - 1); throw e; }
            return p.then(
                (r) => { if (r && r.status >= 500 && !noisy) failed = true; return r; },
                (e) => { if (!noisy) failed = true; throw e; }
            ).finally(() => {
                pending = Math.max(0, pending - 1);
                if (pending === 0) onIdle();
            });
        };
    }
    document.addEventListener("click", (e) => {
        const b = e.target && e.target.closest ? e.target.closest(".btn") : null;
        if (b) { lastBtn = b; lastBtnT = Date.now(); }
    }, true);

    /* ---------------------------------------------------------------
       2. Fil d'Ariane (Environnement › Menu › Page)
       --------------------------------------------------------------- */
    function ensureMainId() {
        const main = $(".main-content");
        if (main && !main.id) { main.id = "mainContent"; main.setAttribute("tabindex", "-1"); }
        if (main && !$(".skip-link")) {
            const a = document.createElement("a");
            a.className = "skip-link"; a.href = "#mainContent"; a.textContent = "Aller au contenu";
            document.body.insertBefore(a, document.body.firstChild);
        }
        return main;
    }
    function cleanLabel(btn) {
        const c = btn.cloneNode(true);
        $$(".badge", c).forEach((b) => b.remove());
        return c.textContent.replace("▾", "").replace(/\s+/g, " ").trim();
    }
    function updateCrumbs() {
        const main = ensureMainId();
        if (!main) return;
        const sec = $(".section.active");
        let nav = $(".page-crumbs", main);
        if (!nav) {
            nav = document.createElement("nav");
            nav.className = "page-crumbs";
            nav.setAttribute("aria-label", "Fil d'Ariane");
            main.insertBefore(nav, main.firstChild);
        }
        const parts = [];
        parts.push({ cls: "crumb-env", t: document.body.classList.contains("env-preva") ? "PREVA Distribution" : "VCF" });
        let current = "";
        if (sec) {
            const btn = $(`.nav-btn[data-section="${sec.id}"]`);
            if (btn) {
                const dd = btn.closest(".nav-dropdown");
                const tg = dd ? $(".nav-dropdown-toggle", dd) : null;
                if (tg) parts.push({ t: cleanLabel(tg) });
                current = cleanLabel(btn);
            } else {
                const h = $("h2", sec);
                current = h ? h.textContent.trim() : sec.id;
            }
        }
        if (current) parts.push({ cls: "crumb-current", t: current });
        const sig = parts.map((p) => p.t).join("|");
        if (nav.dataset.sig === sig) return;
        nav.dataset.sig = sig;
        nav.innerHTML = "";
        parts.forEach((p, i) => {
            if (i) { const s = document.createElement("span"); s.className = "crumb-sep"; s.setAttribute("aria-hidden", "true"); s.textContent = "›"; nav.appendChild(s); }
            const el = document.createElement("span");
            if (p.cls) el.className = p.cls;
            if (p.cls === "crumb-current") el.setAttribute("aria-current", "page");
            el.textContent = p.t;
            nav.appendChild(el);
        });
    }

    /* ---------------------------------------------------------------
       3. Tableaux : alignement des nombres/dates, libellés mobiles, tri mobile
       --------------------------------------------------------------- */
    const NUM_RE = /^[+\-−]?\d[\d\s\u00a0.,]*\s?(DH|MAD|dhs?|€|%|kg|g|L|l|ml|u|pcs?|unit[ée]s?)?$/i;
    const DATE_RE = /^(\d{2}\/\d{2}\/\d{4}|\d{4}-\d{2}-\d{2})(\s+\d{2}:\d{2}(:\d{2})?)?$/;
    const NOT_NUM_HEAD = /(t[ée]l|phone|gsm|\bice\b|\brc\b|cnss|r[ée]f|code|n°|num[eé]ro|\blot\b|\bid\b|rib|cin|iban|adresse|nom|d[ée]signation|mode|statut)/i;
    const dash = (t) => t === "" || t === "-" || t === "—" || t === "–";

    function enhanceTable(t) {
        const headRows = $$("thead tr", t);
        const ths = headRows.length ? $$("th", headRows[headRows.length - 1]) : [];
        ths.forEach((th) => { if (!th.hasAttribute("scope")) th.setAttribute("scope", "col"); });
        if (!ths.length) return;
        const simple = headRows.length === 1 && ths.every((th) => !(th.colSpan > 1));
        const labels = ths.map((th) => th.textContent.replace(/[⇅↑↓]/g, "").replace(/\s+/g, " ").trim());
        const rows = $$("tbody tr", t).filter((r) => !r.classList.contains("skel-row") && !r.classList.contains("error-row"));
        const full = rows.map((r) => Array.from(r.children)).filter((c) => c.length === ths.length && c.every((x) => !(x.colSpan > 1)));

        ths.forEach((th, i) => {
            const cells = full.map((c) => c[i]);
            const texts = cells.map((c) => c.textContent.replace(/\s+/g, " ").trim()).filter((x) => !dash(x));
            if (!texts.length) return;
            const head = labels[i];
            const isNum = !NOT_NUM_HEAD.test(head) && texts.filter((x) => NUM_RE.test(x)).length / texts.length >= 0.8;
            const isDate = texts.filter((x) => DATE_RE.test(x)).length / texts.length >= 0.8;
            if (isNum) { th.classList.add("num"); cells.forEach((c) => c.classList.add("num")); }
            else if (isDate) { cells.forEach((c) => c.classList.add("date")); }
        });
        if (simple) {
            full.forEach((cells) => cells.forEach((c, i) => {
                if (labels[i] && c.getAttribute("data-label") !== labels[i]) c.setAttribute("data-label", labels[i]);
            }));
            if (ths.length >= 4) {
                t.classList.add("is-stack");
                const sortable = ths.filter((th) => th.hasAttribute("data-sort-field"));
                if (sortable.length >= 2 && !(t.previousElementSibling && t.previousElementSibling.classList.contains("stack-sort"))) {
                    const sel = document.createElement("select");
                    sel.className = "stack-sort";
                    sel.setAttribute("aria-label", "Trier la liste");
                    sel.innerHTML = '<option value="">Trier par…</option>' + sortable.map((th) =>
                        `<option value="${th.getAttribute("data-sort-field")}"></option>`).join("");
                    $$("option", sel).slice(1).forEach((o, i) => { o.textContent = labels[ths.indexOf(sortable[i])]; });
                    sel.addEventListener("change", () => {
                        const th = sortable.find((x) => x.getAttribute("data-sort-field") === sel.value);
                        if (th) th.click();
                        sel.value = "";
                    });
                    t.parentNode.insertBefore(sel, t);
                }
            }
        }
    }

    /* Menu « Actions » quand une ligne a 5 actions ou plus (les boutons d'origine, avec leurs handlers, sont simplement déplacés) */
    function enhanceActionCells() {
        $$(".actions-cell").forEach((cell) => {
            if (cell.dataset.menu) return;
            const btns = Array.from(cell.children).filter((x) => x.matches("button, a.btn"));
            if (btns.length < 5) return;
            cell.dataset.menu = "1";
            const wrap = document.createElement("div");
            wrap.className = "act-menu";
            const tg = document.createElement("button");
            tg.type = "button"; tg.className = "btn btn-sm btn-secondary act-menu-toggle";
            tg.setAttribute("aria-haspopup", "true"); tg.setAttribute("aria-expanded", "false");
            tg.textContent = "Actions ▾";
            const list = document.createElement("div");
            list.className = "act-menu-list"; list.setAttribute("role", "menu");
            btns.slice(2).forEach((b) => list.appendChild(b));
            wrap.appendChild(tg); wrap.appendChild(list);
            cell.appendChild(wrap);
        });
    }
    document.addEventListener("click", (e) => {
        const tg = e.target.closest ? e.target.closest(".act-menu-toggle") : null;
        $$(".act-menu.open").forEach((m) => { if (!tg || m !== tg.parentNode) { m.classList.remove("open"); $(".act-menu-toggle", m).setAttribute("aria-expanded", "false"); } });
        if (tg) {
            const open = tg.parentNode.classList.toggle("open");
            tg.setAttribute("aria-expanded", open ? "true" : "false");
        }
    });

    /* ---------------------------------------------------------------
       4. États vides : indication contextuelle
       --------------------------------------------------------------- */
    function filtersActive(scope) {
        return $$(".filters input:not([type=hidden]):not([type=checkbox]):not([type=radio]), .filters select", scope)
            .some((el) => controlChanged(el));
    }
    function controlChanged(el) {
        if (el.tagName === "SELECT") {
            const d = Array.from(el.options).findIndex((o) => o.defaultSelected);
            return el.selectedIndex !== (d >= 0 ? d : 0);
        }
        return el.value !== el.defaultValue;
    }
    function enhanceEmptyStates() {
        $$(".empty-state").forEach((el) => {
            const txt = el.firstChild && el.firstChild.nodeType === 3 ? el.firstChild.textContent.trim() : el.textContent.trim();
            if (txt.length < 12) { el.classList.add("es-compact"); return; }
            if (!/^Aucun/i.test(txt)) return;
            const sec = el.closest(".section") || document;
            const hint = filtersActive(sec)
                ? "Aucun résultat ne correspond à vos critères. Modifiez ou réinitialisez les filtres."
                : "Il n'y a pas encore de données à afficher ici.";
            if (el.getAttribute("data-hint") !== hint) el.setAttribute("data-hint", hint);
        });
    }

    /* ---------------------------------------------------------------
       5. Filtres : bouton « Réinitialiser » + panneau repliable (mobile)
       --------------------------------------------------------------- */
    const FIELD_SEL = "input:not([type=hidden]):not([type=checkbox]):not([type=radio]):not([type=button]):not([type=submit]), select";
    const APPLY_RE = /filtrer|appliquer|rechercher|actualiser|afficher|charger/i;
    const WRITE_RE = /enregistrer|sauvegarder|modifier|ajouter|cr[ée]er|supprimer|valider/i;

    function resetFilters(f) {
        $$(FIELD_SEL, f).forEach((el) => {
            if (el.tagName === "SELECT") {
                const d = Array.from(el.options).findIndex((o) => o.defaultSelected);
                el.selectedIndex = d >= 0 ? d : 0;
                el.dispatchEvent(new Event("change", { bubbles: true }));
            } else {
                el.value = el.defaultValue;
                el.dispatchEvent(new Event("input", { bubbles: true }));
                el.dispatchEvent(new Event("change", { bubbles: true }));
            }
        });
        const apply = $$("button", f).find((b) => APPLY_RE.test(b.textContent) && !b.classList.contains("filters-reset"));
        if (apply) setTimeout(() => apply.click(), 0);
        refreshFilterCounts();
    }
    function refreshFilterCounts() {
        $$(".filters-toggle").forEach((tg) => {
            const f = tg.nextElementSibling;
            if (!f || !f.classList.contains("filters")) return;
            const n = $$(FIELD_SEL, f).filter(controlChanged).length;
            tg.classList.toggle("has-active", n > 0);
            const c = $(".filters-count", tg);
            if (c) c.textContent = String(n);
        });
    }
    function enhanceFilters() {
        $$(".filters-toggle").forEach((tg) => {
            const nx = tg.nextElementSibling;
            if (!nx || !nx.classList.contains("filters")) tg.remove();
        });
        $$(".filters").forEach((f) => {
            if (f.dataset.polished) return;
            const fields = $$(FIELD_SEL, f);
            if (fields.length < 2) return;
            f.dataset.polished = "1";
            const writeForm = $$("button", f).some((b) => WRITE_RE.test(b.textContent));
            if (!writeForm) {
                const rb = document.createElement("button");
                rb.type = "button"; rb.className = "btn btn-sm btn-secondary filters-reset";
                rb.setAttribute("aria-label", "Réinitialiser les filtres");
                rb.textContent = "↺ Réinitialiser";
                rb.addEventListener("click", () => resetFilters(f));
                f.appendChild(rb);
            }
            if (fields.length >= 3 && !writeForm && f.parentNode) {
                const tg = document.createElement("button");
                tg.type = "button"; tg.className = "btn btn-secondary filters-toggle";
                tg.setAttribute("aria-expanded", "false");
                tg.innerHTML = '<span>☰ Filtres</span><span class="filters-count" aria-label="filtres actifs">0</span>';
                tg.addEventListener("click", () => {
                    const o = f.classList.toggle("is-open");
                    tg.classList.toggle("open", o);
                    tg.setAttribute("aria-expanded", o ? "true" : "false");
                });
                f.parentNode.insertBefore(tg, f);
                f.classList.add("has-toggle");
            }
        });
        refreshFilterCounts();
    }
    document.addEventListener("change", (e) => { if (e.target.closest && e.target.closest(".filters")) refreshFilterCounts(); });
    document.addEventListener("input", (e) => { if (e.target.closest && e.target.closest(".filters")) refreshFilterCounts(); });

    /* ---------------------------------------------------------------
       6. Chargement (skeleton) et erreur (« Réessayer »)
       --------------------------------------------------------------- */
    let skelTimer = null;
    function injectSkeletons(sec) {
        if (!sec) return;
        const bodies = [];
        $$("table.data-table", sec).forEach((t) => {
            const tb = $("tbody", t);
            if (!tb || tb.children.length) return;
            const cols = $$("thead tr:last-child th", t).length;
            if (!cols) return;
            let html = "";
            for (let r = 0; r < 5; r++) html += '<tr class="skel-row" aria-hidden="true">' + "<td><span></span></td>".repeat(cols) + "</tr>";
            tb.innerHTML = html;
            tb.setAttribute("aria-busy", "true");
            bodies.push(tb);
        });
        if (!bodies.length) return;
        failed = false;
        const t0 = Date.now();
        clearInterval(skelTimer);
        skelTimer = setInterval(() => {
            const elapsed = Date.now() - t0;
            if ((pending === 0 && elapsed > 600) || elapsed > 10000) {
                clearInterval(skelTimer);
                settleSkeletons(bodies, elapsed <= 10000 && failed);
            }
        }, 250);
    }
    function errorRowHtml(cols) {
        return `<tr class="error-row"><td colspan="${cols}" class="error-state" role="alert">` +
            '<span class="es-title">Impossible de charger les données.</span>' +
            '<span class="es-sub">Vérifiez votre connexion puis réessayez.</span>' +
            '<button type="button" class="btn btn-sm btn-secondary es-retry">Réessayer</button></td></tr>';
    }
    function settleSkeletons(bodies, showError) {
        bodies.forEach((tb) => {
            if (!tb.isConnected) return;
            $$(".skel-row", tb).forEach((r) => r.remove());
            tb.removeAttribute("aria-busy");
            const cols = $$("thead tr:last-child th", tb.closest("table")).length || 1;
            // Une requête a échoué (5xx / réseau) : l'application affiche alors une liste vide ; on
            // remplace ce faux « aucun résultat » par un état d'erreur explicite avec bouton Réessayer.
            const onlyEmpty = tb.children.length === 1 && tb.firstElementChild.querySelector("td.empty-state");
            if (showError && (tb.children.length === 0 || onlyEmpty)) tb.innerHTML = errorRowHtml(cols);
        });
    }
    document.addEventListener("click", (e) => {
        const b = e.target.closest ? e.target.closest(".es-retry") : null;
        if (!b) return;
        const sec = b.closest(".section");
        $$(".error-row", sec || document).forEach((r) => r.remove());
        if (sec && typeof window.showSection === "function") window.showSection(sec.id);
    });

    /* ---------------------------------------------------------------
       7. Accessibilité : dialogues, libellés, champs obligatoires, erreurs de champ
       --------------------------------------------------------------- */
    function enhanceA11y() {
        $$(".modal-content:not([role])").forEach((m) => {
            m.setAttribute("role", "dialog");
            m.setAttribute("aria-modal", "true");
            const h = $(".modal-header h3, h3", m);
            if (h) { if (!h.id) h.id = nextId("dlgTitle"); m.setAttribute("aria-labelledby", h.id); }
        });
        $$(".side-panel:not([role])").forEach((p) => {
            p.setAttribute("role", "dialog");
            const h = $("h3", p);
            if (h) { if (!h.id) h.id = nextId("spTitle"); p.setAttribute("aria-labelledby", h.id); }
        });
        $$("button:not([aria-label])").forEach((b) => {
            const txt = b.textContent.trim();
            const title = b.getAttribute("title");
            if (title && !/[\p{L}\p{N}]/u.test(txt)) b.setAttribute("aria-label", title);
        });
        $$(".form-group").forEach((fg) => {
            const label = $(":scope > label", fg);
            const ctrl = $("input:not([type=radio]):not([type=checkbox]), select, textarea", fg);
            if (!label || !ctrl) return;
            if (!label.htmlFor && !$("input,select,textarea", label)) {
                if (!ctrl.id) ctrl.id = nextId("fld");
                label.htmlFor = ctrl.id;
            }
            if (ctrl.required && !label.classList.contains("req")) label.classList.add("req");
        });
    }
    function fieldMessage(el) {
        const v = el.validity;
        if (v.valueMissing) return "Ce champ est obligatoire.";
        if (v.typeMismatch) return "Valeur invalide pour ce champ.";
        if (v.rangeUnderflow) return "Valeur minimale : " + el.min + ".";
        if (v.rangeOverflow) return "Valeur maximale : " + el.max + ".";
        if (v.patternMismatch) return "Format invalide.";
        if (v.stepMismatch) return "Valeur incorrecte.";
        return el.validationMessage || "Valeur invalide.";
    }
    function clearFieldError(el) {
        const fg = el.closest(".form-group");
        if (!fg) return;
        const err = $(".field-error", fg);
        if (err) err.remove();
        el.removeAttribute("aria-invalid");
        el.removeAttribute("aria-describedby");
    }
    let lastInvalidT = 0;
    document.addEventListener("invalid", (e) => {
        const el = e.target;
        if (!(el instanceof HTMLElement)) return;
        const fg = el.closest(".form-group");
        if (!fg) return;                       // hors gabarit : comportement natif conservé
        e.preventDefault();
        let err = $(".field-error", fg);
        if (!err) {
            err = document.createElement("span");
            err.className = "field-error"; err.setAttribute("role", "alert");
            err.id = nextId("err");
            fg.appendChild(err);
        }
        err.textContent = fieldMessage(el);
        el.setAttribute("aria-invalid", "true");
        el.setAttribute("aria-describedby", err.id);
        if (Date.now() - lastInvalidT > 300) { try { el.focus({ preventScroll: false }); } catch (_) { /* noop */ } }
        lastInvalidT = Date.now();
    }, true);
    ["input", "change"].forEach((evt) => document.addEventListener(evt, (e) => {
        const el = e.target;
        if (el && el.getAttribute && el.getAttribute("aria-invalid") === "true" && el.checkValidity()) clearFieldError(el);
        if (el && el.closest && el.closest(".modal")) el.closest(".modal").dataset.dirty = "1";
    }, true));

    /* Échap : ferme le panneau / la fenêtre au premier plan (confirmation si saisie en cours) */
    document.addEventListener("keydown", (e) => {
        if (e.key !== "Escape") return;
        const open = $(".act-menu.open");
        if (open) { open.classList.remove("open"); return; }
        const sp = $(".side-panel.active .side-panel-close");
        if (sp) { sp.click(); return; }
        const modals = $$(".modal.active");
        const top = modals[modals.length - 1];
        if (!top) return;
        if (top.dataset.dirty === "1" && !window.confirm("Fermer cette fenêtre ? Les informations saisies ne seront pas enregistrées.")) return;
        const close = $(".modal-close", top);
        if (close) close.click();
    });

    /* ---------------------------------------------------------------
       8. Orchestration (observateurs légers, idempotents)
       --------------------------------------------------------------- */
    function enhanceAll() {
        $$("table.data-table").forEach(enhanceTable);
        enhanceActionCells();
        enhanceEmptyStates();
        enhanceFilters();
        enhanceA11y();
        updateCrumbs();
        $$(".modal:not(.active)").forEach((m) => { if (m.dataset.dirty) delete m.dataset.dirty; });
    }
    let raf = 0;
    function schedule() {
        if (raf) return;
        raf = requestAnimationFrame(() => { raf = 0; try { enhanceAll(); } catch (err) { if (window.console) console.warn("ui-polish:", err); } });
    }
    function start() {
        ensureMainId();
        enhanceAll();
        new MutationObserver(schedule).observe(document.body, { childList: true, subtree: true });
        new MutationObserver((recs) => {
            for (const r of recs) {
                const t = r.target;
                if (t === document.body) { updateCrumbs(); continue; }
                if (t.classList && t.classList.contains("section")) {
                    updateCrumbs();
                    if (t.classList.contains("active")) injectSkeletons(t);
                } else if (t.classList && t.classList.contains("modal")) { schedule(); }
            }
        }).observe(document.body, { attributes: true, attributeFilter: ["class"], subtree: true });
    }
    if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", start);
    else start();
})();

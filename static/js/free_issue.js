// Bon de sortie gratuite — interface. Toutes les règles (stock, statuts, permissions) sont appliquées côté serveur ;
// ici : affichage, saisie, impression (montants affichés à 0,00 DH, aucun calcul).
(function () {
    "use strict";
    const $ = id => document.getElementById(id);
    const has = p => currentRole === "admin" || (currentPermissions || []).includes(p);
    let state = { page: 1, per: 25, total: 0 };
    let products = [], lines = [], editingId = null, requestId = null, busy = false, inited = false;

    const uid = () => (window.crypto && crypto.randomUUID) ? crypto.randomUUID() : String(Date.now()) + Math.random().toString(16).slice(2);

    function init() {
        if (inited) return; inited = true;
        $("btnFiNew").addEventListener("click", () => openForm(null));
        $("btnFiFilter").addEventListener("click", () => load(true));
        $("btnFiReset").addEventListener("click", () => { ["fiQ", "fiStart", "fiEnd", "fiStatus"].forEach(i => $(i).value = ""); load(true); });
        $("fiPrev").addEventListener("click", () => { if (state.page > 1) { state.page--; load(false); } });
        $("fiNext").addEventListener("click", () => { state.page++; load(false); });
        $("fiQ").addEventListener("keydown", e => { if (e.key === "Enter") load(true); });
        $("btnFiAddLine").addEventListener("click", addLine);
        $("btnFiSaveDraft").addEventListener("click", () => submit(false));
        $("btnFiValidate").addEventListener("click", () => submit(true));
        $("btnFiNew").style.display = has("free_issues") ? "" : "none";
        $("btnFiValidate").style.display = has("free_issues") ? "" : "none";
    }

    async function load(reset) {
        init();
        if (reset) state.page = 1;
        const p = new URLSearchParams({ page: state.page, per_page: state.per, q: $("fiQ").value.trim(), start: $("fiStart").value, end: $("fiEnd").value, status: $("fiStatus").value });
        const d = await apiGet("/api/free_issues?" + p.toString());
        if (!d || !d.success) { showToast((d && d.error) || "Erreur de chargement", "error"); return; }
        state.total = d.total;
        $("fiBody").innerHTML = d.vouchers.map(v => `<tr>
            <td>${escapeHtml(v.number)}</td><td>${formatDate(v.voucher_date)}</td><td>${escapeHtml(v.beneficiary_name)}</td>
            <td>${escapeHtml(v.beneficiary_type || "-")}</td><td class="n">${v.nb_lines}</td><td>${statusBadge(v.status)}</td>
            <td><button class="btn btn-sm btn-secondary" onclick="FREE_ISSUE.view(${v.id})">Ouvrir</button>
                ${v.status === "Brouillon" && has("free_issues") ? `<button class="btn btn-sm btn-secondary" onclick="FREE_ISSUE.edit(${v.id})">Modifier</button>` : ""}
                ${has("free_issues") ? `<button class="btn btn-sm btn-secondary" onclick="FREE_ISSUE.print(${v.id})">Imprimer</button>` : ""}</td></tr>`).join("")
            || `<tr><td colspan="7" class="empty-state">Aucun bon de sortie gratuite</td></tr>`;
        const pages = Math.max(1, Math.ceil(state.total / state.per));
        $("fiPageInfo").textContent = `Page ${state.page} / ${pages} — ${state.total} bon(s)`;
        $("fiPrev").disabled = state.page <= 1; $("fiNext").disabled = state.page >= pages;
    }

    async function loadProducts() {
        const d = await apiGet("/api/products?type=finished");
        products = (d && d.products) || [];
    }

    // ── Formulaire ──
    async function openForm(id) {
        init();
        await loadProducts();
        editingId = id; requestId = uid(); lines = [];
        $("fiFormTitle").textContent = id ? "Modifier le brouillon" : "Nouveau bon de sortie gratuite";
        $("fiName").value = ""; $("fiType").value = ""; $("fiReason").value = ""; $("fiComment").value = ""; $("fiDate").value = todayISO();
        if (id) {
            const d = await apiGet(`/api/free_issues/${id}`);
            if (!d || !d.success) { showToast((d && d.error) || "Erreur", "error"); return; }
            const v = d.voucher;
            $("fiName").value = v.beneficiary_name; $("fiType").value = v.beneficiary_type || ""; $("fiReason").value = v.reason || "";
            $("fiComment").value = v.comment || ""; $("fiDate").value = v.voucher_date;
            lines = v.items.map(i => ({ product_id: i.product_id, quantity: i.quantity }));
        }
        if (!lines.length) lines.push({ product_id: "", quantity: "" });
        renderLines(); setBusy(false); openModal("modalFreeIssue");
    }

    function renderLines() {
        $("fiLines").innerHTML = lines.map((l, i) => {
            const p = products.find(x => String(x.id) === String(l.product_id));
            const unit = p ? (p.unit || p.packaging || "-") : "-";
            const avail = p ? p.available_quantity : "-";
            return `<tr><td><select data-i="${i}" class="fi-prod" aria-label="Produit"><option value="">— Produit —</option>${products.map(x =>
                `<option value="${x.id}" ${String(x.id) === String(l.product_id) ? "selected" : ""}>${escapeHtml(x.product_code)} — ${escapeHtml(x.name)} ${escapeHtml(x.packaging || "")}</option>`).join("")}</select></td>
                <td>${escapeHtml(unit)}</td><td class="n">${escapeHtml(String(avail))}</td>
                <td><input type="number" min="0" step="any" data-i="${i}" class="fi-qty" value="${l.quantity}" aria-label="Quantité"></td>
                <td><button type="button" class="btn btn-sm btn-danger fi-del" data-i="${i}">Supprimer</button></td></tr>`;
        }).join("");
        $("fiLines").querySelectorAll(".fi-prod").forEach(e => e.addEventListener("change", ev => { lines[ev.target.dataset.i].product_id = ev.target.value; renderLines(); }));
        $("fiLines").querySelectorAll(".fi-qty").forEach(e => e.addEventListener("input", ev => { lines[ev.target.dataset.i].quantity = ev.target.value; }));
        $("fiLines").querySelectorAll(".fi-del").forEach(e => e.addEventListener("click", ev => { lines.splice(ev.target.dataset.i, 1); renderLines(); }));
    }
    function addLine() { lines.push({ product_id: "", quantity: "" }); renderLines(); }
    function setBusy(b) { busy = b; ["btnFiSaveDraft", "btnFiValidate"].forEach(i => { $(i).disabled = b; }); }

    async function submit(validate) {
        if (busy) return;
        const name = $("fiName").value.trim();
        if (!name) { showToast("Le nom du bénéficiaire est obligatoire", "error"); $("fiName").focus(); return; }
        const items = lines.filter(l => l.product_id || l.quantity !== "");
        if (!items.length || items.some(l => !l.product_id || !(parseFloat(l.quantity) > 0))) {
            showToast("Chaque ligne doit avoir un produit et une quantité supérieure à zéro", "error"); return;
        }
        if (validate && !confirm("Valider définitivement ? Le stock sera déduit une seule fois et le bon ne sera plus modifiable.")) return;
        setBusy(true);
        const payload = { beneficiary_name: name, beneficiary_type: $("fiType").value, reason: $("fiReason").value, comment: $("fiComment").value,
            date: $("fiDate").value, items: items.map(l => ({ product_id: l.product_id, quantity: l.quantity })), request_id: requestId };
        try {
            let d;
            if (editingId) {
                d = await apiPut(`/api/free_issues/${editingId}`, payload);
                if (d && d.success && validate) d = await apiPost(`/api/free_issues/${editingId}/validate`, {});
            } else {
                if (validate) payload.status = "Validé";
                d = await apiPost("/api/free_issues", payload);
            }
            if (!d || !d.success) { showToast((d && d.error) || "Erreur", "error"); return; }
            showToast(validate ? `Bon ${d.number || ""} validé — stock déduit` : "Brouillon enregistré");
            closeModal("modalFreeIssue"); load(false);
        } finally { setBusy(false); }
    }

    // ── Détail ──
    async function view(id) {
        const d = await apiGet(`/api/free_issues/${id}`);
        if (!d || !d.success) { showToast((d && d.error) || "Erreur", "error"); return; }
        const v = d.voucher;
        const act = [];
        if (v.status === "Brouillon" && has("free_issues")) act.push(`<button class="btn btn-primary" onclick="FREE_ISSUE.validate(${v.id})">Valider la sortie</button>`);
        if (v.status !== "Annulé" && (currentRole === "admin" || (currentRole === "administration" && has("free_issues")))) act.push(`<button class="btn btn-danger" onclick="FREE_ISSUE.cancel(${v.id})">Annuler le bon</button>`);
        if (has("free_issues")) act.push(`<button class="btn btn-secondary" onclick="FREE_ISSUE.print(${v.id})">Imprimer</button>`);
        $("fiDetail").innerHTML = `<h3>${escapeHtml(v.number)} ${statusBadge(v.status)}</h3>
            <p>Date : <b>${formatDate(v.voucher_date)}</b> — Bénéficiaire : <b>${escapeHtml(v.beneficiary_name)}</b> ${v.beneficiary_type ? `(${escapeHtml(v.beneficiary_type)})` : ""}</p>
            ${v.reason ? `<p>Motif : ${escapeHtml(v.reason)}</p>` : ""}${v.comment ? `<p>Commentaire : ${escapeHtml(v.comment)}</p>` : ""}
            ${v.status === "Annulé" ? `<p>Annulé par ${escapeHtml(v.cancelled_by || "")} — motif : ${escapeHtml(v.cancellation_reason || "")}</p>` : ""}
            <table class="data-table"><thead><tr><th>Référence</th><th>Produit</th><th>Unité</th><th class="n">Quantité</th></tr></thead><tbody>
            ${v.items.map(i => `<tr><td>${escapeHtml(i.product_code)}</td><td>${escapeHtml(i.product_name)}</td><td>${escapeHtml(i.unit || "-")}</td><td class="n">${pQty(i.quantity)}</td></tr>`).join("")}</tbody></table>
            <h4>Historique</h4><ul>${v.events.map(e => `<li>${escapeHtml(String(e.created_at))} — ${escapeHtml(e.action)} — ${escapeHtml(e.username || "")} ${e.details ? "— " + escapeHtml(e.details) : ""}</li>`).join("")}</ul>
            <div class="modal-actions" style="display:flex;gap:8px;flex-wrap:wrap">${act.join("")}<button class="btn btn-secondary" onclick="closeModal('modalFreeIssueView')">Fermer</button></div>`;
        openModal("modalFreeIssueView");
    }

    async function validate(id) {
        if (!confirm("Valider définitivement ? Le stock sera déduit une seule fois.")) return;
        const d = await apiPost(`/api/free_issues/${id}/validate`, {});
        if (!d || !d.success) { showToast((d && d.error) || "Erreur", "error"); return; }
        showToast("Sortie validée — stock déduit"); closeModal("modalFreeIssueView"); load(false);
    }
    async function cancel(id) {
        const reason = prompt("Motif de l'annulation (obligatoire) :");
        if (reason === null) return;
        if (!reason.trim()) { showToast("Le motif de l'annulation est obligatoire", "error"); return; }
        const d = await apiPost(`/api/free_issues/${id}/cancel`, { reason });
        if (!d || !d.success) { showToast((d && d.error) || "Erreur", "error"); return; }
        showToast("Bon annulé" + (d.restored_lines ? " — stock restitué" : "")); closeModal("modalFreeIssueView"); load(false);
    }

    // ── Impression A4 : montants à 0,00 DH, document distinct d'une facture ──
    async function print(id) {
        const d = await apiPost(`/api/free_issues/${id}/print`, {});
        if (!d || !d.success) { showToast((d && d.error) || "Erreur", "error"); return; }
        const v = d.voucher, z = pDH(0);
        const html = `<div class="free-issue-doc">${COMPANY_HEADER}
            ${pDocBar("V.C.F — BON DE SORTIE GRATUITE", v.number)}
            ${v.status === "Annulé" ? `<p style="text-align:center;font-weight:700;color:#b00">BON ANNULÉ</p>` : v.status === "Brouillon" ? `<p style="text-align:center;font-weight:700">BROUILLON — sortie de stock non validée</p>` : ""}
            <div class="print-info">${pBox("Bénéficiaire", [["Nom", v.beneficiary_name], ["Type", v.beneficiary_type]])}
            ${pBox("Informations", [["Date", formatDate(v.voucher_date)], ["Motif", v.reason]])}</div>
            <table class="print-table"><thead><tr><th>Référence</th><th>Désignation</th><th>Unité</th><th class="n">Quantité</th><th class="n">Prix unitaire</th></tr></thead><tbody>
            ${v.items.map(i => `<tr><td>${escapeHtml(i.product_code)}</td><td>${escapeHtml(i.product_name)}</td><td>${escapeHtml(i.unit || "-")}</td><td class="n">${pQty(i.quantity)}</td><td class="n">${z}</td></tr>`).join("")}</tbody></table>
            <div class="print-totals"><table><tr><td>Total HT</td><td>${z}</td></tr><tr><td>TVA</td><td>${z}</td></tr><tr class="total-row"><td>Total TTC / Net à payer</td><td>${z}</td></tr></table></div>
            <div class="print-cond"><p>Sortie gratuite — aucun paiement demandé. Ce document n'est pas une facture.</p></div>
            ${v.comment ? pNotes(v.comment) : ""}
            <div class="free-issue-sigs">${pSigs("Signature du bénéficiaire", "Signature du responsable")}</div></div>`;
        openPrintWindow(`Bon de sortie gratuite ${v.number}`, html);
    }

    window.FREE_ISSUE = { open: () => load(true), view, edit: openForm, validate, cancel, print };
})();

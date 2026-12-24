// Fiche de réception MP (Phase 13) — bouton « Fiche de réception MP » du module Bon de commande — Achats.
// Lecture seule sur les achats et le stock : la fenêtre prévisualise les lignes admissibles non encore
// reprises sur une fiche, génère une fiche (instantané figé) et permet de consulter / réimprimer les fiches.
(function () {
    "use strict";
    let idemKey = null;      // une clé par ouverture de la fenêtre : clics répétés = une seule fiche
    let busy = false;

    function newKey() {
        return (window.crypto && crypto.randomUUID) ? crypto.randomUUID() : String(Date.now()) + Math.random().toString(16).slice(2);
    }

    function modalEl() {
        let m = document.getElementById("modalReceptionSheet");
        if (!m) {
            m = document.createElement("div");
            m.id = "modalReceptionSheet";
            m.className = "modal";
            m.innerHTML = `<div class="modal-content modal-large">
                <div class="modal-header"><h3>Fiche de réception MP</h3>
                    <button class="modal-close" aria-label="Fermer" id="receptionClose">&times;</button></div>
                <div style="padding:16px 20px;" id="receptionBody"></div></div>`;
            m.addEventListener("click", e => { if (e.target === m) closeIt(); });
            document.body.appendChild(m);
            m.querySelector("#receptionClose").addEventListener("click", closeIt);
        }
        return m;
    }
    function closeIt() { const m = document.getElementById("modalReceptionSheet"); if (m) m.classList.remove("active"); }

    async function refresh() {
        const body = document.getElementById("receptionBody");
        body.innerHTML = "<p>Chargement…</p>";
        const [pend, list] = await Promise.all([apiGet("/api/reception_sheets/pending"), apiGet("/api/reception_sheets")]);
        if (!pend || !pend.success) { body.innerHTML = `<p style="color:#c0392b;">${escapeHtml((pend && pend.error) || "Erreur de chargement")}</p>`; return; }
        const lines = pend.lines || [];
        const sheets = (list && list.sheets) || [];

        let html = `<h4 style="margin:0 0 6px;">Lignes d'achat à reprendre (${lines.length})</h4>
            <p style="margin:0 0 10px;color:#555;font-size:13px;">Matières premières naturelles et produits chimiques des bons de commande
            (hors annulés), non encore présents sur une fiche. Chaque achat reste sur sa propre ligne.</p>`;
        if (!lines.length) {
            html += `<p style="padding:10px;background:#f4f4f4;border-radius:4px;">Aucune nouvelle ligne admissible : aucune matière première naturelle ni aucun produit chimique
                n'est en attente d'une fiche de réception.</p>`;
        } else {
            html += `<div style="max-height:260px;overflow:auto;"><table class="data-table"><thead><tr>
                <th>Date</th><th>N° Lot</th><th>Désignation MP</th><th>Quantité</th><th>Fournisseur</th><th>BC</th></tr></thead><tbody>`
                + lines.map(l => `<tr><td>${escapeHtml(l.date_label)}</td><td>${escapeHtml(l.product_code)}</td><td>${escapeHtml(l.product_name)}</td>
                    <td>${escapeHtml(l.quantity_label)}</td><td>${escapeHtml(l.supplier_name)}</td><td>${escapeHtml(l.po_number)}</td></tr>`).join("")
                + `</tbody></table></div>`;
        }
        html += `<div style="margin:12px 0 18px;"><button class="btn btn-primary" id="receptionGenerate" ${lines.length ? "" : "disabled"}>Générer la fiche</button></div>
            <h4 style="margin:0 0 6px;">Fiches générées</h4>`;
        if (!sheets.length) {
            html += `<p style="color:#555;">Aucune fiche générée pour le moment.</p>`;
        } else {
            html += `<table class="data-table"><thead><tr><th>N°</th><th>Date</th><th>Lignes</th><th>Pages</th><th>Créée par</th><th>Actions</th></tr></thead><tbody>`
                + sheets.map(s => `<tr><td>${escapeHtml(s.number)}</td><td>${escapeHtml((s.doc_date || "").split("-").reverse().join("/"))}</td>
                    <td>${s.line_count}</td><td>${s.pages}</td><td>${escapeHtml(s.created_by || "")}</td>
                    <td><button class="btn btn-secondary" data-rs-view="${s.id}">Consulter</button>
                        <button class="btn btn-primary" data-rs-print="${s.id}">Imprimer</button></td></tr>`).join("")
                + `</tbody></table>`;
        }
        body.innerHTML = html;

        const gen = body.querySelector("#receptionGenerate");
        if (gen) gen.addEventListener("click", generate);
        body.querySelectorAll("[data-rs-view]").forEach(b => b.addEventListener("click", () => window.open(`/achats/fiche_reception/${b.dataset.rsView}`, "_blank")));
        body.querySelectorAll("[data-rs-print]").forEach(b => b.addEventListener("click", () => window.open(`/achats/fiche_reception/${b.dataset.rsPrint}?mode=print`, "_blank")));
    }

    async function generate() {
        if (busy) return;
        busy = true;
        const btn = document.getElementById("receptionGenerate");
        if (btn) btn.disabled = true;
        try {
            const r = await apiPost("/api/reception_sheets", { idempotency_key: idemKey });
            if (r && r.success) {
                showToast(`Fiche ${r.number} générée (${r.lines} ligne(s))`);
                idemKey = newKey();
                window.open(`/achats/fiche_reception/${r.id}`, "_blank");
            } else {
                showToast((r && r.error) || "Génération impossible", "error");
            }
        } finally {
            busy = false;
            await refresh();
        }
    }

    function open() {
        idemKey = newKey();
        modalEl().classList.add("active");
        refresh();
    }

    document.addEventListener("DOMContentLoaded", () => {
        const b = document.getElementById("btnReceptionSheet");
        if (b) b.addEventListener("click", open);
    });
    window.openReceptionSheetModal = open;
})();

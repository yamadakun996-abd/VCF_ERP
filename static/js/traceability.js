/* Fiche de traçabilité — liée à UNE production (Phase 7). Interface légère : informations, champs manuels, lots MP,
   aperçu / impression / PDF. Les données automatiques viennent exclusivement du backend (production réelle). */
(function () {
    "use strict";
    const esc = (v) => escapeHtml(v == null ? "" : String(v));
    const T = { oid: null, data: null, families: [] };

    async function openTraceSheet(orderId) {
        T.oid = orderId;
        const [sheet, fam] = await Promise.all([apiGet(`/api/production_orders/${orderId}/trace_sheet`), apiGet("/api/traceability/families")]);
        if (!sheet || !sheet.success) { showToast((sheet && sheet.error) || "Fiche indisponible", "error"); return; }
        T.data = sheet; T.families = (fam && fam.families) || [];
        let modal = document.getElementById("traceModal");
        if (!modal) {
            modal = document.createElement("div");
            modal.id = "traceModal"; modal.className = "modal active";
            document.body.appendChild(modal);
        }
        render(modal);
    }

    function famLabel(f) {
        const c = String(f.code || ""), d = String(f.designation || "");
        return d && d.trim().toLowerCase() !== c.trim().toLowerCase() ? `${c} — ${d}` : c;
    }
    function qtyUnit(q, u) { return `${formatMoney(q)} ${u || ""}`.trim(); }

    function render(modal) {
        const d = T.data, s = d.sheet, p = s.production, locked = !d.can_edit;
        const famOpts = [`<option value="">— Choisir la famille —</option>`].concat(T.families.map(f =>
            `<option value="${f.id}" ${s.family && s.family.id === f.id ? "selected" : ""}>${esc(famLabel(f))}</option>`)).join("");
        // Marque commerciale : liste fermée ; une ancienne marque hors liste reste affichée (donnée historique non altérée)
        const brands = d.brands || [];
        const legacyBrand = s.brand && !brands.includes(s.brand) ? s.brand : "";
        const brandOpts = [`<option value="">— Choisir la marque —</option>`]
            .concat(legacyBrand ? [`<option value="${esc(legacyBrand)}" selected>${esc(legacyBrand)} (ancienne marque)</option>`] : [])
            .concat(brands.map(b => `<option value="${esc(b)}" ${s.brand === b ? "selected" : ""}>${esc(b)}</option>`)).join("");
        const designation = s.designation != null ? s.designation : (s.family ? s.family.designation : "");
        const issues = d.issues || [];
        const mpRows = s.mps.map(m => {
            // Fiches actuelles : référence automatique de la matière première. Fiches validées anciennes : lots figés, lecture seule.
            const refCell = m.ref != null ? `<b>${esc(m.ref || "—")}</b>`
                : (m.no_lot ? esc(m.note || "Sans lot") : (m.lots.map(l => esc(l.lot_number)).join("<br>") || "—"));
            return `<tr data-pid="${m.product_id}">
                <td><b>${esc(m.name)}</b></td>
                <td>${esc(qtyUnit(m.quantity, m.unit))}</td>
                <td>${refCell}</td>
                <td>${stateBadge(m.ref != null ? "ref" : m.state)}</td></tr>`;
        }).join("") || `<tr><td colspan="4" class="empty-state">Aucune matière première consommée enregistrée</td></tr>`;
        const stepRows = s.steps.map(st => stepLine(st, locked)).join("");
        modal.innerHTML = `
        <div class="modal-content" style="max-width:980px;max-height:92vh;overflow:auto;">
          <div class="modal-header"><h3>Fiche de traçabilité — ${esc(p.number)}</h3><button class="modal-close" aria-label="Fermer" onclick="document.getElementById('traceModal').remove()">&times;</button></div>
          <style>.tr-muted{color:#777;font-size:11px}.tr-grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(200px,1fr));gap:8px 16px;background:#f6f8f6;padding:10px;border-radius:6px;font-size:13px}
          .tr-lots .tr-lot{display:flex;gap:6px;margin-bottom:4px}.tr-lots input{padding:4px 6px;border:1px solid #ccc;border-radius:4px;font-size:13px}.tr-nolot{display:block;font-size:12px;margin-top:4px}
          .tr-note{margin-top:4px;width:100%;padding:4px 6px;border:1px solid #ccc;border-radius:4px;font-size:12px}.tr-issues{background:#fdecea;border:1px solid #f5c2c0;color:#842029;border-radius:6px;padding:8px 12px;font-size:13px;margin:10px 0}
          .tr-ok{background:#e8f5ec;border:1px solid #b7dfc3;color:#14532d;border-radius:6px;padding:8px 12px;font-size:13px;margin:10px 0}.tr-h{font-size:14px;margin:14px 0 6px}
          .tr-badge{padding:2px 8px;border-radius:10px;font-size:11px;font-weight:700}.tr-b-ok{background:#d1e7dd;color:#0f5132}.tr-b-miss{background:#f8d7da;color:#842029}.tr-b-nl{background:#e2e3e5;color:#41464b}</style>
          ${d.validated ? `<div class="tr-ok">🔒 Fiche <b>validée</b> le ${esc((s.validated_at || "").slice(0, 16))} par ${esc(s.validated_by)} — historique figé (aucune modification possible).</div>` : ""}
          ${!d.available ? `<div class="tr-issues">Production « ${esc(d.production_status)} » : la fiche n'est disponible que pour une production terminée.</div>` : ""}
          <div class="tr-grid">
            <div><b>Produit</b><br>${esc(s.product.name)}</div><div><b>Référence</b><br>${esc(s.product.code)}</div>
            <div><b>Recette</b><br>${esc(p.recipe_name || "—")}${p.recipe_version ? ` (v${esc(p.recipe_version)})` : ""}</div>
            <div><b>Quantité</b><br>${s.outputs.map(o => `${esc(o.name)} : ${formatMoney(o.quantity)}`).join("<br>")}</div><div><b>Date</b><br>${formatDate(p.date)}</div>
          </div>
          <h4 class="tr-h">Description générale</h4>
          <div class="tr-grid" style="background:#fff;border:1px solid #e3e3e3">
            <div class="form-group"><label>Famille de fiche (titre : <b>${s.family ? esc(s.family.code) : "?"}</b>)</label>
              <select id="trFamily" ${locked && d.validated ? "disabled" : ""} onchange="traceSetFamily(this.value)">${famOpts}</select>
              <a href="#" onclick="event.preventDefault();traceNewFamily()" style="font-size:12px">+ Nouvelle famille</a></div>
            <div class="form-group"><label>Désignation du produit (famille)</label><input type="text" id="trDesignation" value="${esc(designation)}" disabled title="Nom exact de la recette utilisée (automatique)"></div>
            <div class="form-group"><label>Marque commerciale <span style="color:#b00020">*</span></label><select id="trBrand" ${locked ? "disabled" : ""}>${brandOpts}</select></div>
            <div class="form-group"><label>Date de péremption <span style="color:#b00020">*</span></label><input type="text" id="trExpiry" placeholder="MM-AAAA" value="${esc(s.expiry)}" ${locked ? "disabled" : ""}></div>
            <div class="form-group"><label>Date de fabrication (auto)</label><input type="text" value="${esc(p.date_ddmmyy)}" disabled></div>
          </div>
          <h4 class="tr-h">Matières premières employées (consommation réelle de cette production)</h4>
          <table class="data-table"><thead><tr><th>Matière première</th><th>Quantité utilisée</th><th>N° lot réellement consommé</th><th>Statut</th></tr></thead><tbody id="trMpBody">${mpRows}</tbody></table>
          ${(s.special || []).length ? `<h4 class="tr-h">Composants spéciaux (disponibilité illimitée — hors stock)</h4>
          <table class="data-table"><thead><tr><th>Composant</th><th>Quantité</th><th>Unité</th><th>Degré</th></tr></thead><tbody id="trSpecialBody">${s.special.map(c => `<tr><td><b>${esc(c.name)}</b></td><td>${esc(formatMoney(c.quantity))}${c.batches > 1 ? ` <span class="tr-muted">(${esc(c.quantity_per_batch)} / fournée × ${esc(c.batches)})</span>` : ""}</td><td>${esc(c.unit)}</td><td>${c.code === "vinaigre" && c.degree ? esc(c.degree) : "—"}</td></tr>`).join("")}</tbody></table>` : ""}
          <h4 class="tr-h">Étapes de fabrication (page 2)</h4>
          <table class="data-table"><thead><tr><th>Étape de fabrication</th><th>Durée d'opération</th><th>Responsable</th><th></th></tr></thead><tbody id="trSteps">${stepRows}</tbody></table>
          ${locked ? "" : `<button type="button" class="btn btn-sm btn-secondary" onclick="traceAddStep()">+ étape</button>`}
          ${issues.length ? `<div class="tr-issues"><b>À régler avant impression :</b><ul style="margin:4px 0 0 18px">${issues.map(i => `<li>${esc(i.message)}</li>`).join("")}</ul></div>` : (d.available ? `<div class="tr-ok">✔ Fiche complète.</div>` : "")}
          <div class="modal-footer" style="flex-wrap:wrap;gap:6px">
            ${d.can_edit ? `<button class="btn btn-secondary" onclick="traceSave()">💾 Enregistrer les champs manuels</button>` : ""}
            <button class="btn btn-info" onclick="tracePreview()" ${d.available ? "" : "disabled"}>👁 Aperçu</button>
            <button class="btn btn-primary" onclick="tracePrint()" ${d.available && !(issues.some(i => i.code === "cancelled")) ? "" : "disabled"}>🖨 ${d.validated ? "Imprimer la fiche de traçabilité" : "Valider et imprimer"}</button>
            <button class="btn btn-primary" onclick="tracePrint()" ${d.available && !(issues.some(i => i.code === "cancelled")) ? "" : "disabled"}>⬇ Télécharger / Exporter PDF</button>
          </div>
        </div>`;
    }

    function stateBadge(st) {
        if (st === "ref") return `<span class="tr-badge tr-b-ok">Réf. automatique</span>`;
        if (st === "ok") return `<span class="tr-badge tr-b-ok">Lot renseigné</span>`;
        if (st === "no_lot") return `<span class="tr-badge tr-b-nl">Sans lot</span>`;
        return `<span class="tr-badge tr-b-miss">${st === "missing" ? "Lot manquant" : "À corriger"}</span>`;
    }
    function stepLine(st, locked) {
        return `<tr><td><input type="text" class="tr-st-label" value="${esc(st.label)}" ${locked ? "disabled" : ""} style="width:100%"></td>
            <td><input type="text" class="tr-st-dur" value="${esc(st.duration)}" ${locked ? "disabled" : ""} style="width:100%"></td>
            <td><input type="text" class="tr-st-resp" value="${esc(st.responsible)}" ${locked ? "disabled" : ""} style="width:100%"></td>
            <td>${locked ? "" : `<button type="button" class="btn btn-sm btn-danger" onclick="this.closest('tr').remove()">×</button>`}</td></tr>`;
    }
    window.traceAddStep = function () {
        document.getElementById("trSteps").insertAdjacentHTML("beforeend", stepLine({ label: "", duration: "", responsible: "" }, false));
    };
    function collect() {
        const steps = [...document.querySelectorAll("#trSteps tr")].map(tr => ({
            label: tr.querySelector(".tr-st-label").value, duration: tr.querySelector(".tr-st-dur").value, responsible: tr.querySelector(".tr-st-resp").value }));
        return { brand: document.getElementById("trBrand").value, expiry: document.getElementById("trExpiry").value, steps };
    }

    window.traceSave = async function (silent) {
        const r = await apiPut(`/api/production_orders/${T.oid}/trace_sheet`, collect());
        if (!r || !r.success) { showToast((r && r.error) || "Erreur d'enregistrement", "error"); return false; }
        T.data = r; render(document.getElementById("traceModal"));
        if (!silent) showToast("Fiche enregistrée");
        return true;
    };
    window.traceSetFamily = async function (fid) {
        if (!T.data.sheet.product.id) return;
        const r = await apiPut(`/api/traceability/products/${T.data.sheet.product.id}/family`, { family_id: fid ? parseInt(fid, 10) : null });
        if (!r || !r.success) { showToast((r && r.error) || "Erreur", "error"); return; }
        if (T.data.can_edit) { await window.traceSave(true); } else { openTraceSheet(T.oid); }
    };
    window.traceNewFamily = async function () {
        const code = (prompt("Titre de la famille (ex. KETCHUP, MAYONNAISE) :") || "").trim(); if (!code) return;
        const designation = (prompt("Désignation affichée dans la fiche (ex. Sauce Ketchup) :") || "").trim(); if (!designation) return;
        const r = await apiPost("/api/traceability/families", { code, designation });
        if (!r || !r.success) { showToast((r && r.error) || "Erreur", "error"); return; }
        const fams = await apiGet("/api/traceability/families"); T.families = fams.families;
        await apiPut(`/api/traceability/products/${T.data.sheet.product.id}/family`, { family_id: r.id });
        if (T.data.can_edit) await window.traceSave(true); else openTraceSheet(T.oid);
    };
    window.tracePreview = function () { window.open(`/production/${T.oid}/fiche_tracabilite`, "_blank"); };
    window.tracePrint = async function () {
        if (!T.data.validated) {
            if (T.data.can_edit && !(await window.traceSave(true))) return;
            if ((T.data.issues || []).length) { showToast("Fiche incomplète : complétez les points signalés", "error"); return; }
            if (!confirm("Valider la fiche ? Elle sera figée (aucune modification possible ensuite) puis imprimée.")) return;
            const v = await apiPost(`/api/production_orders/${T.oid}/trace_sheet/validate`);
            if (!v || !v.success) { showToast((v && v.error) || "Validation impossible", "error"); return; }
            T.data = v; render(document.getElementById("traceModal"));
        }
        window.open(`/production/${T.oid}/fiche_tracabilite?mode=print`, "_blank");
    };
    window.openTraceSheet = openTraceSheet;
})();

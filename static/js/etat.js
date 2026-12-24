// Rapport ETAT mensuel — interface. Lecture seule : tout est calculé côté serveur (/api/etat/report) ; l'affichage,
// l'impression et l'export Excel utilisent la MÊME grille (report.grid), donc ils montrent exactement les mêmes valeurs.
(function () {
    "use strict";
    const MONTHS = ["Janvier", "Février", "Mars", "Avril", "Mai", "Juin", "Juillet", "Août", "Septembre", "Octobre", "Novembre", "Décembre"];
    // Palette du modèle Excel (couleurs du thème Office « éclaircies »), une par famille.
    const FAM_COLORS = {
        vinaigre: "#D9D9D9", ketchup: "#C4BD97", mayonnaise: "#C6D9F1", algerienne: "#F2DCDB",
        biggy_burger: "#E4DFEC", biggy_tasty: "#FDE9D9", barbecue: "#FDE9D9", andalous: "#FDE9D9",
    };
    const TITLE_BG = "#FDE9D9", YELLOW = "#FFFF00";
    let report = null;
    let inited = false;

    const $ = id => document.getElementById(id);
    const esc = t => String(t == null ? "" : t).replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;").replace(/"/g, "&quot;");
    const nf2 = new Intl.NumberFormat("fr-FR", { minimumFractionDigits: 2, maximumFractionDigits: 2 });
    const nfq = new Intl.NumberFormat("fr-FR", { maximumFractionDigits: 3 });
    const money = v => nf2.format(Number(v || 0));

    function init() {
        if (inited) return;
        inited = true;
        const now = new Date();
        $("etatMonth").innerHTML = MONTHS.map((m, i) => `<option value="${i + 1}">${m}</option>`).join("");
        $("etatMonth").value = String(now.getMonth() + 1);
        let years = "";
        for (let y = now.getFullYear() + 1; y >= now.getFullYear() - 6; y--) years += `<option value="${y}">${y}</option>`;
        $("etatYear").innerHTML = years;
        $("etatYear").value = String(now.getFullYear());
        $("btnEtatGenerate").addEventListener("click", generate);
        $("btnEtatExport").addEventListener("click", exportXlsx);
        $("btnEtatPrint").addEventListener("click", printEtat);
    }

    async function generate() {
        const y = $("etatYear").value, m = $("etatMonth").value, d = $("etatDraft").checked ? 1 : 0;
        const btn = $("btnEtatGenerate");
        btn.disabled = true;
        try {
            const data = await apiGet(`/api/etat/report?year=${encodeURIComponent(y)}&month=${encodeURIComponent(m)}&include_draft=${d}`);
            if (!data || !data.success) { showToast((data && data.error) || "Erreur de génération", "error"); return; }
            report = data;
            render();
        } finally { btn.disabled = false; }
    }

    // ───────────── affichage écran ─────────────
    function kpis() {
        const t = report.totals, ret = report.returns_info;
        const cards = [
            ["Factures retenues", t.invoice_count, ""],
            ["Total facturé TTC", money(t.total_ttc) + " DH", ""],
            ["Total encaissé (BL liés)", money(t.total_paid) + " DH", ""],
            ["Produits à vérifier", t.to_verify_count, t.to_verify_count ? "danger" : ""],
            ["Factures exclues", t.excluded_invoice_count, ""],
        ];
        if (ret && ret.note_count) cards.push(["Bons de retour validés (info)", ret.note_count, ""]);
        $("etatKpis").innerHTML = cards.map(c => `<div class="stat-card ${c[2]}"><div class="stat-value">${c[1]}</div><div class="stat-label">${c[0]}</div></div>`).join("");
    }

    function payBadge(s) {
        const cls = { "Payé": "badge-validated", "Partiel": "badge-partial", "Impayé": "badge-cancelled", "En retard": "badge-late" }[s] || "badge-draft";
        return `<span class="badge ${cls}">${esc(s)}</span>`;
    }

    function cellHtml(col, v, isTotal) {
        if (col.kind === "extra" && v === "") return "";
        let cls = "c-" + col.kind + (col.fam_start ? " fam-start" : "");
        let txt;
        if (col.kind === "qty") txt = v === "" ? "" : nfq.format(v);
        else if (col.kind === "ttc") txt = v === "" ? "" : money(v);
        else txt = esc(v);
        return `<td class="${cls}">${txt}</td>`;
    }

    function renderGrid() {
        const g = report.grid, cols = g.cols;
        const H = g.header_rows;
        // en-tête : ligne des familles (fusions) + ligne des libellés ; titre/mois sont dans le bandeau
        const famSpan = {};
        g.merges.filter(m => m.s.r === 2).forEach(m => { famSpan[m.s.c] = m.e.c - m.s.c + 1; });
        let famRow = "", c = 0;
        while (c < cols.length) {
            if (famSpan[c]) {
                const key = cols[c].family;
                famRow += `<th colspan="${famSpan[c]}" class="etat-fam fam-start" style="background:${FAM_COLORS[key] || "#eee"}">${esc(g.rows[2][c])}</th>`;
                c += famSpan[c];
            } else { famRow += `<th class="etat-fam-blank"></th>`; c++; }
        }
        const labelRow = g.rows[H - 1].map((v, i) => {
            const col = cols[i];
            const bg = col.kind === "qty" ? ` style="background:${FAM_COLORS[col.family] || "#eee"}"` : "";
            return `<th class="etat-lbl c-${col.kind}${col.fam_start ? " fam-start" : ""}"${bg}>${esc(v)}</th>`;
        }).join("");
        let body = "";
        for (let r = H; r < g.rows.length - 1; r++) {
            const row = g.rows[r], inv = report.rows[r - H];
            body += `<tr class="${inv.flags.length ? "has-flag" : ""}">` + row.map((v, i) => {
                const col = cols[i];
                if (col.kind === "extra" && i === cols.length - 3) return `<td class="c-extra">${payBadge(v)}</td>`;
                if (col.kind === "extra" && i === cols.length - 2) return `<td class="c-extra c-ttc">${v === "" ? "" : money(v)}</td>`;
                if (col.kind === "extra") return `<td class="c-extra c-flags">${v ? "⚠ " + esc(v) : ""}</td>`;
                return cellHtml(col, v);
            }).join("") + "</tr>";
        }
        const tot = g.rows[g.rows.length - 1];
        body += `<tr class="etat-total">` + tot.map((v, i) => {
            const col = cols[i];
            if (col.kind === "extra" && i === cols.length - 2) return `<td class="c-ttc">${money(v)}</td>`;
            return cellHtml(col, v, true) || `<td></td>`;
        }).join("") + "</tr>";
        return `<thead><tr class="etat-r1">${famRow}</tr><tr class="etat-r2">${labelRow}</tr></thead><tbody>${body}</tbody>`;
    }

    function verifyPanel() {
        const box = $("etatVerify");
        const list = report.to_verify || [];
        if (!list.length) { box.style.display = "none"; box.innerHTML = ""; return; }
        const famOpts = `<option value="">Famille…</option>` + report.families.map(f => `<option value="${f.key}">${esc(f.label)}</option>`).join("");
        box.style.display = "";
        box.innerHTML = `<div class="etat-verify-head"><strong>⚠ Produits à vérifier (${list.length})</strong>
            <span>Ces lignes sont <b>exclues</b> de toutes les quantités tant qu'aucune famille/format n'est validé. La correspondance validée est mémorisée sans modifier les factures ni les produits.</span></div>
            <div class="etat-scroll"><table class="data-table"><thead><tr><th>Facture</th><th>Produit</th><th>Code</th><th>Conditionnement</th><th>Qté</th><th>Famille proposée</th><th>Motif</th><th>Valider</th></tr></thead><tbody>${
            list.map((r, i) => `<tr><td>${esc(r.invoice_number)}</td><td>${esc(r.product_name)}</td><td>${esc(r.product_code)}</td><td>${esc(r.packaging)}</td><td>${esc(r.quantity)}</td><td>${esc(r.proposed_family_label || "—")}</td><td>${esc(r.reason)}</td>
              <td style="white-space:nowrap;"><select data-fam="${i}">${famOpts}</select> <select data-fmt="${i}"><option value="">Format (auto)</option></select> <button class="btn btn-sm" data-ok="${i}">Valider</button></td></tr>`).join("")
            }</tbody></table></div>`;
        box.querySelectorAll("select[data-fam]").forEach(sel => sel.addEventListener("change", () => {
            const fam = report.families.find(f => f.key === sel.value);
            const fmtSel = box.querySelector(`select[data-fmt="${sel.dataset.fam}"]`);
            fmtSel.innerHTML = `<option value="">Format (auto)</option>` + (fam ? fam.formats.map(f => `<option value="${esc(f)}">${esc(f)}</option>`).join("") : "");
        }));
        box.querySelectorAll("button[data-ok]").forEach(btn => btn.addEventListener("click", async () => {
            const i = btn.dataset.ok, r = list[i];
            const family = box.querySelector(`select[data-fam="${i}"]`).value;
            const packaging = box.querySelector(`select[data-fmt="${i}"]`).value;
            if (!family) { showToast("Choisissez une famille", "error"); return; }
            const res = await apiPost("/api/etat/mapping", { product_id: r.product_id, family, packaging });
            if (res && res.success) { showToast("Correspondance enregistrée — rapport recalculé"); generate(); }
            else showToast((res && res.error) || "Erreur", "error");
        }));
    }

    function render() {
        kpis();
        const has = report.rows.length > 0;
        $("etatEmpty").style.display = has ? "none" : "";
        $("etatEmpty").textContent = "Aucune facture retenue pour " + report.month_label + " " + report.year + ".";
        $("etatSheet").style.display = has ? "" : "none";
        $("etatMonthLabel").textContent = report.grid.rows[1][0];
        $("etatTable").innerHTML = has ? renderGrid() : "";
        const extra = [];
        if (report.excluded_invoices.length) extra.push("Factures exclues : " + report.excluded_invoices.map(e => `${e.number} (${e.status})`).join(", "));
        const ret = report.returns_info;
        if (ret && ret.note_count) extra.push(`Retours validés du mois (information, non déduits) : ${Object.entries(ret.columns).map(([k, v]) => k.replace("|", " ") + " = " + v).join(" ; ") || "—"}${ret.to_verify_lines ? ` — ${ret.to_verify_lines} ligne(s) à vérifier` : ""}`);
        const all = report.notes.concat(extra);
        $("etatNotes").style.display = all.length ? "" : "none";
        $("etatNotesBody").innerHTML = all.map(n => `<div>• ${esc(n)}</div>`).join("");
        verifyPanel();
        $("btnEtatExport").disabled = !has;
        $("btnEtatPrint").disabled = !has;
    }

    // ───────────── impression A4 paysage, fidèle au modèle Excel ─────────────
    // Colonnes du modèle uniquement (les colonnes de contrôle « ETAT REGLEMENT / ENCAISSE / CONTROLE » restent à l'écran
    // et dans l'export). Tout est en gras et centré, TTC / mode de règlement / TOTAL en jaune, bordures épaisses, double
    // trait entre familles, en-têtes répétés à chaque page.
    function buildPrintHtml(rep) {
        const g = rep.grid, cols = g.cols, H = g.header_rows;
        const keep = cols.map((c, i) => c.kind !== "extra" ? i : -1).filter(i => i >= 0);
        const widths = { date: 4.0, number: 3.9, ttc: 4.6, mode: 3.8, paydate: 4.0, client: 6.2, address: 4.4 };
        const fixed = keep.filter(i => cols[i].kind !== "qty").reduce((s, i) => s + widths[cols[i].kind], 0);
        const nq = keep.filter(i => cols[i].kind === "qty").length;
        const qw = (100 - fixed) / nq;                               // largeur % d'une colonne de quantité
        const maxDigits = Math.max(3, ...g.rows.slice(H).flatMap(r => keep.filter(i => cols[i].kind === "qty").map(i => String(r[i]).length)));
        const qFont = Math.max(4.2, Math.min(6.5, ((289 * qw / 100) - 0.7) / (maxDigits * 0.52) / 0.3528));
        const colgroup = keep.map(i => `<col style="width:${(cols[i].kind === "qty" ? qw : widths[cols[i].kind]).toFixed(3)}%">`).join("");
        const bgOf = c => c.kind === "qty" ? (FAM_COLORS[c.family] || "#eee") : "";

        // ligne des familles : colonnes hors familles vides (comme le modèle)
        let famRow = "", i = 0;
        const span = {};
        g.merges.filter(m => m.s.r === 2).forEach(m => { span[m.s.c] = m.e.c - m.s.c + 1; });
        while (i < cols.length) {
            if (cols[i].kind === "extra") { i++; continue; }
            if (span[i]) { famRow += `<th colspan="${span[i]}" class="fam fs" style="background:${FAM_COLORS[cols[i].family] || "#eee"}">${esc(g.rows[2][i])}</th>`; i += span[i]; }
            else { famRow += `<th class="blank"></th>`; i++; }
        }
        const labelRow = keep.map(i => `<th class="lbl${cols[i].fam_start ? " fs" : ""}" style="${bgOf(cols[i]) ? "background:" + bgOf(cols[i]) : ""}">${esc(g.rows[H - 1][i])}</th>`).join("");
        const cell = (i, v, total) => {
            const c = cols[i];
            let txt = v === "" ? "" : (c.kind === "ttc" ? money(v) : (c.kind === "qty" ? nfq.format(v).replace(/\u202f|\u00a0/g, "") : esc(v)));
            const y = (c.kind === "ttc" || c.kind === "mode" || (total && c.kind === "qty" && v !== "")) ? ` style="background:${YELLOW}"` : "";
            return `<td class="${c.kind}${c.fam_start ? " fs" : ""}"${y}>${txt}</td>`;
        };
        let body = "";
        for (let r = H; r < g.rows.length - 1; r++) body += `<tr>${keep.map(i => cell(i, g.rows[r][i], false)).join("")}</tr>`;
        const tot = g.rows[g.rows.length - 1];
        body += `<tr class="total">${keep.map(i => cell(i, i === 0 ? "TOTAL" : (cols[i].kind === "paydate" ? "TOTAL" : tot[i]), true)).join("")}</tr>`;
        const warn = rep.totals.to_verify_count
            ? `<div class="warn">⚠ ${rep.totals.to_verify_count} ligne(s) de facture à vérifier ne sont incluses dans aucune quantité (voir « Produits à vérifier » dans l'application).</div>` : "";
        const now = new Date();
        const stamp = now.toLocaleDateString("fr-FR") + " " + now.toLocaleTimeString("fr-FR", { hour: "2-digit", minute: "2-digit" });
        return `<!doctype html><html lang="fr"><head><meta charset="utf-8"><title>ETAT DE FACTURE VCF — ${esc(rep.month_label)} ${rep.year}</title><style>
@page{size:A4 landscape;margin:6mm 4mm 7mm 4mm}
*{box-sizing:border-box}
html,body{margin:0;padding:0;background:#fff}
body{font-family:Calibri,Carlito,Arial,sans-serif;color:#000;font-weight:700;-webkit-print-color-adjust:exact;print-color-adjust:exact}
.title{margin:0 auto 3mm;width:62%;text-align:center;font-size:18pt;padding:3mm 0;background:${TITLE_BG};border:1.6px solid #000;letter-spacing:.5px}
.month{font-size:11pt;margin:0 0 2mm 1mm}
table{width:100%;border-collapse:collapse;table-layout:fixed}
col{}
th,td{border:.8px solid #000;text-align:center;vertical-align:middle;padding:.9mm .3mm;overflow-wrap:anywhere;line-height:1.12}
thead{display:table-header-group}
tr{page-break-inside:avoid;break-inside:avoid}
th.blank{border:none;background:#fff}
th.fam{font-size:7.4pt;border-top:1.6px solid #000;padding:1.2mm 0}
th.lbl{font-size:5pt;border-top:1.6px solid #000;padding:1.3mm .1mm;overflow-wrap:normal;word-break:keep-all}
td{font-size:5.6pt;height:5.2mm}
td.qty{font-size:${qFont.toFixed(2)}pt;padding:.9mm 0}
td.client,td.address{font-size:5.2pt}
.fs{border-left:2.4px double #000}
.total td{border-top:1.6px solid #000;border-bottom:1.6px solid #000;font-size:6.2pt;height:6mm}
.total td.qty{font-size:${qFont.toFixed(2)}pt}
tbody tr:last-child td:first-child,thead tr:last-child th:first-child{border-left-width:1.6px}
.warn{margin-top:2.5mm;font-size:6.5pt;font-weight:400}
.foot{margin-top:2mm;font-size:5.8pt;font-weight:400;color:#333;display:flex;justify-content:space-between}
</style></head><body>
<div class="title">ETAT DE FACTURE VCF</div>
<div class="month">${esc(g.rows[1][0])}</div>
<table><colgroup>${colgroup}</colgroup>
<thead><tr>${famRow}</tr><tr>${labelRow}</tr></thead>
<tbody>${body}</tbody></table>
${warn}
<div class="foot"><span>Vinaigrerie Continentale de Fès — ${rep.totals.invoice_count} facture(s)</span><span>Imprimé le ${stamp}</span></div>
</body></html>`;
    }

    function printEtat() {
        if (!report || !report.rows.length) { showToast("Rien à imprimer", "error"); return; }
        const win = window.open("", "_blank", "width=1200,height=800");
        if (!win) { showToast("Autorisez les fenêtres pop-up pour imprimer", "error"); return; }
        win.document.write(buildPrintHtml(report));
        win.document.close();
        setTimeout(() => { win.focus(); win.print(); }, 350);
    }

    function exportXlsx() {
        if (!report || !window.XLSX) return;
        const g = report.grid;
        const ws = XLSX.utils.aoa_to_sheet(g.rows);
        ws["!merges"] = g.merges;
        ws["!cols"] = g.rows[g.header_rows - 1].map((h, c) => {
            let n = String(h || "").length;
            for (let r = g.header_rows; r < g.rows.length; r++) n = Math.max(n, String(g.rows[r][c] == null ? "" : g.rows[r][c]).length);
            return { wch: Math.max(9, Math.min(n + 2, 40)) };
        });
        const wb = XLSX.utils.book_new();
        XLSX.utils.book_append_sheet(wb, ws, "ETAT");
        const mm = String(report.month).padStart(2, "0");
        XLSX.writeFile(wb, `ETAT_VCF_${report.year}-${mm}.xlsx`);
    }

    window.ETAT = { open() { init(); }, _buildPrintHtml: buildPrintHtml };
})();

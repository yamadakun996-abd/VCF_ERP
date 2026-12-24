/* PREVA Distribution — interface (ajoutée à V.C.F, sans toucher aux écrans VCF).
   Dépend des helpers globaux de app.js : apiGet/apiPost/apiPut, showToast, openModal/closeModal,
   escapeHtml, showSection, currentRole. */
(function () {
    "use strict";
    const S = { meta: null, products: [], vendeurs: [], clients: [], env: "vcf" };
    const PAGES = [
        ["preva_tdb", "Tableau de bord"], ["preva_dashboard", "Stock PREVA"], ["preva_bc", "Bon de Commande"], ["preva_charges", "Bons de Charge"],
        ["preva_ventes", "Ventes CHR"], ["preva_factures", "Factures"], ["preva_vendeurs", "Vendeurs"],
        ["preva_etat", "État vendeur & Commissions"], ["preva_regl", "Règlements vendeurs"], ["preva_prices", "Prix"], ["preva_clients", "Clients"],
        ["preva_mov", "Traçabilité"],
    ];
    // Découpage administratif du Maroc (12 régions). Sert de SUGGESTIONS : aucun champ n'est bloquant
    // et la région du vendeur n'est jamais un filtre obligatoire sur les clients.
    const MA = {
        "Tanger-Tétouan-Al Hoceïma": ["Tanger-Assilah", "M'diq-Fnideq", "Tétouan", "Fahs-Anjra", "Larache", "Al Hoceïma", "Chefchaouen", "Ouezzane"],
        "L'Oriental": ["Oujda-Angad", "Nador", "Driouch", "Jerada", "Berkane", "Taourirt", "Guercif", "Figuig"],
        "Fès-Meknès": ["Fès", "Meknès", "El Hajeb", "Ifrane", "Moulay Yacoub", "Sefrou", "Boulemane", "Taounate", "Taza"],
        "Rabat-Salé-Kénitra": ["Rabat", "Salé", "Skhirate-Témara", "Kénitra", "Khémisset", "Sidi Kacem", "Sidi Slimane"],
        "Béni Mellal-Khénifra": ["Béni Mellal", "Azilal", "Fquih Ben Salah", "Khénifra", "Khouribga"],
        "Casablanca-Settat": ["Casablanca", "Mohammedia", "Nouaceur", "Médiouna", "Benslimane", "Berrechid", "El Jadida", "Settat", "Sidi Bennour"],
        "Marrakech-Safi": ["Marrakech", "Al Haouz", "Chichaoua", "El Kelâa des Sraghna", "Essaouira", "Rehamna", "Safi", "Youssoufia"],
        "Drâa-Tafilalet": ["Errachidia", "Ouarzazate", "Midelt", "Tinghir", "Zagora"],
        "Souss-Massa": ["Agadir-Ida Ou Tanane", "Inezgane-Aït Melloul", "Chtouka-Aït Baha", "Taroudannt", "Tiznit", "Tata"],
        "Guelmim-Oued Noun": ["Guelmim", "Assa-Zag", "Tan-Tan", "Sidi Ifni"],
        "Laâyoune-Sakia El Hamra": ["Laâyoune", "Boujdour", "Tarfaya", "Es-Semara"],
        "Dakhla-Oued Ed-Dahab": ["Oued Ed-Dahab", "Aousserd"],
    };
    const BASE_LABELS = { ca_ht: "CA HT (défaut)", ca_ttc: "CA TTC", quantite: "Quantité (DH par unité)" };
    const esc = (t) => escapeHtml(t);
    const num = (v) => { const n = Number(v); return Number.isInteger(n) ? String(n) : String(Math.round(n * 10000) / 10000); };
    const money = (v) => (Number(v) || 0).toLocaleString("fr-FR", { minimumFractionDigits: 2, maximumFractionDigits: 2 });
    const today = () => new Date().toISOString().slice(0, 10);
    // 12 permissions PREVA indépendantes : page → clé de permission (le backend reste l'autorité de sécurité)
    const PERM = { preva_tdb: "preva_tdb", preva_dashboard: "preva_stock", preva_bc: "preva_bc", preva_charges: "preva_charges", preva_ventes: "preva_ventes",
        preva_factures: "preva_factures", preva_vendeurs: "preva_vendeurs", preva_etat: "preva_etat", preva_regl: "preva_reglements",
        preva_prices: "preva_prices", preva_clients: "preva_clients", preva_mov: "preva_mov" };
    const hasAny = (...m) => m.some(x => hasModule(x));
    const REF_PRODUCTS = ["preva_stock", "preva_prices", "preva_bc", "preva_charges", "preva_ventes"];
    const REF_VENDEURS = ["preva_vendeurs", "preva_ventes", "preva_charges", "preva_etat", "preva_reglements", "preva_factures", "preva_tdb", "preva_mov", "preva_stock"];
    const REF_CLIENTS = ["preva_clients", "preva_ventes", "preva_charges", "preva_factures", "preva_reglements", "preva_etat"];
    const canWrite = () => {
        if (currentRole === "admin") return true;
        if (currentRole !== "administration") return false;
        const cur = document.querySelector(".section.active");
        const k = cur && PERM[cur.id];
        return !!k && hasModule(k);
    };
    const monthStart = () => today().slice(0, 8) + "01";
    const monthEnd = () => { const d = new Date(); return new Date(d.getFullYear(), d.getMonth() + 1, 0).toLocaleDateString("sv-SE"); };

    async function call(method, url, body) {
        const fn = method === "GET" ? apiGet : method === "PUT" ? apiPut : apiPost;
        const r = await fn(url, body);
        if (!r) return null;
        if (!r.success) { showToast(r.error || "Erreur", "error"); return null; }
        return r;
    }
    const sec = (id) => document.getElementById(id);
    const table = (heads, rows) => `<table class="data-table"><thead><tr>${heads.map(h => `<th>${h}</th>`).join("")}</tr></thead><tbody>${rows || `<tr><td colspan="${heads.length}" style="text-align:center;color:#888">Aucune donnée</td></tr>`}</tbody></table>`;
    const badge = (s) => `<span class="badge ${s === "Annulé" ? "badge-cancelled" : "badge-validated"}">${esc(s)}</span>`;
    const btn = (label, fn, cls) => `<button class="btn btn-sm ${cls || "btn-secondary"}" onclick="${fn}">${label}</button>`;
    const optionsProducts = (extra) => S.products.map(p => `<option value="${p.id}">${p.product_code ? esc(p.product_code) + " — " : ""}${esc(p.name)}${p.packaging ? " (" + esc(p.packaging) + ")" : ""}${extra ? " — " + extra(p) : ""}</option>`).join("");
    const optionsVendeurs = (all) => S.vendeurs.filter(v => all || v.status === "actif").map(v => `<option value="${v.id}">${esc(v.name)}</option>`).join("");
    const optionsClients = () => S.clients.map(c => `<option value="${c.key}">${esc(c.name)}${c.source === "PREVA" ? " [PREVA]" : ""}</option>`).join("");
    const optionsModes = (list) => list.map(m => `<option>${esc(m)}</option>`).join("");

    async function loadRefs(which) {
        const jobs = [];
        if ((!which || which.includes("products")) && hasAny(...REF_PRODUCTS)) jobs.push(call("GET", "/api/preva/products").then(r => { if (r) S.products = r.products; }));
        if ((!which || which.includes("vendeurs")) && hasAny(...REF_VENDEURS)) jobs.push(call("GET", "/api/preva/vendeurs").then(r => { if (r) S.vendeurs = r.vendeurs; }));
        if ((!which || which.includes("clients")) && hasAny(...REF_CLIENTS)) jobs.push(call("GET", "/api/preva/clients").then(r => { if (r) S.clients = r.clients; }));
        await Promise.all(jobs);
    }

    // ── Modale générique ──
    function modal(title, html) {
        let m = sec("prevaModal");
        if (!m) {
            m = document.createElement("div");
            m.id = "prevaModal"; m.className = "modal";
            m.innerHTML = `<div class="modal-content modal-large"><div class="modal-header"><h3 id="prevaModalTitle"></h3><button class="modal-close" onclick="PREVA.close()">&times;</button></div><div id="prevaModalBody" style="padding:14px"></div></div>`;
            document.body.appendChild(m);
        }
        sec("prevaModalTitle").textContent = title;
        sec("prevaModalBody").innerHTML = html;
        openModal("prevaModal");
    }
    const close = () => closeModal("prevaModal");

    // ── Éditeur de lignes (produit + quantité) ──
    function lineEditor(id, hint) {
        return `<table class="data-table"><thead><tr><th>Produit</th><th style="width:120px">Quantité</th><th style="width:40px"></th></tr></thead>
            <tbody id="${id}"></tbody></table>${btn("＋ Ajouter une ligne", `PREVA.addLine('${id}')`)}`;
    }
    function addLine(id, hint) {
        const tb = sec(id), tr = document.createElement("tr");
        tr.innerHTML = `<td><select class="pv-prod">${optionsProducts(S._hint)}</select></td><td><input type="number" class="pv-qty" min="0" step="any" style="width:100%"></td>
            <td><button class="btn btn-sm btn-danger" onclick="this.closest('tr').remove()">✕</button></td>`;
        tb.appendChild(tr);
    }
    const readLines = (id) => Array.from(sec(id).querySelectorAll("tr")).map(tr => ({ product_id: Number(tr.querySelector(".pv-prod").value), quantity: tr.querySelector(".pv-qty").value }));

    // ───────── Pages ─────────
    async function pageDashboard() {
        const [k, p] = await Promise.all([call("GET", "/api/preva/dashboard"), call("GET", "/api/preva/products")]);
        if (!k || !p) return;
        S.products = p.products;
        const kp = k.kpi;
        const card = (t, v) => `<div class="stat-card" style="flex:1;min-width:160px;border:1px solid #e0e0e0;border-radius:8px;padding:10px"><div style="font-size:12px;color:#666">${t}</div><div style="font-size:22px;font-weight:700">${v}</div></div>`;
        sec("preva_dashboard").innerHTML = `<div class="section-header"><h2>PREVA — Stock & vue d'ensemble</h2></div>
            <div style="display:flex;gap:10px;flex-wrap:wrap;margin-bottom:12px">${card("Stock PREVA (unités)", num(kp.stock_preva_total))}${card("Stock chez les vendeurs (CHR)", num(kp.stock_vendeurs_total))}
            ${card("Ventes CHR non facturées", kp.ventes_chr_non_facturees)}${card("Factures impayées", kp.factures_impayees)}${card("Vendeurs actifs", kp.vendeurs_actifs)}</div>
            ${table(["Produit", "Conditionnement", "Stock VCF disponible", "Stock PREVA", "Prix Gros", "Prix CHR"],
                p.products.map(r => `<tr><td>${esc(r.name)}</td><td>${esc(r.packaging || "")}</td><td>${num(r.vcf_available)}</td><td><b>${num(r.preva_qty)}</b></td><td>${money(r.prix_gros)}</td><td>${money(r.prix_chr)}</td></tr>`).join(""))}`;
    }

    const badgeAppro = (s) => {
        const m = { "En attente de validation": ["badge-draft", "⏳ "], "Validé": ["badge-validated", "✔ "], "Refusé": ["badge-cancelled", "✖ "] }[s] || ["badge-draft", ""];
        return `<span class="badge ${m[0]}">${m[1]}${esc(s)}</span>`;
    };

    const badgeInter = (st) => {
        const m = { "En attente de validation": ["badge-draft", "⏳ "], "Approuvée": ["badge-validated", "✔ "], "Refusée": ["badge-cancelled", "✖ "], "Expédiée": ["badge-validated", "🚚 "], "Reçue": ["badge-validated", "✔✔ "] }[st] || ["badge-draft", ""];
        return `<span class="badge ${m[0]}">${m[1]}${esc(st)}</span>`;
    };
    // ── Commande PREVA → VCF : prix distributeur VCF automatique, TVA, totaux (aperçu ; le serveur recalcule et fait foi) ──
    const r2 = (x) => Math.round((Number(x) + Number.EPSILON) * 100) / 100;
    async function newInter() {
        const c = await call("GET", "/api/preva/inter_catalogue"); if (!c) return;
        S.catalogue = c.products; S._interReq = (window.crypto && crypto.randomUUID) ? crypto.randomUUID() : String(Date.now()) + Math.random();
        modal("Nouvelle commande à VCF", `<div class="form-group"><label>Date</label><input type="date" id="pvIDate" value="${today()}"></div>
            <table class="data-table"><thead><tr><th>Produit</th><th>Quantité</th><th>PU HT</th><th>Total HT</th><th></th></tr></thead><tbody id="pvILines"></tbody></table>
            ${btn("＋ Ajouter une ligne", "PREVA.addInterLine()")}
            <div id="pvITot" style="margin:12px 0;text-align:right"></div>
            <div class="form-group"><label>Notes</label><input id="pvINotes"></div>
            <p style="font-size:12px;color:#666">Le prix appliqué est toujours le Prix distributeur de VCF ; il est figé à l'enregistrement.</p>
            ${btn("Enregistrer la commande", "PREVA.saveInter()", "btn-primary")}`);
        addInterLine();
    }
    function addInterLine() {
        const tr = document.createElement("tr");
        tr.innerHTML = `<td data-label="Produit"><select class="pv-iprod">${S.catalogue.map(p => `<option value="${p.id}">${p.product_code ? esc(p.product_code) + " — " : ""}${esc(p.name)}</option>`).join("")}</select></td>
            <td data-label="Quantité"><input type="number" class="pv-iqty" min="0" step="any" inputmode="decimal" value="1" style="width:100%"></td>
            <td data-label="PU HT" class="pv-ipu"></td><td data-label="Total HT" class="pv-iht"></td>
            <td><button class="btn btn-sm btn-danger" aria-label="Supprimer la ligne" onclick="this.closest('tr').remove();PREVA.recalcInter()">✕</button></td>`;
        tr.querySelector("select").addEventListener("change", recalcInter);
        tr.querySelector("input").addEventListener("input", recalcInter);
        sec("pvILines").appendChild(tr); recalcInter();
    }
    function readInterLines() {
        return Array.from(sec("pvILines").querySelectorAll("tr")).map(tr => ({ product_id: Number(tr.querySelector(".pv-iprod").value), quantity: tr.querySelector(".pv-iqty").value }));
    }
    function recalcInter() {
        let ht = 0, tva = 0; const by = {};
        sec("pvILines").querySelectorAll("tr").forEach(tr => {
            const p = S.catalogue.find(x => x.id === Number(tr.querySelector(".pv-iprod").value)); if (!p) return;
            const q = parseFloat(tr.querySelector(".pv-iqty").value) || 0, l = r2(q * p.prix_distributeur), t = r2(l * p.tva_rate / 100);
            tr.querySelector(".pv-ipu").textContent = money(p.prix_distributeur); tr.querySelector(".pv-iht").textContent = money(l);
            ht += l; tva += t; by[p.tva_rate] = r2((by[p.tva_rate] || 0) + t);
        });
        sec("pvITot").innerHTML = `Total HT : <b>${money(r2(ht))}</b><br>${Object.keys(by).sort((a, b) => a - b).map(k => `TVA ${num(Number(k))} % : ${money(by[k])}`).join("<br>")}<br>Total TTC : <b>${money(r2(ht + tva))}</b>`;
    }
    async function saveInter() {
        const lines = readInterLines();
        if (!lines.length || lines.some(l => !(parseFloat(l.quantity) > 0))) { showToast("Chaque ligne doit avoir une quantité supérieure à zéro", "error"); return; }
        const r = await call("POST", "/api/preva/inter_orders", { date: sec("pvIDate").value, notes: sec("pvINotes").value, lines, request_id: S._interReq });
        if (r) { close(); showToast("Commande " + r.number + (r.duplicate ? " (déjà enregistrée)" : " envoyée à VCF")); pageBC(); }
    }
    async function receiveInter(id) {
        const o = S.inter.find(x => x.id === id); if (!o) return;
        if (!confirm(`Confirmer la réception de ${o.number} ? Les quantités seront ajoutées au stock PREVA une seule fois.`)) return;
        const r = await call("POST", `/api/preva/inter_orders/${id}/receive`);
        if (r) { showToast("Réception enregistrée : stock PREVA mis à jour"); pageBC(); }
    }

    async function pageBC() {
        const [r, a, io] = await Promise.all([call("GET", "/api/preva/bons_commande"), call("GET", "/api/preva/appro"), call("GET", "/api/preva/inter_orders")]);
        if (!r || !a) return;
        S.inter = io ? io.orders : [];
        S.appro = a.items; S.approModes = a.payment_modes || [];
                const approRows = a.items.map(b => `<tr><td>${esc(b.number)}</td><td>${esc(b.invoice_number)}<br><small>${esc(b.invoice_date || "")}</small></td>
            <td>${b.lines.map(l => `${esc(l.product_name)} ×${num(l.quantity)} à ${money(l.unit_price)}`).join("<br>")}</td>
            <td style="text-align:right">${money(b.ttc)}</td><td>${badgeAppro(b.status)}${b.status === "Refusé" ? `<br><small>Motif : ${esc(b.refusal_reason || "")}</small>` : ""}
            ${b.decided_by ? `<br><small>${esc(b.decided_by)} — ${esc((b.decided_at || "").slice(0, 16))}</small>` : ""}</td>
            <td style="text-align:right">${b.status === "Validé" ? money(b.paid) : "—"}</td>
            <td style="text-align:right">${b.status === "Validé" ? money(b.remaining) + "<br><small>" + esc(b.pay_status) + "</small>" : "—"}</td>
            <td style="white-space:nowrap">${canWrite() && b.status === "En attente de validation" ? btn("Valider", `PREVA.approValider(${b.id})`, "btn-primary") + btn("Refuser", `PREVA.approRefuser(${b.id})`, "btn-danger") : ""}
            ${canWrite() && b.status === "Validé" && b.remaining > 0 ? btn("Règlement", `PREVA.approReglement(${b.id})`) : ""}
            ${b.reglements.length ? btn("Règlements", `PREVA.approHistorique(${b.id})`) : ""}</td></tr>`).join("");
        sec("preva_bc").innerHTML = `<div class="section-header"><h2>Bon de Commande</h2></div>
            <h3 style="margin:8px 0">Commandes à VCF <small>(Prix distributeur VCF appliqué automatiquement)</small></h3>
            ${canWrite() ? btn("＋ Nouvelle commande à VCF", "PREVA.newInter()", "btn-primary") : ""}
            ${table(["N°", "Date", "Produits", "Total HT", "TVA", "Total TTC", "Statut", ""], S.inter.map(o => `<tr><td data-label="N°">${esc(o.number)}</td><td data-label="Date">${esc(o.date)}</td>
                <td data-label="Produits">${o.lines.map(l => `${esc(l.product_name)} ×${num(l.quantity)} à ${money(l.unit_price)}`).join("<br>")}</td>
                <td data-label="Total HT" style="text-align:right">${money(o.total_ht)}</td>
                <td data-label="TVA" style="text-align:right">${o.tva_by_rate.map(b => `${num(b.rate)} % : ${money(b.tva)}`).join("<br>")}</td>
                <td data-label="Total TTC" style="text-align:right"><b>${money(o.total_ttc)}</b></td>
                <td data-label="Statut">${badgeInter(o.status)}${o.status === "Refusée" ? `<br><small>Motif : ${esc(o.refusal_reason || "")}</small>` : ""}${o.decided_by ? `<br><small>${esc(o.decided_by)} — ${esc((o.decided_at || "").slice(0, 16))}</small>` : ""}</td>
                <td style="white-space:nowrap">${btn("🖨", `PREVA.print('commande_vcf',${o.id})`)}${canWrite() && o.status === "Expédiée" ? btn("Confirmer la réception", `PREVA.receiveInter(${o.id})`, "btn-primary") : ""}</td></tr>`).join(""))}
            <h3 style="margin:18px 0 8px">Commandes facturées par VCF</h3>
            
            ${table(["N°", "Facture VCF", "Produits (prix VCF figés)", "Total TTC", "Statut", "Payé", "Reste dû", ""], approRows)}
            <h3 style="margin:18px 0 8px">Transferts directs (historique)</h3>${canWrite() ? btn("＋ Nouveau transfert", "PREVA.newBC()", "btn-secondary") : ""}
            ${table(["N°", "Date", "Produits", "Statut", ""], r.items.map(b => `<tr><td>${esc(b.number)}</td><td>${esc(b.date)}</td>
                <td>${b.lines.map(l => `${esc(l.product_name)} ×${num(l.quantity)}`).join("<br>")}</td><td>${badge(b.status)}</td>
                <td style="white-space:nowrap">${btn("🖨", `PREVA.print('bon_commande',${b.id})`)}${canWrite() && b.status === "Validé" ? btn("Annuler", `PREVA.cancel('bons_commande',${b.id})`, "btn-danger") : ""}</td></tr>`).join(""))}`;
    }
    async function approValider(id) {
        const b = S.appro.find(x => x.id === id); if (!b) return;
        if (!confirm(`Valider ${b.number} (facture VCF ${b.invoice_number}, ${money(b.ttc)}) ?\nLes quantités seront ajoutées au stock PREVA une seule fois.`)) return;
        const r = await call("POST", `/api/preva/appro/${id}/valider`);
        if (r) { showToast("Commande validée : stock PREVA mis à jour"); pageBC(); }
    }
    function approRefuser(id) {
        const b = S.appro.find(x => x.id === id); if (!b) return;
        modal(`Refuser ${b.number}`, `<p>Facture VCF ${esc(b.invoice_number)} — ${money(b.ttc)}. Aucun stock PREVA ne sera ajouté.</p>
            <div class="form-group"><label>Motif du refus *</label><textarea id="pvRefus" rows="3" style="width:100%" required></textarea></div>
            ${btn("Confirmer le refus", `PREVA.approRefuserOk(${id})`, "btn-danger")}`);
    }
    async function approRefuserOk(id) {
        const reason = sec("pvRefus").value.trim();
        if (reason.length < 3) { showToast("Le motif du refus est obligatoire", "error"); return; }
        const r = await call("POST", `/api/preva/appro/${id}/refuser`, { reason });
        if (r) { close(); showToast("Commande refusée"); pageBC(); }
    }
    function approReglement(id) {
        const b = S.appro.find(x => x.id === id); if (!b) return;
        S._reqId = (window.crypto && crypto.randomUUID) ? crypto.randomUUID() : String(Date.now()) + Math.random();
        modal(`Règlement à VCF — ${b.number}`, `<p>Facture VCF ${esc(b.invoice_number)} — reste dû : <b>${money(b.remaining)}</b></p>
            <div class="form-group"><label>Date</label><input type="date" id="pvRgDate" value="${today()}"></div>
            <div class="form-group"><label>Montant (DH)</label><input type="number" id="pvRgAmt" min="0" step="0.01" max="${b.remaining}" value="${b.remaining}"></div>
            <div class="form-group"><label>Mode de règlement</label><select id="pvRgMode">${optionsModes(S.approModes)}</select></div>
            <div class="form-group"><label>Référence</label><input id="pvRgRef"></div>
            ${btn("Enregistrer le règlement", `PREVA.approReglementOk(${id})`, "btn-primary")}`);
    }
    async function approReglementOk(id) {
        const r = await call("POST", `/api/preva/appro/${id}/reglements`, { date: sec("pvRgDate").value, amount: sec("pvRgAmt").value,
            mode_reglement: sec("pvRgMode").value, reference: sec("pvRgRef").value, request_id: S._reqId });
        if (r) { close(); showToast("Règlement enregistré"); pageBC(); }
    }
    function approHistorique(id) {
        const b = S.appro.find(x => x.id === id); if (!b) return;
        modal(`Règlements — ${b.number}`, table(["Date", "Mode", "Montant", "Référence", "Statut", ""], b.reglements.map(g => `<tr><td>${esc(g.date)}</td><td>${esc(g.mode_reglement)}</td>
            <td style="text-align:right">${money(g.amount)}</td><td>${esc(g.reference || "")}</td><td>${g.status === "Annulé" ? "✖ Annulé<br><small>" + esc(g.cancellation_reason || "") + "</small>" : "✔ Validé"}</td>
            <td>${canWrite() && g.status === "Validé" ? btn("Annuler", `PREVA.approReglementAnnuler(${g.id})`, "btn-danger") : ""}</td></tr>`).join("")));
    }
    async function approReglementAnnuler(rid) {
        const reason = prompt("Motif d'annulation du règlement (obligatoire) :"); if (!reason || !reason.trim()) return;
        const r = await call("POST", `/api/preva/appro/reglements/${rid}/cancel`, { reason });
        if (r) { close(); showToast("Règlement annulé"); pageBC(); }
    }
    async function newBC() {
        await loadRefs(["products"]);
        S._hint = (p) => `VCF dispo ${num(p.vcf_available)}`;
        modal("Nouveau transfert VCF → PREVA", `<div class="form-group"><label>Date</label><input type="date" id="pvDate" value="${today()}"></div>
            ${lineEditor("pvLines")}<div class="form-group"><label>Notes</label><input id="pvNotes"></div>
            <p style="font-size:12px;color:#666">La quantité sera retirée du stock VCF et ajoutée au stock PREVA (mouvement tracé). Pour un approvisionnement facturé par VCF, utilisez plutôt la commande « En attente de validation » (ne pas doubler la sortie du stock VCF).</p>
            ${btn("Valider le transfert", "PREVA.saveBC()", "btn-primary")}`);
        addLine("pvLines");
    }
    async function saveBC() {
        const r = await call("POST", "/api/preva/bons_commande", { date: sec("pvDate").value, notes: sec("pvNotes").value, lines: readLines("pvLines") });
        if (r) { close(); showToast("Transfert " + r.number + " enregistré"); pageBC(); }
    }

    async function pageCharges() {
        const r = await call("GET", "/api/preva/bons_charge"); if (!r) return;
        sec("preva_charges").innerHTML = `<div class="section-header"><h2>Bons de Charge (GROS / CHR)</h2>${canWrite() ? btn("＋ Nouveau bon de charge", "PREVA.newCharge()", "btn-primary") : ""}</div>
            ${table(["N°", "Date", "Vendeur", "Type", "Client", "Produits", "Statut", "Documents"], r.items.map(b => `<tr><td>${esc(b.number)}</td><td>${esc(b.date)}</td><td>${esc(b.vendeur_name)}</td>
                <td><span class="badge ${b.sale_type === "GROS" ? "badge-invoiced" : "badge-inprogress"}">${b.sale_type}</span></td><td>${esc(b.client_name || "—")}</td>
                <td>${b.lines.map(l => `${esc(l.product_name)} ×${num(l.quantity)}`).join("<br>")}</td><td>${badge(b.status)}</td>
                <td style="white-space:nowrap">${btn("🖨 Bon", `PREVA.print('bon_charge',${b.id})`)}
                ${b.sale_type === "GROS" && b.status === "Validé" ? (b.livraison ? btn("🖨 BL " + esc(b.livraison.number), `PREVA.print('bon_livraison',${b.livraison.id})`) : (canWrite() ? btn("Générer BL", `PREVA.genBL(${b.id})`, "btn-info") : "")) : ""}
                ${b.sale_type === "GROS" && b.status === "Validé" ? (b.facture ? btn("🖨 " + esc(b.facture.number), `PREVA.print('facture',${b.facture.id})`) : (canWrite() ? btn("Générer facture", `PREVA.genFactureGros(${b.id})`, "btn-success") : "")) : ""}
                ${canWrite() && b.status === "Validé" ? btn("Annuler", `PREVA.cancel('bons_charge',${b.id})`, "btn-danger") : ""}</td></tr>`).join(""))}`;
    }
    async function newCharge() {
        await loadRefs();
        S._cReq = (window.crypto && crypto.randomUUID) ? crypto.randomUUID() : "c" + Date.now() + Math.random().toString(16).slice(2); S._cBusy = false;
        S._hint = (p) => `Stock PREVA : ${num(p.preva_qty)}`;
        modal("Nouveau bon de charge", `<div class="form-group"><label>Vendeur</label><select id="pvVend">${optionsVendeurs()}</select></div>
            <div class="form-group"><label>Type de vente</label><select id="pvType" onchange="PREVA.toggleClient()"><option>CHR</option><option>GROS</option></select></div>
            <div class="form-group" id="pvClientBox" style="display:none"><label>Client (GROS)</label><select id="pvClient">${optionsClients()}</select>${newClientInline()}</div>
            <div class="form-group"><label>Date</label><input type="date" id="pvDate" value="${today()}"></div>
            ${lineEditor("pvLines")}
            <p style="font-size:12px;color:#666">CHR : la charge s'ajoute au stock du vendeur (cumulatif). GROS : sortie directe du stock PREVA, sans stock vendeur ; BL et facture ensuite.</p>
            ${btn("Valider le bon de charge", "PREVA.saveCharge()", "btn-primary")}`);
        addLine("pvLines");
    }
    const newClientInline = () => `<div style="margin-top:6px;display:flex;gap:6px"><input id="pvNewClient" placeholder="Nouveau client PREVA…" style="flex:1">${btn("Créer", "PREVA.createClientInline()")}</div>`;
    function toggleClient() { sec("pvClientBox").style.display = sec("pvType").value === "GROS" ? "" : "none"; }
    async function createClientInline() {
        const name = sec("pvNewClient").value.trim(); if (!name) return;
        const r = await call("POST", "/api/preva/clients", { name }); if (!r) return;
        await loadRefs(["clients"]);
        const sel = sec("pvClient"); sel.innerHTML = optionsClients(); sel.value = r.key; sec("pvNewClient").value = "";
        showToast("Client PREVA créé (non ajouté à VCF)");
    }
    async function saveCharge() {
        if (S._cBusy) return;                                  // anti double clic (le serveur ignore aussi un request_id déjà enregistré)
        S._cBusy = true;
        const t = sec("pvType").value;
        const r = await call("POST", "/api/preva/bons_charge", { request_id: S._cReq, vendeur_id: sec("pvVend").value, sale_type: t, date: sec("pvDate").value,
            client_key: t === "GROS" ? sec("pvClient").value : undefined, lines: readLines("pvLines") });
        S._cBusy = false;
        if (r) { close(); showToast("Bon " + r.number + " enregistré"); pageCharges(); }
    }
    async function genBL(id) { const r = await call("POST", `/api/preva/bons_charge/${id}/livraison`, {}); if (r) { showToast("BL " + r.number); pageCharges(); } }
    function genFactureGros(id) {
        modal("Facture GROS", `${modesFields()}${btn("Générer la facture (Prix Gros)", `PREVA.saveFactureGros(${id})`, "btn-primary")}`);
    }
    async function saveFactureGros(id) {
        const r = await call("POST", `/api/preva/bons_charge/${id}/facture`, modesRead());
        if (r) { close(); showToast("Facture " + r.factures[0].number); pageCharges(); }
    }
    const modesFields = () => `<div class="form-group"><label>Mode de règlement</label><select id="pvMR">${optionsModes(S.meta.modes_reglement)}</select></div>
        <div class="form-group"><label>Mode de paiement</label><select id="pvMP">${optionsModes(S.meta.modes_paiement)}</select></div>
        <div class="form-group"><label>Échéance (optionnel)</label><input type="date" id="pvDue"></div>`;
    const modesRead = () => ({ mode_reglement: sec("pvMR").value, mode_paiement: sec("pvMP").value, due_date: (sec("pvDue") && sec("pvDue").value) || null });

    async function pageVentes() {
        const r = await call("GET", "/api/preva/ventes"); if (!r) return;
        sec("preva_ventes").innerHTML = `<div class="section-header"><h2>Ventes CHR</h2>${canWrite() ? btn("＋ Nouvelle vente", "PREVA.newVente()", "btn-primary") : ""}</div>
            ${table(["N°", "Date", "Vendeur", "Région vendeur", "Client", "Localisation client", "Produit", "Qté", "Prix CHR", "Total", "Règlement", "Statut", ""], r.items.map(v => `<tr><td>${esc(v.number)}</td><td>${esc(v.date)}</td><td>${esc(v.vendeur_name)}</td><td>${esc(v.vendeur_region || "—")}</td><td>${esc(v.client_name)}</td>
                <td>${esc([v.client_region, v.client_province, v.client_city].filter(Boolean).join(" › ") || "—")}</td>
                <td>${v.lines.map(l => esc(l.product_name)).join("<br>")}</td><td>${v.lines.map(l => num(l.quantity)).join("<br>")}</td><td>${v.lines.map(l => money(l.unit_price)).join("<br>")}</td>
                <td><b>${money(v.lines.reduce((a, l) => a + l.quantity * l.unit_price, 0))}</b></td><td>${esc(v.mode_reglement || "")} / ${esc(v.mode_paiement || "")}</td>
                <td>${badge(v.status)}${v.facture_id ? ' <span class="badge badge-invoiced">facturée</span>' : ""}</td>
                <td>${canWrite() && v.status === "Validé" && !v.facture_id ? btn("Annuler", `PREVA.cancel('ventes',${v.id})`, "btn-danger") : ""}</td></tr>`).join(""))}`;
    }
    // ── Nouvelle vente CHR : produits = stock véhicule du vendeur (Bons de charge CHR), jamais le stock général ──
    const newRequestId = () => (window.crypto && crypto.randomUUID) ? crypto.randomUUID() : "r" + Date.now() + Math.random().toString(16).slice(2);
    async function newVente() {
        await loadRefs();
        S._vcat = []; S._vReq = newRequestId(); S._vBusy = false;
        modal("Nouvelle vente CHR", `<div class="form-group"><label>Vendeur</label><select id="pvVend" onchange="PREVA.refreshVendeurStock()">${optionsVendeurs()}</select></div>
            <div id="pvVendStock" style="font-size:12px;color:#555;margin-bottom:8px"></div>
            <div class="form-group"><label>Client</label><select id="pvClient">${optionsClients()}</select>${newClientInline()}</div>
            <div class="form-group"><label>Date</label><input type="date" id="pvDate" value="${today()}"></div>
            ${lineEditor("pvLines").replace("PREVA.addLine('pvLines')", "PREVA.addVenteLine()")}${modesFields().replace(/<div class="form-group"><label>Échéance[\s\S]*$/, "")}
            <button id="pvSaveVente" class="btn btn-sm btn-primary" onclick="PREVA.saveVente()">Valider la vente (Prix CHR)</button>`);
        await refreshVendeurStock();
    }
    const venteOptions = () => S._vcat.map(p => `<option value="${p.product_id}">${p.product_code ? esc(p.product_code) + " — " : ""}${esc(p.name)}${p.packaging ? " (" + esc(p.packaging) + ")" : ""} — dispo ${num(p.disponible)}</option>`).join("");
    function addVenteLine() {
        if (!S._vcat.length) { showToast("Aucun produit chargé disponible chez ce vendeur", "error"); return; }
        const tr = document.createElement("tr");
        tr.innerHTML = `<td><select class="pv-prod">${venteOptions()}</select></td><td><input type="number" class="pv-qty" min="0" step="any" style="width:100%"></td>
            <td><button class="btn btn-sm btn-danger" onclick="this.closest('tr').remove()">✕</button></td>`;
        sec("pvLines").appendChild(tr);
    }
    async function refreshVendeurStock() {
        const vsel = sec("pvVend"); if (!vsel) return;
        const v = Number(vsel.value), box = sec("pvVendStock");
        const vd = S.vendeurs.find(x => x.id === v);
        const r = v ? await call("GET", `/api/preva/vendeurs/${v}/produits_vendables`) : null;
        if (Number(sec("pvVend").value) !== v) return;       // le vendeur a changé pendant le chargement
        S._vcat = r ? r.products : [];
        // reconstruit les lignes avec le catalogue du NOUVEAU vendeur (aucun produit d'un autre vendeur ne subsiste)
        sec("pvLines").innerHTML = "";
        box.innerHTML = `<b>Région du vendeur :</b> ${esc((vd && vd.region) || "non renseignée")} <i>(indicative — n'impose aucune région au client)</i><br><b>Stock véhicule (Bons de charge − ventes) :</b> ` +
            (S._vcat.length ? S._vcat.map(s => `${esc(s.name)}: <b>${num(s.disponible)}</b>`).join(" · ") : "<b style=\"color:#b00\">aucun produit chargé disponible</b>");
        if (S._vcat.length) addVenteLine();
    }
    async function saveVente() {
        if (S._vBusy) return;                                  // anti double clic
        const lines = readLines("pvLines");
        if (!S._vcat.length || !lines.length) { showToast("Aucun produit chargé disponible : ajoutez une ligne produit", "error"); return; }
        const tot = {};
        for (const l of lines) {
            const q = Number(l.quantity);
            if (!(q > 0)) { showToast("Quantité invalide : elle doit être supérieure à zéro", "error"); return; }
            tot[l.product_id] = (tot[l.product_id] || 0) + q;
        }
        for (const pid in tot) {
            const c = S._vcat.find(p => p.product_id === Number(pid));
            if (!c || tot[pid] > c.disponible) { showToast(`Quantité supérieure au stock du vendeur pour ${c ? c.name : "ce produit"} : disponible ${c ? num(c.disponible) : 0}`, "error"); return; }
        }
        const m = modesRead(), b = sec("pvSaveVente");
        S._vBusy = true; if (b) b.disabled = true;
        const r = await call("POST", "/api/preva/ventes", { request_id: S._vReq, vendeur_id: sec("pvVend").value, client_key: sec("pvClient").value, date: sec("pvDate").value,
            mode_reglement: m.mode_reglement, mode_paiement: m.mode_paiement, lines });
        S._vBusy = false; if (b) b.disabled = false;
        if (r) { close(); showToast("Vente " + r.number + " enregistrée"); pageVentes(); }
        else await refreshVendeurStock();                      // stock éventuellement modifié : réaffiche les quantités réelles
    }

    async function pageFactures() {
        const r = await call("GET", "/api/preva/factures"); if (!r) return;
        sec("preva_factures").innerHTML = `<div class="section-header"><h2>Factures PREVA</h2>${canWrite() ? btn("Facturation CHR du mois", "PREVA.newFactureCHR()", "btn-primary") : ""}</div>
            <p style="font-size:12px;color:#666">Les factures GROS se génèrent depuis « Bons de Charge ». Les factures CHR regroupent les <b>ventes réelles</b> d'une période (jamais les charges).</p>
            ${table(["N°", "Type", "Date", "Client", "Période", "HT", "TTC", "Réglé", "Reste", "Statut", ""], r.items.map(f => `<tr><td>${esc(f.number)}</td><td>${f.type}</td><td>${esc(f.date)}</td><td>${esc(f.client_name)}</td>
                <td>${f.period_start ? esc(f.period_start) + " → " + esc(f.period_end) : "—"}</td><td>${money(f.ht)}</td><td>${money(f.ttc)}</td><td>${money(f.paid)}</td><td>${money(f.reste)}</td><td>${badge(f.status)}</td>
                <td style="white-space:nowrap">${btn("🖨", `PREVA.print('facture',${f.id})`)}${f.status === "Validé" ? btn("Règlements", `PREVA.reglements(${f.id})`, "btn-info") : ""}
                ${canWrite() && f.status === "Validé" ? btn("Annuler", `PREVA.cancel('factures',${f.id})`, "btn-danger") : ""}</td></tr>`).join(""))}`;
    }
    async function newFactureCHR() {
        await loadRefs(["vendeurs"]);
        modal("Facturation CHR (ventes réelles de la période)", `<div class="form-group"><label>Du</label><input type="date" id="pvPS" value="${monthStart()}"></div>
            <div class="form-group"><label>Au</label><input type="date" id="pvPE" value="${monthEnd()}"></div>
            <div class="form-group"><label>Vendeur</label><select id="pvVend"><option value="">Tous</option>${optionsVendeurs(true)}</select></div>
            <div class="form-group"><label>Date de facture</label><input type="date" id="pvDate" value="${today()}"></div>${modesFields()}
            ${btn("Générer (une facture par client, Prix CHR)", "PREVA.saveFactureCHR()", "btn-primary")}`);
    }
    async function saveFactureCHR() {
        const r = await call("POST", "/api/preva/factures/chr", { period_start: sec("pvPS").value, period_end: sec("pvPE").value, vendeur_id: sec("pvVend").value || null, date: sec("pvDate").value, ...modesRead() });
        if (r) { close(); showToast(r.factures.length + " facture(s) générée(s)"); pageFactures(); }
    }
    async function reglements(fid) {
        const r = await call("GET", `/api/preva/factures/${fid}/reglements`); if (!r) return;
        modal("Règlements de la facture", `${table(["Date", "Mode", "Paiement", "Montant", "Réf.", ""], r.items.map(x => `<tr><td>${esc(x.date)}</td><td>${esc(x.mode_reglement)}</td><td>${esc(x.mode_paiement || "")}</td><td>${money(x.amount)}</td><td>${esc(x.reference || "")}</td>
            <td>${canWrite() ? btn("✕", `PREVA.delReglement(${x.id},${fid})`, "btn-danger") : ""}</td></tr>`).join(""))}
            ${canWrite() ? `<h4 style="margin-top:12px">Ajouter un règlement</h4><div class="form-group"><label>Montant</label><input type="number" step="0.01" id="pvAmt"></div>
            <div class="form-group"><label>Date</label><input type="date" id="pvDate" value="${today()}"></div>
            <div class="form-group"><label>Mode de règlement</label><select id="pvMR">${optionsModes(S.meta.modes_reglement)}</select></div>
            <div class="form-group"><label>Mode de paiement</label><select id="pvMP">${optionsModes(S.meta.modes_paiement)}</select></div>
            <div class="form-group"><label>Référence / N° chèque</label><input id="pvRef"></div>${btn("Enregistrer", `PREVA.saveReglement(${fid})`, "btn-primary")}` : ""}`);
    }
    async function saveReglement(fid) {
        const r = await call("POST", `/api/preva/factures/${fid}/reglements`, { amount: sec("pvAmt").value, date: sec("pvDate").value, mode_reglement: sec("pvMR").value, mode_paiement: sec("pvMP").value, reference: sec("pvRef").value });
        if (r) { showToast("Règlement enregistré"); reglements(fid); pageFactures(); }
    }
    async function delReglement(id, fid) {
        if (!confirm("Supprimer ce règlement ?")) return;
        const d = await apiDelete(`/api/preva/reglements/${id}`);
        if (d && d.success) { reglements(fid); pageFactures(); } else if (d) showToast(d.error || "Erreur", "error");
    }

    async function pageVendeurs() {
        const [r, sv] = await Promise.all([call("GET", "/api/preva/vendeurs"), call("GET", "/api/preva/stock_vendeur")]); if (!r) return;
        S.vendeurs = r.vendeurs;
        const stock = (id) => (sv ? sv.stock : []).filter(s => s.vendeur_id === id).map(s => `${esc(s.product_name)}: <b>${num(s.quantity)}</b>`).join(" · ") || "—";
        sec("preva_vendeurs").innerHTML = `<div class="section-header"><h2>Vendeurs PREVA</h2>${canWrite() ? btn("＋ Nouveau vendeur", "PREVA.editVendeur(0)", "btn-primary") : ""}</div>
            <div class="filters"><select id="vdRegion" onchange="PREVA.filterVendeurs()"><option value="">Toutes les régions</option>${Object.keys(MA).map(g => `<option>${esc(g)}</option>`).join("")}</select></div>
            ${table(["Nom", "Responsable", "Téléphone", "Région", "Statut", "Commission", "Stock véhicule (CHR)", ""], r.vendeurs.map(v => `<tr data-region="${esc(v.region || "")}"><td>${esc(v.name)}</td><td>${esc(v.responsable || "")}</td><td>${esc(v.phone || "")}</td><td>${esc(v.region || "—")}</td>
                <td>${esc(v.status)}</td><td>${num(v.commission_rate)}${v.commission_base === "quantite" ? " DH/u" : " %"} · ${esc(BASE_LABELS[v.commission_base || "ca_ht"])}</td><td>${stock(v.id)}</td><td>${btn("Fiche", `PREVA.ficheVendeur(${v.id})`)} ${canWrite() ? btn("Modifier", `PREVA.editVendeur(${v.id})`) : ""}</td></tr>`).join(""))}`;
    }
    function filterVendeurs() {
        const g = sec("vdRegion").value;
        document.querySelectorAll("#preva_vendeurs tbody tr[data-region]").forEach(tr => { tr.style.display = !g || tr.dataset.region === g ? "" : "none"; });
    }
    async function ficheVendeur(id, ps, pe) {
        ps = ps || monthStart(); pe = pe || monthEnd();
        const [e, sv, mv] = await Promise.all([call("GET", `/api/preva/etat_vendeur?vendeur_id=${id}&start=${ps}&end=${pe}`),
            call("GET", `/api/preva/stock_vendeur?vendeur_id=${id}`), call("GET", `/api/preva/movements?scope=VENDEUR&vendeur_id=${id}&limit=30`)]);
        if (!e) return;
        const v = e.vendeur, c = e.commission;
        modal("Fiche vendeur — " + v.name, `<p><b>Région :</b> ${esc(v.region || "—")} · <b>Téléphone :</b> ${esc(v.phone || "—")} · <b>Statut :</b> ${esc(v.status)}<br>
            <b>Taux de commission :</b> ${num(v.commission_rate)}${c.base_type === "quantite" ? " DH/unité" : " %"} · <b>Base de commission :</b> ${esc(BASE_LABELS[c.base_type])}<br><b>Notes :</b> ${esc(v.notes || "—")}</p>
            <div class="filters"><input type="date" id="fvS" value="${ps}"><input type="date" id="fvE" value="${pe}">${btn("Actualiser", `PREVA.ficheVendeur(${id}, sec('fvS').value, sec('fvE').value)`)}</div>
            <h4>Stock CHR actuel</h4>${table(["Produit", "Quantité"], (sv ? sv.stock : []).map(x => `<tr><td>${esc(x.product_name)}</td><td><b>${num(x.quantity)}</b></td></tr>`).join(""))}
            <h4>Période : charges ${num(e.totals.charges)} · ventes ${num(e.totals.ventes)} · CA HT ${money(e.totals.ca_ht)} · CA TTC ${money(e.ca_ttc)} · <b>Commission ${money(c.montant)} DH</b></h4>
            <h4>Ventes</h4>${table(["Date", "Client", "Produit", "Qté", "Prix CHR", "Total"], e.ventes_detail.map(x => `<tr><td>${esc(x.date)}</td><td>${esc(x.client_name)}</td><td>${esc(x.product_name)}</td><td>${num(x.quantity)}</td><td>${money(x.prix_chr)}</td><td>${money(x.total)}</td></tr>`).join(""))}
            <h4>Charges CHR</h4>${table(["Date", "Produit", "Quantité"], e.charges_detail.map(x => `<tr><td>${esc(x.date)}</td><td>${esc(x.product_name)}</td><td>${num(x.quantity)}</td></tr>`).join(""))}
            <h4>Historique (30 derniers mouvements)</h4>${table(["Date", "Type", "Produit", "Qté", "Document"], (mv ? mv.movements : []).map(x => `<tr><td>${esc(x.date)}</td><td>${esc(x.mtype)}</td><td>${esc(x.product_name)}</td><td>${num(x.quantity)}</td><td>${esc(x.doc_number || "")}</td></tr>`).join(""))}`);
    }
    function editVendeur(id) {
        const v = S.vendeurs.find(x => x.id === id) || { name: "", responsable: "", phone: "", status: "actif", commission_rate: 0, notes: "" };
        modal(id ? "Modifier le vendeur" : "Nouveau vendeur", `<div class="form-group"><label>Nom</label><input id="pvName" value="${esc(v.name)}"></div>
            <div class="form-group"><label>Prénom / personne responsable</label><input id="pvResp" value="${esc(v.responsable || "")}"></div>
            <div class="form-group"><label>Téléphone</label><input id="pvPhone" value="${esc(v.phone || "")}"></div>
            <div class="form-group"><label>Statut</label><select id="pvStatus"><option ${v.status === "actif" ? "selected" : ""}>actif</option><option ${v.status === "inactif" ? "selected" : ""}>inactif</option></select></div>
            <div class="form-group"><label>Taux de commission (voir base dans « État vendeur »)</label><input type="number" step="any" id="pvRate" value="${v.commission_rate}"></div>
            <div class="form-group"><label>Région de couverture commerciale</label><select id="pvRegion"><option value="">—</option>${Object.keys(MA).map(g => `<option ${v.region === g ? "selected" : ""}>${esc(g)}</option>`).join("")}</select><small style="color:#666">Indicative : elle n'empêche jamais de vendre à un client d'une autre province/région.</small></div>
            <div class="form-group"><label>Base de commission</label><select id="pvBase">${Object.keys(BASE_LABELS).map(b => `<option value="${b}" ${(v.commission_base || "ca_ht") === b ? "selected" : ""}>${esc(BASE_LABELS[b])}</option>`).join("")}</select><small style="color:#666">Commission = taux × base, calculée sur les ventes réelles (jamais sur les charges). Ex. CA HT 10 000 DH × 5 % = 500 DH.</small></div>
            <div class="form-group"><label>Notes</label><input id="pvNotes" value="${esc(v.notes || "")}"></div>${btn("Enregistrer", `PREVA.saveVendeur(${id})`, "btn-primary")}`);
    }
    async function saveVendeur(id) {
        const body = { name: sec("pvName").value, responsable: sec("pvResp").value, phone: sec("pvPhone").value, status: sec("pvStatus").value, commission_rate: sec("pvRate").value, notes: sec("pvNotes").value, region: sec("pvRegion").value, commission_base: sec("pvBase").value };
        const r = await call(id ? "PUT" : "POST", id ? `/api/preva/vendeurs/${id}` : "/api/preva/vendeurs", body);
        if (r) { close(); pageVendeurs(); }
    }

    async function pageEtat() {
        await loadRefs(["vendeurs"]);
        const c = await call("GET", "/api/preva/commissions");
        sec("preva_etat").innerHTML = `<div class="section-header"><h2>État mensuel vendeur & Commissions</h2></div>
            <div class="filters"><select id="etV">${optionsVendeurs(true)}</select><input type="date" id="etS" value="${monthStart()}"><input type="date" id="etE" value="${monthEnd()}">
            ${btn("Afficher", "PREVA.showEtat()", "btn-primary")}${btn("🖨 Imprimer", "PREVA.printEtat()")}${canWrite() ? btn("Enregistrer la commission", "PREVA.saveCommission()", "btn-success") : ""}</div>
            <div id="etBody"></div>
            ${canWrite() ? `<h3 style="margin-top:16px">Paramètres</h3><div class="filters"><label>TVA % <input type="number" id="stTva" value="${S.meta.tva_rate}" style="width:70px"></label>
            <label>Base de commission <select id="stBase">${S.meta.commission_bases.map(b => `<option ${b === S.meta.commission_base ? "selected" : ""}>${b}</option>`).join("")}</select></label>
            ${btn("Enregistrer", "PREVA.saveSettings()")}</div><p style="font-size:12px;color:#666">Base par défaut des vendeurs sans base propre (défaut : CA HT). La base se règle aussi vendeur par vendeur dans la fiche « Modifier ». CA HT / CA TTC : taux en % du chiffre d'affaires des ventes CHR réelles de la période. Quantité : montant (DH) par unité vendue.</p>` : ""}
            <h3 style="margin-top:16px">Commissions enregistrées</h3>${table(["Vendeur", "Période", "Total ventes HT", "Base", "Taux", "Commission"], (c ? c.items : []).map(x => `<tr><td>${esc(x.vendeur_name)}</td><td>${esc(x.period_start)} → ${esc(x.period_end)}</td><td>${money(x.total_ventes)}</td><td>${esc(x.base_type)}: ${money(x.base_amount)}</td><td>${num(x.taux)}</td><td><b>${money(x.commission)}</b></td></tr>`).join(""))}`;
        if (S.vendeurs.length) showEtat();
    }
    const etQuery = () => `vendeur_id=${sec("etV").value}&start=${sec("etS").value}&end=${sec("etE").value}`;
    async function showEtat() {
        const r = await call("GET", "/api/preva/etat_vendeur?" + etQuery()); if (!r) return;
        const t = r.totals, c = r.commission;
        const detail = `<p><b>Région du vendeur :</b> ${esc(r.vendeur.region || "—")} · <b>Stock initial :</b> ${num(t.stock_debut)} · <b>Total charges CHR :</b> ${num(t.charges)} · <b>Total ventes CHR :</b> ${num(t.ventes)} · <b>Stock final :</b> ${num(t.stock_final)}<br>
            <b>CA HT :</b> ${money(t.ca_ht)} · <b>CA TTC (TVA ${num(r.tva_rate)} %) :</b> ${money(r.ca_ttc)}</p>
            <h4>Détail des ventes</h4>${table(["Date", "Client", "Produit", "Quantité", "Prix CHR", "Total"], r.ventes_detail.map(x => `<tr><td>${esc(x.date)}</td><td>${esc(x.client_name)}</td><td>${esc(x.product_name)}</td><td>${num(x.quantity)}</td><td>${money(x.prix_chr)}</td><td>${money(x.total)}</td></tr>`).join(""))}
            <h4>Détail des charges</h4>${table(["Date", "Produit", "Quantité"], r.charges_detail.map(x => `<tr><td>${esc(x.date)}</td><td>${esc(x.product_name)}</td><td>${num(x.quantity)}</td></tr>`).join(""))}`;
        sec("etBody").innerHTML = table(["Produit", "Stock début", "Total chargé CHR", "Total vendu CHR", "Stock final", "Prix CHR", "CA HT"],
            r.lines.map(l => `<tr><td>${esc(l.product_name)}</td><td>${num(l.stock_debut)}</td><td>${num(l.charges)}</td><td>${num(l.ventes)}</td><td><b>${num(l.stock_final)}</b></td><td>${money(l.prix_chr)}</td><td>${money(l.ca_ht)}</td></tr>`).join("") +
            `<tr style="font-weight:700"><td>TOTAL</td><td>${num(t.stock_debut)}</td><td>${num(t.charges)}</td><td>${num(t.ventes)}</td><td>${num(t.stock_final)}</td><td></td><td>${money(t.ca_ht)}</td></tr>`) +
            `<p>Stock final = stock début + charges CHR − ventes CHR. <b>Commission</b> (base : ${esc(BASE_LABELS[c.base_type])} = ${money(c.base_amount)}, taux ${num(c.taux)}${c.base_type === "quantite" ? " DH/unité" : " %"}) : <b>${money(c.montant)} DH</b></p>` + detail;
    }
    const printEtat = () => window.open(`/preva/print/etat_vendeur/${sec("etV").value}?start=${sec("etS").value}&end=${sec("etE").value}`, "_blank");
    async function saveCommission() {
        const r = await call("POST", "/api/preva/commissions", { vendeur_id: sec("etV").value, period_start: sec("etS").value, period_end: sec("etE").value });
        if (r) { showToast("Commission enregistrée"); pageEtat(); }
    }
    async function saveSettings() {
        const r = await call("PUT", "/api/preva/settings", { tva_rate: sec("stTva").value, commission_base: sec("stBase").value });
        if (r) { S.meta = (await call("GET", "/api/preva/meta")) || S.meta; showToast("Paramètres enregistrés"); showEtat(); }
    }

    async function pagePrices() {
        const r = await call("GET", "/api/preva/products"); if (!r) return;
        sec("preva_prices").innerHTML = `<div class="section-header"><h2>Prix PREVA — Prix Gros / Prix CHR</h2></div>
            <p style="font-size:12px;color:#666">Prix Gros = opérations GROS uniquement · Prix CHR = ventes CHR uniquement. Aucun prix n'est imposé à l'entrée en stock.</p>
            ${table(["Produit", "Conditionnement", "Prix Gros (HT)", "Prix CHR (HT)", ""], r.products.map(p => `<tr><td>${esc(p.name)}</td><td>${esc(p.packaging || "")}</td>
                <td><input type="number" step="0.01" min="0" id="pg${p.id}" value="${p.prix_gros}" ${canWrite() ? "" : "disabled"} style="width:100px"></td>
                <td><input type="number" step="0.01" min="0" id="pc${p.id}" value="${p.prix_chr}" ${canWrite() ? "" : "disabled"} style="width:100px"></td>
                <td>${canWrite() ? btn("Enregistrer", `PREVA.savePrice(${p.id})`, "btn-primary") : ""}</td></tr>`).join(""))}`;
    }
    async function savePrice(id) {
        const r = await call("PUT", `/api/preva/prices/${id}`, { prix_gros: sec("pg" + id).value, prix_chr: sec("pc" + id).value });
        if (r) showToast(r.warning || "Prix enregistrés", r.warning ? "error" : undefined);
    }

    async function pageClients() {
        await loadRefs(["clients"]);
        sec("preva_clients").innerHTML = `<div class="section-header"><h2>Clients</h2>${canWrite() ? btn("＋ Nouveau client", "PREVA.clientForm('')", "btn-primary") : ""}</div>
            <p style="font-size:12px;color:#666">Les clients VCF sont réutilisés sans doublon ; leur fiche VCF n'est jamais modifiée (seule une fiche complémentaire PREVA est enregistrée). Un client créé ici reste un client PREVA. La localisation du client est indépendante de la région du vendeur.</p>
            <div class="filters"><input id="clQ" placeholder="Rechercher (nom, ville, téléphone, ICE)…" oninput="PREVA.filterClients()">
            <select id="clRegion" onchange="PREVA.filterClients()"><option value="">Toutes les régions</option>${Object.keys(MA).map(g => `<option>${esc(g)}</option>`).join("")}</select>
            <select id="clSource" onchange="PREVA.filterClients()"><option value="">Toutes origines</option><option value="VCF">Clients VCF</option><option value="PREVA">Clients PREVA</option></select></div>
            <div id="clTable"></div>`;
        filterClients();
    }
    function filterClients() {
        const q = (sec("clQ").value || "").toLowerCase(), g = sec("clRegion").value, o = sec("clSource").value;
        const list = S.clients.filter(c => (!g || c.region === g) && (!o || c.source === o) &&
            (!q || [c.name, c.city, c.phone, c.ice, c.province, c.email].some(x => (x || "").toLowerCase().includes(q))));
        sec("clTable").innerHTML = table(["Nom / Raison sociale", "Téléphone", "Région", "Province / Préfecture", "Ville / Commune", "ICE", "Origine", ""], list.map(c => `<tr><td>${esc(c.name)}</td><td>${esc(c.phone || "")}</td><td>${esc(c.region || "")}</td><td>${esc(c.province || "")}</td><td>${esc(c.city || "")}</td><td>${esc(c.ice || "")}</td>
            <td>${c.source === "VCF" ? "Client VCF (partagé)" : "Créé depuis PREVA"}</td><td>${btn("Fiche", `PREVA.clientForm('${c.key}', true)`)} ${canWrite() ? btn("Modifier", `PREVA.clientForm('${c.key}')`) : ""}</td></tr>`).join(""));
    }
    function provinceOptions() {
        const g = sec("cfRegion").value, list = g ? (MA[g] || []) : [].concat(...Object.values(MA));
        sec("cfProvList").innerHTML = list.map(p => `<option value="${esc(p)}">`).join("");
    }
    function clientForm(key, readonly) {
        const c = S.clients.find(x => x.key === key) || { name: "", phone: "", region: "", province: "", city: "", address: "", ice: "", email: "", notes: "", source: "PREVA" };
        const ro = readonly ? "disabled" : "", vcf = c.source === "VCF";
        const f = (id, label, val, extra) => `<div class="form-group"><label>${label}</label><input id="${id}" value="${esc(val || "")}" ${ro} ${extra || ""}></div>`;
        modal(readonly ? "Fiche client" : (key ? "Modifier le client" : "Nouveau client"), `${f("cfName", "Nom / Raison sociale", c.name, vcf ? "disabled" : "")}${f("cfPhone", "Téléphone", c.phone)}
            <div class="form-group"><label>Région</label><select id="cfRegion" ${ro} onchange="PREVA.provinceOptions()"><option value="">—</option>${Object.keys(MA).map(g => `<option ${c.region === g ? "selected" : ""}>${esc(g)}</option>`).join("")}</select></div>
            <div class="form-group"><label>Province / Préfecture</label><input id="cfProvince" list="cfProvList" value="${esc(c.province || "")}" ${ro}><datalist id="cfProvList"></datalist></div>
            ${f("cfCity", "Ville / Commune", c.city)}${f("cfAddress", "Adresse", c.address)}${f("cfIce", "ICE", c.ice)}${f("cfEmail", "Email", c.email)}${f("cfNotes", "Notes", c.notes)}
            ${vcf ? '<p style="font-size:12px;color:#666">Client VCF : la fiche VCF reste inchangée ; ces informations sont enregistrées uniquement côté PREVA.</p>' : ""}
            ${readonly ? "" : btn("Enregistrer", `PREVA.saveClient('${key || ""}')`, "btn-primary")}`);
        provinceOptions();
    }
    async function saveClient(key) {
        const body = { name: sec("cfName").value, phone: sec("cfPhone").value, region: sec("cfRegion").value, province: sec("cfProvince").value, city: sec("cfCity").value,
            address: sec("cfAddress").value, ice: sec("cfIce").value, email: sec("cfEmail").value, notes: sec("cfNotes").value };
        const r = key ? await call("PUT", `/api/preva/clients/${key}`, body) : await call("POST", "/api/preva/clients", body);
        if (r) { close(); showToast("Client enregistré"); pageClients(); }
    }

    async function pageMov() {
        const r = await call("GET", "/api/preva/movements?limit=300"); if (!r) return;
        sec("preva_mov").innerHTML = `<div class="section-header"><h2>Traçabilité des mouvements PREVA</h2></div>
            ${table(["Date", "Type", "Stock", "Produit", "Qté", "Avant → Après", "Document", "Vendeur", "GROS/CHR", "Prix", "Utilisateur"], r.movements.map(m => `<tr><td>${esc(m.date)}</td><td>${esc(m.mtype)}</td><td>${esc(m.scope)}</td><td>${esc(m.product_name)}</td>
                <td style="color:${m.quantity < 0 ? "#c7352b" : "#176e46"}">${m.quantity > 0 ? "+" : ""}${num(m.quantity)}</td><td>${num(m.qty_before)} → ${num(m.qty_after)}</td><td>${esc(m.doc_number || "")}</td>
                <td>${m.vendeur_id ? (S.vendeurs.find(v => v.id === m.vendeur_id) || {}).name || m.vendeur_id : ""}</td><td>${esc(m.sale_type || "")}</td><td>${m.unit_price ? money(m.unit_price) : ""}</td><td>${esc(m.created_by || "")}</td></tr>`).join(""))}`;
    }

    // ───────── État des règlements vendeurs + Tableau de bord (lecture des mêmes données serveur) ─────────
    const ETAT_STYLE = { "Soldé": ["#176e46", "#e6f4ec"], "Partiel": ["#9a5b00", "#fff3df"], "À régler": ["#c7352b", "#fdeceb"], "Sans objet": ["#666", "#eee"] };
    const etatBadge = (e) => { const [c, b] = ETAT_STYLE[e] || ETAT_STYLE["Sans objet"]; return `<span style="display:inline-block;padding:2px 9px;border-radius:10px;font-size:12px;font-weight:600;color:${c};background:${b}">${esc(e)}</span>`; };
    const typeBadge = (t) => t === "GROS" ? `<span style="display:inline-block;padding:1px 8px;border-radius:4px;font-size:12px;font-weight:700;border:1px solid #1a472a;color:#1a472a">GROS</span>`
        : t === "CHR" ? `<span style="display:inline-block;padding:1px 8px;border-radius:4px;font-size:12px;font-weight:700;border:1px solid #3b5a75;color:#3b5a75;background:#eef3f7">CHR</span>` : `<span style="color:#888">—</span>`;
    const dh = (v) => `${money(v)} DH`;
    const qstr = (o) => Object.entries(o).filter(([, v]) => v !== "" && v != null).map(([k, v]) => `${k}=${encodeURIComponent(v)}`).join("&");
    const card = (t, v, sub) => `<div style="flex:1;min-width:150px;border:1px solid #e0e0e0;border-radius:8px;padding:10px 12px;background:#fff"><div style="font-size:12px;color:#666">${t}</div><div style="font-size:22px;font-weight:700;color:#1a472a">${v}</div>${sub ? `<div style="font-size:11px;color:#888">${sub}</div>` : ""}</div>`;
    const hasRegl = () => typeof hasModule === "function" && hasModule("preva_reglements");
    const R = { start: null, end: null, type: "", vendeur_id: "", region: "" };
    const T = { period: "month", start: "", end: "", type: "" };
    let tdbChart = null;

    async function pageRegl() {
        if (!hasRegl()) { sec("preva_regl").innerHTML = `<p style="padding:20px">Accès non autorisé.</p>`; return; }
        R.start = R.start || monthStart(); R.end = R.end || monthEnd();
        const r = await call("GET", "/api/preva/reglements_vendeurs?" + qstr(R)); if (!r) return;
        const regions = [...new Set(S.vendeurs.map(v => v.region).filter(Boolean))];
        const t = r.totals;
        sec("preva_regl").innerHTML = `<div class="section-header"><h2>État des règlements vendeurs</h2>${canWrite() ? btn("＋ Nouvelle remise", "PREVA.newRemise()", "btn-primary") : ""}</div>
            <p style="font-size:12px;color:#666;margin:0 0 8px">Situation financière uniquement (indépendante du stock vendeur). Reste à remettre = encaissé − remis à PREVA. Montants HT.</p>
            <div class="filters" style="display:flex;gap:8px;flex-wrap:wrap;align-items:end;margin-bottom:10px">
              <label>Du<br><input type="date" id="rgS" value="${R.start}"></label><label>Au<br><input type="date" id="rgE" value="${R.end}"></label>
              <label>Type<br><select id="rgT"><option value="">Tous</option><option ${R.type === "GROS" ? "selected" : ""}>GROS</option><option ${R.type === "CHR" ? "selected" : ""}>CHR</option></select></label>
              <label>Vendeur<br><select id="rgV"><option value="">Tous</option>${S.vendeurs.map(v => `<option value="${v.id}" ${String(R.vendeur_id) === String(v.id) ? "selected" : ""}>${esc(v.name)}</option>`).join("")}</select></label>
              <label>Région<br><select id="rgR"><option value="">Toutes</option>${regions.map(x => `<option ${R.region === x ? "selected" : ""}>${esc(x)}</option>`).join("")}</select></label>
              ${btn("Afficher", "PREVA.applyRegl()", "btn-primary")}</div>
            <div style="display:flex;gap:10px;flex-wrap:wrap;margin-bottom:12px">${card("Ventes", dh(t.ventes))}${card("Encaissé", dh(t.encaisse))}${card("Remis à PREVA", dh(t.remis))}${card("Reste à remettre", dh(t.reste))}</div>
            ${table(["Vendeur", "Type", "Ventes", "Encaissé", "Remis à PREVA", "Reste à remettre", "État"], r.rows.map(x => `<tr style="cursor:pointer" onclick="PREVA.fiche(${x.vendeur_id},'${x.type === "—" ? "" : x.type}')">
                <td><b>${esc(x.vendeur)}</b></td><td>${typeBadge(x.type)}</td><td style="text-align:right">${money(x.ventes)}</td><td style="text-align:right">${money(x.encaisse)}</td>
                <td style="text-align:right">${money(x.remis)}</td><td style="text-align:right"><b>${money(x.reste)}</b></td><td>${etatBadge(x.etat)}</td></tr>`).join(""))}`;
    }
    function applyRegl() {
        Object.assign(R, { start: sec("rgS").value, end: sec("rgE").value, type: sec("rgT").value, vendeur_id: sec("rgV").value, region: sec("rgR").value });
        pageRegl();
    }

    async function fiche(vid, type) {
        const r = await call("GET", `/api/preva/reglements_vendeurs/${vid}?` + qstr({ start: R.start, end: R.end, type: type || R.type })); if (!r) return;
        const v = r.vendeur, t = r.totals;
        modal(`Règlements — ${v.name}`, `<div style="display:flex;gap:18px;flex-wrap:wrap;margin-bottom:8px;font-size:13px">
              <div><b>Région :</b> ${esc(v.region || "—")}</div><div><b>Téléphone :</b> ${esc(v.phone || "—")}</div><div><b>Type :</b> ${esc(r.type)}</div>
              <div><b>Période :</b> ${esc(r.period_start || "…")} → ${esc(r.period_end || "…")}</div></div>
            <div style="display:flex;gap:10px;flex-wrap:wrap;margin-bottom:10px">${card("Total des ventes", dh(t.ventes))}${card("Total encaissé", dh(t.encaisse))}${card("Total remis à PREVA", dh(t.remis))}${card("Reste à remettre", dh(t.reste), etatBadge(r.etat))}</div>
            ${canWrite() ? btn("＋ Enregistrer une remise", `PREVA.newRemise(${v.id},'${type || ""}')`, "btn-primary") : ""}
            <h3 style="margin:12px 0 4px">Opérations</h3>
            ${table(["Date", "Type", "Client", "Produit", "Document", "Montant", "Encaissé", "Remis*", "Reste", "Mode de règlement"], r.operations.map(o => `<tr><td>${esc(o.date)}</td><td>${typeBadge(o.type)}</td><td>${esc(o.client || "")}</td>
                <td>${esc(o.produits)}</td><td>${esc(o.document)}</td><td style="text-align:right">${money(o.montant)}</td><td style="text-align:right">${money(o.encaisse)}</td><td style="text-align:right">${money(o.remis)}</td>
                <td style="text-align:right">${money(o.reste)}</td><td>${esc(o.mode_reglement || o.mode_paiement || "")}</td></tr>`).join(""))}
            <p style="font-size:11px;color:#888">* Remises imputées aux opérations les plus anciennes d'abord (indicatif ; les totaux ne dépendent pas de cette imputation).</p>
            <h3 style="margin:12px 0 4px">Remises à PREVA</h3>
            ${table(["Date", "Type", "Montant", "Mode", "Référence", "Commentaire", "Saisi par", "Statut", ""], r.remises.map(x => `<tr><td>${esc(x.date)}</td><td>${typeBadge(x.sale_type)}</td><td style="text-align:right">${money(x.amount)}</td>
                <td>${esc(x.mode_reglement)}</td><td>${esc(x.reference || "")}</td><td>${esc(x.notes || "")}</td><td>${esc(x.created_by || "")}</td><td>${badge(x.status)}</td>
                <td>${canWrite() && x.status === "Validé" ? btn("Annuler", `PREVA.cancelRemise(${x.id},${v.id},'${type || ""}')`, "btn-danger") : ""}</td></tr>`).join(""))}`);
    }

    function newRemise(vid, type) {
        modal("Nouvelle remise du vendeur à PREVA", `<p style="font-size:12px;color:#666">Une remise est un mouvement financier : elle ne touche ni le stock ni les ventes.</p>
            <div class="form-row"><div class="form-group"><label>Vendeur</label><select id="rmV">${optionsVendeurs(true)}</select></div>
            <div class="form-group"><label>Type</label><select id="rmT"><option ${type === "GROS" ? "selected" : ""}>GROS</option><option ${type === "CHR" ? "selected" : ""}>CHR</option></select></div></div>
            <div class="form-row"><div class="form-group"><label>Date</label><input type="date" id="rmD" value="${today()}"></div>
            <div class="form-group"><label>Montant (DH)</label><input type="number" id="rmA" min="0" step="0.01"></div>
            <div class="form-group"><label>Mode</label><select id="rmM">${optionsModes(["Espèces", "Chèque", "Virement", "Autre"])}</select></div></div>
            <div class="form-group"><label>Référence</label><input id="rmRef"></div><div class="form-group"><label>Commentaire</label><input id="rmN"></div>
            <div style="margin-top:10px">${btn("Enregistrer", "PREVA.saveRemise()", "btn-primary")}</div>`);
        if (vid) sec("rmV").value = String(vid);
    }
    async function saveRemise() {
        const r = await call("POST", "/api/preva/remises", { vendeur_id: sec("rmV").value, sale_type: sec("rmT").value, date: sec("rmD").value, amount: sec("rmA").value,
            mode_reglement: sec("rmM").value, reference: sec("rmRef").value, notes: sec("rmN").value });
        if (r) { close(); showToast("Remise enregistrée"); pageRegl(); }
    }
    async function cancelRemise(id, vid, type) {
        const reason = prompt("Motif d'annulation (obligatoire) :"); if (!reason) return;
        const r = await call("POST", `/api/preva/remises/${id}/cancel`, { reason });
        if (r) { showToast("Remise annulée (trace conservée)"); fiche(vid, type); pageRegl(); }
    }

    async function pageTdb() {
        const r = await call("GET", "/api/preva/tableau_bord?" + qstr(T)); if (!r) return;
        const k = r.kpi, st = r.stock, rg = r.reglements;
        const canRegl = hasRegl();
        sec("preva_tdb").innerHTML = `<div class="section-header"><h2>Tableau de bord PREVA</h2></div>
            <div class="filters" style="display:flex;gap:8px;flex-wrap:wrap;align-items:end;margin-bottom:12px">
              <label>Période<br><select id="tdP">${[["today", "Aujourd'hui"], ["week", "Cette semaine"], ["month", "Ce mois"], ["year", "Cette année"], ["custom", "Personnalisée"]].map(([v, l]) => `<option value="${v}" ${T.period === v ? "selected" : ""}>${l}</option>`).join("")}</select></label>
              <label ${T.period === "custom" ? "" : 'style="display:none"'} id="tdCust">Du<br><input type="date" id="tdS" value="${T.start || r.period_start}"> Au <input type="date" id="tdE" value="${T.end || r.period_end}"></label>
              <label>Type<br><select id="tdT"><option value="">Tous</option><option ${T.type === "GROS" ? "selected" : ""}>GROS</option><option ${T.type === "CHR" ? "selected" : ""}>CHR</option></select></label>
              ${btn("Afficher", "PREVA.applyTdb()", "btn-primary")}<span style="font-size:12px;color:#666">${esc(r.period_start)} → ${esc(r.period_end)}</span></div>
            <div style="display:flex;gap:10px;flex-wrap:wrap;margin-bottom:10px">${card("Chiffre d'affaires", dh(k.ca), "HT")}${card("CA GROS", dh(k.ca_gros))}${card("CA CHR", dh(k.ca_chr))}${card("Encaissements", dh(k.encaissements))}</div>
            <div style="display:flex;gap:10px;flex-wrap:wrap;margin-bottom:16px">${card("Remises vendeurs", dh(k.remises))}${card("Reste à remettre", dh(k.reste_a_remettre))}${card("Vendeurs actifs", k.vendeurs_actifs)}${card("Clients actifs", k.clients_actifs)}</div>
            <h3>Ventes</h3><p style="font-size:13px;margin:2px 0 6px">${k.nb_ventes} vente(s) — GROS : <b>${dh(k.ca_gros)}</b> — CHR : <b>${dh(k.ca_chr)}</b></p>
            ${r.evolution.length ? `<div style="max-width:760px;height:220px"><canvas id="tdChart"></canvas></div>` : `<p style="color:#888">Aucune vente sur la période.</p>`}
            <h3 style="margin-top:16px">Vendeurs</h3>
            ${table(["Vendeur", "Type", "CA", "Encaissé", "Remis", "Reste à remettre", "État"], r.vendeurs.map(x => `<tr><td>${esc(x.vendeur)}</td><td>${typeBadge(x.type)}</td><td style="text-align:right">${money(x.ventes)}</td>
                <td style="text-align:right">${money(x.encaisse)}</td><td style="text-align:right">${money(x.remis)}</td><td style="text-align:right"><b>${money(x.reste)}</b></td><td>${etatBadge(x.etat)}</td></tr>`).join(""))}
            <h3 style="margin-top:16px">Stock PREVA</h3>
            <div style="display:flex;gap:10px;flex-wrap:wrap;margin-bottom:8px">${card("Quantité disponible", num(st.total))}${card("Valeur (Prix Gros)", dh(st.valeur_prix_gros))}</div>
            <div style="display:flex;gap:18px;flex-wrap:wrap"><div style="flex:1;min-width:260px"><b>Stock faible</b>${table(["Produit", "Stock", "Seuil"], st.stock_faible.map(p => `<tr><td>${esc(p.name)}</td><td>${num(p.qty)}</td><td>${num(p.seuil)}</td></tr>`).join(""))}</div>
              <div style="flex:1;min-width:260px"><b>Produits les plus sortis</b>${table(["Produit", "Sorti"], st.plus_sortis.map(p => `<tr><td>${esc(p.product_name)}</td><td>${num(p.sorti)}</td></tr>`).join(""))}</div></div>
            ${canRegl ? `<h3 style="margin-top:16px">Règlements vendeurs</h3><div style="display:flex;gap:10px;flex-wrap:wrap">${card("Total à remettre", dh(rg.a_remettre))}${card("Total remis", dh(rg.remis))}${card("Total restant", dh(rg.reste))}
              ${card("Soldés", rg.soldes)}${card("Partiels", rg.partiels)}${card("À régler", rg.a_regler)}</div>` : ""}`;
        const sel = sec("tdP"); if (sel) sel.onchange = () => { sec("tdCust").style.display = sel.value === "custom" ? "" : "none"; };
        if (tdbChart) { tdbChart.destroy(); tdbChart = null; }
        if (r.evolution.length && window.Chart && sec("tdChart")) {
            tdbChart = new Chart(sec("tdChart"), { type: "bar", data: { labels: r.evolution.map(e => e.label), datasets: [
                { label: "GROS", data: r.evolution.map(e => e.gros), backgroundColor: "#1a472a" }, { label: "CHR", data: r.evolution.map(e => e.chr), backgroundColor: "#7f9fb8" }] },
                options: { responsive: true, maintainAspectRatio: false, scales: { x: { stacked: true }, y: { stacked: true, beginAtZero: true } }, plugins: { legend: { position: "bottom" } } } });
        }
    }
    function applyTdb() {
        T.period = sec("tdP").value; T.type = sec("tdT").value;
        T.start = T.period === "custom" ? sec("tdS").value : ""; T.end = T.period === "custom" ? sec("tdE").value : "";
        pageTdb();
    }

    const LOADERS = { preva_dashboard: pageDashboard, preva_bc: pageBC, preva_charges: pageCharges, preva_ventes: pageVentes, preva_factures: pageFactures,
        preva_vendeurs: pageVendeurs, preva_etat: pageEtat, preva_prices: pagePrices, preva_clients: pageClients, preva_mov: pageMov, preva_tdb: pageTdb, preva_regl: pageRegl };

    async function load(section) {
        if (PERM[section] && !hasModule(PERM[section])) { sec(section).innerHTML = `<p style="padding:20px">Accès non autorisé.</p>`; return; }
        if (!S.meta) { S.meta = await call("GET", "/api/preva/meta"); if (!S.meta) return; }
        if (!S.vendeurs.length) await loadRefs(["vendeurs"]);
        if (LOADERS[section]) LOADERS[section]();
    }

    async function cancel(kind, id) {
        const reason = prompt("Motif d'annulation (obligatoire) :"); if (!reason) return;
        const r = await call("POST", `/api/preva/${kind}/${id}/cancel`, { reason });
        if (r) { showToast("Annulé — mouvements inverses enregistrés"); const cur = document.querySelector(".section.active"); if (cur) load(cur.id); }
    }

    // ── Environnement VCF / PREVA ──
    function setEnv(env) {
        S.env = env;
        const preva = env === "preva";
        document.querySelectorAll(".main-nav > *").forEach(el => { if (el.id !== "prevaNav") el.style.display = preva ? "none" : ""; });
        sec("prevaNav").style.display = preva ? "" : "none";
        document.querySelectorAll(".env-btn").forEach(b => b.classList.toggle("active", b.dataset.env === env));
        document.querySelector(".header-left h1").textContent = preva ? "PREVA" : "V.C.F";
        document.querySelector(".header-left .subtitle").textContent = preva ? "PREVA Distribution" : "Vinaigrerie Continentale de Fès";
        document.body.classList.toggle("env-preva", preva);
        if (preva) showSection(S.firstPage || "preva_tdb");
        else showSection(typeof hasModule === "function" && hasModule("dashboard") ? "dashboard" : (firstAccessibleSection() || "dashboard"));
    }

    function init() {
        if (!hasAny(...Object.values(PERM))) return;   // refus par défaut : aucun élément PREVA sans au moins une des 12 permissions
        const nav = document.querySelector(".main-nav"), main = document.querySelector(".main-content");
        const wrap = document.createElement("div");
        wrap.id = "prevaNav"; wrap.style.display = "none"; wrap.className = "preva-nav";
        const pages = PAGES.filter(p => hasModule(PERM[p[0]]));
        S.firstPage = pages.length ? pages[0][0] : null;
        wrap.innerHTML = pages.map(p => `<button class="nav-btn" data-env="preva" data-section="${p[0]}">${p[1]}</button>`).join("");
        nav.appendChild(wrap);
        pages.forEach(p => { const s = document.createElement("section"); s.id = p[0]; s.className = "section"; main.appendChild(s); });
        const sw = document.createElement("div");
        sw.className = "env-switch";
        sw.innerHTML = `<button class="env-btn active" data-env="vcf">VCF</button><button class="env-btn" data-env="preva">PREVA</button>`;
        sw.addEventListener("click", (e) => { const b = e.target.closest(".env-btn"); if (b && b.dataset.env !== S.env) setEnv(b.dataset.env); });
        document.querySelector(".header-left").appendChild(sw);
    }

    function goto(section) {            // utilisé par les notifications : n'ouvre que si la permission du module est détenue
        if (!PERM[section] || !hasModule(PERM[section])) { showToast("Accès non autorisé", "error"); return; }
        if (S.env !== "preva") setEnv("preva");
        showSection(section);
    }
    function leave() { if (S.env === "preva") { S.env = "vcf"; setEnvQuiet(); } }
    function setEnvQuiet() {            // revient à l'environnement VCF sans changer de section (la section cible est ouverte ensuite)
        const nav = sec("prevaNav");
        document.querySelectorAll(".main-nav > *").forEach(el => { if (el.id !== "prevaNav") el.style.display = ""; });
        if (nav) nav.style.display = "none";
        document.querySelectorAll(".env-btn").forEach(b => b.classList.toggle("active", b.dataset.env === "vcf"));
        document.querySelector(".header-left h1").textContent = "V.C.F";
        document.querySelector(".header-left .subtitle").textContent = "Vinaigrerie Continentale de Fès";
        document.body.classList.remove("env-preva");
    }
    window.PREVA = { newInter, addInterLine, recalcInter, saveInter, receiveInter, approValider, approRefuser, approRefuserOk, approReglement, approReglementOk, approHistorique, approReglementAnnuler, goto, leave, applyRegl, fiche, newRemise, saveRemise, cancelRemise, applyTdb, init, load, close, addLine, newBC, saveBC, newCharge, saveCharge, toggleClient, createClientInline, genBL, genFactureGros, saveFactureGros,
        newVente, saveVente, refreshVendeurStock, addVenteLine, newFactureCHR, saveFactureCHR, reglements, saveReglement, delReglement, editVendeur, saveVendeur, ficheVendeur, filterVendeurs, clientForm, saveClient, provinceOptions, filterClients,
        showEtat, printEtat, saveCommission, saveSettings, savePrice, cancel, print: (doc, id) => window.open(`/preva/print/${doc}/${id}`, "_blank") };
})();

// Salariés à salaire fixe (Masse salariale) — interface. Tous les calculs, validations et contrôles de permissions sont
// faits côté SERVEUR (fixed_payroll.py) ; ici : saisie, affichage, impression (bulletin A4 généré par le serveur).
(function () {
    "use strict";
    const $ = id => document.getElementById(id);
    const has = p => currentRole === "admin" || (currentPermissions || []).includes(p);
    // Permission unique « Masse salariale — Salaire fixe mensuel » (salaries_fixed), indépendante de « Salaire horaire » (salaries_hourly)
    const FIXED = "salaries_fixed";
    const anyFixed = () => has(FIXED);
    const money = v => (parseFloat(v) || 0).toLocaleString("fr-FR", { minimumFractionDigits: 2, maximumFractionDigits: 2 }).replace(/[\u202f\u00a0]/g, " ") + " DH";
    const curMonth = () => todayISO().slice(0, 7);
    let inited = false, tab = "hourly", sub = "fiches", emps = [], kinds = {}, slips = [];

    function toggleHeaderButtons(show) {
        ["btnAddEmployee", "btnAddSalaryRecord", "btnPrintPayroll"].forEach(i => { const b = $(i); if (b) b.style.display = show ? "" : "none"; });
    }

    function setTab(t) {
        tab = t;
        $("salHourlyPane").style.display = t === "hourly" ? "" : "none";
        $("salFixedPane").style.display = t === "fixed" ? "" : "none";
        document.querySelectorAll("#salTabs .fx-tab").forEach(b => b.classList.toggle("active", b.dataset.salTab === t));
        toggleHeaderButtons(t === "hourly");
        if (t === "fixed") setSub(sub);
    }

    function setSub(s) {
        sub = s;
        ["fiches", "presences", "paie", "params"].forEach(k => { $("fx" + k[0].toUpperCase() + k.slice(1)).style.display = k === s ? "" : "none"; });
        document.querySelectorAll(".fx-sub").forEach(b => b.classList.toggle("active", b.dataset.fx === s));
        if (s === "fiches") loadEmps();
        else if (s === "presences") loadAttendanceScreen();
        else if (s === "paie") loadSlips();
        else loadParams();
    }

    function init() {
        if (inited) return; inited = true;
        document.querySelectorAll("#salTabs .fx-tab").forEach(b => b.addEventListener("click", () => setTab(b.dataset.salTab)));
        document.querySelectorAll(".fx-sub").forEach(b => b.addEventListener("click", () => setSub(b.dataset.fx)));
        $("btnFxNewEmp").addEventListener("click", () => openEmp(null));
        $("btnFxNewEmp").style.display = "";
        $("fxShowInactive").addEventListener("change", renderEmps);
        $("formFixedEmp").addEventListener("submit", saveEmp);
        $("btnFxAttLoad").addEventListener("click", loadAttendance);
        $("fxAttEmp").addEventListener("change", loadAttendance);
        $("fxAttMonth").addEventListener("change", loadAttendance);
        $("btnFxAttAdd").addEventListener("click", addAttendance);
        $("fxAttForm").style.display = "";
        $("fxPayMonth").value = curMonth();
        $("fxAttMonth").value = curMonth();
        $("fxPayMonth").addEventListener("change", loadSlips);
        $("btnFxCalc").addEventListener("click", calculate);
        $("btnFxCalc").style.display = "";
        $("btnFxPrintAll").style.display = "";
        $("btnFxPrintAll").addEventListener("click", () => window.open(`/fixed_payroll/print?period=${$("fxPayMonth").value}&auto=1`, "_blank"));
        $("fxParamsForm").addEventListener("submit", saveParams);
    }

    // ── Point d'entrée (appelé à l'ouverture de « Masse Salariale ») ──
    function open() {
        init();
        const both = hasModule("salaries_hourly") && anyFixed();
        $("salTabs").style.display = both ? "" : "none";
        if (!anyFixed()) { setTab("hourly"); return; }
        if (!hasModule("salaries_hourly")) { setTab("fixed"); return; }
        setTab(tab);
    }

    // ── Fiches ──
    async function loadEmps() {
        const d = await apiGet("/api/fixed/employees");
        if (!d || !d.success) { showToast((d && d.error) || "Erreur de chargement", "error"); return; }
        emps = d.employees;
        renderEmps();
    }
    function renderEmps() {
        const all = $("fxShowInactive").checked;
        $("fxEmpBody").innerHTML = emps.filter(e => all || e.active).map(e => `<tr>
            <td>${escapeHtml(e.matricule || "-")}</td><td>${escapeHtml(e.full_name)}</td><td>${escapeHtml(e.position || "-")}</td>
            <td>${formatDate(e.hire_date)}</td><td>${money(e.base_salary)}</td>
            <td>${e.active ? "Actif" : "Désactivé"}</td>
            <td class="actions-cell"><button class="btn btn-sm btn-secondary" onclick="FIXED_PAYROLL.editEmp(${e.id})">Modifier</button></td></tr>`).join("")
            || `<tr><td colspan="7" class="empty-state">Aucun salarié à salaire fixe</td></tr>`;
    }
    const F = { fxeMatricule: "matricule", fxeName: "full_name", fxeCin: "cin", fxeBirth: "birth_date", fxePhone: "phone", fxeAddress: "address",
        fxeHire: "hire_date", fxePosition: "position", fxeDept: "department", fxeStatus: "status", fxeCnss: "cnss_number", fxeAmo: "amo_info",
        fxeCimr: "cimr_info", fxePay: "payment_info", fxeBase: "base_salary", fxeTransport: "transport_allowance", fxeMeal: "meal_allowance",
        fxeOther: "other_allowance", fxeOtherLabel: "other_allowance_label" };
    function openEmp(id) {
        $("formFixedEmp").reset(); $("fxeId").value = id || "";
        const e = id ? emps.find(x => x.id === id) : null;
        $("modalFixedEmpTitle").textContent = e ? "Modifier la fiche" : "Nouveau salarié à salaire fixe";
        Object.entries(F).forEach(([el, k]) => { $(el).value = e && e[k] !== null && e[k] !== undefined ? e[k] : ""; });
        $("fxeActive").checked = e ? !!e.active : true;
        $("fxeActiveRow").style.display = e ? "flex" : "none";
        openModal("modalFixedEmp");
    }
    async function saveEmp(ev) {
        ev.preventDefault();
        const id = $("fxeId").value, body = {};
        Object.entries(F).forEach(([el, k]) => { body[k] = $(el).value; });
        body.active = $("fxeActive").checked ? 1 : 0;
        const d = id ? await apiPut(`/api/fixed/employees/${id}`, body) : await apiPost("/api/fixed/employees", body);
        if (d && d.success) { showToast("Fiche enregistrée"); closeModal("modalFixedEmp"); loadEmps(); }
        else showToast((d && d.error) || "Erreur", "error");
    }

    // ── Présences / absences ──
    async function loadAttendanceScreen() {
        const d = await apiGet("/api/fixed/employees/basic");
        emps = (d && d.employees) || [];
        const keep = $("fxAttEmp").value;
        $("fxAttEmp").innerHTML = emps.filter(e => e.active).map(e => `<option value="${e.id}">${escapeHtml((e.matricule ? e.matricule + " — " : "") + e.full_name)}</option>`).join("");
        if (keep) $("fxAttEmp").value = keep;
        loadAttendance();
    }
    async function loadAttendance() {
        const eid = $("fxAttEmp").value, m = $("fxAttMonth").value;
        if (!eid || !m) { $("fxAttBody").innerHTML = `<tr><td colspan="4" class="empty-state">Choisir un salarié et un mois</td></tr>`; return; }
        const d = await apiGet(`/api/fixed/attendance?employee_id=${eid}&period=${m}`);
        if (!d || !d.success) { showToast((d && d.error) || "Erreur", "error"); return; }
        kinds = d.kinds;
        if (!$("fxAttKind").options.length) {
            $("fxAttKind").innerHTML = `<option value="">— Nature (obligatoire) —</option>` + Object.entries(kinds).map(([k, v]) => `<option value="${k}">${escapeHtml(v)}</option>`).join("");
        }
        $("fxAttBody").innerHTML = d.attendance.map(a => `<tr><td>${formatDate(a.att_date)}</td><td>${escapeHtml(kinds[a.kind] || a.kind)}</td><td>${escapeHtml(a.note || "")}</td>
            <td>${!d.closed ? `<button class="btn btn-sm btn-danger" onclick="FIXED_PAYROLL.delAtt(${a.id})">✕</button>` : ""}</td></tr>`).join("")
            || `<tr><td colspan="4" class="empty-state">Aucune absence ni journée particulière saisie</td></tr>`;
        $("fxAttUnpaid").textContent = d.unpaid_days + (d.closed ? " (bulletin clôturé)" : "");
    }
    async function addAttendance() {
        const body = { employee_id: $("fxAttEmp").value, date: $("fxAttDate").value, end_date: $("fxAttEnd").value, kind: $("fxAttKind").value, note: $("fxAttNote").value };
        if (!body.kind) { showToast("Choisir la nature de la journée", "error"); return; }
        const d = await apiPost("/api/fixed/attendance", body);
        if (d && d.success) { showToast(`${d.added} jour(s) enregistré(s)`); $("fxAttNote").value = ""; $("fxAttEnd").value = ""; loadAttendance(); }
        else showToast((d && d.error) || "Erreur", "error");
    }
    async function delAtt(id) {
        if (!confirm("Supprimer cette saisie ?")) return;
        const d = await apiDelete(`/api/fixed/attendance/${id}`);
        if (d && d.success) loadAttendance(); else showToast((d && d.error) || "Erreur", "error");
    }

    // ── Paie du mois ──
    const badge = s => `<span class="badge ${s === "Clôturé" ? "badge-validated" : s === "À vérifier" ? "badge-pending" : "badge-draft"}">${escapeHtml(s)}</span>`;
    async function loadSlips() {
        const m = $("fxPayMonth").value;
        if (!m) return;
        const d = await apiGet(`/api/fixed/payslips?period=${m}`);
        if (!d || !d.success) { slips = []; $("fxPayBody").innerHTML = `<tr><td colspan="9" class="empty-state">${escapeHtml((d && d.error) || "Erreur")}</td></tr>`; return; }
        slips = d.payslips;
        $("fxPayBody").innerHTML = slips.map(s => {
            const closed = s.status === "Clôturé";
            const irCell = !closed
                ? `<input type="number" class="fx-ir" id="fxir${s.id}" min="0" step="0.01" value="${s.ir_amount === null ? "" : s.ir_amount}" placeholder="0,00"> <button class="btn btn-sm btn-secondary" onclick="FIXED_PAYROLL.saveIr(${s.id})">OK</button>`
                : (s.ir_amount === null ? "non saisi" : money(s.ir_amount));
            return `<tr><td>${escapeHtml(s.full_name)}</td><td>${s.unpaid_days}</td><td>${money(s.gross)}</td><td>${money(s.cnss_amount)}</td><td>${money(s.amo_amount)}</td>
                <td>${irCell}</td><td><b>${money(s.net_pay)}</b>${s.ir_missing ? " <small>(provisoire)</small>" : ""}</td>
                <td>${badge(s.status)}${s.stale ? ` <small title="Fiche, absences ou paramètres modifiés depuis le calcul">⚠ à recalculer</small>` : ""}</td>
                <td class="actions-cell"><button class="btn btn-sm btn-secondary" onclick="FIXED_PAYROLL.recap(${s.id})">Récapitulatif</button>
                <button class="btn btn-sm btn-secondary" onclick="FIXED_PAYROLL.print(${s.id})">🖨 Bulletin</button></td></tr>`;
        }).join("") || `<tr><td colspan="9" class="empty-state">Aucun bulletin pour ce mois — utiliser « Calculer la paie du mois »</td></tr>`;
        $("fxPayTotal").textContent = money(slips.reduce((t, s) => t + (s.net_pay || 0), 0));
    }
    async function calculate() {
        const m = $("fxPayMonth").value;
        if (!m) { showToast("Choisir un mois", "error"); return; }
        const d = await apiPost("/api/fixed/payroll/calculate", { period: m });
        if (!d || !d.success) { showToast((d && d.error) || "Erreur", "error"); return; }
        showToast(`${d.calculated.length} bulletin(s) calculé(s)` + (d.skipped.length ? ` — ${d.skipped.length} clôturé(s) non recalculé(s)` : ""));
        loadSlips();
    }
    async function saveIr(id) {
        const v = $("fxir" + id).value;
        if (v === "") { showToast("Saisir le montant de l'I.R. (0,00 si aucun impôt)", "error"); return; }
        const d = await apiPut(`/api/fixed/payslips/${id}/ir`, { ir_amount: v });
        if (d && d.success) { showToast("I.R. enregistré — net recalculé"); loadSlips(); }
        else showToast((d && d.error) || "Erreur", "error");
    }
    async function recap(id) {
        const d = await apiGet(`/api/fixed/payslips/${id}/check`);
        if (!d || !d.success) { showToast((d && d.error) || "Erreur", "error"); return; }
        const s = d.payslip, closed = s.status === "Clôturé";
        const ev = await apiGet(`/api/fixed/payslips/${id}`);
        const events = (ev && ev.payslip && ev.payslip.events) || [];
        const r = (l, v) => `<tr><td>${l}</td><td>${v}</td></tr>`;
        $("fxsTitle").textContent = `${s.full_name} — ${s.period}`;
        $("fxsBody").innerHTML = `<p>${badge(s.status)}</p>
            <table class="fx-recap">
              ${r("Salaire de base mensuel", money(s.base_salary))}
              ${r(`Absence non rémunérée (${s.unpaid_days} j × ${s.daily_rate.toFixed(4)} DH)`, "− " + money(s.absence_deduction))}
              ${r("Salaire de base après retenue", money(s.base_after))}
              ${r("Indemnités et primes", money(s.allowances_total))}
              ${r("<b>Total des gains</b>", `<b>${money(s.gross)}</b>`)}
              ${r(`CNSS (${s.cnss_rate} % de ${money(s.cnss_base)})`, money(s.cnss_amount))}
              ${r(`AMO (${s.amo_rate} % de ${money(s.amo_base)})`, money(s.amo_amount))}
              ${r("I.R. (saisie manuelle)", s.ir_amount === null ? "non saisi" : money(s.ir_amount))}
              ${r("<b>Total des retenues</b>", `<b>${money(s.total_deductions)}</b>`)}
              ${r("<b>NET À PAYER</b>", `<span class="fx-net">${money(s.net_pay)}</span>`)}
              ${r("Date de paiement", `<input type="date" id="fxsPay" value="${s.payment_date || ""}"> <button class="btn btn-sm btn-secondary" onclick="FIXED_PAYROLL.savePay(${s.id})">OK</button>`)}
            </table>
            ${(d.issues || []).length ? `<ul class="fx-issues">${d.issues.map(i => `<li>${escapeHtml(i)}</li>`).join("")}</ul>` : ""}
            ${(d.warnings || []).length ? `<ul class="fx-warns">${d.warnings.map(i => `<li>${escapeHtml(i)}</li>`).join("")}</ul>` : ""}
            <div class="actions-cell">
              ${!closed ? `<button class="btn btn-primary" ${(d.issues || []).length ? "disabled" : ""} onclick="FIXED_PAYROLL.close(${s.id})">Valider et clôturer</button>` : ""}
              ${closed && currentRole === "admin" ? `<button class="btn btn-danger" onclick="FIXED_PAYROLL.reopen(${s.id})">Rouvrir (exceptionnel)</button>` : ""}
              <button class="btn btn-secondary" onclick="FIXED_PAYROLL.print(${s.id})">🖨 Bulletin PDF</button>
            </div>
            ${events.length ? `<h4 class="fx-h4">Historique</h4><ul style="font-size:12px;margin-left:16px">${events.map(e => `<li>${escapeHtml(e.created_at || "")} — ${escapeHtml(e.action)} (${escapeHtml(e.username || "")}) ${escapeHtml(e.details || "")}</li>`).join("")}</ul>` : ""}`;
        openModal("modalFixedSlip");
    }
    async function close(id) {
        if (!confirm("Clôturer ce bulletin ? Il ne sera plus jamais recalculé.")) return;
        const d = await apiPost(`/api/fixed/payslips/${id}/close`, {});
        if (d && d.success) { showToast("Bulletin clôturé"); closeModal("modalFixedSlip"); loadSlips(); }
        else showToast((d && d.error) || "Erreur", "error");
    }
    async function reopen(id) {
        const reason = prompt("Motif de la réouverture (obligatoire, tracé dans l'historique) :");
        if (reason === null) return;
        const d = await apiPost(`/api/fixed/payslips/${id}/reopen`, { reason });
        if (d && d.success) { showToast("Bulletin rouvert"); closeModal("modalFixedSlip"); loadSlips(); }
        else showToast((d && d.error) || "Erreur", "error");
    }
    async function savePay(id) {
        const d = await apiPut(`/api/fixed/payslips/${id}/payment_date`, { payment_date: $("fxsPay").value });
        showToast(d && d.success ? "Date de paiement enregistrée" : ((d && d.error) || "Erreur"), d && d.success ? undefined : "error");
    }
    const print = id => window.open(`/fixed_payroll/print/${id}?auto=1`, "_blank");

    // ── Paramètres ──
    async function loadParams() {
        const d = await apiGet("/api/fixed/params");
        if (!d || !d.success) { $("fxParamsBody").innerHTML = `<tr><td colspan="7" class="empty-state">${escapeHtml((d && d.error) || "Accès non autorisé")}</td></tr>`; return; }
        $("fxParamsBody").innerHTML = d.params.map(p => `<tr><td>${formatDate(p.effective_from)}</td><td>${p.day_base}</td><td>${p.cnss_rate}</td><td>${p.amo_rate}</td>
            <td>${p.cnss_ceiling ? money(p.cnss_ceiling) : "aucun"}</td><td>${escapeHtml(d.contribution_modes[p.contribution_base] || p.contribution_base)}</td><td>${escapeHtml(p.note || "")}</td></tr>`).join("");
        $("fxpMode").innerHTML = Object.entries(d.contribution_modes).map(([k, v]) => `<option value="${k}">${escapeHtml(v)}</option>`).join("");
        $("fxParamsForm").style.display = "";
    }
    async function saveParams(ev) {
        ev.preventDefault();
        const d = await apiPost("/api/fixed/params", { effective_from: $("fxpEff").value, day_base: $("fxpDays").value, cnss_rate: $("fxpCnss").value,
            amo_rate: $("fxpAmo").value, cnss_ceiling: $("fxpCeil").value, contribution_base: $("fxpMode").value, note: $("fxpNote").value });
        if (d && d.success) { showToast("Version ajoutée"); loadParams(); } else showToast((d && d.error) || "Erreur", "error");
    }

    window.FIXED_PAYROLL = { open, editEmp: openEmp, delAtt, saveIr, recap, close, reopen, savePay, print, anyFixed };
})();

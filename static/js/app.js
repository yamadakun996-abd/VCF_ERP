// ==========================================
// V.C.F - Application JavaScript Complète
// ==========================================

let currentRole = null;
let currentUsername = null;
let allProducts = [];
let allClients = [];
let allSuppliers = [];
let allRecipes = [];
let allEmployees = [];
let allDeliveryNotes = [];
let allInvoices = [];
let allReturnNotes = [];
let allProductionOrders = [];
let allPurchaseOrders = [];
let allWorkHours = [];
let allUsers = [];
let allSellers = [];
let currentEmployeePayroll = [];
let currentSellersPayroll = [];
let currentExpenses = [];
let selectedRecipeId = null;
let currentReturnId = null;
let currentDeliveryId = null;
let currentInvoiceId = null;
let currentPurchaseId = null;

let deliveryItems = [];
let invoiceItems = [];
let returnItemsData = [];
let purchaseItemsData = [];
let salesItemsData = [];
let recipeIngredientsData = [];
const PAYMENT_MODES = ["Espèces", "Chèque", "Virement bancaire", "Carte bancaire", "Traite", "Prélèvement bancaire", "Autre"];

// ─────────────────────────────────────────────
// Helpers API
// ─────────────────────────────────────────────
async function safeJson(res) {
    // Garantit une réponse exploitable même si le serveur renvoie autre chose que du JSON
    // (page d'erreur HTML, timeout de proxy, etc.) au lieu de faire planter l'appelant.
    try {
        return await res.json();
    } catch (e) {
        console.error("Réponse non-JSON reçue du serveur:", e);
        return { success: false, error: "Réponse invalide du serveur (" + res.status + ")" };
    }
}
// ─────────────────────────────────────────────
// Idempotence : empêche qu'un double-clic / double-submit (double-clic rapide,
// requête réseau lente relancée, etc.) ne déclenche deux fois la même opération
// d'écriture (POST/PUT). Les requêtes identiques (même méthode+URL+corps) déjà
// en cours renvoient la même promesse au lieu de repartir en réseau.
// ─────────────────────────────────────────────
const _inFlightRequests = new Map();

function _dedupRequest(key, executor) {
    if (_inFlightRequests.has(key)) return _inFlightRequests.get(key);
    const promise = executor().finally(() => _inFlightRequests.delete(key));
    _inFlightRequests.set(key, promise);
    return promise;
}

// ─────────────────────────────────────────────
// Phase 4 §12 — État de chargement global (PARTIE B.12) : une fine barre de
// progression s'affiche pour TOUTE requête réseau (sauvegarde, export, impression,
// génération PDF, validation, production, règlement...) sans avoir à instrumenter
// chaque bouton individuellement. La protection anti-double-clic elle-même est déjà
// assurée pour les écritures par _dedupRequest ci-dessus (une requête identique déjà
// en cours est réutilisée au lieu d'être renvoyée).
// ─────────────────────────────────────────────
let _activeRequestCount = 0;
function _requestStarted() {
    _activeRequestCount++;
    const bar = document.getElementById("globalLoadingBar");
    if (bar) bar.classList.add("active");
}
function _requestFinished() {
    _activeRequestCount = Math.max(0, _activeRequestCount - 1);
    if (_activeRequestCount === 0) {
        const bar = document.getElementById("globalLoadingBar");
        if (bar) bar.classList.remove("active");
    }
}

// ─────────────────────────────────────────────
// Filtres de période standard (PARTIE 24) — une seule définition de chaque
// période, réutilisable partout dans l'application (dashboard, rapports...).
// ─────────────────────────────────────────────
function getDateRangeForPreset(preset) {
    const today = new Date();
    const fmt = (d) => d.toISOString().slice(0, 10);
    const start = new Date(today);
    const end = new Date(today);
    switch (preset) {
        case "today":
            break;
        case "week": {
            const day = (today.getDay() + 6) % 7; // lundi = 0
            start.setDate(today.getDate() - day);
            break;
        }
        case "month":
            start.setDate(1);
            break;
        case "last_month":
            start.setMonth(today.getMonth() - 1, 1);
            end.setDate(0); // dernier jour du mois précédent
            break;
        case "year":
            start.setMonth(0, 1);
            break;
        default:
            return null;
    }
    return { start: fmt(start), end: fmt(end) };
}

function applyDatePreset(selectId, startId, endId, triggerBtnId) {
    const preset = document.getElementById(selectId).value;
    if (!preset) return;
    const range = getDateRangeForPreset(preset);
    if (!range) return;
    document.getElementById(startId).value = range.start;
    document.getElementById(endId).value = range.end;
    if (triggerBtnId) document.getElementById(triggerBtnId).click();
}

// ─────────────────────────────────────────────
// Pagination générique côté client (PARTIE 22) — évite d'afficher des milliers
// de lignes DOM d'un coup pour les grandes listes. Réutilisable pour n'importe
// quelle table : appeler renderWithPagination(clé, items, tbody, rowFn, emptyHtml).
// ─────────────────────────────────────────────
const _paginationState = {};
const _rerenderTableForKey = {};

function renderWithPagination(key, items, tbody, rowFn, emptyHtml, pageSize = 25) {
    if (!_paginationState[key]) _paginationState[key] = 1;
    let page = _paginationState[key];
    const totalPages = Math.max(1, Math.ceil(items.length / pageSize));
    if (page > totalPages) page = totalPages;
    _paginationState[key] = page;
    const startIdx = (page - 1) * pageSize;
    const pageItems = items.slice(startIdx, startIdx + pageSize);
    tbody.innerHTML = pageItems.map(rowFn).join("") || emptyHtml;
    _renderPaginationFooter(key, tbody, items.length, page, totalPages, pageSize);
}

function _renderPaginationFooter(key, tbody, totalItems, page, totalPages, pageSize) {
    const table = tbody.closest("table");
    if (!table || !table.parentNode) return;
    let footer = table.nextElementSibling;
    if (!footer || !footer.classList || !footer.classList.contains("pagination-footer")) {
        footer = document.createElement("div");
        footer.className = "pagination-footer";
        table.parentNode.insertBefore(footer, table.nextSibling);
    }
    if (totalItems <= pageSize) { footer.innerHTML = ""; return; }
    footer.innerHTML = `
        <span>${totalItems} résultat(s) — page ${page}/${totalPages}</span>
        <button type="button" ${page <= 1 ? "disabled" : ""} onclick="_changePage('${key}', ${page - 1})" aria-label="Page précédente">‹ Précédent</button>
        <button type="button" ${page >= totalPages ? "disabled" : ""} onclick="_changePage('${key}', ${page + 1})" aria-label="Page suivante">Suivant ›</button>
    `;
}

function _changePage(key, newPage) {
    _paginationState[key] = newPage;
    persistPageState(key);
    if (_rerenderTableForKey[key]) _rerenderTableForKey[key]();
}

// ─────────────────────────────────────────────
// PHASE 3A / §1 : pagination réelle côté serveur pour les tables à croissance illimitée
// (Historique stock, Audit Log) — contrairement à renderWithPagination() ci-dessus qui
// pagine un tableau déjà chargé en entier côté navigateur, ici seule la page demandée est
// chargée depuis l'API (page précédente/suivante/première/dernière + total + taille de page
// configurable 25/50/100, filtres conservés).
// ─────────────────────────────────────────────
const _serverPageSize = {};

function _renderServerPaginationFooter(key, tbody, pagination, reloadFn) {
    const table = tbody.closest("table");
    if (!table || !table.parentNode) return;
    let footer = table.nextElementSibling;
    if (!footer || !footer.classList || !footer.classList.contains("pagination-footer")) {
        footer = document.createElement("div");
        footer.className = "pagination-footer";
        table.parentNode.insertBefore(footer, table.nextSibling);
    }
    const { page, total_pages, total, page_size } = pagination;
    const sizeOptions = [25, 50, 100].map(s => `<option value="${s}" ${s === page_size ? "selected" : ""}>${s}/page</option>`).join("");
    footer.innerHTML = `
        <span>${total} résultat(s) — page ${page}/${total_pages}</span>
        <button type="button" ${page <= 1 ? "disabled" : ""} onclick="_serverPageGoto('${key}', 1)" aria-label="Première page">« Première</button>
        <button type="button" ${page <= 1 ? "disabled" : ""} onclick="_serverPageGoto('${key}', ${page - 1})" aria-label="Page précédente">‹ Précédent</button>
        <button type="button" ${page >= total_pages ? "disabled" : ""} onclick="_serverPageGoto('${key}', ${page + 1})" aria-label="Page suivante">Suivant ›</button>
        <button type="button" ${page >= total_pages ? "disabled" : ""} onclick="_serverPageGoto('${key}', ${total_pages})" aria-label="Dernière page">Dernière »</button>
        <select onchange="_serverPageSizeChange('${key}', this.value)" aria-label="Lignes par page">${sizeOptions}</select>
    `;
    _rerenderTableForKey[key] = reloadFn;
}

function _serverPageGoto(key, page) {
    _paginationState[key] = page;
    persistPageState(key);
    if (_rerenderTableForKey[key]) _rerenderTableForKey[key]();
}

function _serverPageSizeChange(key, size) {
    _serverPageSize[key] = parseInt(size, 10);
    _paginationState[key] = 1;
    if (_rerenderTableForKey[key]) _rerenderTableForKey[key]();
}

// ─────────────────────────────────────────────
// Tri générique des tables (PARTIE 23) — clic sur un en-tête <th data-sort-key="..."
// data-sort-field="..." data-sort-type="string|number|date"> pour trier, un second clic
// inverse le sens. Réutilise l'infrastructure de pagination existante (_rerenderTableForKey)
// pour redessiner la table triée sans dupliquer la logique de rendu de chaque table.
// ─────────────────────────────────────────────
const _sortState = {};

// ─────────────────────────────────────────────
// Phase 4 (finalisation) §14 — Filtres persistants : les valeurs de recherche/
// filtre/tri/pagination des tables principales sont sauvegardées dans
// localStorage et restaurées automatiquement (y compris après un rechargement
// complet de page, pas seulement lors d'un changement de section au sein de
// la même session).
// ─────────────────────────────────────────────
const PERSISTENT_FILTER_CONFIG = {
    products: ["productSearch", "productFilterStatus"],
    raw_materials: ["rawSearch", "rawFilterCategory"],
    delivery_notes: ["deliverySearch", "deliveryFilterClient", "deliveryFilterStatus"],
    invoices: ["invoiceSearch", "invoiceFilterClient", "invoiceFilterStatus"],
    return_notes: ["returnSearch", "returnFilterClient"],
    purchase_orders: ["poSearch", "poFilterStatus", "poPurchaseSearch", "poPurchaseFilterSupplier", "salesSearch", "salesFilterClient", "salesFilterStatus"],
    clients: ["clientSearch"],
    suppliers: ["supplierSearch"],
    settlements: ["settlementClientFilter", "settlementModeFilter", "settlementStatusFilter", "settlementSellerFilter"],
};
const _ALL_PERSISTENT_FILTER_IDS = Object.values(PERSISTENT_FILTER_CONFIG).flat();
const SECTION_TABLE_KEYS = {
    products: ["products"],
    raw_materials: ["raw_materials"],
    delivery_notes: ["delivery_notes"],
    invoices: ["invoices"],
    return_notes: ["return_notes"],
    purchase_orders: ["purchase_orders", "sales_orders"],
    clients: ["clients"],
    suppliers: ["suppliers"],
    settlements: ["settlements"],
};
const SECTION_DIRECT_RENDER_FN = {
    raw_materials: () => renderRawTable(),
    return_notes: () => renderReturnNotesTable(),
    purchase_orders: () => { renderProductionOrdersTable(); renderPurchaseOrdersTable(); renderSalesOrdersTable(); },
    suppliers: () => renderSuppliersTable(),
    settlements: () => loadSettlements(),
};

function _filterStorageKey(id) { return `vcf_filter_${id}`; }
function _sortStorageKey(key) { return `vcf_sort_${key}`; }
function _pageStorageKey(key) { return `vcf_page_${key}`; }

function persistFilterValue(id, value) {
    try { localStorage.setItem(_filterStorageKey(id), value); } catch (e) { /* stockage indisponible : on continue sans persistance */ }
}
function persistSortState(key) {
    try {
        if (_sortState[key]) localStorage.setItem(_sortStorageKey(key), JSON.stringify(_sortState[key]));
        else localStorage.removeItem(_sortStorageKey(key));
    } catch (e) { /* ignore */ }
}
function persistPageState(key) {
    try { localStorage.setItem(_pageStorageKey(key), String(_paginationState[key] || 1)); } catch (e) { /* ignore */ }
}
function restorePersistedSortAndPage() {
    // Appelé une seule fois au démarrage : recharge le tri/pagination sauvegardés
    // dans les objets d'état en mémoire, avant le premier rendu de chaque table.
    Object.values(SECTION_TABLE_KEYS).flat().forEach(key => {
        try {
            const savedSort = localStorage.getItem(_sortStorageKey(key));
            if (savedSort) _sortState[key] = JSON.parse(savedSort);
            const savedPage = localStorage.getItem(_pageStorageKey(key));
            if (savedPage) _paginationState[key] = parseInt(savedPage, 10) || 1;
        } catch (e) { /* ignore une entrée corrompue */ }
    });
}
function restorePersistedFilters(sectionKey) {
    const ids = PERSISTENT_FILTER_CONFIG[sectionKey];
    if (!ids) return false;
    let changed = false;
    ids.forEach(id => {
        const el = document.getElementById(id);
        if (!el) return;
        let saved;
        try { saved = localStorage.getItem(_filterStorageKey(id)); } catch (e) { saved = null; }
        if (saved === null || el.value === saved) return;
        // Pour un <select> peuplé dynamiquement (ex. liste de clients), ne restaurer
        // que si l'option existe déjà — sinon on perdrait silencieusement la valeur.
        if (el.tagName === "SELECT" && ![...el.options].some(o => o.value === saved)) return;
        el.value = saved;
        changed = true;
    });
    return changed;
}
function _reapplyPersistedFiltersForSection(section) {
    setTimeout(() => {
        const filtersChanged = restorePersistedFilters(section);
        const tableKeys = SECTION_TABLE_KEYS[section] || [];
        const hadSavedSortOrPage = tableKeys.some(k => _sortState[k] || (_paginationState[k] && _paginationState[k] !== 1));
        if (!filtersChanged && !hadSavedSortOrPage) return;
        if (SECTION_DIRECT_RENDER_FN[section]) {
            SECTION_DIRECT_RENDER_FN[section]();
        } else {
            tableKeys.forEach(k => { if (_rerenderTableForKey[k]) _rerenderTableForKey[k](); });
        }
        tableKeys.forEach(k => _updateSortIndicators(k));
    }, 450);
}

function sortTableBy(key, field, type) {
    const current = _sortState[key];
    const dir = (current && current.field === field && current.dir === "asc") ? "desc" : "asc";
    _sortState[key] = { field, type: type || "string", dir };
    _paginationState[key] = 1; // retour à la page 1 après un nouveau tri
    persistSortState(key);
    persistPageState(key);
    if (_rerenderTableForKey[key]) _rerenderTableForKey[key]();
    _updateSortIndicators(key);
}

function _applySortState(key, list) {
    const st = _sortState[key];
    if (!st) return list;
    const sorted = list.slice().sort((a, b) => {
        let va = a[st.field], vb = b[st.field];
        if (st.type === "number") {
            va = parseFloat(va) || 0; vb = parseFloat(vb) || 0;
        } else {
            va = (va === null || va === undefined) ? "" : String(va).toLowerCase();
            vb = (vb === null || vb === undefined) ? "" : String(vb).toLowerCase();
        }
        if (va < vb) return st.dir === "asc" ? -1 : 1;
        if (va > vb) return st.dir === "asc" ? 1 : -1;
        return 0;
    });
    return sorted;
}

function _updateSortIndicators(key) {
    const st = _sortState[key];
    document.querySelectorAll(`th[data-sort-key="${key}"]`).forEach(th => {
        th.classList.remove("sort-asc", "sort-desc");
        if (st && th.getAttribute("data-sort-field") === st.field) {
            th.classList.add(st.dir === "asc" ? "sort-asc" : "sort-desc");
        }
    });
}

async function apiGet(url) {
    _requestStarted();
    try {
        const res = await fetch(url, { credentials: "same-origin" });
        if (res.status === 401) { window.location.href = "/login"; return null; }
        return await safeJson(res);
    } finally {
        _requestFinished();
    }
}
async function apiPost(url, body) {
    const key = `POST:${url}:${JSON.stringify(body || {})}`;
    return _dedupRequest(key, async () => {
        _requestStarted();
        try {
            const res = await fetch(url, {
                method: "POST", credentials: "same-origin",
                headers: { "Content-Type": "application/json" },
                body: JSON.stringify(body || {})
            });
            if (res.status === 401) { window.location.href = "/login"; return null; }
            return await safeJson(res);
        } finally {
            _requestFinished();
        }
    });
}
async function apiPut(url, body) {
    const key = `PUT:${url}:${JSON.stringify(body || {})}`;
    return _dedupRequest(key, async () => {
        _requestStarted();
        try {
            const res = await fetch(url, {
                method: "PUT", credentials: "same-origin",
                headers: { "Content-Type": "application/json" },
                body: JSON.stringify(body || {})
            });
            if (res.status === 401) { window.location.href = "/login"; return null; }
            return await safeJson(res);
        } finally {
            _requestFinished();
        }
    });
}
async function apiDelete(url) {
    const key = `DELETE:${url}`;
    return _dedupRequest(key, async () => {
        _requestStarted();
        try {
            const res = await fetch(url, { method: "DELETE", credentials: "same-origin" });
            if (res.status === 401) { window.location.href = "/login"; return null; }
            return await safeJson(res);
        } finally {
            _requestFinished();
        }
    });
}

// ─────────────────────────────────────────────
// UI helpers
// ─────────────────────────────────────────────
function showToast(msg, type) {
    let t = document.getElementById("toast");
    if (!t) {
        t = document.createElement("div");
        t.id = "toast";
        document.body.appendChild(t);
    }
    t.textContent = msg;
    t.style.cssText = "position:fixed;bottom:20px;right:20px;z-index:9999;padding:12px 20px;border-radius:8px;color:#fff;font-size:14px;font-weight:600;box-shadow:0 4px 12px rgba(0,0,0,0.2);";
    t.style.background = type === "error" ? "#dc3545" : "#28a745";
    t.style.display = "block";
    clearTimeout(window._toastTimer);
    window._toastTimer = setTimeout(() => { t.style.display = "none"; }, 3000);
}
function openModal(id) { document.getElementById(id).classList.add("active"); }
function closeModal(id) {
    document.getElementById(id).classList.remove("active");
    if (id === "modalRawMaterial") pendingPurchaseItemIdx = null;
}
function escapeHtml(t) {
    if (t === null || t === undefined) return "";
    const d = document.createElement("div");
    d.textContent = String(t);
    return d.innerHTML;
}
function formatMoney(v) {
    const n = parseFloat(v);
    if (isNaN(n)) return "0.00";
    return n.toFixed(2);
}
function formatDate(d) {
    if (!d) return "-";
    const parts = String(d).split("-");
    if (parts.length === 3) return `${parts[2]}/${parts[1]}/${parts[0]}`;
    return d;
}
function todayISO() {
    return new Date().toISOString().split("T")[0];
}
// ─────────────────────────────────────────────
// Système de badges unifié (Phase 4 §8) — un seul point de vérité pour le
// style de TOUS les statuts de l'application (documents, règlements, déclaration).
// Avant : plusieurs statuts (Payé/Partiel/Impayé/En retard) retombaient sur le
// badge gris par défaut faute d'entrée dans la table de correspondance.
// ─────────────────────────────────────────────
function statusBadge(status) {
    const map = {
        "Brouillon": "badge-draft",
        "Validé": "badge-validated",
        "Facturé": "badge-invoiced",
        "Payé": "badge-validated",
        "Partiellement payé": "badge-partial",
        "Partiel": "badge-partial",
        "Annulé": "badge-cancelled",
        "Impayé": "badge-cancelled",
        "En retard": "badge-late",
        "Déclaré": "badge-declared",
        "Non déclaré": "badge-undeclared",
        "En cours": "badge-inprogress",
        "Terminé": "badge-finished",
    };
    return `<span class="badge ${map[status] || "badge-draft"}">${escapeHtml(status)}</span>`;
}
function stockBadge(product) {
    if (product.quantity <= 0) return '<span class="badge badge-out">Épuisé</span>';
    if (product.quantity <= product.low_stock_threshold) return '<span class="badge badge-low">Faible</span>';
    return '<span class="badge badge-ok">OK</span>';
}

// ─────────────────────────────────────────────
// Initialisation & Navigation
// ─────────────────────────────────────────────
document.addEventListener("DOMContentLoaded", function () {
    initApp();
});

// ─────────────────────────────────────────────
// Loading state global sur les formulaires : désactive le bouton "submit" pendant
// le traitement (empêche le double-clic visuel et donne un retour immédiat à
// l'utilisateur). Fonctionne pour tous les formulaires sans modification individuelle.
// ─────────────────────────────────────────────
document.addEventListener("submit", function (e) {
    const form = e.target;
    if (!(form instanceof HTMLFormElement)) return;
    const btn = form.querySelector('button[type="submit"], button:not([type])');
    if (!btn || btn.disabled) return;
    const originalText = btn.textContent;
    btn.disabled = true;
    btn.dataset.originalText = originalText;
    btn.textContent = "Veuillez patienter…";
    setTimeout(() => {
        if (btn.isConnected) { btn.disabled = false; btn.textContent = btn.dataset.originalText || originalText; }
    }, 2500); // garde-fou : réactive même si le formulaire ne se ferme pas (erreur, etc.)
}, true);

let currentPermissions = [];

const MODULE_NAV_MAP = {
    "raw_materials": "raw_materials", "recipes": "recipes", "products": "products",
    "production_orders": "production_orders", "delivery_notes": "delivery_notes",
    "return_notes": "return_notes", "invoices": "invoices", "clients": "clients",
    "suppliers": "suppliers", "sellers": "sellers", "expenses": "expenses",
    "stock_history": "stock_history",
    "users": "users", "purchase_orders": "purchase_orders",
    "settlements": "settlements",
    "sales_recap": "sales_recap",
    "etat_report": "invoices",
    "stock_requests": "stock_requests",
    "audit_log": "audit_log",
    "dashboard": "dashboard",
    "admin_tools": "admin_system",   // permission « Administrative System »
    "prices": "prices",              // Phase 17 : module Prix
    "free_issues": "free_issues",    // Bon de sortie gratuite : permission ordinaire unique (Phase 21)
    // « Masse Salariale » : bouton affiché si au moins UNE des deux permissions indépendantes est accordée (cf. initApp)
};

function hasModule(module) {
    return currentRole === "admin" || currentPermissions.includes(module);
}

async function initApp() {
    const me = await apiGet("/api/me");
    if (!me || !me.success) { window.location.href = "/login"; return; }
    if (me.must_change_password) { await forcePasswordChangeIfNeeded(); }
    currentRole = me.role;
    currentUsername = me.username;
    currentPermissions = me.permissions || [];
    document.getElementById("userInfo").textContent = me.username + " (" + me.role + ")";
    document.getElementById("roleBadge").textContent = me.role;
    if (currentRole === "worker") {
        document.getElementById("app").classList.add("worker-view");
    }

    // Filtrer la navigation selon les permissions du module (affiche ET masque, cf. data-section="stock_requests"/"audit_log" qui démarrent masqués dans le HTML)
    document.querySelectorAll(".nav-btn[data-section]").forEach(btn => {
        const section = btn.dataset.section;
        const module = MODULE_NAV_MAP[section];
        if (module) {
            btn.style.display = hasModule(module) ? "" : "none";
        }
    });
    // Phase 21 : « Masse Salariale » est visible si l'utilisateur possède « Salaire horaire » OU « Salaire fixe mensuel » (deux permissions indépendantes)
    {
        const salBtn = document.querySelector('.nav-btn[data-section="salaries"]');
        if (salBtn) salBtn.style.display = (hasModule("salaries_hourly") || hasModule("salaries_fixed")) ? "" : "none";
    }
    if (hasModule("stock_requests")) {
        refreshPendingRequestsBadge();
    }

    if (window.PREVA) PREVA.init();
    ensureNotifSection();
    bindEvents();
    await loadReferenceData();
    initSettlementAndRecapFilters();
    restorePersistedSortAndPage();
    showSection(hasModule("dashboard") ? "dashboard" : (firstAccessibleSection() || "dashboard"));

    // Phase 4 §5 : rafraîchissement périodique du centre de notifications
    loadNotifications();
    setInterval(loadNotifications, 60000);
}

function firstAccessibleSection() {
    const btn = Array.from(document.querySelectorAll(".nav-btn[data-section]"))
        .find(b => b.style.display !== "none" && !b.dataset.env);
    return btn ? btn.dataset.section : null;
}

async function loadReferenceData() {
    await Promise.all([
        loadProducts(),
        loadClients(),
        loadSuppliers(),
        loadRecipes(),
        loadEmployees(),
        loadSellersList(),
    ]);
}

// ─────────────────────────────────────────────
// Sécurité : changement de mot de passe obligatoire (ex. mot de passe par défaut admin)
// ─────────────────────────────────────────────
function initSettlementAndRecapFilters(){
    const recap=document.getElementById("recapClientFilter"); if(recap) fillClientFilter(recap);
    const stClient=document.getElementById("settlementClientFilter"); if(stClient) fillClientFilter(stClient);
    const stSeller=document.getElementById("settlementSellerFilter"); if(stSeller) fillSellerSelect(stSeller);
    const mode=document.getElementById("settlementModeFilter"); if(mode) mode.innerHTML=`<option value="">Tous modes</option>`+PAYMENT_MODES.map(m=>`<option value="${m}">${m}</option>`).join("");
}

function forcePasswordChangeIfNeeded() {
    return new Promise(resolve => {
        const modal = document.createElement("div");
        modal.className = "modal active";
        modal.innerHTML = `
            <div class="modal-content" style="max-width:420px;">
                <div class="modal-header"><h3>Changement de mot de passe requis</h3></div>
                <form id="formForcePasswordChange">
                    <div class="form-group">
                        <label>Nouveau mot de passe</label>
                        <input type="password" id="forceNewPassword" minlength="6" required>
                    </div>
                    <div class="form-group">
                        <label>Confirmer le mot de passe</label>
                        <input type="password" id="forceNewPasswordConfirm" minlength="6" required>
                    </div>
                    <p id="forcePasswordError" style="color:#dc3545;font-size:12px;display:none;"></p>
                    <div class="modal-footer">
                        <button type="submit" class="btn btn-primary">Enregistrer et continuer</button>
                    </div>
                </form>
            </div>`;
        document.body.appendChild(modal);
        document.getElementById("formForcePasswordChange").addEventListener("submit", async (e) => {
            e.preventDefault();
            const p1 = document.getElementById("forceNewPassword").value;
            const p2 = document.getElementById("forceNewPasswordConfirm").value;
            const errEl = document.getElementById("forcePasswordError");
            if (p1.length < 6) { errEl.textContent = "6 caractères minimum."; errEl.style.display = "block"; return; }
            if (p1 !== p2) { errEl.textContent = "Les mots de passe ne correspondent pas."; errEl.style.display = "block"; return; }
            const data = await apiPost("/api/change_password", { new_password: p1 });
            if (data && data.success) {
                modal.remove();
                showToast("Mot de passe mis à jour");
                resolve();
            } else {
                errEl.textContent = (data && data.error) || "Erreur";
                errEl.style.display = "block";
            }
        });
    });
}

function closeAllNavDropdowns() {
    document.querySelectorAll(".nav-dropdown.open").forEach(d => d.classList.remove("open"));
}

function showSection(section) {
    document.querySelectorAll(".section").forEach(s => s.classList.remove("active"));
    document.querySelectorAll(".nav-btn").forEach(b => b.classList.remove("active"));
    document.querySelectorAll(".nav-dropdown").forEach(d => d.classList.remove("has-active"));
    const sec = document.getElementById(section);
    if (sec) sec.classList.add("active");
    const btn = document.querySelector(`.nav-btn[data-section="${section}"]`);
    if (btn) {
        btn.classList.add("active");
        const parentDropdown = btn.closest(".nav-dropdown");
        if (parentDropdown) parentDropdown.classList.add("has-active");
    }

    if (section === "dashboard") loadDashboard();
    else if (section === "products") renderProductsTable();
    else if (section === "prices") loadPrices(true);
    else if (section === "free_issues" && window.FREE_ISSUE) FREE_ISSUE.open();
    else if (section === "raw_materials") renderRawTable();
    else if (section === "recipes") { renderRecipesList(); loadProductionHistory(); }
    else if (section === "delivery_notes") loadDeliveryNotes();
    else if (section === "invoices") loadInvoices();
    else if (section === "return_notes") loadReturnNotes();
    else if (section === "production_orders") loadProductionOrders();
    else if (section === "purchase_orders") { loadPurchaseOrders(); loadSalesOrders(); }
    else if (section === "clients") renderClientsTable();
    else if (section === "suppliers") renderSuppliersTable();
    else if (section === "salaries") {
        if (hasModule("salaries_hourly")) { renderEmployeesTable(); loadWorkHours(); loadEmployeePayroll(); }   // ouvriers payés à l'heure : inchangé
        if (window.FIXED_PAYROLL) FIXED_PAYROLL.open();                                                    // Phase 20 : salariés à salaire fixe
    }
    else if (section === "sellers") loadSellersPayroll();
    else if (section === "expenses") loadExpenses();
    else if (section === "sales_recap") loadSalesRecap();
    else if (section === "etat_report" && window.ETAT) ETAT.open();
    else if (section === "settlements") loadSettlements();
    else if (section === "users") loadUsers();
    else if (section === "stock_history") loadStockHistory();
    else if (section === "stock_requests") loadStockRequests();
    else if (section === "audit_log") loadAuditLog();
    else if (section === "admin_tools") loadAdminTools();
    else if (section.indexOf("preva_") === 0 && window.PREVA) PREVA.load(section);
    else if (section === "notifications") loadNotificationCenter(true);

    // Phase 4 §14 : réapplique les filtres/tri/pagination persistés pour cette
    // section (après le court délai laissant le chargement des données ci-dessus
    // se terminer et peupler les <select> dynamiques).
    if (PERSISTENT_FILTER_CONFIG[section] || SECTION_TABLE_KEYS[section]) {
        _reapplyPersistedFiltersForSection(section);
    }
}

// ─────────────────────────────────────────────
// Produits Finis & Matières Premières (table products)
// ─────────────────────────────────────────────
async function loadProducts() {
    const data = await apiGet("/api/products");
    if (data && data.success) allProducts = data.products;
    refreshStockAlertBadge();
}

function fillProductSelect(sel, type) {
    const list = type ? allProducts.filter(p => p.type === type) : allProducts;
    sel.innerHTML = list.map(p => `<option value="${p.id}">${escapeHtml(p.product_code)} - ${escapeHtml(p.name)}${p.packaging ? " (" + escapeHtml(p.packaging) + ")" : ""}</option>`).join("");
}

function renderProductsTable() {
    const search = (document.getElementById("productSearch").value || "").toLowerCase();
    const statusFilter = document.getElementById("productFilterStatus").value;
    const tbody = document.getElementById("productsBody");
    let list = allProducts.filter(p => p.type === "finished");
    if (search) list = list.filter(p => p.name.toLowerCase().includes(search) || (p.product_code || "").toLowerCase().includes(search) || (p.barcode || "").toLowerCase().includes(search));
    if (statusFilter === "ok") list = list.filter(p => p.quantity > p.low_stock_threshold);
    else if (statusFilter === "low") list = list.filter(p => p.quantity > 0 && p.quantity <= p.low_stock_threshold);
    else if (statusFilter === "out") list = list.filter(p => p.quantity <= 0);

    const rowFn = (p) => `
        <tr>
            <td>${escapeHtml(p.product_code)}</td>
            <td>${escapeHtml(p.name)}</td>
            <td>${formatMoney(p.unit_price)}</td>
            <td>${formatMoney(p.quantity)}</td>
            <td>${formatMoney(p.reserved_quantity || 0)}</td>
            <td>${formatMoney(p.available_quantity !== undefined ? p.available_quantity : p.quantity)}</td>
            <td>${escapeHtml(p.packaging || "-")}</td>
            <td>${stockBadge(p)}</td>
            <td>${p.updated_at ? p.updated_at.split(" ")[0] : "-"}</td>
            <td>${escapeHtml(p.updated_by || "-")}</td>
            <td class="actions-cell">
                <button class="btn btn-sm btn-secondary" onclick="openSidePanel('product', ${p.id})" title="Aperçu rapide" aria-label="Aperçu rapide">👁</button>
                <button class="btn btn-sm btn-info" onclick="openAdjustModal(${p.id})">Ajuster</button>
                <button class="btn btn-sm btn-secondary admin-only" onclick="openProductModal(${p.id})">Modifier</button>
                <button class="btn btn-sm btn-danger admin-only" onclick="deleteProduct(${p.id})">Suppr.</button>
            </td>
        </tr>
    `;
    _rerenderTableForKey["products"] = renderProductsTable;
    list = _applySortState("products", list);
    renderWithPagination("products", list, tbody, rowFn, `<tr><td colspan="11" class="empty-state">Aucun produit</td></tr>`);
}

function rawCategoryLabel(cat) {
    const map = { chimique: "Produits chimiques", emballage: "Articles de conditionnement", naturelle: "Matières premières naturelles" };
    return map[(cat || "").toLowerCase()] || (cat || "-");
}
function renderRawTable() {
    const search = (document.getElementById("rawSearch").value || "").toLowerCase();
    const catFilter = document.getElementById("rawFilterCategory").value;
    const tbody = document.getElementById("rawMaterialsBody");
    let list = allProducts.filter(p => p.type === "raw");
    if (search) list = list.filter(p => p.name.toLowerCase().includes(search) || (p.product_code || "").toLowerCase().includes(search));
    if (catFilter) list = list.filter(p => p.category === catFilter);

    tbody.innerHTML = list.map(p => `
        <tr>
            <td>${escapeHtml(p.product_code)}</td>
            <td>${escapeHtml(p.name)}</td>
            <td>${escapeHtml(rawCategoryLabel(p.category))}</td>
            <td>${escapeHtml(p.unit || "-")}</td>
            <td>${formatMoney(p.quantity)}</td>
            <td>${stockBadge(p)}</td>
            <td>${p.updated_at ? p.updated_at.split(" ")[0] : "-"}</td>
            <td>${escapeHtml(p.updated_by || "-")}</td>
            <td class="actions-cell">
                <button class="btn btn-sm btn-info" onclick="openAdjustModal(${p.id})">Ajuster</button>
                <button class="btn btn-sm btn-secondary admin-only" onclick="openRawModal(${p.id})">Modifier</button>
                <button class="btn btn-sm btn-danger admin-only" onclick="deleteProduct(${p.id})">Suppr.</button>
            </td>
        </tr>
    `).join("") || `<tr><td colspan="9" class="empty-state">Aucune matière première</td></tr>`;
}

function addPackagingItemRow(item) {
    const container = document.getElementById("productPackagingItemsContainer");
    const row = document.createElement("div");
    row.className = "form-row packaging-item-row";
    row.style.alignItems = "center";
    const emballageOptions = allProducts.filter(p => p.type === "raw" && (p.category || "").toLowerCase() === "emballage")
        .map(p => `<option value="${p.id}" ${item && item.packaging_product_id === p.id ? "selected" : ""}>${escapeHtml(p.product_code)} - ${escapeHtml(p.name)}</option>`).join("");
    row.innerHTML = `
        <div class="form-group"><select class="pkg-item-product">${emballageOptions || '<option value="">Aucun emballage disponible</option>'}</select></div>
        <div class="form-group"><input type="number" step="0.01" min="0" class="pkg-item-qty" placeholder="Qté / unité" value="${item ? item.quantity_per_unit : ""}"></div>
        <button type="button" class="btn btn-sm btn-danger" onclick="this.parentElement.remove()">✕</button>
    `;
    container.appendChild(row);
}

async function openProductModal(id) {
    document.getElementById("formProduct").reset();
    document.getElementById("productId").value = "";
    document.getElementById("productPackagingItemsContainer").innerHTML = "";
    if (id) {
        const p = allProducts.find(x => x.id === id);
        document.getElementById("modalProductTitle").textContent = "Modifier Produit";
        document.getElementById("productId").value = p.id;
        document.getElementById("productCode").value = p.product_code;
        document.getElementById("productName").value = p.name;
        document.getElementById("productPrice").value = p.unit_price;
        document.getElementById("productPackaging").value = p.packaging || "250g";
        document.getElementById("productQuantity").value = p.quantity;
        document.getElementById("productThreshold").value = p.low_stock_threshold;
        document.getElementById("productCategory").value = p.category || "";
        document.getElementById("productBarcode").value = p.barcode || "";
        document.getElementById("productUnitsPerPackage").value = p.units_per_package || "";
        document.getElementById("productPackagingCompositionSection").style.display = "block";
        document.getElementById("productPackagingHint").style.display = "none";
        openModal("modalProduct");
        const pkgData = await apiGet(`/api/products/${id}/packaging`);
        if (pkgData && pkgData.success) {
            (pkgData.packaging_items || []).forEach(it => addPackagingItemRow(it));
        }
    } else {
        document.getElementById("modalProductTitle").textContent = "Nouveau Produit";
        document.getElementById("productPackagingCompositionSection").style.display = "none";
        document.getElementById("productPackagingHint").style.display = "block";
        openModal("modalProduct");
    }
}

async function saveProduct(e) {
    e.preventDefault();
    const id = document.getElementById("productId").value;
    const body = {
        product_code: document.getElementById("productCode").value.trim(),
        name: document.getElementById("productName").value.trim(),
        type: "finished",
        unit_price: parseFloat(document.getElementById("productPrice").value) || 0,
        packaging: document.getElementById("productPackaging").value,
        quantity: parseFloat(document.getElementById("productQuantity").value) || 0,
        low_stock_threshold: parseFloat(document.getElementById("productThreshold").value) || 10,
        category: document.getElementById("productCategory").value.trim(),
        barcode: document.getElementById("productBarcode").value.trim(),
        units_per_package: document.getElementById("productUnitsPerPackage").value || null,
    };
    const data = id ? await apiPut(`/api/products/${id}`, body) : await apiPost("/api/products", body);
    if (data && data.success) {
        const savedId = id || data.id;
        if (id) {
            // Le conditionnement (emballages consommés) n'est modifiable qu'en édition
            const packaging_items = Array.from(document.querySelectorAll(".packaging-item-row")).map(row => ({
                packaging_product_id: parseInt(row.querySelector(".pkg-item-product").value),
                quantity_per_unit: parseFloat(row.querySelector(".pkg-item-qty").value) || 0,
            })).filter(it => it.packaging_product_id);
            await apiPut(`/api/products/${savedId}/packaging`, { packaging_items });
        }
        showToast("Produit enregistré");
        closeModal("modalProduct");
        await loadProducts();
        renderProductsTable();
    } else {
        showToast((data && data.error) || "Erreur", "error");
    }
}

function openRawModal(id) {
    document.getElementById("formRawMaterial").reset();
    document.getElementById("rawId").value = "";
    if (id) {
        const p = allProducts.find(x => x.id === id);
        document.getElementById("modalRawTitle").textContent = "Modifier Matière Première";
        document.getElementById("rawId").value = p.id;
        document.getElementById("rawCode").value = p.product_code;
        document.getElementById("rawName").value = p.name;
        document.getElementById("rawCategory").value = p.category || "chimique";
        document.getElementById("rawUnit").value = p.unit || "kg";
        document.getElementById("rawQuantity").value = p.quantity;
        document.getElementById("rawThreshold").value = p.low_stock_threshold;
    } else {
        document.getElementById("modalRawTitle").textContent = "Nouvelle Matière Première";
    }
    openModal("modalRawMaterial");
}

async function saveRawMaterial(e) {
    e.preventDefault();
    const id = document.getElementById("rawId").value;
    const body = {
        product_code: document.getElementById("rawCode").value.trim(),
        name: document.getElementById("rawName").value.trim(),
        type: "raw",
        category: document.getElementById("rawCategory").value,
        unit: document.getElementById("rawUnit").value,
        quantity: parseFloat(document.getElementById("rawQuantity").value) || 0,
        low_stock_threshold: parseFloat(document.getElementById("rawThreshold").value) || 10,
    };
    const wasNew = !id;
    const data = id ? await apiPut(`/api/products/${id}`, body) : await apiPost("/api/products", body);
    if (data && data.success) {
        showToast("Matière première enregistrée");
        closeModal("modalRawMaterial");
        await loadProducts();
        renderRawTable();
        // Si cette matière a été créée depuis une ligne de Bon de Commande (Achats), on l'y insère directement.
        if (wasNew && pendingPurchaseItemIdx !== null) {
            const newProduct = allProducts.find(p => p.id === data.id);
            if (newProduct) {
                purchaseItemsData[pendingPurchaseItemIdx] = {
                    ...purchaseItemsData[pendingPurchaseItemIdx],
                    product_id: newProduct.id, product_code: newProduct.product_code, product_name: newProduct.name,
                };
                renderPurchaseItemsTable();
            }
            pendingPurchaseItemIdx = null;
        }
    } else {
        showToast((data && data.error) || "Erreur", "error");
    }
}

async function deleteProduct(id) {
    if (!confirm("Supprimer ce produit ?")) return;
    const data = await apiDelete(`/api/products/${id}`);
    if (data && data.success) {
        showToast("Produit supprimé");
        await loadProducts();
        renderProductsTable();
        renderRawTable();
    } else {
        showToast((data && data.error) || "Erreur", "error");
    }
}

function openAdjustModal(id) {
    const p = allProducts.find(x => x.id === id);
    document.getElementById("formStockAdjust").reset();
    document.getElementById("stockAdjustProductId").value = id;
    document.getElementById("stockAdjustInfo").textContent = `${p.name} — Stock actuel : ${formatMoney(p.quantity)} ${p.unit || p.packaging || ""}`;
    openModal("modalStockAdjust");
}

async function saveStockAdjust(e) {
    e.preventDefault();
    const id = document.getElementById("stockAdjustProductId").value;
    const delta = parseFloat(document.getElementById("stockAdjustDelta").value) || 0;
    const reason = document.getElementById("stockAdjustReason").value;
    const data = await apiPost(`/api/products/${id}/adjust`, { delta, reason });
    if (data && data.success) {
        showToast(data.pending ? (data.message || "Demande envoyée pour validation") : "Stock ajusté");
        closeModal("modalStockAdjust");
        await loadProducts();
        renderProductsTable();
        renderRawTable();
    } else {
        showToast((data && data.error) || "Erreur", "error");
    }
}

// ─────────────────────────────────────────────
// Recettes
// ─────────────────────────────────────────────
async function loadRecipes() {
    const data = await apiGet("/api/recipes");
    if (data && data.success) allRecipes = data.recipes;
}

// Phase 12 : produits finis associés à une recette (API : associated_products ; repli sur les anciens champs).
function recipeAssocProducts(r) {
    if (r.associated_products) return r.associated_products;
    if (r.multi_product) return (r.products || []).map(p => ({ product_id: p.product_id, product_name: p.product_name, product_code: p.product_code, packaging: "", suggested_per_lot: p.quantity_per_lot || 0 }));
    return r.product_id ? [{ product_id: r.product_id, product_name: r.product_name, product_code: r.product_code, packaging: "", suggested_per_lot: r.units_per_lot || 0 }] : [];
}
function recipeProductLabels(r) {
    return recipeAssocProducts(r).map(p => p.product_name + (p.packaging ? " " + p.packaging : ""));
}
function npFmt(v) {
    const n = Math.round((parseFloat(v) || 0) * 1000) / 1000;
    return String(n).replace(".", ",");
}

function renderRecipesList() {
    const container = document.getElementById("recipesList");
    if (!allRecipes.length) {
        container.innerHTML = `<p class="empty-state">Aucune recette</p>`;
        return;
    }
    container.innerHTML = allRecipes.map(r => `
        <div class="list-item ${selectedRecipeId === r.id ? "active" : ""}" onclick="selectRecipe(${r.id})">
            <h4>${escapeHtml(r.name)} <span style="font-weight:400;color:#999;">v${r.version || 1}</span></h4>
            <p>${escapeHtml(recipeProductLabels(r).join(", ") || "Aucun produit lié")}</p>
        </div>
    `).join("");
}

function selectRecipe(id) {
    selectedRecipeId = id;
    renderRecipesList();
    const r = allRecipes.find(x => x.id === id);
    const detail = document.getElementById("recipeDetail");
    if (!r) { detail.innerHTML = `<p class="empty-state">Sélectionnez une recette</p>`; return; }
    const assoc = recipeAssocProducts(r);
    const productsBlock = `<p><strong>Produits finis associés :</strong></p>
           <table class="data-table" style="margin-bottom:12px;">
               <thead><tr><th>Produit</th><th>Code</th><th>Format</th><th>Poids unitaire</th></tr></thead>
               <tbody>${assoc.map(p => `<tr><td>${escapeHtml(p.product_name)}</td><td>${escapeHtml(p.product_code)}</td><td>${escapeHtml(p.packaging || "-")}</td><td>${p.unit_weight_label ? (p.unit_weight_estimated ? "≈ " : "") + escapeHtml(p.unit_weight_label) : "-"}</td></tr>`).join("") || '<tr><td colspan="4" class="empty-state">Aucun produit fini associé</td></tr>'}</tbody>
           </table>`;
    detail.innerHTML = `
        <h4>${escapeHtml(r.name)} <span style="font-weight:400;font-size:12px;color:#999;">— version ${r.version || 1}</span></h4>
        <p>${escapeHtml(r.description || "")}</p>
        ${productsBlock}
        <p style="margin-top:12px;"><strong>Matières premières — quantités pour 1 fournée de référence</strong></p>
        <table class="data-table" style="margin-top:6px;">
            <thead><tr><th>Matière première</th><th>Code</th><th>Quantité / fournée</th><th>Unité</th></tr></thead>
            <tbody>
                ${(r.ingredients || []).map(i => `<tr><td>${escapeHtml(i.product_name)}</td><td>${escapeHtml(i.product_code)}</td><td>${formatMoney(i.quantity)}</td><td>${escapeHtml(i.unit)}</td></tr>`).join("") || '<tr><td colspan="4" class="empty-state">Aucune matière première</td></tr>'}
            </tbody>
        </table>
        ${specialComponentsBlock(r)}
        <div style="margin-top:15px;display:flex;gap:8px;">
            <button class="btn btn-secondary admin-only" onclick="openRecipeModal(${r.id})">Modifier</button>
            <button class="btn btn-danger admin-only" onclick="deleteRecipe(${r.id})">Supprimer</button>
        </div>
        <div id="recipeNotesSection"></div>
    `;
    loadRecipeNotesSection(r.id);
}

function addIngredientRow(ing) {
    const container = document.getElementById("recipeIngredientsContainer");
    const row = document.createElement("div");
    row.className = "form-row ingredient-row";
    row.style.alignItems = "center";
    // Seules les matières premières chimiques et naturelles peuvent être ajoutées à une recette
    // (les articles de conditionnement sont exclus du sélecteur, mais restent gérés normalement ailleurs).
    const rawOptions = allProducts.filter(p => p.type === "raw" && ["chimique", "naturelle"].includes((p.category || "").toLowerCase()))
        .map(p => `<option value="${p.id}" ${ing && ing.product_id === p.id ? "selected" : ""}>${escapeHtml(p.product_code)} - ${escapeHtml(p.name)}</option>`).join("");
    row.innerHTML = `
        <div class="form-group"><select class="ing-product">${rawOptions}</select></div>
        <div class="form-group"><input type="number" step="any" class="ing-qty" placeholder="Qté pour 1 fournée" value="${ing ? ing.quantity : ""}"></div>
        <div class="form-group"><select class="ing-unit"></select><small class="ing-stock-hint" style="color:#888;font-size:11px;"></small></div>
        <button type="button" class="btn btn-sm btn-danger" onclick="this.parentElement.remove(); updateRecipeBatchWeight()">✕</button>
    `;
    container.appendChild(row);
    const prodSel = row.querySelector(".ing-product"), unitSel = row.querySelector(".ing-unit");
    const fillUnits = (selected) => {
        const prod = allProducts.find(p => p.id === parseInt(prodSel.value));
        const stockUnit = (prod && prod.unit) || "kg";
        const list = unitChoicesFor(stockUnit);
        const want = selected || stockUnit;
        if (!list.some(u => u.toLowerCase() === String(want).toLowerCase())) list.push(want);
        unitSel.innerHTML = list.map(u => `<option value="${escapeHtml(u)}" ${u.toLowerCase() === String(want).toLowerCase() ? "selected" : ""}>${escapeHtml(u)}</option>`).join("");
        row.querySelector(".ing-stock-hint").textContent = `Stock en ${stockUnit}`;
    };
    fillUnits(ing ? ing.unit : null);
    prodSel.addEventListener("change", () => { fillUnits(null); updateRecipeBatchWeight(); });
    unitSel.addEventListener("change", updateRecipeBatchWeight);
    row.querySelector(".ing-qty").addEventListener("input", updateRecipeBatchWeight);
    updateRecipeBatchWeight();
}

// Conversions d'unités (miroir de units.py côté serveur) — affichage / poids par batch uniquement ;
// le serveur reste l'autorité pour les stocks.
const UNIT_TABLE = { mg: ["masse", 0.001], g: ["masse", 1], kg: ["masse", 1000], ml: ["volume", 1], cl: ["volume", 10], l: ["volume", 1000] };
function unitChoicesFor(stockUnit) {
    const info = UNIT_TABLE[String(stockUnit || "").toLowerCase()];
    if (!info) return [stockUnit || "unité"];
    return info[0] === "masse" ? ["g", "kg"] : ["ml", "L"];
}
function recipeBatchWeightKg(rows) {
    let total = 0, estimated = false, excluded = 0;
    rows.forEach(({ qty, unit }) => {
        const info = UNIT_TABLE[String(unit || "").toLowerCase()];
        if (!info || !(qty > 0)) { if (qty > 0) excluded++; return; }
        total += qty * info[1] / 1000;           // g→kg ; ml→L (1 L ≈ 1 kg)
        if (info[0] === "volume") estimated = true;
    });
    return { total, estimated, excluded };
}
function updateRecipeBatchWeight() {
    const el = document.getElementById("recipeBatchWeight");
    if (!el) return;
    const rows = Array.from(document.querySelectorAll(".ingredient-row")).map(r => ({
        qty: parseFloat(r.querySelector(".ing-qty").value) || 0, unit: r.querySelector(".ing-unit").value }));
    const w = recipeBatchWeightKg(rows);
    el.innerHTML = `Poids total par batch : <strong>${formatMoney(w.total)} kg</strong>` +
        (w.estimated ? ` <small style="color:#888;">(volumes comptés à 1 L = 1 kg)</small>` : "") +
        (w.excluded ? ` <small style="color:#888;">(${w.excluded} ingrédient(s) en pièces non comptés)</small>` : "");
}

// Phase 12 : ligne « produit fini associé » (aucune quantité : elle se choisit à la Nouvelle Production).
function addRecipeProductRow(p) {
    const container = document.getElementById("recipeProductsContainer");
    const row = document.createElement("div");
    row.className = "form-row recipe-product-row";
    row.style.alignItems = "center";
    // Valeur « par lot » héritée d'une ancienne recette : conservée à l'enregistrement tant que le produit de la ligne ne change pas.
    row.dataset.origPid = p ? p.product_id : "";
    row.dataset.suggested = p && p.suggested_per_lot > 0 ? p.suggested_per_lot : "";
    const finishedOptions = allProducts.filter(prod => prod.type === "finished")
        .map(prod => `<option value="${prod.id}" ${p && p.product_id === prod.id ? "selected" : ""}>${escapeHtml(prod.product_code)} - ${escapeHtml(prod.name)}${prod.packaging ? " (" + escapeHtml(prod.packaging) + ")" : ""}</option>`).join("");
    row.innerHTML = `
        <div class="form-group"><select class="rp-product">${finishedOptions}</select></div>
        <button type="button" class="btn btn-sm btn-danger" aria-label="Retirer ce produit" onclick="this.parentElement.remove()">✕</button>
    `;
    container.appendChild(row);
}

function openRecipeModal(id) {
    document.getElementById("formRecipe").reset();
    document.getElementById("recipeId").value = "";
    document.getElementById("recipeIngredientsContainer").innerHTML = "";
    document.getElementById("recipeProductsContainer").innerHTML = "";
    fillSpecialComponents([]);
    if (id) {
        const r = allRecipes.find(x => x.id === id);
        fillSpecialComponents(r.special_components || []);
        document.getElementById("modalRecipeTitle").textContent = "Modifier la Recette";
        document.getElementById("recipeId").value = r.id;
        document.getElementById("recipeName").value = r.name;
        document.getElementById("recipeDescription").value = r.description || "";
        (r.ingredients || []).forEach(ing => addIngredientRow(ing));
        recipeAssocProducts(r).forEach(p => addRecipeProductRow(p));
    } else {
        document.getElementById("modalRecipeTitle").textContent = "Nouvelle Recette";
    }
    if (!document.querySelector(".recipe-product-row")) addRecipeProductRow();
    openModal("modalRecipe");
}

async function saveRecipe(e) {
    e.preventDefault();
    const id = document.getElementById("recipeId").value;
    const ingredients = Array.from(document.querySelectorAll(".ingredient-row")).map(row => ({
        product_id: parseInt(row.querySelector(".ing-product").value),
        quantity: parseFloat(row.querySelector(".ing-qty").value) || 0,
        unit: row.querySelector(".ing-unit").value,
    }));
    const products = [];
    const seen = new Set();
    for (const row of document.querySelectorAll(".recipe-product-row")) {
        const pid = parseInt(row.querySelector(".rp-product").value);
        if (!pid) continue;
        if (seen.has(pid)) { showToast("Un même produit fini ne peut pas être associé deux fois à la recette", "error"); return; }
        seen.add(pid);
        const entry = { product_id: pid };
        // Ancienne recette : on conserve sa quantité par lot (suggestion, jamais imposée) pour le même produit.
        if (String(pid) === row.dataset.origPid && parseFloat(row.dataset.suggested) > 0) entry.quantity_per_lot = parseFloat(row.dataset.suggested);
        products.push(entry);
    }
    if (!products.length) { showToast("Associez au moins un produit fini à cette recette", "error"); return; }
    const special = readSpecialComponents();
    if (special === null) return;
    // product_id (compat) = premier produit ; units_per_lot n'est plus saisi (la valeur existante est conservée côté serveur).
    const body = {
        name: document.getElementById("recipeName").value.trim(),
        description: document.getElementById("recipeDescription").value,
        ingredients,
        products,
        special_components: special,
    };
    const data = id ? await apiPut(`/api/recipes/${id}`, body) : await apiPost("/api/recipes", body);
    if (data && data.success) {
        showToast("Recette enregistrée");
        closeModal("modalRecipe");
        await loadRecipes();
        renderRecipesList();
        if (selectedRecipeId) selectRecipe(selectedRecipeId);
    } else {
        showToast((data && data.error) || "Erreur", "error");
    }
}

async function deleteRecipe(id) {
    if (!confirm("Supprimer cette recette et tous ses ingrédients ?")) return;
    const data = await apiDelete(`/api/recipes/${id}`);
    if (data && data.success) {
        showToast("Recette supprimée");
        selectedRecipeId = null;
        await loadRecipes();
        renderRecipesList();
        document.getElementById("recipeDetail").innerHTML = `<p class="empty-state">Sélectionnez une recette</p>`;
    } else {
        showToast((data && data.error) || "Erreur", "error");
    }
}

function openManufactureModal(recipeId) {
    const r = allRecipes.find(x => x.id === recipeId);
    document.getElementById("formManufacture").reset();
    document.getElementById("manufactureRecipeId").value = recipeId;
    if (r.multi_product) {
        document.getElementById("manufactureRecipeInfo").textContent =
            `Recette : ${r.name} → Produits : ${r.products.map(p => p.product_name).join(", ")}`;
        document.getElementById("manufactureQuantityGroup").style.display = "none";
        document.getElementById("manufactureLotCountGroup").style.display = "block";
        document.getElementById("manufactureQuantity").required = false;
        document.getElementById("manufactureLotCount").required = true;
    } else {
        document.getElementById("manufactureRecipeInfo").textContent = `Recette : ${r.name} → Produit : ${r.product_name || "-"}`;
        document.getElementById("manufactureQuantityGroup").style.display = "block";
        document.getElementById("manufactureLotCountGroup").style.display = "none";
        document.getElementById("manufactureQuantity").required = true;
        document.getElementById("manufactureLotCount").required = false;
    }
    openModal("modalManufacture");
}

async function saveManufacture(e) {
    e.preventDefault();
    const id = document.getElementById("manufactureRecipeId").value;
    const r = allRecipes.find(x => x.id === parseInt(id));
    const body = r && r.multi_product
        ? { lot_count: parseFloat(document.getElementById("manufactureLotCount").value) || 0 }
        : { quantity: parseFloat(document.getElementById("manufactureQuantity").value) || 0 };
    const data = await apiPost(`/api/recipes/${id}/manufacture`, body);
    if (data && data.success) {
        showToast("Fabrication enregistrée, stock mis à jour");
        closeModal("modalManufacture");
        await loadProducts();
        renderProductsTable();
    } else {
        showToast((data && data.error) || "Erreur", "error");
    }
}


// ─────────────────────────────────────────────
// Nouvelle Production (Modal indépendant)
// ─────────────────────────────────────────────
// Phase 12 — Production flexible : 1) recette → 2) produits finis (libre sélection) → 3) quantités →
// 4) fournées → 5) récapitulatif des matières premières → « Valider la production ».
// L'état de la saisie vit ici ; le serveur recalcule TOUT à la validation (aucune confiance accordée à l'aperçu).
let npState = { recipe: null, selected: {}, seq: 0, timer: null };

function openNewProductionModal() {
    document.getElementById("formNewProduction").reset();
    document.getElementById("newProductionDate").value = todayISO();
    npState = { recipe: null, selected: {}, seq: npState.seq + 1, timer: null };
    document.getElementById("newProductionProductsSection").style.display = "none";
    document.getElementById("newProductionLotRow").style.display = "none";
    document.getElementById("newProductionPreview").style.display = "none";
    document.getElementById("btnConfirmProduction").disabled = true;
    document.getElementById("newProductionLotCount").value = 1;

    const sel = document.getElementById("newProductionRecipeId");
    sel.innerHTML = `<option value="">-- Choisir une recette --</option>` +
        allRecipes.map(r => `<option value="${r.id}">${escapeHtml(r.name)}</option>`).join("");
    openModal("modalNewProduction");
}

function onNewProductionRecipeChange() {
    const recipeId = parseInt(document.getElementById("newProductionRecipeId").value);
    const recipe = allRecipes.find(r => r.id === recipeId) || null;
    npState.recipe = recipe;
    npState.selected = {};          // changer de recette repart d'une sélection vide (pas de produit d'une autre recette)
    document.getElementById("newProductionSelectAll").checked = false;
    const section = document.getElementById("newProductionProductsSection");
    const lotRow = document.getElementById("newProductionLotRow");
    if (!recipe) {
        section.style.display = "none"; lotRow.style.display = "none";
        document.getElementById("newProductionPreview").style.display = "none";
        document.getElementById("btnConfirmProduction").disabled = true;
        return;
    }
    const assoc = recipeAssocProducts(recipe);
    section.style.display = "block";
    lotRow.style.display = assoc.length ? "" : "none";
    document.getElementById("newProductionNoProducts").style.display = assoc.length ? "none" : "block";
    // Seuls les produits finis ASSOCIÉS à la recette sont proposés.
    document.getElementById("newProductionProductsBody").innerHTML = assoc.map(p => `
        <tr>
            <td><input type="checkbox" id="npChk${p.product_id}" aria-label="Fabriquer ${escapeHtml(p.product_name)}" onchange="npToggle(${p.product_id}, this.checked)"></td>
            <td>${escapeHtml(p.product_name)} <small style="color:#888;">(${escapeHtml(p.product_code)})</small></td>
            <td>${escapeHtml(p.packaging || "-")}</td>
            <td>${p.unit_weight_label ? (p.unit_weight_estimated ? "≈ " : "") + escapeHtml(p.unit_weight_label) : "<span style=\"color:#aaa;\">non renseigné</span>"}</td>
            <td><input type="number" id="npQty${p.product_id}" min="0" step="any" placeholder="Unités" style="width:120px;" disabled oninput="npQty(${p.product_id}, this.value)"></td>
        </tr>`).join("");
    npSchedulePreview();
}

function npToggle(pid, checked) {
    const qtyEl = document.getElementById("npQty" + pid);
    if (checked) {
        // Valeur héritée d'une ancienne recette = simple pré-remplissage modifiable (jamais imposée).
        const p = recipeAssocProducts(npState.recipe).find(x => x.product_id === pid);
        const lots = parseInt(document.getElementById("newProductionLotCount").value) || 1;
        const pre = p && p.suggested_per_lot > 0 ? Math.round(p.suggested_per_lot * lots * 1000) / 1000 : "";
        qtyEl.disabled = false;
        if (!qtyEl.value && pre !== "") qtyEl.value = pre;
        npState.selected[pid] = qtyEl.value;
        if (!qtyEl.value) qtyEl.focus();
    } else {
        qtyEl.disabled = true;
        delete npState.selected[pid];
    }
    const all = recipeAssocProducts(npState.recipe).length;
    document.getElementById("newProductionSelectAll").checked = all > 0 && Object.keys(npState.selected).length === all;
    npSchedulePreview();
}

function npQty(pid, value) {
    if (pid in npState.selected) npState.selected[pid] = value;
    npSchedulePreview();
}

function npSelectAll(checked) {
    if (!npState.recipe) return;
    recipeAssocProducts(npState.recipe).forEach(p => {
        const chk = document.getElementById("npChk" + p.product_id);
        if (chk && chk.checked !== checked) { chk.checked = checked; npToggle(p.product_id, checked); }
    });
}

// Sélection courante → liste d'« outputs » valides (quantité > 0) + indicateur de saisie incomplète.
function npCollectOutputs() {
    const outputs = []; let incomplete = false;
    Object.keys(npState.selected).forEach(k => {
        const q = parseFloat(npState.selected[k]);
        if (q > 0) outputs.push({ product_id: parseInt(k), quantity: q }); else incomplete = true;
    });
    return { outputs, incomplete };
}

function npSchedulePreview() {
    const btn = document.getElementById("btnConfirmProduction");
    btn.disabled = true;                     // jamais de validation sur un aperçu périmé
    clearTimeout(npState.timer);
    npState.timer = setTimeout(updateNewProductionPreview, 250);
}

async function updateNewProductionPreview() {
    const btn = document.getElementById("btnConfirmProduction");
    const box = document.getElementById("newProductionPreview");
    const recipe = npState.recipe;
    const lotCount = parseFloat(document.getElementById("newProductionLotCount").value) || 0;
    const { outputs, incomplete } = npCollectOutputs();
    const errEl = document.getElementById("newProductionStockError");
    const mySeq = ++npState.seq;             // invalide toute réponse d'aperçu encore en vol
    if (!recipe || !outputs.length || incomplete || lotCount <= 0 || lotCount !== Math.floor(lotCount)) {
        box.style.display = "none"; btn.disabled = true;
        return;
    }
    const data = await apiPost(`/api/recipes/${recipe.id}/preview`, { lot_count: lotCount, outputs });
    if (mySeq !== npState.seq) return;      // une saisie plus récente a déjà relancé l'aperçu
    if (!(data && data.success)) {
        box.style.display = "block";
        document.getElementById("newProductionPreviewBody").innerHTML = "";
        document.getElementById("newProductionWeightInfo").textContent = "";
        document.getElementById("newProductionWeightWarning").style.display = "none";
        errEl.textContent = (data && data.error) || "Erreur de calcul";
        btn.disabled = true;
        return;
    }
    const stockLine = (name, code, tag, available, required, remaining, unit, ok, unitError) => `
        <tr${tag ? ' style="background:#f8f9fa;"' : ""}>
            <td>${escapeHtml(name)} <small style="color:#888;">(${escapeHtml(code)})</small>${tag ? ' <em style="color:#888;font-size:11px;">(emballage)</em>' : ""}</td>
            <td>${npFmt(available)} ${escapeHtml(unit)}</td>
            <td><strong>${unitError ? "—" : npFmt(required) + " " + escapeHtml(unit)}</strong></td>
            <td style="${!unitError && remaining < 0 ? "color:#c0392b;font-weight:600;" : ""}">${unitError ? "—" : npFmt(remaining) + " " + escapeHtml(unit)}</td>
            <td>${ok ? '<span class="badge badge-ok">OK</span>' : '<span class="badge badge-out">Insuffisant</span>'}${unitError ? `<br><small style="color:#c0392b;">${escapeHtml(unitError)}</small>` : ""}</td>
        </tr>`;
    let html = "";
    data.raw_materials.forEach(rm => {
        html += stockLine(rm.product_name, rm.product_code, false, rm.available, rm.required, rm.remaining, rm.stock_unit || rm.unit, rm.sufficient, rm.unit_error);
    });
    data.packaging.forEach(pkg => {
        html += stockLine(pkg.product_name, pkg.product_code, true, pkg.available, pkg.required, pkg.remaining, pkg.unit || "", pkg.sufficient, null);
    });
    document.getElementById("newProductionPreviewBody").innerHTML = html || `<tr><td colspan="5" class="empty-state">Aucune consommation définie</td></tr>`;

    const w = data.weights || {};
    document.getElementById("newProductionWeightInfo").innerHTML =
        (w.requested_kg != null ? `Poids des produits demandés : <strong>${npFmt(w.requested_kg)} kg</strong>` : `Poids demandé non calculable (poids unitaire absent : ${escapeHtml((w.products_without_weight || []).join(", "))})`) +
        (w.theoretical_kg > 0 ? ` &nbsp;•&nbsp; Poids théorique du mélange (${npFmt(lotCount)} fournée(s)) : <strong>${npFmt(w.theoretical_kg)} kg</strong>${w.theoretical_estimated ? " (volumes comptés à 1 L = 1 kg)" : ""}` : "");
    const warnEl = document.getElementById("newProductionWeightWarning");
    warnEl.textContent = w.warning ? "⚠ " + w.warning + " (information : elle ne bloque pas la validation)" : "";
    warnEl.style.display = w.warning ? "block" : "none";
    box.style.display = "block";

    if (data.can_produce) {
        errEl.textContent = "";
        btn.disabled = false;
    } else {
        btn.disabled = true;
        const missing = [...data.raw_materials, ...data.packaging].filter(x => !x.sufficient);
        errEl.innerHTML = "🔴 Stock insuffisant :<br>" + missing.map(m => {
            const u = m.stock_unit || m.unit || "";
            return m.unit_error
                ? `• <strong>${escapeHtml(m.product_name)}</strong> : ${escapeHtml(m.unit_error)}`
                : `• <strong>${escapeHtml(m.product_name)}</strong> : disponible ${npFmt(m.available)} ${escapeHtml(u)}, nécessaire ${npFmt(m.required)} ${escapeHtml(u)}, manque ${npFmt(m.shortage != null ? m.shortage : m.required - m.available)} ${escapeHtml(u)}`;
        }).join("<br>");
    }
}

let npSaving = false;
async function saveNewProduction(e) {
    e.preventDefault();
    if (npSaving) return;                    // anti double-clic : une production ne doit jamais être validée deux fois
    const recipe = npState.recipe;
    const lotCount = parseFloat(document.getElementById("newProductionLotCount").value) || 0;
    if (!recipe) { showToast("Choisissez une recette", "error"); return; }
    const { outputs, incomplete } = npCollectOutputs();
    if (!outputs.length) { showToast("Sélectionnez au moins un produit fini et saisissez sa quantité", "error"); return; }
    if (incomplete) { showToast("Saisissez une quantité supérieure à zéro pour chaque produit coché", "error"); return; }
    if (lotCount <= 0 || lotCount !== Math.floor(lotCount)) { showToast("Le nombre de fournées doit être un entier strictement positif", "error"); return; }

    const body = {
        date: document.getElementById("newProductionDate").value,
        recipe_id: recipe.id,
        lot_count: lotCount,
        outputs,
        status: "Terminé",
        responsible: currentUsername,
    };
    npSaving = true;
    document.getElementById("btnConfirmProduction").disabled = true;
    try {
        const data = await apiPost("/api/production_orders", body);
        if (data && data.success) {
            const label = (data.outputs || []).map(o => `${escapeHtml(o.product_name)} × ${npFmt(o.quantity)}`).join(", ");
            showToast(`Production enregistrée — ${data.lot_number || ""} : ${label}`);
            closeModal("modalNewProduction");
            await loadProductionOrders();
            await loadProducts();
            await loadProductionHistory();
        } else {
            showToast((data && data.error) || "Erreur", "error");
            npSchedulePreview();             // le stock a peut-être changé : on rafraîchit l'aperçu
        }
    } finally {
        npSaving = false;
    }
}

async function loadProductionHistory() {
    const data = await apiGet("/api/production_history");
    if (!data || !data.success) return;
    window._productionHistory = data.history;
    renderProductionHistory(data.history);
}

function renderProductionHistory(history) {
    const search = (document.getElementById("productionHistorySearch").value || "").toLowerCase();
    let list = history ? history.slice() : [];
    if (search) list = list.filter(h =>
        (h.number && h.number.toLowerCase().includes(search)) ||
        (h.recipe_name && h.recipe_name.toLowerCase().includes(search)) ||
        (h.product_name && h.product_name.toLowerCase().includes(search))
    );

    document.getElementById("productionHistoryBody").innerHTML = list.map(h => {
        // Phase 4 — Partie 1 : plusieurs produits générés (recette multi-produits) — affichés
        // ensemble ; un seul produit (legacy) reste affiché comme avant.
        const productLabel = (h.outputs && h.outputs.length > 1)
            ? h.outputs.map(o => escapeHtml(o.product_name)).join(", ")
            : escapeHtml(h.product_name);
        const quantityLabel = (h.outputs && h.outputs.length > 1)
            ? h.outputs.map(o => formatMoney(o.quantity)).join(" / ")
            : formatMoney(h.quantity);
        return `
        <tr>
            <td>${escapeHtml(h.number)}</td>
            <td>${escapeHtml(h.recipe_name || "-")}${h.recipe_version_snapshot ? ` <span style="color:#999;font-size:11px;">(v${h.recipe_version_snapshot})</span>` : ""}</td>
            <td>${productLabel}</td>
            <td>${formatMoney(h.lot_count || 0)}</td>
            <td>${quantityLabel}</td>
            <td>${formatDate(h.date)}</td>
            <td>${escapeHtml(h.created_by || "-")}</td>
            <td class="actions-cell">
                <button class="btn btn-sm btn-info" onclick="showProductionDetail(${h.id})">Détail</button>
                <button class="btn btn-sm btn-primary" onclick="openTraceSheet(${h.id})">Fiche de traçabilité</button>
            </td>
        </tr>`;
    }).join("") || `<tr><td colspan="8" class="empty-state">Aucune production enregistrée</td></tr>`;
}

async function showProductionDetail(orderId) {
    const data = await apiGet(`/api/production_orders/${orderId}/consumptions`);
    if (!data || !data.success) { showToast("Erreur de chargement", "error"); return; }
    const order = (window._productionHistory || []).find(h => h.id === orderId);
    const title = order ? `Production ${order.number}` : `Détail Production`;
    const versionLabel = order && order.recipe_version_snapshot ? ` — recette « ${escapeHtml(order.recipe_name || '')} » v${order.recipe_version_snapshot} (figée)` : "";
    const typeLabel = t => t === "RAW_MATERIAL" ? "Matière première" : t === "PACKAGING" ? "Emballage" : t === "FINISHED_PRODUCT" ? "Produit fini" : "-";
    const rateLabel = c => c.unit_rate == null ? "-" : (c.rate_basis === "per_unit" ? `${formatMoney(c.unit_rate)} / unité` : `${formatMoney(c.unit_rate)} / lot`);
    let html = `<p style="color:#666;font-size:12px;margin-bottom:10px;">${versionLabel}</p>`;
    // Phase 4 — Partie 1 : produits générés par cet ordre (plusieurs pour une recette multi-produits).
    if (order && order.outputs && order.outputs.length > 1) {
        html += `<h4 style="font-size:13px;margin-bottom:6px;">Produits générés</h4>`;
        html += `<table class="data-table" style="margin-bottom:14px;"><thead><tr><th>Produit</th><th>Code</th><th>Quantité</th></tr></thead><tbody>`;
        html += order.outputs.map(o => `<tr><td>${escapeHtml(o.product_name)}</td><td>${escapeHtml(o.product_code)}</td><td>${formatMoney(o.quantity)}</td></tr>`).join("");
        html += `</tbody></table>`;
    }
    html += `<table class="data-table"><thead><tr><th>Type</th><th>Produit</th><th>Code</th><th>Taux (snapshot)</th><th>Quantité totale</th><th>Unité</th></tr></thead><tbody>`;
    html += data.consumptions.map(c => `<tr><td>${escapeHtml(typeLabel(c.type))}</td><td>${escapeHtml(c.product_name)}</td><td>${escapeHtml(c.product_code)}</td><td>${escapeHtml(rateLabel(c))}</td><td>${formatMoney(c.quantity)}</td><td>${escapeHtml(c.unit || "-")}</td></tr>`).join("");
    html += `</tbody></table>`;

    // Affichage dans un modal temporaire ou alert custom
    const modal = document.createElement("div");
    modal.className = "modal active";
    modal.innerHTML = `<div class="modal-content" style="max-width:650px;"><div class="modal-header"><h3>${escapeHtml(title)}</h3><button class="modal-close" aria-label="Fermer" onclick="this.closest('.modal').remove()">&times;</button></div><div style="padding:20px;">${html}</div></div>`;
    modal.addEventListener("click", e => { if (e.target === modal) modal.remove(); });
    document.body.appendChild(modal);
}

// ─────────────────────────────────────────────
// Clients (nécessaire ici pour les selects des BL/Factures/Retours)
// ─────────────────────────────────────────────
async function loadClients() {
    const data = await apiGet("/api/clients");
    if (data && data.success) allClients = data.clients;
}
async function loadSellersList() {
    // Liste allégée (sans données financières), accessible à tous les rôles connectés,
    // utilisée pour peupler les sélecteurs Client → Vendeur et BL → Vendeur (PARTIE 11-12).
    const data = await apiGet("/api/sellers/list");
    if (data && data.success) allSellers = data.sellers;
}
function fillSellerSelect(sel, selectedId) {
    const isFilter = sel.id === "settlementSellerFilter";
    sel.innerHTML = (isFilter ? `<option value="">Tous les vendeurs</option>` : `<option value="">— Aucun —</option>`) +
        allSellers.map(s => `<option value="${s.id}" ${selectedId && String(selectedId) === String(s.id) ? "selected" : ""}>${escapeHtml(s.name)}${s.zone ? " (" + escapeHtml(s.zone) + ")" : ""}</option>`).join("");
}
function fillClientSelect(sel) {
    sel.innerHTML = `<option value="">-- Choisir --</option>` +
        allClients.map(c => `<option value="${c.id}">${escapeHtml(c.name)} (${c.discount || 0}%)</option>`).join("");
}
function fillClientFilter(sel) {
    sel.innerHTML = `<option value="">Tous les clients</option>` +
        allClients.map(c => `<option value="${c.id}">${escapeHtml(c.name)}</option>`).join("");
}

// ─────────────────────────────────────────────
// Bons de Livraison
// ─────────────────────────────────────────────
async function loadDeliveryNotes() {
    const data = await apiGet("/api/delivery_notes");
    if (data && data.success) allDeliveryNotes = data.delivery_notes;
    fillClientFilter(document.getElementById("deliveryFilterClient"));
    renderDeliveryNotesTable();
}

function renderDeliveryNotesTable() {
    const search = (document.getElementById("deliverySearch").value || "").toLowerCase();
    const clientFilter = document.getElementById("deliveryFilterClient").value;
    const statusFilter = document.getElementById("deliveryFilterStatus").value;
    let list = allDeliveryNotes.slice();
    if (search) list = list.filter(n => n.number.toLowerCase().includes(search) || n.client_name.toLowerCase().includes(search));
    if (clientFilter) list = list.filter(n => String(n.client_id) === clientFilter);
    if (statusFilter) list = list.filter(n => n.status === statusFilter);

    const rowFn = (n) => `
        <tr>
            <td>${escapeHtml(n.number)}</td>
            <td>${escapeHtml(n.client_name)}</td>
            <td>${formatDate(n.date)}</td>
            <td>${escapeHtml(n.city || "-")}</td>
            <td>${escapeHtml(n.payment_mode)}${n.payment_mode_other ? " (" + escapeHtml(n.payment_mode_other) + ")" : ""}</td>
            <td>${formatMoney(n.subtotal)}</td>
            <td>${formatMoney(n.discount_amount)}</td>
            <td>${formatMoney(n.total)}</td>
            <td>${statusBadge(n.status)}</td>
            <td>${statusBadge(n.declaration || "Non déclaré")}</td>
            <td>${n.mode_livraison === "livree"
                ? `<button type="button" class="btn btn-sm btn-warning" onclick="openLogisticsChargeForDelivery(${n.id})">Charges logistique</button>`
                : `<span style="color:#aaa;font-size:12px;" title="Livraison par le client : aucun frais de transport pour VCF">—</span>`}</td>
            <td class="actions-cell">
                <button class="btn btn-sm btn-info" onclick="printDeliveryNote(${n.id})">Imprimer</button>
                <button class="btn btn-sm btn-secondary" onclick="openDocumentTimeline('delivery_notes', ${n.id}, '${escapeHtml(n.number)}')" aria-label="Voir la chronologie">🕒</button>
                ${n.status === "Brouillon" ? `<button class="btn btn-sm btn-secondary" onclick="openDeliveryModal(${n.id})">Modifier</button>` : ""}
                ${n.status === "Brouillon" ? `<button class="btn btn-sm btn-success" onclick="validateDelivery(${n.id})">Valider</button>` : ""}
                ${n.invoiced
                    ? `<span class="badge badge-invoiced" title="Facture ${escapeHtml(n.invoice_number || "")}">Facturé (${escapeHtml(n.invoice_number || "")})</span>`
                    : ((n.declaration || "Non déclaré") === "Déclaré"
                        ? `<button class="btn btn-sm btn-warning" onclick="createInvoiceFromDelivery(${n.id})">Facturer</button>`
                        : `<button class="btn btn-sm btn-warning" disabled title="Ce BL est marqué comme Non déclaré et ne peut pas être facturé.">Facturer</button>`)}
                ${n.status === "Validé" && !n.invoiced ? `<button class="btn btn-sm btn-warning admin-only" onclick="cancelDeliveryNote(${n.id})">Annuler</button>` : ""}
                ${n.status !== "Validé" && n.status !== "Annulé" ? `<button class="btn btn-sm btn-danger admin-only" onclick="deleteDeliveryNote(${n.id})">Suppr.</button>` : ""}
            </td>
        </tr>
    `;
    _rerenderTableForKey["delivery_notes"] = renderDeliveryNotesTable;
    list = _applySortState("delivery_notes", list);
    renderWithPagination("delivery_notes", list, document.getElementById("deliveryNotesBody"), rowFn, `<tr><td colspan="11" class="empty-state">Aucun bon de livraison trouvé <button type="button" class="btn btn-sm btn-primary" onclick="openDeliveryModal()">+ Nouveau BL</button></td></tr>`);
}

async function openLogisticsChargeForDelivery(id) {
    const n = allDeliveryNotes.find(x => x.id === id);
    if (!n) return;
    if (n.mode_livraison !== "livree") return;
    await loadExpenses();
    showSection("expenses");
    openExpenseModal();
    document.getElementById("expenseCategory").value = "Logistique";
    document.getElementById("expenseMonth").value = (n.date || todayISO()).slice(0, 7);
    document.getElementById("expenseDate").value = n.date || todayISO();
    document.getElementById("expenseDescription").value = `Transport BL ${n.number} — ${n.client_name}`;
    updateExpenseDescriptionUI();
}

function renderDeliveryItemRow(item, idx) {
    const options = allProducts.filter(p => p.type === "finished")
        .map(p => `<option value="${p.id}" ${item.product_id === p.id ? "selected" : ""}>${escapeHtml(p.product_code)} - ${escapeHtml(p.name)}</option>`).join("");
    return `
        <tr>
            <td><select onchange="updateDeliveryItem(${idx}, this)">${options}</select></td>
            <td>${escapeHtml(item.product_code || "-")}</td>
            <td>${escapeHtml(item.packaging || "-")}</td>
            <td>${formatMoney(item.unit_price)}</td>
            <td><input type="number" step="0.01" value="${item.quantity}" style="width:80px;" onchange="updateDeliveryQty(${idx}, this.value)"></td>
            <td>${formatMoney(item.quantity * item.unit_price)}</td>
            <td><button type="button" class="btn btn-sm btn-danger" onclick="removeDeliveryItem(${idx})">✕</button></td>
        </tr>
    `;
}

function renderDeliveryItemsTable() {
    document.getElementById("deliveryItemsBody").innerHTML = deliveryItems.map((it, idx) => renderDeliveryItemRow(it, idx)).join("");
    updateDeliveryTotals();
}

// ─────────────────────────────────────────────
// PHASE 3C / §26 : scan de code-barres via la caméra (dégradation gracieuse si la caméra
// n'est pas disponible — dans ce cas la saisie manuelle du champ reste pleinement fonctionnelle).
// La librairie de lecture n'est chargée que si l'utilisateur clique réellement sur "Scanner",
// pour ne jamais imposer de dépendance ni de permission caméra à qui ne l'utilise pas.
// ─────────────────────────────────────────────
let _html5QrcodeLoaded = false;
function _loadBarcodeLib(callback, onError) {
    if (_html5QrcodeLoaded && window.Html5Qrcode) { callback(); return; }
    const script = document.createElement("script");
    script.src = "https://unpkg.com/html5-qrcode@2.3.8/html5-qrcode.min.js";
    script.onload = () => { _html5QrcodeLoaded = true; callback(); };
    script.onerror = () => onError && onError();
    document.head.appendChild(script);
}

function startBarcodeScan(targetInputId) {
    if (!navigator.mediaDevices || !navigator.mediaDevices.getUserMedia) {
        showToast("Caméra non disponible sur cet appareil — saisissez le code manuellement", "error");
        return;
    }
    _loadBarcodeLib(() => {
        const existing = document.getElementById("modalBarcodeScan");
        if (existing) existing.remove();
        const modal = document.createElement("div");
        modal.className = "modal active";
        modal.id = "modalBarcodeScan";
        modal.innerHTML = `
            <div class="modal-content">
                <div class="modal-header">
                    <h3>Scanner un code-barres</h3>
                    <button class="modal-close" aria-label="Fermer" onclick="stopBarcodeScan()">&times;</button>
                </div>
                <div id="barcodeScanReader" style="width:100%;"></div>
                <p style="font-size:12px;color:#888;margin-top:10px;">Autorisez l'accès à la caméra si demandé. En cas d'échec, fermez cette fenêtre et saisissez le code manuellement.</p>
            </div>`;
        document.body.appendChild(modal);
        try {
            window._html5QrScanner = new Html5Qrcode("barcodeScanReader");
            window._html5QrScanner.start(
                { facingMode: "environment" },
                { fps: 10, qrbox: 250 },
                (decodedText) => {
                    stopBarcodeScan();
                    onBarcodeScanned(targetInputId, decodedText);
                },
                () => {}
            ).catch(() => {
                showToast("Impossible d'accéder à la caméra — vérifiez les permissions ou saisissez le code manuellement", "error");
                stopBarcodeScan();
            });
        } catch (e) {
            showToast("Erreur du scanner de code-barres", "error");
            stopBarcodeScan();
        }
    }, () => showToast("Impossible de charger le scanner (connexion internet requise)", "error"));
}

function stopBarcodeScan() {
    if (window._html5QrScanner) {
        try {
            window._html5QrScanner.stop().then(() => window._html5QrScanner.clear()).catch(() => {});
        } catch (e) { /* pas de scan actif */ }
        window._html5QrScanner = null;
    }
    const modal = document.getElementById("modalBarcodeScan");
    if (modal) modal.remove();
}

async function onBarcodeScanned(targetInputId, code) {
    if (targetInputId === "_deliveryBarcodeTarget") {
        // Contexte "Ajouter un produit au BL par code-barres" : recherche + ajout automatique.
        // Si le produit est déjà présent dans le BL (scan répété du même article), on incrémente
        // simplement sa quantité de 1 au lieu de créer une nouvelle ligne en double.
        const data = await apiGet(`/api/products/barcode/${encodeURIComponent(code)}`);
        if (data && data.success) {
            const p = data.product;
            const existingIdx = deliveryItems.findIndex(it => it.product_id === p.id);
            if (existingIdx !== -1) {
                deliveryItems[existingIdx].quantity = (parseFloat(deliveryItems[existingIdx].quantity) || 0) + 1;
                showToast(`${p.name} : quantité +1 (total ${deliveryItems[existingIdx].quantity})`);
            } else {
                deliveryItems.push({
                    product_id: p.id, product_code: p.product_code, product_name: p.name,
                    packaging: p.packaging, unit_price: p.unit_price, quantity: 1,
                });
                showToast(`${p.name} ajouté au BL (code-barres)`);
            }
            renderDeliveryItemsTable();
        } else {
            showToast("Aucun produit ne correspond à ce code-barres", "error");
        }
        return;
    }
    const input = document.getElementById(targetInputId);
    if (input) {
        input.value = code;
        input.dispatchEvent(new Event("input"));
        input.dispatchEvent(new Event("change"));
    }
    showToast("Code scanné : " + code);
}

function addDeliveryItem() {
    const firstFinished = allProducts.find(p => p.type === "finished");
    if (!firstFinished) { showToast("Aucun produit fini disponible", "error"); return; }
    deliveryItems.push({
        product_id: firstFinished.id, product_code: firstFinished.product_code,
        product_name: firstFinished.name, packaging: firstFinished.packaging,
        unit_price: firstFinished.unit_price, quantity: 1
    });
    renderDeliveryItemsTable();
}
function updateDeliveryItem(idx, sel) {
    const p = allProducts.find(x => x.id === parseInt(sel.value));
    deliveryItems[idx] = { ...deliveryItems[idx], product_id: p.id, product_code: p.product_code, product_name: p.name, packaging: p.packaging, unit_price: p.unit_price };
    renderDeliveryItemsTable();
}
function updateDeliveryQty(idx, val) {
    deliveryItems[idx].quantity = parseFloat(val) || 0;
    renderDeliveryItemsTable();
}
function removeDeliveryItem(idx) {
    deliveryItems.splice(idx, 1);
    renderDeliveryItemsTable();
}
function updatePaymentModeOptions(clientSelectId, paymentSelectId, otherGroupId) {
    // Filtre les modes de paiement affichés selon les modes autorisés pour le client sélectionné.
    // Aucune restriction définie = tous les modes restent proposés (comportement existant conservé).
    const clientId = document.getElementById(clientSelectId).value;
    const client = allClients.find(c => String(c.id) === clientId);
    const select = document.getElementById(paymentSelectId);
    const previousValue = select.value;
    let allowed = [];
    try { allowed = client ? JSON.parse(client.allowed_payment_modes || "[]") : []; } catch (e) { allowed = []; }
    allowed = allowed.map(m => m === "Virement" ? "Virement bancaire" : m);
    const modesToShow = allowed.length ? allowed : PAYMENT_MODES;
    select.innerHTML = modesToShow.map(m => `<option value="${m}">${m}</option>`).join("");
    if (modesToShow.includes(previousValue)) {
        select.value = previousValue;
    } else {
        select.value = modesToShow[0] || "";
        if (otherGroupId) document.getElementById(otherGroupId).style.display = select.value === "Autre" ? "block" : "none";
    }
}

function updateDeliveryTotals() {
    const subtotal = deliveryItems.reduce((s, it) => s + it.quantity * it.unit_price, 0);
    const clientId = document.getElementById("deliveryClientId").value;
    const client = allClients.find(c => String(c.id) === clientId);
    const pct = client ? client.discount : 0;
    const discountAmount = subtotal * (pct / 100);
    const total = subtotal - discountAmount;
    document.getElementById("deliverySubtotal").textContent = formatMoney(subtotal);
    document.getElementById("deliveryDiscountPct").textContent = pct;
    document.getElementById("deliveryDiscountAmount").textContent = formatMoney(discountAmount);
    document.getElementById("deliveryTotal").textContent = formatMoney(total);
}

function toggleDeliveryDueDateVisibility() {
    const isCredit = document.getElementById("deliverySaleType").value === "À crédit";
    document.getElementById("deliveryDueDateGroup").style.display = isCredit ? "block" : "none";
    if (!isCredit) document.getElementById("deliveryDueDate").value = "";
    // Règlement initial / mode : uniquement pour une vente non comptant (crédit, acompte).
    // En Comptant le backend règle automatiquement la totalité : rien à saisir.
    const isComptant = document.getElementById("deliverySaleType").value === "Comptant";
    const row = document.getElementById("deliveryInitialPaymentRow");
    if (row) row.style.display = isComptant ? "none" : "";
    if (isComptant) document.getElementById("deliveryInitialPayment").value = "0";
}

function openDeliveryModal(id) {
    document.getElementById("formDeliveryNote").reset();
    document.getElementById("deliveryNoteId").value = "";
    deliveryItems = [];
    fillClientSelect(document.getElementById("deliveryClientId"));
    fillSellerSelect(document.getElementById("deliverySellerId"));
    document.getElementById("deliveryDate").value = todayISO();
    document.getElementById("deliveryOtherPaymentGroup").style.display = "none";
    document.getElementById("deliveryClientNameChoiceGroup").style.display = "none";
    document.getElementById("deliveryInitialPayment").value = "0";
    document.getElementById("deliveryInitialPaymentInfo").style.display = "none";
    
    if (id) {
        const n = allDeliveryNotes.find(x => x.id === id);
        document.getElementById("modalDeliveryTitle").textContent = "Modifier Bon de Livraison";
        document.getElementById("deliveryNoteId").value = n.id;
        document.getElementById("deliveryShowPrices").value = (n.show_prices === 0 || n.show_prices === "0") ? "0" : "1";
        document.getElementById("deliveryClientId").value = n.client_id;
        document.getElementById("deliveryDate").value = n.date;
        document.getElementById("deliveryCity").value = n.city || "";
        document.getElementById("deliverySaleType").value = n.sale_type || "Comptant";
        document.getElementById("deliveryModeLivraison").value = n.mode_livraison || "enlevement";
        document.getElementById("deliveryDeclaration").value = n.declaration || "Non déclaré";
        document.getElementById("deliveryDueDate").value = n.due_date || "";
        toggleDeliveryDueDateVisibility();
        document.getElementById("deliverySellerId").value = n.seller_id || "";
        updatePaymentModeOptions("deliveryClientId", "deliveryPaymentMode", "deliveryOtherPaymentGroup");
        document.getElementById("deliveryPaymentMode").value = n.payment_mode === "Virement" ? "Virement bancaire" : n.payment_mode;
        document.getElementById("deliveryOtherPayment").value = n.payment_mode_other || "";
        document.getElementById("deliveryInitialPaymentMode").innerHTML = PAYMENT_MODES.map(m => `<option value="${m}">${m}</option>`).join("");
        document.getElementById("deliveryInitialPaymentMode").value = document.getElementById("deliveryPaymentMode").value;
        if (n.payment_mode === "Autre") document.getElementById("deliveryOtherPaymentGroup").style.display = "block";
        deliveryItems = (n.items || []).map(it => ({ ...it }));
        
        // Gérer l'affichage et la sélection des radio buttons nom réel/alias
        const client = allClients.find(c => c.id === n.client_id);
        if (client && client.alias && client.alias.trim()) {
            document.getElementById("deliveryClientNameChoiceGroup").style.display = "block";
            if (n.client_display_name === client.alias.trim()) {
                document.querySelector('input[name="deliveryNameChoice"][value="alias"]').checked = true;
            } else {
                document.querySelector('input[name="deliveryNameChoice"][value="real"]').checked = true;
            }
        }
    } else {
        document.getElementById("modalDeliveryTitle").textContent = "Nouveau Bon de Livraison";
        document.getElementById("deliverySaleType").value = "Comptant";
        document.getElementById("deliveryModeLivraison").value = "enlevement";
        document.getElementById("deliveryDeclaration").value = "Non déclaré";
        document.getElementById("deliveryDueDate").value = "";
        document.getElementById("deliveryShowPrices").value = "1";
        toggleDeliveryDueDateVisibility();
        updatePaymentModeOptions("deliveryClientId", "deliveryPaymentMode", "deliveryOtherPaymentGroup");
        document.getElementById("deliveryInitialPaymentMode").innerHTML = PAYMENT_MODES.map(m => `<option value="${m}">${m}</option>`).join("");
        document.getElementById("deliveryInitialPaymentMode").value = document.getElementById("deliveryPaymentMode").value;
    }
    renderDeliveryItemsTable();
    openModal("modalDeliveryNote");
}

async function saveDeliveryNote(e) {
    e.preventDefault();
    if (!deliveryItems.length) { showToast("Ajoutez au moins une ligne", "error"); return; }
    const id = document.getElementById("deliveryNoteId").value;
    const clientId = parseInt(document.getElementById("deliveryClientId").value);
    const client = allClients.find(c => c.id === clientId);
    
    let clientDisplayName = client.name;
    const nameChoice = document.querySelector('input[name="deliveryNameChoice"]:checked');
    if (nameChoice && nameChoice.value === 'alias' && client.alias && client.alias.trim()) {
        clientDisplayName = client.alias.trim();
    }
    
   const body = {
    client_id: clientId,
    client_display_name: clientDisplayName,
    client_name_choice: nameChoice ? nameChoice.value : "real",
    date: document.getElementById("deliveryDate").value,
    city: document.getElementById("deliveryCity").value,
    sale_type: document.getElementById("deliverySaleType").value,
    mode_livraison: document.getElementById("deliveryModeLivraison").value,
    declaration: document.getElementById("deliveryDeclaration").value,
    due_date: document.getElementById("deliveryDueDate").value || null,
    payment_mode: document.getElementById("deliveryPaymentMode").value,
    payment_mode_other: document.getElementById("deliveryOtherPayment").value,
    initial_payment_amount: parseFloat(document.getElementById("deliveryInitialPayment").value) || 0,
    initial_payment_mode: document.getElementById("deliveryInitialPaymentMode").value,
    seller_id: document.getElementById("deliverySellerId").value ? parseInt(document.getElementById("deliverySellerId").value) : null,
    show_prices: document.getElementById("deliveryShowPrices").value,
    items: deliveryItems,
};
    const data = id ? await apiPut(`/api/delivery_notes/${id}`, body) : await apiPost("/api/delivery_notes", body);
    if (data && data.success) {
        showToast("Bon de livraison enregistré");
        closeModal("modalDeliveryNote");
        await loadDeliveryNotes();
    } else {
        showToast((data && data.error) || "Erreur", "error");
    }
}

async function validateDelivery(id) {
    if (!confirm("Valider ce bon de livraison ? Il ne sera plus modifiable (sauf par un admin).")) return;
    const data = await apiPut(`/api/delivery_notes/${id}`, { status: "Validé" });
    if (data && data.success) { showToast("Bon validé"); await loadDeliveryNotes(); }
    else showToast((data && data.error) || "Erreur", "error");
}

async function deleteDeliveryNote(id) {
    if (!confirm("Supprimer ce bon de livraison ?")) return;
    const data = await apiDelete(`/api/delivery_notes/${id}`);
    if (data && data.success) { showToast("Supprimé"); await loadDeliveryNotes(); }
    else showToast((data && data.error) || "Erreur", "error");
}

function cancelDeliveryNote(id) {
    const note = allDeliveryNotes.find(n => n.id === id);
    if (!note) return;
    const modal = document.createElement("div");
    modal.className = "modal active";
    modal.innerHTML = `
        <div class="modal-content" style="max-width:420px;">
            <div class="modal-header"><h3>Annuler le BL ${escapeHtml(note.number)}</h3><button class="modal-close" aria-label="Fermer" onclick="this.closest('.modal').remove()">&times;</button></div>
            <form id="formCancelDelivery">
                <p style="background:#fff3cd;padding:10px;border-radius:6px;font-size:13px;">
                    Cette annulation restaurera au stock l'ensemble des articles livrés sur ce BL
                    (total ${formatMoney(note.total)} DH) et retirera son montant des ventes du client.
                </p>
                <div class="form-group">
                    <label>Motif de l'annulation (obligatoire)</label>
                    <textarea id="cancelDeliveryReason" rows="3" required></textarea>
                </div>
                <p id="cancelDeliveryError" style="color:#dc3545;font-size:12px;display:none;"></p>
                <div class="modal-footer">
                    <button type="button" class="btn btn-secondary" onclick="this.closest('.modal').remove()">Fermer</button>
                    <button type="submit" class="btn btn-danger">Confirmer l'annulation</button>
                </div>
            </form>
        </div>`;
    document.body.appendChild(modal);
    document.getElementById("formCancelDelivery").addEventListener("submit", async (e) => {
        e.preventDefault();
        const reason = document.getElementById("cancelDeliveryReason").value.trim();
        const errEl = document.getElementById("cancelDeliveryError");
        if (!reason) { errEl.textContent = "Le motif est obligatoire."; errEl.style.display = "block"; return; }
        const data = await apiPost(`/api/delivery_notes/${id}/cancel`, { reason });
        if (data && data.success) {
            modal.remove();
            showToast("BL annulé, stock restitué");
            loadDeliveryNotes();
            loadProducts();
        } else {
            errEl.textContent = (data && data.error) || "Erreur";
            errEl.style.display = "block";
        }
    });
}

async function createInvoiceFromDelivery(id) {
    if (!confirm("Créer une facture à partir de ce bon de livraison ?")) return;
    const data = await apiPost(`/api/delivery_notes/${id}/create_invoice`);
    if (data && data.success) {
        showToast(`Facture ${data.number} créée`);
        await loadInvoices();
        showSection("invoices");
    } else {
        showToast((data && data.error) || "Erreur", "error");
    }
}

// ─────────────────────────────────────────────
// Factures
// ─────────────────────────────────────────────
async function loadInvoices() {
    const data = await apiGet("/api/invoices");
    if (data && data.success) allInvoices = data.invoices;
    fillClientFilter(document.getElementById("invoiceFilterClient"));
    renderInvoicesTable();
}

function renderInvoicesTable() {
    const search = (document.getElementById("invoiceSearch").value || "").toLowerCase();
    const clientFilter = document.getElementById("invoiceFilterClient").value;
    const statusFilter = document.getElementById("invoiceFilterStatus").value;
    let list = allInvoices.slice();
    if (search) list = list.filter(n => n.number.toLowerCase().includes(search) || n.client_name.toLowerCase().includes(search));
    if (clientFilter) list = list.filter(n => String(n.client_id) === clientFilter);
    if (statusFilter) list = list.filter(n => n.status === statusFilter);

    const rowFn = (n) => `
        <tr>
            <td>${escapeHtml(n.number)}</td>
            <td>${escapeHtml(n.client_name)}</td>
            <td>${formatDate(n.date)}</td>
            <td>${formatMoney(n.ht)}</td>
            <td>${formatMoney(n.tva)}</td>
            <td>${formatMoney(n.ttc)}</td>
            <td>${statusBadge(n.status)}</td>
            <td class="actions-cell">
                <button class="btn btn-sm btn-info" onclick="printInvoice(${n.id})">Imprimer</button>
                <button class="btn btn-sm btn-secondary" onclick="openDocumentTimeline('invoices', ${n.id}, '${escapeHtml(n.number)}')" aria-label="Voir la chronologie">🕒</button>
                ${n.status === "Brouillon" ? `<button class="btn btn-sm btn-success" onclick="validateInvoice(${n.id})">Valider</button>` : ""}
                ${n.status === "Validé" ? `<button class="btn btn-sm btn-warning admin-only" onclick="cancelInvoice(${n.id})">Annuler</button>` : ""}
                ${n.status !== "Validé" && n.status !== "Annulé" ? `<button class="btn btn-sm btn-danger admin-only" onclick="deleteInvoice(${n.id})">Suppr.</button>` : ""}
            </td>
        </tr>
    `;
    _rerenderTableForKey["invoices"] = renderInvoicesTable;
    list = _applySortState("invoices", list);
    renderWithPagination("invoices", list, document.getElementById("invoicesBody"), rowFn, `<tr><td colspan="8" class="empty-state">Aucune facture</td></tr>`);
}

function renderInvoiceItemRow(item, idx) {
    const options = allProducts.filter(p => p.type === "finished")
        .map(p => `<option value="${p.id}" ${item.product_id === p.id ? "selected" : ""}>${escapeHtml(p.product_code)} - ${escapeHtml(p.name)}</option>`).join("");
    return `
        <tr>
            <td><select onchange="updateInvoiceItem(${idx}, this)">${options}</select></td>
            <td>${escapeHtml(item.product_code || "-")}</td>
            <td>${escapeHtml(item.packaging || "-")}</td>
            <td>${formatMoney(item.unit_price)}</td>
            <td><input type="number" step="0.01" value="${item.quantity}" style="width:80px;" onchange="updateInvoiceQty(${idx}, this.value)"></td>
            <td>${formatMoney(item.quantity * item.unit_price)}</td>
            <td><button type="button" class="btn btn-sm btn-danger" onclick="removeInvoiceItem(${idx})">✕</button></td>
        </tr>
    `;
}
function renderInvoiceItemsTable() {
    document.getElementById("invoiceItemsBody").innerHTML = invoiceItems.map((it, idx) => renderInvoiceItemRow(it, idx)).join("");
    updateInvoiceTotals();
}
function addInvoiceItem() {
    const firstFinished = allProducts.find(p => p.type === "finished");
    if (!firstFinished) { showToast("Aucun produit fini disponible", "error"); return; }
    invoiceItems.push({
        product_id: firstFinished.id, product_code: firstFinished.product_code,
        product_name: firstFinished.name, packaging: firstFinished.packaging,
        unit_price: firstFinished.unit_price, quantity: 1
    });
    renderInvoiceItemsTable();
}
function updateInvoiceItem(idx, sel) {
    const p = allProducts.find(x => x.id === parseInt(sel.value));
    invoiceItems[idx] = { ...invoiceItems[idx], product_id: p.id, product_code: p.product_code, product_name: p.name, packaging: p.packaging, unit_price: p.unit_price };
    renderInvoiceItemsTable();
}
function updateInvoiceQty(idx, val) {
    invoiceItems[idx].quantity = parseFloat(val) || 0;
    renderInvoiceItemsTable();
}
function removeInvoiceItem(idx) {
    invoiceItems.splice(idx, 1);
    renderInvoiceItemsTable();
}
function updateInvoiceTotals() {
    const subtotalBrut = invoiceItems.reduce((s, it) => s + it.quantity * it.unit_price, 0);
    const clientId = document.getElementById("invoiceClientId").value;
    const client = allClients.find(c => String(c.id) === clientId);
    const pct = client ? client.discount : 0;
    const discountAmount = subtotalBrut * (pct / 100);
    const ht = subtotalBrut - discountAmount;
    const tva = ht * 0.20;
    const ttc = ht + tva;
    document.getElementById("invoiceSubtotalBrut").textContent = formatMoney(subtotalBrut);
    document.getElementById("invoiceDiscountPct").textContent = pct;
    document.getElementById("invoiceDiscountAmount").textContent = formatMoney(discountAmount);
    document.getElementById("invoiceHT").textContent = formatMoney(ht);
    document.getElementById("invoiceTVA").textContent = formatMoney(tva);
    document.getElementById("invoiceTTC").textContent = formatMoney(ttc);
}

function openInvoiceModal(id) {
    document.getElementById("formInvoice").reset();
    document.getElementById("invoiceId").value = "";
    document.getElementById("invoiceDeliveryNoteId").value = "";
    invoiceItems = [];
    fillClientSelect(document.getElementById("invoiceClientId"));
    document.getElementById("invoiceDate").value = todayISO();
    document.getElementById("invoiceOtherPaymentGroup").style.display = "none";
    document.getElementById("modalInvoiceTitle").textContent = "Nouvelle Facture";
    updatePaymentModeOptions("invoiceClientId", "invoicePaymentMode", "invoiceOtherPaymentGroup");
    renderInvoiceItemsTable();
    openModal("modalInvoice");
}

async function saveInvoice(e) {
    e.preventDefault();
    if (!invoiceItems.length) { showToast("Ajoutez au moins une ligne", "error"); return; }
    const body = {
        client_id: parseInt(document.getElementById("invoiceClientId").value),
        date: document.getElementById("invoiceDate").value,
        payment_mode: document.getElementById("invoicePaymentMode").value,
        payment_mode_other: document.getElementById("invoiceOtherPayment").value,
        delivery_note_id: document.getElementById("invoiceDeliveryNoteId").value || null,
        items: invoiceItems,
    };
    const data = await apiPost("/api/invoices", body);
    if (data && data.success) {
        showToast("Facture enregistrée");
        closeModal("modalInvoice");
        await loadInvoices();
    } else {
        showToast((data && data.error) || "Erreur", "error");
    }
}

async function validateInvoice(id) {
    if (!confirm("Valider cette facture ?")) return;
    const data = await apiPut(`/api/invoices/${id}`, { status: "Validé" });
    if (data && data.success) { showToast("Facture validée"); await loadInvoices(); }
    else showToast((data && data.error) || "Erreur", "error");
}

async function deleteInvoice(id) {
    if (!confirm("Supprimer cette facture ?")) return;
    const data = await apiDelete(`/api/invoices/${id}`);
    if (data && data.success) { showToast("Supprimée"); await loadInvoices(); }
    else showToast((data && data.error) || "Erreur", "error");
}

function cancelInvoice(id) {
    const invoice = allInvoices.find(n => n.id === id);
    if (!invoice) return;
    const modal = document.createElement("div");
    modal.className = "modal active";
    modal.innerHTML = `
        <div class="modal-content" style="max-width:420px;">
            <div class="modal-header"><h3>Annuler la facture ${escapeHtml(invoice.number)}</h3><button class="modal-close" aria-label="Fermer" onclick="this.closest('.modal').remove()">&times;</button></div>
            <form id="formCancelInvoice">
                <p style="background:#fff3cd;padding:10px;border-radius:6px;font-size:13px;">
                    Cette annulation retirera <strong>${formatMoney(invoice.ttc)} DH TTC</strong> des factures actives de ce client.
                    Elle ne modifie pas le stock (déjà géré par le BL associé).
                </p>
                <div class="form-group">
                    <label>Motif de l'annulation (obligatoire)</label>
                    <textarea id="cancelInvoiceReason" rows="3" required></textarea>
                </div>
                <p id="cancelInvoiceError" style="color:#dc3545;font-size:12px;display:none;"></p>
                <div class="modal-footer">
                    <button type="button" class="btn btn-secondary" onclick="this.closest('.modal').remove()">Fermer</button>
                    <button type="submit" class="btn btn-danger">Confirmer l'annulation</button>
                </div>
            </form>
        </div>`;
    document.body.appendChild(modal);
    document.getElementById("formCancelInvoice").addEventListener("submit", async (e) => {
        e.preventDefault();
        const reason = document.getElementById("cancelInvoiceReason").value.trim();
        const errEl = document.getElementById("cancelInvoiceError");
        if (!reason) { errEl.textContent = "Le motif est obligatoire."; errEl.style.display = "block"; return; }
        const data = await apiPost(`/api/invoices/${id}/cancel`, { reason });
        if (data && data.success) {
            modal.remove();
            showToast("Facture annulée");
            loadInvoices();
        } else {
            errEl.textContent = (data && data.error) || "Erreur";
            errEl.style.display = "block";
        }
    });
}

// ─────────────────────────────────────────────
// Bons de Retour
// ─────────────────────────────────────────────
const RETURN_CONDITIONS = ["Normal", "Défaut de fabrication", "Rouillé", "Cassé", "Périmé", "Autre"];

async function loadReturnNotes() {
    const data = await apiGet("/api/return_notes");
    if (data && data.success) allReturnNotes = data.return_notes;
    fillClientFilter(document.getElementById("returnFilterClient"));
    renderReturnNotesTable();
}

function renderReturnNotesTable() {
    const search = (document.getElementById("returnSearch").value || "").toLowerCase();
    const clientFilter = document.getElementById("returnFilterClient").value;
    let list = allReturnNotes.slice();
    if (search) list = list.filter(n => n.number.toLowerCase().includes(search) || n.client_name.toLowerCase().includes(search));
    if (clientFilter) list = list.filter(n => String(n.client_id) === clientFilter);

    document.getElementById("returnNotesBody").innerHTML = list.map(n => `
        <tr>
            <td>${escapeHtml(n.number)}</td>
            <td>${escapeHtml(n.client_name)}</td>
            <td>${formatDate(n.date)}</td>
            <td>${statusBadge(n.status)}</td>
            <td class="actions-cell">
                <button class="btn btn-sm btn-info" onclick="printReturnNote(${n.id})">Imprimer</button>
                ${n.status === "Brouillon" ? `<button class="btn btn-sm btn-success" onclick="validateReturn(${n.id})">Valider</button>` : ""}
                <button class="btn btn-sm btn-danger admin-only" onclick="deleteReturnNote(${n.id})">Suppr.</button>
            </td>
        </tr>
    `).join("") || `<tr><td colspan="5" class="empty-state">Aucun bon de retour</td></tr>`;
}

function renderReturnItemRow(item, idx) {
    const options = allProducts.filter(p => p.type === "finished")
        .map(p => `<option value="${p.id}" ${item.product_id === p.id ? "selected" : ""}>${escapeHtml(p.product_code)} - ${escapeHtml(p.name)}</option>`).join("");
    const condOptions = RETURN_CONDITIONS.map(c => `<option value="${c}" ${item.condition === c ? "selected" : ""}>${c}</option>`).join("");
    return `
        <tr>
            <td><select onchange="updateReturnItem(${idx}, this)">${options}</select></td>
            <td>${escapeHtml(item.product_code || "-")}</td>
            <td>${escapeHtml(item.packaging || "-")}</td>
            <td><input type="number" step="0.01" value="${item.quantity}" style="width:70px;" onchange="updateReturnQty(${idx}, this.value)"></td>
            <td><select onchange="updateReturnCondition(${idx}, this.value)">${condOptions}</select></td>
            <td><input type="text" value="${escapeHtml(item.observation || "")}" onchange="updateReturnObs(${idx}, this.value)"></td>
            <td><button type="button" class="btn btn-sm btn-danger" onclick="removeReturnItem(${idx})">✕</button></td>
        </tr>
    `;
}
function renderReturnItemsTable() {
    document.getElementById("returnItemsBody").innerHTML = returnItemsData.map((it, idx) => renderReturnItemRow(it, idx)).join("");
}
function addReturnItem() {
    const firstFinished = allProducts.find(p => p.type === "finished");
    if (!firstFinished) { showToast("Aucun produit fini disponible", "error"); return; }
    returnItemsData.push({
        product_id: firstFinished.id, product_code: firstFinished.product_code,
        product_name: firstFinished.name, packaging: firstFinished.packaging,
        quantity: 1, condition: "Normal", observation: ""
    });
    renderReturnItemsTable();
}
function updateReturnItem(idx, sel) {
    const p = allProducts.find(x => x.id === parseInt(sel.value));
    returnItemsData[idx] = { ...returnItemsData[idx], product_id: p.id, product_code: p.product_code, product_name: p.name, packaging: p.packaging };
    renderReturnItemsTable();
}
function updateReturnQty(idx, val) { returnItemsData[idx].quantity = parseFloat(val) || 0; }
function updateReturnCondition(idx, val) { returnItemsData[idx].condition = val; }
function updateReturnObs(idx, val) { returnItemsData[idx].observation = val; }
function removeReturnItem(idx) { returnItemsData.splice(idx, 1); renderReturnItemsTable(); }

function openReturnModal() {
    document.getElementById("formReturnNote").reset();
    document.getElementById("returnNoteId").value = "";
    returnItemsData = [];
    fillClientSelect(document.getElementById("returnClientId"));
    document.getElementById("returnDate").value = todayISO();
    renderReturnItemsTable();
    openModal("modalReturnNote");
}

async function saveReturnNote(e) {
    e.preventDefault();
    if (!returnItemsData.length) { showToast("Ajoutez au moins une ligne", "error"); return; }
    const body = {
        client_id: parseInt(document.getElementById("returnClientId").value),
        date: document.getElementById("returnDate").value,
        items: returnItemsData,
    };
    const data = await apiPost("/api/return_notes", body);
    if (data && data.success) {
        showToast("Bon de retour enregistré, stock mis à jour pour les articles Normal");
        closeModal("modalReturnNote");
        await loadReturnNotes();
        await loadProducts();
    } else {
        showToast((data && data.error) || "Erreur", "error");
    }
}

async function validateReturn(id) {
    const data = await apiPut(`/api/return_notes/${id}`, { status: "Validé" });
    if (data && data.success) { showToast("Retour validé"); await loadReturnNotes(); }
    else showToast((data && data.error) || "Erreur", "error");
}

async function deleteReturnNote(id) {
    if (!confirm("Supprimer ce bon de retour ?")) return;
    const data = await apiDelete(`/api/return_notes/${id}`);
    if (data && data.success) { showToast("Supprimé"); await loadReturnNotes(); }
    else showToast((data && data.error) || "Erreur", "error");
}

// ─────────────────────────────────────────────
// Bons de Charge (Production)
// ─────────────────────────────────────────────
async function loadProductionOrders() {
    const data = await apiGet("/api/production_orders");
    if (data && data.success) allProductionOrders = data.production_orders;
    renderProductionOrdersTable();
}

// Lignes d'un Bon de Charge (ordre ancien sans ligne → une ligne reconstituée depuis ses colonnes historiques).
function poLinesOf(o) {
    return (o.lines && o.lines.length) ? o.lines
        : [{ product_id: o.product_id, product_code: o.product_code, product_name: o.product_name, recipe_id: o.recipe_id,
             lot_count: o.lot_count || 1, units_per_lot: o.units_per_lot || 1, quantity: o.quantity }];
}
function poStack(lines, fn) {
    return lines.length > 1
        ? lines.map(l => `<div style="padding:2px 0;">${fn(l)}</div>`).join("")
        : fn(lines[0]);
}

function renderProductionOrdersTable() {
    const search = (document.getElementById("poSearch").value || "").toLowerCase();
    const statusFilter = document.getElementById("poFilterStatus").value;
    let list = allProductionOrders.slice();
    if (search) list = list.filter(o => o.number.toLowerCase().includes(search)
        || poLinesOf(o).some(l => (l.product_name || "").toLowerCase().includes(search) || (l.product_code || "").toLowerCase().includes(search)));
    if (statusFilter) list = list.filter(o => o.status === statusFilter);

    document.getElementById("productionOrdersBody").innerHTML = list.map(o => {
        const lines = poLinesOf(o);
        return `
        <tr>
            <td>${escapeHtml(o.number)}</td>
            <td>${formatDate(o.date)}</td>
            <td>${escapeHtml(o.responsible || "-")}</td>
            <td>${poStack(lines, l => escapeHtml(l.product_name))}</td>
            <td>${poStack(lines, l => escapeHtml(l.product_code))}</td>
            <td>${poStack(lines, l => formatMoney(l.quantity))}</td>
            <td>${statusBadge(o.status)}</td>
            <td class="actions-cell">
                <button class="btn btn-sm btn-info" onclick="printProductionOrder(${o.id})">Imprimer</button>
                <button class="btn btn-sm btn-secondary" onclick="openProductionModal(${o.id})">Modifier</button>
                ${o.status === "Terminé" ? `<button class="btn btn-sm btn-warning admin-only" onclick="cancelProductionOrder(${o.id})">Annuler</button>` : ""}
                ${(o.status === "Brouillon" || o.status === "En cours") ? `<button class="btn btn-sm btn-danger admin-only" onclick="deleteProductionOrder(${o.id})">Suppr.</button>` : ""}
            </td>
        </tr>`;
    }).join("") || `<tr><td colspan="8" class="empty-state">Aucun ordre de production</td></tr>`;
}

function cancelProductionOrder(id) {
    const order = allProductionOrders.find(o => o.id === id);
    if (!order) return;
    const modal = document.createElement("div");
    modal.className = "modal active";
    modal.innerHTML = `
        <div class="modal-content" style="max-width:420px;">
            <div class="modal-header"><h3>Annuler la production ${escapeHtml(order.number)}</h3><button class="modal-close" aria-label="Fermer" onclick="this.closest('.modal').remove()">&times;</button></div>
            <form id="formCancelProduction">
                <p style="background:#fff3cd;padding:10px;border-radius:6px;font-size:13px;">
                    Cette annulation retirera <strong>${poLinesOf(order).map(l => `${formatMoney(l.quantity)} ${escapeHtml(l.product_name)}`).join(", ")}</strong> du stock fini
                    et restaurera les matières premières consommées pour ce lot.
                </p>
                <div class="form-group">
                    <label>Motif de l'annulation (obligatoire)</label>
                    <textarea id="cancelProductionReason" rows="3" required></textarea>
                </div>
                <p id="cancelProductionError" style="color:#dc3545;font-size:12px;display:none;"></p>
                <div class="modal-footer">
                    <button type="button" class="btn btn-secondary" onclick="this.closest('.modal').remove()">Fermer</button>
                    <button type="submit" class="btn btn-danger">Confirmer l'annulation</button>
                </div>
            </form>
        </div>`;
    document.body.appendChild(modal);
    document.getElementById("formCancelProduction").addEventListener("submit", async (e) => {
        e.preventDefault();
        const reason = document.getElementById("cancelProductionReason").value.trim();
        const errEl = document.getElementById("cancelProductionError");
        if (!reason) { errEl.textContent = "Le motif est obligatoire."; errEl.style.display = "block"; return; }
        const data = await apiPost(`/api/production_orders/${id}/cancel`, { reason });
        if (data && data.success) {
            modal.remove();
            showToast("Production annulée, Stock restitué");
            loadProductionOrders();
            loadProducts();
            loadProductionHistory();
        } else {
            errEl.textContent = (data && data.error) || "Erreur";
            errEl.style.display = "block";
        }
    });
}

// Responsable de l'ordre de production : liste alimentée par le référentiel Clients (/api/clients), rechargée à chaque ouverture.
function renderResponsibleOptions(current, state) {
    const sel = document.getElementById("poResponsible");
    if (!sel) return;
    const names = (allClients || []).map(c => c.name).filter(Boolean);
    const placeholder = state === "error" ? "— Clients indisponibles (erreur de chargement) —"
        : (names.length ? "— Choisir un client —" : "— Aucun client enregistré —");
    let html = `<option value="">${escapeHtml(placeholder)}</option>`;
    if (current && !names.includes(current)) html += `<option value="${escapeHtml(current)}">${escapeHtml(current)} (valeur existante)</option>`;
    html += names.map(n => `<option value="${escapeHtml(n)}">${escapeHtml(n)}</option>`).join("");
    sel.innerHTML = html;
    sel.value = current || "";
}
async function refreshResponsibleClients(current) {
    try {
        const data = await apiGet("/api/clients");
        if (data && data.success) { allClients = data.clients; renderResponsibleOptions(document.getElementById("poResponsible").value || current, "ok"); }
        else renderResponsibleOptions(document.getElementById("poResponsible").value || current, "error");
    } catch (e) {
        renderResponsibleOptions(document.getElementById("poResponsible").value || current, "error");
    }
}

// ── Bon de Charge : lignes de produits (un seul document, plusieurs produits) ──
let poLinesData = [];
let poLinesLocked = false;

function poRecipeFor(productId) {
    return allRecipes.find(r => r.product_id === productId) || null;
}
function poNewLine(product) {
    const recipe = poRecipeFor(product.id);
    return { product_id: product.id, product_name: product.name, recipe_id: recipe ? recipe.id : null,
             lot_count: 1, units_per_lot: recipe ? (parseFloat(recipe.units_per_lot) || 1) : 1 };
}
function renderPoLines() {
    const finished = allProducts.filter(p => p.type === "finished");
    const only = poLinesData.length <= 1;
    document.getElementById("poLinesBody").innerHTML = poLinesData.map((l, i) => {
        let options = finished.map(p => `<option value="${p.id}" ${l.product_id === p.id ? "selected" : ""}>${escapeHtml(p.product_code)} - ${escapeHtml(p.name)}${p.packaging ? " (" + escapeHtml(p.packaging) + ")" : ""}</option>`).join("");
        if (l.product_id && !finished.some(p => p.id === l.product_id)) {
            options = `<option value="${l.product_id}" selected>${escapeHtml(l.product_name || "Produit")}</option>` + options;
        }
        const dis = poLinesLocked ? "disabled" : "";
        return `
        <tr>
            <td><select ${dis} required onchange="updatePoLine(${i}, 'product_id', this.value)">${options}</select></td>
            <td><input type="number" step="1" min="1" value="${l.lot_count}" ${dis} required style="width:90px;" oninput="updatePoLine(${i}, 'lot_count', this.value)"></td>
            <td><input type="number" step="1" min="1" value="${l.units_per_lot}" ${dis} required style="width:90px;" oninput="updatePoLine(${i}, 'units_per_lot', this.value)"></td>
            <td><input type="number" id="poLineQty${i}" value="${(parseFloat(l.lot_count) || 0) * (parseFloat(l.units_per_lot) || 0) || ""}" readonly style="width:110px;"></td>
            <td>${poLinesLocked ? "" : `<button type="button" class="btn btn-sm btn-danger" ${only ? "disabled title=\"Un Bon de Charge doit contenir au moins un produit\"" : ""} aria-label="Supprimer cette ligne" onclick="removePoLine(${i})">✕</button>`}</td>
        </tr>`;
    }).join("");
    const addBtn = document.getElementById("btnAddPoLine");
    if (addBtn) addBtn.style.display = poLinesLocked ? "none" : "";
    const note = document.getElementById("poLinesLockedNote");
    if (note) note.style.display = poLinesLocked ? "block" : "none";
    updateProductionLotPreview();
}
function addPoLine() {
    const finished = allProducts.filter(p => p.type === "finished");
    const used = new Set(poLinesData.map(l => l.product_id));
    const next = finished.find(p => !used.has(p.id));
    if (!next) { showToast(finished.length ? "Tous les produits finis sont déjà dans ce Bon de Charge" : "Aucun produit fini disponible", "error"); return; }
    poLinesData.push(poNewLine(next));
    renderPoLines();
}
function removePoLine(i) {
    if (poLinesData.length <= 1) return;
    poLinesData.splice(i, 1);
    renderPoLines();
}
function updatePoLine(i, field, value) {
    const l = poLinesData[i];
    if (!l) return;
    if (field === "product_id") {
        const p = allProducts.find(x => x.id === parseInt(value));
        if (!p) return;
        Object.assign(l, poNewLine(p), { lot_count: l.lot_count });
        renderPoLines();
        return;
    }
    l[field] = parseFloat(value) || 0;
    const q = document.getElementById("poLineQty" + i);
    if (q) q.value = (l.lot_count * l.units_per_lot) > 0 ? l.lot_count * l.units_per_lot : "";
    updateProductionLotPreview();
}

function openProductionModal(id) {
    document.getElementById("formProductionOrder").reset();
    document.getElementById("poId").value = "";
    document.getElementById("poDate").value = todayISO();
    poLinesLocked = false;
    if (id) {
        const o = allProductionOrders.find(x => x.id === id);
        document.getElementById("modalPOTitle").textContent = "Modifier l'Ordre de Production";
        document.getElementById("poId").value = o.id;
        document.getElementById("poDate").value = o.date;
        renderResponsibleOptions(o.responsible || "", "ok");
        poLinesData = poLinesOf(o).map(l => ({
            product_id: l.product_id, product_name: l.product_name, recipe_id: l.recipe_id || null,
            lot_count: l.lot_count || 1, units_per_lot: l.units_per_lot || 1,
        }));
        // Production terminée / annulée : le stock a déjà bougé → lignes en lecture seule.
        poLinesLocked = (o.status === "Terminé" || o.status === "Annulé");
    } else {
        document.getElementById("modalPOTitle").textContent = "Nouvel Ordre de Production";
        const first = allProducts.find(p => p.type === "finished");
        poLinesData = first ? [poNewLine(first)] : [];
    }
    renderPoLines();
    if (!id) renderResponsibleOptions("", "ok");
    openModal("modalProductionOrder");
    refreshResponsibleClients(id ? (allProductionOrders.find(x => x.id === id) || {}).responsible || "" : "");
}

function updateProductionLotPreview() {
    const preview = document.getElementById("poProductionPreview");
    if (!preview) return;
    const rows = poLinesData.filter(l => (parseFloat(l.lot_count) || 0) > 0 && (parseFloat(l.units_per_lot) || 0) > 0).map(l => {
        const p = allProducts.find(x => x.id === l.product_id);
        const name = escapeHtml(p ? p.name : (l.product_name || "Produit"));
        const qty = l.lot_count * l.units_per_lot;
        return `${name} : ${l.lot_count} lot(s) × ${l.units_per_lot} unités = <b>${qty}</b> unités produites`;
    });
    preview.innerHTML = rows.length ? rows.join("<br>") : "Sélectionnez un produit et un nombre de lots";
}

async function saveProductionOrder(e) {
    e.preventDefault();
    const id = document.getElementById("poId").value;
    if (!poLinesData.length) { showToast("Ajoutez au moins un produit au Bon de Charge", "error"); return; }
    const seen = new Set();
    for (let i = 0; i < poLinesData.length; i++) {
        const l = poLinesData[i];
        if (!l.product_id) { showToast(`Ligne ${i + 1} : veuillez sélectionner un produit`, "error"); return; }
        if (!((parseFloat(l.lot_count) || 0) > 0) || !((parseFloat(l.units_per_lot) || 0) > 0)) { showToast(`Ligne ${i + 1} : quantité invalide`, "error"); return; }
        if (seen.has(l.product_id)) { showToast(`Ligne ${i + 1} : ce produit est déjà dans le Bon de Charge — regroupez les quantités sur une seule ligne`, "error"); return; }
        seen.add(l.product_id);
    }
    const body = {
        date: document.getElementById("poDate").value,
        responsible: document.getElementById("poResponsible").value,
        lines: poLinesData.map(l => ({
            product_id: l.product_id, recipe_id: l.recipe_id || null,
            lot_count: parseFloat(l.lot_count) || 1, units_per_lot: parseFloat(l.units_per_lot) || 1,
            quantity: (parseFloat(l.lot_count) || 1) * (parseFloat(l.units_per_lot) || 1),
        })),
    };
    if (id) {
        const existing = allProductionOrders.find(o => o.id === parseInt(id));
        if (existing) body.status = existing.status;
    } else {
        body.status = "Brouillon";
    }
    const data = id ? await apiPut(`/api/production_orders/${id}`, body) : await apiPost("/api/production_orders", body);
    if (data && data.success) {
        showToast(`Ordre enregistré${data.lot_number ? ` — ${data.lot_number}` : ""}`);
        closeModal("modalProductionOrder");
        await loadProductionOrders();
        await loadProducts();
    } else showToast((data && data.error) || "Erreur", "error");
}

async function deleteProductionOrder(id) {
    if (!confirm("Supprimer cet ordre de production ?")) return;
    const data = await apiDelete(`/api/production_orders/${id}`);
    if (data && data.success) { showToast("Supprimé"); await loadProductionOrders(); }
    else showToast((data && data.error) || "Erreur", "error");
}

// ─────────────────────────────────────────────
// Bons de Commande (Achats)
// ─────────────────────────────────────────────
async function loadSuppliers() {
    const data = await apiGet("/api/suppliers");
    if (data && data.success) allSuppliers = data.suppliers;
}
function fillSupplierSelect(sel) {
    sel.innerHTML = `<option value="">-- Choisir --</option>` +
        allSuppliers.map(s => `<option value="${s.id}">${escapeHtml(s.name)}</option>`).join("");
}
function fillSupplierFilter(sel) {
    sel.innerHTML = `<option value="">Tous fournisseurs</option>` +
        allSuppliers.map(s => `<option value="${s.id}">${escapeHtml(s.name)}</option>`).join("");
}

async function loadPurchaseOrders() {
    const data = await apiGet("/api/purchase_orders");
    if (data && data.success) allPurchaseOrders = data.purchase_orders;
    fillSupplierFilter(document.getElementById("poPurchaseFilterSupplier"));
    renderPurchaseOrdersTable();
}

function renderPurchaseOrdersTable() {
    const search = (document.getElementById("poPurchaseSearch").value || "").toLowerCase();
    const supplierFilter = document.getElementById("poPurchaseFilterSupplier").value;
    let list = allPurchaseOrders.slice();
    if (search) list = list.filter(o => o.number.toLowerCase().includes(search) || o.supplier_name.toLowerCase().includes(search));
    if (supplierFilter) list = list.filter(o => String(o.supplier_id) === supplierFilter);

    document.getElementById("purchaseOrdersBody").innerHTML = list.map(o => `
        <tr>
            <td>${escapeHtml(o.number)}</td>
            <td>${escapeHtml(o.supplier_name)}</td>
            <td>${formatDate(o.date)}</td>
            <td>${formatMoney(o.total)}</td>
            <td>${statusBadge(o.status)}</td>
            <td class="actions-cell">
                <button class="btn btn-sm btn-info" onclick="printPurchaseOrder(${o.id})">Imprimer</button>
                ${o.status === "Brouillon" ? `<button class="btn btn-sm btn-success" onclick="validatePurchaseOrder(${o.id})">Valider (reçu)</button>` : ""}
                ${o.status === "Validé" ? `<button class="btn btn-sm btn-warning admin-only" onclick="cancelPurchaseOrder(${o.id})">Annuler</button>` : ""}
                ${o.status === "Validé" ? "" : `<button class="btn btn-sm btn-danger admin-only" onclick="deletePurchaseOrder(${o.id})">Suppr.</button>`}
            </td>
        </tr>
    `).join("") || `<tr><td colspan="6" class="empty-state">Aucune commande</td></tr>`;
}

function renderPurchaseItemRow(item, idx) {
    const options = allProducts.filter(p => p.type === "raw")
        .map(p => `<option value="${p.id}" ${item.product_id === p.id ? "selected" : ""}>${escapeHtml(p.product_code)} - ${escapeHtml(p.name)}</option>`).join("");
    return `
        <tr>
            <td><select onchange="updatePurchaseItem(${idx}, this)">${options}<option value="__new__">+ Nouvelle matière première...</option></select></td>
            <td><input type="number" step="0.01" value="${item.quantity}" style="width:80px;" onchange="updatePurchaseQty(${idx}, this.value)"></td>
            <td><input type="number" step="0.01" value="${item.unit_price}" style="width:80px;" onchange="updatePurchasePrice(${idx}, this.value)"></td>
            <td>${formatMoney(item.quantity * item.unit_price)}</td>
            <td><button type="button" class="btn btn-sm btn-danger" onclick="removePurchaseItem(${idx})">✕</button></td>
        </tr>
    `;
}
function renderPurchaseItemsTable() {
    document.getElementById("purchaseItemsBody").innerHTML = purchaseItemsData.map((it, idx) => renderPurchaseItemRow(it, idx)).join("");
    const total = purchaseItemsData.reduce((s, it) => s + it.quantity * it.unit_price, 0);
    document.getElementById("purchaseTotal").textContent = formatMoney(total);
}
function addPurchaseItem() {
    const firstRaw = allProducts.find(p => p.type === "raw");
    if (!firstRaw) { showToast("Aucune matière première disponible", "error"); return; }
    purchaseItemsData.push({
        product_id: firstRaw.id, product_code: firstRaw.product_code, product_name: firstRaw.name,
        packaging: firstRaw.packaging || "", quantity: 1, unit_price: firstRaw.unit_price || 0
    });
    renderPurchaseItemsTable();
}
let pendingPurchaseItemIdx = null;
function updatePurchaseItem(idx, sel) {
    if (sel.value === "__new__") {
        // La matière première n'existe pas encore : on la crée directement depuis le Bon de Commande,
        // sans bloquer la saisie de l'achat en cours.
        pendingPurchaseItemIdx = idx;
        openRawModal();
        renderPurchaseItemsTable(); // remet le select sur la matière actuellement sélectionnée
        return;
    }
    const p = allProducts.find(x => x.id === parseInt(sel.value));
    purchaseItemsData[idx] = { ...purchaseItemsData[idx], product_id: p.id, product_code: p.product_code, product_name: p.name };
    renderPurchaseItemsTable();
}
function updatePurchaseQty(idx, val) { purchaseItemsData[idx].quantity = parseFloat(val) || 0; renderPurchaseItemsTable(); }
function updatePurchasePrice(idx, val) { purchaseItemsData[idx].unit_price = parseFloat(val) || 0; renderPurchaseItemsTable(); }
function removePurchaseItem(idx) { purchaseItemsData.splice(idx, 1); renderPurchaseItemsTable(); }

function openPurchaseModal() {
    document.getElementById("formPurchaseOrder").reset();
    document.getElementById("purchaseOrderId").value = "";
    purchaseItemsData = [];
    fillSupplierSelect(document.getElementById("purchaseSupplierId"));
    document.getElementById("purchaseDate").value = todayISO();
    renderPurchaseItemsTable();
    openModal("modalPurchaseOrder");
}

async function savePurchaseOrder(e) {
    e.preventDefault();
    if (!purchaseItemsData.length) { showToast("Ajoutez au moins une ligne", "error"); return; }
    const body = {
        supplier_id: parseInt(document.getElementById("purchaseSupplierId").value),
        date: document.getElementById("purchaseDate").value,
        items: purchaseItemsData,
    };
    const data = await apiPost("/api/purchase_orders", body);
    if (data && data.success) {
        showToast("Commande enregistrée");
        closeModal("modalPurchaseOrder");
        await loadPurchaseOrders();
    } else {
        showToast((data && data.error) || "Erreur", "error");
    }
}

async function validatePurchaseOrder(id) {
    if (!confirm("Valider cette commande ? Le stock des matières premières sera mis à jour.")) return;
    const data = await apiPut(`/api/purchase_orders/${id}`, { status: "Validé" });
    if (data && data.success) { showToast("Commande validée, stock mis à jour"); await loadPurchaseOrders(); await loadProducts(); }
    else showToast((data && data.error) || "Erreur", "error");
}

async function cancelPurchaseOrder(id) {
    const order = allPurchaseOrders.find(o => o.id === id);
    const label = order ? `${formatMoney(order.total)} DH` : "";
    if (!confirm(`Annuler cette commande ? Le stock reçu (${label}) sera reversé si non déjà consommé. Cette action est tracée et ne peut pas être annulée à son tour.`)) return;
    const data = await apiPut(`/api/purchase_orders/${id}`, { status: "Annulé" });
    if (data && data.success) { showToast("Commande annulée, stock reversé"); await loadPurchaseOrders(); await loadProducts(); }
    else showToast((data && data.error) || "Erreur", "error");
}

async function deletePurchaseOrder(id) {
    if (!confirm("Supprimer cette commande ?")) return;
    const data = await apiDelete(`/api/purchase_orders/${id}`);
    if (data && data.success) { showToast("Supprimée"); await loadPurchaseOrders(); }
    else showToast((data && data.error) || "Erreur", "error");
}

// ─────────────────────────────────────────────
// Bons de Commande Ventes (Sales Orders)
// ─────────────────────────────────────────────
let allSalesOrders = [];

async function loadSalesOrders() {
    const data = await apiGet("/api/sales_orders");
    if (data && data.success) allSalesOrders = data.sales_orders;
    fillClientFilter(document.getElementById("salesFilterClient"));
    renderSalesOrdersTable();
    loadInterOrders();
}

function renderSalesOrdersTable() {
    const search = (document.getElementById("salesSearch").value || "").toLowerCase();
    const clientFilter = document.getElementById("salesFilterClient").value;
    const statusFilter = document.getElementById("salesFilterStatus").value;
    let list = allSalesOrders.slice();
    if (search) list = list.filter(o => o.number.toLowerCase().includes(search) || o.client_name.toLowerCase().includes(search));
    if (clientFilter) list = list.filter(o => String(o.client_id) === clientFilter);
    if (statusFilter) list = list.filter(o => o.status === statusFilter);

    document.getElementById("salesOrdersBody").innerHTML = list.map(o => `
        <tr>
            <td>${escapeHtml(o.number)}</td>
            <td>${escapeHtml(o.client_name)}</td>
            <td>${formatDate(o.date)}</td>
            <td>${formatMoney(o.total)}</td>
            <td>${statusBadge(o.status)}</td>
            <td class="actions-cell">
                <button class="btn btn-sm btn-info" onclick="printSalesOrder(${o.id})">Imprimer</button>
                ${o.status === "Brouillon" ? `<button class="btn btn-sm btn-success" onclick="validateSalesOrder(${o.id})">Valider</button>` : ""}
                <button class="btn btn-sm btn-danger admin-only" onclick="deleteSalesOrder(${o.id})">Suppr.</button>
            </td>
        </tr>
    `).join("") || `<tr><td colspan="6" class="empty-state">Aucune commande client</td></tr>`;
}

const _r2 = (x) => Math.round((Number(x) + Number.EPSILON) * 100) / 100;
function salesPriceOf(p) {
    const t = (document.getElementById("salesPriceType") || {}).value || "Prix distributeur";
    const v = t === "Prix gros" ? p.prix_gros : p.prix_distributeur;
    return v != null ? Number(v) : Number(p.unit_price || 0);
}
function renderSalesItemRow(item, idx) {
    const options = allProducts.filter(p => p.type === "finished")
        .map(p => `<option value="${p.id}" ${item.product_id === p.id ? "selected" : ""}>${escapeHtml(p.product_code)} - ${escapeHtml(p.name)}</option>`).join("");
    return `
        <tr>
            <td data-label="Produit"><select onchange="updateSalesItem(${idx}, this)">${options}</select></td>
            <td data-label="Code">${escapeHtml(item.product_code || "-")}</td>
            <td data-label="Conditionnement">${escapeHtml(item.packaging || "-")}</td>
            <td data-label="Qté"><input type="number" step="0.01" min="0" value="${item.quantity}" class="line-input" onchange="updateSalesQty(${idx}, this.value)"></td>
            <td data-label="P.U HT">${formatMoney(item.unit_price)}</td>
            <td data-label="Total HT">${formatMoney(_r2(item.quantity * item.unit_price))}</td>
            <td><button type="button" class="btn btn-sm btn-danger" aria-label="Supprimer la ligne" onclick="removeSalesItem(${idx})">✕</button></td>
        </tr>
    `;
}
function renderSalesItemsTable() {
    document.getElementById("salesItemsBody").innerHTML = salesItemsData.map((it, idx) => renderSalesItemRow(it, idx)).join("");
    let ht = 0, tva = 0;
    salesItemsData.forEach(it => { const l = _r2(it.quantity * it.unit_price); ht += l; tva += _r2(l * (it.tva_rate ?? 20) / 100); });
    document.getElementById("salesTotal").textContent = formatMoney(_r2(ht));
    document.getElementById("salesTva").textContent = formatMoney(_r2(tva));
    document.getElementById("salesTtc").textContent = formatMoney(_r2(ht + tva));
}
function _salesLineFrom(p, qty) {
    return { product_id: p.id, product_code: p.product_code, product_name: p.name, packaging: p.packaging || "",
             quantity: qty, unit_price: salesPriceOf(p), tva_rate: p.tva_rate ?? 20 };
}
function addSalesItem() {
    const firstFinished = allProducts.find(p => p.type === "finished");
    if (!firstFinished) { showToast("Aucun produit fini disponible", "error"); return; }
    salesItemsData.push(_salesLineFrom(firstFinished, 1));
    renderSalesItemsTable();
}
function updateSalesItem(idx, sel) {
    const p = allProducts.find(x => x.id === parseInt(sel.value));
    salesItemsData[idx] = _salesLineFrom(p, salesItemsData[idx].quantity);
    renderSalesItemsTable();
}
function updateSalesQty(idx, val) { salesItemsData[idx].quantity = parseFloat(val) || 0; renderSalesItemsTable(); }
function updateSalesPrice() { /* le prix vient du module Prix selon le type choisi : pas de saisie manuelle */ }
function removeSalesItem(idx) { salesItemsData.splice(idx, 1); renderSalesItemsTable(); }
function changeSalesPriceType() {
    // Le changement de type de prix met à jour toutes les lignes AVANT la validation du document
    salesItemsData = salesItemsData.map(it => { const p = allProducts.find(x => x.id === it.product_id); return p ? _salesLineFrom(p, it.quantity) : it; });
    renderSalesItemsTable();
}

function openSalesModal() {
    document.getElementById("formSalesOrder").reset();
    document.getElementById("salesOrderId").value = "";
    salesItemsData = [];
    fillClientSelect(document.getElementById("salesClientId"));
    document.getElementById("salesDate").value = todayISO();
    document.getElementById("salesPriceType").value = "Prix distributeur";
    renderSalesItemsTable();
    openModal("modalSalesOrder");
}

async function saveSalesOrder(e) {
    e.preventDefault();
    if (!salesItemsData.length) { showToast("Ajoutez au moins une ligne", "error"); return; }
    if (salesItemsData.some(it => !(it.quantity > 0))) { showToast("Chaque quantité doit être supérieure à zéro", "error"); return; }
    const body = {
        client_id: parseInt(document.getElementById("salesClientId").value),
        date: document.getElementById("salesDate").value,
        notes: document.getElementById("salesNotes").value,
        price_type: document.getElementById("salesPriceType").value,
        items: salesItemsData,
    };
    const data = await apiPost("/api/sales_orders", body);
    if (data && data.success) {
        showToast("Commande client enregistrée");
        closeModal("modalSalesOrder");
        await loadSalesOrders();
    } else {
        showToast((data && data.error) || "Erreur", "error");
    }
}

async function validateSalesOrder(id) {
    if (!confirm("Valider cette commande client ?")) return;
    const data = await apiPut(`/api/sales_orders/${id}`, { status: "Validé" });
    if (data && data.success) { showToast("Commande validée"); await loadSalesOrders(); }
    else showToast((data && data.error) || "Erreur", "error");
}

async function deleteSalesOrder(id) {
    if (!confirm("Supprimer cette commande client ?")) return;
    const data = await apiDelete(`/api/sales_orders/${id}`);
    if (data && data.success) { showToast("Supprimée"); await loadSalesOrders(); }
    else showToast((data && data.error) || "Erreur", "error");
}

async function printSalesOrder(id) {
    const o = allSalesOrders.find(x => x.id === id);
    const html = `
        ${COMPANY_HEADER}
        ${pDocBar("Commande client", o.number, "Ordre de Production")}
        <div class="print-info">
            ${pBox("Client", [["Nom", o.client_name]])}
            ${pBox("Informations", [["Date", formatDate(o.date)], ["Type de prix", o.price_type || null]])}
        </div>
        <table class="print-table">
            <thead><tr><th>Code</th><th>Article</th><th>Conditionnement</th><th class="n">Qté</th><th class="n">Prix unitaire HT</th><th class="n">Total HT</th></tr></thead>
            <tbody>
                ${o.items.map(it => `<tr><td>${escapeHtml(it.product_code)}</td><td>${escapeHtml(it.product_name)}</td><td>${escapeHtml(it.packaging || "-")}</td><td class="n">${pQty(it.quantity)}</td><td class="n">${pDH(it.unit_price)}</td><td class="n">${pDH(it.subtotal)}</td></tr>`).join("")}
            </tbody>
        </table>
        <div class="print-totals"><table>
            ${o.total_ttc != null ? `<tr><td>Total HT</td><td>${pDH(o.total_ht)}</td></tr>${pVatRows(o.items)}<tr class="total-row"><td>Total TTC</td><td>${pDH(o.total_ttc)}</td></tr>`
                                  : `<tr class="total-row"><td>Total</td><td>${pDH(o.total)}</td></tr>`}
        </table></div>
        ${pNotes(o.notes)}
        ${pSigs("Signature client", "Responsable commercial")}
    `;
    openPrintWindow(`Commande Client ${o.number}`, html);
}



// ─────────────────────────────────────────────
// Clients (CRUD + Historique)
// ─────────────────────────────────────────────
function renderClientsTable() {
    const search = (document.getElementById("clientSearch").value || "").toLowerCase();
    let list = allClients.slice();
    if (search) list = list.filter(c => c.name.toLowerCase().includes(search));
    const rowFn = (c) => {
        const seller = allSellers.find(s => s.id === c.seller_id);
        return `
        <tr>
            <td>${escapeHtml(c.name)}</td>
            <td>${escapeHtml(c.address || "-")}</td>
            <td>${escapeHtml(c.city || "-")}</td>
            <td>${escapeHtml(c.phone || "-")}</td>
            <td>${c.discount || 0}%</td>
            <td>${escapeHtml(c.ice || "-")}</td>
            <td>${seller ? escapeHtml(seller.name) : "-"}</td>
            <td class="actions-cell">
                <button class="btn btn-sm btn-secondary" onclick="openSidePanel('client', ${c.id})" title="Aperçu rapide" aria-label="Aperçu rapide">👁</button>
                <button class="btn btn-sm btn-info" onclick="openClientHistory(${c.id})">Historique</button>
                <button class="btn btn-sm btn-secondary" onclick="openClientStatement(${c.id})">Relevé</button>
                <button class="btn btn-sm btn-secondary admin-only" onclick="openClientModal(${c.id})">Modifier</button>
                <button class="btn btn-sm btn-danger admin-only" onclick="deleteClient(${c.id})">Suppr.</button>
            </td>
        </tr>
    `;
    };
    _rerenderTableForKey["clients"] = renderClientsTable;
    list = _applySortState("clients", list);
    renderWithPagination("clients", list, document.getElementById("clientsBody"), rowFn, `<tr><td colspan="8" class="empty-state">Aucun client</td></tr>`);
}

function renderClientPaymentModeCheckboxes(selectedModes) {
    const container = document.getElementById("clientPaymentModesContainer");
    container.innerHTML = PAYMENT_MODES.map(mode => `
        <label style="display:flex;align-items:center;gap:6px;font-weight:400;cursor:pointer;min-width:170px;flex:0 0 auto;">
            <input type="checkbox" class="client-payment-mode-checkbox" value="${mode}" ${selectedModes.includes(mode) ? "checked" : ""}>
            ${mode}
        </label>
    `).join("");
}

// ─────────────────────────────────────────────
// Phase 4 §9 — Panneau latéral (Client / Produit / Fournisseur / Vendeur)
// Aperçu rapide en lecture seule, sans quitter la page en cours ni perdre les
// filtres/tri/pagination actifs. Le bouton "Modifier" du panneau réutilise les
// modals d'édition déjà existants (aucune duplication de la logique de saisie).
// ─────────────────────────────────────────────
function openSidePanel(type, id) {
    const overlay = document.getElementById("sidePanelOverlay");
    const panel = document.getElementById("sidePanel");
    const title = document.getElementById("sidePanelTitle");
    const body = document.getElementById("sidePanelBody");
    const footer = document.getElementById("sidePanelFooter");
    body.innerHTML = `<p style="color:var(--muted);font-size:13px;">Chargement...</p>`;
    footer.innerHTML = "";
    overlay.classList.add("active");
    panel.classList.add("active");
    panel.setAttribute("aria-hidden", "false");

    if (type === "client") {
        const c = allClients.find(x => x.id === id);
        if (!c) { body.innerHTML = `<p class="empty-state">Client introuvable</p>`; return; }
        title.textContent = c.name;
        body.innerHTML = `
            <div class="side-panel-stats" id="spClientStats"><p style="color:var(--muted);font-size:12px;grid-column:1/-1;">Chargement du solde...</p></div>
            ${_spField("Ville", c.city)}
            ${_spField("Téléphone", c.phone)}
            ${_spField("Remise", c.discount ? c.discount + " %" : "0 %")}
            ${_spField("ICE", c.ice)}
            ${_spField("Vendeur", (allSellers.find(s => s.id === c.seller_id) || {}).name)}
        `;
        footer.innerHTML = `
            <button type="button" class="btn btn-secondary btn-sm" onclick="closeSidePanel(); openClientStatement(${c.id})">Relevé de compte</button>
            <button type="button" class="btn btn-primary btn-sm" onclick="closeSidePanel(); openClientModal(${c.id})">Modifier</button>
        `;
        apiGet(`/api/clients/${c.id}/statement`).then(data => {
            const stats = document.getElementById("spClientStats");
            if (!stats || !data || !data.success) return;
            stats.innerHTML = `
                <div class="side-panel-stat"><div class="n">${formatMoney(data.final_balance || 0)} DH</div><div class="l">Solde actuel</div></div>
                <div class="side-panel-stat"><div class="n">${(data.lines || []).length}</div><div class="l">Mouvements</div></div>
            `;
        });
    } else if (type === "supplier") {
        const s = allSuppliers.find(x => x.id === id);
        if (!s) { body.innerHTML = `<p class="empty-state">Fournisseur introuvable</p>`; return; }
        title.textContent = s.name;
        body.innerHTML = `
            ${_spField("Contact", s.contact)}
            ${_spField("Téléphone", s.phone)}
        `;
        footer.innerHTML = `
            <button type="button" class="btn btn-secondary btn-sm" onclick="closeSidePanel(); showSection('purchase_orders'); const i=document.getElementById('poPurchaseFilterSupplier'); if(i){i.value='${s.id}'; i.dispatchEvent(new Event('change'));}">Achats</button>
            <button type="button" class="btn btn-primary btn-sm" onclick="closeSidePanel(); openSupplierModal(${s.id})">Modifier</button>
        `;
    } else if (type === "seller") {
        const s = (window._sellersFull || []).find(x => x.id === id);
        if (!s) { body.innerHTML = `<p class="empty-state">Vendeur introuvable</p>`; return; }
        title.textContent = s.name;
        body.innerHTML = `
            ${_spField("Ville / Zone", s.zone)}
            ${_spField("Téléphone", s.phone)}
            ${_spField("Salaire fixe", s.fixed_salary ? formatMoney(s.fixed_salary) + " DH" : "-")}
            ${_spField("Taux commission", s.commission_rate ? s.commission_rate + " %" : "0 %")}
            ${_spField("Statut", s.active ? "Actif" : "Inactif")}
        `;
        footer.innerHTML = `<button type="button" class="btn btn-primary btn-sm" onclick="closeSidePanel(); openSellerModal(${s.id})">Modifier</button>`;
    } else if (type === "product") {
        const p = allProducts.find(x => x.id === id);
        if (!p) { body.innerHTML = `<p class="empty-state">Produit introuvable</p>`; return; }
        title.textContent = p.name;
        body.innerHTML = `
            <div class="side-panel-stats">
                <div class="side-panel-stat"><div class="n">${formatMoney(p.quantity)}</div><div class="l">Stock actuel</div></div>
                <div class="side-panel-stat"><div class="n">${formatMoney(p.unit_price)} DH</div><div class="l">Prix unitaire</div></div>
            </div>
            ${_spField("Code", p.product_code)}
            ${_spField("Conditionnement", p.packaging)}
            ${_spField("Seuil d'alerte", p.low_stock_threshold)}
            <div class="side-panel-field"><label>Statut</label><div class="val">${stockBadge(p)}</div></div>
        `;
        footer.innerHTML = `
            <button type="button" class="btn btn-secondary btn-sm" onclick="closeSidePanel(); openAdjustModal(${p.id})">Ajuster stock</button>
            <button type="button" class="btn btn-primary btn-sm" onclick="closeSidePanel(); openProductModal(${p.id})">Modifier</button>
        `;
    }
}
function _spField(label, value) {
    return `<div class="side-panel-field"><label>${escapeHtml(label)}</label><div class="val">${value ? escapeHtml(String(value)) : "—"}</div></div>`;
}
function closeSidePanel() {
    document.getElementById("sidePanelOverlay").classList.remove("active");
    const panel = document.getElementById("sidePanel");
    panel.classList.remove("active");
    panel.setAttribute("aria-hidden", "true");
}

function openClientModal(id) {
    document.getElementById("formClient").reset();
    document.getElementById("clientId").value = "";
    const isAdmin = currentRole === "admin";
    document.getElementById("clientAdminOnlyFields").style.display = isAdmin ? "block" : "none";
    let allowedModes = [];
    fillSellerSelect(document.getElementById("clientSellerId"));
    if (id) {
        const c = allClients.find(x => x.id === id);
        document.getElementById("modalClientTitle").textContent = "Modifier Client";
        document.getElementById("clientId").value = c.id;
        document.getElementById("clientName").value = c.name;
        document.getElementById("clientAddress").value = c.address || "";
        document.getElementById("clientCity").value = c.city || "";
        document.getElementById("clientPhone").value = c.phone || "";
        document.getElementById("clientDiscount").value = c.discount || 0;
        document.getElementById("clientIce").value = c.ice || "";
        document.getElementById("clientAlias").value = c.alias || "";
        document.getElementById("clientSellerId").value = c.seller_id || "";
        try { allowedModes = JSON.parse(c.allowed_payment_modes || "[]"); } catch (e) { allowedModes = []; }
    } else {
        document.getElementById("modalClientTitle").textContent = "Nouveau Client";
    }
    renderClientPaymentModeCheckboxes(allowedModes);
    openModal("modalClient");
}

async function saveClient(e) {
    e.preventDefault();
    const id = document.getElementById("clientId").value;
    const body = {
        name: document.getElementById("clientName").value.trim(),
        address: document.getElementById("clientAddress").value,
        city: document.getElementById("clientCity").value,
        phone: document.getElementById("clientPhone").value,
        discount: parseFloat(document.getElementById("clientDiscount").value) || 0,
        ice: document.getElementById("clientIce").value,
        seller_id: document.getElementById("clientSellerId").value ? parseInt(document.getElementById("clientSellerId").value) : null,
    };
    if (currentRole === "admin") {
        body.alias = document.getElementById("clientAlias").value.trim();
        body.allowed_payment_modes = Array.from(document.querySelectorAll(".client-payment-mode-checkbox:checked")).map(cb => cb.value);
    }
    const data = id ? await apiPut(`/api/clients/${id}`, body) : await apiPost("/api/clients", body);
    if (data && data.success) {
        showToast("Client enregistré");
        closeModal("modalClient");
        await loadClients();
        renderClientsTable();
    } else {
        showToast((data && data.error) || "Erreur", "error");
    }
}

async function deleteClient(id) {
    if (!confirm("Supprimer ce client ?")) return;
    const data = await apiDelete(`/api/clients/${id}`);
    if (data && data.success) { showToast("Client supprimé"); await loadClients(); renderClientsTable(); }
    else showToast((data && data.error) || "Erreur", "error");
}

async function openClientHistory(id) {
    const data = await apiGet(`/api/clients/${id}/history`);
    if (!data || !data.success) { showToast("Erreur", "error"); return; }
    document.getElementById("historyDeliveriesBody").innerHTML = data.deliveries.map(d => `
        <tr><td>${escapeHtml(d.number)}</td><td>${formatDate(d.date)}</td><td>${formatMoney(d.total)} DH</td><td>${statusBadge(d.status)}</td></tr>
    `).join("") || `<tr><td colspan="4" class="empty-state">Aucun</td></tr>`;
    document.getElementById("historyInvoicesBody").innerHTML = data.invoices.map(d => `
        <tr><td>${escapeHtml(d.number)}</td><td>${formatDate(d.date)}</td><td>${formatMoney(d.ttc)} DH</td><td>${statusBadge(d.status)}</td></tr>
    `).join("") || `<tr><td colspan="4" class="empty-state">Aucune</td></tr>`;
    document.getElementById("historyReturnsBody").innerHTML = data.returns.map(d => `
        <tr><td>${escapeHtml(d.number)}</td><td>${formatDate(d.date)}</td><td>${statusBadge(d.status)}</td></tr>
    `).join("") || `<tr><td colspan="3" class="empty-state">Aucun</td></tr>`;
    openModal("modalClientHistory");
}

let _currentStatementClientId = null;
async function openClientStatement(id, dateStart, dateEnd) {
    _currentStatementClientId = id;
    let url = `/api/clients/${id}/statement`;
    const params = [];
    if (dateStart) params.push(`date_start=${encodeURIComponent(dateStart)}`);
    if (dateEnd) params.push(`date_end=${encodeURIComponent(dateEnd)}`);
    if (params.length) url += "?" + params.join("&");

    const data = await apiGet(url);
    if (!data || !data.success) { showToast((data && data.error) || "Erreur", "error"); return; }

    document.getElementById("statementClientName").textContent = data.client.name;
    document.getElementById("statementBody").innerHTML = data.lines.map(l => `
        <tr>
            <td>${formatDate(l.date)}</td>
            <td>${escapeHtml(l.type)}</td>
            <td>${escapeHtml(l.label)}</td>
            <td>${l.debit > 0 ? formatMoney(l.debit) + " DH" : "-"}</td>
            <td>${l.credit > 0 ? formatMoney(l.credit) + " DH" : "-"}</td>
            <td><strong>${formatMoney(l.balance)} DH</strong></td>
        </tr>
    `).join("") || `<tr><td colspan="6" class="empty-state">Aucun mouvement</td></tr>`;
    document.getElementById("statementFinalBalance").textContent = formatMoney(data.final_balance) + " DH";
    openModal("modalClientStatement");
}

async function openDocumentTimeline(entityRoute, id, label) {
    const data = await apiGet(`/api/${entityRoute}/${id}/timeline`);
    if (!data || !data.success) { showToast((data && data.error) || "Erreur", "error"); return; }
    const html = data.events.map(e => `
        <div style="display:flex;gap:10px;padding:8px 0;border-bottom:1px solid var(--line,#eee);">
            <div style="min-width:140px;font-size:12px;color:#666;">${escapeHtml((e.date || "").slice(0, 16).replace("T", " "))}</div>
            <div>
                <strong>${escapeHtml(e.label)}</strong>
                ${e.user ? ` — <span style="color:#666;">${escapeHtml(e.user)}</span>` : ""}
                ${e.details ? `<div style="font-size:12px;color:#888;">${escapeHtml(e.details)}</div>` : ""}
            </div>
        </div>
    `).join("") || `<p class="empty-state">Aucun événement</p>`;
    const modal = document.createElement("div");
    modal.className = "modal active";
    modal.innerHTML = `<div class="modal-content" style="max-width:520px;"><div class="modal-header"><h3>Chronologie — ${escapeHtml(label)}</h3><button class="modal-close" aria-label="Fermer" onclick="this.closest('.modal').remove()">&times;</button></div><div style="padding:16px;max-height:60vh;overflow-y:auto;">${html}</div></div>`;
    modal.addEventListener("click", e => { if (e.target === modal) modal.remove(); });
    document.body.appendChild(modal);
}

function printClientStatement() {
    const rows = document.getElementById("statementBody").innerHTML;
    const clientName = document.getElementById("statementClientName").textContent;
    const finalBalance = document.getElementById("statementFinalBalance").textContent;
    const html = `
        ${COMPANY_HEADER}
        ${pDocBar("Relevé de compte", "")}
        <div class="print-info">${pBox("Client", [["Nom", clientName]])}</div>
        <table class="print-table">
            <thead><tr><th>Date</th><th>Type</th><th>Référence</th><th>Débit</th><th>Crédit</th><th>Solde</th></tr></thead>
            <tbody>${rows}</tbody>
        </table>
        <div class="print-totals">
            <table><tr class="total-row"><td>Solde final</td><td>${escapeHtml(finalBalance)}</td></tr></table>
        </div>
    `;
    openPrintWindow(`Relevé de compte — ${clientName}`, html);
}

// ─────────────────────────────────────────────
// Fournisseurs
// ─────────────────────────────────────────────
function renderSuppliersTable() {
    const search = (document.getElementById("supplierSearch").value || "").toLowerCase();
    let list = allSuppliers.slice();
    if (search) list = list.filter(s => s.name.toLowerCase().includes(search));
    document.getElementById("suppliersBody").innerHTML = list.map(s => `
        <tr>
            <td>${escapeHtml(s.name)}</td>
            <td>${escapeHtml(s.contact || "-")}</td>
            <td>${escapeHtml(s.phone || "-")}</td>
            <td class="actions-cell">
                <button class="btn btn-sm btn-secondary" onclick="openSidePanel('supplier', ${s.id})" title="Aperçu rapide" aria-label="Aperçu rapide">👁</button>
                <button class="btn btn-sm btn-secondary admin-only" onclick="openSupplierModal(${s.id})">Modifier</button>
                <button class="btn btn-sm btn-danger admin-only" onclick="deleteSupplier(${s.id})">Suppr.</button>
            </td>
        </tr>
    `).join("") || `<tr><td colspan="4" class="empty-state">Aucun fournisseur</td></tr>`;
}

function openSupplierModal(id) {
    document.getElementById("formSupplier").reset();
    document.getElementById("supplierId").value = "";
    if (id) {
        const s = allSuppliers.find(x => x.id === id);
        document.getElementById("modalSupplierTitle").textContent = "Modifier Fournisseur";
        document.getElementById("supplierId").value = s.id;
        document.getElementById("supplierName").value = s.name;
        document.getElementById("supplierContact").value = s.contact || "";
        document.getElementById("supplierPhone").value = s.phone || "";
    } else {
        document.getElementById("modalSupplierTitle").textContent = "Nouveau Fournisseur";
    }
    openModal("modalSupplier");
}

async function saveSupplier(e) {
    e.preventDefault();
    const id = document.getElementById("supplierId").value;
    const body = {
        name: document.getElementById("supplierName").value.trim(),
        contact: document.getElementById("supplierContact").value,
        phone: document.getElementById("supplierPhone").value,
    };
    const data = id ? await apiPut(`/api/suppliers/${id}`, body) : await apiPost("/api/suppliers", body);
    if (data && data.success) {
        showToast("Fournisseur enregistré");
        closeModal("modalSupplier");
        await loadSuppliers();
        renderSuppliersTable();
    } else {
        showToast((data && data.error) || "Erreur", "error");
    }
}

async function deleteSupplier(id) {
    if (!confirm("Supprimer ce fournisseur ?")) return;
    const data = await apiDelete(`/api/suppliers/${id}`);
    if (data && data.success) { showToast("Supprimé"); await loadSuppliers(); renderSuppliersTable(); }
    else showToast((data && data.error) || "Erreur", "error");
}

// ─────────────────────────────────────────────
// Employés & Salaires
// ─────────────────────────────────────────────
async function loadEmployees() {
    const data = await apiGet("/api/employees");
    if (data && data.success) allEmployees = data.employees;
}
function fillEmployeeSelect(sel) {
    sel.innerHTML = allEmployees.map(e => `<option value="${e.id}">${escapeHtml(e.name)}</option>`).join("");
}

function renderEmployeesTable() {
    document.getElementById("employeesBody").innerHTML = allEmployees.map(e => `
        <tr>
            <td>${escapeHtml(e.name)}</td>
            <td>${escapeHtml(e.position || "-")}</td>
            <td>${formatMoney(e.hourly_rate)} DH</td>
            <td class="actions-cell">
                <button class="btn btn-sm btn-secondary admin-only" onclick="openEmployeeModal(${e.id})">Modifier</button>
                <button class="btn btn-sm btn-danger admin-only" onclick="deleteEmployee(${e.id})">Suppr.</button>
            </td>
        </tr>
    `).join("") || `<tr><td colspan="4" class="empty-state">Aucun employé</td></tr>`;
}

function openEmployeeModal(id) {
    document.getElementById("formEmployee").reset();
    document.getElementById("employeeId").value = "";
    if (id) {
        const e = allEmployees.find(x => x.id === id);
        document.getElementById("modalEmployeeTitle").textContent = "Modifier Employé";
        document.getElementById("employeeId").value = e.id;
        document.getElementById("employeeName").value = e.name;
        document.getElementById("employeePosition").value = e.position || "";
        document.getElementById("employeeHourlyRate").value = e.hourly_rate;
    } else {
        document.getElementById("modalEmployeeTitle").textContent = "Nouvel Employé";
    }
    openModal("modalEmployee");
}

async function saveEmployee(e) {
    e.preventDefault();
    const id = document.getElementById("employeeId").value;
    const body = {
        name: document.getElementById("employeeName").value.trim(),
        position: document.getElementById("employeePosition").value,
        hourly_rate: parseFloat(document.getElementById("employeeHourlyRate").value) || 0,
    };
    const data = id ? await apiPut(`/api/employees/${id}`, body) : await apiPost("/api/employees", body);
    if (data && data.success) {
        showToast("Employé enregistré");
        closeModal("modalEmployee");
        await loadEmployees();
        renderEmployeesTable();
    } else {
        showToast((data && data.error) || "Erreur", "error");
    }
}

async function deleteEmployee(id) {
    if (!confirm("Supprimer cet employé ?")) return;
    const data = await apiDelete(`/api/employees/${id}`);
    if (data && data.success) { showToast("Supprimé"); await loadEmployees(); renderEmployeesTable(); }
    else showToast((data && data.error) || "Erreur", "error");
}

async function loadWorkHours() {
    const month = document.getElementById("salaryFilterMonth").value;
    const year = document.getElementById("salaryFilterYear").value;
    let url = "/api/work_hours";
    const params = [];
    if (month) params.push("month=" + month);
    if (year) params.push("year=" + year);
    if (params.length) url += "?" + params.join("&");
    const data = await apiGet(url);
    if (data && data.success) allWorkHours = data.work_hours;
    renderWorkHoursTable();
}

function renderWorkHoursTable() {
    document.getElementById("salaryRecordsBody").innerHTML = allWorkHours.map(w => `
        <tr>
            <td>${escapeHtml(w.employee_name)}</td>
            <td>${formatDate(w.work_date)}</td>
            <td>${formatMoney(w.hours)}</td>
            <td>${formatMoney(w.total_salary)} DH</td>
            <td>${w.work_date ? w.work_date.substring(0, 7) : "-"}</td>
            <td class="actions-cell">
                <button class="btn btn-sm btn-danger admin-only" onclick="deleteWorkHours(${w.id})">Suppr.</button>
            </td>
        </tr>
    `).join("") || `<tr><td colspan="6" class="empty-state">Aucun enregistrement</td></tr>`;
}

function openSalaryRecordModal() {
    document.getElementById("formSalaryRecord").reset();
    fillEmployeeSelect(document.getElementById("salaryEmployeeId"));
    document.getElementById("salaryDate").value = todayISO();
    const now = new Date();
    document.getElementById("salaryMonth").value = now.getMonth() + 1;
    document.getElementById("salaryYear").value = now.getFullYear();
    openModal("modalSalaryRecord");
}

async function saveSalaryRecord(e) {
    e.preventDefault();
    const body = {
        employee_id: parseInt(document.getElementById("salaryEmployeeId").value),
        work_date: document.getElementById("salaryDate").value,
        hours: parseFloat(document.getElementById("salaryHours").value) || 0,
    };
    const data = await apiPost("/api/work_hours", body);
    if (data && data.success) {
        showToast("Heures enregistrées");
        closeModal("modalSalaryRecord");
        await loadWorkHours();
    } else {
        showToast((data && data.error) || "Erreur", "error");
    }
}

async function deleteWorkHours(id) {
    if (!confirm("Supprimer cet enregistrement ?")) return;
    const data = await apiDelete(`/api/work_hours/${id}`);
    if (data && data.success) { showToast("Supprimé"); await loadWorkHours(); }
    else showToast((data && data.error) || "Erreur", "error");
}

// ─────────────────────────────────────────────
// Masse Salariale — Paie du mois (calcul automatique, PARTIE 6/7)
// ─────────────────────────────────────────────
function currentPayrollMonth() {
    const el = document.getElementById("payrollMonth");
    if (!el.value) {
        const now = new Date();
        el.value = `${now.getFullYear()}-${String(now.getMonth() + 1).padStart(2, "0")}`;
    }
    return el.value;
}

async function loadEmployeePayroll() {
    const month = currentPayrollMonth();
    const data = await apiGet(`/api/payroll/employees?month=${month}`);
    if (data && data.success) { currentEmployeePayroll = data.payroll; renderEmployeePayroll(); }
}

function renderEmployeePayroll() {
    const tbody = document.getElementById("employeePayrollBody");
    let total = 0;
    tbody.innerHTML = currentEmployeePayroll.map(p => {
        total += p.total;
        return `
        <tr>
            <td>${escapeHtml(p.name)}</td>
            <td>${formatMoney(p.total_hours)}</td>
            <td>${formatMoney(p.base_salary)} DH</td>
            <td>${formatMoney(p.premium)} DH</td>
            <td style="font-weight:700;">${formatMoney(p.total)} DH</td>
            <td class="actions-cell">
                <button class="btn btn-sm btn-secondary admin-only" onclick="openEmployeePremiumModal(${p.id}, '${escapeHtml(p.name)}')">Prime</button>
            </td>
        </tr>`;
    }).join("") || `<tr><td colspan="7" class="empty-state">Aucune donnée pour ce mois</td></tr>`;
    document.getElementById("employeePayrollTotal").textContent = formatMoney(total) + " DH";
    // Sélecteur d'impression : toute la masse salariale OU un seul employé (choix conservé si possible).
    const sel = document.getElementById("payrollPrintEmployee");
    if (sel) {
        const prev = sel.value;
        sel.innerHTML = `<option value="">Toute la masse salariale</option>` +
            currentEmployeePayroll.map(p => `<option value="${p.id}">${escapeHtml(p.name)}</option>`).join("");
        if (prev && currentEmployeePayroll.some(p => String(p.id) === prev)) sel.value = prev;
    }
}

function printPayrollSelection() {
    const v = document.getElementById("payrollPrintEmployee").value;
    if (v) printEmployeePayrollSheet(parseInt(v)); else printPayroll();
}

function printEmployeePayrollSheet(employeeId) {
    const p = currentEmployeePayroll.find(x => x.id === employeeId);
    if (!p) { showToast("Employé introuvable pour cette période", "error"); return; }
    const month = currentPayrollMonth();
    const [y, m] = month.split("-");
    const periode = new Date(parseInt(y), parseInt(m) - 1, 1).toLocaleDateString("fr-FR", { month: "long", year: "numeric" });
    const html = `
        ${COMPANY_HEADER}
        ${pDocBar("Fiche de paie", month, "Masse salariale")}
        <div class="print-info">
            ${pBox("Employé", [["Nom", p.name]])}
            ${pBox("Période", [["Mois", periode]])}
        </div>
        <table class="print-table">
            <thead><tr><th>Heures totales</th><th class="n">Salaire de base</th><th class="n">Prime</th><th class="n">Total à payer</th></tr></thead>
            <tbody><tr><td>${pQty(p.total_hours)}</td><td class="n">${pDH(p.base_salary)}</td><td class="n">${pDH(p.premium)}</td><td class="n"><b>${pDH(p.total)}</b></td></tr></tbody>
        </table>
        ${pSigs("Signature employé", "Signature direction")}
    `;
    openPrintWindow(`Fiche de paie — ${p.name} — ${month}`, html);
}

async function openEmployeePremiumModal(employeeId, employeeName) {
    document.getElementById("formEmployeePremium").reset();
    document.getElementById("employeePremiumEmployeeId").value = employeeId;
    document.getElementById("employeePremiumEmployeeName").textContent = employeeName;
    document.getElementById("employeePremiumMonth").value = currentPayrollMonth();
    const data = await apiGet(`/api/employees/${employeeId}/premiums?month=${currentPayrollMonth()}`);
    const list = (data && data.success) ? data.premiums : [];
    document.getElementById("employeePremiumExisting").innerHTML = list.map(pr => `
        <div style="display:flex;justify-content:space-between;align-items:center;padding:4px 0;">
            <span>${formatMoney(pr.amount)} DH ${pr.description ? "— " + escapeHtml(pr.description) : ""}</span>
            <button type="button" class="btn btn-sm btn-danger" onclick="deleteEmployeePremium(${pr.id}, ${employeeId})">✕</button>
        </div>`).join("") || `<p style="color:#888;font-size:12px;">Aucune prime enregistrée pour ce mois</p>`;
    openModal("modalEmployeePremium");
}

async function saveEmployeePremium(e) {
    e.preventDefault();
    const employeeId = document.getElementById("employeePremiumEmployeeId").value;
    const body = {
        month: document.getElementById("employeePremiumMonth").value,
        amount: parseFloat(document.getElementById("employeePremiumAmount").value) || 0,
        description: document.getElementById("employeePremiumDescription").value,
    };
    const data = await apiPost(`/api/employees/${employeeId}/premiums`, body);
    if (data && data.success) {
        showToast("Prime ajoutée");
        closeModal("modalEmployeePremium");
        await loadEmployeePayroll();
    } else {
        showToast((data && data.error) || "Erreur", "error");
    }
}

async function deleteEmployeePremium(id, employeeId) {
    if (!confirm("Supprimer cette prime ?")) return;
    const data = await apiDelete(`/api/employee_premiums/${id}`);
    if (data && data.success) {
        showToast("Supprimé");
        await loadEmployeePayroll();
        openEmployeePremiumModal(employeeId, document.getElementById("employeePremiumEmployeeName").textContent);
    } else {
        showToast((data && data.error) || "Erreur", "error");
    }
}

// ─────────────────────────────────────────────
// Vendeurs — PARTIE 8-15
// ─────────────────────────────────────────────
function currentSellersMonth() {
    const el = document.getElementById("sellersMonth");
    if (!el.value) {
        const now = new Date();
        el.value = `${now.getFullYear()}-${String(now.getMonth() + 1).padStart(2, "0")}`;
    }
    return el.value;
}

async function loadSellersPayroll() {
    await loadSellersFull();
    const month = currentSellersMonth();
    const data = await apiGet(`/api/sellers/payroll?month=${month}`);
    if (data && data.success) { currentSellersPayroll = data.payroll; renderSellersPayroll(); }
}

async function loadSellersFull() {
    // Recharge la liste complète (avec données financières) pour la table de gestion Vendeurs,
    // et met à jour aussi la liste allégée globale utilisée par Clients/BL.
    const data = await apiGet("/api/sellers");
    if (data && data.success) { window._sellersFull = data.sellers; }
    await loadSellersList();
}

function renderSellersPayroll() {
    const tbody = document.getElementById("sellersPayrollBody");
    let total = 0;
    const fullList = window._sellersFull || [];
    tbody.innerHTML = currentSellersPayroll.map(p => {
        total += p.total;
        const full = fullList.find(s => s.id === p.id);
        return `
        <tr>
            <td><a href="#" onclick="openSellerDetail(${p.id}); return false;">${escapeHtml(p.name)}</a></td>
            <td>${escapeHtml(p.zone || "-")}</td>
            <td>${p.nb_clients}</td>
            <td>${formatMoney(p.net_sales)} DH</td>
            <td>${formatMoney(p.commission)} DH (${formatMoney(p.commission_rate)}%)</td>
            <td>${formatMoney(p.premium)} DH</td>
            <td>${formatMoney(p.base_salary)} DH</td>
            <td style="font-weight:700;">${formatMoney(p.total)} DH</td>
            <td class="actions-cell">
                <button class="btn btn-sm btn-secondary admin-only" onclick="openSellerPremiumModal(${p.id}, '${escapeHtml(p.name)}')">Prime</button>
                <button class="btn btn-sm btn-secondary admin-only" onclick="openSellerModal(${p.id})">Modifier</button>
                <button class="btn btn-sm btn-danger admin-only" onclick="deleteSeller(${p.id})">Suppr.</button>
            </td>
        </tr>`;
    }).join("") || `<tr><td colspan="9" class="empty-state">Aucun vendeur — cliquez sur "+ Nouveau Vendeur"</td></tr>`;
    document.getElementById("sellersPayrollTotal").textContent = formatMoney(total) + " DH";
}

function openSellerModal(id) {
    document.getElementById("formSeller").reset();
    document.getElementById("sellerId").value = "";
    if (id) {
        const s = (window._sellersFull || []).find(x => x.id === id);
        if (!s) return;
        document.getElementById("modalSellerTitle").textContent = "Modifier Vendeur";
        document.getElementById("sellerId").value = s.id;
        document.getElementById("sellerName").value = s.name;
        document.getElementById("sellerZone").value = s.zone || "";
        document.getElementById("sellerPhone").value = s.phone || "";
        document.getElementById("sellerFixedSalary").value = s.fixed_salary || 0;
        document.getElementById("sellerCommissionRate").value = s.commission_rate || 0;
        document.getElementById("sellerActive").checked = !!s.active;
    } else {
        document.getElementById("modalSellerTitle").textContent = "Nouveau Vendeur";
        document.getElementById("sellerActive").checked = true;
    }
    openModal("modalSeller");
}

async function saveSeller(e) {
    e.preventDefault();
    const id = document.getElementById("sellerId").value;
    const body = {
        name: document.getElementById("sellerName").value.trim(),
        zone: document.getElementById("sellerZone").value,
        phone: document.getElementById("sellerPhone").value,
        fixed_salary: parseFloat(document.getElementById("sellerFixedSalary").value) || 0,
        commission_rate: parseFloat(document.getElementById("sellerCommissionRate").value) || 0,
        active: document.getElementById("sellerActive").checked,
    };
    const data = id ? await apiPut(`/api/sellers/${id}`, body) : await apiPost("/api/sellers", body);
    if (data && data.success) {
        showToast("Vendeur enregistré");
        closeModal("modalSeller");
        await loadSellersPayroll();
    } else {
        showToast((data && data.error) || "Erreur", "error");
    }
}

async function deleteSeller(id) {
    if (!confirm("Supprimer ce vendeur ? Les clients et bons de livraison déjà associés seront détachés (leur historique est conservé).")) return;
    const data = await apiDelete(`/api/sellers/${id}`);
    if (data && data.success) { showToast("Supprimé"); await loadSellersPayroll(); await loadClients(); }
    else showToast((data && data.error) || "Erreur", "error");
}

async function openSellerPremiumModal(sellerId, sellerName) {
    document.getElementById("formSellerPremium").reset();
    document.getElementById("sellerPremiumSellerId").value = sellerId;
    document.getElementById("sellerPremiumSellerName").textContent = sellerName;
    document.getElementById("sellerPremiumMonth").value = currentSellersMonth();
    const data = await apiGet(`/api/sellers/${sellerId}/premiums?month=${currentSellersMonth()}`);
    const list = (data && data.success) ? data.premiums : [];
    document.getElementById("sellerPremiumExisting").innerHTML = list.map(pr => `
        <div style="display:flex;justify-content:space-between;align-items:center;padding:4px 0;">
            <span>${formatMoney(pr.amount)} DH ${pr.description ? "— " + escapeHtml(pr.description) : ""}</span>
            <button type="button" class="btn btn-sm btn-danger" onclick="deleteSellerPremium(${pr.id}, ${sellerId})">✕</button>
        </div>`).join("") || `<p style="color:#888;font-size:12px;">Aucune prime enregistrée pour ce mois</p>`;
    openModal("modalSellerPremium");
}

async function saveSellerPremium(e) {
    e.preventDefault();
    const sellerId = document.getElementById("sellerPremiumSellerId").value;
    const body = {
        month: document.getElementById("sellerPremiumMonth").value,
        amount: parseFloat(document.getElementById("sellerPremiumAmount").value) || 0,
        description: document.getElementById("sellerPremiumDescription").value,
    };
    const data = await apiPost(`/api/sellers/${sellerId}/premiums`, body);
    if (data && data.success) {
        showToast("Prime ajoutée");
        closeModal("modalSellerPremium");
        await loadSellersPayroll();
    } else {
        showToast((data && data.error) || "Erreur", "error");
    }
}

async function deleteSellerPremium(id, sellerId) {
    if (!confirm("Supprimer cette prime ?")) return;
    const data = await apiDelete(`/api/seller_premiums/${id}`);
    if (data && data.success) {
        showToast("Supprimé");
        await loadSellersPayroll();
        openSellerPremiumModal(sellerId, document.getElementById("sellerPremiumSellerName").textContent);
    } else {
        showToast((data && data.error) || "Erreur", "error");
    }
}

// Détail complet d'un vendeur (PARTIE 14)
async function openSellerDetail(sellerId) {
    const month = currentSellersMonth();
    const data = await apiGet(`/api/sellers/${sellerId}/detail?month=${month}`);
    if (!data || !data.success) { showToast((data && data.error) || "Erreur", "error"); return; }
    const s = data.seller;
    const p = data.payroll || {};
    document.getElementById("modalSellerDetailTitle").textContent = `${s.name} — ${formatMonthLabel(month)}`;
    document.getElementById("sellerDetailInfo").innerHTML = `
        <div class="totals-box">
            <div>Zone : <strong>${escapeHtml(s.zone || "-")}</strong></div>
            <div>Commission : <strong>${formatMoney(s.commission_rate)}%</strong></div>
            <div>Chiffre d'affaires net du mois : <strong>${formatMoney(p.net_sales || 0)} DH</strong></div>
            <div>Commission calculée : <strong>${formatMoney(p.commission || 0)} DH</strong></div>
            <div>Prime : <strong>${formatMoney(p.premium || 0)} DH</strong></div>
            <div>Salaire : <strong>${formatMoney(p.base_salary || 0)} DH</strong></div>
            <div class="total-line">Total à payer : <strong>${formatMoney(p.total || 0)} DH</strong></div>
        </div>`;
    document.getElementById("sellerDetailClients").innerHTML = (data.clients || []).map(c =>
        `<li>${escapeHtml(c.name)} ${c.city ? "(" + escapeHtml(c.city) + ")" : ""}</li>`
    ).join("") || `<li style="color:#888;">Aucun client assigné</li>`;
    document.getElementById("sellerDetailNotes").innerHTML = (data.delivery_notes || []).map(n => `
        <tr>
            <td>${escapeHtml(n.number)}</td><td>${escapeHtml(n.client_name)}</td>
            <td>${formatDate(n.date)}</td><td>${formatMoney(n.total)} DH</td><td>${statusBadge(n.status)}</td>
        </tr>`).join("") || `<tr><td colspan="5" class="empty-state">Aucune vente ce mois</td></tr>`;
    document.getElementById("sellerDetailProducts").innerHTML = (data.products_sold || []).map(pr =>
        `<li>${escapeHtml(pr.product_name)} : ${formatMoney(pr.total_qty)}</li>`
    ).join("") || `<li style="color:#888;">Aucun produit vendu</li>`;
    openModal("modalSellerDetail");
}

function formatMonthLabel(month) {
    const [y, m] = (month || "").split("-");
    const names = ["", "Janvier", "Février", "Mars", "Avril", "Mai", "Juin", "Juillet", "Août", "Septembre", "Octobre", "Novembre", "Décembre"];
    return `${names[parseInt(m)] || m} ${y}`;
}

// ─────────────────────────────────────────────
// Charges & Dépenses — PARTIE 3
// ─────────────────────────────────────────────
function currentExpensesMonth() {
    const el = document.getElementById("expensesMonth");
    if (!el.value) {
        const now = new Date();
        el.value = `${now.getFullYear()}-${String(now.getMonth() + 1).padStart(2, "0")}`;
    }
    return el.value;
}

async function loadExpenses() {
    const month = currentExpensesMonth();
    const data = await apiGet(`/api/expenses?month=${month}`);
    if (data && data.success) { currentExpenses = data.expenses; renderExpenses(); }
}

function renderExpenses() {
    const tbody = document.getElementById("expensesBody");
    let total = 0;
    tbody.innerHTML = currentExpenses.map(ex => {
        total += ex.amount;
        return `
        <tr>
            <td>${escapeHtml(ex.category)}</td>
            <td>${formatMoney(ex.amount)} DH</td>
            <td>${formatDate(ex.date)}</td>
            <td>${escapeHtml(ex.payment_mode || "-")}</td>
            <td>${escapeHtml(ex.description || "-")}</td>
            <td>${escapeHtml(ex.created_by || "-")}</td>
            <td class="actions-cell">
                <button class="btn btn-sm btn-secondary admin-only" onclick="openExpenseModal(${ex.id})">Modifier</button>
                <button class="btn btn-sm btn-danger admin-only" onclick="deleteExpense(${ex.id})">Suppr.</button>
            </td>
        </tr>`;
    }).join("") || `<tr><td colspan="7" class="empty-state">Aucune dépense pour ce mois</td></tr>`;
    document.getElementById("expensesTotal").textContent = formatMoney(total) + " DH";
}

const EXPENSE_CATEGORIES = ["Eau", "Électricité", "Impôts & Taxes", "Transport", "Logistique", "Loyer", "Maintenance", "Téléphone / Internet", "Autres dépenses"];

function updateExpenseDescriptionUI() {
    const isOther = document.getElementById("expenseCategory").value === "Autres dépenses";
    const label = document.getElementById("expenseDescriptionLabel");
    const input = document.getElementById("expenseDescription");
    const hint = document.getElementById("expenseDescriptionHint");
    label.textContent = isOther ? "Précisez la dépense" : "Description";
    input.required = isOther;
    hint.style.display = isOther ? "block" : "none";
}

function openExpenseModal(id) {
    document.getElementById("formExpense").reset();
    document.getElementById("expenseId").value = "";
    const catSelect = document.getElementById("expenseCategory");
    catSelect.innerHTML = EXPENSE_CATEGORIES.map(c => `<option value="${c}">${c}</option>`).join("");
    if (id) {
        const ex = currentExpenses.find(x => x.id === id);
        document.getElementById("modalExpenseTitle").textContent = "Modifier Dépense";
        document.getElementById("expenseId").value = ex.id;
        if (!EXPENSE_CATEGORIES.includes(ex.category)) catSelect.innerHTML += `<option value="${escapeHtml(ex.category)}">${escapeHtml(ex.category)}</option>`;
        document.getElementById("expenseCategory").value = ex.category;
        document.getElementById("expenseAmount").value = ex.amount;
        document.getElementById("expenseMonth").value = ex.month;
        document.getElementById("expenseDate").value = ex.date;
        document.getElementById("expensePaymentMode").value = ex.payment_mode || "";
        document.getElementById("expenseDescription").value = ex.description || "";
    } else {
        document.getElementById("modalExpenseTitle").textContent = "Nouvelle Dépense";
        document.getElementById("expenseMonth").value = currentExpensesMonth();
        document.getElementById("expenseDate").value = todayISO();
    }
    updateExpenseDescriptionUI();
    openModal("modalExpense");
}

async function saveExpense(e) {
    e.preventDefault();
    const id = document.getElementById("expenseId").value;
    const body = {
        category: document.getElementById("expenseCategory").value,
        amount: parseFloat(document.getElementById("expenseAmount").value) || 0,
        month: document.getElementById("expenseMonth").value,
        date: document.getElementById("expenseDate").value,
        payment_mode: document.getElementById("expensePaymentMode").value,
        description: document.getElementById("expenseDescription").value,
    };
    const data = id ? await apiPut(`/api/expenses/${id}`, body) : await apiPost("/api/expenses", body);
    if (data && data.success) {
        showToast("Dépense enregistrée");
        closeModal("modalExpense");
        await loadExpenses();
    } else {
        showToast((data && data.error) || "Erreur", "error");
    }
}

async function deleteExpense(id) {
    if (!confirm("Supprimer cette dépense ?")) return;
    const data = await apiDelete(`/api/expenses/${id}`);
    if (data && data.success) { showToast("Supprimé"); await loadExpenses(); }
    else showToast((data && data.error) || "Erreur", "error");
}

// ─────────────────────────────────────────────
// Utilisateurs
// ─────────────────────────────────────────────
async function loadUsers() {
    const data = await apiGet("/api/users");
    if (data && data.success) { allUsers = data.users; renderUsersTable(); }
}

function renderUsersTable() {
    document.getElementById("usersBody").innerHTML = allUsers.map(u => `
        <tr>
            <td>${escapeHtml(u.username)}</td>
            <td>${escapeHtml(u.role)}</td>
            <td>${u.created_at ? u.created_at.split(" ")[0] : "-"}</td>
            <td class="actions-cell">
                <button class="btn btn-sm btn-secondary" onclick="openUserModal(${u.id})">Modifier</button>
                <button class="btn btn-sm btn-danger" onclick="deleteUser(${u.id})">Suppr.</button>
            </td>
        </tr>
    `).join("") || `<tr><td colspan="4" class="empty-state">Aucun utilisateur</td></tr>`;
}

const MODULE_LABELS = {
    dashboard: "Tableau de Bord",
    purchase_orders: "Bon de Commande (Achats)",
    sales_orders: "Bon de Commande (Ventes)",
    raw_materials: "Matières Premières",
    recipes: "Production (Recettes)",
    products: "Produits Finis (Stock)",
    production_orders: "Bon de Charge",
    delivery_notes: "Bon de Livraison",
    return_notes: "Bon de Retour",
    invoices: "Factures",
    clients: "Clients",
    suppliers: "Fournisseurs",
    salaries_hourly: "Masse salariale — Salaire horaire",
    salaries_fixed: "Masse salariale — Salaire fixe mensuel",
    sellers: "Vendeurs",
    expenses: "Charges & Dépenses",
    settlements: "État des Règlements",
    stock_history: "Historique",
    users: "Utilisateurs",
    sales_recap: "Récap des Ventes",
    stock_requests: "Demandes en Attente",
    audit_log: "Journal d'Audit",
    // Phase 17 — permission indépendante « Prix »
    prices: "Prix",
    // Phase 21 — « Bon de sortie gratuite » : permission ordinaire unique
    free_issues: "Bon de sortie gratuite",
    // #22 — permission système (indépendante de PREVA)
    admin_system: "Administrative System",
    // #23–#34 — 12 permissions PREVA indépendantes
    preva_tdb: "Tableau de bord",
    preva_stock: "Stock PREVA",
    preva_bc: "Bon de Commande",
    preva_charges: "Bons de Charge",
    preva_ventes: "Ventes CHR",
    preva_factures: "Factures",
    preva_vendeurs: "Vendeurs",
    preva_etat: "État vendeur & Commissions",
    preva_reglements: "Règlements vendeurs",
    preva_prices: "Prix",
    preva_clients: "Clients",
    preva_mov: "Traçabilité",
};
const MODULE_GROUPS = [
    ["VCF", ["dashboard", "purchase_orders", "sales_orders", "raw_materials", "recipes", "products", "production_orders", "delivery_notes", "return_notes", "invoices", "clients", "suppliers", "salaries_hourly", "salaries_fixed", "sellers", "expenses", "settlements", "stock_history", "users", "sales_recap", "stock_requests", "audit_log", "prices", "free_issues"]],
    ["Système", ["admin_system"]],
    ["PREVA", ["preva_tdb", "preva_stock", "preva_bc", "preva_charges", "preva_ventes", "preva_factures", "preva_vendeurs", "preva_etat", "preva_reglements", "preva_prices", "preva_clients", "preva_mov"]],
];

function renderPermissionsCheckboxes(selected) {
    selected = selected || [];
    const container = document.getElementById("userPermissionsList");
    container.innerHTML = MODULE_GROUPS.map(([title, mods]) => `
        <div style="grid-column:1/-1;font-weight:700;margin:8px 0 2px;color:#1a472a;border-bottom:1px solid #ddd">${title}</div>` +
        mods.map(mod => `
        <label>
            <input type="checkbox" class="user-perm-checkbox" value="${mod}" ${selected.includes(mod) ? "checked" : ""}>
            ${MODULE_LABELS[mod]}
        </label>`).join("")).join("");
}

function toggleUserPermissionsVisibility() {
    const role = document.getElementById("userRole").value;
    document.getElementById("userPermissionsGroup").style.display = role === "admin" ? "none" : "block";
}

// Phase 20 : la liste des postes provient des fiches des SALARIÉS À SALAIRE FIXE actives (champ « Poste »), regroupées sans
// doublon (casse / espaces). Les ouvriers payés à l'heure n'alimentent plus cette liste. Le poste déjà associé à l'utilisateur
// n'est jamais perdu : s'il ne correspond plus à une fiche active, il reste sélectionnable, marqué « (historique) ».
async function fillUserPosteSelect(selected) {
    const sel = document.getElementById("userPoste");
    const norm = s => String(s || "").replace(/\s+/g, " ").trim().toLowerCase();
    const d = await apiGet("/api/fixed/postes");
    const postes = (d && d.success) ? d.postes.map(p => p.value) : [];
    let html = `<option value="">—</option>` + postes.map(p => `<option value="${escapeHtml(p)}">${escapeHtml(p)}</option>`).join("");
    const match = postes.find(p => norm(p) === norm(selected));
    const cur = String(selected || "").trim();
    if (cur && !match) html += `<option value="${escapeHtml(cur)}">${escapeHtml(cur)} (historique)</option>`;
    sel.innerHTML = html;
    sel.value = match || (cur || "");
}

async function openUserModal(id) {
    document.getElementById("formUser").reset();
    document.getElementById("userId").value = "";
    if (id) {
        const u = allUsers.find(x => x.id === id);
        document.getElementById("modalUserTitle").textContent = "Modifier Utilisateur";
        document.getElementById("userId").value = u.id;
        document.getElementById("userUsername").value = u.username;
        document.getElementById("userPassword").removeAttribute("required");
        document.getElementById("userPassword").placeholder = "Laisser vide pour ne pas changer";
        document.getElementById("userRole").value = u.role;
        await fillUserPosteSelect(u.poste || "");
        let perms = [];
        try { perms = JSON.parse(u.permissions || "[]"); } catch (e) {}
        renderPermissionsCheckboxes(perms);
    } else {
        document.getElementById("modalUserTitle").textContent = "Nouvel Utilisateur";
        document.getElementById("userPassword").setAttribute("required", "required");
        document.getElementById("userPassword").placeholder = "";
        await fillUserPosteSelect("");
        renderPermissionsCheckboxes([]);
    }
    toggleUserPermissionsVisibility();
    openModal("modalUser");
}

async function saveUser(e) {
    e.preventDefault();
    const id = document.getElementById("userId").value;
    const permissions = Array.from(document.querySelectorAll(".user-perm-checkbox:checked")).map(cb => cb.value);
    const body = {
        username: document.getElementById("userUsername").value.trim(),
        password: document.getElementById("userPassword").value,
        role: document.getElementById("userRole").value,
        poste: document.getElementById("userPoste").value || null,
        permissions: permissions,
    };
    const data = id ? await apiPut(`/api/users/${id}`, body) : await apiPost("/api/users", body);
    if (data && data.success) {
        showToast("Utilisateur enregistré");
        closeModal("modalUser");
        await loadUsers();
    } else {
        showToast((data && data.error) || "Erreur", "error");
    }
}

async function deleteUser(id) {
    if (!confirm("Supprimer cet utilisateur ?")) return;
    const data = await apiDelete(`/api/users/${id}`);
    if (data && data.success) { showToast("Supprimé"); await loadUsers(); }
    else showToast((data && data.error) || "Erreur", "error");
}

// ─────────────────────────────────────────────
// Dashboard
// ─────────────────────────────────────────────
async function loadDashboard(caStart, caEnd) {
    let url = "/api/dashboard";
    const params = [];
    if (caStart) params.push("ca_start=" + caStart);
    if (caEnd) params.push("ca_end=" + caEnd);
    const monthEl = document.getElementById("dashboardMonth");
    if (!monthEl.value) {
        const now = new Date();
        monthEl.value = `${now.getFullYear()}-${String(now.getMonth() + 1).padStart(2, "0")}`;
    }
    params.push("month=" + monthEl.value);
    if (params.length) url += "?" + params.join("&");
    const data = await apiGet(url);
    if (!data || !data.success) return;

    document.getElementById("dashNbProducts").textContent = data.counts.products;
    document.getElementById("dashNbRaw").textContent = data.counts.raw_materials;
    document.getElementById("dashNbMovements").textContent = data.counts.movements;
    document.getElementById("dashCA").textContent = formatMoney(data.ca) + " DH";

    const alerts = document.getElementById("dashAlerts");
    const lowHtml = data.low_stock.length ? `
        <div class="alert-card">
            <h4>⚠️ Stock faible (${data.low_stock.length})</h4>
            <ul>${data.low_stock.map(p => `<li><span>${escapeHtml(p.name)}</span><span>${formatMoney(p.quantity)}</span></li>`).join("")}</ul>
        </div>` : "";
    const outHtml = data.out_stock.length ? `
        <div class="alert-card danger">
            <h4>🔴 Stock épuisé (${data.out_stock.length})</h4>
            <ul>${data.out_stock.map(p => `<li><span>${escapeHtml(p.name)}</span><span>0</span></li>`).join("")}</ul>
        </div>` : "";
    alerts.innerHTML = lowHtml + outHtml || `<p class="empty-state">Aucune alerte de stock</p>`;

    document.getElementById("topProductsBody").innerHTML = data.top_products.map(p => `
        <tr><td>${escapeHtml(p.product_name)}</td><td>${escapeHtml(p.product_code)}</td><td>${formatMoney(p.total_qty)}</td><td>${formatMoney(p.total_amount)} DH</td></tr>
    `).join("") || `<tr><td colspan="4" class="empty-state">Aucune vente enregistrée</td></tr>`;

    document.getElementById("topReturnsBody").innerHTML = data.top_returns.map(p => `
        <tr><td>${escapeHtml(p.product_name)}</td><td>${escapeHtml(p.product_code)}</td><td>${formatMoney(p.total_qty)}</td></tr>
    `).join("") || `<tr><td colspan="3" class="empty-state">Aucun retour enregistré</td></tr>`;

    document.getElementById("topClientsBody").innerHTML = data.top_clients.map(c => `
        <tr><td>${escapeHtml(c.client_name)}</td><td>${c.nb_orders}</td><td>${formatMoney(c.total_ttc)} DH</td></tr>
    `).join("") || `<tr><td colspan="3" class="empty-state">Aucun client trouvé</td></tr>`;

    window._productStats = data.product_stats || [];
    renderProductStatsTable();

    renderDashboardCharts(data);

    renderDashboardSalesRecap(data.sales_recap || []);
    renderDashboardSettlementSummary(data.settlements_summary || {});

    // ── Centre de Contrôle Administratif (PARTIE 4, 13, 16-19) — masqué pour Worker ──
    const financialSection = document.getElementById("dashboardFinancialSection");
    if (!data.financial) {
        financialSection.style.display = "none";
        return;
    }
    financialSection.style.display = "block";
    renderDashboardFinancial(data);
    initDashboardZoneSelector();
    loadDashboardZoneAnalysis();
    initDashboardViewSwitch();
}

// ─────────────────────────────────────────────
// Phase 4 §4 — Vue du tableau de bord par domaine (Finance/Production/Commercial)
// Filtre d'affichage uniquement : aucune donnée n'est retirée du DOM ni de l'API,
// on montre/masque les panneaux déjà chargés. Le KPI global et les Activités
// administratives restent visibles quelle que soit la vue choisie.
// ─────────────────────────────────────────────
let _dashViewSwitchInitialized = false;
// Phase 4 §4 (finalisation) — Dashboard par rôle : la vue par défaut est déduite
// des modules réellement accessibles à l'utilisateur (aucune modification des
// permissions elle-même). Un administrateur voit "Tout" ; un profil clairement
// dominé par un seul domaine démarre directement sur ce domaine. Le choix reste
// modifiable à tout moment et son dernier choix manuel est mémorisé (localStorage).
const DASH_VIEW_MODULE_GROUPS = {
    finance: ["settlements", "expenses", "salaries_hourly", "salaries_fixed"],
    production: ["raw_materials", "production_orders", "purchase_orders", "recipes"],
    commercial: ["delivery_notes", "clients", "sellers", "sales_recap", "invoices"],
};
function computeDefaultDashboardView() {
    if (currentRole === "admin") return "all";
    const scores = {};
    Object.keys(DASH_VIEW_MODULE_GROUPS).forEach(g => {
        scores[g] = DASH_VIEW_MODULE_GROUPS[g].filter(m => hasModule(m)).length;
    });
    const entries = Object.entries(scores).sort((a, b) => b[1] - a[1]);
    if (!entries.length || entries[0][1] === 0) return "all";
    if (entries.length > 1 && entries[0][1] === entries[1][1]) return "all"; // égalité → vue complète
    return entries[0][0];
}
function initDashboardViewSwitch() {
    if (_dashViewSwitchInitialized) return;
    _dashViewSwitchInitialized = true;
    document.querySelectorAll(".dash-view-btn").forEach(btn => {
        btn.addEventListener("click", () => applyDashboardView(btn.dataset.dashView, true));
    });
    let initialView;
    try { initialView = localStorage.getItem("vcf_dash_view"); } catch (e) { initialView = null; }
    applyDashboardView(initialView || computeDefaultDashboardView());
}
function applyDashboardView(view, persist) {
    document.querySelectorAll(".dash-view-btn").forEach(btn => {
        btn.classList.toggle("active", btn.dataset.dashView === view);
    });
    document.querySelectorAll("#dashboardFinancialSection [data-dash-group]").forEach(el => {
        el.style.display = (view === "all" || el.dataset.dashGroup === view) ? "" : "none";
    });
    if (persist) { try { localStorage.setItem("vcf_dash_view", view); } catch (e) { /* ignore */ } }
}

let _chartTopProducts = null;
let _chartStockStatus = null;
function renderDashboardCharts(data) {
    if (typeof Chart === "undefined") return; // lib pas chargée (pas de connexion, etc.)

    const palette = ["#1a472a", "#245c37", "#4a8a5f", "#7cb08a", "#b7d8c0", "#eaf4ed"];

    const topCtx = document.getElementById("chartTopProducts");
    if (topCtx) {
        const labels = (data.top_products || []).map(p => p.product_name);
        const values = (data.top_products || []).map(p => p.total_amount);
        if (_chartTopProducts) _chartTopProducts.destroy();
        _chartTopProducts = new Chart(topCtx, {
            type: "bar",
            data: {
                labels,
                datasets: [{ label: "Montant (DH)", data: values, backgroundColor: palette[1] }]
            },
            options: {
                responsive: true,
                plugins: { legend: { display: false } },
                scales: { y: { beginAtZero: true } }
            }
        });
    }

    const stockCtx = document.getElementById("chartStockStatus");
    if (stockCtx) {
        const totalProducts = (data.counts && data.counts.products) || 0;
        const lowCount = (data.low_stock || []).length;
        const outCount = (data.out_stock || []).length;
        const okCount = Math.max(totalProducts - lowCount - outCount, 0);
        if (_chartStockStatus) _chartStockStatus.destroy();
        _chartStockStatus = new Chart(stockCtx, {
            type: "doughnut",
            data: {
                labels: ["Stock normal", "Stock faible", "Stock épuisé"],
                datasets: [{ data: [okCount, lowCount, outCount], backgroundColor: ["#1a472a", "#e0a800", "#c0392b"] }]
            },
            options: { responsive: true, plugins: { legend: { position: "bottom" } } }
        });
    }
}

let _zoneSelectorInitialized = false;
async function initDashboardZoneSelector() {
    if (_zoneSelectorInitialized) return;
    _zoneSelectorInitialized = true;
    const sel = document.getElementById("dashZoneSelect");
    const data = await apiGet("/api/dashboard/zones");
    if (data && data.success) {
        sel.innerHTML = `<option value="">Toutes les zones</option>` +
            data.zones.map(z => `<option value="${escapeHtml(z)}">${escapeHtml(z)}</option>`).join("");
    }
    sel.addEventListener("change", () => loadDashboardZoneAnalysis());
}

async function loadDashboardZoneAnalysis() {
    const sel = document.getElementById("dashZoneSelect");
    if (!sel) return;
    const zone = sel.value || "";
    const url = "/api/dashboard/zone_analysis" + (zone ? `?zone=${encodeURIComponent(zone)}` : "");
    const data = await apiGet(url);
    if (!data || !data.success) return;

    const kpiCards = [
        { label: "Clients", value: data.nb_clients },
        { label: "Clients actifs", value: data.nb_active_clients },
        { label: "Clients inactifs", value: data.nb_inactive_clients },
        { label: "Chiffre d'affaires", value: formatMoney(data.total_ca) + " DH" },
        { label: "Montant payé", value: formatMoney(data.total_paid) + " DH" },
        { label: "Reste à payer", value: formatMoney(data.total_remaining) + " DH", cls: data.total_remaining > 0 ? "danger" : "" },
        { label: "Bons de Livraison", value: data.nb_bl },
        { label: "Bons de Commande", value: data.nb_bc },
        { label: "Retours", value: data.nb_returns },
        { label: "Dernière activité", value: data.last_activity ? formatDate(data.last_activity) : "-" },
    ];
    document.getElementById("dashZoneKpiGrid").innerHTML = kpiCards.map(c => `
        <div class="stat-card ${c.cls || ""}">
            <div class="stat-value">${c.value}</div>
            <div class="stat-label">${c.label}</div>
        </div>`).join("");

    document.getElementById("dashZoneClientsBody").innerHTML = (data.clients || []).map(c => `
        <tr>
            <td>${escapeHtml(c.name)}</td>
            <td>${c.nb_bl}</td>
            <td>${c.nb_bc}</td>
            <td>${formatMoney(c.ca)} DH</td>
            <td>${formatMoney(c.paid)} DH</td>
            <td>${formatMoney(c.remaining)} DH</td>
            <td>${c.nb_returns}</td>
            <td>${statusBadge(c.etat_reglement)}</td>
        </tr>
    `).join("") || `<tr><td colspan="8" class="empty-state">Aucun client dans cette zone</td></tr>`;
}

function renderDashboardSalesRecap(rows) {
    const body=document.getElementById("dashSalesRecapBody");
    if(!body) return;
    body.innerHTML=(rows||[]).slice(0,5).map(r=>`<tr><td>${escapeHtml(r.client)}</td><td>${formatMoney(r.total_sales)} DH</td><td>${r.nb_bl}</td><td>${formatMoney(r.paid)} DH</td><td>${formatMoney(r.remaining)} DH</td><td>${formatDate(r.last_order)}</td></tr>`).join("") || `<tr><td colspan="6" class="empty-state">Aucune vente enregistrée</td></tr>`;
}
function renderDashboardSettlementSummary(s) {
    const el=document.getElementById("dashSettlementSummary"); if(!el) return;
    const cards=[
        ["Total encaissé",formatMoney(s.total_paid||0)+" DH",""],
        ["Total restant",formatMoney(s.total_remaining||0)+" DH",(s.total_remaining||0)>0?"danger":""],
        ["Payé",String(s.paid||0),""],
        ["Partiel",String(s.partial||0),""],
        ["Impayé",String(s.unpaid||0),(s.unpaid||0)>0?"danger":""]
    ];
    el.innerHTML=cards.map(c=>`<div class="stat-card ${c[2]}"><div class="stat-value">${c[1]}</div><div class="stat-label">${c[0]}</div></div>`).join("");
}

function currentMonthDateRange() {
    const m=(document.getElementById("dashboardMonth")||{}).value || "";
    if(!/^\d{4}-\d{2}$/.test(m)) return {};
    const [y,mo]=m.split("-").map(Number); const last=new Date(y,mo,0).getDate();
    return {start:`${m}-01`,end:`${m}-${String(last).padStart(2,"0")}`};
}
async function loadSalesRecap() {
    const params=[]; const c=document.getElementById("recapClientFilter").value;
    const start=document.getElementById("recapStart").value; const end=document.getElementById("recapEnd").value;
    if(c) params.push("client_id="+encodeURIComponent(c)); if(start) params.push("start="+start); if(end) params.push("end="+end);
    const data=await apiGet("/api/sales_recap"+(params.length?"?"+params.join("&"):"")); if(!data||!data.success)return;
    document.getElementById("salesRecapBody").innerHTML=(data.clients||[]).map(r=>`<tr><td>${escapeHtml(r.client)}</td><td>${formatMoney(r.total_sales)} DH</td><td>${r.nb_bl}</td><td>${formatMoney(r.paid)} DH</td><td>${formatMoney(r.remaining)} DH</td><td>${formatDate(r.last_order)}</td></tr>`).join("")||`<tr><td colspan="6" class="empty-state">Aucun client trouvé</td></tr>`;
    document.getElementById("salesRecapDetailsBody").innerHTML=(data.details||[]).map(r=>`<tr><td>${formatDate(r.date)}</td><td>${escapeHtml(r.bl)}</td><td>${escapeHtml(r.client)}</td><td>${escapeHtml(r.seller)}</td><td>${escapeHtml(r.sale_type)}</td><td>${formatMoney(r.total)} DH</td><td>${formatMoney(r.paid)} DH</td><td>${formatMoney(r.remaining)} DH</td><td>${escapeHtml(r.payment_mode)}</td><td>${statusBadge(r.status)}</td></tr>`).join("")||`<tr><td colspan="10" class="empty-state">Aucune vente trouvée</td></tr>`;
}
async function loadSettlements() {
    const params=[];
    const ids=["settlementStart","settlementEnd","settlementClientFilter","settlementSaleType","settlementModeFilter","settlementStatusFilter","settlementSellerFilter"];
    const keys=["start","end","client_id","sale_type","payment_mode","status","seller_id"];
    ids.forEach((id,i)=>{const v=document.getElementById(id).value;if(v)params.push(keys[i]+"="+encodeURIComponent(v));});
    const data=await apiGet("/api/settlements"+(params.length?"?"+params.join("&"):"")); if(!data||!data.success)return;
    const s=data.summary||{};
    document.getElementById("settlementKpis").innerHTML=[
        ["Total ventes",formatMoney(s.total_sales||0)+" DH",""],["Total encaissé",formatMoney(s.total_paid||0)+" DH",""],["Total restant",formatMoney(s.total_remaining||0)+" DH",(s.total_remaining||0)>0?"danger":""],["Payé",s.paid||0,""],["Partiel",s.partial||0,""],["Impayé",s.unpaid||0,(s.unpaid||0)>0?"danger":""]
    ].map(c=>`<div class="stat-card ${c[2]}"><div class="stat-value">${c[1]}</div><div class="stat-label">${c[0]}</div></div>`).join("");
    document.getElementById("settlementsBody").innerHTML=(data.settlements||[]).map(r=>`<tr><td>${formatDate(r.date)}</td><td>${escapeHtml(r.client_real_name||r.client_name)}</td><td>${escapeHtml(r.number)}</td><td>${escapeHtml(r.seller_name||"-")}</td><td>${escapeHtml(r.sale_type||"Comptant")}</td><td>${formatMoney(r.total)} DH</td><td>${escapeHtml(r.mode_display)}</td><td>${formatMoney(r.paid)} DH</td><td>${formatMoney(r.remaining)} DH</td><td>${statusBadge(r.settlement_status)}</td><td class="actions-cell"><button class="btn btn-sm btn-info" onclick="openSettlementManager(${r.id})">Règlements</button></td></tr>`).join("")||`<tr><td colspan="11" class="empty-state">Aucun règlement / aucune vente</td></tr>`;
}
function openSettlementManager(noteId){
    const n=allDeliveryNotes.find(x=>x.id===noteId); if(!n){showToast("BL introuvable","error");return;}
    const existing=document.getElementById("modalSettlement"); if(existing) existing.remove();
    const modal=document.createElement("div"); modal.id="modalSettlement"; modal.className="modal active";
    modal.innerHTML=`<div class="modal-content modal-large"><div class="modal-header"><h3>Règlements — ${escapeHtml(n.number)}</h3><button class="modal-close" aria-label="Fermer" onclick="this.closest('.modal').remove()">&times;</button></div><div style="padding:4px 0 14px"><strong>Client :</strong> ${escapeHtml(n.client_name)} &nbsp; <strong>Total :</strong> ${formatMoney(n.total)} DH</div><div id="settlementModalBody">Chargement...</div><form id="settlementForm" style="margin-top:16px"><h4>Ajouter un règlement</h4><div class="form-row"><div class="form-group"><label>Date</label><input type="date" id="stDate" value="${todayISO()}" required></div><div class="form-group"><label>Montant (DH)</label><input type="number" id="stAmount" min="0.01" step="0.01" required></div></div><div class="form-row"><div class="form-group"><label>Mode</label><select id="stMode">${PAYMENT_MODES.map(m=>`<option value="${m}">${m}</option>`).join("")}</select></div><div class="form-group"><label>N° Chèque / Référence</label><input type="text" id="stReference"></div></div><div class="form-row"><div class="form-group"><label>Banque</label><input type="text" id="stBank"></div><div class="form-group"><label>Notes</label><input type="text" id="stNotes"></div></div><div class="modal-footer"><button type="button" class="btn btn-secondary" onclick="this.closest('.modal').remove()">Fermer</button><button class="btn btn-primary">Enregistrer</button></div></form></div>`;
    document.body.appendChild(modal);
    const load=async()=>{const d=await apiGet(`/api/delivery_notes/${noteId}/settlements`); if(!d||!d.success)return; document.getElementById("settlementModalBody").innerHTML=`<p><strong>Payé :</strong> ${formatMoney(d.paid)} DH &nbsp; <strong>Reste :</strong> ${formatMoney(d.remaining)} DH &nbsp; <strong>État :</strong> ${statusBadge(d.status)}</p><table class="data-table"><thead><tr><th>Date</th><th>Mode</th><th>Montant</th><th>Référence</th><th>Banque</th><th>Actions</th></tr></thead><tbody>${(d.settlements||[]).map(x=>`<tr><td>${formatDate(x.date)}</td><td>${escapeHtml(x.payment_mode)}</td><td>${formatMoney(x.amount)} DH</td><td>${escapeHtml(x.reference||x.check_number||"-")}</td><td>${escapeHtml(x.bank||"-")}</td><td><button class="btn btn-sm btn-danger" onclick="deleteSettlement(${x.id},${noteId})">Suppr.</button></td></tr>`).join("")||`<tr><td colspan="6" class="empty-state">Aucun règlement enregistré</td></tr>`}</tbody></table>`;};
    load();
    modal.querySelector("#settlementForm").addEventListener("submit",async e=>{e.preventDefault();const d=await apiPost(`/api/delivery_notes/${noteId}/settlements`,{date:document.getElementById("stDate").value,amount:parseFloat(document.getElementById("stAmount").value)||0,payment_mode:document.getElementById("stMode").value,reference:document.getElementById("stReference").value,bank:document.getElementById("stBank").value,notes:document.getElementById("stNotes").value});if(d&&d.success){showToast("Règlement enregistré");e.target.reset();document.getElementById("stDate").value=todayISO();load();loadSettlements();loadSalesRecap();loadDashboard();}else showToast((d&&d.error)||"Erreur","error")});
}
async function deleteSettlement(id,noteId){if(!confirm("Supprimer ce règlement ?"))return;const d=await apiDelete(`/api/settlements/${id}`);if(d&&d.success){showToast("Règlement supprimé");openSettlementManager(noteId);loadSettlements();loadSalesRecap();loadDashboard();}else showToast((d&&d.error)||"Erreur","error");}

function renderDashboardFinancial(data) {
    const f = data.financial;
    const k = data.kpis;
    const s = data.settlements_summary || {};

    // KPI (PARTIE 17) — Phase 4 §13 : limité à 6 cartes prioritaires maximum
    // (CA / Encaissements / Production / Solde clients / Alertes critiques + Résultat),
    // conformément à la règle "4 à 6 KPI maximum, jamais 20 cartes". Les indicateurs
    // retirés d'ici (Charges, Achats, Masse salariale, Ventes des Vendeurs) restent
    // consultables en détail plus bas (tableaux dédiés), aucune donnée n'est supprimée.
    const kpiCards = [
        { label: "Ventes du mois (CA)", value: formatMoney(k.sales_month) + " DH" },
        { label: "Encaissements", value: formatMoney(s.total_paid || 0) + " DH" },
        { label: "Production du mois", value: k.production_month },
        { label: "Solde clients (reste à percevoir)", value: formatMoney(s.total_remaining || 0) + " DH", cls: (s.total_remaining || 0) > 0 ? "danger" : "" },
        { label: "Alertes critiques", value: k.stock_alerts_count, cls: k.stock_alerts_count > 0 ? "danger" : "" },
        { label: "Résultat estimé", value: formatMoney(k.result_month) + " DH", cls: k.result_month >= 0 ? "highlight" : "danger" },
    ];
    document.getElementById("dashKpiGrid").innerHTML = kpiCards.map(c => `
        <div class="stat-card ${c.cls || ""}">
            <div class="stat-value">${c.value}</div>
            <div class="stat-label">${c.label}</div>
        </div>`).join("");

    // Résultat financier
    if (f.no_data) {
        document.getElementById("dashFinancialResult").innerHTML = `<p class="empty-state">Aucune donnée pour cette période</p>`;
    } else {
        document.getElementById("dashFinancialResult").innerHTML = `
            <div class="totals-box">
                <div>Ventes du mois (Bons de Livraison) : <strong>${formatMoney(f.sales)} DH</strong></div>
                <div>Charges du mois : <strong>${formatMoney(f.charges)} DH</strong></div>
                <div class="total-line">Résultat = Ventes − Charges : <strong style="color:${f.result >= 0 ? '#1a7f37' : '#c0392b'};">${formatMoney(f.result)} DH</strong></div>
            </div>`;
    }
    document.getElementById("dashChargesBreakdown").innerHTML = (f.charges_breakdown || []).map(c => `
        <tr><td>${escapeHtml(c.category)}</td><td>${formatMoney(c.amount)} DH</td></tr>
    `).join("") || `<tr><td colspan="2" class="empty-state">Aucune charge pour cette période</td></tr>`;

    // Alertes Stock par statut
    document.getElementById("dashStockAlertsBody").innerHTML = (data.stock_alerts || []).map(a => `
        <tr>
            <td>${escapeHtml(a.name)} <span style="color:#888;">(${escapeHtml(a.product_code)})</span></td>
            <td>${formatMoney(a.quantity)}</td><td>${formatMoney(a.threshold)}</td>
            <td>${stockAlertBadge(a.status)}</td>
        </tr>`).join("") || `<tr><td colspan="4" class="empty-state">Aucune alerte — tous les stocks sont normaux ou élevés</td></tr>`;

    // Performance des Vendeurs
    document.getElementById("dashSellersPerfBody").innerHTML = (data.sellers_performance || []).map(p => `
        <tr>
            <td>${escapeHtml(p.name)}</td><td>${escapeHtml(p.zone || "-")}</td><td>${p.nb_clients}</td>
            <td>${formatMoney(p.net_sales)} DH</td><td>${formatMoney(p.commission)} DH</td>
            <td>${formatMoney(p.premium)} DH</td><td>${formatMoney(p.base_salary)} DH</td>
            <td style="font-weight:700;">${formatMoney(p.total)} DH</td>
        </tr>`).join("") || `<tr><td colspan="8" class="empty-state">Aucun vendeur</td></tr>`;

    // Production actuelle
    const ps = data.production_summary || { by_status: {}, recent: [] };
    document.getElementById("dashProductionCounts").textContent =
        `En cours : ${ps.by_status["En cours"] || 0} | Terminées : ${ps.by_status["Terminé"] || 0} | Annulées : ${ps.by_status["Annulé"] || 0} | Total ce mois : ${ps.month_total || 0}`;
    document.getElementById("dashProductionBody").innerHTML = (ps.recent || []).map(o => `
        <tr><td>${escapeHtml(o.number)}</td><td>${escapeHtml(o.product_name)}</td><td>${formatMoney(o.quantity)}</td>
        <td>${statusBadge(o.status)}</td><td>${formatDate(o.date)}</td><td>${escapeHtml(o.responsible || "-")}</td></tr>
    `).join("") || `<tr><td colspan="6" class="empty-state">Aucune production enregistrée pour cette période</td></tr>`;
    const pu = data.purchases_summary || { by_status: {}, recent: [] };
    document.getElementById("dashPurchaseCounts").textContent =
        `Total achats du mois : ${formatMoney(pu.month_total)} DH | En attente : ${pu.by_status["Brouillon"] || 0} | Reçues/Validées : ${pu.by_status["Validé"] || 0}`;
    document.getElementById("dashPurchasesBody").innerHTML = (pu.recent || []).map(o => `
        <tr><td>${escapeHtml(o.number)}</td><td>${escapeHtml(o.supplier_name || "-")}</td><td>${formatMoney(o.total)} DH</td>
        <td>${statusBadge(o.status)}</td><td>${formatDate(o.date)}</td></tr>
    `).join("") || `<tr><td colspan="5" class="empty-state">Aucun achat enregistré pour cette période</td></tr>`;

    // BL / Ventes
    const ds = data.deliveries_summary || { recent: [] };
    document.getElementById("dashDeliveryCounts").textContent =
        `Ventes du jour : ${formatMoney(ds.today_total)} DH | Ventes du mois : ${formatMoney(ds.month_total)} DH`;
    document.getElementById("dashDeliveriesBody").innerHTML = (ds.recent || []).map(n => `
        <tr><td>${escapeHtml(n.number)}</td><td>${escapeHtml(n.client_name)}</td><td>${escapeHtml(n.seller_name || "-")}</td>
        <td>${formatMoney(n.total)} DH</td><td>${escapeHtml(n.payment_mode)}</td><td>${statusBadge(n.status)}</td><td>${formatDate(n.date)}</td></tr>
    `).join("") || `<tr><td colspan="7" class="empty-state">Aucune vente enregistrée pour cette période</td></tr>`;

    // Activités administratives
    document.getElementById("dashActivitiesBody").innerHTML = (data.activities_recent || []).map(a => `
        <tr><td>${a.timestamp || "-"}</td><td>${escapeHtml(a.username || "-")}</td><td>${escapeHtml(a.action || "-")}</td>
        <td>${escapeHtml(a.entity_type || "-")}</td><td>${escapeHtml(a.details || "-")}</td></tr>
    `).join("") || `<tr><td colspan="5" class="empty-state">Aucune activité récente</td></tr>`;
}

function stockAlertBadge(status) {
    const colors = { "Rupture": "#c0392b", "Critique": "#e67e22", "Faible": "#f1c40f", "Normal": "#2ecc71", "Élevé": "#3498db" };
    const color = colors[status] || "#888";
    return `<span class="badge" style="background:${color};color:#fff;">${escapeHtml(status)}</span>`;
}

function movementTypeLabel(type) {
    const labels = { "in": "Entrée", "out": "Sortie" };
    return labels[type] || type || "-";
}

function renderProductStatsTable() {
    const search = (document.getElementById("productStatsSearch").value || "").toLowerCase();
    let list = window._productStats || [];
    if (search) list = list.filter(p => p.product_name.toLowerCase().includes(search) || (p.product_code || "").toLowerCase().includes(search));
    document.getElementById("productStatsBody").innerHTML = list.map(p => `
        <tr>
            <td>${escapeHtml(p.product_code)}</td>
            <td>${escapeHtml(p.product_name)}</td>
            <td>${formatMoney(p.quantity_sold)}</td>
            <td>${formatMoney(p.revenue)} DH</td>
            <td>${p.nb_sales}</td>
            <td>${formatMoney(p.current_stock)}</td>
        </tr>
    `).join("") || `<tr><td colspan="6" class="empty-state">Aucun produit trouvé</td></tr>`;
}

// ─────────────────────────────────────────────
// Impression — identité unifiée de l'entreprise
// ─────────────────────────────────────────────
const COMPANY_HEADER = `
    <div class="print-header">
        <h1>VINAIGRERIE CONTINENTALE DE FES</h1>
    </div>
`;
const COMPANY_FOOTER = `
    <div class="print-footer">
        Siège et usine : 55 AV Wafae Q.I. Bensouda - Fès - Maroc &nbsp;|&nbsp; Tél : 0600000000 &nbsp;|&nbsp; Mail : contact@example.com &nbsp;|&nbsp; I.C.E : 000000000000000<br>
        S.A.R.L au capital de 6.201.500,00 DHS - R.C : 52833 - CNSS : 0000000 - I.F : 20790677 - T.P : 13439737
    </div>
`;

// ── Blocs réutilisables des documents imprimés (même système pour tous les documents VCF) ──
const pNum = v => (parseFloat(v) || 0).toLocaleString("fr-FR", { minimumFractionDigits: 2, maximumFractionDigits: 2 }).replace(/[\u202f\u00a0]/g, " ");
const pDH = v => `${pNum(v)} DH`;
const pQty = v => { const n = parseFloat(v) || 0; return Number.isInteger(n) ? String(n) : n.toLocaleString("fr-FR", { maximumFractionDigits: 3 }); };
function pDocBar(title, number, sub) {
    return `<div class="print-docbar"><div class="print-doc-title">${escapeHtml(title)}${sub ? `<small>${escapeHtml(sub)}</small>` : ""}</div>` +
           `<div class="print-doc-num"><span class="n-lbl">N° :</span> <span class="n-val">${escapeHtml(number || "-")}</span></div></div>`;
}
function pBox(title, rows) {
    return `<div class="print-info-block"><h4>${escapeHtml(title)}</h4>` +
        rows.filter(r => r[1] !== null && r[1] !== undefined && r[1] !== "")
            .map(r => `<p>${r[0] ? escapeHtml(r[0]) + " : " : ""}<b>${escapeHtml(String(r[1]))}</b></p>`).join("") + `</div>`;
}
// Client imprimé : Nom, puis Ville et ICE UNIQUEMENT s'ils existent (aucune ligne vide, ni « ICE : — »).
function pClientRows(clientId, name, cityOverride) {
    const c = allClients.find(x => x.id === clientId) || {};
    const city = (cityOverride || c.city || "").trim();
    const ice = (c.ice || "").trim();
    return [["Nom", name || "-"], ["Ville", city], ["ICE", ice]];
}
function pSigs(...names) {
    return `<div class="print-signature${names.length === 1 ? " one" : ""}">${names.map(n => `<div>${escapeHtml(n)}</div>`).join("")}</div>`;
}
function pNotes(text) {
    return text ? `<div class="print-cond"><h4>Observations</h4><p>${escapeHtml(text)}</p></div>` : "";
}

function openPrintWindow(title, bodyHtml) {
    const printArea = document.getElementById("printArea");
    printArea.innerHTML = `<div class="print-document">${bodyHtml}${COMPANY_FOOTER}</div>`;
    const win = window.open("", "_blank", "width=900,height=1000");
    win.document.write(`
        <html><head><title>${escapeHtml(title)}</title>
        <link rel="stylesheet" href="/static/css/style.css"></head>
        <body>${printArea.innerHTML}</body></html>
    `);
    win.document.close();
    setTimeout(() => { win.focus(); win.print(); }, 300);
}

// PHASE 3B / §12 : export PDF (via impression navigateur) pour les rapports qui n'en
// disposaient pas encore. Réutilise l'en-tête et le style d'impression existants
// (openPrintWindow + COMPANY_FOOTER) — aucun nouveau design graphique créé.
//
// Correctif (tableaux professionnels) : la version précédente ne clonait que le
// <tbody> de la table à l'écran, sans la balise <table> elle-même ni sa classe
// "data-table" (qui porte tout le padding/bordures) ni les en-têtes de colonnes
// (<thead>) ni la ligne de total (<tfoot>) — d'où un texte et des chiffres collés
// les uns aux autres à l'impression, sans aucune colonne visible. On reconstruit
// maintenant une vraie <table class="print-table"> complète (en-têtes + données +
// total), avec le même style propre et bordé déjà utilisé pour les BL et factures.
function printTableReport(title, tableSelector) {
    const tbody = document.querySelector(tableSelector);
    if (!tbody) { showToast("Rien à imprimer", "error"); return; }
    const table = tbody.closest("table");

    const tbodyClone = tbody.cloneNode(true);
    let strippedActionsColumn = false;
    tbodyClone.querySelectorAll("tr").forEach(tr => {
        const lastCell = tr.lastElementChild;
        if (lastCell && lastCell.querySelector("button")) {
            lastCell.remove();
            strippedActionsColumn = true;
        }
    });

    const stripTrailingCell = (el) => {
        if (!el) return "";
        const clone = el.cloneNode(true);
        if (strippedActionsColumn) {
            clone.querySelectorAll("tr").forEach(tr => { if (tr.lastElementChild) tr.lastElementChild.remove(); });
        }
        return clone.outerHTML;
    };
    const theadHtml = table ? stripTrailingCell(table.querySelector("thead")) : "";
    const tfootHtml = table ? stripTrailingCell(table.querySelector("tfoot")) : "";

    const html = `<h2>${escapeHtml(title)}</h2><table class="print-table">${theadHtml}${tbodyClone.outerHTML}${tfootHtml}</table>`;
    openPrintWindow(title, html);
}

function printSalesRecap() { printTableReport("Récap des ventes", "#salesRecapBody"); }
function printSettlements() { printTableReport("État des règlements", "#settlementsBody"); }
function printPayroll() { printTableReport("Masse salariale", "#employeePayrollBody"); }
function printSellersCommissions() { printTableReport("Commissions vendeurs", "#sellersPayrollBody"); }
function printExpenses() { printTableReport("Charges & Dépenses", "#expensesBody"); }
function printFinancialSituation() {
    const grid = document.getElementById("dashKpiGrid");
    if (!grid || !grid.children.length) { showToast("Rien à imprimer", "error"); return; }
    // Correctif PDF : les grilles CSS (display:grid + gap) ne s'impriment pas de façon
    // fiable selon le moteur PDF/navigateur (le "gap" est parfois ignoré à l'impression,
    // ce qui colle les cartes — et donc leurs chiffres — les unes aux autres sans aucun
    // espace). On reconstruit ici un tableau HTML classique, garanti fiable à l'impression,
    // à partir des mêmes valeurs déjà affichées à l'écran (aucun recalcul, aucune donnée
    // dupliquée ailleurs).
    const rows = [...grid.children].map(card => {
        const label = card.querySelector(".stat-label");
        const value = card.querySelector(".stat-value");
        if (!label || !value) return "";
        return `<tr><td>${escapeHtml(label.textContent)}</td><td style="text-align:right;font-weight:700;">${escapeHtml(value.textContent)}</td></tr>`;
    }).join("");
    const html = `<table class="print-table"><thead><tr><th>Indicateur</th><th style="text-align:right;">Valeur</th></tr></thead><tbody>${rows}</tbody></table>`;
    openPrintWindow("Situation Financière", `<h2>Situation Financière (résultat estimé)</h2>${html}`);
}

function getDisplayClientName(clientId, fallbackName, displayName) {
    // Priorité absolue au nom déjà figé sur le document lui-même (BL, facture, retour) au
    // moment de sa création : c'est le choix réel/alias fait par l'utilisateur à ce moment,
    // il ne doit jamais être recalculé ni écrasé après coup par l'alias actuel du client.
    if (displayName) return displayName;
    if (fallbackName) return fallbackName;
    const client = allClients.find(c => c.id === clientId);
    if (client && client.alias && client.alias.trim()) return client.alias.trim();
    return fallbackName;
}

async function printDeliveryNote(id) {
    const n = allDeliveryNotes.find(x => x.id === id) || (await apiGet(`/api/delivery_notes/${id}`)).delivery_note;
    const showPrices = !(n.show_prices === 0 || n.show_prices === "0");
    const isComptant = (n.sale_type || "Comptant") === "Comptant";
    const payMode = (n.payment_mode || "") + (n.payment_mode_other ? " (" + n.payment_mode_other + ")" : "");
    const html = `
        ${COMPANY_HEADER}
        ${pDocBar("Bon de livraison", n.number)}
        <div class="print-info">
            ${pBox("Client", pClientRows(n.client_id, n.client_display_name || n.client_name, n.city))}
            ${pBox("Détails", [["Date", formatDate(n.date)], ["Mode de paiement", payMode]])}
        </div>
        <table class="print-table">
            <thead><tr><th>Code</th><th>Produit</th><th>Conditionnement</th><th class="n">Qté</th>${showPrices ? `<th class="n">Prix unitaire</th><th class="n">Montant</th>` : ""}</tr></thead>
            <tbody>
                ${n.items.map(it => `<tr><td>${escapeHtml(it.product_code)}</td><td>${escapeHtml(it.product_name)}</td><td>${escapeHtml(it.packaging || "-")}</td><td class="n">${pQty(it.quantity)}</td>${showPrices ? `<td class="n">${pDH(it.unit_price)}</td><td class="n">${pDH(it.subtotal)}</td>` : ""}</tr>`).join("")}
            </tbody>
        </table>
        ${showPrices ? `<div class="print-totals">
            <table>
                <tr><td>Sous-total</td><td>${pDH(n.subtotal)}</td></tr>
                ${n.discount_amount > 0 ? `<tr><td>Remise</td><td>-${pDH(n.discount_amount)}</td></tr>` : ""}
                <tr class="total-row"><td>Total</td><td>${pDH(n.total)}</td></tr>
            </table>
        </div>` : ""}
        ${pSigs("Signature société", "Signature client")}
    `;
    openPrintWindow(`Bon de Livraison ${n.number}`, html);
}

async function printInvoice(id) {
    const r = await apiGet(`/api/invoices/${id}`);
    const n = r.invoice;
    const hasDiscount = n.discount_amount > 0;
    const html = `
        ${COMPANY_HEADER}
        ${pDocBar("Facture", n.number)}
        <div class="print-info">
            ${pBox("Client", pClientRows(n.client_id, getDisplayClientName(n.client_id, n.client_name)))}
            ${pBox("Informations", [["Date", formatDate(n.date)],
                ["Mode de paiement", (n.payment_mode || "") + (n.payment_mode_other ? " (" + n.payment_mode_other + ")" : "")]])}
        </div>
        <table class="print-table">
            <thead><tr><th>Article</th><th>Désignation</th><th class="n">Quantité</th><th class="n">Prix unitaire HT</th><th class="n">Montant HT</th></tr></thead>
            <tbody>
                ${n.items.map(it => `<tr><td>${escapeHtml(it.category || it.product_name)}</td><td>${escapeHtml(it.packaging || it.product_name)}</td><td class="n">${pQty(it.quantity)}</td><td class="n">${pDH(it.unit_price)}</td><td class="n">${pDH(it.subtotal)}</td></tr>`).join("")}
            </tbody>
        </table>
        <div class="print-totals">
            <table>
                ${hasDiscount ? `<tr><td>Remise (${escapeHtml(String(n.discount_amount && n.subtotal_brut ? Math.round(n.discount_amount / n.subtotal_brut * 100) : 0))}%)</td><td>-${pDH(n.discount_amount)}</td></tr>` : ""}
                <tr><td>Total brut hors taxe</td><td>${pDH(n.ht)}</td></tr>
                <tr><td>Total TVA (20%)</td><td>${pDH(n.tva)}</td></tr>
                <tr class="total-row"><td>Total TTC</td><td>${pDH(n.ttc)}</td></tr>
            </table>
        </div>
        <div class="print-cond"><h4>Arrêtée</h4><p>Arrêtée la présente facture à la somme de : <b>${pDH(n.ttc)}</b></p></div>
        ${pSigs("Signature société", "Signature client")}
    `;
    openPrintWindow(`Facture ${n.number}`, html);
}

async function printReturnNote(id) {
    const r = await apiGet(`/api/return_notes/${id}`);
    const n = r.return_note;
    const html = `
        ${COMPANY_HEADER}
        ${pDocBar("Bon de retour", n.number, "Retour de marchandises")}
        <div class="print-info">
            ${pBox("Client", [["Nom", getDisplayClientName(n.client_id, n.client_name)]])}
            ${pBox("Informations", [["Date", formatDate(n.date)]])}
        </div>
        <table class="print-table">
            <thead><tr><th>Code</th><th>Produit</th><th>Conditionnement</th><th class="n">Qté</th><th>État</th><th>Observation</th></tr></thead>
            <tbody>
                ${n.items.map(it => `<tr><td>${escapeHtml(it.product_code)}</td><td>${escapeHtml(it.product_name)}</td><td>${escapeHtml(it.packaging || "-")}</td><td class="n">${pQty(it.quantity)}</td><td>${escapeHtml(it.condition)}</td><td>${escapeHtml(it.observation || "-")}</td></tr>`).join("")}
            </tbody>
        </table>
        ${pSigs("Signature client", "Signature responsable")}
    `;
    openPrintWindow(`Bon de Retour ${n.number}`, html);
}

async function printProductionOrder(id) {
    const o = allProductionOrders.find(x => x.id === id);
    const lines = poLinesOf(o);
    // Un seul produit : mise en page historique inchangée. Plusieurs produits : tableau (tous les produits + quantités),
    // date et responsable une seule fois dans « Informations ».
    const body = lines.length > 1 ? `
        <div class="print-info">
            ${pBox("Informations", [["Date", formatDate(o.date)], ["Responsable", o.responsible || "-"]])}
        </div>
        <table class="print-table">
            <thead><tr><th>Code</th><th>Produit à fabriquer</th><th class="n">Qté</th></tr></thead>
            <tbody>
                ${lines.map(l => `<tr><td>${escapeHtml(l.product_code)}</td><td>${escapeHtml(l.product_name)}</td><td class="n">${pQty(l.quantity)}</td></tr>`).join("")}
            </tbody>
        </table>` : `
        <div class="print-info">
            ${pBox("Produit à fabriquer", [["Produit", lines[0].product_name], ["Code", lines[0].product_code], ["Quantité", pQty(lines[0].quantity)]])}
            ${pBox("Informations", [["Date", formatDate(o.date)], ["Responsable", o.responsible || "-"]])}
        </div>`;
    const html = `
        ${COMPANY_HEADER}
        ${pDocBar("Bon de charge", o.number, "Ordre de chargement")}
        ${body}
        ${pNotes(o.notes)}
        ${pSigs("Responsable production", "Direction")}
    `;
    openPrintWindow(`Bon de Charge ${o.number}`, html);
}

async function printPurchaseOrder(id) {
    const o = allPurchaseOrders.find(x => x.id === id);
    const html = `
        ${COMPANY_HEADER}
        ${pDocBar("Bon de commande", o.number)}
        <div class="print-info">
            ${pBox("Fournisseur", [["Nom", o.supplier_name]])}
            ${pBox("Informations", [["Date", formatDate(o.date)]])}
        </div>
        <table class="print-table">
            <thead><tr><th>Code</th><th>Article</th><th>Conditionnement</th><th class="n">Qté</th><th class="n">Prix unitaire</th><th class="n">Montant</th></tr></thead>
            <tbody>
                ${o.items.map(it => `<tr><td>${escapeHtml(it.product_code)}</td><td>${escapeHtml(it.product_name)}</td><td>${escapeHtml(it.packaging || "-")}</td><td class="n">${pQty(it.quantity)}</td><td class="n">${pDH(it.unit_price)}</td><td class="n">${pDH(it.subtotal)}</td></tr>`).join("")}
            </tbody>
        </table>
        <div class="print-totals"><table><tr class="total-row"><td>Total</td><td>${pDH(o.total)}</td></tr></table></div>
        ${pSigs("Signature fournisseur", "Responsable achats")}
    `;
    openPrintWindow(`Bon de Commande ${o.number}`, html);
}

// ─────────────────────────────────────────────
// Liaison des événements (bindEvents)
// ─────────────────────────────────────────────
function bindEvents() {
    // Navigation
    document.querySelectorAll(".nav-btn[data-section]").forEach(btn => {
        btn.addEventListener("click", () => {
            showSection(btn.dataset.section);
            closeAllNavDropdowns();
        });
    });

    // Menus déroulants de la navigation (regroupement — mêmes sections/permissions qu'avant)
    document.querySelectorAll(".nav-dropdown-toggle").forEach(toggle => {
        toggle.addEventListener("click", (e) => {
            e.stopPropagation();
            const dropdown = toggle.closest(".nav-dropdown");
            const wasOpen = dropdown.classList.contains("open");
            closeAllNavDropdowns();
            if (!wasOpen) dropdown.classList.add("open");
        });
    });
    document.addEventListener("click", closeAllNavDropdowns);

    // Fermeture générique des modals
    document.querySelectorAll(".modal-close").forEach(btn => {
        btn.addEventListener("click", () => closeModal(btn.dataset.modal));
    });
    document.querySelectorAll(".modal").forEach(modal => {
        modal.addEventListener("click", (e) => { if (e.target === modal) modal.classList.remove("active"); });
    });

    // Logout
    document.getElementById("btnLogout").addEventListener("click", async () => {
        await apiPost("/api/logout");
        window.location.href = "/login";
    });

    // Phase 4 §5/§6 : Centre de notifications & Recherche globale
    document.getElementById("btnNotifBell").addEventListener("click", (e) => {
        e.stopPropagation();
        const dd = document.getElementById("notifDropdown");
        const opening = !dd.classList.contains("active");
        document.getElementById("globalSearchResults").classList.remove("active");
        dd.classList.toggle("active", opening);
        if (opening) loadNotifications();
    });
    const gsInput = document.getElementById("globalSearchInput");
    let _gsTimer = null;
    gsInput.addEventListener("input", () => {
        clearTimeout(_gsTimer);
        const term = gsInput.value.trim();
        if (term.length < 2) { document.getElementById("globalSearchResults").classList.remove("active"); return; }
        _gsTimer = setTimeout(() => runGlobalSearch(term), 250);
    });
    gsInput.addEventListener("focus", () => {
        if (gsInput.value.trim().length >= 2) document.getElementById("globalSearchResults").classList.add("active");
    });
    document.addEventListener("click", (e) => {
        if (!document.getElementById("notifCenter").contains(e.target)) {
            document.getElementById("notifDropdown").classList.remove("active");
        }
        if (!document.getElementById("globalSearchWrap").contains(e.target)) {
            document.getElementById("globalSearchResults").classList.remove("active");
        }
    });

    // Phase 4 §12 : désactive automatiquement le bouton de soumission de tout
    // formulaire pendant sa requête réseau (sauvegarde), pour éviter le double-clic
    // et donner un retour visuel — sans avoir à modifier chaque formulaire individuellement.
    document.addEventListener("submit", (e) => {
        const form = e.target;
        if (!(form instanceof HTMLFormElement)) return;
        const btn = form.querySelector('button[type="submit"]');
        if (!btn || btn.disabled) return;
        const original = btn.textContent;
        btn.disabled = true;
        btn.textContent = "Enregistrement...";
        const restore = () => { btn.disabled = false; btn.textContent = original; };
        const check = setInterval(() => {
            if (_activeRequestCount === 0) { clearInterval(check); restore(); }
        }, 150);
        setTimeout(() => { clearInterval(check); restore(); }, 15000);
    }, true);

    // Phase 4 §14 : persistance générique des filtres — toute saisie/changement
    // sur un champ de recherche/filtre suivi (voir PERSISTENT_FILTER_CONFIG) est
    // sauvegardée immédiatement dans localStorage.
    document.addEventListener("input", (e) => {
        if (e.target.id && _ALL_PERSISTENT_FILTER_IDS.includes(e.target.id)) persistFilterValue(e.target.id, e.target.value);
    });
    document.addEventListener("change", (e) => {
        if (e.target.id && _ALL_PERSISTENT_FILTER_IDS.includes(e.target.id)) persistFilterValue(e.target.id, e.target.value);
    });

    // Produits
    document.getElementById("btnAddProduct").addEventListener("click", () => openProductModal());
    document.getElementById("formProduct").addEventListener("submit", saveProduct);
    document.getElementById("productSearch").addEventListener("input", renderProductsTable);
    document.getElementById("productFilterStatus").addEventListener("change", renderProductsTable);

    // Matières premières
    document.getElementById("btnAddRawMaterial").addEventListener("click", () => openRawModal());
    document.getElementById("formRawMaterial").addEventListener("submit", saveRawMaterial);
    document.getElementById("rawSearch").addEventListener("input", renderRawTable);
    document.getElementById("rawFilterCategory").addEventListener("change", renderRawTable);

    // Ajustement stock
    document.getElementById("formStockAdjust").addEventListener("submit", saveStockAdjust);

    // Recettes
    document.getElementById("btnAddRecipe").addEventListener("click", () => openRecipeModal());
    document.getElementById("formRecipe").addEventListener("submit", saveRecipe);
    document.getElementById("btnAddIngredientRow").addEventListener("click", () => addIngredientRow());
    document.getElementById("btnAddRecipeProductRow").addEventListener("click", () => addRecipeProductRow());
    document.getElementById("newProductionSelectAll").addEventListener("change", (e) => npSelectAll(e.target.checked));
    document.getElementById("formManufacture").addEventListener("submit", saveManufacture);
    document.getElementById("btnNewProduction").addEventListener("click", openNewProductionModal);
    document.getElementById("formNewProduction").addEventListener("submit", saveNewProduction);
    document.getElementById("newProductionRecipeId").addEventListener("change", onNewProductionRecipeChange);
    document.getElementById("newProductionLotCount").addEventListener("input", npSchedulePreview);
    document.getElementById("productionHistorySearch").addEventListener("input", () => renderProductionHistory(window._productionHistory || []));

    // Bons de Livraison
    document.getElementById("btnAddDeliveryNote").addEventListener("click", () => openDeliveryModal());
    document.getElementById("formDeliveryNote").addEventListener("submit", saveDeliveryNote);
    document.getElementById("btnAddDeliveryItem").addEventListener("click", addDeliveryItem);
    document.getElementById("deliverySearch").addEventListener("input", renderDeliveryNotesTable);
    document.getElementById("deliveryFilterClient").addEventListener("change", renderDeliveryNotesTable);
    document.getElementById("deliveryFilterStatus").addEventListener("change", renderDeliveryNotesTable);
    document.getElementById("deliverySaleType").addEventListener("change", toggleDeliveryDueDateVisibility);
    document.getElementById("deliveryClientId").addEventListener("change", function () {
    updateDeliveryTotals();

    updatePaymentModeOptions(
        "deliveryClientId",
        "deliveryPaymentMode",
        "deliveryOtherPaymentGroup"
    );

    // Auto-suggestion du vendeur assigné au client (PARTIE 12) — uniquement à la création,
    // ou si aucun vendeur n'est déjà sélectionné manuellement.
    const client = allClients.find(c => c.id === parseInt(this.value));
    if (!document.getElementById("deliveryNoteId").value || !document.getElementById("deliverySellerId").value) {
        document.getElementById("deliverySellerId").value = (client && client.seller_id) ? client.seller_id : "";
    }

    // Afficher/masquer le choix du nom réel / alias
    const choiceGroup = document.getElementById("deliveryClientNameChoiceGroup");

    if (client && client.alias && client.alias.trim()) {
        choiceGroup.style.display = "block";

        const realRadio = document.querySelector(
            'input[name="deliveryNameChoice"][value="real"]'
        );

        if (realRadio) {
            realRadio.checked = true;
        }
    } else {
        choiceGroup.style.display = "none";
    }
});
    document.getElementById("deliveryPaymentMode").addEventListener("change", function () {
        document.getElementById("deliveryOtherPaymentGroup").style.display = this.value === "Autre" ? "block" : "none";
    });

    // Factures
    document.getElementById("btnAddInvoice").addEventListener("click", () => openInvoiceModal());
    document.getElementById("btnExportInvoices").addEventListener("click", exportInvoices);
    document.getElementById("formInvoice").addEventListener("submit", saveInvoice);
    document.getElementById("btnAddInvoiceItem").addEventListener("click", addInvoiceItem);
    document.getElementById("invoiceSearch").addEventListener("input", renderInvoicesTable);
    document.getElementById("invoiceFilterClient").addEventListener("change", renderInvoicesTable);
    document.getElementById("invoiceFilterStatus").addEventListener("change", renderInvoicesTable);
    document.getElementById("invoiceClientId").addEventListener("change", function () {
        updateInvoiceTotals();
        updatePaymentModeOptions("invoiceClientId", "invoicePaymentMode", "invoiceOtherPaymentGroup");
    });
    document.getElementById("invoicePaymentMode").addEventListener("change", function () {
        document.getElementById("invoiceOtherPaymentGroup").style.display = this.value === "Autre" ? "block" : "none";
    });

    // Bons de Retour
    document.getElementById("btnAddReturnNote").addEventListener("click", () => openReturnModal());
    document.getElementById("formReturnNote").addEventListener("submit", saveReturnNote);
    document.getElementById("btnAddReturnItem").addEventListener("click", addReturnItem);
    document.getElementById("returnSearch").addEventListener("input", renderReturnNotesTable);
    document.getElementById("returnFilterClient").addEventListener("change", renderReturnNotesTable);

    // Bons de Charge
    document.getElementById("btnAddProductionOrder").addEventListener("click", () => openProductionModal());
    document.getElementById("formProductionOrder").addEventListener("submit", saveProductionOrder);
    document.getElementById("btnAddPoLine").addEventListener("click", addPoLine);
    document.getElementById("poSearch").addEventListener("input", renderProductionOrdersTable);
    document.getElementById("poFilterStatus").addEventListener("change", renderProductionOrdersTable);

    // Bons de Commande - Achats
    document.getElementById("btnAddPurchaseOrder").addEventListener("click", () => openPurchaseModal());
    document.getElementById("formPurchaseOrder").addEventListener("submit", savePurchaseOrder);
    document.getElementById("btnAddPurchaseItem").addEventListener("click", addPurchaseItem);
    document.getElementById("poPurchaseSearch").addEventListener("input", renderPurchaseOrdersTable);
    document.getElementById("poPurchaseFilterSupplier").addEventListener("change", renderPurchaseOrdersTable);
    document.getElementById("btnQuickAddRaw").addEventListener("click", () => openRawModal());

    // Bons de Commande - Ventes
    document.getElementById("btnAddSalesOrder").addEventListener("click", () => openSalesModal());
    document.getElementById("formSalesOrder").addEventListener("submit", saveSalesOrder);
    document.getElementById("btnAddSalesItem").addEventListener("click", addSalesItem);
    document.getElementById("salesSearch").addEventListener("input", renderSalesOrdersTable);
    document.getElementById("salesFilterClient").addEventListener("change", renderSalesOrdersTable);
    document.getElementById("salesFilterStatus").addEventListener("change", renderSalesOrdersTable);

    // Sub-navigation for Bon de Commande
    // Recharge et affiche immédiatement le contenu à chaque clic, pour garantir un affichage
    // instantané sans avoir besoin de recliquer sur "Bon de Commande".
    document.getElementById("btnSubsectionAchats").addEventListener("click", function() {
        document.getElementById("achatsSubsection").style.display = "block";
        document.getElementById("ventesSubsection").style.display = "none";
        document.getElementById("btnSubsectionAchats").classList.add("active");
        document.getElementById("btnSubsectionVentes").classList.remove("active");
        loadPurchaseOrders();
    });
    document.getElementById("btnSubsectionVentes").addEventListener("click", function() {
        document.getElementById("achatsSubsection").style.display = "none";
        document.getElementById("ventesSubsection").style.display = "block";
        document.getElementById("btnSubsectionAchats").classList.remove("active");
        document.getElementById("btnSubsectionVentes").classList.add("active");
        loadSalesOrders();
    });

    // Clients
    document.getElementById("btnAddClient").addEventListener("click", () => openClientModal());
    document.getElementById("formClient").addEventListener("submit", saveClient);
    document.getElementById("clientSearch").addEventListener("input", renderClientsTable);

    // Fournisseurs
    document.getElementById("btnAddSupplier").addEventListener("click", () => openSupplierModal());
    document.getElementById("formSupplier").addEventListener("submit", saveSupplier);
    document.getElementById("supplierSearch").addEventListener("input", renderSuppliersTable);

    // Salaires
    document.getElementById("btnAddEmployee").addEventListener("click", () => openEmployeeModal());
    document.getElementById("formEmployee").addEventListener("submit", saveEmployee);
    document.getElementById("btnAddSalaryRecord").addEventListener("click", () => openSalaryRecordModal());
    document.getElementById("formSalaryRecord").addEventListener("submit", saveSalaryRecord);
    document.getElementById("btnFilterSalaries").addEventListener("click", loadWorkHours);
    document.getElementById("btnRefreshPayroll").addEventListener("click", loadEmployeePayroll);
    document.getElementById("formEmployeePremium").addEventListener("submit", saveEmployeePremium);

    // Vendeurs
    document.getElementById("btnAddSeller").addEventListener("click", () => openSellerModal());
    document.getElementById("formSeller").addEventListener("submit", saveSeller);
    document.getElementById("btnRefreshSellersPayroll").addEventListener("click", loadSellersPayroll);
    document.getElementById("formSellerPremium").addEventListener("submit", saveSellerPremium);

    // Charges & Dépenses
    document.getElementById("btnAddExpense").addEventListener("click", () => openExpenseModal());
    document.getElementById("formExpense").addEventListener("submit", saveExpense);
    document.getElementById("expenseCategory").addEventListener("change", updateExpenseDescriptionUI);
    document.getElementById("btnRefreshExpenses").addEventListener("click", loadExpenses);

    // Utilisateurs
    document.getElementById("btnAddUser").addEventListener("click", () => openUserModal());
    document.getElementById("formUser").addEventListener("submit", saveUser);
    document.getElementById("userRole").addEventListener("change", toggleUserPermissionsVisibility);
    document.getElementById("productStatsSearch").addEventListener("input", renderProductStatsTable);

    // Dashboard
    document.getElementById("btnFilterCA").addEventListener("click", () => {
        loadDashboard(document.getElementById("caStart").value, document.getElementById("caEnd").value);
    });
    document.getElementById("btnRefreshDashboardMonth").addEventListener("click", () => loadDashboard());
    document.getElementById("btnRefreshSalesRecap").addEventListener("click", loadSalesRecap);
    document.getElementById("btnRefreshSettlements").addEventListener("click", loadSettlements);
    ["settlementStart","settlementEnd","settlementClientFilter","settlementSaleType","settlementModeFilter","settlementStatusFilter","settlementSellerFilter"].forEach(id => document.getElementById(id).addEventListener("change", loadSettlements));

    // Historique de Stock
    document.getElementById("btnFilterHistory").addEventListener("click", loadStockHistory);
    document.getElementById("btnFilterAuditLog").addEventListener("click", loadAuditLog);
    document.getElementById("btnExportAuditLog").addEventListener("click", exportAuditLog);
    document.getElementById("btnExportHistory").addEventListener("click", exportStockHistory);
    document.getElementById("btnExportSalesRecap").addEventListener("click", exportSalesRecap);
    document.getElementById("btnExportSettlements").addEventListener("click", exportSettlements);

    // Export CSV
    document.getElementById("btnExportProducts").addEventListener("click", exportProducts);
    document.getElementById("btnExportRaw").addEventListener("click", exportRawMaterials);

    // PHASE 3C : Administration Système
    document.getElementById("btnRunBackupNow").addEventListener("click", runBackupNow);
    document.getElementById("btnRunIntegrityCheck").addEventListener("click", runIntegrityCheck);
    document.getElementById("btnRunHealthCheck").addEventListener("click", runHealthCheck);
    document.getElementById("btnCreateClosing").addEventListener("click", createMonthlyClosing);
}

// ─────────────────────────────────────────────
// Historique de Stock
// ─────────────────────────────────────────────
async function loadStockHistory() {
    const params = [];
    const search = document.getElementById("historySearch").value;
    const type = document.getElementById("historyFilterType").value;
    const start = document.getElementById("historyDateStart").value;
    const end = document.getElementById("historyDateEnd").value;
    if (search) params.push("search=" + encodeURIComponent(search));
    if (type) params.push("type=" + type);
    if (start) params.push("date_start=" + start);
    if (end) params.push("date_end=" + end);
    const page = _paginationState["stock_history"] || 1;
    const pageSize = _serverPageSize["stock_history"] || 50;
    params.push("page=" + page, "page_size=" + pageSize);
    const st = _sortState["stock_history"];
    if (st) params.push("sort_field=" + st.field, "sort_dir=" + st.dir);
    let url = "/api/stock_history?" + params.join("&");
    const data = await apiGet(url);
    if (!data || !data.success) return;
    renderStockHistoryTable(data.movements, data.pagination);
}

function renderStockHistoryTable(movements, pagination) {
    const rowFn = (m) => {
        const [datePart, timePart] = (m.created_at || "").split(" ");
        return `
        <tr>
            <td>${formatDate(datePart)}</td>
            <td>${timePart || "-"}</td>
            <td>${escapeHtml(m.created_by || "-")}</td>
            <td>${escapeHtml(m.product_name)}</td>
            <td>${escapeHtml(m.product_code)}</td>
            <td>${m.type === "in" ? "📥 Entrée" : "📤 Sortie"}</td>
            <td>${formatMoney(m.quantity)}</td>
            <td>${m.quantity_before !== null && m.quantity_before !== undefined ? formatMoney(m.quantity_before) : "-"}</td>
            <td>${m.quantity_after !== null && m.quantity_after !== undefined ? formatMoney(m.quantity_after) : "-"}</td>
            <td>${escapeHtml(m.reason || "-")}</td>
        </tr>`;
    };
    const tbody = document.getElementById("stockHistoryBody");
    tbody.innerHTML = movements.map(rowFn).join("") || `<tr><td colspan="10" class="empty-state">Aucun mouvement</td></tr>`;
    if (pagination) _renderServerPaginationFooter("stock_history", tbody, pagination, loadStockHistory);
}

// ─────────────────────────────────────────────
// Journal d'Audit (admin uniquement)
// ─────────────────────────────────────────────
const AUDIT_ACTION_LABELS = {
    CREATE_RECIPE: "Création recette", UPDATE_RECIPE: "Modification recette", DELETE_RECIPE: "Suppression recette",
    CREATE_PRODUCTION: "Création production", SAVE_TRACE_SHEET: "Fiche traçabilité enregistrée", VALIDATE_TRACE_SHEET: "Fiche traçabilité validée", CREATE_TRACE_FAMILY: "Famille de fiche créée", UPDATE_TRACE_FAMILY: "Famille de fiche modifiée", SET_PRODUCT_TRACE_FAMILY: "Famille de fiche produit", VALIDATE_PRODUCTION: "Validation production", CANCEL_PRODUCTION: "Annulation production",
    STOCK_ADJUSTMENT_APPROVED: "Ajustement approuvé", STOCK_ADJUSTMENT_REJECTED: "Ajustement rejeté",
    CREATE_USER: "Création utilisateur", UPDATE_USER: "Modification utilisateur", DELETE_USER: "Suppression utilisateur",
};
async function loadAuditLog() {
    const search = document.getElementById("auditLogSearch").value;
    const params = [];
    if (search) params.push("search=" + encodeURIComponent(search));
    const page = _paginationState["audit_log"] || 1;
    const pageSize = _serverPageSize["audit_log"] || 50;
    params.push("page=" + page, "page_size=" + pageSize);
    const st = _sortState["audit_log"];
    if (st) params.push("sort_field=" + st.field, "sort_dir=" + st.dir);
    const url = "/api/audit_log?" + params.join("&");
    const data = await apiGet(url);
    if (!data || !data.success) return;
    renderAuditLogTable(data.entries, data.pagination);
}
function renderAuditLogTable(entries, pagination) {
    const rowFn = (a) => {
        const [datePart, timePart] = (a.created_at || "").split(" ");
        return `
        <tr>
            <td>${formatDate(datePart)} ${timePart || ""}</td>
            <td>${escapeHtml(a.username || "-")}</td>
            <td>${escapeHtml(AUDIT_ACTION_LABELS[a.action] || a.action)}</td>
            <td>${escapeHtml(a.entity_type)}${a.entity_id ? " #" + a.entity_id : ""}</td>
            <td>${escapeHtml(a.details || "-")}</td>
        </tr>`;
    };
    const tbody = document.getElementById("auditLogBody");
    tbody.innerHTML = entries.map(rowFn).join("") || `<tr><td colspan="5" class="empty-state">Aucune entrée</td></tr>`;
    if (pagination) _renderServerPaginationFooter("audit_log", tbody, pagination, loadAuditLog);
}

// ─────────────────────────────────────────────
// PHASE 3C : Administration Système (backups, restore, intégrité, sessions, clôture)
// ─────────────────────────────────────────────
async function loadAdminTools() {
    await Promise.all([loadBackupsList(), loadActiveSessions(), loadMonthlyClosings(), currentRole === "admin" ? loadTwoFactorStatus() : Promise.resolve()]);
}

// ─────────────────────────────────────────────
// PHASE 3C / §21 : gestion de la 2FA (mon propre compte admin uniquement)
// ─────────────────────────────────────────────
async function loadTwoFactorStatus() {
    const area = document.getElementById("twoFactorStatusArea");
    if (!area) return;
    const data = await apiGet("/api/2fa/status");
    if (!data || !data.success) { area.innerHTML = ""; return; }
    if (data.enabled) {
        area.innerHTML = `
            <p style="color:#1a472a;font-weight:600;">✅ 2FA activée sur ce compte.</p>
            <div class="form-group" style="max-width:300px;">
                <label>Mot de passe (pour désactiver)</label>
                <input type="password" id="disable2faPassword">
            </div>
            <button class="btn btn-danger" onclick="disableTwoFactor()">Désactiver la 2FA</button>
        `;
    } else {
        area.innerHTML = `<button class="btn btn-primary" onclick="startTwoFactorSetup()">Activer la 2FA</button>`;
    }
}

async function startTwoFactorSetup() {
    const data = await apiPost("/api/2fa/setup");
    if (!data || !data.success) { showToast((data && data.error) || "Erreur", "error"); return; }
    const area = document.getElementById("twoFactorStatusArea");
    area.innerHTML = `
        <p>Scannez ce QR code avec votre application d'authentification :</p>
        <img src="data:image/png;base64,${data.qr_code_png_base64}" alt="QR code 2FA" style="max-width:200px;border:1px solid #ddd;border-radius:8px;">
        <p style="font-size:12px;color:#888;">Ou entrez ce code manuellement : <code>${escapeHtml(data.secret)}</code></p>
        <div class="form-group" style="max-width:300px;">
            <label>Code de vérification (6 chiffres)</label>
            <input type="text" id="enable2faCode" inputmode="numeric" placeholder="123456">
        </div>
        <button class="btn btn-primary" onclick="confirmTwoFactorEnable()">Confirmer et activer</button>
    `;
}

async function confirmTwoFactorEnable() {
    const code = document.getElementById("enable2faCode").value.trim();
    const data = await apiPost("/api/2fa/enable", { code });
    if (!data || !data.success) { showToast((data && data.error) || "Code invalide", "error"); return; }
    const area = document.getElementById("twoFactorStatusArea");
    area.innerHTML = `
        <p style="color:#1a472a;font-weight:600;">✅ 2FA activée.</p>
        <p style="color:#c33;font-weight:600;">Notez ces codes de récupération — ils ne seront plus jamais affichés :</p>
        <ul style="font-family:monospace;">${data.recovery_codes.map(c => `<li>${escapeHtml(c)}</li>`).join("")}</ul>
        <button class="btn btn-secondary" onclick="loadTwoFactorStatus()">J'ai noté mes codes</button>
    `;
    showToast("2FA activée");
}

async function disableTwoFactor() {
    const password = document.getElementById("disable2faPassword").value;
    if (!password) { showToast("Mot de passe requis", "error"); return; }
    if (!confirm("Désactiver la 2FA sur ce compte admin ?")) return;
    const data = await apiPost("/api/2fa/disable", { password });
    if (data && data.success) { showToast("2FA désactivée"); await loadTwoFactorStatus(); }
    else showToast((data && data.error) || "Erreur", "error");
}

function formatBytes(bytes) {
    if (!bytes) return "0 o";
    const units = ["o", "Ko", "Mo", "Go"];
    let i = 0, val = bytes;
    while (val >= 1024 && i < units.length - 1) { val /= 1024; i++; }
    return val.toFixed(1) + " " + units[i];
}

async function loadBackupsList() {
    const data = await apiGet("/api/admin/backups");
    if (!data || !data.success) return;
    document.getElementById("lastBackupInfo").textContent = data.last_backup
        ? `Dernière sauvegarde : ${data.last_backup} — rétention : ${data.retention_count} copies`
        : "Aucune sauvegarde trouvée pour le moment.";
    const tbody = document.getElementById("backupsListBody");
    tbody.innerHTML = data.backups.slice(0, 15).map(b => `
        <tr>
            <td>${escapeHtml(b.filename)}</td>
            <td>${escapeHtml(b.created_at)}</td>
            <td>${formatBytes(b.size_bytes)}</td>
            <td>${currentRole === "admin" ? `<button class="btn btn-sm btn-warning" onclick="restoreFromBackup('${escapeHtml(b.filename)}')">Restaurer</button>` : ""}</td>
        </tr>
    `).join("") || `<tr><td colspan="4" class="empty-state">Aucune sauvegarde</td></tr>`;
}

async function runBackupNow() {
    const btn = document.getElementById("btnRunBackupNow");
    btn.disabled = true;
    const data = await apiPost("/api/admin/backups/run", { idempotency_key: "backup-" + Date.now() });
    btn.disabled = false;
    if (data && data.success) { showToast("Backup créé : " + data.filename); await loadBackupsList(); }
    else showToast((data && data.error) || "Erreur", "error");
}

async function restoreFromBackup(filename) {
    if (!confirm(`ATTENTION : restaurer "${filename}" remplacera TOUTES les données actuelles par celles de ce backup. Un backup de sécurité de l'état actuel sera créé automatiquement avant. Continuer ?`)) return;
    if (!confirm("Confirmation finale : cette action est irréversible pour les données créées après ce backup. Continuer ?")) return;
    const data = await apiPost("/api/admin/restore", { filename, confirm: true });
    if (data && data.success) {
        showToast("Base restaurée avec succès. Rechargement...");
        setTimeout(() => window.location.reload(), 1500);
    } else {
        showToast((data && data.error) || "Erreur lors de la restauration", "error");
    }
}

async function runIntegrityCheck() {
    const btn = document.getElementById("btnRunIntegrityCheck");
    const resultDiv = document.getElementById("integrityCheckResult");
    btn.disabled = true;
    resultDiv.innerHTML = "Vérification en cours...";
    const data = await apiGet("/api/admin/integrity_check");
    btn.disabled = false;
    if (!data || !data.success) { resultDiv.innerHTML = "Erreur lors de la vérification"; return; }
    const badge = { OK: "✅", WARNING: "⚠️", ERROR: "❌" }[data.overall] || "";
    resultDiv.innerHTML = `<p><strong>${badge} Résultat global : ${data.overall}</strong></p>` +
        `<ul style="font-size:13px;">` +
        data.checks.map(c => `<li>${{ OK: "✅", WARNING: "⚠️", ERROR: "❌" }[c.level]} ${escapeHtml(c.message)}</li>`).join("") +
        `</ul>`;
}

async function runHealthCheck() {
    const resultDiv = document.getElementById("healthCheckResult");
    resultDiv.innerHTML = "Vérification en cours...";
    const data = await apiGet("/api/health");
    if (!data) { resultDiv.innerHTML = "Erreur"; return; }
    const badge = { OK: "✅", WARNING: "⚠️", ERROR: "❌" }[data.status] || "";
    resultDiv.innerHTML = `<p><strong>${badge} Statut : ${data.status}</strong></p>` +
        `<ul style="font-size:13px;">` +
        Object.entries(data.checks).map(([k, v]) => `<li>${escapeHtml(k)} : ${escapeHtml(String(v))}</li>`).join("") +
        `</ul>`;
}

async function loadActiveSessions() {
    const data = await apiGet("/api/admin/sessions");
    if (!data || !data.success) return;
    const tbody = document.getElementById("activeSessionsBody");
    tbody.innerHTML = data.sessions.map(s => `
        <tr>
            <td>${escapeHtml(s.username)}</td>
            <td>${escapeHtml(s.ip_address || "-")}</td>
            <td>${escapeHtml(s.last_activity)}</td>
            <td><button class="btn btn-sm btn-danger" onclick="revokeSession(${s.id})">Déconnecter</button></td>
        </tr>
    `).join("") || `<tr><td colspan="4" class="empty-state">Aucune session active</td></tr>`;
}

async function revokeSession(sessionId) {
    if (!confirm("Déconnecter cette session ?")) return;
    const data = await apiPost(`/api/admin/sessions/${sessionId}/revoke`);
    if (data && data.success) { showToast("Session déconnectée"); await loadActiveSessions(); }
    else showToast((data && data.error) || "Erreur", "error");
}

async function loadMonthlyClosings() {
    const data = await apiGet("/api/admin/monthly_closings");
    if (!data || !data.success) return;
    const tbody = document.getElementById("monthlyClosingsBody");
    tbody.innerHTML = data.closings.map(c => `
        <tr>
            <td>${escapeHtml(c.period)}</td>
            <td>${formatMoney(c.revenue)} DH</td>
            <td>${formatMoney(c.result)} DH</td>
            <td>${escapeHtml(c.closed_by || "-")}</td>
        </tr>
    `).join("") || `<tr><td colspan="4" class="empty-state">Aucune clôture</td></tr>`;
}

async function createMonthlyClosing() {
    const period = document.getElementById("closingPeriodInput").value;
    if (!period) { showToast("Sélectionnez une période", "error"); return; }
    if (!confirm(`Clôturer la période ${period} ? Un instantané financier sera enregistré (ceci n'empêche pas les opérations du mois suivant).`)) return;
    const data = await apiPost("/api/admin/monthly_closings", { period });
    if (data && data.success) { showToast(`Période ${period} clôturée`); await loadMonthlyClosings(); }
    else showToast((data && data.error) || "Erreur", "error");
}




// ─────────────────────────────────────────────
// Export Excel (.xlsx réel, via SheetJS)
// ─────────────────────────────────────────────
// Un vrai classeur .xlsx plutôt qu'un CSV : plus d'accents mal encodés (Ã©, Ã´...)
// à l'ouverture, et les colonnes s'ouvrent déjà assez larges pour afficher tout le
// texte au lieu d'être tronqué — pas besoin d'ajuster la largeur à la main dans Excel.
function exportTableToCSV(filename, headers, rows) {
    const xlsxFilename = filename.replace(/\.csv$/i, ".xlsx");
    const sheetData = [headers, ...rows];
    const worksheet = XLSX.utils.aoa_to_sheet(sheetData);

    // Largeur de chaque colonne = longueur du plus long contenu (en-tête compris),
    // avec une marge confortable et un plancher/plafond raisonnables.
    worksheet["!cols"] = headers.map((header, colIndex) => {
        let maxLen = String(header ?? "").length;
        rows.forEach(row => {
            const cell = row[colIndex];
            const cellLen = cell === undefined || cell === null ? 0 : String(cell).length;
            if (cellLen > maxLen) maxLen = cellLen;
        });
        return { wch: Math.max(10, Math.min(maxLen + 4, 60)) };
    });

    const workbook = XLSX.utils.book_new();
    XLSX.utils.book_append_sheet(workbook, worksheet, "Export");
    XLSX.writeFile(workbook, xlsxFilename);
}

function exportProducts() {
    const list = allProducts.filter(p => p.type === "finished");
    exportTableToCSV("produits_finis.csv",
        ["Code", "Nom", "Prix", "Stock reel", "Reserve", "Disponible", "Conditionnement", "Seuil"],
        list.map(p => [p.product_code, p.name, p.unit_price, p.quantity, p.reserved_quantity || 0, p.available_quantity, p.packaging, p.low_stock_threshold])
    );
}
function exportRawMaterials() {
    const list = allProducts.filter(p => p.type === "raw");
    exportTableToCSV("matieres_premieres.csv",
        ["Code", "Nom", "Categorie", "Unite", "Quantite", "Seuil"],
        list.map(p => [p.product_code, p.name, p.category, p.unit, p.quantity, p.low_stock_threshold])
    );
}
function exportSalesRecap() {
    const rows = Array.from(document.querySelectorAll("#salesRecapBody tr")).map(tr =>
        Array.from(tr.children).map(td => td.textContent.trim())
    );
    exportTableToCSV("recap_ventes_par_client.csv",
        ["Client", "Total ventes", "Nombre de BL", "Total payé", "Reste à payer", "Dernière commande"], rows);
}
function exportSettlements() {
    const rows = Array.from(document.querySelectorAll("#settlementsBody tr")).map(tr =>
        Array.from(tr.children).slice(0, -1).map(td => td.textContent.trim())  // exclut la colonne Actions
    );
    exportTableToCSV("etat_des_reglements.csv",
        ["Date", "Client", "BL", "Vendeur", "Type de vente", "Montant", "Mode de règlement", "Payé", "Reste", "État"], rows);
}
async function exportStockHistory() {
    const data = await apiGet("/api/stock_history?export=1");
    if (!data || !data.success) return;
    const rows = data.movements.map(m => {
        const [datePart, timePart] = (m.created_at || "").split(" ");
        return [formatDate(datePart), timePart || "-", m.created_by || "-", m.product_name, m.product_code,
                m.type === "in" ? "Entrée" : "Sortie", m.quantity,
                m.quantity_before ?? "-", m.quantity_after ?? "-", m.reason || "-"];
    });
    exportTableToCSV("historique_stock.csv",
        ["Date", "Heure", "Utilisateur", "Produit", "Code", "Type", "Quantite", "Initial", "Final", "Motif"], rows);
}
function exportInvoices() {
    const search = (document.getElementById("invoiceSearch").value || "").toLowerCase();
    const clientFilter = document.getElementById("invoiceFilterClient").value;
    const statusFilter = document.getElementById("invoiceFilterStatus").value;
    let list = allInvoices.slice();
    if (search) list = list.filter(n => n.number.toLowerCase().includes(search) || n.client_name.toLowerCase().includes(search));
    if (clientFilter) list = list.filter(n => String(n.client_id) === clientFilter);
    if (statusFilter) list = list.filter(n => n.status === statusFilter);
    const rows = list.map(n => [n.number, n.client_name, formatDate(n.date), n.ht, n.tva, n.ttc, n.status]);
    exportTableToCSV("factures.csv",
        ["N°", "Client", "Date", "HT", "TVA", "TTC", "Statut"], rows);
}
async function exportAuditLog() {
    const data = await apiGet("/api/audit_log?export=1");
    if (!data || !data.success) return;
    const rows = data.entries.map(a => {
        const [datePart, timePart] = (a.created_at || "").split(" ");
        return [`${formatDate(datePart)} ${timePart || ""}`, a.username || "-",
                AUDIT_ACTION_LABELS[a.action] || a.action, `${a.entity_type}${a.entity_id ? " #" + a.entity_id : ""}`, a.details || "-"];
    });
    exportTableToCSV("journal_audit.csv",
        ["Date/Heure", "Utilisateur", "Action", "Objet", "Détails"], rows);
}
// ─────────────────────────────────────────────
// Demandes de modification de stock (Worker → Admin/Administration)
// ─────────────────────────────────────────────
async function refreshPendingRequestsBadge() {
    const data = await apiGet("/api/stock_requests");
    if (!data || !data.success) return;
    const pending = data.requests.filter(r => r.status === "pending");
    const badge = document.getElementById("pendingRequestsBadge");
    if (pending.length > 0) {
        badge.textContent = pending.length;
        badge.style.display = "inline-block";
    } else {
        badge.style.display = "none";
    }
}

async function refreshStockAlertBadge() {
    const data = await apiGet("/api/stock_alerts_count");
    if (!data || !data.success) return;
    const badge = document.getElementById("stockAlertBadge");
    if (data.count > 0) {
        badge.textContent = data.count;
        badge.style.display = "inline-block";
    } else {
        badge.style.display = "none";
    }
}

// ─────────────────────────────────────────────
// Phase 4 §5 — Centre de notifications global
// ─────────────────────────────────────────────
const NOTIF_LABELS = {
    dashboard: "Tableau de bord", products: "Produits Finis", raw_materials: "Matières Premières",
    delivery_notes: "Bon de Livraison", invoices: "Facture", settlements: "État des règlements",
};
// ───────── Centre de notifications (persistant) : aperçu 🔔 + page complète « Notifications » ─────────
const NOTIF_PRIORITY_LABEL = { URGENT: "Urgent", ALERTE: "Alerte", INFORMATION: "Information", SUCCES: "Succès", SYSTEME: "Système" };
const NOTIF_TYPE_LABEL = {
    stock_out: "Rupture de stock", stock_low: "Stock faible", bl_not_invoiced: "BL non facturé", payment_late: "Règlement en retard",
    purchase_order_created: "Bon de commande (achat)", sales_order_created: "Bon de commande (vente)", return_note_created: "Bon de retour",
    invoice_created: "Facture", settlement_partial: "Règlement partiel", settlement_complete: "Règlement soldé",
    admin_user_created: "Utilisateur créé", admin_user_updated: "Utilisateur modifié", admin_user_deleted: "Utilisateur supprimé", admin_backup: "Sauvegarde",
    preva_stock_out: "Stock PREVA épuisé", preva_stock_low: "Stock PREVA faible", preva_reste_a_remettre: "Reste à remettre",
    preva_transfert: "Transfert VCF → PREVA", preva_transfert_annule: "Transfert annulé", preva_bon_charge: "Bon de charge", preva_bon_charge_annule: "Bon de charge annulé",
    preva_bl: "Bon de livraison", preva_vente: "Vente CHR", preva_vente_annulee: "Vente CHR annulée", preva_facture: "Facture PREVA", preva_facture_annulee: "Facture PREVA annulée",
    preva_reglement_facture: "Règlement de facture", preva_remise: "Règlement vendeur", preva_remise_annulee: "Règlement vendeur annulé",
};
const NOTIF_ENV_LABEL = { VCF: "VCF", PREVA: "PREVA", SYSTEME: "Système" };
const NC = { page: 1, status: "all", q: "", priority: "", env: "", type: "", period: "", start: "", end: "", items: [], has_more: false, total: 0, types: [], loaded: false };

function notifSetBadge(n) {
    const b = document.getElementById("notifBadgeCount");
    if (!b) return;
    if (n > 0) { b.textContent = n > 99 ? "99+" : n; b.style.display = "flex"; } else { b.style.display = "none"; }
}
function notifAgo(ts) {
    if (!ts) return "";
    const d = new Date(String(ts).replace(" ", "T") + "Z");
    const s = Math.max(0, Math.round((Date.now() - d.getTime()) / 1000));
    if (s < 60) return "À l'instant";
    if (s < 3600) return `Il y a ${Math.round(s / 60)} min`;
    if (s < 86400) return `Il y a ${Math.round(s / 3600)} h`;
    if (s < 86400 * 30) return `Il y a ${Math.round(s / 86400)} j`;
    return d.toLocaleDateString("fr-FR");
}
const notifBody = (m) => escapeHtml(m || "").replace(/\n/g, "<br>");

async function loadNotifications() {
    // Aperçu rapide (≈ 8 dernières) : ce n'est PLUS une limite du système, l'historique complet est dans « Notifications ».
    const data = await apiGet("/api/notifications?per_page=8");
    const dd = document.getElementById("notifDropdown");
    if (!data || !data.success) { dd.innerHTML = `<div class="notif-empty">Impossible de charger les notifications</div>`; return; }
    notifSetBadge(data.unread);
    const head = `<div class="notif-dropdown-header">Notifications${data.unread ? ` (${data.unread} non lue${data.unread > 1 ? "s" : ""})` : ""}</div>`;
    const foot = `<div class="notif-footer"><a href="#" onclick="event.preventDefault();openNotificationCenter()">Voir toutes les notifications</a>` +
        (data.unread ? `<a href="#" onclick="event.preventDefault();notifMarkAll()">Tout marquer comme lu</a>` : "") + `</div>`;
    if (!data.items.length) { dd.innerHTML = head + `<div class="notif-empty">Aucune notification pour le moment 👍</div>` + foot; return; }
    dd.innerHTML = head + data.items.map(n => `
        <div class="notif-item ${n.is_read ? "" : "notif-unread"}" onclick="openNotification(${n.id})">
            <span class="notif-icon">${n.icon}</span>
            <div class="notif-text">
                <div class="notif-title">${escapeHtml(n.title)}</div>
                <div class="notif-desc">${escapeHtml(n.desc)}</div>
                <div class="notif-time">${notifAgo(n.created_at)}</div>
            </div>
        </div>`).join("") + foot;
}

async function openNotification(id) {
    document.getElementById("notifDropdown").classList.remove("active");
    const r = await apiPost(`/api/notifications/${id}/open`);
    if (!r || !r.success) { showToast((r && r.error) || "Accès non autorisé", "error"); loadNotifications(); return; }
    notifSetBadge(r.unread);
    const t = r.target || {};
    if (t.env === "PREVA" && window.PREVA && PREVA.goto) PREVA.goto(t.section);
    else if (t.section) {
        if (window.PREVA && PREVA.leave) PREVA.leave();   // retour à l'environnement VCF si on était dans PREVA
        showSection(t.section);
    }
    if (t.env === "VCF" && t.entity_id && ["product", "client", "supplier"].includes(t.entity_type)) setTimeout(() => openSidePanel(t.entity_type, t.entity_id), 250);
    if (document.getElementById("notifications") && document.getElementById("notifications").classList.contains("active")) loadNotificationCenter(false);
}
async function notifMarkAll() {
    const r = await apiPost("/api/notifications/read_all");
    if (r && r.success) { notifSetBadge(r.unread); loadNotifications(); if (NC.loaded && document.getElementById("notifications").classList.contains("active")) loadNotificationCenter(true); }
}
async function notifToggleRead(id, markRead) {
    const r = await apiPost(`/api/notifications/${id}/${markRead ? "read" : "unread"}`);
    if (r && r.success) { notifSetBadge(r.unread); loadNotificationCenter(true); loadNotifications(); }
}
function ensureNotifSection() {
    if (document.getElementById("notifications")) return;
    const s = document.createElement("section");
    s.id = "notifications"; s.className = "section";
    document.querySelector(".main-content").appendChild(s);
}
function openNotificationCenter() {
    document.getElementById("notifDropdown").classList.remove("active");
    if (window.PREVA && PREVA.leave) PREVA.leave();
    showSection("notifications");
}
async function loadNotificationCenter(reset) {
    ensureNotifSection();
    if (reset) { NC.page = 1; NC.items = []; }
    const qs = new URLSearchParams({ page: NC.page, per_page: 20, status: NC.status, q: NC.q, priority: NC.priority, env: NC.env, type: NC.type,
        period: NC.period, start: NC.start, end: NC.end });
    if (reset) qs.set("facets", "1");
    const data = await apiGet("/api/notifications?" + qs.toString());
    if (!data || !data.success) return;
    NC.items = reset ? data.items : NC.items.concat(data.items);
    NC.has_more = data.has_more; NC.total = data.total; NC.unread = data.unread; NC.loaded = true;
    if (data.types) NC.types = data.types;
    notifSetBadge(data.unread);
    renderNotificationCenter();
}
function renderNotificationCenter() {
    const sel = (id, opts, cur) => `<select id="${id}" onchange="notifFilterChange()">` + opts.map(([v, l]) => `<option value="${v}" ${String(cur) === String(v) ? "selected" : ""}>${escapeHtml(l)}</option>`).join("") + `</select>`;
    const keepFocus = document.activeElement && document.activeElement.id === "ncSearch";
    document.getElementById("notifications").innerHTML = `
        <div class="section-header"><h2>Notifications</h2>
            <button class="btn btn-secondary" onclick="notifMarkAll()" ${NC.unread ? "" : "disabled"}>Tout marquer comme lu</button></div>
        <div class="nc-tabs">
            <button class="btn btn-sm ${NC.status === "all" ? "btn-primary" : "btn-secondary"}" onclick="notifSetStatus('all')">Toutes</button>
            <button class="btn btn-sm ${NC.status === "unread" ? "btn-primary" : "btn-secondary"}" onclick="notifSetStatus('unread')">Non lues${NC.unread ? ` (${NC.unread})` : ""}</button>
        </div>
        <div class="nc-filters">
            <input type="search" id="ncSearch" placeholder="Rechercher une notification…" value="${escapeHtml(NC.q)}" oninput="notifSearchInput()">
            ${sel("ncPeriod", [["", "Période : toutes"], ["today", "Aujourd'hui"], ["week", "7 derniers jours"], ["month", "Ce mois"], ["custom", "Personnalisée"]], NC.period)}
            ${NC.period === "custom" ? `<input type="date" id="ncStart" value="${NC.start}" onchange="notifFilterChange()"><input type="date" id="ncEnd" value="${NC.end}" onchange="notifFilterChange()">` : ""}
            ${sel("ncType", [["", "Type : tous"]].concat(NC.types.map(t => [t, NOTIF_TYPE_LABEL[t] || t])), NC.type)}
            ${sel("ncPriority", [["", "Priorité : toutes"]].concat(Object.keys(NOTIF_PRIORITY_LABEL).map(p => [p, NOTIF_PRIORITY_LABEL[p]])), NC.priority)}
            ${sel("ncEnv", [["", "Module : tous"], ["VCF", "VCF"], ["PREVA", "PREVA"], ["SYSTEME", "Système"]], NC.env)}
        </div>
        <div class="nc-count">${NC.total} notification${NC.total > 1 ? "s" : ""}</div>
        <div class="nc-list">${NC.items.length ? NC.items.map(n => `
            <div class="nc-item ${n.is_read ? "" : "notif-unread"} nc-${n.priority}">
                <span class="notif-icon">${n.icon}</span>
                <div class="nc-main">
                    <div class="notif-title">${escapeHtml(n.title)} <span class="nc-tag">${escapeHtml(NOTIF_PRIORITY_LABEL[n.priority] || n.priority)}</span><span class="nc-tag">${escapeHtml(NOTIF_ENV_LABEL[n.env] || n.env)}</span></div>
                    <div class="notif-desc">${notifBody(n.message)}</div>
                    <div class="notif-time">${notifAgo(n.created_at)}</div>
                </div>
                <div class="nc-actions">
                    <button class="btn btn-sm btn-primary" onclick="openNotification(${n.id})">Ouvrir →</button>
                    <button class="btn btn-sm btn-secondary" onclick="notifToggleRead(${n.id}, ${n.is_read ? "false" : "true"})">${n.is_read ? "Marquer comme non lue" : "Marquer comme lue"}</button>
                </div>
            </div>`).join("") : `<div class="notif-empty">Aucune notification ne correspond.</div>`}</div>
        ${NC.has_more ? `<div style="text-align:center;margin:12px"><button class="btn btn-secondary" onclick="notifMore()">Charger plus</button></div>` : ""}`;
    if (keepFocus) { const i = document.getElementById("ncSearch"); i.focus(); i.setSelectionRange(i.value.length, i.value.length); }
}
let _ncTimer = null;
function notifSearchInput() { clearTimeout(_ncTimer); _ncTimer = setTimeout(() => { NC.q = document.getElementById("ncSearch").value.trim(); loadNotificationCenter(true); }, 300); }
function notifFilterChange() {
    NC.period = document.getElementById("ncPeriod").value; NC.type = document.getElementById("ncType").value;
    NC.priority = document.getElementById("ncPriority").value; NC.env = document.getElementById("ncEnv").value;
    const st = document.getElementById("ncStart"), en = document.getElementById("ncEnd");
    NC.start = st ? st.value : ""; NC.end = en ? en.value : "";
    loadNotificationCenter(true);
}
function notifSetStatus(s) { NC.status = s; loadNotificationCenter(true); }
function notifMore() { NC.page += 1; loadNotificationCenter(false); }

// ─────────────────────────────────────────────
// Phase 4 §6 — Recherche globale instantanée
// ─────────────────────────────────────────────
const GLOBAL_SEARCH_GROUP_LABELS = {
    clients: "Clients", products: "Produits Finis", raw_materials: "Matières Premières",
    suppliers: "Fournisseurs", delivery_notes: "Bons de Livraison", invoices: "Factures", sellers: "Vendeurs",
};
const GLOBAL_SEARCH_INPUT_BY_SECTION = {
    products: "productSearch", raw_materials: "rawSearch", delivery_notes: "deliverySearch",
    invoices: "invoiceSearch", clients: "clientSearch", suppliers: "supplierSearch",
};
async function runGlobalSearch(term) {
    const data = await apiGet(`/api/global_search?q=${encodeURIComponent(term)}`);
    const box = document.getElementById("globalSearchResults");
    if (!data || !data.success) { box.classList.remove("active"); return; }
    const groups = Object.keys(data.results);
    if (!groups.length) {
        box.innerHTML = `<div class="gsr-empty">Aucun résultat trouvé pour « ${escapeHtml(term)} »</div>`;
        box.classList.add("active");
        return;
    }
    box.innerHTML = groups.map(g => `
        <div class="gsr-group-label">${GLOBAL_SEARCH_GROUP_LABELS[g] || g}</div>
        ${data.results[g].map(item => `
            <div class="gsr-item" onclick='openGlobalSearchResult(${JSON.stringify(g)}, ${JSON.stringify(item)})'>
                <span>${escapeHtml(item.label)}</span>
                <span class="gsr-sub">${escapeHtml(item.sub || "")}</span>
            </div>`).join("")}
    `).join("");
    box.classList.add("active");
}
function openGlobalSearchResult(group, item) {
    document.getElementById("globalSearchResults").classList.remove("active");
    document.getElementById("globalSearchInput").value = "";
    showSection(item.section);
    if (group === "sellers") { setTimeout(() => openSellerDetail(item.id), 250); return; }
    const inputId = GLOBAL_SEARCH_INPUT_BY_SECTION[item.section];
    if (!inputId) return;
    // Réutilise la recherche/filtre déjà existante de chaque section pour faire
    // remonter directement l'élément trouvé dans son tableau (aucune duplication de logique).
    setTimeout(() => {
        const input = document.getElementById(inputId);
        if (!input) return;
        input.value = item.label;
        input.dispatchEvent(new Event("input"));
    }, 150);
    // Phase 4 §9 : ouvre le panneau latéral d'aperçu rapide (sans quitter la page)
    // plutôt que le formulaire d'édition complet.
    if (group === "clients") setTimeout(() => openSidePanel("client", item.id), 250);
    else if (group === "suppliers") setTimeout(() => openSidePanel("supplier", item.id), 250);
    else if (group === "products" || group === "raw_materials") setTimeout(() => openSidePanel("product", item.id), 250);
}


async function loadStockRequests() {
    const data = await apiGet("/api/stock_requests");
    if (!data || !data.success) return;
    renderStockRequestsTable(data.requests);
    refreshPendingRequestsBadge();
}

function renderStockRequestsTable(requests) {
    document.getElementById("stockRequestsBody").innerHTML = requests.map(r => `
        <tr>
            <td>${r.requested_at ? r.requested_at.split(" ")[0] : "-"}</td>
            <td>${escapeHtml(r.requested_by || "-")}</td>
            <td>${escapeHtml(r.product_name)}</td>
            <td>${escapeHtml(r.product_code)}</td>
            <td>${r.delta > 0 ? "+" : ""}${formatMoney(r.delta)}</td>
            <td>${escapeHtml(r.reason || "-")}</td>
            <td>${r.status === "pending" ? '<span class="badge badge-low">En attente</span>' : r.status === "approved" ? '<span class="badge badge-ok">Approuvée</span>' : '<span class="badge badge-out">Rejetée</span>'}</td>
            <td>${escapeHtml(r.reviewed_by || "-")}</td>
            <td class="actions-cell">
                ${r.status === "pending" ? `
                    <button class="btn btn-sm btn-success" onclick="approveStockRequest(${r.id})">Approuver</button>
                    <button class="btn btn-sm btn-danger" onclick="rejectStockRequest(${r.id})">Rejeter</button>
                ` : "-"}
            </td>
        </tr>
    `).join("") || `<tr><td colspan="9" class="empty-state">Aucune demande</td></tr>`;
}

async function approveStockRequest(id) {
    if (!confirm("Approuver cette demande ? Le stock sera mis à jour immédiatement.")) return;
    const data = await apiPost(`/api/stock_requests/${id}/approve`);
    if (data && data.success) {
        showToast("Demande approuvée, stock mis à jour");
        await loadStockRequests();
        await loadProducts();
    } else {
        showToast((data && data.error) || "Erreur", "error");
    }
}

async function rejectStockRequest(id) {
    if (!confirm("Rejeter cette demande ?")) return;
    const data = await apiPost(`/api/stock_requests/${id}/reject`);
    if (data && data.success) { showToast("Demande rejetée"); await loadStockRequests(); }
    else showToast((data && data.error) || "Erreur", "error");
}

// ─────────────────────────────────────────────
// Notes de recette (visibles admin/administration, ajout par tous les rôles ayant accès Production)
// ─────────────────────────────────────────────
async function loadRecipeNotesSection(recipeId) {
    const container = document.getElementById("recipeNotesSection");
    if (!container) return;
    let notesHtml = "";
    if (currentRole === "admin" || currentRole === "administration") {
        const data = await apiGet(`/api/recipes/${recipeId}/notes`);
        if (data && data.success) {
            notesHtml = data.notes.length ? data.notes.map(n => `
                <div style="padding:8px;border-bottom:1px dashed #ddd;font-size:12px;">
                    <strong>${escapeHtml(n.created_by)}</strong> — ${n.created_at ? n.created_at.split(" ")[0] : ""}<br>${escapeHtml(n.note)}
                </div>
            `).join("") : `<p class="empty-state">Aucune note</p>`;
        }
    } else {
        notesHtml = `<p class="empty-state">Notes visibles par l'administration uniquement</p>`;
    }
    container.innerHTML = `
        <h4 style="margin-top:15px;">Notes</h4>
        <div style="max-height:200px;overflow-y:auto;border:1px solid #eee;border-radius:6px;">${notesHtml}</div>
        <div style="display:flex;gap:8px;margin-top:8px;">
            <input type="text" id="newRecipeNoteInput" placeholder="Ajouter une note (ex: ingrédient manquant, problème machine...)" style="flex:1;padding:8px;border:1px solid #ccc;border-radius:6px;">
            <button class="btn btn-sm btn-primary" onclick="submitRecipeNote(${recipeId})">Ajouter</button>
        </div>
    `;
}

async function submitRecipeNote(recipeId) {
    const input = document.getElementById("newRecipeNoteInput");
    const note = input.value.trim();
    if (!note) return;
    const data = await apiPost(`/api/recipes/${recipeId}/notes`, { note });
    if (data && data.success) {
        showToast("Note ajoutée");
        input.value = "";
        loadRecipeNotesSection(recipeId);
    } else {
        showToast((data && data.error) || "Erreur", "error");
    }
}

// ─────────────────────────────────────────────
// Phase 17 — Module Prix (source unique des tarifs VCF)
// ─────────────────────────────────────────────
let pricesState = { page: 1, per: 50, total: 0, q: "" };
let _priceTimer = null;
async function loadPrices(reset) {
    if (reset) pricesState.page = 1;
    pricesState.q = (document.getElementById("priceSearch").value || "").trim();
    const d = await apiGet(`/api/prices?q=${encodeURIComponent(pricesState.q)}&page=${pricesState.page}&per_page=${pricesState.per}`);
    const body = document.getElementById("pricesBody");
    if (!d || !d.success) { body.innerHTML = `<tr><td colspan="6" class="error-state">${escapeHtml((d && d.error) || "Accès refusé")}</td></tr>`; return; }
    pricesState.total = d.total;
    document.getElementById("priceTvaDefault").textContent = d.tva_default;
    const canEdit = currentRole === "admin" || (currentRole === "administration" && currentPermissions.includes("prices"));
    body.innerHTML = d.items.map(p => `
        <tr data-pid="${p.id}">
            <td data-label="Code">${escapeHtml(p.product_code)}</td>
            <td data-label="Désignation">${escapeHtml(p.name)}${p.packaging ? ` <small>(${escapeHtml(p.packaging)})</small>` : ""}</td>
            <td data-label="Prix distributeur"><input type="number" inputmode="decimal" step="0.01" min="0" class="line-input price-in" data-f="prix_distributeur" value="${p.prix_distributeur}" ${canEdit ? "" : "disabled"} aria-label="Prix distributeur"></td>
            <td data-label="Prix gros"><input type="number" inputmode="decimal" step="0.01" min="0" class="line-input price-in" data-f="prix_gros" value="${p.prix_gros}" ${canEdit ? "" : "disabled"} aria-label="Prix gros"></td>
            <td data-label="TVA %"><input type="number" inputmode="decimal" step="0.01" min="0" max="100" class="line-input price-in" data-f="tva_rate" value="${p.tva_rate ?? ""}" placeholder="${p.tva_effective}" ${canEdit ? "" : "disabled"} aria-label="TVA"></td>
            <td class="actions-cell">${canEdit ? `<button class="btn btn-sm btn-primary" onclick="savePriceRow(${p.id}, this)">Enregistrer</button>` : ""}</td>
        </tr>`).join("") || `<tr><td colspan="6" class="empty-state">Aucun produit</td></tr>`;
    const pages = Math.max(1, Math.ceil(pricesState.total / pricesState.per));
    document.getElementById("pricesPageInfo").textContent = `Page ${pricesState.page} / ${pages} — ${pricesState.total} produit(s)`;
    document.getElementById("pricesPrev").disabled = pricesState.page <= 1;
    document.getElementById("pricesNext").disabled = pricesState.page >= pages;
}
async function savePriceRow(pid, btn) {
    const tr = btn.closest("tr");
    const val = f => tr.querySelector(`[data-f="${f}"]`).value;
    const body = { prix_distributeur: val("prix_distributeur"), prix_gros: val("prix_gros"), tva_rate: val("tva_rate") };
    btn.disabled = true;
    const d = await apiPut(`/api/prices/${pid}`, body);
    btn.disabled = false;
    if (d && d.success) { showToast("Prix enregistrés"); await loadProducts(); } else showToast((d && d.error) || "Erreur", "error");
}

// ─────────────────────────────────────────────
// Phase 17 — Commandes de PREVA reçues dans Bon de Commande → Ventes
// ─────────────────────────────────────────────
let allInterOrders = [];
const INTER_BADGE = { "En attente de validation": "⏳ ", "Approuvée": "✔ ", "Refusée": "✖ ", "Expédiée": "🚚 ", "Reçue": "✔✔ " };
function interBadge(s) {
    const cls = s === "Refusée" ? "badge-cancelled" : (s === "En attente de validation" ? "badge-draft" : "badge-validated");
    return `<span class="badge ${cls}">${INTER_BADGE[s] || ""}${escapeHtml(s)}</span>`;
}
async function loadInterOrders() {
    const panel = document.getElementById("interOrdersPanel");
    if (!panel) return;
    if (!hasModule("sales_orders")) { panel.style.display = "none"; return; }
    const d = await apiGet("/api/inter_orders");
    if (!d || !d.success) { panel.style.display = "none"; return; }
    allInterOrders = d.orders;
    panel.style.display = allInterOrders.length ? "block" : "none";
    const canAct = currentRole === "admin" || (currentRole === "administration" && currentPermissions.includes("sales_orders"));
    document.getElementById("interOrdersBody").innerHTML = allInterOrders.map(o => `
        <tr>
            <td data-label="N°">${escapeHtml(o.number)}</td>
            <td data-label="Origine"><span class="badge badge-validated">${escapeHtml(o.origin)}</span></td>
            <td data-label="Date">${formatDate(o.date)}</td>
            <td data-label="Produits">${o.lines.map(l => `${escapeHtml(l.product_name)} ×${l.quantity} à ${formatMoney(l.unit_price)}`).join("<br>")}</td>
            <td data-label="Total HT">${formatMoney(o.total_ht)}</td>
            <td data-label="TVA">${o.tva_by_rate.map(b => `${b.rate}% : ${formatMoney(b.tva)}`).join("<br>")}</td>
            <td data-label="Total TTC"><b>${formatMoney(o.total_ttc)}</b></td>
            <td data-label="Statut">${interBadge(o.status)}${o.status === "Refusée" ? `<br><small>Motif : ${escapeHtml(o.refusal_reason || "")}</small>` : ""}${o.decided_by ? `<br><small>${escapeHtml(o.decided_by)} — ${escapeHtml((o.decided_at || "").slice(0, 16))}</small>` : ""}</td>
            <td class="actions-cell">
                <button class="btn btn-sm btn-info" onclick="printInterOrderVcf(${o.id})">Imprimer</button>
                ${canAct && o.status === "En attente de validation" ? `<button class="btn btn-sm btn-success" onclick="interApprove(${o.id})">Approuver</button><button class="btn btn-sm btn-danger" onclick="interRefuse(${o.id})">Refuser</button>` : ""}
                ${canAct && o.status === "Approuvée" ? `<button class="btn btn-sm btn-primary" onclick="interShip(${o.id})">Expédier (sortie stock)</button>` : ""}
            </td>
        </tr>`).join("");
}
async function interApprove(id) {
    const o = allInterOrders.find(x => x.id === id);
    if (!o || !confirm(`Approuver ${o.number} (${formatMoney(o.total_ttc)} TTC) ? Aucun stock ne bouge avant l'expédition.`)) return;
    const d = await apiPost(`/api/inter_orders/${id}/approve`, {});
    if (d && d.success) { showToast("Commande approuvée"); loadInterOrders(); } else showToast((d && d.error) || "Erreur", "error");
}
async function interRefuse(id) {
    const reason = prompt("Motif du refus (obligatoire) :");
    if (reason === null) return;
    if (reason.trim().length < 3) { showToast("Le motif du refus est obligatoire", "error"); return; }
    const d = await apiPost(`/api/inter_orders/${id}/refuse`, { reason });
    if (d && d.success) { showToast("Commande refusée"); loadInterOrders(); } else showToast((d && d.error) || "Erreur", "error");
}
async function interShip(id) {
    const o = allInterOrders.find(x => x.id === id);
    if (!o || !confirm(`Expédier ${o.number} ? Le stock VCF sera diminué une seule fois.`)) return;
    const d = await apiPost(`/api/inter_orders/${id}/ship`, {});
    if (d && d.success) { showToast("Commande expédiée : stock VCF mis à jour"); loadInterOrders(); loadProducts(); } else showToast((d && d.error) || "Erreur", "error");
}
function pVatRows(items) {
    const by = {};
    (items || []).forEach(it => {
        const r = it.tva_rate ?? it.tva_rate_applied ?? 20;
        const ht = _r2(it.ht ?? it.subtotal ?? 0), tva = it.tva ?? it.tva_amount ?? 0;
        (by[r] = by[r] || { ht: 0, tva: 0 }); by[r].ht += ht; by[r].tva += tva;
    });
    return Object.keys(by).sort((a, b) => a - b).map(r => `<tr><td>TVA ${r} %</td><td>${pDH(_r2(by[r].tva))}</td></tr>`).join("");
}
async function printInterOrderVcf(id) {
    const o = allInterOrders.find(x => x.id === id);
    if (!o) return;
    const html = `
        ${COMPANY_HEADER}
        ${pDocBar("Commande PREVA", o.number, "Commande inter-sociétés")}
        <div class="print-info">
            ${pBox("Client", [["Nom", "PREVA Distribution"], ["Origine", o.origin]])}
            ${pBox("Informations", [["Date", formatDate(o.date)], ["Type de prix", o.price_type], ["Statut", o.status]])}
        </div>
        <table class="print-table">
            <thead><tr><th>Désignation</th><th class="n">Quantité</th><th class="n">Prix unitaire HT</th><th class="n">Total HT</th></tr></thead>
            <tbody>${o.lines.map(l => `<tr><td>${escapeHtml(l.product_name)}${l.packaging ? " — " + escapeHtml(l.packaging) : ""}</td><td class="n">${pQty(l.quantity)}</td><td class="n">${pDH(l.unit_price)}</td><td class="n">${pDH(l.ht)}</td></tr>`).join("")}</tbody>
        </table>
        <div class="print-totals"><table>
            <tr><td>Total HT</td><td>${pDH(o.total_ht)}</td></tr>
            ${o.tva_by_rate.map(b => `<tr><td>TVA ${b.rate} %</td><td>${pDH(b.tva)}</td></tr>`).join("")}
            <tr class="total-row"><td>Total TTC</td><td>${pDH(o.total_ttc)}</td></tr>
        </table></div>
        ${pNotes(o.notes)}
        ${pSigs("Signature PREVA", "Responsable VCF")}`;
    openPrintWindow(`Commande PREVA ${o.number}`, html);
}

// ─────────────────────────────────────────────
// Phase 17 — Navigation mobile (menu rétractable) + recherche Prix
// ─────────────────────────────────────────────
document.addEventListener("DOMContentLoaded", () => {
    const nav = document.getElementById("mainNav"), tg = document.getElementById("navToggle");
    if (tg && nav) {
        const setOpen = (open) => { nav.classList.toggle("is-open", open); tg.setAttribute("aria-expanded", open ? "true" : "false"); document.body.classList.toggle("nav-open", open); };
        tg.addEventListener("click", () => setOpen(!nav.classList.contains("is-open")));
        // fermeture après sélection d'un module (pas pour l'ouverture d'un sous-menu)
        nav.addEventListener("click", (e) => { const b = e.target.closest(".nav-btn[data-section]"); if (b) setOpen(false); });
        window.addEventListener("resize", () => { if (window.innerWidth > 768) setOpen(false); });
        document.addEventListener("keydown", (e) => { if (e.key === "Escape") setOpen(false); });
    }
    const ps = document.getElementById("priceSearch");
    if (ps) ps.addEventListener("input", () => { clearTimeout(_priceTimer); _priceTimer = setTimeout(() => loadPrices(true), 250); });
    const pp = document.getElementById("pricesPrev"), pn = document.getElementById("pricesNext");
    if (pp) pp.addEventListener("click", () => { if (pricesState.page > 1) { pricesState.page--; loadPrices(false); } });
    if (pn) pn.addEventListener("click", () => { pricesState.page++; loadPrices(false); });
    const pt = document.getElementById("salesPriceType");
    if (pt) pt.addEventListener("change", changeSalesPriceType);
});

// ─────────────────────────────────────────────
// Phase 18 — Composants spéciaux « Vinaigre » / « Eau » dans les recettes (hors stock)
// ─────────────────────────────────────────────
const SPECIAL_DEFS = [{ code: "vinaigre", id: "Vinaigre", label: "Vinaigre" }, { code: "eau", id: "Eau", label: "Eau" }];
function _specEl(def, part) { return document.getElementById("spec" + def.id + part); }
function toggleSpecialFields(def) { _specEl(def, "Fields").hidden = !_specEl(def, "On").checked; }
function fillSpecialComponents(list) {
    SPECIAL_DEFS.forEach(def => {
        const c = (list || []).find(x => x.code === def.code);
        _specEl(def, "On").checked = !!c;
        _specEl(def, "Qty").value = c ? c.quantity : "";
        _specEl(def, "Unit").value = c ? c.unit : "L";
        if (def.code === "vinaigre") _specEl(def, "Deg").value = c && c.degree ? c.degree : "";
        toggleSpecialFields(def);
    });
}
// Retourne la liste des composants ACTIVÉS (désactivé = ni quantité ni envoi) ; null si une saisie est invalide.
function readSpecialComponents() {
    const out = [];
    for (const def of SPECIAL_DEFS) {
        if (!_specEl(def, "On").checked) continue;
        const raw = _specEl(def, "Qty").value.trim().replace(",", ".");
        const qty = Number(raw);
        if (raw === "" || !isFinite(qty) || qty <= 0) { showToast(`${def.label} : saisissez une quantité strictement positive`, "error"); _specEl(def, "Qty").focus(); return null; }
        const c = { code: def.code, enabled: true, quantity: raw, unit: _specEl(def, "Unit").value };
        if (def.code === "vinaigre") c.degree = _specEl(def, "Deg").value.trim();
        out.push(c);
    }
    return out;
}
function specialComponentsBlock(r) {
    const list = r.special_components || [];
    if (!list.length) return "";
    return `<p style="margin-top:12px;"><strong>Composants spéciaux — pour 1 fournée de référence (hors stock)</strong></p>
        <table class="data-table" style="margin-top:6px;">
            <thead><tr><th>Composant</th><th>Quantité</th><th>Unité</th><th>Degré</th></tr></thead>
            <tbody>${list.map(c => `<tr><td>${escapeHtml(c.name)}</td><td>${escapeHtml(String(c.quantity))}</td><td>${escapeHtml(c.unit)}</td><td>${c.code === "vinaigre" && c.degree ? escapeHtml(c.degree) : "—"}</td></tr>`).join("")}</tbody>
        </table>`;
}
document.addEventListener("DOMContentLoaded", () => {
    SPECIAL_DEFS.forEach(def => { const cb = _specEl(def, "On"); if (cb) cb.addEventListener("change", () => toggleSpecialFields(def)); });
});

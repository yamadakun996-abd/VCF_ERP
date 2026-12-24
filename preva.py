# -*- coding: utf-8 -*-
"""
PREVA Distribution — module intégré à l'application V.C.F (Usin10).

Principes :
  * Ajout NON destructif : uniquement des tables `preva_*` (CREATE TABLE IF NOT EXISTS).
    Aucune table VCF n'est supprimée/recréée ; seules deux lectures/écritures ciblées touchent
    VCF : `products.quantity` lors d'un transfert VCF → PREVA (+ journal stock_movements existant).
  * Stocks séparés : products.quantity (VCF)  |  preva_stock (PREVA)  |  preva_stock_vendeur (CHR).
  * Tout mouvement est inscrit dans le grand livre `preva_movements` (jamais modifié :
    une annulation écrit un mouvement inverse) + journal d'audit VCF existant.
  * Vendeurs = UNE table `preva_vendeurs` (aucune table par vendeur → V7, V8… sans changer le code).
"""
import datetime
import html
import sqlite3
from functools import wraps

from flask import jsonify, request, session, Response

TYPES_VENTE = ("GROS", "CHR")
MODES_PAIEMENT = ["Comptant", "Crédit"]          # condition de paiement
COMMISSION_BASES = ("ca_ht", "ca_ttc", "quantite")

SOCIETE = {
    "nom": "PREVA DISTRIBUTION",
    "siege": "N° 4 C, Lot Cité des Fleurs 2 Route Ain Chkef, Fès - Maroc",
    "tel": "0600000000",
    "email": "contact@example.com",
    "capital": "S.A.R.L au capital de 1400000,00 MAD",
    "rc": "71871", "if": "51815084", "tp": "13440495",
    "ice": "003032442000020",
    "rib": "127270212115941120000352",
}


class PrevaError(Exception):
    def __init__(self, msg, status=400):
        super().__init__(msg)
        self.status = status


# ─────────────────────────────────────────────
# Schéma (non destructif)
# ─────────────────────────────────────────────
SCHEMA = """
CREATE TABLE IF NOT EXISTS preva_settings (key TEXT PRIMARY KEY, value TEXT);

CREATE TABLE IF NOT EXISTS preva_vendeurs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL,
    responsable TEXT,
    phone TEXT,
    status TEXT NOT NULL DEFAULT 'actif' CHECK(status IN ('actif','inactif')),
    commission_rate REAL NOT NULL DEFAULT 0,
    notes TEXT,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);

-- Clients PREVA : lien vers un client VCF existant (origin='shared') ou client créé depuis PREVA
-- (origin='preva'). Un client créé ici N'EST PAS ajouté à la table VCF `clients`.
CREATE TABLE IF NOT EXISTS preva_clients (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL,
    address TEXT, city TEXT, phone TEXT, ice TEXT,
    vcf_client_id INTEGER UNIQUE REFERENCES clients(id),
    origin TEXT NOT NULL CHECK(origin IN ('shared','preva')),
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS preva_prices (
    product_id INTEGER PRIMARY KEY REFERENCES products(id),
    prix_gros REAL NOT NULL DEFAULT 0,
    prix_chr REAL NOT NULL DEFAULT 0,
    updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    updated_by TEXT
);

CREATE TABLE IF NOT EXISTS preva_stock (
    product_id INTEGER PRIMARY KEY REFERENCES products(id),
    quantity REAL NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS preva_stock_vendeur (
    vendeur_id INTEGER NOT NULL REFERENCES preva_vendeurs(id),
    product_id INTEGER NOT NULL REFERENCES products(id),
    quantity REAL NOT NULL DEFAULT 0,
    PRIMARY KEY (vendeur_id, product_id)
);

-- Grand livre : une ligne par mouvement, jamais modifiée. quantity = variation signée.
CREATE TABLE IF NOT EXISTS preva_movements (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    date TEXT NOT NULL,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    created_by TEXT,
    mtype TEXT NOT NULL,
    scope TEXT NOT NULL CHECK(scope IN ('VCF','PREVA','VENDEUR')),
    product_id INTEGER NOT NULL,
    product_name TEXT,
    quantity REAL NOT NULL,
    qty_before REAL, qty_after REAL,
    vendeur_id INTEGER, client_label TEXT,
    doc_type TEXT, doc_id INTEGER, doc_number TEXT,
    sale_type TEXT, unit_price REAL, note TEXT
);
CREATE INDEX IF NOT EXISTS idx_preva_mov_vp ON preva_movements(scope, vendeur_id, product_id, date);

CREATE TABLE IF NOT EXISTS preva_bons_commande (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    number TEXT UNIQUE NOT NULL, date TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'Validé' CHECK(status IN ('Validé','Annulé')),
    notes TEXT, created_by TEXT, created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    cancelled_at TIMESTAMP, cancelled_by TEXT, cancellation_reason TEXT
);
CREATE TABLE IF NOT EXISTS preva_bons_commande_lines (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    bon_id INTEGER NOT NULL REFERENCES preva_bons_commande(id) ON DELETE CASCADE,
    product_id INTEGER NOT NULL REFERENCES products(id),
    product_code TEXT, product_name TEXT, packaging TEXT,
    quantity REAL NOT NULL CHECK(quantity > 0)
);

CREATE TABLE IF NOT EXISTS preva_bons_charge (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    number TEXT UNIQUE NOT NULL, date TEXT NOT NULL,
    vendeur_id INTEGER NOT NULL REFERENCES preva_vendeurs(id), vendeur_name TEXT,
    sale_type TEXT NOT NULL CHECK(sale_type IN ('GROS','CHR')),
    client_id INTEGER REFERENCES preva_clients(id), client_name TEXT,
    status TEXT NOT NULL DEFAULT 'Validé' CHECK(status IN ('Validé','Annulé')),
    notes TEXT, created_by TEXT, created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    cancelled_at TIMESTAMP, cancelled_by TEXT, cancellation_reason TEXT
);
CREATE TABLE IF NOT EXISTS preva_bons_charge_lines (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    bon_id INTEGER NOT NULL REFERENCES preva_bons_charge(id) ON DELETE CASCADE,
    product_id INTEGER NOT NULL REFERENCES products(id),
    product_code TEXT, product_name TEXT, packaging TEXT,
    quantity REAL NOT NULL CHECK(quantity > 0),
    unit_price REAL            -- Prix Gros figé (GROS) ; NULL pour CHR
);

CREATE TABLE IF NOT EXISTS preva_bons_livraison (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    number TEXT UNIQUE NOT NULL,
    bon_charge_id INTEGER NOT NULL REFERENCES preva_bons_charge(id),
    date TEXT NOT NULL, client_id INTEGER, client_name TEXT,
    status TEXT NOT NULL DEFAULT 'Validé' CHECK(status IN ('Validé','Annulé')),
    created_by TEXT, created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS preva_ventes (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    number TEXT UNIQUE NOT NULL, date TEXT NOT NULL,
    vendeur_id INTEGER NOT NULL REFERENCES preva_vendeurs(id), vendeur_name TEXT,
    client_id INTEGER NOT NULL REFERENCES preva_clients(id), client_name TEXT,
    mode_reglement TEXT, mode_paiement TEXT,
    status TEXT NOT NULL DEFAULT 'Validé' CHECK(status IN ('Validé','Annulé')),
    facture_id INTEGER, notes TEXT,
    created_by TEXT, created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    cancelled_at TIMESTAMP, cancelled_by TEXT, cancellation_reason TEXT
);
CREATE TABLE IF NOT EXISTS preva_vente_lines (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    vente_id INTEGER NOT NULL REFERENCES preva_ventes(id) ON DELETE CASCADE,
    product_id INTEGER NOT NULL REFERENCES products(id),
    product_code TEXT, product_name TEXT, packaging TEXT,
    quantity REAL NOT NULL CHECK(quantity > 0),
    unit_price REAL NOT NULL            -- Prix CHR figé au moment de la vente
);

CREATE TABLE IF NOT EXISTS preva_factures (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    number TEXT UNIQUE NOT NULL,
    type TEXT NOT NULL CHECK(type IN ('GROS','CHR')),
    date TEXT NOT NULL,
    client_id INTEGER NOT NULL REFERENCES preva_clients(id), client_name TEXT,
    vendeur_id INTEGER REFERENCES preva_vendeurs(id), vendeur_name TEXT,
    bon_charge_id INTEGER REFERENCES preva_bons_charge(id),
    period_start TEXT, period_end TEXT,
    mode_reglement TEXT, mode_paiement TEXT, due_date TEXT,
    ht REAL NOT NULL DEFAULT 0, tva_rate REAL NOT NULL DEFAULT 0,
    tva REAL NOT NULL DEFAULT 0, ttc REAL NOT NULL DEFAULT 0,
    status TEXT NOT NULL DEFAULT 'Validé' CHECK(status IN ('Validé','Annulé')),
    created_by TEXT, created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    cancelled_at TIMESTAMP, cancelled_by TEXT, cancellation_reason TEXT
);
CREATE TABLE IF NOT EXISTS preva_facture_lines (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    facture_id INTEGER NOT NULL REFERENCES preva_factures(id) ON DELETE CASCADE,
    product_id INTEGER NOT NULL REFERENCES products(id),
    product_code TEXT, product_name TEXT, packaging TEXT,
    quantity REAL NOT NULL, unit_price REAL NOT NULL, subtotal REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS preva_reglements (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    facture_id INTEGER NOT NULL REFERENCES preva_factures(id),
    date TEXT NOT NULL,
    mode_reglement TEXT NOT NULL, mode_paiement TEXT,
    amount REAL NOT NULL CHECK(amount > 0),
    reference TEXT, notes TEXT, created_by TEXT,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS preva_remises (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    vendeur_id INTEGER NOT NULL REFERENCES preva_vendeurs(id),
    sale_type TEXT NOT NULL CHECK(sale_type IN ('GROS','CHR')),
    date TEXT NOT NULL,
    amount REAL NOT NULL CHECK(amount > 0),
    mode_reglement TEXT NOT NULL, reference TEXT, notes TEXT,
    status TEXT NOT NULL DEFAULT 'Validé' CHECK(status IN ('Validé','Annulé')),
    created_by TEXT, created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    cancelled_at TIMESTAMP, cancelled_by TEXT, cancellation_reason TEXT
);
CREATE INDEX IF NOT EXISTS idx_preva_remises_v ON preva_remises(vendeur_id, sale_type, date);

CREATE TABLE IF NOT EXISTS preva_commissions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    vendeur_id INTEGER NOT NULL REFERENCES preva_vendeurs(id),
    period_start TEXT NOT NULL, period_end TEXT NOT NULL,
    total_ventes REAL NOT NULL DEFAULT 0,
    base_type TEXT NOT NULL, base_amount REAL NOT NULL DEFAULT 0,
    taux REAL NOT NULL DEFAULT 0, commission REAL NOT NULL DEFAULT 0,
    created_by TEXT, created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    UNIQUE(vendeur_id, period_start, period_end)
);
"""

DEFAULT_SETTINGS = {"tva_rate": "20", "commission_base": "ca_ht", "vcf_client_id": ""}


# Colonnes ajoutées après la 1re version (migration additive, idempotente, aucune donnée touchée).
ADDED_COLUMNS = {
    "preva_vendeurs": [("region", "TEXT"), ("commission_base", "TEXT")],   # base NULL = défaut global (CA HT)
    "preva_clients": [("region", "TEXT"), ("province", "TEXT"), ("email", "TEXT"), ("notes", "TEXT")],
    # Jeton d'idempotence (double clic / re-soumission) : migration additive, valeurs NULL pour l'existant.
    "preva_ventes": [("request_id", "TEXT")],
    "preva_bons_charge": [("request_id", "TEXT")],
}


def _migrate_columns(conn):
    for table, cols in ADDED_COLUMNS.items():
        have = {r[1] for r in conn.execute(f"PRAGMA table_info({table})")}
        for name, ctype in cols:
            if name not in have:
                conn.execute(f"ALTER TABLE {table} ADD COLUMN {name} {ctype}")


# ─────────────────────────────────────────────
# Phase 16 — Approvisionnement facturé VCF → PREVA (tables ADDITIVES ; preva_bons_commande reste intacte)
# ─────────────────────────────────────────────
APPRO_SCHEMA = """
CREATE TABLE IF NOT EXISTS preva_appro (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    number TEXT UNIQUE NOT NULL,
    invoice_id INTEGER NOT NULL UNIQUE REFERENCES invoices(id),
    invoice_number TEXT NOT NULL, invoice_date TEXT,
    delivery_note_id INTEGER, delivery_note_number TEXT,
    ht REAL NOT NULL DEFAULT 0, tva REAL NOT NULL DEFAULT 0, ttc REAL NOT NULL DEFAULT 0,
    status TEXT NOT NULL DEFAULT 'En attente de validation'
        CHECK(status IN ('En attente de validation','Validé','Refusé')),
    stock_applied INTEGER NOT NULL DEFAULT 0,
    decided_by TEXT, decided_at TIMESTAMP, refusal_reason TEXT,
    created_by TEXT, created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);
CREATE TABLE IF NOT EXISTS preva_appro_lines (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    appro_id INTEGER NOT NULL REFERENCES preva_appro(id) ON DELETE CASCADE,
    product_id INTEGER NOT NULL REFERENCES products(id),
    product_code TEXT, product_name TEXT, packaging TEXT,
    quantity REAL NOT NULL CHECK(quantity > 0),
    unit_price REAL NOT NULL DEFAULT 0, subtotal REAL NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS preva_appro_reglements (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    appro_id INTEGER NOT NULL REFERENCES preva_appro(id),
    date TEXT NOT NULL, mode_reglement TEXT NOT NULL,
    amount REAL NOT NULL CHECK(amount > 0),
    reference TEXT, notes TEXT, request_id TEXT,
    status TEXT NOT NULL DEFAULT 'Validé' CHECK(status IN ('Validé','Annulé')),
    created_by TEXT, created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    cancelled_at TIMESTAMP, cancelled_by TEXT, cancellation_reason TEXT
);
CREATE UNIQUE INDEX IF NOT EXISTS ux_preva_appro_regl_req ON preva_appro_reglements(request_id) WHERE request_id IS NOT NULL;
CREATE INDEX IF NOT EXISTS idx_preva_appro_regl ON preva_appro_reglements(appro_id, status);
CREATE TRIGGER IF NOT EXISTS trg_preva_appro_final BEFORE UPDATE OF status ON preva_appro
WHEN OLD.status <> 'En attente de validation'
BEGIN SELECT RAISE(ABORT, 'Décision déjà enregistrée : statut non modifiable'); END;
CREATE TRIGGER IF NOT EXISTS trg_preva_appro_nodelete BEFORE DELETE ON preva_appro
BEGIN SELECT RAISE(ABORT, 'Suppression interdite : historique conservé'); END;
CREATE TRIGGER IF NOT EXISTS trg_preva_appro_regl_nodelete BEFORE DELETE ON preva_appro_reglements
BEGIN SELECT RAISE(ABORT, 'Suppression interdite : annuler avec motif'); END;
"""


def ensure_schema(conn):
    """Crée les tables PREVA si absentes. Idempotent, ne touche à aucune table VCF."""
    conn.executescript(SCHEMA)
    conn.executescript(APPRO_SCHEMA)
    _migrate_columns(conn)
    conn.execute("CREATE UNIQUE INDEX IF NOT EXISTS ux_preva_ventes_req ON preva_ventes(request_id) WHERE request_id IS NOT NULL")
    conn.execute("CREATE UNIQUE INDEX IF NOT EXISTS ux_preva_bc_req ON preva_bons_charge(request_id) WHERE request_id IS NOT NULL")
    for k, v in DEFAULT_SETTINGS.items():
        conn.execute("INSERT OR IGNORE INTO preva_settings (key, value) VALUES (?, ?)", (k, v))
    conn.commit()


# ─────────────────────────────────────────────
# Utilitaires de validation
# ─────────────────────────────────────────────
def _today():
    return datetime.date.today().isoformat()


def _date(v, label="Date"):
    if v in (None, ""):
        return _today()
    try:
        return datetime.date.fromisoformat(str(v)[:10]).isoformat()
    except ValueError:
        raise PrevaError(f"{label} invalide (format attendu AAAA-MM-JJ)")


def _qty(v, label="Quantité"):
    try:
        q = float(v)
    except (TypeError, ValueError):
        raise PrevaError(f"{label} doit être un nombre valide")
    if q != q or q in (float("inf"), float("-inf")):
        raise PrevaError(f"{label} doit être un nombre valide")
    if q < 0:
        raise PrevaError(f"{label} ne peut pas être négative")
    if q == 0:
        raise PrevaError(f"{label} doit être supérieure à zéro")
    return round(q, 4)


def _price(v, label):
    try:
        p = float(v)
    except (TypeError, ValueError):
        raise PrevaError(f"{label} doit être un nombre valide")
    if p != p or p < 0:
        raise PrevaError(f"{label} ne peut pas être négatif")
    return round(p, 4)


def _fmt(n):
    q = round(float(n), 4)
    return str(int(q)) if q == int(q) else str(q)


def get_setting(conn, key):
    row = conn.execute("SELECT value FROM preva_settings WHERE key=?", (key,)).fetchone()
    return row["value"] if row else DEFAULT_SETTINGS.get(key)


def _lines_input(data, label="lignes"):
    lines = data.get("lines") or data.get("items") or []
    if not isinstance(lines, list) or not lines:
        raise PrevaError("Le document doit contenir au moins une ligne de produit")
    merged = {}
    for ln in lines:
        try:
            pid = int(ln.get("product_id"))
        except (TypeError, ValueError, AttributeError):
            raise PrevaError("Produit invalide sur une ligne")
        merged[pid] = round(merged.get(pid, 0) + _qty(ln.get("quantity")), 4)
    return merged  # {product_id: quantité totale}


def _product(conn, pid):
    p = conn.execute("SELECT * FROM products WHERE id=?", (pid,)).fetchone()
    if not p:
        raise PrevaError(f"Produit inexistant (id {pid})")
    if p["type"] != "finished":
        raise PrevaError(f"« {p['name']} » n'est pas un produit fini : seuls les produits finis VCF peuvent être utilisés dans PREVA")
    return p


def _vendeur(conn, vid, must_be_active=True):
    try:
        vid = int(vid)
    except (TypeError, ValueError):
        raise PrevaError("Vendeur inexistant")
    v = conn.execute("SELECT * FROM preva_vendeurs WHERE id=?", (vid,)).fetchone()
    if not v:
        raise PrevaError("Vendeur inexistant")
    if must_be_active and v["status"] != "actif":
        raise PrevaError(f"Le vendeur « {v['name']} » est inactif")
    return v


def resolve_client(conn, key):
    """key = 'vcf:ID' (client VCF existant → lien partagé créé une seule fois) ou 'preva:ID'."""
    if not key or ":" not in str(key):
        raise PrevaError("Client inexistant : sélectionnez un client")
    kind, _, raw = str(key).partition(":")
    try:
        cid = int(raw)
    except ValueError:
        raise PrevaError("Client inexistant")
    if kind == "preva":
        row = conn.execute("SELECT * FROM preva_clients WHERE id=?", (cid,)).fetchone()
        if not row:
            raise PrevaError("Client inexistant")
        return row
    if kind == "vcf":
        row = conn.execute("SELECT * FROM preva_clients WHERE vcf_client_id=?", (cid,)).fetchone()
        if row:
            return row
        c = conn.execute("SELECT * FROM clients WHERE id=?", (cid,)).fetchone()
        if not c:
            raise PrevaError("Client inexistant")
        cur = conn.execute(
            "INSERT INTO preva_clients (name, address, city, phone, ice, vcf_client_id, origin) "
            "VALUES (?,?,?,?,?,?, 'shared')",
            (c["name"], c["address"], c["city"], c["phone"], c["ice"], cid))
        return conn.execute("SELECT * FROM preva_clients WHERE id=?", (cur.lastrowid,)).fetchone()
    raise PrevaError("Client inexistant")


# ─────────────────────────────────────────────
# Stocks + grand livre
# ─────────────────────────────────────────────
def stock_preva(conn, pid):
    r = conn.execute("SELECT quantity FROM preva_stock WHERE product_id=?", (pid,)).fetchone()
    return round(r["quantity"], 4) if r else 0.0


def stock_vendeur(conn, vid, pid):
    r = conn.execute("SELECT quantity FROM preva_stock_vendeur WHERE vendeur_id=? AND product_id=?",
                     (vid, pid)).fetchone()
    return round(r["quantity"], 4) if r else 0.0


def _begin_write(conn):
    """Verrou d'écriture SQLite pris AVANT de lire les stocks : deux validations simultanées sont sérialisées
    (la seconde relit le stock déjà diminué par la première). Sans effet si une transaction est déjà ouverte."""
    if not conn.in_transaction:
        conn.execute("BEGIN IMMEDIATE")


def _request_id(data):
    rid = str(data.get("request_id") or "").strip()
    return rid[:64] or None


def stock_vendeur_ledger(conn, vid, pid):
    """Stock vendeur recalculé depuis le grand livre (chargements − ventes + annulations). Sert de contrôle d'intégrité."""
    r = conn.execute("SELECT COALESCE(SUM(quantity),0) FROM preva_movements WHERE scope='VENDEUR' AND vendeur_id=? AND product_id=?",
                     (vid, pid)).fetchone()
    return round(r[0], 4)


def _set_preva(conn, pid, delta):
    conn.execute("INSERT OR IGNORE INTO preva_stock (product_id, quantity) VALUES (?, 0)", (pid,))
    conn.execute("UPDATE preva_stock SET quantity = ROUND(quantity + ?, 4) WHERE product_id=?", (delta, pid))


def _set_vendeur(conn, vid, pid, delta):
    conn.execute("INSERT OR IGNORE INTO preva_stock_vendeur (vendeur_id, product_id, quantity) VALUES (?,?,0)", (vid, pid))
    conn.execute("UPDATE preva_stock_vendeur SET quantity = ROUND(quantity + ?, 4) WHERE vendeur_id=? AND product_id=?",
                 (delta, vid, pid))


def _ledger(conn, user, date, mtype, scope, product, delta, before, vendeur_id=None, client_label=None,
            doc_type=None, doc_id=None, doc_number=None, sale_type=None, unit_price=None, note=None):
    conn.execute(
        "INSERT INTO preva_movements (date, created_by, mtype, scope, product_id, product_name, quantity, "
        "qty_before, qty_after, vendeur_id, client_label, doc_type, doc_id, doc_number, sale_type, unit_price, note) "
        "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (date, user, mtype, scope, product["id"], product["name"], delta, before, round(before + delta, 4),
         vendeur_id, client_label, doc_type, doc_id, doc_number, sale_type, unit_price, note))


# (action, entité d'audit) → (type, titre, priorité, permission requise, section UI, entité cible).
# Seuls les événements réellement produits par le backend PREVA génèrent une notification.
_NOTIF_MAP = {
    ("create", "preva_bon_commande"): ("preva_transfert", "Transfert VCF → PREVA terminé", "SUCCES", "preva_bc", "preva_bc", "bon_commande"),
    ("cancel", "preva_bon_commande"): ("preva_transfert_annule", "Transfert VCF → PREVA annulé", "ALERTE", "preva_bc", "preva_bc", "bon_commande"),
    ("create", "preva_appro"): ("preva_appro_attente", "Commande VCF en attente de validation", "ALERTE", "preva_bc", "preva_bc", "bon_commande"),
    ("validate", "preva_appro"): ("preva_appro_valide", "Commande VCF validée (stock PREVA mis à jour)", "SUCCES", "preva_bc", "preva_bc", "bon_commande"),
    ("refuse", "preva_appro"): ("preva_appro_refuse", "Commande VCF refusée", "ALERTE", "preva_bc", "preva_bc", "bon_commande"),
    ("create", "preva_appro_reglement"): ("preva_appro_reglement", "Règlement fournisseur VCF enregistré", "SUCCES", "preva_bc", "preva_bc", "bon_commande"),
    ("create", "preva_bon_charge"): ("preva_bon_charge", "Bon de charge créé", "INFORMATION", "preva_charges", "preva_charges", "bon_charge"),
    ("cancel", "preva_bon_charge"): ("preva_bon_charge_annule", "Bon de charge annulé", "ALERTE", "preva_charges", "preva_charges", "bon_charge"),
    ("create", "preva_bon_livraison"): ("preva_bl", "Bon de livraison GROS créé", "INFORMATION", "preva_charges", "preva_charges", "bon_livraison"),
    ("cancel", "preva_vente"): ("preva_vente_annulee", "Vente CHR annulée", "ALERTE", "preva_ventes", "preva_ventes", "vente"),
    ("create", "preva_facture"): ("preva_facture", "Facture PREVA créée", "INFORMATION", "preva_factures", "preva_factures", "facture"),
    ("cancel", "preva_facture"): ("preva_facture_annulee", "Facture PREVA annulée", "ALERTE", "preva_factures", "preva_factures", "facture"),
    ("create", "preva_reglement"): ("preva_reglement_facture", "Règlement de facture enregistré", "SUCCES", "preva_factures", "preva_factures", "facture"),
    ("create", "preva_remise"): ("preva_remise", "Règlement vendeur enregistré", "SUCCES", "preva_reglements", "preva_regl", "reglement"),
    ("cancel", "preva_remise"): ("preva_remise_annulee", "Règlement vendeur annulé", "ALERTE", "preva_reglements", "preva_regl", "reglement"),
}


def _audit(deps, conn, user, action, entity, eid, details, old=None, new=None):
    deps["log_audit"](conn, user, action, entity, eid, details, old_value=old, new_value=new)
    cfg = _NOTIF_MAP.get((action, entity))
    if cfg and eid and deps.get("notify"):
        t, title, prio, mod, section, etype = cfg
        deps["notify"](conn, t, title, details, mod, priority=prio, env="PREVA", entity_type=etype, entity_id=eid,
                       section=section, dedup_key=f"evt:{t}:{eid}", user=user)


# ─────────────────────────────────────────────
# 1) Bon de commande : transfert VCF → PREVA
# ─────────────────────────────────────────────
def create_bon_commande(conn, deps, user, data):
    date = _date(data.get("date"))
    need = _lines_input(data)
    prods = {pid: _product(conn, pid) for pid in need}
    for pid, q in need.items():
        p = prods[pid]
        available = round((p["quantity"] or 0) - (p["reserved_quantity"] or 0), 4)
        if q > available:
            raise PrevaError(f"Transfert supérieur au stock VCF pour {p['name']} : disponible {_fmt(available)}, demandé {_fmt(q)}")
    number = deps["next_number"](conn, "preva_bons_commande", "PBC")
    cur = conn.execute("INSERT INTO preva_bons_commande (number, date, notes, created_by) VALUES (?,?,?,?)",
                       (number, date, (data.get("notes") or "").strip() or None, user))
    bid = cur.lastrowid
    for pid, q in need.items():
        p = prods[pid]
        conn.execute("INSERT INTO preva_bons_commande_lines (bon_id, product_id, product_code, product_name, packaging, quantity) "
                     "VALUES (?,?,?,?,?,?)", (bid, pid, p["product_code"], p["name"], p["packaging"], q))
        vcf_before = round(p["quantity"] or 0, 4)
        conn.execute("UPDATE products SET quantity = ?, updated_at = CURRENT_TIMESTAMP, updated_by = ? WHERE id = ?",
                     (round(vcf_before - q, 4), user, pid))
        deps["log_movement"](conn, pid, p["product_code"], p["name"], "out", q,
                             f"Transfert vers PREVA ({number})", user, vcf_before, round(vcf_before - q, 4))
        _ledger(conn, user, date, "TRANSFERT_OUT_VCF", "VCF", p, -q, vcf_before,
                doc_type="bon_commande", doc_id=bid, doc_number=number)
        pb = stock_preva(conn, pid)
        _set_preva(conn, pid, q)
        _ledger(conn, user, date, "TRANSFERT_IN_PREVA", "PREVA", p, q, pb,
                doc_type="bon_commande", doc_id=bid, doc_number=number)
    _audit(deps, conn, user, "create", "preva_bon_commande", bid,
           f"Transfert VCF→PREVA {number} : " + ", ".join(f"{prods[k]['name']} ×{_fmt(v)}" for k, v in need.items()))
    return bid, number


def cancel_bon_commande(conn, deps, user, bid, reason):
    bon = conn.execute("SELECT * FROM preva_bons_commande WHERE id=?", (bid,)).fetchone()
    if not bon:
        raise PrevaError("Bon de commande introuvable", 404)
    if bon["status"] == "Annulé":
        raise PrevaError("Ce bon est déjà annulé")
    lines = conn.execute("SELECT * FROM preva_bons_commande_lines WHERE bon_id=?", (bid,)).fetchall()
    for ln in lines:
        if stock_preva(conn, ln["product_id"]) < ln["quantity"]:
            raise PrevaError(f"Annulation impossible : le stock PREVA de {ln['product_name']} est inférieur à la quantité transférée "
                             f"(déjà chargée ou vendue)")
    today = _today()
    for ln in lines:
        p = conn.execute("SELECT * FROM products WHERE id=?", (ln["product_id"],)).fetchone()
        pb = stock_preva(conn, ln["product_id"])
        _set_preva(conn, ln["product_id"], -ln["quantity"])
        _ledger(conn, user, today, "ANNUL_TRANSFERT_PREVA", "PREVA", p, -ln["quantity"], pb,
                doc_type="bon_commande", doc_id=bid, doc_number=bon["number"], note=reason)
        vb = round(p["quantity"] or 0, 4)
        conn.execute("UPDATE products SET quantity=?, updated_at=CURRENT_TIMESTAMP, updated_by=? WHERE id=?",
                     (round(vb + ln["quantity"], 4), user, p["id"]))
        deps["log_movement"](conn, p["id"], p["product_code"], p["name"], "in", ln["quantity"],
                             f"Annulation transfert PREVA ({bon['number']})", user, vb, round(vb + ln["quantity"], 4))
        _ledger(conn, user, today, "ANNUL_TRANSFERT_VCF", "VCF", p, ln["quantity"], vb,
                doc_type="bon_commande", doc_id=bid, doc_number=bon["number"], note=reason)
    conn.execute("UPDATE preva_bons_commande SET status='Annulé', cancelled_at=CURRENT_TIMESTAMP, cancelled_by=?, "
                 "cancellation_reason=? WHERE id=?", (user, reason, bid))
    _audit(deps, conn, user, "cancel", "preva_bon_commande", bid, f"Annulation {bon['number']} : {reason}")


# ─────────────────────────────────────────────
# 1-bis) Approvisionnement facturé : facture VCF → commande PREVA « En attente de validation »
# ─────────────────────────────────────────────
def appro_client_id(conn):
    """Client VCF qui représente PREVA : réglage explicite, sinon l'UNIQUE client dont le nom contient PREVA."""
    v = (get_setting(conn, "vcf_client_id") or "").strip()
    if v.isdigit() and conn.execute("SELECT 1 FROM clients WHERE id=?", (int(v),)).fetchone():
        return int(v)
    found = conn.execute("SELECT id FROM clients WHERE UPPER(name) LIKE '%PREVA%'").fetchall()
    return found[0]["id"] if len(found) == 1 else None


def appro_sync(conn, deps, user):
    """Importe (une seule fois par facture : UNIQUE(invoice_id)) les factures VCF VALIDÉES du client PREVA.
    Aucun stock n'est touché ici. Retourne le nombre de nouvelles commandes."""
    cid = appro_client_id(conn)
    if cid is None:
        return 0
    created = 0
    for inv in conn.execute("SELECT * FROM invoices WHERE client_id=? AND status='Validé' "
                            "AND id NOT IN (SELECT invoice_id FROM preva_appro) ORDER BY id", (cid,)).fetchall():
        number = deps["next_number"](conn, "preva_appro", "PAP")
        bl = conn.execute("SELECT number FROM delivery_notes WHERE id=?", (inv["delivery_note_id"],)).fetchone() \
            if inv["delivery_note_id"] else None
        cur = conn.execute(
            "INSERT OR IGNORE INTO preva_appro (number, invoice_id, invoice_number, invoice_date, delivery_note_id, "
            "delivery_note_number, ht, tva, ttc, created_by) VALUES (?,?,?,?,?,?,?,?,?,?)",
            (number, inv["id"], inv["number"], inv["date"], inv["delivery_note_id"], bl["number"] if bl else None,
             inv["ht"] or 0, inv["tva"] or 0, inv["ttc"] or 0, user))
        if cur.rowcount != 1:       # doublon bloqué (autre requête simultanée)
            continue
        aid = cur.lastrowid
        for it in conn.execute("SELECT * FROM invoice_items WHERE invoice_id=? ORDER BY id", (inv["id"],)).fetchall():
            if (it["quantity"] or 0) <= 0:
                continue
            conn.execute("INSERT INTO preva_appro_lines (appro_id, product_id, product_code, product_name, packaging, "
                         "quantity, unit_price, subtotal) VALUES (?,?,?,?,?,?,?,?)",
                         (aid, it["product_id"], it["product_code"], it["product_name"], it["packaging"],
                          it["quantity"], it["unit_price"] or 0, it["subtotal"] or 0))
        _audit(deps, conn, user, "create", "preva_appro", aid,
               f"Commande {number} issue de la facture VCF {inv['number']} (TTC {round(inv['ttc'] or 0, 2)} DH) — en attente de validation")
        created += 1
    return created


def _appro_paid(conn, aid):
    return round(conn.execute("SELECT COALESCE(SUM(amount),0) FROM preva_appro_reglements WHERE appro_id=? AND status='Validé'",
                              (aid,)).fetchone()[0], 2)


def appro_view(conn, r):
    d = dict(r)
    d["lines"] = [dict(x) for x in conn.execute("SELECT * FROM preva_appro_lines WHERE appro_id=? ORDER BY id", (r["id"],))]
    d["reglements"] = [dict(x) for x in conn.execute("SELECT * FROM preva_appro_reglements WHERE appro_id=? ORDER BY id", (r["id"],))]
    paid = _appro_paid(conn, r["id"])
    d["paid"] = paid
    if r["status"] == "Validé":
        d["remaining"] = round(max((r["ttc"] or 0) - paid, 0), 2)
        d["pay_status"] = "Soldé" if d["remaining"] <= 0.005 else ("Partiel" if paid > 0 else "Non réglé")
    else:
        d["remaining"], d["pay_status"] = 0.0, "—"
    return d


def _appro_row(conn, aid):
    r = conn.execute("SELECT * FROM preva_appro WHERE id=?", (aid,)).fetchone()
    if not r:
        raise PrevaError("Commande introuvable", 404)
    return r


def appro_validate(conn, deps, user, aid):
    r = _appro_row(conn, aid)
    if r["status"] != "En attente de validation":
        raise PrevaError(f"Commande déjà traitée (statut : {r['status']}) : aucune seconde validation possible", 409)
    inv = conn.execute("SELECT status, delivery_note_id FROM invoices WHERE id=?", (r["invoice_id"],)).fetchone()
    if not inv or inv["status"] != "Validé":
        raise PrevaError("La facture VCF d'origine n'est plus valide (annulée ou introuvable) : validation impossible", 409)
    bl = conn.execute("SELECT status FROM delivery_notes WHERE id=?", (inv["delivery_note_id"],)).fetchone() \
        if inv["delivery_note_id"] else None
    if not bl or bl["status"] != "Validé":
        raise PrevaError("Le Bon de livraison VCF lié n'est pas validé : le stock VCF n'est pas encore sorti, "
                         "l'entrée en stock PREVA est refusée", 409)
    lines = conn.execute("SELECT * FROM preva_appro_lines WHERE appro_id=?", (aid,)).fetchall()
    if not lines:
        raise PrevaError("Commande sans ligne : validation impossible", 409)
    cur = conn.execute("UPDATE preva_appro SET status='Validé', stock_applied=1, decided_by=?, decided_at=CURRENT_TIMESTAMP "
                       "WHERE id=? AND status='En attente de validation'", (user, aid))
    if cur.rowcount != 1:           # requête répétée / concurrente : aucun second mouvement
        raise PrevaError("Commande déjà traitée : aucune seconde validation possible", 409)
    today = _today()
    for ln in lines:
        p = conn.execute("SELECT * FROM products WHERE id=?", (ln["product_id"],)).fetchone()
        before = stock_preva(conn, ln["product_id"])
        _set_preva(conn, ln["product_id"], ln["quantity"])
        _ledger(conn, user, today, "APPRO_IN_PREVA", "PREVA", p, ln["quantity"], before,
                doc_type="appro", doc_id=aid, doc_number=r["number"], unit_price=ln["unit_price"],
                note=f"Facture VCF {r['invoice_number']} / BL {r['delivery_note_number'] or '-'}")
    _audit(deps, conn, user, "validate", "preva_appro", aid,
           f"Validation {r['number']} (facture VCF {r['invoice_number']}) : " +
           ", ".join(f"{l['product_name']} ×{_fmt(l['quantity'])}" for l in lines))


def appro_refuse(conn, deps, user, aid, reason):
    reason = (reason or "").strip()
    if len(reason) < 3:
        raise PrevaError("Motif de refus obligatoire")
    r = _appro_row(conn, aid)
    if r["status"] != "En attente de validation":
        raise PrevaError(f"Commande déjà traitée (statut : {r['status']}) : refus impossible", 409)
    cur = conn.execute("UPDATE preva_appro SET status='Refusé', refusal_reason=?, decided_by=?, decided_at=CURRENT_TIMESTAMP "
                       "WHERE id=? AND status='En attente de validation'", (reason, user, aid))
    if cur.rowcount != 1:
        raise PrevaError("Commande déjà traitée : refus impossible", 409)
    _audit(deps, conn, user, "refuse", "preva_appro", aid,
           f"Refus {r['number']} (facture VCF {r['invoice_number']}) — motif : {reason}")


def appro_add_reglement(conn, deps, user, aid, data):
    r = _appro_row(conn, aid)
    rid = (str(data.get("request_id") or "").strip()) or None
    if rid:
        ex = conn.execute("SELECT id FROM preva_appro_reglements WHERE request_id=?", (rid,)).fetchone()
        if ex:
            return ex["id"], True            # double envoi : le règlement existe déjà
    if r["status"] != "Validé":
        raise PrevaError("Seule une commande validée peut être réglée (statut actuel : " + r["status"] + ")", 409)
    try:
        amount = round(float(data.get("amount")), 2)
    except (TypeError, ValueError):
        raise PrevaError("Montant invalide")
    if amount <= 0:
        raise PrevaError("Le montant doit être supérieur à zéro")
    remaining = round((r["ttc"] or 0) - _appro_paid(conn, aid), 2)
    if amount > remaining + 0.005:
        raise PrevaError(f"Montant supérieur au solde restant dû ({_fmt(remaining)} DH)")
    mode = (data.get("mode_reglement") or "").strip()
    if mode not in deps["payment_modes"]:
        raise PrevaError("Mode de règlement invalide")
    cur = conn.execute("INSERT INTO preva_appro_reglements (appro_id, date, mode_reglement, amount, reference, notes, request_id, created_by) "
                       "VALUES (?,?,?,?,?,?,?,?)",
                       (aid, _date(data.get("date")), mode, amount, (data.get("reference") or "").strip() or None,
                        (data.get("notes") or "").strip() or None, rid, user))
    _audit(deps, conn, user, "create", "preva_appro_reglement", aid,
           f"Règlement {_fmt(amount)} DH ({mode}) de {r['number']} / facture VCF {r['invoice_number']}")
    return cur.lastrowid, False


def appro_cancel_reglement(conn, deps, user, rid, reason):
    reason = (reason or "").strip()
    if not reason:
        raise PrevaError("Motif d'annulation obligatoire")
    g = conn.execute("SELECT * FROM preva_appro_reglements WHERE id=?", (rid,)).fetchone()
    if not g:
        raise PrevaError("Règlement introuvable", 404)
    if g["status"] == "Annulé":
        raise PrevaError("Règlement déjà annulé")
    conn.execute("UPDATE preva_appro_reglements SET status='Annulé', cancelled_at=CURRENT_TIMESTAMP, cancelled_by=?, "
                 "cancellation_reason=? WHERE id=?", (user, reason, rid))
    _audit(deps, conn, user, "cancel", "preva_appro_reglement", g["appro_id"], f"Annulation règlement #{rid} : {reason}")


def appro_comptes(conn):
    """Lecture séparée des deux sociétés pour les approvisionnements facturés (mêmes faits, deux points de vue ;
    aucune trésorerie fusionnée, aucun encaissement déduit d'une créance)."""
    rows = [appro_view(conn, r) for r in conn.execute("SELECT * FROM preva_appro ORDER BY id")]
    val = [r for r in rows if r["status"] == "Validé"]
    paid = round(sum(r["paid"] for r in val), 2)
    due = round(sum(r["ttc"] for r in val), 2)
    return {
        "preva": {"achats_valides_ttc": due, "paye_a_vcf": paid, "reste_du_a_vcf": round(due - paid, 2),
                  "en_attente_ttc": round(sum(r["ttc"] for r in rows if r["status"] == "En attente de validation"), 2),
                  "refuse_ttc": round(sum(r["ttc"] for r in rows if r["status"] == "Refusé"), 2)},
        "vcf": {"factures_preva_ttc": round(sum(r["ttc"] for r in rows), 2), "paiements_recus_de_preva": paid,
                "creance_sur_preva_commandes_validees": round(due - paid, 2)},
        "note": "Les factures en attente ou refusées ne sont pas des achats PREVA ; leur sort comptable côté VCF relève "
                "des procédures de correction/avoir existantes (aucune suppression).",
    }


# ─────────────────────────────────────────────
# 2) Bon de charge : GROS / CHR
# ─────────────────────────────────────────────
def create_bon_charge(conn, deps, user, data):
    _begin_write(conn)
    rid = _request_id(data)
    if rid:
        dup = conn.execute("SELECT id, number FROM preva_bons_charge WHERE request_id=?", (rid,)).fetchone()
        if dup:
            return dup["id"], dup["number"]          # re-soumission : le chargement existe déjà, rien n'est rejoué
    date = _date(data.get("date"))
    stype = str(data.get("sale_type") or "").upper()
    if stype not in TYPES_VENTE:
        raise PrevaError("Type de vente invalide : choisissez GROS ou CHR")
    vend = _vendeur(conn, data.get("vendeur_id"))
    need = _lines_input(data)
    client = resolve_client(conn, data.get("client_key")) if stype == "GROS" else None
    prods = {pid: _product(conn, pid) for pid in need}
    prices = {}
    for pid, q in need.items():
        p = prods[pid]
        have = stock_preva(conn, pid)
        if q > have:
            raise PrevaError(f"Charge supérieure au stock PREVA pour {p['name']} : disponible {_fmt(have)}, demandé {_fmt(q)}")
        if stype == "GROS":
            pr = conn.execute("SELECT prix_gros FROM preva_prices WHERE product_id=?", (pid,)).fetchone()
            if not pr or pr["prix_gros"] <= 0:
                raise PrevaError(f"Prix Gros non défini pour {p['name']} : renseignez-le dans « Prix »")
            prices[pid] = pr["prix_gros"]
    number = deps["next_number"](conn, "preva_bons_charge", "PCH")
    cur = conn.execute(
        "INSERT INTO preva_bons_charge (number, date, vendeur_id, vendeur_name, sale_type, client_id, client_name, notes, created_by, request_id) "
        "VALUES (?,?,?,?,?,?,?,?,?,?)",
        (number, date, vend["id"], vend["name"], stype, client["id"] if client else None,
         client["name"] if client else None, (data.get("notes") or "").strip() or None, user, rid))
    bid = cur.lastrowid
    for pid, q in need.items():
        p = prods[pid]
        conn.execute("INSERT INTO preva_bons_charge_lines (bon_id, product_id, product_code, product_name, packaging, quantity, unit_price) "
                     "VALUES (?,?,?,?,?,?,?)", (bid, pid, p["product_code"], p["name"], p["packaging"], q, prices.get(pid)))
        pb = stock_preva(conn, pid)
        _set_preva(conn, pid, -q)
        _ledger(conn, user, date, "CHARGE_GROS" if stype == "GROS" else "CHARGE_CHR", "PREVA", p, -q, pb,
                vendeur_id=vend["id"], client_label=client["name"] if client else None, doc_type="bon_charge",
                doc_id=bid, doc_number=number, sale_type=stype, unit_price=prices.get(pid))
        if stype == "CHR":  # GROS ne passe JAMAIS par le stock vendeur
            vb = stock_vendeur(conn, vend["id"], pid)
            _set_vendeur(conn, vend["id"], pid, q)
            _ledger(conn, user, date, "CHARGE_CHR", "VENDEUR", p, q, vb, vendeur_id=vend["id"],
                    doc_type="bon_charge", doc_id=bid, doc_number=number, sale_type="CHR")
    _audit(deps, conn, user, "create", "preva_bon_charge", bid,
           f"Bon de charge {stype} {number} — {vend['name']} : " + ", ".join(f"{prods[k]['name']} ×{_fmt(v)}" for k, v in need.items()))
    return bid, number


def cancel_bon_charge(conn, deps, user, bid, reason):
    _begin_write(conn)
    bon = conn.execute("SELECT * FROM preva_bons_charge WHERE id=?", (bid,)).fetchone()
    if not bon:
        raise PrevaError("Bon de charge introuvable", 404)
    if bon["status"] == "Annulé":
        raise PrevaError("Ce bon est déjà annulé")
    lines = conn.execute("SELECT * FROM preva_bons_charge_lines WHERE bon_id=?", (bid,)).fetchall()
    if bon["sale_type"] == "GROS":
        fac = conn.execute("SELECT number FROM preva_factures WHERE bon_charge_id=? AND status='Validé'", (bid,)).fetchone()
        if fac:
            raise PrevaError(f"Annulez d'abord la facture {fac['number']} liée à ce bon")
        conn.execute("UPDATE preva_bons_livraison SET status='Annulé' WHERE bon_charge_id=?", (bid,))
    else:
        for ln in lines:
            if stock_vendeur(conn, bon["vendeur_id"], ln["product_id"]) < ln["quantity"]:
                raise PrevaError(f"Annulation impossible : le stock vendeur de {ln['product_name']} est inférieur à la quantité chargée "
                                 f"(des ventes ont déjà été enregistrées)")
    today = _today()
    for ln in lines:
        p = conn.execute("SELECT * FROM products WHERE id=?", (ln["product_id"],)).fetchone()
        if bon["sale_type"] == "CHR":
            vb = stock_vendeur(conn, bon["vendeur_id"], ln["product_id"])
            _set_vendeur(conn, bon["vendeur_id"], ln["product_id"], -ln["quantity"])
            _ledger(conn, user, today, "ANNUL_CHARGE_CHR", "VENDEUR", p, -ln["quantity"], vb, vendeur_id=bon["vendeur_id"],
                    doc_type="bon_charge", doc_id=bid, doc_number=bon["number"], sale_type="CHR", note=reason)
        pb = stock_preva(conn, ln["product_id"])
        _set_preva(conn, ln["product_id"], ln["quantity"])
        _ledger(conn, user, today, "ANNUL_CHARGE_" + bon["sale_type"], "PREVA", p, ln["quantity"], pb, vendeur_id=bon["vendeur_id"],
                doc_type="bon_charge", doc_id=bid, doc_number=bon["number"], sale_type=bon["sale_type"], note=reason)
    conn.execute("UPDATE preva_bons_charge SET status='Annulé', cancelled_at=CURRENT_TIMESTAMP, cancelled_by=?, cancellation_reason=? WHERE id=?",
                 (user, reason, bid))
    _audit(deps, conn, user, "cancel", "preva_bon_charge", bid, f"Annulation {bon['number']} : {reason}")


def create_livraison_gros(conn, deps, user, bid, data):
    bon = conn.execute("SELECT * FROM preva_bons_charge WHERE id=?", (bid,)).fetchone()
    if not bon:
        raise PrevaError("Bon de charge introuvable", 404)
    if bon["sale_type"] != "GROS":
        raise PrevaError("Un Bon de Livraison n'existe que pour une opération GROS")
    if bon["status"] != "Validé":
        raise PrevaError("Ce bon de charge est annulé")
    if conn.execute("SELECT 1 FROM preva_bons_livraison WHERE bon_charge_id=? AND status='Validé'", (bid,)).fetchone():
        raise PrevaError("Un Bon de Livraison existe déjà pour ce bon de charge")
    number = deps["next_number"](conn, "preva_bons_livraison", "PBL")
    cur = conn.execute("INSERT INTO preva_bons_livraison (number, bon_charge_id, date, client_id, client_name, created_by) VALUES (?,?,?,?,?,?)",
                       (number, bid, _date(data.get("date")), bon["client_id"], bon["client_name"], user))
    _audit(deps, conn, user, "create", "preva_bon_livraison", cur.lastrowid, f"BL GROS {number} depuis {bon['number']}")
    return cur.lastrowid, number


# ─────────────────────────────────────────────
# 3) Ventes CHR
# ─────────────────────────────────────────────
def _modes(deps, data, required=True):
    mr, mp = data.get("mode_reglement"), data.get("mode_paiement")
    if required or mr:
        if mr not in deps["payment_modes"]:
            raise PrevaError("Mode de règlement invalide")
    if required or mp:
        if mp not in MODES_PAIEMENT:
            raise PrevaError("Mode de paiement invalide")
    return mr or None, mp or None


def create_vente(conn, deps, user, data):
    _begin_write(conn)
    rid = _request_id(data)
    if rid:
        dup = conn.execute("SELECT id, number FROM preva_ventes WHERE request_id=?", (rid,)).fetchone()
        if dup:
            return dup["id"], dup["number"]          # double clic / re-soumission : aucune seconde déduction
    date = _date(data.get("date"))
    vend = _vendeur(conn, data.get("vendeur_id"))
    client = resolve_client(conn, data.get("client_key"))
    mr, mp = _modes(deps, data)
    need = _lines_input(data)                         # lignes d'un même produit cumulées
    prods, prices = {}, {}
    for pid, q in need.items():
        p = prods[pid] = _product(conn, pid)
        have = stock_vendeur(conn, vend["id"], pid)   # source exclusive : chargements CHR du vendeur (jamais le stock général)
        if have <= 0:
            raise PrevaError(f"« {p['name']} » n'est pas disponible chez {vend['name']} : aucun Bon de charge CHR actif "
                             f"ne le lui a attribué ou son stock est épuisé")
        if q > have:
            raise PrevaError(f"Vente supérieure au stock vendeur pour {p['name']} ({vend['name']}) : disponible {_fmt(have)}, demandé {_fmt(q)}")
        pr = conn.execute("SELECT prix_chr FROM preva_prices WHERE product_id=?", (pid,)).fetchone()
        if not pr or pr["prix_chr"] <= 0:
            raise PrevaError(f"Prix CHR non défini pour {p['name']} : renseignez-le dans « Prix »")
        prices[pid] = pr["prix_chr"]
    number = deps["next_number"](conn, "preva_ventes", "PVT")
    cur = conn.execute(
        "INSERT INTO preva_ventes (number, date, vendeur_id, vendeur_name, client_id, client_name, mode_reglement, mode_paiement, notes, created_by, request_id) "
        "VALUES (?,?,?,?,?,?,?,?,?,?,?)",
        (number, date, vend["id"], vend["name"], client["id"], client["name"], mr, mp,
         (data.get("notes") or "").strip() or None, user, rid))
    vid = cur.lastrowid
    for pid, q in need.items():
        p = prods[pid]
        conn.execute("INSERT INTO preva_vente_lines (vente_id, product_id, product_code, product_name, packaging, quantity, unit_price) "
                     "VALUES (?,?,?,?,?,?,?)", (vid, pid, p["product_code"], p["name"], p["packaging"], q, prices[pid]))
        vb = stock_vendeur(conn, vend["id"], pid)
        _set_vendeur(conn, vend["id"], pid, -q)
        _ledger(conn, user, date, "VENTE_CHR", "VENDEUR", p, -q, vb, vendeur_id=vend["id"], client_label=client["name"],
                doc_type="vente", doc_id=vid, doc_number=number, sale_type="CHR", unit_price=prices[pid])
    montant = round(sum(q * prices[pid] for pid, q in need.items()), 2)
    deps["log_audit"](conn, user, "create", "preva_vente", vid,
           f"Vente CHR {number} — {vend['name']} → {client['name']} : " + ", ".join(f"{prods[k]['name']} ×{_fmt(v)}" for k, v in need.items()))
    if deps.get("notify"):
        deps["notify"](conn, "preva_vente", "Nouvelle vente CHR",
                       f"Vendeur : {vend['name']}\nClient : {client['name']}\nMontant : {montant:.2f} DH HT ({number})", "preva_ventes",
                       priority="INFORMATION", env="PREVA", entity_type="vente", entity_id=vid, section="preva_ventes",
                       dedup_key=f"evt:preva_vente:{vid}", user=user)
    return vid, number


def cancel_vente(conn, deps, user, vid, reason):
    _begin_write(conn)
    v = conn.execute("SELECT * FROM preva_ventes WHERE id=?", (vid,)).fetchone()
    if not v:
        raise PrevaError("Vente introuvable", 404)
    if v["status"] == "Annulé":
        raise PrevaError("Cette vente est déjà annulée")
    if v["facture_id"]:
        raise PrevaError("Vente déjà facturée : annulez d'abord la facture correspondante")
    today = _today()
    for ln in conn.execute("SELECT * FROM preva_vente_lines WHERE vente_id=?", (vid,)).fetchall():
        p = conn.execute("SELECT * FROM products WHERE id=?", (ln["product_id"],)).fetchone()
        vb = stock_vendeur(conn, v["vendeur_id"], ln["product_id"])
        _set_vendeur(conn, v["vendeur_id"], ln["product_id"], ln["quantity"])
        _ledger(conn, user, today, "ANNUL_VENTE_CHR", "VENDEUR", p, ln["quantity"], vb, vendeur_id=v["vendeur_id"],
                client_label=v["client_name"], doc_type="vente", doc_id=vid, doc_number=v["number"], sale_type="CHR",
                unit_price=ln["unit_price"], note=reason)
    conn.execute("UPDATE preva_ventes SET status='Annulé', cancelled_at=CURRENT_TIMESTAMP, cancelled_by=?, cancellation_reason=? WHERE id=?",
                 (user, reason, vid))
    _audit(deps, conn, user, "cancel", "preva_vente", vid, f"Annulation {v['number']} : {reason}")


# ─────────────────────────────────────────────
# 4) Factures (GROS à la demande, CHR mensuelle) + règlements
# ─────────────────────────────────────────────
def _insert_facture(conn, deps, user, ftype, date, client, vend, bon_id, ps, pe, mr, mp, due, lines):
    rate = float(get_setting(conn, "tva_rate") or 0)
    ht = round(sum(l["quantity"] * l["unit_price"] for l in lines), 2)
    tva = round(ht * rate / 100, 2)
    number = deps["next_number"](conn, "preva_factures", "PFA")
    cur = conn.execute(
        "INSERT INTO preva_factures (number, type, date, client_id, client_name, vendeur_id, vendeur_name, bon_charge_id, "
        "period_start, period_end, mode_reglement, mode_paiement, due_date, ht, tva_rate, tva, ttc, created_by) "
        "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (number, ftype, date, client["id"], client["name"], vend["id"] if vend else None, vend["name"] if vend else None,
         bon_id, ps, pe, mr, mp, due, ht, rate, tva, round(ht + tva, 2), user))
    fid = cur.lastrowid
    for l in lines:
        conn.execute("INSERT INTO preva_facture_lines (facture_id, product_id, product_code, product_name, packaging, quantity, unit_price, subtotal) "
                     "VALUES (?,?,?,?,?,?,?,?)",
                     (fid, l["product_id"], l["product_code"], l["product_name"], l["packaging"], l["quantity"],
                      l["unit_price"], round(l["quantity"] * l["unit_price"], 2)))
    return fid, number


def create_facture_gros(conn, deps, user, bid, data):
    bon = conn.execute("SELECT * FROM preva_bons_charge WHERE id=?", (bid,)).fetchone()
    if not bon:
        raise PrevaError("Bon de charge introuvable", 404)
    if bon["sale_type"] != "GROS":
        raise PrevaError("Une facture GROS ne peut être générée que depuis un bon de charge GROS")
    if bon["status"] != "Validé":
        raise PrevaError("Ce bon de charge est annulé")
    if conn.execute("SELECT 1 FROM preva_factures WHERE bon_charge_id=? AND status='Validé'", (bid,)).fetchone():
        raise PrevaError("Une facture existe déjà pour ce bon de charge")
    mr, mp = _modes(deps, data)
    client = conn.execute("SELECT * FROM preva_clients WHERE id=?", (bon["client_id"],)).fetchone()
    lines = [dict(r) for r in conn.execute("SELECT * FROM preva_bons_charge_lines WHERE bon_id=?", (bid,)).fetchall()]
    vend = conn.execute("SELECT * FROM preva_vendeurs WHERE id=?", (bon["vendeur_id"],)).fetchone()
    fid, number = _insert_facture(conn, deps, user, "GROS", _date(data.get("date")), client, vend, bid, None, None,
                                  mr, mp, data.get("due_date") or None, lines)
    _audit(deps, conn, user, "create", "preva_facture", fid, f"Facture GROS {number} depuis {bon['number']}")
    return [{"id": fid, "number": number}]


def generate_factures_chr(conn, deps, user, data):
    ps, pe = _date(data.get("period_start"), "Début de période"), _date(data.get("period_end"), "Fin de période")
    if ps > pe:
        raise PrevaError("La période est invalide (début après la fin)")
    mr, mp = _modes(deps, data)
    sql = "SELECT * FROM preva_ventes WHERE status='Validé' AND facture_id IS NULL AND date BETWEEN ? AND ?"
    args = [ps, pe]
    vend = None
    if data.get("vendeur_id"):
        vend = _vendeur(conn, data.get("vendeur_id"), must_be_active=False)
        sql += " AND vendeur_id=?"
        args.append(vend["id"])
    ventes = conn.execute(sql + " ORDER BY date, id", args).fetchall()
    if not ventes:
        raise PrevaError("Aucune vente CHR non facturée sur cette période")
    by_client = {}
    for v in ventes:
        by_client.setdefault(v["client_id"], []).append(v)
    created = []
    fdate = _date(data.get("date"))
    for cid, vs in by_client.items():
        client = conn.execute("SELECT * FROM preva_clients WHERE id=?", (cid,)).fetchone()
        agg = {}
        for v in vs:
            for ln in conn.execute("SELECT * FROM preva_vente_lines WHERE vente_id=?", (v["id"],)).fetchall():
                k = (ln["product_id"], ln["unit_price"])
                if k in agg:
                    agg[k]["quantity"] = round(agg[k]["quantity"] + ln["quantity"], 4)
                else:
                    agg[k] = dict(ln)
        fid, number = _insert_facture(conn, deps, user, "CHR", fdate, client, vend, None, ps, pe, mr, mp,
                                      data.get("due_date") or None, list(agg.values()))
        conn.executemany("UPDATE preva_ventes SET facture_id=? WHERE id=?", [(fid, v["id"]) for v in vs])
        created.append({"id": fid, "number": number})
        _audit(deps, conn, user, "create", "preva_facture", fid,
               f"Facture CHR {number} ({ps} → {pe}) : {len(vs)} vente(s) de {client['name']}")
    return created


def cancel_facture(conn, deps, user, fid, reason):
    f = conn.execute("SELECT * FROM preva_factures WHERE id=?", (fid,)).fetchone()
    if not f:
        raise PrevaError("Facture introuvable", 404)
    if f["status"] == "Annulé":
        raise PrevaError("Cette facture est déjà annulée")
    if conn.execute("SELECT 1 FROM preva_reglements WHERE facture_id=?", (fid,)).fetchone():
        raise PrevaError("Des règlements sont enregistrés : supprimez-les avant d'annuler la facture")
    conn.execute("UPDATE preva_ventes SET facture_id=NULL WHERE facture_id=?", (fid,))
    conn.execute("UPDATE preva_factures SET status='Annulé', cancelled_at=CURRENT_TIMESTAMP, cancelled_by=?, cancellation_reason=? WHERE id=?",
                 (user, reason, fid))
    _audit(deps, conn, user, "cancel", "preva_facture", fid, f"Annulation {f['number']} : {reason}")


def paid_total(conn, fid):
    return round(conn.execute("SELECT COALESCE(SUM(amount),0) s FROM preva_reglements WHERE facture_id=?", (fid,)).fetchone()["s"], 2)


def add_reglement(conn, deps, user, fid, data):
    f = conn.execute("SELECT * FROM preva_factures WHERE id=?", (fid,)).fetchone()
    if not f:
        raise PrevaError("Facture introuvable", 404)
    if f["status"] != "Validé":
        raise PrevaError("Facture annulée")
    mr, mp = _modes(deps, data, required=False)
    if not mr:
        raise PrevaError("Mode de règlement obligatoire")
    amount = _qty(data.get("amount"), "Montant")
    reste = round(f["ttc"] - paid_total(conn, fid), 2)
    if amount > reste + 0.005:
        raise PrevaError(f"Montant supérieur au reste à payer ({reste:.2f})")
    cur = conn.execute("INSERT INTO preva_reglements (facture_id, date, mode_reglement, mode_paiement, amount, reference, notes, created_by) "
                       "VALUES (?,?,?,?,?,?,?,?)",
                       (fid, _date(data.get("date")), mr, mp, amount, data.get("reference"), data.get("notes"), user))
    _audit(deps, conn, user, "create", "preva_reglement", cur.lastrowid, f"Règlement {amount:.2f} DH sur {f['number']} ({mr})", new=amount)
    return cur.lastrowid


# ─────────────────────────────────────────────
# 5) État mensuel vendeur + commissions
# ─────────────────────────────────────────────
def etat_vendeur(conn, vid, ps, pe):
    vend = _vendeur(conn, vid, must_be_active=False)
    ps, pe = _date(ps, "Début"), _date(pe, "Fin")
    if ps > pe:
        raise PrevaError("La période est invalide (début après la fin)")
    rows = {}

    def slot(pid, name):
        return rows.setdefault(pid, {"product_id": pid, "product_name": name, "stock_debut": 0.0, "charges": 0.0,
                                     "ventes": 0.0, "ca_ht": 0.0})
    for r in conn.execute("SELECT product_id, product_name, SUM(quantity) s FROM preva_movements WHERE scope='VENDEUR' AND vendeur_id=? "
                          "AND date < ? GROUP BY product_id", (vid, ps)):
        slot(r["product_id"], r["product_name"])["stock_debut"] = round(r["s"], 4)
    for r in conn.execute("SELECT product_id, product_name, mtype, SUM(quantity) s FROM preva_movements WHERE scope='VENDEUR' AND vendeur_id=? "
                          "AND date BETWEEN ? AND ? GROUP BY product_id, mtype", (vid, ps, pe)):
        s = slot(r["product_id"], r["product_name"])
        if r["mtype"] in ("CHARGE_CHR", "ANNUL_CHARGE_CHR"):
            s["charges"] = round(s["charges"] + r["s"], 4)
        elif r["mtype"] in ("VENTE_CHR", "ANNUL_VENTE_CHR"):
            s["ventes"] = round(s["ventes"] - r["s"], 4)
    for r in conn.execute("SELECT l.product_id, SUM(l.quantity*l.unit_price) ca FROM preva_vente_lines l JOIN preva_ventes v ON v.id=l.vente_id "
                          "WHERE v.status='Validé' AND v.vendeur_id=? AND v.date BETWEEN ? AND ? GROUP BY l.product_id", (vid, ps, pe)):
        if r["product_id"] in rows:
            rows[r["product_id"]]["ca_ht"] = round(r["ca"], 2)
    out = []
    for pid, s in rows.items():
        s["stock_final"] = round(s["stock_debut"] + s["charges"] - s["ventes"], 4)
        pr = conn.execute("SELECT prix_chr FROM preva_prices WHERE product_id=?", (pid,)).fetchone()
        s["prix_chr"] = pr["prix_chr"] if pr else 0
        if any((s["stock_debut"], s["charges"], s["ventes"], s["stock_final"])):
            out.append(s)
    out.sort(key=lambda x: x["product_name"] or "")
    tva_rate = float(get_setting(conn, "tva_rate") or 0)
    ca_ht = round(sum(s["ca_ht"] for s in out), 2)
    qte = round(sum(s["ventes"] for s in out), 4)
    # Base propre au vendeur ; à défaut, réglage global (défaut : CA HT)
    base_type = vend["commission_base"] if vend["commission_base"] in COMMISSION_BASES else (get_setting(conn, "commission_base") or "ca_ht")
    base = {"ca_ht": ca_ht, "ca_ttc": round(ca_ht * (1 + tva_rate / 100), 2), "quantite": qte}.get(base_type, ca_ht)
    taux = vend["commission_rate"] or 0
    commission = round(base * taux if base_type == "quantite" else base * taux / 100, 2)
    ventes_detail = [dict(r) for r in conn.execute(
        "SELECT v.date, v.number, v.client_name, v.mode_reglement, v.mode_paiement, l.product_name, l.quantity, l.unit_price AS prix_chr, "
        "ROUND(l.quantity*l.unit_price,2) AS total FROM preva_vente_lines l JOIN preva_ventes v ON v.id=l.vente_id "
        "WHERE v.status='Validé' AND v.vendeur_id=? AND v.date BETWEEN ? AND ? ORDER BY v.date, v.id, l.id", (vid, ps, pe))]
    charges_detail = [dict(r) for r in conn.execute(
        "SELECT b.date, b.number, l.product_name, l.quantity FROM preva_bons_charge_lines l JOIN preva_bons_charge b ON b.id=l.bon_id "
        "WHERE b.status='Validé' AND b.sale_type='CHR' AND b.vendeur_id=? AND b.date BETWEEN ? AND ? ORDER BY b.date, b.id, l.id", (vid, ps, pe))]
    return {"vendeur": dict(vend), "period_start": ps, "period_end": pe, "lines": out,
            "ventes_detail": ventes_detail, "charges_detail": charges_detail,
            "ca_ttc": round(ca_ht * (1 + tva_rate / 100), 2), "tva_rate": tva_rate,
            "totals": {"charges": round(sum(s["charges"] for s in out), 4), "ventes": qte, "ca_ht": ca_ht,
                       "stock_debut": round(sum(s["stock_debut"] for s in out), 4),
                       "stock_final": round(sum(s["stock_final"] for s in out), 4)},
            "commission": {"base_type": base_type, "base_amount": base, "taux": taux, "montant": commission,
                           "total_ventes": ca_ht}}


def save_commission(conn, deps, user, data):
    e = etat_vendeur(conn, data.get("vendeur_id"), data.get("period_start"), data.get("period_end"))
    c, v = e["commission"], e["vendeur"]
    old = conn.execute("SELECT * FROM preva_commissions WHERE vendeur_id=? AND period_start=? AND period_end=?",
                       (v["id"], e["period_start"], e["period_end"])).fetchone()
    conn.execute("INSERT INTO preva_commissions (vendeur_id, period_start, period_end, total_ventes, base_type, base_amount, taux, commission, created_by) "
                 "VALUES (?,?,?,?,?,?,?,?,?) ON CONFLICT(vendeur_id, period_start, period_end) DO UPDATE SET "
                 "total_ventes=excluded.total_ventes, base_type=excluded.base_type, base_amount=excluded.base_amount, "
                 "taux=excluded.taux, commission=excluded.commission, created_by=excluded.created_by, created_at=CURRENT_TIMESTAMP",
                 (v["id"], e["period_start"], e["period_end"], c["total_ventes"], c["base_type"], c["base_amount"], c["taux"], c["montant"], user))
    _audit(deps, conn, user, "update" if old else "create", "preva_commission", v["id"],
           f"Commission {v['name']} {e['period_start']}→{e['period_end']}", old=old["commission"] if old else None, new=c["montant"])
    return e


# ─────────────────────────────────────────────
# 6) État des règlements vendeurs + Tableau de bord
#    Source de vérité UNIQUE : settlements_data() (le tableau de bord réutilise exactement ces chiffres).
#    Règles (voir PREVA_VCF_HANDOFF.md) :
#      • Vente  = opération validée : vente CHR (preva_ventes) ou bon de charge GROS (prix Gros figé), montants HT.
#      • Encaissé = montant de l'opération si le paiement est « Comptant » (CHR : mode_paiement de la vente ;
#                   GROS : mode_paiement de la facture GROS non annulée liée au bon de charge) ; sinon 0.
#      • Remis   = somme des remises validées (preva_remises) du vendeur pour le type (GROS/CHR).
#      • Reste à remettre = Encaissé − Remis. Jamais calculé à partir du stock physique.
# ─────────────────────────────────────────────
REMISE_MODES = ["Espèces", "Chèque", "Virement", "Autre"]
EPS = 0.005


def _operations(conn, ps=None, pe=None, stype=None, vid=None, region=None, client_id=None):
    """Liste des opérations de vente validées (CHR + GROS), chacune avec montant et encaissé."""
    ops = []
    date_sql, date_args = "", []
    if ps:
        date_sql += " AND {t}.date >= ?"
        date_args.append(ps)
    if pe:
        date_sql += " AND {t}.date <= ?"
        date_args.append(pe)

    def extra(t):
        s, a = "", []
        if vid:
            s += f" AND {t}.vendeur_id=?"
            a.append(int(vid))
        if client_id:
            s += f" AND {t}.client_id=?"
            a.append(int(client_id))
        if region:
            s += " AND pv.region=?"
            a.append(region)
        return s, a

    if stype in (None, "", "CHR"):
        es, ea = extra("v")
        for r in conn.execute(
                "SELECT v.id, v.date, v.number, v.vendeur_id, v.client_id, v.client_name, v.mode_reglement, v.mode_paiement, "
                "ROUND(COALESCE(SUM(l.quantity*l.unit_price),0),2) AS montant, GROUP_CONCAT(l.product_name, ', ') AS produits "
                "FROM preva_ventes v JOIN preva_vendeurs pv ON pv.id=v.vendeur_id LEFT JOIN preva_vente_lines l ON l.vente_id=v.id "
                "WHERE v.status='Validé'" + date_sql.format(t="v") + es + " GROUP BY v.id", date_args + ea):
            ops.append({"type": "CHR", "doc_type": "vente", "doc_id": r["id"], "date": r["date"], "document": r["number"],
                        "vendeur_id": r["vendeur_id"], "client_id": r["client_id"], "client": r["client_name"],
                        "produits": r["produits"] or "", "montant": r["montant"], "mode_reglement": r["mode_reglement"],
                        "mode_paiement": r["mode_paiement"]})
    if stype in (None, "", "GROS"):
        es, ea = extra("b")
        for r in conn.execute(
                "SELECT b.id, b.date, b.number, b.vendeur_id, b.client_id, b.client_name, "
                "ROUND(COALESCE(SUM(l.quantity*l.unit_price),0),2) AS montant, GROUP_CONCAT(l.product_name, ', ') AS produits, "
                "(SELECT f.mode_paiement FROM preva_factures f WHERE f.bon_charge_id=b.id AND f.status='Validé' ORDER BY f.id DESC LIMIT 1) AS f_paiement, "
                "(SELECT f.mode_reglement FROM preva_factures f WHERE f.bon_charge_id=b.id AND f.status='Validé' ORDER BY f.id DESC LIMIT 1) AS f_reglement "
                "FROM preva_bons_charge b JOIN preva_vendeurs pv ON pv.id=b.vendeur_id LEFT JOIN preva_bons_charge_lines l ON l.bon_id=b.id "
                "WHERE b.status='Validé' AND b.sale_type='GROS'" + date_sql.format(t="b") + es + " GROUP BY b.id", date_args + ea):
            ops.append({"type": "GROS", "doc_type": "bon_charge", "doc_id": r["id"], "date": r["date"], "document": r["number"],
                        "vendeur_id": r["vendeur_id"], "client_id": r["client_id"], "client": r["client_name"],
                        "produits": r["produits"] or "", "montant": r["montant"], "mode_reglement": r["f_reglement"],
                        "mode_paiement": r["f_paiement"]})
    for o in ops:
        o["encaisse"] = o["montant"] if o["mode_paiement"] == "Comptant" else 0.0
    ops.sort(key=lambda o: (o["date"], o["doc_type"], o["doc_id"]))
    return ops


def _remises_sum(conn, ps=None, pe=None, stype=None, vid=None):
    sql, args = "SELECT vendeur_id, sale_type, ROUND(SUM(amount),2) AS s FROM preva_remises WHERE status='Validé'", []
    for col, val, op in (("date", ps, ">="), ("date", pe, "<="), ("sale_type", stype, "="), ("vendeur_id", vid, "=")):
        if val:
            sql += f" AND {col} {op} ?"
            args.append(val)
    return {(r["vendeur_id"], r["sale_type"]): r["s"] for r in conn.execute(sql + " GROUP BY vendeur_id, sale_type", args)}


def _etat_reglement(encaisse, remis):
    reste = round(encaisse - remis, 2)
    if encaisse <= EPS and remis <= EPS:
        return "Sans objet"
    if reste <= EPS:
        return "Soldé"
    return "Partiel" if remis > EPS else "À régler"


def settlements_data(conn, ps=None, pe=None, stype=None, vid=None, region=None):
    stype = (stype or "").upper() or None
    if stype not in (None, "GROS", "CHR"):
        raise PrevaError("Type invalide : GROS, CHR ou Tous")
    if ps and pe and ps > pe:
        raise PrevaError("La période est invalide (début après la fin)")
    ops = _operations(conn, ps, pe, stype, vid, region)
    remises = _remises_sum(conn, ps, pe, stype, vid)
    agg = {}
    for o in ops:
        a = agg.setdefault((o["vendeur_id"], o["type"]), {"ventes": 0.0, "encaisse": 0.0, "nb_ventes": 0})
        a["ventes"] += o["montant"]
        a["encaisse"] += o["encaisse"]
        a["nb_ventes"] += 1
    for k in remises:
        agg.setdefault(k, {"ventes": 0.0, "encaisse": 0.0, "nb_ventes": 0})
    vq, vargs = "SELECT * FROM preva_vendeurs WHERE 1=1", []
    if vid:
        vq += " AND id=?"
        vargs.append(int(vid))
    if region:
        vq += " AND region=?"
        vargs.append(region)
    rows = []
    for v in conn.execute(vq + " ORDER BY name", vargs).fetchall():
        keys = sorted(k for k in agg if k[0] == v["id"] and (not stype or k[1] == stype))
        if not keys and not stype:
            keys = [(v["id"], None)]
            agg[(v["id"], None)] = {"ventes": 0.0, "encaisse": 0.0, "nb_ventes": 0}
        for k in keys:
            a = agg[k]
            remis = remises.get(k, 0.0) if k[1] else 0.0
            rows.append({"vendeur_id": v["id"], "vendeur": v["name"], "region": v["region"], "phone": v["phone"],
                         "type": k[1] or "—", "ventes": round(a["ventes"], 2), "nb_ventes": a["nb_ventes"],
                         "encaisse": round(a["encaisse"], 2), "remis": round(remis, 2),
                         "reste": round(a["encaisse"] - remis, 2), "etat": _etat_reglement(a["encaisse"], remis)})
    tot = {"ventes": round(sum(r["ventes"] for r in rows), 2), "encaisse": round(sum(r["encaisse"] for r in rows), 2),
           "remis": round(sum(r["remis"] for r in rows), 2), "nb_ventes": sum(r["nb_ventes"] for r in rows)}
    tot["reste"] = round(tot["encaisse"] - tot["remis"], 2)
    for t in ("GROS", "CHR"):
        tot["ca_" + t.lower()] = round(sum(r["ventes"] for r in rows if r["type"] == t), 2)
    tot["nb_soldes"] = sum(1 for r in rows if r["etat"] == "Soldé")
    tot["nb_partiels"] = sum(1 for r in rows if r["etat"] == "Partiel")
    tot["nb_a_regler"] = sum(1 for r in rows if r["etat"] == "À régler")
    return {"rows": rows, "totals": tot, "ops": ops}


def _reste_cumule(conn, vid, stype):
    """Reste à remettre TOUTES périodes confondues (sert de plafond pour une nouvelle remise)."""
    enc = sum(o["encaisse"] for o in _operations(conn, None, None, stype, vid))
    rem = _remises_sum(conn, None, None, stype, vid).get((int(vid), stype), 0.0)
    return round(enc - rem, 2)


def add_remise(conn, deps, user, data):
    vend = _vendeur(conn, data.get("vendeur_id"), must_be_active=False)
    stype = str(data.get("sale_type") or "").upper()
    if stype not in TYPES_VENTE:
        raise PrevaError("Type de vente obligatoire : GROS ou CHR")
    mode = data.get("mode_reglement")
    if mode not in REMISE_MODES:
        raise PrevaError("Mode de règlement invalide (Espèces, Chèque, Virement ou Autre)")
    amount = _qty(data.get("amount"), "Montant")
    reste = _reste_cumule(conn, vend["id"], stype)
    if amount > reste + EPS:
        raise PrevaError(f"Remise supérieure au reste à remettre ({max(reste, 0):.2f} DH) pour {vend['name']} — {stype}")
    cur = conn.execute("INSERT INTO preva_remises (vendeur_id, sale_type, date, amount, mode_reglement, reference, notes, created_by) "
                       "VALUES (?,?,?,?,?,?,?,?)",
                       (vend["id"], stype, _date(data.get("date")), amount, mode,
                        (data.get("reference") or "").strip() or None, (data.get("notes") or "").strip() or None, user))
    _audit(deps, conn, user, "create", "preva_remise", cur.lastrowid,
           f"Remise {amount:.2f} DH de {vend['name']} ({stype}, {mode})", new=amount)
    return cur.lastrowid


def cancel_remise(conn, deps, user, rid, reason):
    r = conn.execute("SELECT * FROM preva_remises WHERE id=?", (rid,)).fetchone()
    if not r:
        raise PrevaError("Remise introuvable", 404)
    if r["status"] == "Annulé":
        raise PrevaError("Cette remise est déjà annulée")
    conn.execute("UPDATE preva_remises SET status='Annulé', cancelled_at=CURRENT_TIMESTAMP, cancelled_by=?, cancellation_reason=? WHERE id=?",
                 (user, reason, rid))
    _audit(deps, conn, user, "cancel", "preva_remise", rid, f"Annulation remise {r['amount']:.2f} DH (vendeur {r['vendeur_id']}) : {reason}", old=r["amount"])


def fiche_reglement_vendeur(conn, vid, ps, pe, stype, client_id=None):
    vend = _vendeur(conn, vid, must_be_active=False)
    data = settlements_data(conn, ps, pe, stype, vend["id"])
    # Imputation indicative FIFO des remises sur les opérations (le total n'en dépend pas).
    pool = {t: _remises_sum(conn, None, None, t, vend["id"]).get((vend["id"], t), 0.0) for t in TYPES_VENTE}
    alloc = {}
    for o in _operations(conn, None, None, stype or None, vend["id"]):
        take = min(o["encaisse"], pool[o["type"]])
        pool[o["type"]] = round(pool[o["type"]] - take, 4)
        alloc[(o["doc_type"], o["doc_id"])] = round(take, 2)
    ops = []
    for o in data["ops"]:
        if client_id and o["client_id"] != int(client_id):
            continue
        o = dict(o)
        o["remis"] = alloc.get((o["doc_type"], o["doc_id"]), 0.0)
        o["reste"] = round(o["encaisse"] - o["remis"], 2)
        ops.append(o)
    sql, args = "SELECT * FROM preva_remises WHERE vendeur_id=?", [vend["id"]]
    for col, val, op in (("date", ps, ">="), ("date", pe, "<="), ("sale_type", stype, "=")):
        if val:
            sql += f" AND {col} {op} ?"
            args.append(val)
    remises = [dict(r) for r in conn.execute(sql + " ORDER BY date DESC, id DESC", args)]
    tot = data["totals"]
    return {"vendeur": dict(vend), "period_start": ps, "period_end": pe, "type": stype or "Tous", "lignes": data["rows"],
            "totals": tot, "etat": _etat_reglement(tot["encaisse"], tot["remis"]), "operations": ops, "remises": remises,
            "reste_cumule": {t: _reste_cumule(conn, vend["id"], t) for t in TYPES_VENTE}}


def _period(args):
    """Bornes de période du tableau de bord : today | week | month | year | custom."""
    p = (args.get("period") or "month").lower()
    t = datetime.date.today()
    if p == "today":
        return t.isoformat(), t.isoformat()
    if p == "week":
        s = t - datetime.timedelta(days=t.weekday())
        return s.isoformat(), (s + datetime.timedelta(days=6)).isoformat()
    if p == "month":
        s = t.replace(day=1)
        e = (s.replace(day=28) + datetime.timedelta(days=4)).replace(day=1) - datetime.timedelta(days=1)
        return s.isoformat(), e.isoformat()
    if p == "year":
        return f"{t.year}-01-01", f"{t.year}-12-31"
    if p == "custom":
        return _date(args.get("start"), "Début de période"), _date(args.get("end"), "Fin de période")
    raise PrevaError("Période invalide")


def tableau_bord(conn, args):
    ps, pe = _period(args)
    stype = (args.get("type") or "").upper() or None
    st = settlements_data(conn, ps, pe, stype)
    ops, tot = st["ops"], st["totals"]
    # Évolution du CA : par jour (≤ 62 jours) sinon par mois
    monthly = (datetime.date.fromisoformat(pe) - datetime.date.fromisoformat(ps)).days > 62
    serie = {}
    for o in ops:
        k = o["date"][:7] if monthly else o["date"]
        s = serie.setdefault(k, {"GROS": 0.0, "CHR": 0.0})
        s[o["type"]] += o["montant"]
    evolution = [{"label": k, "gros": round(v["GROS"], 2), "chr": round(v["CHR"], 2)} for k, v in sorted(serie.items())]
    # Stock PREVA (stock existant uniquement)
    g = lambda q, *a: conn.execute(q, a).fetchone()[0] or 0
    low = [dict(r) for r in conn.execute(
        "SELECT p.name, p.packaging, COALESCE(s.quantity,0) AS qty, p.low_stock_threshold AS seuil FROM products p "
        "LEFT JOIN preva_stock s ON s.product_id=p.id WHERE p.type='finished' AND COALESCE(p.low_stock_threshold,0) > 0 "
        "AND COALESCE(s.quantity,0) <= p.low_stock_threshold ORDER BY qty LIMIT 10")]
    msql = ("SELECT product_name, ROUND(SUM(-quantity),4) AS sorti FROM preva_movements WHERE scope='PREVA' AND doc_type='bon_charge' "
            "AND date BETWEEN ? AND ?")
    margs = [ps, pe]
    if stype:
        msql += " AND sale_type=?"
        margs.append(stype)
    top = [dict(r) for r in conn.execute(msql + " GROUP BY product_id HAVING sorti > 0 ORDER BY sorti DESC LIMIT 5", margs)]
    vals = g("SELECT SUM(s.quantity*pr.prix_gros) FROM preva_stock s JOIN preva_prices pr ON pr.product_id=s.product_id")
    return {"period_start": ps, "period_end": pe, "type": stype or "Tous",
            "kpi": {"ca": tot["ventes"], "ca_gros": tot["ca_gros"], "ca_chr": tot["ca_chr"], "encaissements": tot["encaisse"],
                    "remises": tot["remis"], "reste_a_remettre": tot["reste"], "nb_ventes": tot["nb_ventes"],
                    "vendeurs_actifs": len({o["vendeur_id"] for o in ops}), "clients_actifs": len({o["client_id"] for o in ops if o["client_id"]})},
            "evolution": evolution, "vendeurs": st["rows"],
            "stock": {"total": g("SELECT SUM(quantity) FROM preva_stock"), "valeur_prix_gros": round(vals, 2), "stock_faible": low, "plus_sortis": top},
            "reglements": {"a_remettre": tot["encaisse"], "remis": tot["remis"], "reste": tot["reste"], "soldes": tot["nb_soldes"],
                           "partiels": tot["nb_partiels"], "a_regler": tot["nb_a_regler"]}}


# ─────────────────────────────────────────────
# Documents imprimables (en-tête officiel PREVA)
# ─────────────────────────────────────────────
def _h(x):
    return html.escape("" if x is None else str(x))


def _money(x):
    return f"{float(x or 0):,.2f}".replace(",", " ").replace(".", ",")


def _dh(x):
    return f"{_money(x)} DH"


PRINT_CSS = """
@page{size:A4 portrait;margin:14mm 14mm 34mm 14mm}
*{box-sizing:border-box}
html{-webkit-print-color-adjust:exact;print-color-adjust:exact}
body{font-family:Calibri,Arial,sans-serif;font-size:12.5px;line-height:1.45;color:#1b1b1b;margin:0}
.head{text-align:center;padding-bottom:8px;border-bottom:2px solid #622423;margin-bottom:16px}
.head h1{font:700 26px Cambria,Georgia,serif;color:#243F60;margin:0;letter-spacing:1.5px}
.head p{margin:3px 0 0;font-size:11px;color:#555}
.docbar{position:relative;min-height:48px;display:flex;justify-content:flex-end;align-items:flex-end;margin:0 0 14px;padding-bottom:6px;border-bottom:1px solid #999}
.doc-title{position:absolute;left:40%;bottom:6px;transform:translateX(-50%);text-align:center;white-space:nowrap;font:700 22px Cambria,Georgia,serif;color:#243F60;letter-spacing:.5px;text-transform:uppercase}
.doc-title small{display:block;font:600 12px Calibri,Arial,sans-serif;color:#622423;letter-spacing:.5px;margin-top:2px}
.doc-num{text-align:right;white-space:nowrap;position:relative;z-index:1}.doc-num .n-lbl{font:800 19px Calibri,Arial,sans-serif;color:#000}.doc-num .n-val{font:500 14px Calibri,Arial,sans-serif;color:#000}
.cancelled{display:inline-block;border:2px solid #b00020;color:#b00020;font-weight:700;padding:1px 8px;margin-top:4px;font-size:12px}
.infos{display:flex;gap:14px;margin-bottom:16px}
.box{flex:1;border:1px solid #aaa;padding:8px 10px;break-inside:avoid}
.box h4{margin:0 0 5px;font-size:10.5px;letter-spacing:.8px;text-transform:uppercase;color:#622423;border-bottom:1px solid #ddd;padding-bottom:3px}
.box p{margin:2px 0}.box .lbl{color:#555}
table{width:100%;border-collapse:collapse}
table.lines{margin:6px 0 10px}
.lines th{background:#e9edf3;color:#243F60;border:1px solid #777;padding:7px 8px;font-size:11.5px;text-align:left}
.lines td{border:1px solid #bbb;padding:7px 8px;vertical-align:top}
.lines thead{display:table-header-group}.lines tr{break-inside:avoid;page-break-inside:avoid}
.lines tbody tr:nth-child(even) td{background:#f8f8f8}
.lines .n,.lines th.n{text-align:right;white-space:nowrap}
.lines tfoot td{font-weight:700;background:#f0f0f0}
.tot{width:50%;margin-left:auto;margin-top:6px;break-inside:avoid}
.tot td{border:1px solid #bbb;padding:6px 9px}.tot td.n{text-align:right;white-space:nowrap}
.tot tr.grand td{background:#e9edf3;font-weight:700;font-size:14px;border-color:#777}
h3.sec{font:700 13px Cambria,Georgia,serif;color:#243F60;margin:16px 0 4px;break-after:avoid}
.cond{margin-top:12px;border:1px solid #ccc;padding:8px 10px;break-inside:avoid}
.cond h4{margin:0 0 4px;font-size:10.5px;letter-spacing:.8px;text-transform:uppercase;color:#622423}
.cond p{margin:2px 0}
.sigs{display:flex;gap:24px;margin-top:30px;break-inside:avoid;page-break-inside:avoid}
.sigs.one{justify-content:center}
.sigs div{width:200px;max-width:48%;flex:0 0 auto;border:1px solid #666;height:100px;padding:6px;text-align:center;font-weight:700;font-size:12px}
.sigs.two{justify-content:space-between}
.foot{position:fixed;bottom:0;left:0;right:0;border-top:2px solid #622423;text-align:center;font-size:9pt;line-height:1.4;color:#333;padding-top:4px;background:#fff}
@media screen{body{max-width:210mm;margin:0 auto;padding:10mm 14mm 120px}}
.noprint{padding:8px;background:#f4f4f4;text-align:center}@media print{.noprint{display:none}}
"""


def _page(title, body):
    s = SOCIETE
    foot = (f"Siège : {s['siege']} - Tél : {s['tel']} - Email : {s['email']}<br>"
            f"{s['capital']} - R.C : {s['rc']} - I.F : {s['if']} - T.P : {s['tp']} - I.C.E : {s['ice']}<br>"
            f"Compte bancaire : {s['rib']}")
    return (f"<!DOCTYPE html><html lang='fr'><head><meta charset='utf-8'><title>{_h(title)}</title><style>{PRINT_CSS}</style></head><body>"
            f"<div class='noprint'><button onclick='window.print()'>🖨 Imprimer</button></div>"
            f"<div class='head'><h1>{s['nom']}</h1></div>{body}<div class='foot'>{foot}</div></body></html>")


def _sigs(*names):
    cls = "one" if len(names) == 1 else "two"
    return f"<div class='sigs {cls}'>" + "".join(f"<div>{n}</div>" for n in names) + "</div>"


def _docbar(title, number, sub="", cancelled=False, label="N° :"):
    sub_html = f"<small>{_h(sub)}</small>" if sub else ""
    tag = "<div class='cancelled'>ANNULÉ</div>" if cancelled else ""
    return (f"<div class='docbar'><div class='doc-title'>{_h(title)}{sub_html}</div>"
            f"<div class='doc-num'><span class='n-lbl'>{_h(label)}</span> <span class='n-val'>{_h(number)}</span>{tag}</div></div>")


def _box(title, rows):
    """rows : liste de (libellé, valeur) ; les valeurs vides sont ignorées."""
    inner = "".join(f"<p><span class='lbl'>{_h(k)} :</span> <b>{_h(v)}</b></p>" for k, v in rows if v not in (None, ""))
    return f"<div class='box'><h4>{_h(title)}</h4>{inner}</div>"


def _cond(title, rows):
    inner = "".join(f"<p><b>{_h(k)} :</b> {_h(v)}</p>" for k, v in rows if v not in (None, ""))
    return f"<div class='cond'><h4>{_h(title)}</h4>{inner}</div>" if inner else ""


def _lines_table(lines, with_price, price_label="Prix unitaire HT"):
    head = ("<tr><th>Désignation</th><th>Conditionnement</th><th class='n'>Qté</th>"
            + (f"<th class='n'>{price_label}</th><th class='n'>Montant HT</th>" if with_price else "") + "</tr>")
    rows = ""
    for l in lines:
        rows += (f"<tr><td>{_h(l['product_name'])}</td><td>{_h(l['packaging'] or '—')}</td>"
                 f"<td class='n'>{_fmt(l['quantity'])}</td>")
        if with_price:
            pu = float(l["unit_price"] or 0)
            rows += f"<td class='n'>{_dh(pu)}</td><td class='n'>{_dh(l['quantity'] * pu)}</td>"
        rows += "</tr>"
    return f"<table class='lines'><thead>{head}</thead><tbody>{rows}</tbody></table>"


def _notes(text):
    return f"<div class='cond'><h4>Observations</h4><p>{_h(text)}</p></div>" if text else ""


def render_print(conn, doc, ident, args):
    def one(sql, *p):
        r = conn.execute(sql, p).fetchone()
        if not r:
            raise PrevaError("Document introuvable", 404)
        return r

    if doc == "bon_charge":
        # Document de prise en charge : AUCUN prix, AUCUN montant, AUCUNE TVA (GROS comme CHR).
        b = one("SELECT * FROM preva_bons_charge WHERE id=?", ident)
        ls = conn.execute("SELECT * FROM preva_bons_charge_lines WHERE bon_id=? ORDER BY id", (ident,)).fetchall()
        gros = b["sale_type"] == "GROS"
        body = (_docbar("Bon de charge", b["number"], "", b["status"] == "Annulé")
                + "<div class='infos'>"
                + _box("Vendeur", [("Nom", b["vendeur_name"])])
                + _box("Informations", [("Date", b["date"]),
                                        ("Client", b["client_name"] if gros else None)])
                + "</div>" + _lines_table(ls, False) + _notes(b["notes"]) + _sigs("Signature Vendeur"))
        return _page(b["number"], body)
    if doc == "bon_livraison":
        # Livraison GROS : prix Gros FIGÉ à la création du bon de charge (preva_bons_charge_lines.unit_price).
        d = one("SELECT * FROM preva_bons_livraison WHERE id=?", ident)
        b = one("SELECT * FROM preva_bons_charge WHERE id=?", d["bon_charge_id"])
        ls = conn.execute("SELECT * FROM preva_bons_charge_lines WHERE bon_id=? ORDER BY id", (b["id"],)).fetchall()
        total_ht = round(sum(l["quantity"] * float(l["unit_price"] or 0) for l in ls), 2)
        cl = conn.execute("SELECT * FROM preva_clients WHERE id=?", (d["client_id"],)).fetchone() if d["client_id"] else None
        body = (_docbar("Bon de livraison", d["number"], "", d["status"] == "Annulé")
                + "<div class='infos'>"
                + _box("Client", [("Nom", d["client_name"]), ("Adresse", cl["address"] if cl else None),
                                  ("Ville", cl["city"] if cl else None), ("I.C.E", cl["ice"] if cl else None)])
                + _box("Informations", [("Date", d["date"]), ("Vendeur", b["vendeur_name"]), ("Réf. bon de charge", b["number"])])
                + "</div>" + _lines_table(ls, True)
                + f"<table class='tot'><tr class='grand'><td>Total HT</td><td class='n'>{_dh(total_ht)}</td></tr></table>"
                + _sigs("Signature Vendeur", "Signature Client"))
        return _page(d["number"], body)
    if doc == "facture":
        f = one("SELECT * FROM preva_factures WHERE id=?", ident)
        ls = conn.execute("SELECT * FROM preva_facture_lines WHERE facture_id=? ORDER BY id", (ident,)).fetchall()
        cl = conn.execute("SELECT * FROM preva_clients WHERE id=?", (f["client_id"],)).fetchone()
        paid = paid_total(conn, ident)
        ref_rows = []
        if f["bon_charge_id"]:
            bc = conn.execute("SELECT number FROM preva_bons_charge WHERE id=?", (f["bon_charge_id"],)).fetchone()
            bl = conn.execute("SELECT number FROM preva_bons_livraison WHERE bon_charge_id=? AND status='Validé' ORDER BY id DESC",
                              (f["bon_charge_id"],)).fetchone()
            ref_rows = [("Réf. bon de livraison", bl["number"] if bl else None), ("Réf. bon de charge", bc["number"] if bc else None)]
        if f["period_start"]:
            ref_rows.append(("Période", f"{f['period_start']} → {f['period_end']}"))
        body = (_docbar("Facture", f["number"], "", f["status"] == "Annulé")
                + "<div class='infos'>"
                + _box("Client", [("Nom", f["client_name"]), ("Adresse", cl["address"] if cl else None),
                                  ("Ville", cl["city"] if cl else None), ("I.C.E", cl["ice"] if cl else None)])
                + _box("Informations", [("Date", f["date"]), ("Vendeur", f["vendeur_name"])] + ref_rows)
                + "</div>" + _lines_table(ls, True)
                + f"<table class='tot'><tr><td>Total HT</td><td class='n'>{_dh(f['ht'])}</td></tr>"
                  f"<tr><td>TVA {_fmt(f['tva_rate'])} %</td><td class='n'>{_dh(f['tva'])}</td></tr>"
                  f"<tr class='grand'><td>Total TTC</td><td class='n'>{_dh(f['ttc'])}</td></tr></table>"
                + _cond("Conditions de règlement", [("Mode de règlement", f["mode_reglement"]), ("Mode de paiement", f["mode_paiement"]),
                                                    ("Échéance", f["due_date"])])
                + _sigs("Signature Vendeur", "Signature Client"))
        return _page(f["number"], body)
    if doc == "bon_commande":
        # Transfert interne VCF → PREVA : aucun prix (ce n'est pas une vente).
        o = one("SELECT * FROM preva_bons_commande WHERE id=?", ident)
        ls = conn.execute("SELECT * FROM preva_bons_commande_lines WHERE bon_id=? ORDER BY id", (ident,)).fetchall()
        body = (_docbar("Bon de commande", o["number"], "Transfert interne VCF → PREVA", o["status"] == "Annulé")
                + "<div class='infos'>"
                + _box("Informations", [("Date", o["date"]), ("Origine", "VCF (Vinaigrerie Continentale de Fès)"), ("Destination", "PREVA Distribution")])
                + "</div>" + _lines_table(ls, False) + _notes(o["notes"]) + _sigs("Signature Société"))
        return _page(o["number"], body)
    if doc == "commande_vcf":
        # Commande PREVA → VCF : mêmes données financières que le document VCF (prix distributeur, TVA par taux, TTC).
        o = one("SELECT * FROM inter_orders WHERE id=?", ident)
        ls = conn.execute("SELECT * FROM inter_order_lines WHERE order_id=? ORDER BY id", (ident,)).fetchall()
        rows = "".join(f"<tr><td>{_h(l['product_name'])}{(' — ' + _h(l['packaging'])) if l['packaging'] else ''}</td>"
                       f"<td class='n'>{_fmt(l['quantity'])}</td><td class='n'>{_dh(l['unit_price'])}</td><td class='n'>{_dh(l['ht'])}</td></tr>"
                       for l in ls)
        by = {}
        for l in ls:
            b = by.setdefault(l["tva_rate"], 0.0)
            by[l["tva_rate"]] = round(b + l["tva"], 2)
        tva_rows = "".join(f"<tr><td>TVA {_fmt(r)} %</td><td class='n'>{_dh(m)}</td></tr>" for r, m in sorted(by.items()))
        body = (_docbar("Commande à VCF", o["number"], "Commande inter-sociétés")
                + "<div class='infos'>"
                + _box("Fournisseur", [("Société", "VCF (Vinaigrerie Continentale de Fès)")])
                + _box("Informations", [("Date", o["date"]), ("Origine", o["origin"]), ("Type de prix", o["price_type"]), ("Statut", o["status"])])
                + "</div><table class='lines'><thead><tr><th>Désignation</th><th class='n'>Quantité</th><th class='n'>Prix unitaire HT</th>"
                  "<th class='n'>Total HT</th></tr></thead><tbody>" + rows + "</tbody></table>"
                + f"<table class='tot'><tr><td>Total HT</td><td class='n'>{_dh(o['total_ht'])}</td></tr>{tva_rows}"
                  f"<tr class='grand'><td>Total TTC</td><td class='n'>{_dh(o['total_ttc'])}</td></tr></table>"
                + _notes(o["notes"]) + _sigs("Signature PREVA", "Responsable VCF"))
        return _page(o["number"], body)
    if doc == "etat_vendeur":
        e = etat_vendeur(conn, ident, args.get("start"), args.get("end"))
        rows = "".join(
            f"<tr><td>{_h(l['product_name'])}</td><td class='n'>{_fmt(l['stock_debut'])}</td><td class='n'>{_fmt(l['charges'])}</td>"
            f"<td class='n'>{_fmt(l['ventes'])}</td><td class='n'>{_fmt(l['stock_final'])}</td><td class='n'>{_dh(l['prix_chr'])}</td>"
            f"<td class='n'>{_dh(l['ca_ht'])}</td></tr>" for l in e["lines"])
        t, c = e["totals"], e["commission"]
        base_label = {"ca_ht": "CA HT", "ca_ttc": "CA TTC", "quantite": "Quantité"}.get(c["base_type"], c["base_type"])
        taux_txt = f"{_fmt(c['taux'])} DH/unité" if c["base_type"] == "quantite" else f"{_fmt(c['taux'])} %"
        det_v = "".join(f"<tr><td>{_h(x['date'])}</td><td>{_h(x['client_name'])}</td><td>{_h(x['product_name'])}</td><td class='n'>{_fmt(x['quantity'])}</td>"
                        f"<td class='n'>{_dh(x['prix_chr'])}</td><td class='n'>{_dh(x['total'])}</td></tr>" for x in e["ventes_detail"])
        det_c = "".join(f"<tr><td>{_h(x['date'])}</td><td>{_h(x['number'])}</td><td>{_h(x['product_name'])}</td><td class='n'>{_fmt(x['quantity'])}</td></tr>" for x in e["charges_detail"])
        body = (_docbar("État mensuel vendeur", e["vendeur"]["name"], f"Période : {e['period_start']} → {e['period_end']}", False, "Vendeur :")
                + "<div class='infos'>" + _box("Vendeur", [("Nom", e["vendeur"]["name"]), ("Région", e["vendeur"].get("region") or "—")])
                + _box("Période", [("Du", e["period_start"]), ("Au", e["period_end"])]) + "</div>"
                + "<h3 class='sec'>Stock vendeur</h3>"
                + "<table class='lines'><thead><tr><th>Produit</th><th class='n'>Stock début</th><th class='n'>Chargé</th><th class='n'>Vendu</th>"
                  "<th class='n'>Stock final</th><th class='n'>Prix</th><th class='n'>CA HT</th></tr></thead>"
                  f"<tbody>{rows}</tbody><tfoot><tr><td>TOTAL</td><td class='n'>{_fmt(t['stock_debut'])}</td><td class='n'>{_fmt(t['charges'])}</td>"
                  f"<td class='n'>{_fmt(t['ventes'])}</td><td class='n'>{_fmt(t['stock_final'])}</td><td></td><td class='n'>{_dh(t['ca_ht'])}</td></tr></tfoot></table>"
                + f"<table class='tot'><tr><td>CA HT</td><td class='n'>{_dh(t['ca_ht'])}</td></tr>"
                  f"<tr><td>CA TTC (TVA {_fmt(e['tva_rate'])} %)</td><td class='n'>{_dh(e['ca_ttc'])}</td></tr>"
                  f"<tr><td>Base de commission ({_h(base_label)})</td><td class='n'>{_dh(c['base_amount']) if c['base_type'] != 'quantite' else _fmt(c['base_amount'])}</td></tr>"
                  f"<tr><td>Taux</td><td class='n'>{taux_txt}</td></tr><tr class='grand'><td>Commission</td><td class='n'>{_dh(c['montant'])}</td></tr></table>"
                + "<h3 class='sec'>Détail des ventes</h3><table class='lines'><thead><tr><th>Date</th><th>Client</th><th>Produit</th>"
                  f"<th class='n'>Qté</th><th class='n'>Prix</th><th class='n'>Total</th></tr></thead><tbody>{det_v}</tbody></table>"
                + "<h3 class='sec'>Détail des charges</h3><table class='lines'><thead><tr><th>Date</th><th>Bon de charge</th><th>Produit</th>"
                  f"<th class='n'>Qté</th></tr></thead><tbody>{det_c}</tbody></table>"
                + _sigs("Signature Vendeur", "Signature Société"))
        return _page("Etat vendeur", body)
    raise PrevaError("Type de document inconnu", 404)



# ─────────────────────────────────────────────
# Routes
# ─────────────────────────────────────────────
PRINT_PERMS = {"commande_vcf": "preva_bc", "bon_commande": "preva_bc", "bon_charge": "preva_charges", "bon_livraison": "preva_charges",
               "facture": "preva_factures", "etat_vendeur": "preva_etat"}


# ─────────────────────────────────────────────
# Ventes CHR : catalogue vendable d'un vendeur, ventes journalières, contrôle d'intégrité
# ─────────────────────────────────────────────
def vendeur_catalogue(conn, vid):
    """Produits vendables par un vendeur = UNIQUEMENT ceux de son stock véhicule alimenté par ses Bons de charge CHR
    (tous les bons actifs cumulés), quantité > 0. Le stock général PREVA / VCF n'intervient jamais ici."""
    vend = _vendeur(conn, vid, must_be_active=False)
    out = []
    for r in conn.execute(
            "SELECT sv.product_id, sv.quantity AS disponible, p.product_code, p.name, p.packaging, "
            "COALESCE(pr.prix_chr,0) AS prix_chr FROM preva_stock_vendeur sv JOIN products p ON p.id=sv.product_id "
            "LEFT JOIN preva_prices pr ON pr.product_id=sv.product_id "
            "WHERE sv.vendeur_id=? AND sv.quantity > 0 ORDER BY p.name", (vend["id"],)):
        d = dict(r)
        d["charge_total"] = conn.execute(
            "SELECT COALESCE(SUM(l.quantity),0) FROM preva_bons_charge_lines l JOIN preva_bons_charge b ON b.id=l.bon_id "
            "WHERE b.vendeur_id=? AND b.sale_type='CHR' AND b.status='Validé' AND l.product_id=?", (vend["id"], d["product_id"])).fetchone()[0]
        d["vendu_total"] = conn.execute(
            "SELECT COALESCE(SUM(l.quantity),0) FROM preva_vente_lines l JOIN preva_ventes v ON v.id=l.vente_id "
            "WHERE v.vendeur_id=? AND v.status='Validé' AND l.product_id=?", (vend["id"], d["product_id"])).fetchone()[0]
        out.append(d)
    return {"vendeur": {"id": vend["id"], "name": vend["name"], "region": vend["region"] if "region" in vend.keys() else None},
            "products": out}


def ventes_journalieres(conn, ps, pe, vid=None):
    """Ventes CHR valides (statut Validé) groupées par date réelle de vente, vendeur et produit."""
    sql = ("SELECT v.date, v.vendeur_id, v.vendeur_name, l.product_id, l.product_name, SUM(l.quantity) AS quantite, "
           "ROUND(SUM(l.quantity*l.unit_price),2) AS montant_ht, COUNT(DISTINCT v.id) AS nb_ventes "
           "FROM preva_ventes v JOIN preva_vente_lines l ON l.vente_id=v.id "
           "WHERE v.status='Validé' AND v.date BETWEEN ? AND ?")
    args = [ps, pe]
    if vid:
        sql += " AND v.vendeur_id=?"
        args.append(int(vid))
    sql += " GROUP BY v.date, v.vendeur_id, l.product_id ORDER BY v.date DESC, v.vendeur_name, l.product_name"
    items = [dict(r) for r in conn.execute(sql, args)]
    return {"items": items, "total_quantite": round(sum(i["quantite"] for i in items), 4),
            "total_montant_ht": round(sum(i["montant_ht"] for i in items), 2)}


def audit_stock_vendeur(conn):
    """Compare, par (vendeur, produit), le stock enregistré au stock recalculé depuis le grand livre. Lecture seule."""
    keys = {(r[0], r[1]) for r in conn.execute("SELECT vendeur_id, product_id FROM preva_stock_vendeur")}
    keys |= {(r[0], r[1]) for r in conn.execute("SELECT DISTINCT vendeur_id, product_id FROM preva_movements WHERE scope='VENDEUR'")}
    anomalies = []
    for vid, pid in sorted(keys):
        a, b = stock_vendeur(conn, vid, pid), stock_vendeur_ledger(conn, vid, pid)
        if abs(a - b) > 0.0001 or a < 0:
            anomalies.append({"vendeur_id": vid, "product_id": pid, "stock_enregistre": a, "stock_grand_livre": b})
    return {"controles": len(keys), "anomalies": anomalies}



def register_preva(app, deps):
    """deps : get_db_connection, module_required, module_full_access_required, log_audit, log_movement,
    next_number, payment_modes, has_module_access."""
    # 12 permissions PREVA indépendantes (refus par défaut ; aucune permission globale).
    # Lecture : admin ou utilisateur possédant AU MOINS UNE des permissions listées ; écriture : admin ou
    # « administration » possédant la permission du module (le rôle worker reste en lecture seule).
    from permissions import PREVA_MODULES as _ALL_PREVA
    mod_any = deps["module_any_required"]
    full = deps["module_full_access_required"]
    R = lambda *mods: mod_any(*mods)
    W = lambda *mods: (lambda fn: __import__("functools").reduce(lambda f, m: full(m)(f), mods, fn))

    def api(fn):
        @wraps(fn)
        def wrapper(*a, **k):
            conn = deps["get_db_connection"]()
            try:
                res = fn(conn, session.get("username") or "?", *a, **k)
                conn.commit()
                return res
            except PrevaError as e:
                conn.rollback()
                return jsonify({"success": False, "error": str(e)}), e.status
            except sqlite3.IntegrityError as e:
                conn.rollback()
                return jsonify({"success": False, "error": f"Contrainte d'intégrité : {e}"}), 400
        return wrapper

    def body():
        return request.get_json(silent=True) or {}

    def reason_of(data):
        r = (data.get("reason") or "").strip()
        if not r:
            raise PrevaError("Motif d'annulation obligatoire")
        return r

    def rows(cur):
        return [dict(r) for r in cur]

    def route(path, methods, perm):
        def deco(fn):
            return app.route("/api/preva" + path, methods=methods, endpoint="preva_" + fn.__name__)(perm(api(fn)))
        return deco

    # ── Référentiels ──
    @route("/meta", ["GET"], R(*_ALL_PREVA))
    def meta(conn, user):
        return jsonify({"success": True, "societe": SOCIETE, "modes_reglement": deps["payment_modes"],
                        "modes_paiement": MODES_PAIEMENT, "tva_rate": float(get_setting(conn, "tva_rate")),
                        "commission_base": get_setting(conn, "commission_base"), "commission_bases": list(COMMISSION_BASES)})

    @route("/settings", ["PUT"], W("preva_etat"))
    def put_settings(conn, user):
        d = body()
        if "tva_rate" in d:
            r = _price(d["tva_rate"], "Taux TVA")
            conn.execute("UPDATE preva_settings SET value=? WHERE key='tva_rate'", (str(r),))
        if "commission_base" in d:
            if d["commission_base"] not in COMMISSION_BASES:
                raise PrevaError("Base de commission invalide")
            conn.execute("UPDATE preva_settings SET value=? WHERE key='commission_base'", (d["commission_base"],))
        _audit(deps, conn, user, "update", "preva_settings", None, f"Paramètres PREVA : {d}")
        return jsonify({"success": True})

    @route("/products", ["GET"], R("preva_stock","preva_prices","preva_bc","preva_charges","preva_ventes"))
    def products(conn, user):
        q = conn.execute(
            "SELECT p.id, p.product_code, p.name, p.packaging, p.quantity AS vcf_qty, p.reserved_quantity AS vcf_reserved, "
            "COALESCE(s.quantity,0) AS preva_qty, COALESCE(pr.prix_gros,0) AS prix_gros, COALESCE(pr.prix_chr,0) AS prix_chr "
            "FROM products p LEFT JOIN preva_stock s ON s.product_id=p.id LEFT JOIN preva_prices pr ON pr.product_id=p.id "
            "WHERE p.type='finished' ORDER BY p.name")
        out = rows(q)
        for r in out:
            r["vcf_available"] = round((r["vcf_qty"] or 0) - (r["vcf_reserved"] or 0), 4)
        return jsonify({"success": True, "products": out})

    @route("/prices/<int:pid>", ["PUT"], W("preva_prices"))
    def put_price(conn, user, pid):
        p = _product(conn, pid)
        d = body()
        gros, chr_ = _price(d.get("prix_gros", 0), "Prix Gros"), _price(d.get("prix_chr", 0), "Prix CHR")
        old = conn.execute("SELECT prix_gros, prix_chr FROM preva_prices WHERE product_id=?", (pid,)).fetchone()
        conn.execute("INSERT INTO preva_prices (product_id, prix_gros, prix_chr, updated_by) VALUES (?,?,?,?) "
                     "ON CONFLICT(product_id) DO UPDATE SET prix_gros=excluded.prix_gros, prix_chr=excluded.prix_chr, "
                     "updated_at=CURRENT_TIMESTAMP, updated_by=excluded.updated_by", (pid, gros, chr_, user))
        _audit(deps, conn, user, "update", "preva_price", pid, f"Prix PREVA {p['name']}",
               old=f"gros={old['prix_gros']} chr={old['prix_chr']}" if old else None, new=f"gros={gros} chr={chr_}")
        warn = "Le Prix CHR est inférieur au Prix Gros : vérifiez la saisie." if gros and chr_ and chr_ < gros else None
        return jsonify({"success": True, "warning": warn})

    @route("/clients", ["GET"], R("preva_clients","preva_ventes","preva_charges","preva_factures","preva_reglements","preva_etat"))
    def clients(conn, user):
        out = []
        ext = {r["vcf_client_id"]: r for r in conn.execute("SELECT * FROM preva_clients WHERE vcf_client_id IS NOT NULL")}
        for c in conn.execute("SELECT id, name, city, phone, address, ice FROM clients ORDER BY name"):
            e = ext.get(c["id"])
            out.append({"key": f"vcf:{c['id']}", "name": c["name"], "city": (e["city"] if e and e["city"] else c["city"]),
                        "phone": (e["phone"] if e and e["phone"] else c["phone"]), "address": c["address"], "ice": c["ice"],
                        "region": e["region"] if e else None, "province": e["province"] if e else None,
                        "email": e["email"] if e else None, "notes": e["notes"] if e else None, "source": "VCF"})
        for c in conn.execute("SELECT * FROM preva_clients WHERE origin='preva' ORDER BY name"):
            out.append({"key": f"preva:{c['id']}", "name": c["name"], "city": c["city"], "phone": c["phone"], "address": c["address"],
                        "ice": c["ice"], "region": c["region"], "province": c["province"], "email": c["email"],
                        "notes": c["notes"], "source": "PREVA"})
        out.sort(key=lambda r: (r["name"] or "").lower())
        return jsonify({"success": True, "clients": out})

    def _clean(v):
        v = (v or "").strip() if isinstance(v, str) else v
        return v or None

    @route("/clients/<key>", ["PUT"], W("preva_clients"))
    def update_client(conn, user, key):
        """Complète/modifie la fiche PREVA d'un client. Pour un client VCF, seule la ligne d'extension
        `preva_clients` est écrite : la table VCF `clients` n'est JAMAIS modifiée."""
        d = body()
        row = resolve_client(conn, key)
        name = _clean(d.get("name")) if row["origin"] == "preva" else row["name"]
        if not name:
            raise PrevaError("Nom du client obligatoire")
        if row["origin"] == "preva" and name.lower() != (row["name"] or "").lower():
            if conn.execute("SELECT 1 FROM clients WHERE LOWER(name)=LOWER(?)", (name,)).fetchone() or \
               conn.execute("SELECT 1 FROM preva_clients WHERE LOWER(name)=LOWER(?) AND id<>?", (name, row["id"])).fetchone():
                raise PrevaError("Ce nom de client existe déjà (pas de doublon)")
        conn.execute("UPDATE preva_clients SET name=?, phone=?, region=?, province=?, city=?, address=?, ice=?, email=?, notes=? WHERE id=?",
                     (name, _clean(d.get("phone")), _clean(d.get("region")), _clean(d.get("province")), _clean(d.get("city")),
                      _clean(d.get("address")), _clean(d.get("ice")), _clean(d.get("email")), _clean(d.get("notes")), row["id"]))
        _audit(deps, conn, user, "update", "preva_client", row["id"], f"Client PREVA {name} modifié")
        return jsonify({"success": True, "key": f"preva:{row['id']}" if row["origin"] == "preva" else key})

    @route("/clients", ["POST"], W("preva_clients"))
    def create_client(conn, user):
        d = body()
        name = (d.get("name") or "").strip()
        if not name:
            raise PrevaError("Nom du client obligatoire")
        if conn.execute("SELECT 1 FROM clients WHERE LOWER(name)=LOWER(?)", (name,)).fetchone() or \
           conn.execute("SELECT 1 FROM preva_clients WHERE LOWER(name)=LOWER(?)", (name,)).fetchone():
            raise PrevaError("Ce client existe déjà : sélectionnez-le dans la liste (pas de doublon)")
        cur = conn.execute("INSERT INTO preva_clients (name, address, city, phone, ice, region, province, email, notes, origin) "
                           "VALUES (?,?,?,?,?,?,?,?,?, 'preva')",
                           (name, _clean(d.get("address")), _clean(d.get("city")), _clean(d.get("phone")), _clean(d.get("ice")),
                            _clean(d.get("region")), _clean(d.get("province")), _clean(d.get("email")), _clean(d.get("notes"))))
        _audit(deps, conn, user, "create", "preva_client", cur.lastrowid, f"Client PREVA {name}")
        return jsonify({"success": True, "key": f"preva:{cur.lastrowid}"})

    # ── Vendeurs ──
    @route("/vendeurs", ["GET"], R("preva_vendeurs","preva_ventes","preva_charges","preva_etat","preva_reglements","preva_factures","preva_tdb","preva_mov","preva_stock"))
    def vendeurs(conn, user):
        out = rows(conn.execute("SELECT * FROM preva_vendeurs ORDER BY id"))
        if not (deps["has_module_access"]("preva_vendeurs") or deps["has_module_access"]("preva_etat")):
            for v in out:  # liste de référence seule : pas de données de commission sans la permission correspondante
                v.pop("commission_rate", None); v.pop("commission_base", None); v.pop("notes", None)
        return jsonify({"success": True, "vendeurs": out})

    def _vend_fields(d):
        name = (d.get("name") or "").strip()
        if not name:
            raise PrevaError("Nom du vendeur obligatoire")
        rate = _price(d.get("commission_rate", 0), "Commission")
        status = d.get("status", "actif")
        if status not in ("actif", "inactif"):
            raise PrevaError("Statut invalide")
        base = d.get("commission_base") or None
        if base is not None and base not in COMMISSION_BASES:
            raise PrevaError("Base de commission invalide")
        return name, d.get("responsable"), d.get("phone"), status, rate, d.get("notes"), _clean(d.get("region")), base

    @route("/vendeurs", ["POST"], W("preva_vendeurs"))
    def create_vendeur(conn, user):
        f = _vend_fields(body())
        cur = conn.execute("INSERT INTO preva_vendeurs (name, responsable, phone, status, commission_rate, notes, region, commission_base) VALUES (?,?,?,?,?,?,?,?)", f)
        _audit(deps, conn, user, "create", "preva_vendeur", cur.lastrowid, f"Vendeur PREVA {f[0]}")
        return jsonify({"success": True, "id": cur.lastrowid})

    @route("/vendeurs/<int:vid>", ["PUT"], W("preva_vendeurs"))
    def update_vendeur(conn, user, vid):
        old = _vendeur(conn, vid, must_be_active=False)
        f = _vend_fields(body())
        conn.execute("UPDATE preva_vendeurs SET name=?, responsable=?, phone=?, status=?, commission_rate=?, notes=?, region=?, commission_base=? WHERE id=?", f + (vid,))
        _audit(deps, conn, user, "update", "preva_vendeur", vid, f"Vendeur PREVA {f[0]}", old=old["commission_rate"], new=f[4])
        return jsonify({"success": True})

    # ── Stocks / mouvements ──
    @route("/stock_vendeur", ["GET"], R("preva_stock","preva_ventes","preva_charges","preva_vendeurs","preva_mov"))
    def stock_vendeur_list(conn, user):
        sql = ("SELECT sv.vendeur_id, v.name AS vendeur_name, sv.product_id, p.name AS product_name, p.packaging, sv.quantity "
               "FROM preva_stock_vendeur sv JOIN preva_vendeurs v ON v.id=sv.vendeur_id JOIN products p ON p.id=sv.product_id "
               "WHERE (sv.quantity != 0)")
        args = []
        if request.args.get("vendeur_id"):
            sql += " AND sv.vendeur_id=?"
            args.append(int(request.args["vendeur_id"]))
        return jsonify({"success": True, "stock": rows(conn.execute(sql + " ORDER BY v.name, p.name", args))})

    @route("/vendeurs/<int:i>/produits_vendables", ["GET"], R("preva_ventes","preva_charges","preva_stock"))
    def produits_vendables(conn, user, i):
        return jsonify({"success": True, **vendeur_catalogue(conn, i)})

    @route("/stock_vendeur/audit", ["GET"], R("preva_stock","preva_mov"))
    def stock_vendeur_audit(conn, user):
        return jsonify({"success": True, **audit_stock_vendeur(conn)})

    @route("/ventes/journalier", ["GET"], R("preva_ventes"))
    def ventes_journalier(conn, user):
        ps = _date(request.args.get("start") or _today(), "Date de début")
        pe = _date(request.args.get("end") or ps, "Date de fin")
        if pe < ps:
            raise PrevaError("La date de fin précède la date de début")
        return jsonify({"success": True, "start": ps, "end": pe, **ventes_journalieres(conn, ps, pe, request.args.get("vendeur_id"))})

    @route("/movements", ["GET"], R("preva_mov"))
    def movements(conn, user):
        sql, args = "SELECT * FROM preva_movements WHERE 1=1", []
        for col in ("scope", "vendeur_id", "product_id", "mtype"):
            if request.args.get(col):
                sql += f" AND {col}=?"
                args.append(request.args[col])
        limit = min(int(request.args.get("limit", 300)), 2000)
        return jsonify({"success": True, "movements": rows(conn.execute(sql + " ORDER BY id DESC LIMIT ?", args + [limit]))})

    @route("/dashboard", ["GET"], R("preva_tdb","preva_stock"))
    def dashboard(conn, user):
        g = lambda q: conn.execute(q).fetchone()[0] or 0
        return jsonify({"success": True, "kpi": {
            "stock_preva_total": g("SELECT SUM(quantity) FROM preva_stock"),
            "stock_vendeurs_total": g("SELECT SUM(quantity) FROM preva_stock_vendeur"),
            "ventes_chr_non_facturees": g("SELECT COUNT(*) FROM preva_ventes WHERE status='Validé' AND facture_id IS NULL"),
            "factures_impayees": g("SELECT COUNT(*) FROM preva_factures WHERE status='Validé' AND ttc - COALESCE((SELECT SUM(amount) FROM preva_reglements r WHERE r.facture_id=preva_factures.id),0) > 0.005"),
            "vendeurs_actifs": g("SELECT COUNT(*) FROM preva_vendeurs WHERE status='actif'")}})

    # ── État des règlements vendeurs (permission indépendante « preva_reglements ») + Tableau de bord ──
    regl_read = R("preva_reglements")
    regl_write = W("preva_reglements")

    def reglements_route(path, methods, perm):
        def deco(fn):
            return app.route("/api/preva" + path, methods=methods, endpoint="preva_" + fn.__name__)(api_with(perm, fn))
        return deco

    def api_with(perm, fn):
        return perm(api(fn))

    @reglements_route("/reglements_vendeurs", ["GET"], regl_read)
    def r_regl(conn, user):
        a = request.args
        d = settlements_data(conn, a.get("start") or None, a.get("end") or None, a.get("type") or None,
                             a.get("vendeur_id") or None, a.get("region") or None)
        return jsonify({"success": True, "rows": d["rows"], "totals": d["totals"]})

    @reglements_route("/reglements_vendeurs/<int:vid>", ["GET"], regl_read)
    def r_regl_fiche(conn, user, vid):
        a = request.args
        return jsonify({"success": True, **fiche_reglement_vendeur(conn, vid, a.get("start") or None, a.get("end") or None,
                                                                   (a.get("type") or "").upper() or None, a.get("client_id") or None)})

    @reglements_route("/remises", ["POST"], regl_write)
    def c_remise(conn, user):
        return jsonify({"success": True, "id": add_remise(conn, deps, user, body())})

    @reglements_route("/remises/<int:i>/cancel", ["POST"], regl_write)
    def x_remise(conn, user, i):
        cancel_remise(conn, deps, user, i, reason_of(body()))
        return jsonify({"success": True})

    @route("/tableau_bord", ["GET"], R("preva_tdb"))
    def r_tdb(conn, user):
        return jsonify({"success": True, **tableau_bord(conn, request.args)})

    # ── Documents : liste / détail / création / annulation ──
    def list_with_lines(conn, table, line_table, fk, order="id DESC"):
        out = rows(conn.execute(f"SELECT * FROM {table} ORDER BY {order} LIMIT 500"))
        for r in out:
            r["lines"] = rows(conn.execute(f"SELECT * FROM {line_table} WHERE {fk}=?", (r["id"],)))
        return out

    @route("/bons_commande", ["GET"], R("preva_bc"))
    def l_bc(conn, user):
        return jsonify({"success": True, "items": list_with_lines(conn, "preva_bons_commande", "preva_bons_commande_lines", "bon_id")})

    @route("/bons_commande", ["POST"], W("preva_bc"))
    def c_bc(conn, user):
        bid, n = create_bon_commande(conn, deps, user, body())
        return jsonify({"success": True, "id": bid, "number": n})

    @route("/bons_commande/<int:i>/cancel", ["POST"], W("preva_bc"))
    def x_bc(conn, user, i):
        cancel_bon_commande(conn, deps, user, i, reason_of(body()))
        return jsonify({"success": True})

    # ── Approvisionnement facturé VCF → PREVA (Phase 16) ──
    @route("/appro", ["GET"], R("preva_bc"))
    def l_appro(conn, user):
        appro_sync(conn, deps, user)
        items = [appro_view(conn, r) for r in conn.execute("SELECT * FROM preva_appro ORDER BY id DESC LIMIT 500")]
        return jsonify({"success": True, "items": items, "client_id": appro_client_id(conn), "payment_modes": deps["payment_modes"]})

    @route("/appro/config", ["PUT"], W("preva_bc"))
    def put_appro_config(conn, user):
        cid = body().get("client_id")
        if not conn.execute("SELECT 1 FROM clients WHERE id=?", (cid,)).fetchone():
            raise PrevaError("Client VCF introuvable")
        conn.execute("UPDATE preva_settings SET value=? WHERE key='vcf_client_id'", (str(int(cid)),))
        _audit(deps, conn, user, "update", "preva_settings", None, f"Client VCF représentant PREVA : {cid}")
        return jsonify({"success": True})

    @route("/appro/comptes", ["GET"], R("preva_bc"))
    def appro_comptes_r(conn, user):
        return jsonify({"success": True, **appro_comptes(conn)})

    @route("/appro/<int:i>/valider", ["POST"], W("preva_bc"))
    def appro_valider(conn, user, i):
        appro_validate(conn, deps, user, i)
        return jsonify({"success": True})

    @route("/appro/<int:i>/refuser", ["POST"], W("preva_bc"))
    def appro_refuser(conn, user, i):
        appro_refuse(conn, deps, user, i, body().get("reason"))
        return jsonify({"success": True})

    @route("/appro/<int:i>/reglements", ["POST"], W("preva_bc"))
    def appro_reglement(conn, user, i):
        rid, dup = appro_add_reglement(conn, deps, user, i, body())
        return jsonify({"success": True, "id": rid, "duplicate": dup})

    @route("/appro/reglements/<int:i>/cancel", ["POST"], W("preva_bc"))
    def appro_reglement_cancel(conn, user, i):
        appro_cancel_reglement(conn, deps, user, i, body().get("reason"))
        return jsonify({"success": True})

    @route("/bons_charge", ["GET"], R("preva_charges"))
    def l_bch(conn, user):
        items = list_with_lines(conn, "preva_bons_charge", "preva_bons_charge_lines", "bon_id")
        for r in items:
            bl = conn.execute("SELECT id, number FROM preva_bons_livraison WHERE bon_charge_id=? AND status='Validé'", (r["id"],)).fetchone()
            fa = conn.execute("SELECT id, number FROM preva_factures WHERE bon_charge_id=? AND status='Validé'", (r["id"],)).fetchone()
            r["livraison"], r["facture"] = (dict(bl) if bl else None), (dict(fa) if fa else None)
        return jsonify({"success": True, "items": items})

    @route("/bons_charge", ["POST"], W("preva_charges"))
    def c_bch(conn, user):
        bid, n = create_bon_charge(conn, deps, user, body())
        return jsonify({"success": True, "id": bid, "number": n})

    @route("/bons_charge/<int:i>/cancel", ["POST"], W("preva_charges"))
    def x_bch(conn, user, i):
        cancel_bon_charge(conn, deps, user, i, reason_of(body()))
        return jsonify({"success": True})

    @route("/bons_charge/<int:i>/livraison", ["POST"], W("preva_charges"))
    def c_bl(conn, user, i):
        lid, n = create_livraison_gros(conn, deps, user, i, body())
        return jsonify({"success": True, "id": lid, "number": n})

    @route("/bons_charge/<int:i>/facture", ["POST"], W("preva_charges","preva_factures"))
    def c_fgros(conn, user, i):
        return jsonify({"success": True, "factures": create_facture_gros(conn, deps, user, i, body())})

    @route("/bons_livraison", ["GET"], R("preva_charges"))
    def l_bl(conn, user):
        return jsonify({"success": True, "items": rows(conn.execute("SELECT * FROM preva_bons_livraison ORDER BY id DESC LIMIT 500"))})

    @route("/ventes", ["GET"], R("preva_ventes"))
    def l_v(conn, user):
        sql, args = "SELECT * FROM preva_ventes WHERE 1=1", []
        if request.args.get("vendeur_id"):
            sql += " AND vendeur_id=?"
            args.append(int(request.args["vendeur_id"]))
        out = rows(conn.execute(sql.replace("SELECT * FROM preva_ventes WHERE", 
            "SELECT preva_ventes.*, pv.region AS vendeur_region, pc.region AS client_region, pc.province AS client_province, "
            "pc.city AS client_city FROM preva_ventes JOIN preva_vendeurs pv ON pv.id=preva_ventes.vendeur_id "
            "LEFT JOIN preva_clients pc ON pc.id=preva_ventes.client_id WHERE", 1).replace("AND vendeur_id=?", "AND preva_ventes.vendeur_id=?")
            + " ORDER BY preva_ventes.date DESC, preva_ventes.id DESC LIMIT 500", args))
        for r in out:
            r["lines"] = rows(conn.execute("SELECT * FROM preva_vente_lines WHERE vente_id=?", (r["id"],)))
        return jsonify({"success": True, "items": out})

    @route("/ventes", ["POST"], W("preva_ventes"))
    def c_v(conn, user):
        vid, n = create_vente(conn, deps, user, body())
        return jsonify({"success": True, "id": vid, "number": n})

    @route("/ventes/<int:i>/cancel", ["POST"], W("preva_ventes"))
    def x_v(conn, user, i):
        cancel_vente(conn, deps, user, i, reason_of(body()))
        return jsonify({"success": True})

    @route("/factures", ["GET"], R("preva_factures"))
    def l_f(conn, user):
        out = rows(conn.execute("SELECT * FROM preva_factures ORDER BY id DESC LIMIT 500"))
        for r in out:
            r["paid"] = paid_total(conn, r["id"])
            r["reste"] = round(r["ttc"] - r["paid"], 2)
            r["lines"] = rows(conn.execute("SELECT * FROM preva_facture_lines WHERE facture_id=?", (r["id"],)))
        return jsonify({"success": True, "items": out})

    @route("/factures/chr", ["POST"], W("preva_factures"))
    def c_fchr(conn, user):
        return jsonify({"success": True, "factures": generate_factures_chr(conn, deps, user, body())})

    @route("/factures/<int:i>/cancel", ["POST"], W("preva_factures"))
    def x_f(conn, user, i):
        cancel_facture(conn, deps, user, i, reason_of(body()))
        return jsonify({"success": True})

    @route("/factures/<int:i>/reglements", ["GET"], R("preva_factures"))
    def l_r(conn, user, i):
        return jsonify({"success": True, "items": rows(conn.execute("SELECT * FROM preva_reglements WHERE facture_id=? ORDER BY id", (i,)))})

    @route("/factures/<int:i>/reglements", ["POST"], W("preva_factures"))
    def c_r(conn, user, i):
        return jsonify({"success": True, "id": add_reglement(conn, deps, user, i, body())})

    @route("/reglements/<int:i>", ["DELETE"], W("preva_factures"))
    def d_r(conn, user, i):
        r = conn.execute("SELECT * FROM preva_reglements WHERE id=?", (i,)).fetchone()
        if not r:
            raise PrevaError("Règlement introuvable", 404)
        conn.execute("DELETE FROM preva_reglements WHERE id=?", (i,))
        _audit(deps, conn, user, "delete", "preva_reglement", i, f"Suppression règlement {r['amount']} DH (facture {r['facture_id']})", old=r["amount"])
        return jsonify({"success": True})

    # ── État vendeur / commissions ──
    @route("/etat_vendeur", ["GET"], R("preva_etat"))
    def r_etat(conn, user):
        return jsonify({"success": True, **etat_vendeur(conn, request.args.get("vendeur_id"), request.args.get("start"), request.args.get("end"))})

    @route("/commissions", ["GET"], R("preva_etat"))
    def l_com(conn, user):
        return jsonify({"success": True, "items": rows(conn.execute(
            "SELECT c.*, v.name AS vendeur_name FROM preva_commissions c JOIN preva_vendeurs v ON v.id=c.vendeur_id ORDER BY c.period_end DESC, c.id DESC"))})

    @route("/commissions", ["POST"], W("preva_etat"))
    def c_com(conn, user):
        return jsonify({"success": True, **save_commission(conn, deps, user, body())})

    # ── Impression (en-tête officiel PREVA) ──
    @app.route("/preva/print/<doc>/<int:ident>", endpoint="preva_print")
    def print_doc(doc, ident):
        if "user_id" not in session:
            return Response("Non authentifié", 401)
        need = PRINT_PERMS.get(doc)
        if not need or not deps["has_module_access"](need):
            return Response("Accès à ce module non autorisé", 403)
        conn = deps["get_db_connection"]()
        try:
            return Response(render_print(conn, doc, ident, request.args), mimetype="text/html")
        except PrevaError as e:
            return Response(str(e), e.status)

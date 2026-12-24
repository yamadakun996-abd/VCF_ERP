# -*- coding: utf-8 -*-
"""Phase 17 — Module « Prix » VCF, TVA, commandes PREVA → VCF.

Tout est ADDITIF et idempotent (aucune table existante n'est recréée, aucune donnée écrasée) :
  • product_prices      : source UNIQUE des deux tarifs courants (Prix distributeur / Prix gros) + taux de TVA optionnel
  • vcf_settings        : réglages VCF (taux de TVA par défaut = règle déjà appliquée aux factures VCF : 20 %)
  • sales_orders/_items : colonnes additionnelles (type de prix, HT/TVA/TTC) — anciennes lignes inchangées
  • inter_orders/_lines : commandes PREVA → VCF (identifiant unique, idempotence, statuts à transitions contrôlées)
"""
import math
import sqlite3
from decimal import Decimal, ROUND_HALF_UP

PRICE_TYPES = ("Prix distributeur", "Prix gros")
PRICE_COL = {"Prix distributeur": "prix_distributeur", "Prix gros": "prix_gros"}
MAX_PRICE = 10_000_000.0
MAX_QTY = 1_000_000.0

ST_PENDING, ST_APPROVED, ST_REFUSED, ST_SHIPPED, ST_RECEIVED = (
    "En attente de validation", "Approuvée", "Refusée", "Expédiée", "Reçue")

SCHEMA = """
CREATE TABLE IF NOT EXISTS product_prices (
    product_id INTEGER PRIMARY KEY REFERENCES products(id),
    prix_distributeur REAL NOT NULL DEFAULT 0 CHECK(prix_distributeur >= 0),
    prix_gros REAL NOT NULL DEFAULT 0 CHECK(prix_gros >= 0),
    tva_rate REAL CHECK(tva_rate IS NULL OR (tva_rate >= 0 AND tva_rate <= 100)),
    updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    updated_by TEXT
);
CREATE TABLE IF NOT EXISTS vcf_settings (key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS inter_orders (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    number TEXT UNIQUE NOT NULL,
    origin TEXT NOT NULL DEFAULT 'PREVA' CHECK(origin IN ('PREVA')),
    request_id TEXT UNIQUE,
    date TEXT NOT NULL,
    price_type TEXT NOT NULL DEFAULT 'Prix distributeur' CHECK(price_type = 'Prix distributeur'),
    total_ht REAL NOT NULL DEFAULT 0, total_tva REAL NOT NULL DEFAULT 0, total_ttc REAL NOT NULL DEFAULT 0,
    status TEXT NOT NULL DEFAULT 'En attente de validation'
        CHECK(status IN ('En attente de validation','Approuvée','Refusée','Expédiée','Reçue')),
    notes TEXT,
    created_by TEXT, created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    decided_by TEXT, decided_at TIMESTAMP, refusal_reason TEXT,
    shipped_by TEXT, shipped_at TIMESTAMP,
    received_by TEXT, received_at TIMESTAMP
);
CREATE TABLE IF NOT EXISTS inter_order_lines (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    order_id INTEGER NOT NULL REFERENCES inter_orders(id),
    product_id INTEGER NOT NULL REFERENCES products(id),
    product_code TEXT, product_name TEXT, packaging TEXT,
    quantity REAL NOT NULL CHECK(quantity > 0),
    unit_price REAL NOT NULL CHECK(unit_price >= 0),
    tva_rate REAL NOT NULL,
    ht REAL NOT NULL, tva REAL NOT NULL, ttc REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_inter_lines_order ON inter_order_lines(order_id);
CREATE TRIGGER IF NOT EXISTS trg_inter_status BEFORE UPDATE OF status ON inter_orders
WHEN NOT (OLD.status = NEW.status
    OR (OLD.status = 'En attente de validation' AND NEW.status IN ('Approuvée','Refusée'))
    OR (OLD.status = 'Approuvée' AND NEW.status = 'Expédiée')
    OR (OLD.status = 'Expédiée' AND NEW.status = 'Reçue'))
BEGIN SELECT RAISE(ABORT, 'Transition de statut interdite'); END;
CREATE TRIGGER IF NOT EXISTS trg_inter_nodelete BEFORE DELETE ON inter_orders
BEGIN SELECT RAISE(ABORT, 'Suppression interdite : historique conservé'); END;
CREATE TRIGGER IF NOT EXISTS trg_inter_lines_noupdate BEFORE UPDATE ON inter_order_lines
BEGIN SELECT RAISE(ABORT, 'Lignes figées : modification interdite'); END;
CREATE TRIGGER IF NOT EXISTS trg_inter_lines_nodelete BEFORE DELETE ON inter_order_lines
BEGIN SELECT RAISE(ABORT, 'Suppression interdite : historique conservé'); END;
"""


class PricingError(Exception):
    def __init__(self, msg, status=400):
        super().__init__(msg)
        self.status = status


# ─────────────────────────────────────────────
# Migration additive
# ─────────────────────────────────────────────
def _cols(conn, table):
    return {r[1] for r in conn.execute(f"PRAGMA table_info({table})")}


def ensure_schema(conn):
    conn.executescript(SCHEMA)
    # Colonnes additionnelles (NULL pour l'historique : aucune ancienne commande n'est recalculée)
    for table, add in (("sales_orders", [("price_type", "TEXT"), ("total_ht", "REAL"), ("total_tva", "REAL"), ("total_ttc", "REAL")]),
                       ("sales_order_items", [("tva_rate", "REAL"), ("tva_amount", "REAL")])):
        have = _cols(conn, table)
        for name, typ in add:
            if name not in have:
                conn.execute(f"ALTER TABLE {table} ADD COLUMN {name} {typ}")
    # TVA par défaut = règle déjà appliquée par les factures VCF (20 %) ; modifiable, jamais présentée comme officielle.
    conn.execute("INSERT OR IGNORE INTO vcf_settings (key, value) VALUES ('tva_rate_default', '20')")
    # Reprise des tarifs existants SANS rien écraser : une ligne n'est créée que si elle n'existe pas.
    conn.execute("INSERT OR IGNORE INTO product_prices (product_id, prix_distributeur, prix_gros, updated_by) "
                 "SELECT id, COALESCE(unit_price, 0), COALESCE(unit_price, 0), 'migration' FROM products WHERE type='finished'")
    conn.commit()


# ─────────────────────────────────────────────
# Utilitaires monétaires / TVA
# ─────────────────────────────────────────────
def r2(x):
    """Arrondi monétaire commercial (demi vers le haut) à 2 décimales."""
    return float(Decimal(str(x)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP))


def money(v, label, maxv=MAX_PRICE, allow_none=False):
    if v is None or (isinstance(v, str) and not v.strip()):
        if allow_none:
            return None
        raise PricingError(f"{label} : valeur obligatoire")
    try:
        f = float(str(v).replace(",", "."))
    except (TypeError, ValueError):
        raise PricingError(f"{label} : montant invalide")
    if not math.isfinite(f) or f < 0:
        raise PricingError(f"{label} : le montant doit être un nombre positif ou nul")
    if f > maxv:
        raise PricingError(f"{label} : montant trop élevé")
    return r2(f)


def default_tva(conn):
    r = conn.execute("SELECT value FROM vcf_settings WHERE key='tva_rate_default'").fetchone()
    try:
        return float(r[0]) if r else 20.0
    except (TypeError, ValueError):
        return 20.0


def price_row(conn, pid):
    return conn.execute("SELECT * FROM product_prices WHERE product_id=?", (pid,)).fetchone()


def vat_rate(conn, pid):
    r = price_row(conn, pid)
    return float(r["tva_rate"]) if r and r["tva_rate"] is not None else default_tva(conn)


def compute_lines(lines):
    """lines : [{quantity, unit_price, tva_rate}] → complète ht/tva/ttc par ligne (arrondi par ligne) et renvoie les totaux
    + ventilation par taux. Les totaux sont les sommes des lignes arrondies : écran, base et impression concordent."""
    tot_ht = tot_tva = 0.0
    by_rate = {}
    for ln in lines:
        ln["ht"] = r2(Decimal(str(ln["quantity"])) * Decimal(str(ln["unit_price"])))
        ln["tva"] = r2(Decimal(str(ln["ht"])) * Decimal(str(ln["tva_rate"])) / Decimal(100))
        ln["ttc"] = r2(ln["ht"] + ln["tva"])
        tot_ht += ln["ht"]
        tot_tva += ln["tva"]
        b = by_rate.setdefault(float(ln["tva_rate"]), {"rate": float(ln["tva_rate"]), "ht": 0.0, "tva": 0.0})
        b["ht"] = r2(b["ht"] + ln["ht"])
        b["tva"] = r2(b["tva"] + ln["tva"])
    tot_ht, tot_tva = r2(tot_ht), r2(tot_tva)
    return {"total_ht": tot_ht, "total_tva": tot_tva, "total_ttc": r2(tot_ht + tot_tva),
            "tva_by_rate": sorted(by_rate.values(), key=lambda b: b["rate"])}


def attach_prices(conn, products):
    """Ajoute prix_distributeur / prix_gros / tva_rate à des dicts produits ; `unit_price` = prix courant (Prix gros),
    ce qui conserve le comportement des formulaires existants (BL, factures) sans copie indépendante du tarif."""
    prices = {r["product_id"]: r for r in conn.execute("SELECT * FROM product_prices")}
    dflt = default_tva(conn)
    for d in products:
        p = prices.get(d["id"])
        if p:
            d["prix_distributeur"], d["prix_gros"] = p["prix_distributeur"], p["prix_gros"]
            d["tva_rate"] = p["tva_rate"] if p["tva_rate"] is not None else dflt
            if d.get("type") == "finished":
                d["unit_price"] = p["prix_gros"]
        elif d.get("type") == "finished":
            d["prix_distributeur"] = d["prix_gros"] = d.get("unit_price") or 0
            d["tva_rate"] = dflt
    return products


def seed_price(conn, pid, unit_price, user):
    conn.execute("INSERT OR IGNORE INTO product_prices (product_id, prix_distributeur, prix_gros, updated_by) VALUES (?,?,?,?)",
                 (pid, unit_price or 0, unit_price or 0, user))


def apply_price_type(conn, items, price_type):
    """Commande VCF ordinaire : prix unitaires lus dans la source unique selon le type choisi (le prix envoyé par
    le navigateur est ignoré dès qu'un tarif existe) ; retourne (items complétés, totaux)."""
    if price_type not in PRICE_TYPES:
        raise PricingError("Type de prix invalide (Prix distributeur ou Prix gros)")
    col = PRICE_COL[price_type]
    out = []
    for it in items:
        try:
            q = float(it.get("quantity"))
        except (TypeError, ValueError):
            raise PricingError("Quantité invalide")
        if not math.isfinite(q) or q <= 0 or q > MAX_QTY:
            raise PricingError("La quantité doit être supérieure à zéro")
        p = conn.execute("SELECT * FROM products WHERE id=?", (it.get("product_id"),)).fetchone()
        if not p:
            raise PricingError("Produit introuvable")
        pr = price_row(conn, p["id"])
        unit = pr[col] if pr else money(it.get("unit_price", 0), "Prix unitaire")
        out.append({**it, "product_id": p["id"], "product_code": p["product_code"], "product_name": p["name"],
                    "packaging": p["packaging"] or "", "quantity": q, "unit_price": float(unit),
                    "tva_rate": vat_rate(conn, p["id"])})
    return out, compute_lines(out)


# ─────────────────────────────────────────────
# Commandes PREVA → VCF
# ─────────────────────────────────────────────
def order_view(conn, o):
    d = dict(o)
    lines = [dict(x) for x in conn.execute("SELECT * FROM inter_order_lines WHERE order_id=? ORDER BY id", (o["id"],))]
    d["lines"] = lines
    by = {}
    for ln in lines:
        b = by.setdefault(ln["tva_rate"], {"rate": ln["tva_rate"], "ht": 0.0, "tva": 0.0})
        b["ht"] = r2(b["ht"] + ln["ht"])
        b["tva"] = r2(b["tva"] + ln["tva"])
    d["tva_by_rate"] = sorted(by.values(), key=lambda b: b["rate"])
    return d


def list_orders(conn):
    return [order_view(conn, o) for o in conn.execute("SELECT * FROM inter_orders ORDER BY id DESC LIMIT 500")]


def _order(conn, oid):
    o = conn.execute("SELECT * FROM inter_orders WHERE id=?", (oid,)).fetchone()
    if not o:
        raise PricingError("Commande introuvable", 404)
    return o


def create_order(conn, deps, user, data):
    rid = (str(data.get("request_id") or "").strip())[:80] or None
    if rid:
        ex = conn.execute("SELECT * FROM inter_orders WHERE request_id=?", (rid,)).fetchone()
        if ex:                                   # nouvelle tentative réseau / double clic : aucune seconde commande
            return ex["id"], ex["number"], True
    raw = data.get("lines")
    if not isinstance(raw, list) or not raw:
        raise PricingError("La commande doit contenir au moins une ligne")
    merged = {}
    for ln in raw:                              # un produit = une ligne (quantités cumulées)
        try:
            pid = int(ln.get("product_id"))
            q = float(ln.get("quantity"))
        except (TypeError, ValueError, AttributeError):
            raise PricingError("Ligne invalide")
        if not math.isfinite(q) or q <= 0 or q > MAX_QTY:
            raise PricingError("La quantité doit être supérieure à zéro")
        merged[pid] = round(merged.get(pid, 0) + q, 4)
    lines = []
    for pid, q in merged.items():
        p = conn.execute("SELECT * FROM products WHERE id=?", (pid,)).fetchone()
        if not p or p["type"] != "finished":
            raise PricingError("Seuls les produits finis VCF existants peuvent être commandés")
        pr = price_row(conn, pid)
        unit = float(pr["prix_distributeur"]) if pr else 0.0     # JAMAIS le prix envoyé ni les tarifs PREVA
        if unit <= 0:
            raise PricingError(f"Prix distributeur non défini dans VCF pour « {p['name']} » : commande impossible")
        lines.append({"product_id": pid, "product_code": p["product_code"], "product_name": p["name"],
                      "packaging": p["packaging"] or "", "quantity": q, "unit_price": unit, "tva_rate": vat_rate(conn, pid)})
    tot = compute_lines(lines)
    number = deps["next_number"](conn, "inter_orders", "CPV")
    cur = conn.execute("INSERT INTO inter_orders (number, request_id, date, total_ht, total_tva, total_ttc, notes, created_by) "
                       "VALUES (?,?,?,?,?,?,?,?)",
                       (number, rid, str(data.get("date") or "")[:10] or deps["today"](), tot["total_ht"], tot["total_tva"],
                        tot["total_ttc"], (data.get("notes") or "").strip() or None, user))
    oid = cur.lastrowid
    for ln in lines:
        conn.execute("INSERT INTO inter_order_lines (order_id, product_id, product_code, product_name, packaging, quantity, "
                     "unit_price, tva_rate, ht, tva, ttc) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                     (oid, ln["product_id"], ln["product_code"], ln["product_name"], ln["packaging"], ln["quantity"],
                      ln["unit_price"], ln["tva_rate"], ln["ht"], ln["tva"], ln["ttc"]))
    deps["log_audit"](conn, user, "CREATE_INTER_ORDER", "inter_order", oid,
                      f"Commande PREVA → VCF {number} : TTC {tot['total_ttc']} DH ({len(lines)} ligne(s))")
    deps["notify"](conn, "inter_order_created", "Commande PREVA en attente de validation",
                   f"{number} — Total TTC {tot['total_ttc']} DH", "sales_orders", section="purchase_orders",
                   dedup_key=f"evt:inter:{oid}:created", user=user)
    return oid, number, False


def decide(conn, deps, user, oid, approve, reason=None):
    o = _order(conn, oid)
    if o["status"] != ST_PENDING:
        raise PricingError(f"Commande déjà traitée (statut : {o['status']})", 409)
    if not approve:
        reason = (reason or "").strip()
        if len(reason) < 3:
            raise PricingError("Motif de refus obligatoire")
    cur = conn.execute("UPDATE inter_orders SET status=?, decided_by=?, decided_at=CURRENT_TIMESTAMP, refusal_reason=? "
                       "WHERE id=? AND status=?", (ST_APPROVED if approve else ST_REFUSED, user, None if approve else reason,
                                                   oid, ST_PENDING))
    if cur.rowcount != 1:
        raise PricingError("Commande déjà traitée", 409)
    deps["log_audit"](conn, user, "APPROVE_INTER_ORDER" if approve else "REFUSE_INTER_ORDER", "inter_order", oid,
                      f"{o['number']} {'approuvée' if approve else 'refusée — ' + reason}")
    deps["notify"](conn, "inter_order_decision", f"Commande PREVA {'approuvée' if approve else 'refusée'}", o["number"],
                   "preva_bc", env="PREVA", priority="SUCCES" if approve else "ALERTE", section="preva_bc",
                   dedup_key=f"evt:inter:{oid}:decision", user=user)


def ship(conn, deps, user, oid):
    """Sortie du stock VCF — UNE seule fois, à l'expédition (jamais à la création, l'approbation ou le refus)."""
    o = _order(conn, oid)
    if o["status"] != ST_APPROVED:
        raise PricingError(f"Expédition impossible : la commande est « {o['status']} »", 409)
    cur = conn.execute("UPDATE inter_orders SET status=?, shipped_by=?, shipped_at=CURRENT_TIMESTAMP WHERE id=? AND status=?",
                       (ST_SHIPPED, user, oid, ST_APPROVED))
    if cur.rowcount != 1:
        raise PricingError("Commande déjà expédiée", 409)
    for ln in conn.execute("SELECT * FROM inter_order_lines WHERE order_id=?", (oid,)).fetchall():
        p = conn.execute("SELECT * FROM products WHERE id=?", (ln["product_id"],)).fetchone()
        before = p["quantity"] or 0
        c2 = conn.execute("UPDATE products SET quantity = ROUND(quantity - ?, 4), updated_at=CURRENT_TIMESTAMP, updated_by=? "
                          "WHERE id=? AND quantity - COALESCE(reserved_quantity,0) >= ?",
                          (ln["quantity"], user, ln["product_id"], ln["quantity"]))
        if c2.rowcount != 1:
            raise PricingError(f"Stock VCF insuffisant pour « {ln['product_name']} » (disponible "
                               f"{round(before - (p['reserved_quantity'] or 0), 3)}, demandé {ln['quantity']}) : "
                               "aucune sortie effectuée", 400)
        deps["log_movement"](conn, ln["product_id"], ln["product_code"], ln["product_name"], "out", ln["quantity"],
                             f"Commande PREVA {o['number']} (expédition)", user, before, round(before - ln["quantity"], 4))
    deps["log_audit"](conn, user, "SHIP_INTER_ORDER", "inter_order", oid, f"{o['number']} expédiée : stock VCF diminué")
    deps["notify"](conn, "inter_order_shipped", "Commande VCF expédiée", o["number"], "preva_bc", env="PREVA",
                   section="preva_bc", dedup_key=f"evt:inter:{oid}:shipped", user=user)


def receive(conn, deps, user, oid):
    """Entrée du stock PREVA — UNE seule fois, à la réception confirmée par PREVA."""
    import preva as _pv
    o = _order(conn, oid)
    if o["status"] != ST_SHIPPED:
        raise PricingError(f"Réception impossible : la commande est « {o['status']} »", 409)
    cur = conn.execute("UPDATE inter_orders SET status=?, received_by=?, received_at=CURRENT_TIMESTAMP WHERE id=? AND status=?",
                       (ST_RECEIVED, user, oid, ST_SHIPPED))
    if cur.rowcount != 1:
        raise PricingError("Commande déjà réceptionnée", 409)
    today = deps["today"]()
    for ln in conn.execute("SELECT * FROM inter_order_lines WHERE order_id=?", (oid,)).fetchall():
        p = conn.execute("SELECT * FROM products WHERE id=?", (ln["product_id"],)).fetchone()
        before = _pv.stock_preva(conn, ln["product_id"])
        _pv._set_preva(conn, ln["product_id"], ln["quantity"])
        _pv._ledger(conn, user, today, "INTER_IN_PREVA", "PREVA", p, ln["quantity"], before, doc_type="inter_order",
                    doc_id=oid, doc_number=o["number"], unit_price=ln["unit_price"], note=f"Commande {o['number']} reçue de VCF")
    deps["log_audit"](conn, user, "RECEIVE_INTER_ORDER", "inter_order", oid, f"{o['number']} réceptionnée : stock PREVA augmenté")


# ─────────────────────────────────────────────
# Routes
# ─────────────────────────────────────────────
def register_pricing(app, deps):
    import datetime
    from functools import wraps
    from flask import jsonify, request, session

    deps = dict(deps)
    deps["today"] = lambda: datetime.date.today().isoformat()
    mod_req = deps["module_required"]
    mod_any = deps["module_any_required"]
    full = deps["module_full_access_required"]

    def api(fn):
        @wraps(fn)
        def wrapper(*a, **k):
            conn = deps["get_db_connection"]()
            try:
                res = fn(conn, session.get("username") or "?", *a, **k)
                conn.commit()
                return res
            except PricingError as e:
                conn.rollback()
                return jsonify({"success": False, "error": str(e)}), e.status
            except sqlite3.IntegrityError as e:
                conn.rollback()
                return jsonify({"success": False, "error": f"Contrainte d'intégrité : {e}"}), 400
            finally:
                conn.close()
        return wrapper

    def route(path, methods, perm, name):
        def deco(fn):
            return app.route(path, methods=methods, endpoint=name)(perm(api(fn)))
        return deco

    body = lambda: request.get_json(silent=True) or {}

    # ── Module Prix ──
    @route("/api/prices", ["GET"], mod_req("prices"), "prices_list")
    def prices_list(conn, user):
        q = (request.args.get("q") or "").strip()
        try:
            page = max(1, int(request.args.get("page", 1)))
            per = min(200, max(1, int(request.args.get("per_page", 50))))
        except ValueError:
            raise PricingError("Pagination invalide")
        where, args = "p.type='finished'", []
        if q:
            esc = q.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
            where += " AND (p.name LIKE ? ESCAPE '\\' OR p.product_code LIKE ? ESCAPE '\\')"
            args += [f"%{esc}%", f"%{esc}%"]
        total = conn.execute(f"SELECT COUNT(*) FROM products p WHERE {where}", args).fetchone()[0]
        rows = conn.execute(
            f"SELECT p.id, p.product_code, p.name, p.packaging, pp.prix_distributeur, pp.prix_gros, pp.tva_rate, "
            f"pp.updated_at, pp.updated_by FROM products p LEFT JOIN product_prices pp ON pp.product_id=p.id "
            f"WHERE {where} ORDER BY p.name, p.id LIMIT ? OFFSET ?", args + [per, (page - 1) * per]).fetchall()
        dflt = default_tva(conn)
        items = []
        for r in rows:
            d = dict(r)
            d["prix_distributeur"] = d["prix_distributeur"] or 0
            d["prix_gros"] = d["prix_gros"] or 0
            d["tva_effective"] = d["tva_rate"] if d["tva_rate"] is not None else dflt
            items.append(d)
        return jsonify({"success": True, "items": items, "total": total, "page": page, "per_page": per,
                        "tva_default": dflt})

    @route("/api/prices/<int:pid>", ["PUT"], full("prices"), "prices_put")
    def prices_put(conn, user, pid):
        p = conn.execute("SELECT * FROM products WHERE id=? AND type='finished'", (pid,)).fetchone()
        if not p:
            raise PricingError("Produit fini introuvable", 404)
        d = body()
        old = price_row(conn, pid)
        dist = money(d["prix_distributeur"], "Prix distributeur") if "prix_distributeur" in d else (old["prix_distributeur"] if old else 0.0)
        gros = money(d["prix_gros"], "Prix gros") if "prix_gros" in d else (old["prix_gros"] if old else 0.0)
        if "tva_rate" in d:
            tva = money(d["tva_rate"], "Taux de TVA", maxv=100.0, allow_none=True)
        else:
            tva = old["tva_rate"] if old else None
        # AUCUNE comparaison entre les deux prix : l'entreprise décide librement des valeurs.
        conn.execute("INSERT INTO product_prices (product_id, prix_distributeur, prix_gros, tva_rate, updated_by) VALUES (?,?,?,?,?) "
                     "ON CONFLICT(product_id) DO UPDATE SET prix_distributeur=excluded.prix_distributeur, "
                     "prix_gros=excluded.prix_gros, tva_rate=excluded.tva_rate, updated_at=CURRENT_TIMESTAMP, "
                     "updated_by=excluded.updated_by", (pid, dist, gros, tva, user))
        conn.execute("UPDATE products SET unit_price=? WHERE id=?", (gros, pid))   # miroir de compatibilité (lecteurs SQL historiques)
        deps["log_audit"](conn, user, "UPDATE_PRICE", "product", pid, f"Prix {p['name']}",
                          old_value=(f"dist={old['prix_distributeur']} gros={old['prix_gros']} tva={old['tva_rate']}" if old else None),
                          new_value=f"dist={dist} gros={gros} tva={tva}")
        return jsonify({"success": True, "prix_distributeur": dist, "prix_gros": gros, "tva_rate": tva})

    # ── Commandes PREVA → VCF : côté VCF (Bon de Commande → Ventes) ──
    @route("/api/inter_orders", ["GET"], mod_any("sales_orders", "preva_bc"), "inter_list")
    def inter_list(conn, user):
        return jsonify({"success": True, "orders": list_orders(conn)})

    @route("/api/inter_orders/<int:i>/approve", ["POST"], full("sales_orders"), "inter_approve")
    def inter_approve(conn, user, i):
        decide(conn, deps, user, i, True)
        return jsonify({"success": True})

    @route("/api/inter_orders/<int:i>/refuse", ["POST"], full("sales_orders"), "inter_refuse")
    def inter_refuse(conn, user, i):
        decide(conn, deps, user, i, False, body().get("reason"))
        return jsonify({"success": True})

    @route("/api/inter_orders/<int:i>/ship", ["POST"], full("sales_orders"), "inter_ship")
    def inter_ship(conn, user, i):
        ship(conn, deps, user, i)
        return jsonify({"success": True})

    # ── Côté PREVA (permission « Bon de Commande » PREVA) ──
    @route("/api/preva/inter_orders", ["GET"], mod_req("preva_bc"), "preva_inter_list")
    def preva_inter_list(conn, user):
        return jsonify({"success": True, "orders": list_orders(conn)})

    @route("/api/preva/inter_catalogue", ["GET"], mod_req("preva_bc"), "preva_inter_catalogue")
    def preva_inter_catalogue(conn, user):
        dflt = default_tva(conn)
        rows = conn.execute("SELECT p.id, p.product_code, p.name, p.packaging, COALESCE(pp.prix_distributeur,0) AS prix_distributeur, "
                            "pp.tva_rate FROM products p LEFT JOIN product_prices pp ON pp.product_id=p.id "
                            "WHERE p.type='finished' ORDER BY p.name").fetchall()
        out = []
        for r in rows:
            d = dict(r)
            d["tva_rate"] = d["tva_rate"] if d["tva_rate"] is not None else dflt
            out.append(d)
        return jsonify({"success": True, "products": out})

    @route("/api/preva/inter_orders", ["POST"], full("preva_bc"), "preva_inter_create")
    def preva_inter_create(conn, user):
        oid, number, dup = create_order(conn, deps, user, body())
        return jsonify({"success": True, "id": oid, "number": number, "duplicate": dup})

    @route("/api/preva/inter_orders/<int:i>/receive", ["POST"], full("preva_bc"), "preva_inter_receive")
    def preva_inter_receive(conn, user, i):
        receive(conn, deps, user, i)
        return jsonify({"success": True})

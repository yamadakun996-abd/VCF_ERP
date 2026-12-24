# -*- coding: utf-8 -*-
"""Phase 19 — « Bon de sortie gratuite » (produits remis gratuitement à un bénéficiaire).

Principes (tout est ADDITIF, aucune table existante n'est modifiée ou recréée) :
  • Le stock utilisé est le stock EXISTANT (table products + journal stock_movements) : aucun stock indépendant.
  • La sortie de stock se fait UNE seule fois, à la validation (transition Brouillon → Validé protégée par un UPDATE
    conditionnel dans une transaction BEGIN IMMEDIATE : double clic / requêtes répétées = un seul effet).
  • Imprimer / consulter / réimprimer ne touche jamais ni le bon ni le stock (seul un événement d'historique est ajouté).
  • Annulation d'un bon Validé : retour au stock UNE seule fois (Validé → Annulé, motif obligatoire), historique conservé.
  • Aucun montant n'est stocké : le document affiche 0,00 DH. Aucune facture, aucun règlement, aucun revenu n'est créé.
Tables : free_issue_vouchers, free_issue_items, free_issue_events.
"""
import datetime
import math
import re
import sqlite3

TYPES = ("Client", "Employé", "Responsable", "Autre")
ST_DRAFT, ST_VALID, ST_CANCELLED = "Brouillon", "Validé", "Annulé"
MAX_QTY = 1_000_000.0
# Permission UNIQUE et ordinaire (comme les autres modules) : clé « free_issues », libellé « Bon de sortie gratuite » (permissions.py).
# Les règles de rôle existantes sont inchangées : l'annulation d'un bon reste réservée aux rôles « gestion complète » (admin / administration).
PERM = "free_issues"

SCHEMA = """
CREATE TABLE IF NOT EXISTS free_issue_vouchers (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    number TEXT UNIQUE NOT NULL,
    request_id TEXT UNIQUE,
    voucher_date TEXT NOT NULL,
    beneficiary_name TEXT NOT NULL CHECK(length(trim(beneficiary_name)) > 0),
    beneficiary_type TEXT CHECK(beneficiary_type IS NULL OR beneficiary_type IN ('Client','Employé','Responsable','Autre')),
    reason TEXT,
    comment TEXT,
    status TEXT NOT NULL DEFAULT 'Brouillon' CHECK(status IN ('Brouillon','Validé','Annulé')),
    created_by TEXT, created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    validated_by TEXT, validated_at TIMESTAMP,
    cancelled_by TEXT, cancelled_at TIMESTAMP, cancellation_reason TEXT
);
CREATE INDEX IF NOT EXISTS idx_free_issue_date ON free_issue_vouchers(voucher_date);
CREATE TABLE IF NOT EXISTS free_issue_items (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    voucher_id INTEGER NOT NULL REFERENCES free_issue_vouchers(id),
    product_id INTEGER NOT NULL REFERENCES products(id),
    product_code TEXT NOT NULL,
    product_name TEXT NOT NULL,
    unit TEXT,
    quantity REAL NOT NULL CHECK(quantity > 0),
    out_movement_id INTEGER,      -- stock_movements.id de la sortie (renseigné à la validation, une seule fois)
    return_movement_id INTEGER    -- stock_movements.id du retour au stock (renseigné à l'annulation, une seule fois)
);
CREATE INDEX IF NOT EXISTS idx_free_issue_items_voucher ON free_issue_items(voucher_id);
CREATE TABLE IF NOT EXISTS free_issue_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    voucher_id INTEGER NOT NULL REFERENCES free_issue_vouchers(id),
    action TEXT NOT NULL,
    username TEXT,
    details TEXT,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);
CREATE INDEX IF NOT EXISTS idx_free_issue_events_voucher ON free_issue_events(voucher_id);

-- Statuts : Brouillon → Validé | Annulé ; Validé → Annulé ; Annulé est final.
CREATE TRIGGER IF NOT EXISTS trg_fi_status BEFORE UPDATE OF status ON free_issue_vouchers
WHEN NOT (OLD.status = NEW.status
    OR (OLD.status = 'Brouillon' AND NEW.status IN ('Validé','Annulé'))
    OR (OLD.status = 'Validé' AND NEW.status = 'Annulé'))
BEGIN SELECT RAISE(ABORT, 'Transition de statut interdite'); END;
-- Après validation : numéro, date, bénéficiaire, motif, type et commentaire sont figés (pas de modification silencieuse).
CREATE TRIGGER IF NOT EXISTS trg_fi_frozen BEFORE UPDATE OF number, voucher_date, beneficiary_name, beneficiary_type, reason, comment
ON free_issue_vouchers WHEN OLD.status <> 'Brouillon'
BEGIN SELECT RAISE(ABORT, 'Bon validé : modification interdite (utiliser la procédure d''annulation)'); END;
CREATE TRIGGER IF NOT EXISTS trg_fi_nodelete BEFORE DELETE ON free_issue_vouchers
BEGIN SELECT RAISE(ABORT, 'Suppression interdite : historique conservé'); END;
-- Lignes : quantités/produits figés hors brouillon ; seuls les liens vers les mouvements de stock peuvent être posés (une fois).
CREATE TRIGGER IF NOT EXISTS trg_fi_items_frozen BEFORE UPDATE OF voucher_id, product_id, product_code, product_name, unit, quantity
ON free_issue_items WHEN (SELECT status FROM free_issue_vouchers WHERE id = OLD.voucher_id) <> 'Brouillon'
BEGIN SELECT RAISE(ABORT, 'Bon validé : lignes figées'); END;
CREATE TRIGGER IF NOT EXISTS trg_fi_items_noinsert BEFORE INSERT ON free_issue_items
WHEN (SELECT status FROM free_issue_vouchers WHERE id = NEW.voucher_id) <> 'Brouillon'
BEGIN SELECT RAISE(ABORT, 'Bon validé : ajout de ligne interdit'); END;
CREATE TRIGGER IF NOT EXISTS trg_fi_items_nodelete BEFORE DELETE ON free_issue_items
WHEN (SELECT status FROM free_issue_vouchers WHERE id = OLD.voucher_id) <> 'Brouillon'
BEGIN SELECT RAISE(ABORT, 'Bon validé : suppression de ligne interdite'); END;
CREATE TRIGGER IF NOT EXISTS trg_fi_out_once BEFORE UPDATE OF out_movement_id ON free_issue_items
WHEN OLD.out_movement_id IS NOT NULL
BEGIN SELECT RAISE(ABORT, 'Sortie de stock déjà enregistrée'); END;
CREATE TRIGGER IF NOT EXISTS trg_fi_return_once BEFORE UPDATE OF return_movement_id ON free_issue_items
WHEN OLD.return_movement_id IS NOT NULL
BEGIN SELECT RAISE(ABORT, 'Retour au stock déjà enregistré'); END;
-- Historique en ajout seul.
CREATE TRIGGER IF NOT EXISTS trg_fi_events_noupdate BEFORE UPDATE ON free_issue_events
BEGIN SELECT RAISE(ABORT, 'Historique : modification interdite'); END;
CREATE TRIGGER IF NOT EXISTS trg_fi_events_nodelete BEFORE DELETE ON free_issue_events
BEGIN SELECT RAISE(ABORT, 'Historique : suppression interdite'); END;
"""

DROP_SQL = """
-- RETOUR ARRIÈRE (facultatif, uniquement si AUCUN bon n'a été validé ; sinon conserver les tables pour la traçabilité) :
DROP TRIGGER IF EXISTS trg_fi_events_nodelete; DROP TRIGGER IF EXISTS trg_fi_events_noupdate;
DROP TRIGGER IF EXISTS trg_fi_return_once; DROP TRIGGER IF EXISTS trg_fi_out_once;
DROP TRIGGER IF EXISTS trg_fi_items_nodelete; DROP TRIGGER IF EXISTS trg_fi_items_noinsert; DROP TRIGGER IF EXISTS trg_fi_items_frozen;
DROP TRIGGER IF EXISTS trg_fi_nodelete; DROP TRIGGER IF EXISTS trg_fi_frozen; DROP TRIGGER IF EXISTS trg_fi_status;
DROP TABLE IF EXISTS free_issue_events; DROP TABLE IF EXISTS free_issue_items; DROP TABLE IF EXISTS free_issue_vouchers;
"""


class FreeIssueError(Exception):
    def __init__(self, msg, status=400):
        super().__init__(msg)
        self.status = status


def ensure_schema(conn):
    """Additif et idempotent : ne touche à aucune table existante, ne modifie aucune donnée."""
    conn.executescript(SCHEMA)
    conn.commit()


# ─────────────────────────────────────────────
# Validation des données
# ─────────────────────────────────────────────
def _qty(v, label):
    try:
        f = float(str(v).replace(",", "."))
    except (TypeError, ValueError):
        raise FreeIssueError(f"{label} : quantité invalide")
    if not math.isfinite(f) or f <= 0:
        raise FreeIssueError(f"{label} : la quantité doit être supérieure à zéro")
    if f > MAX_QTY:
        raise FreeIssueError(f"{label} : quantité trop élevée")
    return round(f, 3)


def _clean(v, maxlen):
    s = re.sub(r"\s+", " ", str(v or "")).strip()
    if len(s) > maxlen:
        raise FreeIssueError(f"Texte trop long (maximum {maxlen} caractères)")
    return s


def _parse_date(v, today):
    s = (str(v).strip() if v else "") or today
    try:
        datetime.date.fromisoformat(s[:10])
    except ValueError:
        raise FreeIssueError("Date invalide")
    return s[:10]


def parse_payload(data, today):
    """Valide et normalise le corps d'un bon. Les lignes d'un même produit sont fusionnées (quantités additionnées)."""
    name = _clean(data.get("beneficiary_name"), 120)
    if not name:
        raise FreeIssueError("Le nom du bénéficiaire est obligatoire")
    btype = _clean(data.get("beneficiary_type"), 20) or None
    if btype is not None and btype not in TYPES:
        raise FreeIssueError("Type de bénéficiaire invalide")
    items = data.get("items")
    if not isinstance(items, list) or not items:
        raise FreeIssueError("Le bon doit contenir au moins une ligne de produit")
    merged, order = {}, []
    for it in items:
        if not isinstance(it, dict):
            raise FreeIssueError("Ligne de produit invalide")
        try:
            pid = int(it.get("product_id"))
        except (TypeError, ValueError):
            raise FreeIssueError("Produit invalide")
        q = _qty(it.get("quantity"), "Quantité")
        if pid not in merged:
            merged[pid] = 0.0
            order.append(pid)
        merged[pid] = round(merged[pid] + q, 3)
    return {
        "voucher_date": _parse_date(data.get("date") or data.get("voucher_date"), today),
        "beneficiary_name": name,
        "beneficiary_type": btype,
        "reason": _clean(data.get("reason"), 300) or None,
        "comment": _clean(data.get("comment"), 600) or None,
        "lines": [(pid, merged[pid]) for pid in order],
        "request_id": _clean(data.get("request_id"), 80) or None,
    }


def _product_for_line(conn, pid):
    p = conn.execute("SELECT * FROM products WHERE id=?", (pid,)).fetchone()
    if not p:
        raise FreeIssueError("Produit introuvable")
    if p["type"] != "finished":
        raise FreeIssueError(f"{p['name']} : seuls les produits finis du catalogue peuvent être remis")
    return p


def _available(p):
    return round((p["quantity"] or 0) - (p["reserved_quantity"] or 0), 3)


def check_stock(conn, rows):
    """rows : [(product_id, quantity)] — contrôle selon la règle existante (disponible = quantité − réservé)."""
    for pid, qty in rows:
        p = _product_for_line(conn, pid)
        if qty > _available(p) + 1e-9:
            raise FreeIssueError(f"Stock insuffisant pour {p['name']} : disponible {_available(p)}, demandé {qty}", 409)


# ─────────────────────────────────────────────
# Enregistrement des routes
# ─────────────────────────────────────────────
def register_free_issue(app, deps):
    from functools import wraps
    from flask import jsonify, request, session

    mod_req = deps["module_required"]
    full = deps["module_full_access_required"]
    log_audit = deps["log_audit"]
    next_number = deps["next_number"]
    today = lambda: datetime.date.today().isoformat()

    def api(fn):
        @wraps(fn)
        def wrapper(*a, **k):
            conn = deps["get_db_connection"]()
            try:
                res = fn(conn, session.get("username") or "?", *a, **k)
                if conn.in_transaction:
                    conn.commit()
                return res
            except FreeIssueError as e:
                conn.rollback()
                return jsonify({"success": False, "error": str(e)}), e.status
            except sqlite3.IntegrityError as e:
                conn.rollback()
                return jsonify({"success": False, "error": f"Contrainte d'intégrité : {e}"}), 400
            except sqlite3.OperationalError as e:
                conn.rollback()
                return jsonify({"success": False, "error": f"Opération refusée : {e}"}), 409
            finally:
                conn.close()
        return wrapper

    def route(path, methods, perm, name):
        def deco(fn):
            return app.route(path, methods=methods, endpoint=name)(perm(api(fn)))
        return deco

    body = lambda: request.get_json(silent=True) or {}

    def event(conn, vid, action, user, details=None):
        conn.execute("INSERT INTO free_issue_events (voucher_id, action, username, details) VALUES (?,?,?,?)",
                     (vid, action, user, details))

    def load(conn, vid):
        v = conn.execute("SELECT * FROM free_issue_vouchers WHERE id=?", (vid,)).fetchone()
        if not v:
            raise FreeIssueError("Bon introuvable", 404)
        return v

    def items_of(conn, vid):
        return [dict(r) for r in conn.execute("SELECT * FROM free_issue_items WHERE voucher_id=? ORDER BY id", (vid,))]

    def detail(conn, vid, with_events=True):
        v = dict(load(conn, vid))
        v["items"] = items_of(conn, vid)
        if with_events:
            v["events"] = [dict(r) for r in conn.execute(
                "SELECT * FROM free_issue_events WHERE voucher_id=? ORDER BY id", (vid,))]
        return v

    def insert_items(conn, vid, lines):
        for pid, qty in lines:
            p = _product_for_line(conn, pid)
            conn.execute(
                "INSERT INTO free_issue_items (voucher_id, product_id, product_code, product_name, unit, quantity) VALUES (?,?,?,?,?,?)",
                (vid, p["id"], p["product_code"], p["name"], (p["unit"] or p["packaging"] or "").strip(), qty))

    def do_validate(conn, user, vid):
        """Transition atomique Brouillon → Validé + sortie de stock. L'appelant a ouvert BEGIN IMMEDIATE."""
        cur = conn.execute(
            "UPDATE free_issue_vouchers SET status='Validé', validated_by=?, validated_at=CURRENT_TIMESTAMP "
            "WHERE id=? AND status='Brouillon'", (user, vid))
        if cur.rowcount != 1:
            v = load(conn, vid)
            raise FreeIssueError(f"Ce bon est déjà {v['status'].lower()} : aucune nouvelle sortie de stock", 409)
        v = load(conn, vid)
        its = items_of(conn, vid)
        check_stock(conn, [(i["product_id"], i["quantity"]) for i in its])
        for i in its:
            p = conn.execute("SELECT * FROM products WHERE id=?", (i["product_id"],)).fetchone()
            before = p["quantity"] or 0
            after = round(before - i["quantity"], 6)
            conn.execute("UPDATE products SET quantity=?, updated_at=CURRENT_TIMESTAMP, updated_by=? WHERE id=?",
                         (after, user, p["id"]))
            mv = conn.execute(
                "INSERT INTO stock_movements (product_id, product_code, product_name, type, quantity, reason, created_by, quantity_before, quantity_after) "
                "VALUES (?,?,?,?,?,?,?,?,?)",
                (p["id"], p["product_code"], p["name"], "out", i["quantity"], f"Sortie gratuite ({v['number']})", user, before, after))
            conn.execute("UPDATE free_issue_items SET out_movement_id=? WHERE id=? AND out_movement_id IS NULL", (mv.lastrowid, i["id"]))
        event(conn, vid, "VALIDATION", user, f"Sortie de stock enregistrée ({len(its)} ligne(s))")
        log_audit(conn, user, "VALIDATE_FREE_ISSUE", "free_issue", vid, f"{v['number']} — {v['beneficiary_name']} — sortie de stock")
        return v

    def begin(conn):
        conn.commit()
        conn.execute("BEGIN IMMEDIATE")

    # ── Liste ──
    @route("/api/free_issues", ["GET"], mod_req(PERM), "free_issues_list")
    def fi_list(conn, user):
        q = (request.args.get("q") or "").strip()
        start, end = request.args.get("start"), request.args.get("end")
        status = request.args.get("status")
        try:
            page = max(1, int(request.args.get("page", 1)))
            per = min(200, max(1, int(request.args.get("per_page", 25))))
        except ValueError:
            raise FreeIssueError("Pagination invalide")
        where, args = ["1=1"], []
        if q:
            esc = q.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
            where.append("(v.number LIKE ? ESCAPE '\\' OR v.beneficiary_name LIKE ? ESCAPE '\\')")
            args += [f"%{esc}%", f"%{esc}%"]
        if start:
            where.append("v.voucher_date >= ?"); args.append(start)
        if end:
            where.append("v.voucher_date <= ?"); args.append(end)
        if status in (ST_DRAFT, ST_VALID, ST_CANCELLED):
            where.append("v.status = ?"); args.append(status)
        w = " AND ".join(where)
        total = conn.execute(f"SELECT COUNT(*) FROM free_issue_vouchers v WHERE {w}", args).fetchone()[0]
        rows = conn.execute(
            f"SELECT v.*, (SELECT COUNT(*) FROM free_issue_items i WHERE i.voucher_id=v.id) AS nb_lines, "
            f"(SELECT COALESCE(SUM(quantity),0) FROM free_issue_items i WHERE i.voucher_id=v.id) AS total_qty "
            f"FROM free_issue_vouchers v WHERE {w} ORDER BY v.voucher_date DESC, v.id DESC LIMIT ? OFFSET ?",
            args + [per, (page - 1) * per]).fetchall()
        return jsonify({"success": True, "vouchers": [dict(r) for r in rows], "total": total, "page": page, "per_page": per})

    # ── Détail ──
    @route("/api/free_issues/<int:vid>", ["GET"], mod_req(PERM), "free_issues_get")
    def fi_get(conn, user, vid):
        return jsonify({"success": True, "voucher": detail(conn, vid)})

    # ── Création (Brouillon, ou Validé directement si l'utilisateur a aussi le droit de valider) ──
    @route("/api/free_issues", ["POST"], mod_req(PERM), "free_issues_create")
    def fi_create(conn, user):
        data = body()
        p = parse_payload(data, today())
        want_validate = (data.get("status") == ST_VALID)
        begin(conn)  # BEGIN IMMEDIATE : numérotation + contrôle de stock + écritures sérialisés
        if p["request_id"]:
            old = conn.execute("SELECT id, number, status FROM free_issue_vouchers WHERE request_id=?", (p["request_id"],)).fetchone()
            if old:  # requête rejouée (double clic, retry réseau) : aucun nouveau bon, aucune nouvelle sortie
                conn.rollback()
                return jsonify({"success": True, "id": old["id"], "number": old["number"], "status": old["status"], "duplicate": True})
        for pid, _ in p["lines"]:
            _product_for_line(conn, pid)
        if want_validate:
            check_stock(conn, p["lines"])
        number = next_number(conn, "free_issue_vouchers", "BSG")
        cur = conn.execute(
            "INSERT INTO free_issue_vouchers (number, request_id, voucher_date, beneficiary_name, beneficiary_type, reason, comment, status, created_by) "
            "VALUES (?,?,?,?,?,?,?, 'Brouillon', ?)",
            (number, p["request_id"], p["voucher_date"], p["beneficiary_name"], p["beneficiary_type"], p["reason"], p["comment"], user))
        vid = cur.lastrowid
        insert_items(conn, vid, p["lines"])
        event(conn, vid, "CRÉATION", user, f"{len(p['lines'])} ligne(s)")
        log_audit(conn, user, "CREATE_FREE_ISSUE", "free_issue", vid, f"{number} — {p['beneficiary_name']}")
        if want_validate:
            do_validate(conn, user, vid)
        conn.commit()
        return jsonify({"success": True, "id": vid, "number": number, "status": ST_VALID if want_validate else ST_DRAFT})

    # ── Modification : brouillon uniquement ──
    @route("/api/free_issues/<int:vid>", ["PUT"], mod_req(PERM), "free_issues_update")
    def fi_update(conn, user, vid):
        p = parse_payload(body(), today())
        begin(conn)
        v = load(conn, vid)
        if v["status"] != ST_DRAFT:
            raise FreeIssueError("Bon validé ou annulé : modification interdite (utiliser la procédure d'annulation)", 409)
        for pid, _ in p["lines"]:
            _product_for_line(conn, pid)
        conn.execute("UPDATE free_issue_vouchers SET voucher_date=?, beneficiary_name=?, beneficiary_type=?, reason=?, comment=? WHERE id=? AND status='Brouillon'",
                     (p["voucher_date"], p["beneficiary_name"], p["beneficiary_type"], p["reason"], p["comment"], vid))
        conn.execute("DELETE FROM free_issue_items WHERE voucher_id=?", (vid,))
        insert_items(conn, vid, p["lines"])
        event(conn, vid, "MODIFICATION", user, "Brouillon modifié")
        log_audit(conn, user, "UPDATE_FREE_ISSUE", "free_issue", vid, f"{v['number']} (brouillon)")
        conn.commit()
        return jsonify({"success": True, "id": vid, "number": v["number"]})

    # ── Validation définitive : sortie de stock, une seule fois ──
    @route("/api/free_issues/<int:vid>/validate", ["POST"], mod_req(PERM), "free_issues_validate")
    def fi_validate(conn, user, vid):
        begin(conn)
        v = do_validate(conn, user, vid)
        conn.commit()
        return jsonify({"success": True, "id": vid, "number": v["number"], "status": ST_VALID})

    # ── Annulation contrôlée ──
    @route("/api/free_issues/<int:vid>/cancel", ["POST"], full(PERM), "free_issues_cancel")
    def fi_cancel(conn, user, vid):
        reason = _clean(body().get("reason"), 300)
        if not reason:
            raise FreeIssueError("Le motif de l'annulation est obligatoire")
        begin(conn)
        before = load(conn, vid)
        if before["status"] == ST_CANCELLED:
            raise FreeIssueError("Ce bon est déjà annulé : aucun second retour au stock", 409)
        was_valid = before["status"] == ST_VALID
        cur = conn.execute(
            "UPDATE free_issue_vouchers SET status='Annulé', cancelled_by=?, cancelled_at=CURRENT_TIMESTAMP, cancellation_reason=? "
            "WHERE id=? AND status IN ('Brouillon','Validé')", (user, reason, vid))
        if cur.rowcount != 1:
            raise FreeIssueError("Ce bon est déjà annulé : aucun second retour au stock", 409)
        restored = 0
        if was_valid:
            for i in items_of(conn, vid):
                if i["out_movement_id"] is None or i["return_movement_id"] is not None:
                    continue  # jamais sorti, ou déjà restitué : aucune restitution
                p = conn.execute("SELECT * FROM products WHERE id=?", (i["product_id"],)).fetchone()
                if not p:
                    continue
                b = p["quantity"] or 0
                a = round(b + i["quantity"], 6)
                conn.execute("UPDATE products SET quantity=?, updated_at=CURRENT_TIMESTAMP, updated_by=? WHERE id=?", (a, user, p["id"]))
                mv = conn.execute(
                    "INSERT INTO stock_movements (product_id, product_code, product_name, type, quantity, reason, created_by, quantity_before, quantity_after) "
                    "VALUES (?,?,?,?,?,?,?,?,?)",
                    (p["id"], p["product_code"], p["name"], "in", i["quantity"], f"Annulation sortie gratuite ({before['number']})", user, b, a))
                conn.execute("UPDATE free_issue_items SET return_movement_id=? WHERE id=? AND return_movement_id IS NULL", (mv.lastrowid, i["id"]))
                restored += 1
        event(conn, vid, "ANNULATION", user, f"Motif : {reason}" + (f" — {restored} ligne(s) restituée(s) au stock" if was_valid else " — brouillon, aucun mouvement de stock"))
        log_audit(conn, user, "CANCEL_FREE_ISSUE", "free_issue", vid, f"{before['number']} — motif : {reason}")
        conn.commit()
        return jsonify({"success": True, "id": vid, "status": ST_CANCELLED, "restored_lines": restored})

    # ── Impression / export : lecture seule du bon et du stock ; seul un événement d'historique est ajouté ──
    @route("/api/free_issues/<int:vid>/print", ["POST"], mod_req(PERM), "free_issues_print")
    def fi_print(conn, user, vid):
        v = detail(conn, vid, with_events=False)
        event(conn, vid, "IMPRESSION", user, "Impression / réimpression (aucun effet sur le stock)")
        conn.commit()
        return jsonify({"success": True, "voucher": v})

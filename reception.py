# -*- coding: utf-8 -*-
"""Fiche de réception des matières premières (MQ. HACCP.01) — module Bon de commande / Achats.

Principes :
- LECTURE SEULE sur les achats : aucune écriture dans purchase_orders / purchase_items / products /
  stock_movements. La génération n'écrit que dans reception_sheets / reception_sheet_lines.
- Lignes admissibles : lignes d'achat (purchase_items) dont la matière est de type 'raw' et de catégorie
  'naturelle' (Matière première naturelle) ou 'chimique' (Produit chimique), sur un bon de commande
  « Brouillon » ou « Validé » (les bons « Annulé » sont exclus).
- Une ligne d'achat = une ligne de fiche (jamais de fusion). Anti-doublon : purchase_item_id est UNIQUE
  dans reception_sheet_lines → une ligne d'achat ne peut figurer que sur UNE fiche, quels que soient les
  clics répétés, rafraîchissements ou requêtes concurrentes.
- Une fiche générée est un instantané figé (triggers SQLite) : la consulter / la réimprimer ne modifie rien.
"""
import html
import re
import uuid
from datetime import date
from functools import wraps

from flask import Response, jsonify, request, session

MODULE = "purchase_orders"
ELIGIBLE_CATEGORIES = ("naturelle", "chimique")          # Matière première naturelle / Produit chimique
ELIGIBLE_STATUSES = ("Brouillon", "Validé")              # « Annulé » exclu
ROWS_PER_PAGE = 10                                       # A4 paysage, lignes hautes (annotations manuscrites)
DOC_CODE = "MQ. HACCP.01"
DOC_VERSION = "01"
DOC_TITLE = "FICHE DE SUIVI DE LA RÉCEPTION DE MP INGREDIENT"
COMPANY = "VINAIGRERIE CONTINENTALE DE FÈS"

NO_ELIGIBLE_MSG = ("Aucune matière première naturelle ni aucun produit chimique admissible n'a été trouvé "
                   "dans les bons de commande d'achat.")
ALL_DONE_MSG = ("Toutes les lignes d'achat admissibles figurent déjà sur une fiche de réception. "
                "Aucune nouvelle ligne à ajouter.")

PENDING_SQL = f"""
    SELECT pi.id AS purchase_item_id, pi.purchase_order_id, po.number AS po_number, po.date AS line_date,
           po.status AS po_status,
           COALESCE(NULLIF(TRIM(s.name), ''), po.supplier_name) AS supplier_name,
           p.product_code AS product_code, p.name AS product_name, p.category AS category,
           p.unit AS unit, pi.quantity AS quantity
    FROM purchase_items pi
    JOIN purchase_orders po ON po.id = pi.purchase_order_id
    JOIN products p ON p.id = pi.product_id
    LEFT JOIN suppliers s ON s.id = po.supplier_id
    WHERE p.type = 'raw'
      AND LOWER(TRIM(COALESCE(p.category, ''))) IN ({",".join("?" * len(ELIGIBLE_CATEGORIES))})
      AND po.status IN ({",".join("?" * len(ELIGIBLE_STATUSES))})
      AND pi.id NOT IN (SELECT purchase_item_id FROM reception_sheet_lines)
    ORDER BY po.date, po.id, pi.id
"""


class ReceptionError(Exception):
    def __init__(self, msg, status=400):
        super().__init__(msg)
        self.status = status


# ───────────── Formats ─────────────
def fmt_qty(q):
    try:
        s = f"{round(float(q), 3):.3f}".rstrip("0").rstrip(".")
    except Exception:
        return str(q)
    return s.replace(".", ",")


def qty_unit(q, u):
    return f"{fmt_qty(q)} {(u or '').strip()}".strip()


def fr_date(iso):
    m = re.match(r"^(\d{4})-(\d{2})-(\d{2})", iso or "")
    return f"{m.group(3)}/{m.group(2)}/{m.group(1)}" if m else (iso or "")


def ensure_schema(conn):
    """Création additive et idempotente (aucune table existante modifiée, aucune donnée supprimée)."""
    c = conn.cursor()
    c.execute("""CREATE TABLE IF NOT EXISTS reception_sheets (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        number TEXT UNIQUE NOT NULL,
        doc_date TEXT NOT NULL,
        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        created_by TEXT)""")
    c.execute("""CREATE TABLE IF NOT EXISTS reception_sheet_lines (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        sheet_id INTEGER NOT NULL,
        line_no INTEGER NOT NULL,
        purchase_item_id INTEGER NOT NULL UNIQUE,
        purchase_order_id INTEGER,
        po_number TEXT,
        line_date TEXT,
        product_code TEXT,
        product_name TEXT,
        quantity REAL,
        unit TEXT,
        supplier_name TEXT,
        FOREIGN KEY (sheet_id) REFERENCES reception_sheets(id))""")
    c.execute("CREATE INDEX IF NOT EXISTS idx_reception_lines_sheet ON reception_sheet_lines(sheet_id)")
    # Instantané figé : une fiche générée et ses lignes ne se modifient ni ne se suppriment
    # (seul le passage du numéro provisoire TMP-… au numéro définitif FRM-… est autorisé à la création).
    c.execute("""CREATE TRIGGER IF NOT EXISTS trg_reception_sheets_locked_upd BEFORE UPDATE ON reception_sheets
                 WHEN OLD.number NOT LIKE 'TMP-%'
                 BEGIN SELECT RAISE(ABORT, 'Fiche de réception figée : modification interdite'); END""")
    c.execute("""CREATE TRIGGER IF NOT EXISTS trg_reception_lines_locked_upd BEFORE UPDATE ON reception_sheet_lines
                 BEGIN SELECT RAISE(ABORT, 'Fiche de réception figée : modification interdite'); END""")
    for tbl in ("reception_sheets", "reception_sheet_lines"):
        c.execute(f"""CREATE TRIGGER IF NOT EXISTS trg_{tbl}_locked_del BEFORE DELETE ON {tbl}
                      BEGIN SELECT RAISE(ABORT, 'Fiche de réception figée : suppression interdite'); END""")


# ───────────── Rendu HTML d'impression ─────────────
def _paginate(lines):
    return [lines[i:i + ROWS_PER_PAGE] for i in range(0, len(lines), ROWS_PER_PAGE)] or [[]]


def render_sheet(sheet, lines, auto_print=False):
    e = html.escape
    pages = _paginate(lines)
    total = len(pages)
    doc_date = fr_date(sheet["doc_date"])
    out = [f"""<!DOCTYPE html><html lang="fr"><head><meta charset="utf-8">
<title>{e(DOC_TITLE)} — {e(sheet['number'])}</title>
<style>
 @page {{ size: A4 landscape; margin: 8mm; }}
 * {{ box-sizing: border-box; }}
 body {{ font-family: Arial, Helvetica, sans-serif; font-size: 10pt; color: #000; margin: 0; background: #e8e8e8; }}
 .toolbar {{ position: sticky; top: 0; background: #1b5e20; color: #fff; padding: 8px 14px; display: flex; gap: 12px; align-items: center; }}
 .toolbar button {{ background: #fff; color: #1b5e20; border: 0; padding: 6px 14px; font-weight: bold; cursor: pointer; border-radius: 3px; }}
 .page {{ width: 279mm; height: 190mm; margin: 8px auto; background: #fff; padding: 0; position: relative;
          display: flex; flex-direction: column; page-break-after: always; break-after: page; overflow: hidden; }}
 .page:last-of-type {{ page-break-after: auto; break-after: auto; }}
 table {{ border-collapse: collapse; width: 100%; }}
 td, th {{ border: 0.6pt solid #000; padding: 2mm; vertical-align: middle; }}
 .head td {{ padding: 1.5mm 2mm; }}
 .head .company {{ width: 62mm; text-align: center; font-weight: bold; }}
 .head .company .abbr {{ font-size: 22pt; letter-spacing: 2px; color: #1b5e20; }}
 .head .company .name {{ font-size: 8.5pt; }}
 .head .title {{ text-align: center; font-weight: bold; font-size: 14pt; }}
 .head .meta {{ width: 62mm; font-size: 9pt; }}
 table.rows {{ margin-top: 3mm; table-layout: fixed; }}
 table.rows thead th {{ background: #e6efe6; font-size: 9pt; text-align: center; height: 11mm; }}
 table.rows tbody td {{ height: 13mm; font-size: 9.5pt; }}
 table.rows tr {{ page-break-inside: avoid; break-inside: avoid; }}
 .c {{ text-align: center; }}
 .foot {{ margin-top: auto; display: flex; justify-content: space-between; align-items: flex-end; padding-top: 2mm; font-size: 8.5pt; }}
 .foot .visa {{ border: 0.6pt solid #000; width: 70mm; height: 13mm; padding: 1.5mm 2mm; font-weight: bold; font-size: 9pt; }}
 .foot .int {{ font-weight: bold; }}
 @media print {{ body {{ background: #fff; }} .toolbar {{ display: none; }} .page {{ margin: 0; }} }}
</style></head><body>
<div class="toolbar"><button onclick="window.print()">Imprimer</button>
<span>{e(sheet['number'])} — {len(lines)} ligne(s) — {total} page(s) A4 paysage</span></div>"""]
    for pi, chunk in enumerate(pages, 1):
        rows = []
        for ln in chunk:
            rows.append(
                "<tr>"
                f"<td class='c'>{e(fr_date(ln['line_date']))}</td>"
                f"<td class='c'>{e(ln['product_code'] or '')}</td>"
                f"<td>{e(ln['product_name'] or '')}</td>"
                f"<td class='c'>{e(qty_unit(ln['quantity'], ln['unit']))}</td>"
                f"<td>{e(ln['supplier_name'] or '')}</td>"
                "<td></td><td></td><td></td><td></td><td></td></tr>")
        if not chunk:
            rows.append("<tr><td colspan='10' class='c'>Aucune ligne</td></tr>")
        out.append(f"""<div class="page">
<table class="head"><tr>
 <td class="company"><div class="abbr">VCF</div><div class="name">{e(COMPANY)}</div></td>
 <td class="title">{e(DOC_TITLE)}</td>
 <td class="meta">Code : <b>{e(DOC_CODE)}</b><br>Version : <b>{e(DOC_VERSION)}</b><br>Date : <b>{e(doc_date)}</b><br>Page <b>{pi}</b> sur <b>{total}</b></td>
</tr></table>
<table class="rows"><colgroup>
 <col style="width:22mm"><col style="width:22mm"><col style="width:46mm"><col style="width:22mm"><col style="width:36mm">
 <col style="width:18mm"><col style="width:22mm"><col style="width:28mm"><col style="width:20mm"><col style="width:43mm"></colgroup>
<thead><tr><th>DATE</th><th>N° Lot</th><th>Désignation MP</th><th>Quantité</th><th>Fournisseur</th><th>N° BL</th>
<th>État de propriété</th><th>Contrôle à la réception — Qualité</th><th>DLUO</th><th>Validation et observation</th></tr></thead>
<tbody>{''.join(rows)}</tbody></table>
<div class="foot"><div><span class="int">DOCUMENT INTERNE</span> — {e(DOC_CODE)} — Version {e(DOC_VERSION)} — {e(sheet['number'])}</div>
<div class="visa">VISA RQ :</div><div>Page {pi} sur {total}</div></div>
</div>""")
    out.append("</body></html>")
    if auto_print:
        out[-1] = "<script>window.addEventListener('load',function(){setTimeout(function(){window.print();},300);});</script></body></html>"
    return "".join(out)


# ───────────── Enregistrement des routes ─────────────
def register_reception(app, deps):
    read = deps["module_required"](MODULE)
    write = deps["module_full_access_required"](MODULE)
    idem = deps["idempotent"]
    get_db = deps["get_db_connection"]
    log_audit = deps.get("log_audit")

    def api(fn):
        @wraps(fn)
        def wrapper(*a, **k):
            conn = get_db()
            try:
                res = fn(conn, *a, **k)
                conn.commit()
                return res
            except ReceptionError as ex:
                conn.rollback()
                return jsonify({"success": False, "error": str(ex)}), ex.status
            except Exception:
                conn.rollback()
                raise
            finally:
                conn.close()
        return wrapper

    def pending(conn):
        return [dict(r) for r in conn.execute(PENDING_SQL, ELIGIBLE_CATEGORIES + ELIGIBLE_STATUSES).fetchall()]

    def eligible_total(conn):
        return conn.execute(f"""
            SELECT COUNT(*) FROM purchase_items pi JOIN purchase_orders po ON po.id = pi.purchase_order_id
            JOIN products p ON p.id = pi.product_id
            WHERE p.type='raw' AND LOWER(TRIM(COALESCE(p.category,''))) IN ({",".join("?" * len(ELIGIBLE_CATEGORIES))})
              AND po.status IN ({",".join("?" * len(ELIGIBLE_STATUSES))})""",
                            ELIGIBLE_CATEGORIES + ELIGIBLE_STATUSES).fetchone()[0]

    def load_sheet(conn, sid):
        sheet = conn.execute("SELECT * FROM reception_sheets WHERE id=?", (sid,)).fetchone()
        if not sheet:
            raise ReceptionError("Fiche introuvable", 404)
        lines = [dict(r) for r in conn.execute(
            "SELECT * FROM reception_sheet_lines WHERE sheet_id=? ORDER BY line_no", (sid,)).fetchall()]
        return dict(sheet), lines

    def route(path, methods, *decos):
        def deco(fn):
            f = api(fn)
            for d in reversed(decos):
                f = d(f)
            return app.route(path, methods=methods, endpoint="reception_" + fn.__name__)(f)
        return deco

    @route("/api/reception_sheets/pending", ["GET"], read)
    def reception_pending(conn):
        rows = pending(conn)
        for r in rows:
            r["quantity_label"] = qty_unit(r["quantity"], r["unit"])
            r["date_label"] = fr_date(r["line_date"])
        return jsonify({"success": True, "lines": rows, "count": len(rows)})

    @route("/api/reception_sheets", ["GET"], read)
    def reception_list(conn):
        rows = conn.execute("""SELECT s.*, (SELECT COUNT(*) FROM reception_sheet_lines l WHERE l.sheet_id = s.id) AS line_count
                               FROM reception_sheets s ORDER BY s.id DESC""").fetchall()
        out = []
        for r in rows:
            d = dict(r)
            d["pages"] = max(1, -(-d["line_count"] // ROWS_PER_PAGE))
            out.append(d)
        return jsonify({"success": True, "sheets": out})

    @route("/api/reception_sheets", ["POST"], write, idem)
    def reception_create(conn):
        conn.execute("BEGIN IMMEDIATE")          # sérialise les générations concurrentes
        rows = pending(conn)
        if not rows:
            raise ReceptionError(ALL_DONE_MSG if eligible_total(conn) else NO_ELIGIBLE_MSG, 400)
        user = session.get("username")
        cur = conn.execute("INSERT INTO reception_sheets (number, doc_date, created_by) VALUES (?,?,?)",
                           ("TMP-" + uuid.uuid4().hex, date.today().isoformat(), user))
        sid = cur.lastrowid
        number = f"FRM-{sid:04d}"
        # numéro définitif (le trigger de verrouillage n'autorise que ce passage TMP-… → FRM-…)
        conn.execute("UPDATE reception_sheets SET number=? WHERE id=?", (number, sid))
        try:
            for i, r in enumerate(rows, 1):
                conn.execute("""INSERT INTO reception_sheet_lines
                    (sheet_id, line_no, purchase_item_id, purchase_order_id, po_number, line_date,
                     product_code, product_name, quantity, unit, supplier_name)
                    VALUES (?,?,?,?,?,?,?,?,?,?,?)""",
                             (sid, i, r["purchase_item_id"], r["purchase_order_id"], r["po_number"], r["line_date"],
                              r["product_code"], r["product_name"], r["quantity"], r["unit"], r["supplier_name"]))
        except Exception as ex:
            if "UNIQUE" in str(ex).upper():
                raise ReceptionError("Ces lignes viennent d'être ajoutées à une autre fiche : rechargez la liste.", 409)
            raise
        if log_audit:
            log_audit(conn, user, "CREATE_RECEPTION_SHEET", "reception_sheet", sid,
                      details=f"Fiche de réception {number} : {len(rows)} ligne(s) d'achat (aucun achat ni stock modifié)")
        return jsonify({"success": True, "id": sid, "number": number, "lines": len(rows)})

    @route("/api/reception_sheets/<int:sid>", ["GET"], read)
    def reception_get(conn, sid):
        sheet, lines = load_sheet(conn, sid)
        return jsonify({"success": True, "sheet": sheet, "lines": lines})

    @app.route("/achats/fiche_reception/<int:sid>", methods=["GET"], endpoint="reception_sheet_print")
    def reception_print(sid):
        if "user_id" not in session:
            return Response("Non authentifié", 401)
        if not deps["has_module_access"](MODULE):
            return Response("Accès à ce module non autorisé", 403)
        conn = get_db()
        try:
            try:
                sheet, lines = load_sheet(conn, sid)
            except ReceptionError as ex:
                return Response(str(ex), ex.status)
            return Response(render_sheet(sheet, lines, auto_print=request.args.get("mode") == "print"),
                            mimetype="text/html")
        finally:
            conn.close()

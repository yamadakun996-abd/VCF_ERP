# -*- coding: utf-8 -*-
"""Fiche de traçabilité — liée à UNE production/fabrication précise (jamais au produit ni au stock).

Chaîne : produit commercial → production → recette réellement utilisée → matières premières réellement
consommées (production_lot_consumptions) → lots réellement consommés (production_mp_lots) → lot du produit fini
(production_orders.lot_number) → fiche → impression A4.

Règles : aucun lot n'est jamais deviné ni repris du stock ; une fiche VALIDÉE est un snapshot figé
(JSON + triggers SQLite) ; une production annulée invalide la fiche ; sans recette, sans famille, sans lot
(ou sans « Sans lot » explicite) → fiche non validable / non imprimable.
"""
import html
import json
import re
from functools import wraps

from flask import Response, jsonify, request, session

COMPANY_NAME = "Vinaigrerie continentales de Fès"       # « Fabriqué et conditionné par » (modèle officiel)
DEFAULT_STEPS = ["Pesage des ingrédients", "Mélange des ingrédients dans le mixeur"]   # étapes du modèle
PACKAGING_CATEGORY = "emballage"                          # catégorie des emballages (non listés sur la fiche)
MODULE = "production_orders"
BRANDS = ["Luna", "Assouane", "Donvito", "Madina", "Blondin", "Odelices"]   # marques commerciales autorisées (liste fermée)
UNIT_LABELS = {"kg": "Kg", "g": "g", "l": "Litre", "litre": "Litre", "litres": "Litre", "ml": "ml", "cl": "cl"}


class TraceError(Exception):
    def __init__(self, msg, status=400, issues=None):
        super().__init__(msg)
        self.status = status
        self.issues = issues


# ───────────── Formats ─────────────
def fmt_qty(q):
    try:
        s = f"{round(float(q), 3):.3f}".rstrip("0").rstrip(".")
    except Exception:
        return str(q)
    return s.replace(".", ",")


def unit_label(u):
    u = (u or "").strip()
    return UNIT_LABELS.get(u.lower(), u)


def qty_unit(q, u):
    return f"{fmt_qty(q)} {unit_label(u)}".strip()


def ddmmyy(iso):
    m = re.match(r"^(\d{4})-(\d{2})-(\d{2})", iso or "")
    return f"{m.group(3)}{m.group(2)}{m.group(1)[2:]}" if m else (iso or "")


def fr_date(ts):
    m = re.match(r"^(\d{4})-(\d{2})-(\d{2})(?:[ T](\d{2}:\d{2}))?", ts or "")
    return f"{m.group(3)}/{m.group(2)}/{m.group(1)}" + (f" {m.group(4)}" if m and m.group(4) else "") if m else (ts or "")


# ───────────── Construction de la fiche (données réelles de la production) ─────────────
def _issue(code, message, product_id=None):
    return {"code": code, "message": message, "product_id": product_id}


def _clean_steps(steps):
    out = []
    for s in steps or []:
        if not isinstance(s, dict):
            continue
        label = str(s.get("label") or "").strip()[:200]
        duration = str(s.get("duration") or "").strip()[:60]
        resp = str(s.get("responsible") or "").strip()[:200]
        if label or duration or resp:
            out.append({"label": label, "duration": duration, "responsible": resp})
    return out


def build_live(conn, order, sheet):
    """Vue de la fiche calculée à partir des données historiques de la production + champs manuels enregistrés."""
    issues = []
    status = order["status"]
    if status == "Annulé":
        issues.append(_issue("cancelled", "Production annulée : la fiche de traçabilité n'est pas valide."))
    elif status != "Terminé":
        issues.append(_issue("not_finished", f"Production « {status} » : la fiche n'est disponible que pour une production terminée."))

    prod = conn.execute("SELECT * FROM products WHERE id=?", (order["product_id"],)).fetchone()
    family = None
    if prod is not None and prod["trace_family_id"]:
        f = conn.execute("SELECT * FROM trace_families WHERE id=?", (prod["trace_family_id"],)).fetchone()
        if f:
            family = {"id": f["id"], "code": f["code"], "designation": f["designation"]}
    if not order["recipe_id"]:
        issues.append(_issue("no_recipe", "Production sans recette : impossible de générer la fiche (aucune matière première de référence)."))
    if family is None:
        issues.append(_issue("no_family", "Aucune famille de fiche (ex. KETCHUP) n'est définie pour le produit de cette production."))

    recipe_name, recipe_version = order["recipe_name_snapshot"], order["recipe_version_snapshot"]
    if order["recipe_id"] and not recipe_name:
        r = conn.execute("SELECT name, version FROM recipes WHERE id=?", (order["recipe_id"],)).fetchone()
        if r:
            recipe_name, recipe_version = r["name"], r["version"]

    # « Désignation du produit » = nom EXACT de la recette réellement utilisée (aucune reformulation).
    # Repli (productions anciennes sans nom de recette) : désignation de la famille, sinon vide.
    designation = recipe_name or (family["designation"] if family else "")

    outputs = [{"code": o["product_code"], "name": o["product_name"], "quantity": o["quantity"]}
               for o in conn.execute("SELECT * FROM production_order_outputs WHERE production_order_id=? ORDER BY id", (order["id"],))]
    if not outputs:
        outputs = [{"code": order["product_code"], "name": order["product_name"], "quantity": order["quantity"]}]

    # Matières premières RÉELLEMENT consommées pendant cette production (emballages exclus)
    cons = conn.execute(
        "SELECT product_id, MIN(product_code) code, MIN(product_name) name, SUM(quantity) q, MAX(unit) unit "
        "FROM production_lot_consumptions WHERE production_order_id=? AND LOWER(COALESCE(category,'')) != ? "
        "GROUP BY product_id ORDER BY MIN(id)", (order["id"], PACKAGING_CATEGORY)).fetchall()
    if status == "Terminé" and not cons:
        issues.append(_issue("no_consumption", "Aucune matière première consommée n'est enregistrée pour cette production."))

    # N° « lot » d'une matière première sur la fiche = sa RÉFÉRENCE (code produit) : plus de saisie manuelle.
    # Les lots saisis historiquement (production_mp_lots) restent en base mais ne pilotent plus la fiche.
    mps = []
    for c in cons:
        pid, consumed = c["product_id"], float(c["q"] or 0)
        if not (c["unit"] or "").strip():
            issues.append(_issue("unit_missing", f"{c['name']} : unité de consommation inconnue.", pid))
        ref = conn.execute("SELECT product_code FROM products WHERE id=?", (pid,)).fetchone()
        ref = (ref["product_code"] if ref and ref["product_code"] else c["code"]) or ""
        mps.append({"product_id": pid, "code": ref, "ref": ref, "name": c["name"], "quantity": consumed, "unit": c["unit"],
                    "lots": [], "no_lot": False, "note": "", "state": "ok"})

    # Phase 18 : composants spéciaux (Vinaigre / Eau) = instantané figé à la création de la production (jamais relu
    # depuis la recette actuelle). Quantité de la fiche = quantité par fournée × nombre de fournées, unité conservée.
    special = []
    try:
        raw_snap = order["special_components_snapshot"]
    except (IndexError, KeyError):
        raw_snap = None
    if raw_snap:
        batches = float(order["lot_count"] or 1)
        for c in json.loads(raw_snap):
            special.append({"code": c["code"], "name": c["name"], "quantity": round(float(c["quantity"]) * batches, 6),
                            "quantity_per_batch": c["quantity"], "unit": c["unit"], "degree": c.get("degree"), "batches": batches})
    brand = (sheet["brand"] if sheet else "") or ""
    expiry = (sheet["expiry"] if sheet else "") or ""
    if not brand.strip():
        issues.append(_issue("brand_missing", "« Marque commerciale » à renseigner (champ manuel)."))
    if not expiry.strip():
        issues.append(_issue("expiry_missing", "« Date de péremption » à renseigner (champ manuel)."))
    steps = _clean_steps(json.loads(sheet["steps_json"])) if sheet and sheet["steps_json"] else [
        {"label": s, "duration": "", "responsible": ""} for s in DEFAULT_STEPS]

    view = {
        "production": {"id": order["id"], "number": order["number"], "date": order["date"], "date_ddmmyy": ddmmyy(order["date"]),
                       "lot_number": order["lot_number"], "status": status, "responsible": order["responsible"],
                       "recipe_id": order["recipe_id"], "recipe_name": recipe_name, "recipe_version": recipe_version,
                       "quantity": order["quantity"], "lot_count": order["lot_count"]},
        "product": {"id": order["product_id"], "code": order["product_code"], "name": order["product_name"]},
        "outputs": outputs, "family": family, "company": COMPANY_NAME,
        "designation": designation, "ref_mode": True,
        "reference": " / ".join(dict.fromkeys(o["code"] for o in outputs if o["code"])) or (order["product_code"] or ""),
        "brand": brand, "expiry": expiry, "mps": mps, "special": special, "steps": steps,
    }
    return view, issues


def get_sheet(conn, order_id):
    return conn.execute("SELECT * FROM traceability_sheets WHERE production_order_id=?", (order_id,)).fetchone()


def resolve(conn, order_id):
    """→ (order, sheet_row, view, issues, validated). Une fiche validée est servie depuis son snapshot figé ;
    seule l'annulation de la production (état réel) l'invalide."""
    order = conn.execute("SELECT * FROM production_orders WHERE id=?", (order_id,)).fetchone()
    if not order:
        raise TraceError("Production introuvable", 404)
    sheet = get_sheet(conn, order_id)
    if sheet and sheet["status"] == "Validée" and sheet["snapshot_json"]:
        view = json.loads(sheet["snapshot_json"])
        view["validated_at"], view["validated_by"] = sheet["validated_at"], sheet["validated_by"]
        issues = []
        if order["status"] == "Annulé":
            issues.append(_issue("cancelled", "Production annulée : la fiche de traçabilité n'est plus valide."))
        return order, sheet, view, issues, True
    view, issues = build_live(conn, order, sheet)
    return order, sheet, view, issues, False


# ───────────── Rendu A4 (modèle officiel : 2 pages) ─────────────
def esc(v):
    return html.escape("" if v is None else str(v))


def mp_row_html(m, draft):
    if m.get("ref") is not None:                      # fiches Phase 10 : référence de la matière première
        lot = esc(m["ref"] or "-")
    elif m["no_lot"]:
        lot = esc(m["note"] or "-")
    elif m["lots"]:
        if len(m["lots"]) == 1:
            lot = esc(m["lots"][0]["lot_number"])
        else:
            lot = "<br>".join(f"{esc(l['lot_number'])} <span class='lq'>({esc(qty_unit(l['quantity'], m['unit']))})</span>" for l in m["lots"])
    else:
        lot = "<span class='missing'>⚠ Lot non renseigné</span>" if draft else "-"
    return (f"<tr><td>{esc(m['name'])}</td><td>{lot}</td><td>{esc(qty_unit(m['quantity'], m['unit']))}</td></tr>")


def special_table_html(special):
    """Composants spéciaux (Vinaigre / Eau) : nom, quantité, unité, degré (vinaigre). Absent si aucun n'est utilisé."""
    if not special:
        return ""
    rows = "".join(
        f"<tr><td>{esc(c['name'])}</td><td>{esc(fmt_qty(c['quantity']))}</td><td>{esc(c['unit'])}</td>"
        f"<td>{esc(c['degree']) if c['code'] == 'vinaigre' and c.get('degree') else '—'}</td></tr>" for c in special)
    return ("<h3 class=\"mp\">Composants spéciaux (disponibilité illimitée — hors stock) :</h3>"
            "<table class=\"mp\"><thead><tr><th style=\"width:36%\">Composant</th><th style=\"width:24%\">Quantité</th>"
            "<th style=\"width:20%\">Unité</th><th>Degré</th></tr></thead><tbody>" + rows + "</tbody></table>")


CSS = """
@page { size: A4 portrait; margin: 0; }
* { box-sizing: border-box; }
html, body { margin: 0; padding: 0; }
body { font-family: Calibri, Carlito, 'Segoe UI', Arial, sans-serif; color: #1f1f1f; background: #8a8f98; -webkit-print-color-adjust: exact; print-color-adjust: exact; }
.toolbar { position: sticky; top: 0; z-index: 10; background: #1a472a; color: #fff; padding: 8px 16px; display: flex; gap: 10px; align-items: center; font: 14px Arial, sans-serif; }
.toolbar button { padding: 7px 14px; border: 0; border-radius: 5px; cursor: pointer; font-weight: 700; }
.toolbar .sp { flex: 1; }
.banner { background: #fff3cd; color: #664d03; padding: 8px 16px; font: 13px Arial, sans-serif; border-bottom: 1px solid #e0c36a; }
.banner ul { margin: 4px 0 0 18px; padding: 0; }
.page { width: 210mm; height: 297mm; margin: 12px auto; background: #fff; padding: 22mm 20mm 24mm 22mm; position: relative; overflow: hidden;
        box-shadow: 0 2px 10px rgba(0,0,0,.45); break-after: page; page-break-after: always; }
.page:last-of-type { break-after: auto; page-break-after: auto; }
h1.title { text-align: center; font-size: 23pt; font-weight: 700; margin: 0 0 15mm; color: #404040; letter-spacing: .2px; }
h1.title .hl { background: #fbb877; padding: 0 1px; }
h2.sec { font-size: 17pt; font-weight: 700; text-decoration: underline; margin: 0 0 6mm; color: #404040; }
ul.desc { margin: 0 0 9mm; padding: 0 0 0 11mm; font-size: 12.5pt; line-height: 1; }
ul.desc li { margin: 0 0 4.2mm; padding-left: 2mm; }
h3.mp { font-size: 14.5pt; margin: 0 0 4mm; color: #404040; }
h3.mp::before { content: "\\2756"; margin-right: 6px; color: #404040; }
table { width: 100%; border-collapse: collapse; }
table.mp th, table.mp td { border: 1px solid #000; padding: 1.6mm 2.5mm; text-align: center; vertical-align: middle; font-size: 11.5pt; }
table.mp th { font-weight: 700; font-size: 12.5pt; padding: 2.6mm; }
table.mp td:first-child { text-align: center; }
table.mp tr { break-inside: avoid; page-break-inside: avoid; }
table.mp thead { display: table-header-group; }
.lq { font-size: 9.5pt; color: #444; }
.missing { color: #b00020; font-weight: 700; }
.compact table.mp td, .compact table.mp th { padding: 1mm 2mm; font-size: 10.5pt; }
.compact ul.desc li { margin-bottom: 3mm; }
.tiny table.mp td, .tiny table.mp th { padding: .6mm 1.5mm; font-size: 9.5pt; }
.tiny ul.desc li { margin-bottom: 2mm; }
table.steps { font-family: Cambria, Caladea, 'Times New Roman', serif; margin-top: 2mm; }
table.steps th, table.steps td { border: 1px solid #000; padding: 3mm 3.5mm; font-size: 13pt; text-align: center; vertical-align: middle; height: 15mm; }
table.steps th { font-weight: 700; font-size: 14pt; height: 14mm; }
table.steps tr { break-inside: avoid; page-break-inside: avoid; }
.foot { position: absolute; left: 22mm; right: 20mm; bottom: 10mm; font-size: 8pt; color: #666; display: flex; justify-content: space-between; border-top: .5pt solid #bbb; padding-top: 1.5mm; }
.wm { position: absolute; top: 120mm; left: 0; right: 0; text-align: center; font: 700 56pt Arial, sans-serif; color: rgba(200,0,0,.10); transform: rotate(-28deg); pointer-events: none; }
@media print {
  body { background: #fff; }
  .toolbar, .banner { display: none !important; }
  .page { margin: 0; box-shadow: none; }
}
"""


def render_sheet(view, mode, issues=None, validated=False, invalid=False):
    p, fam = view["production"], view.get("family") or {}
    draft = not validated
    n = len(view["mps"]) + len(view.get("special") or [])
    cls = "tiny" if n > 19 else ("compact" if n > 13 else "")
    title_word = esc((fam.get("code") or "").upper()) if fam else "<span class='missing'>(famille ?)</span>"
    brand = esc(view["brand"]) or ("<span class='missing'>⚠ à renseigner</span>" if draft else "")
    expiry = esc(view["expiry"]) or ("<span class='missing'>⚠ à renseigner</span>" if draft else "")
    new_mode = bool(view.get("ref_mode"))
    ident = (f"Production {esc(p['number'])} · Réf. {esc(view.get('reference') or view['product']['code'])} — {esc(view['product']['name'])}" if new_mode else
             f"Production {esc(p['number'])} · Lot {esc(p['lot_number'] or '—')} · Réf. {esc(view['product']['code'])} — {esc(view['product']['name'])}")
    desig = esc(view["designation"]) if "designation" in view else esc(fam.get("designation"))
    desig = desig or "<span class='missing'>⚠ recette ?</span>"
    id_line = (f"Référence : {esc(view.get('reference') or view['product']['code'])}." if new_mode else f"Numéro de Lot : {esc(p['lot_number'])}.")
    foot2 = (f"Fiche validée le {esc(fr_date(view.get('validated_at')))} par {esc(view.get('validated_by'))}" if validated
             else "APERÇU — fiche non validée")
    rows = "".join(mp_row_html(m, draft) for m in view["mps"])
    special_html = special_table_html(view.get("special") or [])
    steps = "".join(f"<tr><td>{esc(s['label'])}</td><td>{esc(s['duration'])}</td><td>{esc(s['responsible'])}</td></tr>" for s in view["steps"])
    wm = "<div class='wm'>NON VALIDÉE</div>" if draft else ("<div class='wm'>PRODUCTION ANNULÉE</div>" if invalid else "")
    banner = ""
    if issues and mode == "preview":
        banner = "<div class='banner'><b>Fiche incomplète — impression impossible tant que ces points ne sont pas réglés :</b><ul>" + \
                 "".join(f"<li>{esc(i['message'])}</li>" for i in issues) + "</ul></div>"
    auto = "<script>window.addEventListener('load',function(){setTimeout(function(){window.print()},350)})</script>" if mode == "print" else ""
    toolbar = ("<div class='toolbar'><b>Fiche de traçabilité</b><span class='sp'></span>"
               "<button onclick='window.print()'>🖨 Imprimer</button>"
               "<button onclick='window.print()' title='Dans la fenêtre d’impression : Destination → Enregistrer au format PDF'>⬇ Exporter PDF</button>"
               "<button onclick='window.close()'>Fermer</button></div>")
    return f"""<!DOCTYPE html><html lang="fr"><head><meta charset="utf-8">
<title>Fiche de traçabilité {esc(p['number'])} — {esc(view.get('reference') or p['lot_number'])}</title><style>{CSS}</style></head><body>
{toolbar}{banner}
<section class="page {cls}">{wm}
  <h1 class="title">FICHE DE <span class="hl">TRAÇABILITE</span> {title_word}</h1>
  <h2 class="sec">Description générale :</h2>
  <ul class="desc">
    <li>Désignation du produit : {desig} .</li>
    <li>Marque commerciale : {brand}.</li>
    <li>Date de fabrication : {esc(p['date_ddmmyy'])}.</li>
    <li>Date de péremption : {expiry}.</li>
    <li>{id_line}</li>
    <li>Fabriqué et conditionné par : {esc(view['company'])}.</li>
  </ul>
  <h3 class="mp">Liste des Matières Premières employées pour la fabrication :</h3>
  <table class="mp"><thead><tr><th style="width:36%">Matière première</th><th style="width:34%">N° Lot</th><th>Quantité utilisée (kg)</th></tr></thead>
  <tbody>{rows}</tbody></table>
  {special_html}
  <div class="foot"><span>{ident}</span><span>Page 1/2</span></div>
</section>
<section class="page">{wm}
  <table class="steps"><thead><tr><th style="width:38%">Etape de fabrication</th><th style="width:24%">Durée d’opération</th><th>Responsable</th></tr></thead>
  <tbody>{steps}</tbody></table>
  <div class="foot"><span>{foot2}</span><span>Page 2/2</span></div>
</section>{auto}</body></html>"""


# ───────────── API ─────────────
def register_traceability(app, deps):
    read = deps["module_required"](MODULE)
    write = deps["module_full_access_required"](MODULE)
    get_db = deps["get_db_connection"]

    def api(fn):
        @wraps(fn)
        def wrapper(*a, **k):
            conn = get_db()
            try:
                res = fn(conn, *a, **k)
                conn.commit()
                return res
            except TraceError as e:
                conn.rollback()
                out = {"success": False, "error": str(e)}
                if e.issues is not None:
                    out["issues"] = e.issues
                return jsonify(out), e.status
            except Exception as e:  # triggers de verrouillage, contraintes…
                conn.rollback()
                if "validée" in str(e):
                    return jsonify({"success": False, "error": "Fiche validée : modification interdite"}), 409
                raise
            finally:
                conn.close()
        return wrapper

    def route(path, methods, perm):
        def deco(fn):
            return app.route(path, methods=methods, endpoint="trace_" + fn.__name__)(perm(api(fn)))
        return deco

    def body():
        return request.get_json(silent=True) or {}

    def sheet_payload(conn, order_id):
        order, sheet, view, issues, validated = resolve(conn, order_id)
        status = order["status"]
        can_edit = (not validated) and status == "Terminé"
        return {"success": True, "available": status == "Terminé" or validated, "validated": validated,
                "sheet": view, "issues": issues, "can_edit": can_edit,
                "can_print": validated and not issues, "production_status": status,
                "sheet_id": sheet["id"] if sheet else None, "brands": BRANDS}

    # ── Familles de fiche (« KETCHUP », « MAYONNAISE »…) ──
    @route("/api/traceability/families", ["GET"], read)
    def trace_families(conn):
        rows = conn.execute("""SELECT f.*, (SELECT COUNT(*) FROM products p WHERE p.trace_family_id=f.id) AS products
                               FROM trace_families f ORDER BY f.code""").fetchall()
        return jsonify({"success": True, "families": [dict(r) for r in rows]})

    @route("/api/traceability/families", ["POST"], write)
    def trace_family_create(conn):
        d = body()
        code, des = (d.get("code") or "").strip().upper(), (d.get("designation") or "").strip()
        if not code or not des:
            raise TraceError("Le titre (ex. KETCHUP) et la désignation (ex. Sauce Ketchup) sont obligatoires")
        if conn.execute("SELECT 1 FROM trace_families WHERE code=?", (code,)).fetchone():
            raise TraceError("Cette famille existe déjà", 409)
        cur = conn.execute("INSERT INTO trace_families (code, designation, created_by) VALUES (?,?,?)", (code, des, session.get("username")))
        deps["log_audit"](conn, session.get("username"), "CREATE_TRACE_FAMILY", "trace_family", cur.lastrowid, f"{code} — {des}")
        return jsonify({"success": True, "id": cur.lastrowid})

    @route("/api/traceability/families/<int:fid>", ["PUT"], write)
    def trace_family_update(conn, fid):
        d = body()
        code, des = (d.get("code") or "").strip().upper(), (d.get("designation") or "").strip()
        if not code or not des:
            raise TraceError("Le titre et la désignation sont obligatoires")
        if not conn.execute("SELECT 1 FROM trace_families WHERE id=?", (fid,)).fetchone():
            raise TraceError("Famille introuvable", 404)
        if conn.execute("SELECT 1 FROM trace_families WHERE code=? AND id<>?", (code, fid)).fetchone():
            raise TraceError("Ce titre existe déjà", 409)
        conn.execute("UPDATE trace_families SET code=?, designation=? WHERE id=?", (code, des, fid))   # n'affecte pas les fiches validées (snapshot)
        deps["log_audit"](conn, session.get("username"), "UPDATE_TRACE_FAMILY", "trace_family", fid, f"{code} — {des}")
        return jsonify({"success": True})

    @route("/api/traceability/products/<int:pid>/family", ["PUT"], write)
    def trace_product_family(conn, pid):
        fid = body().get("family_id")
        p = conn.execute("SELECT id, name, type FROM products WHERE id=?", (pid,)).fetchone()
        if not p or p["type"] != "finished":
            raise TraceError("Produit fini introuvable", 404)
        if fid is not None and not conn.execute("SELECT 1 FROM trace_families WHERE id=?", (fid,)).fetchone():
            raise TraceError("Famille introuvable", 404)
        conn.execute("UPDATE products SET trace_family_id=? WHERE id=?", (fid, pid))
        deps["log_audit"](conn, session.get("username"), "SET_PRODUCT_TRACE_FAMILY", "product", pid, f"{p['name']} → famille {fid}")
        return jsonify({"success": True})

    @route("/api/traceability/lot_suggestions", ["GET"], read)
    def trace_lot_suggestions(conn):
        """Suggestions de saisie uniquement (lots déjà saisis pour cette matière) — jamais appliquées automatiquement."""
        pid = request.args.get("product_id", type=int)
        rows = conn.execute("SELECT lot_number, MAX(id) m FROM production_mp_lots WHERE product_id=? AND lot_number IS NOT NULL AND no_lot=0 "
                            "GROUP BY lot_number ORDER BY m DESC LIMIT 15", (pid,)).fetchall()
        return jsonify({"success": True, "lots": [r["lot_number"] for r in rows]})

    # ── Fiche d'une production ──
    @route("/api/production_orders/<int:oid>/trace_sheet", ["GET"], read)
    def trace_sheet_get(conn, oid):
        return jsonify(sheet_payload(conn, oid))

    @route("/api/production_orders/<int:oid>/trace_sheet", ["PUT"], write)
    def trace_sheet_save(conn, oid):
        order, sheet, view, issues, validated = resolve(conn, oid)
        if validated:
            raise TraceError("Fiche validée : modification interdite (historique figé)", 409)
        if order["status"] != "Terminé":
            raise TraceError("La fiche n'est modifiable que pour une production terminée", 409)
        d = body()
        user = session.get("username")
        brand = str(d.get("brand") or "").strip()[:120]
        previous_brand = ((sheet["brand"] if sheet else "") or "").strip()
        if brand and brand not in BRANDS and brand != previous_brand:   # ancienne marque conservée telle quelle, aucune saisie libre nouvelle
            raise TraceError("Marque commerciale invalide : choisissez dans la liste (" + ", ".join(BRANDS) + ")")
        expiry = str(d.get("expiry") or "").strip()[:60]
        steps = _clean_steps(d.get("steps")) if "steps" in d else None
        if sheet is None:
            conn.execute("INSERT INTO traceability_sheets (production_order_id, created_by) VALUES (?,?)", (oid, user))
        conn.execute("UPDATE traceability_sheets SET brand=?, expiry=?, steps_json=COALESCE(?, steps_json), updated_at=CURRENT_TIMESTAMP, updated_by=? "
                     "WHERE production_order_id=?", (brand, expiry, json.dumps(steps, ensure_ascii=False) if steps is not None else None, user, oid))
        if "mp_lots" in d:
            valid = {r["product_id"] for r in conn.execute(
                "SELECT DISTINCT product_id FROM production_lot_consumptions WHERE production_order_id=? AND LOWER(COALESCE(category,''))!=?",
                (oid, PACKAGING_CATEGORY))}
            for item in d.get("mp_lots") or []:
                pid = item.get("product_id")
                if pid not in valid:
                    raise TraceError("Matière première non consommée par cette production : lot refusé")
                conn.execute("DELETE FROM production_mp_lots WHERE production_order_id=? AND product_id=?", (oid, pid))
                if item.get("no_lot"):
                    conn.execute("INSERT INTO production_mp_lots (production_order_id, product_id, no_lot, note, created_by) VALUES (?,?,1,?,?)",
                                 (oid, pid, str(item.get("note") or "").strip()[:200], user))
                    continue
                seen = set()
                for l in item.get("lots") or []:
                    ln = str(l.get("lot_number") or "").strip()[:80]
                    if not ln:
                        continue
                    if ln.lower() in seen:
                        raise TraceError(f"N° lot « {ln} » saisi deux fois pour la même matière")
                    seen.add(ln.lower())
                    q = l.get("quantity")
                    if q in ("", None):
                        q = None
                    else:
                        try:
                            q = float(q)
                        except (TypeError, ValueError):
                            raise TraceError("Quantité de lot invalide")
                        if q <= 0:
                            raise TraceError("La quantité d'un lot doit être supérieure à zéro")
                    conn.execute("INSERT INTO production_mp_lots (production_order_id, product_id, lot_number, quantity, created_by) VALUES (?,?,?,?,?)",
                                 (oid, pid, ln, q, user))
        deps["log_audit"](conn, user, "SAVE_TRACE_SHEET", "production_order", oid, f"{order['number']} — champs manuels / lots MP enregistrés")
        return jsonify(sheet_payload(conn, oid))

    @route("/api/production_orders/<int:oid>/trace_sheet/validate", ["POST"], write)
    def trace_sheet_validate(conn, oid):
        order, sheet, view, issues, validated = resolve(conn, oid)
        if validated:
            raise TraceError("Fiche déjà validée", 409)
        if issues:
            raise TraceError("Fiche incomplète : validation impossible", 409, issues)
        user = session.get("username")
        if sheet is None:
            conn.execute("INSERT INTO traceability_sheets (production_order_id, created_by) VALUES (?,?)", (oid, user))
        conn.execute("UPDATE traceability_sheets SET status='Validée', snapshot_json=?, validated_at=CURRENT_TIMESTAMP, validated_by=?, "
                     "updated_at=CURRENT_TIMESTAMP, updated_by=? WHERE production_order_id=?",
                     (json.dumps(view, ensure_ascii=False), user, user, oid))
        deps["log_audit"](conn, user, "VALIDATE_TRACE_SHEET", "production_order", oid, f"{order['number']} — lot {order['lot_number']} : fiche validée et figée")
        deps["notify"](conn, "trace_sheet_validated", "Fiche de traçabilité validée",
                       f"{order['number']} — {order['product_name']}\nLot : {order['lot_number']}", MODULE,
                       env="VCF", entity_type="production_order", entity_id=oid, section="production_orders",
                       dedup_key=f"evt:trace:{oid}")
        return jsonify(sheet_payload(conn, oid))

    @app.route("/production/<int:oid>/fiche_tracabilite", methods=["GET"], endpoint="trace_sheet_print")
    def trace_sheet_print(oid):
        if "user_id" not in session:
            return Response("Non authentifié", 401)
        if not deps["has_module_access"](MODULE):
            return Response("Accès à ce module non autorisé", 403)
        mode = "print" if request.args.get("mode") == "print" else "preview"
        conn = get_db()
        try:
            try:
                order, sheet, view, issues, validated = resolve(conn, oid)
            except TraceError as e:
                return Response(str(e), e.status)
            invalid = any(i["code"] == "cancelled" for i in issues)
            if mode == "print":
                if invalid:
                    return Response("Production annulée : la fiche de traçabilité n'est pas valide, impression refusée.", 409)
                if not validated:
                    return Response("La fiche doit être validée avant impression officielle (utilisez « Valider et imprimer »).", 409)
            elif order["status"] == "Brouillon" or (order["status"] == "En cours" and not validated):
                return Response("Production non terminée : fiche indisponible.", 409)
            return Response(render_sheet(view, mode, issues, validated, invalid), mimetype="text/html")
        finally:
            conn.close()

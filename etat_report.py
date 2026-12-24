# -*- coding: utf-8 -*-
"""Rapport ETAT mensuel (« ETAT DE FACTURE VCF ») généré à partir de la base VCF.

Principes :
- LECTURE SEULE sur les factures, lignes, clients, produits, règlements, retours : la génération n'écrit rien.
  Seule écriture du module : la table additive `etat_product_map` (corrections de classification validées
  par l'utilisateur), créée de façon idempotente. Aucune table existante n'est modifiée.
- Le fichier Excel « FACT SEPTEMBRE 2026.xlsx » ne sert que de modèle de présentation (familles, formats,
  ordre des colonnes). Aucune de ses valeurs n'est lue ni utilisée.
- La famille « Mix » est exclue du rapport (aucune colonne, aucun total). Un produit qui s'y rattache est
  listé dans « Produits à vérifier », jamais affecté à une autre famille.
- Rien n'est deviné : un produit dont la famille ou le conditionnement est incertain/ambigu va dans
  « Produits à vérifier » et n'entre dans AUCUNE colonne ni aucun total de quantités.
- Période : intervalle [1er jour du mois, 1er jour du mois suivant[ appliqué en SQL sur invoices.date.
"""
import re
import unicodedata
from datetime import date
from decimal import Decimal, ROUND_HALF_UP

from flask import jsonify, request, session

MODULE = "invoices"  # mêmes droits que la lecture des factures (/api/invoices) ; le rôle worker est toujours exclu

MONTHS_FR = ["JANVIER", "FEVRIER", "MARS", "AVRIL", "MAI", "JUIN", "JUILLET", "AOUT", "SEPTEMBRE", "OCTOBRE",
             "NOVEMBRE", "DECEMBRE"]

VINEGAR_FORMATS = ["20 CL", "50 CL", "20 CL PET", "50 CL PET", "5 L", "VRAC / L"]
SAUCE_FORMATS = ["250 G", "500 G", "1 KG", "2 KG", "5 KG"]

# (clé, intitulé du modèle Excel, formats) — ordre = ordre du modèle ; « MIX » volontairement absent.
FAMILIES = [
    ("vinaigre", "VINAIGRE", VINEGAR_FORMATS),
    ("ketchup", "KETCHUP", SAUCE_FORMATS),
    ("mayonnaise", "MAYONNAISE", SAUCE_FORMATS),
    ("algerienne", "ALGERIENNE", SAUCE_FORMATS),
    ("biggy_burger", "BIGGY BURGER", SAUCE_FORMATS),
    ("biggy_tasty", "BIGGY TOESTY", SAUCE_FORMATS),   # intitulé tel que dans le modèle (les produits VCF disent « Tasty »)
    ("barbecue", "BARBECUE", SAUCE_FORMATS),
    ("andalous", "ANDALOUS", SAUCE_FORMATS),
]
FAMILY_LABEL = {k: lbl for k, lbl, _ in FAMILIES}
FAMILY_FORMATS = {k: fm for k, _, fm in FAMILIES}

_FAMILY_PATTERNS = [
    ("vinaigre", re.compile(r"vinaigre|vinegar")),
    ("ketchup", re.compile(r"ketchup|kitchup|ketchop|catchup")),
    ("mayonnaise", re.compile(r"mayonn?aise|\bmayo\b")),
    ("algerienne", re.compile(r"algerienne|algerian")),
    ("biggy_burger", re.compile(r"big+[yi]\s*burger")),
    ("biggy_tasty", re.compile(r"big+[yi]\s*(tasty|toasty|toesty|testy)")),
    ("barbecue", re.compile(r"barbecue|barbeque|\bbbq\b")),
    ("andalous", re.compile(r"andalous|andalusi")),
]
_MIX_RE = re.compile(r"\bmix\b")

QTY_EPS = Decimal("0.0005")


# ───────────────────────── normalisation / parsing ─────────────────────────
def _norm(s):
    s = unicodedata.normalize("NFKD", str(s or ""))
    s = "".join(ch for ch in s if not unicodedata.combining(ch))
    return re.sub(r"\s+", " ", s.lower()).strip()


def match_families(text):
    """(liste des familles retenues trouvées, présence du mot « mix »)."""
    t = _norm(text)
    return [k for k, rx in _FAMILY_PATTERNS if rx.search(t)], bool(_MIX_RE.search(t))


def parse_format(raw):
    """Libellé de conditionnement → format canonique du modèle, ou None si illisible/non prévu. Aucune conversion
    d'unité n'est faite en dehors de l'égalité exacte (1000 g = 1 KG, etc.)."""
    t = _norm(raw).replace(" ", "").replace(",", ".")
    if not t:
        return None
    if t in ("vrac", "vrac/l", "vracl", "vrac/litre", "vraclitre", "vrac/litres"):
        return "VRAC / L"
    m = re.fullmatch(r"(\d+(?:\.\d+)?)cl(pet)?", t)
    if m:
        n = float(m.group(1))
        return f"{int(n)} CL" + (" PET" if m.group(2) else "") if n in (20.0, 50.0) else None
    m = re.fullmatch(r"(\d+(?:\.\d+)?)(l|litre|litres)", t)
    if m:
        return "5 L" if float(m.group(1)) == 5.0 else None
    m = re.fullmatch(r"(\d+(?:\.\d+)?)(g|gr|grs|gramme|grammes)", t)
    if m:
        n = float(m.group(1))
        return {250.0: "250 G", 500.0: "500 G", 1000.0: "1 KG", 2000.0: "2 KG", 5000.0: "5 KG"}.get(n)
    m = re.fullmatch(r"(\d+(?:\.\d+)?)(kg|kgs|kilo|kilos)", t)
    if m:
        n = float(m.group(1))
        return f"{int(n)} KG" if n in (1.0, 2.0, 5.0) else None
    return None


_NAME_FMT_RE = re.compile(r"(\d+(?:[.,]\d+)?)\s*(cl|kg|gr|g|l)\b(\s*pet\b)?")


def format_from_name(name):
    """Solution de secours : un format unique et non ambigu dans le nom du produit, sinon None."""
    t = _norm(name)
    found = set()
    if re.search(r"\bvrac\b", t):
        found.add("VRAC / L")
    for m in _NAME_FMT_RE.finditer(t):
        f = parse_format(m.group(1) + m.group(2) + ("pet" if m.group(3) else ""))
        if f:
            found.add(f)
    return found.pop() if len(found) == 1 else None


# ───────────────────────── classification ─────────────────────────
def classify(prod_type, name, category, line_pack, prod_pack, mapping):
    """Retourne {family, format, reason, proposed_family, proposed_format}. family/format valent None si le
    produit doit être vérifié (reason expliquant pourquoi). Ordre : mapping validé (id produit) → famille
    enregistrée (catégorie) → mots-clés du nom ; conditionnement : mapping → ligne → produit → nom (secours)."""
    out = {"family": None, "format": None, "reason": None, "proposed_family": None, "proposed_format": None}
    if prod_type != "finished":
        out["reason"] = "produit introuvable ou non fini (type « %s »)" % (prod_type or "?")
        return out

    # 1) famille
    fam = None
    if mapping and mapping.get("family"):
        fam = mapping["family"]
        if fam not in FAMILY_FORMATS:
            out["reason"] = "correspondance enregistrée vers une famille inconnue (« %s »)" % fam
            return out
    else:
        cat_fams, _ = match_families(category) if category else ([], False)
        name_fams, has_mix = match_families(name)
        if has_mix:
            cands = sorted(set(name_fams))
            out["proposed_family"] = cands[0] if len(cands) == 1 else None
            out["reason"] = "produit lié à la famille Mix (exclue du rapport)"
            return out
        if len(cat_fams) == 1 and (not name_fams or name_fams == cat_fams):
            fam = cat_fams[0]
        elif len(name_fams) == 1 and not cat_fams:
            fam = name_fams[0]
        elif len(name_fams) == 1 and cat_fams and name_fams != cat_fams:
            out["reason"] = "catégorie (%s) et nom (%s) pointent vers des familles différentes" % (
                FAMILY_LABEL[cat_fams[0]], FAMILY_LABEL[name_fams[0]])
            return out
        elif len(set(name_fams) | set(cat_fams)) > 1:
            out["reason"] = "plusieurs familles plausibles : " + ", ".join(
                FAMILY_LABEL[k] for k in sorted(set(name_fams) | set(cat_fams)))
            return out
        else:
            out["reason"] = "aucune famille du modèle ETAT reconnue"
            return out
    out["proposed_family"] = fam

    # 2) conditionnement
    fmt = None
    if mapping and mapping.get("packaging"):
        fmt = parse_format(mapping["packaging"]) or (mapping["packaging"] if mapping["packaging"] in FAMILY_FORMATS[fam] else None)
    if fmt is None:
        f_line, f_prod = parse_format(line_pack), parse_format(prod_pack)
        if f_line and f_prod and f_line != f_prod:
            out["reason"] = "conditionnement de la ligne (%s) ≠ conditionnement du produit (%s)" % (line_pack, prod_pack)
            return out
        fmt = f_line or f_prod
        if fmt is None and not (_norm(line_pack) or _norm(prod_pack)):
            fmt = format_from_name(name)
        elif fmt is None:
            out["reason"] = "conditionnement illisible ou non prévu au modèle (« %s »)" % (line_pack or prod_pack)
            return out
        if fmt is None:
            out["reason"] = "conditionnement non déterminé"
            return out
    out["proposed_format"] = fmt
    if fmt not in FAMILY_FORMATS[fam]:
        out["reason"] = "format %s non prévu pour la famille %s" % (fmt, FAMILY_LABEL[fam])
        return out
    out["family"], out["format"] = fam, fmt
    return out


# ───────────────────────── utilitaires ─────────────────────────
def period_bounds(year, month):
    year, month = int(year), int(month)
    if not (1 <= month <= 12) or not (2000 <= year <= 2100):
        raise ValueError("Mois/année invalide")
    start = date(year, month, 1)
    end = date(year + 1, 1, 1) if month == 12 else date(year, month + 1, 1)
    return start.isoformat(), end.isoformat()


def _dec(v):
    return Decimal(str(v if v is not None else 0))


def _money(d):
    return float(d.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP))


def _qty(d):
    d = d.quantize(Decimal("0.001"), rounding=ROUND_HALF_UP)
    return int(d) if d == d.to_integral_value() else float(d)


def _fr_date(iso):
    s = str(iso or "")[:10]
    return "%s/%s/%s" % (s[8:10], s[5:7], s[0:4]) if re.fullmatch(r"\d{4}-\d{2}-\d{2}", s) else (s or "")


def _table_exists(conn, name):
    return conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)).fetchone() is not None


def ensure_schema(conn):
    """Additif et idempotent : seule table créée = les corrections de classification validées."""
    conn.execute("""CREATE TABLE IF NOT EXISTS etat_product_map (
        product_id INTEGER PRIMARY KEY REFERENCES products(id),
        family TEXT NOT NULL,
        packaging TEXT,
        created_by TEXT,
        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP)""")


def _load_mappings(conn):
    if not _table_exists(conn, "etat_product_map"):
        return {}
    return {r["product_id"]: {"family": r["family"], "packaging": r["packaging"]}
            for r in conn.execute("SELECT product_id, family, packaging FROM etat_product_map")}


def _col_key(fam, fmt):
    return "%s|%s" % (fam, fmt)


ALL_COLUMNS = [(fam, fmt) for fam, _, fmts in FAMILIES for fmt in fmts]


# ───────────────────────── génération ─────────────────────────
def generate_report(conn, year, month, include_draft=False, settlement_status=None):
    """Calcule le rapport (dict JSON-sérialisable). N'exécute que des SELECT."""
    start, end = period_bounds(year, month)
    maps = _load_mappings(conn)

    invs = conn.execute("""
        SELECT i.id, i.number, i.date, i.client_id, i.client_name, i.payment_mode, i.payment_mode_other, i.ttc,
               i.status, i.delivery_note_id, c.address AS c_address, c.city AS c_city
        FROM invoices i LEFT JOIN clients c ON c.id = i.client_id
        WHERE i.date >= ? AND i.date < ?
        ORDER BY i.date, i.id""", (start, end)).fetchall()

    retained_status = {"Validé"} | ({"Brouillon"} if include_draft else set())
    retained = [r for r in invs if r["status"] in retained_status]
    excluded = [{"number": r["number"], "status": r["status"], "ttc": _money(_dec(r["ttc"]))}
                for r in invs if r["status"] not in retained_status]

    items_by_inv = {}
    for it in conn.execute("""
        SELECT ii.id, ii.invoice_id, ii.product_id, ii.product_code, ii.product_name, ii.packaging, ii.quantity,
               p.name AS p_name, p.type AS p_type, p.category AS p_category, p.packaging AS p_packaging
        FROM invoice_items ii LEFT JOIN products p ON p.id = ii.product_id
        WHERE ii.invoice_id IN (SELECT id FROM invoices WHERE date >= ? AND date < ?)
        ORDER BY ii.invoice_id, ii.id""", (start, end)):
        items_by_inv.setdefault(it["invoice_id"], []).append(it)

    bl = {r["id"]: r for r in conn.execute("""
        SELECT dn.id, dn.total, dn.sale_type, dn.due_date,
               COALESCE(SUM(st.amount), 0) AS paid, MAX(st.date) AS last_date
        FROM delivery_notes dn LEFT JOIN settlements st ON st.delivery_note_id = dn.id
        WHERE dn.id IN (SELECT delivery_note_id FROM invoices WHERE date >= ? AND date < ? AND delivery_note_id IS NOT NULL)
        GROUP BY dn.id""", (start, end))}

    col_totals = {_col_key(f, m): Decimal(0) for f, m in ALL_COLUMNS}
    rows, to_verify = [], []
    total_ttc, total_paid = Decimal(0), Decimal(0)

    for inv in retained:
        qty = {}
        flags = []
        its = items_by_inv.get(inv["id"], [])
        if not its:
            flags.append("facture sans ligne")
        n_unclassified = 0
        for it in its:
            cl = classify(it["p_type"], it["p_name"] or it["product_name"], it["p_category"],
                          it["packaging"], it["p_packaging"], maps.get(it["product_id"]))
            if cl["family"] is None:
                n_unclassified += 1
                to_verify.append({
                    "invoice_id": inv["id"], "invoice_number": inv["number"], "product_id": it["product_id"],
                    "product_code": it["product_code"], "product_name": it["product_name"],
                    "packaging": it["packaging"] or it["p_packaging"] or "", "quantity": _qty(_dec(it["quantity"])),
                    "proposed_family": cl["proposed_family"], "proposed_format": cl["proposed_format"],
                    "proposed_family_label": FAMILY_LABEL.get(cl["proposed_family"], ""), "reason": cl["reason"]})
                continue
            k = _col_key(cl["family"], cl["format"])
            qty[k] = qty.get(k, Decimal(0)) + _dec(it["quantity"])
        for k, v in qty.items():
            col_totals[k] += v
        if n_unclassified:
            flags.append("%d ligne(s) à vérifier (exclues des quantités)" % n_unclassified)
        if inv["status"] == "Brouillon":
            flags.append("facture en brouillon")

        # règlement : mêmes règles que « État des règlements » (comparaison au total du BL), sans rien déduire d'autre
        pay_status, paid, pay_date = "Non enregistré", None, None
        b = bl.get(inv["delivery_note_id"]) if inv["delivery_note_id"] else None
        if b is not None:
            paid = _dec(b["paid"])
            st, _rest = settlement_status(b["total"], float(b["paid"]), b["sale_type"], b["due_date"]) \
                if settlement_status else ("Impayé", 0)
            pay_status = st
            if st == "Payé":
                pay_date = b["last_date"]          # règlement intégral : date du dernier paiement enregistré
            total_paid += paid
        else:
            flags.append("aucun BL lié : règlement non traçable")

        mode = (inv["payment_mode"] or "").strip()
        if mode.lower() == "autre" and (inv["payment_mode_other"] or "").strip():
            mode = "Autre : " + inv["payment_mode_other"].strip()
        ttc = _dec(inv["ttc"])
        total_ttc += ttc
        rows.append({
            "id": inv["id"], "number": inv["number"], "date": inv["date"][:10], "client": inv["client_name"],
            "address": (inv["c_city"] or "").strip() or (inv["c_address"] or "").strip(),
            "ttc": _money(ttc), "mode": mode, "status": inv["status"],
            "payment_status": pay_status, "paid": None if paid is None else _money(paid), "payment_date": pay_date,
            "qty": {k: _qty(v) for k, v in qty.items()}, "flags": flags})

    # retours validés de la période — information seulement (aucun lien facture, aucun prix : non déductibles)
    ret_cols, ret_verify, ret_notes = {}, 0, set()
    if _table_exists(conn, "return_notes"):
        for r in conn.execute("""
            SELECT rn.id AS rn_id, ri.product_id, ri.product_name, ri.packaging, ri.quantity,
                   p.name AS p_name, p.type AS p_type, p.category AS p_category, p.packaging AS p_packaging
            FROM return_notes rn JOIN return_items ri ON ri.return_note_id = rn.id
            LEFT JOIN products p ON p.id = ri.product_id
            WHERE rn.status = 'Validé' AND rn.date >= ? AND rn.date < ?""", (start, end)):
            ret_notes.add(r["rn_id"])
            cl = classify(r["p_type"], r["p_name"] or r["product_name"], r["p_category"], r["packaging"],
                          r["p_packaging"], maps.get(r["product_id"]))
            if cl["family"] is None:
                ret_verify += 1
            else:
                k = _col_key(cl["family"], cl["format"])
                ret_cols[k] = ret_cols.get(k, Decimal(0)) + _dec(r["quantity"])

    family_totals = {}
    for (f, m) in ALL_COLUMNS:
        family_totals[f] = family_totals.get(f, Decimal(0)) + col_totals[_col_key(f, m)]

    notes = []
    if any(r["payment_status"] != "Non enregistré" for r in rows):
        notes.append("Le statut de règlement suit la règle existante de « État des règlements » : comparaison des "
                     "paiements enregistrés au total du bon de livraison (base HT/remisée), et non au TTC de la facture.")
    notes.append("Adresse = ville (à défaut adresse) de la fiche client actuelle : les factures ne conservent pas "
                 "d'historique d'adresse.")
    notes.append("Les retours validés sont affichés à titre informatif : ils ne sont liés à aucune facture et n'ont "
                 "pas de prix dans VCF, ils ne sont donc pas déduits des quantités ni des montants.")
    if not include_draft:
        notes.append("Seules les factures « Validé » sont retenues ; brouillons et annulées sont exclus (cochez "
                     "« Inclure les brouillons » pour les ajouter).")

    return {
        "year": int(year), "month": int(month), "month_label": MONTHS_FR[int(month) - 1],
        "period": {"start": start, "end_exclusive": end}, "include_draft": bool(include_draft),
        "rows": rows,
        "totals": {
            "invoice_count": len(rows), "total_ttc": _money(total_ttc), "total_paid": _money(total_paid),
            "columns": {k: _qty(v) for k, v in col_totals.items() if v != 0},
            "families": {k: _qty(v) for k, v in family_totals.items() if v != 0},
            "to_verify_count": len(to_verify),
            "excluded_invoice_count": len(excluded),
        },
        "excluded_invoices": excluded,
        "to_verify": to_verify,
        "returns_info": {"note_count": len(ret_notes), "columns": {k: _qty(v) for k, v in ret_cols.items()},
                         "to_verify_lines": ret_verify, "deducted": False},
        "notes": notes,
        "families": [{"key": k, "label": lbl, "formats": fm} for k, lbl, fm in FAMILIES],
        "grid": build_grid_from_rows(rows, int(year), int(month), col_totals, total_ttc, total_paid),
    }


# ───────────────────────── grille (affichage ET export) ─────────────────────────
TRAILING = ["DATE REGLEMENT", "CLIENT", "ADRESSE", "ETAT REGLEMENT", "ENCAISSE (DH)", "CONTROLE"]


def build_grid_from_rows(rows, year, month, col_totals, total_ttc, total_paid):
    """Grille unique (tableau de lignes) : l'interface l'affiche telle quelle et l'export Excel l'écrit telle quelle."""
    left = ["DATE FACTURE", "N° FACTURE", "MONTANT TTC", "MODE REGLEMENT"]
    n_left, n_q = len(left), len(ALL_COLUMNS)
    ncols = n_left + n_q + len(TRAILING)
    title = [""] * ncols
    title[1] = "ETAT DE FACTURE VCF"
    month_row = [""] * ncols
    month_row[0] = "MOIS: %s %d" % (MONTHS_FR[month - 1], year)
    fam_row = [""] * ncols
    merges = [{"s": {"r": 0, "c": 1}, "e": {"r": 0, "c": max(1, n_left + n_q - 1)}},
              {"s": {"r": 1, "c": 0}, "e": {"r": 1, "c": 2}}]
    c = n_left
    for _, lbl, fm in FAMILIES:
        fam_row[c] = lbl
        merges.append({"s": {"r": 2, "c": c}, "e": {"r": 2, "c": c + len(fm) - 1}})
        c += len(fm)
    label_row = left + [fmt for _, fmt in ALL_COLUMNS] + TRAILING
    grid = [title, month_row, fam_row, label_row]
    for r in rows:
        line = [_fr_date(r["date"]), r["number"], r["ttc"], r["mode"]]
        line += [r["qty"].get(_col_key(f, m), "") for f, m in ALL_COLUMNS]
        line += [_fr_date(r["payment_date"]) if r["payment_date"] else "", r["client"], r["address"],
                 r["payment_status"], "" if r["paid"] is None else r["paid"], "; ".join(r["flags"])]
        grid.append(line)
    total = ["TOTAL", "", _money(total_ttc), ""]
    total += [(_qty(col_totals[_col_key(f, m)]) if col_totals[_col_key(f, m)] != 0 else "") for f, m in ALL_COLUMNS]
    total += ["", "", "", "", _money(total_paid), ""]
    grid.append(total)
    # métadonnées de colonnes (couleurs par famille, colonnes du modèle vs colonnes de contrôle) : utilisées par
    # l'affichage et l'impression ; l'impression n'imprime que les colonnes du modèle Excel (kind != "extra")
    cols = [{"kind": k} for k in ("date", "number", "ttc", "mode")]
    prev = None
    for f, _m in ALL_COLUMNS:
        cols.append({"kind": "qty", "family": f, "fam_start": f != prev})
        prev = f
    cols += [{"kind": k} for k in ("paydate", "client", "address", "extra", "extra", "extra")]
    return {"rows": grid, "merges": merges, "header_rows": 4, "cols": cols}


# ───────────────────────── routes ─────────────────────────
def register_etat(app, deps):
    get_db = deps["get_db_connection"]
    full_access = deps["module_full_access_required"]
    log_audit = deps.get("log_audit")
    settlement_status = deps.get("settlement_status")

    @app.route("/api/etat/report", methods=["GET"])
    @full_access(MODULE)
    def etat_report_get():
        try:
            year = int(request.args.get("year", ""))
            month = int(request.args.get("month", ""))
            period_bounds(year, month)
        except (TypeError, ValueError):
            return jsonify({"success": False, "error": "Mois et année valides requis"}), 400
        include_draft = request.args.get("include_draft", "0") in ("1", "true", "True")
        conn = get_db()
        try:
            rep = generate_report(conn, year, month, include_draft, settlement_status)
        finally:
            conn.close()
        rep["success"] = True
        return jsonify(rep)

    @app.route("/api/etat/mapping", methods=["POST"])
    @full_access(MODULE)
    def etat_mapping_set():
        data = request.get_json(force=True, silent=True) or {}
        fam, pack = data.get("family"), (data.get("packaging") or "").strip() or None
        try:
            product_id = int(data.get("product_id"))
        except (TypeError, ValueError):
            return jsonify({"success": False, "error": "product_id requis"}), 400
        if fam not in FAMILY_FORMATS:
            return jsonify({"success": False, "error": "Famille inconnue (la famille Mix n'existe pas dans ce rapport)"}), 400
        if pack is not None and pack not in FAMILY_FORMATS[fam]:
            return jsonify({"success": False, "error": "Conditionnement non prévu pour cette famille"}), 400
        conn = get_db()
        try:
            p = conn.execute("SELECT id, name, type FROM products WHERE id = ?", (product_id,)).fetchone()
            if not p or p["type"] != "finished":
                return jsonify({"success": False, "error": "Produit fini introuvable"}), 404
            ensure_schema(conn)
            conn.execute("""INSERT INTO etat_product_map (product_id, family, packaging, created_by) VALUES (?,?,?,?)
                            ON CONFLICT(product_id) DO UPDATE SET family=excluded.family, packaging=excluded.packaging,
                            created_by=excluded.created_by, created_at=CURRENT_TIMESTAMP""",
                         (product_id, fam, pack, session.get("username")))
            if log_audit:
                log_audit(conn, session.get("username"), "ETAT_MAPPING", "product", product_id,
                          details="ETAT : %s → %s%s" % (p["name"], FAMILY_LABEL[fam], " / " + pack if pack else ""))
            conn.commit()
        finally:
            conn.close()
        return jsonify({"success": True})

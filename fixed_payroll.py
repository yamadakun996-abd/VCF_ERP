# -*- coding: utf-8 -*-
"""Phase 20 — Masse salariale : « Salariés à salaire fixe » (mensualisés), bulletins de paie A4 et source des postes.

Principes (tout est ADDITIF ; les tables employees / work_hours / employee_premiums des ouvriers payés à l'heure
ne sont ni lues ni modifiées par ce module) :
  • Tables propres : fixed_employees, fixed_attendance, fixed_payroll_params, fixed_payslips, fixed_payslip_events.
  • Calcul centralisé dans compute_payslip() (Decimal, arrondi 2 décimales ROUND_HALF_UP, un seul arrondi par ligne).
      retenue absence = salaire de base / 26 × jours d'absence NON RÉMUNÉRÉE  (seule catégorie qui retient du salaire)
      CNSS = base × 4,48 %  (sans plafond)      AMO = base × 2,26 %      I.R. = saisie manuelle (jamais calculé)
      net = total des gains − (CNSS + AMO + I.R.)
  • Les taux/règles sont versionnés (fixed_payroll_params, date d'entrée en vigueur, ajout seul). Chaque bulletin conserve
    un INSTANTANÉ (identité, salaire, indemnités, taux, bases, montants) : un bulletin clôturé n'est jamais recalculé
    (triggers SQL + routes). Réouverture exceptionnelle = admin, motif obligatoire, historisée.
  • Ces taux/règles sont ceux DEMANDÉS pour l'application ; ils ne valent pas certification de conformité légale.
"""
import datetime
import html as _html
import math
import re
import sqlite3
from decimal import Decimal, ROUND_HALF_UP

# ─────────────────────────────────────────────
# Constantes
# ─────────────────────────────────────────────
# Permission UNIQUE : « Masse salariale — Salaire fixe mensuel » (clé salaries_fixed, définie dans permissions.py). Elle remplace
# les 8 anciens droits fixed_* ; la logique métier (contrôles de cohérence, états des bulletins, réouverture réservée à l'admin)
# est inchangée. Indépendante de la permission « Salaire horaire » (salaries_hourly).
P_FIXED = "salaries_fixed"

ST_DRAFT, ST_CHECK, ST_CLOSED = "Brouillon", "À vérifier", "Clôturé"
KINDS = {
    "absence_non_remuneree": "Absence non rémunérée",
    "absence_remuneree": "Absence rémunérée",
    "conge_remunere": "Congé / absence autorisée rémunérée",
    "repos_hebdo": "Repos hebdomadaire",
    "jour_ferie": "Jour férié / journée non assimilée à une absence",
}
UNPAID = "absence_non_remuneree"          # SEULE catégorie qui entraîne une retenue
CONTRIB_MODES = {"base_apres_absence": "Salaire de base après absence", "total_gains": "Total des gains"}
MAX_MONEY = 10_000_000.0

# Identité de l'entreprise : mêmes valeurs que COMPANY_FOOTER (static/js/app.js). Aucune valeur inventée.
COMPANY_NAME = "VINAIGRERIE CONTINENTALE DE FÈS"
COMPANY_LINES = [
    "Siège et usine : 55 AV Wafae Q.I. Bensouda - Fès - Maroc  |  Tél : 0600000000  |  Mail : contact@example.com",
    "S.A.R.L au capital de 6.201.500,00 DHS  -  R.C : 52833  -  CNSS : 0000000  -  I.F : 20790677  -  T.P : 13439737  -  I.C.E : 000000000000000",
]
MONTHS = ["Janvier", "Février", "Mars", "Avril", "Mai", "Juin", "Juillet", "Août", "Septembre", "Octobre", "Novembre",
          "Décembre"]

SCHEMA = """
CREATE TABLE IF NOT EXISTS fixed_employees (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    matricule TEXT,
    full_name TEXT NOT NULL CHECK(length(trim(full_name)) > 0),
    cin TEXT, birth_date TEXT, address TEXT, phone TEXT,
    hire_date TEXT, position TEXT, department TEXT, status TEXT,
    cnss_number TEXT, amo_info TEXT, cimr_info TEXT,
    base_salary REAL NOT NULL DEFAULT 0 CHECK(base_salary >= 0),
    transport_allowance REAL NOT NULL DEFAULT 0 CHECK(transport_allowance >= 0),
    meal_allowance REAL NOT NULL DEFAULT 0 CHECK(meal_allowance >= 0),
    other_allowance REAL NOT NULL DEFAULT 0 CHECK(other_allowance >= 0),
    other_allowance_label TEXT,
    payment_info TEXT,
    active INTEGER NOT NULL DEFAULT 1 CHECK(active IN (0,1)),
    created_by TEXT, created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    updated_by TEXT, updated_at TIMESTAMP
);
CREATE UNIQUE INDEX IF NOT EXISTS ux_fixed_emp_matricule ON fixed_employees(matricule)
    WHERE matricule IS NOT NULL AND matricule <> '';
CREATE TRIGGER IF NOT EXISTS trg_fixed_emp_nodelete BEFORE DELETE ON fixed_employees
WHEN EXISTS (SELECT 1 FROM fixed_payslips WHERE employee_id = OLD.id)
BEGIN SELECT RAISE(ABORT, 'Suppression interdite : des bulletins existent (désactiver la fiche)'); END;

CREATE TABLE IF NOT EXISTS fixed_attendance (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    employee_id INTEGER NOT NULL REFERENCES fixed_employees(id),
    att_date TEXT NOT NULL,
    kind TEXT NOT NULL CHECK(kind IN ('absence_non_remuneree','absence_remuneree','conge_remunere','repos_hebdo','jour_ferie')),
    note TEXT,
    created_by TEXT, created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    UNIQUE(employee_id, att_date)
);
CREATE INDEX IF NOT EXISTS idx_fixed_att_emp ON fixed_attendance(employee_id, att_date);

CREATE TABLE IF NOT EXISTS fixed_payroll_params (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    effective_from TEXT NOT NULL UNIQUE,
    day_base INTEGER NOT NULL CHECK(day_base BETWEEN 1 AND 31),
    cnss_rate REAL NOT NULL CHECK(cnss_rate >= 0 AND cnss_rate <= 100),
    amo_rate REAL NOT NULL CHECK(amo_rate >= 0 AND amo_rate <= 100),
    cnss_ceiling REAL CHECK(cnss_ceiling IS NULL OR cnss_ceiling > 0),
    contribution_base TEXT NOT NULL DEFAULT 'base_apres_absence' CHECK(contribution_base IN ('base_apres_absence','total_gains')),
    note TEXT, created_by TEXT, created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);
CREATE TRIGGER IF NOT EXISTS trg_fixed_params_noupdate BEFORE UPDATE ON fixed_payroll_params
BEGIN SELECT RAISE(ABORT, 'Paramètres : ajout de version seulement (aucune modification)'); END;
CREATE TRIGGER IF NOT EXISTS trg_fixed_params_nodelete BEFORE DELETE ON fixed_payroll_params
BEGIN SELECT RAISE(ABORT, 'Paramètres : suppression interdite'); END;

CREATE TABLE IF NOT EXISTS fixed_payslips (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    employee_id INTEGER NOT NULL REFERENCES fixed_employees(id),
    period TEXT NOT NULL CHECK(period GLOB '[0-9][0-9][0-9][0-9]-[0-1][0-9]'),
    status TEXT NOT NULL DEFAULT 'Brouillon' CHECK(status IN ('Brouillon','À vérifier','Clôturé')),
    matricule TEXT, full_name TEXT NOT NULL, position TEXT, hire_date TEXT, cnss_number TEXT, payment_info TEXT,
    base_salary REAL NOT NULL, unpaid_days REAL NOT NULL DEFAULT 0, day_base INTEGER NOT NULL,
    daily_rate REAL NOT NULL, absence_deduction REAL NOT NULL DEFAULT 0, base_after REAL NOT NULL,
    transport REAL NOT NULL DEFAULT 0, meal REAL NOT NULL DEFAULT 0, other REAL NOT NULL DEFAULT 0, other_label TEXT,
    allowances_total REAL NOT NULL DEFAULT 0, gross REAL NOT NULL,
    contribution_mode TEXT NOT NULL,
    cnss_base REAL NOT NULL, cnss_rate REAL NOT NULL, cnss_amount REAL NOT NULL,
    amo_base REAL NOT NULL, amo_rate REAL NOT NULL, amo_amount REAL NOT NULL,
    ir_amount REAL CHECK(ir_amount IS NULL OR ir_amount >= 0), ir_entered_by TEXT, ir_entered_at TIMESTAMP,
    total_deductions REAL NOT NULL, net_pay REAL NOT NULL,
    payment_date TEXT, params_id INTEGER,
    created_by TEXT, created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    calculated_by TEXT, calculated_at TIMESTAMP,
    closed_by TEXT, closed_at TIMESTAMP,
    updated_at TIMESTAMP,
    UNIQUE(employee_id, period)
);
CREATE INDEX IF NOT EXISTS idx_fixed_payslips_period ON fixed_payslips(period);
-- Statuts : Brouillon → À vérifier → Clôturé ; réouverture exceptionnelle Clôturé → À vérifier (route admin + motif).
CREATE TRIGGER IF NOT EXISTS trg_fixed_slip_status BEFORE UPDATE OF status ON fixed_payslips
WHEN NOT (OLD.status = NEW.status
    OR (OLD.status = 'Brouillon' AND NEW.status = 'À vérifier')
    OR (OLD.status = 'À vérifier' AND NEW.status IN ('Brouillon','Clôturé'))
    OR (OLD.status = 'Clôturé' AND NEW.status = 'À vérifier'))
BEGIN SELECT RAISE(ABORT, 'Transition de statut interdite'); END;
-- Bulletin clôturé : instantané figé (aucun recalcul silencieux). La date de paiement reste renseignable.
CREATE TRIGGER IF NOT EXISTS trg_fixed_slip_frozen BEFORE UPDATE OF employee_id, period, matricule, full_name, position,
    hire_date, cnss_number, payment_info, base_salary, unpaid_days, day_base, daily_rate, absence_deduction, base_after,
    transport, meal, other, other_label, allowances_total, gross, contribution_mode, cnss_base, cnss_rate, cnss_amount,
    amo_base, amo_rate, amo_amount, ir_amount, total_deductions, net_pay, params_id ON fixed_payslips
WHEN OLD.status = 'Clôturé' AND NEW.status = 'Clôturé'
BEGIN SELECT RAISE(ABORT, 'Bulletin clôturé : modification interdite (procédure de réouverture requise)'); END;
CREATE TRIGGER IF NOT EXISTS trg_fixed_slip_nodelete BEFORE DELETE ON fixed_payslips
BEGIN SELECT RAISE(ABORT, 'Suppression interdite : historique des bulletins conservé'); END;

CREATE TABLE IF NOT EXISTS fixed_payslip_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    payslip_id INTEGER NOT NULL REFERENCES fixed_payslips(id),
    action TEXT NOT NULL, username TEXT, details TEXT,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);
CREATE INDEX IF NOT EXISTS idx_fixed_events_slip ON fixed_payslip_events(payslip_id);
CREATE TRIGGER IF NOT EXISTS trg_fixed_events_noupdate BEFORE UPDATE ON fixed_payslip_events
BEGIN SELECT RAISE(ABORT, 'Historique : modification interdite'); END;
CREATE TRIGGER IF NOT EXISTS trg_fixed_events_nodelete BEFORE DELETE ON fixed_payslip_events
BEGIN SELECT RAISE(ABORT, 'Historique : suppression interdite'); END;
"""

DEFAULT_PARAMS = (1, "2000-01-01", 26, 4.48, 2.26, None, "base_apres_absence",
                  "Paramètres initiaux demandés : base 26 jours, CNSS 4,48 % sans plafond, AMO 2,26 %")


class FixedPayrollError(Exception):
    def __init__(self, msg, status=400):
        super().__init__(msg)
        self.status = status


def ensure_schema(conn):
    """Additif et idempotent : aucune table existante n'est modifiée ; paramètres initiaux insérés une seule fois."""
    conn.executescript(SCHEMA)
    if conn.execute("SELECT COUNT(*) FROM fixed_payroll_params").fetchone()[0] == 0:
        conn.execute("INSERT INTO fixed_payroll_params (id, effective_from, day_base, cnss_rate, amo_rate, cnss_ceiling, "
                     "contribution_base, note, created_by) VALUES (?,?,?,?,?,?,?,?,'système')", DEFAULT_PARAMS)
    conn.commit()


# ─────────────────────────────────────────────
# Calcul (service unique, Decimal)
# ─────────────────────────────────────────────
D = Decimal
CENT = D("0.01")


def q2(x):
    return D(x).quantize(CENT, rounding=ROUND_HALF_UP)


def _d(v):
    return D(str(v if v is not None else 0))


def compute_payslip(base_salary, unpaid_days, transport, meal, other, params, ir=None):
    """Calcul traçable d'un bulletin. `params` : day_base, cnss_rate, amo_rate, cnss_ceiling, contribution_base.
    Un seul arrondi par ligne monétaire. L'I.R. est une saisie (None = non encore saisi : traité comme 0 provisoirement)."""
    base, days = q2(_d(base_salary)), _d(unpaid_days)
    day_base = _d(params["day_base"])
    daily = base / day_base                                    # valeur journalière (non arrondie pour la retenue)
    deduction = min(q2(daily * days), base)                    # jamais plus que le salaire de base
    base_after = base - deduction
    allowances = q2(_d(transport)) + q2(_d(meal)) + q2(_d(other))
    gross = base_after + allowances
    cbase = gross if params["contribution_base"] == "total_gains" else base_after
    cnss_base = min(cbase, _d(params["cnss_ceiling"])) if params.get("cnss_ceiling") else cbase
    cnss = q2(cnss_base * _d(params["cnss_rate"]) / 100)
    amo = q2(cbase * _d(params["amo_rate"]) / 100)
    ir_d = q2(_d(ir)) if ir is not None else D("0.00")
    total_ded = cnss + amo + ir_d
    f = float
    return {
        "base_salary": f(base), "unpaid_days": f(days), "day_base": int(params["day_base"]),
        "daily_rate": f(daily.quantize(D("0.0001"), rounding=ROUND_HALF_UP)),
        "absence_deduction": f(deduction), "base_after": f(base_after),
        "transport": f(q2(_d(transport))), "meal": f(q2(_d(meal))), "other": f(q2(_d(other))),
        "allowances_total": f(allowances), "gross": f(gross),
        "contribution_mode": params["contribution_base"],
        "cnss_base": f(q2(cnss_base)), "cnss_rate": f(_d(params["cnss_rate"])), "cnss_amount": f(cnss),
        "amo_base": f(q2(cbase)), "amo_rate": f(_d(params["amo_rate"])), "amo_amount": f(amo),
        "ir_amount": None if ir is None else f(ir_d),
        "total_deductions": f(total_ded), "net_pay": f(gross - total_ded),
    }


# ─────────────────────────────────────────────
# Validation / normalisation
# ─────────────────────────────────────────────
PERIOD_RE = re.compile(r"^\d{4}-(0[1-9]|1[0-2])$")


def norm_text(v, maxlen=200):
    s = re.sub(r"\s+", " ", str(v or "")).strip()
    if len(s) > maxlen:
        raise FixedPayrollError(f"Texte trop long (maximum {maxlen} caractères)")
    return s


def poste_key(v):
    return re.sub(r"\s+", " ", str(v or "")).strip().casefold()


def check_period(p):
    if not isinstance(p, str) or not PERIOD_RE.match(p):
        raise FixedPayrollError("Période invalide (format AAAA-MM)")
    return p


def check_date(v, label, required=False):
    s = str(v or "").strip()
    if not s:
        if required:
            raise FixedPayrollError(f"{label} : date obligatoire")
        return None
    try:
        d = datetime.date.fromisoformat(s[:10])
    except ValueError:
        raise FixedPayrollError(f"{label} : date invalide")
    if not (1900 <= d.year <= 2100):
        raise FixedPayrollError(f"{label} : date hors limites")
    return d.isoformat()


def money(v, label, allow_none=False):
    if v is None or str(v).strip() == "":
        if allow_none:
            return None
        return 0.0
    try:
        f = float(str(v).replace(",", ".").replace(" ", ""))
    except (TypeError, ValueError):
        raise FixedPayrollError(f"{label} : montant invalide")
    if not math.isfinite(f) or f < 0:
        raise FixedPayrollError(f"{label} : le montant ne peut pas être négatif")
    if f > MAX_MONEY:
        raise FixedPayrollError(f"{label} : montant trop élevé")
    return float(q2(D(str(f))))


def parse_employee(data):
    name = norm_text(data.get("full_name"), 120)
    if not name:
        raise FixedPayrollError("Le nom et prénom du salarié est obligatoire")
    mat = norm_text(data.get("matricule"), 30) or None
    return {
        "matricule": mat, "full_name": name,
        "cin": norm_text(data.get("cin"), 30).upper() or None,
        "birth_date": check_date(data.get("birth_date"), "Date de naissance"),
        "address": norm_text(data.get("address"), 250) or None,
        "phone": norm_text(data.get("phone"), 30) or None,
        "hire_date": check_date(data.get("hire_date"), "Date d'embauche"),
        "position": norm_text(data.get("position"), 80) or None,
        "department": norm_text(data.get("department"), 80) or None,
        "status": norm_text(data.get("status"), 60) or None,
        "cnss_number": norm_text(data.get("cnss_number"), 30) or None,
        "amo_info": norm_text(data.get("amo_info"), 60) or None,
        "cimr_info": norm_text(data.get("cimr_info"), 60) or None,
        "base_salary": money(data.get("base_salary"), "Salaire de base"),
        "transport_allowance": money(data.get("transport_allowance"), "Indemnité de transport"),
        "meal_allowance": money(data.get("meal_allowance"), "Indemnité de repas"),
        "other_allowance": money(data.get("other_allowance"), "Autres indemnités"),
        "other_allowance_label": norm_text(data.get("other_allowance_label"), 60) or None,
        "payment_info": norm_text(data.get("payment_info"), 80) or None,
    }


# ─────────────────────────────────────────────
# Mise en forme (bulletin A4)
# ─────────────────────────────────────────────
def fmt(v, dec=2):
    s = f"{float(v or 0):,.{dec}f}".replace(",", "\u00a0").replace(".", ",")
    return s


def dh(v):
    return f"{fmt(v)}\u00a0DH"


def fr_date(s):
    if not s:
        return "—"
    p = str(s)[:10].split("-")
    return f"{p[2]}/{p[1]}/{p[0]}" if len(p) == 3 else str(s)


def period_label(period):
    y, m = period.split("-")
    return f"{MONTHS[int(m) - 1]} {y}"


def _e(v):
    return _html.escape(str(v if v is not None else ""))


PRINT_CSS = """
@page{size:A4;margin:12mm}
*{box-sizing:border-box}
html,body{margin:0;padding:0;background:#fff}
body{font-family:Arial,Helvetica,sans-serif;font-size:11.5px;color:#111;line-height:1.35}
.slip{width:100%;min-height:270mm;display:flex;flex-direction:column;page-break-after:always;break-after:page}
.slip:last-child{page-break-after:auto;break-after:auto}
.hd{text-align:center;border-bottom:2px solid #1a472a;padding-bottom:6px}
.hd h1{margin:0;font-size:21px;letter-spacing:.6px;color:#1a472a}
.hd p{margin:2px 0 0;font-size:9.5px;color:#444}
.ttl{text-align:center;margin:12px 0 10px}
.ttl h2{margin:0;font-size:17px;letter-spacing:2px}
.ttl .per{margin-top:3px;font-size:12.5px;font-weight:700}
.flag{text-align:center;font-weight:700;border:1.5px dashed #555;padding:3px;margin:0 0 8px;font-size:11px}
.emp{display:grid;grid-template-columns:1fr 1fr;border:1px solid #555}
.emp div{padding:4px 8px;border-bottom:1px solid #bbb}
.emp div:nth-last-child(-n+2){border-bottom:0}
.emp div:nth-child(odd){border-right:1px solid #bbb}
.emp span{color:#444}
.emp b{font-weight:700}
h3{margin:12px 0 4px;font-size:12px;text-transform:uppercase;letter-spacing:.5px}
table{width:100%;border-collapse:collapse}
th,td{border:1px solid #555;padding:4px 7px;vertical-align:middle}
th{background:#e9ede9;font-size:10.5px;text-align:left}
td.n,th.n{text-align:right;white-space:nowrap;font-variant-numeric:tabular-nums}
tr.sub td{font-weight:700;background:#f3f5f3}
tr.tot td{font-weight:700;background:#e9ede9}
.net{margin:14px 0 4px;border:2.5px solid #1a472a;padding:10px 14px;display:flex;justify-content:space-between;align-items:center}
.net .l{font-size:14px;font-weight:700;letter-spacing:1px}
.net .v{font-size:25px;font-weight:800;font-variant-numeric:tabular-nums}
.note{font-size:9.5px;color:#444;margin-top:3px}
.sp{flex:1}
.sig{display:grid;grid-template-columns:1fr 1fr;gap:28px;margin-top:22px}
.sig div{border-top:1px solid #333;padding-top:4px;text-align:center;min-height:54px;font-size:10.5px}
.ft{margin-top:12px;border-top:1px solid #999;padding-top:5px;font-size:8.8px;color:#444;text-align:center}
.ft .meta{display:flex;justify-content:space-between;margin-bottom:3px;font-size:9px}
@media screen{body{background:#eee}.slip{background:#fff;max-width:210mm;margin:10px auto;padding:12mm;min-height:297mm}}
@media print{.slip{padding:0}}
"""


def render_payslip(p, edited_at=None, edited_by=None):
    """HTML d'UN bulletin, produit EXCLUSIVEMENT à partir de l'instantané enregistré (aucun recalcul)."""
    closed = p["status"] == ST_CLOSED
    ir_missing = p["ir_amount"] is None
    flag = ""
    if not closed:
        flag = ("<div class=\"flag\">BROUILLON — document non validé (valeurs provisoires"
                + (", I.R. non saisi" if ir_missing else "") + ")</div>")
    unpaid = float(p["unpaid_days"] or 0)
    days_txt = fmt(unpaid, 2) if unpaid % 1 else str(int(unpaid))
    rows_gain = [
        f"<tr><td>Salaire de base mensuel</td><td class=\"n\">{dh(p['base_salary'])}</td><td class=\"n\">{p['day_base']} j</td><td class=\"n\">{dh(p['base_salary'])}</td></tr>",
        f"<tr><td>Absence non rémunérée — nombre de jours</td><td class=\"n\">&nbsp;</td><td class=\"n\">{days_txt} j</td><td class=\"n\">&nbsp;</td></tr>",
        f"<tr><td>Valeur journalière utilisée (salaire de base / {p['day_base']})</td><td class=\"n\">{fmt(p['daily_rate'], 4)}\u00a0DH</td><td class=\"n\">&nbsp;</td><td class=\"n\">&nbsp;</td></tr>",
        f"<tr><td>Retenue pour absence</td><td class=\"n\">&nbsp;</td><td class=\"n\">{days_txt} j</td><td class=\"n\">− {dh(p['absence_deduction'])}</td></tr>",
        f"<tr class=\"sub\"><td colspan=\"3\">Salaire de base après retenue</td><td class=\"n\">{dh(p['base_after'])}</td></tr>",
        f"<tr><td>Indemnité de transport</td><td class=\"n\">&nbsp;</td><td class=\"n\">&nbsp;</td><td class=\"n\">{dh(p['transport'])}</td></tr>",
        f"<tr><td>Indemnité de repas</td><td class=\"n\">&nbsp;</td><td class=\"n\">&nbsp;</td><td class=\"n\">{dh(p['meal'])}</td></tr>",
        f"<tr><td>{_e(p['other_label'] or 'Autres primes / indemnités')}</td><td class=\"n\">&nbsp;</td><td class=\"n\">&nbsp;</td><td class=\"n\">{dh(p['other'])}</td></tr>",
        f"<tr class=\"tot\"><td colspan=\"3\">TOTAL DES GAINS</td><td class=\"n\">{dh(p['gross'])}</td></tr>",
    ]
    ir_cell = dh(p["ir_amount"]) if not ir_missing else "non saisi"
    rows_ded = [
        f"<tr><td>CNSS</td><td class=\"n\">{dh(p['cnss_base'])}</td><td class=\"n\">{fmt(p['cnss_rate'])} %</td><td class=\"n\">{dh(p['cnss_amount'])}</td></tr>",
        f"<tr><td>AMO</td><td class=\"n\">{dh(p['amo_base'])}</td><td class=\"n\">{fmt(p['amo_rate'])} %</td><td class=\"n\">{dh(p['amo_amount'])}</td></tr>",
        f"<tr><td>I.R. — Impôt sur le revenu (saisie manuelle)</td><td class=\"n\">&nbsp;</td><td class=\"n\">&nbsp;</td><td class=\"n\">{ir_cell}</td></tr>",
        f"<tr class=\"tot\"><td colspan=\"3\">TOTAL DES RETENUES</td><td class=\"n\">{dh(p['total_deductions'])}</td></tr>",
    ]
    info = [
        ("Matricule", p["matricule"] or "—"), ("Nom et prénom", p["full_name"]),
        ("Poste / fonction", p["position"] or "—"), ("Date d'embauche", fr_date(p["hire_date"])),
        ("Période de paie", period_label(p["period"])), ("Date de paiement", fr_date(p["payment_date"])),
    ]
    if p["cnss_number"]:
        info.append(("N° CNSS", p["cnss_number"]))
    if p["payment_info"]:
        info.append(("Mode de paiement", p["payment_info"]))
    cells = "".join(f"<div><span>{_e(k)} :</span> <b>{_e(v)}</b></div>" for k, v in info)
    if len(info) % 2:
        cells += "<div>&nbsp;</div>"
    gen = datetime.date.today().strftime("%d/%m/%Y")
    return f"""<section class="slip">
<div class="hd"><h1>{_e(COMPANY_NAME)}</h1>{''.join(f'<p>{_e(l)}</p>' for l in COMPANY_LINES)}</div>
<div class="ttl"><h2>BULLETIN DE PAIE</h2><div class="per">{_e(period_label(p['period']))}</div></div>
{flag}
<div class="emp">{cells}</div>
<h3>Détail de la rémunération</h3>
<table><thead><tr><th>Rubrique</th><th class="n">Base / valeur</th><th class="n">Nombre</th><th class="n">Montant</th></tr></thead><tbody>{''.join(rows_gain)}</tbody></table>
<h3>Détail des retenues salariales</h3>
<table><thead><tr><th>Rubrique</th><th class="n">Base</th><th class="n">Taux</th><th class="n">Montant</th></tr></thead><tbody>{''.join(rows_ded)}</tbody></table>
<div class="net"><span class="l">NET À PAYER</span><span class="v">{dh(p['net_pay'])}</span></div>
<div class="note">Net à payer = total des gains − total des retenues salariales. Les cotisations patronales ne sont pas déduites du net du salarié.</div>
<div class="sp"></div>
<div class="sig"><div>Signature de l'employeur</div><div>Signature du salarié</div></div>
<div class="ft"><div class="meta"><span>Édité le {gen}</span><span>Bulletin {'clôturé' if closed else 'non clôturé'} — réf. {_e(p['period'])}/{p['employee_id']}</span><span>Document confidentiel</span></div>
{''.join(f'<div>{_e(l)}</div>' for l in COMPANY_LINES)}</div>
</section>"""


def render_document(payslips, title="Bulletin de paie"):
    body = "".join(render_payslip(p) for p in payslips) or "<p style='padding:20px'>Aucun bulletin.</p>"
    return (f"<!DOCTYPE html><html lang=\"fr\"><head><meta charset=\"utf-8\"><title>{_e(title)}</title>"
            f"<style>{PRINT_CSS}</style></head><body>{body}"
            "<script>if(location.search.indexOf('auto=1')>-1){window.addEventListener('load',function(){setTimeout(function(){window.print()},300)})}</script>"
            "</body></html>")


# ─────────────────────────────────────────────
# Routes
# ─────────────────────────────────────────────
def register_fixed_payroll(app, deps):
    from functools import wraps
    from flask import jsonify, request, session, Response

    has_access = deps["has_module_access"]
    log_audit = deps["log_audit"]
    get_conn = deps["get_db_connection"]

    def guard(*perms):
        """Autorise si l'utilisateur possède AU MOINS UNE des permissions (admin : toutes ; worker : interdit via permissions.py)."""
        def deco(fn):
            @wraps(fn)
            def wrapper(*a, **k):
                if "user_id" not in session:
                    return jsonify({"success": False, "error": "Non authentifié"}), 401
                if not any(has_access(p) for p in perms):
                    return jsonify({"success": False, "error": "Accès à ce module non autorisé"}), 403
                return fn(*a, **k)
            return wrapper
        return deco

    def api(fn):
        @wraps(fn)
        def wrapper(*a, **k):
            conn = get_conn()
            try:
                res = fn(conn, session.get("username") or "?", *a, **k)
                if conn.in_transaction:
                    conn.commit()
                return res
            except FixedPayrollError as e:
                conn.rollback()
                return jsonify({"success": False, "error": str(e)}), e.status
            except sqlite3.IntegrityError as e:
                conn.rollback()
                msg = str(e)
                if "ux_fixed_emp_matricule" in msg or "fixed_employees.matricule" in msg:
                    msg = "Ce matricule est déjà utilisé par une autre fiche"
                elif "fixed_attendance" in msg:
                    msg = "Une saisie existe déjà pour cette date"
                elif "fixed_payroll_params.effective_from" in msg:
                    msg = "Une version des paramètres existe déjà à cette date d'entrée en vigueur"
                return jsonify({"success": False, "error": msg}), 400
            except sqlite3.OperationalError as e:
                conn.rollback()
                return jsonify({"success": False, "error": f"Opération refusée : {e}"}), 409
            finally:
                conn.close()
        return wrapper

    def route(path, methods, perms, name):
        perms = perms if isinstance(perms, (list, tuple)) else (perms,)

        def deco(fn):
            return app.route(path, methods=methods, endpoint=name)(guard(*perms)(api(fn)))
        return deco

    body = lambda: request.get_json(silent=True) or {}

    def event(conn, sid, action, user, details=None):
        conn.execute("INSERT INTO fixed_payslip_events (payslip_id, action, username, details) VALUES (?,?,?,?)",
                     (sid, action, user, details))

    def params_for(conn, period):
        r = conn.execute("SELECT * FROM fixed_payroll_params WHERE effective_from <= ? ORDER BY effective_from DESC LIMIT 1",
                         (period + "-01",)).fetchone()
        if not r:
            r = conn.execute("SELECT * FROM fixed_payroll_params ORDER BY effective_from LIMIT 1").fetchone()
        if not r:
            raise FixedPayrollError("Aucun paramètre de calcul défini", 409)
        return dict(r)

    def unpaid_days(conn, emp_id, period):
        return conn.execute("SELECT COUNT(*) FROM fixed_attendance WHERE employee_id=? AND kind=? AND substr(att_date,1,7)=?",
                            (emp_id, UNPAID, period)).fetchone()[0]

    def calc_from_employee(conn, emp, period, ir=None):
        pr = params_for(conn, period)
        c = compute_payslip(emp["base_salary"], unpaid_days(conn, emp["id"], period), emp["transport_allowance"],
                            emp["meal_allowance"], emp["other_allowance"], pr, ir)
        c["params_id"] = pr["id"]
        return c

    def get_slip(conn, sid):
        r = conn.execute("SELECT * FROM fixed_payslips WHERE id=?", (sid,)).fetchone()
        if not r:
            raise FixedPayrollError("Bulletin introuvable", 404)
        return dict(r)

    NUM = ("base_salary", "unpaid_days", "day_base", "daily_rate", "absence_deduction", "base_after", "transport", "meal",
           "other", "allowances_total", "gross", "contribution_mode", "cnss_base", "cnss_rate", "cnss_amount", "amo_base",
           "amo_rate", "amo_amount", "total_deductions", "net_pay", "params_id")

    def is_stale(conn, s):
        """Vrai si les données source (fiche, absences, paramètres) ne correspondent plus au calcul enregistré."""
        if s["status"] == ST_CLOSED:
            return False
        emp = conn.execute("SELECT * FROM fixed_employees WHERE id=?", (s["employee_id"],)).fetchone()
        if not emp:
            return False
        c = calc_from_employee(conn, emp, s["period"], s["ir_amount"])
        return any(c[k] != s[k] for k in NUM) or (emp["position"] or None) != (s["position"] or None)

    def slip_out(conn, s):
        s = dict(s)
        s["stale"] = is_stale(conn, s)
        s["ir_missing"] = s["ir_amount"] is None
        return s

    # ── Fiches ──
    @route("/api/fixed/employees", ["GET"], P_FIXED, "fixed_emp_list")
    def emp_list(conn, user):
        sql = "SELECT * FROM fixed_employees"
        if request.args.get("active") in ("0", "1"):
            sql += " WHERE active=" + request.args.get("active")
        return jsonify({"success": True, "employees": [dict(r) for r in conn.execute(sql + " ORDER BY full_name")]})

    @route("/api/fixed/employees/basic", ["GET"], P_FIXED, "fixed_emp_basic")
    def emp_basic(conn, user):  # sans salaire ni CIN : sélection d'un salarié dans les écrans présences / paie
        rows = conn.execute("SELECT id, matricule, full_name, position, active FROM fixed_employees ORDER BY full_name")
        return jsonify({"success": True, "employees": [dict(r) for r in rows]})

    @route("/api/fixed/employees", ["POST"], P_FIXED, "fixed_emp_create")
    def emp_create(conn, user):
        d = parse_employee(body())
        cols = list(d)
        cur = conn.execute(f"INSERT INTO fixed_employees ({','.join(cols)}, created_by) VALUES ({','.join('?' * len(cols))}, ?)",
                           [d[c] for c in cols] + [user])
        log_audit(conn, user, "CREATE_FIXED_EMPLOYEE", "fixed_employee", cur.lastrowid, d["full_name"])
        return jsonify({"success": True, "id": cur.lastrowid})

    @route("/api/fixed/employees/<int:eid>", ["PUT"], P_FIXED, "fixed_emp_update")
    def emp_update(conn, user, eid):
        old = conn.execute("SELECT * FROM fixed_employees WHERE id=?", (eid,)).fetchone()
        if not old:
            raise FixedPayrollError("Salarié introuvable", 404)
        data = body()
        d = parse_employee(data)
        d["active"] = 0 if str(data.get("active", 1)) in ("0", "false", "False") else 1
        sets = ",".join(f"{c}=?" for c in d)
        conn.execute(f"UPDATE fixed_employees SET {sets}, updated_by=?, updated_at=CURRENT_TIMESTAMP WHERE id=?",
                     list(d.values()) + [user, eid])
        if float(old["base_salary"]) != d["base_salary"]:
            log_audit(conn, user, "UPDATE_FIXED_SALARY", "fixed_employee", eid,
                      f"{old['full_name']} — salaire de base : {old['base_salary']} DH → {d['base_salary']} DH",
                      old_value=old["base_salary"], new_value=d["base_salary"])
        else:
            log_audit(conn, user, "UPDATE_FIXED_EMPLOYEE", "fixed_employee", eid, d["full_name"])
        return jsonify({"success": True})

    # ── Postes (source de la liste du module Utilisateurs) ──
    @route("/api/fixed/postes", ["GET"], "users", "fixed_postes")
    def postes(conn, user):
        seen, out = {}, []
        for r in conn.execute("SELECT position FROM fixed_employees WHERE active=1 AND position IS NOT NULL ORDER BY id"):
            val = re.sub(r"\s+", " ", r["position"]).strip()
            k = poste_key(val)
            if not k:
                continue
            if k not in seen:
                seen[k] = {"value": val, "count": 0}
                out.append(seen[k])
            seen[k]["count"] += 1
        out.sort(key=lambda x: poste_key(x["value"]))
        hist = {}
        for r in conn.execute("SELECT poste FROM users WHERE poste IS NOT NULL AND trim(poste) <> ''"):
            v = re.sub(r"\s+", " ", r["poste"]).strip()
            if poste_key(v) not in seen:
                hist.setdefault(poste_key(v), v)
        return jsonify({"success": True, "postes": out, "historical": sorted(hist.values(), key=poste_key)})

    # ── Présences / absences ──
    def slip_closed(conn, emp_id, period):
        r = conn.execute("SELECT status FROM fixed_payslips WHERE employee_id=? AND period=?", (emp_id, period)).fetchone()
        return bool(r and r["status"] == ST_CLOSED)

    @route("/api/fixed/attendance", ["GET"], P_FIXED, "fixed_att_list")
    def att_list(conn, user):
        period = check_period(request.args.get("period"))
        try:
            eid = int(request.args.get("employee_id"))
        except (TypeError, ValueError):
            raise FixedPayrollError("Salarié invalide")
        rows = [dict(r) for r in conn.execute(
            "SELECT * FROM fixed_attendance WHERE employee_id=? AND substr(att_date,1,7)=? ORDER BY att_date", (eid, period))]
        return jsonify({"success": True, "attendance": rows, "unpaid_days": sum(1 for r in rows if r["kind"] == UNPAID),
                        "kinds": KINDS, "closed": slip_closed(conn, eid, period)})

    @route("/api/fixed/attendance", ["POST"], P_FIXED, "fixed_att_add")
    def att_add(conn, user):
        d = body()
        try:
            eid = int(d.get("employee_id"))
        except (TypeError, ValueError):
            raise FixedPayrollError("Salarié invalide")
        if not conn.execute("SELECT 1 FROM fixed_employees WHERE id=?", (eid,)).fetchone():
            raise FixedPayrollError("Salarié introuvable", 404)
        kind = d.get("kind")
        if kind not in KINDS:
            raise FixedPayrollError("Nature d'absence invalide : choisir explicitement une catégorie")
        start = datetime.date.fromisoformat(check_date(d.get("date"), "Date", True))
        end = datetime.date.fromisoformat(check_date(d.get("end_date"), "Date de fin") or start.isoformat())
        if end < start or (end - start).days > 31:
            raise FixedPayrollError("Plage de dates invalide (maximum 32 jours)")
        if start.strftime("%Y-%m") != end.strftime("%Y-%m"):
            raise FixedPayrollError("La plage doit rester dans un même mois de paie")
        period = start.strftime("%Y-%m")
        if slip_closed(conn, eid, period):
            raise FixedPayrollError("Le bulletin de ce mois est clôturé : saisie refusée", 409)
        note, added, cur_d = norm_text(d.get("note"), 200) or None, 0, start
        while cur_d <= end:
            if conn.execute("SELECT 1 FROM fixed_attendance WHERE employee_id=? AND att_date=?", (eid, cur_d.isoformat())).fetchone():
                raise FixedPayrollError(f"Une saisie existe déjà au {fr_date(cur_d.isoformat())} : aucune double saisie "
                                        "(supprimer la ligne existante avant de la remplacer)", 409)
            conn.execute("INSERT INTO fixed_attendance (employee_id, att_date, kind, note, created_by) VALUES (?,?,?,?,?)",
                         (eid, cur_d.isoformat(), kind, note, user))
            added += 1
            cur_d += datetime.timedelta(days=1)
        log_audit(conn, user, "ADD_FIXED_ATTENDANCE", "fixed_employee", eid, f"{KINDS[kind]} : {start} → {end} ({added} j)")
        return jsonify({"success": True, "added": added})

    @route("/api/fixed/attendance/<int:aid>", ["DELETE"], P_FIXED, "fixed_att_del")
    def att_del(conn, user, aid):
        r = conn.execute("SELECT * FROM fixed_attendance WHERE id=?", (aid,)).fetchone()
        if not r:
            raise FixedPayrollError("Saisie introuvable", 404)
        if slip_closed(conn, r["employee_id"], r["att_date"][:7]):
            raise FixedPayrollError("Le bulletin de ce mois est clôturé : suppression refusée", 409)
        conn.execute("DELETE FROM fixed_attendance WHERE id=?", (aid,))
        log_audit(conn, user, "DELETE_FIXED_ATTENDANCE", "fixed_employee", r["employee_id"], f"{KINDS[r['kind']]} {r['att_date']}")
        return jsonify({"success": True})

    # ── Paramètres versionnés ──
    @route("/api/fixed/params", ["GET"], P_FIXED, "fixed_params_get")
    def params_get(conn, user):
        rows = [dict(r) for r in conn.execute("SELECT * FROM fixed_payroll_params ORDER BY effective_from DESC")]
        return jsonify({"success": True, "params": rows, "contribution_modes": CONTRIB_MODES})

    @route("/api/fixed/params", ["POST"], P_FIXED, "fixed_params_add")
    def params_add(conn, user):
        d = body()
        eff = check_date(d.get("effective_from"), "Date d'entrée en vigueur", True)
        try:
            day_base, cr, ar = int(d.get("day_base")), float(d.get("cnss_rate")), float(d.get("amo_rate"))
            ceil = d.get("cnss_ceiling")
            ceil = None if ceil in (None, "", 0, "0") else float(ceil)
        except (TypeError, ValueError):
            raise FixedPayrollError("Paramètres invalides")
        mode = d.get("contribution_base")
        if mode not in CONTRIB_MODES or not (1 <= day_base <= 31) or not (0 <= cr <= 100) or not (0 <= ar <= 100) \
                or (ceil is not None and (not math.isfinite(ceil) or ceil <= 0)):
            raise FixedPayrollError("Paramètres invalides")
        if conn.execute("SELECT 1 FROM fixed_payslips WHERE status='Clôturé' AND period >= ?", (eff[:7],)).fetchone():
            raise FixedPayrollError("Des bulletins clôturés existent à partir de cette date : leurs taux restent figés ; "
                                    "choisir une date d'entrée en vigueur postérieure", 409)
        cur = conn.execute("INSERT INTO fixed_payroll_params (effective_from, day_base, cnss_rate, amo_rate, cnss_ceiling, "
                           "contribution_base, note, created_by) VALUES (?,?,?,?,?,?,?,?)",
                           (eff, day_base, cr, ar, ceil, mode, norm_text(d.get("note"), 200) or None, user))
        log_audit(conn, user, "ADD_FIXED_PARAMS", "fixed_params", cur.lastrowid,
                  f"dès {eff} : base {day_base} j, CNSS {cr} %, AMO {ar} %, plafond {ceil or 'aucun'}")
        return jsonify({"success": True, "id": cur.lastrowid})

    # ── Calcul de la paie du mois ──
    @route("/api/fixed/payroll/calculate", ["POST"], P_FIXED, "fixed_calc")
    def calculate(conn, user):
        d = body()
        period = check_period(d.get("period"))
        eid = d.get("employee_id")
        if eid in (None, ""):
            emps = conn.execute("SELECT * FROM fixed_employees WHERE active=1 ORDER BY full_name").fetchall()
        else:
            try:
                eid = int(eid)
            except (TypeError, ValueError):
                raise FixedPayrollError("Salarié invalide")
            emps = conn.execute("SELECT * FROM fixed_employees WHERE id=?", (eid,)).fetchall()
            if not emps:
                raise FixedPayrollError("Salarié introuvable", 404)
        done, skipped = [], []
        for emp in emps:
            ex = conn.execute("SELECT * FROM fixed_payslips WHERE employee_id=? AND period=?", (emp["id"], period)).fetchone()
            if ex and ex["status"] == ST_CLOSED:
                skipped.append({"employee_id": emp["id"], "name": emp["full_name"], "reason": "bulletin clôturé : non recalculé"})
                continue
            ir = ex["ir_amount"] if ex else None
            c = calc_from_employee(conn, emp, period, ir)
            status = ST_CHECK if ir is not None else ST_DRAFT
            ident = {"matricule": emp["matricule"], "full_name": emp["full_name"], "position": emp["position"],
                     "hire_date": emp["hire_date"], "cnss_number": emp["cnss_number"], "payment_info": emp["payment_info"],
                     "other_label": emp["other_allowance_label"]}
            vals = {**ident, **c}
            if ex:
                sets = ",".join(f"{k}=?" for k in vals)
                conn.execute(f"UPDATE fixed_payslips SET {sets}, status=?, calculated_by=?, calculated_at=CURRENT_TIMESTAMP, "
                             "updated_at=CURRENT_TIMESTAMP WHERE id=?", list(vals.values()) + [status, user, ex["id"]])
                sid = ex["id"]
                event(conn, sid, "RECALCUL", user, f"Net {c['net_pay']} DH, {c['unpaid_days']:g} j d'absence non rémunérée")
            else:
                cols = ["employee_id", "period", "status", "created_by", "calculated_by"] + list(vals)
                cur = conn.execute(f"INSERT INTO fixed_payslips ({','.join(cols)}, calculated_at) VALUES ({','.join('?' * len(cols))}, CURRENT_TIMESTAMP)",
                                   [emp["id"], period, status, user, user] + list(vals.values()))
                sid = cur.lastrowid
                event(conn, sid, "CALCUL", user, f"Net {c['net_pay']} DH, {c['unpaid_days']:g} j d'absence non rémunérée")
            done.append({"id": sid, "employee_id": emp["id"], "name": emp["full_name"]})
        log_audit(conn, user, "CALC_FIXED_PAYROLL", "fixed_payslip", None, f"{period} : {len(done)} bulletin(s) calculé(s)")
        return jsonify({"success": True, "calculated": done, "skipped": skipped})

    # ── Bulletins ──
    @route("/api/fixed/payslips", ["GET"], P_FIXED, "fixed_slip_list")
    def slip_list(conn, user):
        period = check_period(request.args.get("period"))
        rows = conn.execute("SELECT * FROM fixed_payslips WHERE period=? ORDER BY full_name", (period,)).fetchall()
        return jsonify({"success": True, "payslips": [slip_out(conn, r) for r in rows]})

    @route("/api/fixed/payslips/history", ["GET"], P_FIXED, "fixed_slip_history")
    def slip_history(conn, user):
        try:
            eid = int(request.args.get("employee_id"))
        except (TypeError, ValueError):
            raise FixedPayrollError("Salarié invalide")
        rows = conn.execute("SELECT id, period, status, net_pay, gross, total_deductions, closed_at FROM fixed_payslips "
                            "WHERE employee_id=? ORDER BY period DESC", (eid,)).fetchall()
        return jsonify({"success": True, "history": [dict(r) for r in rows]})

    @route("/api/fixed/payslips/<int:sid>", ["GET"], P_FIXED, "fixed_slip_get")
    def slip_get(conn, user, sid):
        s = slip_out(conn, get_slip(conn, sid))
        s["events"] = [dict(r) for r in conn.execute("SELECT * FROM fixed_payslip_events WHERE payslip_id=? ORDER BY id", (sid,))]
        return jsonify({"success": True, "payslip": s})

    @route("/api/fixed/payslips/<int:sid>/ir", ["PUT"], P_FIXED, "fixed_slip_ir")
    def slip_ir(conn, user, sid):
        s = get_slip(conn, sid)
        if s["status"] == ST_CLOSED:
            raise FixedPayrollError("Bulletin clôturé : l'I.R. ne peut plus être modifié", 409)
        raw = body().get("ir_amount")
        if raw is None or str(raw).strip() == "":
            raise FixedPayrollError("Montant de l'I.R. obligatoire (0,00 est accepté)")
        ir = money(raw, "I.R.")
        if ir > s["gross"] + 1e-9:
            raise FixedPayrollError("L'I.R. ne peut pas dépasser le total des gains")

        ded = q2(_d(s["cnss_amount"])) + q2(_d(s["amo_amount"])) + q2(_d(ir))
        net = q2(_d(s["gross"]) - ded)
        conn.execute("UPDATE fixed_payslips SET ir_amount=?, ir_entered_by=?, ir_entered_at=CURRENT_TIMESTAMP, total_deductions=?, "
                     "net_pay=?, status=?, updated_at=CURRENT_TIMESTAMP WHERE id=?",
                     (ir, user, float(ded), float(net), ST_CHECK, sid))
        event(conn, sid, "SAISIE_IR", user, f"I.R. = {ir:.2f} DH (ancien : {s['ir_amount']})")
        log_audit(conn, user, "SET_FIXED_IR", "fixed_payslip", sid, f"{s['full_name']} {s['period']} : I.R. {ir:.2f} DH",
                  old_value=s["ir_amount"], new_value=ir)
        return jsonify({"success": True, "net_pay": float(net), "total_deductions": float(ded)})

    @route("/api/fixed/payslips/<int:sid>/payment_date", ["PUT"], P_FIXED, "fixed_slip_paydate")
    def slip_paydate(conn, user, sid):
        s = get_slip(conn, sid)
        pd = check_date(body().get("payment_date"), "Date de paiement")
        conn.execute("UPDATE fixed_payslips SET payment_date=?, updated_at=CURRENT_TIMESTAMP WHERE id=?", (pd, sid))
        event(conn, sid, "DATE_PAIEMENT", user, f"{s['payment_date']} → {pd}")
        return jsonify({"success": True})

    def check_slip(conn, s):
        issues, warns = [], []
        if s["status"] == ST_CLOSED:
            issues.append("Bulletin déjà clôturé")
        if s["ir_amount"] is None:
            issues.append("I.R. non saisi (saisir 0,00 si aucun impôt)")
        if is_stale(conn, s):
            issues.append("Les données source (fiche, absences ou paramètres) ont changé depuis le calcul : recalculer")
        if s["base_salary"] <= 0:
            warns.append("Salaire de base nul")
        if s["unpaid_days"] > s["day_base"]:
            warns.append("Jours d'absence non rémunérée supérieurs à la base mensuelle : retenue plafonnée au salaire de base")
        if s["hire_date"] and s["hire_date"][:7] > s["period"]:
            warns.append("Date d'embauche postérieure à la période")
        return issues, warns

    @route("/api/fixed/payslips/<int:sid>/check", ["GET"], P_FIXED, "fixed_slip_check")
    def slip_check(conn, user, sid):
        s = get_slip(conn, sid)
        issues, warns = check_slip(conn, s)
        return jsonify({"success": True, "ok": not issues, "issues": issues, "warnings": warns, "payslip": slip_out(conn, s)})

    @route("/api/fixed/payslips/<int:sid>/close", ["POST"], P_FIXED, "fixed_slip_close")
    def slip_close(conn, user, sid):
        conn.commit()
        conn.execute("BEGIN IMMEDIATE")
        s = get_slip(conn, sid)
        issues, _ = check_slip(conn, s)
        if issues:
            raise FixedPayrollError("Clôture impossible : " + " ; ".join(issues), 409)
        cur = conn.execute("UPDATE fixed_payslips SET status='Clôturé', closed_by=?, closed_at=CURRENT_TIMESTAMP, "
                           "updated_at=CURRENT_TIMESTAMP WHERE id=? AND status='À vérifier'", (user, sid))
        if cur.rowcount != 1:
            raise FixedPayrollError("Clôture impossible : statut incompatible", 409)
        event(conn, sid, "CLÔTURE", user, f"Net {s['net_pay']} DH")
        log_audit(conn, user, "CLOSE_FIXED_PAYSLIP", "fixed_payslip", sid, f"{s['full_name']} {s['period']} — net {s['net_pay']} DH")
        return jsonify({"success": True})

    @route("/api/fixed/payslips/<int:sid>/reopen", ["POST"], P_FIXED, "fixed_slip_reopen")
    def slip_reopen(conn, user, sid):
        if session.get("role") != "admin":
            raise FixedPayrollError("La réouverture d'un bulletin clôturé est réservée à l'administrateur", 403)
        reason = norm_text(body().get("reason"), 300)
        if not reason:
            raise FixedPayrollError("Motif de réouverture obligatoire")
        s = get_slip(conn, sid)
        if s["status"] != ST_CLOSED:
            raise FixedPayrollError("Seul un bulletin clôturé peut être rouvert", 409)
        conn.execute("UPDATE fixed_payslips SET status='À vérifier', closed_by=NULL, closed_at=NULL, updated_at=CURRENT_TIMESTAMP "
                     "WHERE id=? AND status='Clôturé'", (sid,))
        event(conn, sid, "RÉOUVERTURE", user, reason)
        log_audit(conn, user, "REOPEN_FIXED_PAYSLIP", "fixed_payslip", sid, f"{s['full_name']} {s['period']} — {reason}")
        return jsonify({"success": True})

    # ── Impression A4 (instantané enregistré uniquement) ──
    @app.route("/fixed_payroll/print", endpoint="fixed_print_period")
    @guard(P_FIXED)
    @api
    def print_period(conn, user):
        period = check_period(request.args.get("period"))
        rows = [dict(r) for r in conn.execute("SELECT * FROM fixed_payslips WHERE period=? ORDER BY full_name", (period,))]
        return Response(render_document(rows, f"Bulletins de paie — {period_label(period)}"), mimetype="text/html")

    @app.route("/fixed_payroll/print/<int:sid>", endpoint="fixed_print_one")
    @guard(P_FIXED)
    @api
    def print_one(conn, user, sid):
        s = get_slip(conn, sid)
        if s["status"] == ST_CLOSED:
            event(conn, sid, "IMPRESSION", user, None)
        return Response(render_document([s], f"Bulletin de paie — {s['full_name']} — {period_label(s['period'])}"),
                        mimetype="text/html")

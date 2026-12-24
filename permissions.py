"""Source UNIQUE de la liste des permissions (37 au total ; 48 en Phase 20) + migration idempotente et réversible.

  VCF (24) : permissions VCF existantes (clés inchangées) ; « Prix » (Phase 17) ;
             « Bon de sortie gratuite » (clé unique `free_issues`, remplace les 5 droits free_issue_* de la Phase 19) ;
             « Masse salariale — Salaire horaire » (`salaries_hourly`, ex-`salaries`) et
             « Masse salariale — Salaire fixe mensuel » (`salaries_fixed`, remplace les 8 droits fixed_* de la Phase 20) :
             deux permissions INDÉPENDANTES, jamais attribuées automatiquement (refus par défaut).
  1      : Administrative System  (permission système, indépendante de PREVA)
  12     : permissions PREVA, toutes indépendantes (refus par défaut, aucune permission « globale »)
"""
import json

VCF_MODULES = [
    "dashboard", "purchase_orders", "sales_orders", "raw_materials", "recipes", "products", "production_orders",
    "delivery_notes", "return_notes", "invoices", "clients", "suppliers",
    "salaries_hourly", "salaries_fixed", "sellers", "expenses", "stock_history", "users", "settlements",
    "sales_recap", "stock_requests", "audit_log", "prices", "free_issues",
]
SALARIES_HOURLY = "salaries_hourly"   # Masse salariale — Salaire horaire (ouvriers payés à l'heure)
SALARIES_FIXED = "salaries_fixed"     # Masse salariale — Salaire fixe mensuel (salariés mensualisés + bulletins)
FREE_ISSUES = "free_issues"           # Bon de sortie gratuite (permission ordinaire, comme les autres modules)
ADMIN_SYSTEM = "admin_system"
# (clé technique, libellé exact, page PREVA associée dans l'interface)
PREVA_PERMS = [
    ("preva_tdb", "Tableau de bord", "preva_tdb"),                       # #23
    ("preva_stock", "Stock PREVA", "preva_dashboard"),                   # #24
    ("preva_bc", "Bon de Commande", "preva_bc"),                         # #25
    ("preva_charges", "Bons de Charge", "preva_charges"),                # #26
    ("preva_ventes", "Ventes CHR", "preva_ventes"),                      # #27
    ("preva_factures", "Factures", "preva_factures"),                    # #28
    ("preva_vendeurs", "Vendeurs", "preva_vendeurs"),                    # #29
    ("preva_etat", "État vendeur & Commissions", "preva_etat"),          # #30
    ("preva_reglements", "Règlements vendeurs", "preva_regl"),           # #31 (clé historique conservée)
    ("preva_prices", "Prix", "preva_prices"),                            # #32
    ("preva_clients", "Clients", "preva_clients"),                        # #33
    ("preva_mov", "Traçabilité", "preva_mov"),                           # #34
]
PREVA_MODULES = [k for k, _, _ in PREVA_PERMS]
ALL_MODULES = VCF_MODULES + [ADMIN_SYSTEM] + PREVA_MODULES
assert len(ALL_MODULES) == 37 and len(set(ALL_MODULES)) == 37

# Libellés visibles (page Utilisateurs/Permissions) des permissions VCF dont le libellé n'est pas dans app.js historique
PERM_LABELS = {
    SALARIES_HOURLY: "Masse salariale — Salaire horaire",
    SALARIES_FIXED: "Masse salariale — Salaire fixe mensuel",
    FREE_ISSUES: "Bon de sortie gratuite",
}

# Modules strictement interdits au rôle worker, quels que soient ses droits accordés (données salariales sensibles incluses)
WORKER_FORBIDDEN_MODULES = {SALARIES_HOURLY, SALARIES_FIXED, "sellers", "expenses", "users", "settlements", ADMIN_SYSTEM}

LEGACY_PREVA_KEY = "preva"  # ancienne permission globale PREVA (remplacée par les 12 permissions indépendantes)

# ── Phase 21 : anciennes clés supprimées (utilisées UNIQUEMENT par la migration, jamais comme mécanisme d'autorisation) ──
LEGACY_SALARIES_KEY = "salaries"      # ancienne « Masse salariale » (ne couvrait que les ouvriers à l'heure) → salaries_hourly
LEGACY_FIXED_KEYS = (                 # 8 droits « salaire fixe » (Phase 20) → salaries_fixed
    "fixed_view", "fixed_edit", "fixed_attendance", "fixed_calc", "fixed_ir", "fixed_validate",
    "fixed_payslip_view", "fixed_params")
LEGACY_FREE_ISSUE_KEYS = (            # 5 droits « bon de sortie gratuite » (Phase 19) → free_issues
    "free_issue_view", "free_issue_create", "free_issue_validate", "free_issue_print", "free_issue_cancel")
LEGACY_P21_KEYS = (LEGACY_SALARIES_KEY,) + LEGACY_FIXED_KEYS + LEGACY_FREE_ISSUE_KEYS
BACKUP_TABLE = "permissions_migration_p21"


def _add(lst, key):
    if key not in lst:
        lst.append(key)


def translate_legacy_permissions(perms):
    """Règle de migration Phase 21 (fonction pure, vérifiable). Retourne (nouvelle_liste, élargissements).

      • salaries                    → salaries_hourly   (l'ancienne clé ne couvrait QUE les ouvriers à l'heure : accès identique)
      • au moins un des 8 fixed_*   → salaries_fixed    (accès identique à la partie « salaire fixe » ; jamais d'accès horaire ajouté)
      • au moins un des 5 free_issue_* → free_issues
      • les anciennes clés sont retirées ; toute autre permission est conservée telle quelle ; aucune permission n'est
        ajoutée à un utilisateur qui n'avait AUCUNE ancienne clé correspondante (refus par défaut).
    « élargissements » = noms des nouvelles permissions qui englobent plus que ce que l'utilisateur possédait (droit partiel
    → droit complet du module) : à relire par l'administrateur.
    """
    new, widened = [], []
    for p in perms:
        if p == LEGACY_SALARIES_KEY:
            _add(new, SALARIES_HOURLY)
        elif p in LEGACY_FIXED_KEYS:
            _add(new, SALARIES_FIXED)
        elif p in LEGACY_FREE_ISSUE_KEYS:
            _add(new, FREE_ISSUES)
        else:
            _add(new, p)
    held_fixed = [p for p in perms if p in LEGACY_FIXED_KEYS]
    if held_fixed and len(set(held_fixed)) < len(LEGACY_FIXED_KEYS):
        widened.append(SALARIES_FIXED)
    held_fi = [p for p in perms if p in LEGACY_FREE_ISSUE_KEYS]
    if held_fi and len(set(held_fi)) < len(LEGACY_FREE_ISSUE_KEYS):
        widened.append(FREE_ISSUES)
    return new, widened


def _ensure_backup_table(conn):
    conn.execute(f"CREATE TABLE IF NOT EXISTS {BACKUP_TABLE} ("
                 "user_id INTEGER PRIMARY KEY, old_permissions TEXT, new_permissions TEXT, widened TEXT, "
                 "migrated_at TEXT DEFAULT CURRENT_TIMESTAMP)")


def migrate_user_permissions(conn):
    """Idempotent. (1) Ancienne clé globale « preva » → 11 permissions PREVA (comportement inchangé, « Règlements vendeurs »
    seulement si déjà détenue). (2) Phase 21 : salaries / fixed_* / free_issue_* → salaries_hourly / salaries_fixed / free_issues
    (voir translate_legacy_permissions). Avant toute modification d'un utilisateur, ses permissions d'origine sont copiées dans
    `permissions_migration_p21` (restauration : rollback_p21). Retourne le nombre d'utilisateurs mis à jour."""
    changed = 0
    _ensure_backup_table(conn)
    for u in conn.execute("SELECT id, role, permissions FROM users").fetchall():
        try:
            perms = json.loads(u["permissions"] or "[]")
            if not isinstance(perms, list):
                perms = []
        except Exception:
            continue  # contenu illisible : on ne touche pas
        new = list(perms)
        if LEGACY_PREVA_KEY in new:  # (le rôle admin a tous les droits par son rôle : sa liste n'est pas touchée)
            new = [p for p in new if p != LEGACY_PREVA_KEY]
            for m in PREVA_MODULES:
                if m != "preva_reglements" and m not in new:
                    new.append(m)
        new, widened = translate_legacy_permissions(new)
        if new != perms:
            conn.execute(f"INSERT OR IGNORE INTO {BACKUP_TABLE} (user_id, old_permissions, new_permissions, widened) VALUES (?,?,?,?)",
                         (u["id"], u["permissions"] or "[]", json.dumps(new), ",".join(widened)))
            conn.execute("UPDATE users SET permissions=? WHERE id=?", (json.dumps(new), u["id"]))
            changed += 1
    return changed


def rollback_p21(conn):
    """Restaure les permissions d'origine des utilisateurs migrés en Phase 21 (à utiliser avec le code de la Phase 20).
    Retourne le nombre d'utilisateurs restaurés. N'efface pas la table de sauvegarde."""
    n = 0
    try:
        rows = conn.execute(f"SELECT user_id, old_permissions FROM {BACKUP_TABLE}").fetchall()
    except Exception:
        return 0
    for r in rows:
        conn.execute("UPDATE users SET permissions=? WHERE id=?", (r["old_permissions"], r["user_id"]))
        n += 1
    return n


def users_needing_migration(conn):
    n = 0
    legacy = {LEGACY_PREVA_KEY} | set(LEGACY_P21_KEYS)
    for u in conn.execute("SELECT role, permissions FROM users").fetchall():
        try:
            perms = json.loads(u["permissions"] or "[]")
        except Exception:
            continue
        if isinstance(perms, list) and legacy & set(perms):
            n += 1
    return n

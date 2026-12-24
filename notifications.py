"""Centre de notifications persistant (VCF + PREVA + système).

Principes
- UNE seule table d'événements `notifications` (diffusion) ; l'état lu/non lu est par utilisateur dans
  `notification_reads` (pas de duplication par utilisateur → compteur et pagination rapides).
- Chaque notification porte `module` = permission requise pour la voir. La visibilité est recalculée à chaque
  requête avec les permissions COURANTES de l'utilisateur (retirer une permission masque aussitôt ses notifications).
- Anti-doublon : (1) événements métier → `dedup_key` UNIQUE ; (2) alertes d'état (stock faible, reste à remettre…)
  → table `notification_alert_state` : une alerte n'est créée qu'à l'entrée dans l'état ; elle ne se recrée que
  si la situation a disparu puis réapparu (ou a changé de niveau : faible → rupture).
- Aucun recalcul à chaque rafraîchissement : la synchronisation des alertes d'état est limitée à 1 fois / 45 s.
"""
import datetime
import json
import threading
import time

PRIORITIES = ("URGENT", "ALERTE", "INFORMATION", "SUCCES", "SYSTEME")
ENVS = ("VCF", "PREVA", "SYSTEME")
MAX_PER_PAGE = 50
SYNC_INTERVAL = 45  # secondes

_sync_lock = threading.Lock()
_last_sync = 0.0

SCHEMA = [
    """CREATE TABLE IF NOT EXISTS notifications (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        type TEXT NOT NULL,
        priority TEXT NOT NULL DEFAULT 'INFORMATION' CHECK(priority IN ('URGENT','ALERTE','INFORMATION','SUCCES','SYSTEME')),
        title TEXT NOT NULL,
        message TEXT,
        module TEXT NOT NULL,
        env TEXT NOT NULL DEFAULT 'VCF' CHECK(env IN ('VCF','PREVA','SYSTEME')),
        entity_type TEXT,
        entity_id INTEGER,
        section TEXT,
        dedup_key TEXT,
        created_by TEXT,
        created_at TEXT DEFAULT CURRENT_TIMESTAMP
    )""",
    "CREATE UNIQUE INDEX IF NOT EXISTS ux_notifications_dedup ON notifications(dedup_key) WHERE dedup_key IS NOT NULL",
    "CREATE INDEX IF NOT EXISTS ix_notifications_module_id ON notifications(module, id DESC)",
    "CREATE INDEX IF NOT EXISTS ix_notifications_created ON notifications(created_at)",
    """CREATE TABLE IF NOT EXISTS notification_reads (
        user_id INTEGER NOT NULL,
        notification_id INTEGER NOT NULL,
        read_at TEXT DEFAULT CURRENT_TIMESTAMP,
        PRIMARY KEY (user_id, notification_id)
    ) WITHOUT ROWID""",
    "CREATE INDEX IF NOT EXISTS ix_notification_reads_notif ON notification_reads(notification_id)",
    """CREATE TABLE IF NOT EXISTS notification_alert_state (
        alert_key TEXT PRIMARY KEY,
        notification_id INTEGER,
        since TEXT DEFAULT CURRENT_TIMESTAMP
    )""",
]


def ensure_schema(conn):
    for stmt in SCHEMA:
        conn.execute(stmt)
    conn.commit()


def ensure_schema_if_missing(conn):
    found = conn.execute("SELECT COUNT(*) FROM sqlite_master WHERE name IN "
                         "('notifications','notification_reads','notification_alert_state')").fetchone()[0]
    if found < 3:
        ensure_schema(conn)


# ───────────── Émission ─────────────
def emit(conn, type_, title, message, module, *, priority="INFORMATION", env="VCF", entity_type=None,
         entity_id=None, section=None, dedup_key=None, user=None):
    """Crée une notification (sans commit : suit la transaction de l'opération métier).
    Ne lève jamais : une notification ratée ne doit pas faire échouer l'opération métier."""
    if priority not in PRIORITIES:
        priority = "INFORMATION"
    if env not in ENVS:
        env = "VCF"
    try:
        cur = conn.execute(
            "INSERT OR IGNORE INTO notifications (type, priority, title, message, module, env, entity_type, entity_id, section, dedup_key, created_by) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?)",
            (type_, priority, title, message, module, env, entity_type, entity_id, section, dedup_key, user))
        return cur.lastrowid if cur.rowcount else None
    except Exception:
        return None


# ───────────── Alertes d'état (sans doublon) ─────────────
def _fmt(v):
    try:
        v = float(v or 0)
    except Exception:
        return str(v)
    return str(int(v)) if v == int(v) else f"{v:.2f}".rstrip("0").rstrip(".")


def _money(v):
    return f"{float(v or 0):,.2f}".replace(",", " ").replace(".", ",") + " DH"


def _collect_alerts(conn):
    """Retourne {alert_key: dict(notification)} pour toutes les situations actuellement anormales.
    N'utilise que les données métier existantes (aucune base parallèle)."""
    alerts = {}

    # VCF — stock faible / rupture (produits finis → « products », matières premières → « raw_materials »)
    for p in conn.execute("SELECT id, name, type, quantity, low_stock_threshold FROM products "
                          "WHERE quantity <= COALESCE(low_stock_threshold, 0)").fetchall():
        out = (p["quantity"] or 0) <= 0
        mod = "raw_materials" if p["type"] == "raw" else "products"
        alerts[f"stock:{p['id']}:{'out' if out else 'low'}"] = dict(
            type="stock_out" if out else "stock_low", priority="URGENT" if out else "ALERTE",
            title="Rupture de stock" if out else "Stock faible", module=mod, env="VCF",
            message=f"Produit : {p['name']}\nStock actuel : {_fmt(p['quantity'])} (seuil {_fmt(p['low_stock_threshold'])})",
            entity_type="product", entity_id=p["id"], section="products" if mod == "products" else "raw_materials")

    # VCF — BL validés et déclarés non encore facturés
    for n in conn.execute("""SELECT dn.id, dn.number, dn.client_name, dn.total FROM delivery_notes dn
                             LEFT JOIN invoices i ON i.delivery_note_id = dn.id
                             WHERE dn.status = 'Validé' AND i.id IS NULL AND dn.declaration = 'Déclaré'""").fetchall():
        alerts[f"bl_nf:{n['id']}"] = dict(
            type="bl_not_invoiced", priority="INFORMATION", title="BL non facturé", module="invoices", env="VCF",
            message=f"{n['number']} — {n['client_name']}\nMontant : {_money(n['total'])}",
            entity_type="delivery_note", entity_id=n["id"], section="delivery_notes")

    # VCF — paiements en retard
    for n in conn.execute("""SELECT dn.id, dn.number, dn.client_name, dn.total, dn.due_date,
                COALESCE((SELECT SUM(st.amount) FROM settlements st WHERE st.delivery_note_id = dn.id), 0) AS paid
                FROM delivery_notes dn
                WHERE dn.status != 'Annulé' AND dn.sale_type = 'À crédit' AND dn.due_date IS NOT NULL AND dn.due_date < ?""",
                          (datetime.date.today().isoformat(),)).fetchall():
        remaining = round(float(n["total"] or 0) - float(n["paid"] or 0), 2)
        if remaining <= 0.01:
            continue
        alerts[f"late:{n['id']}"] = dict(
            type="payment_late", priority="ALERTE", title="Règlement en retard", module="settlements", env="VCF",
            message=f"{n['number']} — {n['client_name']}\nReste : {_money(remaining)} (échéance {n['due_date']})",
            entity_type="delivery_note", entity_id=n["id"], section="settlements")

    # PREVA — stock PREVA faible / épuisé (même seuil que le produit VCF)
    try:
        for p in conn.execute("""SELECT p.id, p.name, s.quantity, p.low_stock_threshold FROM preva_stock s
                                 JOIN products p ON p.id = s.product_id
                                 WHERE p.type = 'finished' AND s.quantity <= COALESCE(p.low_stock_threshold, 0)""").fetchall():
            out = (p["quantity"] or 0) <= 0
            alerts[f"pstock:{p['id']}:{'out' if out else 'low'}"] = dict(
                type="preva_stock_out" if out else "preva_stock_low", priority="URGENT" if out else "ALERTE",
                title="Stock PREVA épuisé" if out else "Stock PREVA faible", module="preva_stock", env="PREVA",
                message=f"Produit : {p['name']}\nStock PREVA : {_fmt(p['quantity'])} (seuil {_fmt(p['low_stock_threshold'])})",
                entity_type="product", entity_id=p["id"], section="preva_dashboard")
    except Exception:
        pass

    # PREVA — vendeurs ayant un montant restant à remettre (même source que l'État des règlements / Tableau de bord)
    try:
        import preva
        data = preva.settlements_data(conn)
        for r in data["rows"]:
            if r.get("etat") in ("À régler", "Partiel") and (r.get("reste") or 0) > 0.01 and r.get("vendeur_id"):
                alerts[f"reste:{r['vendeur_id']}:{r['type']}:{r['etat']}"] = dict(
                    type="preva_reste_a_remettre", priority="ALERTE", title="Montant restant à remettre", module="preva_reglements",
                    env="PREVA", message=f"Vendeur : {r['vendeur']} ({r['type']})\nReste à remettre : {_money(r['reste'])}",
                    entity_type="vendeur", entity_id=r["vendeur_id"], section="preva_regl")
    except Exception:
        pass
    return alerts


def sync_alerts(conn, force=False):
    """Crée les notifications d'état manquantes. Limité à 1 exécution / SYNC_INTERVAL s (sauf force)."""
    global _last_sync
    now = time.time()
    if not force and now - _last_sync < SYNC_INTERVAL:
        return 0
    if not _sync_lock.acquire(blocking=False):
        return 0
    created = 0
    try:
        _last_sync = now
        alerts = _collect_alerts(conn)
        state = {r["alert_key"] for r in conn.execute("SELECT alert_key FROM notification_alert_state").fetchall()}
        for key in set(alerts) - state:
            cur = conn.execute("INSERT OR IGNORE INTO notification_alert_state (alert_key) VALUES (?)", (key,))
            if not cur.rowcount:
                continue  # créé entre-temps par un autre processus
            a = alerts[key]
            nid = emit(conn, a["type"], a["title"], a["message"], a["module"], priority=a["priority"], env=a["env"],
                       entity_type=a["entity_type"], entity_id=a["entity_id"], section=a["section"])
            conn.execute("UPDATE notification_alert_state SET notification_id=? WHERE alert_key=?", (nid, key))
            created += 1
        for key in state - set(alerts):  # situation résolue → une réapparition créera une nouvelle notification
            conn.execute("DELETE FROM notification_alert_state WHERE alert_key=?", (key,))
        conn.commit()
    except Exception:
        conn.rollback()
    finally:
        _sync_lock.release()
    return created


# ───────────── Lecture (visibilité = permissions) ─────────────
def allowed_modules(role, perms, forbidden_for_worker=()):
    """None = tout (admin). Sinon liste des modules visibles."""
    if role == "admin":
        return None
    s = set(perms or [])
    if role == "worker":
        s -= set(forbidden_for_worker)
    return sorted(s)


def _base(allowed, user_id, user_created):
    where, args = [], []
    if allowed is not None:
        if not allowed:
            where.append("0")
        else:
            where.append("n.module IN (%s)" % ",".join("?" * len(allowed)))
            args += list(allowed)
    if user_created:
        where.append("n.created_at >= ?")
        args.append(user_created)
    return where, args


def unread_count(conn, user_id, allowed, user_created=None):
    where, args = _base(allowed, user_id, user_created)
    sql = ("SELECT COUNT(*) FROM notifications n WHERE " + " AND ".join(where or ["1=1"]) +
           " AND NOT EXISTS (SELECT 1 FROM notification_reads r WHERE r.notification_id=n.id AND r.user_id=?)")
    return conn.execute(sql, args + [user_id]).fetchone()[0]


def _period_bounds(period, start, end):
    today = datetime.date.today()
    if period == "today":
        return today.isoformat(), today.isoformat()
    if period == "week":
        return (today - datetime.timedelta(days=6)).isoformat(), today.isoformat()
    if period == "month":
        return today.replace(day=1).isoformat(), today.isoformat()
    if period == "custom":
        return (start or None), (end or None)
    return None, None


def list_notifications(conn, user_id, allowed, user_created=None, *, page=1, per_page=20, status="all", q="",
                       type_="", priority="", env="", module="", period="", start="", end=""):
    per_page = max(1, min(int(per_page or 20), MAX_PER_PAGE))
    page = max(1, int(page or 1))
    where, args = _base(allowed, user_id, user_created)
    if priority in PRIORITIES:
        where.append("n.priority=?"); args.append(priority)
    if env in ENVS:
        where.append("n.env=?"); args.append(env)
    if type_:
        where.append("n.type=?"); args.append(type_)
    if module:
        where.append("n.module=?"); args.append(module)
    ps, pe = _period_bounds(period, start, end)
    if ps:
        where.append("date(n.created_at) >= ?"); args.append(ps)
    if pe:
        where.append("date(n.created_at) <= ?"); args.append(pe)
    if q:
        like = "%" + q.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
        where.append("(n.title LIKE ? ESCAPE '\\' OR n.message LIKE ? ESCAPE '\\')"); args += [like, like]
    read_join = "LEFT JOIN notification_reads r ON r.notification_id=n.id AND r.user_id=?"
    if status == "unread":
        where.append("r.notification_id IS NULL")
    elif status == "read":
        where.append("r.notification_id IS NOT NULL")
    w = " AND ".join(where or ["1=1"])
    total = conn.execute(f"SELECT COUNT(*) FROM notifications n {read_join} WHERE {w}", [user_id] + args).fetchone()[0]
    rows = conn.execute(
        f"SELECT n.*, (r.notification_id IS NOT NULL) AS is_read, r.read_at FROM notifications n {read_join} "
        f"WHERE {w} ORDER BY n.id DESC LIMIT ? OFFSET ?", [user_id] + args + [per_page + 1, (page - 1) * per_page]).fetchall()
    has_more = len(rows) > per_page
    return [dict(r) for r in rows[:per_page]], total, has_more


def get_visible(conn, nid, allowed, user_created=None):
    where, args = _base(allowed, None, user_created)
    r = conn.execute("SELECT n.* FROM notifications n WHERE n.id=? AND " + " AND ".join(where or ["1=1"]), [nid] + args).fetchone()
    return dict(r) if r else None


def mark_read(conn, user_id, nid):
    conn.execute("INSERT OR IGNORE INTO notification_reads (user_id, notification_id) VALUES (?,?)", (user_id, nid))


def mark_unread(conn, user_id, nid):
    conn.execute("DELETE FROM notification_reads WHERE user_id=? AND notification_id=?", (user_id, nid))


def mark_all_read(conn, user_id, allowed, user_created=None):
    where, args = _base(allowed, user_id, user_created)
    cur = conn.execute(
        "INSERT OR IGNORE INTO notification_reads (user_id, notification_id) SELECT ?, n.id FROM notifications n WHERE " +
        " AND ".join(where or ["1=1"]), [user_id] + args)
    return cur.rowcount


def facets(conn, allowed, user_created=None):
    """Valeurs de filtres réellement présentes (et visibles) : types et modules."""
    where, args = _base(allowed, None, user_created)
    w = " AND ".join(where or ["1=1"])
    types = [r[0] for r in conn.execute(f"SELECT DISTINCT n.type FROM notifications n WHERE {w} ORDER BY 1", args)]
    modules = [r[0] for r in conn.execute(f"SELECT DISTINCT n.module FROM notifications n WHERE {w} ORDER BY 1", args)]
    return types, modules

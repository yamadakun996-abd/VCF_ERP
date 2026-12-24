from flask import Flask, render_template, request, jsonify, session, redirect, url_for, g
from werkzeug.security import generate_password_hash, check_password_hash
from database import get_db_connection as _raw_get_db_connection, init_db
from functools import wraps
import datetime
from units import convert as unit_convert, UnitError, fmt_qty, unit_info
import os
import math
import json as _json
try:
    from dotenv import load_dotenv
    load_dotenv()
except ImportError:
    pass

def _get_or_create_secret_key():
    """Utilise SECRET_KEY si définie dans l'environnement (recommandé en production).
    Sinon, génère une clé aléatoire et la persiste dans un fichier local (hors du code
    source, donc jamais commit/partagée) afin que les sessions restent valides entre
    redémarrages du serveur."""
    env_key = os.environ.get("SECRET_KEY")
    if env_key:
        return env_key
    key_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), ".secret_key")
    if os.path.exists(key_path):
        with open(key_path, "r") as f:
            return f.read().strip()
    import secrets
    new_key = secrets.token_hex(32)
    with open(key_path, "w") as f:
        f.write(new_key)
    print("ℹ️  SECRET_KEY générée automatiquement et sauvegardée dans .secret_key")
    print("   (définissez SECRET_KEY dans l'environnement pour un déploiement en production)")
    return new_key


app = Flask(__name__)
app.secret_key = _get_or_create_secret_key()

# Cookies de session : SESSION_COOKIE_SECURE désactivé par défaut car l'app tourne en HTTP
# sur le réseau local (activer SESSION_COOKIE_SECURE=1 dans l'environnement si un jour
# l'app est servie en HTTPS). SameSite=Lax et HttpOnly sont toujours actifs.
app.config["SESSION_COOKIE_HTTPONLY"] = True
app.config["SESSION_COOKIE_SAMESITE"] = "Lax"
app.config["SESSION_COOKIE_SECURE"] = os.environ.get("SESSION_COOKIE_SECURE", "0") == "1"

# ─────────────────────────────────────────────
# PHASE 1 / §3 : filet de sécurité transactionnel
# ─────────────────────────────────────────────
# get_db_connection() reste l'API utilisée partout dans le fichier (aucun appelant ne
# change), mais chaque connexion ouverte pendant une requête est maintenant enregistrée.
# En fin de requête (teardown_request), toute connexion encore ouverte est explicitement
# rollback (si la requête s'est terminée par une exception non gérée) puis fermée. Cela
# garantit qu'aucune écriture partielle ne peut jamais être laissée en suspens (exception
# en cours de traitement, timeout, etc.) même dans les routes qui ne géraient pas encore
# leur propre try/except/rollback, sans avoir à réécrire chaque fonction individuellement.
def get_db_connection():
    conn = _raw_get_db_connection()
    try:
        g.setdefault("_open_db_conns", []).append(conn)
    except RuntimeError:
        pass  # hors contexte de requête (scripts, tests directs) : comportement inchangé
    return conn


@app.teardown_request
def _cleanup_db_connections(exc):
    conns = getattr(g, "_open_db_conns", None) or []
    for conn in conns:
        try:
            if exc is not None:
                conn.rollback()
        except Exception:
            pass
        try:
            conn.close()
        except Exception:
            pass


# ─────────────────────────────────────────────
# PHASE 3C / §20 : applique réellement la révocation de session décidée par un admin.
# Le cookie de session Flask reste valide côté navigateur tant qu'il n'expire pas ; ce hook
# vérifie donc à chaque requête authentifiée que la session correspondante n'a pas été
# marquée "revoked" en base, et met à jour last_activity pour la liste "Sessions actives".
# ─────────────────────────────────────────────
@app.before_request
def _enforce_session_revocation():
    if "user_id" not in session or "_session_token" not in session:
        return None
    if not request.path.startswith("/api/"):
        return None
    if request.path in ("/api/login", "/api/logout", "/api/login/2fa"):
        return None
    try:
        conn = get_db_connection()
        row = conn.execute("SELECT revoked FROM active_sessions WHERE session_token = ?",
                            (session["_session_token"],)).fetchone()
        if row is None or row["revoked"]:
            session.clear()
            return jsonify({"success": False, "error": "Session déconnectée par un administrateur"}), 401
        conn.execute("UPDATE active_sessions SET last_activity = CURRENT_TIMESTAMP WHERE session_token = ?",
                     (session["_session_token"],))
        conn.commit()
        # Permissions toujours à jour : un retrait/ajout de permission (ou la migration vers les 34 permissions)
        # s'applique immédiatement, sans attendre une reconnexion (le backend reste l'autorité de sécurité).
        urow = conn.execute("SELECT role, permissions FROM users WHERE id = ?", (session["user_id"],)).fetchone()
        if urow is None:
            session.clear()
            return jsonify({"success": False, "error": "Compte introuvable"}), 401
        if session.get("role") != urow["role"]:
            session["role"] = urow["role"]
        if session.get("permissions") != (urow["permissions"] or "[]"):
            session["permissions"] = urow["permissions"] or "[]"
    except Exception:
        pass  # ne jamais bloquer une requête légitime à cause d'un souci de tracking annexe
    return None


# ─────────────────────────────────────────────
# PHASE 1 / §4 : idempotence côté serveur (en plus du anti-doublon déjà présent côté client
# dans app.js). Défense en profondeur : le frontend peut fournir un en-tête
# "Idempotency-Key" (ou un champ JSON "idempotency_key") généré une seule fois au moment de
# l'action utilisateur. Si la même clé est rejouée sur le même endpoint (retry réseau,
# refresh, nouvel onglet), la réponse déjà produite est renvoyée telle quelle. Sans clé
# fournie, le comportement est strictement inchangé.
# ─────────────────────────────────────────────
def idempotent(f):
    @wraps(f)
    def wrapper(*args, **kwargs):
        key = request.headers.get("Idempotency-Key")
        if not key:
            try:
                body = request.get_json(silent=True) or {}
                key = body.get("idempotency_key")
            except Exception:
                key = None
        if not key:
            return f(*args, **kwargs)

        endpoint = request.endpoint or f.__name__
        conn = get_db_connection()
        cached = conn.execute(
            "SELECT status_code, response_body FROM idempotency_keys WHERE idem_key=? AND endpoint=?",
            (key, endpoint)
        ).fetchone()
        if cached:
            return jsonify(_json.loads(cached["response_body"])), cached["status_code"]

        response = f(*args, **kwargs)
        if isinstance(response, tuple):
            resp_obj, status_code = response[0], response[1]
        else:
            resp_obj, status_code = response, 200

        if status_code < 500:
            try:
                payload = resp_obj.get_json()
                conn2 = get_db_connection()
                conn2.execute(
                    "INSERT OR IGNORE INTO idempotency_keys (idem_key, endpoint, username, status_code, response_body) VALUES (?, ?, ?, ?, ?)",
                    (key, endpoint, session.get("username"), status_code, _json.dumps(payload))
                )
                conn2.commit()
            except Exception:
                pass
        return response
    return wrapper

# ─────────────────────────────────────────────
# Protection anti brute-force sur /api/login : verrouillage temporaire après plusieurs
# échecs consécutifs pour le même identifiant. Stockage en mémoire (suffisant pour une
# app mono-process sur réseau local ; à remplacer par un store partagé en cas de scaling).
# ─────────────────────────────────────────────
LOGIN_MAX_ATTEMPTS = 5
LOGIN_LOCKOUT_SECONDS = 15 * 60
_login_failures = {}  # username -> {"count": int, "locked_until": datetime|None}


def _is_locked_out(username):
    entry = _login_failures.get(username)
    if not entry or not entry.get("locked_until"):
        return False, 0
    remaining = (entry["locked_until"] - datetime.datetime.utcnow()).total_seconds()
    if remaining <= 0:
        _login_failures.pop(username, None)
        return False, 0
    return True, int(remaining)


def _register_login_failure(username):
    entry = _login_failures.setdefault(username, {"count": 0, "locked_until": None})
    entry["count"] += 1
    if entry["count"] >= LOGIN_MAX_ATTEMPTS:
        entry["locked_until"] = datetime.datetime.utcnow() + datetime.timedelta(seconds=LOGIN_LOCKOUT_SECONDS)


def _clear_login_failures(username):
    _login_failures.pop(username, None)


# ─────────────────────────────────────────────
# Gestion d'erreurs : garantir des réponses JSON pour toutes les routes /api/*
# (au lieu de pages HTML d'erreur qui cassaient le parsing JSON du frontend)
# ─────────────────────────────────────────────
@app.errorhandler(404)
def handle_404(e):
    if request.path.startswith("/api/"):
        return jsonify({"success": False, "error": "Ressource introuvable"}), 404
    return e


@app.errorhandler(405)
def handle_405(e):
    if request.path.startswith("/api/"):
        return jsonify({"success": False, "error": "Méthode non autorisée"}), 405
    return e


@app.errorhandler(500)
def handle_500(e):
    if request.path.startswith("/api/"):
        return jsonify({"success": False, "error": "Erreur interne du serveur"}), 500
    return e


@app.errorhandler(Exception)
def handle_unexpected_error(e):
    from werkzeug.exceptions import HTTPException
    if isinstance(e, HTTPException):
        if request.path.startswith("/api/"):
            return jsonify({"success": False, "error": e.description or str(e)}), e.code
        return e
    if request.path.startswith("/api/"):
        app.logger.exception("Erreur non gérée sur %s", request.path)
        return jsonify({"success": False, "error": "Erreur interne du serveur : " + str(e)}), 500
    raise e

# ─────────────────────────────────────────────
# PHASE 3C / §22 : journalisation serveur structurée (jamais de mot de passe/secret/token)
# ─────────────────────────────────────────────
import logging
from logging.handlers import RotatingFileHandler
import re as _re

_LOGS_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "logs")
os.makedirs(_LOGS_DIR, exist_ok=True)

_SENSITIVE_PATTERN = _re.compile(r'("?password"?\s*[:=]\s*")[^"]*(")|("?secret_key"?\s*[:=]\s*")[^"]*(")|("?token"?\s*[:=]\s*")[^"]*(")', _re.IGNORECASE)


def _redact(msg):
    try:
        return _SENSITIVE_PATTERN.sub(lambda m: (m.group(1) or m.group(3) or m.group(5)) + "***" + (m.group(2) or m.group(4) or m.group(6)), str(msg))
    except Exception:
        return str(msg)


class _RedactingFormatter(logging.Formatter):
    def format(self, record):
        record.msg = _redact(record.msg)
        return super().format(record)


_log_formatter = _RedactingFormatter("%(asctime)s [%(levelname)s] %(message)s")

_app_handler = RotatingFileHandler(os.path.join(_LOGS_DIR, "app.log"), maxBytes=5_000_000, backupCount=5, encoding="utf-8")
_app_handler.setLevel(logging.INFO)
_app_handler.setFormatter(_log_formatter)

_error_handler = RotatingFileHandler(os.path.join(_LOGS_DIR, "errors.log"), maxBytes=5_000_000, backupCount=5, encoding="utf-8")
_error_handler.setLevel(logging.ERROR)
_error_handler.setFormatter(_log_formatter)

app.logger.setLevel(logging.INFO)
app.logger.addHandler(_app_handler)
app.logger.addHandler(_error_handler)


@app.after_request
def _log_request(response):
    try:
        if request.path.startswith("/api/") and response.status_code >= 400:
            app.logger.info("%s %s -> %s (user=%s)", request.method, request.path, response.status_code,
                             session.get("username", "-"))
    except Exception:
        pass
    return response


# ─────────────────────────────────────────────
# PHASE 3C / §16 : backup automatique réellement planifié (la fonction existait déjà dans
# database.py mais n'était jamais appelée nulle part — corrigé ici avec un thread daemon qui
# tourne en arrière-plan, sans bloquer le serveur ni modifier le comportement des requêtes).
# ─────────────────────────────────────────────
import threading
import time as _time

_BACKUP_INTERVAL_HOURS = int(os.environ.get("BACKUP_INTERVAL_HOURS", "24"))


def _backup_scheduler_loop():
    from database import backup_database
    while True:
        try:
            backup_database()
        except Exception as e:
            app.logger.error("Échec du backup planifié : %s", e)
        _time.sleep(max(_BACKUP_INTERVAL_HOURS, 1) * 3600)


def _start_backup_scheduler():
    if os.environ.get("DISABLE_AUTO_BACKUP") == "1":
        return
    t = threading.Thread(target=_backup_scheduler_loop, daemon=True, name="backup-scheduler")
    t.start()


# NOTE : le scheduler n'est démarré qu'au lancement réel du serveur (voir bloc "Lancement"
# en bas de fichier et serve_production.py), jamais à la simple importation du module — cela
# évite de déclencher un backup réel en arrière-plan pendant les tests automatisés qui
# importent app.py sans lancer de serveur.


COMPANY_INFO = {
    "name": "Vinaigrerie Continentale de Fès",
    "address": "55 AV Wafae Q.I. Bensouda - Fès - Maroc",
    "phone": "0600000000",
    "email": "contact@example.com",
    "capital": "6.201.500,00 DHS",
    "rc": "52833",
    "cnss": "0000000",
    "if_": "20790677",
    "tp": "13439737",
    "ice": "000000000000000",
}


# ─────────────────────────────────────────────
# Auth helpers
# ─────────────────────────────────────────────
def login_required(f):
    @wraps(f)
    def wrapper(*args, **kwargs):
        if "user_id" not in session:
            return jsonify({"success": False, "error": "Non authentifié"}), 401
        return f(*args, **kwargs)
    return wrapper


def admin_required(f):
    @wraps(f)
    def wrapper(*args, **kwargs):
        if "user_id" not in session:
            return jsonify({"success": False, "error": "Non authentifié"}), 401
        if session.get("role") != "admin":
            return jsonify({"success": False, "error": "Accès réservé à l'administrateur"}), 403
        return f(*args, **kwargs)
    return wrapper


# ─────────────────────────────────────────────
# Système de permissions par module (3 rôles)
# ─────────────────────────────────────────────
import pricing as _pricing
from permissions import ALL_MODULES, WORKER_FORBIDDEN_MODULES, ADMIN_SYSTEM, PREVA_MODULES, SALARIES_HOURLY  # 37 permissions (source unique)
import notifications as _notif
# Les modules interdits au rôle worker (données financières sensibles + Administrative System) sont définis dans permissions.py


def get_permissions():
    import json
    try:
        return json.loads(session.get("permissions") or "[]")
    except Exception:
        return []


def has_module_access(module):
    role = session.get("role")
    if role == "admin":
        return True
    if role == "worker" and module in WORKER_FORBIDDEN_MODULES:
        return False
    return module in get_permissions()


def module_required(module):
    """Autorise si admin, ou si administration/worker a ce module dans ses permissions."""
    def decorator(f):
        @wraps(f)
        def wrapper(*args, **kwargs):
            if "user_id" not in session:
                return jsonify({"success": False, "error": "Non authentifié"}), 401
            if not has_module_access(module):
                return jsonify({"success": False, "error": "Accès à ce module non autorisé"}), 403
            return f(*args, **kwargs)
        return wrapper
    return decorator


def module_any_required(*modules):
    """Autorise si admin, ou si l'utilisateur possède AU MOINS UNE des permissions listées (lecture de référentiel
    partagé entre plusieurs modules PREVA, ex. liste des vendeurs pour Ventes CHR ou Règlements)."""
    def decorator(f):
        @wraps(f)
        def wrapper(*args, **kwargs):
            if "user_id" not in session:
                return jsonify({"success": False, "error": "Non authentifié"}), 401
            if not any(has_module_access(m) for m in modules):
                return jsonify({"success": False, "error": "Accès à ce module non autorisé"}), 403
            return f(*args, **kwargs)
        return wrapper
    return decorator


def admin_system_required(f):
    """Fonctions d'administration système (sauvegardes, contrôle d'intégrité, sessions, clôtures) :
    rôle admin OU permission #22 « Administrative System ». N'accorde AUCUNE permission métier."""
    @wraps(f)
    def wrapper(*args, **kwargs):
        if "user_id" not in session:
            return jsonify({"success": False, "error": "Non authentifié"}), 401
        if not has_module_access(ADMIN_SYSTEM):
            return jsonify({"success": False, "error": "Accès réservé à l'administration système"}), 403
        return f(*args, **kwargs)
    return wrapper


def module_full_access_check(module):
    """Version fonction (pas décorateur) : True si admin, ou administration avec ce module."""
    role = session.get("role")
    if role == "admin":
        return True
    if role == "administration" and module in get_permissions():
        return True
    return False


def module_full_access_required(module):
    """Autorise l'écriture (créer/modifier/supprimer) si admin, ou administration avec ce module.
    Le rôle worker est TOUJOURS exclu de cette écriture complète (accès restreint géré séparément)."""
    def decorator(f):
        @wraps(f)
        def wrapper(*args, **kwargs):
            if "user_id" not in session:
                return jsonify({"success": False, "error": "Non authentifié"}), 401
            role = session.get("role")
            if role == "admin":
                return f(*args, **kwargs)
            if role == "administration" and module in get_permissions():
                return f(*args, **kwargs)
            return jsonify({"success": False, "error": "Action non autorisée pour votre rôle"}), 403
        return wrapper
    return decorator


# ─────────────────────────────────────────────
# Phase 4 — Partie 3 : Consultation de référence, découplée de la Gestion complète
# ─────────────────────────────────────────────
# Référentiels concernés : Clients, Fournisseurs, Produits, Matières premières, Recettes.
# Un utilisateur authentifié peut toujours lire ces listes minimales (listes déroulantes,
# recherche, sélection dans un autre module comme Bon de Commande / Bon de Livraison), même
# s'il n'a pas la permission de "Gestion complète" (créer/modifier/supprimer/importer/exporter)
# du module correspondant. Seules les interdictions strictes déjà appliquées au rôle worker
# (WORKER_FORBIDDEN_MODULES : données financières sensibles) restent bloquantes ici aussi.
REFERENCE_MODULES = {"clients", "suppliers", "products", "raw_materials", "recipes"}


def has_reference_access(module):
    role = session.get("role")
    if role == "admin":
        return True
    if role == "worker" and module in WORKER_FORBIDDEN_MODULES:
        return False
    return True


def reference_required(module):
    """Décorateur pour les endpoints GET de type référentiel : lecture minimale nécessaire aux
    listes déroulantes/sélecteurs d'autres modules, découplée de la permission de Gestion complète
    du module (voir has_reference_access). N'autorise jamais l'écriture — les routes POST/PUT/DELETE
    restent protégées par module_required / module_full_access_required comme avant."""
    def decorator(f):
        @wraps(f)
        def wrapper(*args, **kwargs):
            if "user_id" not in session:
                return jsonify({"success": False, "error": "Non authentifié"}), 401
            if not has_reference_access(module):
                return jsonify({"success": False, "error": "Accès à ce module non autorisé"}), 403
            return f(*args, **kwargs)
        return wrapper
    return decorator


def next_number(conn, table, prefix):
    year = datetime.datetime.now().strftime("%y")
    like = f"{prefix}{year}/%"
    row = conn.execute(f"SELECT COUNT(*) as c FROM {table} WHERE number LIKE ?", (like,)).fetchone()
    seq = row["c"] + 1
    return f"{prefix}{year}/{seq:03d}"


def log_movement(conn, product_id, product_code, product_name, mtype, quantity, reason, user, qty_before=None, qty_after=None):
    conn.execute("""
        INSERT INTO stock_movements (product_id, product_code, product_name, type, quantity, reason, created_by, quantity_before, quantity_after)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
    """, (product_id, product_code, product_name, mtype, quantity, reason, user, qty_before, qty_after))


def log_audit(conn, username, action, entity_type, entity_id=None, details=None,
              old_value=None, new_value=None, result="success"):
    """Enregistre une entrée dans le journal d'audit générique (qui a fait quoi, quand).
    old_value/new_value sont optionnels : à fournir pour les changements de valeur sensible
    (taux horaire, commission, stock ajusté manuellement, etc.) afin de tracer précisément
    "8 DH → 10 DH" plutôt qu'une simple phrase libre."""
    conn.execute(
        "INSERT INTO audit_log (username, action, entity_type, entity_id, details, old_value, new_value, result) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        (username, action, entity_type, entity_id, details,
         str(old_value) if old_value is not None else None,
         str(new_value) if new_value is not None else None,
         result),
    )


def validate_positive(value, field_name):
    try:
        v = float(value)
    except (TypeError, ValueError):
        return f"{field_name} doit être un nombre valide"
    if v < 0:
        return f"{field_name} ne peut pas être négatif"
    return None


def validate_product_payload(data, is_new=True):
    if not (data.get("name") or "").strip():
        return "Le nom du produit ne peut pas être vide"
    if not (data.get("product_code") or "").strip():
        return "Le code produit ne peut pas être vide"
    err = validate_positive(data.get("quantity", 0), "La quantité")
    if err:
        return err
    err = validate_positive(data.get("unit_price", 0), "Le prix unitaire")
    if err:
        return err
    err = validate_positive(data.get("purchase_price", 0), "Le prix d'achat")
    if err:
        return err
    return None


# ─────────────────────────────────────────────
# Pages
# ─────────────────────────────────────────────
@app.route("/")
def root():
    if "user_id" in session:
        return redirect(url_for("app_page"))
    return redirect(url_for("login_page"))


@app.route("/login")
def login_page():
    return render_template("login.html")


@app.route("/app")
def app_page():
    if "user_id" not in session:
        return redirect(url_for("login_page"))
    return render_template("index.html")


# ─────────────────────────────────────────────
# Auth API
# ─────────────────────────────────────────────
def _complete_login(user):
    """Finalise une connexion (session Flask + enregistrement dans active_sessions).
    Appelée directement pour un compte sans 2FA, ou après validation du code TOTP/recovery
    pour un compte admin protégé par 2FA."""
    import secrets as _secrets
    session["user_id"] = user["id"]
    session["username"] = user["username"]
    session["role"] = user["role"]
    session["permissions"] = user["permissions"] or "[]"
    session_token = _secrets.token_hex(16)
    session["_session_token"] = session_token
    conn2 = get_db_connection()
    conn2.execute(
        "INSERT INTO active_sessions (session_token, user_id, username, ip_address, user_agent) VALUES (?, ?, ?, ?, ?)",
        (session_token, user["id"], user["username"], request.remote_addr, (request.user_agent.string or "")[:255])
    )
    conn2.commit()
    conn2.close()
    import json
    perms = json.loads(user["permissions"] or "[]") if user["role"] != "admin" else ALL_MODULES
    must_change = bool(user["must_change_password"]) if "must_change_password" in user.keys() else False
    return jsonify({
        "success": True, "role": user["role"], "username": user["username"], "permissions": perms,
        "must_change_password": must_change,
    })


@app.route("/api/login", methods=["POST"])
def api_login():
    data = request.get_json(force=True)
    username = (data.get("username") or "").strip()
    password = data.get("password") or ""

    locked, remaining = _is_locked_out(username)
    if locked:
        minutes = max(1, remaining // 60)
        return jsonify({"success": False, "error": f"Trop de tentatives échouées. Réessayez dans {minutes} minute(s)."}), 429

    conn = get_db_connection()
    user = conn.execute("SELECT * FROM users WHERE username = ?", (username,)).fetchone()
    conn.close()
    if not user or not check_password_hash(user["password_hash"], password):
        _register_login_failure(username)
        return jsonify({"success": False, "error": "Identifiant ou mot de passe incorrect"})
    _clear_login_failures(username)

    # PHASE 3C / §21 : un compte admin avec 2FA activé ne complète pas la connexion tout de
    # suite — il faut d'abord valider un code TOTP (ou un code de récupération) via
    # /api/login/2fa. On ne pose ici qu'un état de session "en attente", minimal, qui
    # n'accorde aucun accès tant que le second facteur n'est pas validé.
    if user["role"] == "admin" and user["totp_enabled"]:
        session.clear()
        session["_pending_2fa_user_id"] = user["id"]
        return jsonify({"success": True, "require_2fa": True})

    return _complete_login(user)


@app.route("/api/login/2fa", methods=["POST"])
def api_login_2fa():
    pending_id = session.get("_pending_2fa_user_id")
    if not pending_id:
        return jsonify({"success": False, "error": "Aucune connexion en attente de validation 2FA"}), 400
    data = request.get_json(force=True)
    code = (data.get("code") or "").strip().replace(" ", "")

    conn = get_db_connection()
    user = conn.execute("SELECT * FROM users WHERE id = ?", (pending_id,)).fetchone()
    conn.close()
    if not user or not user["totp_enabled"]:
        session.clear()
        return jsonify({"success": False, "error": "Session de connexion invalide"}), 400

    import pyotp
    totp = pyotp.TOTP(user["totp_secret"])
    if totp.verify(code, valid_window=1):
        session.pop("_pending_2fa_user_id", None)
        return _complete_login(user)

    # Sinon, tenter un code de récupération à usage unique
    import json as _json2
    recovery_codes = _json2.loads(user["totp_recovery_codes"] or "[]")
    for i, hashed in enumerate(recovery_codes):
        if check_password_hash(hashed, code):
            recovery_codes.pop(i)
            conn = get_db_connection()
            conn.execute("UPDATE users SET totp_recovery_codes = ? WHERE id = ?",
                         (_json2.dumps(recovery_codes), user["id"]))
            log_audit(conn, user["username"], "USE_2FA_RECOVERY_CODE", "user", user["id"],
                      details="Connexion via code de récupération 2FA (code consommé)")
            conn.commit()
            conn.close()
            session.pop("_pending_2fa_user_id", None)
            return _complete_login(user)

    _register_login_failure(user["username"])
    return jsonify({"success": False, "error": "Code invalide"}), 401


@app.route("/api/logout", methods=["POST"])
def api_logout():
    token = session.get("_session_token")
    if token:
        try:
            conn = get_db_connection()
            conn.execute("UPDATE active_sessions SET revoked = 1, revoked_at = CURRENT_TIMESTAMP WHERE session_token = ?", (token,))
            conn.commit()
            conn.close()
        except Exception:
            pass
    session.clear()
    return jsonify({"success": True})


@app.route("/api/me")
@login_required
def api_me():
    import json
    perms = ALL_MODULES if session.get("role") == "admin" else json.loads(session.get("permissions") or "[]")
    conn = get_db_connection()
    user = conn.execute("SELECT must_change_password FROM users WHERE id = ?", (session.get("user_id"),)).fetchone()
    conn.close()
    must_change = bool(user["must_change_password"]) if user else False
    return jsonify({
        "success": True, "username": session.get("username"), "role": session.get("role"), "permissions": perms,
        "must_change_password": must_change,
    })


@app.route("/api/change_password", methods=["POST"])
@login_required
def api_change_password():
    data = request.get_json(force=True)
    new_password = data.get("new_password") or ""
    if len(new_password) < 6:
        return jsonify({"success": False, "error": "Le mot de passe doit contenir au moins 6 caractères"}), 400
    conn = get_db_connection()
    conn.execute("UPDATE users SET password_hash=?, must_change_password=0 WHERE id=?",
                 (generate_password_hash(new_password), session.get("user_id")))
    conn.commit()
    conn.close()
    return jsonify({"success": True})


# ─────────────────────────────────────────────
# PHASE 3C / §21 : 2FA (TOTP) réservée aux comptes Admin — jamais imposée aux autres rôles.
# Flux : setup (génère un secret temporaire + QR) -> enable (valide un premier code, active
# réellement, génère les codes de récupération) -> disable (nécessite le mot de passe actuel).
# Le secret et les codes de récupération ne sont jamais journalisés en clair (cf. _redact()).
# ─────────────────────────────────────────────
@app.route("/api/2fa/setup", methods=["POST"])
@admin_required
def setup_2fa():
    import pyotp
    conn = get_db_connection()
    user = conn.execute("SELECT * FROM users WHERE id = ?", (session["user_id"],)).fetchone()
    if user["totp_enabled"]:
        conn.close()
        return jsonify({"success": False, "error": "La 2FA est déjà activée sur ce compte. Désactivez-la d'abord pour la reconfigurer."}), 400

    secret = pyotp.random_base32()
    # Stocké mais pas encore "activé" : totp_enabled reste à 0 tant que /enable n'a pas
    # validé un premier code, pour éviter qu'un compte se retrouve verrouillé par un secret
    # mal scanné.
    conn.execute("UPDATE users SET totp_secret = ? WHERE id = ?", (secret, user["id"]))
    conn.commit()
    conn.close()

    uri = pyotp.totp.TOTP(secret).provisioning_uri(name=user["username"], issuer_name="VCF Usin10")

    import qrcode, io, base64
    img = qrcode.make(uri)
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    qr_b64 = base64.b64encode(buf.getvalue()).decode("ascii")

    return jsonify({"success": True, "secret": secret, "qr_code_png_base64": qr_b64, "otpauth_uri": uri})


@app.route("/api/2fa/enable", methods=["POST"])
@admin_required
def enable_2fa():
    import pyotp, secrets as _secrets, json as _json3
    data = request.get_json(force=True)
    code = (data.get("code") or "").strip().replace(" ", "")

    conn = get_db_connection()
    user = conn.execute("SELECT * FROM users WHERE id = ?", (session["user_id"],)).fetchone()
    if not user["totp_secret"]:
        conn.close()
        return jsonify({"success": False, "error": "Aucune configuration 2FA en attente — lancez d'abord /2fa/setup"}), 400

    totp = pyotp.TOTP(user["totp_secret"])
    if not totp.verify(code, valid_window=1):
        conn.close()
        return jsonify({"success": False, "error": "Code invalide"}), 400

    # Génère 8 codes de récupération à usage unique, retournés UNE SEULE FOIS en clair ;
    # seule leur empreinte (hash) est conservée en base, comme pour les mots de passe.
    plain_codes = ["-".join([_secrets.token_hex(2), _secrets.token_hex(2)]) for _ in range(8)]
    hashed_codes = [generate_password_hash(c) for c in plain_codes]

    conn.execute("UPDATE users SET totp_enabled = 1, totp_recovery_codes = ? WHERE id = ?",
                 (_json3.dumps(hashed_codes), user["id"]))
    log_audit(conn, session.get("username"), "ENABLE_2FA", "user", user["id"], details="2FA activée sur ce compte admin")
    conn.commit()
    conn.close()
    return jsonify({"success": True, "recovery_codes": plain_codes})


@app.route("/api/2fa/disable", methods=["POST"])
@admin_required
def disable_2fa():
    data = request.get_json(force=True)
    password = data.get("password") or ""
    conn = get_db_connection()
    user = conn.execute("SELECT * FROM users WHERE id = ?", (session["user_id"],)).fetchone()
    if not check_password_hash(user["password_hash"], password):
        conn.close()
        return jsonify({"success": False, "error": "Mot de passe incorrect"}), 403

    conn.execute("UPDATE users SET totp_enabled = 0, totp_secret = NULL, totp_recovery_codes = NULL WHERE id = ?",
                 (user["id"],))
    # Sécurité : si la 2FA est désactivée, on révoque les autres sessions actives de ce
    # compte (au cas où la désactivation ferait suite à un doute de compromission).
    conn.execute("UPDATE active_sessions SET revoked = 1, revoked_at = CURRENT_TIMESTAMP WHERE username = ? AND session_token != ?",
                 (user["username"], session.get("_session_token", "")))
    log_audit(conn, session.get("username"), "DISABLE_2FA", "user", user["id"], details="2FA désactivée sur ce compte admin")
    conn.commit()
    conn.close()
    return jsonify({"success": True})


@app.route("/api/2fa/status", methods=["GET"])
@admin_required
def status_2fa():
    conn = get_db_connection()
    user = conn.execute("SELECT totp_enabled FROM users WHERE id = ?", (session["user_id"],)).fetchone()
    conn.close()
    return jsonify({"success": True, "enabled": bool(user["totp_enabled"])})


# ─────────────────────────────────────────────
# Products (finished + raw, distinguished by type)
# ─────────────────────────────────────────────
@app.route("/api/products", methods=["GET"])
@login_required
def get_products():
    conn = get_db_connection()
    ptype = request.args.get("type")
    if ptype in ("finished", "raw"):
        # Phase 4 — Partie 3 : consultation de référence découplée de la Gestion complète.
        # Un utilisateur voit toujours la liste (sélecteurs d'un autre module comme Bon de
        # Commande / Bon de Livraison / Bon de Charge), même sans le module "products"/
        # "raw_materials" — sauf interdiction stricte worker (WORKER_FORBIDDEN_MODULES).
        module = "products" if ptype == "finished" else "raw_materials"
        if not has_reference_access(module):
            conn.close()
            return jsonify({"success": False, "error": "Accès à ce module non autorisé"}), 403
        rows = conn.execute("SELECT * FROM products WHERE type = ? ORDER BY name", (ptype,)).fetchall()
    else:
        rows = conn.execute("SELECT * FROM products ORDER BY name").fetchall()
        if session.get("role") != "admin":
            allowed_types = []
            if has_reference_access("products"):
                allowed_types.append("finished")
            if has_reference_access("raw_materials"):
                allowed_types.append("raw")
            rows = [r for r in rows if r["type"] in allowed_types]
    conn.close()
    result = []
    for r in rows:
        d = dict(r)
        d["available_quantity"] = round((d.get("quantity") or 0) - (d.get("reserved_quantity") or 0), 3)
        result.append(d)
    _pc = get_db_connection()
    try:
        _pricing.attach_prices(_pc, result)   # Prix distributeur / Prix gros (source unique) ; unit_price = prix courant
    finally:
        _pc.close()
    return jsonify({"success": True, "products": result})


# ─────────────────────────────────────────────
# PHASE 3C / §26 : recherche produit par code-barres (scan caméra ou saisie manuelle)
# ─────────────────────────────────────────────
@app.route("/api/products/barcode/<code>", methods=["GET"])
@login_required
def get_product_by_barcode(code):
    conn = get_db_connection()
    row = conn.execute("SELECT * FROM products WHERE barcode = ? AND barcode != ''", (code,)).fetchone()
    conn.close()
    if not row:
        return jsonify({"success": False, "error": "Aucun produit ne correspond à ce code-barres"}), 404
    d = dict(row)
    d["available_quantity"] = round((d.get("quantity") or 0) - (d.get("reserved_quantity") or 0), 3)
    return jsonify({"success": True, "product": d})


@app.route("/api/products", methods=["POST"])
@login_required
def create_product():
    data = request.get_json(force=True)
    if session.get("role") == "worker":
        return jsonify({"success": False, "error": "Les ouvriers ne peuvent pas créer de produits"}), 403
    module = "products" if data.get("type", "finished") == "finished" else "raw_materials"
    if not has_module_access(module):
        return jsonify({"success": False, "error": "Accès à ce module non autorisé"}), 403
    err = validate_product_payload(data)
    if err:
        return jsonify({"success": False, "error": err}), 400
    conn = get_db_connection()
    try:
        existing = conn.execute(
            "SELECT id FROM products WHERE product_code = ? AND type = ?",
            (data.get("product_code"), data.get("type", "finished"))
        ).fetchone()
        if existing:
            return jsonify({"success": False, "error": "Ce code produit existe déjà"}), 400
        # Pour les matières premières, on évite aussi les doublons par nom (insensible à la casse)
        if data.get("type", "finished") == "raw":
            existing_name = conn.execute(
                "SELECT id FROM products WHERE type='raw' AND LOWER(TRIM(name)) = LOWER(TRIM(?))", (data.get("name"),)
            ).fetchone()
            if existing_name:
                return jsonify({"success": False, "error": "Une matière première portant ce nom existe déjà"}), 400
        cur = conn.execute("""
            INSERT INTO products (product_code, name, type, category, quantity, packaging, unit, unit_price,
                low_stock_threshold, updated_by, reference, barcode, supplier_id, purchase_price, last_purchase_date,
                units_per_package, unit_capacity, unit_capacity_unit, package_type)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """, (
            data.get("product_code"), data.get("name"), data.get("type", "finished"),
            data.get("category"), float(data.get("quantity", 0) or 0), data.get("packaging"),
            data.get("unit"), float(data.get("unit_price", 0) or 0),
            float(data.get("low_stock_threshold", 10) or 10), session.get("username"),
            data.get("reference", ""), data.get("barcode", ""), data.get("supplier_id") or None,
            float(data.get("purchase_price", 0) or 0), data.get("last_purchase_date"),
            (float(data["units_per_package"]) if data.get("units_per_package") not in (None, "") else None),
            (float(data["unit_capacity"]) if data.get("unit_capacity") not in (None, "") else None),
            data.get("unit_capacity_unit") or None, data.get("package_type") or None
        ))
        pid = cur.lastrowid
        if data.get("type", "finished") == "finished":
            _pricing.seed_price(conn, pid, float(data.get("unit_price", 0) or 0), session.get("username"))
        qty = float(data.get("quantity", 0) or 0)
        if qty:
            log_movement(conn, pid, data.get("product_code"), data.get("name"), "in", qty,
                         "Stock initial", session.get("username"), 0, qty)
        conn.commit()
        return jsonify({"success": True, "id": pid})
    except Exception as e:
        return jsonify({"success": False, "error": str(e)}), 400
    finally:
        conn.close()


@app.route("/api/products/<int:product_id>", methods=["PUT"])
@login_required
def update_product(product_id):
    data = request.get_json(force=True)
    if session.get("role") == "worker":
        return jsonify({"success": False, "error": "Les ouvriers ne peuvent pas modifier les informations produit"}), 403
    module = "products" if data.get("type", "finished") == "finished" else "raw_materials"
    if not has_module_access(module):
        return jsonify({"success": False, "error": "Accès à ce module non autorisé"}), 403
    err = validate_product_payload(data, is_new=False)
    if err:
        return jsonify({"success": False, "error": err}), 400
    conn = get_db_connection()
    try:
        existing = conn.execute(
            "SELECT id FROM products WHERE product_code = ? AND type = ? AND id != ?",
            (data.get("product_code"), data.get("type", "finished"), product_id)
        ).fetchone()
        if existing:
            return jsonify({"success": False, "error": "Ce code produit existe déjà"}), 400
        conn.execute("""
            UPDATE products SET product_code=?, name=?, type=?, category=?, packaging=?, unit=?,
                low_stock_threshold=?, updated_at=CURRENT_TIMESTAMP, updated_by=?,
                reference=?, barcode=?, supplier_id=?, purchase_price=?, last_purchase_date=?,
                units_per_package=?, unit_capacity=?, unit_capacity_unit=?, package_type=?
            WHERE id=?
        """, (
            data.get("product_code"), data.get("name"), data.get("type", "finished"),
            data.get("category"), data.get("packaging"), data.get("unit"),
            float(data.get("low_stock_threshold", 10) or 10),
            session.get("username"), data.get("reference", ""), data.get("barcode", ""),
            data.get("supplier_id") or None, float(data.get("purchase_price", 0) or 0),
            data.get("last_purchase_date"),
            (float(data["units_per_package"]) if data.get("units_per_package") not in (None, "") else None),
            (float(data["unit_capacity"]) if data.get("unit_capacity") not in (None, "") else None),
            data.get("unit_capacity_unit") or None, data.get("package_type") or None,
            product_id
        ))
        conn.commit()
        return jsonify({"success": True})
    except Exception as e:
        return jsonify({"success": False, "error": str(e)}), 400
    finally:
        conn.close()


@app.route("/api/products/<int:product_id>", methods=["DELETE"])
@login_required
def delete_product(product_id):
    conn = get_db_connection()
    product = conn.execute("SELECT * FROM products WHERE id = ?", (product_id,)).fetchone()
    if not product:
        conn.close()
        return jsonify({"success": False, "error": "Produit introuvable"}), 404
    module = "products" if product["type"] == "finished" else "raw_materials"
    if session.get("role") == "worker" or not has_module_access(module):
        conn.close()
        return jsonify({"success": False, "error": "Action non autorisée pour votre rôle"}), 403

    used_in = []
    if conn.execute("SELECT 1 FROM recipe_ingredients WHERE product_id=? LIMIT 1", (product_id,)).fetchone():
        used_in.append("une recette (ingrédient)")
    if conn.execute("SELECT 1 FROM recipes WHERE product_id=? LIMIT 1", (product_id,)).fetchone():
        used_in.append("une recette (produit fini)")
    if conn.execute("SELECT 1 FROM delivery_items WHERE product_id=? LIMIT 1", (product_id,)).fetchone():
        used_in.append("un bon de livraison")
    if conn.execute("SELECT 1 FROM invoice_items WHERE product_id=? LIMIT 1", (product_id,)).fetchone():
        used_in.append("une facture")
    if conn.execute("SELECT 1 FROM return_items WHERE product_id=? LIMIT 1", (product_id,)).fetchone():
        used_in.append("un bon de retour")
    if conn.execute("SELECT 1 FROM purchase_items WHERE product_id=? LIMIT 1", (product_id,)).fetchone():
        used_in.append("une commande d'achat")
    if used_in:
        conn.close()
        return jsonify({"success": False, "error": f"Impossible de supprimer : ce produit est utilisé dans {', '.join(used_in)}"}), 400

    conn.execute("DELETE FROM products WHERE id = ?", (product_id,))
    conn.commit()
    conn.close()
    return jsonify({"success": True})


# ─────────────────────────────────────────────
# Conditionnement d'un produit fini : liste des emballages (et quantités)
# consommés automatiquement par unité produite (ex: 1 bouteille + 1 bouchon + 1 étiquette)
# ─────────────────────────────────────────────
@app.route("/api/products/<int:product_id>/packaging", methods=["GET"])
@login_required
def get_product_packaging(product_id):
    conn = get_db_connection()
    rows = conn.execute("""
        SELECT ppi.*, p.name as packaging_name, p.product_code as packaging_code, p.unit as packaging_unit
        FROM product_packaging_items ppi JOIN products p ON ppi.packaging_product_id = p.id
        WHERE ppi.product_id = ?
    """, (product_id,)).fetchall()
    conn.close()
    return jsonify({"success": True, "packaging_items": [dict(r) for r in rows]})


@app.route("/api/products/<int:product_id>/packaging", methods=["PUT"])
@login_required
def update_product_packaging(product_id):
    if session.get("role") == "worker":
        return jsonify({"success": False, "error": "Les ouvriers ne peuvent pas modifier le conditionnement"}), 403
    if not has_module_access("products"):
        return jsonify({"success": False, "error": "Accès à ce module non autorisé"}), 403
    data = request.get_json(force=True)
    items = data.get("packaging_items", [])
    conn = get_db_connection()
    product = conn.execute("SELECT * FROM products WHERE id = ?", (product_id,)).fetchone()
    if not product:
        conn.close()
        return jsonify({"success": False, "error": "Produit introuvable"}), 404
    for it in items:
        pkg = conn.execute("SELECT * FROM products WHERE id = ?", (it.get("packaging_product_id"),)).fetchone()
        if not pkg or pkg["type"] != "raw" or (pkg["category"] or "").lower() != "emballage":
            conn.close()
            return jsonify({"success": False, "error": "Seuls les emballages peuvent être utilisés dans le conditionnement d'un produit"}), 400
    conn.execute("DELETE FROM product_packaging_items WHERE product_id = ?", (product_id,))
    for it in items:
        qty = float(it.get("quantity_per_unit", 0) or 0)
        if qty <= 0:
            continue
        conn.execute("""
            INSERT INTO product_packaging_items (product_id, packaging_product_id, quantity_per_unit)
            VALUES (?, ?, ?)
        """, (product_id, it["packaging_product_id"], qty))
    conn.commit()
    conn.close()
    return jsonify({"success": True})


def _check_and_consume_production(conn, product_id, recipe_id, lot_count, total_qty, reason_label, user):
    """Compat : production à un seul produit fini (recette legacy ou sans recette).
    Délègue à _check_and_consume_production_multi avec une seule sortie."""
    return _check_and_consume_production_multi(conn, [(product_id, total_qty)], recipe_id, lot_count, reason_label, user)


def _ing_required_in_stock_unit(ing, mat, lot_count):
    """Quantité d'un ingrédient pour `lot_count` batches, CONVERTIE dans l'unité de stock de la matière.
    ing = ligne recipe_ingredients (quantité pour 1 batch + unité de saisie) ; mat = ligne products.
    Lève UnitError si les unités sont incompatibles."""
    return round(unit_convert(float(ing["quantity"]) * lot_count, ing["unit"], mat["unit"]), 6)


def recipe_batch_weight(conn, recipe_id):
    """Poids total d'UNE batch (kg), calculé à partir des ingrédients : unités de masse converties en kg ;
    volumes (L/ml) comptés à 1 L = 1 kg (estimation, signalée) ; unités de comptage ignorées (signalées)."""
    total, estimated, excluded = 0.0, False, []
    for ing in conn.execute("SELECT ri.quantity, ri.unit, p.name FROM recipe_ingredients ri JOIN products p ON p.id=ri.product_id WHERE ri.recipe_id=?", (recipe_id,)).fetchall():
        info = unit_info(ing["unit"])
        if info and info[0] == "masse":
            total += unit_convert(ing["quantity"], ing["unit"], "kg")
        elif info and info[0] == "volume":
            total += unit_convert(ing["quantity"], ing["unit"], "L"); estimated = True
        else:
            excluded.append(ing["name"])
    return {"batch_weight_kg": round(total, 3), "batch_weight_estimated": estimated, "batch_weight_excluded": excluded}


def _check_and_consume_production_multi(conn, outputs, recipe_id, lot_count, reason_label, user):
    """Vérifie la disponibilité puis déduit automatiquement, pour une production de `lot_count` lots
    de la recette produisant un ou plusieurs produits finis (`outputs` = liste de (product_id, quantité
    produite pour ce produit)) : les matières premières (chimiques/naturelles) de la recette
    (quantité par lot × nombre de lots — calculée UNE seule fois, quel que soit le nombre de produits
    finis générés, Phase 4 — Partie 1) ET les emballages définis dans le conditionnement de CHAQUE
    produit fini (quantité par unité × quantité produite de ce produit). Ne modifie rien si le stock
    est insuffisant (tout ou rien)."""
    consumption = {}  # product_id -> quantité totale requise

    if recipe_id:
        ingredients = conn.execute("SELECT * FROM recipe_ingredients WHERE recipe_id = ?", (recipe_id,)).fetchall()
        for ing in ingredients:
            # La quantité enregistrée dans recipe_ingredients correspond toujours à 1 lot ;
            # une seule fois pour l'ensemble de la production, jamais par produit fini généré.
            mat = conn.execute("SELECT * FROM products WHERE id = ?", (ing["product_id"],)).fetchone()
            if not mat:
                continue
            try:
                req = _ing_required_in_stock_unit(ing, mat, lot_count)
            except UnitError as exc:
                return f"{mat['name']} : {exc} (unité de stock : {mat['unit']})"
            consumption[ing["product_id"]] = consumption.get(ing["product_id"], 0) + req

    for out_product_id, out_qty in outputs:
        packaging_items = conn.execute("SELECT * FROM product_packaging_items WHERE product_id = ?", (out_product_id,)).fetchall()
        for pkg in packaging_items:
            consumption[pkg["packaging_product_id"]] = consumption.get(pkg["packaging_product_id"], 0) + float(pkg["quantity_per_unit"]) * out_qty

    if not consumption:
        return None  # Rien à déduire (pas de recette / pas de conditionnement défini)

    missing = []
    for pid, required in consumption.items():
        mat = conn.execute("SELECT * FROM products WHERE id = ?", (pid,)).fetchone()
        if not mat:
            continue
        if required - float(mat["quantity"] or 0) > 1e-9:
            missing.append(f"{mat['name']} : disponible {fmt_qty(mat['quantity'])} {mat['unit'] or ''}, requis {fmt_qty(required)} {mat['unit'] or ''}, manque {fmt_qty(required - float(mat['quantity'] or 0))} {mat['unit'] or ''}".replace("  ", " "))
    if missing:
        return "Production impossible, stock insuffisant : " + " | ".join(missing)

    for pid, required in consumption.items():
        mat = conn.execute("SELECT * FROM products WHERE id = ?", (pid,)).fetchone()
        if not mat:
            continue
        qty_before = mat["quantity"]
        new_qty = round(qty_before - required, 6)
        if new_qty < 0:
            new_qty = 0.0  # tolérance flottante uniquement (le contrôle ci-dessus interdit tout vrai négatif)
        conn.execute("UPDATE products SET quantity=?, updated_at=CURRENT_TIMESTAMP, updated_by=? WHERE id=?",
                     (new_qty, user, mat["id"]))
        log_movement(conn, mat["id"], mat["product_code"], mat["name"], "out", required,
                     reason_label, user, qty_before, new_qty)
    return None


@app.route("/api/products/<int:product_id>/adjust", methods=["POST"])
@login_required
@idempotent
def adjust_product(product_id):
    data = request.get_json(force=True)
    delta = float(data.get("delta", 0) or 0)
    reason = (data.get("reason") or "").strip()
    if not reason:
        return jsonify({"success": False, "error": "Le motif de l'ajustement est obligatoire"}), 400
    conn = get_db_connection()
    product = conn.execute("SELECT * FROM products WHERE id = ?", (product_id,)).fetchone()
    if not product:
        conn.close()
        return jsonify({"success": False, "error": "Produit introuvable"}), 404

    module = "products" if product["type"] == "finished" else "raw_materials"
    if not has_module_access(module):
        conn.close()
        return jsonify({"success": False, "error": "Accès à ce module non autorisé"}), 403

    role = session.get("role")
    try:
        if role == "worker":
            # Le worker ne modifie jamais le stock directement : une demande est créée pour validation
            conn.execute("""
                INSERT INTO stock_adjustment_requests (product_id, product_code, product_name, delta, reason, requested_by)
                VALUES (?, ?, ?, ?, ?, ?)
            """, (product_id, product["product_code"], product["name"], delta, reason, session.get("username")))
            conn.commit()
            conn.close()
            return jsonify({"success": True, "pending": True, "message": "Demande envoyée pour validation par un administrateur"})

        qty_before = product["quantity"]
        new_qty = qty_before + delta
        if new_qty < 0:
            conn.close()
            return jsonify({"success": False, "error": f"Stock insuffisant : disponible {qty_before}, ajustement demandé {delta}"}), 400
        conn.execute("UPDATE products SET quantity=?, updated_at=CURRENT_TIMESTAMP, updated_by=? WHERE id=?",
                     (new_qty, session.get("username"), product_id))
        log_movement(conn, product_id, product["product_code"], product["name"],
                     "in" if delta >= 0 else "out", abs(delta), f"Ajustement manuel : {reason}",
                     session.get("username"), qty_before, new_qty)
        log_audit(conn, session.get("username"), "ADJUST_STOCK", "product", product_id,
                  details=f"{product['name']} — motif : {reason}",
                  old_value=qty_before, new_value=new_qty)
        conn.commit()
        conn.close()
        return jsonify({"success": True, "quantity": new_qty})
    except Exception as exc:
        conn.rollback()
        conn.close()
        return jsonify({"success": False, "error": str(exc)}), 500


@app.route("/api/stock_requests", methods=["GET"])
@module_required("stock_requests")
def get_stock_requests():
    conn = get_db_connection()
    rows = conn.execute("SELECT * FROM stock_adjustment_requests ORDER BY requested_at DESC").fetchall()
    conn.close()
    return jsonify({"success": True, "requests": [dict(r) for r in rows]})


@app.route("/api/stock_requests/<int:request_id>/approve", methods=["POST"])
@module_full_access_required("stock_requests")
def approve_stock_request(request_id):
    conn = get_db_connection()
    req = conn.execute("SELECT * FROM stock_adjustment_requests WHERE id = ?", (request_id,)).fetchone()
    if not req:
        conn.close()
        return jsonify({"success": False, "error": "Demande introuvable"}), 404
    if req["status"] != "pending":
        conn.close()
        return jsonify({"success": False, "error": "Cette demande a déjà été traitée"}), 400
    if req["requested_by"] == session.get("username"):
        conn.close()
        return jsonify({"success": False, "error": "Vous ne pouvez pas valider votre propre demande"}), 403
    product = conn.execute("SELECT * FROM products WHERE id = ?", (req["product_id"],)).fetchone()
    if not product:
        conn.close()
        return jsonify({"success": False, "error": "Produit introuvable"}), 404
    qty_before = product["quantity"]
    new_qty = qty_before + req["delta"]
    if new_qty < 0:
        conn.close()
        return jsonify({"success": False, "error": f"Stock insuffisant : disponible {qty_before}, ajustement demandé {req['delta']}"}), 400
    conn.execute("UPDATE products SET quantity=?, updated_at=CURRENT_TIMESTAMP, updated_by=? WHERE id=?",
                 (new_qty, session.get("username"), product["id"]))
    log_movement(conn, product["id"], product["product_code"], product["name"],
                 "in" if req["delta"] >= 0 else "out", abs(req["delta"]),
                 f"Ajustement validé (demandé par {req['requested_by']}) : {req['reason']}",
                 session.get("username"), qty_before, new_qty)
    conn.execute("UPDATE stock_adjustment_requests SET status='approved', reviewed_by=?, reviewed_at=CURRENT_TIMESTAMP WHERE id=?",
                 (session.get("username"), request_id))
    log_audit(conn, session.get("username"), "STOCK_ADJUSTMENT_APPROVED", "product", product["id"],
              f"{product['name']} — ajustement {req['delta']:+g} (demandé par {req['requested_by']})",
              old_value=qty_before, new_value=new_qty)
    conn.commit()
    conn.close()
    return jsonify({"success": True})


@app.route("/api/stock_requests/<int:request_id>/reject", methods=["POST"])
@module_full_access_required("stock_requests")
def reject_stock_request(request_id):
    conn = get_db_connection()
    req = conn.execute("SELECT * FROM stock_adjustment_requests WHERE id = ?", (request_id,)).fetchone()
    if not req:
        conn.close()
        return jsonify({"success": False, "error": "Demande introuvable"}), 404
    if req["status"] != "pending":
        conn.close()
        return jsonify({"success": False, "error": "Cette demande a déjà été traitée"}), 400
    conn.execute("UPDATE stock_adjustment_requests SET status='rejected', reviewed_by=?, reviewed_at=CURRENT_TIMESTAMP WHERE id=?",
                 (session.get("username"), request_id))
    log_audit(conn, session.get("username"), "STOCK_ADJUSTMENT_REJECTED", "product", req["product_id"],
              f"{req['product_name']} — demande de {req['requested_by']} rejetée")
    conn.commit()
    conn.close()
    return jsonify({"success": True})


# ─────────────────────────────────────────────
# Recettes
# ─────────────────────────────────────────────

# ─────────────────────────────────────────────
# Phase 18 — Composants spéciaux de recette : « Vinaigre » et « Eau »
# Disponibilité illimitée : jamais de contrôle de stock, de déduction ni de mouvement (ils ne sont PAS des produits).
# ─────────────────────────────────────────────
SPECIAL_COMPONENTS = {"vinaigre": "Vinaigre", "eau": "Eau"}
SPECIAL_UNITS = ("L", "ml")


def _parse_special_components(raw):
    """→ (liste validée, erreur). Seuls les composants ACTIVÉS sont retenus ; un composant désactivé n'exige rien."""
    if raw in (None, ""):
        return [], None
    if not isinstance(raw, list):
        return None, "Composants spéciaux invalides"
    out, seen = [], set()
    for c in raw:
        if not isinstance(c, dict):
            return None, "Composant spécial invalide"
        code = str(c.get("code") or "").strip().lower()
        if code not in SPECIAL_COMPONENTS:
            return None, "Composant spécial inconnu (Vinaigre ou Eau uniquement)"
        if c.get("enabled") in (False, 0, "0", "false"):
            continue
        label = SPECIAL_COMPONENTS[code]
        if code in seen:
            return None, f"{label} ne peut être ajouté qu'une seule fois à la recette"
        seen.add(code)
        unit = c.get("unit")
        if unit not in SPECIAL_UNITS:
            return None, f"{label} : l'unité doit être « L » ou « ml »"
        try:
            qty = float(str(c.get("quantity")).strip().replace(",", "."))
        except (TypeError, ValueError):
            return None, f"{label} : quantité invalide"
        if not math.isfinite(qty) or qty <= 0:
            return None, f"{label} : la quantité doit être un nombre strictement positif"
        if qty > 10_000_000:
            return None, f"{label} : quantité trop élevée"
        degree = None
        if code == "vinaigre":
            degree = str(c.get("degree") or "").strip()
            if len(degree) > 20 or any(ord(ch) < 32 for ch in degree):
                return None, "Vinaigre : degré invalide (20 caractères maximum)"
            degree = degree or None
        out.append({"code": code, "quantity": round(qty, 6), "unit": unit, "degree": degree})
    out.sort(key=lambda x: list(SPECIAL_COMPONENTS).index(x["code"]))
    return out, None


def _store_special_components(conn, recipe_id, comps):
    conn.execute("DELETE FROM recipe_special_components WHERE recipe_id = ?", (recipe_id,))
    for c in comps:
        conn.execute("INSERT INTO recipe_special_components (recipe_id, code, quantity, unit, degree) VALUES (?,?,?,?,?)",
                     (recipe_id, c["code"], c["quantity"], c["unit"], c["degree"]))


def _recipe_special_components(conn, recipe_id):
    rows = conn.execute("SELECT code, quantity, unit, degree FROM recipe_special_components WHERE recipe_id=? ORDER BY id",
                        (recipe_id,)).fetchall() if recipe_id else []
    out = [{"code": r["code"], "name": SPECIAL_COMPONENTS[r["code"]], "quantity": r["quantity"], "unit": r["unit"],
            "degree": r["degree"]} for r in rows]
    out.sort(key=lambda x: list(SPECIAL_COMPONENTS).index(x["code"]))
    return out


def _special_snapshot_json(conn, recipe_id):
    """Instantané figé des composants spéciaux de la recette utilisée (par fournée) — '[]' si aucun."""
    return _json.dumps(_recipe_special_components(conn, recipe_id), ensure_ascii=False)


def _freeze_special_snapshot(conn, order_id, recipe_id):
    conn.execute("UPDATE production_orders SET special_components_snapshot=? WHERE id=?",
                 (_special_snapshot_json(conn, recipe_id), order_id))


@app.route("/api/recipes", methods=["GET"])
@reference_required("recipes")
def get_recipes():
    conn = get_db_connection()
    recipes = conn.execute("""
        SELECT r.*, p.name as product_name, p.product_code as product_code
        FROM recipes r LEFT JOIN products p ON r.product_id = p.id
        ORDER BY r.name
    """).fetchall()
    result = []
    for r in recipes:
        ingredients = conn.execute("""
            SELECT ri.*, p.name as product_name, p.product_code as product_code, p.unit as product_unit
            FROM recipe_ingredients ri JOIN products p ON ri.product_id = p.id
            WHERE ri.recipe_id = ?
        """, (r["id"],)).fetchall()
        # Phase 4 — Partie 1 : produits multiples issus de cette recette (le cas échéant).
        # Liste vide = recette "legacy" à un seul produit (voir colonnes product_id/units_per_lot).
        products = conn.execute("""
            SELECT rp.*, p.name as product_name, p.product_code as product_code, p.unit as product_unit
            FROM recipe_products rp JOIN products p ON rp.product_id = p.id
            WHERE rp.recipe_id = ? ORDER BY rp.id
        """, (r["id"],)).fetchall()
        d = dict(r)
        d["ingredients"] = [dict(i) for i in ingredients]
        d["products"] = [dict(p) for p in products]
        d["multi_product"] = len(products) > 0
        d["special_components"] = _recipe_special_components(conn, r["id"])
        d["associated_products"], _legacy = _recipe_associated_products(conn, r)
        d.update(recipe_batch_weight(conn, r["id"]))
        result.append(d)
    conn.close()
    return jsonify({"success": True, "recipes": result})


def _default_ing_unit(conn, ing):
    """Unité saisie, sinon l'unité de stockage de la matière (jamais « kg » imposé)."""
    u = (ing.get("unit") or "").strip()
    if u:
        return u
    r = conn.execute("SELECT unit FROM products WHERE id=?", (ing["product_id"],)).fetchone()
    return (r["unit"] if r and r["unit"] else "kg")


def _validate_recipe_ingredients(conn, ingredients):
    """Une recette ne peut contenir que des matières premières de catégorie 'chimique' ou
    'naturelle'. Les articles de conditionnement (emballages) ne sont jamais autorisés
    comme ingrédients de recette."""
    for ing in ingredients:
        product = conn.execute("SELECT * FROM products WHERE id = ?", (ing["product_id"],)).fetchone()
        if not product:
            return "Un ingrédient sélectionné est introuvable"
        if product["type"] != "raw" or (product["category"] or "").lower() not in ("chimique", "naturelle"):
            return f"'{product['name']}' n'est pas une matière première chimique ou naturelle : les articles de conditionnement ne peuvent pas être ajoutés à une recette"
        try:
            if float(ing.get("quantity") or 0) <= 0:
                return f"La quantité de '{product['name']}' doit être supérieure à zéro"
        except (TypeError, ValueError):
            return f"Quantité invalide pour '{product['name']}'"
        try:
            unit_convert(1, ing.get("unit") or product["unit"], product["unit"])
        except UnitError:
            return (f"'{product['name']}' : l'unité « {ing.get('unit')} » est incompatible avec l'unité de stock "
                    f"« {product['unit']} » (conversions possibles : g↔kg, ml↔L)")
    return None


def _validate_recipe_products(conn, products):
    """Phase 4 — Partie 1 : valide la liste des produits finis générés par une recette
    multi-produits. Chaque entrée doit référencer un produit fini existant (type='finished')
    avec une quantité par lot strictement positive. Aucun doublon de produit dans la même
    recette (éviterait un double comptage silencieux à la production)."""
    seen = set()
    for p in products:
        product = conn.execute("SELECT * FROM products WHERE id = ?", (p.get("product_id"),)).fetchone()
        if not product:
            return "Un produit fini sélectionné est introuvable"
        if product["type"] != "finished":
            return f"'{product['name']}' n'est pas un produit fini : seuls les produits finis peuvent être générés par une recette"
        if product["id"] in seen:
            return f"'{product['name']}' est présent plusieurs fois dans la liste des produits générés"
        seen.add(product["id"])
        # Phase 12 : la recette ne fixe plus de quantité à produire (choisie à la « Nouvelle Production »).
        # quantity_per_lot reste accepté (anciennes recettes / API existante) mais est optionnel ; 0 = aucune valeur
        # prédéfinie. Une valeur fournie doit rester valide.
        raw_q = p.get("quantity_per_lot")
        if raw_q not in (None, ""):
            try:
                qty = float(raw_q)
            except (TypeError, ValueError):
                return f"Quantité par lot invalide pour '{product['name']}'"
            if qty < 0 or qty != qty:
                return f"La quantité par lot de '{product['name']}' ne peut pas être négative"
    return None


def _recipe_product_rows(products, existing_by_pid=None):
    """Lignes (product_id, quantity_per_lot) à enregistrer. quantity_per_lot absent → on CONSERVE la valeur déjà
    enregistrée pour ce produit (aucune donnée existante perdue), sinon 0 (« pas de quantité prédéfinie »)."""
    existing_by_pid = existing_by_pid or {}
    rows = []
    for p in products:
        raw_q = p.get("quantity_per_lot")
        if raw_q in (None, ""):
            q = float(existing_by_pid.get(int(p["product_id"]), 0) or 0)
        else:
            q = float(raw_q)
        rows.append((int(p["product_id"]), q))
    return rows


@app.route("/api/recipes", methods=["POST"])
@login_required
def create_recipe():
    if session.get("role") == "worker":
        return jsonify({"success": False, "error": "Les ouvriers ne peuvent pas créer de recettes (lecture seule)"}), 403
    if not module_full_access_check("recipes"):
        return jsonify({"success": False, "error": "Accès à ce module non autorisé"}), 403
    data = request.get_json(force=True)
    if not (data.get("name") or "").strip():
        return jsonify({"success": False, "error": "Le nom de la recette ne peut pas être vide"}), 400
    conn = get_db_connection()
    ingredients = data.get("ingredients", [])
    err = _validate_recipe_ingredients(conn, ingredients)
    if err:
        conn.close()
        return jsonify({"success": False, "error": err}), 400
    # Phase 4 — Partie 1 : si "products" est fourni et non vide, la recette est en mode
    # multi-produits ; sinon elle reste "legacy" (un seul produit via product_id/units_per_lot).
    products = data.get("products") or []
    if products:
        err = _validate_recipe_products(conn, products)
        if err:
            conn.close()
            return jsonify({"success": False, "error": err}), 400
    special, err = _parse_special_components(data.get("special_components"))
    if err:
        conn.close()
        return jsonify({"success": False, "error": err}), 400
    units_per_lot = float(data.get("units_per_lot", 1) or 1)
    if units_per_lot <= 0:
        conn.close()
        return jsonify({"success": False, "error": "Le nombre d'unités par lot doit être supérieur à zéro"}), 400
    # product_id de compat : le produit principal (premier de la liste en mode multi-produits,
    # sinon la valeur fournie directement — comportement legacy inchangé).
    primary_product_id = products[0]["product_id"] if products else data.get("product_id")
    cur = conn.execute("INSERT INTO recipes (name, description, product_id, units_per_lot) VALUES (?, ?, ?, ?)",
                        (data.get("name"), data.get("description", ""), primary_product_id, units_per_lot))
    rid = cur.lastrowid
    for ing in ingredients:
        conn.execute("INSERT INTO recipe_ingredients (recipe_id, product_id, quantity, unit) VALUES (?, ?, ?, ?)",
                      (rid, ing["product_id"], ing["quantity"], _default_ing_unit(conn, ing)))
    for pid_, qpl in _recipe_product_rows(products):
        conn.execute("INSERT INTO recipe_products (recipe_id, product_id, quantity_per_lot) VALUES (?, ?, ?)",
                      (rid, pid_, qpl))
    _store_special_components(conn, rid, special)
    log_audit(conn, session.get("username"), "CREATE_RECIPE", "recipe", rid, data.get("name"))
    conn.commit()
    conn.close()
    return jsonify({"success": True, "id": rid})


@app.route("/api/recipes/<int:recipe_id>", methods=["PUT"])
@login_required
def update_recipe(recipe_id):
    if session.get("role") == "worker":
        return jsonify({"success": False, "error": "Les ouvriers ne peuvent pas modifier les recettes (lecture seule)"}), 403
    if not module_full_access_check("recipes"):
        return jsonify({"success": False, "error": "Accès à ce module non autorisé"}), 403
    data = request.get_json(force=True)
    if not (data.get("name") or "").strip():
        return jsonify({"success": False, "error": "Le nom de la recette ne peut pas être vide"}), 400
    conn = get_db_connection()
    existing = conn.execute("SELECT * FROM recipes WHERE id = ?", (recipe_id,)).fetchone()
    if not existing:
        conn.close()
        return jsonify({"success": False, "error": "Recette introuvable"}), 404
    if "ingredients" in data:
        err = _validate_recipe_ingredients(conn, data["ingredients"])
        if err:
            conn.close()
            return jsonify({"success": False, "error": err}), 400
    # Phase 4 — Partie 1 : "products" absent du payload = on ne touche pas à la liste actuelle
    # des produits générés (comportement additif, cohérent avec "ingredients" ci-dessus).
    # "products" présent (même vide []) = remplace la liste, et [] repasse la recette en mode legacy.
    products = None
    if "products" in data:
        products = data.get("products") or []
        if products:
            err = _validate_recipe_products(conn, products)
            if err:
                conn.close()
                return jsonify({"success": False, "error": err}), 400
    # Phase 18 : « special_components » absent = composants actuels inchangés ; présent (même []) = remplacement.
    special = None
    if "special_components" in data:
        special, err = _parse_special_components(data.get("special_components"))
        if err:
            conn.close()
            return jsonify({"success": False, "error": err}), 400
    # Phase 12 : le champ « Unités produites par batch » a disparu du formulaire ; s'il n'est pas fourni on
    # CONSERVE la valeur existante (jamais de remise à 1 silencieuse des anciennes recettes).
    if data.get("units_per_lot") in (None, ""):
        units_per_lot = float(existing["units_per_lot"] or 1)
    else:
        units_per_lot = float(data.get("units_per_lot") or 1)
    if units_per_lot <= 0:
        conn.close()
        return jsonify({"success": False, "error": "Le nombre d'unités par lot doit être supérieur à zéro"}), 400
    # Toute modification d'une recette incrémente sa version : les productions déjà réalisées
    # gardent un instantané (snapshot) de la version utilisée au moment des faits et ne sont
    # donc jamais affectées rétroactivement par cette modification (voir PARTIE 23).
    new_version = int(existing["version"] or 1) + 1
    # product_id de compat : reste le produit principal en mode multi-produits ; inchangé si
    # "products" n'est pas fourni dans cette mise à jour.
    if products is not None:
        primary_product_id = products[0]["product_id"] if products else data.get("product_id")
    else:
        primary_product_id = data.get("product_id", existing["product_id"])
    conn.execute("UPDATE recipes SET name=?, description=?, product_id=?, units_per_lot=?, version=? WHERE id=?",
                 (data.get("name"), data.get("description", ""), primary_product_id, units_per_lot, new_version, recipe_id))
    if "ingredients" in data:
        conn.execute("DELETE FROM recipe_ingredients WHERE recipe_id = ?", (recipe_id,))
        for ing in data["ingredients"]:
            conn.execute("INSERT INTO recipe_ingredients (recipe_id, product_id, quantity, unit) VALUES (?, ?, ?, ?)",
                         (recipe_id, ing["product_id"], ing["quantity"], _default_ing_unit(conn, ing)))
    if products is not None:
        previous = {r["product_id"]: r["quantity_per_lot"] for r in
                    conn.execute("SELECT product_id, quantity_per_lot FROM recipe_products WHERE recipe_id = ?", (recipe_id,)).fetchall()}
        conn.execute("DELETE FROM recipe_products WHERE recipe_id = ?", (recipe_id,))
        for pid_, qpl in _recipe_product_rows(products, previous):
            conn.execute("INSERT INTO recipe_products (recipe_id, product_id, quantity_per_lot) VALUES (?, ?, ?)",
                         (recipe_id, pid_, qpl))
    if special is not None:
        _store_special_components(conn, recipe_id, special)
    log_audit(conn, session.get("username"), "UPDATE_RECIPE", "recipe", recipe_id, data.get("name"))
    conn.commit()
    conn.close()
    return jsonify({"success": True, "version": new_version})


@app.route("/api/recipes/<int:recipe_id>", methods=["DELETE"])
@login_required
def delete_recipe(recipe_id):
    if session.get("role") == "worker":
        return jsonify({"success": False, "error": "Les ouvriers ne peuvent pas supprimer de recettes (lecture seule)"}), 403
    if not module_full_access_check("recipes"):
        return jsonify({"success": False, "error": "Accès à ce module non autorisé"}), 403
    conn = get_db_connection()
    if conn.execute("SELECT 1 FROM production_orders WHERE recipe_id=? LIMIT 1", (recipe_id,)).fetchone():
        conn.close()
        return jsonify({"success": False, "error": "Impossible de supprimer : cette recette est utilisée dans un bon de charge"}), 400
    recipe = conn.execute("SELECT name FROM recipes WHERE id = ?", (recipe_id,)).fetchone()
    conn.execute("DELETE FROM recipe_ingredients WHERE recipe_id = ?", (recipe_id,))
    conn.execute("DELETE FROM recipe_products WHERE recipe_id = ?", (recipe_id,))
    conn.execute("DELETE FROM recipe_special_components WHERE recipe_id = ?", (recipe_id,))
    conn.execute("DELETE FROM recipes WHERE id = ?", (recipe_id,))
    log_audit(conn, session.get("username"), "DELETE_RECIPE", "recipe", recipe_id, recipe["name"] if recipe else None)
    conn.commit()
    conn.close()
    return jsonify({"success": True})


def _get_recipe_products(conn, recipe_id):
    """Phase 4 — Partie 1 : renvoie la liste (product_id, quantity_per_lot) des produits finis
    définis pour cette recette. Liste vide = recette legacy (un seul produit)."""
    rows = conn.execute("SELECT product_id, quantity_per_lot FROM recipe_products WHERE recipe_id = ?", (recipe_id,)).fetchall()
    return [(r["product_id"], float(r["quantity_per_lot"])) for r in rows]


def _product_unit_weight(p):
    """Poids unitaire (kg) d'un produit fini, UNIQUEMENT à partir des données du produit : capacité unitaire saisie
    (unit_capacity + unit_capacity_unit) sinon format lisible dans « packaging » (250g, 1kg, 5L, 50cl…).
    Retourne None si absent (jamais de valeur inventée). Les volumes sont comptés à 1 L = 1 kg (estimation, signalée)."""
    cap, cap_unit = None, None
    try:
        if p["unit_capacity"] not in (None, "") and float(p["unit_capacity"]) > 0:
            cap, cap_unit = float(p["unit_capacity"]), (p["unit_capacity_unit"] or "")
    except (TypeError, ValueError, KeyError, IndexError):
        cap = None
    if cap is None:
        m = _re.search(r"(\d+(?:[.,]\d+)?)\s*(kg|g|ml|cl|l)\b", str(p["packaging"] or ""), _re.IGNORECASE)
        if m:
            cap, cap_unit = float(m.group(1).replace(",", ".")), m.group(2)
    info = unit_info(cap_unit) if cap is not None else None
    if not info or info[0] not in ("masse", "volume") or cap <= 0:
        return None
    kg = round(cap * info[1] / 1000.0, 6)
    return {"kg": kg, "estimated": info[0] == "volume", "label": f"{fmt_qty(kg)} kg"}


def _recipe_associated_products(conn, recipe):
    """Produits finis associés à une recette : recipe_products ; à défaut (recette legacy) son produit unique.
    quantity_per_lot est une valeur SUGGÉRÉE héritée des anciennes recettes (0 = aucune)."""
    rows = conn.execute("""
        SELECT rp.product_id, rp.quantity_per_lot, p.name AS product_name, p.product_code, p.packaging,
               p.unit_capacity, p.unit_capacity_unit
        FROM recipe_products rp JOIN products p ON p.id = rp.product_id WHERE rp.recipe_id = ? ORDER BY rp.id
    """, (recipe["id"],)).fetchall()
    legacy = False
    if not rows and recipe["product_id"]:
        legacy = True
        rows = conn.execute("""
            SELECT p.id AS product_id, ? AS quantity_per_lot, p.name AS product_name, p.product_code, p.packaging,
                   p.unit_capacity, p.unit_capacity_unit
            FROM products p WHERE p.id = ?
        """, (float(recipe["units_per_lot"] or 0), recipe["product_id"])).fetchall()
    out = []
    for r in rows:
        w = _product_unit_weight(r)
        out.append({"product_id": r["product_id"], "product_name": r["product_name"], "product_code": r["product_code"],
                    "packaging": r["packaging"], "suggested_per_lot": float(r["quantity_per_lot"] or 0),
                    "unit_weight_kg": w["kg"] if w else None, "unit_weight_label": w["label"] if w else None,
                    "unit_weight_estimated": bool(w and w["estimated"])})
    return out, legacy


def _resolve_recipe_outputs(conn, recipe, lot_count, raw):
    """Phase 12 — produits finis fabriqués par UNE ligne de production d'une recette.
    Retourne (outputs, err) avec outputs = [(ligne products, quantité)] ; (None, None) = recette sans liste de
    produits et sans sélection explicite → l'appelant garde son comportement historique (un seul produit).
      • raw["outputs"] fourni (nouvelle logique) : l'utilisateur choisit LIBREMENT parmi les produits associés à la
        recette (tous, une partie, un seul) et saisit la quantité de chacun ; fournées = entier > 0.
      • sinon, anciennes recettes : quantité par lot prédéfinie × lots (comportement inchangé) ; si une recette n'a pas de
        quantité prédéfinie, on exige la sélection explicite (aucune quantité inventée)."""
    rps = conn.execute("SELECT product_id, quantity_per_lot FROM recipe_products WHERE recipe_id = ? ORDER BY id", (recipe["id"],)).fetchall() if recipe else []
    allowed = {r["product_id"]: float(r["quantity_per_lot"] or 0) for r in rps}
    if recipe and not allowed and recipe["product_id"]:
        allowed = {recipe["product_id"]: float(recipe["units_per_lot"] or 0)}   # recette legacy : son seul produit
    requested = raw.get("outputs")
    if isinstance(requested, list):
        if not recipe:
            return None, "Choisissez une recette pour sélectionner les produits à fabriquer"
        try:
            if lot_count <= 0 or abs(lot_count - round(lot_count)) > 1e-9:
                return None, "Le nombre de fournées doit être un entier strictement positif"
        except TypeError:
            return None, "Le nombre de fournées doit être un entier strictement positif"
        if not requested:
            return None, "Sélectionnez au moins un produit fini à fabriquer"
        outputs, seen = [], set()
        for o in requested:
            try:
                opid = int((o or {}).get("product_id"))
                oqty = float((o or {}).get("quantity"))
            except (TypeError, ValueError):
                return None, "Produit ou quantité invalide dans la sélection"
            p = conn.execute("SELECT * FROM products WHERE id = ?", (opid,)).fetchone()
            if not p:
                return None, "Un produit sélectionné est introuvable"
            if opid not in allowed:
                return None, f"Le produit « {p['name']} » n'est pas associé à la recette « {recipe['name']} »"
            if opid in seen:
                return None, f"Le produit « {p['name']} » est sélectionné plusieurs fois"
            if not (oqty > 0) or oqty != oqty or oqty == float("inf"):
                return None, f"La quantité à fabriquer de « {p['name']} » doit être supérieure à zéro"
            seen.add(opid)
            outputs.append((p, round(oqty, 3)))
        return outputs, None
    rps_only = conn.execute("SELECT COUNT(*) AS c FROM recipe_products WHERE recipe_id = ?", (recipe["id"],)).fetchone()["c"] if recipe else 0
    if not rps_only:
        return None, None
    if all(v > 0 for v in allowed.values()):
        outputs = []
        for opid, per_lot in allowed.items():
            p = conn.execute("SELECT * FROM products WHERE id = ?", (opid,)).fetchone()
            if not p:
                return None, "Un produit fini de cette recette est introuvable"
            outputs.append((p, round(per_lot * lot_count, 3)))
        return outputs, None
    # Recette sans quantité prédéfinie, appel « ancien format » (un produit + une quantité)
    try:
        opid, oqty = int(raw.get("product_id")), float(raw.get("quantity") or 0)
    except (TypeError, ValueError):
        opid, oqty = None, 0
    if opid in allowed and oqty > 0:
        p = conn.execute("SELECT * FROM products WHERE id = ?", (opid,)).fetchone()
        return [(p, round(oqty, 3))], None
    return None, "Sélectionnez les produits à fabriquer et la quantité de chacun"


@app.route("/api/recipes/<int:recipe_id>/manufacture", methods=["POST"])
@module_required("recipes")
def manufacture_recipe(recipe_id):
    data = request.get_json(force=True)
    conn = get_db_connection()
    try:
        recipe = conn.execute("SELECT * FROM recipes WHERE id = ?", (recipe_id,)).fetchone()
        if not recipe:
            return jsonify({"success": False, "error": "Recette introuvable"}), 404

        recipe_products = _get_recipe_products(conn, recipe_id)
        units_per_lot = float(recipe["units_per_lot"] or 1)

        if recipe_products:
            # Recette multi-produits : soit sélection explicite (Phase 12 : produits + quantités choisis, fournées entières),
            # soit anciennes recettes (quantité par lot prédéfinie × lots).
            lot_count = float(data.get("lot_count", 0) or 0)
            if lot_count <= 0:
                return jsonify({"success": False, "error": "Le nombre de lots à fabriquer doit être supérieur à zéro"}), 400
            outputs, oerr = _resolve_recipe_outputs(conn, recipe, lot_count, data)
            if oerr:
                return jsonify({"success": False, "error": oerr}), 400
        else:
            if not recipe["product_id"]:
                return jsonify({"success": False, "error": "Recette ou produit fini introuvable"}), 404
            qty = float(data.get("quantity", 0) or 0)
            if qty <= 0:
                return jsonify({"success": False, "error": "La quantité à fabriquer doit être supérieure à zéro"}), 400
            product = conn.execute("SELECT * FROM products WHERE id = ?", (recipe["product_id"],)).fetchone()
            lot_count = qty / units_per_lot if units_per_lot > 0 else qty
            outputs = [(product, qty)]

        # Vérifie et déduit automatiquement matières premières (chimiques/naturelles, recette — une
        # seule fois pour toute la production) + emballages (bouteille, bouchon, étiquette...) définis
        # dans le conditionnement de CHAQUE produit fini généré. Aucune modification n'est appliquée
        # si le stock est insuffisant (tout ou rien).
        err = _check_and_consume_production_multi(conn, [(p["id"], q) for p, q in outputs], recipe_id, lot_count,
                                                    f"Fabrication ({recipe['name']})", session.get("username"))
        if err:
            conn.rollback()
            return jsonify({"success": False, "error": err}), 400

        primary_new_qty = None
        for product, qty in outputs:
            qty_before = product["quantity"]
            new_qty = qty_before + qty
            if product["id"] == outputs[0][0]["id"]:
                primary_new_qty = new_qty
            conn.execute("UPDATE products SET quantity=?, updated_at=CURRENT_TIMESTAMP, updated_by=? WHERE id=?",
                         (new_qty, session.get("username"), product["id"]))
            log_movement(conn, product["id"], product["product_code"], product["name"], "in", qty,
                         f"Fabrication ({recipe['name']})", session.get("username"), qty_before, new_qty)

        # Trace cette fabrication rapide dans le même historique de production (Bons de Charge)
        # que "Nouvelle Production", afin qu'elle soit visible dans Historique des Productions
        # avec un numéro de lot et le détail des consommations. La colonne product_id/quantity
        # garde le premier produit (compat écrans/rapports existants) ; tous les produits générés
        # sont en outre enregistrés dans production_order_outputs.
        primary_product, primary_qty = outputs[0]
        number = next_number(conn, "production_orders", "BCH")
        lot_number = _next_lot_number(conn)
        cur = conn.execute("""
            INSERT INTO production_orders (number, date, responsible, product_id, product_code, product_name,
                quantity, recipe_id, status, notes, created_by, lot_count, units_per_lot, lot_number)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'Terminé', ?, ?, ?, ?, ?)
        """, (number, datetime.date.today().isoformat(), session.get("username"), primary_product["id"],
              primary_product["product_code"], primary_product["name"], primary_qty, recipe_id,
              "Fabrication rapide depuis la fiche recette", session.get("username"),
              lot_count, units_per_lot, lot_number))
        order_id = cur.lastrowid
        for product, qty in outputs:
            conn.execute("""
                INSERT INTO production_order_outputs (production_order_id, product_id, product_code, product_name, quantity)
                VALUES (?, ?, ?, ?, ?)
            """, (order_id, product["id"], product["product_code"], product["name"], qty))
        _record_lot_consumptions_multi(conn, order_id, lot_number, [(p["id"], q) for p, q in outputs], recipe_id, lot_count, session.get("username"))

        conn.commit()
        return jsonify({
            "success": True, "lot_number": lot_number, "number": number,
            "outputs": [{"product_id": p["id"], "product_name": p["name"], "quantity": q} for p, q in outputs],
            # Compat : les intégrations qui lisaient "quantity" reçoivent celle du produit principal.
            "quantity": primary_new_qty,
        })
    except Exception as exc:
        conn.rollback()
        return jsonify({"success": False, "error": str(exc)}), 500
    finally:
        conn.close()



@app.route("/api/recipes/<int:recipe_id>/notes", methods=["GET"])
@login_required
def get_recipe_notes(recipe_id):
    if session.get("role") not in ("admin", "administration"):
        return jsonify({"success": False, "error": "Ces notes sont réservées à l'administration"}), 403
    conn = get_db_connection()
    rows = conn.execute("SELECT * FROM recipe_notes WHERE recipe_id = ? ORDER BY created_at DESC", (recipe_id,)).fetchall()
    conn.close()
    return jsonify({"success": True, "notes": [dict(r) for r in rows]})


@app.route("/api/recipes/<int:recipe_id>/notes", methods=["POST"])
@module_required("recipes")
def add_recipe_note(recipe_id):
    data = request.get_json(force=True)
    note = (data.get("note") or "").strip()
    if not note:
        return jsonify({"success": False, "error": "La note ne peut pas être vide"}), 400
    conn = get_db_connection()
    conn.execute("INSERT INTO recipe_notes (recipe_id, note, created_by) VALUES (?, ?, ?)",
                 (recipe_id, note, session.get("username")))
    conn.commit()
    conn.close()
    return jsonify({"success": True, "message": "Note ajoutée"})


# ─────────────────────────────────────────────
# Clients
# ─────────────────────────────────────────────
@app.route("/api/clients", methods=["GET"])
@reference_required("clients")
def get_clients():
    conn = get_db_connection()
    rows = conn.execute("SELECT * FROM clients ORDER BY name").fetchall()
    conn.close()
    return jsonify({"success": True, "clients": [dict(r) for r in rows]})


VALID_PAYMENT_MODES = ["Espèces", "Chèque", "Virement bancaire", "Carte bancaire", "Traite", "Prélèvement bancaire", "Autre"]


def _normalize_allowed_payment_modes(data):
    """Retourne le JSON des modes de paiement autorisés à partir du payload.
    Liste vide ou absente = aucune restriction (tous les modes autorisés)."""
    import json
    modes = data.get("allowed_payment_modes")
    if modes is None:
        return "[]"
    if not isinstance(modes, list):
        return "[]"
    # Compatibilité : l'ancien libellé "Virement" est normalisé.
    modes = ["Virement bancaire" if m == "Virement" else m for m in modes]
    modes = [m for m in modes if m in VALID_PAYMENT_MODES]
    return json.dumps(modes)


@app.route("/api/clients", methods=["POST"])
@module_required("clients")
def create_client():
    data = request.get_json(force=True)
    if not (data.get("name") or "").strip():
        return jsonify({"success": False, "error": "Le nom du client ne peut pas être vide"}), 400
    discount = float(data.get("discount", 0) or 0)
    if discount < 0 or discount > 100:
        return jsonify({"success": False, "error": "La remise doit être comprise entre 0 et 100"}), 400
    # Seul l'administrateur peut définir l'alias et les modes de paiement autorisés
    alias = (data.get("alias") or "").strip() if session.get("role") == "admin" else ""
    allowed_modes = _normalize_allowed_payment_modes(data) if session.get("role") == "admin" else "[]"
    seller_id = data.get("seller_id") or None
    conn = get_db_connection()
    if seller_id and not conn.execute("SELECT 1 FROM sellers WHERE id=?", (seller_id,)).fetchone():
        conn.close()
        return jsonify({"success": False, "error": "Vendeur assigné introuvable"}), 400
    cur = conn.execute("""
        INSERT INTO clients (name, address, city, phone, email, discount, ice, alias, allowed_payment_modes, seller_id)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
    """, (data.get("name"), data.get("address", ""), data.get("city", ""), data.get("phone", ""),
          data.get("email", ""), discount, data.get("ice", ""), alias, allowed_modes, seller_id))
    conn.commit()
    cid = cur.lastrowid
    conn.close()
    return jsonify({"success": True, "id": cid})


@app.route("/api/clients/<int:client_id>", methods=["PUT"])
@module_required("clients")
def update_client(client_id):
    data = request.get_json(force=True)
    if not (data.get("name") or "").strip():
        return jsonify({"success": False, "error": "Le nom du client ne peut pas être vide"}), 400
    discount = float(data.get("discount", 0) or 0)
    if discount < 0 or discount > 100:
        return jsonify({"success": False, "error": "La remise doit être comprise entre 0 et 100"}), 400
    conn = get_db_connection()
    existing = conn.execute("SELECT * FROM clients WHERE id = ?", (client_id,)).fetchone()
    if not existing:
        conn.close()
        return jsonify({"success": False, "error": "Client introuvable"}), 404
    seller_id = data.get("seller_id", existing["seller_id"]) or None
    if seller_id and not conn.execute("SELECT 1 FROM sellers WHERE id=?", (seller_id,)).fetchone():
        conn.close()
        return jsonify({"success": False, "error": "Vendeur assigné introuvable"}), 400
    if session.get("role") == "admin":
        # L'administrateur peut modifier l'alias et les modes de paiement autorisés
        alias = (data.get("alias") or "").strip()
        allowed_modes = _normalize_allowed_payment_modes(data)
    else:
        # Les autres rôles ne modifient jamais ces deux champs (valeurs existantes conservées)
        alias = existing["alias"] or ""
        allowed_modes = existing["allowed_payment_modes"] or "[]"
    conn.execute("""
        UPDATE clients SET name=?, address=?, city=?, phone=?, email=?, discount=?, ice=?, alias=?, allowed_payment_modes=?, seller_id=? WHERE id=?
    """, (data.get("name"), data.get("address", ""), data.get("city", ""), data.get("phone", ""),
          data.get("email", ""), discount, data.get("ice", ""), alias, allowed_modes, seller_id, client_id))
    conn.commit()
    conn.close()
    return jsonify({"success": True})


@app.route("/api/clients/<int:client_id>", methods=["DELETE"])
@admin_required
def delete_client(client_id):
    conn = get_db_connection()
    if conn.execute("SELECT 1 FROM delivery_notes WHERE client_id=? LIMIT 1", (client_id,)).fetchone() or \
       conn.execute("SELECT 1 FROM invoices WHERE client_id=? LIMIT 1", (client_id,)).fetchone():
        conn.close()
        return jsonify({"success": False, "error": "Impossible de supprimer : ce client possède des bons de livraison ou factures"}), 400
    conn.execute("DELETE FROM clients WHERE id = ?", (client_id,))
    conn.commit()
    conn.close()
    return jsonify({"success": True})


@app.route("/api/clients/<int:client_id>/history", methods=["GET"])
@login_required
def client_history(client_id):
    conn = get_db_connection()
    deliveries = conn.execute("SELECT * FROM delivery_notes WHERE client_id=? ORDER BY date DESC", (client_id,)).fetchall()
    invoices = conn.execute("SELECT * FROM invoices WHERE client_id=? ORDER BY date DESC", (client_id,)).fetchall()
    returns = conn.execute("SELECT * FROM return_notes WHERE client_id=? ORDER BY date DESC", (client_id,)).fetchall()
    conn.close()
    return jsonify({
        "success": True,
        "deliveries": [dict(r) for r in deliveries],
        "invoices": [dict(r) for r in invoices],
        "returns": [dict(r) for r in returns],
    })


@app.route("/api/clients/<int:client_id>/statement", methods=["GET"])
@login_required
def client_statement(client_id):
    """Relevé de compte client : chronologie des BL (débit) et règlements (crédit),
    avec solde courant. Optionnellement filtré par période (date_start/date_end)."""
    conn = get_db_connection()
    client = conn.execute("SELECT * FROM clients WHERE id = ?", (client_id,)).fetchone()
    if not client:
        conn.close()
        return jsonify({"success": False, "error": "Client introuvable"}), 404

    date_start = request.args.get("date_start")
    date_end = request.args.get("date_end")

    dn_query = "SELECT id, number, date, total, status FROM delivery_notes WHERE client_id=? AND status != 'Annulé'"
    params = [client_id]
    if date_start:
        dn_query += " AND date >= ?"
        params.append(date_start)
    if date_end:
        dn_query += " AND date <= ?"
        params.append(date_end)
    deliveries = conn.execute(dn_query, params).fetchall()

    st_query = "SELECT id, delivery_note_id, date, payment_mode, amount FROM settlements WHERE client_id=?"
    sparams = [client_id]
    if date_start:
        st_query += " AND date >= ?"
        sparams.append(date_start)
    if date_end:
        st_query += " AND date <= ?"
        sparams.append(date_end)
    settlements = conn.execute(st_query, sparams).fetchall()

    dn_numbers = {r["id"]: r["number"] for r in conn.execute("SELECT id, number FROM delivery_notes").fetchall()}
    conn.close()

    lines = []
    for d in deliveries:
        lines.append({"date": d["date"], "type": "BL", "label": d["number"], "debit": round(d["total"], 2), "credit": 0.0, "ref_id": d["id"]})
    for s in settlements:
        bl_label = dn_numbers.get(s["delivery_note_id"], "?")
        lines.append({"date": s["date"], "type": "Règlement", "label": f"{s['payment_mode']} — {bl_label}", "debit": 0.0, "credit": round(s["amount"], 2), "ref_id": s["id"]})

    lines.sort(key=lambda l: (l["date"], l["type"]))

    balance = 0.0
    for l in lines:
        balance += l["debit"] - l["credit"]
        l["balance"] = round(balance, 2)

    return jsonify({
        "success": True,
        "client": {"id": client["id"], "name": client["name"]},
        "lines": lines,
        "final_balance": round(balance, 2),
    })


# ─────────────────────────────────────────────
# Fournisseurs
# ─────────────────────────────────────────────
@app.route("/api/suppliers", methods=["GET"])
@reference_required("suppliers")
def get_suppliers():
    conn = get_db_connection()
    rows = conn.execute("SELECT * FROM suppliers ORDER BY name").fetchall()
    conn.close()
    return jsonify({"success": True, "suppliers": [dict(r) for r in rows]})


@app.route("/api/suppliers", methods=["POST"])
@module_required("suppliers")
def create_supplier():
    data = request.get_json(force=True)
    if not (data.get("name") or "").strip():
        return jsonify({"success": False, "error": "Le nom du fournisseur ne peut pas être vide"}), 400
    conn = get_db_connection()
    cur = conn.execute("INSERT INTO suppliers (name, contact, phone, email, address) VALUES (?, ?, ?, ?, ?)",
                        (data.get("name"), data.get("contact", ""), data.get("phone", ""),
                         data.get("email", ""), data.get("address", "")))
    conn.commit()
    sid = cur.lastrowid
    conn.close()
    return jsonify({"success": True, "id": sid})


@app.route("/api/suppliers/<int:supplier_id>", methods=["PUT"])
@module_required("suppliers")
def update_supplier(supplier_id):
    data = request.get_json(force=True)
    conn = get_db_connection()
    conn.execute("UPDATE suppliers SET name=?, contact=?, phone=?, email=?, address=? WHERE id=?",
                 (data.get("name"), data.get("contact", ""), data.get("phone", ""),
                  data.get("email", ""), data.get("address", ""), supplier_id))
    conn.commit()
    conn.close()
    return jsonify({"success": True})


@app.route("/api/suppliers/<int:supplier_id>", methods=["DELETE"])
@admin_required
def delete_supplier(supplier_id):
    conn = get_db_connection()
    conn.execute("DELETE FROM suppliers WHERE id = ?", (supplier_id,))
    conn.commit()
    conn.close()
    return jsonify({"success": True})


# ─────────────────────────────────────────────
# Bons de Livraison
# ─────────────────────────────────────────────
@app.route("/api/delivery_notes", methods=["GET"])
@module_required("delivery_notes")
def get_delivery_notes():
    conn = get_db_connection()
    rows = conn.execute("SELECT * FROM delivery_notes ORDER BY date DESC, id DESC").fetchall()
    invoiced_rows = conn.execute("SELECT delivery_note_id, number FROM invoices WHERE delivery_note_id IS NOT NULL").fetchall()
    invoiced_map = {r["delivery_note_id"]: r["number"] for r in invoiced_rows}
    result = []
    for r in rows:
        items = conn.execute("SELECT * FROM delivery_items WHERE delivery_note_id = ?", (r["id"],)).fetchall()
        d = dict(r)
        d["items"] = [dict(i) for i in items]
        d["invoiced"] = r["id"] in invoiced_map
        d["invoice_number"] = invoiced_map.get(r["id"])
        result.append(d)
    conn.close()
    return jsonify({"success": True, "delivery_notes": result})


@app.route("/api/delivery_notes/<int:note_id>", methods=["GET"])
@module_required("delivery_notes")
def get_delivery_note(note_id):
    conn = get_db_connection()
    note = conn.execute("SELECT * FROM delivery_notes WHERE id = ?", (note_id,)).fetchone()
    if not note:
        conn.close()
        return jsonify({"success": False, "error": "Introuvable"}), 404
    items = conn.execute("SELECT * FROM delivery_items WHERE delivery_note_id = ?", (note_id,)).fetchall()
    existing_invoice = conn.execute("SELECT number FROM invoices WHERE delivery_note_id = ?", (note_id,)).fetchone()
    conn.close()
    d = dict(note)
    d["items"] = [dict(i) for i in items]
    d["invoiced"] = existing_invoice is not None
    d["invoice_number"] = existing_invoice["number"] if existing_invoice else None
    return jsonify({"success": True, "delivery_note": d})


def _compute_totals(items, discount_pct):
    subtotal = sum(float(i["quantity"]) * float(i["unit_price"]) for i in items)
    discount_amount = subtotal * (float(discount_pct) / 100.0)
    total = subtotal - discount_amount
    return round(subtotal, 2), round(discount_amount, 2), round(total, 2)


def _check_payment_mode_allowed(client, payment_mode):
    """Vérifie que le mode de paiement choisi fait partie des modes autorisés pour ce client.
    Une liste vide/absente signifie qu'aucune restriction n'est appliquée (comportement par défaut)."""
    import json
    try:
        allowed = json.loads(client["allowed_payment_modes"] or "[]")
    except Exception:
        allowed = []
    allowed = ["Virement bancaire" if m == "Virement" else m for m in allowed]
    if payment_mode == "Virement":
        payment_mode = "Virement bancaire"
    if not allowed:
        return None
    if payment_mode not in allowed:
        return f"Mode de paiement non autorisé pour ce client. Modes autorisés : {', '.join(allowed)}"
    return None


def _validate_delivery_items(conn, items):
    if not items:
        return "Le bon doit contenir au moins une ligne de produit"
    # Conversion explicite : accepte aussi bien des dicts (JSON) que des sqlite3.Row,
    # évite tout AttributeError si un Row est passé directement (.get() n'existe pas sur Row).
    items = [dict(it) for it in items]
    for it in items:
        qty = float(it.get("quantity", 0) or 0)
        if qty <= 0:
            return f"La quantité de {it.get('product_name', 'un produit')} doit être supérieure à zéro"
        product = conn.execute("SELECT * FROM products WHERE id = ?", (it["product_id"],)).fetchone()
        if not product:
            return f"Le produit {it.get('product_name', '')} n'existe pas"
        available = product["quantity"] - (product["reserved_quantity"] or 0)
        if qty > available:
            return f"Stock insuffisant pour {product['name']} : disponible {available}, demandé {qty}"
    return None


def _reserve_items(conn, items, sign, user):
    """sign = +1 pour réserver, -1 pour libérer la réservation."""
    for it in items:
        product = conn.execute("SELECT * FROM products WHERE id = ?", (it["product_id"],)).fetchone()
        if not product:
            continue
        new_reserved = max(0, (product["reserved_quantity"] or 0) + sign * float(it["quantity"]))
        conn.execute("UPDATE products SET reserved_quantity=? WHERE id=?", (new_reserved, product["id"]))


def _execute_delivery_stock(conn, items, note_number, user):
    """Décrémente le stock réel (livraison confirmée) et journalise chaque mouvement."""
    for it in items:
        product = conn.execute("SELECT * FROM products WHERE id = ?", (it["product_id"],)).fetchone()
        if not product:
            continue
        qty = float(it["quantity"])
        qty_before = product["quantity"]
        new_qty = qty_before - qty
        new_reserved = max(0, (product["reserved_quantity"] or 0) - qty)
        conn.execute("UPDATE products SET quantity=?, reserved_quantity=?, updated_at=CURRENT_TIMESTAMP, updated_by=? WHERE id=?",
                     (new_qty, new_reserved, user, product["id"]))
        log_movement(conn, product["id"], product["product_code"], product["name"], "out", qty,
                     f"Livraison ({note_number})", user, qty_before, new_qty)


@app.route("/api/delivery_notes", methods=["POST"])
@module_required("delivery_notes")
def create_delivery_note():

    data = request.get_json(force=True)
    items = data.get("items", [])

    conn = get_db_connection()

    client = conn.execute(
        "SELECT * FROM clients WHERE id = ?",
        (data.get("client_id"),)
    ).fetchone()

    if not client:
        conn.close()
        return jsonify({
            "success": False,
            "error": "Client introuvable"
        }), 400

    # Nom réel ou alias
    name_choice = data.get("client_name_choice", "real")

    if (
        name_choice == "alias"
        and client["alias"]
        and client["alias"].strip()
    ):
        client_display_name = client["alias"].strip()
    else:
        client_display_name = client["name"]

    err = _check_payment_mode_allowed(
        client,
        data.get("payment_mode", "Espèces")
    )

    if err:
        conn.close()
        return jsonify({
            "success": False,
            "error": err
        }), 400

    err = _validate_delivery_items(conn, items)

    if err:
        conn.close()
        return jsonify({
            "success": False,
            "error": err
        }), 400

    # Vendeur : si non fourni explicitement, reprend le vendeur assigné au client (PARTIE 12)
    seller_id = data.get("seller_id")
    if seller_id in (None, "", 0):
        seller_id = client["seller_id"]
    if seller_id and not conn.execute("SELECT 1 FROM sellers WHERE id=?", (seller_id,)).fetchone():
        conn.close()
        return jsonify({"success": False, "error": "Vendeur introuvable"}), 400

    subtotal, discount_amount, total = _compute_totals(
        items,
        client["discount"]
    )

    number = next_number(
        conn,
        "delivery_notes",
        "BL"
    )

    status = data.get(
        "status",
        "Brouillon"
    )

    declaration = data.get("declaration", "Non déclaré")
    if declaration not in ("Déclaré", "Non déclaré"):
        declaration = "Non déclaré"

    cur = conn.execute("""
        INSERT INTO delivery_notes (
            number,
            client_id,
            client_name,
            date,
            city,
            payment_mode,
            payment_mode_other,
            sale_type,
            due_date,
            mode_livraison,
            declaration,
            subtotal,
            discount_amount,
            total,
            status,
            created_by,
            seller_id
        )
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
    """, (
        number,
        client["id"],
        client_display_name,
        data.get("date"),
        data.get("city", ""),
        data.get("payment_mode", "Espèces"),
        data.get("payment_mode_other", ""),
        data.get("sale_type", "Comptant"),
        (data.get("due_date") or None),
        data.get("mode_livraison", "enlevement"),
        declaration,
        subtotal,
        discount_amount,
        total,
        status,
        session.get("username"),
        seller_id
    ))

    note_id = cur.lastrowid
    if "show_prices" in data:
        conn.execute("UPDATE delivery_notes SET show_prices=? WHERE id=?", (0 if str(data.get("show_prices")).lower() in ("0","false","non","none") else 1, note_id))
    for it in items:
        line_subtotal = float(it["quantity"]) * float(it["unit_price"])
        conn.execute("""
            INSERT INTO delivery_items (delivery_note_id, product_id, product_code, product_name, packaging, quantity, unit_price, subtotal)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
        """, (note_id, it["product_id"], it["product_code"], it["product_name"], it.get("packaging", ""),
              it["quantity"], it["unit_price"], line_subtotal))

    if status == "Validé":
        _execute_delivery_stock(conn, items, number, session.get("username"))
    else:
        _reserve_items(conn, items, +1, session.get("username"))

    # Règlement initial facultatif. Les règlements suivants sont ajoutés depuis État des règlements.
    try:
        initial_payment = round(float(data.get("initial_payment_amount", 0) or 0), 2)
    except Exception:
        initial_payment = 0
    sale_type_value = data.get("sale_type", "Comptant")
    if sale_type_value == "Comptant" and initial_payment <= 0:
        initial_payment = round(total, 2)
    if sale_type_value == "Avec acompte" and initial_payment <= 0:
        conn.rollback(); conn.close(); return jsonify({"success":False,"error":"Une vente avec acompte doit avoir un montant d'acompte supérieur à zéro"}),400
    if initial_payment > 0:
        if initial_payment > total + 0.01:
            conn.rollback(); conn.close(); return jsonify({"success":False,"error":"Le règlement initial dépasse le total de la BL"}),400
        initial_mode = data.get("initial_payment_mode") or data.get("payment_mode") or "Espèces"
        if initial_mode == "Virement": initial_mode = "Virement bancaire"
        if initial_mode not in VALID_PAYMENT_MODES:
            conn.rollback(); conn.close(); return jsonify({"success":False,"error":"Mode de règlement initial invalide"}),400
        conn.execute("INSERT INTO settlements(delivery_note_id,client_id,date,payment_mode,amount,check_number,bank,reference,created_by) VALUES(?,?,?,?,?,?,?,?,?)",
                     (note_id,client["id"],data.get("date") or datetime.date.today().isoformat(),initial_mode,initial_payment,data.get("check_number",""),data.get("bank",""),data.get("reference",""),session.get("username")))

    conn.commit()
    conn.close()
    return jsonify({"success": True, "id": note_id, "number": number})


@app.route("/api/delivery_notes/<int:note_id>", methods=["PUT"])
@module_required("delivery_notes")
def update_delivery_note(note_id):
    data = request.get_json(force=True)
    conn = get_db_connection()

    existing = conn.execute(
        "SELECT * FROM delivery_notes WHERE id = ?",
        (note_id,)
    ).fetchone()

    if not existing:
        conn.close()
        return jsonify({
            "success": False,
            "error": "Introuvable"
        }), 404

    if existing["status"] == "Validé" and session.get("role") != "admin":
        conn.close()
        return jsonify({
            "success": False,
            "error": "Document validé : modification réservée à l'administrateur"
        }), 403

    if existing["status"] == "Annulé":
        conn.close()
        return jsonify({"success": False, "error": "Un BL annulé ne peut plus être modifié"}), 400

    if existing["status"] == "Validé" and data.get("status") == "Annulé":
        conn.close()
        return jsonify({"success": False, "error": "Utilisez /cancel pour annuler un BL Validé (restitution du stock + motif obligatoire)"}), 400

    old_items = [
        dict(i)
        for i in conn.execute(
            "SELECT * FROM delivery_items WHERE delivery_note_id = ?",
            (note_id,)
        ).fetchall()
    ]

    new_status = data.get(
        "status",
        existing["status"]
    )

    # Client
    client_id = data.get(
        "client_id",
        existing["client_id"]
    )

    client = conn.execute(
        "SELECT * FROM clients WHERE id = ?",
        (client_id,)
    ).fetchone()

    if not client:
        conn.close()
        return jsonify({
            "success": False,
            "error": "Client introuvable"
        }), 400

    # Choix du nom réel / alias
    name_choice = data.get(
        "client_name_choice",
        "real"
    )

    if (
        name_choice == "alias"
        and client["alias"]
        and client["alias"].strip()
    ):
        client_display_name = client["alias"].strip()
    else:
        client_display_name = client["name"]

    if "show_prices" in data:
        conn.execute("UPDATE delivery_notes SET show_prices=? WHERE id=?", (0 if str(data.get("show_prices")).lower() in ("0","false","non","none") else 1, note_id))

    # Articles
    if "items" in data:

        items = data["items"]

        if existing["status"] == "Brouillon":
            _reserve_items(
                conn,
                old_items,
                -1,
                session.get("username")
            )

        err = _validate_delivery_items(
            conn,
            items
        )

        if err:

            if existing["status"] == "Brouillon":
                _reserve_items(
                    conn,
                    old_items,
                    +1,
                    session.get("username")
                )

            conn.close()

            return jsonify({
                "success": False,
                "error": err
            }), 400

        subtotal, discount_amount, total = _compute_totals(
            items,
            client["discount"]
        )

        conn.execute(
            "DELETE FROM delivery_items WHERE delivery_note_id = ?",
            (note_id,)
        )

        for it in items:

            line_subtotal = (
                float(it["quantity"])
                * float(it["unit_price"])
            )

            conn.execute("""
                INSERT INTO delivery_items (
                    delivery_note_id,
                    product_id,
                    product_code,
                    product_name,
                    packaging,
                    quantity,
                    unit_price,
                    subtotal
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """, (
                note_id,
                it["product_id"],
                it["product_code"],
                it["product_name"],
                it.get("packaging", ""),
                it["quantity"],
                it["unit_price"],
                line_subtotal
            ))

    else:

        subtotal = existing["subtotal"]
        discount_amount = existing["discount_amount"]
        total = existing["total"]

        items = old_items

    # Mode de paiement
    chosen_payment_mode = data.get(
        "payment_mode",
        existing["payment_mode"]
    )

    err = _check_payment_mode_allowed(
        client,
        chosen_payment_mode
    )

    if err:
        conn.close()

        return jsonify({
            "success": False,
            "error": err
        }), 400

    # Vendeur (PARTIE 12) — conserve la valeur existante si non fournie explicitement
    seller_id = data.get("seller_id", existing["seller_id"])
    if seller_id in ("", 0):
        seller_id = None
    if seller_id and not conn.execute("SELECT 1 FROM sellers WHERE id=?", (seller_id,)).fetchone():
        conn.close()
        return jsonify({"success": False, "error": "Vendeur introuvable"}), 400

    declaration = data.get("declaration", existing["declaration"] or "Non déclaré")
    if declaration not in ("Déclaré", "Non déclaré"):
        declaration = existing["declaration"] or "Non déclaré"

    # Mise à jour du Bon de Livraison
    conn.execute("""
        UPDATE delivery_notes
        SET
            client_id=?,
            client_name=?,
            date=?,
            city=?,
            payment_mode=?,
            payment_mode_other=?,
            sale_type=?,
            due_date=?,
            mode_livraison=?,
            declaration=?,
            subtotal=?,
            discount_amount=?,
            total=?,
            status=?,
            seller_id=?
        WHERE id=?
    """, (
        client["id"],
        client_display_name,
        data.get(
            "date",
            existing["date"]
        ),
        data.get(
            "city",
            existing["city"]
        ),
        chosen_payment_mode,
        data.get(
            "payment_mode_other",
            existing["payment_mode_other"]
        ),
        data.get("sale_type", existing["sale_type"] or "Comptant"),
        data.get("due_date", existing["due_date"]) or None,
        data.get("mode_livraison", existing["mode_livraison"] or "enlevement"),
        declaration,
        subtotal,
        discount_amount,
        total,
        new_status,
        seller_id,
        note_id
    ))

    # Brouillon -> Validé
    if (
        existing["status"] == "Brouillon"
        and new_status == "Validé"
    ):

        err = _validate_delivery_items(
            conn,
            items
        )

        if err:
            conn.close()

            return jsonify({
                "success": False,
                "error": err
            }), 400

        _reserve_items(
            conn,
            items,
            -1,
            session.get("username")
        )

        _execute_delivery_stock(
            conn,
            items,
            existing["number"],
            session.get("username")
        )

        log_audit(conn, session.get("username"), "VALIDATE_DELIVERY_NOTE", "delivery_note", note_id,
                  f"{existing['number']} — Brouillon → Validé")

    # Modification d'un brouillon
    elif (
        existing["status"] == "Brouillon"
        and new_status == "Brouillon"
        and "items" in data
    ):

        _reserve_items(
            conn,
            items,
            +1,
            session.get("username")
        )

    # Brouillon -> Annulé
    elif (
        existing["status"] == "Brouillon"
        and new_status == "Annulé"
    ):

        _reserve_items(
            conn,
            items,
            -1,
            session.get("username")
        )

    conn.commit()
    conn.close()

    return jsonify({
        "success": True
    })

@app.route("/api/delivery_notes/<int:note_id>/timeline", methods=["GET"])
@login_required
def delivery_note_timeline(note_id):
    """Chronologie d'un BL : création, validation, règlements, facturation, annulation."""
    conn = get_db_connection()
    dn = conn.execute("SELECT * FROM delivery_notes WHERE id = ?", (note_id,)).fetchone()
    if not dn:
        conn.close()
        return jsonify({"success": False, "error": "Introuvable"}), 404

    events = [{"date": dn["created_at"], "label": "Créé", "user": dn["created_by"]}]
    audit_rows = conn.execute(
        "SELECT * FROM audit_log WHERE entity_type='delivery_note' AND entity_id=? ORDER BY created_at",
        (note_id,)
    ).fetchall()
    for a in audit_rows:
        label = {"VALIDATE_DELIVERY_NOTE": "Validé", "CANCEL_DELIVERY_NOTE": "Annulé"}.get(a["action"], a["action"])
        events.append({"date": a["created_at"], "label": label, "user": a["username"], "details": a["details"]})

    settlements = conn.execute("SELECT * FROM settlements WHERE delivery_note_id = ? ORDER BY date", (note_id,)).fetchall()
    for s in settlements:
        events.append({"date": s["date"], "label": f"Règlement — {s['amount']} DH ({s['payment_mode']})", "user": s["created_by"]})

    invoice = conn.execute("SELECT * FROM invoices WHERE delivery_note_id = ?", (note_id,)).fetchone()
    if invoice:
        events.append({"date": invoice["created_at"], "label": f"Facturé ({invoice['number']})", "user": invoice["created_by"]})

    conn.close()
    events.sort(key=lambda e: e["date"] or "")
    return jsonify({"success": True, "events": events})


@app.route("/api/delivery_notes/<int:note_id>", methods=["DELETE"])
@admin_required
def delete_delivery_note(note_id):
    """Suppression physique réservée aux BL Brouillon (n'ont jamais touché le stock).
    Un BL Validé doit obligatoirement passer par /cancel (restitution du stock,
    vérifications de sécurité et traçabilité) ; un BL déjà Annulé ne doit pas être
    supprimé pour préserver l'historique."""
    conn = get_db_connection()
    existing = conn.execute("SELECT * FROM delivery_notes WHERE id = ?", (note_id,)).fetchone()
    if not existing:
        conn.close()
        return jsonify({"success": False, "error": "Introuvable"}), 404
    if existing["status"] == "Validé":
        conn.close()
        return jsonify({"success": False, "error": "Un BL Validé ne peut pas être supprimé directement : utilisez \"Annuler\" pour restituer le stock correctement"}), 400
    if existing["status"] == "Annulé":
        conn.close()
        return jsonify({"success": False, "error": "Un BL déjà annulé ne peut pas être supprimé (historique conservé)"}), 400
    items = [dict(i) for i in conn.execute("SELECT * FROM delivery_items WHERE delivery_note_id = ?", (note_id,)).fetchall()]
    try:
        _reserve_items(conn, items, -1, session.get("username"))
        conn.execute("DELETE FROM delivery_items WHERE delivery_note_id = ?", (note_id,))
        conn.execute("DELETE FROM delivery_notes WHERE id = ?", (note_id,))
        log_audit(conn, session.get("username"), "DELETE_DELIVERY_NOTE", "delivery_note", note_id,
                  f"{existing['number']} — statut {existing['status']}")
        conn.commit()
        conn.close()
        return jsonify({"success": True})
    except Exception as exc:
        conn.rollback()
        conn.close()
        return jsonify({"success": False, "error": str(exc)}), 500


@app.route("/api/delivery_notes/<int:note_id>/cancel", methods=["POST"])
@module_full_access_required("delivery_notes")
def cancel_delivery_note(note_id):
    """Annule un BL déjà Validé : restitue au stock les quantités livrées et trace
    l'opération. Ne supprime jamais le BL : conserve un historique complet.
    Bloqué si une facture a déjà été émise à partir de ce BL (annuler la facture d'abord)."""
    data = request.get_json(force=True) or {}
    reason = (data.get("reason") or "").strip()
    if not reason:
        return jsonify({"success": False, "error": "Le motif de l'annulation est obligatoire"}), 400

    conn = get_db_connection()
    try:
        existing = conn.execute("SELECT * FROM delivery_notes WHERE id = ?", (note_id,)).fetchone()
        if not existing:
            return jsonify({"success": False, "error": "Introuvable"}), 404
        if existing["status"] == "Annulé":
            return jsonify({"success": False, "error": "Ce BL est déjà annulé"}), 400
        if existing["status"] != "Validé":
            return jsonify({"success": False, "error": "Seul un BL Validé peut être annulé (utilisez la suppression pour un Brouillon)"}), 400

        invoice = conn.execute("SELECT number FROM invoices WHERE delivery_note_id = ? AND status != 'Annulé'", (note_id,)).fetchone()
        if invoice:
            return jsonify({"success": False, "error": f"Ce BL a déjà été facturé (facture {invoice['number']}) : annulez d'abord la facture"}), 400

        existing_settlement = conn.execute("SELECT id FROM settlements WHERE delivery_note_id = ?", (note_id,)).fetchone()
        if existing_settlement:
            return jsonify({"success": False, "error": "Ce BL a déjà des règlements enregistrés : traitez d'abord le remboursement avant d'annuler"}), 400

        items = conn.execute("SELECT * FROM delivery_items WHERE delivery_note_id = ?", (note_id,)).fetchall()
        for it in items:
            product = conn.execute("SELECT * FROM products WHERE id = ?", (it["product_id"],)).fetchone()
            if product:
                qty_before = product["quantity"]
                new_qty = qty_before + it["quantity"]
                conn.execute("UPDATE products SET quantity=?, updated_at=CURRENT_TIMESTAMP, updated_by=? WHERE id=?",
                             (new_qty, session.get("username"), product["id"]))
                log_movement(conn, product["id"], product["product_code"], product["name"], "in", it["quantity"],
                             f"Annulation BL ({existing['number']})", session.get("username"), qty_before, new_qty)

        conn.execute(
            "UPDATE delivery_notes SET status='Annulé', cancelled_at=CURRENT_TIMESTAMP, cancelled_by=?, cancellation_reason=? WHERE id=?",
            (session.get("username"), reason, note_id)
        )
        log_audit(conn, session.get("username"), "CANCEL_DELIVERY_NOTE", "delivery_note", note_id,
                  f"{existing['number']} — motif : {reason}")
        conn.commit()
        return jsonify({"success": True})
    except Exception as exc:
        conn.rollback()
        return jsonify({"success": False, "error": str(exc)}), 500
    finally:
        conn.close()


# ─────────────────────────────────────────────
# Règlements clients / État des règlements
# ─────────────────────────────────────────────
def _settlement_status(total, paid, sale_type=None, due_date=None):
    total = float(total or 0)
    paid = round(float(paid or 0), 2)
    remaining = round(max(total - paid, 0), 2)
    if total <= 0 or paid <= 0:
        base_status = "Impayé"
    elif paid + 0.01 >= total:
        return "Payé", 0.0
    else:
        base_status = "Partiel"
    # "En retard" n'est utilisé que si une échéance réelle existe et est dépassée (Crédit uniquement) —
    # jamais déduit arbitrairement, conformément à la consigne (PARTIE 10 du cahier des charges).
    if sale_type == "À crédit" and due_date:
        try:
            if datetime.date.fromisoformat(str(due_date)[:10]) < datetime.date.today():
                return "En retard", remaining
        except (ValueError, TypeError):
            pass
    return base_status, remaining

@app.route("/api/settlements", methods=["GET"])
@module_required("settlements")
def get_settlements():
    conn = get_db_connection()
    start = request.args.get("start")
    end = request.args.get("end")
    client_id = request.args.get("client_id")
    sale_type = request.args.get("sale_type")
    payment_mode = request.args.get("payment_mode")
    status_filter = request.args.get("status")
    seller_id = request.args.get("seller_id")
    clauses = ["dn.status != 'Annulé'"]
    params = []
    if start:
        clauses.append("dn.date >= ?"); params.append(start)
    if end:
        clauses.append("dn.date <= ?"); params.append(end)
    if client_id:
        clauses.append("dn.client_id = ?"); params.append(client_id)
    if sale_type:
        clauses.append("dn.sale_type = ?"); params.append(sale_type)
    if seller_id:
        clauses.append("dn.seller_id = ?"); params.append(seller_id)
    where = " AND ".join(clauses)
    notes = conn.execute(f"""
        SELECT dn.*, c.name AS client_real_name,
               COALESCE(s.name, '') AS seller_name,
               COALESCE((SELECT SUM(st.amount) FROM settlements st WHERE st.delivery_note_id = dn.id), 0) AS paid_amount,
               COALESCE((SELECT GROUP_CONCAT(DISTINCT st.payment_mode) FROM settlements st WHERE st.delivery_note_id = dn.id), '') AS payment_modes
        FROM delivery_notes dn
        JOIN clients c ON c.id = dn.client_id
        LEFT JOIN sellers s ON s.id = dn.seller_id
        WHERE {where}
        ORDER BY dn.date DESC, dn.id DESC
    """, params).fetchall()
    rows=[]
    for n in notes:
        status, remaining = _settlement_status(n["total"], n["paid_amount"], n["sale_type"], n["due_date"])
        if payment_mode:
            modes = (n["payment_modes"] or "").split(",")
            if payment_mode not in modes and not (payment_mode == "Virement bancaire" and "Virement" in modes):
                continue
        if status_filter and status != status_filter:
            continue
        d = dict(n)
        d.update({
            "paid": round(float(n["paid_amount"] or 0), 2),
            "remaining": remaining,
            "settlement_status": status,
            "mode_display": n["payment_modes"] or n["payment_mode"] or "-",
        })
        rows.append(d)

    total_sales = round(sum(float(r["total"] or 0) for r in rows), 2)
    total_paid = round(sum(float(r["paid"] or 0) for r in rows), 2)
    total_remaining = round(sum(float(r["remaining"] or 0) for r in rows), 2)
    summary = {
        "total_sales": total_sales,
        "total_paid": total_paid,
        "total_remaining": total_remaining,
        "paid": sum(1 for r in rows if r["settlement_status"] == "Payé"),
        "partial": sum(1 for r in rows if r["settlement_status"] == "Partiel"),
        "unpaid": sum(1 for r in rows if r["settlement_status"] in ("Impayé", "En retard")),
    }
    conn.close()
    return jsonify({"success": True, "settlements": rows, "summary": summary})


@app.route("/api/delivery_notes/<int:note_id>/settlements", methods=["GET"])
@module_required("settlements")
def get_delivery_settlements(note_id):
    conn = get_db_connection()
    note = conn.execute("SELECT * FROM delivery_notes WHERE id=?", (note_id,)).fetchone()
    if not note:
        conn.close()
        return jsonify({"success": False, "error": "BL introuvable"}), 404

    rows = conn.execute(
        "SELECT * FROM settlements WHERE delivery_note_id=? ORDER BY date DESC, id DESC", (note_id,)
    ).fetchall()
    paid = conn.execute(
        "SELECT COALESCE(SUM(amount),0) AS total FROM settlements WHERE delivery_note_id=?", (note_id,)
    ).fetchone()["total"]
    status, remaining = _settlement_status(note["total"], paid, note["sale_type"], note["due_date"])
    conn.close()
    return jsonify({
        "success": True,
        "settlements": [dict(r) for r in rows],
        "paid": paid,
        "remaining": remaining,
        "status": status,
        "total": note["total"],
    })


@app.route("/api/delivery_notes/<int:note_id>/settlements", methods=["POST"])
@module_full_access_required("settlements")
@idempotent
def create_settlement(note_id):
    data = request.get_json(force=True)
    conn = get_db_connection()
    note = conn.execute("SELECT * FROM delivery_notes WHERE id=?", (note_id,)).fetchone()
    if not note:
        conn.close()
        return jsonify({"success": False, "error": "BL introuvable"}), 404
    if note["status"] == "Annulé":
        conn.close()
        return jsonify({"success": False, "error": "Impossible de régler une BL annulée"}), 400

    mode = data.get("payment_mode") or ""
    if mode == "Virement":
        mode = "Virement bancaire"
    if mode not in VALID_PAYMENT_MODES:
        conn.close()
        return jsonify({"success": False, "error": "Mode de règlement invalide"}), 400

    client = conn.execute("SELECT * FROM clients WHERE id=?", (note["client_id"],)).fetchone()
    err = _check_payment_mode_allowed(client, mode)
    if err:
        conn.close()
        return jsonify({"success": False, "error": err}), 400

    try:
        amount = round(float(data.get("amount", 0) or 0), 2)
    except (TypeError, ValueError):
        amount = 0
    if amount <= 0:
        conn.close()
        return jsonify({"success": False, "error": "Le montant doit être supérieur à zéro"}), 400

    try:
        paid = conn.execute(
            "SELECT COALESCE(SUM(amount),0) AS total FROM settlements WHERE delivery_note_id=?", (note_id,)
        ).fetchone()["total"]
        remaining = max(float(note["total"] or 0) - float(paid or 0), 0)
        if amount > remaining + 0.01:
            conn.close()
            return jsonify({"success": False, "error": f"Le montant dépasse le reste à payer ({remaining:.2f} DH)"}), 400

        cur = conn.execute("""
            INSERT INTO settlements(delivery_note_id, client_id, date, payment_mode, amount, check_number, bank, reference, notes, created_by)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """, (
            note_id, note["client_id"], data.get("date") or datetime.date.today().isoformat(), mode, amount,
            data.get("check_number", ""), data.get("bank", ""), data.get("reference", ""), data.get("notes", ""),
            session.get("username"),
        ))
        sid = cur.lastrowid
        log_audit(conn, session.get("username"), "CREATE_SETTLEMENT", "settlement", sid,
                  details=f"Règlement {amount} DH ({mode}) sur BL {note['number']}")
        _left = round(remaining - amount, 2)
        notify(conn, "settlement_partial" if _left > 0.01 else "settlement_complete",
               "Règlement partiel" if _left > 0.01 else "Règlement enregistré (soldé)",
               f"{note['number']} — {note['client_name']}\nMontant : {amount} DH" + (f"\nReste : {_left} DH" if _left > 0.01 else ""),
               "settlements", priority="ALERTE" if _left > 0.01 else "SUCCES", entity_type="delivery_note", entity_id=note_id,
               section="settlements", dedup_key=f"evt:reg:{sid}")
        conn.commit()
        conn.close()
        return jsonify({"success": True, "id": sid})
    except Exception as exc:
        conn.rollback()
        conn.close()
        return jsonify({"success": False, "error": str(exc)}), 500


@app.route("/api/settlements/<int:settlement_id>", methods=["DELETE"])
@module_full_access_required("settlements")
def delete_settlement(settlement_id):
    conn = get_db_connection()
    row = conn.execute("SELECT * FROM settlements WHERE id=?", (settlement_id,)).fetchone()
    if not row:
        conn.close()
        return jsonify({"success": False, "error": "Règlement introuvable"}), 404
    try:
        conn.execute("DELETE FROM settlements WHERE id=?", (settlement_id,))
        log_audit(conn, session.get("username"), "DELETE_SETTLEMENT", "settlement", settlement_id,
                  details=f"Règlement supprimé : {row['amount']} DH ({row['payment_mode']})",
                  old_value=row["amount"], new_value=0)
        conn.commit()
        conn.close()
        return jsonify({"success": True})
    except Exception as exc:
        conn.rollback()
        conn.close()
        return jsonify({"success": False, "error": str(exc)}), 500


@app.route("/api/sales_recap", methods=["GET"])
@module_required("sales_recap")
def sales_recap():
    conn = get_db_connection()
    start = request.args.get("start")
    end = request.args.get("end")
    client_id = request.args.get("client_id")
    clauses = ["dn.status != 'Annulé'"]
    params = []
    if start:
        clauses.append("dn.date >= ?")
        params.append(start)
    if end:
        clauses.append("dn.date <= ?")
        params.append(end)
    if client_id:
        clauses.append("dn.client_id = ?")
        params.append(client_id)

    notes = conn.execute(f"""
        SELECT dn.*, c.name AS current_client_name, COALESCE(s.name,'') seller_name,
               COALESCE((SELECT SUM(st.amount) FROM settlements st WHERE st.delivery_note_id=dn.id),0) paid_amount
        FROM delivery_notes dn
        JOIN clients c ON c.id = dn.client_id
        LEFT JOIN sellers s ON s.id = dn.seller_id
        WHERE {' AND '.join(clauses)}
        ORDER BY dn.date DESC, dn.id DESC
    """, params).fetchall()

    # Regroupement par client (une ligne de synthèse par client — PARTIE 5/6)
    grouped = {}
    for n in notes:
        key = n["client_id"]
        g = grouped.setdefault(key, {
            "client_id": key, "client": n["current_client_name"],
            "total_sales": 0, "nb_bl": 0, "paid": 0, "remaining": 0, "last_order": n["date"],
        })
        g["total_sales"] += float(n["total"] or 0)
        g["nb_bl"] += 1
        g["paid"] += float(n["paid_amount"] or 0)
        g["last_order"] = max(g["last_order"], n["date"])
    for g in grouped.values():
        g["total_sales"] = round(g["total_sales"], 2)
        g["paid"] = round(g["paid"], 2)
        g["remaining"] = round(max(g["total_sales"] - g["paid"], 0), 2)

    # Détail ligne par ligne (vue complète — PARTIE 6)
    details = []
    for n in notes:
        paid = float(n["paid_amount"] or 0)
        status, remaining = _settlement_status(n["total"], paid, n["sale_type"], n["due_date"])
        details.append({
            "date": n["date"], "bl": n["number"], "client": n["current_client_name"],
            "seller": n["seller_name"] or "-", "total": n["total"], "paid": paid, "remaining": remaining,
            "status": status, "sale_type": n["sale_type"], "payment_mode": n["payment_mode"] or "-",
        })
    conn.close()
    return jsonify({
        "success": True,
        "clients": sorted(grouped.values(), key=lambda x: x["total_sales"], reverse=True),
        "details": details,
    })

@app.route("/api/delivery_notes/<int:note_id>/create_invoice", methods=["POST"])
@module_full_access_required("invoices")
def create_invoice_from_delivery(note_id):
    conn = get_db_connection()
    note = conn.execute("SELECT * FROM delivery_notes WHERE id = ?", (note_id,)).fetchone()
    if not note:
        conn.close()
        return jsonify({"success": False, "error": "Bon de livraison introuvable"}), 404
    # Empêche la création de plusieurs factures pour le même BL (double-clic, requêtes concurrentes, etc.)
    existing_invoice = conn.execute("SELECT id, number FROM invoices WHERE delivery_note_id = ?", (note_id,)).fetchone()
    if existing_invoice:
        conn.close()
        return jsonify({"success": False, "error": f"Ce bon de livraison est déjà facturé (facture {existing_invoice['number']})"}), 400

    # Règle métier : un BL "Non déclaré" ne peut pas être facturé.
    if (note["declaration"] or "Non déclaré") != "Déclaré":
        conn.close()
        return jsonify({"success": False, "error": "Ce BL est marqué comme Non déclaré et ne peut pas être facturé."}), 400

    items = conn.execute("SELECT * FROM delivery_items WHERE delivery_note_id = ?", (note_id,)).fetchall()

    subtotal_brut = note["subtotal"]
    discount_amount = note["discount_amount"]
    ht = subtotal_brut - discount_amount
    tva = round(ht * 0.20, 2)
    ttc = round(ht + tva, 2)

    # Règle métier : Date Facture = Date BL + 1 jour (jamais la date système du jour).
    bl_date = datetime.datetime.strptime(note["date"], "%Y-%m-%d").date()
    invoice_date = (bl_date + datetime.timedelta(days=1)).isoformat()

    number = next_number(conn, "invoices", "C")
    cur = conn.execute("""
        INSERT INTO invoices (number, client_id, client_name, date, payment_mode, payment_mode_other,
            subtotal_brut, discount_amount, ht, tva, ttc, status, delivery_note_id, created_by)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
    """, (number, note["client_id"], note["client_name"], invoice_date,
          note["payment_mode"], note["payment_mode_other"], subtotal_brut, discount_amount,
          round(ht, 2), tva, ttc, "Brouillon", note_id, session.get("username")))
    invoice_id = cur.lastrowid
    for it in items:
        conn.execute("""
            INSERT INTO invoice_items (invoice_id, product_id, product_code, product_name, packaging, category, quantity, unit_price, subtotal)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
        """, (invoice_id, it["product_id"], it["product_code"], it["product_name"], it["packaging"],
              "", it["quantity"], it["unit_price"], it["subtotal"]))
    conn.commit()
    conn.close()
    return jsonify({"success": True, "invoice_id": invoice_id, "number": number})


# ─────────────────────────────────────────────
# Factures
# ─────────────────────────────────────────────
@app.route("/api/invoices", methods=["GET"])
@module_full_access_required("invoices")
def get_invoices():
    conn = get_db_connection()
    rows = conn.execute("SELECT * FROM invoices ORDER BY date DESC, id DESC").fetchall()
    result = []
    for r in rows:
        items = conn.execute("SELECT * FROM invoice_items WHERE invoice_id = ?", (r["id"],)).fetchall()
        d = dict(r)
        d["items"] = [dict(i) for i in items]
        result.append(d)
    conn.close()
    return jsonify({"success": True, "invoices": result})


@app.route("/api/invoices/<int:invoice_id>", methods=["GET"])
@module_full_access_required("invoices")
def get_invoice(invoice_id):
    conn = get_db_connection()
    inv = conn.execute("SELECT * FROM invoices WHERE id = ?", (invoice_id,)).fetchone()
    if not inv:
        conn.close()
        return jsonify({"success": False, "error": "Introuvable"}), 404
    items = conn.execute("SELECT * FROM invoice_items WHERE invoice_id = ?", (invoice_id,)).fetchall()
    conn.close()
    d = dict(inv)
    d["items"] = [dict(i) for i in items]
    return jsonify({"success": True, "invoice": d})


@app.route("/api/invoices", methods=["POST"])
@module_full_access_required("invoices")
@idempotent
def create_invoice():
    data = request.get_json(force=True)
    items = data.get("items", [])
    conn = get_db_connection()
    client = conn.execute("SELECT * FROM clients WHERE id = ?", (data.get("client_id"),)).fetchone()
    if not client:
        conn.close()
        return jsonify({"success": False, "error": "Client introuvable"}), 400
    err = _check_payment_mode_allowed(client, data.get("payment_mode", "Espèces"))
    if err:
        conn.close()
        return jsonify({"success": False, "error": err}), 400
    try:
        subtotal_brut, discount_amount, ht = _compute_totals(items, client["discount"])
        tva = round(ht * 0.20, 2)
        ttc = round(ht + tva, 2)
        number = next_number(conn, "invoices", "C")
        cur = conn.execute("""
            INSERT INTO invoices (number, client_id, client_name, date, payment_mode, payment_mode_other,
                subtotal_brut, discount_amount, ht, tva, ttc, status, delivery_note_id, created_by)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """, (number, client["id"], client["name"], data.get("date"), data.get("payment_mode", "Espèces"),
              data.get("payment_mode_other", ""), subtotal_brut, discount_amount, ht, tva, ttc,
              data.get("status", "Brouillon"), data.get("delivery_note_id"), session.get("username")))
        invoice_id = cur.lastrowid
        for it in items:
            line_subtotal = float(it["quantity"]) * float(it["unit_price"])
            conn.execute("""
                INSERT INTO invoice_items (invoice_id, product_id, product_code, product_name, packaging, category, quantity, unit_price, subtotal)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """, (invoice_id, it["product_id"], it["product_code"], it["product_name"], it.get("packaging", ""),
                  it.get("category", ""), it["quantity"], it["unit_price"], line_subtotal))
        log_audit(conn, session.get("username"), "CREATE_INVOICE", "invoice", invoice_id,
                  details=f"Facture {number} créée, {ttc} DH TTC")
        notify(conn, "invoice_created", "Nouvelle facture", f"{number}", "invoices", entity_type="invoice", entity_id=invoice_id,
               section="invoices", dedup_key=f"evt:fac:{invoice_id}")
        conn.commit()
        conn.close()
        return jsonify({"success": True, "id": invoice_id, "number": number})
    except Exception as exc:
        conn.rollback()
        conn.close()
        return jsonify({"success": False, "error": str(exc)}), 500


@app.route("/api/invoices/<int:invoice_id>", methods=["PUT"])
@module_full_access_required("invoices")
def update_invoice(invoice_id):
    data = request.get_json(force=True)
    conn = get_db_connection()
    existing = conn.execute("SELECT * FROM invoices WHERE id = ?", (invoice_id,)).fetchone()
    if not existing:
        conn.close()
        return jsonify({"success": False, "error": "Introuvable"}), 404
    if existing["status"] == "Annulé":
        conn.close()
        return jsonify({"success": False, "error": "Une facture annulée ne peut plus être modifiée"}), 400
    if existing["status"] == "Validé" and session.get("role") != "admin":
        conn.close()
        return jsonify({"success": False, "error": "Document validé : modification réservée à l'administrateur"}), 403
    new_status = data.get("status", existing["status"])
    if new_status == "Annulé":
        conn.close()
        return jsonify({"success": False, "error": "Utilisez /cancel pour annuler une facture (motif obligatoire)"}), 400
    try:
        conn.execute("UPDATE invoices SET status=? WHERE id=?", (new_status, invoice_id))
        if new_status == "Validé" and existing["status"] != "Validé":
            log_audit(conn, session.get("username"), "VALIDATE_INVOICE", "invoice", invoice_id,
                      f"{existing['number']} — Brouillon → Validé", old_value="Brouillon", new_value="Validé")
        conn.commit()
        conn.close()
        return jsonify({"success": True})
    except Exception as exc:
        conn.rollback()
        conn.close()
        return jsonify({"success": False, "error": str(exc)}), 500


@app.route("/api/invoices/<int:invoice_id>/timeline", methods=["GET"])
@login_required
def invoice_timeline(invoice_id):
    conn = get_db_connection()
    inv = conn.execute("SELECT * FROM invoices WHERE id = ?", (invoice_id,)).fetchone()
    if not inv:
        conn.close()
        return jsonify({"success": False, "error": "Introuvable"}), 404
    events = [{"date": inv["created_at"], "label": "Créée", "user": inv["created_by"]}]
    audit_rows = conn.execute(
        "SELECT * FROM audit_log WHERE entity_type='invoice' AND entity_id=? ORDER BY created_at",
        (invoice_id,)
    ).fetchall()
    for a in audit_rows:
        label = {"VALIDATE_INVOICE": "Validée", "CANCEL_INVOICE": "Annulée"}.get(a["action"], a["action"])
        events.append({"date": a["created_at"], "label": label, "user": a["username"], "details": a["details"]})
    conn.close()
    events.sort(key=lambda e: e["date"] or "")
    return jsonify({"success": True, "events": events})


@app.route("/api/invoices/<int:invoice_id>", methods=["DELETE"])
@admin_required
def delete_invoice(invoice_id):
    """Suppression physique réservée aux factures Brouillon. Une facture Validée doit
    obligatoirement passer par /cancel (traçabilité) ; une facture déjà Annulée ne doit
    pas être supprimée pour préserver l'historique."""
    conn = get_db_connection()
    existing = conn.execute("SELECT * FROM invoices WHERE id = ?", (invoice_id,)).fetchone()
    if not existing:
        conn.close()
        return jsonify({"success": False, "error": "Introuvable"}), 404
    if existing["status"] == "Validé":
        conn.close()
        return jsonify({"success": False, "error": "Une facture Validée ne peut pas être supprimée directement : utilisez \"Annuler\""}), 400
    if existing["status"] == "Annulé":
        conn.close()
        return jsonify({"success": False, "error": "Une facture déjà annulée ne peut pas être supprimée (historique conservé)"}), 400
    try:
        conn.execute("DELETE FROM invoice_items WHERE invoice_id = ?", (invoice_id,))
        conn.execute("DELETE FROM invoices WHERE id = ?", (invoice_id,))
        log_audit(conn, session.get("username"), "DELETE_INVOICE", "invoice", invoice_id,
                  f"{existing['number']} — statut {existing['status']}")
        conn.commit()
        conn.close()
        return jsonify({"success": True})
    except Exception as exc:
        conn.rollback()
        conn.close()
        return jsonify({"success": False, "error": str(exc)}), 500


@app.route("/api/invoices/<int:invoice_id>/cancel", methods=["POST"])
@module_full_access_required("invoices")
def cancel_invoice(invoice_id):
    """Annule une facture déjà Validée. Ne touche pas au stock (le stock a été déduit au
    niveau du BL, pas de la facture) : change uniquement le statut, avec motif et audit.
    Ne supprime jamais la facture : conserve l'historique complet."""
    data = request.get_json(force=True) or {}
    reason = (data.get("reason") or "").strip()
    if not reason:
        return jsonify({"success": False, "error": "Le motif de l'annulation est obligatoire"}), 400
    conn = get_db_connection()
    try:
        existing = conn.execute("SELECT * FROM invoices WHERE id = ?", (invoice_id,)).fetchone()
        if not existing:
            return jsonify({"success": False, "error": "Introuvable"}), 404
        if existing["status"] == "Annulé":
            return jsonify({"success": False, "error": "Cette facture est déjà annulée"}), 400
        if existing["status"] != "Validé":
            return jsonify({"success": False, "error": "Seule une facture Validée peut être annulée (utilisez la suppression pour un Brouillon)"}), 400
        conn.execute(
            "UPDATE invoices SET status='Annulé', cancelled_at=CURRENT_TIMESTAMP, cancelled_by=?, cancellation_reason=? WHERE id=?",
            (session.get("username"), reason, invoice_id)
        )
        log_audit(conn, session.get("username"), "CANCEL_INVOICE", "invoice", invoice_id,
                  f"{existing['number']} — motif : {reason}")
        conn.commit()
        return jsonify({"success": True})
    except Exception as exc:
        conn.rollback()
        return jsonify({"success": False, "error": str(exc)}), 500
    finally:
        conn.close()


# ─────────────────────────────────────────────
# Bons de Retour
# ─────────────────────────────────────────────
@app.route("/api/return_notes", methods=["GET"])
@module_required("return_notes")
def get_return_notes():
    conn = get_db_connection()
    rows = conn.execute("SELECT * FROM return_notes ORDER BY date DESC, id DESC").fetchall()
    result = []
    for r in rows:
        items = conn.execute("SELECT * FROM return_items WHERE return_note_id = ?", (r["id"],)).fetchall()
        d = dict(r)
        d["items"] = [dict(i) for i in items]
        result.append(d)
    conn.close()
    return jsonify({"success": True, "return_notes": result})


@app.route("/api/return_notes/<int:note_id>", methods=["GET"])
@module_required("return_notes")
def get_return_note(note_id):
    conn = get_db_connection()
    note = conn.execute("SELECT * FROM return_notes WHERE id = ?", (note_id,)).fetchone()
    if not note:
        conn.close()
        return jsonify({"success": False, "error": "Introuvable"}), 404
    items = conn.execute("SELECT * FROM return_items WHERE return_note_id = ?", (note_id,)).fetchall()
    conn.close()
    d = dict(note)
    d["items"] = [dict(i) for i in items]
    return jsonify({"success": True, "return_note": d})


@app.route("/api/return_notes", methods=["POST"])
@module_full_access_required("return_notes")
@idempotent
def create_return_note():
    data = request.get_json(force=True)
    items = data.get("items", [])
    conn = get_db_connection()
    client = conn.execute("SELECT * FROM clients WHERE id = ?", (data.get("client_id"),)).fetchone()
    if not client:
        conn.close()
        return jsonify({"success": False, "error": "Client introuvable"}), 400
    try:
        number = next_number(conn, "return_notes", "BR")
        cur = conn.execute("""
            INSERT INTO return_notes (number, client_id, client_name, date, status, created_by)
            VALUES (?, ?, ?, ?, ?, ?)
        """, (number, client["id"], client["name"], data.get("date"), data.get("status", "Brouillon"), session.get("username")))
        note_id = cur.lastrowid
        for it in items:
            conn.execute("""
                INSERT INTO return_items (return_note_id, product_id, product_code, product_name, packaging, quantity, condition, observation)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """, (note_id, it["product_id"], it["product_code"], it["product_name"], it.get("packaging", ""),
                  it["quantity"], it.get("condition", "Normal"), it.get("observation", "")))
            if it.get("condition", "Normal") == "Normal":
                product = conn.execute("SELECT * FROM products WHERE id = ?", (it["product_id"],)).fetchone()
                if product:
                    qty_before = product["quantity"]
                    new_qty = qty_before + float(it["quantity"])
                    conn.execute("UPDATE products SET quantity=?, updated_at=CURRENT_TIMESTAMP, updated_by=? WHERE id=?",
                                 (new_qty, session.get("username"), product["id"]))
                    log_movement(conn, product["id"], product["product_code"], product["name"], "in",
                                 float(it["quantity"]), f"Retour client ({number})", session.get("username"), qty_before, new_qty)
        log_audit(conn, session.get("username"), "CREATE_RETURN_NOTE", "return_note", note_id,
                  details=f"BR {number} créé pour {client['name']}")
        notify(conn, "return_note_created", "Nouveau bon de retour", f"{number} — {client['name']}", "return_notes",
               priority="ALERTE", entity_type="return_note", entity_id=note_id, section="return_notes", dedup_key=f"evt:br:{note_id}")
        conn.commit()
        conn.close()
        return jsonify({"success": True, "id": note_id, "number": number})
    except Exception as exc:
        conn.rollback()
        conn.close()
        return jsonify({"success": False, "error": str(exc)}), 500


@app.route("/api/return_notes/<int:note_id>", methods=["PUT"])
@module_full_access_required("return_notes")
def update_return_note(note_id):
    data = request.get_json(force=True)
    conn = get_db_connection()
    existing = conn.execute("SELECT * FROM return_notes WHERE id = ?", (note_id,)).fetchone()
    if not existing:
        conn.close()
        return jsonify({"success": False, "error": "Introuvable"}), 404
    if existing["status"] == "Validé" and session.get("role") != "admin":
        conn.close()
        return jsonify({"success": False, "error": "Document validé : modification réservée à l'administrateur"}), 403
    try:
        new_status = data.get("status", existing["status"])
        conn.execute("UPDATE return_notes SET status=? WHERE id=?", (new_status, note_id))
        if new_status != existing["status"]:
            log_audit(conn, session.get("username"), "UPDATE_RETURN_NOTE_STATUS", "return_note", note_id,
                      details=f"BR {existing['number']}", old_value=existing["status"], new_value=new_status)
        conn.commit()
        conn.close()
        return jsonify({"success": True})
    except Exception as exc:
        conn.rollback()
        conn.close()
        return jsonify({"success": False, "error": str(exc)}), 500


@app.route("/api/return_notes/<int:note_id>", methods=["DELETE"])
@admin_required
def delete_return_note(note_id):
    conn = get_db_connection()
    existing = conn.execute("SELECT * FROM return_notes WHERE id = ?", (note_id,)).fetchone()
    if not existing:
        conn.close()
        return jsonify({"success": False, "error": "Introuvable"}), 404
    try:
        # Un retour "Normal" a déjà réintégré du stock à la création — la suppression doit
        # annuler cet effet, sinon le stock reste faussement gonflé.
        items = [dict(i) for i in conn.execute("SELECT * FROM return_items WHERE return_note_id = ?", (note_id,)).fetchall()]
        for it in items:
            if (it.get("condition") or "Normal") == "Normal":
                product = conn.execute("SELECT * FROM products WHERE id = ?", (it["product_id"],)).fetchone()
                if product:
                    qty_before = product["quantity"]
                    new_qty = qty_before - float(it["quantity"])
                    if new_qty < 0:
                        conn.rollback()
                        conn.close()
                        return jsonify({
                            "success": False,
                            "error": f"Suppression impossible : le stock de {product['name']} a été utilisé depuis ce retour (reversal donnerait un stock négatif)"
                        }), 400
                    conn.execute("UPDATE products SET quantity=?, updated_at=CURRENT_TIMESTAMP, updated_by=? WHERE id=?",
                                 (new_qty, session.get("username"), product["id"]))
                    log_movement(conn, product["id"], product["product_code"], product["name"], "out",
                                 float(it["quantity"]), f"Suppression retour ({existing['number']})", session.get("username"), qty_before, new_qty)
        conn.execute("DELETE FROM return_items WHERE return_note_id = ?", (note_id,))
        conn.execute("DELETE FROM return_notes WHERE id = ?", (note_id,))
        log_audit(conn, session.get("username"), "DELETE_RETURN_NOTE", "return_note", note_id,
                  details=f"BR {existing['number']} supprimé")
        conn.commit()
        conn.close()
        return jsonify({"success": True})
    except Exception as exc:
        conn.rollback()
        conn.close()
        return jsonify({"success": False, "error": str(exc)}), 500


# ─────────────────────────────────────────────
# Bons de Charge (ordres de production)
# ─────────────────────────────────────────────
@app.route("/api/production_orders", methods=["GET"])
@module_required("production_orders")
def get_production_orders():
    conn = get_db_connection()
    rows = conn.execute("SELECT * FROM production_orders ORDER BY date DESC, id DESC").fetchall()
    # Bon de Charge multi-produits : lignes de chaque document. Un ordre ancien (sans ligne en base)
    # est exposé comme un document à UNE ligne reconstituée depuis ses colonnes historiques.
    stored = {}
    for l in conn.execute("SELECT * FROM production_order_lines ORDER BY production_order_id, line_no, id").fetchall():
        stored.setdefault(l["production_order_id"], []).append(dict(l))
    outs = {}
    for o in conn.execute("SELECT * FROM production_order_outputs ORDER BY production_order_id, id").fetchall():
        outs.setdefault(o["production_order_id"], []).append(dict(o))
    conn.close()
    result = []
    for r in rows:
        d = dict(r)
        d["lines"] = stored.get(d["id"]) or [_legacy_production_line(d)]
        # Phase 12 : produits fabriqués + quantités par ligne (rechargement de la sélection). Les ordres anciens sans
        # line_no rattachent leurs sorties à la ligne 1 uniquement s'il n'y a qu'une ligne (sinon : aucune ambiguïté).
        o_rows = outs.get(d["id"], [])
        for ln in d["lines"]:
            ln["outputs"] = [{"product_id": o["product_id"], "product_name": o["product_name"], "quantity": o["quantity"]}
                             for o in o_rows if o.get("line_no") == ln.get("line_no")
                             or (o.get("line_no") is None and len(d["lines"]) == 1)]
        result.append(d)
    return jsonify({"success": True, "production_orders": result})


def _legacy_production_line(o):
    """Ligne unique reconstituée pour un Bon de Charge créé avant les lignes multiples."""
    return {"line_no": 1, "product_id": o["product_id"], "product_code": o["product_code"],
            "product_name": o["product_name"], "recipe_id": o.get("recipe_id"),
            "lot_count": o.get("lot_count") or 1, "units_per_lot": o.get("units_per_lot") or 1,
            "quantity": o["quantity"]}


def _resolve_production_lines(conn, lines):
    """Valide et calcule les lignes d'un Bon de Charge (mêmes règles que l'ancien ordre à un produit,
    appliquées ligne par ligne). Retourne (liste de lignes résolues, message d'erreur)."""
    resolved = []
    seen = {}
    for idx, raw in enumerate(lines, start=1):
        pre = f"Ligne {idx} : "
        recipe_id = raw.get("recipe_id") or None
        recipe = conn.execute("SELECT * FROM recipes WHERE id = ?", (recipe_id,)).fetchone() if recipe_id else None
        if recipe_id and not recipe:
            recipe_id = None
        recipe_products = _get_recipe_products(conn, recipe_id) if recipe_id else []
        try:
            lot_count = float(raw.get("lot_count", 0) or 0)
        except (TypeError, ValueError):
            return None, pre + "nombre de lots invalide"
        explicit = isinstance(raw.get("outputs"), list)
        if lot_count <= 0 and not explicit:
            lot_count = 1 if recipe else 0
        outputs = None
        if recipe and (explicit or recipe_products):
            # Phase 12 : sélection explicite des produits + quantités (nouvelle logique) ou ancien mode « quantité par lot ».
            outputs, oerr = _resolve_recipe_outputs(conn, recipe, lot_count, raw)
            if oerr:
                return None, pre + oerr
        if outputs:
            units_per_lot = float(recipe["units_per_lot"] or 1)
            primary, quantity = outputs[0]
        else:
            product = conn.execute("SELECT * FROM products WHERE id = ?", (raw.get("product_id"),)).fetchone()
            if not product:
                return None, pre + "veuillez sélectionner un produit"
            try:
                units_per_lot = float(recipe["units_per_lot"] if recipe and recipe["units_per_lot"] else raw.get("units_per_lot", 1) or 1)
                quantity = lot_count * units_per_lot if recipe else float(raw.get("quantity", 0) or 0)
            except (TypeError, ValueError):
                return None, pre + "quantité invalide"
            if quantity <= 0:
                return None, pre + "la quantité à produire doit être supérieure à zéro"
            outputs = [(product, quantity)]
            primary = product
        for p, _q in outputs:
            if p["id"] in seen:
                return None, (f"Le produit « {p['name']} » apparaît plusieurs fois dans ce Bon de Charge "
                              f"(lignes {seen[p['id']]} et {idx}) : regroupez les quantités sur une seule ligne")
            seen[p["id"]] = idx
        resolved.append({"line_no": idx, "primary": primary, "quantity": quantity, "recipe_id": recipe_id,
                         "recipe": recipe, "lot_count": lot_count, "units_per_lot": units_per_lot, "outputs": outputs,
                         "explicit": explicit})
    if not resolved:
        return None, "Ajoutez au moins un produit au Bon de Charge"
    return resolved, None


def _store_production_lines(conn, order_id, resolved):
    """Remplace lignes + produits générés d'UN Bon de Charge (tout le document, jamais un document par produit)."""
    conn.execute("DELETE FROM production_order_lines WHERE production_order_id = ?", (order_id,))
    conn.execute("DELETE FROM production_order_outputs WHERE production_order_id = ?", (order_id,))
    for ln in resolved:
        pr = ln["primary"]
        conn.execute("""
            INSERT INTO production_order_lines (production_order_id, line_no, product_id, product_code, product_name,
                recipe_id, lot_count, units_per_lot, quantity) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
        """, (order_id, ln["line_no"], pr["id"], pr["product_code"], pr["name"], ln["recipe_id"],
              ln["lot_count"], ln["units_per_lot"], ln["quantity"]))
        for p, q in ln["outputs"]:
            conn.execute("""
                INSERT INTO production_order_outputs (production_order_id, product_id, product_code, product_name, quantity, line_no)
                VALUES (?, ?, ?, ?, ?, ?)
            """, (order_id, p["id"], p["product_code"], p["name"], q, ln["line_no"]))


def _consume_and_stock_production_lines(conn, order_id, number, lot_number, resolved, user):
    """Passage à « Terminé » : applique, ligne par ligne, EXACTEMENT les règles de stock d'une production
    à un produit (vérification + consommation, puis entrée des produits finis, puis lots de consommation).
    Retourne un message d'erreur (le stock reste alors à rafraîchir par rollback) ou None."""
    label = f"Production terminée ({number})"
    for ln in resolved:
        err = _check_and_consume_production_multi(conn, [(p["id"], q) for p, q in ln["outputs"]],
                                                   ln["recipe_id"], ln["lot_count"], label, user)
        if err:
            return (f"Ligne {ln['line_no']} ({ln['primary']['name']}) : " + err) if len(resolved) > 1 else err
    names = []
    for ln in resolved:
        for p, q in ln["outputs"]:
            row = conn.execute("SELECT quantity FROM products WHERE id = ?", (p["id"],)).fetchone()
            qty_before = row["quantity"]
            new_qty = qty_before + q
            conn.execute("UPDATE products SET quantity=?, updated_at=CURRENT_TIMESTAMP, updated_by=? WHERE id=?",
                         (new_qty, user, p["id"]))
            log_movement(conn, p["id"], p["product_code"], p["name"], "in", q, label, user, qty_before, new_qty)
            names.append(f"{p['name']} x {q}")
        _record_lot_consumptions_multi(conn, order_id, lot_number, [(p["id"], q) for p, q in ln["outputs"]],
                                       ln["recipe_id"], ln["lot_count"], user)
    log_audit(conn, user, "VALIDATE_PRODUCTION", "production_order", order_id, f"{number} — {', '.join(names)} ajoutés au stock")
    return None


def _order_mirror_values(resolved):
    """Colonnes historiques de production_orders = 1re ligne (compat rapports / traçabilité / dashboard)."""
    first = resolved[0]
    pr = first["primary"]
    recipe = first["recipe"]
    return {"product_id": pr["id"], "product_code": pr["product_code"], "product_name": pr["name"],
            "quantity": first["quantity"], "recipe_id": first["recipe_id"], "lot_count": first["lot_count"],
            "units_per_lot": first["units_per_lot"],
            "recipe_name_snapshot": recipe["name"] if recipe else None,
            "recipe_version_snapshot": int(recipe["version"] or 1) if recipe else None}


def _create_production_order_with_lines(conn, data):
    resolved, err = _resolve_production_lines(conn, data.get("lines") or [])
    if err:
        return jsonify({"success": False, "error": err}), 400
    user = session.get("username")
    m = _order_mirror_values(resolved)
    number = next_number(conn, "production_orders", "BCH")
    lot_number = _next_lot_number(conn)
    status = data.get("status", "Brouillon")
    cur = conn.execute("""
        INSERT INTO production_orders (number, date, responsible, product_id, product_code, product_name,
            quantity, recipe_id, status, notes, created_by, lot_count, units_per_lot, lot_number,
            recipe_name_snapshot, recipe_version_snapshot)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
    """, (number, data.get("date"), data.get("responsible", ""), m["product_id"], m["product_code"], m["product_name"],
          m["quantity"], m["recipe_id"], status, data.get("notes", ""), user, m["lot_count"], m["units_per_lot"],
          lot_number, m["recipe_name_snapshot"], m["recipe_version_snapshot"]))
    order_id = cur.lastrowid
    _freeze_special_snapshot(conn, order_id, m["recipe_id"])      # Phase 18 : composants spéciaux figés avec la production
    _store_production_lines(conn, order_id, resolved)
    names = ", ".join(f"{p['name']} x {q}" for ln in resolved for p, q in ln["outputs"])
    log_audit(conn, user, "CREATE_PRODUCTION", "production_order", order_id, f"{number} — {names}")
    if status == "Terminé":
        err = _consume_and_stock_production_lines(conn, order_id, number, lot_number, resolved, user)
        if err:
            conn.rollback()
            return jsonify({"success": False, "error": err}), 400
    conn.commit()
    return jsonify({"success": True, "id": order_id, "number": number, "lot_number": lot_number,
                    "lot_count": m["lot_count"], "units_per_lot": m["units_per_lot"], "quantity": m["quantity"],
                    "lines": [{"line_no": ln["line_no"], "product_id": ln["primary"]["id"], "product_name": ln["primary"]["name"],
                               "quantity": ln["quantity"]} for ln in resolved],
                    "outputs": [{"product_id": p["id"], "product_name": p["name"], "quantity": q}
                                for ln in resolved for p, q in ln["outputs"]]})


def _update_production_order_with_lines(conn, existing, data, order_id):
    user = session.get("username")
    resolved, err = _resolve_production_lines(conn, data.get("lines") or [])
    if err:
        return jsonify({"success": False, "error": err}), 400
    new_status = data.get("status", existing["status"])
    date = data.get("date", existing["date"])
    responsible = data.get("responsible", existing["responsible"])
    notes = data.get("notes", existing["notes"])

    if existing["status"] == "Terminé":
        # Le stock a déjà été mouvementé : les produits/quantités ne peuvent plus changer ici
        # (même garde-fou que pour toute production terminée : il faut l'annuler pour restituer le stock).
        stored = conn.execute("SELECT * FROM production_order_lines WHERE production_order_id = ? ORDER BY line_no, id", (order_id,)).fetchall()
        current = [(l["product_id"], float(l["lot_count"] or 0), float(l["quantity"])) for l in stored] or \
                  [(existing["product_id"], float(existing["lot_count"] or 0), float(existing["quantity"]))]
        wanted = [(ln["primary"]["id"], float(ln["lot_count"]), float(ln["quantity"])) for ln in resolved]
        same = len(current) == len(wanted) and all(a[0] == b[0] and abs(a[1] - b[1]) < 1e-6 and abs(a[2] - b[2]) < 1e-6
                                                   for a, b in zip(current, wanted))
        if same and any(ln.get("explicit") for ln in resolved):
            # Sélection explicite : les produits ET quantités de chaque produit doivent rester identiques.
            cur_out = sorted((o["product_id"], round(float(o["quantity"]), 3)) for o in conn.execute(
                "SELECT product_id, quantity FROM production_order_outputs WHERE production_order_id = ?", (order_id,)).fetchall())
            new_out = sorted((p["id"], round(float(q), 3)) for ln in resolved for p, q in ln["outputs"])
            same = cur_out == new_out
        if not same:
            return jsonify({"success": False, "error": "Production terminée : les produits et quantités ne sont plus modifiables "
                                                       "(annulez la production pour restituer le stock, puis recréez le Bon de Charge)"}), 409
        conn.execute("UPDATE production_orders SET date=?, responsible=?, notes=?, status=? WHERE id=?",
                     (date, responsible, notes, new_status, order_id))
        conn.commit()
        return jsonify({"success": True})

    m = _order_mirror_values(resolved)
    _store_production_lines(conn, order_id, resolved)
    conn.execute("""
        UPDATE production_orders SET date=?, responsible=?, product_id=?, product_code=?, product_name=?, quantity=?,
            recipe_id=?, notes=?, status=?, lot_count=?, units_per_lot=?, recipe_name_snapshot=?, recipe_version_snapshot=?
        WHERE id=?
    """, (date, responsible, m["product_id"], m["product_code"], m["product_name"], m["quantity"], m["recipe_id"],
          notes, new_status, m["lot_count"], m["units_per_lot"], m["recipe_name_snapshot"], m["recipe_version_snapshot"], order_id))
    _freeze_special_snapshot(conn, order_id, m["recipe_id"])      # production non terminée : suit la recette (comme le snapshot de version)
    if new_status == "Terminé":
        err = _consume_and_stock_production_lines(conn, order_id, existing["number"],
                                                  existing["lot_number"] or _next_lot_number(conn), resolved, user)
        if err:
            conn.rollback()
            return jsonify({"success": False, "error": err}), 400
    conn.commit()
    return jsonify({"success": True})


def _record_lot_consumptions(conn, order_id, lot_number, product_id, recipe_id, lot_count, total_qty, user):
    """Compat : production à un seul produit fini. Délègue à _record_lot_consumptions_multi."""
    return _record_lot_consumptions_multi(conn, order_id, lot_number, [(product_id, total_qty)], recipe_id, lot_count, user)


def _record_lot_consumptions_multi(conn, order_id, lot_number, outputs, recipe_id, lot_count, user):
    consumption = {}
    if recipe_id:
        for ing in conn.execute("SELECT ri.*, p.name, p.product_code, p.category, p.unit AS stock_unit FROM recipe_ingredients ri JOIN products p ON p.id=ri.product_id WHERE ri.recipe_id=?", (recipe_id,)).fetchall():
            # Quantité par lot × nombre de lots — une seule fois pour toute la production
            consumption[ing["product_id"]] = consumption.get(ing["product_id"], 0) + _ing_required_in_stock_unit(ing, {"unit": ing["stock_unit"]}, lot_count)
    for out_product_id, out_qty in outputs:
        for pkg in conn.execute("SELECT ppi.*, p.name, p.product_code, p.category, p.unit FROM product_packaging_items ppi JOIN products p ON p.id=ppi.packaging_product_id WHERE ppi.product_id=?", (out_product_id,)).fetchall():
            # Quantité par unité × quantité produite de ce produit fini
            consumption[pkg["packaging_product_id"]] = consumption.get(pkg["packaging_product_id"], 0) + float(pkg["quantity_per_unit"]) * out_qty
    for pid, qty in consumption.items():
        p = conn.execute("SELECT * FROM products WHERE id=?", (pid,)).fetchone()
        if p:
            conn.execute("INSERT INTO production_lot_consumptions (production_order_id, lot_number, product_id, product_code, product_name, category, quantity, unit, created_by) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                         (order_id, lot_number, p["id"], p["product_code"], p["name"], p["category"], qty, p["unit"], user))


def _next_lot_number(conn):
    prefix = datetime.datetime.now().strftime("LOT-%Y%m%d")
    row = conn.execute("SELECT COUNT(*) AS c FROM production_orders WHERE lot_number LIKE ?", (prefix + "-%",)).fetchone()
    return f"{prefix}-{int(row['c']) + 1:03d}"


@app.route("/api/production_orders", methods=["POST"])
@module_required("production_orders")
def create_production_order():
    data = request.get_json(force=True)
    conn = get_db_connection()
    try:
        if isinstance(data.get("lines"), list):
            # Bon de Charge multi-produits : TOUTES les lignes dans le même document.
            return _create_production_order_with_lines(conn, data)
        recipe_id = data.get("recipe_id")
        recipe = conn.execute("SELECT * FROM recipes WHERE id = ?", (recipe_id,)).fetchone() if recipe_id else None
        recipe_products = _get_recipe_products(conn, recipe_id) if recipe_id else []

        try:
            lot_count = float(data.get("lot_count", 0) or 0)
        except (TypeError, ValueError):
            return jsonify({"success": False, "error": "Le nombre de fournées doit être un entier strictement positif"}), 400
        explicit = isinstance(data.get("outputs"), list)
        if lot_count <= 0 and not explicit:
            lot_count = 1 if recipe else 0

        outputs = None
        if explicit and not recipe:
            return jsonify({"success": False, "error": "Choisissez une recette pour sélectionner les produits à fabriquer"}), 400
        if recipe and (explicit or recipe_products):
            # Phase 12 : sélection explicite (produits associés à la recette + quantité de chacun + fournées entières)
            # ou anciennes recettes (quantité par lot prédéfinie × lots). Même résolution que les lignes de Bon de Charge.
            if lot_count <= 0:
                return jsonify({"success": False, "error": "Le nombre de fournées doit être un entier strictement positif"}), 400
            outputs, oerr = _resolve_recipe_outputs(conn, recipe, lot_count, data)
            if oerr:
                return jsonify({"success": False, "error": oerr}), 400
        if outputs:
            units_per_lot = float(recipe["units_per_lot"] or 1)
            primary_product, quantity = outputs[0]
        else:
            product = conn.execute("SELECT * FROM products WHERE id = ?", (data.get("product_id"),)).fetchone()
            if not product:
                return jsonify({"success": False, "error": "Produit introuvable"}), 400
            units_per_lot = float(recipe["units_per_lot"] if recipe and recipe["units_per_lot"] else data.get("units_per_lot", 1) or 1)
            quantity = lot_count * units_per_lot if recipe else float(data.get("quantity", 0) or 0)
            if quantity <= 0:
                return jsonify({"success": False, "error": "La quantité à produire doit être supérieure à zéro"}), 400
            outputs = [(product, quantity)]
            primary_product = product

        number = next_number(conn, "production_orders", "BCH")
        lot_number = _next_lot_number(conn)
        status = data.get("status", "Brouillon")
        # Instantané (snapshot) figé de la recette au moment de la production : une modification
        # future de la recette ne doit jamais changer rétroactivement cette production (PARTIE 23).
        recipe_name_snapshot = recipe["name"] if recipe else None
        recipe_version_snapshot = int(recipe["version"] or 1) if recipe else None
        cur = conn.execute("""
            INSERT INTO production_orders (number, date, responsible, product_id, product_code, product_name,
                quantity, recipe_id, status, notes, created_by, lot_count, units_per_lot, lot_number,
                recipe_name_snapshot, recipe_version_snapshot)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """, (number, data.get("date"), data.get("responsible", ""), primary_product["id"], primary_product["product_code"],
              primary_product["name"], quantity, recipe_id, status, data.get("notes", ""), session.get("username"),
              lot_count, units_per_lot, lot_number, recipe_name_snapshot, recipe_version_snapshot))
        order_id = cur.lastrowid
        _freeze_special_snapshot(conn, order_id, recipe_id)
        # Phase 4 — Partie 1 : trace TOUS les produits générés (un seul, en mode legacy) pour un
        # affichage/rapport uniforme, même avant validation.
        for p, q in outputs:
            conn.execute("""
                INSERT INTO production_order_outputs (production_order_id, product_id, product_code, product_name, quantity, line_no)
                VALUES (?, ?, ?, ?, ?, 1)
            """, (order_id, p["id"], p["product_code"], p["name"], q))
        names = ", ".join(f"{p['name']} x {q}" for p, q in outputs)
        log_audit(conn, session.get("username"), "CREATE_PRODUCTION", "production_order", order_id,
                   f"{number} — {names}")

        if status == "Terminé":
            err = _check_and_consume_production_multi(conn, [(p["id"], q) for p, q in outputs], recipe_id, lot_count,
                                                        f"Production terminée ({number})", session.get("username"))
            if err:
                conn.rollback()
                return jsonify({"success": False, "error": err}), 400
            for p, q in outputs:
                qty_before = p["quantity"]
                new_qty = qty_before + q
                conn.execute("UPDATE products SET quantity=?, updated_at=CURRENT_TIMESTAMP, updated_by=? WHERE id=?",
                             (new_qty, session.get("username"), p["id"]))
                log_movement(conn, p["id"], p["product_code"], p["name"], "in", q,
                             f"Production terminée ({number})", session.get("username"), qty_before, new_qty)
            _record_lot_consumptions_multi(conn, order_id, lot_number, [(p["id"], q) for p, q in outputs], recipe_id, lot_count, session.get("username"))
            log_audit(conn, session.get("username"), "VALIDATE_PRODUCTION", "production_order", order_id,
                       f"{number} — {names} ajoutés au stock")

        conn.commit()
        return jsonify({"success": True, "id": order_id, "number": number, "lot_number": lot_number,
                        "lot_count": lot_count, "units_per_lot": units_per_lot, "quantity": quantity,
                        "outputs": [{"product_id": p["id"], "product_name": p["name"], "quantity": q} for p, q in outputs]})
    except Exception as exc:
        conn.rollback()
        return jsonify({"success": False, "error": str(exc)}), 500
    finally:
        conn.close()


@app.route("/api/production_orders/<int:order_id>", methods=["PUT"])
@module_full_access_required("production_orders")
def update_production_order(order_id):
    data = request.get_json(force=True)
    conn = get_db_connection()
    existing = conn.execute("SELECT * FROM production_orders WHERE id = ?", (order_id,)).fetchone()
    if not existing:
        conn.close()
        return jsonify({"success": False, "error": "Introuvable"}), 404
    if conn.execute("SELECT 1 FROM traceability_sheets WHERE production_order_id = ? AND status = 'Validée'", (order_id,)).fetchone():
        conn.close()
        return jsonify({"success": False, "error": "Une fiche de traçabilité validée est liée à cette production : modification interdite (historique figé)"}), 409
    new_status = data.get("status", existing["status"])
    if new_status == "Annulé" and existing["status"] != "Annulé":
        conn.close()
        return jsonify({"success": False, "error": "Utilisez l'action \"Annuler\" (POST /cancel) pour annuler une production, pas la modification générique"}), 400
    if existing["status"] == "Annulé":
        conn.close()
        return jsonify({"success": False, "error": "Cette production a été annulée et ne peut plus être modifiée"}), 400
    if isinstance(data.get("lines"), list):
        try:
            return _update_production_order_with_lines(conn, existing, data, order_id)
        except Exception as exc:
            conn.rollback()
            return jsonify({"success": False, "error": str(exc)}), 500
        finally:
            conn.close()
    lot_count = float(data.get("lot_count", existing["lot_count"] or 1) or 1)
    units_per_lot = float(data.get("units_per_lot", existing["units_per_lot"] or 1) or 1)

    recipe_products = _get_recipe_products(conn, existing["recipe_id"]) if existing["recipe_id"] else []
    if recipe_products:
        # Phase 4 — Partie 1 : recette multi-produits — recalcule chaque quantité produite à partir
        # du (nouveau) nombre de lots, et remplace la liste des produits générés pour cet ordre.
        # Phase 12 : une sélection explicite (« outputs ») est résolue par la même fonction ; sans quantité par lot
        # prédéfinie et sans nouvelle sélection, la sélection déjà enregistrée est conservée telle quelle (jamais
        # recalculée à zéro) tant que le nombre de fournées ne change pas.
        recipe_row = conn.execute("SELECT * FROM recipes WHERE id = ?", (existing["recipe_id"],)).fetchone()
        outputs, oerr = _resolve_recipe_outputs(conn, recipe_row, lot_count, data)
        if oerr and not isinstance(data.get("outputs"), list) and abs(lot_count - float(existing["lot_count"] or 1)) < 1e-9:
            stored_out = conn.execute("SELECT product_id, quantity FROM production_order_outputs WHERE production_order_id = ?", (order_id,)).fetchall()
            if stored_out:
                outputs = [(conn.execute("SELECT * FROM products WHERE id = ?", (o["product_id"],)).fetchone(), float(o["quantity"])) for o in stored_out]
                oerr = None
        if oerr or not outputs:
            conn.close()
            return jsonify({"success": False, "error": oerr or "Sélectionnez les produits à fabriquer et la quantité de chacun"}), 400
        primary_product, qty = outputs[0]
        conn.execute("DELETE FROM production_order_outputs WHERE production_order_id = ?", (order_id,))
        for p, q in outputs:
            conn.execute("""
                INSERT INTO production_order_outputs (production_order_id, product_id, product_code, product_name, quantity)
                VALUES (?, ?, ?, ?, ?)
            """, (order_id, p["id"], p["product_code"], p["name"], q))
        conn.execute("""
            UPDATE production_orders SET date=?, responsible=?, product_id=?, product_code=?, product_name=?,
                quantity=?, notes=?, status=?, lot_count=?, units_per_lot=? WHERE id=?
        """, (data.get("date", existing["date"]), data.get("responsible", existing["responsible"]),
              primary_product["id"], primary_product["product_code"], primary_product["name"],
              qty, data.get("notes", existing["notes"]), new_status, lot_count, units_per_lot, order_id))
    else:
        qty = lot_count * units_per_lot if existing["recipe_id"] else float(data.get("quantity", existing["quantity"]))
        product = conn.execute("SELECT * FROM products WHERE id = ?", (existing["product_id"],)).fetchone()
        outputs = [(product, qty)]
        conn.execute("DELETE FROM production_order_outputs WHERE production_order_id = ?", (order_id,))
        conn.execute("""
            INSERT INTO production_order_outputs (production_order_id, product_id, product_code, product_name, quantity)
            VALUES (?, ?, ?, ?, ?)
        """, (order_id, product["id"], product["product_code"], product["name"], qty))
        conn.execute("""
            UPDATE production_orders SET date=?, responsible=?, quantity=?, notes=?, status=?, lot_count=?, units_per_lot=? WHERE id=?
        """, (data.get("date", existing["date"]), data.get("responsible", existing["responsible"]),
              qty, data.get("notes", existing["notes"]), new_status, lot_count, units_per_lot, order_id))

    if new_status == "Terminé" and existing["status"] != "Terminé":
        err = _check_and_consume_production_multi(conn, [(p["id"], q) for p, q in outputs], existing["recipe_id"], lot_count,
                                                    f"Production terminée ({existing['number']})", session.get("username"))
        if err:
            conn.close()
            return jsonify({"success": False, "error": err}), 400
        names = ", ".join(f"{p['name']} x {q}" for p, q in outputs)
        for p, q in outputs:
            qty_before = p["quantity"]
            new_qty = qty_before + q
            conn.execute("UPDATE products SET quantity=?, updated_at=CURRENT_TIMESTAMP, updated_by=? WHERE id=?",
                         (new_qty, session.get("username"), p["id"]))
            log_movement(conn, p["id"], p["product_code"], p["name"], "in", q,
                         f"Production terminée ({existing['number']})", session.get("username"), qty_before, new_qty)
        _record_lot_consumptions_multi(conn, order_id, existing["lot_number"] or _next_lot_number(conn),
                                        [(p["id"], q) for p, q in outputs], existing["recipe_id"], lot_count, session.get("username"))
        log_audit(conn, session.get("username"), "VALIDATE_PRODUCTION", "production_order", order_id,
                   f"{existing['number']} — {names} ajoutés au stock")
    conn.commit()
    conn.close()
    return jsonify({"success": True})


@app.route("/api/production_orders/<int:order_id>/cancel", methods=["POST"])
@module_full_access_required("production_orders")
def cancel_production_order(order_id):
    """Annule une production déjà validée : restitue les matières premières/emballages consommés
    (à partir des lots de consommation enregistrés), retire la quantité de produit fini ajoutée au
    stock, et trace l'opération. Ne supprime jamais l'ordre : conserve un historique complet."""
    data = request.get_json(force=True) or {}
    reason = (data.get("reason") or "").strip()
    if not reason:
        return jsonify({"success": False, "error": "Le motif de l'annulation est obligatoire"}), 400

    conn = get_db_connection()
    try:
        existing = conn.execute("SELECT * FROM production_orders WHERE id = ?", (order_id,)).fetchone()
        if not existing:
            return jsonify({"success": False, "error": "Introuvable"}), 404
        if existing["status"] == "Annulé":
            return jsonify({"success": False, "error": "Cette production est déjà annulée"}), 400
        if existing["status"] != "Terminé":
            return jsonify({"success": False, "error": "Seule une production Terminée peut être annulée (rien n'a été déduit du stock pour les autres statuts)"}), 400

        # Phase 4 — Partie 1 : tous les produits finis générés par cet ordre (un seul en mode
        # legacy, plusieurs pour une recette multi-produits) — voir production_order_outputs.
        outputs_rows = conn.execute(
            "SELECT * FROM production_order_outputs WHERE production_order_id = ?", (order_id,)
        ).fetchall()
        if not outputs_rows:
            # Compat : ordres créés avant l'introduction de production_order_outputs.
            outputs_rows = [{"product_id": existing["product_id"], "quantity": existing["quantity"]}]

        # Empêcher un stock négatif : si une partie de la quantité produite a déjà été
        # vendue/consommée en aval, retirer toute la quantité produite ferait passer le
        # stock du produit fini sous zéro. On bloque plutôt que de fausser silencieusement le stock,
        # pour CHACUN des produits générés par cet ordre.
        for o in outputs_rows:
            product_check = conn.execute("SELECT * FROM products WHERE id = ?", (o["product_id"],)).fetchone()
            if product_check and product_check["quantity"] < o["quantity"]:
                return jsonify({
                    "success": False,
                    "error": f"Annulation impossible : le stock actuel de {product_check['name']} "
                             f"({product_check['quantity']}) est inférieur à la quantité produite "
                             f"({o['quantity']}) — une partie a probablement déjà été vendue/consommée"
                }), 400

        consumptions = conn.execute(
            "SELECT * FROM production_lot_consumptions WHERE production_order_id = ?", (order_id,)
        ).fetchall()
        # Restituer les matières premières / emballages consommés
        for c in consumptions:
            mat = conn.execute("SELECT * FROM products WHERE id = ?", (c["product_id"],)).fetchone()
            if not mat:
                continue
            qty_before = mat["quantity"]
            new_qty = qty_before + c["quantity"]
            conn.execute("UPDATE products SET quantity=?, updated_at=CURRENT_TIMESTAMP, updated_by=? WHERE id=?",
                         (new_qty, session.get("username"), mat["id"]))
            log_movement(conn, mat["id"], mat["product_code"], mat["name"], "in", c["quantity"],
                         f"Annulation production ({existing['number']}) — restitution", session.get("username"), qty_before, new_qty)

        # Retirer la quantité de CHAQUE produit fini qui avait été ajoutée
        for o in outputs_rows:
            product = conn.execute("SELECT * FROM products WHERE id = ?", (o["product_id"],)).fetchone()
            if product:
                qty_before = product["quantity"]
                new_qty = qty_before - o["quantity"]
                conn.execute("UPDATE products SET quantity=?, updated_at=CURRENT_TIMESTAMP, updated_by=? WHERE id=?",
                             (new_qty, session.get("username"), product["id"]))
                log_movement(conn, product["id"], product["product_code"], product["name"], "out", o["quantity"],
                             f"Annulation production ({existing['number']})", session.get("username"), qty_before, new_qty)

        conn.execute(
            "UPDATE production_orders SET status='Annulé', cancelled_at=CURRENT_TIMESTAMP, cancelled_by=?, cancellation_reason=? WHERE id=?",
            (session.get("username"), reason, order_id)
        )
        log_audit(conn, session.get("username"), "CANCEL_PRODUCTION", "production_order", order_id,
                   f"{existing['number']} — motif : {reason}")
        conn.commit()
        return jsonify({"success": True})
    except Exception as exc:
        conn.rollback()
        return jsonify({"success": False, "error": str(exc)}), 500
    finally:
        conn.close()


@app.route("/api/production_orders/<int:order_id>/consumptions", methods=["GET"])
@module_required("production_orders")
def get_production_lot_consumptions(order_id):
    conn = get_db_connection()
    rows = conn.execute("SELECT * FROM production_lot_consumptions WHERE production_order_id=? ORDER BY id", (order_id,)).fetchall()
    conn.close()
    return jsonify({"success": True, "consumptions": [dict(r) for r in rows]})


@app.route("/api/production_orders/<int:order_id>/outputs", methods=["GET"])
@module_required("production_orders")
def get_production_order_outputs(order_id):
    """Phase 4 — Partie 1 : liste des produits finis générés par cet ordre (plusieurs pour une
    recette multi-produits, un seul en mode legacy)."""
    conn = get_db_connection()
    rows = conn.execute("SELECT * FROM production_order_outputs WHERE production_order_id=? ORDER BY id", (order_id,)).fetchall()
    conn.close()
    return jsonify({"success": True, "outputs": [dict(r) for r in rows]})


@app.route("/api/production_orders/<int:order_id>", methods=["DELETE"])
@admin_required
def delete_production_order(order_id):
    """Suppression physique réservée aux ordres qui n'ont jamais touché le stock
    (Brouillon / En cours). Une production Terminée doit obligatoirement passer par
    /cancel (restitution du stock + traçabilité) ; une production déjà Annulée ne
    doit pas être supprimée pour préserver l'historique de l'annulation."""
    conn = get_db_connection()
    existing = conn.execute("SELECT * FROM production_orders WHERE id = ?", (order_id,)).fetchone()
    if not existing:
        conn.close()
        return jsonify({"success": False, "error": "Introuvable"}), 404
    if existing["status"] == "Terminé":
        conn.close()
        return jsonify({"success": False, "error": "Une production Terminée ne peut pas être supprimée directement : utilisez \"Annuler\" pour restituer le stock correctement"}), 400
    if existing["status"] == "Annulé":
        conn.close()
        return jsonify({"success": False, "error": "Une production déjà annulée ne peut pas être supprimée (historique conservé)"}), 400
    conn.execute("DELETE FROM production_orders WHERE id = ?", (order_id,))
    log_audit(conn, session.get("username"), "DELETE_PRODUCTION", "production_order", order_id,
               f"{existing['number']} — statut {existing['status']}")
    conn.commit()
    conn.close()
    return jsonify({"success": True})


# ─────────────────────────────────────────────
# Bons de Commande (Achats)
# ─────────────────────────────────────────────
@app.route("/api/purchase_orders", methods=["GET"])
@module_required("purchase_orders")
def get_purchase_orders():
    conn = get_db_connection()
    rows = conn.execute("SELECT * FROM purchase_orders ORDER BY date DESC, id DESC").fetchall()
    result = []
    for r in rows:
        items = conn.execute("SELECT * FROM purchase_items WHERE purchase_order_id = ?", (r["id"],)).fetchall()
        d = dict(r)
        d["items"] = [dict(i) for i in items]
        result.append(d)
    conn.close()
    return jsonify({"success": True, "purchase_orders": result})


def _auto_create_raw_material(conn, spec, user):
    """Crée automatiquement (ou réutilise) une matière première à partir des infos saisies
    directement depuis le Bon de Commande, quand la matière n'existe pas encore en stock.
    Ne crée jamais de doublon : réutilise la matière existante si le code ou le nom correspond déjà."""
    name = (spec.get("name") or "").strip()
    if not name:
        return None, "Le nom de la nouvelle matière première est obligatoire"
    code = (spec.get("product_code") or "").strip()
    category = spec.get("category") or "chimique"
    unit = spec.get("unit") or "kg"

    if code:
        existing = conn.execute("SELECT * FROM products WHERE product_code = ? AND type = 'raw'", (code,)).fetchone()
        if existing:
            return existing, None
    existing_name = conn.execute(
        "SELECT * FROM products WHERE type='raw' AND LOWER(TRIM(name)) = LOWER(TRIM(?))", (name,)
    ).fetchone()
    if existing_name:
        return existing_name, None

    if not code:
        # Génère un code produit unique à partir du nom
        base = "".join(ch for ch in name.upper() if ch.isalnum())[:8] or "MP"
        code = base
        n = 1
        while conn.execute("SELECT 1 FROM products WHERE product_code = ? AND type = 'raw'", (code,)).fetchone():
            n += 1
            code = f"{base}{n}"

    cur = conn.execute("""
        INSERT INTO products (product_code, name, type, category, quantity, unit, unit_price,
            low_stock_threshold, updated_by)
        VALUES (?, ?, 'raw', ?, 0, ?, 0, 10, ?)
    """, (code, name, category, unit, user))
    new_product = conn.execute("SELECT * FROM products WHERE id = ?", (cur.lastrowid,)).fetchone()
    return new_product, None


@app.route("/api/purchase_orders", methods=["POST"])
@module_full_access_required("purchase_orders")
@idempotent
def create_purchase_order():
    data = request.get_json(force=True)
    items = data.get("items", [])
    conn = get_db_connection()
    supplier = conn.execute("SELECT * FROM suppliers WHERE id = ?", (data.get("supplier_id"),)).fetchone()
    if not supplier:
        conn.close()
        return jsonify({"success": False, "error": "Fournisseur introuvable"}), 400

    try:
        # Pour toute ligne référençant une matière première qui n'existe pas encore,
        # on la crée automatiquement dans "Matières Premières" (sans bloquer l'achat, sans doublon).
        resolved_items = []
        for it in items:
            it = dict(it)
            if it.get("is_new"):
                product, err = _auto_create_raw_material(conn, it, session.get("username"))
                if err:
                    conn.rollback()
                    conn.close()
                    return jsonify({"success": False, "error": err}), 400
                it["product_id"] = product["id"]
                it["product_code"] = product["product_code"]
                it["product_name"] = product["name"]
            resolved_items.append(it)
        items = resolved_items

        total = sum(float(i["quantity"]) * float(i["unit_price"]) for i in items)
        number = next_number(conn, "purchase_orders", "BCD")
        cur = conn.execute("""
            INSERT INTO purchase_orders (number, supplier_id, supplier_name, date, total, status, created_by)
            VALUES (?, ?, ?, ?, ?, ?, ?)
        """, (number, supplier["id"], supplier["name"], data.get("date"), round(total, 2),
              data.get("status", "Brouillon"), session.get("username")))
        order_id = cur.lastrowid
        for it in items:
            line_subtotal = float(it["quantity"]) * float(it["unit_price"])
            conn.execute("""
                INSERT INTO purchase_items (purchase_order_id, product_id, product_code, product_name, packaging, quantity, unit_price, subtotal)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """, (order_id, it["product_id"], it["product_code"], it["product_name"], it.get("packaging", ""),
                  it["quantity"], it["unit_price"], line_subtotal))
        log_audit(conn, session.get("username"), "CREATE_PURCHASE_ORDER", "purchase_order", order_id,
                  details=f"BCD {number} créé pour {supplier['name']}, total {round(total,2)} DH")
        notify(conn, "purchase_order_created", "Nouveau bon de commande (achat)",
               f"{number} — {supplier['name']}\nTotal : {round(total,2)} DH", "purchase_orders",
               entity_type="purchase_order", entity_id=order_id, section="purchase_orders", dedup_key=f"evt:bcd:{order_id}")
        conn.commit()
        conn.close()
        return jsonify({"success": True, "id": order_id, "number": number})
    except Exception as exc:
        conn.rollback()
        conn.close()
        return jsonify({"success": False, "error": str(exc)}), 500


@app.route("/api/purchase_orders/<int:order_id>", methods=["PUT"])
@module_full_access_required("purchase_orders")
def update_purchase_order(order_id):
    data = request.get_json(force=True)
    conn = get_db_connection()
    existing = conn.execute("SELECT * FROM purchase_orders WHERE id = ?", (order_id,)).fetchone()
    if not existing:
        conn.close()
        return jsonify({"success": False, "error": "Introuvable"}), 404
    try:
        new_status = data.get("status", existing["status"])
        if new_status == "Validé" and existing["status"] != "Validé":
            items = conn.execute("SELECT * FROM purchase_items WHERE purchase_order_id = ?", (order_id,)).fetchall()
            for it in items:
                product = conn.execute("SELECT * FROM products WHERE id = ?", (it["product_id"],)).fetchone()
                if product:
                    qty_before = product["quantity"]
                    new_qty = qty_before + it["quantity"]
                    conn.execute("""
                        UPDATE products SET quantity=?, updated_at=CURRENT_TIMESTAMP, updated_by=?,
                            purchase_price=?, last_purchase_date=?, supplier_id=?
                        WHERE id=?
                    """, (new_qty, session.get("username"), it["unit_price"], existing["date"], existing["supplier_id"], product["id"]))
                    log_movement(conn, product["id"], product["product_code"], product["name"], "in",
                                 it["quantity"], f"Réception achat ({existing['number']})", session.get("username"), qty_before, new_qty)
            log_audit(conn, session.get("username"), "VALIDATE_PURCHASE_ORDER", "purchase_order", order_id,
                      details=f"BCD {existing['number']} réceptionné, stock incrémenté", old_value="Brouillon", new_value="Validé")
        elif new_status == "Annulé" and existing["status"] == "Validé":
            # PHASE 1 / §2 : un achat déjà réceptionné (Validé) a incrémenté le stock — son
            # annulation doit le reverser, avec vérification anti-stock-négatif (le cas où une
            # partie de cette réception a déjà été consommée depuis).
            items = conn.execute("SELECT * FROM purchase_items WHERE purchase_order_id = ?", (order_id,)).fetchall()
            for it in items:
                product = conn.execute("SELECT * FROM products WHERE id = ?", (it["product_id"],)).fetchone()
                if product:
                    qty_before = product["quantity"]
                    new_qty = qty_before - it["quantity"]
                    if new_qty < 0:
                        conn.rollback()
                        conn.close()
                        return jsonify({
                            "success": False,
                            "error": f"Annulation impossible : le stock de {product['name']} a déjà été consommé depuis cette réception (reversal donnerait un stock négatif)"
                        }), 400
                    conn.execute("UPDATE products SET quantity=?, updated_at=CURRENT_TIMESTAMP, updated_by=? WHERE id=?",
                                 (new_qty, session.get("username"), product["id"]))
                    log_movement(conn, product["id"], product["product_code"], product["name"], "out",
                                 it["quantity"], f"Annulation achat ({existing['number']})", session.get("username"), qty_before, new_qty)
            log_audit(conn, session.get("username"), "CANCEL_PURCHASE_ORDER", "purchase_order", order_id,
                      details=f"BCD {existing['number']} annulé, stock reversé", old_value="Validé", new_value="Annulé")
        conn.execute("UPDATE purchase_orders SET status=? WHERE id=?", (new_status, order_id))
        conn.commit()
        conn.close()
        return jsonify({"success": True})
    except Exception as exc:
        conn.rollback()
        conn.close()
        return jsonify({"success": False, "error": str(exc)}), 500


@app.route("/api/purchase_orders/<int:order_id>", methods=["DELETE"])
@admin_required
def delete_purchase_order(order_id):
    conn = get_db_connection()
    existing = conn.execute("SELECT * FROM purchase_orders WHERE id = ?", (order_id,)).fetchone()
    if not existing:
        conn.close()
        return jsonify({"success": False, "error": "Introuvable"}), 404
    if existing["status"] == "Validé":
        conn.close()
        return jsonify({
            "success": False,
            "error": "Un achat validé (stock déjà réceptionné) ne peut pas être supprimé directement. Utilisez l'annulation pour préserver la traçabilité."
        }), 400
    try:
        conn.execute("DELETE FROM purchase_items WHERE purchase_order_id = ?", (order_id,))
        conn.execute("DELETE FROM purchase_orders WHERE id = ?", (order_id,))
        log_audit(conn, session.get("username"), "DELETE_PURCHASE_ORDER", "purchase_order", order_id,
                  details=f"BCD {existing['number']} supprimé (statut {existing['status']})")
        conn.commit()
        conn.close()
        return jsonify({"success": True})
    except Exception as exc:
        conn.rollback()
        conn.close()
        return jsonify({"success": False, "error": str(exc)}), 500


# ─────────────────────────────────────────────
# Bons de Commande Ventes (Sales Orders)
# ─────────────────────────────────────────────
@app.route("/api/sales_orders", methods=["GET"])
@module_required("sales_orders")
def get_sales_orders():
    conn = get_db_connection()
    rows = conn.execute("SELECT * FROM sales_orders ORDER BY date DESC, id DESC").fetchall()
    result = []
    for r in rows:
        items = conn.execute("SELECT * FROM sales_order_items WHERE sales_order_id = ?", (r["id"],)).fetchall()
        d = dict(r)
        d["items"] = [dict(i) for i in items]
        result.append(d)
    conn.close()
    return jsonify({"success": True, "sales_orders": result})


@app.route("/api/sales_orders", methods=["POST"])
@module_full_access_required("sales_orders")
def create_sales_order():
    data = request.get_json(force=True)
    items = data.get("items", [])
    conn = get_db_connection()
    client = conn.execute("SELECT * FROM clients WHERE id = ?", (data.get("client_id"),)).fetchone()
    if not client:
        conn.close()
        return jsonify({"success": False, "error": "Client introuvable"}), 400
    price_type = data.get("price_type") or None
    tot = None
    if price_type:
        # Phase 17 : prix lus dans la source unique (module Prix) selon le type choisi ; TVA et montants figés avec la commande
        try:
            items, tot = _pricing.apply_price_type(conn, items, price_type)
        except _pricing.PricingError as e:
            conn.close()
            return jsonify({"success": False, "error": str(e)}), 400
    total = sum(float(i["quantity"]) * float(i["unit_price"]) for i in items)
    number = next_number(conn, "sales_orders", "BCV")
    cur = conn.execute("""
        INSERT INTO sales_orders (number, client_id, client_name, date, total, status, notes, created_by,
                                  price_type, total_ht, total_tva, total_ttc)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
    """, (number, client["id"], client["name"], data.get("date"), round(total, 2),
          data.get("status", "Brouillon"), data.get("notes", ""), session.get("username"),
          price_type, tot["total_ht"] if tot else None, tot["total_tva"] if tot else None, tot["total_ttc"] if tot else None))
    order_id = cur.lastrowid
    for it in items:
        line_subtotal = float(it["quantity"]) * float(it["unit_price"])
        conn.execute("""
            INSERT INTO sales_order_items (sales_order_id, product_id, product_code, product_name, packaging, quantity, unit_price, subtotal,
                                           tva_rate, tva_amount)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """, (order_id, it["product_id"], it["product_code"], it["product_name"], it.get("packaging", ""),
              it["quantity"], it["unit_price"], _pricing.r2(line_subtotal), it.get("tva_rate"), it.get("tva")))
    notify(conn, "sales_order_created", "Nouveau bon de commande (vente)", f"{number} — {client['name']}\nTotal : {round(total,2)} DH",
           "sales_orders", entity_type="sales_order", entity_id=order_id, section="purchase_orders", dedup_key=f"evt:bcv:{order_id}")
    conn.commit()
    conn.close()
    return jsonify({"success": True, "id": order_id, "number": number})


@app.route("/api/sales_orders/<int:order_id>", methods=["PUT"])
@module_full_access_required("sales_orders")
def update_sales_order(order_id):
    data = request.get_json(force=True)
    conn = get_db_connection()
    existing = conn.execute("SELECT * FROM sales_orders WHERE id = ?", (order_id,)).fetchone()
    if not existing:
        conn.close()
        return jsonify({"success": False, "error": "Introuvable"}), 404
    new_status = data.get("status", existing["status"])
    conn.execute("UPDATE sales_orders SET status=? WHERE id=?", (new_status, order_id))
    conn.commit()
    conn.close()
    return jsonify({"success": True})


@app.route("/api/sales_orders/<int:order_id>", methods=["DELETE"])
@admin_required
def delete_sales_order(order_id):
    conn = get_db_connection()
    conn.execute("DELETE FROM sales_order_items WHERE sales_order_id = ?", (order_id,))
    conn.execute("DELETE FROM sales_orders WHERE id = ?", (order_id,))
    conn.commit()
    conn.close()
    return jsonify({"success": True})


# ─────────────────────────────────────────────
# Employés & Heures travaillées (Salaires)
# ─────────────────────────────────────────────
@app.route("/api/employees", methods=["GET"])
@module_required(SALARIES_HOURLY)
def get_employees():
    conn = get_db_connection()
    rows = conn.execute("SELECT * FROM employees ORDER BY name").fetchall()
    conn.close()
    return jsonify({"success": True, "employees": [dict(r) for r in rows]})


@app.route("/api/employees", methods=["POST"])
@module_full_access_required(SALARIES_HOURLY)
def create_employee():
    data = request.get_json(force=True)
    if not (data.get("name") or "").strip():
        return jsonify({"success": False, "error": "Le nom de l'employé ne peut pas être vide"}), 400
    if float(data.get("hourly_rate", 0) or 0) < 0:
        return jsonify({"success": False, "error": "Le taux horaire ne peut pas être négatif"}), 400
    conn = get_db_connection()
    cur = conn.execute("INSERT INTO employees (name, position, hourly_rate) VALUES (?, ?, ?)",
                        (data.get("name"), data.get("position", ""), float(data.get("hourly_rate", 0) or 0)))
    conn.commit()
    eid = cur.lastrowid
    conn.close()
    return jsonify({"success": True, "id": eid})


@app.route("/api/employees/<int:emp_id>", methods=["PUT"])
@module_full_access_required(SALARIES_HOURLY)
def update_employee(emp_id):
    data = request.get_json(force=True)
    conn = get_db_connection()
    existing = conn.execute("SELECT * FROM employees WHERE id = ?", (emp_id,)).fetchone()
    if not existing:
        conn.close()
        return jsonify({"success": False, "error": "Introuvable"}), 404
    new_rate = float(data.get("hourly_rate", 0) or 0)
    conn.execute("UPDATE employees SET name=?, position=?, hourly_rate=? WHERE id=?",
                 (data.get("name"), data.get("position", ""), new_rate, emp_id))
    if existing["hourly_rate"] != new_rate:
        log_audit(conn, session.get("username"), "UPDATE_HOURLY_RATE", "employee", emp_id,
                  f"{existing['name']} — Taux horaire : {existing['hourly_rate']} DH → {new_rate} DH",
                  old_value=existing["hourly_rate"], new_value=new_rate)
    conn.commit()
    conn.close()
    return jsonify({"success": True})


@app.route("/api/employees/<int:emp_id>", methods=["DELETE"])
@admin_required
def delete_employee(emp_id):
    conn = get_db_connection()
    conn.execute("DELETE FROM work_hours WHERE employee_id = ?", (emp_id,))
    conn.execute("DELETE FROM employees WHERE id = ?", (emp_id,))
    conn.commit()
    conn.close()
    return jsonify({"success": True})


@app.route("/api/work_hours", methods=["GET"])
@module_required(SALARIES_HOURLY)
def get_work_hours():
    conn = get_db_connection()
    month = request.args.get("month")
    year = request.args.get("year")
    query = """
        SELECT wh.*, e.name as employee_name, e.hourly_rate as hourly_rate
        FROM work_hours wh JOIN employees e ON wh.employee_id = e.id
    """
    params = []
    conditions = []
    if year:
        conditions.append("strftime('%Y', wh.work_date) = ?")
        params.append(str(year))
    if month:
        conditions.append("strftime('%m', wh.work_date) = ?")
        params.append(f"{int(month):02d}")
    if conditions:
        query += " WHERE " + " AND ".join(conditions)
    query += " ORDER BY wh.work_date DESC, wh.id DESC"
    rows = conn.execute(query, params).fetchall()
    conn.close()
    result = []
    for r in rows:
        d = dict(r)
        d["total_salary"] = round(d["hours"] * d["hourly_rate"], 2)
        result.append(d)
    return jsonify({"success": True, "work_hours": result})


@app.route("/api/work_hours", methods=["POST"])
@module_full_access_required(SALARIES_HOURLY)
def create_work_hours():
    data = request.get_json(force=True)
    conn = get_db_connection()
    cur = conn.execute("INSERT INTO work_hours (employee_id, work_date, hours, notes) VALUES (?, ?, ?, ?)",
                        (data.get("employee_id"), data.get("work_date"), float(data.get("hours", 0) or 0),
                         data.get("notes", "")))
    conn.commit()
    wid = cur.lastrowid
    conn.close()
    return jsonify({"success": True, "id": wid})


@app.route("/api/work_hours/<int:record_id>", methods=["PUT"])
@module_full_access_required(SALARIES_HOURLY)
def update_work_hours(record_id):
    data = request.get_json(force=True)
    conn = get_db_connection()
    conn.execute("UPDATE work_hours SET employee_id=?, work_date=?, hours=?, notes=? WHERE id=?",
                 (data.get("employee_id"), data.get("work_date"), float(data.get("hours", 0) or 0),
                  data.get("notes", ""), record_id))
    conn.commit()
    conn.close()
    return jsonify({"success": True})


@app.route("/api/work_hours/<int:record_id>", methods=["DELETE"])
@admin_required
def delete_work_hours(record_id):
    conn = get_db_connection()
    conn.execute("DELETE FROM work_hours WHERE id = ?", (record_id,))
    conn.commit()
    conn.close()
    return jsonify({"success": True})


def _valid_month(value):
    import re
    return bool(value) and bool(re.match(r"^\d{4}-\d{2}$", str(value)))


# ─────────────────────────────────────────────
# Charges & Dépenses (PARTIE 3-4, 19)
# ─────────────────────────────────────────────
# Catégories calculées automatiquement depuis un autre module : jamais saisissables manuellement,
# afin d'éviter tout double comptage (voir IMPORTANT — ÉVITER LES DOUBLES COMPTABILISATIONS).
AUTO_EXPENSE_CATEGORIES = {"Salaires", "Matières premières"}


@app.route("/api/expense_categories", methods=["GET"])
@module_required("expenses")
def get_expense_categories():
    conn = get_db_connection()
    rows = conn.execute("SELECT * FROM expense_categories ORDER BY is_auto, name").fetchall()
    conn.close()
    return jsonify({"success": True, "categories": [dict(r) for r in rows]})


@app.route("/api/expense_categories", methods=["POST"])
@module_full_access_required("expenses")
def create_expense_category():
    data = request.get_json(force=True)
    name = (data.get("name") or "").strip()
    if not name:
        return jsonify({"success": False, "error": "Le nom de la catégorie ne peut pas être vide"}), 400
    if name in AUTO_EXPENSE_CATEGORIES:
        return jsonify({"success": False, "error": "Cette catégorie est réservée au calcul automatique"}), 400
    conn = get_db_connection()
    try:
        cur = conn.execute("INSERT INTO expense_categories (name, is_auto) VALUES (?, 0)", (name,))
        conn.commit()
        return jsonify({"success": True, "id": cur.lastrowid})
    except Exception:
        return jsonify({"success": False, "error": "Cette catégorie existe déjà"}), 400
    finally:
        conn.close()


@app.route("/api/expenses", methods=["GET"])
@module_required("expenses")
def get_expenses():
    conn = get_db_connection()
    month = request.args.get("month")
    query = "SELECT * FROM expenses WHERE 1=1"
    params = []
    if month:
        query += " AND month = ?"
        params.append(month)
    query += " ORDER BY date DESC, id DESC"
    rows = conn.execute(query, params).fetchall()
    conn.close()
    return jsonify({"success": True, "expenses": [dict(r) for r in rows]})


# ─────────────────────────────────────────────
# PHASE 3C / §28 : pièces justificatives pour les charges (upload sécurisé)
# ─────────────────────────────────────────────
from werkzeug.utils import secure_filename

ATTACHMENTS_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "uploads", "expense_attachments")
ALLOWED_ATTACHMENT_EXTENSIONS = {"pdf", "jpg", "jpeg", "png"}
MAX_ATTACHMENT_SIZE = 5 * 1024 * 1024  # 5 Mo


def _allowed_attachment(filename):
    return "." in filename and filename.rsplit(".", 1)[1].lower() in ALLOWED_ATTACHMENT_EXTENSIONS


@app.route("/api/expenses/<int:expense_id>/attachment", methods=["POST"])
@module_full_access_required("expenses")
def upload_expense_attachment(expense_id):
    conn = get_db_connection()
    expense = conn.execute("SELECT * FROM expenses WHERE id = ?", (expense_id,)).fetchone()
    if not expense:
        conn.close()
        return jsonify({"success": False, "error": "Dépense introuvable"}), 404

    if "file" not in request.files:
        conn.close()
        return jsonify({"success": False, "error": "Aucun fichier fourni"}), 400
    file = request.files["file"]
    if not file or file.filename == "":
        conn.close()
        return jsonify({"success": False, "error": "Aucun fichier sélectionné"}), 400
    if not _allowed_attachment(file.filename):
        conn.close()
        return jsonify({"success": False, "error": "Format non autorisé (PDF, JPG ou PNG uniquement)"}), 400

    file.seek(0, os.SEEK_END)
    size = file.tell()
    file.seek(0)
    if size > MAX_ATTACHMENT_SIZE:
        conn.close()
        return jsonify({"success": False, "error": "Fichier trop volumineux (5 Mo maximum)"}), 400

    os.makedirs(ATTACHMENTS_DIR, exist_ok=True)
    original_name = secure_filename(file.filename)
    ext = original_name.rsplit(".", 1)[1].lower()
    stored_name = f"expense_{expense_id}_{int(datetime.datetime.now().timestamp())}.{ext}"
    dest_path = os.path.join(ATTACHMENTS_DIR, stored_name)
    file.save(dest_path)

    conn.execute("UPDATE expenses SET attachment_filename = ?, attachment_original_name = ? WHERE id = ?",
                 (stored_name, original_name, expense_id))
    log_audit(conn, session.get("username"), "UPLOAD_EXPENSE_ATTACHMENT", "expense", expense_id,
              details=f"Justificatif ajouté : {original_name}")
    conn.commit()
    conn.close()
    return jsonify({"success": True, "filename": stored_name, "original_name": original_name})


@app.route("/api/expenses/<int:expense_id>/attachment", methods=["GET"])
@module_required("expenses")
def download_expense_attachment(expense_id):
    from flask import send_from_directory
    conn = get_db_connection()
    expense = conn.execute("SELECT * FROM expenses WHERE id = ?", (expense_id,)).fetchone()
    conn.close()
    if not expense or not expense["attachment_filename"]:
        return jsonify({"success": False, "error": "Aucun justificatif pour cette dépense"}), 404
    # send_from_directory refuse toute tentative de traversée de chemin (../) automatiquement
    return send_from_directory(ATTACHMENTS_DIR, expense["attachment_filename"], as_attachment=True,
                                download_name=expense["attachment_original_name"] or expense["attachment_filename"])


@app.route("/api/expenses", methods=["POST"])
@module_full_access_required("expenses")
def create_expense():
    data = request.get_json(force=True)
    category = (data.get("category") or "").strip()
    if not category:
        return jsonify({"success": False, "error": "La catégorie est obligatoire"}), 400
    if category in AUTO_EXPENSE_CATEGORIES:
        return jsonify({"success": False, "error": f"'{category}' est calculée automatiquement depuis le module correspondant (Masse Salariale / Achats) et ne peut pas être saisie manuellement ici, pour éviter un double comptage"}), 400
    description = (data.get("description") or "").strip()
    if category == "Autres dépenses" and not description:
        return jsonify({"success": False, "error": "Veuillez préciser la nature de cette dépense"}), 400
    try:
        amount = float(data.get("amount", 0) or 0)
    except (TypeError, ValueError):
        return jsonify({"success": False, "error": "Montant invalide"}), 400
    if amount < 0:
        return jsonify({"success": False, "error": "Le montant ne peut pas être négatif"}), 400
    month = (data.get("month") or "").strip()
    if not _valid_month(month):
        return jsonify({"success": False, "error": "Mois invalide (format attendu : AAAA-MM)"}), 400
    date_val = data.get("date") or f"{month}-01"
    conn = get_db_connection()
    conn.execute("INSERT OR IGNORE INTO expense_categories (name, is_auto) VALUES (?, 0)", (category,))
    cur = conn.execute("""
        INSERT INTO expenses (category, amount, month, date, description, payment_mode, created_by, source)
        VALUES (?, ?, ?, ?, ?, ?, ?, 'Manuel')
    """, (category, amount, month, date_val, description, data.get("payment_mode", ""), session.get("username")))
    conn.commit()
    eid = cur.lastrowid
    conn.close()
    return jsonify({"success": True, "id": eid})


@app.route("/api/expenses/<int:expense_id>", methods=["PUT"])
@module_full_access_required("expenses")
def update_expense(expense_id):
    data = request.get_json(force=True)
    conn = get_db_connection()
    existing = conn.execute("SELECT * FROM expenses WHERE id = ?", (expense_id,)).fetchone()
    if not existing:
        conn.close()
        return jsonify({"success": False, "error": "Introuvable"}), 404
    category = (data.get("category") or existing["category"]).strip()
    if category in AUTO_EXPENSE_CATEGORIES:
        conn.close()
        return jsonify({"success": False, "error": f"'{category}' est calculée automatiquement et ne peut pas être modifiée ici"}), 400
    description = (data.get("description", existing["description"] or "") or "").strip()
    if category == "Autres dépenses" and not description:
        conn.close()
        return jsonify({"success": False, "error": "Veuillez préciser la nature de cette dépense"}), 400
    try:
        amount = float(data.get("amount", existing["amount"]))
    except (TypeError, ValueError):
        conn.close()
        return jsonify({"success": False, "error": "Montant invalide"}), 400
    if amount < 0:
        conn.close()
        return jsonify({"success": False, "error": "Le montant ne peut pas être négatif"}), 400
    month = (data.get("month") or existing["month"]).strip()
    if not _valid_month(month):
        conn.close()
        return jsonify({"success": False, "error": "Mois invalide (format attendu : AAAA-MM)"}), 400
    conn.execute("""
        UPDATE expenses SET category=?, amount=?, month=?, date=?, description=?, payment_mode=? WHERE id=?
    """, (category, amount, month, data.get("date", existing["date"]), description,
          data.get("payment_mode", existing["payment_mode"]), expense_id))
    conn.commit()
    conn.close()
    return jsonify({"success": True})


@app.route("/api/expenses/<int:expense_id>", methods=["DELETE"])
@module_full_access_required("expenses")
def delete_expense(expense_id):
    conn = get_db_connection()
    conn.execute("DELETE FROM expenses WHERE id = ?", (expense_id,))
    conn.commit()
    conn.close()
    return jsonify({"success": True})


# ─────────────────────────────────────────────
# Masse Salariale — calcul de paie (Employés & Vendeurs) — PARTIE 5-10
# ─────────────────────────────────────────────
def _compute_employee_payroll(conn, month):
    employees = conn.execute("SELECT * FROM employees ORDER BY name").fetchall()
    result = []
    for e in employees:
        hrow = conn.execute(
            "SELECT COALESCE(SUM(hours),0) as h, COUNT(*) as days FROM work_hours WHERE employee_id=? AND strftime('%Y-%m', work_date)=?",
            (e["id"], month)
        ).fetchone()
        total_hours = hrow["h"] or 0
        days_worked = hrow["days"] or 0
        base_salary = round(total_hours * (e["hourly_rate"] or 0), 2)
        prow = conn.execute(
            "SELECT COALESCE(SUM(amount),0) as p FROM employee_premiums WHERE employee_id=? AND month=?",
            (e["id"], month)
        ).fetchone()
        premium = prow["p"] or 0
        result.append({
            "id": e["id"], "name": e["name"], "position": e["position"], "hourly_rate": e["hourly_rate"],
            "month": month, "total_hours": total_hours, "days_worked": days_worked,
            "base_salary": base_salary, "premium": premium, "total": round(base_salary + premium, 2),
        })
    return result


def _compute_seller_payroll(conn, month):
    """Paie Vendeur : salaire fixe + prime + commission issue des BL.

    Un vendeur n'est pas payé à l'heure dans ce module. Les anciennes colonnes
    hourly_rate / seller_work_hours peuvent rester en base pour compatibilité,
    mais elles ne participent plus au calcul.
    """
    sellers = conn.execute("SELECT * FROM sellers ORDER BY name").fetchall()
    result = []
    for s in sellers:
        base_salary = round(float(s["fixed_salary"] or 0), 2)

        prow = conn.execute(
            "SELECT COALESCE(SUM(amount),0) as p FROM seller_premiums WHERE seller_id=? AND month=?",
            (s["id"], month)
        ).fetchone()
        premium = float(prow["p"] or 0)

        # Commission = ventes nettes des BL non annulés × taux de commission.
        srow = conn.execute("""
            SELECT COALESCE(SUM(total),0) as ca FROM delivery_notes
            WHERE seller_id=? AND status != 'Annulé' AND strftime('%Y-%m', date)=?
        """, (s["id"], month)).fetchone()
        net_sales = float(srow["ca"] or 0)
        commission = round(net_sales * float(s["commission_rate"] or 0) / 100.0, 2)

        nb_clients = conn.execute(
            "SELECT COUNT(*) as c FROM clients WHERE seller_id=?",
            (s["id"],)
        ).fetchone()["c"]

        result.append({
            "id": s["id"],
            "name": s["name"],
            "zone": s["zone"],
            "commission_rate": s["commission_rate"],
            "fixed_salary": base_salary,
            "month": month,
            "base_salary": base_salary,
            "premium": round(premium, 2),
            "net_sales": round(net_sales, 2),
            "commission": commission,
            "nb_clients": nb_clients,
            "total": round(base_salary + premium + commission, 2),
        })
    return result


@app.route("/api/payroll/employees", methods=["GET"])
@module_required(SALARIES_HOURLY)
def payroll_employees():
    month = request.args.get("month") or datetime.date.today().strftime("%Y-%m")
    if not _valid_month(month):
        return jsonify({"success": False, "error": "Mois invalide"}), 400
    conn = get_db_connection()
    result = _compute_employee_payroll(conn, month)
    conn.close()
    return jsonify({"success": True, "month": month, "payroll": result})


@app.route("/api/employees/<int:emp_id>/premiums", methods=["GET"])
@module_required(SALARIES_HOURLY)
def get_employee_premiums(emp_id):
    month = request.args.get("month")
    conn = get_db_connection()
    query = "SELECT * FROM employee_premiums WHERE employee_id=?"
    params = [emp_id]
    if month:
        query += " AND month=?"
        params.append(month)
    query += " ORDER BY month DESC, id DESC"
    rows = conn.execute(query, params).fetchall()
    conn.close()
    return jsonify({"success": True, "premiums": [dict(r) for r in rows]})


@app.route("/api/employees/<int:emp_id>/premiums", methods=["POST"])
@module_full_access_required(SALARIES_HOURLY)
def create_employee_premium(emp_id):
    data = request.get_json(force=True)
    month = (data.get("month") or "").strip()
    if not _valid_month(month):
        return jsonify({"success": False, "error": "Mois invalide (format attendu : AAAA-MM)"}), 400
    try:
        amount = float(data.get("amount", 0) or 0)
    except (TypeError, ValueError):
        return jsonify({"success": False, "error": "Montant invalide"}), 400
    if amount < 0:
        return jsonify({"success": False, "error": "La prime ne peut pas être négative"}), 400
    conn = get_db_connection()
    if not conn.execute("SELECT 1 FROM employees WHERE id=?", (emp_id,)).fetchone():
        conn.close()
        return jsonify({"success": False, "error": "Employé introuvable"}), 404
    cur = conn.execute(
        "INSERT INTO employee_premiums (employee_id, month, amount, description, created_by) VALUES (?, ?, ?, ?, ?)",
        (emp_id, month, amount, data.get("description", ""), session.get("username"))
    )
    conn.commit()
    pid = cur.lastrowid
    conn.close()
    return jsonify({"success": True, "id": pid})


@app.route("/api/employee_premiums/<int:premium_id>", methods=["DELETE"])
@module_full_access_required(SALARIES_HOURLY)
def delete_employee_premium(premium_id):
    conn = get_db_connection()
    conn.execute("DELETE FROM employee_premiums WHERE id=?", (premium_id,))
    conn.commit()
    conn.close()
    return jsonify({"success": True})


# ─────────────────────────────────────────────
# Vendeurs — PARTIE 8-15
# ─────────────────────────────────────────────
@app.route("/api/sellers/list", methods=["GET"])
@login_required
def get_sellers_list():
    """Liste allégée (nom/zone uniquement, sans données financières) utilisée pour l'assignation
    d'un vendeur à un Client ou un Bon de Livraison, même par un rôle sans accès au module Vendeurs."""
    conn = get_db_connection()
    rows = conn.execute("SELECT id, name, zone, active FROM sellers WHERE active=1 ORDER BY name").fetchall()
    conn.close()
    return jsonify({"success": True, "sellers": [dict(r) for r in rows]})


@app.route("/api/sellers", methods=["GET"])
@module_required("sellers")
def get_sellers():
    conn = get_db_connection()
    rows = conn.execute("SELECT * FROM sellers ORDER BY name").fetchall()
    conn.close()
    return jsonify({"success": True, "sellers": [dict(r) for r in rows]})


@app.route("/api/sellers", methods=["POST"])
@module_full_access_required("sellers")
def create_seller():
    data = request.get_json(force=True)
    name = (data.get("name") or "").strip()
    if not name:
        return jsonify({"success": False, "error": "Le nom du vendeur ne peut pas être vide"}), 400
    try:
        fixed_salary = float(data.get("fixed_salary", 0) or 0)
        commission_rate = float(data.get("commission_rate", 0) or 0)
    except (TypeError, ValueError):
        return jsonify({"success": False, "error": "Valeur numérique invalide"}), 400
    if fixed_salary < 0:
        return jsonify({"success": False, "error": "Le salaire fixe ne peut pas être négatif"}), 400
    if commission_rate < 0 or commission_rate > 100:
        return jsonify({"success": False, "error": "Le taux de commission doit être compris entre 0 et 100"}), 400
    conn = get_db_connection()
    cur = conn.execute("""
        INSERT INTO sellers (name, zone, phone, hourly_rate, fixed_salary, commission_rate, active)
        VALUES (?, ?, ?, 0, ?, ?, 1)
    """, (name, data.get("zone", ""), data.get("phone", ""), fixed_salary, commission_rate))
    conn.commit()
    sid = cur.lastrowid
    conn.close()
    return jsonify({"success": True, "id": sid})


@app.route("/api/sellers/<int:seller_id>", methods=["PUT"])
@module_full_access_required("sellers")
def update_seller(seller_id):
    data = request.get_json(force=True)
    conn = get_db_connection()
    existing = conn.execute("SELECT * FROM sellers WHERE id=?", (seller_id,)).fetchone()
    if not existing:
        conn.close()
        return jsonify({"success": False, "error": "Vendeur introuvable"}), 404
    name = (data.get("name") or existing["name"]).strip()
    if not name:
        conn.close()
        return jsonify({"success": False, "error": "Le nom du vendeur ne peut pas être vide"}), 400
    try:
        fixed_salary = float(data.get("fixed_salary", existing["fixed_salary"] or 0) or 0)
        commission_rate = float(data.get("commission_rate", existing["commission_rate"] or 0) or 0)
    except (TypeError, ValueError):
        conn.close()
        return jsonify({"success": False, "error": "Valeur numérique invalide"}), 400
    if fixed_salary < 0:
        conn.close()
        return jsonify({"success": False, "error": "Le salaire fixe ne peut pas être négatif"}), 400
    if commission_rate < 0 or commission_rate > 100:
        conn.close()
        return jsonify({"success": False, "error": "Le taux de commission doit être compris entre 0 et 100"}), 400
    active = 1 if data.get("active", existing["active"]) else 0
    conn.execute("""
        UPDATE sellers SET name=?, zone=?, phone=?, hourly_rate=0, fixed_salary=?, commission_rate=?, active=? WHERE id=?
    """, (name, data.get("zone", existing["zone"]), data.get("phone", existing["phone"]), fixed_salary, commission_rate, active, seller_id))
    changes = []
    if (existing["commission_rate"] or 0) != commission_rate:
        changes.append(f"Commission : {existing['commission_rate'] or 0}% → {commission_rate}%")
    if (existing["fixed_salary"] or 0) != fixed_salary:
        changes.append(f"Salaire fixe : {existing['fixed_salary'] or 0} DH → {fixed_salary} DH")
    if changes:
        log_audit(conn, session.get("username"), "UPDATE_SELLER", "seller", seller_id, f"{name} — " + " ; ".join(changes))
    conn.commit()
    conn.close()
    return jsonify({"success": True})


@app.route("/api/sellers/<int:seller_id>", methods=["DELETE"])
@admin_required
def delete_seller(seller_id):
    conn = get_db_connection()
    # Ne casse jamais l'intégrité des données historiques : détache les clients/BL plutôt que
    # d'empêcher la suppression. Les BL et commissions déjà réalisés restent inchangés.
    conn.execute("UPDATE clients SET seller_id=NULL WHERE seller_id=?", (seller_id,))
    conn.execute("UPDATE delivery_notes SET seller_id=NULL WHERE seller_id=?", (seller_id,))
    conn.execute("DELETE FROM seller_premiums WHERE seller_id=?", (seller_id,))
    conn.execute("DELETE FROM sellers WHERE id=?", (seller_id,))
    conn.commit()
    conn.close()
    return jsonify({"success": True})


@app.route("/api/sellers/<int:seller_id>/premiums", methods=["GET"])
@module_required("sellers")
def get_seller_premiums(seller_id):
    month = request.args.get("month")
    conn = get_db_connection()
    query = "SELECT * FROM seller_premiums WHERE seller_id=?"
    params = [seller_id]
    if month:
        query += " AND month=?"
        params.append(month)
    query += " ORDER BY month DESC, id DESC"
    rows = conn.execute(query, params).fetchall()
    conn.close()
    return jsonify({"success": True, "premiums": [dict(r) for r in rows]})


@app.route("/api/sellers/<int:seller_id>/premiums", methods=["POST"])
@module_full_access_required("sellers")
def create_seller_premium(seller_id):
    data = request.get_json(force=True)
    month = (data.get("month") or "").strip()
    if not _valid_month(month):
        return jsonify({"success": False, "error": "Mois invalide (format attendu : AAAA-MM)"}), 400
    try:
        amount = float(data.get("amount", 0) or 0)
    except (TypeError, ValueError):
        return jsonify({"success": False, "error": "Montant invalide"}), 400
    if amount < 0:
        return jsonify({"success": False, "error": "La prime ne peut pas être négative"}), 400
    conn = get_db_connection()
    if not conn.execute("SELECT 1 FROM sellers WHERE id=?", (seller_id,)).fetchone():
        conn.close()
        return jsonify({"success": False, "error": "Vendeur introuvable"}), 404
    cur = conn.execute(
        "INSERT INTO seller_premiums (seller_id, month, amount, description, created_by) VALUES (?, ?, ?, ?, ?)",
        (seller_id, month, amount, data.get("description", ""), session.get("username"))
    )
    conn.commit()
    pid = cur.lastrowid
    conn.close()
    return jsonify({"success": True, "id": pid})


@app.route("/api/seller_premiums/<int:premium_id>", methods=["DELETE"])
@module_full_access_required("sellers")
def delete_seller_premium(premium_id):
    conn = get_db_connection()
    conn.execute("DELETE FROM seller_premiums WHERE id=?", (premium_id,))
    conn.commit()
    conn.close()
    return jsonify({"success": True})


@app.route("/api/sellers/payroll", methods=["GET"])
@module_required("sellers")
def sellers_payroll():
    month = request.args.get("month") or datetime.date.today().strftime("%Y-%m")
    if not _valid_month(month):
        return jsonify({"success": False, "error": "Mois invalide"}), 400
    conn = get_db_connection()
    result = _compute_seller_payroll(conn, month)
    conn.close()
    return jsonify({"success": True, "month": month, "payroll": result})


@app.route("/api/sellers/<int:seller_id>/detail", methods=["GET"])
@module_required("sellers")
def seller_detail(seller_id):
    month = request.args.get("month") or datetime.date.today().strftime("%Y-%m")
    if not _valid_month(month):
        return jsonify({"success": False, "error": "Mois invalide"}), 400
    conn = get_db_connection()
    seller = conn.execute("SELECT * FROM sellers WHERE id=?", (seller_id,)).fetchone()
    if not seller:
        conn.close()
        return jsonify({"success": False, "error": "Vendeur introuvable"}), 404
    clients = conn.execute("SELECT id, name, city, alias FROM clients WHERE seller_id=? ORDER BY name", (seller_id,)).fetchall()
    notes = conn.execute("""
        SELECT id, number, client_name, date, total, status FROM delivery_notes
        WHERE seller_id=? AND strftime('%Y-%m', date)=? ORDER BY date DESC, id DESC
    """, (seller_id, month)).fetchall()
    products_sold = conn.execute("""
        SELECT di.product_name, SUM(di.quantity) as total_qty
        FROM delivery_items di JOIN delivery_notes n ON di.delivery_note_id = n.id
        WHERE n.seller_id=? AND n.status != 'Annulé' AND strftime('%Y-%m', n.date)=?
        GROUP BY di.product_id ORDER BY total_qty DESC
    """, (seller_id, month)).fetchall()
    payroll = next((p for p in _compute_seller_payroll(conn, month) if p["id"] == seller_id), None)
    conn.close()
    return jsonify({
        "success": True, "seller": dict(seller),
        "clients": [dict(c) for c in clients],
        "delivery_notes": [dict(n) for n in notes],
        "products_sold": [dict(p) for p in products_sold],
        "payroll": payroll,
    })


# ─────────────────────────────────────────────
# Utilisateurs (admin)
# ─────────────────────────────────────────────
@app.route("/api/users", methods=["GET"])
@module_required("users")
def get_users():
    conn = get_db_connection()
    rows = conn.execute("SELECT id, username, role, permissions, poste, created_at FROM users ORDER BY username").fetchall()
    conn.close()
    return jsonify({"success": True, "users": [dict(r) for r in rows]})


@app.route("/api/users", methods=["POST"])
@admin_required
def create_user():
    import json
    data = request.get_json(force=True)
    if not (data.get("username") or "").strip():
        return jsonify({"success": False, "error": "L'identifiant ne peut pas être vide"}), 400
    role = data.get("role", "worker")
    if role not in ("admin", "administration", "worker"):
        return jsonify({"success": False, "error": "Rôle invalide"}), 400
    permissions = json.dumps([p for p in (data.get("permissions") or []) if p in ALL_MODULES] if role != "admin" else ALL_MODULES)
    conn = get_db_connection()
    try:
        cur = conn.execute("INSERT INTO users (username, password_hash, role, permissions, poste, must_change_password) VALUES (?, ?, ?, ?, ?, 1)",
                            (data.get("username"), generate_password_hash(data.get("password", "")), role, permissions, (data.get("poste") or None)))
        uid = cur.lastrowid
        log_audit(conn, session.get("username"), "CREATE_USER", "user", uid, f"{data.get('username')} ({role})")
        notify(conn, "admin_user_created", "Utilisateur créé", f"{data.get('username')} ({role}) par {session.get('username')}",
               ADMIN_SYSTEM, priority="SYSTEME", env="SYSTEME", entity_type="user", entity_id=uid, section="users",
               dedup_key=f"evt:user_new:{uid}")
        conn.commit()
        return jsonify({"success": True, "id": uid})
    except Exception as e:
        return jsonify({"success": False, "error": str(e)}), 400
    finally:
        conn.close()


@app.route("/api/users/<int:user_id>", methods=["PUT"])
@admin_required
def update_user(user_id):
    import json
    data = request.get_json(force=True)
    role = data.get("role", "worker")
    if role not in ("admin", "administration", "worker"):
        return jsonify({"success": False, "error": "Rôle invalide"}), 400
    permissions = json.dumps([p for p in (data.get("permissions") or []) if p in ALL_MODULES] if role != "admin" else ALL_MODULES)
    conn = get_db_connection()
    if data.get("password"):
        conn.execute("UPDATE users SET username=?, password_hash=?, role=?, permissions=?, poste=?, must_change_password=1 WHERE id=?",
                     (data.get("username"), generate_password_hash(data["password"]), role, permissions, (data.get("poste") or None), user_id))
    else:
        conn.execute("UPDATE users SET username=?, role=?, permissions=?, poste=? WHERE id=?",
                     (data.get("username"), role, permissions, (data.get("poste") or None), user_id))
    log_audit(conn, session.get("username"), "UPDATE_USER", "user", user_id, f"{data.get('username')} ({role})")
    notify(conn, "admin_user_updated", "Utilisateur / permissions modifiés",
           f"{data.get('username')} ({role}) par {session.get('username')}", ADMIN_SYSTEM, priority="SYSTEME", env="SYSTEME",
           entity_type="user", entity_id=user_id, section="users")
    conn.commit()
    conn.close()
    return jsonify({"success": True})


@app.route("/api/users/<int:user_id>", methods=["DELETE"])
@admin_required
def delete_user(user_id):
    if user_id == session.get("user_id"):
        return jsonify({"success": False, "error": "Impossible de supprimer votre propre compte"}), 400
    conn = get_db_connection()
    target = conn.execute("SELECT username FROM users WHERE id=?", (user_id,)).fetchone()
    conn.execute("DELETE FROM users WHERE id = ?", (user_id,))
    log_audit(conn, session.get("username"), "DELETE_USER", "user", user_id, target["username"] if target else None)
    notify(conn, "admin_user_deleted", "Utilisateur supprimé", f"{target['username'] if target else user_id} par {session.get('username')}",
           ADMIN_SYSTEM, priority="SYSTEME", env="SYSTEME", entity_type="user", section="users")
    conn.commit()
    conn.close()
    return jsonify({"success": True})


@app.route("/api/audit_log", methods=["GET"])
@module_required("audit_log")
def get_audit_log():
    conn = get_db_connection()
    search = (request.args.get("search") or "").strip()
    entity_type = request.args.get("entity_type")
    action = request.args.get("action")

    # PHASE 3A / §1-2 : pagination + tri réels côté serveur (table à croissance illimitée)
    try:
        page = max(int(request.args.get("page", 1)), 1)
    except (TypeError, ValueError):
        page = 1
    try:
        page_size = int(request.args.get("page_size", 50))
    except (TypeError, ValueError):
        page_size = 50
    if request.args.get("export") == "1":
        page_size = 5000  # export CSV/Excel : jusqu'à 5000 lignes, filtres conservés
    else:
        page_size = page_size if page_size in (25, 50, 100) else 50

    sort_field = request.args.get("sort_field", "id")
    sort_dir = request.args.get("sort_dir", "desc").lower()
    allowed_sort_fields = {"id", "username", "action", "entity_type", "created_at"}
    if sort_field not in allowed_sort_fields:
        sort_field = "id"
    sort_dir = "ASC" if sort_dir == "asc" else "DESC"

    where = "WHERE 1=1"
    params = []
    if search:
        where += " AND (username LIKE ? OR action LIKE ? OR details LIKE ? OR entity_type LIKE ?)"
        like = f"%{search}%"
        params += [like, like, like, like]
    if entity_type:
        where += " AND entity_type = ?"
        params.append(entity_type)
    if action:
        where += " AND action = ?"
        params.append(action)

    total = conn.execute(f"SELECT COUNT(*) AS c FROM audit_log {where}", params).fetchone()["c"]
    rows = conn.execute(
        f"SELECT * FROM audit_log {where} ORDER BY {sort_field} {sort_dir} LIMIT ? OFFSET ?",
        params + [page_size, (page - 1) * page_size]
    ).fetchall()
    conn.close()
    return jsonify({
        "success": True,
        "entries": [dict(r) for r in rows],
        "pagination": {
            "page": page, "page_size": page_size, "total": total,
            "total_pages": max(1, (total + page_size - 1) // page_size),
        },
    })


# ─────────────────────────────────────────────
# PHASE 3C / §16-17 : gestion des sauvegardes (liste + déclenchement manuel) et restauration
# ─────────────────────────────────────────────
from database import BACKUP_DIR, DB_PATH as _DB_PATH


@app.route("/api/admin/backups", methods=["GET"])
@admin_system_required
def list_backups():
    from database import backup_database
    backups = []
    if os.path.isdir(BACKUP_DIR):
        for fname in sorted(os.listdir(BACKUP_DIR), reverse=True):
            if fname.startswith("stock_usine_") and fname.endswith(".db"):
                fpath = os.path.join(BACKUP_DIR, fname)
                try:
                    stat = os.stat(fpath)
                    backups.append({
                        "filename": fname,
                        "size_bytes": stat.st_size,
                        "created_at": datetime.datetime.fromtimestamp(stat.st_mtime).strftime("%Y-%m-%d %H:%M:%S"),
                    })
                except OSError:
                    continue
    last_backup = backups[0]["created_at"] if backups else None
    return jsonify({
        "success": True,
        "backups": backups,
        "last_backup": last_backup,
        "retention_count": __import__("database").BACKUP_KEEP_COUNT,
        "backup_dir": BACKUP_DIR,
    })


@app.route("/api/admin/backups/run", methods=["POST"])
@admin_system_required
@idempotent
def run_backup_now():
    from database import backup_database
    path = backup_database()
    conn = get_db_connection()
    if path:
        log_audit(conn, session.get("username"), "MANUAL_BACKUP", "database", None,
                  details=f"Backup manuel créé : {os.path.basename(path)}")
        notify(conn, "admin_backup", "Sauvegarde créée", f"{os.path.basename(path)} par {session.get('username')}", ADMIN_SYSTEM,
               priority="SYSTEME", env="SYSTEME", section="admin_tools")
        conn.commit()
        conn.close()
        return jsonify({"success": True, "filename": os.path.basename(path)})
    conn.close()
    return jsonify({"success": False, "error": "Échec de la création du backup"}), 500


@app.route("/api/admin/restore", methods=["POST"])
@admin_required
def restore_backup():
    """PHASE 3C / §17 : restauration réservée à l'admin. Crée toujours un backup de
    sécurité de l'état actuel avant de remplacer la base, vérifie l'intégrité du fichier
    choisi avant restauration, et journalise l'opération. Jamais accessible à un Worker
    (verrouillé par @admin_required)."""
    import sqlite3
    import shutil
    data = request.get_json(force=True)
    filename = (data.get("filename") or "").strip()
    confirm = data.get("confirm") is True
    if not filename or "/" in filename or "\\" in filename or ".." in filename:
        return jsonify({"success": False, "error": "Nom de fichier de backup invalide"}), 400
    if not confirm:
        return jsonify({"success": False, "error": "Confirmation requise pour restaurer (les données actuelles seront remplacées)"}), 400

    backup_path = os.path.join(BACKUP_DIR, filename)
    if not os.path.isfile(backup_path):
        return jsonify({"success": False, "error": "Backup introuvable"}), 404

    # Vérifie l'intégrité du fichier de backup AVANT de toucher à la base actuelle
    try:
        test_conn = sqlite3.connect(backup_path)
        result = test_conn.execute("PRAGMA integrity_check").fetchone()
        test_conn.close()
        if not result or result[0] != "ok":
            return jsonify({"success": False, "error": "Le fichier de backup semble corrompu (échec du contrôle d'intégrité)"}), 400
    except Exception as exc:
        return jsonify({"success": False, "error": f"Impossible de lire ce backup : {exc}"}), 400

    from database import backup_database
    safety_path = backup_database()  # backup de sécurité de l'état actuel avant remplacement

    try:
        src = sqlite3.connect(backup_path)
        dest = sqlite3.connect(_DB_PATH)
        with dest:
            src.backup(dest)
        src.close()
        dest.close()
        result = "success"
    except Exception as exc:
        result = f"failure: {exc}"
        conn = get_db_connection()
        conn.execute(
            "INSERT INTO restore_log (performed_by, backup_filename, safety_backup_filename, result) VALUES (?, ?, ?, ?)",
            (session.get("username"), filename, os.path.basename(safety_path) if safety_path else None, result)
        )
        log_audit(conn, session.get("username"), "RESTORE_DATABASE", "database", None,
                  details=f"Échec restauration depuis {filename}", result="failure")
        conn.commit()
        conn.close()
        return jsonify({"success": False, "error": f"Échec de la restauration : {exc}"}), 500

    conn = get_db_connection()
    conn.execute(
        "INSERT INTO restore_log (performed_by, backup_filename, safety_backup_filename, result) VALUES (?, ?, ?, ?)",
        (session.get("username"), filename, os.path.basename(safety_path) if safety_path else None, result)
    )
    log_audit(conn, session.get("username"), "RESTORE_DATABASE", "database", None,
              details=f"Base restaurée depuis {filename} (backup de sécurité : {os.path.basename(safety_path) if safety_path else 'échoué'})")
    conn.commit()
    conn.close()
    return jsonify({"success": True, "safety_backup": os.path.basename(safety_path) if safety_path else None})


@app.route("/api/admin/restore_log", methods=["GET"])
@admin_system_required
def get_restore_log():
    conn = get_db_connection()
    rows = conn.execute("SELECT * FROM restore_log ORDER BY id DESC LIMIT 100").fetchall()
    conn.close()
    return jsonify({"success": True, "entries": [dict(r) for r in rows]})


# ─────────────────────────────────────────────
# PHASE 3C / §18 : vérificateur d'intégrité (lecture seule — ne corrige jamais
# automatiquement, ne fait que rapporter OK/WARNING/ERROR par catégorie)
# ─────────────────────────────────────────────
@app.route("/api/admin/integrity_check", methods=["GET"])
@admin_system_required
def integrity_check():
    conn = get_db_connection()
    report = []

    def add(category, level, message, count=None):
        report.append({"category": category, "level": level, "message": message, "count": count})

    # Erreurs SQLite natives
    try:
        pragma_result = conn.execute("PRAGMA integrity_check").fetchone()[0]
        if pragma_result == "ok":
            add("sqlite", "OK", "Aucune erreur SQLite détectée")
        else:
            add("sqlite", "ERROR", f"PRAGMA integrity_check : {pragma_result}")
    except Exception as exc:
        add("sqlite", "ERROR", f"Échec du contrôle SQLite : {exc}")

    # Règlements orphelins (sans BL)
    n = conn.execute("""
        SELECT COUNT(*) AS c FROM settlements s
        WHERE NOT EXISTS (SELECT 1 FROM delivery_notes d WHERE d.id = s.delivery_note_id)
    """).fetchone()["c"]
    add("settlements", "OK" if n == 0 else "ERROR", f"{n} règlement(s) sans BL associé", n)

    # Lignes de BL orphelines (produit inexistant)
    n = conn.execute("""
        SELECT COUNT(*) AS c FROM delivery_items di
        WHERE NOT EXISTS (SELECT 1 FROM products p WHERE p.id = di.product_id)
    """).fetchone()["c"]
    add("delivery_items", "OK" if n == 0 else "WARNING", f"{n} ligne(s) de BL référençant un produit inexistant", n)

    # Doublons de numéros de documents (ne devrait jamais arriver, UNIQUE en base)
    for table, label in [("delivery_notes", "BL"), ("invoices", "Factures"), ("purchase_orders", "BC"),
                          ("return_notes", "BR"), ("production_orders", "Productions")]:
        n = conn.execute(f"""
            SELECT COUNT(*) AS c FROM (SELECT number FROM {table} GROUP BY number HAVING COUNT(*) > 1)
        """).fetchone()["c"]
        add(table, "OK" if n == 0 else "ERROR", f"{n} numéro(s) de {label} en double", n)

    # Stocks négatifs (incohérence physique)
    n = conn.execute("SELECT COUNT(*) AS c FROM products WHERE quantity < 0").fetchone()["c"]
    add("products", "OK" if n == 0 else "ERROR", f"{n} produit(s) avec un stock négatif", n)

    # Commissions sans vendeur associé
    try:
        n = conn.execute("""
            SELECT COUNT(*) AS c FROM delivery_notes d
            WHERE d.seller_id IS NOT NULL AND NOT EXISTS (SELECT 1 FROM sellers s WHERE s.id = d.seller_id)
        """).fetchone()["c"]
        add("sellers", "OK" if n == 0 else "WARNING", f"{n} BL référençant un vendeur inexistant", n)
    except Exception:
        pass

    # Soldes incohérents : règlements dépassant le total du document
    n = conn.execute("""
        SELECT COUNT(*) AS c FROM (
            SELECT d.id, d.total, COALESCE(SUM(s.amount), 0) AS paid
            FROM delivery_notes d LEFT JOIN settlements s ON s.delivery_note_id = d.id
            WHERE d.status != 'Annulé'
            GROUP BY d.id HAVING paid > d.total + 0.01
        )
    """).fetchone()["c"]
    add("settlements", "OK" if n == 0 else "ERROR", f"{n} BL avec des règlements dépassant le total (solde incohérent)", n)

    # Charges logistiques en double (même BL, même date, même montant — signe probable de
    # double-saisie, la catégorie "Logistique" n'est pas rattachée à un BL par une clé stricte)
    try:
        n = conn.execute("""
            SELECT COUNT(*) AS c FROM (
                SELECT date, amount, description FROM expenses
                WHERE category = 'Logistique'
                GROUP BY date, amount, description HAVING COUNT(*) > 1
            )
        """).fetchone()["c"]
        add("expenses_logistique", "OK" if n == 0 else "WARNING", f"{n} charge(s) logistique(s) potentiellement en double", n)
    except Exception:
        pass

    conn.close()
    levels = [r["level"] for r in report]
    overall = "ERROR" if "ERROR" in levels else ("WARNING" if "WARNING" in levels else "OK")
    return jsonify({"success": True, "overall": overall, "checks": report, "checked_at": datetime.datetime.now().isoformat()})


# ─────────────────────────────────────────────
# PHASE 3C / §20 : sessions actives (traçabilité + révocation admin)
# ─────────────────────────────────────────────
@app.route("/api/admin/sessions", methods=["GET"])
@admin_system_required
def list_active_sessions():
    conn = get_db_connection()
    rows = conn.execute("""
        SELECT id, username, ip_address, created_at, last_activity, revoked
        FROM active_sessions WHERE revoked = 0 ORDER BY last_activity DESC LIMIT 200
    """).fetchall()
    conn.close()
    return jsonify({"success": True, "sessions": [dict(r) for r in rows]})


@app.route("/api/admin/sessions/<int:session_id>/revoke", methods=["POST"])
@admin_system_required
def revoke_session(session_id):
    conn = get_db_connection()
    row = conn.execute("SELECT * FROM active_sessions WHERE id = ?", (session_id,)).fetchone()
    if not row:
        conn.close()
        return jsonify({"success": False, "error": "Session introuvable"}), 404
    conn.execute("UPDATE active_sessions SET revoked = 1, revoked_at = CURRENT_TIMESTAMP WHERE id = ?", (session_id,))
    log_audit(conn, session.get("username"), "REVOKE_SESSION", "session", session_id,
              details=f"Session de {row['username']} déconnectée")
    conn.commit()
    conn.close()
    return jsonify({"success": True})


@app.route("/api/admin/sessions/revoke_user/<username>", methods=["POST"])
@admin_system_required
def revoke_all_sessions_for_user(username):
    conn = get_db_connection()
    conn.execute("UPDATE active_sessions SET revoked = 1, revoked_at = CURRENT_TIMESTAMP WHERE username = ? AND revoked = 0",
                 (username,))
    log_audit(conn, session.get("username"), "REVOKE_ALL_SESSIONS", "user", None,
              details=f"Toutes les sessions de {username} déconnectées")
    conn.commit()
    conn.close()
    return jsonify({"success": True})


# ─────────────────────────────────────────────
# PHASE 3C / §23 : health check technique
# ─────────────────────────────────────────────
@app.route("/api/health", methods=["GET"])
def health_check():
    """Endpoint public minimal (juste OK/ERROR) pour un monitoring externe simple.
    Le détail complet (base, stockage, permissions fichiers, espace disque) n'est
    renvoyé qu'à un admin authentifié, pour ne pas exposer d'information technique
    interne à un visiteur non authentifié."""
    checks = {}
    overall = "OK"

    try:
        conn = get_db_connection()
        conn.execute("SELECT 1").fetchone()
        conn.close()
        checks["database"] = "OK"
    except Exception as exc:
        checks["database"] = f"ERROR: {exc}"
        overall = "ERROR"

    if session.get("role") == "admin":
        try:
            checks["storage_writable"] = "OK" if os.access(os.path.dirname(_DB_PATH), os.W_OK) else "ERROR"
            if checks["storage_writable"] != "OK":
                overall = "ERROR"
        except Exception:
            checks["storage_writable"] = "ERROR"
            overall = "ERROR"

        try:
            usage = shutil = __import__("shutil").disk_usage(os.path.dirname(_DB_PATH))
            free_pct = usage.free / usage.total * 100
            checks["disk_free_percent"] = round(free_pct, 1)
            if free_pct < 5:
                checks["disk_space"] = "ERROR"
                overall = "ERROR"
            elif free_pct < 15:
                checks["disk_space"] = "WARNING"
                overall = "WARNING" if overall == "OK" else overall
            else:
                checks["disk_space"] = "OK"
        except Exception:
            checks["disk_space"] = "UNKNOWN"

        try:
            checks["backups_dir_exists"] = "OK" if os.path.isdir(BACKUP_DIR) else "WARNING"
        except Exception:
            checks["backups_dir_exists"] = "UNKNOWN"

    return jsonify({"success": True, "status": overall, "checks": checks,
                     "timestamp": datetime.datetime.now().isoformat()})


# ─────────────────────────────────────────────
# PHASE 3B / §14 : clôture mensuelle
# ─────────────────────────────────────────────
def _compute_period_financials(conn, period_start, period_end):
    revenue = conn.execute(
        "SELECT COALESCE(SUM(total),0) AS s FROM delivery_notes WHERE status='Validé' AND date BETWEEN ? AND ?",
        (period_start, period_end)
    ).fetchone()["s"]
    settlements_total = conn.execute(
        "SELECT COALESCE(SUM(amount),0) AS s FROM settlements WHERE date BETWEEN ? AND ?",
        (period_start, period_end)
    ).fetchone()["s"]
    purchases_total = conn.execute(
        "SELECT COALESCE(SUM(total),0) AS s FROM purchase_orders WHERE status='Validé' AND date BETWEEN ? AND ?",
        (period_start, period_end)
    ).fetchone()["s"]
    expenses_total = conn.execute(
        "SELECT COALESCE(SUM(amount),0) AS s FROM expenses WHERE date BETWEEN ? AND ?",
        (period_start, period_end)
    ).fetchone()["s"]
    payroll_total = 0
    try:
        rows = conn.execute("SELECT employee_id, SUM(hours) AS h FROM work_hours WHERE work_date BETWEEN ? AND ? GROUP BY employee_id",
                             (period_start, period_end)).fetchall()
        for r in rows:
            emp = conn.execute("SELECT hourly_rate FROM employees WHERE id = ?", (r["employee_id"],)).fetchone()
            if emp:
                payroll_total += (r["h"] or 0) * (emp["hourly_rate"] or 0)
        premiums = conn.execute("SELECT COALESCE(SUM(amount),0) AS s FROM employee_premiums WHERE month BETWEEN ? AND ?",
                                 (period_start[:7], period_end[:7])).fetchone()["s"]
        payroll_total += premiums or 0
    except Exception:
        payroll_total = 0
    commissions_total = 0
    try:
        sellers = conn.execute("SELECT id, commission_rate, fixed_salary FROM sellers WHERE active = 1").fetchall()
        for s in sellers:
            net_sales = conn.execute(
                "SELECT COALESCE(SUM(total),0) AS s FROM delivery_notes WHERE seller_id = ? AND status = 'Validé' AND date BETWEEN ? AND ?",
                (s["id"], period_start, period_end)
            ).fetchone()["s"]
            commissions_total += round((net_sales or 0) * (s["commission_rate"] or 0) / 100.0, 2)
            commissions_total += s["fixed_salary"] or 0
        seller_premiums = conn.execute("SELECT COALESCE(SUM(amount),0) AS s FROM seller_premiums WHERE month BETWEEN ? AND ?",
                                        (period_start[:7], period_end[:7])).fetchone()["s"]
        commissions_total += seller_premiums or 0
    except Exception:
        commissions_total = 0
    result = revenue - purchases_total - expenses_total - payroll_total - commissions_total
    return {
        "revenue": round(revenue, 2), "settlements_total": round(settlements_total, 2),
        "purchases_total": round(purchases_total, 2), "expenses_total": round(expenses_total, 2),
        "payroll_total": round(payroll_total, 2), "commissions_total": round(commissions_total, 2),
        "result": round(result, 2),
    }


@app.route("/api/admin/monthly_closings", methods=["GET"])
@admin_system_required
def list_monthly_closings():
    conn = get_db_connection()
    rows = conn.execute("SELECT * FROM monthly_closings ORDER BY period DESC").fetchall()
    conn.close()
    return jsonify({"success": True, "closings": [dict(r) for r in rows]})


@app.route("/api/admin/monthly_closings", methods=["POST"])
@admin_system_required
@idempotent
def create_monthly_closing():
    """Enregistre un instantané financier de la période (mois). N'empêche PAS les
    opérations du mois suivant (§14 : « Ne pas bloquer les opérations du mois suivant »)
    — la clôture est un instantané figé destiné à l'historique/reporting, pas un verrou
    technique sur les tables. Toute correction après clôture reste possible mais doit
    passer par les mécanismes d'audit déjà en place (annulation, log_audit avec raison)."""
    data = request.get_json(force=True)
    period = (data.get("period") or "").strip()  # format "YYYY-MM"
    if not _re.match(r"^\d{4}-\d{2}$", period or ""):
        return jsonify({"success": False, "error": "Période invalide (format attendu : AAAA-MM)"}), 400
    period_start = f"{period}-01"
    import calendar
    year, month = int(period[:4]), int(period[5:7])
    last_day = calendar.monthrange(year, month)[1]
    period_end = f"{period}-{last_day:02d}"

    conn = get_db_connection()
    existing = conn.execute("SELECT * FROM monthly_closings WHERE period = ?", (period,)).fetchone()
    if existing:
        conn.close()
        return jsonify({"success": False, "error": f"La période {period} est déjà clôturée (le {existing['closed_at']})"}), 400

    try:
        financials = _compute_period_financials(conn, period_start, period_end)
        conn.execute("""
            INSERT INTO monthly_closings (period, period_start, period_end, revenue, settlements_total,
                purchases_total, expenses_total, payroll_total, commissions_total, result, closed_by)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """, (period, period_start, period_end, financials["revenue"], financials["settlements_total"],
              financials["purchases_total"], financials["expenses_total"], financials["payroll_total"],
              financials["commissions_total"], financials["result"], session.get("username")))
        log_audit(conn, session.get("username"), "MONTHLY_CLOSING", "monthly_closing", None,
                  details=f"Clôture {period} — résultat estimé {financials['result']} DH")
        conn.commit()
        conn.close()
        return jsonify({"success": True, "period": period, **financials})
    except Exception as exc:
        conn.rollback()
        conn.close()
        return jsonify({"success": False, "error": str(exc)}), 500





# ─────────────────────────────────────────────
# Historique de Stock (traçabilité complète)
# ─────────────────────────────────────────────
@app.route("/api/stock_history", methods=["GET"])
@module_required("stock_history")
def stock_history():
    conn = get_db_connection()
    where = "WHERE 1=1"
    params = []
    product_id = request.args.get("product_id")
    mtype = request.args.get("type")
    date_start = request.args.get("date_start")
    date_end = request.args.get("date_end")
    search = request.args.get("search")
    if product_id:
        where += " AND product_id = ?"
        params.append(product_id)
    if mtype:
        where += " AND type = ?"
        params.append(mtype)
    if date_start:
        where += " AND date(created_at) >= date(?)"
        params.append(date_start)
    if date_end:
        where += " AND date(created_at) <= date(?)"
        params.append(date_end)
    if search:
        where += " AND (product_name LIKE ? OR product_code LIKE ? OR reason LIKE ?)"
        like = f"%{search}%"
        params.extend([like, like, like])

    # PHASE 3A / §1-2 : pagination + tri réels côté serveur (table à croissance illimitée)
    try:
        page = max(int(request.args.get("page", 1)), 1)
    except (TypeError, ValueError):
        page = 1
    try:
        page_size = int(request.args.get("page_size", 50))
    except (TypeError, ValueError):
        page_size = 50
    if request.args.get("export") == "1":
        page_size = 5000  # export CSV/Excel : jusqu'à 5000 lignes, filtres conservés
    else:
        page_size = page_size if page_size in (25, 50, 100) else 50

    sort_field = request.args.get("sort_field", "created_at")
    sort_dir = request.args.get("sort_dir", "desc").lower()
    allowed_sort_fields = {"created_at", "product_name", "quantity", "type"}
    if sort_field not in allowed_sort_fields:
        sort_field = "created_at"
    sort_dir = "ASC" if sort_dir == "asc" else "DESC"

    total = conn.execute(f"SELECT COUNT(*) AS c FROM stock_movements {where}", params).fetchone()["c"]
    rows = conn.execute(
        f"SELECT * FROM stock_movements {where} ORDER BY {sort_field} {sort_dir}, id DESC LIMIT ? OFFSET ?",
        params + [page_size, (page - 1) * page_size]
    ).fetchall()
    conn.close()
    return jsonify({
        "success": True,
        "movements": [dict(r) for r in rows],
        "pagination": {
            "page": page, "page_size": page_size, "total": total,
            "total_pages": max(1, (total + page_size - 1) // page_size),
        },
    })



# ─────────────────────────────────────────────
# Preview Production & Historique
# ─────────────────────────────────────────────
@app.route("/api/recipes/<int:recipe_id>/preview", methods=["POST"])
@module_required("recipes")
def preview_recipe_production(recipe_id):
    """Aperçu des besoins avant « Valider la production ». Même résolution (produits, quantités, fournées) et
    mêmes formules que la validation serveur : matières premières de la recette = quantité de la recette × nombre de
    fournées, UNE seule multiplication (jamais par produit fini ni par quantité demandée) ; emballages = quantité par
    unité × quantité fabriquée de chaque produit sélectionné. Ne modifie jamais aucun stock."""
    data = request.get_json(force=True)
    try:
        lot_count = float(data.get("lot_count", 0) or 0)
    except (TypeError, ValueError):
        lot_count = 0
    if lot_count <= 0:
        return jsonify({"success": False, "error": "Le nombre de fournées doit être un entier strictement positif"}), 400
    conn = get_db_connection()
    recipe = conn.execute("SELECT * FROM recipes WHERE id = ?", (recipe_id,)).fetchone()
    if not recipe:
        conn.close()
        return jsonify({"success": False, "error": "Recette introuvable"}), 404
    units_per_lot = float(recipe["units_per_lot"] or 1)

    recipe_products = _get_recipe_products(conn, recipe_id)
    explicit = isinstance(data.get("outputs"), list)
    outputs = None
    if explicit or recipe_products:
        outputs, oerr = _resolve_recipe_outputs(conn, recipe, lot_count, data)
        if oerr:
            conn.close()
            return jsonify({"success": False, "error": oerr}), 400
    suggested = {a["product_id"]: a["suggested_per_lot"] for a in _recipe_associated_products(conn, recipe)[0]}
    product = None
    total_units = None
    if outputs:
        outputs_preview, output_ids = [], []
        for p, out_qty in outputs:
            w = _product_unit_weight(p)
            outputs_preview.append({"product_id": p["id"], "product_name": p["name"], "product_code": p["product_code"],
                                    "packaging": p["packaging"], "per_lot": suggested.get(p["id"], 0), "quantity": out_qty,
                                    "unit_weight_kg": w["kg"] if w else None,
                                    "unit_weight_label": w["label"] if w else None,
                                    "line_weight_kg": round(w["kg"] * out_qty, 6) if w else None})
            output_ids.append((p["id"], out_qty))
    else:
        product = conn.execute("SELECT * FROM products WHERE id = ?", (recipe["product_id"],)).fetchone()
        total_units = lot_count * units_per_lot
        w = _product_unit_weight(product) if product else None
        outputs_preview = [{"product_id": recipe["product_id"], "product_name": product["name"] if product else None,
                             "product_code": product["product_code"] if product else None,
                             "packaging": product["packaging"] if product else None,
                             "per_lot": units_per_lot, "quantity": total_units,
                             "unit_weight_kg": w["kg"] if w else None, "unit_weight_label": w["label"] if w else None,
                             "line_weight_kg": round(w["kg"] * total_units, 6) if w else None}]
        output_ids = [(recipe["product_id"], total_units)]

    # Matières premières (recette) — quantité par fournée × nombre de fournées, une seule fois pour
    # l'ensemble de la production, quel que soit le nombre de produits finis sélectionnés.
    ingredients = conn.execute("""
        SELECT ri.*, p.name as product_name, p.product_code as product_code, p.unit as product_unit, p.quantity as stock_qty
        FROM recipe_ingredients ri JOIN products p ON ri.product_id = p.id
        WHERE ri.recipe_id = ?
    """, (recipe_id,)).fetchall()
    raw_materials = []
    for ing in ingredients:
        recipe_unit = ing["unit"]
        stock_unit = ing["product_unit"] or recipe_unit
        req_recipe = float(ing["quantity"]) * lot_count            # dans l'unité de la recette
        unit_error = None
        try:
            req_qty = round(unit_convert(req_recipe, recipe_unit, stock_unit), 6)  # dans l'unité de STOCK
        except UnitError as exc:
            req_qty, unit_error = req_recipe, str(exc)
        avail = float(ing["stock_qty"] or 0)
        raw_materials.append({
            "product_id": ing["product_id"],
            "product_name": ing["product_name"],
            "product_code": ing["product_code"],
            "unit": recipe_unit,
            "stock_unit": stock_unit,
            "per_lot": ing["quantity"],
            "lots": lot_count,
            "required_recipe_unit": round(req_recipe, 6),
            "required": req_qty,
            "available": avail,
            "remaining": None if unit_error else round(avail - req_qty, 6),
            "shortage": 0 if unit_error else round(max(0.0, req_qty - avail), 6),
            "unit_error": unit_error,
            "sufficient": unit_error is None and (avail - req_qty) >= -1e-9
        })

    # Emballages — quantité par unité × quantité fabriquée, additionnés sur tous les produits finis sélectionnés
    packaging_by_id = {}
    for out_product_id, out_qty in output_ids:
        packaging_items = conn.execute("""
            SELECT ppi.*, p.name as packaging_name, p.product_code as packaging_code, p.unit as packaging_unit, p.quantity as stock_qty
            FROM product_packaging_items ppi JOIN products p ON ppi.packaging_product_id = p.id
            WHERE ppi.product_id = ?
        """, (out_product_id,)).fetchall()
        for pkg in packaging_items:
            entry = packaging_by_id.setdefault(pkg["packaging_product_id"], {
                "product_id": pkg["packaging_product_id"],
                "product_name": pkg["packaging_name"],
                "product_code": pkg["packaging_code"],
                "unit": pkg["packaging_unit"],
                "available": pkg["stock_qty"],
                "required": 0,
                "per_unit": float(pkg["quantity_per_unit"]),
                "total_units": 0,
            })
            if abs(entry["per_unit"] - float(pkg["quantity_per_unit"])) > 1e-12:
                entry["per_unit"] = None          # quantités par unité différentes selon les produits : pas de valeur unique
            entry["required"] += float(pkg["quantity_per_unit"]) * out_qty
            entry["total_units"] += out_qty
    packaging = []
    for entry in packaging_by_id.values():
        entry["remaining"] = round(float(entry["available"] or 0) - entry["required"], 6)
        entry["shortage"] = round(max(0.0, entry["required"] - float(entry["available"] or 0)), 6)
        entry["sufficient"] = entry["available"] >= entry["required"]
        packaging.append(entry)

    # Cohérence indicative poids du mélange / poids demandé (information, jamais bloquant : un léger surplus de
    # mélange n'empêche pas la production, et aucun rendement n'est inventé).
    theoretical = recipe_batch_weight(conn, recipe_id)
    theoretical_kg = round(theoretical["batch_weight_kg"] * lot_count, 3)
    missing_weight = [o["product_name"] for o in outputs_preview if o["unit_weight_kg"] is None]
    requested_kg = None if missing_weight else round(sum(o["line_weight_kg"] for o in outputs_preview), 3)
    weight_warning = None
    if requested_kg is not None and theoretical_kg > 0 and requested_kg > theoretical_kg * 1.02:
        weight_warning = (f"Les quantités demandées représentent {fmt_qty(requested_kg)} kg alors que les matières premières "
                          f"de {fmt_qty(lot_count)} fournée(s) donnent environ {fmt_qty(theoretical_kg)} kg de mélange : "
                          f"vérifiez le nombre de fournées.")
    weights = {"requested_kg": requested_kg, "theoretical_kg": theoretical_kg,
               "theoretical_estimated": theoretical["batch_weight_estimated"],
               "products_without_weight": missing_weight, "warning": weight_warning}

    conn.close()
    return jsonify({
        "success": True,
        "recipe_name": recipe["name"],
        "multi_product": bool(recipe_products),
        "product_name": product["name"] if product else None,
        "units_per_lot": units_per_lot,
        "lot_count": lot_count,
        "total_units": total_units,
        "outputs": outputs_preview,
        "raw_materials": raw_materials,
        "packaging": packaging,
        "weights": weights,
        "can_produce": all(r["sufficient"] for r in raw_materials) and all(p["sufficient"] for p in packaging)
    })


@app.route("/api/production_history", methods=["GET"])
@module_required("production_orders")
def get_production_history():
    conn = get_db_connection()
    rows = conn.execute("""
        SELECT po.*, r.name as recipe_name
        FROM production_orders po
        LEFT JOIN recipes r ON po.recipe_id = r.id
        WHERE po.status = 'Terminé'
        ORDER BY po.date DESC, po.id DESC
    """).fetchall()
    result = []
    for row in rows:
        d = dict(row)
        d["consumptions"] = [dict(r) for r in conn.execute(
            "SELECT * FROM production_lot_consumptions WHERE production_order_id = ?", (row["id"],)
        ).fetchall()]
        # Phase 4 — Partie 1 : tous les produits finis générés (plusieurs pour une recette
        # multi-produits, un seul en mode legacy).
        d["outputs"] = [dict(r) for r in conn.execute(
            "SELECT * FROM production_order_outputs WHERE production_order_id = ?", (row["id"],)
        ).fetchall()]
        result.append(d)
    conn.close()
    return jsonify({"success": True, "history": result})


# ─────────────────────────────────────────────
# Dashboard
# ─────────────────────────────────────────────
@app.route("/api/stock_alerts_count", methods=["GET"])
@login_required
def stock_alerts_count():
    """Compte léger (Rupture+Critique+Faible) pour le badge de la barre de navigation,
    accessible à tous les rôles connectés — comme les Alertes Stock déjà visibles sur le
    Tableau de bord de base (non financier)."""
    conn = get_db_connection()
    count = conn.execute(
        "SELECT COUNT(*) as c FROM products WHERE quantity <= low_stock_threshold"
    ).fetchone()["c"]
    conn.close()
    return jsonify({"success": True, "count": count})


@app.route("/api/global_search", methods=["GET"])
@login_required
def global_search():
    """Recherche globale instantanée (Phase 4 §6) — interroge en parallèle Clients,
    Produits, Matières premières, Fournisseurs, BL, Factures et Vendeurs, en respectant
    strictement les permissions par module de l'utilisateur connecté (aucune donnée à
    laquelle il n'a pas accès n'apparaît dans les résultats)."""
    q = (request.args.get("q") or "").strip()
    if len(q) < 2:
        return jsonify({"success": True, "results": {}})
    like = f"%{q}%"
    conn = get_db_connection()
    results = {}
    try:
        if has_module_access("clients"):
            rows = conn.execute(
                "SELECT id, name, alias, phone FROM clients WHERE name LIKE ? OR alias LIKE ? OR phone LIKE ? ORDER BY name LIMIT 6",
                (like, like, like)
            ).fetchall()
            if rows:
                results["clients"] = [{"id": r["id"], "label": r["name"], "sub": r["alias"] or r["phone"] or "", "section": "clients"} for r in rows]

        if has_module_access("products"):
            rows = conn.execute(
                "SELECT id, name, product_code FROM products WHERE type='finished' AND (name LIKE ? OR product_code LIKE ?) ORDER BY name LIMIT 6",
                (like, like)
            ).fetchall()
            if rows:
                results["products"] = [{"id": r["id"], "label": r["name"], "sub": r["product_code"] or "", "section": "products"} for r in rows]

        if has_module_access("raw_materials"):
            rows = conn.execute(
                "SELECT id, name, product_code FROM products WHERE type='raw' AND (name LIKE ? OR product_code LIKE ?) ORDER BY name LIMIT 6",
                (like, like)
            ).fetchall()
            if rows:
                results["raw_materials"] = [{"id": r["id"], "label": r["name"], "sub": r["product_code"] or "", "section": "raw_materials"} for r in rows]

        if has_module_access("suppliers"):
            rows = conn.execute(
                "SELECT id, name, phone FROM suppliers WHERE name LIKE ? OR phone LIKE ? ORDER BY name LIMIT 6",
                (like, like)
            ).fetchall()
            if rows:
                results["suppliers"] = [{"id": r["id"], "label": r["name"], "sub": r["phone"] or "", "section": "suppliers"} for r in rows]

        if has_module_access("delivery_notes"):
            rows = conn.execute(
                "SELECT id, number, client_name, total FROM delivery_notes WHERE number LIKE ? OR client_name LIKE ? ORDER BY date DESC LIMIT 6",
                (like, like)
            ).fetchall()
            if rows:
                results["delivery_notes"] = [{"id": r["id"], "label": r["number"], "sub": f"{r['client_name']} — {round(r['total'] or 0, 2)} DH", "section": "delivery_notes"} for r in rows]

        if has_module_access("invoices"):
            rows = conn.execute(
                "SELECT id, number, client_name, ttc FROM invoices WHERE number LIKE ? OR client_name LIKE ? ORDER BY date DESC LIMIT 6",
                (like, like)
            ).fetchall()
            if rows:
                results["invoices"] = [{"id": r["id"], "label": r["number"], "sub": f"{r['client_name']} — {round(r['ttc'] or 0, 2)} DH", "section": "invoices"} for r in rows]

        if has_module_access("sellers"):
            rows = conn.execute(
                "SELECT id, name, zone FROM sellers WHERE name LIKE ? ORDER BY name LIMIT 6",
                (like,)
            ).fetchall()
            if rows:
                results["sellers"] = [{"id": r["id"], "label": r["name"], "sub": r["zone"] or "", "section": "sellers"} for r in rows]
    finally:
        conn.close()
    return jsonify({"success": True, "results": results})


# ─────────────────────────────────────────────
# Centre de notifications persistant (voir notifications.py). Visibilité = permissions COURANTES.
# ─────────────────────────────────────────────
def _notif_access(conn):
    """(user_id, modules visibles ou None si admin, date de création du compte) lus en base à chaque requête."""
    _notif.ensure_schema_if_missing(conn)  # ex. base restaurée depuis une ancienne sauvegarde
    u = conn.execute("SELECT id, role, permissions, created_at FROM users WHERE id = ?", (session.get("user_id"),)).fetchone()
    if not u:
        return None, [], None
    try:
        perms = _json.loads(u["permissions"] or "[]")
    except Exception:
        perms = []
    return u["id"], _notif.allowed_modules(u["role"], perms, WORKER_FORBIDDEN_MODULES), u["created_at"]


_PRIORITY_ICON = {"URGENT": "🔴", "ALERTE": "🟠", "INFORMATION": "🔵", "SUCCES": "🟢", "SYSTEME": "⚙️"}


def _notif_out(n):
    n["is_read"] = bool(n.get("is_read"))
    n["icon"] = _PRIORITY_ICON.get(n.get("priority"), "🔵")
    n["desc"] = (n.get("message") or "").replace("\n", " · ")
    return n


@app.route("/api/notifications", methods=["GET"])
@login_required
def get_notifications():
    """Liste paginée (aperçu : per_page=8 ; centre complet : pagination + filtres)."""
    conn = get_db_connection()
    try:
        uid, allowed, created = _notif_access(conn)
        if uid is None:
            return jsonify({"success": False, "error": "Compte introuvable"}), 401
        _notif.sync_alerts(conn)
        a = request.args
        try:
            page, per_page = int(a.get("page", 1)), int(a.get("per_page", 20))
        except ValueError:
            return jsonify({"success": False, "error": "Pagination invalide"}), 400
        items, total, has_more = _notif.list_notifications(
            conn, uid, allowed, created, page=page, per_page=per_page, status=a.get("status", "all"), q=(a.get("q") or "").strip(),
            type_=a.get("type", ""), priority=a.get("priority", ""), env=a.get("env", ""), module=a.get("module", ""),
            period=a.get("period", ""), start=a.get("start", ""), end=a.get("end", ""))
        unread = _notif.unread_count(conn, uid, allowed, created)
        out = {"success": True, "items": [_notif_out(n) for n in items], "total": total, "page": page, "has_more": has_more,
               "unread": unread, "count": unread}
        if a.get("facets"):
            out["types"], out["modules"] = _notif.facets(conn, allowed, created)
        return jsonify(out)
    finally:
        conn.close()


@app.route("/api/notifications/unread_count", methods=["GET"])
@login_required
def notifications_unread_count():
    conn = get_db_connection()
    try:
        uid, allowed, created = _notif_access(conn)
        if uid is None:
            return jsonify({"success": False, "error": "Compte introuvable"}), 401
        _notif.sync_alerts(conn)
        return jsonify({"success": True, "unread": _notif.unread_count(conn, uid, allowed, created)})
    finally:
        conn.close()


def _notif_mark(fn_name):
    conn = get_db_connection()
    try:
        uid, allowed, created = _notif_access(conn)
        if uid is None:
            return jsonify({"success": False, "error": "Compte introuvable"}), 401
        nid = int(request.view_args["nid"])
        if not _notif.get_visible(conn, nid, allowed, created):  # inexistante OU non autorisée → même réponse
            return jsonify({"success": False, "error": "Notification introuvable"}), 404
        getattr(_notif, fn_name)(conn, uid, nid)
        conn.commit()
        return jsonify({"success": True, "unread": _notif.unread_count(conn, uid, allowed, created)})
    finally:
        conn.close()


@app.route("/api/notifications/<int:nid>/read", methods=["POST"])
@login_required
def notification_read(nid):
    return _notif_mark("mark_read")


@app.route("/api/notifications/<int:nid>/unread", methods=["POST"])
@login_required
def notification_unread(nid):
    return _notif_mark("mark_unread")


@app.route("/api/notifications/read_all", methods=["POST"])
@login_required
def notifications_read_all():
    conn = get_db_connection()
    try:
        uid, allowed, created = _notif_access(conn)
        if uid is None:
            return jsonify({"success": False, "error": "Compte introuvable"}), 401
        n = _notif.mark_all_read(conn, uid, allowed, created)
        conn.commit()
        return jsonify({"success": True, "marked": n, "unread": _notif.unread_count(conn, uid, allowed, created)})
    finally:
        conn.close()


@app.route("/api/notifications/<int:nid>/open", methods=["POST"])
@login_required
def notification_open(nid):
    """Ouvre la cible : l'autorisation est revérifiée ICI (permission du module de la notification, état courant).
    Marque la notification comme lue et renvoie où naviguer."""
    conn = get_db_connection()
    try:
        uid, allowed, created = _notif_access(conn)
        if uid is None:
            return jsonify({"success": False, "error": "Compte introuvable"}), 401
        n = _notif.get_visible(conn, nid, allowed, created)
        if not n or not has_module_access(n["module"]):
            return jsonify({"success": False, "error": "Accès à cet élément non autorisé"}), 403
        _notif.mark_read(conn, uid, nid)
        conn.commit()
        return jsonify({"success": True, "target": {"env": n["env"], "section": n["section"], "module": n["module"],
                        "entity_type": n["entity_type"], "entity_id": n["entity_id"]},
                        "unread": _notif.unread_count(conn, uid, allowed, created)})
    finally:
        conn.close()


def notify(conn, type_, title, message, module, **kw):
    """Raccourci d'émission (même transaction que l'opération métier ; ne lève jamais)."""
    kw.setdefault("user", session.get("username") if request else None)
    return _notif.emit(conn, type_, title, message, module, **kw)


@app.route("/api/dashboard", methods=["GET"])
@module_required("dashboard")
def dashboard():
    conn = get_db_connection()
    ca_start = request.args.get("ca_start")
    ca_end = request.args.get("ca_end")
    month = request.args.get("month") or datetime.date.today().strftime("%Y-%m")
    if not _valid_month(month):
        month = datetime.date.today().strftime("%Y-%m")

    nb_products = conn.execute("SELECT COUNT(*) as c FROM products WHERE type='finished'").fetchone()["c"]
    nb_raw = conn.execute("SELECT COUNT(*) as c FROM products WHERE type='raw'").fetchone()["c"]
    nb_movements = conn.execute("SELECT COUNT(*) as c FROM stock_movements").fetchone()["c"]

    low_stock = conn.execute("SELECT * FROM products WHERE quantity > 0 AND quantity <= low_stock_threshold ORDER BY quantity ASC").fetchall()
    out_stock = conn.execute("SELECT * FROM products WHERE quantity <= 0 ORDER BY name").fetchall()

    ca_query = "SELECT COALESCE(SUM(ttc), 0) as ca FROM invoices WHERE status != 'Annulé'"
    ca_params = []
    if ca_start:
        ca_query += " AND date >= ?"
        ca_params.append(ca_start)
    if ca_end:
        ca_query += " AND date <= ?"
        ca_params.append(ca_end)
    ca = conn.execute(ca_query, ca_params).fetchone()["ca"]

    top_products = conn.execute("""
        SELECT product_code, product_name, SUM(quantity) as total_qty, SUM(subtotal) as total_amount
        FROM invoice_items GROUP BY product_id ORDER BY total_qty DESC LIMIT 5
    """).fetchall()

    top_returns = conn.execute("""
        SELECT product_code, product_name, SUM(quantity) as total_qty
        FROM return_items GROUP BY product_id ORDER BY total_qty DESC LIMIT 5
    """).fetchall()

    top_clients = conn.execute("""
        SELECT client_name, COUNT(*) as nb_orders, SUM(ttc) as total_ttc
        FROM invoices WHERE status != 'Annulé' GROUP BY client_id ORDER BY total_ttc DESC LIMIT 5
    """).fetchall()

    # Tableau de performance mensuelle par produit fini (basé sur les Factures du mois en cours)
    month_start = datetime.date.today().replace(day=1).isoformat()
    product_stats = conn.execute("""
        SELECT p.product_code, p.name as product_name, p.quantity as current_stock,
               COALESCE(SUM(ii.quantity), 0) as quantity_sold,
               COALESCE(SUM(ii.subtotal), 0) as revenue,
               COUNT(DISTINCT i.id) as nb_sales
        FROM products p
        LEFT JOIN invoice_items ii ON ii.product_id = p.id
        LEFT JOIN invoices i ON i.id = ii.invoice_id AND i.status != 'Annulé' AND i.date >= ?
        WHERE p.type = 'finished'
        GROUP BY p.id
        ORDER BY revenue DESC
    """, (month_start,)).fetchall()

    # Données du nouveau widget Recap des ventes par client + État des règlements.
    recap_rows = conn.execute("""
        SELECT dn.client_id, c.name AS client, COUNT(*) AS nb_bl,
               COALESCE(SUM(dn.total),0) AS total_sales, MAX(dn.date) AS last_order,
               COALESCE(SUM((SELECT COALESCE(SUM(st.amount),0) FROM settlements st WHERE st.delivery_note_id=dn.id)),0) AS paid
        FROM delivery_notes dn JOIN clients c ON c.id=dn.client_id
        WHERE dn.status != 'Annulé' AND strftime('%Y-%m', dn.date)=?
        GROUP BY dn.client_id, c.name
        ORDER BY total_sales DESC LIMIT 5
    """, (month,)).fetchall()
    recap_payload = []
    for r in recap_rows:
        total_sales = float(r["total_sales"] or 0)
        paid = float(r["paid"] or 0)
        recap_payload.append({
            "client": r["client"], "nb_bl": r["nb_bl"], "total_sales": round(total_sales, 2),
            "paid": round(paid, 2), "remaining": round(max(total_sales - paid, 0), 2),
            "last_order": r["last_order"],
        })

    settlement_note_rows = conn.execute("""
        SELECT dn.total, dn.sale_type, dn.due_date,
               COALESCE((SELECT SUM(st.amount) FROM settlements st WHERE st.delivery_note_id=dn.id),0) AS paid
        FROM delivery_notes dn WHERE dn.status != 'Annulé' AND strftime('%Y-%m', dn.date) = ?
    """, (month,)).fetchall()
    settlement_total_paid = round(sum(float(r["paid"] or 0) for r in settlement_note_rows), 2)
    settlement_total_remaining = round(
        sum(max(float(r["total"] or 0) - float(r["paid"] or 0), 0) for r in settlement_note_rows), 2
    )
    settlement_statuses = [
        _settlement_status(r["total"], r["paid"], r["sale_type"], r["due_date"])[0] for r in settlement_note_rows
    ]
    settlement_summary = {
        "total_paid": settlement_total_paid,
        "total_remaining": settlement_total_remaining,
        "paid": sum(1 for s in settlement_statuses if s == "Payé"),
        "partial": sum(1 for s in settlement_statuses if s == "Partiel"),
        "unpaid": sum(1 for s in settlement_statuses if s in ("Impayé", "En retard")),
    }

    result = {
        "success": True,
        "counts": {"products": nb_products, "raw_materials": nb_raw, "movements": nb_movements},
        "low_stock": [dict(r) for r in low_stock],
        "out_stock": [dict(r) for r in out_stock],
        "ca": ca,
        "top_products": [dict(r) for r in top_products],
        "top_returns": [dict(r) for r in top_returns],
        "top_clients": [dict(r) for r in top_clients],
        "product_stats": [dict(r) for r in product_stats],
        "sales_recap": recap_payload,
        "settlements_summary": settlement_summary,
    }

    # Les sections financières/administratives ci-dessous exposent des données sensibles
    # (charges, masse salariale, commissions, résultat) : réservées aux rôles autorisés
    # (PARTIE 29). Un Worker reçoit uniquement les sections ci-dessus (stock, produits).
    can_see_financials = session.get("role") != "worker"
    result["month"] = month

    if can_see_financials:
        # ── PARTIE 4 / 19 : Ventes, Charges, Résultat du mois ──────────────────
        sales_row = conn.execute("""
            SELECT COALESCE(SUM(total), 0) as s FROM delivery_notes
            WHERE status != 'Annulé' AND strftime('%Y-%m', date) = ?
        """, (month,)).fetchone()
        sales_month = sales_row["s"] or 0

        manual_expenses = conn.execute("""
            SELECT category, COALESCE(SUM(amount), 0) as total FROM expenses
            WHERE month = ? GROUP BY category
        """, (month,)).fetchall()
        manual_total = sum(r["total"] for r in manual_expenses)

        employee_payroll = _compute_employee_payroll(conn, month)
        seller_payroll = _compute_seller_payroll(conn, month)
        payroll_total = round(sum(p["total"] for p in employee_payroll) + sum(p["total"] for p in seller_payroll), 2)

        purchases_row = conn.execute("""
            SELECT COALESCE(SUM(total), 0) as p FROM purchase_orders
            WHERE status = 'Validé' AND strftime('%Y-%m', date) = ?
        """, (month,)).fetchone()
        purchases_month = purchases_row["p"] or 0

        charges_breakdown = [{"category": r["category"], "amount": r["total"]} for r in manual_expenses]
        if payroll_total:
            charges_breakdown.append({"category": "Salaires (Masse Salariale)", "amount": payroll_total})
        if purchases_month:
            charges_breakdown.append({"category": "Matières premières (Achats validés)", "amount": purchases_month})
        charges_month = round(manual_total + payroll_total + purchases_month, 2)
        estimated_result = round(sales_month - charges_month, 2)

        result["financial"] = {
            "month": month,
            "sales": sales_month,
            "charges": charges_month,
            "charges_breakdown": charges_breakdown,
            "result": estimated_result,
            "no_data": sales_month == 0 and charges_month == 0,
        }

        # ── PARTIE 13 : Performance des Vendeurs ────────────────────────────────
        result["sellers_performance"] = seller_payroll
        result["payroll_employees"] = employee_payroll

        # ── PARTIE 16.2 : Production actuelle ───────────────────────────────────
        prod_counts = conn.execute("""
            SELECT status, COUNT(*) as c FROM production_orders GROUP BY status
        """).fetchall()
        prod_month = conn.execute("""
            SELECT COUNT(*) as c FROM production_orders WHERE strftime('%Y-%m', date) = ?
        """, (month,)).fetchone()["c"]
        prod_recent = conn.execute("""
            SELECT number, product_name, quantity, status, date, responsible
            FROM production_orders ORDER BY id DESC LIMIT 10
        """).fetchall()
        result["production_summary"] = {
            "by_status": {r["status"]: r["c"] for r in prod_counts},
            "month_total": prod_month,
            "recent": [dict(r) for r in prod_recent],
        }

        # ── PARTIE 16.3 : Achats / Bons de Commande ─────────────────────────────
        purchase_counts = conn.execute("SELECT status, COUNT(*) as c FROM purchase_orders GROUP BY status").fetchall()
        purchase_recent = conn.execute("""
            SELECT number, supplier_name, total, status, date FROM purchase_orders ORDER BY id DESC LIMIT 10
        """).fetchall()
        result["purchases_summary"] = {
            "month_total": purchases_month,
            "by_status": {r["status"]: r["c"] for r in purchase_counts},
            "recent": [dict(r) for r in purchase_recent],
        }

        # ── PARTIE 16.4 : Bons de Livraison / Ventes ────────────────────────────
        today = datetime.date.today().isoformat()
        sales_today_row = conn.execute("""
            SELECT COALESCE(SUM(total), 0) as s FROM delivery_notes WHERE status != 'Annulé' AND date = ?
        """, (today,)).fetchone()
        deliveries_recent = conn.execute("""
            SELECT d.number, d.client_name, d.total, d.payment_mode, d.status, d.date,
                   s.name as seller_name
            FROM delivery_notes d LEFT JOIN sellers s ON s.id = d.seller_id
            ORDER BY d.id DESC LIMIT 10
        """).fetchall()
        result["deliveries_summary"] = {
            "today_total": sales_today_row["s"] or 0,
            "month_total": sales_month,
            "recent": [dict(r) for r in deliveries_recent],
        }

        # ── PARTIE 16.5 : Mouvements Stock ──────────────────────────────────────
        movements_recent = conn.execute("""
            SELECT created_at, product_name, type as movement_type, quantity, created_by as username, reason
            FROM stock_movements ORDER BY id DESC LIMIT 15
        """).fetchall()
        result["stock_movements_recent"] = [dict(r) for r in movements_recent]

        # ── PARTIE 16.6 : Activités administratives (Audit Log) ────────────────
        activities_recent = conn.execute("""
            SELECT created_at as timestamp, username, action, entity_type, entity_id, details
            FROM audit_log ORDER BY id DESC LIMIT 15
        """).fetchall()
        result["activities_recent"] = [dict(r) for r in activities_recent]

        # ── PARTIE 16.1 : Alertes Stock (avec statut) ───────────────────────────
        all_products = conn.execute("SELECT * FROM products ORDER BY name").fetchall()
        stock_alerts = []
        for p in all_products:
            threshold = p["low_stock_threshold"] or 10
            qty = p["quantity"]
            if qty <= 0:
                status_label = "Rupture"
            elif qty <= threshold * 0.5:
                status_label = "Critique"
            elif qty <= threshold:
                status_label = "Faible"
            elif qty <= threshold * 3:
                status_label = "Normal"
            else:
                status_label = "Élevé"
            if status_label in ("Rupture", "Critique", "Faible"):
                stock_alerts.append({
                    "product_code": p["product_code"], "name": p["name"], "quantity": qty,
                    "threshold": threshold, "status": status_label,
                })
        result["stock_alerts"] = stock_alerts

        # ── PARTIE 17 : KPI ──────────────────────────────────────────────────
        result["kpis"] = {
            "sales_month": sales_month,
            "charges_month": charges_month,
            "result_month": estimated_result,
            "production_month": prod_month,
            "purchases_month": purchases_month,
            "payroll_month": payroll_total,
            "stock_alerts_count": len(stock_alerts),
            "sellers_sales_month": round(sum(p["net_sales"] for p in seller_payroll), 2),
        }

    conn.close()
    return jsonify(result)


# ─────────────────────────────────────────────
# Dashboard — Analyse commerciale par Zone (Modification 2)
# Réutilise le champ "city" déjà existant sur Clients comme source de Zone (aucune
# nouvelle table/liste de zones créée) ainsi que les relations et calculs déjà en
# place (delivery_notes.total pour le CA, settlements pour les paiements — même
# logique que Récap des ventes / État des Règlements, sales_orders pour les BC
# client, return_notes pour les retours).
# ─────────────────────────────────────────────
@app.route("/api/dashboard/zones", methods=["GET"])
@module_required("dashboard")
def dashboard_zones_list():
    """Liste des zones réelles (villes clients non vides), pour peupler le sélecteur."""
    conn = get_db_connection()
    rows = conn.execute("""
        SELECT DISTINCT city FROM clients
        WHERE city IS NOT NULL AND TRIM(city) != ''
        ORDER BY city
    """).fetchall()
    conn.close()
    return jsonify({"success": True, "zones": [r["city"] for r in rows]})


@app.route("/api/dashboard/zone_analysis", methods=["GET"])
@module_required("dashboard")
def dashboard_zone_analysis():
    """Situation commerciale par zone (ou toutes zones confondues si zone non fournie).
    Toutes les valeurs proviennent des documents réels existants — aucune donnée fictive."""
    conn = get_db_connection()
    zone = (request.args.get("zone") or "").strip()

    if zone:
        clients = conn.execute("SELECT * FROM clients WHERE city = ? ORDER BY name", (zone,)).fetchall()
    else:
        clients = conn.execute("SELECT * FROM clients ORDER BY name").fetchall()
    client_ids = [c["id"] for c in clients]

    if not client_ids:
        conn.close()
        return jsonify({
            "success": True, "zone": zone or None, "nb_clients": 0, "nb_active_clients": 0,
            "nb_inactive_clients": 0, "total_ca": 0, "total_paid": 0, "total_remaining": 0,
            "nb_bl": 0, "nb_bc": 0, "nb_returns": 0, "last_activity": None, "clients": [],
        })

    placeholders = ",".join("?" for _ in client_ids)

    # Un client est considéré "actif" s'il a au moins un Bon de Livraison non annulé (donnée réelle,
    # pas de seuil de date arbitraire inventé) ; "inactif" sinon.
    bl_rows = conn.execute(f"""
        SELECT client_id, COUNT(*) as nb_bl,
               COALESCE(SUM(total), 0) as ca,
               COALESCE(SUM((SELECT COALESCE(SUM(st.amount),0) FROM settlements st WHERE st.delivery_note_id = dn.id)), 0) as paid,
               MAX(date) as last_bl_date
        FROM delivery_notes dn
        WHERE client_id IN ({placeholders}) AND status != 'Annulé'
        GROUP BY client_id
    """, client_ids).fetchall()
    bl_by_client = {r["client_id"]: r for r in bl_rows}

    bc_rows = conn.execute(f"""
        SELECT client_id, COUNT(*) as nb_bc
        FROM sales_orders
        WHERE client_id IN ({placeholders}) AND status != 'Annulé'
        GROUP BY client_id
    """, client_ids).fetchall()
    bc_by_client = {r["client_id"]: r["nb_bc"] for r in bc_rows}

    ret_rows = conn.execute(f"""
        SELECT client_id, COUNT(*) as nb_returns
        FROM return_notes
        WHERE client_id IN ({placeholders}) AND status != 'Annulé'
        GROUP BY client_id
    """, client_ids).fetchall()
    ret_by_client = {r["client_id"]: r["nb_returns"] for r in ret_rows}

    client_payload = []
    nb_active = 0
    total_ca = total_paid = 0.0
    total_bl = total_bc = total_returns = 0
    last_activity = None
    for c in clients:
        bl = bl_by_client.get(c["id"])
        nb_bl = bl["nb_bl"] if bl else 0
        ca = float(bl["ca"] or 0) if bl else 0.0
        paid = float(bl["paid"] or 0) if bl else 0.0
        remaining = round(max(ca - paid, 0), 2)
        nb_bc = bc_by_client.get(c["id"], 0)
        nb_returns = ret_by_client.get(c["id"], 0)
        last_bl_date = bl["last_bl_date"] if bl else None

        if nb_bl > 0:
            nb_active += 1
        if last_bl_date and (last_activity is None or last_bl_date > last_activity):
            last_activity = last_bl_date

        # Statut de règlement agrégé (simplifié au niveau client — distinct du statut par
        # BL individuel utilisé dans État des Règlements, qui tient compte de l'échéance).
        if ca <= 0:
            etat = "Aucune vente"
        elif remaining <= 0.01:
            etat = "Payé"
        elif paid > 0:
            etat = "Partiel"
        else:
            etat = "Impayé"

        total_ca += ca
        total_paid += paid
        total_bl += nb_bl
        total_bc += nb_bc
        total_returns += nb_returns

        client_payload.append({
            "id": c["id"], "name": c["name"], "city": c["city"],
            "nb_bl": nb_bl, "nb_bc": nb_bc, "ca": round(ca, 2),
            "paid": round(paid, 2), "remaining": remaining,
            "nb_returns": nb_returns, "etat_reglement": etat,
            "last_activity": last_bl_date,
        })

    # Les clients sans aucune vente restent en tête de tri par CA décroissant, en dernier
    client_payload.sort(key=lambda x: x["ca"], reverse=True)

    conn.close()
    return jsonify({
        "success": True,
        "zone": zone or None,
        "nb_clients": len(clients),
        "nb_active_clients": nb_active,
        "nb_inactive_clients": len(clients) - nb_active,
        "total_ca": round(total_ca, 2),
        "total_paid": round(total_paid, 2),
        "total_remaining": round(max(total_ca - total_paid, 0), 2),
        "nb_bl": total_bl,
        "nb_bc": total_bc,
        "nb_returns": total_returns,
        "last_activity": last_activity,
        "clients": client_payload,
    })


# ─────────────────────────────────────────────
# Lancement
# ─────────────────────────────────────────────
# ─────────────────────────────────────────────
# PREVA Distribution (module additif — voir preva.py). Enregistré en dernier : ne modifie aucune route VCF.
# ─────────────────────────────────────────────
import preva as _preva
_preva.register_preva(app, {
    "get_db_connection": get_db_connection,
    "module_required": module_required,
    "module_any_required": module_any_required,
    "module_full_access_required": module_full_access_required,
    "has_module_access": has_module_access,
    "notify": notify,
    "log_audit": log_audit,
    "log_movement": log_movement,
    "next_number": next_number,
    "payment_modes": VALID_PAYMENT_MODES,
})

# Phase 17 — Module Prix, TVA, commandes PREVA → VCF (voir pricing.py)
import pricing as _pricing
_pricing.register_pricing(app, {
    "get_db_connection": get_db_connection, "module_required": module_required, "module_any_required": module_any_required,
    "module_full_access_required": module_full_access_required, "notify": notify, "log_audit": log_audit,
    "log_movement": log_movement, "next_number": next_number,
})

# ─────────────────────────────────────────────
# Fiche de traçabilité (Phase 7 — voir traceability.py) : liée à une production précise, snapshot figé à la validation
# ─────────────────────────────────────────────
import traceability as _trace
_trace.register_traceability(app, {
    "get_db_connection": get_db_connection,
    "module_required": module_required,
    "module_full_access_required": module_full_access_required,
    "has_module_access": has_module_access,
    "notify": notify,
    "log_audit": log_audit,
})

# Fiche de réception MP (Phase 13 — voir reception.py) : lecture seule sur les achats et le stock, instantané figé
import reception as _reception
_reception.register_reception(app, {
    "get_db_connection": get_db_connection,
    "module_required": module_required,
    "module_full_access_required": module_full_access_required,
    "has_module_access": has_module_access,
    "idempotent": idempotent,
    "log_audit": log_audit,
})


# Rapport ETAT mensuel (voir etat_report.py) : lecture seule sur les factures ; seule table ajoutée = etat_product_map
import etat_report as _etat
_etat.register_etat(app, {
    "get_db_connection": get_db_connection,
    "module_full_access_required": module_full_access_required,
    "log_audit": log_audit,
    "settlement_status": _settlement_status,
})


# Phase 19 — Bon de sortie gratuite (voir free_issue.py) : utilise le stock et l'audit existants ; permission unique « free_issues » (Phase 21)
import free_issue as _free_issue
_free_issue.register_free_issue(app, {
    "get_db_connection": get_db_connection, "module_required": module_required,
    "module_full_access_required": module_full_access_required,
    "log_audit": log_audit, "next_number": next_number,
})

# Phase 20 — Salariés à salaire fixe (voir fixed_payroll.py) : contrôlés par la seule permission « salaries_fixed » (Phase 21) ; ouvriers à l'heure inchangés
import fixed_payroll as _fixed_payroll
_fixed_payroll.register_fixed_payroll(app, {
    "get_db_connection": get_db_connection, "has_module_access": has_module_access, "log_audit": log_audit,
})

if __name__ == "__main__":
    init_db()
    _start_backup_scheduler()
    print("=== VINAIGRERIE CONTINENTALE DE FES ===")
    print("Serveur en ligne sur http://0.0.0.0:5000")
    print("Identifiants par défaut : admin / (ADMIN_PASSWORD)")
    print("========================================")
    debug_mode = os.environ.get("FLASK_DEBUG", "0") == "1"
    if debug_mode:
        print("⚠️  Mode debug ACTIVÉ — à réserver au développement local uniquement (jamais en production).")
    app.run(host="0.0.0.0", port=5000, debug=debug_mode)
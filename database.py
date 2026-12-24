import sqlite3
import os
import shutil
import threading
import time
from datetime import datetime
from werkzeug.security import generate_password_hash

DB_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "stock_usine.db")
BACKUP_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "backups")
BACKUP_INTERVAL_SECONDS = 24 * 60 * 60  # une fois par jour
BACKUP_KEEP_COUNT = 30  # garde les 30 dernières sauvegardes (~1 mois), supprime les plus vieilles


def get_db_connection():
    conn = sqlite3.connect(DB_PATH, timeout=15)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA journal_mode = WAL")
    conn.execute("PRAGMA busy_timeout = 15000")
    return conn


def column_exists(cursor, table, column):
    cursor.execute(f"PRAGMA table_info({table})")
    return any(row[1] == column for row in cursor.fetchall())


def init_db():
    conn = get_db_connection()
    cursor = conn.cursor()

    # ─── Migration : autoriser le rôle 'administration' (SQLite ne permet pas
    # de modifier un CHECK existant, donc on reconstruit la table si besoin) ───
    row = cursor.execute("SELECT sql FROM sqlite_master WHERE type='table' AND name='users'").fetchone()
    if row and "'administration'" not in row[0]:
        cursor.execute("""
            CREATE TABLE users_new (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                username TEXT UNIQUE NOT NULL,
                password_hash TEXT NOT NULL,
                role TEXT NOT NULL CHECK(role IN ('admin', 'administration', 'worker')),
                permissions TEXT DEFAULT '[]',
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
        """)
        cursor.execute("INSERT INTO users_new (id, username, password_hash, role, created_at) SELECT id, username, password_hash, role, created_at FROM users")
        cursor.execute("DROP TABLE users")
        cursor.execute("ALTER TABLE users_new RENAME TO users")
        conn.commit()

    cursor.execute("""
        CREATE TABLE IF NOT EXISTS users (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            username TEXT UNIQUE NOT NULL,
            password_hash TEXT NOT NULL,
            role TEXT NOT NULL CHECK(role IN ('admin', 'administration', 'worker')),
            permissions TEXT DEFAULT '[]',
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
    """)

    cursor.execute("""
        CREATE TABLE IF NOT EXISTS products (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            product_code TEXT UNIQUE NOT NULL,
            name TEXT NOT NULL,
            type TEXT NOT NULL CHECK(type IN ('finished', 'raw')),
            category TEXT,
            quantity REAL DEFAULT 0,
            packaging TEXT,
            unit TEXT,
            unit_price REAL DEFAULT 0,
            low_stock_threshold REAL DEFAULT 10,
            updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            updated_by TEXT
        )
    """)

    cursor.execute("""
        CREATE TABLE IF NOT EXISTS stock_movements (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            product_id INTEGER NOT NULL,
            product_code TEXT NOT NULL,
            product_name TEXT NOT NULL,
            type TEXT NOT NULL CHECK(type IN ('in', 'out', 'adjust')),
            quantity REAL NOT NULL,
            reason TEXT,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            created_by TEXT,
            FOREIGN KEY (product_id) REFERENCES products(id)
        )
    """)

    cursor.execute("""
        CREATE TABLE IF NOT EXISTS clients (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT NOT NULL,
            address TEXT,
            city TEXT,
            phone TEXT,
            email TEXT,
            discount REAL DEFAULT 0,
            ice TEXT,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
    """)

    cursor.execute("""
        CREATE TABLE IF NOT EXISTS suppliers (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT NOT NULL,
            contact TEXT,
            phone TEXT,
            email TEXT,
            address TEXT,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
    """)

    cursor.execute("""
        CREATE TABLE IF NOT EXISTS recipes (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT NOT NULL,
            description TEXT,
            product_id INTEGER,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            FOREIGN KEY (product_id) REFERENCES products(id)
        )
    """)

    cursor.execute("""
        CREATE TABLE IF NOT EXISTS recipe_ingredients (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            recipe_id INTEGER NOT NULL,
            product_id INTEGER NOT NULL,
            quantity REAL NOT NULL,
            unit TEXT NOT NULL,
            FOREIGN KEY (recipe_id) REFERENCES recipes(id) ON DELETE CASCADE,
            FOREIGN KEY (product_id) REFERENCES products(id)
        )
    """)

    # ─── Phase 4 — Partie 1 : Recettes Multi-Produits ───
    # Une même recette (préparation de base) peut générer plusieurs produits finis commerciaux
    # (ex. Recette "Sauce Algérienne" -> Algérienne 2Kg / 500g / 250g). Table additive : une recette
    # sans ligne ici reste en mode "legacy" (un seul produit, via recipes.product_id/units_per_lot),
    # entièrement rétrocompatible. Dès qu'au moins une ligne existe ici, la recette est en mode
    # "multi-produits" et c'est cette table qui pilote la production (recipes.product_id continue
    # d'exister pour compat d'affichage : il pointe alors vers le premier produit de la liste).
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS recipe_products (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            recipe_id INTEGER NOT NULL,
            product_id INTEGER NOT NULL,
            quantity_per_lot REAL NOT NULL,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            FOREIGN KEY (recipe_id) REFERENCES recipes(id) ON DELETE CASCADE,
            FOREIGN KEY (product_id) REFERENCES products(id)
        )
    """)
    cursor.execute("CREATE INDEX IF NOT EXISTS idx_recipe_products_recipe ON recipe_products(recipe_id)")

    cursor.execute("""
        CREATE TABLE IF NOT EXISTS delivery_notes (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            number TEXT UNIQUE NOT NULL,
            client_id INTEGER NOT NULL,
            client_name TEXT NOT NULL,
            date TEXT NOT NULL,
            city TEXT,
            payment_mode TEXT,
            payment_mode_other TEXT,
            subtotal REAL DEFAULT 0,
            discount_amount REAL DEFAULT 0,
            total REAL DEFAULT 0,
            status TEXT DEFAULT 'Brouillon' CHECK(status IN ('Brouillon', 'Validé', 'Annulé')),
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            created_by TEXT,
            FOREIGN KEY (client_id) REFERENCES clients(id)
        )
    """)

    # Type de vente (ajout rétrocompatible)
    if not column_exists(cursor, "delivery_notes", "sale_type"):
        cursor.execute("ALTER TABLE delivery_notes ADD COLUMN sale_type TEXT DEFAULT 'Comptant'")

    # Date d'échéance (Crédit) — permet de déterminer réellement le statut "En retard".
    # Champ optionnel, rétrocompatible : NULL pour les BL existantes (pas de retard calculable).
    if not column_exists(cursor, "delivery_notes", "due_date"):
        cursor.execute("ALTER TABLE delivery_notes ADD COLUMN due_date TEXT")

    # Mode de livraison : "livree" = livrée par nos soins (camion), "enlevement" = le client
    # vient chercher la marchandise. Détermine si le lien "Charges logistique" est actif.
    if not column_exists(cursor, "delivery_notes", "mode_livraison"):
        cursor.execute("ALTER TABLE delivery_notes ADD COLUMN mode_livraison TEXT DEFAULT 'enlevement'")

    # Déclaration fiscale du BL : "Déclaré" / "Non déclaré". Un BL "Non déclaré" ne peut
    # pas être facturé (voir create_invoice_from_delivery / create_invoice dans app.py).
    if not column_exists(cursor, "delivery_notes", "declaration"):
        cursor.execute("ALTER TABLE delivery_notes ADD COLUMN declaration TEXT DEFAULT 'Non déclaré'")

    # Option d'impression : afficher (1) ou masquer (0) les prix sur le BL imprimé.
    # Purement présentationnel : les prix restent en base (delivery_items) ; additif/idempotent.
    if not column_exists(cursor, "delivery_notes", "show_prices"):
        cursor.execute("ALTER TABLE delivery_notes ADD COLUMN show_prices INTEGER DEFAULT 1")

    # Règlements clients : plusieurs règlements possibles pour une même BL
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS settlements (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            delivery_note_id INTEGER NOT NULL,
            client_id INTEGER NOT NULL,
            date TEXT NOT NULL,
            payment_mode TEXT NOT NULL,
            amount REAL NOT NULL CHECK(amount > 0),
            check_number TEXT,
            bank TEXT,
            reference TEXT,
            notes TEXT,
            created_by TEXT,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            FOREIGN KEY (delivery_note_id) REFERENCES delivery_notes(id) ON DELETE CASCADE,
            FOREIGN KEY (client_id) REFERENCES clients(id) ON DELETE CASCADE
        )
    """)
    cursor.execute("CREATE INDEX IF NOT EXISTS idx_settlements_delivery ON settlements(delivery_note_id)")
    cursor.execute("CREATE INDEX IF NOT EXISTS idx_settlements_client_date ON settlements(client_id, date)")

    # Compatibilité avec les BL validés de l'ancienne version : le champ
    # "Mode de paiement" signifiait alors que la vente était réglée.
    # On crée donc une seule écriture historique pleine, sans toucher aux BL.
    cursor.execute("""
        INSERT INTO settlements (delivery_note_id, client_id, date, payment_mode, amount, notes, created_by)
        SELECT dn.id, dn.client_id, dn.date,
               CASE WHEN dn.payment_mode IS NULL OR dn.payment_mode = '' THEN 'Espèces' ELSE dn.payment_mode END,
               dn.total, 'Règlement historique migré depuis le Bon de Livraison', dn.created_by
        FROM delivery_notes dn
        WHERE dn.status = 'Validé'
          AND dn.total > 0
          AND NOT EXISTS (SELECT 1 FROM settlements s WHERE s.delivery_note_id = dn.id)
    """)

    cursor.execute("""
        CREATE TABLE IF NOT EXISTS delivery_items (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            delivery_note_id INTEGER NOT NULL,
            product_id INTEGER NOT NULL,
            product_code TEXT NOT NULL,
            product_name TEXT NOT NULL,
            packaging TEXT,
            quantity REAL NOT NULL,
            unit_price REAL NOT NULL,
            subtotal REAL NOT NULL,
            FOREIGN KEY (delivery_note_id) REFERENCES delivery_notes(id) ON DELETE CASCADE,
            FOREIGN KEY (product_id) REFERENCES products(id)
        )
    """)

    cursor.execute("""
        CREATE TABLE IF NOT EXISTS invoices (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            number TEXT UNIQUE NOT NULL,
            client_id INTEGER NOT NULL,
            client_name TEXT NOT NULL,
            date TEXT NOT NULL,
            payment_mode TEXT,
            payment_mode_other TEXT,
            subtotal_brut REAL DEFAULT 0,
            discount_amount REAL DEFAULT 0,
            ht REAL DEFAULT 0,
            tva REAL DEFAULT 0,
            ttc REAL DEFAULT 0,
            status TEXT DEFAULT 'Brouillon' CHECK(status IN ('Brouillon', 'Validé', 'Annulé')),
            delivery_note_id INTEGER,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            created_by TEXT,
            FOREIGN KEY (client_id) REFERENCES clients(id),
            FOREIGN KEY (delivery_note_id) REFERENCES delivery_notes(id)
        )
    """)

    cursor.execute("""
        CREATE TABLE IF NOT EXISTS invoice_items (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            invoice_id INTEGER NOT NULL,
            product_id INTEGER NOT NULL,
            product_code TEXT NOT NULL,
            product_name TEXT NOT NULL,
            packaging TEXT,
            category TEXT,
            quantity REAL NOT NULL,
            unit_price REAL NOT NULL,
            subtotal REAL NOT NULL,
            FOREIGN KEY (invoice_id) REFERENCES invoices(id) ON DELETE CASCADE,
            FOREIGN KEY (product_id) REFERENCES products(id)
        )
    """)

    cursor.execute("""
        CREATE TABLE IF NOT EXISTS return_notes (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            number TEXT UNIQUE NOT NULL,
            client_id INTEGER NOT NULL,
            client_name TEXT NOT NULL,
            date TEXT NOT NULL,
            status TEXT DEFAULT 'Brouillon' CHECK(status IN ('Brouillon', 'Validé', 'Annulé')),
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            created_by TEXT,
            FOREIGN KEY (client_id) REFERENCES clients(id)
        )
    """)

    cursor.execute("""
        CREATE TABLE IF NOT EXISTS return_items (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            return_note_id INTEGER NOT NULL,
            product_id INTEGER NOT NULL,
            product_code TEXT NOT NULL,
            product_name TEXT NOT NULL,
            packaging TEXT,
            quantity REAL NOT NULL,
            condition TEXT NOT NULL CHECK(condition IN ('Normal', 'Défaut de fabrication', 'Rouillé', 'Cassé', 'Périmé', 'Autre')),
            observation TEXT,
            FOREIGN KEY (return_note_id) REFERENCES return_notes(id) ON DELETE CASCADE,
            FOREIGN KEY (product_id) REFERENCES products(id)
        )
    """)

    cursor.execute("""
        CREATE TABLE IF NOT EXISTS production_orders (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            number TEXT UNIQUE NOT NULL,
            date TEXT NOT NULL,
            responsible TEXT,
            product_id INTEGER NOT NULL,
            product_code TEXT NOT NULL,
            product_name TEXT NOT NULL,
            quantity REAL NOT NULL,
            recipe_id INTEGER,
            status TEXT DEFAULT 'Brouillon' CHECK(status IN ('Brouillon', 'En cours', 'Terminé', 'Annulé')),
            notes TEXT,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            created_by TEXT,
            FOREIGN KEY (product_id) REFERENCES products(id),
            FOREIGN KEY (recipe_id) REFERENCES recipes(id)
        )
    """)

    cursor.execute("""
        CREATE TABLE IF NOT EXISTS purchase_orders (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            number TEXT UNIQUE NOT NULL,
            supplier_id INTEGER NOT NULL,
            supplier_name TEXT NOT NULL,
            date TEXT NOT NULL,
            total REAL DEFAULT 0,
            status TEXT DEFAULT 'Brouillon' CHECK(status IN ('Brouillon', 'Validé', 'Annulé')),
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            created_by TEXT,
            FOREIGN KEY (supplier_id) REFERENCES suppliers(id)
        )
    """)

    cursor.execute("""
        CREATE TABLE IF NOT EXISTS purchase_items (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            purchase_order_id INTEGER NOT NULL,
            product_id INTEGER NOT NULL,
            product_code TEXT NOT NULL,
            product_name TEXT NOT NULL,
            packaging TEXT,
            quantity REAL NOT NULL,
            unit_price REAL NOT NULL,
            subtotal REAL NOT NULL,
            FOREIGN KEY (purchase_order_id) REFERENCES purchase_orders(id) ON DELETE CASCADE,
            FOREIGN KEY (product_id) REFERENCES products(id)
        )
    """)

    cursor.execute("""
        CREATE TABLE IF NOT EXISTS employees (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT NOT NULL,
            position TEXT,
            hourly_rate REAL DEFAULT 0,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
    """)

    cursor.execute("""
        CREATE TABLE IF NOT EXISTS work_hours (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            employee_id INTEGER NOT NULL,
            work_date TEXT NOT NULL,
            hours REAL NOT NULL,
            notes TEXT,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            FOREIGN KEY (employee_id) REFERENCES employees(id)
        )
    """)

    conn.commit()

    # ─── Migrations additives (ne suppriment jamais de données) ───
    if not column_exists(cursor, "users", "permissions"):
        cursor.execute("ALTER TABLE users ADD COLUMN permissions TEXT DEFAULT '[]'")

    cursor.execute("""
        CREATE TABLE IF NOT EXISTS stock_adjustment_requests (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            product_id INTEGER NOT NULL,
            product_code TEXT NOT NULL,
            product_name TEXT NOT NULL,
            delta REAL NOT NULL,
            reason TEXT,
            status TEXT DEFAULT 'pending' CHECK(status IN ('pending', 'approved', 'rejected')),
            requested_by TEXT,
            requested_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            reviewed_by TEXT,
            reviewed_at TIMESTAMP,
            FOREIGN KEY (product_id) REFERENCES products(id)
        )
    """)

    cursor.execute("""
        CREATE TABLE IF NOT EXISTS recipe_notes (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            recipe_id INTEGER NOT NULL,
            note TEXT NOT NULL,
            created_by TEXT,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            FOREIGN KEY (recipe_id) REFERENCES recipes(id) ON DELETE CASCADE
        )
    """)

    if not column_exists(cursor, "products", "reserved_quantity"):
        cursor.execute("ALTER TABLE products ADD COLUMN reserved_quantity REAL DEFAULT 0")
    if not column_exists(cursor, "products", "reference"):
        cursor.execute("ALTER TABLE products ADD COLUMN reference TEXT")
    if not column_exists(cursor, "products", "barcode"):
        cursor.execute("ALTER TABLE products ADD COLUMN barcode TEXT")
    if not column_exists(cursor, "products", "supplier_id"):
        cursor.execute("ALTER TABLE products ADD COLUMN supplier_id INTEGER")
    if not column_exists(cursor, "products", "purchase_price"):
        cursor.execute("ALTER TABLE products ADD COLUMN purchase_price REAL DEFAULT 0")
    if not column_exists(cursor, "products", "last_purchase_date"):
        cursor.execute("ALTER TABLE products ADD COLUMN last_purchase_date TEXT")

    if not column_exists(cursor, "stock_movements", "quantity_before"):
        cursor.execute("ALTER TABLE stock_movements ADD COLUMN quantity_before REAL")
    if not column_exists(cursor, "stock_movements", "quantity_after"):
        cursor.execute("ALTER TABLE stock_movements ADD COLUMN quantity_after REAL")

    # Nettoyage doux : les matières premières classées "Physique" repassent en "Emballage"
    # (aucune donnée supprimée, juste reclassée pour respecter les nouvelles catégories)
    cursor.execute("""
        UPDATE products SET category = 'Emballage'
        WHERE type = 'raw' AND (category = 'Physique' OR category = 'physical')
    """)

    conn.commit()

    # ─── Migrations additives : alias client + modes de paiement autorisés ───
    if not column_exists(cursor, "clients", "alias"):
        cursor.execute("ALTER TABLE clients ADD COLUMN alias TEXT")
    if not column_exists(cursor, "clients", "allowed_payment_modes"):
        # NULL / '[]' = aucune restriction (tous les modes sont autorisés, comportement actuel conservé)
        cursor.execute("ALTER TABLE clients ADD COLUMN allowed_payment_modes TEXT DEFAULT '[]'")

    # ─── Migrations additives : conditionnement des produits finis ───
    if not column_exists(cursor, "products", "units_per_package"):
        cursor.execute("ALTER TABLE products ADD COLUMN units_per_package REAL")
    if not column_exists(cursor, "products", "unit_capacity"):
        cursor.execute("ALTER TABLE products ADD COLUMN unit_capacity REAL")
    if not column_exists(cursor, "products", "unit_capacity_unit"):
        cursor.execute("ALTER TABLE products ADD COLUMN unit_capacity_unit TEXT")
    if not column_exists(cursor, "products", "package_type"):
        cursor.execute("ALTER TABLE products ADD COLUMN package_type TEXT")

    # ─── Production par lots ───
    if not column_exists(cursor, "recipes", "units_per_lot"):
        cursor.execute("ALTER TABLE recipes ADD COLUMN units_per_lot REAL DEFAULT 1")
    if not column_exists(cursor, "production_orders", "lot_count"):
        cursor.execute("ALTER TABLE production_orders ADD COLUMN lot_count REAL DEFAULT 1")
    if not column_exists(cursor, "production_orders", "units_per_lot"):
        cursor.execute("ALTER TABLE production_orders ADD COLUMN units_per_lot REAL DEFAULT 1")
    if not column_exists(cursor, "production_orders", "lot_number"):
        cursor.execute("ALTER TABLE production_orders ADD COLUMN lot_number TEXT")

    cursor.execute("""
        CREATE TABLE IF NOT EXISTS production_lot_consumptions (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            production_order_id INTEGER NOT NULL,
            lot_number TEXT NOT NULL,
            product_id INTEGER NOT NULL,
            product_code TEXT NOT NULL,
            product_name TEXT NOT NULL,
            category TEXT,
            quantity REAL NOT NULL,
            unit TEXT,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            created_by TEXT,
            FOREIGN KEY (production_order_id) REFERENCES production_orders(id) ON DELETE CASCADE,
            FOREIGN KEY (product_id) REFERENCES products(id)
        )
    """)
    cursor.execute("CREATE INDEX IF NOT EXISTS idx_production_lot_consumptions_order ON production_lot_consumptions(production_order_id)")
    cursor.execute("CREATE INDEX IF NOT EXISTS idx_production_lot_consumptions_lot ON production_lot_consumptions(lot_number)")

    # ─── Phase 4 — Partie 1 : produits multiples issus d'un même Bon de Charge ───
    # Un ordre de production "legacy" (recette à un seul produit, ou sans recette) continue de
    # décrire son unique produit via production_orders.product_id/product_name/quantity, comme
    # avant. Un ordre basé sur une recette multi-produits ajoute ici une ligne par produit fini
    # réellement injecté en stock (production_orders garde le premier produit en colonnes
    # "product_id/quantity" pour compat avec les écrans/rapports existants qui les lisent
    # directement). Aucun impact sur les ordres déjà en base : cette table reste vide pour eux.
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS production_order_outputs (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            production_order_id INTEGER NOT NULL,
            product_id INTEGER NOT NULL,
            product_code TEXT NOT NULL,
            product_name TEXT NOT NULL,
            quantity REAL NOT NULL,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            FOREIGN KEY (production_order_id) REFERENCES production_orders(id) ON DELETE CASCADE,
            FOREIGN KEY (product_id) REFERENCES products(id)
        )
    """)
    cursor.execute("CREATE INDEX IF NOT EXISTS idx_production_order_outputs_order ON production_order_outputs(production_order_id)")
    # Phase 12 — Production flexible : rattache chaque produit fini fabriqué à la ligne (recette + fournées) du
    # Bon de Charge qui l'a produit, pour pouvoir recharger fidèlement la sélection. Colonne additive,
    # NULL pour tous les ordres existants (aucune donnée modifiée) ; migration réexécutable sans effet.
    if not column_exists(cursor, "production_order_outputs", "line_no"):
        cursor.execute("ALTER TABLE production_order_outputs ADD COLUMN line_no INTEGER")

    # ─── Bon de Charge multi-produits : une ligne par produit sélectionné dans le MÊME document ───
    # Table additive : les Bons de Charge existants (un seul produit) n'ont aucune ligne ici ; ils
    # sont relus à partir de production_orders (product_id/quantity/recipe_id/lot_count/units_per_lot)
    # comme avant. production_orders conserve la 1re ligne dans ces colonnes (compat rapports /
    # traçabilité / tableau de bord). Date, responsable et notes restent portés par l'en-tête.
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS production_order_lines (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            production_order_id INTEGER NOT NULL,
            line_no INTEGER NOT NULL DEFAULT 1,
            product_id INTEGER NOT NULL,
            product_code TEXT NOT NULL,
            product_name TEXT NOT NULL,
            recipe_id INTEGER,
            lot_count REAL DEFAULT 1,
            units_per_lot REAL DEFAULT 1,
            quantity REAL NOT NULL,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            FOREIGN KEY (production_order_id) REFERENCES production_orders(id) ON DELETE CASCADE,
            FOREIGN KEY (product_id) REFERENCES products(id)
        )
    """)
    cursor.execute("CREATE INDEX IF NOT EXISTS idx_production_order_lines_order ON production_order_lines(production_order_id)")

    # ─── Snapshot / version de la recette au moment de la production ───
    # (additif : aucune table supprimée, aucune donnée perdue)
    if not column_exists(cursor, "recipes", "version"):
        cursor.execute("ALTER TABLE recipes ADD COLUMN version INTEGER DEFAULT 1")
    if not column_exists(cursor, "production_orders", "recipe_name_snapshot"):
        cursor.execute("ALTER TABLE production_orders ADD COLUMN recipe_name_snapshot TEXT")
    if not column_exists(cursor, "production_orders", "recipe_version_snapshot"):
        cursor.execute("ALTER TABLE production_orders ADD COLUMN recipe_version_snapshot INTEGER")
    if not column_exists(cursor, "production_lot_consumptions", "type"):
        cursor.execute("ALTER TABLE production_lot_consumptions ADD COLUMN type TEXT")
    if not column_exists(cursor, "production_lot_consumptions", "unit_rate"):
        cursor.execute("ALTER TABLE production_lot_consumptions ADD COLUMN unit_rate REAL")
    if not column_exists(cursor, "production_lot_consumptions", "rate_basis"):
        cursor.execute("ALTER TABLE production_lot_consumptions ADD COLUMN rate_basis TEXT")

    # ─── Sécurité : forcer le changement du mot de passe par défaut ───
    if not column_exists(cursor, "users", "must_change_password"):
        cursor.execute("ALTER TABLE users ADD COLUMN must_change_password INTEGER DEFAULT 0")

    # ─── Poste (informatif) : sélection parmi les postes existants dans Employés,
    # affichée dans Nouvel Utilisateur. N'a aucun effet sur la Masse Salariale. ───
    if not column_exists(cursor, "users", "poste"):
        cursor.execute("ALTER TABLE users ADD COLUMN poste TEXT")

    # ─── PHASE 3C / §21 : authentification à deux facteurs (TOTP), réservée aux comptes
    # Admin. totp_secret n'est jamais NULL->exposé côté client une fois activé ; les codes
    # de récupération sont stockés hachés (jamais en clair après génération). ───
    if not column_exists(cursor, "users", "totp_secret"):
        cursor.execute("ALTER TABLE users ADD COLUMN totp_secret TEXT")
    if not column_exists(cursor, "users", "totp_enabled"):
        cursor.execute("ALTER TABLE users ADD COLUMN totp_enabled INTEGER DEFAULT 0")
    if not column_exists(cursor, "users", "totp_recovery_codes"):
        cursor.execute("ALTER TABLE users ADD COLUMN totp_recovery_codes TEXT")

    # ─── Annulation tracée d'une production (jamais de suppression physique) ───
    if not column_exists(cursor, "production_orders", "cancelled_at"):
        cursor.execute("ALTER TABLE production_orders ADD COLUMN cancelled_at TIMESTAMP")
    if not column_exists(cursor, "production_orders", "cancelled_by"):
        cursor.execute("ALTER TABLE production_orders ADD COLUMN cancelled_by TEXT")
    if not column_exists(cursor, "production_orders", "cancellation_reason"):
        cursor.execute("ALTER TABLE production_orders ADD COLUMN cancellation_reason TEXT")

    # ─── Annulation tracée d'un Bon de Livraison validé (jamais de suppression physique) ───
    if not column_exists(cursor, "delivery_notes", "cancelled_at"):
        cursor.execute("ALTER TABLE delivery_notes ADD COLUMN cancelled_at TIMESTAMP")
    if not column_exists(cursor, "delivery_notes", "cancelled_by"):
        cursor.execute("ALTER TABLE delivery_notes ADD COLUMN cancelled_by TEXT")
    if not column_exists(cursor, "delivery_notes", "cancellation_reason"):
        cursor.execute("ALTER TABLE delivery_notes ADD COLUMN cancellation_reason TEXT")

    # ─── Annulation tracée d'une Facture validée (jamais de suppression physique) ───
    if not column_exists(cursor, "invoices", "cancelled_at"):
        cursor.execute("ALTER TABLE invoices ADD COLUMN cancelled_at TIMESTAMP")
    if not column_exists(cursor, "invoices", "cancelled_by"):
        cursor.execute("ALTER TABLE invoices ADD COLUMN cancelled_by TEXT")
    if not column_exists(cursor, "invoices", "cancellation_reason"):
        cursor.execute("ALTER TABLE invoices ADD COLUMN cancellation_reason TEXT")

    # ─── Audit trail générique (qui a fait quoi, quand) ───
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS audit_log (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            username TEXT,
            action TEXT NOT NULL,
            entity_type TEXT NOT NULL,
            entity_id INTEGER,
            details TEXT,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
    """)
    cursor.execute("CREATE INDEX IF NOT EXISTS idx_audit_log_entity ON audit_log(entity_type, entity_id)")
    cursor.execute("CREATE INDEX IF NOT EXISTS idx_audit_log_created ON audit_log(created_at)")

    # ─── Migration non destructive : ancienne/nouvelle valeur + résultat pour l'audit ───
    if not column_exists(cursor, "audit_log", "old_value"):
        cursor.execute("ALTER TABLE audit_log ADD COLUMN old_value TEXT")
    if not column_exists(cursor, "audit_log", "new_value"):
        cursor.execute("ALTER TABLE audit_log ADD COLUMN new_value TEXT")
    if not column_exists(cursor, "audit_log", "result"):
        cursor.execute("ALTER TABLE audit_log ADD COLUMN result TEXT DEFAULT 'success'")

    # ─── PHASE 1 / §4 : idempotence des opérations critiques (défense en profondeur,
    # en plus du anti-doublon déjà géré côté client) ───
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS idempotency_keys (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            idem_key TEXT NOT NULL,
            endpoint TEXT NOT NULL,
            username TEXT,
            status_code INTEGER NOT NULL,
            response_body TEXT NOT NULL,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            UNIQUE(idem_key, endpoint)
        )
    """)
    cursor.execute("CREATE INDEX IF NOT EXISTS idx_idempotency_created ON idempotency_keys(created_at)")

    # ─── PHASE 3C / §20 : sessions actives (traçabilité + révocation admin) ───
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS active_sessions (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            session_token TEXT UNIQUE NOT NULL,
            user_id INTEGER NOT NULL,
            username TEXT NOT NULL,
            ip_address TEXT,
            user_agent TEXT,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            last_activity TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            revoked INTEGER DEFAULT 0,
            revoked_at TIMESTAMP,
            FOREIGN KEY (user_id) REFERENCES users(id)
        )
    """)
    cursor.execute("CREATE INDEX IF NOT EXISTS idx_active_sessions_token ON active_sessions(session_token)")
    cursor.execute("CREATE INDEX IF NOT EXISTS idx_active_sessions_user ON active_sessions(user_id, revoked)")

    # ─── PHASE 3B / §14 : clôtures mensuelles ───
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS monthly_closings (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            period TEXT UNIQUE NOT NULL,
            period_start TEXT NOT NULL,
            period_end TEXT NOT NULL,
            revenue REAL DEFAULT 0,
            settlements_total REAL DEFAULT 0,
            purchases_total REAL DEFAULT 0,
            expenses_total REAL DEFAULT 0,
            payroll_total REAL DEFAULT 0,
            commissions_total REAL DEFAULT 0,
            result REAL DEFAULT 0,
            closed_by TEXT,
            closed_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
    """)

    # ─── PHASE 3C / §17 : historique des restaurations (audit renforcé) ───
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS restore_log (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            performed_by TEXT NOT NULL,
            backup_filename TEXT NOT NULL,
            safety_backup_filename TEXT,
            performed_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            result TEXT DEFAULT 'success'
        )
    """)

    cursor.execute("""
        CREATE TABLE IF NOT EXISTS product_packaging_items (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            product_id INTEGER NOT NULL,
            packaging_product_id INTEGER NOT NULL,
            quantity_per_unit REAL NOT NULL,
            FOREIGN KEY (product_id) REFERENCES products(id) ON DELETE CASCADE,
            FOREIGN KEY (packaging_product_id) REFERENCES products(id)
        )
    """)

    conn.commit()

    cursor.execute("""
        CREATE TABLE IF NOT EXISTS sales_orders (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            number TEXT UNIQUE NOT NULL,
            client_id INTEGER NOT NULL,
            client_name TEXT NOT NULL,
            date TEXT NOT NULL,
            total REAL DEFAULT 0,
            status TEXT DEFAULT 'Brouillon' CHECK(status IN ('Brouillon', 'Validé', 'Annulé')),
            notes TEXT,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            created_by TEXT,
            FOREIGN KEY (client_id) REFERENCES clients(id)
        )
    """)

    cursor.execute("""
        CREATE TABLE IF NOT EXISTS sales_order_items (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            sales_order_id INTEGER NOT NULL,
            product_id INTEGER NOT NULL,
            product_code TEXT NOT NULL,
            product_name TEXT NOT NULL,
            packaging TEXT,
            quantity REAL NOT NULL,
            unit_price REAL NOT NULL,
            subtotal REAL NOT NULL,
            FOREIGN KEY (sales_order_id) REFERENCES sales_orders(id) ON DELETE CASCADE,
            FOREIGN KEY (product_id) REFERENCES products(id)
        )
    """)

    conn.commit()

    # ─────────────────────────────────────────────
    # Charges & Dépenses (PARTIE 3)
    # ─────────────────────────────────────────────
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS expense_categories (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT UNIQUE NOT NULL,
            is_auto INTEGER DEFAULT 0,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
    """)
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS expenses (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            category TEXT NOT NULL,
            amount REAL NOT NULL,
            month TEXT NOT NULL,
            date TEXT NOT NULL,
            description TEXT,
            payment_mode TEXT,
            created_by TEXT,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            source TEXT DEFAULT 'Manuel'
        )
    """)
    cursor.execute("CREATE INDEX IF NOT EXISTS idx_expenses_month ON expenses(month)")
    # ─── PHASE 3C / §28 : pièces justificatives liées aux charges (migration non destructive) ───
    if not column_exists(cursor, "expenses", "attachment_filename"):
        cursor.execute("ALTER TABLE expenses ADD COLUMN attachment_filename TEXT")
    if not column_exists(cursor, "expenses", "attachment_original_name"):
        cursor.execute("ALTER TABLE expenses ADD COLUMN attachment_original_name TEXT")
    # Catégories initiales (PARTIE 3). is_auto=1 : catégorie calculée automatiquement depuis un
    # autre module (Masse Salariale / Achats) — ne peut donc jamais être saisie manuellement ici,
    # afin d'éviter les doubles comptabilisations (voir IMPORTANT — ÉVITER LES DOUBLES COMPTABILISATIONS).
    default_categories = [
        ("Eau", 0), ("Électricité", 0), ("Impôts & Taxes", 0), ("Transport", 0),
        ("Logistique", 0),
        ("Loyer", 0), ("Maintenance", 0), ("Téléphone / Internet", 0), ("Autres dépenses", 0),
        ("Salaires", 1), ("Matières premières", 1),
    ]
    for name, is_auto in default_categories:
        cursor.execute("INSERT OR IGNORE INTO expense_categories (name, is_auto) VALUES (?, ?)", (name, is_auto))

    # ─────────────────────────────────────────────
    # Masse Salariale : primes mensuelles Employés (PARTIE 7)
    # ─────────────────────────────────────────────
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS employee_premiums (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            employee_id INTEGER NOT NULL,
            month TEXT NOT NULL,
            amount REAL NOT NULL DEFAULT 0,
            description TEXT,
            created_by TEXT,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            FOREIGN KEY (employee_id) REFERENCES employees(id) ON DELETE CASCADE
        )
    """)
    cursor.execute("CREATE INDEX IF NOT EXISTS idx_employee_premiums_month ON employee_premiums(employee_id, month)")

    # ─────────────────────────────────────────────
    # Vendeurs (PARTIE 8-15) + primes + commissions
    # ─────────────────────────────────────────────
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS sellers (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT NOT NULL,
            zone TEXT,
            phone TEXT,
            hourly_rate REAL DEFAULT 0,
            fixed_salary REAL DEFAULT 0,
            commission_rate REAL DEFAULT 0,
            active INTEGER DEFAULT 1,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
    """)
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS seller_work_hours (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            seller_id INTEGER NOT NULL,
            work_date TEXT NOT NULL,
            hours REAL NOT NULL,
            notes TEXT,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            FOREIGN KEY (seller_id) REFERENCES sellers(id) ON DELETE CASCADE
        )
    """)
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS seller_premiums (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            seller_id INTEGER NOT NULL,
            month TEXT NOT NULL,
            amount REAL NOT NULL DEFAULT 0,
            description TEXT,
            created_by TEXT,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            FOREIGN KEY (seller_id) REFERENCES sellers(id) ON DELETE CASCADE
        )
    """)
    cursor.execute("CREATE INDEX IF NOT EXISTS idx_seller_work_hours_month ON seller_work_hours(seller_id, work_date)")
    cursor.execute("CREATE INDEX IF NOT EXISTS idx_seller_premiums_month ON seller_premiums(seller_id, month)")

    # ─────────────────────────────────────────────
    # Relation Client → Vendeur assigné (PARTIE 11) et Bon de Livraison → Vendeur (PARTIE 12)
    # ─────────────────────────────────────────────
    if not column_exists(cursor, "clients", "seller_id"):
        cursor.execute("ALTER TABLE clients ADD COLUMN seller_id INTEGER REFERENCES sellers(id)")
    if not column_exists(cursor, "delivery_notes", "seller_id"):
        cursor.execute("ALTER TABLE delivery_notes ADD COLUMN seller_id INTEGER REFERENCES sellers(id)")

    # ─── Migration : le code produit doit être unique PAR TYPE (un code produit fini
    # et un code matière première peuvent désormais coïncider) au lieu d'une unicité
    # globale sur toute la table. SQLite ne permet pas de modifier une contrainte
    # UNIQUE existante, donc on reconstruit la table (comme pour 'users' ci-dessus). ───
    conn.commit()
    row = cursor.execute("SELECT sql FROM sqlite_master WHERE type='table' AND name='products'").fetchone()
    if row and "UNIQUE(type, product_code)" not in row[0]:
        # PRAGMA foreign_keys ne peut être changée que hors transaction (d'où le commit ci-dessus)
        cursor.execute("PRAGMA foreign_keys = OFF")
        cursor.execute("""
            CREATE TABLE products_new (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                product_code TEXT NOT NULL,
                name TEXT NOT NULL,
                type TEXT NOT NULL CHECK(type IN ('finished', 'raw')),
                category TEXT,
                quantity REAL DEFAULT 0,
                packaging TEXT,
                unit TEXT,
                unit_price REAL DEFAULT 0,
                low_stock_threshold REAL DEFAULT 10,
                updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                updated_by TEXT,
                reserved_quantity REAL DEFAULT 0,
                reference TEXT,
                barcode TEXT,
                supplier_id INTEGER,
                purchase_price REAL DEFAULT 0,
                last_purchase_date TEXT,
                units_per_package REAL,
                unit_capacity REAL,
                unit_capacity_unit TEXT,
                package_type TEXT,
                UNIQUE(type, product_code)
            )
        """)
        cursor.execute("""
            INSERT INTO products_new (
                id, product_code, name, type, category, quantity, packaging, unit, unit_price,
                low_stock_threshold, updated_at, updated_by, reserved_quantity, reference, barcode,
                supplier_id, purchase_price, last_purchase_date, units_per_package, unit_capacity,
                unit_capacity_unit, package_type
            )
            SELECT
                id, product_code, name, type, category, quantity, packaging, unit, unit_price,
                low_stock_threshold, updated_at, updated_by, reserved_quantity, reference, barcode,
                supplier_id, purchase_price, last_purchase_date, units_per_package, unit_capacity,
                unit_capacity_unit, package_type
            FROM products
        """)
        cursor.execute("DROP TABLE products")
        cursor.execute("ALTER TABLE products_new RENAME TO products")
        conn.commit()
        cursor.execute("PRAGMA foreign_keys = ON")

    conn.commit()

    # ─── Nettoyage doux : l'ancienne unité générique "unité" (identique au libellé du
    # champ "Unité", donc peu lisible) devient "pièce", plus parlante et cohérente avec
    # les nouvelles options du formulaire (pièce / carton de 100 / bouteille).
    cursor.execute("""
        UPDATE products SET unit = 'pièce'
        WHERE type = 'raw' AND unit = 'unité'
    """)
    conn.commit()

    cursor.execute("SELECT id FROM users WHERE username = 'admin'")
    if not cursor.fetchone():
        cursor.execute(
            "INSERT INTO users (username, password_hash, role, must_change_password) VALUES (?, ?, ?, ?)",
            ('admin', generate_password_hash(__import__('os').environ.get('ADMIN_PASSWORD') or __import__('secrets').token_urlsafe(9)), 'admin', 1)
        )
        conn.commit()
        print("Utilisateur admin créé: admin / (ADMIN_PASSWORD) (changement du mot de passe exigé à la première connexion)")

    # ─── PREVA Distribution : tables additives (CREATE TABLE IF NOT EXISTS), aucune table VCF touchée.
    # Sauvegarde de sécurité automatique avant la toute première création, si la base contient déjà des données.
    try:
        import preva
        first_time = not cursor.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='preva_vendeurs'").fetchone()
        has_data = cursor.execute("SELECT (SELECT COUNT(*) FROM products) + (SELECT COUNT(*) FROM clients)").fetchone()[0] > 0
        if first_time and has_data:
            conn.commit()
            try:
                backup_database()
            except Exception as be:
                print(f"⚠️  Sauvegarde pré-migration PREVA non effectuée : {be}")
        preva.ensure_schema(conn)
    except Exception as e:  # ne jamais empêcher le démarrage de VCF
        print(f"⚠️  Initialisation PREVA : {e}")

    # ─── Phase 7 : Fiche de traçabilité (additif, idempotent ; aucune donnée existante modifiée) ───
    try:
        c7 = conn.cursor()
        c7.execute("""CREATE TABLE IF NOT EXISTS trace_families (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            code TEXT UNIQUE NOT NULL,            -- titre de la fiche, ex. KETCHUP
            designation TEXT NOT NULL,            -- « Désignation du produit » de la fiche, ex. Sauce Ketchup
            created_at TEXT DEFAULT CURRENT_TIMESTAMP, created_by TEXT)""")
        if not column_exists(c7, "products", "trace_family_id"):
            c7.execute("ALTER TABLE products ADD COLUMN trace_family_id INTEGER REFERENCES trace_families(id)")
        # Lots de matières premières réellement consommés PAR PRODUCTION (le stock ne gère pas de lots fournisseur)
        c7.execute("""CREATE TABLE IF NOT EXISTS production_mp_lots (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            production_order_id INTEGER NOT NULL REFERENCES production_orders(id) ON DELETE CASCADE,
            product_id INTEGER NOT NULL REFERENCES products(id),
            lot_number TEXT, quantity REAL,
            no_lot INTEGER DEFAULT 0, note TEXT,
            created_at TEXT DEFAULT CURRENT_TIMESTAMP, created_by TEXT)""")
        c7.execute("CREATE INDEX IF NOT EXISTS idx_production_mp_lots_order ON production_mp_lots(production_order_id)")
        c7.execute("""CREATE TABLE IF NOT EXISTS traceability_sheets (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            production_order_id INTEGER UNIQUE NOT NULL REFERENCES production_orders(id) ON DELETE CASCADE,
            brand TEXT, expiry TEXT, steps_json TEXT,
            status TEXT NOT NULL DEFAULT 'Brouillon' CHECK(status IN ('Brouillon','Validée')),
            snapshot_json TEXT, validated_at TEXT, validated_by TEXT,
            created_at TEXT DEFAULT CURRENT_TIMESTAMP, created_by TEXT,
            updated_at TEXT, updated_by TEXT)""")
        # Une fiche validée est figée au niveau base de données (historique non falsifiable)
        c7.execute("""CREATE TRIGGER IF NOT EXISTS trg_trace_sheet_locked_upd BEFORE UPDATE ON traceability_sheets
            WHEN OLD.status = 'Validée'
            BEGIN SELECT RAISE(ABORT, 'Fiche de traçabilité validée : modification interdite'); END""")
        c7.execute("""CREATE TRIGGER IF NOT EXISTS trg_trace_sheet_locked_del BEFORE DELETE ON traceability_sheets
            WHEN OLD.status = 'Validée'
            BEGIN SELECT RAISE(ABORT, 'Fiche de traçabilité validée : suppression interdite'); END""")
        c7.execute("""CREATE TRIGGER IF NOT EXISTS trg_mp_lots_locked_ins BEFORE INSERT ON production_mp_lots
            WHEN EXISTS (SELECT 1 FROM traceability_sheets WHERE production_order_id = NEW.production_order_id AND status = 'Validée')
            BEGIN SELECT RAISE(ABORT, 'Fiche de traçabilité validée : lots figés'); END""")
        c7.execute("""CREATE TRIGGER IF NOT EXISTS trg_mp_lots_locked_del BEFORE DELETE ON production_mp_lots
            WHEN EXISTS (SELECT 1 FROM traceability_sheets WHERE production_order_id = OLD.production_order_id AND status = 'Validée')
            BEGIN SELECT RAISE(ABORT, 'Fiche de traçabilité validée : lots figés'); END""")
        # Phase 10 : les 8 familles de produits du document papier de référence sont créées une seule fois.
        # Comparaison sans casse ni accents sur le titre existant : aucune famille existante (ni ses liens produits)
        # n'est modifiée, aucun doublon n'est jamais créé, les identifiants restent stables d'un redémarrage à l'autre.
        import unicodedata as _ud
        _norm = lambda t: "".join(ch for ch in _ud.normalize("NFD", str(t or "")) if _ud.category(ch) != "Mn").strip().lower()
        _have = {_norm(r[0]) for r in c7.execute("SELECT code FROM trace_families").fetchall()}
        for _label in ("Vinaigre", "Ketchup", "Mayonnaise", "Algérienne", "Biggy Burger", "Biggy Tasty", "Barbecue", "Andalous"):
            if _norm(_label) not in _have:
                c7.execute("INSERT INTO trace_families (code, designation, created_by) VALUES (?,?,?)",
                           (_label.upper(), _label, "système"))
                _have.add(_norm(_label))
        conn.commit()
    except Exception as e:
        print(f"⚠️  Initialisation traçabilité : {e}")

    # ─── Phase 6 / 21 : permissions (37) + notifications persistantes (idempotent, non destructif, migration réversible) ───
    try:
        import permissions as _perm
        import notifications as _notifications
        _notifications.ensure_schema(conn)
        if _perm.users_needing_migration(conn):
            conn.commit()
            try:
                backup_database()  # sauvegarde avant de toucher aux permissions des utilisateurs
            except Exception as be:
                print(f"⚠️  Sauvegarde pré-migration permissions non effectuée : {be}")
            n = _perm.migrate_user_permissions(conn)
            conn.commit()
            print(f"Permissions : {n} utilisateur(s) migré(s) (Phase 21 : salaries_hourly / salaries_fixed / free_issues ; sauvegarde dans permissions_migration_p21).")
    except Exception as e:
        print(f"⚠️  Initialisation permissions/notifications : {e}")

    # ─── Phase 13 : Fiche de réception MP (additif, idempotent, aucune table existante modifiée) ───
    try:
        import reception as _reception
        _reception.ensure_schema(conn)
        conn.commit()
    except Exception as e:
        print(f"⚠️  Initialisation fiche de réception : {e}")

    # ─── Phase 18 : composants spéciaux de recette (Vinaigre / Eau) — ADDITIF, sans stock ni mouvement ───
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS recipe_special_components (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            recipe_id INTEGER NOT NULL,
            code TEXT NOT NULL CHECK(code IN ('vinaigre','eau')),
            quantity REAL NOT NULL CHECK(quantity > 0),
            unit TEXT NOT NULL CHECK(unit IN ('L','ml')),
            degree TEXT,
            UNIQUE(recipe_id, code),
            FOREIGN KEY (recipe_id) REFERENCES recipes(id) ON DELETE CASCADE
        )
    """)
    # Instantané figé (JSON) des composants spéciaux de la recette au moment de la production : NULL = production
    # antérieure à la fonctionnalité (aucun composant spécial), jamais relu depuis la recette actuelle.
    if not column_exists(cursor, "production_orders", "special_components_snapshot"):
        cursor.execute("ALTER TABLE production_orders ADD COLUMN special_components_snapshot TEXT")

    # ─── Phase 17 : module Prix, TVA, commandes PREVA → VCF (additif, idempotent ; aucune donnée écrasée) ───
    try:
        import pricing as _pricing
        _pricing.ensure_schema(conn)
        conn.commit()
    except Exception as e:
        print(f"⚠️  Initialisation module Prix : {e}")

    # ─── Rapport ETAT mensuel : table additive des corrections de classification (idempotent) ───
    try:
        import etat_report as _etat
        _etat.ensure_schema(conn)
        conn.commit()
    except Exception as e:
        print(f"⚠️  Initialisation rapport ETAT : {e}")

    # ─── Phase 19 : Bon de sortie gratuite (additif, idempotent ; aucune donnée existante modifiée) ───
    try:
        import free_issue as _free_issue
        _free_issue.ensure_schema(conn)
        conn.commit()
    except Exception as e:
        print(f"⚠️  Initialisation Bon de sortie gratuite : {e}")

    # ─── Phase 20 : Salariés à salaire fixe (additif, idempotent ; tables employees / work_hours inchangées) ───
    try:
        import fixed_payroll as _fixed_payroll
        _fixed_payroll.ensure_schema(conn)
        conn.commit()
    except Exception as e:
        print(f"⚠️  Initialisation Salariés à salaire fixe : {e}")

    conn.close()
    print("Base de données initialisée avec succès.")


if __name__ == "__main__":
    init_db()


# ─────────────────────────────────────────────
# Sauvegarde automatique de la base de données
# ─────────────────────────────────────────────
def backup_database():
    """Crée une copie horodatée de la base dans backups/ (sûre même en mode WAL,
    car elle utilise l'API de sauvegarde SQLite plutôt qu'une simple copie de fichier).
    Ne touche jamais à la base originale."""
    if not os.path.exists(DB_PATH):
        return None
    os.makedirs(BACKUP_DIR, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    dest_path = os.path.join(BACKUP_DIR, f"stock_usine_{stamp}.db")
    try:
        src = sqlite3.connect(DB_PATH)
        dest = sqlite3.connect(dest_path)
        with dest:
            src.backup(dest)
        src.close()
        dest.close()
        _cleanup_old_backups()
        print(f"Sauvegarde créée : {dest_path}")
        return dest_path
    except Exception as e:
        print(f"Échec de la sauvegarde automatique : {e}")
        return None


def _cleanup_old_backups():
    """Garde uniquement les BACKUP_KEEP_COUNT sauvegardes les plus récentes."""
    if not os.path.isdir(BACKUP_DIR):
        return
    files = sorted(
        (f for f in os.listdir(BACKUP_DIR) if f.startswith("stock_usine_") and f.endswith(".db")),
        reverse=True,
    )
    for old_file in files[BACKUP_KEEP_COUNT:]:
        try:
            os.remove(os.path.join(BACKUP_DIR, old_file))
        except OSError:
            pass


def _should_backup_today():
    if not os.path.isdir(BACKUP_DIR):
        return True
    today = datetime.now().strftime("%Y%m%d")
    return not any(f.startswith(f"stock_usine_{today}") for f in os.listdir(BACKUP_DIR))


def _backup_loop():
    while True:
        try:
            if _should_backup_today():
                backup_database()
        except Exception as e:
            print(f"Erreur dans la boucle de sauvegarde : {e}")
        time.sleep(BACKUP_INTERVAL_SECONDS)


def start_backup_scheduler():
    """Démarre la sauvegarde automatique : une copie immédiate si aucune n'existe pour
    aujourd'hui, puis une vérification toutes les 24h en arrière-plan. Ne bloque jamais
    le démarrage de l'application (thread daemon)."""
    if _should_backup_today():
        backup_database()
    t = threading.Thread(target=_backup_loop, daemon=True)
    t.start()
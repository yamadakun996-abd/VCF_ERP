"""
Réinitialise complètement la base de données : supprime toutes les données
de test et recrée une base vierge avec uniquement l'utilisateur admin par défaut.

⚠️ Le serveur Flask (app.py) doit être ARRÊTÉ avant de lancer ce script,
sinon le fichier de base de données sera verrouillé.

Utilisation : python reset_database.py
"""
import os
from database import DB_PATH, init_db

def reset():
    for suffix in ("", "-wal", "-shm"):
        path = DB_PATH + suffix
        if os.path.exists(path):
            os.remove(path)
            print(f"Supprimé : {path}")

    init_db()
    print("\nBase de données réinitialisée avec succès.")
    print("Connexion par défaut : admin / (ADMIN_PASSWORD) (changement de mot de passe exigé)")

if __name__ == "__main__":
    reset()

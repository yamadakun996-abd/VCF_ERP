"""
Lance l'application avec un serveur de production (Waitress) au lieu du serveur
de développement Flask (app.run). À utiliser pour un usage réel avec plusieurs
utilisateurs simultanés — le serveur de développement n'est pas fait pour ça.

Utilisation : python serve_production.py
Arrêt       : Ctrl+C

Variables d'environnement utiles (voir .env.example) :
  SECRET_KEY   → clé de session (fortement recommandé en production)
  PORT         → port d'écoute (par défaut 5000)
  THREADS      → nombre de threads workers (par défaut 8)
"""
import os
from waitress import serve
from app import app, _start_backup_scheduler
from database import init_db

if __name__ == "__main__":
    init_db()
    _start_backup_scheduler()
    port = int(os.environ.get("PORT", 5000))
    threads = int(os.environ.get("THREADS", 8))
    print("=== VINAIGRERIE CONTINENTALE DE FES (mode production) ===")
    print(f"Serveur Waitress en ligne sur http://0.0.0.0:{port}")
    print(f"Threads : {threads}")
    print("===========================================================")
    serve(app, host="0.0.0.0", port=port, threads=threads)

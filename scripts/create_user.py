"""Create a verified user or admin account from the command line.

Usage:
    python scripts/create_user.py --email user@estate.com --password Password123 --name "Nom"
    python scripts/create_user.py --email admin@estate.com --password AdminPass123 --admin
"""

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from estate.auth import hash_password  # noqa: E402
from estate.db import database, init_db, utc_now  # noqa: E402


def main():
    parser = argparse.ArgumentParser(description="Créer un compte vérifié dans la base SQLite.")
    parser.add_argument("--email", required=True)
    parser.add_argument("--password", required=True)
    parser.add_argument("--name", default="")
    parser.add_argument("--admin", action="store_true")
    args = parser.parse_args()

    email = args.email.strip().lower()
    if len(args.password) < 8:
        raise SystemExit("Le mot de passe doit contenir au moins 8 caractères.")
    init_db()
    now = utc_now()
    with database() as connection:
        existing = connection.execute("SELECT id FROM users WHERE email = ?", (email,)).fetchone()
        if existing is not None:
            raise SystemExit(f"Un compte existe déjà pour {email}.")
        cursor = connection.execute(
            """INSERT INTO users (email, full_name, password_hash, role, is_verified, is_active, created_at, verified_at)
               VALUES (?, ?, ?, ?, 1, 1, ?, ?) RETURNING id""",
            (
                email,
                args.name,
                hash_password(args.password),
                "admin" if args.admin else "user",
                now,
                now,
            ),
        )
        user_id = cursor.fetchone()["id"]
    print(f"Compte {'admin' if args.admin else 'utilisateur'} créé : {email} (id={user_id})")


if __name__ == "__main__":
    main()

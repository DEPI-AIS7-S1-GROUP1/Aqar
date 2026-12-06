"""Seed users script for development and testing.

Creates 2 brokers and 2 customers with passwords from environment variables.
Passwords are never hardcoded - they must be set in .env file.

Environment variables required:
- BROKER1_PASSWORD
- BROKER2_PASSWORD
- CUSTOMER1_PASSWORD
- CUSTOMER2_PASSWORD

Usage:
    python scripts/seed_users.py
"""

import os
import sys
import uuid
from datetime import UTC, datetime
from pathlib import Path

# Add backend directory to path for imports
backend_path = Path(__file__).parent.parent
sys.path.insert(0, str(backend_path))

from app.core.env import load_repo_env

load_repo_env()  # repo-root .env; variables already set win

from sqlalchemy import text

from app.core.auth import hash_password
from app.core.db import SessionLocal


def seed_users() -> None:
    """Create seed users in the database."""
    
    # Validate environment variables
    required_env_vars = [
        "BROKER1_PASSWORD",
        "BROKER2_PASSWORD",
        "CUSTOMER1_PASSWORD",
        "CUSTOMER2_PASSWORD",
    ]
    
    missing_vars = [var for var in required_env_vars if not os.getenv(var)]
    if missing_vars:
        print(f"ERROR: Missing required environment variables: {', '.join(missing_vars)}")
        print("Please set these in your .env file before running seed script")
        sys.exit(1)
    
    # Define seed users
    seed_data = [
        {
            "user_id": str(uuid.uuid4()),
            "email": "broker1@aqar.com",
            "name": "Ahmed Hassan",
            "role": "broker",
            "password": os.getenv("BROKER1_PASSWORD"),
        },
        {
            "user_id": str(uuid.uuid4()),
            "email": "broker2@aqar.com",
            "name": "Sara Mohamed",
            "role": "broker",
            "password": os.getenv("BROKER2_PASSWORD"),
        },
        {
            "user_id": str(uuid.uuid4()),
            "email": "customer1@example.com",
            "name": "Youssef Ali",
            "role": "customer",
            "password": os.getenv("CUSTOMER1_PASSWORD"),
        },
        {
            "user_id": str(uuid.uuid4()),
            "email": "customer2@example.com",
            "name": "Mona Ibrahim",
            "role": "customer",
            "password": os.getenv("CUSTOMER2_PASSWORD"),
        },
    ]
    
    db = SessionLocal()
    
    try:
        created_count = 0
        skipped_count = 0
        
        for user_data in seed_data:
            # Check if user already exists
            existing = db.execute(
                text("SELECT user_id FROM users WHERE email = :email"),
                {"email": user_data["email"]}
            ).fetchone()
            
            if existing:
                print(f"⏭️  Skipped {user_data['email']} (already exists)")
                skipped_count += 1
                continue
            
            # Hash password
            password_hash = hash_password(user_data["password"])
            
            # Insert user
            db.execute(
                text("""
                    INSERT INTO users (user_id, email, name, password_hash, role, created_at)
                    VALUES (:user_id, :email, :name, :password_hash, :role, :created_at)
                """),
                {
                    "user_id": user_data["user_id"],
                    "email": user_data["email"],
                    "name": user_data["name"],
                    "password_hash": password_hash,
                    "role": user_data["role"],
                    "created_at": datetime.now(UTC),
                }
            )
            
            print(f"✅ Created {user_data['role']}: {user_data['name']} ({user_data['email']})")
            created_count += 1
        
        db.commit()
        
        print(f"\n🎉 Seed complete: {created_count} users created, {skipped_count} skipped")
        
    except Exception as e:  # noqa: BLE001 - roll back and exit on any seeding error
        db.rollback()
        print(f"\n❌ Error seeding users: {e}")
        sys.exit(1)
    finally:
        db.close()


if __name__ == "__main__":
    seed_users()

"""
seed.py — Optional Demo Data Generator
======================================
Generates realistic multi-day sample usage data for trying out charts and reports.
Refuses to touch a non-empty database unless --force is explicitly passed.

Usage:
    python seed.py --days 7
    python seed.py --days 7 --force
"""

from __future__ import annotations

import argparse
import random
from datetime import date, datetime, timedelta

import db

DEMO_APPS = [
    ("Code", 95, 180, "Development"),
    ("chrome", 70, 130, "Browsing"),
    ("slack", 35, 65, "Communication"),
    ("brave", 40, 80, "Browsing"),
    ("spotify", 25, 60, "Entertainment"),
    ("WindowsTerminal", 20, 45, "Development"),
]

HOUR_WEIGHTS = {
    8: 0.4,
    9: 0.9,
    10: 1.0,
    11: 0.85,
    12: 0.45,
    13: 0.7,
    14: 1.0,
    15: 0.95,
    16: 0.8,
    17: 0.55,
    19: 0.45,
    20: 0.65,
    21: 0.5,
}


def seed_demo_data(days: int = 7, force: bool = False) -> None:
    db.init_db()
    with db.get_connection() as con:
        existing = con.execute("SELECT COUNT(*) FROM usage").fetchone()[0]
    if existing > 0 and not force:
        print(
            f"[seed] Database already contains {existing} usage row(s). "
            "Re-run with --force to add demo rows."
        )
        return

    rng = random.Random(42)
    today = date.today()
    now_iso = datetime.now().isoformat(timespec="seconds")

    with db.get_connection() as con:
        for offset in range(days - 1, -1, -1):
            day_str = (today - timedelta(days=offset)).isoformat()
            for app_name, low_m, high_m, _cat in DEMO_APPS:
                mins = rng.randint(low_m, high_m)
                total_secs = mins * 60
                con.execute(
                    """
                    INSERT INTO usage (app_name, date, seconds, last_seen)
                    VALUES (?, ?, ?, ?)
                    ON CONFLICT(app_name, date) DO UPDATE SET
                        seconds = excluded.seconds,
                        last_seen = excluded.last_seen
                    """,
                    (app_name, day_str, total_secs, now_iso),
                )
                weight_sum = sum(HOUR_WEIGHTS.values())
                for hour, w in HOUR_WEIGHTS.items():
                    h_secs = max(0, int(total_secs * (w / weight_sum) * rng.uniform(0.7, 1.3)))
                    if h_secs > 0:
                        con.execute(
                            """
                            INSERT INTO usage_hourly (app_name, date, hour, seconds)
                            VALUES (?, ?, ?, ?)
                            ON CONFLICT(app_name, date, hour) DO UPDATE SET
                                seconds = excluded.seconds
                            """,
                            (app_name, day_str, hour, h_secs),
                        )

    db.upsert_limit("chrome", 120, True, enforcement_mode="notify", category="Browsing")
    db.upsert_limit("slack", 60, True, enforcement_mode="gentle_reminder", category="Communication")
    db.upsert_limit("spotify", 90, True, enforcement_mode="notify", category="Entertainment")
    db.upsert_limit("Code", 240, False, enforcement_mode="notify", category="Development")
    print(f"[seed] Seeded {days} day(s) of demo data -> {db.DB_PATH}")


def main() -> None:
    parser = argparse.ArgumentParser(description="Seed optional demo usage data.")
    parser.add_argument("--days", type=int, default=7, help="Number of days to generate (1-90)")
    parser.add_argument("--force", action="store_true", help="Allow writing into a non-empty database")
    args = parser.parse_args()
    seed_demo_data(days=max(1, min(90, args.days)), force=args.force)


if __name__ == "__main__":
    main()

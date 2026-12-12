"""SQLite storage: searches, listings (dedup by ad_id), price observations."""
import json
import sqlite3
import statistics
from datetime import datetime, timedelta, timezone
from pathlib import Path

from .parser import Listing


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


class Store:
    def __init__(self, path: str | Path):
        self.path = str(path)
        Path(self.path).parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(self.path, check_same_thread=False)
        self.db.row_factory = sqlite3.Row
        self._init_schema()

    def _init_schema(self) -> None:
        self.db.executescript(
            """
            CREATE TABLE IF NOT EXISTS searches (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT UNIQUE NOT NULL,
                url TEXT NOT NULL,
                enabled INTEGER NOT NULL DEFAULT 1,
                variants_json TEXT NOT NULL DEFAULT '[]',
                exclude_json TEXT NOT NULL DEFAULT '[]',
                discount_threshold REAL NOT NULL DEFAULT 0.25,
                poll_minutes INTEGER NOT NULL DEFAULT 10,
                mode TEXT NOT NULL DEFAULT 'deal',
                min_value_eur REAL NOT NULL DEFAULT 40,
                value_hints_json TEXT NOT NULL DEFAULT '[]',
                fulfillment TEXT NOT NULL DEFAULT 'any',
                price_drop_pct REAL NOT NULL DEFAULT 0.15,
                home_plz TEXT NOT NULL DEFAULT '',
                radius_km INTEGER NOT NULL DEFAULT 25,
                seeded INTEGER NOT NULL DEFAULT 0,
                last_poll TEXT
            );
            CREATE TABLE IF NOT EXISTS meta (
                key TEXT PRIMARY KEY, value TEXT
            );
            CREATE TABLE IF NOT EXISTS listings (
                search_id INTEGER NOT NULL,
                ad_id TEXT NOT NULL,
                title TEXT, url TEXT, price_eur REAL, negotiable INTEGER,
                location TEXT, image_url TEXT, description TEXT,
                variant TEXT, status TEXT NOT NULL DEFAULT 'seen',
                shipping INTEGER NOT NULL DEFAULT 0, distance_km REAL,
                wanted INTEGER NOT NULL DEFAULT 0,
                median_eur REAL, discount_pct REAL, score INTEGER,
                verdict_json TEXT, notified INTEGER NOT NULL DEFAULT 0,
                feedback TEXT,
                first_seen TEXT NOT NULL, last_seen TEXT NOT NULL,
                PRIMARY KEY (search_id, ad_id)
            );
            CREATE TABLE IF NOT EXISTS observations (
                search_id INTEGER NOT NULL, ad_id TEXT NOT NULL,
                price_eur REAL, seen_at TEXT NOT NULL
            );
            """
        )
        # Migration für bestehende DBs (CT 207 läuft mit Alt-Schema weiter)
        cols = {r[1] for r in self.db.execute("PRAGMA table_info(searches)")}
        cols |= {r[1] for r in self.db.execute("PRAGMA table_info(listings)")}
        for stmt in (
            "ALTER TABLE searches ADD COLUMN mode TEXT NOT NULL DEFAULT 'deal'",
            "ALTER TABLE searches ADD COLUMN min_value_eur REAL NOT NULL DEFAULT 40",
            "ALTER TABLE searches ADD COLUMN value_hints_json TEXT NOT NULL DEFAULT '[]'",
            "ALTER TABLE searches ADD COLUMN fulfillment TEXT NOT NULL DEFAULT 'any'",
            "ALTER TABLE searches ADD COLUMN price_drop_pct REAL NOT NULL DEFAULT 0.15",
            "ALTER TABLE searches ADD COLUMN home_plz TEXT NOT NULL DEFAULT ''",
            "ALTER TABLE searches ADD COLUMN radius_km INTEGER NOT NULL DEFAULT 25",
            "ALTER TABLE listings ADD COLUMN shipping INTEGER NOT NULL DEFAULT 0",
            "ALTER TABLE listings ADD COLUMN distance_km REAL",
            "ALTER TABLE listings ADD COLUMN wanted INTEGER NOT NULL DEFAULT 0",
        ):
            if stmt.split()[5] not in cols:  # ALTER TABLE searches ADD COLUMN <name> …
                self.db.execute(stmt)
        if "wanted" not in cols:
            self.db.execute(
                "UPDATE listings SET wanted=1 WHERE "
                "lower(trim(title)) LIKE 'suche %' OR lower(trim(title)) LIKE 'suche:%' "
                "OR lower(trim(title)) LIKE 'gesucht%' OR lower(trim(title)) LIKE '% gesucht'")
        self.db.commit()

    # -- meta (one-time flags, z. B. nativer Suchauftrag schon angelegt) --
    def get_meta(self, key: str) -> str | None:
        row = self.db.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
        return row[0] if row else None

    def set_meta(self, key: str, value: str) -> None:
        self.db.execute(
            "INSERT INTO meta (key,value) VALUES (?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            (key, value),
        )
        self.db.commit()

    # -- searches ---------------------------------------------------------
    def upsert_search(self, cfg: dict) -> int:
        self.db.execute(
            """INSERT INTO searches (name,url,enabled,variants_json,exclude_json,
                   discount_threshold,poll_minutes,mode,min_value_eur,value_hints_json,
                   fulfillment,home_plz,radius_km,price_drop_pct)
               VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)
               ON CONFLICT(name) DO UPDATE SET url=excluded.url,
                   enabled=excluded.enabled, variants_json=excluded.variants_json,
                   exclude_json=excluded.exclude_json,
                   discount_threshold=excluded.discount_threshold,
                   poll_minutes=excluded.poll_minutes,
                   mode=excluded.mode, min_value_eur=excluded.min_value_eur,
                   value_hints_json=excluded.value_hints_json,
                   fulfillment=excluded.fulfillment, home_plz=excluded.home_plz,
                   radius_km=excluded.radius_km, price_drop_pct=excluded.price_drop_pct""",
            (
                cfg["name"], cfg["url"], 1 if cfg.get("enabled", True) else 0,
                json.dumps(cfg.get("variants", []), ensure_ascii=False),
                json.dumps(cfg.get("exclude_keywords", []), ensure_ascii=False),
                float(cfg.get("discount_threshold", 0.25)),
                int(cfg.get("poll_minutes", 10)),
                cfg.get("mode", "deal") if cfg.get("mode") in ("deal", "free_value") else "deal",
                float(cfg.get("min_value_eur", 40)),
                json.dumps(cfg.get("value_hints", []), ensure_ascii=False),
                cfg.get("fulfillment", "any") if cfg.get("fulfillment") in ("any", "shipping", "local") else "any",
                str(cfg.get("home_plz", "") or "").strip(),
                int(cfg.get("radius_km", 25) or 25),
                float(cfg.get("price_drop_pct", 0.15) if cfg.get("price_drop_pct") is not None else 0.15),
            ),
        )
        self.db.commit()
        row = self.db.execute("SELECT id FROM searches WHERE name=?", (cfg["name"],)).fetchone()
        return int(row["id"])

    def searches(self, enabled_only: bool = True) -> list[sqlite3.Row]:
        q = "SELECT * FROM searches" + (" WHERE enabled=1" if enabled_only else "") + " ORDER BY id"
        return list(self.db.execute(q))

    def get_search(self, search_id: int) -> sqlite3.Row | None:
        return self.db.execute("SELECT * FROM searches WHERE id=?", (search_id,)).fetchone()

    def set_search_enabled(self, search_id: int, enabled: bool) -> None:
        self.db.execute("UPDATE searches SET enabled=? WHERE id=?", (1 if enabled else 0, search_id))
        self.db.commit()

    def delete_search(self, search_id: int) -> None:
        self.db.execute("DELETE FROM searches WHERE id=?", (search_id,))
        self.db.execute("DELETE FROM listings WHERE search_id=?", (search_id,))
        self.db.execute("DELETE FROM observations WHERE search_id=?", (search_id,))
        self.db.commit()

    def mark_polled(self, search_id: int, seeded: bool) -> None:
        self.db.execute(
            "UPDATE searches SET last_poll=?, seeded=seeded OR ? WHERE id=?",
            (_now(), 1 if seeded else 0, search_id),
        )
        self.db.commit()

    # -- listings ---------------------------------------------------------
    def get_listing_price(self, search_id: int, ad_id: str) -> float | None:
        row = self.db.execute(
            "SELECT price_eur FROM listings WHERE search_id=? AND ad_id=?",
            (search_id, ad_id),
        ).fetchone()
        return row[0] if row else None

    def record_listing(self, search_id: int, l: Listing, variant: str | None) -> bool:
        """Returns True if this ad_id is new for this search (dedup key)."""
        row = self.db.execute(
            "SELECT price_eur FROM listings WHERE search_id=? AND ad_id=?",
            (search_id, l.ad_id),
        ).fetchone()
        now = _now()
        if row is None:
            self.db.execute(
                """INSERT INTO listings (search_id,ad_id,title,url,price_eur,negotiable,
                       location,image_url,description,variant,shipping,distance_km,wanted,
                       first_seen,last_seen)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (search_id, l.ad_id, l.title, l.url, l.price_eur,
                 1 if l.negotiable else 0, l.location, l.image_url,
                 l.description, variant, 1 if l.shipping else 0, l.distance_km,
                 1 if l.wanted else 0, now, now),
            )
            is_new = True
        else:
            self.db.execute(
                """UPDATE listings SET title=?,price_eur=?,negotiable=?,location=?,
                       image_url=?,description=?,variant=?,shipping=?,distance_km=?,wanted=?,
                       last_seen=?
                   WHERE search_id=? AND ad_id=?""",
                (l.title, l.price_eur, 1 if l.negotiable else 0, l.location,
                 l.image_url, l.description, variant,
                 1 if l.shipping else 0, l.distance_km, 1 if l.wanted else 0,
                 now, search_id, l.ad_id),
            )
            is_new = False
        if l.price_eur is not None and (row is None or row["price_eur"] != l.price_eur):
            self.db.execute(
                "INSERT INTO observations (search_id,ad_id,price_eur,seen_at) VALUES (?,?,?,?)",
                (search_id, l.ad_id, l.price_eur, now),
            )
        self.db.commit()
        return is_new

    def _value_set(self, search_id: int, variant: str | None,
                   days: int = 30, exclude_ad_id: str | None = None) -> list[float]:
        """Price values forming the comparison set for a listing.

        Wanted ads ('Suche …') are excluded — they are buyers, not offers,
        and would pollute every median. Selection:
        - variant given            -> prices of that variant
        - no variants in this search -> all prices (overall median)
        - variant unknown, search has variants -> prices of the cheapest
          variant with >=3 samples (conservative: no fake deals for the
          expensive variant when the listing doesn't name its model)
        """
        since = (datetime.now(timezone.utc) - timedelta(days=days)).isoformat()

        def query(var_clause: str, params: tuple):
            sql = (f"SELECT price_eur FROM listings WHERE search_id=? AND price_eur IS NOT NULL "
                   f"AND wanted=0 AND first_seen >= ? {var_clause} AND ad_id IS NOT ?")
            return [r["price_eur"] for r in self.db.execute(
                sql, (search_id, since, *params, exclude_ad_id))]

        if variant:
            return query("AND variant=?", (variant,))
        distinct = [r["variant"] for r in self.db.execute(
            "SELECT DISTINCT variant FROM listings WHERE search_id=? AND variant IS NOT NULL",
            (search_id,),
        )]
        if not distinct:
            return query("", ())
        best: list[float] | None = None
        for var in distinct:
            v = query("AND variant=?", (var,))
            if len(v) >= 3 and (best is None or statistics.median(v) < statistics.median(best)):
                best = v
        return best or []

    def variant_median(self, search_id: int, variant: str | None,
                       days: int = 30, exclude_ad_id: str | None = None) -> tuple[float | None, int]:
        """(median, sample_count) of the comparison set for this listing."""
        vals = self._value_set(search_id, variant, days, exclude_ad_id)
        return (statistics.median(vals), len(vals)) if vals else (None, 0)

    def variant_stats(self, search_id: int, variant: str | None,
                      days: int = 30) -> tuple[float | None, int, float | None, float | None]:
        """(median, n, min, max) for display — the spread shows when a single
        median is a crude summary (e.g. 45 € office PC vs 2.199 € server)."""
        vals = self._value_set(search_id, variant, days, None)
        if not vals:
            return (None, 0, None, None)
        return (statistics.median(vals), len(vals), min(vals), max(vals))

    def set_verdict(self, search_id: int, ad_id: str, *, status: str,
                    median_eur: float | None, discount_pct: float | None,
                    score: int | None, verdict: dict | None, notified: bool = False) -> None:
        self.db.execute(
            """UPDATE listings SET status=?,median_eur=?,discount_pct=?,score=?,
                   verdict_json=?,notified=notified OR ? WHERE search_id=? AND ad_id=?""",
            (status, median_eur, discount_pct, score,
             json.dumps(verdict, ensure_ascii=False) if verdict else None,
             1 if notified else 0, search_id, ad_id),
        )
        self.db.commit()

    def recent(self, limit: int = 100) -> list[sqlite3.Row]:
        return list(self.db.execute(
            """SELECT l.*, s.name AS search_name, s.mode AS search_mode FROM listings l
               JOIN searches s ON s.id=l.search_id
               ORDER BY l.first_seen DESC LIMIT ?""", (limit,)))

    def seeded_candidates(self, limit: int = 50, search_id: int | None = None,
                          mode: str | None = "free_value") -> list[sqlite3.Row]:
        """Seeded listings of free_value searches (for the re-evaluate button).

        Seeded rows were never judged — for free searches that means the
        first-page sample just sits there; re-evaluating pushes them through
        the normal pipeline (prefilter + LLM) exactly once."""
        sql = ("SELECT l.* FROM listings l JOIN searches s ON s.id=l.search_id "
               "WHERE l.status='seeded'")
        params: list = []
        if mode:
            sql += " AND s.mode=?"
            params.append(mode)
        if search_id:
            sql += " AND l.search_id=?"
            params.append(search_id)
        return list(self.db.execute(sql + " ORDER BY l.first_seen ASC LIMIT ?", (*params, limit)))

    def unjudged_candidates(self, limit: int = 30) -> list[sqlite3.Row]:
        return list(self.db.execute(
            """SELECT l.*, s.name AS search_name FROM listings l
               JOIN searches s ON s.id=l.search_id
               WHERE l.status='seen' ORDER BY l.first_seen DESC LIMIT ?""", (limit,)))

    def set_feedback(self, search_id: int, ad_id: str, feedback: str) -> None:
        self.db.execute("UPDATE listings SET feedback=? WHERE search_id=? AND ad_id=?",
                        (feedback, search_id, ad_id))
        self.db.commit()

    def stats(self) -> dict:
        def count(sql):
            return int(self.db.execute(sql).fetchone()[0])
        return {
            "searches": count("SELECT COUNT(*) FROM searches"),
            "listings": count("SELECT COUNT(*) FROM listings"),
            "judged": count("SELECT COUNT(*) FROM listings WHERE status IN ('judged','alarmed','rejected')"),
            "alarmed": count("SELECT COUNT(*) FROM listings WHERE notified=1"),
            "feedback": count("SELECT COUNT(*) FROM listings WHERE feedback IS NOT NULL"),
        }

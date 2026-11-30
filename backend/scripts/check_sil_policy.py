"""Read-only check: is this database on the SIL Interim Domestic Travel Policy (w.e.f. 13/03/2026),
and what will deploying the current code do to its policy?

Run it on the server, from the backend folder, with the same settings the app uses:

    python scripts/check_sil_policy.py
    docker compose exec api python scripts/check_sil_policy.py      (Docker)

It only reads (SELECTs, rolled back); it changes nothing. It reports one of:
  * already on the SIL policy                 -> nothing to do
  * still the original placeholder policy     -> deploying switches it automatically
                                                 (migration c4e9a2d6f8b1); nothing to do by hand
  * different from the SIL policy             -> the migration leaves it alone (it never overwrites
                                                 a policy an admin has changed); the differences
                                                 are listed so you can decide what to do
"""

import asyncio
import importlib.util
import sys
from datetime import date
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BACKEND))

import sqlalchemy as sa  # noqa: E402
from alembic.config import Config  # noqa: E402
from alembic.script import ScriptDirectory  # noqa: E402
from sqlalchemy.ext.asyncio import create_async_engine  # noqa: E402

from app.core.config import settings  # noqa: E402

POLICY_MIGRATION = "c4e9a2d6f8b1"
VERSIONS_DIR = BACKEND / "alembic" / "versions"


def _load(filename: str, name: str):
    spec = importlib.util.spec_from_file_location(name, VERSIONS_DIR / filename)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


# The frozen policy data, and the migration's own "still the placeholder?" test.
retry = _load("c4e9a2d6f8b1_travel_policy_defaults_retry.py", "_check_c4e9a2d6f8b1")
sil = retry.policy


def _migration_state(db_revisions: list[str]) -> tuple[str, bool, bool]:
    """(code's latest revision, whether the database is behind it, whether c4e9a2d6f8b1 has run)."""
    cfg = Config(str(BACKEND / "alembic.ini"))
    cfg.set_main_option("script_location", str(BACKEND / "alembic"))
    script = ScriptDirectory.from_config(cfg)
    head = script.get_current_head()
    ran = set()
    for rev in db_revisions:
        ran.update(r.revision for r in script.iterate_revisions(rev, "base"))
    return head, head not in ran, POLICY_MIGRATION in ran


def _money(value):
    return sil._money(value)


def _read(conn) -> dict:
    q = lambda sql, **params: conn.execute(sa.text(sql), params).all()  # noqa: E731
    out = {"revisions": [r[0] for r in q("SELECT version_num FROM alembic_version")]}
    out["versions"] = q(
        "SELECT id, version_number, status, effective_from, effective_to FROM policy_versions ORDER BY id"
    )
    today = date.today()
    in_effect = [
        v for v in out["versions"]
        if v.status == "ACTIVE" and v.effective_from is not None and v.effective_from <= today
    ]
    in_effect.sort(key=lambda v: (v.effective_from, v.id))
    version = in_effect[-1] if in_effect else None
    out["in_effect"] = version
    out["placeholder"] = retry._still_placeholder(conn)
    if version is None:
        return out
    levels = q(
        "SELECT id, level_code, level_name FROM impact_levels "
        "WHERE policy_version_id = :v AND is_deprecated = 0",
        v=version.id,
    )
    out["levels"] = {row.level_code: row.level_name for row in levels}
    code_by_id = {row.id: row.level_code for row in levels}
    out["limits"] = {
        (code_by_id[row.impact_level_id], row.city_group): (
            _money(row.hotel_cap), bool(row.hotel_is_hard_block), _money(row.food_cap), bool(row.food_is_hard_block),
            _money(row.incidental_cap), bool(row.incidental_is_hard_block),
            _money(row.day_visit_cap), bool(row.day_visit_is_hard_block),
        )
        for row in q(
            "SELECT impact_level_id, city_group, hotel_cap, hotel_is_hard_block, food_cap, food_is_hard_block, "
            "incidental_cap, incidental_is_hard_block, day_visit_cap, day_visit_is_hard_block "
            "FROM expense_limits WHERE policy_version_id = :v",
            v=version.id,
        )
        if row.impact_level_id in code_by_id
    }
    out["categories"] = {
        row.name for row in q(
            "SELECT name FROM expense_categories WHERE policy_version_id = :v AND is_active = 1", v=version.id
        )
    }
    out["cities"] = {
        row.city_name.strip().lower(): row.group_type
        for row in q(
            "SELECT city_name, group_type FROM city_groups "
            "WHERE effective_from <= :today AND (effective_to IS NULL OR effective_to >= :today)",
            today=today,
        )
    }
    return out


def _differences(found: dict) -> list[str]:
    diffs = []
    want_levels = {code: name for code, name, *_ in sil.LEVELS}
    have = found["levels"]
    if set(have) - set(want_levels):
        diffs.append(f"Levels not in the SIL policy: {', '.join(sorted(set(have) - set(want_levels)))}")
    if set(want_levels) - set(have):
        diffs.append(f"SIL levels missing: {', '.join(sorted(set(want_levels) - set(have)))}")
    renamed = [f"{c} is '{have[c]}' (SIL: '{want_levels[c]}')" for c in sorted(set(have) & set(want_levels))
               if have[c] != want_levels[c]]
    if renamed:
        diffs.append("Level names differ: " + "; ".join(renamed))

    labels = ("room rent", "room hard block", "food", "food hard block", "incidentals", "incidentals hard block",
              "day visit", "day visit hard block")
    limit_diffs = []
    for code, group, *values in sil.LIMITS:
        want = tuple(_money(v) if i % 2 == 0 else bool(v) for i, v in enumerate(values))
        got = found["limits"].get((code, group))
        if got is None:
            limit_diffs.append(f"{code}/{group}: no limit row")
        elif got != want:
            changed = [f"{labels[i]} {got[i]} (SIL {want[i]})" for i in range(len(want)) if got[i] != want[i]]
            limit_diffs.append(f"{code}/{group}: " + ", ".join(changed))
    if limit_diffs:
        diffs.append(f"Limits differ on {len(limit_diffs)} of {len(sil.LIMITS)} rows:")
        diffs.extend(f"    {line}" for line in limit_diffs[:15])
        if len(limit_diffs) > 15:
            diffs.append(f"    ... and {len(limit_diffs) - 15} more")

    want_categories = {name for name, *_ in sil.CATEGORIES}
    if want_categories - found["categories"]:
        diffs.append("SIL expense categories missing: " + ", ".join(sorted(want_categories - found["categories"])))
    if found["categories"] - want_categories:
        diffs.append("Other active expense categories: " + ", ".join(sorted(found["categories"] - want_categories)))

    want_cities = {city.lower(): group for group, names in sil.CITIES.items() for city in names}
    missing = [c for c in want_cities if c not in found["cities"]]
    regrouped = [c for c in want_cities if c in found["cities"] and found["cities"][c] != want_cities[c]]
    if missing:
        diffs.append(f"{len(missing)} SIL cities missing (e.g. {', '.join(missing[:5])})")
    if regrouped:
        diffs.append(f"{len(regrouped)} cities in a different group (e.g. {', '.join(regrouped[:5])})")
    return diffs


async def main() -> None:
    engine = create_async_engine(settings.database_url)
    try:
        async with engine.connect() as conn:
            found = await conn.run_sync(_read)
            await conn.rollback()
    finally:
        await engine.dispose()

    head, behind, ran = _migration_state(found["revisions"])
    print(f"Database: {settings.db_name} on {settings.db_host}")
    print(f"Migrations: database at {', '.join(found['revisions']) or 'none'}; code at {head}"
          + (" (deploying will apply the newer ones)" if behind else " (up to date)"))
    print(f"Policy migration {POLICY_MIGRATION}: {'already ran' if ran else 'not run yet'}")
    print("Policy versions:")
    for v in found["versions"]:
        print(f"    #{v.id} {v.version_number}  {v.status}  from {v.effective_from or '-'} to {v.effective_to or '-'}")
    print()

    if not ran and found["placeholder"]:
        print("RESULT: still the original placeholder policy.")
        print("Deploying the current code switches it to the SIL policy automatically. Nothing to do by hand.")
        return
    if found["in_effect"] is None:
        print("RESULT: no policy version is in effect today, so there's nothing to compare.")
        return
    diffs = _differences(found)
    v = found["in_effect"]
    if not diffs:
        print(f"RESULT: version {v.version_number} (in effect) already matches the SIL policy. Nothing to do.")
        return
    print(f"RESULT: version {v.version_number} (in effect) is different from the SIL policy.")
    print("The policy migration " + ("left it as it was" if ran else "will leave it as it is")
          + ": it never overwrites a policy an admin has changed.")
    print("Differences:")
    for line in diffs:
        print(f"    {line}" if line.startswith(" ") else f"  - {line}")


if __name__ == "__main__":
    asyncio.run(main())

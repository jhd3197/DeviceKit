"""Back up a local host database and rehearse this release's migrations on the restored copy."""
import argparse
import json
from pathlib import Path

from alembic.script import ScriptDirectory
from sqlalchemy import create_engine, func, inspect, select
from sqlalchemy.engine import URL

from devicekit import db
from devicekit.backup.drill import run_drill
from devicekit.backup.service import create_backup
from devicekit.migrate import _alembic_config, check_and_prepare
from devicekit.models.automation import (
    ActionObservation, Automation, AutomationRun, AutomationSchedule, FeedArticle, FeedConnection, FeedDigest, LibraryItem,
    AppAccount, RunBudget, WorkflowApproval,
)
from devicekit.models.extension import InstalledExtension
from devicekit.models.user import User
from devicekit.jobs.models import ScheduledJob


def _counts(engine):
    names = set(inspect(engine).get_table_names())
    with engine.connect() as con:
        return {model.__tablename__: con.scalar(select(func.count()).select_from(model))
                for model in (Automation, AutomationRun, AutomationSchedule, ScheduledJob, LibraryItem,
                      InstalledExtension, User, ActionObservation, FeedConnection, FeedArticle, FeedDigest,
                      WorkflowApproval, AppAccount, RunBudget)
                if model.__tablename__ in names}


def migrate_restored_copy(path):
    engine = create_engine(URL.create("sqlite", database=str(path)))
    try:
        before = _counts(engine)
        head = ScriptDirectory.from_config(_alembic_config(engine)).get_current_head()
        check_and_prepare(engine)
        inspector = inspect(engine)
        for name, table in db.Base.metadata.tables.items():
            if (not inspector.has_table(name) or
                    set(table.columns.keys()) - {column["name"] for column in inspector.get_columns(name)}):
                raise ValueError(f"Restored schema is missing columns or table {name}.")
            indexes = {index["name"] for index in inspector.get_indexes(name)}
            if {index.name for index in table.indexes} - indexes:
                raise ValueError(f"Restored schema is missing an index on {name}.")
        after = _counts(engine)
        if any(after.get(name) != count for name, count in before.items()):
            raise ValueError("Workflows, runs, schedules, library items, extensions or users changed in number.")
        with engine.connect() as con:
            if con.exec_driver_sql("SELECT version_num FROM alembic_version").scalars().all() != [head]:
                raise ValueError("Restored database did not reach the release revision.")
            if con.exec_driver_sql("PRAGMA quick_check").scalars().all() != ["ok"]:
                raise ValueError("Restored database failed its consistency check after migration.")
            if con.exec_driver_sql("PRAGMA foreign_key_check").first():
                raise ValueError("Restored database contains a broken foreign key.")
        return {"target_revision": head, "tables_checked": len(db.Base.metadata.tables), "preserved_rows": before}
    finally:
        engine.dispose()


def rehearse(database_path, backup_dir):
    source = Path(database_path).resolve(strict=True)
    if not source.is_file():
        raise ValueError("Choose an existing SQLite database file.")
    backup = create_backup("sqlite:///" + source.as_posix(), str(backup_dir))
    result = run_drill(backup["path"], manifest_path=backup["manifest_path"], migrate_copy=migrate_restored_copy)
    return {**result, "backup": backup["path"], "manifest": backup["manifest_path"],
            "source_revision": backup["manifest"]["tool_versions"]["schema"]}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--database", required=True, type=Path, help="Existing DeviceKit SQLite file")
    parser.add_argument("--backup-dir", required=True, type=Path, help="Directory for the retained private backup")
    args = parser.parse_args()
    try:
        result = rehearse(args.database, args.backup_dir)
    except (OSError, ValueError) as exc:
        parser.exit(1, f"{exc}\n")
    print(json.dumps(result, indent=2))
    return 0 if result["status"] == "passed" else 1


if __name__ == "__main__":
    raise SystemExit(main())

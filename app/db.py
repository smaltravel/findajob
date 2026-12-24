from collections.abc import Generator

from sqlalchemy import create_engine, event
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker

from app.config import settings


class Base(DeclarativeBase):
    pass


def _ensure_data_dirs() -> None:
    settings.data_dir.mkdir(parents=True, exist_ok=True)
    settings.uploads_dir.mkdir(parents=True, exist_ok=True)


_ensure_data_dirs()

engine = create_engine(
    f"sqlite:///{settings.sqlite_path}",
    connect_args={"check_same_thread": False},
)


@event.listens_for(engine, "connect")
def _set_sqlite_pragma(dbapi_connection, _connection_record) -> None:
    cursor = dbapi_connection.cursor()
    cursor.execute("PRAGMA foreign_keys=ON")
    cursor.close()


SessionLocal = sessionmaker(bind=engine, autoflush=False, autocommit=False)


def get_db() -> Generator[Session, None, None]:
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


def _sqlite_columns(connection, table: str) -> set[str]:
    rows = connection.exec_driver_sql(f"PRAGMA table_info({table})").fetchall()
    return {str(row[1]) for row in rows}


def _ensure_column(connection, table: str, column: str, spec: str) -> None:
    if column not in _sqlite_columns(connection, table):
        connection.exec_driver_sql(f"ALTER TABLE {table} ADD COLUMN {column} {spec}")


def _migrate_sqlite() -> None:
    with engine.begin() as connection:
        tables = {
            str(row[0])
            for row in connection.exec_driver_sql(
                "SELECT name FROM sqlite_master WHERE type='table'"
            ).fetchall()
        }
        if "jobs" in tables:
            _ensure_column(connection, "jobs", "country", "VARCHAR DEFAULT ''")
            _ensure_column(connection, "jobs", "work_mode", "VARCHAR DEFAULT ''")
            _ensure_column(connection, "jobs", "languages", "JSON DEFAULT '[]'")
            _ensure_column(connection, "jobs", "experience_level", "VARCHAR DEFAULT ''")
            _ensure_column(connection, "jobs", "industry", "VARCHAR DEFAULT ''")
            _ensure_column(connection, "jobs", "skills", "JSON DEFAULT '[]'")
        if "search_entries" in tables:
            _ensure_column(connection, "search_entries", "job_id", "INTEGER")
            _ensure_column(connection, "search_entries", "match_parts", "JSON DEFAULT '[]'")
        if "applications" in tables:
            from app.models import LEGACY_STATUS_MAP

            for old, new in LEGACY_STATUS_MAP.items():
                connection.exec_driver_sql(
                    "UPDATE applications SET status = ? WHERE status = ?",
                    (new, old),
                )
            if "jobs" in tables:
                connection.exec_driver_sql(
                    """
                    INSERT INTO applications (job_id, status, notes, updated_at)
                    SELECT jobs.id, 'new', '', CURRENT_TIMESTAMP
                    FROM jobs
                    WHERE jobs.id NOT IN (SELECT job_id FROM applications)
                    """
                )


def init_db() -> None:
    from app import models  # noqa: F401

    _ensure_data_dirs()
    Base.metadata.create_all(bind=engine)
    _migrate_sqlite()

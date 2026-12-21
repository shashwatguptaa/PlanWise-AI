from sqlalchemy import create_engine, event
from sqlalchemy.orm import declarative_base, sessionmaker

from src.utils.settings import settings

Base = declarative_base()
engine = create_engine(settings.DB_CONNECTION, pool_pre_ping=True)
if engine.dialect.name == "sqlite":

    @event.listens_for(engine, "connect")
    def enable_foreign_keys(connection, _):
        connection.execute("PRAGMA foreign_keys=ON")


LocalSession = sessionmaker(bind=engine)


def get_db():
    with LocalSession() as session:
        yield session

"""Owner-scoped records; persistent SQLite for a single instance, or DATABASE_URL."""
import os
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4

from sqlalchemy import JSON, String, Float, create_engine
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, sessionmaker

def stamp():
    return datetime.now(timezone.utc).isoformat()

class Base(DeclarativeBase):
    pass

class User(Base):
    __tablename__ = "web_users"
    id: Mapped[str] = mapped_column(String, primary_key=True)
    username: Mapped[str] = mapped_column(String, unique=True)
    password: Mapped[str] = mapped_column(String)

class Session(Base):
    __tablename__ = "web_sessions"
    id: Mapped[str] = mapped_column(String, primary_key=True)
    owner: Mapped[str] = mapped_column(String, index=True)
    expires: Mapped[float] = mapped_column(Float)
    guest: Mapped[bool]

class Entry(Base):
    __tablename__ = "web_entries"
    id: Mapped[str] = mapped_column(String, primary_key=True, default=lambda: uuid4().hex)
    owner: Mapped[str] = mapped_column(String, index=True)
    kind: Mapped[str] = mapped_column(String, index=True)
    created: Mapped[str] = mapped_column(String, default=stamp)
    data: Mapped[dict] = mapped_column(JSON)

def make_database(url=None):
    folder = Path(os.getenv("FOOD_AGENT_WEB_DATA", str(Path.home()/".food-agent-web")))
    folder.mkdir(parents=True, exist_ok=True)
    url = url or os.getenv("DATABASE_URL", "sqlite:///"+str(folder/"web.sqlite3"))
    engine = create_engine(url, connect_args={"check_same_thread": False} if url.startswith("sqlite") else {}, pool_pre_ping=True)
    Base.metadata.create_all(engine)
    return sessionmaker(engine, expire_on_commit=False)

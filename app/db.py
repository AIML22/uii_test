from datetime import datetime, timezone
from contextlib import asynccontextmanager

import certifi
from sqlalchemy import ForeignKey, String, Text, DateTime, Index, UniqueConstraint, text
from sqlalchemy.ext.asyncio import create_async_engine, async_sessionmaker
from sqlalchemy.engine import make_url
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

class Base(DeclarativeBase):
    pass

class Conversation(Base):
    __tablename__ = 'conversations'
    id: Mapped[str] = mapped_column(String(36), primary_key=True)

class Message(Base):
    __tablename__ = 'messages'
    id: Mapped[int] = mapped_column(primary_key=True)
    conversation_id: Mapped[str] = mapped_column(ForeignKey('conversations.id'), index=True)
    role: Mapped[str] = mapped_column(String(16))
    content: Mapped[str] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=lambda: datetime.now(timezone.utc))

class KnowledgeChunk(Base):
    """Future RAG storage; retrieval and embedding adapters can use this table."""
    __tablename__ = 'knowledge_chunks'
    id: Mapped[int] = mapped_column(primary_key=True)
    source: Mapped[str] = mapped_column(String(512))
    position: Mapped[int]
    content: Mapped[str] = mapped_column(Text)
    embedding_model: Mapped[str | None] = mapped_column(String(128))
    embedding_json: Mapped[str | None] = mapped_column(Text)
    __table_args__ = (Index('ix_chunk_source_position', 'source', 'position', unique=True),)

def database_url(raw_url: str):
    """Accept Neon/libpq URLs and select SQLAlchemy's async psycopg dialect."""
    url = make_url(raw_url)
    if url.drivername in {'postgres', 'postgresql', 'postgresql+psycopg'}:
        # Binary libpq may look for system CAs outside Render's CA directory.
        # Give it an explicit Mozilla CA bundle; keep certificate/hostname checks.
        # psycopg also supports Neon's channel_binding parameter without stripping it.
        query = dict(url.query)
        query['sslmode'] = 'verify-full'
        if query.get('sslrootcert') in (None, 'system'):
            query['sslrootcert'] = certifi.where()
        url = url.set(drivername='postgresql+psycopg', query=query)
    return url


class Database:
    def __init__(self, url: str):
        self.engine = create_async_engine(database_url(url), pool_pre_ping=True)
        self.sessions = async_sessionmaker(self.engine, expire_on_commit=False)

    @asynccontextmanager
    async def startup_lock(self):
        if self.engine.dialect.name != 'postgresql':
            yield
            return

        # Serialize schema creation and seeding across overlapping deploys.
        # PostgreSQL releases this lock when the transaction or connection ends.
        async with self.engine.begin() as conn:
            await conn.execute(text('SELECT pg_advisory_xact_lock(1620847023, 1)'))
            yield

    async def initialize(self):
        async with self.engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)


class User(Base):
    __tablename__ = 'users'
    id: Mapped[int] = mapped_column(primary_key=True)
    login: Mapped[str] = mapped_column(String(64), unique=True)
    role: Mapped[str] = mapped_column(String(20), default='client')
    password_hash: Mapped[str] = mapped_column(Text)
    comment: Mapped[str] = mapped_column(String(2000), default='')
    context: Mapped[str] = mapped_column(String(6000), default='')
    must_change_password: Mapped[bool] = mapped_column(default=False)


class AuthSession(Base):
    __tablename__ = 'auth_sessions'
    token_hash: Mapped[str] = mapped_column(String(64), primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey('users.id'), index=True)
    expires: Mapped[int]


class UserConversation(Base):
    # An additive table avoids destructive migration of existing chat tables.
    __tablename__ = 'user_conversations'
    conversation_id: Mapped[str] = mapped_column(ForeignKey('conversations.id'), primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey('users.id'), index=True)


class ApplicationConfig(Base):
    __tablename__ = 'application_config'
    id: Mapped[int] = mapped_column(primary_key=True)
    business_json: Mapped[str] = mapped_column(Text)


class BootstrapAccount(Base):
    # Keep a non-secret seed marker so deleted demo accounts stay deleted.
    __tablename__ = 'bootstrap_accounts'
    login: Mapped[str] = mapped_column(String(64), primary_key=True)


class LegacyExactQuestion(Base):
    __tablename__ = 'exact_questions'
    id: Mapped[int] = mapped_column(primary_key=True)
    question: Mapped[str] = mapped_column(String(500), unique=True)
    chunk_id: Mapped[int] = mapped_column(ForeignKey('knowledge_chunks.id'))
    position: Mapped[int]


class KnowledgeSeed(Base):
    # A separate marker preserves an intentionally empty question list on restart.
    __tablename__ = 'knowledge_seed'
    id: Mapped[int] = mapped_column(primary_key=True)


class UserDialog(Base):
    """One bounded context per authenticated login; archived on logout/expiry."""
    __tablename__ = 'user_dialogs'
    id: Mapped[int] = mapped_column(primary_key=True)
    conversation_id: Mapped[str] = mapped_column(ForeignKey('conversations.id'), unique=True)
    user_id: Mapped[int] = mapped_column(ForeignKey('users.id'), index=True)
    auth_token_hash: Mapped[str | None] = mapped_column(String(64), unique=True)
    context: Mapped[str] = mapped_column(String(6000), default='')
    started_at: Mapped[float]
    last_activity: Mapped[float]
    ended_at: Mapped[float | None]


class ExactQuestion(Base):
    __tablename__ = 'localized_questions'
    id: Mapped[int] = mapped_column(primary_key=True)
    language: Mapped[str] = mapped_column(String(2), default='ru', index=True)
    question: Mapped[str] = mapped_column(String(500))
    chunk_id: Mapped[int] = mapped_column(ForeignKey('knowledge_chunks.id'))
    position: Mapped[int]
    __table_args__ = (UniqueConstraint('language', 'question'),)


class WorkshopMaster(Base):
    __tablename__ = 'workshop_masters'
    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(200))
    info: Mapped[str] = mapped_column(String(1000), default='')
    account_id: Mapped[int | None] = mapped_column(ForeignKey('users.id'), index=True)
    active: Mapped[bool] = mapped_column(default=True)


class MasterDialog(Base):
    __tablename__ = 'master_dialogs'
    conversation_id: Mapped[str] = mapped_column(ForeignKey('conversations.id'), primary_key=True)
    master_id: Mapped[int] = mapped_column(ForeignKey('workshop_masters.id'), index=True)
    account_id: Mapped[int | None] = mapped_column(ForeignKey('users.id'), index=True)
    was_assigned: Mapped[bool]
    updated_at: Mapped[float]

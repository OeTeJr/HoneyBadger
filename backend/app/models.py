from datetime import datetime, timezone
import json
from typing import Any, List, Optional
from sqlalchemy import String, Integer, Boolean, DateTime, Text, ForeignKey
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship

import hashlib

def hash_token(token: str) -> str:
    """Returns SHA-256 hash of a token for secure database storage."""
    return hashlib.sha256(token.strip().encode("utf-8")).hexdigest()

def utcnow() -> datetime:
    """Returns current UTC time as offset-naive datetime for universal DB compatibility (PostgreSQL/SQLite)."""
    return datetime.now(timezone.utc).replace(tzinfo=None)

class Base(DeclarativeBase):
    pass

class HostModel(Base):
    __tablename__ = "hosts"

    id: Mapped[str] = mapped_column(String(128), primary_key=True)
    hostname: Mapped[str] = mapped_column(String(255), default="unknown")
    os_type: Mapped[str] = mapped_column(String(50), default="linux")
    ip_address: Mapped[str] = mapped_column(String(64), default="127.0.0.1")
    agent_version: Mapped[str] = mapped_column(String(50), default="1.0.0")
    status: Mapped[str] = mapped_column(String(50), default="offline")  # online, offline, updating
    requires_reboot: Mapped[bool] = mapped_column(Boolean, default=False)
    available_updates_json: Mapped[str] = mapped_column(Text, default="[]")
    last_seen: Mapped[datetime] = mapped_column(DateTime, default=utcnow)

    # Mutual Trust & Zero-Trust Enrollment
    is_enrolled: Mapped[bool] = mapped_column(Boolean, default=False)
    enrollment_token: Mapped[Optional[str]] = mapped_column(String(128), nullable=True)
    auth_token_hash: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)

    tasks: Mapped[List["TaskModel"]] = relationship("TaskModel", back_populates="host", cascade="all, delete-orphan")

    @property
    def available_updates(self) -> List[Any]:
        try:
            return json.loads(self.available_updates_json)
        except Exception:
            return []

    @available_updates.setter
    def available_updates(self, val: List[Any]):
        self.available_updates_json = json.dumps(val)

class TaskModel(Base):
    __tablename__ = "tasks"

    task_id: Mapped[str] = mapped_column(String(128), primary_key=True)
    host_id: Mapped[str] = mapped_column(String(128), ForeignKey("hosts.id"))
    target: Mapped[str] = mapped_column(String(255))
    category: Mapped[str] = mapped_column(String(50))  # winget, apt, docker, windows_update, self_update
    status: Mapped[str] = mapped_column(String(50), default="pending")  # pending, running, waiting_user, success, failed
    progress_percent: Mapped[int] = mapped_column(Integer, default=0)
    message: Mapped[str] = mapped_column(Text, default="")
    requires_reboot: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, onupdate=utcnow)

    host: Mapped["HostModel"] = relationship("HostModel", back_populates="tasks")

class AuditLogModel(Base):
    __tablename__ = "audit_logs"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    host_id: Mapped[Optional[str]] = mapped_column(String(128), nullable=True)
    task_id: Mapped[Optional[str]] = mapped_column(String(128), nullable=True)
    level: Mapped[str] = mapped_column(String(20), default="INFO")
    message: Mapped[str] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)

class UserModel(Base):
    __tablename__ = "users"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    username: Mapped[str] = mapped_column(String(128), unique=True, index=True)
    hashed_password: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    email: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    is_admin: Mapped[bool] = mapped_column(Boolean, default=True)
    auth_provider: Mapped[str] = mapped_column(String(50), default="local")  # local, authentik
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)

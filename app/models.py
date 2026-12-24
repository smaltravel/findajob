from __future__ import annotations

import datetime
from typing import Any

from sqlalchemy import DateTime, Float, ForeignKey, Integer, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column, relationship
from sqlalchemy.types import JSON

from app.db import Base

APPLICATION_STATUSES = (
    "new",
    "skipped",
    "applied",
    "first_interview",
    "second_interview",
    "offer_received",
    "offer_accepted",
)
STATUS_LABELS = {
    "new": "New",
    "skipped": "Skipped",
    "applied": "Applied",
    "first_interview": "First interview",
    "second_interview": "Second interview",
    "offer_received": "Offer received",
    "offer_accepted": "Offer accepted",
}
NEXT_STATUS = {
    "new": "applied",
    "applied": "first_interview",
    "first_interview": "second_interview",
    "second_interview": "offer_received",
    "offer_received": "offer_accepted",
}
NEXT_ACTION_LABELS = {
    "new": "Apply",
    "applied": "First interview",
    "first_interview": "Second interview",
    "second_interview": "Offer received",
    "offer_received": "Offer accepted",
}
LEGACY_STATUS_MAP = {
    "packet_ready": "applied",
    "reject": "skipped",
    "invite": "first_interview",
    "ghost": "skipped",
}


class AppSetting(Base):
    __tablename__ = "app_settings"

    key: Mapped[str] = mapped_column(String, primary_key=True)
    value: Mapped[str] = mapped_column(Text, default="")


class CoachSession(Base):
    __tablename__ = "coach_sessions"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    status: Mapped[str] = mapped_column(String, default="idle")
    step: Mapped[int] = mapped_column(Integer, default=0)
    answers: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    already_correct: Mapped[list[Any]] = mapped_column(JSON, default=list)
    suggestions: Mapped[list[Any]] = mapped_column(JSON, default=list)
    engine: Mapped[str] = mapped_column(String, default="")
    note: Mapped[str] = mapped_column(Text, default="")
    updated_at: Mapped[datetime.datetime] = mapped_column(
        DateTime, default=datetime.datetime.utcnow, onupdate=datetime.datetime.utcnow
    )


class Profile(Base):
    __tablename__ = "profiles"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    data: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    raw_text: Mapped[str] = mapped_column(Text, default="")
    source_filename: Mapped[str] = mapped_column(String, default="")
    normalized_with_llm: Mapped[int] = mapped_column(Integer, default=0)
    updated_at: Mapped[datetime.datetime] = mapped_column(
        DateTime, default=datetime.datetime.utcnow, onupdate=datetime.datetime.utcnow
    )


class Job(Base):
    __tablename__ = "jobs"
    __table_args__ = (UniqueConstraint("source", "external_id", name="uq_job_source_external"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    external_id: Mapped[str] = mapped_column(String, index=True)
    source: Mapped[str] = mapped_column(String, default="ba")
    title: Mapped[str] = mapped_column(String)
    employer: Mapped[str] = mapped_column(String, default="")
    location: Mapped[str] = mapped_column(String, default="")
    url: Mapped[str] = mapped_column(String, default="")
    description: Mapped[str] = mapped_column(Text, default="")
    published_at: Mapped[str] = mapped_column(String, default="")
    country: Mapped[str] = mapped_column(String, default="")
    work_mode: Mapped[str] = mapped_column(String, default="")
    languages: Mapped[list[Any]] = mapped_column(JSON, default=list)
    experience_level: Mapped[str] = mapped_column(String, default="")
    industry: Mapped[str] = mapped_column(String, default="")
    skills: Mapped[list[Any]] = mapped_column(JSON, default=list)
    match_score: Mapped[float] = mapped_column(Float, default=0.0)
    match_notes: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime.datetime] = mapped_column(
        DateTime, default=datetime.datetime.utcnow
    )

    application: Mapped["Application | None"] = relationship(
        back_populates="job", uselist=False, cascade="all, delete-orphan"
    )
    search_entries: Mapped[list["SearchEntry"]] = relationship(back_populates="job")


class SearchEntry(Base):
    __tablename__ = "search_entries"
    __table_args__ = (
        UniqueConstraint(
            "searched_on",
            "direction",
            "source",
            "external_id",
            name="uq_search_entry_day_direction_vacancy",
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    searched_on: Mapped[str] = mapped_column(String, index=True)
    direction: Mapped[str] = mapped_column(String, default="", index=True)
    job_id: Mapped[int | None] = mapped_column(ForeignKey("jobs.id"), index=True)
    source: Mapped[str] = mapped_column(String, default="ba")
    external_id: Mapped[str] = mapped_column(String, index=True)
    title: Mapped[str] = mapped_column(String, default="")
    employer: Mapped[str] = mapped_column(String, default="")
    location: Mapped[str] = mapped_column(String, default="")
    url: Mapped[str] = mapped_column(String, default="")
    description: Mapped[str] = mapped_column(Text, default="")
    published_at: Mapped[str] = mapped_column(String, default="")
    match_score: Mapped[float] = mapped_column(Float, default=0.0)
    match_notes: Mapped[str] = mapped_column(Text, default="")
    match_parts: Mapped[list[Any]] = mapped_column(JSON, default=list)
    match_band: Mapped[str] = mapped_column(String, default="")
    summary: Mapped[str] = mapped_column(Text, default="")
    summary_source: Mapped[str] = mapped_column(String, default="snippet")
    created_at: Mapped[datetime.datetime] = mapped_column(
        DateTime, default=datetime.datetime.utcnow
    )

    job: Mapped[Job | None] = relationship(back_populates="search_entries")


class Application(Base):
    __tablename__ = "applications"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    job_id: Mapped[int] = mapped_column(ForeignKey("jobs.id"), unique=True)
    status: Mapped[str] = mapped_column(String, default="new", index=True)
    notes: Mapped[str] = mapped_column(Text, default="")
    updated_at: Mapped[datetime.datetime] = mapped_column(
        DateTime, default=datetime.datetime.utcnow, onupdate=datetime.datetime.utcnow
    )

    job: Mapped[Job] = relationship(back_populates="application")

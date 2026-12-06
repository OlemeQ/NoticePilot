from __future__ import annotations
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from typing import Sequence
from unicodedata import category

@dataclass(frozen=True)
class DirectFeedEvent:
    calendar_event_id: str; sequence: int; summary: str; description: str | None; canonical_source_url: str | None
    all_day: bool; start_date: str | None; end_date: str | None; start_at: str | None; end_at: str | None; revision_recorded_at: str

def _text(value: str) -> str:
    normalized = value.replace("\r\n", "\n").replace("\r", "\n")
    safe = "".join(character for character in normalized if character == "\n" or category(character) != "Cc")
    return safe.replace("\\", "\\\\").replace(";", "\\;").replace(",", "\\,").replace("\n", "\\n")

def _fold(line: str) -> bytes:
    chunks=[]; current=b""
    for ch in line:
        encoded=ch.encode()
        if len(current)+len(encoded)>75:
            chunks.append(current); current=b" "+encoded
        else: current+=encoded
    chunks.append(current)
    return b"\r\n".join(chunks)+b"\r\n"

def _utc(value: str) -> str:
    parsed=datetime.fromisoformat(value.replace("Z","+00:00"))
    if parsed.tzinfo is None: raise ValueError("timed event requires timezone")
    return parsed.astimezone(timezone.utc).strftime("%Y%m%dT%H%M%SZ")

def serialize_direct_feed_ics(*, calendar_name: str, events: Sequence[DirectFeedEvent]) -> bytes:
    lines=["BEGIN:VCALENDAR","VERSION:2.0","PRODID:-//NoticePilot//Academic Direct Feed v0.1//KO","CALSCALE:GREGORIAN","METHOD:PUBLISH",f"X-WR-CALNAME:{_text(calendar_name)}","X-WR-TIMEZONE:Asia/Seoul"]
    for event in sorted(events,key=lambda e: ((e.start_date or e.start_at or ""),e.calendar_event_id)):
        stamp=_utc(event.revision_recorded_at)
        lines += ["BEGIN:VEVENT",f"UID:{event.calendar_event_id}@noticepilot",f"SEQUENCE:{event.sequence}",f"DTSTAMP:{stamp}",f"LAST-MODIFIED:{stamp}",f"SUMMARY:{_text(event.summary)}"]
        if event.all_day:
            if not event.start_date: raise ValueError("missing all-day start")
            end=date.fromisoformat(event.end_date or event.start_date)
            start=date.fromisoformat(event.start_date)
            if end<start: raise ValueError("invalid all-day range")
            lines += [f"DTSTART;VALUE=DATE:{start:%Y%m%d}",f"DTEND;VALUE=DATE:{(end+timedelta(days=1)):%Y%m%d}"]
        else:
            if not event.start_at or not event.end_at: raise ValueError("missing timed range")
            lines += [f"DTSTART:{_utc(event.start_at)}",f"DTEND:{_utc(event.end_at)}"]
        if event.description: lines.append(f"DESCRIPTION:{_text(event.description)}")
        lines.append("END:VEVENT")
    lines.append("END:VCALENDAR")
    return b"".join(_fold(line) for line in lines)

from __future__ import annotations

import json
from collections import defaultdict

import structlog

from .config import settings

logger = structlog.get_logger()

_knowledge_cache: str | None = None
_room_sections_cache: dict[str, str] | None = None
_global_notes_cache: str = ""
_semi_outdoor_cache: frozenset[str] | None = None

# Room types open to the outdoors (a balcony with a vent window, an open terrace). Their
# sensors track outdoor temperature, so comparing them with indoor rooms is meaningless.
SEMI_OUTDOOR_ROOM_TYPES = frozenset({"balcony", "terrace"})


def _load_json_files() -> tuple[list[dict], list[dict], str]:
    """Load all knowledge files and return (devices, rooms, global_notes)."""
    devices: list[dict] = []
    rooms: list[dict] = []
    global_notes = ""

    for path in settings.knowledge_files:
        try:
            with open(path) as f:
                data = json.load(f)
        except FileNotFoundError:
            logger.warning("knowledge_file_not_found", path=path)
            continue
        except json.JSONDecodeError as exc:
            logger.error("knowledge_file_invalid", path=path, error=str(exc))
            continue

        devices.extend(data.get("devices", []))
        rooms.extend(data.get("rooms", []))
        if "notes" in data:
            global_notes = data["notes"]

    return devices, rooms, global_notes


def _format_device(device: dict) -> str:
    """Format a single device entry as text."""
    name = device.get("device_name", "Unknown")
    dtype = device.get("device_type", "")
    power = device.get("powered_by", "") or device.get("battery_type", "")
    notes = device.get("notes", "")

    line = f"  - {name}"
    if dtype:
        line += f" [{dtype}]"
    if power:
        line += f", power: {power}"
    if notes:
        line += f"\n    {notes}"
    return line


def _room_section_lines(room: dict, devices_by_room, rooms_by_id) -> list[str]:
    """Format one room's knowledge block (header, meta, notes, devices)."""
    rid = room.get("room_id")
    name = room.get("room_name", "Unknown")
    rtype = room.get("room_type", "")
    surface = room.get("room_surface")
    window = room.get("window_placement", "")
    room_notes = room.get("notes", "")

    out: list[str] = []
    header = f"## {name}"
    if rtype:
        header += f" ({rtype})"
    out.append(header)

    meta = []
    if surface:
        meta.append(f"Surface: {surface} m²")
    if window:
        meta.append(f"Windows: {window}")
    adjacent = room.get("adjacent_rooms", [])
    if adjacent:
        adj_names = [
            rooms_by_id[a].get("room_name", str(a))
            for a in adjacent
            if a in rooms_by_id
        ]
        if adj_names:
            meta.append(f"Adjacent: {', '.join(adj_names)}")
    if meta:
        out.append(", ".join(meta))
    if room_notes:
        out.append(f"Notes: {room_notes}")

    room_devices = devices_by_room.get(rid, [])
    if room_devices:
        out.append("Devices:")
        for d in room_devices:
            out.append(_format_device(d))
    return out


def semi_outdoor_rooms() -> frozenset[str]:
    """Names of rooms whose `room_type` is in SEMI_OUTDOOR_ROOM_TYPES."""
    global _semi_outdoor_cache
    if _semi_outdoor_cache is None:
        _, rooms_data, _ = _load_json_files()
        _semi_outdoor_cache = frozenset(
            r["room_name"]
            for r in rooms_data
            if "room_name" in r and r.get("room_type") in SEMI_OUTDOOR_ROOM_TYPES
        )
    return _semi_outdoor_cache


def load_room_knowledge(room_name: str) -> str:
    """Knowledge for a single room (+ global notes).

    Per-room scoping keeps the digest/thermal prompts small enough for the local
    model's context window (the full base covers all rooms and overflows it).
    """
    global _room_sections_cache, _global_notes_cache
    if _room_sections_cache is None:
        devices_data, rooms_data, global_notes = _load_json_files()
        _global_notes_cache = global_notes

        devices_by_room: dict[int, list[dict]] = defaultdict(list)
        for d in devices_data:
            rid = d.get("room_id")
            if rid is not None:
                devices_by_room[rid].append(d)
        rooms_by_id = {r["room_id"]: r for r in rooms_data if "room_id" in r}

        _room_sections_cache = {
            r.get("room_name", "Unknown"): "\n".join(
                _room_section_lines(r, devices_by_room, rooms_by_id)
            )
            for r in rooms_data
        }

    parts: list[str] = []
    if _global_notes_cache:
        parts.append(f"Note: {_global_notes_cache}")
    section = _room_sections_cache.get(room_name, "")
    if section:
        parts.append(section)
    return "\n\n".join(parts).strip()


def load_knowledge() -> str:
    """Load the knowledge base JSON files and return formatted text."""
    global _knowledge_cache
    if _knowledge_cache is not None:
        return _knowledge_cache

    devices_data, rooms_data, global_notes = _load_json_files()

    # Build lookups
    devices_by_room: dict[int, list[dict]] = defaultdict(list)
    device_names: dict[int, str] = {}
    assigned_device_ids: set[int] = set()
    for d in devices_data:
        rid = d.get("room_id")
        did = d.get("device_id")
        if did is not None:
            device_names[did] = d.get("device_name", f"device_{did}")
        if rid is not None:
            devices_by_room[rid].append(d)
            if did is not None:
                assigned_device_ids.add(did)

    rooms_by_id: dict[int, dict] = {
        r["room_id"]: r for r in rooms_data if "room_id" in r
    }

    # Format output
    lines: list[str] = []
    if global_notes:
        lines.append(f"Note: {global_notes}")
        lines.append("")

    for room in rooms_data:
        lines.extend(_room_section_lines(room, devices_by_room, rooms_by_id))
        lines.append("")

    # Orphan devices (not in any room)
    orphans = [
        d for d in devices_data
        if d.get("device_id") not in assigned_device_ids
    ]
    if orphans:
        lines.append("## Unassigned devices")
        for d in orphans:
            lines.append(_format_device(d))
        lines.append("")

    _knowledge_cache = "\n".join(lines).strip()
    return _knowledge_cache

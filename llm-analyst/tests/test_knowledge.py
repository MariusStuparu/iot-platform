import json

from src import knowledge
from src.config import settings


def _reset():
    knowledge._knowledge_cache = None
    knowledge._room_sections_cache = None
    knowledge._global_notes_cache = ""
    knowledge._semi_outdoor_cache = None


def test_room_knowledge_is_scoped_and_smaller(monkeypatch, tmp_path):
    f = tmp_path / "k.json"
    f.write_text(json.dumps({
        "notes": "global note",
        "rooms": [
            {"room_id": 1, "room_name": "Bucatarie", "room_type": "kitchen", "notes": "has fridge"},
            {"room_id": 2, "room_name": "Dormitor", "room_type": "bedroom", "notes": "quiet"},
        ],
        "devices": [
            {"device_id": 10, "device_name": "Fridge", "room_id": 1, "device_type": "plug"},
            {"device_id": 20, "device_name": "Lamp", "room_id": 2, "device_type": "light"},
        ],
    }))
    monkeypatch.setattr(settings, "knowledge_files", [str(f)])

    _reset()
    full = knowledge.load_knowledge()
    _reset()
    one = knowledge.load_room_knowledge("Bucatarie")

    # scoped to the requested room only
    assert "Bucatarie" in one and "has fridge" in one and "Fridge" in one
    assert "Dormitor" not in one and "Lamp" not in one
    # global notes retained, and strictly smaller than the full base
    assert "global note" in one
    assert len(one) < len(full)


def test_room_knowledge_unknown_room_returns_notes_only(monkeypatch, tmp_path):
    f = tmp_path / "k.json"
    f.write_text(json.dumps({
        "notes": "global note",
        "rooms": [{"room_id": 1, "room_name": "Bucatarie"}],
        "devices": [],
    }))
    monkeypatch.setattr(settings, "knowledge_files", [str(f)])
    _reset()
    out = knowledge.load_room_knowledge("Nonexistent")
    assert "global note" in out
    assert "Bucatarie" not in out


def test_semi_outdoor_rooms_come_from_room_type(monkeypatch, tmp_path):
    f = tmp_path / "k.json"
    f.write_text(json.dumps({"rooms": [
        {"room_id": 1, "room_name": "Bucatarie", "room_type": "kitchen"},
        {"room_id": 2, "room_name": "Balcon", "room_type": "balcony"},
        {"room_id": 3, "room_name": "Exterior", "room_type": "terrace"},
        {"room_id": 4, "room_name": "Hol"},
    ]}))
    monkeypatch.setattr(settings, "knowledge_files", [str(f)])
    _reset()
    assert knowledge.semi_outdoor_rooms() == frozenset({"Balcon", "Exterior"})
    _reset()


def test_shipped_knowledge_marks_the_balcony_semi_outdoor(monkeypatch):
    from pathlib import Path

    base = Path(__file__).resolve().parents[1] / "knowledge"
    monkeypatch.setattr(settings, "knowledge_files", [str(base / "rooms.json")])
    _reset()
    assert "Balcon" in knowledge.semi_outdoor_rooms()
    _reset()

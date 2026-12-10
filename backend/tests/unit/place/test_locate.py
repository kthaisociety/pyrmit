"""place.locate: the place card of a typed address, with a fake search and a fake profile. No real services (PCR-0011)."""

from place.locate import locate

PROFILE = {"point": {"lat": 59.82, "lon": 17.61}, "covered": False}  # the smallest profile place_context reads


def search(*matches):
    return lambda query: list(matches)


def test_an_address_gets_the_place_card_a_pin_would_give():
    seen = []
    found = locate("Eksoppsvägen 37", search=search({"label": "Eksoppsvägen 37, Uppsala", "lat": 59.82, "lon": 17.61, "kind": "address"}),
                   profile_of=lambda lat, lon: seen.append((lat, lon)) or PROFILE)
    assert found["status"] == "found" and seen == [(59.82, 17.61)]
    assert found["text"].startswith("Located from the address the user typed (no pin): Eksoppsvägen 37, Uppsala.")
    assert "read_plan" in found["text"] and "Other matches" not in found["text"]


def test_the_entrances_of_one_building_are_not_other_places_but_another_street_is():
    found = locate("Kungsgatan 47", search=search(
        {"label": "Kungsgatan 47A, Uppsala", "lat": 1, "lon": 2, "kind": "address"},
        {"label": "Kungsgatan 47B, Uppsala", "lat": 1, "lon": 2, "kind": "address"},
        {"label": "Kungsgatan 47, Knivsta", "lat": 3, "lon": 4, "kind": "house"}), profile_of=lambda lat, lon: PROFILE)
    assert "Other matches: Kungsgatan 47, Knivsta (ask" in found["text"] and "47B" not in found["text"]


def test_a_street_or_a_town_is_not_one_property():
    found = locate("Kungsgatan", search=search({"label": "Kungsgatan, Uppsala", "lat": 1, "lon": 2, "kind": "road"}),
                   profile_of=lambda lat, lon: PROFILE)
    assert found["status"] == "not_found" and "pin" in found["text"]


def test_a_search_or_profile_that_fails_asks_for_a_pin():
    def broken(*args):
        raise RuntimeError("down")

    assert locate("Kvarnbo 25", search=broken, profile_of=lambda lat, lon: PROFILE)["status"] == "unavailable"
    failed = locate("Kvarnbo 25", search=search({"label": "Kvarnbo 25, Uppsala", "lat": 1, "lon": 2, "kind": "address"}),
                    profile_of=broken)
    assert failed["status"] == "unavailable" and "pin it" in failed["text"]


def test_the_agent_tool_returns_the_card_and_flags_a_miss(monkeypatch):
    import place.locate
    from agentic.tools import run_tool

    calls = []

    def fake_locate(address, law_text=None):
        calls.append(address)
        return {"status": "found", "text": "card"} if "37" in address else {"status": "not_found", "text": "none"}

    monkeypatch.setattr(place.locate, "locate", fake_locate)
    tools = type("Tools", (), {})()
    from agentic.tools import CorpusTools

    tools.locate_place = CorpusTools.locate_place.__get__(tools)
    for name in ("find_kommun", "search", "grep", "list_documents", "read", "law_section", "view_pdf_page", "plans",
                 "plan_rules", "read_plan", "view_map_area"):
        setattr(tools, name, None)
    assert run_tool(tools, "locate_place", {"address": "Eksoppsvägen 37"}).text == "card"
    missed = run_tool(tools, "locate_place", {"address": "Ingenstans 1"})
    assert missed.error == "not_found" and calls == ["Eksoppsvägen 37", "Ingenstans 1"]

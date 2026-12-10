"""
The place an address typed in the chat names, for the agent's locate_place tool (agentic/tools.py).

Without a pin the agent knew no more than the words of the address: on the 15 Uppsala places of the map-pin benchmark
it covered 41 % of the reference key points with the address typed against 74 % pinned, and named a tenth of the place
facts (Uppsala case study, 2026-12-01). The address is found with the map's own search (place.geocode.search_places:
the kommun's address register first, then Nominatim), and its point gets the place card a pin would give
(place.profile.build_profile, place.context.place_context), so the agent reads the plans with read_plan as with a pin.

Only a street address or a house is taken: a street, a place name or a kommun is not one property, and the agent then
asks for a pin as before. No model calls; Nominatim's one request a second is kept by search_places.
"""

import re
from collections.abc import Callable

from place.context import place_context

# search_places kinds that are one entrance or one house; a road, a village or a kommun is not one property
POINT_KINDS = {"address", "house", "building"}
FOUND = ("Located from the address the user typed (no pin): {label}. Treat this place as the place of the question, "
         "as if it were pinned: read its plans with read_plan, and say in the answer which property you took it to "
         "be.{others}\n\n")


def _building(label: str) -> str:
    """'Kungsgatan 47B, Uppsala' -> 'kungsgatan 47, uppsala': the street number without its entrance letter."""
    return re.sub(r"(\d+)\s*[a-zA-Z]\b", r"\1", label).lower()


def locate(query: str, *, search: Callable[[str], list[dict]] | None = None,
           profile_of: Callable[[float, float], dict] | None = None,
           law_text: Callable[[str, str], str | None] | None = None) -> dict:
    """{"status": "found" | "not_found" | "unavailable", "label", "lat", "lon", "text"} for an address. "found"
    carries the place card as the agent reads it; "not_found" when no match is one address or house; "unavailable"
    when the search or the profile failed. `search` and `profile_of` default to the map's search and build_profile."""
    if search is None:
        from place.geocode import search_places as search
    if profile_of is None:
        from place.profile import build_profile as profile_of
    try:
        matches = [match for match in search(query.strip()) if match.get("kind") in POINT_KINDS]
    except Exception as exc:  # noqa: BLE001 - the search service (Nominatim) did not answer: the agent asks instead
        return {"status": "unavailable", "text": f"The address search did not answer ({type(exc).__name__}); ask the "
                                                 "user to pin the place on the map."}
    if not matches:
        return {"status": "not_found", "text": f"No address or house matches '{query}'. Ask the user to pin the place "
                                               "on the map, or which property it is."}
    first = matches[0]
    try:
        profile = profile_of(first["lat"], first["lon"])
    except Exception as exc:  # noqa: BLE001 - a snapshot or live layer failed: same as no answer
        return {"status": "unavailable", "label": first["label"],
                "text": f"Found {first['label']}, but its place data could not be read ({type(exc).__name__}); ask "
                        "the user to pin it on the map."}
    # "Kungsgatan 47" also finds the entrances 47A-E: the same building, not another place to ask about
    others = sorted({match["label"] for match in matches[1:] if _building(match["label"]) != _building(first["label"])})[:4]
    note = f" Other matches: {'; '.join(others)} (ask if the user may mean one of those)." if others else ""
    return {"status": "found", "label": first["label"], "lat": first["lat"], "lon": first["lon"],
            "text": FOUND.format(label=first["label"], others=note) + place_context(profile, law_text)}

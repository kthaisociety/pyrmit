# ADR-0028: A named place is looked up, not asked about

**Decision:** When a question names an address or property designation, with or without a pin elsewhere, the agent MUST look it up with `look_up_place` and answer for it, and MUST ask which place is meant only when the lookup finds matches in several kommuner or none; a town, district or street MUST NOT be answered from one point's data.

**Reason:** Two rules were weighed against this. The old one asked which place was meant whenever the question named a place other than the pin, and asked for a pin when nothing was pinned. In the test chat of 2026-12-12 the answer to that card was then built from the pin's data, and the named place's plan was never read. The second option looked a place up only when it conflicted with a pin and kept asking for a pin otherwise, which leaves the same address treated two ways depending on whether something happens to be pinned. The lookup reuses the map's own search and the pin's place profile, so a named place gets the same data a pin gives.

**Consequence:** `place.context` (`OPENING`, `CLOSING`, `NO_PIN_HINT`) and `PIN_GUIDE` send a named place to `look_up_place`. The place benchmark expects no question in the address and conflict conditions (`bench_answers.ASKS_EXPECTED`), only in the vague one. The data of a place looked up counts as a source in the claim check, as a pin's does (`AgentRun.places`). A lookup depends on the address register and Nominatim: when they cannot be reached, the agent falls back to asking for a pin. Nominatim finds towns and streets as single points, whose plans are not the area's rules: `look_up_place` gives no site data for a match whose kind is in `AREA_KINDS`, and the question is answered as a general one for the kommun. The data of a place looked up is saved in the answer's trace (`places` event), so a follow-up's claim check counts it too.

**Scope:** `backend/src/place/context.py`, `backend/src/agentic/agent.py` `PIN_GUIDE`, `backend/src/agentic/tools.py` `CorpusTools.look_up_place`, `backend/src/place/bench_answers.py`

**Date:** 2026-12-13

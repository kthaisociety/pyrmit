# ADR-0025: A change to the claim check wins on caught errors first, then on false flags

**Decision:** A change of the check (a setting, a threshold or the decision model) MUST win only when, on the validation split and against the current check measured in the same run, it catches a larger share of the real errors, or catches the same share with fewer false flags, each taken as the worse of two runs; a change that flags more than a quarter of what should pass, or whose median time per answer exceeds 2 s, MUST NOT win; agreement with the referees MUST NOT decide, nor the tuning split.

**Reason:** Until 2026-12-06 a change had to raise both the agreement on the agreed stretches and the share of known-answer cases right. That rule weighed a missed error and a needless flag alike, while the check exists to warn the reader: a missed error reaches the reader unflagged, a needless flag costs a second look. Agreement alone was weighed and lost before (#126): it rests on labels two model families dispute for 30 % of the stretches. Real errors and false flags both come from the agreed stretches and the known-answer cases, so a referee's blind spot is still covered by cases that are wrong by construction (ADR-0023). Without a cap, flagging everything would catch every error; a flag on more than a quarter of the good claims tells the reader nothing. The decision models do not answer the same twice, so one lucky run could crown a winner when the target is every error; the worse of two runs keeps luck out. The 2 s limit is the one the report already marks as slow: the reader waits for the check.

**Consequence:** A change that misses one more real error loses, however many false flags it saves. Agreement and the share of cases right stay in the report for reading. "No change wins" is a normal outcome that leaves the live check as it is. The combination of winning changes is measured by the same rule and goes live only when it also beats each winner alone.

**Scope:** `backend/src/agentic/claim_referee.py` (`wins`, `improve`)

**Date:** 2026-12-06

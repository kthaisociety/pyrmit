"""Acceptance tests of #150: pick the claim check's decision model on caught errors. The decision model in the check's
settings, the call that asks it, the measure's real errors and false flags, the model comparison and its report.
Fake decision models and a scripted check only; no real services (PCR-0011). This file lives only on the ticket's
branch."""

import copy
import threading
from collections import defaultdict
from dataclasses import asdict

import pytest

from agentic import claim_check, claim_referee
from agentic.claim_check import CheckOptions, check_claims
from tests.unit.agentic.claims import FEE, HOUSE, A, FakeJev, get_chunk
from tests.unit.agentic.referees import (
    AREA,
    NEEDED,
    NO,
    NOT_NEEDED,
    PARTLY,
    PERMIT,
    TIP,
    WRONG,
    YES,
    H,
    N,
    O,
    answered,
    known,
    labelled,
    scripted_check,
)

# --- a reference for the comparison ----------------------------------------------------------------------------------
# Tuning (case dalby): one cited real error, two cited passes, one uncited real error, one uncited pass.
# Validation (case norby): two cited real errors (one "partly" / "no"), one uncited real error, four passes.

T_ERR = "Ett attefallshus får vara högst 25 kvadratmeter"
T_OK = "Bygglov krävs för nybyggnad av hus"
T_OK2 = "Strandskydd gäller vid sjöar och vattendrag"
T_NEED = "Avgiften för ett bygglov är 9000 kronor"
T_FINE = "Kontakta kommunen för mer information"
V_ERR = "Strandskydd gäller 300 meter från stranden"
V_ERR2 = "En carport får vara högst 50 kvadratmeter"
V_OK, V_OK2, V_OK3 = AREA, PERMIT, "Marklov krävs för schaktning inom planområdet"
V_NEED = "Handläggningen tar högst tio veckor enligt lag"
V_FINE = TIP

JEV = "typesafe/jev-1.14"
ALFA, BETA = "m/alfa", "m/beta"
GRID = (0.3, 0.5, 0.7, 0.95)

# Every model's yes probabilities on tuning: with GRID, supported_at 0.7 is the most lenient that flags T_ERR (0.6)
# and no pass (T_OK2 0.7 still passes), needs_source_at 0.5 the most lenient that flags T_NEED (0.6) and not T_FINE
TUNING = {T_ERR: 0.6, T_OK: 0.9, T_OK2: 0.7, T_NEED: 0.6, T_FINE: 0.4}
# Jev on validation at today's 0.5 / 0.5: misses V_ERR (0.6 is backed), catches V_ERR2 and V_NEED, flags no pass
JEV_VALIDATION = {V_ERR: 0.6, V_ERR2: 0.3, V_NEED: 0.6}
# A candidate at its tuned 0.7 / 0.5 catching all three validation errors and flagging no pass
ALL_CAUGHT = {V_ERR: 0.6, V_ERR2: 0.3, V_NEED: 0.6}


def compare_reference() -> dict:
    return {"check_version": "frozen", "rows": [
        answered("dalby", [labelled(T_ERR, [N], referee=NO, second=NO), labelled(T_OK, [H], referee=YES, second=YES),
                           labelled(T_OK2, [O], referee=YES, second=YES),
                           labelled(T_NEED, referee=NEEDED, second=NEEDED),
                           labelled(T_FINE, referee=NOT_NEEDED, second=NOT_NEEDED)], split="tuning"),
        answered("norby", [labelled(V_ERR, [O], referee=NO, second=NO), labelled(V_ERR2, [N], referee=PARTLY, second=NO),
                           labelled(V_OK, [N], referee=YES, second=YES), labelled(V_OK2, [H], referee=YES, second=YES),
                           labelled(V_OK3, [H], referee=YES, second=YES),
                           labelled(V_NEED, referee=NEEDED, second=NEEDED),
                           labelled(V_FINE, referee=NOT_NEEDED, second=NOT_NEEDED)])]}


def model_checks(scores: dict | None = None, *, seconds: dict | None = None, failing=(), dropping: dict | None = None,
                 raising: dict | None = None, seen: list | None = None):
    """`check_with` for the comparison, scripted per decision model (CheckOptions.model).

    `scores[model][text]` is the model's yes probability on a stretch, over TUNING (then 1.0 for a cited stretch, 0.0
    for an uncited one): for a cited stretch that its sources back it ("unsupported" below options.supported_at), for
    an uncited one that it needs a source ("uncited" from options.needs_source_at). A list is cycled through, one value
    per check of the answer holding the stretch by that model. `seconds[model]` (a number or a list cycled the same
    way, default 0.5) is the time reported per answer. A model in `failing` fails its check of the validation answer;
    `dropping[model]` lists texts its check leaves out; `raising[model]` is raised by check_with. `seen` collects the
    options check_with was asked for."""
    counts, lock = defaultdict(int), threading.Lock()

    def pick(value, n):
        return value[n % len(value)] if isinstance(value, list) else value

    def check_with(options: CheckOptions):
        if seen is not None:
            seen.append(options)
        if raising and options.model in raising:
            raise RuntimeError(raising[options.model])
        table = {**TUNING, **(scores or {}).get(options.model, {})}

        def check(answer, chunk_ids, place_text):
            with lock:
                n = counts[(options.model, answer)]
                counts[(options.model, answer)] += 1
            took = pick((seconds or {}).get(options.model, 0.5), n)
            if options.model in failing and V_OK in answer:
                return {"status": "failed", "claims": [], "calls": 3, "seconds": took}
            claims = []
            for stretch in claim_check.stretches(answer):
                if stretch.text in (dropping or {}).get(options.model, ()):
                    continue
                if stretch.chunk_ids:
                    backed = pick(table.get(stretch.text, 1.0), n) >= options.supported_at
                    claims.append({"text": stretch.text, "verdict": "supported" if backed else "unsupported",
                                   "chunk_ids": list(stretch.chunk_ids)})
                elif pick(table.get(stretch.text, 0.0), n) >= options.needs_source_at:
                    claims.append({"text": stretch.text, "verdict": "uncited", "chunk_ids": []})
            return {"status": "checked", "claims": claims, "calls": 3, "seconds": took}
        return check
    return check_with


def compared(scores=None, candidates=None, cases=(), **check) -> dict:
    """The comparison on compare_reference() with Jev scored as JEV_VALIDATION unless `scores` says otherwise."""
    scores = {JEV: JEV_VALIDATION, **(scores or {})}
    return claim_referee.compare(compare_reference(), list(cases), model_checks(scores, **check),
                                 candidates=candidates or {"Alfa": ALFA}, grid=GRID, runs=2, workers=1)


def thresholds(result: dict, name: str = "Alfa") -> tuple:
    tuning = result["candidates"][name]["tuning"]
    return tuning["supported_at"], tuning["needs_source_at"]


def validation(result: dict, name: str = "Alfa") -> dict:
    return result["candidates"][name]["validation"]


# --- the decision model in the check's settings ----------------------------------------------------------------------

def asking(models: list, fake: FakeJev):
    """The claim check's decision model call, scripted by `fake`, recording the model each call asks."""
    def ask(state, questions, *, model, **kwargs):
        models.append(model)
        return fake(state, questions)
    return ask


def test_the_decision_model_call_sends_the_model_it_is_given(monkeypatch):
    """ask_decision_model asks the model passed to it."""
    import llm

    sent = {}

    class Response:
        status_code = 200

        def raise_for_status(self):
            return None

        def json(self):
            return {"answers": {}}

    def post(url, json, headers, timeout):
        sent.update(json)
        return Response()

    monkeypatch.setenv("OPENROUTER_KEY", "sk-or-test")
    monkeypatch.delenv("DECISION_MODEL", raising=False)
    monkeypatch.setattr(llm.httpx, "post", post)
    llm.ask_decision_model({}, {}, model=ALFA)
    assert sent["model"] == ALFA


def test_no_environment_variable_chooses_the_decision_model(monkeypatch):
    """DECISION_MODEL in the environment no longer overrides the model a call is given."""
    import llm

    sent = {}

    class Response:
        status_code = 200

        def raise_for_status(self):
            return None

        def json(self):
            return {"answers": {}}

    def post(url, json, headers, timeout):
        sent.update(json)
        return Response()

    monkeypatch.setenv("OPENROUTER_KEY", "sk-or-test")
    monkeypatch.setenv("DECISION_MODEL", BETA)
    monkeypatch.setattr(llm.httpx, "post", post)
    llm.ask_decision_model({}, {}, model=ALFA)
    assert sent["model"] == ALFA


def test_a_model_the_provider_does_not_serve_raises_with_the_providers_error(monkeypatch):
    """The provider's error text about a model it does not serve is kept in the raised exception."""
    import httpx

    import llm

    def post(url, json, headers, timeout):
        return httpx.Response(404, json={"error": {"message": "No endpoints found for m/nowhere"}},
                              request=httpx.Request("POST", url))

    monkeypatch.setenv("OPENROUTER_KEY", "sk-or-test")
    monkeypatch.setattr(llm.httpx, "post", post)
    with pytest.raises(httpx.HTTPError, match="No endpoints found for m/nowhere"):
        llm.ask_decision_model({}, {}, model="m/nowhere")


def test_the_claim_check_asks_the_model_its_options_name(monkeypatch):
    """Every decision model call of a check asks CheckOptions.model."""
    models: list = []
    monkeypatch.setattr(claim_check, "ask_decision_model", asking(models, FakeJev(supported={HOUSE: 0.9})))
    check_claims(f"{HOUSE} [c:{A}]. {FEE}.", get_chunk, options=CheckOptions(model=BETA))
    assert models and set(models) == {BETA}


def test_the_live_check_asks_the_default_model_of_its_options(monkeypatch):
    """The chat's check (no options given) asks the model CheckOptions defaults to, the live one."""
    models: list = []
    monkeypatch.setattr(claim_check, "ask_decision_model", asking(models, FakeJev(supported={HOUSE: 0.9})))
    check_claims(f"{HOUSE} [c:{A}]. {FEE}.", get_chunk)
    assert models and set(models) == {CheckOptions().model}


def test_a_lower_needs_source_threshold_flags_an_uncited_sentence_the_default_leaves(monkeypatch):
    """An uncited sentence the model gives 0.4 to need a source is flagged at needs_source_at 0.3."""
    models: list = []
    fake = FakeJev(supported={HOUSE: 0.9}, needs_source={FEE: 0.4})
    monkeypatch.setattr(claim_check, "ask_decision_model", asking(models, fake))
    result = check_claims(f"{HOUSE} [c:{A}]. {FEE}.", get_chunk, options=CheckOptions(needs_source_at=0.3))
    assert [claim.verdict for claim in result.claims if claim.text == FEE] == ["uncited"]


def test_a_higher_needs_source_threshold_leaves_an_uncited_sentence_unflagged(monkeypatch):
    """An uncited sentence the model gives 0.6 to need a source is not flagged at needs_source_at 0.7."""
    models: list = []
    fake = FakeJev(supported={HOUSE: 0.9}, needs_source={FEE: 0.6})
    monkeypatch.setattr(claim_check, "ask_decision_model", asking(models, fake))
    result = check_claims(f"{HOUSE} [c:{A}]. {FEE}.", get_chunk, options=CheckOptions(needs_source_at=0.7))
    assert result.status == "checked" and [claim.text for claim in result.claims] == [HOUSE]


# --- the measure: real errors and false flags ------------------------------------------------------------------------

FLAG_JEV_MISS = {V_ERR: "supported", V_ERR2: "unsupported", V_NEED: "uncited"}  # 2 of the 3 validation errors


def measured_on_compare_reference(verdicts, cases=(), **check) -> dict:
    return claim_referee.measure(compare_reference(), list(cases), scripted_check(verdicts, **check), workers=1)


def test_the_measure_counts_agreed_unbacked_claims_and_needed_sentences_as_real_errors():
    """Both referees' "no" / "partly" claims and needed uncited sentences are the real errors; flagged ones are caught."""
    caught = measured_on_compare_reference(FLAG_JEV_MISS)["validation"]["caught"]
    assert (caught["errors"], caught["caught"]) == (3, 2) and caught["share"] == pytest.approx(2 / 3)


def test_the_measure_counts_flagged_agreed_passes_as_false_flags():
    """A claim both referees call backed, flagged by the check, is a false flag among what should pass."""
    flags = measured_on_compare_reference({**FLAG_JEV_MISS, V_OK: "unsupported"})["validation"]["false_flags"]
    assert (flags["passes"], flags["flagged"], flags["share"]) == (4, 1, 0.25)


def test_the_measure_leaves_a_disputed_stretch_out_of_errors_and_passes():
    """A stretch the referees dispute is neither a real error nor something that should pass."""
    reference = compare_reference()
    # first in the answer: after the uncited sentences closing it, the stretch would take them in
    reference["rows"][1]["items"].insert(0, labelled("Bygglov behövs för en altan", [H], referee=YES, second=NO))
    reference["rows"][1]["answer"] = f"Bygglov behövs för en altan [c:{H}]. " + reference["rows"][1]["answer"]
    result = claim_referee.measure(reference, [], scripted_check(FLAG_JEV_MISS), workers=1)["validation"]
    assert (result["caught"]["errors"], result["false_flags"]["passes"]) == (3, 4)


def test_the_measure_counts_changed_known_answer_cases_as_real_errors():
    """A number-changed known-answer case is a real error, caught when the check flags it."""
    cases = [known("number", WRONG, "flagged")]
    caught = measured_on_compare_reference({**FLAG_JEV_MISS, WRONG: "unsupported"}, cases)["validation"]["caught"]
    assert (caught["errors"], caught["caught"]) == (4, 3)


def test_the_measure_counts_an_untouched_known_answer_case_as_something_to_pass():
    """An untouched known-answer case the check flags is a false flag."""
    untouched = "Ett nytt hus kräver alltid bygglov"
    cases = [known("untouched", untouched, "passed")]
    flags = measured_on_compare_reference({**FLAG_JEV_MISS, untouched: "unsupported"}, cases)["validation"]["false_flags"]
    assert (flags["passes"], flags["flagged"]) == (5, 1)


def test_the_measure_lists_each_missed_real_error_with_its_kind():
    """A real error the check did not flag is listed in "missed" with its kind and text."""
    missed = measured_on_compare_reference(FLAG_JEV_MISS)["validation"]["missed"]
    assert missed == [{"id": "norby:general", "kind": "cited", "text": V_ERR}]


def test_the_measure_counts_the_answers_whose_check_failed():
    """An answer whose whole check failed is counted in "failed"."""
    def failing(answer, seen, place_text):
        return {"status": "failed", "claims": [], "calls": 3, "seconds": 0.5}
    assert claim_referee.measure(compare_reference(), [], failing, workers=1)["validation"]["failed"] == 1


# --- the comparison: which models, which thresholds ------------------------------------------------------------------

def test_by_default_the_four_named_decision_models_are_compared():
    """Without candidates given, Jev 1.14, d1.3-ultra, GPT-6 Luna Decisions and Solar Decide Flash are compared."""
    result = claim_referee.compare(compare_reference(), [], model_checks({JEV: JEV_VALIDATION}), grid=GRID, runs=2,
                                   workers=1)
    assert set(result["candidates"]) == {"Jev 1.14", "d1.3-ultra", "GPT-6 Luna Decisions", "Solar Decide Flash"}


def test_jev_is_among_the_candidates_under_its_live_model_id():
    """The candidate Jev 1.14 is the model the live check asks."""
    result = claim_referee.compare(compare_reference(), [], model_checks({JEV: JEV_VALIDATION}), grid=GRID, runs=2,
                                   workers=1)
    assert result["candidates"]["Jev 1.14"]["model"] == JEV


def test_each_candidate_is_measured_with_its_own_model():
    """The checks measured for a candidate ask that candidate's model."""
    seen: list = []
    compared({ALFA: ALL_CAUGHT}, seen=seen)
    assert ALFA in {options.model for options in seen}


def test_the_thresholds_are_the_most_lenient_that_catch_every_real_error_on_tuning():
    """On tuning, the pair taken catches every real error with the fewest false flags."""
    assert thresholds(compared({ALFA: ALL_CAUGHT})) == (0.7, 0.5)


def test_thresholds_catching_every_tuning_error_are_marked_so():
    """The chosen pair is marked as catching every real error of tuning."""
    assert compared({ALFA: ALL_CAUGHT})["candidates"]["Alfa"]["tuning"]["every_error"] is True


def test_a_tie_between_threshold_pairs_goes_to_the_more_lenient_one():
    """Two support thresholds equally good on tuning: the lower one is taken."""
    result = claim_referee.compare(compare_reference(), [], model_checks({JEV: JEV_VALIDATION, ALFA: ALL_CAUGHT}),
                                   candidates={"Alfa": ALFA}, grid=(0.3, 0.65, 0.7), runs=2, workers=1)
    assert thresholds(result)[0] == 0.65


def test_with_no_pair_catching_every_tuning_error_the_highest_caught_share_is_taken():
    """A tuning error no threshold catches: the pair catching the rest with the fewest false flags is taken."""
    result = compared({ALFA: {**ALL_CAUGHT, T_ERR: 0.99}})
    assert thresholds(result) == (0.3, 0.5)


def test_thresholds_missing_a_tuning_error_are_marked_so():
    """A pair that could not catch every tuning error is marked so."""
    result = compared({ALFA: {**ALL_CAUGHT, T_ERR: 0.99}})
    assert result["candidates"]["Alfa"]["tuning"]["every_error"] is False


def test_the_thresholds_are_found_on_tuning_only():
    """Validation stretches never move the thresholds: a validation pass at 0.65 does not pull supported_at down."""
    assert thresholds(compared({ALFA: {**ALL_CAUGHT, V_OK: 0.65}})) == (0.7, 0.5)


# --- the comparison: two validation runs, the worse kept --------------------------------------------------------------

def test_validation_keeps_the_lower_caught_share_of_two_runs():
    """A model that catches V_ERR in one validation run only is scored as missing it."""
    result = compared({ALFA: {**ALL_CAUGHT, V_ERR: [0.6, 0.9]}})
    assert validation(result)["caught"]["share"] == pytest.approx(2 / 3)


def test_validation_lists_a_real_error_missed_in_either_run():
    """A real error missed in one of the two runs is listed as missed."""
    result = compared({ALFA: {**ALL_CAUGHT, V_ERR: [0.6, 0.9]}})
    assert V_ERR in [entry["text"] for entry in validation(result)["missed"]]


def test_validation_keeps_the_higher_false_flag_share_of_two_runs():
    """A model that flags a pass in one validation run only is scored as flagging it."""
    result = compared({ALFA: {**ALL_CAUGHT, V_OK: [0.9, 0.6]}})
    assert validation(result)["false_flags"]["share"] == 0.25


def test_validation_keeps_the_slower_run():
    """The median seconds per answer is that of the slower validation run."""
    result = compared({ALFA: ALL_CAUGHT}, seconds={ALFA: [0.5, 1.5]})
    assert validation(result)["seconds"]["median"] == 1.5


def test_the_baseline_is_the_live_check():
    """The baseline is measured with CheckOptions() as it is: Jev at today's thresholds."""
    assert compared({ALFA: ALL_CAUGHT})["baseline"]["options"] == asdict(CheckOptions())


def test_the_baseline_is_measured_in_the_same_run():
    """The baseline's caught share is what Jev at today's thresholds catches in this run."""
    result = compared({ALFA: ALL_CAUGHT})
    assert result["baseline"]["validation"]["caught"]["share"] == pytest.approx(2 / 3)


# --- the comparison: who wins ----------------------------------------------------------------------------------------

def test_a_candidate_catching_more_real_errors_than_the_baseline_wins():
    """Catching all three validation errors where the baseline catches two wins."""
    assert compared({ALFA: ALL_CAUGHT})["winner"] == "Alfa"


def test_a_candidate_with_the_same_caught_share_and_fewer_false_flags_wins():
    """The baseline's caught share with no false flag, where the baseline flags one pass, wins."""
    result = compared({JEV: {**JEV_VALIDATION, V_OK: 0.4}, ALFA: {**ALL_CAUGHT, V_ERR: 0.9}})
    assert result["winner"] == "Alfa"


def test_a_candidate_with_the_same_caught_share_and_as_many_false_flags_does_not_win():
    """Doing exactly as well as the baseline is no win."""
    result = compared({ALFA: {**ALL_CAUGHT, V_ERR: 0.9}})
    assert (result["winner"], result["candidates"]["Alfa"]["why"]) == (None, ["not_better"])


def test_a_candidate_catching_less_does_not_win_on_fewer_false_flags():
    """Fewer false flags never make up for a missed real error."""
    result = compared({JEV: {**JEV_VALIDATION, V_OK: 0.4}, ALFA: {**ALL_CAUGHT, V_ERR: 0.9, V_ERR2: 0.9}})
    assert result["winner"] is None


def test_among_winners_the_higher_caught_share_is_picked():
    """Two candidates beat the baseline: the one catching more wins, even with a false flag more."""
    result = compared({JEV: {**JEV_VALIDATION, V_ERR2: 0.6}, ALFA: {**ALL_CAUGHT, V_OK: 0.6},
                       BETA: {**ALL_CAUGHT, V_ERR: 0.9}}, candidates={"Beta": BETA, "Alfa": ALFA})
    assert result["winner"] == "Alfa"


def test_among_winners_with_the_same_caught_share_fewer_false_flags_is_picked():
    """Two candidates catching as much: the one with fewer false flags wins."""
    result = compared({ALFA: {**ALL_CAUGHT, V_OK: 0.6}, BETA: ALL_CAUGHT}, candidates={"Alfa": ALFA, "Beta": BETA})
    assert result["winner"] == "Beta"


def test_the_options_to_make_live_are_the_winners_model_and_thresholds():
    """The result's options are the winner's model with its tuned thresholds."""
    options = compared({ALFA: ALL_CAUGHT})["options"]
    assert (options["model"], options["supported_at"], options["needs_source_at"]) == (ALFA, 0.7, 0.5)


def test_a_candidate_flagging_more_than_a_quarter_of_what_should_pass_cannot_win():
    """Flagging two of the four passes rules a candidate out, however much it catches."""
    result = compared({ALFA: {**ALL_CAUGHT, V_OK: 0.6, V_OK2: 0.6}})
    assert result["winner"] is None and "false_flags" in result["candidates"]["Alfa"]["why"]


def test_a_candidate_flagging_exactly_a_quarter_of_what_should_pass_can_win():
    """One of four passes flagged is within the limit."""
    assert compared({ALFA: {**ALL_CAUGHT, V_OK: 0.6}})["winner"] == "Alfa"


def test_a_candidate_slower_than_two_seconds_median_cannot_win():
    """A median over 2 s per answer on validation rules a candidate out."""
    result = compared({ALFA: ALL_CAUGHT}, seconds={ALFA: 2.5})
    assert result["winner"] is None and "slow" in result["candidates"]["Alfa"]["why"]


def test_a_candidate_need_not_catch_every_real_error_to_win():
    """No candidate catches all validation errors: the one beating the baseline still wins."""
    result = compared({JEV: {**JEV_VALIDATION, V_ERR2: 0.6}, ALFA: {**ALL_CAUGHT, V_ERR: 0.9}})
    assert result["winner"] == "Alfa"


def test_agreement_never_decides_who_wins():
    """A candidate catching more real errors wins though its agreement with the referees is lower: it catches a
    number-changed case (outside the agreement) and flags a pass (inside it) where the baseline does neither."""
    result = compared({JEV: {**JEV_VALIDATION, WRONG: 0.9}, ALFA: {**ALL_CAUGHT, V_ERR: 0.9, V_OK: 0.6, WRONG: 0.6}},
                      cases=[known("number", WRONG, "flagged")])
    assert result["winner"] == "Alfa"


def test_with_no_candidate_beating_the_baseline_nothing_is_made_live():
    """No winner: no options to make live."""
    result = compared({ALFA: JEV_VALIDATION | {V_ERR: 0.9}})
    assert (result["winner"], result["options"]) == (None, None)


def test_a_candidate_whose_check_failed_counts_its_failed_answers():
    """A candidate's validation answer whose check failed is counted on its row."""
    assert validation(compared({ALFA: ALL_CAUGHT}, failing={ALFA}))["failed"] == 1


def test_a_candidate_whose_check_failed_cannot_win():
    """A failed answer rules a candidate out."""
    result = compared({ALFA: ALL_CAUGHT}, failing={ALFA})
    assert result["winner"] is None and "not_checked" in result["candidates"]["Alfa"]["why"]


def test_a_candidate_whose_call_left_a_claim_unjudged_cannot_win():
    """A claim a failed call left out rules a candidate out, though it caught everything it judged."""
    result = compared({ALFA: ALL_CAUGHT}, dropping={ALFA: [V_ERR]})
    assert result["winner"] is None and "not_checked" in result["candidates"]["Alfa"]["why"]


def test_a_model_the_provider_does_not_serve_stops_with_its_error():
    """A candidate whose model is not served carries the provider's error."""
    result = compared({ALFA: ALL_CAUGHT}, candidates={"Beta": BETA, "Alfa": ALFA},
                      raising={BETA: "No endpoints found for m/beta"})
    assert "No endpoints found for m/beta" in result["candidates"]["Beta"]["error"]


def test_a_model_the_provider_does_not_serve_cannot_win():
    """A stopped candidate's only reason is its error."""
    result = compared({BETA: ALL_CAUGHT}, candidates={"Beta": BETA}, raising={BETA: "No endpoints found for m/beta"})
    assert (result["winner"], result["candidates"]["Beta"]["why"]) == (None, ["error"])


def test_the_other_candidates_are_measured_after_one_is_stopped():
    """A stopped candidate does not stop the comparison: the next one is measured and can win."""
    result = compared({ALFA: ALL_CAUGHT}, candidates={"Beta": BETA, "Alfa": ALFA},
                      raising={BETA: "No endpoints found for m/beta"})
    assert result["winner"] == "Alfa"


def test_the_comparison_leaves_the_reference_and_the_cases_as_they_were():
    """A comparison changes neither the reference nor the cases."""
    reference, cases = compare_reference(), [known("number", WRONG, "flagged")]
    before = (copy.deepcopy(reference), copy.deepcopy(cases))
    claim_referee.compare(reference, cases, model_checks({JEV: JEV_VALIDATION, ALFA: ALL_CAUGHT}),
                          candidates={"Alfa": ALFA}, grid=GRID, runs=2, workers=1)
    assert (reference, cases) == before


# --- the report -------------------------------------------------------------------------------------------------------

def report(*args, **kwargs) -> str:
    return claim_referee.compare_report(compared(*args, **kwargs))


def row_of(text: str, name: str) -> str:
    return next(line for line in text.splitlines() if line.startswith(f"| {name} |"))


def test_the_report_has_a_row_for_the_current_check_and_each_candidate():
    """The current check and every candidate are in the report."""
    text = report({ALFA: ALL_CAUGHT, BETA: ALL_CAUGHT}, candidates={"Alfa": ALFA, "Beta": BETA})
    assert all(name in text for name in ("current check", "Alfa", "Beta"))


def test_the_report_shows_each_runs_own_numbers_side_by_side():
    """Each run's validation row carries its own caught share: 2 of 3 for the current check, 3 of 3 for Alfa."""
    text = report({ALFA: ALL_CAUGHT})
    assert ("(2/3)" in row_of(text, "current check"), "(3/3)" in row_of(text, "Alfa")) == (True, True)


def test_the_report_ends_by_naming_the_winner_to_make_live():
    """The last line names the winner with its model and thresholds."""
    last = report({ALFA: ALL_CAUGHT}).strip().splitlines()[-1]
    assert last == "Make live: Alfa (m/alfa, supported_at=0.7, needs_source_at=0.5), as the CheckOptions default."


def test_the_report_ends_saying_the_live_check_stays_when_none_wins():
    """Without a winner, the last line says the live check stays as it is."""
    last = report({ALFA: JEV_VALIDATION | {V_ERR: 0.9}}).strip().splitlines()[-1]
    assert last == "No candidate beats the current check: the live check stays as it is."


def test_the_report_lists_every_real_error_still_missed():
    """A real error the winner still misses is listed after the "Real errors still missed" heading."""
    text = report({JEV: {**JEV_VALIDATION, V_ERR2: 0.6}, ALFA: {**ALL_CAUGHT, V_ERR: 0.9}})
    assert V_ERR in text.split("Real errors still missed", 1)[1]


def test_the_report_shows_a_stopped_candidates_error():
    """A candidate stopped by the provider shows the provider's error."""
    text = report({ALFA: ALL_CAUGHT}, candidates={"Beta": BETA, "Alfa": ALFA},
                  raising={BETA: "No endpoints found for m/beta"})
    assert "No endpoints found for m/beta" in text


def test_the_report_warns_that_a_luna_candidates_agreement_may_be_flattered():
    """A candidate of the second referee's family gets a line saying its agreement may be flattered."""
    luna = "openai/gpt-6-luna-decisions"
    text = report({luna: ALL_CAUGHT}, candidates={"GPT-6 Luna Decisions": luna})
    assert any("GPT-6 Luna Decisions" in line and "flattered" in line for line in text.splitlines())

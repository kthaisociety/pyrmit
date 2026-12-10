"""Unit tests for agentic.uppsala_study: the Uppsala case study, with a fake agent, judge, claim check and corpus."""
from types import SimpleNamespace

from agentic import agent, uppsala_study
from agentic.agent import AgentRun, AskedQuestion
from agentic.claim_check import Claim, ClaimCheck

PIN = {"lat": 59.82, "lon": 17.61, "label": "Eksoppsvägen 37, Uppsala"}
PINNED = {"id": "norby", "task": "explain", "kommun": ["0380"], "question": "Vad får jag bygga?",
          "question_address": "Vad får jag bygga på Eksoppsvägen 37 i Uppsala?", "pin": PIN,
          "key_points": ["Names the plan."], "evidence": []}
PLAIN = {"id": "fees", "task": "explain", "kommun": ["0380"], "question": "What does a förhandsbesked cost?",
         "key_points": ["25 300 kr."], "evidence": []}
PROFILE = {"point": {"lat": PIN["lat"], "lon": PIN["lon"]}, "covered": False}  # the smallest profile place_context reads


def test_a_pinned_case_is_asked_with_the_pin_and_with_the_address_typed():
    assert uppsala_study.conditions(PINNED) == ["pin", "address"]
    assert uppsala_study.conditions(PLAIN) == ["plain"]
    assert uppsala_study.jobs([PINNED, PLAIN], repeats=2) == [
        ("norby", "pin", 0), ("norby", "address", 0), ("fees", "plain", 0),
        ("norby", "pin", 1), ("norby", "address", 1), ("fees", "plain", 1)]


def test_the_pin_puts_the_place_before_the_question_and_without_it_the_no_pin_hint():
    typed, question, place = uppsala_study.prompt_for(PINNED, "pin", lambda lat, lon: PROFILE)
    assert typed == "Vad får jag bygga?"
    assert place and question.startswith(place) and question.rstrip().endswith("Vad får jag bygga?")
    typed, question, place = uppsala_study.prompt_for(PINNED, "address", lambda lat, lon: PROFILE)
    assert typed == PINNED["question_address"] and place is None
    assert "No place is pinned" in question


def test_the_single_format_ablation_drops_the_mode_formats_and_keeps_the_grounding_rules():
    prompt = uppsala_study.single_format_prompt()
    assert "**Answer:** [**Svar:**]" in prompt
    assert "**Verdict:** [**Bedömning:**] one of Feasible" not in prompt  # the verdict format is gone
    assert "**Options:**" not in prompt and "**What could block it:**" not in prompt
    assert "Grounding rules" in prompt and "Citations:" in prompt and agent.ASK_GUIDE in prompt
    assert agent.SYSTEM_PROMPT != prompt  # the module's prompt is left as it is


def test_the_hybrid_keeps_the_mode_guide_and_shares_one_format():
    prompt = uppsala_study.hybrid_format_prompt()
    assert agent.MODES_GUIDE in prompt  # the modes still steer the exploration
    assert uppsala_study.HYBRID_FORMAT in prompt and "**Options:**" not in prompt
    assert "Grounding rules" in prompt and uppsala_study.CITE_ONLY_SOURCE not in prompt
    cited = uppsala_study.hybrid_format_prompt(cite_only_source=True)
    assert cited.index(uppsala_study.CITE_ONLY_SOURCE) < cited.index("Citations:")
    assert uppsala_study.VARIANTS["live"]() is None
    assert set(uppsala_study.VARIANTS) == {"live", "modes", "single", "hybrid", "hybrid-cite", "hybrid-cite-v2"}
    assert "**Key rules and constraints:**" in uppsala_study.VARIANTS["hybrid-cite-v2"]()


def test_the_live_format_is_the_shared_format_with_english_headings_and_modes_is_the_old_one():
    """The agent answers in the shared format of hybrid-cite-v2 since the study, its headings in English only, written
    in the answer language (#142); the "modes" variant still runs the four mode formats."""
    assert "one shared format whatever the mode" in agent.ANSWER_FORMAT and "[**" not in agent.ANSWER_FORMAT
    for heading in ("**Verdict:**", "**Answer:**", "**Key rules and constraints:**", "**Process and next steps:**",
                    "**Questions for you:**", "**Uncertainties:**"):
        assert heading in agent.ANSWER_FORMAT and heading in uppsala_study.SHARED_FORMAT
    assert uppsala_study.CITE_ONLY_SOURCE.strip() in agent.ANSWER_FORMAT
    old = uppsala_study.VARIANTS["modes"]()
    assert "**Options:**" in old and "**Your project as understood:**" in old
    assert agent.MODES_GUIDE in old and "Grounding rules" in old
    assert "**Options:**" not in agent.SYSTEM_PROMPT


def test_the_hosted_dev_set_holds_only_hosted_kommuner_and_unique_cases():
    cases = uppsala_study.hosted_dev_cases()
    ids = [case["id"] for case in cases]
    assert len(ids) == len(set(ids))
    assert all(set(case["kommun"]) <= {"0115", "0180", "0380"} for case in cases)
    assert set(ids) >= {case["id"] for case in uppsala_study.load_cases()}
    assert not any("expect" in case for case in cases)  # the missing-info cases run as plain explain questions


def _bench(run: AgentRun, calls: list):
    def grade(case, answer, tools, judge_model, seen, place):
        calls.append(("grade", case["id"], place))
        return {"task": case["task"], "points": 0.75, "judge_cost": 0.001, "comment": "fine"}

    def claims(run_, tools, place):
        calls.append(("claims", place))
        return {"claim_check": "checked", "claims_checked": 2, "claims_supported": 1, "claims_unsupported": 1,
                "claims_uncited": 0, "claim_support": 0.5,
                "claim_list": [{"text": "a", "verdict": "supported"}, {"text": "b", "verdict": "unsupported"}]}

    return uppsala_study.ModesBench([PINNED, PLAIN], run_agent=lambda *a, **k: run, tools=SimpleNamespace(),
                                    profile_of=lambda lat, lon: PROFILE, grade=grade, claim_support=claims)


def test_a_pinned_answer_is_graded_and_claim_checked_with_the_place_data(monkeypatch):
    monkeypatch.setattr(uppsala_study.ModesBench, "_law_text", lambda self: None)
    calls: list = []
    run = AgentRun(answer="**Svar:** Detaljplan 0380-P90/6 gäller.", mode="explain", seconds=12.0,
                   usage={"input_tokens": 1, "output_tokens": 1, "reasoning_tokens": 0, "cost": 0.004})
    row = _bench(run, calls).run_one(("norby", "pin", 0))
    assert row["mode_ok"] is True and row["points"] == 0.75 and row["claim_support"] == 0.5
    assert row["place_text"]
    assert calls == [("grade", "norby", row["place_text"]),  # the judge sees the place data
                     ("claims", row["place_text"])]  # and so does the claim check


def test_a_question_card_is_recorded_but_not_graded(monkeypatch):
    monkeypatch.setattr(uppsala_study.ModesBench, "_law_text", lambda self: None)
    calls: list = []
    run = AgentRun(answer="Which property is it?", questions=[AskedQuestion(question="Which property is it?")],
                   offer_pin=True, usage={"input_tokens": 1, "output_tokens": 1, "reasoning_tokens": 0, "cost": 0.002})
    row = _bench(run, calls).run_one(("norby", "address", 0))
    assert row["asked"] is True and row["offer_pin"] is True and row["answer"] == ""
    assert row.get("points") is None and row["mode_ok"] is None and calls == []


def test_the_budget_stops_new_answers(monkeypatch):
    monkeypatch.setattr(uppsala_study.ModesBench, "_law_text", lambda self: None)
    bench = _bench(AgentRun(answer="x"), [])
    bench.spent = bench.max_cost
    assert bench.run_one(("fees", "plain", 0)) is None


def test_claim_agreement_compares_the_two_models_stretch_by_stretch():
    rows = [{"claim_list": [{"verdict": "supported"}, {"verdict": "unsupported"}, {"verdict": "uncited"}],
             "claim_compare": {"m": ["supported", "supported", "uncited"]}},
            {"claim_list": [{"verdict": "supported"}], "claim_compare": {"m": None}},  # the other check failed
            {"claim_list": [{"verdict": "supported"}]}]  # not compared
    assert uppsala_study.claim_agreement(rows, "m") == {
        "claims": 3, "agree": 0.667, "both_supported": 1, "only_study_supported": 0, "only_other_supported": 1,
        "both_flagged": 1, "other_support": 0.667}
    assert uppsala_study.claim_agreement(rows[2:], "m") is None


def test_recheck_stores_the_other_models_verdicts_per_stretch(monkeypatch):
    rows = [{"answer": "A [c:aaaaaaaaaaaaaaaa].", "claim_check": "checked", "seen": [], "place_text": None},
            {"answer": "", "claim_check": None}]

    models = []

    def check(answer, get_chunk, place, options):
        models.append(options.model)
        return ClaimCheck(status="checked", claims=[Claim(text="A", chunk_ids=["aaaaaaaaaaaaaaaa"], verdict="supported")])

    uppsala_study.recheck_claims(rows, SimpleNamespace(get_chunk=lambda chunk_id: None), "typesafe/jev-1.14", check=check)
    assert rows[0]["claim_compare"] == {"typesafe/jev-1.14": ["supported"]}
    assert "claim_compare" not in rows[1]
    assert models == ["typesafe/jev-1.14"]


def test_formats_are_compared_on_the_questions_both_answered():
    def row(case, points, repeat=0, claims=0.5):
        return {"case": case, "condition": "plain", "task": "explain", "repeat": repeat, "answer": "x",
                "points": points, "claim_support": claims}
    base = [row("a", 0.5), row("a", 0.7, 1), row("b", 0.4), row("only-base", 0.0)]
    hybrid = [row("a", 0.8, claims=0.9), row("b", 0.6, claims=0.7)]
    diff = uppsala_study.paired_difference(hybrid, base)
    assert (diff["pairs"], diff["mean"], diff["base"], diff["diff"]) == (2, 0.7, 0.5, 0.2)  # a: 0.8 vs 0.6, b: 0.6 vs 0.4
    assert diff["low"] <= diff["diff"] <= diff["high"]
    comparison = uppsala_study.format_comparison({"modes": base, "hybrid": hybrid})
    assert comparison["modes"]["points_vs_base"] is None
    assert comparison["hybrid"]["claims_vs_base"]["diff"] == 0.3
    assert uppsala_study.paired_difference([], base) is None


def test_plan_coverage_counts_plans_with_documents_text_and_plankarta_per_decade():
    plans = [{"Aktbeteckning": "A", "LagaKraftDatum": "19661004"}, {"Aktbeteckning": "B", "LagaKraftDatum": "20230101"},
             {"Aktbeteckning": "C", "LagaKraftDatum": "20240501"}]
    links = [{"key": "A", "doc_id": "pdf:1", "role": "plankarta", "level": "link"},
             {"key": "A", "doc_id": "pdf:2", "role": "planbeskrivning", "level": "link"},
             {"key": "B", "doc_id": "pdf:3", "role": "plankarta", "level": "akt"}]
    out = uppsala_study.plan_coverage(plans, links, {"pdf:1": 4, "pdf:2": 9}, ocr_docs={"pdf:1"})
    assert (out["plans"], out["with_documents"], out["with_plankarta"], out["with_planbeskrivning"], out["readable"]) == (3, 2, 2, 1, 1)
    assert (out["documents"], out["documents_readable"], out["documents_ocr"]) == (3, 2, 1)
    assert out["by_decade"] == {"2020s": {"plans": 2, "with_documents": 1, "readable": 0},
                                "before 1970": {"plans": 1, "with_documents": 1, "readable": 1}}
    assert out["levels"] == {"link": 1, "akt": 1}


def test_guidance_coverage_finds_topics_by_title():
    out = uppsala_study.guidance_coverage([("bygglov", "Förhandsbesked - Uppsala kommun"), ("taxa", "Avgifter för bygglov och anmälan")],
                                          {"Förhandsbesked": r"förhandsbesked", "Planbesked": r"planbesked"})
    assert out == [{"topic": "Förhandsbesked", "documents": 1, "examples": ["Förhandsbesked - Uppsala kommun"]},
                   {"topic": "Planbesked", "documents": 0, "examples": []}]


def test_the_summary_reports_modes_ablation_and_cases():
    def row(case, task, mode, points, variant="modes", condition="plain"):
        return {"case": case, "task": task, "condition": condition, "repeat": 0, "variant": variant, "answer": "x",
                "mode": mode, "mode_ok": mode == task, "points": points, "cost": 0.01, "seconds": 30,
                "claim_check": "checked", "claims_checked": 2, "claims_supported": 2, "claims_unsupported": 0,
                "claims_uncited": 0, "claim_list": [{"text": "a", "verdict": "supported"}] * 2}
    cases = [PLAIN | {"id": "e1"}, PLAIN | {"id": "p1", "task": "propose", "anchors": [{"name": "Gunsta"}]}]
    modes = {"rows": [row("e1", "explain", "explain", 0.8), row("p1", "propose", "explain", 0.4)], "spent": 0.02,
             "agent": {"model": "openai/gpt-6-luna"}, "judge": "j", "claim_model": "liquid/d1.3-ultra", "path": "x/m.json"}
    single = {"rows": [row("e1", "explain", "explain", 0.6, "single")], "spent": 0.01, "path": "x/s.json"}
    study = uppsala_study.build_summary(cases, modes, single, None, {"plans": {}}, [{"title": "t", "text": "x"}], 0.5)
    assert study["modes"]["by_task"]["explain"]["points"] == 0.8 and study["modes"]["overall"]["mode_ok"] == 0.5
    assert study["modes"]["confusion"]["propose"] == {"explain": 1}
    assert study["modes"]["accepted"] == {"verdict": {}, "explain": {"explain": True}, "propose": {"explain": False}, "develop": {}}
    ablation = study["modes"]["ablation"]["by_task"]["explain"]
    assert ablation["modes"]["points"] == 0.8 and ablation["single"]["points"] == 0.6
    assert study["modes"]["ablation"]["overall"]["modes"]["answers"] == 1  # only the cases both variants ran
    assert study["claim_check"]["supported"] == 1.0 and study["claim_check"]["claims"] == 6
    assert [entry["id"] for entry in study["case_list"]] == ["e1", "p1"]
    assert study["case_list"][1]["anchors"] == ["Gunsta"] and study["setup"]["files"] == ["m.json", "s.json"]
    assert study["cost"]["total"] == 0.5 and study["findings"] == [{"title": "t", "text": "x"}]

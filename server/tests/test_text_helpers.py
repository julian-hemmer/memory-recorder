from datetime import datetime
from zoneinfo import ZoneInfo

from recorder.config import FewShot, SttCfg, config_dir, load_settings
from recorder.eval.labels import match_labels
from recorder.pipeline import classify, summarize
from recorder.pipeline.stt import Sentence, drop_reason
from recorder.retrieval import fts_query, rrf

PARIS = ZoneInfo("Europe/Paris")


def test_drop_reason():
    cfg = SttCfg(max_no_speech_prob=0.8, min_avg_logprob=-1.0, hallucination_blocklist=["sous-titres réalisés par"])
    assert drop_reason(Sentence(0, 1, "  "), cfg) == "empty"
    assert drop_reason(Sentence(0, 1, "bonjour", -0.2, 0.95), cfg) == "no_speech"
    assert drop_reason(Sentence(0, 1, "bonjour", -1.5, 0.1), cfg) == "low_logprob"
    assert drop_reason(Sentence(0, 1, "Sous-titres réalisés par la communauté", -0.2, 0.1), cfg) == "blocklist"
    assert drop_reason(Sentence(0, 1, "On se voit demain.", -0.2, 0.1), cfg) is None


def test_classify_prompt_and_message():
    s = load_settings({}, config_dir())
    cfg = s.llm.classify.model_copy(update={"few_shot": [FewShot(text="On boucle le budget", type="work")]})
    prompt = classify.render_prompt(cfg)
    assert prompt.startswith(s.llm.classify.prompt.strip()[:40]) and "On boucle le budget" in prompt
    params = classify.run_params(cfg)
    assert classify.prompt_hash("m", prompt, params) == classify.prompt_hash("m", prompt, dict(params))
    assert classify.prompt_hash("m", prompt, params) != classify.prompt_hash("m2", prompt, params)
    msg = classify.build_user_message("texte", "x" * 1000, datetime(2026, 12, 8, 14, 2, tzinfo=PARIS),
                                      {**params, "include_time_hint": True, "context_chars": 100})
    assert msg.startswith("Moment : mardi 14:02")
    assert "…" + "x" * 100 in msg and msg.endswith("Extrait à classer :\ntexte")


def test_parse_summary_events():
    raw = {"importance": 9, "summary": " ok ", "facts": ["a", " "], "events": [
        {"what": "réunion", "when_text": "15 h", "when_iso": "2026-12-08T15:00"},
        {"what": "dentiste", "when_text": "jeudi", "when_iso": "2026-12-10"},
        {"what": "plus tard", "when_text": "un jour", "when_iso": ""},
        {"what": "", "when_text": "", "when_iso": ""},
        {"what": "restaurant", "when_text": "samedi vingt heures", "when_iso": "2026-12-19T20:00:00+02:00"},
        {"what": "ciné", "when_text": "21 h", "when_iso": "2026-12-19T21:00Z"}]}
    s = summarize.parse_summary(raw, "Europe/Paris", 10)
    assert s.importance == 5 and s.summary == "ok" and s.facts == ["a"]
    assert [e.what for e in s.events] == ["réunion", "dentiste", "plus tard", "restaurant", "ciné"]
    assert s.events[0].when_at == datetime(2026, 12, 8, 15, 0, tzinfo=PARIS) and s.events[0].has_time
    assert s.events[1].has_time is False and s.events[2].when_at is None
    # the offset the model adds is ignored: the said time is local time
    assert s.events[3].when_at == datetime(2026, 12, 19, 20, 0, tzinfo=PARIS)
    assert s.events[4].when_at == datetime(2026, 12, 19, 21, 0, tzinfo=PARIS)


def test_search_helpers():
    assert fts_query("Qu'a dit Marc sur le budget ?") == "dit | marc | sur | budget"
    assert fts_query("à ?") is None
    assert [i for i, _ in rrf([[1, 2, 3], [3, 1]])] == [1, 3, 2]


def test_label_matching():
    old = [(0, 60, "work"), (60, 120, "personal")]
    new = [(10, 0, 55), (11, 58, 125), (12, 200, 260)]
    assert match_labels(old, new) == {10: "work", 11: "personal"}

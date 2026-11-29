"""StandingProvider — the box cannot assert compliance the board denies.

The guarantee under test: a row the public board publishes as in breach
(`amber`/`red`) suppresses a corpus answer on that obligation's subjects, and a
row the board could not compute (`no-data`) is reported as unknown, never as a
silent green. The committed fixture is the real demo standing file.
"""

import json
from datetime import datetime, timedelta, timezone

import pytest

from mitchella import AnswerKind, Query, SignalPlane, StandingProvider

FIXTURES = "tests/fixtures/uvularia"


def _row(**over):
    row = {
        "id": "ma-oml-meeting-notice",
        "state": "green",
        "satisfied_by": "2026-10-17-notice",
        "deadline": "2026-10-15",
        "published_at": "2026-10-03T00:00:00Z",
        "gap": -12,
    }
    row.update(over)
    return row


def _standing(tmp_path, rows):
    path = tmp_path / "standing.json"
    path.write_text(json.dumps(rows))
    return str(path)


# -- the breach becomes an incident on the obligation's subjects ----------

def test_red_row_is_an_incident_on_the_obligation_subjects(tmp_path):
    loc = _standing(tmp_path, [_row(id="ob-meeting", state="red")])
    provider = StandingProvider(loc, obligations={"ob-meeting": ["meeting", "notice"]})

    incidents, degraded = provider.fetch()
    assert degraded is None
    assert [i.status for i in incidents] == ["red"]
    assert incidents[0].subjects == ("meeting", "notice")
    assert incidents[0].source == "uvularia-standing"


def test_a_red_row_suppresses_a_corpus_answer_on_its_subjects(tmp_path, make_engine):
    """The headline: the model says "answered", the board says "in breach", and
    the board wins. This is the whole reason the provider exists."""
    loc = _standing(tmp_path, [_row(id="ob-meeting", state="red")])
    plane = SignalPlane([StandingProvider(loc, obligations={"ob-meeting": ["meeting"]})])
    engine = make_engine(plane)

    answer = engine.answer(Query(text="is our meeting notice posted on time?", surface="test"))
    assert answer.kind is AnswerKind.INCIDENT
    assert answer.incidents and answer.incidents[0].status == "red"


def test_a_breach_does_not_hijack_an_unrelated_question(tmp_path, make_engine):
    loc = _standing(tmp_path, [_row(id="ob-meeting", state="red")])
    plane = SignalPlane([StandingProvider(loc, obligations={"ob-meeting": ["meeting"]})])
    engine = make_engine(plane)

    answer = engine.answer(Query(text="how do I share a file on the LAN?", surface="test"))
    assert answer.kind is AnswerKind.ANSWERED
    assert answer.incidents == ()


def test_amber_is_a_breach_too(tmp_path):
    loc = _standing(tmp_path, [_row(id="ob-filing", state="amber")])
    incidents, _ = StandingProvider(loc, obligations={"ob-filing": ["filing"]}).fetch()
    assert [i.status for i in incidents] == ["amber"]


def test_green_rows_surface_nothing(tmp_path):
    loc = _standing(tmp_path, [_row(state="green"), _row(id="ob-other", state="green")])
    assert StandingProvider(loc).fetch() == ((), None)


# -- no-data is unknown, never a fake green -------------------------------

def test_a_no_data_row_degrades_rather_than_asserting_green(tmp_path):
    loc = _standing(tmp_path, [
        _row(id="ob-minutes", state="no-data",
             satisfied_by=None, deadline=None, published_at=None, gap=None),
    ])
    incidents, degraded = StandingProvider(loc).fetch()
    assert incidents == ()
    assert degraded and "ob-minutes" in degraded


def test_an_unrecognised_state_is_unknown_not_green(tmp_path):
    loc = _standing(tmp_path, [_row(id="ob-weird", state="chartreuse")])
    incidents, degraded = StandingProvider(loc).fetch()
    assert incidents == ()
    assert degraded and "ob-weird" in degraded


def test_an_unreachable_standing_file_degrades(tmp_path):
    incidents, degraded = StandingProvider(str(tmp_path / "absent.json")).fetch()
    assert incidents == ()
    assert degraded


# -- a row is true only as of evaluated_at --------------------------------
#
# A stale row is unknown, exactly as a no-data row is (ADR-0006 decision 3 and
# its 2026-11-29 amendment). Unknown reaches the answer through
# `degraded_signals`, which clears `is_trustworthy` on every answer. Signal
# degradations carry no subjects, so the engine cannot narrow that caveat to
# the questions a stale row touches; it applies to all of them. These tests pin
# the answer kind as well as the snapshot so the guarantee is the engine's,
# not the prompt's.

NOW = datetime(2026, 11, 29, 12, 0, tzinfo=timezone.utc)
PACK = [{"id": "ob-a", "title": "Meeting notice posted", "subjects": ["meeting notice"]}]
TOUCHES = "is our meeting notice posted on time?"
ELSEWHERE = "how do I share a file?"


def _stamp(when: datetime) -> str:
    return when.strftime("%Y-%m-%dT%H:%M:%SZ")


def _evaluated(age: timedelta) -> str:
    return _stamp(NOW - age)


def _provider(tmp_path, *rows):
    return StandingProvider(_standing(tmp_path, list(rows)), obligations=PACK, clock=lambda: NOW)


def _fetch(tmp_path, row):
    return _provider(tmp_path, row).fetch()


def _ask(tmp_path, make_engine, row, text=TOUCHES):
    engine = make_engine(SignalPlane([_provider(tmp_path, row)]))
    return engine.answer(Query(text=text, surface="test"))


def test_a_fresh_green_is_answered_and_trustworthy(tmp_path, make_engine):
    row = _row(id="ob-a", evaluated_at=_evaluated(timedelta(hours=1)),
               valid_until=_stamp(NOW + timedelta(hours=23)))
    assert _fetch(tmp_path, row) == ((), None)
    answer = _ask(tmp_path, make_engine, row)
    assert answer.kind is AnswerKind.ANSWERED
    assert answer.is_trustworthy


def test_a_row_exactly_at_the_fallback_window_is_still_fresh(tmp_path):
    row = _row(id="ob-a", evaluated_at=_evaluated(StandingProvider.FRESH_FOR))
    assert _fetch(tmp_path, row) == ((), None)


def test_a_green_stale_by_age_is_unknown_not_satisfied(tmp_path, make_engine):
    stamp = _evaluated(StandingProvider.FRESH_FOR + timedelta(seconds=1))
    row = _row(id="ob-a", evaluated_at=stamp)
    incidents, degraded = _fetch(tmp_path, row)
    assert incidents == ()  # nothing is known to be wrong, only unknown
    # Named by title with its id beside it, and when it was last evaluated.
    assert "Meeting notice posted [ob-a]" in degraded
    assert f"not re-checked since {stamp}" in degraded

    answer = _ask(tmp_path, make_engine, row)
    assert answer.kind is AnswerKind.ANSWERED  # what a no-data row yields
    assert answer.is_trustworthy is False
    assert any("ob-a" in d for d in answer.degraded_signals)


def test_valid_until_earlier_than_the_fallback_wins(tmp_path, make_engine):
    """The publisher cut the row short at UTC midnight: two hours old, but past
    its `valid_until`, so it is stale although the 24h fallback would pass it."""
    row = _row(id="ob-a", evaluated_at=_evaluated(timedelta(hours=2)),
               valid_until=_stamp(NOW - timedelta(minutes=1)))
    incidents, degraded = _fetch(tmp_path, row)
    assert incidents == ()
    assert degraded and "ob-a" in degraded and "not re-checked since" in degraded

    answer = _ask(tmp_path, make_engine, row)
    assert answer.kind is AnswerKind.ANSWERED
    assert answer.is_trustworthy is False


def test_valid_until_cannot_stretch_a_row_past_the_fallback(tmp_path):
    row = _row(id="ob-a", evaluated_at=_evaluated(timedelta(hours=30)),
               valid_until=_stamp(NOW + timedelta(days=5)))
    _, degraded = _fetch(tmp_path, row)
    assert degraded and "ob-a" in degraded


def test_a_future_dated_evaluated_at_is_unknown(tmp_path, make_engine):
    row = _row(id="ob-a", evaluated_at=_stamp(NOW + timedelta(hours=3)))
    incidents, degraded = _fetch(tmp_path, row)
    assert incidents == ()
    assert degraded and "in the future" in degraded and "Meeting notice posted [ob-a]" in degraded

    answer = _ask(tmp_path, make_engine, row)
    assert answer.kind is AnswerKind.ANSWERED
    assert answer.is_trustworthy is False


@pytest.mark.parametrize("state", ["amber", "red"])
def test_a_stale_breach_still_gates_the_answer(tmp_path, make_engine, state):
    """Time passing only makes a breach worse: staleness must not weaken it."""
    row = _row(id="ob-a", state=state, evaluated_at=_evaluated(timedelta(days=3)))
    incidents, degraded = _fetch(tmp_path, row)
    assert [(i.status, i.subjects) for i in incidents] == [(state, ("meeting notice",))]
    assert degraded and "not re-checked" in degraded and "ob-a" in degraded

    touched = _ask(tmp_path, make_engine, row)
    assert touched.kind is AnswerKind.INCIDENT
    assert touched.incidents[0].status == state
    assert touched.is_trustworthy is False


def test_a_stale_breach_on_another_subject_does_not_hijack_but_still_caveats(
    tmp_path, make_engine,
):
    row = _row(id="ob-a", state="red", evaluated_at=_evaluated(timedelta(days=3)))
    answer = _ask(tmp_path, make_engine, row, text=ELSEWHERE)
    assert answer.kind is AnswerKind.ANSWERED
    assert answer.is_trustworthy is False


@pytest.mark.parametrize("text", [TOUCHES, ELSEWHERE])
def test_a_stale_green_caveats_every_question_not_only_the_one_it_touches(
    tmp_path, make_engine, text,
):
    """The conservative choice, stated as a test. A degradation is a string with
    no subjects, so the engine cannot tell in code which question a stale row
    touches. Rather than guess, the unknown caveats both questions, exactly as
    a no-data row does; neither is passed off as a trustworthy answer."""
    row = _row(id="ob-a", evaluated_at=_evaluated(timedelta(days=2)))
    answer = _ask(tmp_path, make_engine, row, text=text)
    assert answer.kind is AnswerKind.ANSWERED
    assert answer.is_trustworthy is False
    assert any("Meeting notice posted [ob-a]" in d for d in answer.degraded_signals)


def test_a_stale_row_and_a_no_data_row_answer_alike(tmp_path, make_engine):
    stale = _ask(tmp_path, make_engine, _row(id="ob-a", evaluated_at=_evaluated(timedelta(days=2))))
    no_data = _ask(tmp_path, make_engine, _row(id="ob-a", state="no-data"))
    assert (stale.kind, stale.is_trustworthy) == (no_data.kind, no_data.is_trustworthy)


def test_an_unparseable_timestamp_is_unknown_not_green(tmp_path):
    incidents, degraded = _fetch(tmp_path, _row(id="ob-a", evaluated_at="yesterday-ish"))
    assert incidents == ()
    assert degraded and "ob-a" in degraded
    _, degraded = _fetch(tmp_path, _row(id="ob-a", evaluated_at=_evaluated(timedelta(hours=1)),
                                        valid_until="soon"))
    assert degraded and "ob-a" in degraded


def test_a_row_without_either_timestamp_is_judged_on_its_state_alone(tmp_path):
    """A vault whose core predates the fields (uvularia schema README,
    "Compatibility between releases"): handled as before."""
    assert _fetch(tmp_path, _row(id="ob-a")) == ((), None)


def test_without_a_pack_the_label_falls_back_to_the_id(tmp_path):
    loc = _standing(tmp_path, [
        _row(id="ob-a", evaluated_at=_evaluated(timedelta(days=2))),
        _row(id="ob-b", state="no-data"),
    ])
    _, degraded = StandingProvider(loc, clock=lambda: NOW).fetch()
    assert "no data for ob-b" in degraded
    assert "not re-checked since" in degraded and degraded.endswith("for ob-a")


# -- subject sourcing -----------------------------------------------------

def test_an_obligation_pack_supplies_titles_and_subjects(tmp_path):
    """Subjects and titles can arrive as a pack of obligation objects (the
    rules-release shape), not only as a bare mapping."""
    loc = _standing(tmp_path, [_row(id="ob-known", state="red"), _row(id="ob-unknown", state="red")])
    pack = [{"id": "ob-known", "title": "Meeting notice posted 48h ahead", "subjects": ["meeting"]}]

    incidents = {i.incident_id: i for i in StandingProvider(loc, obligations=pack).fetch()[0]}
    assert incidents["standing:ob-known"].subjects == ("meeting",)
    assert "Meeting notice posted 48h ahead" in incidents["standing:ob-known"].title
    # An obligation the pack does not describe still surfaces, keyed on its id,
    # rather than vanishing because its subjects are unknown.
    assert incidents["standing:ob-unknown"].subjects == ("ob-unknown",)


# -- the real published fixture -------------------------------------------

def test_the_real_standing_fixture_surfaces_its_published_breach():
    incidents, degraded = StandingProvider(f"{FIXTURES}/standing.json").fetch()
    assert degraded is None
    assert [i.status for i in incidents] == ["amber"]
    assert incidents[0].incident_id == "standing:ma-ag-charity-annual-filing"

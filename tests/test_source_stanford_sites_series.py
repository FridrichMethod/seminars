"""Three Stanford Sites (template B) sources over their recordings: AIMI, MSE and SystemX.

Each test pins what the fixture README of the source describes: the requests, the
number of drafts and the fields of real talks. The feed and the cards give times
with their offset, so every start here is an aware datetime.
"""

from __future__ import annotations

import re
from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path

import pytest

from factories import make_window
from fakes import FakeHttpClient
from seminars.config import load_settings, load_sources
from seminars.http import offline_client
from seminars.models import TBA_TITLE, Candidate, EventDraft, FetchedDocument, SourceConfig
from seminars.pipeline.collect import SOURCE_FETCH_LIMIT_SECONDS
from seminars.pipeline.dedup import adopt_stored_uids
from seminars.pipeline.normalize import NormalizeContext, Normalized, normalize_drafts
from seminars.sources.base import get_adapter
from seminars.sources.generic import rss

REPO_ROOT = Path(__file__).resolve().parents[1]
FIXTURES = REPO_ROOT / "tests" / "fixtures"
SOURCES = {source.id: source for source in load_sources(REPO_ROOT / "config" / "sources.d")}
SETTINGS = load_settings(REPO_ROOT / "config" / "settings.yaml")
NOW = datetime(2026, 11, 12, 23, 18, 7, tzinfo=UTC)
"""The latest recording time of the fixtures, which is also the "now" of an offline run."""
PST = timezone(timedelta(hours=-8))
PDT = timezone(timedelta(hours=-7))
AIMI = "https://aimi.stanford.edu"
MSE = "https://mse.stanford.edu"
SYSTEMX = "https://systemx.stanford.edu"


def run(source_id: str) -> tuple[list[str], list[EventDraft]]:
    source = SOURCES[source_id]
    http = offline_client(source_id)
    adapter = get_adapter(source.adapter)
    drafts = adapter.parse(adapter.fetch(http, source, window=make_window(NOW)), source)
    return list(http.requests), drafts


def offset(moment: object) -> timedelta | None:
    """The offset from UTC of a datetime; ``==`` of aware datetimes compares the instant only."""
    return moment.utcoffset() if isinstance(moment, datetime) else None


def on(drafts: list[EventDraft], start: datetime) -> EventDraft:
    """The one draft that starts at ``start``, with the same offset from UTC."""
    found = [draft for draft in drafts if draft.start == start]
    assert len(found) == 1, [str(draft.start) for draft in drafts]
    assert offset(found[0].start) == start.utcoffset(), str(found[0].start)
    return found[0]


def ends(draft: EventDraft, end: datetime) -> bool:
    """True when ``draft`` ends at ``end``, with the same offset from UTC."""
    return draft.end == end and offset(draft.end) == end.utcoffset()


def people(draft: EventDraft) -> list[tuple[str, str | None]]:
    return [(speaker.name, speaker.affiliation) for speaker in draft.speakers]


def fixture_text(source_id: str, name: str) -> str:
    return (FIXTURES / source_id / name).read_text(encoding="utf-8")


def test_the_three_sources_are_enabled_with_their_default_fields() -> None:
    fields = {source_id: set(SOURCES[source_id].default_fields) for source_id in SOURCES}
    assert fields["sites-aimi"] == {"ai-ml", "med"}
    assert fields["sites-mse"] == {"chem", "physics"}
    assert fields["sites-systemx"] == {"cs"}
    for source_id in ("sites-aimi", "sites-mse", "sites-systemx"):
        source = SOURCES[source_id]
        assert source.enabled
        assert (source.group, source.adapter, source.timezone) == (
            "stanford-sites",
            "rss",
            "America/Los_Angeles",
        )


class TestAimi:
    """AIMI: series, talk title and speaker in one title; two cards point elsewhere."""

    def test_the_feed_the_list_and_the_pages_of_the_native_talks_in_the_window(self) -> None:
        requests, drafts = run("sites-aimi")
        assert requests == [
            f"{AIMI}/events/all/rss",
            f"{AIMI}/events",
            f"{AIMI}/events/ibiis-aimi-seminar-prateek-prasanna-phd",
            f"{AIMI}/events/grand-rounds/aimi-grand-rounds-tba-5",
            f"{AIMI}/events/grand-rounds/aimi-grand-rounds-genetic-diagnosis-and-discovery-"
            "enabled-large-language-models",
        ]
        assert len(drafts) == 7

    def test_the_weekly_colloquium_links_to_the_page_of_its_series(self) -> None:
        _, drafts = run("sites-aimi")
        talk = on(drafts, datetime(2026, 11, 12, 12, 0, tzinfo=PST))
        assert ends(talk, datetime(2026, 11, 12, 13, 0, tzinfo=PST))
        assert talk.title == "Responsible AI in Healthcare: From RWE to Agentic Systems"
        assert talk.series == "Computational Medicine Research Colloquium"
        assert people(talk) == [("Nigam Shah", None)]
        assert (
            talk.url
            == "https://computationalmedicine.stanford.edu/seminars-and-training/colloquium/"
        )
        assert talk.native_id == "c5a9f7f4-1218-4e7d-b7f3-42ffd5022176"
        assert talk.location is None

    def test_grand_rounds_with_speaker_abstract_and_a_webinar(self) -> None:
        _, drafts = run("sites-aimi")
        talk = on(drafts, datetime(2026, 12, 15, 8, 0, tzinfo=PST))
        assert ends(talk, datetime(2026, 12, 15, 9, 0, tzinfo=PST))
        assert talk.title == "Genetic Diagnosis and Discovery Enabled by Large Language Models"
        assert talk.series == "AIMI Grand Rounds"
        assert people(talk) == [("Konstantina Stankovic", None)]
        assert talk.location == "Zoom Webinar"
        assert talk.abstract_html is not None
        assert "Med-PaLM 2" in talk.abstract_html
        assert "Grand Rounds" in talk.categories
        assert talk.url == (
            f"{AIMI}/events/grand-rounds/aimi-grand-rounds-genetic-diagnosis-and-discovery-"
            "enabled-large-language-models"
        )

    def test_a_seminar_announced_by_its_speaker_keeps_its_title(self) -> None:
        _, drafts = run("sites-aimi")
        talk = on(drafts, datetime(2026, 11, 18, 12, 0, tzinfo=PST))
        assert talk.title == "IBIIS-AIMI Seminar: Prateek Prasanna, PhD"
        assert talk.series == "IBIIS-AIMI Seminar"
        assert people(talk) == [("Prateek Prasanna", None)]
        assert talk.location == "Hybrid: In-Person | Virtual"

    def test_a_seminar_on_another_host_names_series_and_speaker(self) -> None:
        _, drafts = run("sites-aimi")
        talk = on(drafts, datetime(2026, 11, 18, 11, 30, tzinfo=PST))
        assert talk.title == "The AI History: What to Ask, What to Build, What to Measure"
        assert talk.series == "AI4MH Seminar"
        assert people(talk) == [("Nina Vasan", None)]
        assert talk.url == "https://med.stanford.edu/psychiatry/special-initiatives/ai4mh.html"

    def test_grand_rounds_without_a_title_yet(self) -> None:
        _, drafts = run("sites-aimi")
        talk = on(drafts, datetime(2026, 11, 24, 8, 0, tzinfo=PST))
        assert talk.title == "TBA"
        assert talk.series == "AIMI Grand Rounds"
        assert talk.speakers == []

    def test_the_two_events_of_may_are_all_day_and_have_no_series(self) -> None:
        _, drafts = run("sites-aimi")
        dated = [draft for draft in drafts if not isinstance(draft.start, datetime)]
        assert [(draft.title, draft.series) for draft in dated] == [
            ("Stanford AI in Healthcare Leadership Strategy Course (HAILS)", None),
            ("AIMI Symposium + Summit Series 2027", None),
        ]

    @pytest.mark.parametrize(
        "title",
        [
            "Foundation Models: A Survey - Jane Doe, PhD",  # no series word before the colon
            "Data Science Seminar: Jane Doe, Google",  # an affiliation is no degree
            "IBIIS-AIMI Seminar: Deep Learning for MRI - Part 2",  # no degree: no speaker
            "AIMI Grand Rounds: AI in radiology - a primer",
        ],
    )
    def test_a_title_only_partly_like_the_pattern_keeps_its_parts(self, title: str) -> None:
        patterns = [re.compile(text) for text in SOURCES["sites-aimi"].params["title_patterns"]]
        first, second, _ = patterns
        assert first.search(title) is None
        assert second.search(title) is None


class TestAimiMeetingHorizon:
    """AIMI keeps its symposium in May (meeting_horizon) and is fetched a year ahead."""

    SYMPOSIUM = "AIMI Symposium + Summit Series 2027"
    COURSE = "Stanford AI in Healthcare Leadership Strategy Course (HAILS)"

    def fetched(self) -> tuple[list[str], list[EventDraft]]:
        source = SOURCES["sites-aimi"]
        http = offline_client(source.id)
        adapter = get_adapter(source.adapter)
        window = SETTINGS.fetch_window_at(NOW, source)
        drafts = adapter.parse(adapter.fetch(http, source, window=window), source)
        return list(http.requests), drafts

    def normalized(self, source: SourceConfig) -> Normalized:
        _, drafts = self.fetched()
        context = NormalizeContext(settings=SETTINGS, now=NOW, window=SETTINGS.window_at(NOW))
        return normalize_drafts(drafts, source, context)

    def test_the_fetch_window_adds_the_pages_of_the_two_events_of_may(self) -> None:
        source = SOURCES["sites-aimi"]
        assert source.meeting_horizon
        requests, drafts = self.fetched()
        assert requests == [
            f"{AIMI}/events/all/rss",
            f"{AIMI}/events",
            f"{AIMI}/events/ibiis-aimi-seminar-prateek-prasanna-phd",
            f"{AIMI}/events/grand-rounds/aimi-grand-rounds-tba-5",
            f"{AIMI}/events/grand-rounds/aimi-grand-rounds-genetic-diagnosis-and-discovery-"
            "enabled-large-language-models",
            f"{AIMI}/events/stanford-ai-healthcare-leadership-strategy-course-hails",
            f"{AIMI}/events/aimi-symposium-summit-series-2027",
        ]
        assert len(drafts) == 7

    def test_the_fetch_stays_within_the_budgets_at_the_crawl_delay_of_the_site(self) -> None:
        # The feed, at most max_list_pages list pages and max_pages detail pages, 30 s
        # apart: well under the time one source may take.
        source = SOURCES["sites-aimi"]
        assert source.research is not None
        delay = source.research.crawl_delay
        assert delay == 30
        params = source.params
        most = 1 + params["max_list_pages"] + params["detail_page"]["max_pages"]
        assert most <= SETTINGS.http.max_requests_per_host
        assert most * delay < SOURCE_FETCH_LIMIT_SECONDS / 3

    def test_the_symposium_is_a_conference_kept_beyond_the_window_of_talks(self) -> None:
        result = self.normalized(SOURCES["sites-aimi"])
        events = {candidate.event.title: candidate.event for candidate in result.candidates}
        symposium = events[self.SYMPOSIUM]
        assert symposium.event_type == "conference"  # by its title; the source says seminar
        assert symposium.is_meeting
        assert symposium.all_day
        assert symposium.start == datetime(2027, 5, 17, tzinfo=PDT)
        assert symposium.end == datetime(2027, 5, 20, tzinfo=PDT)  # the day after the last
        assert symposium.start >= SETTINGS.window_at(NOW).end
        assert symposium.url is not None
        assert str(symposium.url) == f"{AIMI}/events/aimi-symposium-summit-series-2027"
        # The course is no meeting: it stays out, like every talk after the window.
        assert self.COURSE not in events
        assert result.outside_window == 1

    def test_without_the_meeting_horizon_both_events_of_may_are_dropped(self) -> None:
        result = self.normalized(SOURCES["sites-aimi"].evolve(meeting_horizon=False))
        titles = {candidate.event.title for candidate in result.candidates}
        assert self.SYMPOSIUM not in titles
        assert result.outside_window == 2


class TestMse:
    """MSE Colloquium: the title names the speaker until the talk title is out."""

    LECTURE = "William D. Nix Lecture 2027"

    def test_the_feed_and_the_list_only(self) -> None:
        requests, drafts = run("sites-mse")
        assert requests == [f"{MSE}/events/all/rss", f"{MSE}/events"]
        assert len(drafts) == 4

    def test_a_colloquium(self) -> None:
        _, drafts = run("sites-mse")
        talk = on(drafts, datetime(2026, 11, 18, 11, 30, tzinfo=PST))
        assert ends(talk, datetime(2026, 11, 18, 12, 30, tzinfo=PST))
        assert talk.title == "MSE Colloquium: Robert Hovden"
        assert talk.series == "MSE Colloquium"
        assert people(talk) == [("Robert Hovden", None)]
        assert talk.event_type_hint == "colloquium"
        assert talk.location == (
            "Stanford University, Mechanical Engineering Building, 530-127, "
            "440 Escondido Mall Stanford, Stanford, CA 94305, United States"
        )
        assert talk.native_id == "e6b761bd-76ed-4b32-b2c8-317aac29c65b"
        assert talk.url == f"{MSE}/events/mse-colloquium/mse-colloquium-robert-hovden"

    def test_every_colloquium_of_the_sample(self) -> None:
        _, drafts = run("sites-mse")
        colloquia = [draft for draft in drafts if draft.series == "MSE Colloquium"]
        assert [(draft.start, people(draft)) for draft in colloquia] == [
            (datetime(2026, 11, 18, 11, 30, tzinfo=PST), [("Robert Hovden", None)]),
            (datetime(2026, 12, 2, 11, 30, tzinfo=PST), [("Yanjie Shao", None)]),
            (datetime(2027, 1, 13, 11, 30, tzinfo=PST), [("Max Saccone", None)]),
        ]
        assert {offset(draft.start) for draft in colloquia} == {timedelta(hours=-8)}

    def test_the_distinguished_lecture_in_summer_time(self) -> None:
        _, drafts = run("sites-mse")
        talk = on(drafts, datetime(2027, 4, 2, 8, 30, tzinfo=PDT))
        assert talk.title == self.LECTURE
        assert talk.event_type_hint == "lecture"
        assert talk.abstract == "Distinguished Speaker Subra Suresh"
        assert talk.series is None

    def test_a_talk_beyond_the_feed_is_read_from_the_list_and_keeps_its_uid(self) -> None:
        # The feed holds the next 10 events only, so the last one of the list leaves it
        # when a nearer event is announced, and is back in it when that one is over.
        source = SOURCES["sites-mse"]
        now = datetime(2026, 12, 21, tzinfo=UTC)
        context = NormalizeContext(settings=SETTINGS, now=now, window=SETTINGS.window_at(now))
        feed = fixture_text("sites-mse", "events-all-rss.xml")
        last = feed[feed.rindex("<item>") : feed.rindex("</item>") + len("</item>")]
        assert self.LECTURE in last

        def read(text: str) -> list[Candidate]:
            http = FakeHttpClient()
            http.add(f"{MSE}/events/all/rss", text, content_type="application/rss+xml")
            http.add(f"{MSE}/events", fixture_text("sites-mse", "events.html"))
            adapter = get_adapter(source.adapter)
            drafts = adapter.parse(adapter.fetch(http, source, window=context.window), source)
            assert len(drafts) == 4
            return list(normalize_drafts(drafts, source, context).candidates)

        in_feed, pushed_out = read(feed), read(feed.replace(last, ""))
        assert [c.event.title for c in in_feed] == ["MSE Colloquium: Max Saccone", self.LECTURE]
        assert [c.event.title for c in pushed_out] == [c.event.title for c in in_feed]
        assert pushed_out[1].event.source_ids == [
            f"sites-mse:url:{MSE}/events/lecture-reading/william-d-nix-lecture-2027"
        ]
        for before, after in ((in_feed, pushed_out), (pushed_out, in_feed)):
            stored = [candidate.event for candidate in before]
            adopted = adopt_stored_uids(after, stored, settings=SETTINGS.dedup)
            assert [c.event.uid for c in adopted] == [event.uid for event in stored]

    def test_a_colloquium_whose_speaker_is_not_known_yet_has_no_title_and_nobody(self) -> None:
        source = SOURCES["sites-mse"]
        title = "MSE Colloquium: Yanjie Shao"
        http = FakeHttpClient()
        for url, name, kind in (
            (f"{MSE}/events/all/rss", "events-all-rss.xml", "application/rss+xml"),
            (f"{MSE}/events", "events.html", "text/html"),
        ):
            text = fixture_text("sites-mse", name)
            assert text.count(title) == 1
            http.add(url, text.replace(title, "MSE Colloquium: Speaker TBA"), content_type=kind)
        adapter = get_adapter(source.adapter)
        drafts = adapter.parse(adapter.fetch(http, source, window=make_window(NOW)), source)
        talk = on(drafts, datetime(2026, 12, 2, 11, 30, tzinfo=PST))
        assert talk.title == TBA_TITLE
        assert talk.series == "MSE Colloquium"
        assert talk.speakers == []

    def test_a_colloquium_whose_talk_title_is_announced_keeps_its_speaker(self) -> None:
        # The talk title takes the place of "MSE Colloquium: <speaker>" shortly before the
        # talk; the speaker and the affiliation move to the lines below it.
        source = SOURCES["sites-mse"]
        name = "MSE Colloquium: Robert Hovden</a>"
        title = "Melting of Charge Density Waves</a>"
        below = (
            '</h3><div class="event-list-item__subheadline">Robert Hovden</div>'
            '<div class="event-list_item__dek">Associate Professor - University of Michigan</div>'
        )
        feed = fixture_text("sites-mse", "events-all-rss.xml")
        page = fixture_text("sites-mse", "events.html")
        assert (feed.count(name), page.count(f"{name}</h3>")) == (1, 1)
        http = FakeHttpClient()
        http.add(
            f"{MSE}/events/all/rss",
            feed.replace(name, title),
            content_type="application/rss+xml",
        )
        http.add(f"{MSE}/events", page.replace(f"{name}</h3>", title + below))
        adapter = get_adapter(source.adapter)
        drafts = adapter.parse(adapter.fetch(http, source, window=make_window(NOW)), source)
        talk = on(drafts, datetime(2026, 11, 18, 11, 30, tzinfo=PST))
        assert talk.title == "Melting of Charge Density Waves"
        assert people(talk) == [("Robert Hovden", "Associate Professor - University of Michigan")]
        assert talk.abstract is None
        assert talk.event_type_hint == "colloquium"
        assert talk.native_id == "e6b761bd-76ed-4b32-b2c8-317aac29c65b"

    def test_the_page_of_a_colloquium_has_nothing_the_card_lacks(self) -> None:
        params = rss.RssParams.model_validate(
            {
                **SOURCES["sites-mse"].params,
                "detail_page": SOURCES["sites-chemh"].params["detail_page"],
            }
        )
        url = f"{MSE}/events/mse-colloquium/mse-colloquium-robert-hovden"
        document = FetchedDocument(
            url=url,
            final_url=url,
            status=200,
            content_type="text/html",
            text=fixture_text("sites-mse", "detail-native.html"),
            fetched_at=NOW,
        )
        detail = rss.read_detail(params.detail_page, document, NOW.date())
        assert detail.body is None
        assert detail.texts["title"] == "MSE Colloquium: Robert Hovden"
        assert detail.end == datetime(2026, 11, 18, 20, 30, tzinfo=UTC)
        assert offset(detail.end) == timedelta(0)  # Unix seconds of the page: UTC
        assert SOURCES["sites-mse"].params["detail_page"] == {"fetch": "never"}


class TestSystemx:
    """SystemX: talk titles, the speaker only in the text of the detail page."""

    def test_the_feed_the_list_and_both_detail_pages(self) -> None:
        requests, drafts = run("sites-systemx")
        assert requests == [
            f"{SYSTEMX}/events/all/rss",
            f"{SYSTEMX}/events",
            f"{SYSTEMX}/events/seminars/computing-encrypted-data-concept-reality",
            f"{SYSTEMX}/events/workshop/systemx-physical-intelligence-summit",
        ]
        # The list page also shows 20 past events; only the 2 upcoming ones are drafts.
        assert len(drafts) == 2

    def test_the_seminar(self) -> None:
        _, drafts = run("sites-systemx")
        talk = on(drafts, datetime(2026, 11, 12, 16, 30, tzinfo=PST))
        assert ends(talk, datetime(2026, 11, 12, 17, 30, tzinfo=PST))
        assert talk.title == "Computing on encrypted data: from concept to reality"
        assert talk.event_type_hint == "seminar"
        assert talk.location == "STLC 114, United States"
        assert talk.abstract_html is not None
        assert "fully homomorphic encryption" in talk.abstract_html
        assert "Ingrid Verbauwhede" in talk.abstract_html
        # The template has no speaker field; the first sentence under "Speaker Bio:"
        # ("Dr. Ir. Ingrid Verbauwhede is a Professor ... at KU Leuven.") names her.
        assert people(talk) == [("Ingrid Verbauwhede", "KU Leuven")]

    def test_the_summit_is_a_workshop_of_one_day(self) -> None:
        _, drafts = run("sites-systemx")
        talk = on(drafts, datetime(2026, 12, 3, 9, 0, tzinfo=PST))
        assert ends(talk, datetime(2026, 12, 3, 18, 0, tzinfo=PST))
        assert talk.title == "SystemX Physical Intelligence Summit"
        assert talk.event_type_hint == "workshop"
        assert talk.speakers == []  # its page has a programme, no "Speaker Bio:"
        assert (
            talk.location
            == "Frances C. Arrillaga Alumni Center, Stanford University, United States"
        )

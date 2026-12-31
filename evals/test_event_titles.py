from types import SimpleNamespace

from cron.events.cluster import EventClusterer


def test_visible_single_country_event_gets_a_title():
    event = SimpleNamespace(id=7, title=None, topic_id=None, titled_at=None)

    class Session:
        def __init__(self):
            self.calls = 0

        def execute(self, statement):
            self.calls += 1
            values = [] if self.calls == 1 else [event]
            return SimpleNamespace(scalars=lambda: iter(values))

    service = SimpleNamespace(title_event=lambda facts, topics: SimpleNamespace(
        title='A domestic political development', topic_id=None))
    clusterer = EventClusterer(Session(), None, service, 1)
    clusterer._event_facts = lambda event_id: [{'country': 'Israel', 'fact': 'A government was formed.'}]
    clusterer._title_events()
    assert event.title == 'A domestic political development'
    assert event.titled_at is not None


def test_failed_title_does_not_block_other_events(monkeypatch):
    events = [SimpleNamespace(id=i, title=None, topic_id=None, titled_at=None) for i in (1, 2)]

    class Session:
        def __init__(self):
            self.calls = 0

        def execute(self, statement):
            self.calls += 1
            return SimpleNamespace(scalars=lambda: iter([] if self.calls == 1 else events))

    def title_event(facts, topics):
        if facts[0]['fact'] == '1':
            raise RuntimeError('unavailable')
        return SimpleNamespace(title='Second event', topic_id=None)

    monkeypatch.setattr('cron.events.cluster.add_log', lambda message: None)
    clusterer = EventClusterer(Session(), None, SimpleNamespace(title_event=title_event), 1)
    clusterer._event_facts = lambda event_id: [{'country': 'Israel', 'fact': str(event_id)}]
    clusterer._title_events()
    assert events[0].title is None
    assert events[1].title == 'Second event'

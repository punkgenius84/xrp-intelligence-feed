import threading
import time

import pytest

import main


def test_prefetch_keeps_config_order_and_serializes_same_host(monkeypatch):
    active = {}
    overlap = []
    lock = threading.Lock()

    def fake_collect(source, state):
        host = main._discovery_host(source)
        with lock:
            if active.get(host):
                overlap.append(host)
            active[host] = True
        time.sleep(0.02)
        with lock:
            active[host] = False
        return source["source_id"]

    monkeypatch.setattr(main, "collect_source", fake_collect)
    sources = [
        {"source_id": "g1", "source_url": "https://news.google.com/rss/a"},
        {"source_id": "sec", "source_url": "https://www.sec.gov/x"},
        {"source_id": "g2", "source_url": "https://news.google.com/rss/b"},
        {"source_id": "fed", "source_url": "https://www.federalreserve.gov/x"},
    ]
    results = main._prefetch_discovery(sources, {})
    assert [r for r, _ in results] == ["g1", "sec", "g2", "fed"]
    assert overlap == []


def test_prefetch_reraises_configuration_errors(monkeypatch):
    def boom(source, state):
        raise main.DiscoveryDispatchError("bad config")

    monkeypatch.setattr(main, "collect_source", boom)
    with pytest.raises(main.DiscoveryDispatchError):
        main._prefetch_discovery([{"source_id": "a", "source_url": "https://a.test"},
                                  {"source_id": "b", "source_url": "https://b.test"}], {})

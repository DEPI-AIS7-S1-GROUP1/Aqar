"""S2-M5-06 GET /broker/analytics with the in-memory repo (no database, no real metrics).

Auth is replaced through dependency overrides, except in the role tests, which keep
the real ``require_role("broker")`` check. All data is synthetic.
"""

import sys
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from app.api.v1.broker import broker_only
from app.contracts import AnalyticsResult, CountItem
from app.core.auth import get_current_user
from app.main import app
from app.services import analytics as an
from app.services.analytics import (
    FakeAnalyticsRepo,
    TtlCache,
    build_analytics,
    clear_cache,
    get_analytics_repo,
    read_runtime_metrics,
)

BROKER = {"user_id": "broker_1", "email": "b@example.test", "role": "broker"}
CUSTOMER = {"user_id": "cust_1", "email": "c@example.test", "role": "customer"}
URL = "/api/v1/broker/analytics"


@pytest.fixture(autouse=True)
def _clean(monkeypatch):
    clear_cache()
    # Hermetic: pretend app.core.metrics (Member 2) does not exist yet.
    monkeypatch.setitem(sys.modules, "app.core.metrics", None)
    yield
    app.dependency_overrides.clear()
    clear_cache()


def _client(repo) -> TestClient:
    app.dependency_overrides[broker_only] = lambda: BROKER
    app.dependency_overrides[get_analytics_repo] = lambda: repo
    return TestClient(app, raise_server_exceptions=False)


class CountingRepo(FakeAnalyticsRepo):
    def __init__(self, **kw):
        super().__init__(**kw)
        self.calls = 0

    def leads_by_band(self):
        self.calls += 1
        return super().leads_by_band()


# ---------------------------------------------------------------- shape and None rules


def test_shape_is_analytics_result():
    body = _client(FakeAnalyticsRepo()).get(URL).json()
    assert set(body) == {"leads_by_band", "top_areas", "top_listings",
                         "p95_latency_ms", "cache_hit_rate"}
    assert body["leads_by_band"] == {"hot": 3, "warm": 5, "cold": 9}
    assert body["top_areas"][0] == {"key": "new_cairo", "count": 7}
    AnalyticsResult.model_validate(body)


def test_no_data_means_none_not_zero_but_bands_are_real_zeros():
    repo = FakeAnalyticsRepo(bands={}, areas=[], listings=[])
    body = _client(repo).get(URL).json()
    assert body["leads_by_band"] == {"hot": 0, "warm": 0, "cold": 0}  # counted: zero leads
    assert body["top_areas"] == [] and body["top_listings"] == []
    assert body["p95_latency_ms"] is None      # unknown, so None, not 0
    assert body["cache_hit_rate"] is None


def test_a_band_the_repo_forgot_is_filled_with_zero_in_contract_order():
    result = build_analytics(FakeAnalyticsRepo(bands={"cold": 2}), "fake", cache=TtlCache())
    assert list(result.leads_by_band) == ["hot", "warm", "cold"]
    assert result.leads_by_band == {"hot": 0, "warm": 0, "cold": 2}


# ---------------------------------------------------------------- who may call it


def test_customer_gets_403_with_the_error_envelope():
    app.dependency_overrides[get_current_user] = lambda: CUSTOMER
    app.dependency_overrides[get_analytics_repo] = lambda: FakeAnalyticsRepo()
    res = TestClient(app, raise_server_exceptions=False).get(URL)
    assert res.status_code == 403
    assert set(res.json()["error"]) == {"code", "message", "request_id"}
    assert res.json()["error"]["code"] == "forbidden"


def test_broker_role_passes_the_real_role_check():
    app.dependency_overrides[get_current_user] = lambda: BROKER
    app.dependency_overrides[get_analytics_repo] = lambda: FakeAnalyticsRepo()
    assert TestClient(app, raise_server_exceptions=False).get(URL).status_code == 200


def test_no_token_is_rejected():
    res = TestClient(app, raise_server_exceptions=False).get(URL)
    assert res.status_code in (401, 403)
    assert "error" in res.json()


# ---------------------------------------------------------------- 30 second cache


def test_cached_for_30_seconds_then_recounted():
    now = [1000.0]
    cache = TtlCache(ttl=30, clock=lambda: now[0])
    repo = CountingRepo()

    first = build_analytics(repo, "fake", cache=cache)
    now[0] += 29.9
    second = build_analytics(repo, "fake", cache=cache)
    assert repo.calls == 1 and second == first

    now[0] += 0.1                                  # 30 s since the first count
    build_analytics(repo, "fake", cache=cache)
    assert repo.calls == 2


def test_the_cache_serves_through_the_endpoint_and_hands_out_copies():
    repo = CountingRepo()
    client = _client(repo)
    first = client.get(URL).json()
    first["leads_by_band"]["hot"] = 999            # a caller changing its copy
    again = client.get(URL).json()
    assert repo.calls == 1
    assert again["leads_by_band"]["hot"] == 3


def test_a_fake_result_is_never_served_as_real(monkeypatch):
    cache = TtlCache()
    build_analytics(FakeAnalyticsRepo(bands={"hot": 1}), "fake", cache=cache)
    real = FakeAnalyticsRepo(bands={"hot": 8})
    assert build_analytics(real, "real", cache=cache).leads_by_band["hot"] == 8


# ---------------------------------------------------------------- metrics (Member 2)


def _metrics_module(monkeypatch, snapshot):
    monkeypatch.setitem(sys.modules, "app.core.metrics", SimpleNamespace(snapshot=snapshot))


def test_metrics_missing_gives_none_none():
    assert read_runtime_metrics() == (None, None)


@pytest.fixture
def empty_metrics(monkeypatch):
    # The autouse fixture above hides app.core.metrics; load the real module here.
    import importlib

    import app.core as core_pkg

    # The import below also sets the attribute app.core.metrics. Registered first, so
    # undone last: the attribute is removed after the test, and later tests that fake
    # the module through sys.modules do not read the real one instead.
    monkeypatch.setattr(core_pkg, "metrics", None, raising=False)
    monkeypatch.delitem(sys.modules, "app.core.metrics", raising=False)
    metrics = importlib.import_module("app.core.metrics")
    from app.core.middleware import RequestDurationStore

    store = RequestDurationStore()
    monkeypatch.setattr(metrics, "get_duration_store", lambda: store)
    monkeypatch.setattr(metrics, "cache_metrics", lambda: {"hits": 0, "misses": 0})
    return store


def test_no_traffic_yet_gives_none_none(empty_metrics):
    assert read_runtime_metrics() == (None, None)


def test_p95_comes_from_the_chat_reply_durations(empty_metrics):
    from app.core.metrics import CHAT_REPLY_ROUTE

    for ms in range(1, 101):                       # 1..100 ms
        empty_metrics.record(CHAT_REPLY_ROUTE, float(ms))
    empty_metrics.record("/api/v1/conversations/{conversation_id}", 9_999.0)  # polling: ignored
    p95, hit_rate = read_runtime_metrics()
    assert p95 == 95.0
    assert hit_rate is None  # no cache traffic: unknown, not 0


def test_cache_hit_rate_from_cache_counters(empty_metrics, monkeypatch):
    from app.core import metrics

    monkeypatch.setattr(metrics, "cache_metrics", lambda: {"hits": 1, "misses": 3})
    assert read_runtime_metrics() == (None, 0.25)


def test_metrics_values_are_passed_through(monkeypatch):
    _metrics_module(monkeypatch, lambda: {"p95_latency_ms": 123.5, "cache_hit_rate": 0.25})
    assert read_runtime_metrics() == (123.5, 0.25)
    body = _client(FakeAnalyticsRepo()).get(URL).json()
    assert body["p95_latency_ms"] == 123.5 and body["cache_hit_rate"] == 0.25


def test_a_real_zero_from_metrics_stays_zero(monkeypatch):
    # 0.0 hit rate with traffic is a measurement, not "unknown".
    _metrics_module(monkeypatch, lambda: {"p95_latency_ms": 80, "cache_hit_rate": 0.0})
    assert read_runtime_metrics() == (80.0, 0.0)


@pytest.mark.parametrize("snap", [
    {}, None, "text", [],
    {"p95_latency_ms": None, "cache_hit_rate": None},
    {"p95_latency_ms": "fast", "cache_hit_rate": True},
    {"p95_latency_ms": float("nan"), "cache_hit_rate": float("inf")},
])
def test_unusable_snapshots_give_none(monkeypatch, snap):
    _metrics_module(monkeypatch, lambda: snap)
    assert read_runtime_metrics() == (None, None)


def test_a_failing_snapshot_does_not_break_the_dashboard(monkeypatch):
    def boom():
        raise RuntimeError("metrics down")
    _metrics_module(monkeypatch, boom)
    body = _client(FakeAnalyticsRepo()).get(URL).json()
    assert body["p95_latency_ms"] is None and body["cache_hit_rate"] is None
    assert body["leads_by_band"]["hot"] == 3


def test_top_n_limit_is_applied():
    items = [CountItem(key=f"a{i}", count=10 - i) for i in range(9)]
    result = build_analytics(FakeAnalyticsRepo(areas=items), "fake", cache=TtlCache())
    assert [i.key for i in result.top_areas] == [f"a{i}" for i in range(an.TOP_N)]

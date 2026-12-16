"""/metrics: Prometheus text, behind the login unless METRICS_TOKEN is sent."""

from blynky import auth, config, notify, vision


async def test_metrics_render(client, monkeypatch):
    provider = config.VISION_PROVIDERS[0]
    vision._note(provider, "describe", "answered", 1.5)
    vision._note(provider, "describe", "failed", 0.5, "HTTP 500")
    monkeypatch.setitem(notify._counts, "sent", 3)
    response = await client.get("/metrics")
    assert response.status == 200
    assert response.content_type == "text/plain"
    text = await response.text()
    assert "# TYPE blynky_vision_requests_total counter" in text
    assert (
        'blynky_vision_requests_total{provider="ollama",model="'
        f'{provider["model"]}",position="1",task="describe",outcome="answered"}} 1'
    ) in text
    assert 'blynky_vision_request_seconds_total{provider="ollama"' in text
    assert 'blynky_notifications_total{outcome="sent"} 3' in text
    assert "blynky_undescribed_clips 0" in text
    assert 'blynky_archive_captures{kind="motion"} 0' in text


def _login():
    return auth.Auth(user="me", password="correct horse battery")


async def test_metrics_need_a_login(make_client, monkeypatch):
    monkeypatch.setattr(config, "METRICS_TOKEN", "")
    client = await make_client(_login())
    response = await client.get("/metrics")
    assert response.status == 401


async def test_metrics_token_stands_in_for_a_login(make_client, monkeypatch):
    monkeypatch.setattr(config, "METRICS_TOKEN", "s3cret")
    client = await make_client(_login())
    ok = await client.get("/metrics", headers={"Authorization": "Bearer s3cret"})
    assert ok.status == 200
    wrong = await client.get("/metrics", headers={"Authorization": "Bearer nope"})
    assert wrong.status == 401
    # The token opens /metrics and nothing else.
    other = await client.get(
        "/api/library/stats", headers={"Authorization": "Bearer s3cret"}
    )
    assert other.status == 401

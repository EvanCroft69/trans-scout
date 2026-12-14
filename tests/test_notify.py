

def test_push_sends_utf8_title_as_json(monkeypatch):
    import httpx
    from trans_scout.notify import ntfy
    sent = {}

    class R:
        def raise_for_status(self): pass

    def fake_post(url, json=None, timeout=None, **kw):
        sent.update(url=url, body=json)
        return R()

    monkeypatch.setenv("NTFY_TOPIC", "t1")
    monkeypatch.setenv("APP_URL", "https://x.example")
    monkeypatch.setattr(httpx, "post", fake_post)
    cfg = {"notify": {"ntfy_server": "https://ntfy.sh"}}
    assert ntfy.push("Lead: 2013 Yukon XL — $3,500", "msg ≈ $2k", cfg, path="/l/1", priority="high")
    assert sent["url"] == "https://ntfy.sh/" and sent["body"]["title"].endswith("— $3,500")
    assert sent["body"]["priority"] == 4 and sent["body"]["click"] == "https://x.example/l/1"

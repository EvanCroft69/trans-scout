from trans_scout import photos


def test_only_scraped_site_image_hosts_are_fetched():
    assert photos.allowed("https://scontent-den2-1.xx.fbcdn.net/v/t39/abc.jpg")
    assert photos.allowed("https://img.ksl.com/x.jpg")
    assert not photos.allowed("http://scontent.xx.fbcdn.net/a.jpg")          # https only
    assert not photos.allowed("https://evil.example/fbcdn.net.jpg")
    assert not photos.allowed("https://fbcdn.net.evil.example/a.jpg")
    assert not photos.allowed("https://127.0.0.1/a.jpg")


def test_cache_saves_once_and_get_serves_copy(tmp_path, monkeypatch):
    monkeypatch.setattr(photos, "PHOTO_DIR", tmp_path)
    calls = []
    monkeypatch.setattr(photos, "fetch", lambda url: calls.append(url) or b"\xff\xd8jpeg")
    urls = ["https://a.fbcdn.net/1.jpg", "https://a.fbcdn.net/2.jpg"]
    assert photos.cache(7, urls) == 2 and photos.cache(7, urls) == 2
    assert len(calls) == 2                                                   # second pass uses the copies
    assert photos.get(7, 1, urls).read_bytes() == b"\xff\xd8jpeg"
    assert photos.get(7, 9, urls) is None


def test_facebook_placeholder_is_dropped():
    urls = ["https://scontent.fhio3-1.fna.fbcdn.net/m1/v/t0.65075-6/AQP24Vbw.png",
            "https://scontent.fhio3-1.fna.fbcdn.net/v/t39.30808-6/7626_n.jpg"]
    assert photos.real(urls) == urls[1:]

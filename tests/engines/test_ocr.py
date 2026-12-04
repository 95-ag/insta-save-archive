from insta_save.engines import ocr


def test_ocr_score_averages_box_confidences():
    rapid_result = [[None, "hello", 0.9], [None, "world", 0.7]]
    text, conf = ocr.ocr_score(rapid_result)
    assert text == "hello\nworld"
    assert abs(conf - 0.8) < 1e-9


def test_ocr_score_empty():
    assert ocr.ocr_score(None) == ("", None)
    assert ocr.ocr_score([]) == ("", None)


def test_slide_record_shape():
    rec = ocr.slide_record(2, "txt", 0.5, image="slides/ab/slide2.jpg")
    assert rec == {"slide": 2, "text": "txt", "ocr_confidence": 0.5,
                   "image": "slides/ab/slide2.jpg"}


def test_slide_record_empty_text_is_none():
    assert ocr.slide_record(1, "", None)["text"] is None


def test_ocr_score_text_without_scores():
    # boxes have text but no confidence score -> text returned, confidence None
    assert ocr.ocr_score([[None, "hello", None]]) == ("hello", None)


def test_extract_ocr_frames_subprocesses_use_devnull(monkeypatch, tmp_path):
    """Both yt-dlp and ffmpeg must get stdin=DEVNULL; ffmpeg also -nostdin."""
    import subprocess
    from insta_save.engines import ocr

    calls = []

    class _Result:
        returncode = 0
        stderr = ""

    def _fake_run(cmd, **kwargs):
        calls.append((cmd, kwargs))
        return _Result()

    monkeypatch.setattr(ocr.subprocess, "run", _fake_run)
    monkeypatch.setattr(ocr, "json_cookies_to_netscape", lambda *a, **k: None)
    ocr.extract_ocr_frames(ig_link="https://x/reel/AB/", shortcode="AB",
                           tmp_dir=str(tmp_path), cookies_json="c.json")
    assert len(calls) == 2, f"Expected 2 subprocess.run calls, got {len(calls)}"
    yt_cmd, yt_kw = calls[0]
    ff_cmd, ff_kw = calls[1]
    assert yt_kw.get("stdin") is subprocess.DEVNULL
    assert ff_kw.get("stdin") is subprocess.DEVNULL
    assert "-nostdin" in ff_cmd


def test_ocr_cookies_reads_expires_not_expirationDate(tmp_path):
    """extract_ocr_frames must produce a Netscape cookies file that carries the
    real `expires` timestamp, not 0.  The old private _netscape_cookies read
    `expirationDate` which is absent in session_cookies.json and always yielded 0.
    After the refactor, ocr.py calls the canonical json_cookies_to_netscape which
    reads `expires` — so the produced file must contain 1893456000."""
    import json

    cookies = [
        {
            "name": "sessionid",
            "value": "abc123",
            "domain": ".instagram.com",
            "path": "/",
            "secure": True,
            "expires": 1893456000,
        }
    ]
    json_path = tmp_path / "session_cookies.json"
    json_path.write_text(json.dumps(cookies))

    out_path = tmp_path / "cookies.txt"

    # ocr.py must no longer have a private _netscape_cookies helper — it must
    # delegate to the canonical converter from adapters.instagram.cookies.
    assert not hasattr(ocr, "_netscape_cookies"), (
        "_netscape_cookies should have been removed from ocr.py; "
        "use json_cookies_to_netscape from adapters.instagram.cookies instead"
    )

    # Verify the canonical converter (which ocr.py now calls) reads `expires`
    from insta_save.adapters.instagram.cookies import json_cookies_to_netscape
    json_cookies_to_netscape(str(json_path), str(out_path))
    content = out_path.read_text()
    assert "1893456000" in content, (
        "Canonical converter must preserve the `expires` timestamp; got:\n" + content
    )
    # Confirm the old bug is absent: expirationDate-reading code produced 0
    lines = [ln for ln in content.splitlines() if "sessionid" in ln]
    assert lines, "Expected a sessionid cookie line"
    assert "\t0\t" not in lines[0], (
        "Expires field is 0 — converter is still reading `expirationDate`; "
        "should read `expires`"
    )


def test_is_content_image_matches_15_family_excludes_profile_and_video():
    from insta_save.engines.ocr import _is_content_image
    base = "https://instagram.fblr22-1.fna.fbcdn.net/v"
    # content slides: -15 family, rotating host number
    assert _is_content_image(f"{base}/t51.82787-15/abc_n.jpg")
    assert _is_content_image(f"{base}/t51.71878-15/abc_n.jpg")
    assert _is_content_image(f"{base}/t51.75761-15/abc_n.jpg")  # the rotated marker that was missed
    # excluded: -19 profile/avatar (incl. same host number as a -19), and t39 video thumbs
    assert not _is_content_image(f"{base}/t51.2885-19/abc_n.jpg")
    assert not _is_content_image(f"{base}/t51.82787-19/abc_n.jpg")
    assert not _is_content_image(f"{base}/t39.30808-6/abc_n.jpg")
    assert not _is_content_image("")


def test_is_video_poster_matches_t39_family():
    from insta_save.engines.ocr import _is_video_poster
    base = "https://instagram.fblr22-1.fna.fbcdn.net/v"
    assert _is_video_poster(f"{base}/t39.30808-6/470_n.jpg")
    assert not _is_video_poster(f"{base}/t51.82787-15/abc_n.jpg")  # content image, not a poster
    assert not _is_video_poster(f"{base}/t51.2885-19/abc_n.jpg")   # profile
    assert not _is_video_poster("")


def test_content_image_urls_includes_video_posters_when_requested(monkeypatch):
    """With include_video_posters=True, a carousel's t39 video posters are collected as slides."""
    from insta_save.engines import ocr

    class _Img:
        def __init__(self, src): self._src = src
        def get_attribute(self, _): return self._src

    base = "https://instagram.fblr22-1.fna.fbcdn.net/v"
    imgs = [_Img(f"{base}/t39.30808-6/v1.jpg"), _Img(f"{base}/t39.30808-6/v2.jpg"),
            _Img(f"{base}/t51.2885-19/profile.jpg")]  # profile excluded

    class _Page:
        def query_selector_all(self, scope): return imgs

    urls_default = ocr._content_image_urls(_Page(), scope="ul img")
    urls_posters = ocr._content_image_urls(_Page(), scope="ul img", include_video_posters=True)
    assert urls_default == []                       # posters NOT collected by default
    assert len(urls_posters) == 2                   # both video posters, profile excluded
    assert all("t39.30808-6" in u for u in urls_posters)


def test_ogimage_fallback_picks_largest_matching_media_id():
    # content on t39.30808-6 (no -15 img). og:image gives the authoritative media id; pick the
    # LARGEST on-page <img> with that id (full res) — NOT the bigger feed-grid image (other id).
    og = "https://cdn/v/t39.30808-6/710746138_1572_x.jpg?stp=c240.0.72"
    big = "https://cdn/v/t39.30808-6/710746138_1664_a.jpg"
    imgs = [
        {"src": big, "w": 1200, "h": 1500},
        {"src": "https://cdn/v/t39.30808-6/710746138_9999_thumb.jpg", "w": 240, "h": 300},
        {"src": "https://cdn/v/t39.30808-6/999999999_feed.jpg", "w": 1638, "h": 2048},  # other id (feed)
        {"src": "https://cdn/v/t51.2885-19/profile.jpg", "w": 150, "h": 150},
    ]
    assert ocr._ogimage_fallback_url(og, imgs) == big


def test_ogimage_fallback_uses_og_url_when_no_onpage_match():
    og = "https://cdn/v/t39.30808-6/710746138_1_x.jpg?stp=c1"
    imgs = [{"src": "https://cdn/v/t39.30808-6/222_other.jpg", "w": 1080, "h": 1350}]
    assert ocr._ogimage_fallback_url(og, imgs) == og


def test_ogimage_fallback_none_when_no_og():
    assert ocr._ogimage_fallback_url(None, [{"src": "x", "w": 1, "h": 1}]) is None


def test_ogimage_fallback_returns_og_when_media_id_unparseable():
    og = "https://example.com/weird-image-url.png"
    assert ocr._ogimage_fallback_url(og, []) == og


def test_ytdlp_url_follows_option_terminator_ocr(monkeypatch, tmp_path):
    calls = []

    class _Result:
        returncode = 0
        stderr = ""

    monkeypatch.setattr(ocr.subprocess, "run", lambda cmd, **k: calls.append(cmd) or _Result())
    monkeypatch.setattr(ocr, "json_cookies_to_netscape", lambda *a, **k: None)
    link = "https://x/reel/AB/"
    ocr.extract_ocr_frames(
        ig_link=link, shortcode="AB", tmp_dir=str(tmp_path), cookies_json="c.json"
    )
    assert calls[0][-2:] == ["--", link]

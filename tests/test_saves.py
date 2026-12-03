import json
import threading
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer

import pytest

from recipebot import saves

KEY = "k" * 22
A = {"url": "https://a.example/soup", "title": "Soup", "ingredients": ["water"]}
B = {"url": "https://b.example/rice", "title": "Rice"}


def test_two_devices_do_not_overwrite_each_other(tmp_path):
    assert saves.update(tmp_path, KEY, {}) == [] and not list(tmp_path.iterdir())      # reading makes no file
    assert saves.update(tmp_path, KEY, {"add": [A]}) == [A]                            # the phone saves A
    assert saves.update(tmp_path, KEY, {"add": [B]}) == [B, A]                         # the tablet, which never saw A, saves B
    assert saves.update(tmp_path, KEY, {"add": [dict(A, title="changed")]}) == [B, A]  # already saved: kept as it is
    assert saves.update(tmp_path, KEY, {"remove": [A["url"]]}) == [B]
    assert saves.update(tmp_path, "z" * 22, {}) == []                                  # another key sees nothing
    assert json.loads((tmp_path / f"{KEY}.json").read_text(encoding="utf-8")) == [B]
    assert not list(tmp_path.glob("*.tmp"))


@pytest.mark.parametrize("ops", [
    [], {"add": "x"}, {"add": ["x"]}, {"add": [{"title": "no url"}]}, {"add": [{"url": "http://plain.example/"}]},
    {"add": [{"url": "javascript:alert(1)"}]}, {"remove": ["../../etc/passwd"]}, {"other": 1},
    {"add": [dict(A, steps=["x" * saves.MAX_ITEM])]}, {"add": [A] * (saves.MAX_ITEMS + 1)},
])
def test_bad_input_is_rejected_and_writes_nothing(tmp_path, ops):
    with pytest.raises(saves.Rejected):
        saves.update(tmp_path, KEY, ops)
    assert not list(tmp_path.iterdir())


def test_caps_on_list_size_and_number_of_lists(tmp_path, monkeypatch):
    monkeypatch.setattr(saves, "MAX_ITEMS", 2)
    saves.update(tmp_path, KEY, {"add": [A, B]})
    with pytest.raises(saves.Rejected):
        saves.update(tmp_path, KEY, {"add": [{"url": "https://c.example/"}]})
    monkeypatch.setattr(saves, "MAX_LISTS", 1)
    with pytest.raises(saves.Rejected):
        saves.update(tmp_path, "z" * 22, {"add": [A]})
    assert saves.update(tmp_path, KEY, {"remove": [B["url"]]}) == [A]                  # a list that exists still works


def test_http_endpoint(tmp_path):
    handler = type("H", (saves.Handler,), {"data_dir": tmp_path})
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{server.server_port}"

    def post(path, body):
        req = urllib.request.Request(base + path, data=body, method="POST")
        try:
            with urllib.request.urlopen(req, timeout=5) as res:
                return res.status, json.loads(res.read())
        except urllib.error.HTTPError as exc:
            return exc.code, json.loads(exc.read())

    try:
        assert post(f"/api/list/{KEY}", json.dumps({"add": [A]}).encode()) == (200, {"saved": [A]})
        assert post(f"/api/list/{KEY}", b"") == (200, {"saved": [A]})
        assert post(f"/api/list/{KEY}", b"not json")[0] == 400
        assert post("/api/list/short", b"{}")[0] == 404                                 # key too short
        assert post(f"/api/list/{KEY}/../x", b"{}")[0] == 404
        assert post(f"/api/list/{KEY}", b"x" * (saves.MAX_BODY + 1))[0] == 413
    finally:
        server.shutdown()

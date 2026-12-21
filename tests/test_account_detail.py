import time

from fastapi.testclient import TestClient

import app as m
import webauth


def test_account_detail_limits_and_clear(monkeypatch, tmp_path):
    accs = [{"id": "a1", "label": "A", "enabled": True, "ok": True, "cookies": {"c": "1"}},
            {"id": "a2", "label": "B", "enabled": True, "ok": True, "cookies": {"c": "1"}}]
    tasks = {
        "t1": {"id": "t1", "kind": "video", "account": "a1", "status": "completed", "created_at": 3, "elapsed": 100,
               "timing": {"muse": 80}, "url": "/media/v1.mp4", "prompt": "chó"},
        "t2": {"id": "t2", "kind": "video", "account": "a1", "status": "completed", "created_at": 2, "elapsed": 200},
        "t3": {"id": "t3", "kind": "video", "account": "a1", "status": "failed", "created_at": 1, "error": "hết hạn mức"},
        "t4": {"id": "t4", "kind": "image", "account": "a2", "status": "completed", "created_at": 4, "elapsed": 9},
    }
    monkeypatch.setattr(webauth, "get_current_user", lambda s: {"role": "member", "id": "u"})
    monkeypatch.setattr(m.store, "accounts", accs)
    monkeypatch.setattr(m.store, "tasks", tasks)
    monkeypatch.setattr(m, "LIMITS_FILE", str(tmp_path / "limits.json"))
    m.LIMITED.clear()
    until = time.time() + 3600
    m.LIMITED.update({("a1", "video"): until, ("a2", "video"): until})
    c = TestClient(m.app)
    try:
        listing = c.get("/admin/accounts").json()
        assert listing["stats"]["limited"] == 2
        assert next(a for a in listing["accounts"] if a["id"] == "a1")["limits"] == {"video": int(until)}

        d = c.get("/admin/accounts/a1/detail").json()
        assert d["kinds"] == {"video": {"total": 3, "completed": 2, "failed": 1, "avg_elapsed": 150.0, "avg_muse": 80.0}}
        assert [t["id"] for t in d["recent"]] == ["t1", "t2", "t3"] and d["recent"][0]["url"] == "/media/v1.mp4"
        assert "cookies" not in d["account"]  # never sent to the browser
        assert c.get("/admin/accounts/nope/detail").status_code == 404

        assert c.delete("/admin/accounts/a1/limits").json()["limits"] == {}
        assert ("a1", "video") not in m.LIMITED and ("a2", "video") in m.LIMITED  # only that account
        assert m._load_limits() == {("a2", "video"): until}  # file rewritten too
    finally:
        m.LIMITED.clear()

import app as m
from engine import MuseLimitError, limit_error


def test_limit_text_detected():
    assert limit_error("Muse: You've reached your daily video generation limit. Upgrade now.").hold == 6 * 3600
    assert limit_error("You’ve reached your weekly video generation limit").hold == 86400
    region = limit_error("Video không tạo được trên tài khoản này ở khu vực của bạn, nên mình không làm được video")
    assert region.hold == 7 * 86400 and "khu vực" in str(region)
    assert limit_error("Đây là video con chó phơi nắng của bạn.") is None


def test_limit_hops_only_in_auto_mode(monkeypatch, tmp_path):
    monkeypatch.setattr(m, "LIMITS_FILE", str(tmp_path / "limits.json"))
    accs = [{"id": i, "label": i, "enabled": True, "cookies": {"c": 1}} for i in ("a", "b", "c")]
    monkeypatch.setattr(m.store, "accounts", accs)
    m.LIMITED.clear()
    order = iter(["a", "b", "c"])
    tried = []

    class Pool:
        def acquire(self, account_id=None, exclude=(), **kw):
            if account_id: return accs[0]
            for aid in order:
                if aid not in exclude: return next(x for x in accs if x["id"] == aid)
            raise m.MuseGenerationError("busy")
        def release(self, aid): pass

    clock = [0.0]
    monkeypatch.setattr(m.time, "monotonic", lambda: clock[0])
    budgets = []

    def gen(cookies, prompt, account_id=None, timeout=None, **kw):
        tried.append(account_id); budgets.append(timeout)
        clock[0] += 50  # each limited account burns 50s of a 60s window
        if account_id in ("a", "b"): raise MuseLimitError("Tài khoản hết hạn mức: daily video generation limit")
        return {"filename": "x.mp4", "size": 1, "kind": "video"}

    monkeypatch.setattr(m, "ACCOUNT_POOL", Pool())
    monkeypatch.setattr(m, "_renew_and_persist", lambda *a, **k: None)
    monkeypatch.setattr(m, "_sync_cookies", lambda *a: None)
    monkeypatch.setattr(m.store, "mark", lambda *a: None)
    for name in ("start", "generate", "reset_thread", "close_current_page"):
        monkeypatch.setattr(m.engine, name, gen if name == "generate" else (lambda *a, **k: None))
    monkeypatch.setattr("account_media.index_result", lambda *a: None)

    import pytest
    with pytest.raises(MuseLimitError):  # explicit account: never replaced
        m._run_generation_locked("p", "video", 60, account_id="a")
    assert tried == ["a"]

    switched = []
    res, used = m._run_generation_locked("p", "video", 60, on_account=switched.append)  # auto mode hops
    assert used == "c" and tried == ["a", "b", "c"] and switched == ["b", "c"]
    tm = res["timing"]  # per-phase seconds reach the task; b (limited) then c (a was already excluded)
    assert tm["attempts"] == 2 and {"account_wait", "failed_tries", "renew"} <= tm.keys()
    assert m._limited_ids("video") == {"a", "b"} and m._limited_ids("image") == set()
    assert budgets[-1] >= 59  # account c gets the full window, not what a and b left over
    m.LIMITED.clear()
    m.LIMITED.update(m._load_limits())  # survives a restart
    assert m._limited_ids("video") == {"a", "b"}
    m.LIMITED.clear()

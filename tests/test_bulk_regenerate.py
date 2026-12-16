from fastapi.testclient import TestClient
import app as m
import webauth


def test_bulk_regenerate(monkeypatch):
    tasks = {"t1": {"id": "t1", "kind": "video", "prompt": "chó phơi nắng", "account": "acc1", "status": "completed"}}
    calls = []

    async def fake_video(req, _=None):
        calls.append(("video", req.prompt, req.account_id, req.generation_mode)); return {"id": "new_v"}

    class Resp:
        body = b'{"id": "new_i"}'

    def fake_image(req, idempotency_key=None, _=None):
        calls.append(("image", req.prompt, req.account_id, req.generation_mode)); return Resp()

    monkeypatch.setattr(webauth, "get_current_user", lambda s: {"role": "owner", "id": "u"})
    monkeypatch.setattr(m.store, "get_task", lambda tid: tasks.get(tid))
    monkeypatch.setattr(m.store, "update_task", lambda tid, **kw: None)
    monkeypatch.setitem(m.__dict__, "create_video", fake_video)
    monkeypatch.setitem(m.__dict__, "create_image_task", fake_image)
    c = TestClient(m.app)

    r = c.post("/admin/tasks/regenerate", json={"ids": ["t1", "missing"]}).json()
    assert r["created"] == ["new_v"] and r["errors"][0]["id"] == "missing"
    assert calls[-1][0] == "video" and calls[-1][2] == "acc1" and calls[-1][3] == "independent"

    r = c.post("/admin/tasks/regenerate", json={"ids": ["t1"], "kind": "image", "account_id": "auto"}).json()
    assert r["created"] == ["new_i"] and calls[-1][:3] == ("image", calls[-1][1], None)

    assert c.post("/admin/tasks/regenerate", json={"ids": []}).status_code == 400

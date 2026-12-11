import os, time
from account_media import purge_old_videos


def test_purge_old_videos(tmp_path):
    old_age = time.time() - 31 * 86400
    for name in ("old.mp4", "new.mp4", "old.png"):
        (tmp_path / name).write_bytes(b"x")
    os.utime(tmp_path / "old.mp4", (old_age, old_age))
    os.utime(tmp_path / "old.png", (old_age, old_age))
    acc = tmp_path / "accounts" / "a1"; acc.mkdir(parents=True)
    (acc / "old.mp4").write_bytes(b"x")

    assert purge_old_videos(tmp_path, 30) == ["old.mp4"]
    assert not (tmp_path / "old.mp4").exists() and not (acc / "old.mp4").exists()
    assert (tmp_path / "new.mp4").exists() and (tmp_path / "old.png").exists()
    assert purge_old_videos(tmp_path, 0) == []

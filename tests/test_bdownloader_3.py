from __future__ import annotations

import asyncio
import importlib.util
import json
import sys
import types
from enum import Enum
from pathlib import Path

import pytest


class _FakeAudioQuality(Enum):
    _64K = 30216
    _132K = 30232
    _192K = 30280


class _FakeVideoDownloadURLDataDetecter:
    def __init__(self, data):
        self.data = data

    def detect_best_streams(self):
        dash = self.data.get("dash") or {}
        audios = dash.get("audio") or []
        videos = dash.get("video") or []
        for audio in audios:
            _FakeAudioQuality(audio["id"])
        best_video = max(videos, key=lambda x: x.get("bandwidth", 0))
        best_audio = max(audios, key=lambda x: x.get("bandwidth", 0))
        return [
            types.SimpleNamespace(url=best_video.get("baseUrl") or best_video.get("base_url")),
            types.SimpleNamespace(url=best_audio.get("baseUrl") or best_audio.get("base_url")),
        ]


def _load_bdownloader(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    monkeypatch.chdir(tmp_path)
    fake_video = types.SimpleNamespace(
        AudioQuality=_FakeAudioQuality,
        VideoDownloadURLDataDetecter=_FakeVideoDownloadURLDataDetecter,
    )
    fake_bili = types.ModuleType("bilibili_api")
    fake_bili.Credential = object
    fake_bili.cheese = types.SimpleNamespace()
    fake_bili.video = fake_video
    fake_bili.sync = lambda x: x
    fake_bili.login_v2 = types.SimpleNamespace()

    fake_tqdm = types.ModuleType("tqdm")
    fake_tqdm.tqdm = lambda *a, **kw: None

    monkeypatch.setitem(sys.modules, "bilibili_api", fake_bili)
    monkeypatch.setitem(sys.modules, "tqdm", fake_tqdm)

    root = Path(__file__).resolve().parents[1]
    spec = importlib.util.spec_from_file_location("bdownloader_3_test", root / "bdownloader_3.0.py")
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_process_episode_handles_unknown_audio_quality_100010(monkeypatch, tmp_path):
    mod = _load_bdownloader(monkeypatch, tmp_path)
    mod.ensure_dirs()

    downloaded = []

    async def fake_download_file(url, dest, *_args, **_kwargs):
        downloaded.append(url)
        Path(dest).parent.mkdir(parents=True, exist_ok=True)
        Path(dest).write_bytes(b"data")

    monkeypatch.setattr(mod, "download_file", fake_download_file)
    monkeypatch.setattr(mod, "ffmpeg_merge", lambda *_a, **_kw: True)

    class _FakeEp:
        def get_epid(self):
            return 101

        async def get_meta(self):
            return {"title": "第一课", "duration": 60}

        async def get_download_url(self):
            return {
                "dash": {
                    "video": [
                        {"id": 80, "bandwidth": 2000, "baseUrl": "https://example.com/v80.m4s"},
                    ],
                    "audio": [
                        {"id": 100010, "bandwidth": 500, "baseUrl": "https://example.com/a100010.m4s"},
                        {"id": 30280, "bandwidth": 300, "baseUrl": "https://example.com/a30280.m4s"},
                    ],
                }
            }

    res = asyncio.run(
        mod.process_episode(
            _FakeEp(),
            position_index=1,
            total_count=1,
            semaphore=asyncio.Semaphore(1),
            course_folder="course1",
            original_index=1,
        )
    )
    assert res["success"] is True
    assert "https://example.com/v80.m4s" in downloaded
    assert any("example.com/a" in u for u in downloaded)


def test_process_episode_writes_error_json_without_dumps_typeerror(monkeypatch, tmp_path):
    mod = _load_bdownloader(monkeypatch, tmp_path)
    mod.ensure_dirs()

    class _FailingEp:
        def get_epid(self):
            return 202

        async def get_meta(self):
            return {"title": "失败课", "duration": 10}

        async def get_download_url(self):
            raise RuntimeError("network boom")

    res = asyncio.run(
        mod.process_episode(
            _FailingEp(),
            position_index=1,
            total_count=1,
            semaphore=asyncio.Semaphore(1),
            course_folder="course1",
            original_index=2,
        )
    )
    assert res["success"] is False
    err_file = tmp_path / "download" / "failed" / "002_error.json"
    assert err_file.exists()
    payload = json.loads(err_file.read_text(encoding="utf-8"))
    assert payload["error"] == "network boom"
    assert payload["original_index"] == 2

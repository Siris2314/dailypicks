import tomllib

from etf_research import hardware
from etf_research.config import load_config


def test_recommend_by_vram():
    assert hardware.recommend(None).model == "qwen3:4b"
    assert hardware.recommend(4).model == "qwen3:4b"
    assert hardware.recommend(8).model == "qwen3:8b"
    assert hardware.recommend(16).model == "qwen3:14b"
    assert hardware.recommend(24).model == "qwen3:30b"


def test_detect_parses_nvidia_smi(monkeypatch):
    monkeypatch.setattr(hardware, "_run", lambda cmd: "Some GPU, 8188\nBigger GPU, 24564\n" if cmd[0] == "nvidia-smi" else None)
    hw = hardware.detect()
    assert hw.gpu == "Bigger GPU" and hw.vram_gb == 24.0


def test_detect_without_gpu(monkeypatch):
    monkeypatch.setattr(hardware, "_run", lambda cmd: None)
    monkeypatch.setattr(hardware.platform, "system", lambda: "Linux")
    assert hardware.detect() == hardware.Hardware(gpu=None, vram_gb=None)


def test_write_local_config_keeps_other_settings(tmp_path):
    (tmp_path / "config.toml").write_text('[ollama]\nmodel = "qwen3:8b"\n')
    local = tmp_path / "config.local.toml"
    local.write_text('[ollama]\nthink = true\nmodel = "old"\n\n[news.feeds]\n"My Feed" = "https://example.com/rss"\n')
    hardware.write_local_config(local, {"model": "qwen3:14b", "num_ctx": 16384})
    data = tomllib.loads(local.read_text())
    assert data["ollama"] == {"think": True, "model": "qwen3:14b", "num_ctx": 16384}
    assert data["news"]["feeds"] == {"My Feed": "https://example.com/rss"}
    cfg = load_config(tmp_path / "config.toml")
    assert (cfg.ollama.model, cfg.ollama.num_ctx, cfg.ollama.think) == ("qwen3:14b", 16384, True)
    assert cfg.news.feeds == {"My Feed": "https://example.com/rss"}

"""AI Oyun Test & İpucu Ajanı yapılandırma yönetimi."""

import json
import os
from typing import Any, Dict

BASE_DIR = "/sgoinfre/ahelman/ai-game-agent"
TMP_DIR = os.path.join(BASE_DIR, "tmp")
REPORTS_DIR = os.path.join(BASE_DIR, "reports")
CONFIG_FILE = os.path.join(BASE_DIR, "settings.json")
LATEST_SCREEN_PATH = os.path.join(TMP_DIR, "latest_screen.jpg")
LATEST_GRID_PATH = os.path.join(TMP_DIR, "latest_screen_grid.jpg")
LATEST_BOARD_PATH = os.path.join(TMP_DIR, "latest_board.jpg")
LATEST_AUDIO_PATH = os.path.join(TMP_DIR, "latest_audio.wav")
STOCKFISH_PATH = os.path.join(BASE_DIR, "bin", "stockfish")

DEFAULT_SETTINGS: Dict[str, Any] = {
    "backend": "gemini",
    "gemini_api_key": "",
    "gemini_model": "gemini-3.5-flash-lite",
    "thinking_budget": 256,
    "chess_engine_assist": True,
    "fast_chess_engine": True,
    "stockfish_time": 0.25,
    "stockfish_threads": 2,
    "stockfish_hash_mb": 32,
    "gemini_fallback_models": [
        "gemini-3.5-flash-lite",
        "gemini-flash-lite-latest",
        "gemini-3.1-flash-lite-preview",
    ],
    "ollama_url": "http://127.0.0.1:11434",
    "ollama_model": "qwen2.5vl:3b",
    "cdp_url": "http://127.0.0.1:9222",
    "audio_enabled": True,
    "audio_seconds": 0.6,
    "step_interval": 0.4,
    "max_steps": 250,
    "tts_enabled": False,
    "show_grid": True,
    "mode": "hint",
    "task_prompt": (
        "Açık Chrome sekmesindeki oyunu takip et. Görüntüyü ve oyun sesini "
        "değerlendirerek oyuncuya kısa, net Türkçe ipucu ver veya test adımı öner."
    ),
}


def ensure_dirs() -> None:
    """Gerekli geçici ve rapor dizinlerini yalnızca /sgoinfre altında oluşturur."""
    for path in (BASE_DIR, TMP_DIR, REPORTS_DIR):
        os.makedirs(path, exist_ok=True)


def load_settings() -> Dict[str, Any]:
    """Ayarları settings.json ve ortam değişkenlerinden yükler."""
    ensure_dirs()
    settings = dict(DEFAULT_SETTINGS)
    if os.path.exists(CONFIG_FILE):
        try:
            with open(CONFIG_FILE, "r", encoding="utf-8") as handle:
                loaded = json.load(handle)
            if isinstance(loaded, dict):
                settings.update(loaded)
        except Exception:
            pass
    if not settings.get("gemini_api_key"):
        settings["gemini_api_key"] = os.environ.get("GEMINI_API_KEY", "").strip()
    return settings


def save_settings(settings: Dict[str, Any]) -> None:
    """Ayarları settings.json dosyasına güvenli izinlerle (0600) kaydeder."""
    ensure_dirs()
    merged = dict(DEFAULT_SETTINGS)
    merged.update(settings)
    with open(CONFIG_FILE, "w", encoding="utf-8") as handle:
        json.dump(merged, handle, ensure_ascii=False, indent=2)
    try:
        os.chmod(CONFIG_FILE, 0o600)
    except OSError:
        pass

"""PipeWire / PulseAudio üzerinden bilgisayar iç sesini yakalayan ve analiz eden modül."""

import math
import os
import shutil
import signal
import struct
import subprocess
import time
import wave
from typing import Any, Dict, List, Optional

import numpy as np

from config import LATEST_AUDIO_PATH, ensure_dirs


def _run_pactl(args: List[str], timeout: float = 2.5) -> str:
    """pactl komutunu çalıştırıp stdout döndürür."""
    if not shutil.which("pactl"):
        return ""
    try:
        res = subprocess.run(
            ["pactl", *args],
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )
        if res.returncode == 0:
            return res.stdout.strip()
    except Exception:
        pass
    return ""


_CACHED_MONITOR_SOURCE: Optional[str] = None
_CACHED_MONITOR_TS: float = 0.0
_MONITOR_CACHE_TTL: float = 30.0


def find_monitor_source(force_refresh: bool = False) -> Optional[str]:
    """Varsayılan ses çıkışının .monitor kaynağını bulur ve 30 sn önbellekler."""
    global _CACHED_MONITOR_SOURCE, _CACHED_MONITOR_TS
    now = time.monotonic()
    if (
        not force_refresh
        and _CACHED_MONITOR_SOURCE
        and (now - _CACHED_MONITOR_TS) < _MONITOR_CACHE_TTL
    ):
        return _CACHED_MONITOR_SOURCE

    sources_raw = _run_pactl(["list", "short", "sources"])
    if not sources_raw:
        return None

    monitors: List[Dict[str, str]] = []
    for line in sources_raw.splitlines():
        parts = line.split("\t")
        if len(parts) < 2:
            continue
        name = parts[1].strip()
        state = parts[-1].strip()
        if name.endswith(".monitor"):
            monitors.append({"name": name, "state": state})

    if not monitors:
        return None

    chosen: Optional[str] = None
    default_sink = _run_pactl(["get-default-sink"])
    if default_sink:
        expected = f"{default_sink}.monitor"
        for item in monitors:
            if item["name"] == expected:
                chosen = expected
                break

    if chosen is None:
        for item in monitors:
            if item["state"] == "RUNNING":
                chosen = item["name"]
                break

    if chosen is None:
        chosen = monitors[0]["name"]

    _CACHED_MONITOR_SOURCE = chosen
    _CACHED_MONITOR_TS = now
    return chosen


def _fix_wav_header_if_needed(wav_path: str) -> None:
    """Sinyal ile durdurulan kayıtlarda RIFF/data boyut alanlarını onarır."""
    if not os.path.exists(wav_path):
        return
    file_size = os.path.getsize(wav_path)
    if file_size < 44:
        return
    with open(wav_path, "r+b") as fh:
        header = fh.read(44)
        if header[:4] != b"RIFF" or header[8:12] != b"WAVE":
            return
        riff_size = struct.unpack("<I", header[4:8])[0]
        data_pos = header.find(b"data")
        if data_pos != -1 and data_pos + 8 <= 44:
            data_size = struct.unpack("<I", header[data_pos + 4 : data_pos + 8])[0]
            actual_data = file_size - (data_pos + 8)
            if riff_size == 0xFFFFFFFF or riff_size == 0 or data_size == 0xFFFFFFFF or data_size > actual_data:
                fh.seek(4)
                fh.write(struct.pack("<I", max(0, file_size - 8)))
                fh.seek(data_pos + 4)
                fh.write(struct.pack("<I", max(0, actual_data)))


def record_audio(
    duration: float = 2.5,
    out_path: str = LATEST_AUDIO_PATH,
    source_name: Optional[str] = None,
) -> Dict[str, Any]:
    """Sistem iç sesinden kısa bir WAV kaydı alır."""
    ensure_dirs()
    source = source_name or find_monitor_source()
    if not source:
        return {
            "ok": False,
            "error": "PipeWire/PulseAudio .monitor ses kaynağı bulunamadı.",
            "source": None,
            "wav_path": None,
        }

    if os.path.exists(out_path):
        try:
            os.remove(out_path)
        except OSError:
            pass

    duration = max(0.5, min(float(duration), 15.0))
    pw_record = shutil.which("pw-record")
    parec = shutil.which("parec")

    if pw_record:
        cmd = [
            pw_record,
            "--target",
            source,
            "--rate",
            "16000",
            "--channels",
            "1",
            "--format",
            "s16",
            out_path,
        ]
        try:
            proc = subprocess.Popen(
                cmd,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.PIPE,
            )
            time.sleep(duration)
            proc.send_signal(signal.SIGINT)
            try:
                proc.wait(timeout=2.0)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait(timeout=1.0)
            _fix_wav_header_if_needed(out_path)
            if os.path.exists(out_path) and os.path.getsize(out_path) > 44:
                return {"ok": True, "source": source, "wav_path": out_path, "duration": duration}
            err_txt = ""
            if proc.stderr:
                err_txt = proc.stderr.read().decode("utf-8", errors="ignore").strip()
            return {
                "ok": False,
                "error": f"pw-record ses verisi üretemedi ({err_txt or 'boş dosya'}).",
                "source": source,
                "wav_path": None,
            }
        except Exception as exc:
            return {"ok": False, "error": f"pw-record hatası: {exc}", "source": source, "wav_path": None}

    if parec:
        cmd = [
            parec,
            f"--device={source}",
            "--rate=16000",
            "--channels=1",
            "--format=s16le",
        ]
        try:
            proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
            time.sleep(duration)
            proc.terminate()
            raw_pcm, _ = proc.communicate(timeout=2.0)
            if len(raw_pcm) < 320:
                return {"ok": False, "error": "parec boş ses döndürdü.", "source": source, "wav_path": None}
            with wave.open(out_path, "wb") as wf:
                wf.setnchannels(1)
                wf.setsampwidth(2)
                wf.setframerate(16000)
                wf.writeframes(raw_pcm)
            return {"ok": True, "source": source, "wav_path": out_path, "duration": duration}
        except Exception as exc:
            return {"ok": False, "error": f"parec hatası: {exc}", "source": source, "wav_path": None}

    return {"ok": False, "error": "Sistemde pw-record veya parec bulunamadı.", "source": source, "wav_path": None}


def analyze_wav(wav_path: str) -> Dict[str, Any]:
    """WAV dosyasındaki ses seviyesini, pik olaylarını ve baskın frekansı analiz eder."""
    if not wav_path or not os.path.exists(wav_path):
        return {
            "ok": False,
            "is_silent": True,
            "rms_db": -90.0,
            "peak_db": -90.0,
            "event_peaks": 0,
            "dominant_freq_hz": 0,
            "summary_tr": "Ses dosyası mevcut değil.",
        }

    try:
        with wave.open(wav_path, "rb") as wf:
            rate = wf.getframerate()
            channels = wf.getnchannels()
            n_frames = wf.getnframes()
            raw = wf.readframes(n_frames)
    except Exception as exc:
        return {
            "ok": False,
            "is_silent": True,
            "rms_db": -90.0,
            "peak_db": -90.0,
            "event_peaks": 0,
            "dominant_freq_hz": 0,
            "summary_tr": f"Ses okuma hatası: {exc}",
        }

    if len(raw) < 4:
        return {
            "ok": True,
            "is_silent": True,
            "rms_db": -90.0,
            "peak_db": -90.0,
            "event_peaks": 0,
            "dominant_freq_hz": 0,
            "summary_tr": "Ses verisi boş / tamamen sessiz.",
        }

    samples = np.frombuffer(raw, dtype=np.int16).astype(np.float32) / 32768.0
    if channels > 1:
        samples = samples.reshape(-1, channels).mean(axis=1)

    rms = float(np.sqrt(np.mean(np.square(samples)))) if len(samples) else 0.0
    peak = float(np.max(np.abs(samples))) if len(samples) else 0.0
    rms_db = 20.0 * math.log10(max(rms, 1e-6))
    peak_db = 20.0 * math.log10(max(peak, 1e-6))
    is_silent = rms_db < -50.0 and peak_db < -38.0

    # 50 ms pencerelerde ani ses efekti / darbe piki sayımı
    win_size = max(1, int(rate * 0.05))
    usable = (len(samples) // win_size) * win_size
    event_peaks = 0
    if usable >= win_size * 3:
        chunks = samples[:usable].reshape(-1, win_size)
        chunk_rms = np.sqrt(np.mean(np.square(chunks), axis=1))
        baseline = float(np.median(chunk_rms))
        threshold = max(0.015, baseline * 2.5)
        above = chunk_rms > threshold
        # Yükselen kenarları say
        transitions = np.logical_and(above[1:], np.logical_not(above[:-1]))
        event_peaks = int(np.sum(transitions)) + (1 if above[0] else 0)

    dominant_freq_hz = 0
    if not is_silent and len(samples) >= 256:
        windowed = samples * np.hanning(len(samples))
        spectrum = np.abs(np.fft.rfft(windowed))
        freqs = np.fft.rfftfreq(len(windowed), d=1.0 / rate)
        if len(spectrum) > 2:
            # DC bileşenini atla
            idx = int(np.argmax(spectrum[1:])) + 1
            dominant_freq_hz = int(round(float(freqs[idx])))

    if is_silent:
        summary_tr = f"Ses yok / sessiz ({rms_db:.1f} dB)."
    else:
        summary_tr = (
            f"Oyun sesi algılandı (Ort: {rms_db:.1f} dB, Pik: {peak_db:.1f} dB, "
            f"{event_peaks} ses efekti/darbe, baskın frekans ~{dominant_freq_hz} Hz)."
        )

    return {
        "ok": True,
        "is_silent": is_silent,
        "rms_db": round(rms_db, 1),
        "peak_db": round(peak_db, 1),
        "event_peaks": event_peaks,
        "dominant_freq_hz": dominant_freq_hz,
        "summary_tr": summary_tr,
        "wav_path": wav_path,
    }


def record_and_analyze(
    duration: float = 2.5,
    out_path: str = LATEST_AUDIO_PATH,
    source_name: Optional[str] = None,
) -> Dict[str, Any]:
    """Kayıt alır ve analiz sonucunu tek sözlük olarak döndürür."""
    rec = record_audio(duration=duration, out_path=out_path, source_name=source_name)
    if not rec.get("ok"):
        return {
            "ok": False,
            "is_silent": True,
            "rms_db": -90.0,
            "peak_db": -90.0,
            "event_peaks": 0,
            "dominant_freq_hz": 0,
            "source": rec.get("source"),
            "wav_path": None,
            "summary_tr": rec.get("error", "Ses yakalanamadı."),
        }
    analysis = analyze_wav(rec["wav_path"])
    analysis["source"] = rec.get("source")
    return analysis

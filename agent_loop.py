"""Asenkron ajan döngüsü, odak güvenliği, stuck koruması, TTS ve Markdown raporlayıcı."""

from datetime import datetime
import os
import shutil
import subprocess
import threading
import time
from typing import Any, Callable, Dict, List, Optional

import numpy as np

from ai_brain import analyze_frame, close_engines, solve_tracked_board
from audio_listener import record_and_analyze
from chrome_bridge import ChromeBridge, ChromeTarget, FailSafeError
from config import REPORTS_DIR, ensure_dirs, load_settings

try:
    import chess
except Exception:
    chess = None

_TTS_LOCK = threading.Lock()
_TTS_PROC: Optional[subprocess.Popen] = None


def speak_tr(text: str) -> None:
    """Türkçe metni spd-say veya espeak ile engellemeden ve biriktirmeden sesli okur."""
    global _TTS_PROC
    clean = " ".join(text.split())[:220]
    if not clean:
        return
    with _TTS_LOCK:
        if _TTS_PROC is not None and _TTS_PROC.poll() is None:
            try:
                _TTS_PROC.terminate()
            except Exception:
                pass
        if shutil.which("spd-say"):
            try:
                _TTS_PROC = subprocess.Popen(
                    ["spd-say", "-l", "tr", "-r", "25", clean],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                )
                return
            except Exception:
                pass
        if shutil.which("espeak"):
            try:
                _TTS_PROC = subprocess.Popen(
                    ["espeak", "-v", "tr", "-s", "190", clean],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                )
            except Exception:
                pass


def _count_sq_matches(board: "chess.Board", sq_map: Dict[str, str]) -> int:
    matches = 0
    for sq in chess.SQUARES:
        piece = board.piece_at(sq)
        sym = "." if piece is None else ("W" if piece.color == chess.WHITE else "B")
        if sq_map.get(chess.square_name(sq)) == sym:
            matches += 1
    return matches


class AgentRunner:
    """Chrome sekmesini izleyip ses/görüntü/tahta analizi ve güvenli aksiyonlar yürüten ajan."""

    def __init__(
        self,
        on_log: Optional[Callable[[str], None]] = None,
        on_step: Optional[Callable[[Dict[str, Any]], None]] = None,
        on_status: Optional[Callable[[str], None]] = None,
    ) -> None:
        self.bridge = ChromeBridge()
        self.on_log = on_log or (lambda msg: print(msg, flush=True))
        self.on_step = on_step or (lambda _data: None)
        self.on_status = on_status or (lambda _st: None)
        self._stop_event = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self.history: List[str] = []
        self.report_path: Optional[str] = None
        self.step_count = 0
        self._last_sig: Optional[np.ndarray] = None
        self._last_action_desc = ""
        self._last_did_move = False
        self._stuck_count = 0
        self.blocked_moves: List[str] = []
        self._tracked_board: Optional[Any] = None
        self._prev_board: Optional[Any] = None
        self._tracked_orient: Optional[str] = None
        self._last_our_move_ts: float = 0.0
        self._stable_sq_map: Optional[Dict[str, str]] = None
        self._mismatch_streak: int = 0
        self._last_sent_uci: str = ""
        self._move_retry_count: int = 0
        self._last_status_emitted: str = ""

    def _reset_tracker(self) -> None:
        self._tracked_board = None
        self._prev_board = None
        self._tracked_orient = None
        self._last_our_move_ts = 0.0
        self._stable_sq_map = None
        self._mismatch_streak = 0
        self._last_sent_uci = ""
        self._move_retry_count = 0
        self._last_status_emitted = ""

    def _emit_status(self, status: str) -> None:
        if status != self._last_status_emitted:
            self._last_status_emitted = status
            self.on_status(status)

    def _sync_tracked_board(self, board_info: Optional[Dict[str, Any]]) -> str:
        """
        Canlı piksel haritasını kare kararlılığı (animasyon filtresi) ve TAM 64/64
        eşleşme ile takip edilen chess.Board'a bağlar.
        Dönüş:
          - 'ready': Konum 64/64 doğrulandı ve sıra bizde (Stockfish anında oynar)
          - 'wait_opponent': Sıra rakipte veya animasyon/kararlılık bekleniyor (VLM/tıklama atla)
          - 'unknown': Konum henüz kilitlenmedi veya kalıcı olarak çelişti (VLM'e sor)
        """
        if chess is None or not board_info or board_info.get("type") != "chess":
            self._reset_tracker()
            return "unknown"
        sq_map = board_info.get("square_map") or {}
        if not sq_map:
            return "unknown"
        orient = str(board_info.get("orientation") or "white").lower()
        my_color = chess.WHITE if orient == "white" else chess.BLACK

        # 0) Yön değiştiyse sıfırla
        if self._tracked_board is not None and self._tracked_orient != orient:
            self._reset_tracker()

        # 1) Kare kararlılığı: animasyon ortasındaki kareyi (örn. f7->f5 giderken f6!) asla kabul etme
        is_stable = (self._stable_sq_map == sq_map)
        self._stable_sq_map = dict(sq_map)

        # 2) Henüz takipçi yoksa: başlangıç pozisyonu 64/64 ise VLM çağırmadan kilitle
        if self._tracked_board is None:
            start_board = chess.Board()
            if board_info.get("occupied_count", 0) == 32 and _count_sq_matches(start_board, sq_map) == 64:
                self._tracked_board = start_board
                self._prev_board = None
                self._tracked_orient = orient
                self._mismatch_streak = 0
                return "ready" if start_board.turn == my_color else "wait_opponent"
            return "unknown"

        cur_score = _count_sq_matches(self._tracked_board, sq_map)
        if cur_score == 64:
            self._mismatch_streak = 0
            if self._tracked_board.is_game_over():
                return "ready"
            if self._tracked_board.turn == my_color:
                return "ready"
            self._move_retry_count = 0
            self._last_sent_uci = ""
            return "wait_opponent"

        # 3) Kare henüz sabit değilse (taş hareket halinde / animasyon), bir sonraki poll'u bekle
        if not is_stable:
            return "wait_opponent"

        # 4) Bizim son hamlemiz ekrana yansımadıysa (tıklama kaçtıysa) >=1.2s sonra geri al
        if self._prev_board is not None and self._tracked_board.turn != my_color:
            prev_score = _count_sq_matches(self._prev_board, sq_map)
            if prev_score == 64:
                if (time.monotonic() - self._last_our_move_ts) < 1.2:
                    return "wait_opponent"
                self._tracked_board = self._prev_board.copy()
                self._prev_board = None
                self._mismatch_streak = 0
                return "ready" if self._tracked_board.turn == my_color else "wait_opponent"

        # 5) Sabit karede TAM 64/64 eşleşen tek yasal rakip hamlesini ara (asla 62/64 kabul etme!)
        exact_moves = []
        for mv in self._tracked_board.legal_moves:
            self._tracked_board.push(mv)
            if _count_sq_matches(self._tracked_board, sq_map) == 64:
                exact_moves.append(mv)
            self._tracked_board.pop()
            if len(exact_moves) > 1:
                break

        if len(exact_moves) == 1:
            self._prev_board = None
            self._mismatch_streak = 0
            self._move_retry_count = 0
            self._last_sent_uci = ""
            self._tracked_board.push(exact_moves[0])
            if self._tracked_board.is_game_over():
                return "ready"
            return "ready" if self._tracked_board.turn == my_color else "wait_opponent"

        # 6) Kendi hamlemiz ekrana yansımadan rakip farklı bir şey yapmış olamaz:
        #    önceki konumdan tekil 64/64 geçiş varsa (tıklamamız boşa gitti ama oyun ilerledi) kurtar
        if self._prev_board is not None:
            prev_exact = []
            for mv in self._prev_board.legal_moves:
                self._prev_board.push(mv)
                if _count_sq_matches(self._prev_board, sq_map) == 64:
                    prev_exact.append(mv)
                self._prev_board.pop()
                if len(prev_exact) > 1:
                    break
            if len(prev_exact) == 1:
                self._tracked_board = self._prev_board.copy()
                self._tracked_board.push(prev_exact[0])
                self._prev_board = None
                self._mismatch_streak = 0
                return "ready" if self._tracked_board.turn == my_color else "wait_opponent"

        # 7) Tek karelik geçici parazit/animasyon yüzünden Stockfish'i hemen bırakma!
        self._mismatch_streak += 1
        if self._mismatch_streak < 3:
            return "wait_opponent"

        # 3 ardışık sabit kare de çelişti (yeni oyun, manuel müdahale, vb.) -> VLM'e düş
        self._reset_tracker()
        return "unknown"

    def is_running(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def stop(self, wait_timeout: float = 0.0) -> None:
        self._stop_event.set()
        self._emit_status("Durduruluyor...")
        if wait_timeout > 0.0 and self._thread is not None and self._thread.is_alive():
            if threading.current_thread() is not self._thread:
                self._thread.join(timeout=wait_timeout)

    def _init_report(self, target: ChromeTarget, settings: Dict[str, Any]) -> str:
        ensure_dirs()
        ts = datetime.now().strftime("%Y%m%d_%H%M%S")
        path = os.path.join(REPORTS_DIR, f"session_{ts}.md")
        with open(path, "w", encoding="utf-8") as fh:
            fh.write("# AI Web Oyun Test & İpucu Oturum Raporu\n\n")
            fh.write(f"- **Başlangıç:** {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}\n")
            fh.write(f"- **Hedef:** {target.label}\n")
            fh.write(f"- **Mod:** {settings.get('mode', 'hint')}\n")
            fh.write(
                f"- **Model:** {settings.get('backend')} "
                f"({settings.get('gemini_model') if settings.get('backend') == 'gemini' else settings.get('ollama_model')})\n"
            )
            fh.write(f"- **Hedef / Senaryo:** {settings.get('task_prompt', '')}\n\n---\n\n")
        return path

    def _append_report(self, step_data: Dict[str, Any]) -> None:
        if not self.report_path:
            return
        res = step_data["result"]
        binfo = step_data["capture"].get("board_info")
        board_str = (
            f"8x8 {binfo.get('type')} ({binfo.get('orientation')} altta)"
            if binfo
            else "Algılanmadı"
        )
        with open(self.report_path, "a", encoding="utf-8") as fh:
            fh.write(f"## Adım {step_data['step']} ({step_data['timestamp']})\n\n")
            fh.write(f"- **Model:** {res.get('_model', '-')}{' (Motor düzeltmesi)' if res.get('_engine_fix') else ''}\n"
            f"- **FEN / Şah:** `{res.get('board_fen', '-')}` | Şah altında: {res.get('in_check', False)}\n")
            fh.write(f"- **Tahta:** {board_str}\n")
            fh.write(f"- **Gözlem:** {res.get('observation', '')}\n")
            fh.write(f"- **İpucu / Karar:** {res.get('hint', '')}\n")
            fh.write(f"- **Ses Analizi:** {step_data['audio'].get('summary_tr', 'Kapalı')}\n")
            if res.get("audio_feedback"):
                fh.write(f"- **AI Ses Yorumu:** {res['audio_feedback']}\n")
            findings = res.get("findings") or []
            if findings:
                fh.write("- **Bulgular / Hatalar:**\n")
                for item in findings:
                    fh.write(f"  - {item}\n")
            if step_data.get("console_errors"):
                fh.write("- **Tarayıcı Konsol Hataları:**\n")
                for err in step_data["console_errors"]:
                    fh.write(f"  - `{err}`\n")
            fh.write(f"- **Uygulanan Aksiyon:** {step_data['action_status']}\n\n")

    def step_once(
        self,
        target: ChromeTarget,
        settings: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        """Tek bir eşzamanlı görüntü+ses yakalama, AI analiz ve güvenli aksiyon adımı çalıştırır."""
        cfg = settings or load_settings()
        if not self.report_path:
            self.report_path = self._init_report(target, cfg)

        mode = str(cfg.get("mode", "hint"))
        audio_enabled = bool(cfg.get("audio_enabled", True))
        audio_seconds = max(0.5, float(cfg.get("audio_seconds", 0.6)))
        fast_chess = bool(cfg.get("fast_chess_engine", True)) and bool(cfg.get("chess_engine_assist", True))

        # Hızlı satranç takibi aktifse ses kaydını engellemeden önce ekranı anında yakala
        skip_audio_block = fast_chess and mode == "test" and self._tracked_board is not None
        self._emit_status("Ekran yakalanıyor...")
        audio_box: Dict[str, Any] = {
            "ok": False,
            "is_silent": True,
            "summary_tr": "Hızlı modda ses atlandı." if skip_audio_block else "Ses dinleme kapalı.",
            "wav_path": None,
        }
        audio_thread: Optional[threading.Thread] = None
        if audio_enabled and not skip_audio_block:
            def _rec() -> None:
                audio_box.update(record_and_analyze(duration=audio_seconds))

            audio_thread = threading.Thread(target=_rec, daemon=True)
            audio_thread.start()

        cap = self.bridge.capture(
            target,
            draw_grid=bool(cfg.get("show_grid", True)),
            save_files=not skip_audio_block,
        )

        # Güvenlik: Test modunda hedef X11 penceresi ön planda değilse tıklama yapma
        is_focused = bool(cap.get("is_target_focused", True))
        if mode == "test" and target.source == "x11" and not is_focused:
            if audio_thread is not None:
                audio_thread.join(timeout=0.3)
            act_title = cap.get("active_window_title") or "Başka pencere"
            self.on_log(
                f"[ODAK UYARISI] Hedef Chrome ön planda değil (aktif: {act_title}). "
                "Yanlış yere tıklamamak için bu adım atlandı."
            )
            self._emit_status("Chrome ön planda değil")
            time.sleep(0.25)
            return {
                "step": self.step_count,
                "timestamp": datetime.now().strftime("%H:%M:%S"),
                "capture": cap,
                "audio": audio_box,
                "console_errors": cap["console_errors"],
                "result": {
                    "_model": "local-guard",
                    "observation": f"Hedef Chrome ön planda değil (aktif: {act_title}).",
                    "hint": "Otomatik hamle için hedef Chrome penceresini öne getirin.",
                    "audio_feedback": "",
                    "findings": [],
                    "action": {"type": "wait"},
                },
                "action_status": "Güvenlik nedeniyle atlandı (odak başka pencerede).",
                "report_path": self.report_path,
                "skipped": True,
            }

        # Satranç durum takibi: rakipteyse bekle, bizdeyse VLM'i atlayıp Stockfish'i çalıştır!
        track_state = "unknown"
        if fast_chess and cap.get("board_info") and cap["board_info"].get("type") == "chess":
            track_state = self._sync_tracked_board(cap["board_info"])
            if track_state == "wait_opponent" and mode == "test":
                if audio_thread is not None:
                    audio_thread.join(timeout=0.2)
                self._emit_status("Rakip hamlesi bekleniyor...")
                return {
                    "step": self.step_count,
                    "timestamp": datetime.now().strftime("%H:%M:%S"),
                    "capture": cap,
                    "audio": audio_box,
                    "console_errors": cap["console_errors"],
                    "result": {
                        "_model": "fast-wait",
                        "observation": "Rakibin hamlesi bekleniyor.",
                        "hint": "",
                        "audio_feedback": "",
                        "findings": [],
                        "action": {"type": "wait", "seconds": 0.2},
                    },
                    "action_status": "Rakip hamlesi bekleniyor.",
                    "report_path": self.report_path,
                    "skipped": True,
                    "waiting_opponent": True,
                }
        elif not cap.get("board_info"):
            self._reset_tracker()

        # Önceki hamleden sonra tahta/ekran değişti mi kontrol et
        cur_sig = cap.get("board_sig") if cap.get("board_sig") is not None else cap.get("frame_sig")
        stuck_warning = ""
        if self._last_did_move and self._last_sig is not None and cur_sig is not None:
            if self._last_sig.shape == cur_sig.shape:
                diff = float(np.mean(np.abs(cur_sig - self._last_sig)))
                if diff < 1.8:
                    self._stuck_count += 1
                    stuck_warning = (
                        f"Önceki hamle ({self._last_action_desc}) tahtayı DEĞİŞTİRMEDİ "
                        f"(fark={diff:.1f}, tekrar={self._stuck_count}). "
                        "Aynı hamleyi ASLA tekrarlama! Sıranın sende olduğunu, taşın yasal hareketini "
                        "ve şah tehdidi olup olmadığını kontrol et."
                    )
                else:
                    self._stuck_count = 0
                    self.blocked_moves.clear()

        result: Optional[Dict[str, Any]] = None
        if fast_chess and track_state == "ready" and self._tracked_board is not None and cap.get("board_info"):
            blocked_pairs = set()
            for item in self.blocked_moves:
                if "->" in item:
                    lhs = item.split("(", 1)[0].strip().lower()
                    parts = lhs.split("->")
                    if len(parts) == 2 and len(parts[0].strip()) == 2 and len(parts[1].strip()) == 2:
                        blocked_pairs.add((parts[0].strip(), parts[1].strip()))
            self.on_status("Stockfish hızlı hesaplıyor...")
            result = solve_tracked_board(
                board=self._tracked_board.copy(),
                orientation=str(cap["board_info"].get("orientation") or "white"),
                blocked_pairs=blocked_pairs,
                settings=cfg,
                mode=mode,
            )

        if result is None:
            # VLM yoluna düştüyse ve hızlı mod nedeniyle görseller kaydedilmediyse şimdi kaydet
            if skip_audio_block:
                cap = self.bridge.capture(target, draw_grid=bool(cfg.get("show_grid", True)), save_files=True)
            if audio_thread is not None:
                audio_thread.join(timeout=audio_seconds + 1.0)
            self.on_status("AI analiz ediyor...")
            prev_fen = self._tracked_board.fen() if self._tracked_board is not None else ""
            result = analyze_frame(
                settings=cfg,
                image_path=cap["model_image_path"],
                audio_info=audio_box if (audio_enabled and not skip_audio_block) else None,
                console_errors=cap["console_errors"],
                history=self.history,
                user_goal=str(cfg.get("task_prompt", "")),
                target_title=target.title,
                mode=mode,
                board_image_path=cap.get("board_image_path"),
                board_info=cap.get("board_info"),
                stuck_warning=stuck_warning,
                blocked_moves=self.blocked_moves,
                previous_fen=prev_fen,
            )
            # Gemini'nin ürettiği FEN piksel haritasıyla yüksek oranda örtüşüyorsa takipçiyi kilitle
            if (
                chess is not None
                and result.get("_tracked_fen")
                and (result.get("_fen_match_count") or 0) >= 60
                and cap.get("board_info")
            ):
                try:
                    self._tracked_board = chess.Board(result["_tracked_fen"])
                    self._prev_board = None
                    self._tracked_orient = str(cap["board_info"].get("orientation") or "white").lower()
                except Exception:
                    pass
        elif audio_thread is not None:
            audio_thread.join(timeout=0.15)

        # Adım sayacını artır
        self.step_count += 1

        action_status = "İzleme modu (tıklama yapılmadı)."
        did_move = False
        action = result.get("action") or {}
        if mode == "test":
            cur_uci = result.get("_best_move_uci") or (
                f"{action.get('from_square', '')}{action.get('to_square', '')}{action.get('promotion', '')}"
            )
            if action.get("type") == "board_move" and cur_uci:
                if cur_uci == self._last_sent_uci:
                    self._move_retry_count += 1
                else:
                    self._last_sent_uci = cur_uci
                    self._move_retry_count = 1
                # Aynı 2-tık hamlesi ekrana yansımadıysa 2. denemede otomatik drag dene!
                if self._move_retry_count == 2:
                    action["use_drag"] = True
                elif self._move_retry_count >= 4:
                    self.on_log(
                        f"[UYARI] {cur_uci} hamlesi {self._move_retry_count} denemede de tahtada gerçekleşmedi; "
                        "pencere/tahta durumunu kontrol etmek için kısa mola veriliyor."
                    )
                    self._reset_tracker()
                    time.sleep(1.2)
                    action = {"type": "wait", "seconds": 0.2}
                    result["action"] = action

            action_status = self.bridge.execute_action(
                target, action, board_info=cap.get("board_info")
            )
            blocked_now = action_status.startswith("ENGELLENDİ:")
            if blocked_now:
                fsq = action.get("from_square", "")
                tsq = action.get("to_square", "")
                self.blocked_moves.append(f"{fsq}->{tsq} ({action_status})")
                self.blocked_moves = self.blocked_moves[-8:]
                # Takipçiyi hemen silme; önceki konum geçerliyse geri dön ve yeniden doğrula
                if self._prev_board is not None:
                    self._tracked_board = self._prev_board.copy()
                    self._prev_board = None
                    self._mismatch_streak += 1
                else:
                    self._mismatch_streak += 1
                if self._mismatch_streak >= 2:
                    self._reset_tracker()
            else:
                did_move = action.get("type") in ("board_move", "click", "double_click", "drag")
                if (
                    did_move
                    and action.get("type") == "board_move"
                    and chess is not None
                    and self._tracked_board is not None
                ):
                    try:
                        mv = chess.Move.from_uci(cur_uci)
                        if mv in self._tracked_board.legal_moves:
                            self._prev_board = self._tracked_board.copy()
                            self._tracked_board.push(mv)
                            self._last_our_move_ts = time.monotonic()
                            self._stable_sq_map = None
                    except Exception:
                        pass
        elif action.get("type") == "done":
            action_status = "Hedef tamamlandı."

        self._last_sig = cur_sig
        self._last_did_move = did_move
        self._last_action_desc = action_status

        if cfg.get("tts_enabled", False) and result.get("hint"):
            speak_tr(result["hint"])

        if not action_status.startswith("ENGELLENDİ:"):
            self.history.append(
                f"Adım {self.step_count}: Aksiyon={action_status}"
            )
        if len(self.history) > 10:
            self.history = self.history[-10:]

        step_data = {
            "step": self.step_count,
            "timestamp": datetime.now().strftime("%H:%M:%S"),
            "capture": cap,
            "audio": audio_box,
            "console_errors": cap["console_errors"],
            "result": result,
            "action_status": action_status,
            "report_path": self.report_path,
            "skipped": False,
        }
        self._append_report(step_data)
        self.on_step(step_data)
        self.on_status("Hazır")
        return step_data

    def start_loop(
        self,
        target: ChromeTarget,
        settings_getter: Callable[[], Dict[str, Any]],
    ) -> None:
        """Arka planda sürekli izleme / test döngüsü başlatır."""
        if self.is_running():
            return
        self._stop_event.clear()

        def _worker() -> None:
            cfg0 = settings_getter()
            self.report_path = self._init_report(target, cfg0)
            self.step_count = 0
            self.history.clear()
            self._last_sig = None
            self._last_did_move = False
            self._stuck_count = 0
            self.blocked_moves.clear()
            self._reset_tracker()
            error_streak = 0
            self.on_log(f"Oturum başlatıldı. Rapor: {self.report_path}")

            if cfg0.get("mode") == "test" and target.source == "x11":
                self.on_log("Test modu: hedef Chrome penceresi öne getiriliyor...")
                self.bridge.focus_target(target)
                time.sleep(0.10)

            max_steps = max(1, int(cfg0.get("max_steps", 250)))
            while not self._stop_event.is_set() and self.step_count < max_steps:
                cfg = settings_getter()
                max_steps = max(1, int(cfg.get("max_steps", max_steps)))
                waiting_opp = False
                try:
                    step_data = self.step_once(target, cfg)
                    error_streak = 0
                    waiting_opp = bool(step_data.get("waiting_opponent"))
                    if step_data["result"].get("action", {}).get("type") == "done":
                        self.on_log("AI görevi tamamladı (done). Döngü sonlandırıldı.")
                        break
                except FailSafeError as exc:
                    self.on_log(f"[ACİL DURDURMA] {exc}")
                    break
                except Exception as exc:
                    error_streak += 1
                    self.on_log(f"[HATA {error_streak}/6] {exc}")
                    if error_streak >= 6:
                        self.on_log("Üst üste 6 hata alındı; döngü durduruldu.")
                        break

                interval = 0.14 if waiting_opp else max(0.12, float(cfg.get("step_interval", 0.4)))
                waited = 0.0
                while waited < interval and not self._stop_event.is_set():
                    step_sleep = min(0.05, interval - waited)
                    time.sleep(step_sleep)
                    waited += step_sleep

            if not self._stop_event.is_set() and self.step_count >= max_steps:
                self.on_log(f"Maksimum adım sınırına ({max_steps}) ulaşıldı; döngü tamamlandı.")
            self.on_status("Durdu")
            self.on_log("Ajan döngüsü durduruldu.")

        self._thread = threading.Thread(target=_worker, daemon=True)
        self._thread.start()

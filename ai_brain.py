"""Gemini Multimodal (Görüntü + Ses + Thinking + FEN/python-chess Denetimi) ve Ollama beyin modülü."""

import atexit
import base64
import json
import os
import re
import threading
import time
from typing import Any, Dict, List, Optional, Tuple

import requests

try:
    import chess
    import chess.engine
except Exception:
    chess = None

_HTTP_SESSION = requests.Session()
_SF_LOCK = threading.Lock()
_SF_ENGINE: Optional[Any] = None
_SF_CFG: Tuple[int, int] = (0, 0)


def close_engines() -> None:
    """Açık kalıcı Stockfish motorunu güvenli şekilde kapatır."""
    global _SF_ENGINE, _SF_CFG
    with _SF_LOCK:
        if _SF_ENGINE is not None:
            try:
                _SF_ENGINE.quit()
            except Exception:
                pass
            _SF_ENGINE = None
            _SF_CFG = (0, 0)


atexit.register(close_engines)

SYSTEM_INSTRUCTION = """Sen Türkçe konuşan uzman bir AI Oyun Test Ajanı ve Satranç/Oyun Koçusun.
Görevin: Kullanıcının açık Chrome sekmesindeki web oyununu (kendi geliştirdiği oyun veya tek oyunculu / bot pratik oyunu) görüntü ve ses üzerinden analiz etmektir.
Çevrimiçi insan rakiplere karşı haksız avantaj sağlamaktan kaçın; yalnızca geliştirici testi, tek oyunculu veya bot modlarında aksiyon öner.

YANIT FORMATI (YALNIZCA GEÇERLİ JSON DÖNDÜR, KISA VE NET YAZ):
{
  "observation": "Ekranda/seste ne olduğunu anlatan tek kısa Türkçe cümle.",
  "hint": "Kısa, net Türkçe ipucu veya test hamlesi.",
  "audio_feedback": "Sessizse boş bırak; ses varsa çok kısa Türkçe yorum.",
  "findings": ["Varsa bug/konsol hatası; yoksa []"],
  "board_fen": "8x8 satranç tahtası varsa tam FEN (taş düzeni + w/b + KQkq/- - 0 1); yoksa boş string",
  "in_check": false,
  "action": {
    "type": "none | board_move | click | double_click | drag | key | type | wait | done",
    "from_square": "e2",
    "to_square": "e4",
    "promotion": "",
    "orientation": "white",
    "x": 500,
    "y": 500,
    "x2": 500,
    "y2": 500,
    "key": "Space",
    "text": "",
    "seconds": 1.0,
    "reason": "Kısa Türkçe neden"
  }
}

KRİTİK SATRANÇ / TAHTA KURALLARI:
1. Promptta Python'un piksel analizinden çıkardığı KESİN 'W / B / .' haritası verilmişse ONA %100 UY:
   - W = Beyaz taş | B = Siyah taş | . = BOŞ kare
   - Alt sıra beyazsa kendi rengin W, siyahsa kendi rengin B'dir.
   - 'from_square' KESİNLİKLE kendi rengindeki bir kare olmalıdır! ASLA rakip taşını veya '.' boş kareyi seçme!
   - 'to_square' KESİNLİKLE '.' (boş) veya rakip rengi (taş yeme) olmalıdır!
2. Özel/temalı taş setlerinde (ör. zırhlı/metalik beyaz taşlar, koyu yeşil/turkuaz siyah taşlar) şekli dikkatle ayırt et; önceki doğrulanmış FEN verilmişse ondan hangi taşların nereye gittiğini takip et!
3. Hamleyi seçmeden ÖNCE mutlaka 'board_fen' yaz ve kendi şahının tehdit altında olup olmadığını ('in_check') kontrol et! Şah çekiliyorsa SADECE şahtan çıkaran yasal bir hamle seç!
4. Piyon düz önüne taş ALAMAZ (sadece çapraz yer); at L gider; fil çapraz gider; kale düz gider; yol açık olmalıdır!
5. Ekte '8x8 TAHTA YAKIN ÇEKİM' görüntüsü verilmişse taş türlerini o büyük a..h / 1..8 etiketli görüntüden oku.
6. Mod 'test' iken ve 8x8 tahta tespit edilmişse hamle için DAİMA action.type='board_move' kullan (asla piksel x,y tahmin etme).
7. 'YASAKLI / BAŞARISIZ HAMLELER' listesindeki hamleleri ASLA tekrarlama!
8. Ekranda hedef oyun değil de masaüstü/başka pencere varsa ASLA tıklama; action.type='wait' döndür.
9. Mod 'hint' ise action.type DAİMA 'none' olmalıdır.
"""


def _encode_b64(path: str) -> str:
    with open(path, "rb") as fh:
        return base64.b64encode(fh.read()).decode("ascii")


def _clamp_coord(val: Any) -> int:
    try:
        num = int(round(float(val)))
    except Exception:
        num = 500
    return max(0, min(1000, num))


def _normalize_square(val: Any) -> str:
    sq = str(val or "").strip().lower()
    if len(sq) == 2 and sq[0] in "abcdefgh" and sq[1] in "12345678":
        return sq
    return ""


def _normalize_result(data: Dict[str, Any]) -> Dict[str, Any]:
    action = data.get("action")
    if not isinstance(action, dict):
        action = {"type": "none"}
    findings = data.get("findings")
    if not isinstance(findings, list):
        findings = [str(findings)] if findings else []

    orient = str(action.get("orientation") or "white").strip().lower()
    if orient not in ("white", "black"):
        orient = "white"

    return {
        "observation": str(data.get("observation", "")),
        "hint": str(data.get("hint", "")),
        "audio_feedback": str(data.get("audio_feedback", "")),
        "findings": [str(item) for item in findings if str(item).strip()],
        "board_fen": str(data.get("board_fen", "")).strip(),
        "in_check": bool(data.get("in_check", False)),
        "action": {
            "type": str(action.get("type", "none")).lower(),
            "from_square": _normalize_square(action.get("from_square")),
            "to_square": _normalize_square(action.get("to_square")),
            "promotion": str(action.get("promotion", "")).strip().lower()[:1] if str(action.get("promotion", "")).strip().lower()[:1] in ("q", "r", "b", "n") else "",
            "orientation": orient,
            "x": _clamp_coord(action.get("x", 500)),
            "y": _clamp_coord(action.get("y", 500)),
            "x2": _clamp_coord(action.get("x2", 500)),
            "y2": _clamp_coord(action.get("y2", 500)),
            "key": str(action.get("key", "")),
            "text": str(action.get("text", "")),
            "seconds": float(action.get("seconds", 1.0) or 1.0),
            "reason": str(action.get("reason", "")),
        },
    }


def _extract_json(text: str) -> Dict[str, Any]:
    cleaned = text.strip()
    if cleaned.startswith("```"):
        cleaned = re.sub(r"^```(?:json)?\s*", "", cleaned)
        cleaned = re.sub(r"\s*```$", "", cleaned)
    try:
        parsed = json.loads(cleaned)
        if isinstance(parsed, dict):
            return _normalize_result(parsed)
    except Exception:
        pass
    match = re.search(r"\{.*\}", cleaned, flags=re.DOTALL)
    if match:
        try:
            parsed = json.loads(match.group(0))
            if isinstance(parsed, dict):
                return _normalize_result(parsed)
        except Exception:
            pass
    return _normalize_result(
        {
            "observation": "Model yapılandırılmış JSON yerine düz metin döndürdü.",
            "hint": cleaned or "Yanıt alınamadı.",
            "audio_feedback": "",
            "findings": [],
            "action": {"type": "none", "reason": "JSON ayrıştırılamadı"},
        }
    )


_PIECE_VALUES = {1: 100, 2: 320, 3: 330, 4: 500, 5: 900, 6: 20000}


def _eval_board_for(board: "chess.Board", my_color: bool) -> int:
    if board.is_checkmate():
        return -99999 if board.turn == my_color else 99999
    if board.is_stalemate() or board.is_insufficient_material():
        return 0
    score = 0
    center = (chess.D4, chess.E4, chess.D5, chess.E5)
    for sq, piece in board.piece_map().items():
        val = _PIECE_VALUES.get(piece.piece_type, 0)
        if sq in center:
            val += 18
        if piece.piece_type == chess.PAWN:
            rank = chess.square_rank(sq)
            val += (rank * 4) if piece.color == chess.WHITE else ((7 - rank) * 4)
        score += val if piece.color == my_color else -val
    if board.is_check():
        score += -35 if board.turn == my_color else 35
    return score



def _format_score_tr(score_obj: Any) -> str:
    try:
        mate = score_obj.mate()
        if mate is not None:
            return f"Mat {mate:+d}"
        cp = score_obj.score()
        if cp is not None:
            return f"{cp / 100.0:+.2f}"
    except Exception:
        pass
    return "?"


def _get_stockfish_engine(sf_path: str, threads: int, hash_mb: int) -> Optional[Any]:
    """Kalıcı Stockfish motorunu sıcak tutar (her hamlede subprocess başlatmayı önler)."""
    global _SF_ENGINE, _SF_CFG
    desired = (threads, hash_mb)
    if _SF_ENGINE is not None and _SF_CFG == desired:
        return _SF_ENGINE
    if _SF_ENGINE is not None:
        try:
            _SF_ENGINE.quit()
        except Exception:
            pass
        _SF_ENGINE = None
        _SF_CFG = (0, 0)
    engine = chess.engine.SimpleEngine.popen_uci(sf_path)
    engine.configure({"Threads": threads, "Hash": hash_mb})
    _SF_ENGINE = engine
    _SF_CFG = desired
    return engine


def _infer_castling_rights(board: "chess.Board") -> str:
    """Kral ve kaleler başlangıç karelerindeyse makul rok haklarını korur."""
    rights = ""
    if board.piece_at(chess.E1) == chess.Piece(chess.KING, chess.WHITE):
        if board.piece_at(chess.H1) == chess.Piece(chess.ROOK, chess.WHITE):
            rights += "K"
        if board.piece_at(chess.A1) == chess.Piece(chess.ROOK, chess.WHITE):
            rights += "Q"
    if board.piece_at(chess.E8) == chess.Piece(chess.KING, chess.BLACK):
        if board.piece_at(chess.H8) == chess.Piece(chess.ROOK, chess.BLACK):
            rights += "k"
        if board.piece_at(chess.A8) == chess.Piece(chess.ROOK, chess.BLACK):
            rights += "q"
    return rights or "-"


def _best_move_stockfish(
    board: "chess.Board",
    blocked_pairs: set,
    settings: Dict[str, Any],
) -> Tuple[Optional["chess.Move"], str, str]:
    """Kalıcı yerel Stockfish 19 ile en iyi yasal hamleyi hızlıca hesaplar."""
    sf_path = os.path.join("/sgoinfre/ahelman/ai-game-agent", "bin", "stockfish")
    if chess is None or not (os.path.isfile(sf_path) and os.access(sf_path, os.X_OK)):
        return None, "", ""
    allowed = [
        m for m in board.legal_moves
        if (chess.square_name(m.from_square), chess.square_name(m.to_square)) not in blocked_pairs
    ]
    if not allowed:
        return None, "", ""

    threads = max(1, min(4, int(settings.get("stockfish_threads", 2) or 2)))
    hash_mb = max(16, min(128, int(settings.get("stockfish_hash_mb", 32) or 32)))
    think_sec = max(0.05, min(3.0, float(settings.get("stockfish_time", 0.20) or 0.20)))

    with _SF_LOCK:
        for attempt in range(2):
            try:
                engine = _get_stockfish_engine(sf_path, threads, hash_mb)
                if engine is None:
                    return None, "", ""
                info = engine.analyse(
                    board,
                    chess.engine.Limit(time=think_sec),
                    root_moves=allowed,
                )
                pv = info.get("pv") or []
                if not pv:
                    return None, "", ""
                best_mv = pv[0]
                score_txt = _format_score_tr(info["score"].pov(board.turn)) if "score" in info else "?"
                name = engine.id.get("name", "Stockfish 19")
                return best_mv, score_txt, name
            except Exception:
                # Motor beklenmedik şekilde kapandıysa tek kez yeniden başlat
                global _SF_ENGINE, _SF_CFG
                if _SF_ENGINE is not None:
                    try:
                        _SF_ENGINE.quit()
                    except Exception:
                        pass
                _SF_ENGINE = None
                _SF_CFG = (0, 0)
                if attempt == 1:
                    return None, "", ""
    return None, "", ""


def solve_tracked_board(
    board: "chess.Board",
    orientation: str,
    blocked_pairs: set,
    settings: Dict[str, Any],
    mode: str = "test",
) -> Optional[Dict[str, Any]]:
    """Doğrulanmış chess.Board üzerinde VLM beklemeden doğrudan Stockfish ile hamle üretir."""
    if chess is None:
        return None
    if board.is_game_over():
        if board.is_checkmate():
            msg = "Oyun bitti: Şah mat!"
        elif board.is_stalemate():
            msg = "Oyun bitti: Pat (beraberlik)."
        else:
            msg = "Oyun bitti: Beraberlik."
        return {
            "_model": "stockfish-fast",
            "_engine_fix": True,
            "_engine_name": "python-chess",
            "_tracked_fen": board.fen(),
            "observation": msg,
            "hint": msg,
            "audio_feedback": "",
            "findings": [],
            "board_fen": board.fen(),
            "in_check": board.is_check(),
            "action": {
                "type": "done" if mode == "test" else "none",
                "from_square": "",
                "to_square": "",
                "promotion": "",
                "orientation": orientation,
                "x": 500, "y": 500, "x2": 500, "y2": 500,
                "key": "", "text": "", "seconds": 0.5,
                "reason": msg,
            },
        }

    best_mv, score_txt, engine_name = _best_move_stockfish(board, blocked_pairs, settings)
    using_sf = best_mv is not None
    if best_mv is None:
        best_mv = _best_chess_move(board, blocked_pairs)
        engine_name = "python-chess minimax"
    if best_mv is None:
        return None

    bf = chess.square_name(best_mv.from_square)
    bt = chess.square_name(best_mv.to_square)
    promo = chess.piece_symbol(best_mv.promotion) if best_mv.promotion else ""
    in_check = board.is_check()
    tag = f"{engine_name} ({score_txt})" if score_txt else engine_name
    check_note = " | Şah altında!" if in_check else ""
    move_label = f"{bf}->{bt}{promo}"
    hint_txt = f"[{tag}] Hızlı hamle: {move_label}{check_note}"

    return {
        "_model": f"fast:{engine_name}" if using_sf else "fast:minimax",
        "_engine_fix": True,
        "_engine_name": engine_name,
        "_tracked_fen": board.fen(),
        "_best_move_uci": best_mv.uci(),
        "observation": f"Doğrulanmış konumdan doğrudan motor analizi ({move_label}).",
        "hint": hint_txt,
        "audio_feedback": "",
        "findings": [],
        "board_fen": board.fen(),
        "in_check": in_check,
        "action": {
            "type": "board_move" if mode == "test" else "none",
            "from_square": bf,
            "to_square": bt,
            "promotion": promo,
            "orientation": orientation,
            "x": 500, "y": 500, "x2": 500, "y2": 500,
            "key": "", "text": "", "seconds": 0.5,
            "reason": hint_txt,
        },
    }


def _best_chess_move(board: "chess.Board", blocked_pairs: set) -> Optional["chess.Move"]:
    """2-kat hızlı materyal+pozisyon minimax ile en iyi yasal hamleyi seçer."""
    my_color = board.turn
    legal = [m for m in board.legal_moves if (chess.square_name(m.from_square), chess.square_name(m.to_square)) not in blocked_pairs]
    if not legal:
        return None
    best_move = None
    best_score = -10**9
    for mv in legal:
        board.push(mv)
        if board.is_checkmate():
            board.pop()
            return mv
        # Rakibin en iyi cevabini hesapla (hizli 2-kat)
        if board.legal_moves:
            worst = 10**9
            for reply in board.legal_moves:
                board.push(reply)
                sc = _eval_board_for(board, my_color)
                board.pop()
                if sc < worst:
                    worst = sc
        else:
            worst = _eval_board_for(board, my_color)
        board.pop()
        if worst > best_score:
            best_score = worst
            best_move = mv
    return best_move


def _fen_matches_square_map(board: "chess.Board", sq_map: Dict[str, str]) -> int:
    matches = 0
    for sq in chess.SQUARES:
        name = chess.square_name(sq)
        piece = board.piece_at(sq)
        fen_sym = "." if piece is None else ("W" if piece.color == chess.WHITE else "B")
        if sq_map.get(name) == fen_sym:
            matches += 1
    return matches


def _refine_with_python_chess(
    result: Dict[str, Any],
    board_info: Optional[Dict[str, Any]],
    blocked_pairs: set,
    settings: Optional[Dict[str, Any]] = None,
    mode: str = "test",
) -> Dict[str, Any]:
    """Modelin FEN'i piksel haritasıyla örtüşüyorsa yasal hamle ve taktik düzeltme uygular."""
    if chess is None or not board_info or board_info.get("type") != "chess":
        return result
    sq_map = board_info.get("square_map") or {}
    raw_fen = result.get("board_fen") or ""
    if not raw_fen or not sq_map:
        return result

    orient = (result["action"].get("orientation") or board_info.get("orientation") or "white").lower()
    turn_char = "w" if orient == "white" else "b"
    fen_parts = raw_fen.split()
    placement = fen_parts[0]
    try:
        tmp_board = chess.Board(f"{placement} {turn_char} - - 0 1")
    except Exception:
        return result

    # Model rok haklarını doğru yazdıysa kullan, yoksa taş konumlarından çıkar
    castling = fen_parts[2] if len(fen_parts) >= 3 and re.fullmatch(r"(?:[KQkq]+|-)", fen_parts[2]) else _infer_castling_rights(tmp_board)
    norm_fen = f"{placement} {turn_char} {castling} - 0 1"
    try:
        board = chess.Board(norm_fen)
    except Exception:
        board = tmp_board

    if board.king(board.turn) is None or board.king(not board.turn) is None or not board.is_valid():
        return result
    match_count = _fen_matches_square_map(board, sq_map)
    if match_count < 58:
        return result

    my_sym = "W" if orient == "white" else "B"
    act = result["action"]
    fsq = act.get("from_square") or ""
    tsq = act.get("to_square") or ""

    chosen_legal = False
    if fsq and tsq:
        try:
            mv = chess.Move.from_uci(fsq + tsq + (act.get("promotion") or ""))
            if mv in board.legal_moves and (fsq, tsq) not in blocked_pairs:
                chosen_legal = True
        except Exception:
            pass

    best_mv, score_txt, engine_name = _best_move_stockfish(board, blocked_pairs, settings or {})
    using_sf = best_mv is not None
    if best_mv is None:
        best_mv = _best_chess_move(board, blocked_pairs)
        engine_name = "python-chess minimax"
    if best_mv is None:
        return result

    bf = chess.square_name(best_mv.from_square)
    bt = chess.square_name(best_mv.to_square)
    bpromo = chess.piece_symbol(best_mv.promotion) if best_mv.promotion else ""
    if sq_map.get(bf) != my_sym or sq_map.get(bt) == my_sym:
        return result

    tag = f"{engine_name} ({score_txt})" if score_txt else engine_name
    result["board_fen"] = board.fen()
    result["_tracked_fen"] = board.fen()
    result["_fen_match_count"] = match_count
    result["in_check"] = board.is_check()
    if mode == "hint":
        result["hint"] = f"[{tag}] Önerilen en iyi hamle: {bf} -> {bt}{bpromo}. {result.get('hint', '')}".strip()
        result["_engine_fix"] = using_sf
        result["_engine_name"] = engine_name
        return result

    if using_sf:
        # Stockfish 19 varsa daima en güçlü yasal hamleyi uygula
        override_reason = f"[{tag}] En iyi hamle: {bf}->{bt}{bpromo}"
        act["type"] = "board_move"
        act["from_square"] = bf
        act["to_square"] = bt
        act["promotion"] = bpromo
        act["orientation"] = orient
        act["reason"] = override_reason
        result["_best_move_uci"] = best_mv.uci()
        result["hint"] = f"{override_reason} (Model fikri: {fsq or '-'}->{tsq or '-'})"
        result["_engine_fix"] = True
        result["_engine_name"] = engine_name
        return result

    override_reason = ""
    if not chosen_legal:
        override_reason = f"Model hamlesi ({fsq}->{tsq}) yasal değil; {engine_name}: {bf}->{bt}{bpromo}"
    else:
        mv_model = chess.Move.from_uci(fsq + tsq + (act.get("promotion") or ""))
        board.push(mv_model)
        model_worst = min(((_eval_board_for_after(board, r, orient == "white")) for r in board.legal_moves), default=_eval_board_for(board, orient == "white"))
        board.pop()

        board.push(best_mv)
        best_worst = min(((_eval_board_for_after(board, r, orient == "white")) for r in board.legal_moves), default=_eval_board_for(board, orient == "white"))
        board.pop()
        if best_worst - model_worst >= 250:
            override_reason = f"Daha iyi taktik hamle bulundu ({fsq}->{tsq} yerine {bf}->{bt}{bpromo})"

    if override_reason:
        act["type"] = "board_move"
        act["from_square"] = bf
        act["to_square"] = bt
        act["promotion"] = bpromo
        act["orientation"] = orient
        act["reason"] = override_reason
        result["_best_move_uci"] = best_mv.uci()
        result["hint"] = f"{override_reason}. ({result.get('hint', '')})"
        result["_engine_fix"] = True
        result["_engine_name"] = engine_name
    return result


def _eval_board_for_after(board: "chess.Board", reply: "chess.Move", my_color: bool) -> int:
    board.push(reply)
    sc = _eval_board_for(board, my_color)
    board.pop()
    return sc


def _build_user_prompt(
    mode: str,
    user_goal: str,
    target_title: str,
    audio_info: Optional[Dict[str, Any]],
    console_errors: Optional[List[str]],
    history: Optional[List[str]],
    board_info: Optional[Dict[str, Any]],
    stuck_warning: str = "",
    blocked_moves: Optional[List[str]] = None,
    previous_fen: str = "",
) -> str:
    audio_summary = "Ses dinleme kapalı."
    if audio_info:
        audio_summary = audio_info.get("summary_tr", "Ses bilgisi yok.")

    err_block = "Yok"
    if console_errors:
        err_block = "\n".join(f"- {e}" for e in console_errors[-6:])

    hist_block = "Henüz önceki adım yok."
    if history:
        hist_block = "\n".join(f"- {h}" for h in history[-4:])

    board_block = "8x8 tahta otomatik algılanmadı; gerekirse 0..1000 ızgaralı koordinat kullan."
    if board_info:
        orient = board_info.get("orientation", "white")
        my_sym = "W (Beyaz)" if orient == "white" else "B (Siyah)"
        ascii_map = board_info.get("board_ascii", "")
        prev_line = f"Önceki doğrulanmış FEN: {previous_fen}\n" if previous_fen else ""
        board_block = (
            f"8x8 {board_info.get('type', 'chess').upper()} tahta TESPİT EDİLDİ! "
            f"Alt sıra / senin rengin: {my_sym}.\n"
            f"{prev_line}"
            f"KESİN PİKSEL RENK VE DOLULUK HARİTASI (W=Beyaz, B=Siyah, .=Boş):\n{ascii_map}\n"
            "2. görsel kırpılmış, a..h / 1..8 etiketli yakın çekim tahtadır. "
            "from_square SADECE senin renginden bir kare olmalıdır! action.type='board_move' döndür."
        )

    blocked_block = ""
    if blocked_moves:
        blocked_block = (
            "\nYASAKLI / BAŞARISIZ HAMLELER (BU HAMLELERİ ASLA TEKRARLAMA):\n"
            + "\n".join(f"- {m}" for m in blocked_moves[-8:])
            + "\n"
        )

    stuck_block = f"\nDİKKAT - STUCK UYARISI: {stuck_warning}\n" if stuck_warning else ""

    return (
        f"Çalışma Modu: {mode}\n"
        f"Hedef Chrome Sekmesi: {target_title}\n"
        f"Kullanıcı Hedefi / Test Senaryosu: {user_goal}\n"
        f"Tahta Durumu:\n{board_block}\n"
        f"{blocked_block}"
        f"{stuck_block}"
        f"Sistem Ses Analizi: {audio_summary}\n"
        f"Tarayıcı Konsol / JS Hataları:\n{err_block}\n"
        f"Son Başarılı Adımlar:\n{hist_block}\n\n"
        "Ekteki görüntüleri (ve varsa ses kaydını) incele ve kısa JSON döndür."
    )


def analyze_frame(
    settings: Dict[str, Any],
    image_path: str,
    audio_info: Optional[Dict[str, Any]] = None,
    console_errors: Optional[List[str]] = None,
    history: Optional[List[str]] = None,
    user_goal: str = "",
    target_title: str = "Google Chrome",
    mode: str = "hint",
    board_image_path: Optional[str] = None,
    board_info: Optional[Dict[str, Any]] = None,
    stuck_warning: str = "",
    blocked_moves: Optional[List[str]] = None,
    previous_fen: str = "",
) -> Dict[str, Any]:
    if not os.path.exists(image_path):
        raise FileNotFoundError(f"Ekran görüntüsü bulunamadı: {image_path}")

    prompt = _build_user_prompt(
        mode=mode,
        user_goal=user_goal or settings.get("task_prompt", ""),
        target_title=target_title,
        audio_info=audio_info,
        console_errors=console_errors,
        history=history,
        board_info=board_info,
        stuck_warning=stuck_warning,
        blocked_moves=blocked_moves,
        previous_fen=previous_fen,
    )

    backend = str(settings.get("backend", "gemini")).lower()
    if backend == "ollama":
        result = _call_ollama(settings, prompt, board_image_path or image_path)
    else:
        result = _call_gemini(settings, prompt, image_path, audio_info, board_image_path)

    if settings.get("chess_engine_assist", True) and mode in ("test", "hint"):
        blocked_pairs = set()
        for item in (blocked_moves or []):
            m = re.search(r"([a-h][1-8])\s*->\s*([a-h][1-8])", item.lower())
            if m:
                blocked_pairs.add((m.group(1), m.group(2)))
        result = _refine_with_python_chess(result, board_info, blocked_pairs, settings=settings, mode=mode)

    if mode == "hint":
        result["action"]["type"] = "none"
    return result


def _call_gemini(
    settings: Dict[str, Any],
    prompt: str,
    image_path: str,
    audio_info: Optional[Dict[str, Any]],
    board_image_path: Optional[str] = None,
) -> Dict[str, Any]:
    api_key = (settings.get("gemini_api_key") or os.environ.get("GEMINI_API_KEY") or "").strip()
    if not api_key:
        raise RuntimeError(
            "Gemini API anahtarı ayarlı değil. Panelden API anahtarını girip Kaydet'e basın "
            "veya model olarak Yerel Ollama seçin."
        )

    primary = (settings.get("gemini_model") or "gemini-3.5-flash-lite").strip()
    fallbacks = settings.get("gemini_fallback_models") or [
        "gemini-flash-lite-latest",
        "gemini-3.1-flash-lite-preview",
    ]
    model_chain: List[str] = []
    for name in [primary, *fallbacks]:
        clean = str(name).strip()
        if clean and clean not in model_chain:
            model_chain.append(clean)

    parts: List[Dict[str, Any]] = [
        {"text": prompt},
        {
            "inline_data": {
                "mime_type": "image/jpeg",
                "data": _encode_b64(image_path),
            }
        },
    ]

    if board_image_path and os.path.exists(board_image_path):
        parts.append({"text": "2. GÖRSEL: 8x8 TAHTA YAKIN ÇEKİM (a..h, 1..8 etiketli):"})
        parts.append(
            {
                "inline_data": {
                    "mime_type": "image/jpeg",
                    "data": _encode_b64(board_image_path),
                }
            }
        )

    wav_path = audio_info.get("wav_path") if audio_info else None
    if (
        wav_path
        and os.path.exists(wav_path)
        and audio_info
        and not audio_info.get("is_silent", True)
        and os.path.getsize(wav_path) <= 4 * 1024 * 1024
    ):
        parts.append(
            {
                "inline_data": {
                    "mime_type": "audio/wav",
                    "data": _encode_b64(wav_path),
                }
            }
        )

    thinking_budget = int(settings.get("thinking_budget", 256) or 0)
    gen_cfg: Dict[str, Any] = {
        "temperature": 0.1,
        "responseMimeType": "application/json",
    }
    if thinking_budget > 0:
        gen_cfg["thinkingConfig"] = {"thinkingBudget": thinking_budget}

    payload = {
        "system_instruction": {"parts": [{"text": SYSTEM_INSTRUCTION}]},
        "contents": [{"role": "user", "parts": parts}],
        "generationConfig": gen_cfg,
    }

    last_error = ""
    for model in model_chain:
        url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
        used_thinking = "thinkingConfig" in payload["generationConfig"]
        for attempt in range(2):
            try:
                resp = _HTTP_SESSION.post(
                    url,
                    params={"key": api_key},
                    json=payload,
                    timeout=18,
                )
            except (requests.exceptions.ConnectionError, requests.exceptions.Timeout) as exc:
                last_error = f"{model} bağlantı hatası: {exc.__class__.__name__}"
                time.sleep(0.25 * (attempt + 1))
                continue

            if resp.status_code == 200:
                body = resp.json()
                candidates = body.get("candidates") or []
                if not candidates:
                    last_error = f"{model} boş yanıt döndürdü."
                    break
                text_parts = candidates[0].get("content", {}).get("parts", [])
                raw_text = "".join(
                    p.get("text", "") for p in text_parts if "text" in p and not p.get("thought")
                )
                result = _extract_json(raw_text)
                result["_model"] = model
                return result

            if resp.status_code == 400 and used_thinking and "thinking" in resp.text.lower():
                payload["generationConfig"].pop("thinkingConfig", None)
                used_thinking = False
                continue

            if resp.status_code in (429, 500, 502, 503, 504):
                last_error = f"{model} geçici yoğun ({resp.status_code})"
                time.sleep(0.30 * (attempt + 1))
                continue

            raise RuntimeError(f"Gemini API hatası ({resp.status_code}, {model}): {resp.text[:300]}")

    raise RuntimeError(f"Tüm Gemini modelleri denendi ancak yanıt alınamadı. Son hata: {last_error}")


def _call_ollama(
    settings: Dict[str, Any],
    prompt: str,
    image_path: str,
) -> Dict[str, Any]:
    base_url = (settings.get("ollama_url") or "http://127.0.0.1:11434").rstrip("/")
    model = settings.get("ollama_model") or "qwen2.5vl:3b"
    payload = {
        "model": model,
        "messages": [
            {"role": "system", "content": SYSTEM_INSTRUCTION},
            {
                "role": "user",
                "content": prompt,
                "images": [_encode_b64(image_path)],
            },
        ],
        "format": "json",
        "stream": False,
        "options": {
            "num_ctx": 2048,
            "temperature": 0.15,
        },
    }

    resp = _HTTP_SESSION.post(f"{base_url}/api/chat", json=payload, timeout=60)
    if resp.status_code != 200:
        raise RuntimeError(
            f"Ollama API hatası ({resp.status_code}): {resp.text[:300]}. "
            "Ollama çalışıyor mu ve görsel model (ör. qwen2.5vl:3b veya moondream) indirildi mi?"
        )
    body = resp.json()
    raw_text = body.get("message", {}).get("content", "")
    result = _extract_json(raw_text)
    result["_model"] = f"ollama:{model}"
    return result

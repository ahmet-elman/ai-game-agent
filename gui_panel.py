"""Her zaman üstte duran koyu temalı PyQt5 Türkçe AI Oyun Test & İpucu Paneli."""

import os
import subprocess
import sys
import threading
from typing import Any, Dict, List, Optional

from PyQt5 import QtCore, QtGui, QtWidgets

from agent_loop import AgentRunner
from ai_brain import close_engines
from chrome_bridge import ChromeTarget, list_targets
from config import BASE_DIR, load_settings, save_settings


DARK_QSS = """
QWidget {
    background-color: #16181f;
    color: #e6e9ef;
    font-family: "Ubuntu", "Segoe UI", sans-serif;
    font-size: 12px;
}
QGroupBox {
    border: 1px solid #2d3242;
    border-radius: 6px;
    margin-top: 8px;
    padding-top: 10px;
    font-weight: bold;
    color: #9dc3ff;
}
QGroupBox::title {
    subcontrol-origin: margin;
    left: 8px;
    padding: 0 4px;
}
QLineEdit, QComboBox, QPlainTextEdit, QTextEdit, QDoubleSpinBox, QSpinBox {
    background-color: #1f232e;
    border: 1px solid #353b4f;
    border-radius: 4px;
    padding: 4px 6px;
    color: #f0f3f8;
}
QPushButton {
    background-color: #2b59c3;
    border: none;
    border-radius: 5px;
    padding: 6px 10px;
    font-weight: bold;
    color: #ffffff;
}
QPushButton:hover {
    background-color: #386ce0;
}
QPushButton:disabled {
    background-color: #2a2f3d;
    color: #7b8296;
}
QPushButton#StopBtn {
    background-color: #b82525;
}
QPushButton#StopBtn:hover {
    background-color: #d93030;
}
QPushButton#SecondaryBtn {
    background-color: #2c3140;
}
QPushButton#SecondaryBtn:hover {
    background-color: #3a4154;
}
"""


class AgentPanel(QtWidgets.QWidget):
    """Chrome sekmelerini izleyen ve kontrol eden her zaman üstte kontrol paneli."""

    log_signal = QtCore.pyqtSignal(str)
    step_signal = QtCore.pyqtSignal(dict)
    status_signal = QtCore.pyqtSignal(str)
    once_done_signal = QtCore.pyqtSignal()

    def __init__(self) -> None:
        super().__init__()
        self.settings = load_settings()
        self._settings_lock = threading.Lock()
        self._settings_snapshot: Dict[str, Any] = dict(self.settings)
        self.targets: List[ChromeTarget] = []
        self._busy_once = False

        self.runner = AgentRunner(
            on_log=lambda msg: self.log_signal.emit(msg),
            on_step=lambda data: self.step_signal.emit(data),
            on_status=lambda st: self.status_signal.emit(st),
        )

        self.log_signal.connect(self._append_log)
        self.step_signal.connect(self._on_step_data)
        self.status_signal.connect(self._on_status_change)
        self.once_done_signal.connect(self._on_once_finished)

        self._build_ui()
        self._load_to_ui()
        self.refresh_targets()

    def _build_ui(self) -> None:
        self.setWindowTitle("AI Oyun Ajanı (/sgoinfre)")
        self.setWindowFlags(QtCore.Qt.Window | QtCore.Qt.WindowStaysOnTopHint)
        self.resize(415, 690)
        self.setStyleSheet(DARK_QSS)

        screen = QtWidgets.QApplication.primaryScreen()
        if screen:
            geo = screen.availableGeometry()
            self.move(max(0, geo.right() - 430), max(0, geo.top() + 45))

        layout = QtWidgets.QVBoxLayout(self)
        layout.setSpacing(6)
        layout.setContentsMargins(8, 8, 8, 8)

        # 1. Hedef Chrome Sekmesi
        grp_target = QtWidgets.QGroupBox("Hedef Chrome Sekmesi")
        t_lay = QtWidgets.QVBoxLayout(grp_target)
        self.combo_target = QtWidgets.QComboBox()
        t_lay.addWidget(self.combo_target)

        t_btns = QtWidgets.QHBoxLayout()
        self.btn_refresh = QtWidgets.QPushButton("Yenile")
        self.btn_refresh.setObjectName("SecondaryBtn")
        self.btn_refresh.clicked.connect(self.refresh_targets)

        self.btn_open_cdp = QtWidgets.QPushButton("CDP Test Chrome Aç")
        self.btn_open_cdp.setObjectName("SecondaryBtn")
        self.btn_open_cdp.setToolTip(
            "JS konsol hatalarını ve arka plan sekmelerini de okuyabilen Test Chrome başlatır."
        )
        self.btn_open_cdp.clicked.connect(self._open_cdp_chrome)
        t_btns.addWidget(self.btn_refresh)
        t_btns.addWidget(self.btn_open_cdp)
        t_lay.addLayout(t_btns)
        layout.addWidget(grp_target)

        # 2. AI Model Ayarları
        grp_ai = QtWidgets.QGroupBox("AI Model & Mod")
        ai_form = QtWidgets.QGridLayout(grp_ai)

        ai_form.addWidget(QtWidgets.QLabel("Model:"), 0, 0)
        self.combo_backend = QtWidgets.QComboBox()
        self.combo_backend.addItem("Gemini 3.5 Flash Lite (+ Yedekli)", "gemini")
        self.combo_backend.addItem("Yerel Ollama (VLM)", "ollama")
        self.combo_backend.currentIndexChanged.connect(self._on_backend_changed)
        ai_form.addWidget(self.combo_backend, 0, 1, 1, 2)

        self.lbl_key_or_model = QtWidgets.QLabel("API Key:")
        ai_form.addWidget(self.lbl_key_or_model, 1, 0)
        self.edit_key_or_model = QtWidgets.QLineEdit()
        ai_form.addWidget(self.edit_key_or_model, 1, 1)

        self.btn_save = QtWidgets.QPushButton("Kaydet")
        self.btn_save.setObjectName("SecondaryBtn")
        self.btn_save.clicked.connect(self._save_ui_settings)
        ai_form.addWidget(self.btn_save, 1, 2)

        ai_form.addWidget(QtWidgets.QLabel("Çalışma Modu:"), 2, 0)
        self.combo_mode = QtWidgets.QComboBox()
        self.combo_mode.addItem("Sadece İzle & İpucu Ver", "hint")
        self.combo_mode.addItem("AI Otomatik Test / Oyna (Kontrollü)", "test")
        ai_form.addWidget(self.combo_mode, 2, 1, 1, 2)

        ai_form.addWidget(QtWidgets.QLabel("Aralık (sn):"), 3, 0)
        self.spin_interval = QtWidgets.QDoubleSpinBox()
        self.spin_interval.setRange(0.1, 30.0)
        self.spin_interval.setSingleStep(0.1)
        self.spin_interval.setValue(0.4)
        ai_form.addWidget(self.spin_interval, 3, 1)

        self.chk_grid = QtWidgets.QCheckBox("Koordinat Izgarası")
        self.chk_grid.setChecked(True)
        ai_form.addWidget(self.chk_grid, 3, 2)

        ai_form.addWidget(QtWidgets.QLabel("Maks Adım:"), 4, 0)
        self.spin_max_steps = QtWidgets.QSpinBox()
        self.spin_max_steps.setRange(1, 999)
        self.spin_max_steps.setValue(250)
        ai_form.addWidget(self.spin_max_steps, 4, 1)

        self.chk_fast_chess = QtWidgets.QCheckBox("Hızlı Satranç (Stockfish)")
        self.chk_fast_chess.setChecked(True)
        ai_form.addWidget(self.chk_fast_chess, 4, 2)

        self.lbl_board_state = QtWidgets.QLabel("Tahta: Henüz taranmadı | Stockfish 19: hazır")
        self.lbl_board_state.setStyleSheet("color: #79c0ff; font-size: 11px;")
        ai_form.addWidget(self.lbl_board_state, 5, 0, 1, 3)
        layout.addWidget(grp_ai)

        # 3. Ses Takibi
        grp_audio = QtWidgets.QGroupBox("Ses Takibi & Okuma")
        a_lay = QtWidgets.QVBoxLayout(grp_audio)
        a_row = QtWidgets.QHBoxLayout()
        self.chk_audio = QtWidgets.QCheckBox("Oyun Sesini Dinle")
        self.chk_tts = QtWidgets.QCheckBox("İpuçlarını Sesli Oku (TTS)")
        a_row.addWidget(self.chk_audio)
        a_row.addWidget(self.chk_tts)
        a_lay.addLayout(a_row)

        self.lbl_audio_state = QtWidgets.QLabel("Ses durumu: Henüz ölçülmedi")
        self.lbl_audio_state.setStyleSheet("color: #aab2c5; font-size: 11px;")
        self.lbl_audio_state.setWordWrap(True)
        a_lay.addWidget(self.lbl_audio_state)
        layout.addWidget(grp_audio)

        # 4. Görev / Oyun Açıklaması
        grp_task = QtWidgets.QGroupBox("Görev / Test Senaryosu")
        task_lay = QtWidgets.QVBoxLayout(grp_task)
        self.edit_task = QtWidgets.QPlainTextEdit()
        self.edit_task.setMaximumHeight(60)
        task_lay.addWidget(self.edit_task)
        layout.addWidget(grp_task)

        # 5. Kontrol Butonları
        ctrl_row = QtWidgets.QHBoxLayout()
        self.btn_once = QtWidgets.QPushButton("Tek İpucu Al (F8)")
        self.btn_once.clicked.connect(self.run_once)

        self.btn_loop = QtWidgets.QPushButton("Canlı Başlat")
        self.btn_loop.clicked.connect(self.toggle_loop)

        self.btn_stop = QtWidgets.QPushButton("ACİL DURDUR")
        self.btn_stop.setObjectName("StopBtn")
        self.btn_stop.clicked.connect(self.emergency_stop)

        ctrl_row.addWidget(self.btn_once)
        ctrl_row.addWidget(self.btn_loop)
        ctrl_row.addWidget(self.btn_stop)
        layout.addLayout(ctrl_row)

        self.shortcut_f8 = QtWidgets.QShortcut(QtGui.QKeySequence("F8"), self)
        self.shortcut_f8.activated.connect(self.run_once)

        self.lbl_status = QtWidgets.QLabel("Durum: Hazır | Acil çıkış: Fareyi sol üst köşeye çekin")
        self.lbl_status.setStyleSheet("color: #7ee787; font-size: 11px;")
        layout.addWidget(self.lbl_status)

        # 6. Canlı Günlük & İpucu Ekranı
        self.log_view = QtWidgets.QTextEdit()
        self.log_view.setReadOnly(True)
        self.log_view.document().setMaximumBlockCount(400)
        layout.addWidget(self.log_view, stretch=1)

        # Arka plan iş parçacığının Qt widget'larına dokunmaması için değişikliklerde anlık snapshot al
        for sig in (
            self.combo_backend.currentIndexChanged,
            self.combo_mode.currentIndexChanged,
            self.spin_interval.valueChanged,
            self.spin_max_steps.valueChanged,
            self.chk_grid.toggled,
            self.chk_fast_chess.toggled,
            self.chk_audio.toggled,
            self.chk_tts.toggled,
            self.edit_key_or_model.textChanged,
            self.edit_task.textChanged,
        ):
            sig.connect(self._refresh_settings_snapshot)

    def _load_to_ui(self) -> None:
        backend = self.settings.get("backend", "gemini")
        idx = self.combo_backend.findData(backend)
        if idx >= 0:
            self.combo_backend.setCurrentIndex(idx)
        self._on_backend_changed()

        mode = self.settings.get("mode", "hint")
        midx = self.combo_mode.findData(mode)
        if midx >= 0:
            self.combo_mode.setCurrentIndex(midx)

        self.spin_interval.setValue(float(self.settings.get("step_interval", 0.4)))
        self.spin_max_steps.setValue(int(self.settings.get("max_steps", 250)))
        self.chk_grid.setChecked(bool(self.settings.get("show_grid", True)))
        self.chk_fast_chess.setChecked(bool(self.settings.get("fast_chess_engine", True)))
        self.chk_audio.setChecked(bool(self.settings.get("audio_enabled", True)))
        self.chk_tts.setChecked(bool(self.settings.get("tts_enabled", False)))
        self.edit_task.setPlainText(str(self.settings.get("task_prompt", "")))
        self._refresh_settings_snapshot()

    def _refresh_settings_snapshot(self, *_args: Any) -> None:
        snap = self._collect_settings()
        with self._settings_lock:
            self._settings_snapshot = snap

    def _get_settings_snapshot(self) -> Dict[str, Any]:
        with self._settings_lock:
            return dict(self._settings_snapshot)

    def _on_backend_changed(self) -> None:
        backend = self.combo_backend.currentData()
        if backend == "ollama":
            self.lbl_key_or_model.setText("Ollama Model:")
            self.edit_key_or_model.setEchoMode(QtWidgets.QLineEdit.Normal)
            self.edit_key_or_model.setPlaceholderText("qwen2.5vl:3b veya moondream")
            self.edit_key_or_model.setText(str(self.settings.get("ollama_model", "qwen2.5vl:3b")))
        else:
            self.lbl_key_or_model.setText("API Key:")
            self.edit_key_or_model.setEchoMode(QtWidgets.QLineEdit.PasswordEchoOnEdit)
            self.edit_key_or_model.setPlaceholderText("Gemini API Anahtarı")
            self.edit_key_or_model.setText(str(self.settings.get("gemini_api_key", "")))

    def _collect_settings(self) -> Dict[str, Any]:
        backend = self.combo_backend.currentData()
        val = self.edit_key_or_model.text().strip()
        if backend == "ollama":
            self.settings["ollama_model"] = val or "qwen2.5vl:3b"
        else:
            self.settings["gemini_api_key"] = val

        self.settings["backend"] = backend
        self.settings["mode"] = self.combo_mode.currentData()
        self.settings["step_interval"] = float(self.spin_interval.value())
        self.settings["max_steps"] = int(self.spin_max_steps.value())
        self.settings["show_grid"] = self.chk_grid.isChecked()
        self.settings["fast_chess_engine"] = self.chk_fast_chess.isChecked()
        self.settings["audio_enabled"] = self.chk_audio.isChecked()
        self.settings["tts_enabled"] = self.chk_tts.isChecked()
        self.settings["task_prompt"] = self.edit_task.toPlainText().strip()
        return dict(self.settings)

    def _save_ui_settings(self) -> None:
        cfg = self._collect_settings()
        save_settings(cfg)
        self._append_log("Ayarlar /sgoinfre/ahelman/ai-game-agent/settings.json dosyasına kaydedildi.")

    def refresh_targets(self) -> None:
        prev_id = None
        if 0 <= self.combo_target.currentIndex() < len(self.targets):
            prev_id = self.targets[self.combo_target.currentIndex()].target_id

        self.targets = list_targets(self.settings.get("cdp_url", "http://127.0.0.1:9222"))
        self.combo_target.clear()
        if not self.targets:
            self.combo_target.addItem("Açık Google Chrome sekmesi bulunamadı", None)
            self._append_log("Uyarı: Açık Chrome penceresi bulunamadı. Chrome açıp 'Yenile' butonuna basın.")
            return

        sel_idx = 0
        for i, tgt in enumerate(self.targets):
            self.combo_target.addItem(tgt.label, tgt)
            if prev_id and tgt.target_id == prev_id:
                sel_idx = i
        self.combo_target.setCurrentIndex(sel_idx)
        self._append_log(f"{len(self.targets)} Chrome hedefi bulundu.")

    def _selected_target(self) -> Optional[ChromeTarget]:
        idx = self.combo_target.currentIndex()
        if 0 <= idx < len(self.targets):
            return self.targets[idx]
        return None

    def _open_cdp_chrome(self) -> None:
        script = os.path.join(BASE_DIR, "open_chrome_cdp.sh")
        if os.path.exists(script):
            subprocess.Popen(["bash", script], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            self._append_log("CDP Test Chrome başlatılıyor (profil: /sgoinfre)...")
            QtCore.QTimer.singleShot(2500, self.refresh_targets)
        else:
            self._append_log(f"Betik bulunamadı: {script}")

    def run_once(self) -> None:
        if self._busy_once or self.runner.is_running():
            return
        target = self._selected_target()
        if target is None:
            self.refresh_targets()
            target = self._selected_target()
        if target is None:
            self._append_log("[HATA] Hedef Chrome sekmesi seçili değil.")
            return

        cfg = self._collect_settings()
        save_settings(cfg)
        self._busy_once = True
        self.btn_once.setEnabled(False)

        def _job() -> None:
            try:
                self.runner.step_once(target, cfg)
            except Exception as exc:
                self.log_signal.emit(f"[HATA] {exc}")
                self.status_signal.emit("Hata")
            finally:
                self.once_done_signal.emit()

        threading.Thread(target=_job, daemon=True).start()

    def _on_once_finished(self) -> None:
        self._busy_once = False
        self.btn_once.setEnabled(True)

    def toggle_loop(self) -> None:
        if self.runner.is_running():
            self.runner.stop()
            self.btn_loop.setText("Canlı Başlat")
            self.btn_once.setEnabled(True)
            return

        target = self._selected_target()
        if target is None:
            self.refresh_targets()
            target = self._selected_target()
        if target is None:
            self._append_log("[HATA] Canlı takip için açık bir Chrome penceresi gerekli.")
            return

        cfg = self._collect_settings()
        with self._settings_lock:
            self._settings_snapshot = dict(cfg)
        save_settings(cfg)
        self.btn_loop.setText("Durdur")
        self.btn_once.setEnabled(False)
        self.runner.start_loop(target, self._get_settings_snapshot)

    def emergency_stop(self) -> None:
        self.runner.stop()
        self.btn_loop.setText("Canlı Başlat")
        self.btn_once.setEnabled(True)
        self._append_log("[ACİL DURDUR] Kullanıcı tarafından durduruldu.")

    def _on_status_change(self, status: str) -> None:
        self.lbl_status.setText(f"Durum: {status} | Acil çıkış: Fare sol üst köşe")
        if not self.runner.is_running() and status in ("Durdu", "Hazır"):
            self.btn_loop.setText("Canlı Başlat")
            self.btn_once.setEnabled(not self._busy_once)

    def _on_step_data(self, data: Dict[str, Any]) -> None:
        res = data.get("result") or {}
        audio = data.get("audio") or {}
        cap = data.get("capture") or {}
        binfo = cap.get("board_info")

        if binfo:
            self.lbl_board_state.setText(
                f"Tahta: 8x8 {binfo.get('type')} algılandı ({binfo.get('orientation')} altta, hassas 2-tık aktif)"
            )
            self.lbl_board_state.setStyleSheet("color: #7ee787; font-size: 11px;")
        else:
            self.lbl_board_state.setText("Tahta: Algılanmadı (0..1000 koordinat kılavuzu aktif)")
            self.lbl_board_state.setStyleSheet("color: #aab2c5; font-size: 11px;")

        self.lbl_audio_state.setText(f"Ses durumu: {audio.get('summary_tr', '-')}")

        model_tag = res.get("_model", "-") + (f" + {res.get('_engine_name', 'Motor')}" if res.get("_engine_fix") else "")
        lines = [
            f"--- Adım {data.get('step')} ({data.get('timestamp')}) [{model_tag}] ---",
            f"Gözlem: {res.get('observation', '')}",
            f"İpucu / Karar: {res.get('hint', '')}",
        ]
        if res.get("audio_feedback"):
            lines.append(f"Ses Yorumu: {res['audio_feedback']}")
        findings = res.get("findings") or []
        if findings:
            lines.append("Bulgular: " + " | ".join(findings))
        if data.get("console_errors"):
            lines.append("JS Konsol: " + " | ".join(data["console_errors"]))
        lines.append(f"Aksiyon: {data.get('action_status', '')}")
        self._append_log("\n".join(lines))

    def _append_log(self, text: str) -> None:
        self.log_view.append(text)
        sb = self.log_view.verticalScrollBar()
        sb.setValue(sb.maximum())

    def closeEvent(self, event: QtGui.QCloseEvent) -> None:
        self.runner.stop(wait_timeout=0.8)
        self.runner.bridge.close()
        close_engines()
        super().closeEvent(event)


def main() -> int:
    check_only = "--check-gui" in sys.argv
    app = QtWidgets.QApplication(sys.argv)
    panel = AgentPanel()
    if check_only:
        print("GUI_CHECK_OK", flush=True)
        panel.close()
        return 0
    panel.show()
    return app.exec_()


if __name__ == "__main__":
    raise SystemExit(main())

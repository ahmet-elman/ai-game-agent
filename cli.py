"""AI Oyun Test & İpucu Ajanı komut satırı arayüzü ve self-test aracı."""

import argparse
import os
import subprocess
import sys

from agent_loop import AgentRunner
from ai_brain import close_engines
from audio_listener import find_monitor_source, record_and_analyze
from chrome_bridge import ChromeBridge, list_targets
from config import BASE_DIR, REPORTS_DIR, TMP_DIR, ensure_dirs, load_settings


def cmd_list_targets(cdp_url: str) -> int:
    targets = list_targets(cdp_url)
    if not targets:
        print("Açık Google Chrome sekmesi/penceresi bulunamadı.")
        return 1
    for idx, tgt in enumerate(targets):
        print(f"[{idx}] {tgt.label}")
        if tgt.url:
            print(f"    URL: {tgt.url}")
    return 0


def cmd_self_test() -> int:
    ensure_dirs()
    cfg = load_settings()
    print(f"[1/4] Dizin kontrolü: BASE_DIR={BASE_DIR} (TMP={TMP_DIR}, REPORTS={REPORTS_DIR})")

    targets = list_targets(cfg.get("cdp_url", "http://127.0.0.1:9222"))
    print(f"[2/4] Chrome hedefleri: {len(targets)} adet bulundu.")
    for idx, tgt in enumerate(targets):
        print(f"      -> [{idx}] {tgt.label}")

    if targets:
        bridge = ChromeBridge()
        try:
            cap = bridge.capture(targets[0], draw_grid=True)
            s_size = os.path.getsize(cap["screen_path"])
            g_size = os.path.getsize(cap["model_image_path"])
            print(
                f"      Ekran görüntüsü OK: {cap['width']}x{cap['height']}, "
                f"screen={s_size}B, grid={g_size}B -> {cap['screen_path']}"
            )
        finally:
            bridge.close()
    else:
        print("      UYARI: Açık Chrome penceresi olmadığı için ekran görüntüsü testi atlandı.")

    mon = find_monitor_source()
    print(f"[3/4] Ses monitör kaynağı: {mon}")
    audio_res = record_and_analyze(duration=1.0, source_name=mon)
    print(f"      Ses testi ({'OK' if audio_res.get('ok') else 'UYARI'}): {audio_res.get('summary_tr')}")

    env = os.environ.copy()
    env.setdefault("QT_QPA_PLATFORM", "offscreen")
    gui_py = os.path.join(BASE_DIR, "gui_panel.py")
    proc = subprocess.run(
        [sys.executable, gui_py, "--check-gui"],
        env=env,
        capture_output=True,
        text=True,
        timeout=15,
        check=False,
    )
    if proc.returncode == 0 and "GUI_CHECK_OK" in proc.stdout:
        print("[4/4] PyQt5 GUI başlangıç kontrolü: OK")
    else:
        print(f"[4/4] PyQt5 GUI kontrolü HATA (rc={proc.returncode}): {proc.stdout} {proc.stderr}")
        return 1

    print("SELF_TEST_TAMAM")
    return 0


def cmd_run(args: argparse.Namespace) -> int:
    cfg = load_settings()
    if args.mode:
        cfg["mode"] = args.mode
    if args.goal:
        cfg["task_prompt"] = args.goal
    if args.no_audio:
        cfg["audio_enabled"] = False

    targets = list_targets(cfg.get("cdp_url", "http://127.0.0.1:9222"))
    if not targets:
        print("HATA: Açık Google Chrome sekmesi veya penceresi bulunamadı.", file=sys.stderr)
        return 1
    idx = max(0, min(args.index, len(targets) - 1))
    target = targets[idx]
    print(f"Seçilen hedef: {target.label}")

    runner = AgentRunner()
    try:
        if args.once:
            data = runner.step_once(target, cfg)
            res = data["result"]
            print("\n=== SONUÇ ===")
            print(f"Gözlem: {res.get('observation')}")
            print(f"İpucu/Karar: {res.get('hint')}")
            print(f"Ses: {data['audio'].get('summary_tr')}")
            print(f"Aksiyon: {data.get('action_status')}")
            print(f"Rapor: {data.get('report_path')}")
            return 0

        if args.loop:
            runner.start_loop(target, lambda: cfg)
            while runner.is_running():
                runner._thread.join(timeout=0.5)  # type: ignore[union-attr]
            return 0
    except KeyboardInterrupt:
        runner.stop()
        print("\nKullanıcı tarafından durduruldu.")
    finally:
        runner.bridge.close()
        close_engines()
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="AI Web Oyun Test & İpucu Ajanı CLI")
    parser.add_argument("--list-targets", action="store_true", help="Açık Chrome sekmelerini listele")
    parser.add_argument("--self-test", action="store_true", help="Ekran, ses ve GUI doğrulama testi")
    parser.add_argument("--once", action="store_true", help="Tek adım analiz yap")
    parser.add_argument("--loop", action="store_true", help="Sürekli döngüyü başlat")
    parser.add_argument("--index", type=int, default=0, help="Hedef Chrome indeksi")
    parser.add_argument("--mode", choices=["hint", "test"], help="Çalışma modu")
    parser.add_argument("--goal", type=str, help="Oyun veya test hedefi")
    parser.add_argument("--no-audio", action="store_true", help="Ses dinlemeyi kapat")
    args = parser.parse_args()

    cfg = load_settings()
    if args.list_targets:
        return cmd_list_targets(cfg.get("cdp_url", "http://127.0.0.1:9222"))
    if args.self_test:
        return cmd_self_test()
    if args.once or args.loop:
        return cmd_run(args)

    parser.print_help()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

# ai-game-agent

Chrome'daki web oyunlarını görüntü, sistem sesi ve opsiyonel satranç motoruyla analiz eden; güvenli X11/CDP kontrolüne sahip çok modlu oyun test ve satranç asistanı ajanı.

> *Multimodal AI game-testing and chess assistant agent for Chrome, combining Gemini Vision/Audio (or local Ollama VLM), persistent Stockfish UCI analysis, pixel-level 8×8 board tracking, and dual X11/CDP browser control.*

---

## Genel Bakış

`ai-game-agent`, kendi geliştirdiğiniz tarayıcı oyunlarını test etmek, tek oyunculu web oyunlarını incelemek ve bot pratikleri yürütmek için tasarlanmış bir Python masaüstü ve CLI aracıdır.

Ajan iki katmanlı bir karar mimarisi kullanır:

1. **Doğrulanmış Hızlı Yol (Satranç):** `8×8` tahta algılandığında ve konum piksel haritasıyla **64/64** eşleşip kilitlendiğinde VLM çağrısı beklenmeden doğrudan sıcak (kalıcı) **Stockfish** süreciyle yasal hamle üretilir.
2. **Çok Modlu VLM Yolu (Genel Oyunlar ve Kurtarma):** Tahta henüz kilitlenmediğinde, çelişki oluştuğunda veya satranç dışı bir web oyunu oynandığında ekran görüntüsü, opsiyonel etiketli tahta yakın çekimi, JS konsol hataları ve PipeWire/PulseAudio oyun sesi birlikte **Gemini** (veya yerel **Ollama**) modeline gönderilir.

## Mimari

```mermaid
flowchart LR
    Chrome["Google Chrome (X11 / CDP)"] --> Bridge["chrome_bridge.py<br/>Ekran Yakalama & 8x8 Algılama"]
    Audio["PipeWire / PulseAudio (.monitor)"] --> Listener["audio_listener.py<br/>WAV Kayıt & FFT/dB Analizi"]
    Bridge --> Loop["agent_loop.py<br/>Takipçi, Güvenlik & Döngü"]
    Listener --> Loop
    Loop -->|"64/64 doğrulandı"| Fast["ai_brain.py<br/>Kalıcı Stockfish / Minimax"]
    Loop -->|"İlk kilit / genel oyun"| VLM["ai_brain.py<br/>Gemini API / Yerel Ollama"]
    Fast --> Guard["Aksiyon & Odak Koruması"]
    VLM --> Guard
    Guard -->|"XTest / CDP Input"| Chrome
    Loop --> UI["gui_panel.py / cli.py"]
    Loop --> Report["reports/session_*.md"]
```

## Öne Çıkan Özellikler

- **Çift Chrome Köprüsü (X11 & CDP):**
  - *X11 modu:* Normal açılmış Chrome pencerelerini `_NET_CLIENT_LIST` ile bulur, `mss` ile hızlı yakalar ve `python-xlib` (XTest) üzerinden kontrol eder.
  - *CDP modu:* `--remote-debugging-port=9222` ile başlatılan izole Chrome sekmesine WebSocket üzerinden bağlanır; odak çalmadan girdi gönderir ve `console`/`exception`/`Log` hatalarını toplar.
- **Piksel Hassasiyetli 8×8 Tahta Algılama ve Takip:**
  - Checkerboard (satranç) ve düz çizgili `8×8` (dama) tahtalarını otomatik tespit eder, önbellekli ızgara doğrulamasıyla sonraki karelerde hızla teyit eder.
  - Otsu eşiklemesiyle 64 karenin tamamını `W` (beyaz), `B` (siyah) ve `.` (boş) olarak sınıflandırır; VLM için `a..h` / `1..8` etiketli yakın çekim tahta görüntüsü ve genel ekran için `0..1000` koordinat kılavuzu üretir.
  - Başlangıç konumunda (32 taş, **64/64** eşleşme) veya Gemini FEN doğrulaması sonrasında (`>= 60/64`) tahta takipçisini kilitler; kare kararlılık (animasyon) filtresi sayesinde hareket halindeki taşları yanlış hamle saymaz.
- **Kalıcı Satranç Motoru ve Taktik Doğrulama:**
  - `python-chess` üzerinden yerel Stockfish ikili dosyasını sıcak süreçte tutar; her hamlede yeni alt süreç başlatma maliyetini ortadan kaldırır.
  - Stockfish bulunamadığında veya çalıştırılamadığında `python-chess` tabanlı 2-kat minimax yedeğine düşer.
  - VLM tarafından döndürülen FEN piksel haritasıyla `>= 58/64` örtüştüğünde hamle yasallığı denetlenir ve motor tarafından doğrulanır.
- **Gemini Multimodal ve Yerel Ollama Desteği:**
  - Gemini için kalıcı HTTP oturumu, düşük gecikmeli `thinkingBudget`, otomatik model yedek zinciri (`gemini-3.5-flash-lite` → `gemini-flash-lite-latest` → `gemini-3.1-flash-lite-preview`), `thinking` uyumsuzluğunda `400` geri dönüşü ve geçici `429`/`5xx` hatalarında yeniden deneme içerir.
  - İstenirse yerel **Ollama** (`/api/chat`) ile tamamen çevrimdışı VLM modunda çalışabilir.
- **Oyun Sesi Dinleme ve Türkçe TTS:**
  - PipeWire (`pw-record`) veya PulseAudio (`parec`) `.monitor` kaynağı üzerinden sistem sesini yakalar; sessizlik/RMS/pik dB, 50 ms pencereli efekt piki sayımı ve FFT baskın frekans analizi yapar.
  - Sessiz olmayan kısa kayıtlar Gemini'ye `audio/wav` olarak iletilir. İsteğe bağlı olarak ipuçları `spd-say` veya `espeak` ile Türkçe sesli okunur.
- **PyQt5 Kontrol Paneli, CLI ve Oturum Raporlama:**
  - Her zaman üstte duran koyu temalı kontrol paneli (`F8` tek adım kısayolu), tam donanımlı CLI ve her oturum için otomatik `reports/session_YYYYMMDD_HHMMSS.md` raporu üretir.

## Proje Yapısı

| Dosya | Sorumluluk |
| :--- | :--- |
| `gui_panel.py` | Her zaman üstte duran koyu temalı PyQt5 kontrol paneli (`--check-gui` doğrulaması dahil) |
| `cli.py` | Komut satırı arayüzü ve sistem doğrulama (`--self-test`) aracı |
| `agent_loop.py` | Asenkron ajan döngüsü, 64/64 tahta takipçisi, takılma koruması, TTS ve Markdown raporlayıcı |
| `ai_brain.py` | Gemini multimodal istemcisi, Ollama istemcisi, kalıcı Stockfish süreci, minimax yedeği ve FEN doğrulama |
| `chrome_bridge.py` | X11 (`mss`/XTest) ve CDP WebSocket köprüsü, 8×8 tahta algılama, kare sınıflandırma ve `FailSafeError` |
| `audio_listener.py` | PipeWire/PulseAudio `.monitor` algılama, WAV başlık onarımı ve RMS/pik/FFT analizi |
| `config.py` | Varsayılan ayarlar, `settings.json` (`0600`) ve `GEMINI_API_KEY` yükleme, dizin yönetimi |
| `run.sh` | Önbellek/model ortam değişkenlerini ayarlayıp GUI veya `--cli` başlatan betik |
| `open_chrome_cdp.sh` | İzole profil ve `--remote-debugging-port=9222` ile test Chrome'u açan betik |

## Gereksinimler

### Sistem Gereksinimleri

- **Linux (X11 oturumu)** ve **Python 3** (PyQt5 arayüzü ve X11/XTest kontrolü için)
- **Google Chrome** (`/opt/google/chrome/chrome`, `/usr/bin/google-chrome-stable` veya `/usr/bin/google-chrome`)
- *Opsiyonel:* **PipeWire / PulseAudio** araçları (`pactl`, `pw-record` veya `parec`) — oyun sesi analizi için
- *Opsiyonel:* **Stockfish** çalıştırılabilir dosyası — hızlı ve yüksek kaliteli satranç motoru modu için
- *Opsiyonel:* **Ollama** — yerel VLM kullanımı için (`http://127.0.0.1:11434`)
- *Opsiyonel:* **speech-dispatcher (`spd-say`)** veya **`espeak`** — Türkçe sesli ipucu (TTS) için

### Python Bağımlılıkları

Projede kullanılan üçüncü parti paketler:

```bash
python3 -m venv venv
source venv/bin/activate
pip install mss numpy Pillow requests websocket-client python-xlib PyQt5 python-chess
```

> `python-chess` opsiyonel olarak `try/except` ile yüklenir; ancak satranç motoru, FEN doğrulama ve minimax yedeği için kurulması önerilir.

### Çalışma Dizini ve Stockfish Yolu

> [!NOTE]
> Mevcut kodda `BASE_DIR` varsayılan olarak 42 ortamına uygun **`/sgoinfre/ahelman/ai-game-agent`** yoluna sabitlenmiştir (`venv`, `settings.json`, `tmp`, `reports`, `chrome-cdp-profile`, `ollama-models` ve `bin/stockfish` bu dizin altında aranır).

Farklı bir makinede veya dizinde çalıştırmak için aşağıdaki yerlerdeki yolu kendi kurulum dizininizle güncellemeniz gerekir:

- `config.py` (`BASE_DIR`)
- `ai_brain.py` (`_best_move_stockfish` içindeki `sf_path`)
- `run.sh` (`BASE_DIR`)
- `open_chrome_cdp.sh` (`BASE_DIR`)
- `gui_panel.py` (isteğe bağlı: pencere başlığı ve ayar kayıt log metni)

Stockfish kullanacaksanız çalıştırılabilir ikili dosyayı `<BASE_DIR>/bin/stockfish` konumuna yerleştirip çalıştırma izni (`chmod +x`) verin. `bin/stockfish` dosyası `.gitignore` içindedir.

## Kullanım

### 1. Grafik Kontrol Paneli (GUI)

```bash
./run.sh
```

- **Yenile:** Açık CDP sekmelerini ve X11 Chrome pencerelerini listeler.
- **CDP Test Chrome Aç:** `open_chrome_cdp.sh` betiğini çalıştırarak izole bir test Chrome penceresi başlatır.
- **Tek İpucu Al (`F8`):** Tek adım yakalama ve analiz yapar.
- **Canlı Başlat / Durdur:** Seçili moda (`hint` veya `test`) göre sürekli döngüyü başlatır/durdurur.
- **ACİL DURDUR:** Ajan döngüsünü hemen sonlandırır.

### 2. CDP Test Chrome Başlatma

İsteğe bağlı olarak başlangıç URL'si verebilirsiniz:

```bash
./open_chrome_cdp.sh https://example.com
```

### 3. Komut Satırı Arayüzü (CLI)

```bash
# Sistem testi (dizinler, Chrome yakalama, ses kaynağı ve offscreen PyQt5 kontrolü)
./run.sh --cli --self-test

# Açık Chrome sekmelerini ve X11 pencerelerini listele
./run.sh --cli --list-targets

# Tek adım izleme ve ipucu
./run.sh --cli --once --mode hint

# Belirli bir sekmede ses kapalı sürekli test döngüsü
./run.sh --cli --loop --index 0 --mode test --no-audio --goal "Oyundaki butonları ve temel akışı test et."
```

Desteklenen CLI bayrakları: `--list-targets`, `--self-test`, `--once`, `--loop`, `--index`, `--mode {hint,test}`, `--goal`, `--no-audio`.

## Yapılandırma

Ayarlar `<BASE_DIR>/settings.json` dosyasından okunur ve GUI üzerinden kaydedildiğinde yalnızca sahibin okuyabileceği **`0600`** izinleriyle yazılır. `settings.json` içinde `gemini_api_key` boşsa **`GEMINI_API_KEY`** ortam değişkeni kullanılır:

```bash
export GEMINI_API_KEY="YOUR_API_KEY"
```

Başlıca ayar anahtarları (`config.py`):

| Anahtar | Varsayılan | Açıklama |
| :--- | :--- | :--- |
| `backend` | `"gemini"` | `"gemini"` veya `"ollama"` |
| `gemini_model` | `"gemini-3.5-flash-lite"` | Birincil Gemini modeli (yedek zinciri `gemini_fallback_models` ile yönetilir) |
| `thinking_budget` | `256` | Gemini `thinkingConfig.thinkingBudget` değeri (`0` ise kapatılır) |
| `chess_engine_assist` | `true` | `python-chess` / Stockfish FEN doğrulama ve hamle seçimi |
| `fast_chess_engine` | `true` | Doğrulanmış 64/64 konumlarda VLM beklemeden hızlı motor modu |
| `stockfish_time` | `0.25` | Hamle başına Stockfish düşünme süresi (sn, sınır `0.05..3.0`) |
| `stockfish_threads` | `2` | Stockfish iş parçacığı sayısı (sınır `1..4`) |
| `stockfish_hash_mb` | `32` | Stockfish hash belleği MB (sınır `16..128`) |
| `ollama_url` | `"http://127.0.0.1:11434"` | Yerel Ollama sunucu adresi |
| `ollama_model` | `"qwen2.5vl:3b"` | Yerel görsel model adı |
| `cdp_url` | `"http://127.0.0.1:9222"` | Chrome DevTools Protocol adresi |
| `audio_enabled` | `true` | PipeWire/PulseAudio oyun sesi dinleme |
| `audio_seconds` | `0.6` | Adım başına ses kayıt süresi (sn) |
| `step_interval` | `0.4` | Döngü adımları arası bekleme süresi (sn) |
| `max_steps` | `250` | Bir oturumdaki maksimum adım sayısı |
| `tts_enabled` | `false` | İpuçlarını Türkçe sesli okuma |
| `show_grid` | `true` | Görüntüye `0..1000` koordinat kılavuzu ekleme |
| `mode` | `"hint"` | `"hint"` (yalnızca ipucu) veya `"test"` (kontrollü aksiyon) |

## Güvenlik ve Kararlılık Korumaları

- **Acil Durdurma (Fail-Safe):** X11 kontrolü sırasında fare imleci sol üst köşeye (`x < 10 && y < 10`) çekilirse `FailSafeError` fırlatılır ve ajan anında durur. Sürükleme (`drag`) işlemleri `finally` bloğunda fare tuşunu serbest bırakır.
- **Odak Kilidi (X11):** `test` modunda hedef Chrome penceresi aktif pencere değilse yanlış yere tıklamamak için adım atlanır.
- **Piksel Tabanlı Hamle Engeli:** `board_move` öncesinde kaynak karenin boş veya rakip taş, hedef karenin ise kendi taşı olup olmadığı doğrulanır; geçersiz denemeler `ENGELLENDİ:` olarak kaydedilir ve tekrarlanmaz.
- **Otomatik Kurtarma ve Sınırlar:** Aynı `2-tık` hamlesi tahtayı değiştirmezse 2. denemede `drag` denenir, 4. denemede takipçi sıfırlanıp kısa mola verilir. 3 ardışık sabit kare çelişirse VLM yoluna düşülür. Üst üste 6 hata alındığında döngü güvenli şekilde durdurulur.
- **Gizli Bilgi Koruması:** `settings.json`, `.env`, `.env.*`, `chrome-cdp-profile/`, `ollama-models/`, `tmp/`, `reports/` ve `bin/stockfish` dosyaları `.gitignore` ile sürüm kontrolü dışındadır.

## Kullanım Kapsamı

Bu araç kendi geliştirdiğiniz web oyunlarını test etmek, tek oyunculu oyunlarda inceleme yapmak ve bot pratikleri yürütmek amacıyla hazırlanmıştır. Çevrimiçi oyunlarda insan rakiplere karşı platform kurallarına veya adil oyun ilkelerine aykırı şekilde kullanılmamalıdır.

## Çıktılar

Oturum boyunca geçici ekran görüntüleri ve ses kayıtları `<BASE_DIR>/tmp/` dizininde güncellenir (`latest_screen.jpg`, `latest_screen_grid.jpg`, `latest_board.jpg`, `latest_audio.wav`). Her çalıştırmada adım adım gözlem, FEN, ses özeti, konsol hataları ve aksiyon geçmişi `<BASE_DIR>/reports/session_YYYYMMDD_HHMMSS.md` dosyasına yazılır.

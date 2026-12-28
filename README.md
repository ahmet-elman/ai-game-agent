# AI Web Oyun Test & İpucu Ajanı (`/sgoinfre`)

> Chrome için hızlı görüntü/ses destekli AI oyun test ve satranç ajanı (Gemini Vision + yerel Stockfish 19 + X11/CDP kontrolü).
>
> *Fast multimodal AI game test & chess assistant agent for Chrome (Gemini Vision + local Stockfish 19 + X11/CDP control).*

Tüm kodlar, Python sanal ortamı (`venv`), önbellek, geçici ekran görüntüleri, ses kayıtları, Chrome CDP profili ve test raporları `/home/ahelman` kotasını harcamamak için **`/sgoinfre/ahelman/ai-game-agent`** dizininde tutulur.

## Öne Çıkan Özellikler

- **Çift Chrome Modu:** X11 (`mss` + XTest + kalıcı `Display`) ve CDP (`--remote-debugging-port=9222`).
- **Hızlı Satranç Motoru Modu:** Yerel **Stockfish 19** sıcak (kalıcı) süreçte çalışır; `64/64` piksel sınıflandırması ve animasyon kararlılık filtresiyle doğrulanmış konumlarda VLM beklemeden anında hamle üretir.
- **Gemini Multimodal + Yedekli Model Zinciri:** Kalıcı HTTP oturumu ve düşük gecikmeli `thinking_budget` ile hem ekran görüntüsünü hem oyun sesini (PipeWire `.monitor`) birlikte analiz eder.
- **Güvenlik Korumaları:** X11 odak kilidi, sol üst köşe `(0, 0)` acil durdurma (drag dahil tuş bırakma garantisi), 2-tık başarısızlığında otomatik `drag` yedeği ve 4-deneme takılma sınırı.

## Başlatma

- **Kontrol Paneli (GUI):**
  ```bash
  /home/ahelman/ai-ajan.sh
  ```
  veya doğrudan:
  ```bash
  /sgoinfre/ahelman/ai-game-agent/run.sh
  ```

- **Komut Satırı (CLI) ve Sistem Kontrolü:**
  ```bash
  /sgoinfre/ahelman/ai-game-agent/run.sh --cli --self-test
  /sgoinfre/ahelman/ai-game-agent/run.sh --cli --list-targets
  /sgoinfre/ahelman/ai-game-agent/run.sh --cli --once --mode hint
  ```

## İki Çalışma Modu

1. **Mevcut Açık Chrome Sekmesi (Sıfır Kurulum — X11):**
   Normal açtığınız Chrome penceresini otomatik tanır, görüntüyü `mss` ile alır, oyun iç sesini PipeWire `.monitor` üzerinden dinler ve XTest ile kontrol eder.
2. **CDP Test Chrome (`open_chrome_cdp.sh`):**
   Kendi geliştirdiğiniz web oyunlarında arka plan JS/Console hatalarını da yakalamak ve odak çalmadan tıklamak için paneldeki **"CDP Test Chrome Aç"** butonunu kullanabilirsiniz.

## Yapay Zeka Seçenekleri

- **Gemini 3.5 Flash Lite (Önerilen):** Bilgisayara %0 GPU/CPU yükü bindirir; hem ekran görüntüsünü hem de oyun sesini aynı anda anlar. Panelden Gemini API anahtarınızı girip **Kaydet**'e basın (veya `GEMINI_API_KEY` tanımlayın).
- **Yerel Ollama (VLM):** `OLLAMA_MODELS` otomatik olarak `/sgoinfre/ahelman/ai-game-agent/ollama-models` içine yönlendirilir. Hafif görsel modeller (`moondream` veya `qwen2.5vl:3b`) kullanmanız önerilir.

## Güvenlik ve Kullanım Kapsamı

- **Acil Durdurma:** Otomatik kontrol sırasında fare imlecini ekranın **sol üst köşesine `(0, 0)`** çekerseniz veya paneldeki **ACİL DURDUR** butonuna basarsanız ajan anında durur.
- Bu araç kendi geliştirdiğiniz oyunları test etmek, tek oyunculu web oyunları ve bot pratikleri için tasarlanmıştır; çevrimiçi insan rakiplere karşı adil oyun kurallarına aykırı şekilde kullanılmamalıdır.

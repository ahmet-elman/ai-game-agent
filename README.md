# AI Web Oyun Test & İpucu Ajanı (`/sgoinfre`)

Tüm kodlar, Python sanal ortamı (`venv`), önbellek, geçici ekran görüntüleri, ses kayıtları, Chrome CDP profili ve test raporları `/home/ahelman` kotasını harcamamak için **`/sgoinfre/ahelman/ai-game-agent`** dizininde tutulur.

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

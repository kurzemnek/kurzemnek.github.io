# Открытый бенчмарк русской телефонной речи и разделения ролей на CPU (`ushastik`)

> **Маркировка данных:** `СИНТЕТИЧЕСКИЙ УЧЕБНЫЙ НАБОР (ДОПУЩЕНИЕ), 0 РЕАЛЬНЫХ ПДн`.  
> Все аудиозаписи в `audio/` являются постановочными синтетическими диалогами (локальный нейросетевой синтез Silero TTS `v4_ru`, MIT License, голоса `xenia` и `eugene`, `seed=20261209`, плюс синтетическая двухголосая фикстура Windows `Irina` + `Pavel`). Клиентские записи не использовались.

## Состав пакета

- `generate_synthetic_calls.py` — детерминированный генератор корпуса и эталонной разметки `ground_truth_calls.json`.
- `audio/call_01_stereo_16k.wav` — 2 канала АТС (`левый = менеджер, правый = клиент`), 16 кГц PCM16, 36,45 с (модель «Восток 320», цены `148 500 ₽` и `400 950 ₽`, скидка `10%`, дата `18 ноября`, счёт `№ 412`).
- `audio/call_01_mono_16k.wav` — сведённый моно-вариант звонка №1, 16 кГц PCM16.
- `audio/call_01_telephony_8k_mono.wav` — узкополосный телефонный тракт 8 кГц (полосовой фильтр `300–3400 Гц` + шум линии `-42 dBFS`).
- `audio/call_02_overlap_stereo_16k.wav` — 2 канала АТС с перебиванием (клиент начинает 4-ю реплику за `1,15 с` до окончания вопроса менеджера), 16 кГц PCM16, 29,80 с.
- `audio/call_02_overlap_mono_16k.wav` — сведённый моно-вариант диалога с перебиванием, 16 кГц PCM16.
- `audio/call_03_fixture_irina_pavel_mono_16k.wav` — эталонный двухголосый диалог из `fixtures/` репозитория `ushastik` (Windows `Irina` + `Pavel`, 6 реплик, 53,82 с).
- `ground_truth_calls.json` — эталонный текст по репликам и ролям (`manager` / `client`) и SHA-256 всех WAV-файлов.
- `evaluate_ushastik_benchmark.py` — изолированный по процессам прогон на CPU (8 потоков, `socket.socket.connect` заблокирован) с расчётом `WER`, `CER`, `cpWER` / точности ролей, `RTF`, `Peak RSS` и проверкой атомарного экспорта `TXT / SRT / MD / JSON`.
- `results.json` — полный машиночитаемый протокол измерений на `AMD Ryzen 7 7800X3D` (Linux WSL2, Python 3.14.4).

## Как воспроизвести прогон

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install faster-whisper==1.2.1 av==18.1.0 sherpa-onnx==2.0.3 pywhispercpp==1.5.1 scipy \
  --extra-index-url https://download.pytorch.org/whl/cpu torch torchaudio transformers \
  hydra-core==1.3.8 omegaconf==2.3.0 antlr4-python3-runtime==4.9.3 sentencepiece

# Запуск изолированной оценки (после локальной загрузки моделей fetch_models.py)
python3 evaluate_ushastik_benchmark.py \
  --bench-dir . \
  --ushastik-repo /path/to/ushastik \
  --runtime-dir /path/to/ushastik_models
```

Страница программы и готовые архивы `v0.3.1` для Windows и macOS: <https://kurzemnek.ru/tools/ushastik> · Исходный репозиторий: <https://github.com/kurzemnek/ushastik>.

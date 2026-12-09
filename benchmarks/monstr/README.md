# Открытый бенчмарк обезличивания выгрузок CRM и 1С (`transgran-monstr`)

> **Маркировка данных:** `СИНТЕТИЧЕСКИЙ УЧЕБНЫЙ НАБОР (ДОПУЩЕНИЕ), 0 РЕАЛЬНЫХ ПДн`.  
> Все ФИО, телефоны (`+7 999 / 995`), адреса `@example.com / .org / .net` (RFC 2606), ИНН, СНИЛС и тестовые номера карт сгенерированы детерминированным скриптом при `seed=20261209`. Настоящие клиентские выгрузки не использовались.

## Состав пакета

- `generate_synthetic_dataset.py` — детерминированный генератор (`seed=20261209`) обоих входных файлов и эталона `ground_truth.json`.
- `synthetic_crm_deals.csv` — 150 сделок от 60 синтетических покупателей (40 повторных покупателей, 6 представлений одного телефона: `+7 (999) ...`, `8-999-...`, `7999...`, `'8 (999)...`, `7999....0`, `999-...`; 19 значений `yclid` и 17 значений `ClientID` со случайным совпадением контрольной суммы Луна; 30 строк со встроенными ПДн внутри `Комментарий менеджера` и 120 безопасных деловых комментариев).
- `synthetic_1c_multisheet.xlsx` — 3 листа в стиле 1С: видимый `Оплаты1С` (объединённый титул отчёта + 90 оплат), видимый `Возвраты1С` (шапка + 15 возвратов) и скрытый лист `СлужебныйРегистрПДн` (`sheet_state="hidden"`, 25 строк, 125 ячеек синтетических ПДн).
- `ground_truth.json` — эталон всех ПДн-сущностей, кластеров повторных заказов и контрольных сумм чистой выручки (`15 449 875,00 ₽` в CRM и `11 677 875,00 ₽` в 1С).
- `presidio_ru_config.json` — открытая конфигурация русского профиля Microsoft Presidio (`spacy ru_core_news_sm` + встроенные и русские регулярные распознаватели).
- `evaluate_monstr_benchmark.py` — скрипт прогона и подсчёта метрик.
- `results.json` — подписанный SHA-256 протокол фактического прогона на `AMD Ryzen 7 7800X3D` (Linux WSL2, Python 3.14.4).

## Как воспроизвести прогон локально

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install openpyxl==3.1.5 presidio-analyzer==2.2.366 presidio-anonymizer==2.2.366 \
  "https://github.com/explosion/spacy-models/releases/download/ru_core_news_sm-3.8.0/ru_core_news_sm-3.8.0-py3-none-any.whl"

# 1. Пересоздать синтетический набор (проверка детерминизма seed=20261209)
python3 generate_synthetic_dataset.py --out .

# 2. Запустить оценку (укажите локальный клон https://github.com/kurzemnek/transgran-monstr)
python3 evaluate_monstr_benchmark.py --bench-dir . --monstr-repo /path/to/transgran-monstr
```

Каноническая карточка программы и готовые сборки для Windows и macOS: <https://kurzemnek.ru/tools/monstr> · Разбор архитектуры и границ 152-ФЗ: <https://kurzemnek.ru/cases/transgran-monstr>.

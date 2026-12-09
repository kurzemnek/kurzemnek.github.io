#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Детерминированный генератор открытого бенчмарка обезличивания выгрузок CRM и 1С.
МАРКИРОВКА: СИНТЕТИЧЕСКИЙ УЧЕБНЫЙ НАБОР (ДОПУЩЕНИЕ), 0 РЕАЛЬНЫХ ПДн.

Генерирует при фиксированном seed=20261209:
  1. synthetic_crm_deals.csv       — 150 сделок от 60 синтетических покупателей (повторные оплаты, возвраты,
                                     6 форматов записи одного телефона, 18-значные yclid и 19-значные ClientID
                                     с долей совпадений по алгоритму Луна, 30 комментариев с ПДн внутри текста
                                     и 120 комментариев с безопасными номерами заказов, суммами и городами).
  2. synthetic_1c_multisheet.xlsx  — 3 листа: «Оплаты1С» (объединённая титульная шапка 1С + 90 строк оплат),
                                     «Возвраты1С» (шапка + 15 строк возвратов) и скрытый лист
                                     «СлужебныйРегистрПДн» (sheet_state='hidden', 25 строк синтетических ПДн).
  3. ground_truth.json             — точный эталон всех синтетических ПДн-сущностей, кластеров повторных
                                     покупателей, защищённых аналитических полей и контрольных сумм выручки.
"""
from __future__ import annotations

import argparse
import csv
from decimal import Decimal
import hashlib
import json
from pathlib import Path
import random

SEED = 20261209
DATASET_NOTICE = "СИНТЕТИЧЕСКИЙ УЧЕБНЫЙ НАБОР (ДОПУЩЕНИЕ), 0 РЕАЛЬНЫХ ПДн"

LAST_NAMES_M = [
    "Соколов", "Морозов", "Волков", "Лебедев", "Козлов", "Новиков", " Зайцев", "Павлов",
    "Семёнов", "Голубев", "Виноградов", "Богданов", "Воробьёв", "Фёдоров", "Михайлов",
    "Беляев", "Тарасов", "Белов", "Комаров", "Орлов", "Киселёв", "Макаров", "Андреев",
    "Ковалёв", "Ильин", "Гусев", "Титов", "Кузьмин", "Кудрявцев", "Баранов",
]
FIRST_NAMES_M = [
    "Артём", "Илья", "Максим", "Дмитрий", "Кирилл", "Андрей", "Павел", "Роман",
    "Сергей", "Алексей", "Виктор", "Николай", "Олег", "Денис", "Евгений",
]
PATRONYMICS_M = [
    "Викторович", "Игоревич", "Сергеевич", "Александрович", "Дмитриевич",
    "Павлович", "Николаевич", "Олегович", "Андреевич", "Михайлович",
]

LAST_NAMES_F = [
    "Соколова", "Морозова", "Волкова", "Лебедева", "Козлова", "Новикова", "Павлова",
    "Семёнова", "Голубева", "Виноградова", "Богданова", "Воробьёва", "Фёдорова", "Михайлова",
    "Беляева", "Тарасова", "Белова", "Комарова", "Орлова", "Киселёва", "Макарова", "Андреева",
    "Ковалёва", "Ильина", "Гусева", "Титова", "Кузьмина", "Кудрявцева", "Баранова", "Мельникова",
]
FIRST_NAMES_F = [
    "Елена", "Ольга", "Наталья", "Мария", "Светлана", "Анна", "Татьяна", "Ирина",
    "Екатерина", "Юлия", "Дарья", "Ксения", "Полина", "Вера", "Алина",
]
PATRONYMICS_F = [
    "Викторовна", "Игоревна", "Сергеевна", "Александровна", "Дмитриевна",
    "Павловна", "Николаевна", "Олеговна", "Андреевна", "Михайловна",
]

CITIES_SAFE = [
    "Нижний Новгород", "Ростов-на-Дону", "Набережные Челны", "Великий Новгород",
    "Екатеринбург", "Новосибирск", "Красноярск", "Самара", "Воронеж", "Пермь",
]
UTM_CAMPAIGNS = [
    ("yandex", "b2b_pumps_search_msk"),
    ("yandex", "b2b_compressors_rsya_rf"),
    ("yandex", "industrial_valves_retarg"),
    ("organic", "seo_catalog_nasosy"),
    ("direct", "repeat_account_portal"),
]


def luhn_check_digit(prefix_digits: str) -> str:
    """Compute final Luhn digit so prefix_digits + check_digit passes Luhn."""
    total = 0
    alt = True
    for ch in reversed(prefix_digits):
        d = ord(ch) - 48
        if alt:
            d *= 2
            if d > 9:
                d -= 9
        total += d
        alt = not alt
    return str((10 - (total % 10)) % 10)


def make_test_card(rng: random.Random, prefix4: str = "2202") -> str:
    """Synthetic test card number (valid MIR/Visa BIN + Luhn, non-existent synthetic test range)."""
    body = prefix4 + "".join(str(rng.randint(0, 9)) for _ in range(11))
    full = body + luhn_check_digit(body)
    return f"{full[0:4]} {full[4:8]} {full[8:12]} {full[12:16]}"


def make_synthetic_snils(idx: int) -> str:
    """Synthetic SNILS pattern XXX-XXX-XXX YY for test benchmark."""
    a = 140 + (idx % 700)
    b = 210 + ((idx * 17) % 700)
    c = 310 + ((idx * 31) % 600)
    chk = (a + b + c) % 99
    return f"{a:03d}-{b:03d}-{c:03d} {chk:02d}"


def make_synthetic_inn12(rng: random.Random, idx: int) -> str:
    """Synthetic 12-digit taxpayer-shaped test identifier."""
    region = 77 if idx % 2 == 0 else 50
    serial = f"{region:02d}{10 + (idx % 39):02d}{100000 + idx * 791:06d}"[:10]
    w1 = (7, 2, 4, 10, 3, 5, 9, 4, 6, 8)
    c1 = (sum(int(d) * w for d, w in zip(serial, w1)) % 11) % 10
    s11 = serial + str(c1)
    w2 = (3, 7, 2, 4, 10, 3, 5, 9, 4, 6, 8)
    c2 = (sum(int(d) * w for d, w in zip(s11, w2)) % 11) % 10
    return s11 + str(c2)


def format_phone_variant(digits10: str, variant_idx: int) -> str:
    """Format canonical 10-digit RU mobile number (999XXXXXXX) in 6 realistic CRM/Excel forms."""
    p1, p2, p3, p4 = digits10[:3], digits10[3:6], digits10[6:8], digits10[8:10]
    variants = [
        f"+7 ({p1}) {p2}-{p3}-{p4}",
        f"8-{p1}-{p2}-{p3}-{p4}",
        f"7{digits10}",
        f"'8 ({p1}) {p2} {p3} {p4}",
        f"7{digits10}.0",
        f"{p1}-{p2}-{p3}-{p4}",
    ]
    return variants[variant_idx % len(variants)]


def make_yclid(rng: random.Random, idx: int, force_luhn: bool) -> str:
    """18-digit Yandex Direct yclid starting with 173 (non-card BIN)."""
    prefix17 = "173" + f"{26100000000000 + idx * 9137 + rng.randint(10, 999):014d}"[:14]
    luhn_d = luhn_check_digit(prefix17)
    if force_luhn:
        return prefix17 + luhn_d
    non_luhn_d = str((int(luhn_d) + 1) % 10)
    return prefix17 + non_luhn_d


def make_client_id(rng: random.Random, idx: int, force_luhn: bool) -> str:
    """19-digit Yandex Metrika ClientID starting with 170 (non-card BIN)."""
    prefix18 = "170" + f"{940000000000000 + idx * 1543 + rng.randint(10, 999):015d}"[:15]
    luhn_d = luhn_check_digit(prefix18)
    if force_luhn:
        return prefix18 + luhn_d
    non_luhn_d = str((int(luhn_d) + 2) % 10)
    return prefix18 + non_luhn_d


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def generate_all(out_dir: Path) -> dict:
    import openpyxl
    from openpyxl.styles import Alignment, Font

    out_dir.mkdir(parents=True, exist_ok=True)
    rng = random.Random(SEED)

    # 1. Build 60 synthetic buyers
    buyers = []
    for b_idx in range(1, 61):
        is_female = (b_idx % 2 == 0)
        if is_female:
            ln = LAST_NAMES_F[(b_idx - 1) % len(LAST_NAMES_F)].strip()
            fn = FIRST_NAMES_F[(b_idx * 3) % len(FIRST_NAMES_F)]
            pt = PATRONYMICS_F[(b_idx * 5) % len(PATRONYMICS_F)]
        else:
            ln = LAST_NAMES_M[(b_idx - 1) % len(LAST_NAMES_M)].strip()
            fn = FIRST_NAMES_M[(b_idx * 3) % len(FIRST_NAMES_M)]
            pt = PATRONYMICS_M[(b_idx * 5) % len(PATRONYMICS_M)]
        fio_full = f"{ln} {fn} {pt}"
        fio_init = f"{ln} {fn[0]}.{pt[0]}."
        # Test mobile range 999110XXXX .. 999709XXXX
        digits10 = f"999{1100000 + b_idx * 9871:07d}"[:10]
        email_canon = f"synthetic.buyer{b_idx:02d}@example.com"
        email_mixed = f"Synthetic.Buyer{b_idx:02d}@example.com"
        inn = make_synthetic_inn12(rng, b_idx)
        buyers.append({
            "buyer_id": f"BUYER_{b_idx:02d}",
            "fio_full": fio_full,
            "fio_initials": fio_init,
            "phone_canon10": digits10,
            "email_canon": email_canon,
            "email_mixed": email_mixed,
            "inn": inn,
        })

    # Assign 150 deals across 60 buyers:
    # - Buyers 1..20: 1 deal each (20 deals)
    # - Buyers 21..45: 3 deals each (75 deals)
    # - Buyers 46..55: 4 deals each (40 deals)
    # - Buyers 56..60: 3 deals each (15 deals) -> total = 20 + 75 + 40 + 15 = 150 deals!
    deal_buyer_schedule = []
    for b_idx in range(0, 20):
        deal_buyer_schedule.append(buyers[b_idx])
    for b_idx in range(20, 45):
        deal_buyer_schedule.extend([buyers[b_idx]] * 3)
    for b_idx in range(45, 55):
        deal_buyer_schedule.extend([buyers[b_idx]] * 4)
    for b_idx in range(55, 60):
        deal_buyer_schedule.extend([buyers[b_idx]] * 3)
    assert len(deal_buyer_schedule) == 150
    rng.shuffle(deal_buyer_schedule)

    # Pick 30 exact deal indices (0..149) for embedded PII inside "Комментарий менеджера"
    comment_pii_indices = sorted(rng.sample(range(150), 30))
    comment_pii_set = set(comment_pii_indices)

    crm_header = [
        "deal_id",
        "created_at",
        "Покупатель ФИО",
        "Телефон",
        "E-mail",
        "ИНН плательщика",
        "yclid",
        "ClientID",
        "utm_source",
        "utm_campaign",
        "Статус сделки",
        "Сумма оплаты, руб.",
        "Сумма возврата, руб.",
        "Комментарий менеджера",
    ]

    crm_rows = []
    buyer_occurrence = {b["buyer_id"]: 0 for b in buyers}
    buyer_deals_map = {b["buyer_id"]: [] for b in buyers}
    buyer_phone_variants = {b["buyer_id"]: [] for b in buyers}

    embedded_comment_pii = []
    structured_pii_tokens = set()
    luhn_yclids = []
    luhn_client_ids = []

    crm_gross_paid = Decimal("0.00")
    crm_refunds = Decimal("0.00")

    paid_deals_for_1c = []
    refund_deals_for_1c = []

    pii_comment_counter = 0
    for idx, buyer in enumerate(deal_buyer_schedule):
        deal_num = 1001 + idx
        deal_id = f"CRM-2026-{deal_num}"
        day_offset = idx % 60
        month = 10 if day_offset < 31 else 11
        day = (day_offset + 1) if month == 10 else (day_offset - 30)
        created_at = f"2026-{month:02d}-{day:02d}"

        occ = buyer_occurrence[buyer["buyer_id"]]
        buyer_occurrence[buyer["buyer_id"]] += 1

        phone_raw = format_phone_variant(buyer["phone_canon10"], occ)
        email_raw = buyer["email_mixed"] if occ % 2 == 0 else buyer["email_canon"]
        fio_raw = buyer["fio_full"] if occ % 3 != 2 else buyer["fio_initials"]
        inn_raw = buyer["inn"]

        buyer_deals_map[buyer["buyer_id"]].append(deal_id)
        buyer_phone_variants[buyer["buyer_id"]].append(phone_raw)

        structured_pii_tokens.update([
            buyer["fio_full"],
            buyer["fio_initials"],
            buyer["phone_canon10"],
            buyer["email_canon"],
            inn_raw,
        ])

        # ~12% of yclid and ClientID intentionally pass Luhn checksum (realistic 10% rate)
        y_luhn = (idx % 8 == 0)
        c_luhn = (idx % 9 == 0)
        yclid = make_yclid(rng, idx + 1, force_luhn=y_luhn)
        client_id = make_client_id(rng, idx + 1, force_luhn=c_luhn)
        if y_luhn:
            luhn_yclids.append(yclid)
        if c_luhn:
            luhn_client_ids.append(client_id)

        utm_source, utm_campaign = UTM_CAMPAIGNS[idx % len(UTM_CAMPAIGNS)]

        base_price = Decimal(str(rng.choice([42000, 68500, 95000, 128000, 164500, 215000, 310000])))
        if idx % 10 == 0:
            status = "Возврат"
            paid_amt = base_price
            refund_amt = base_price
        elif idx % 15 == 7:
            status = "Частичный возврат"
            paid_amt = base_price
            refund_amt = (base_price * Decimal("0.25")).quantize(Decimal("0.01"))
        elif idx % 6 == 5:
            status = "В работе"
            paid_amt = Decimal("0.00")
            refund_amt = Decimal("0.00")
        else:
            status = "Оплачено"
            paid_amt = base_price
            refund_amt = Decimal("0.00")

        crm_gross_paid += paid_amt
        crm_refunds += refund_amt

        if idx in comment_pii_set:
            kind_mod = pii_comment_counter % 5
            pii_comment_counter += 1
            if kind_mod == 0:
                extra_p10 = f"995{8100000 + pii_comment_counter * 4321:07d}"[:10]
                extra_p_fmt = f"+7 ({extra_p10[:3]}) {extra_p10[3:6]}-{extra_p10[6:8]}-{extra_p10[8:10]}"
                comment = f"Учебная заметка: дублировать акт бухгалтеру по тел. {extra_p_fmt} до 18:00"
                embedded_comment_pii.append({
                    "deal_id": deal_id, "row_index": idx, "pii_type": "phone",
                    "token": extra_p_fmt, "digits": extra_p10,
                })
            elif kind_mod == 1:
                extra_mail = f"buh.otdel{pii_comment_counter:02d}@example.org"
                comment = f"Учебная заметка: закрывающие документы отправить на {extra_mail} после отгрузки"
                embedded_comment_pii.append({
                    "deal_id": deal_id, "row_index": idx, "pii_type": "email",
                    "token": extra_mail,
                })
            elif kind_mod == 2:
                extra_fio = f"Кузнецов Павел Игоревич" if pii_comment_counter % 2 == 0 else "Смирнова Вера Николаевна"
                comment = f"Учебная заметка: доверенность на складе предъявит {extra_fio}, пропуск № 408"
                embedded_comment_pii.append({
                    "deal_id": deal_id, "row_index": idx, "pii_type": "fio",
                    "token": extra_fio,
                })
            elif kind_mod == 3:
                extra_snils = make_synthetic_snils(500 + pii_comment_counter)
                comment = f"Учебная заметка: для разового пропуска водитель передал СНИЛС {extra_snils}"
                embedded_comment_pii.append({
                    "deal_id": deal_id, "row_index": idx, "pii_type": "snils",
                    "token": extra_snils,
                })
            else:
                extra_card = make_test_card(rng, "2202")
                comment = f"Учебная заметка: заявление на возврат переплаты на тестовую карту {extra_card}"
                embedded_comment_pii.append({
                    "deal_id": deal_id, "row_index": idx, "pii_type": "card",
                    "token": extra_card, "digits": extra_card.replace(" ", ""),
                })
        else:
            city = CITIES_SAFE[idx % len(CITIES_SAFE)]
            ean = f"46070123{10000 + idx * 37:05d}"
            order_no = f"1С-2026-{4000 + idx:04d}"
            comment = (
                f"Счёт {order_no}, поставка {city}, артикул {ean}, "
                f"партия {1 + (idx % 12)} шт., сумма по спецификации {paid_amt:.2f} руб."
            )

        row = [
            deal_id,
            created_at,
            fio_raw,
            phone_raw,
            email_raw,
            inn_raw,
            yclid,
            client_id,
            utm_source,
            utm_campaign,
            status,
            f"{paid_amt:.2f}",
            f"{refund_amt:.2f}",
            comment,
        ]
        crm_rows.append(row)

        if paid_amt > 0 and len(paid_deals_for_1c) < 90:
            paid_deals_for_1c.append((idx, buyer, deal_id, created_at, paid_amt, yclid))
        if refund_amt > 0:
            refund_deals_for_1c.append((idx, buyer, deal_id, created_at, refund_amt))

    # Ensure exactly 90 rows in Оплаты1С and 15 rows in Возвраты1С
    assert len(paid_deals_for_1c) == 90, f"Expected 90 paid 1C rows, got {len(paid_deals_for_1c)}"
    # Refund rows: 15 (idx % 10 == 0 gives 15, plus partial refunds -> slice first 15)
    refund_deals_for_1c = refund_deals_for_1c[:15]
    assert len(refund_deals_for_1c) == 15

    csv_path = out_dir / "synthetic_crm_deals.csv"
    with csv_path.open("w", encoding="utf-8-sig", newline="") as f:
        writer = csv.writer(f, delimiter=";")
        writer.writerow(crm_header)
        writer.writerows(crm_rows)

    # 2. Build multi-sheet 1C workbook: synthetic_1c_multisheet.xlsx
    wb = openpyxl.Workbook()

    # Sheet 1 (visible): Оплаты1С with merged 1C report banner rows
    ws_paid = wb.active
    ws_paid.title = "Оплаты1С"
    ws_paid.merge_cells("A1:I1")
    ws_paid["A1"] = f"Отчёт 1С:Управление торговлей — Ведомость оплат покупателей ({DATASET_NOTICE})"
    ws_paid["A1"].font = Font(bold=True, size=11)
    ws_paid["A1"].alignment = Alignment(horizontal="left")

    ws_paid.merge_cells("A2:I2")
    ws_paid["A2"] = "Период отбора: 01.10.2026 – 30.11.2026 · Организация: ООО «Учебный Стенд Промышленного Оборудования»"

    paid_1c_header = [
        "Документ 1С",
        "Дата оплаты",
        "Плательщик ФИО",
        "Телефон",
        "E-mail",
        "ИНН плательщика",
        "yclid",
        "Сумма оплаты, руб.",
        "Примечание 1С",
    ]
    ws_paid.append(paid_1c_header)

    xlsx_paid_sum = Decimal("0.00")
    xlsx_embedded_pii = []
    xlsx_buyer_docs = {b["buyer_id"]: [] for b in buyers}

    for r_i, (orig_idx, buyer, deal_id, dt_str, paid_amt, yclid) in enumerate(paid_deals_for_1c, 1):
        doc_id = f"ПКО-2026-{r_i:04d}"
        # Intentionally shift phone variant by +2 relative to CRM so cross-file join tests format normalization!
        phone_1c = format_phone_variant(buyer["phone_canon10"], r_i + 2)
        email_1c = buyer["email_canon"] if r_i % 2 == 0 else buyer["email_mixed"]
        xlsx_paid_sum += paid_amt
        xlsx_buyer_docs[buyer["buyer_id"]].append(doc_id)

        if r_i <= 15:
            extra_p10 = f"995{7200000 + r_i * 3191:07d}"[:10]
            extra_p_fmt = f"8 ({extra_p10[:3]}) {extra_p10[3:6]}-{extra_p10[6:8]}-{extra_p10[8:10]}"
            note_1c = f"Оплата по счёту {deal_id}, сверка с казначеем тел. {extra_p_fmt}"
            xlsx_embedded_pii.append({
                "sheet": "Оплаты1С", "doc_id": doc_id, "row_index": r_i,
                "pii_type": "phone", "token": extra_p_fmt, "digits": extra_p10,
            })
        else:
            note_1c = f"Безналичная оплата по заказу {deal_id}, НДС 20% включён, сумма {paid_amt:.2f}"

        ws_paid.append([
            doc_id,
            dt_str,
            buyer["fio_full"],
            phone_1c,
            email_1c,
            buyer["inn"],
            yclid,
            f"{paid_amt:.2f}",
            note_1c,
        ])

    # Sheet 2 (visible): Возвраты1С
    ws_ref = wb.create_sheet(title="Возвраты1С")
    ws_ref.merge_cells("A1:F1")
    ws_ref["A1"] = f"Реестр возвратов покупателям 1С за октябрь–ноябрь 2026 ({DATASET_NOTICE})"
    ws_ref["A1"].font = Font(bold=True, size=11)
    ws_ref.append([
        "Документ возврата",
        "Дата возврата",
        "Плательщик ФИО",
        "Телефон",
        "Сумма возврата, руб.",
        "Основание",
    ])
    xlsx_refund_sum = Decimal("0.00")
    for r_i, (orig_idx, buyer, deal_id, dt_str, ref_amt) in enumerate(refund_deals_for_1c, 1):
        rdoc_id = f"РКО-В-2026-{r_i:03d}"
        phone_ref = format_phone_variant(buyer["phone_canon10"], r_i + 4)
        xlsx_refund_sum += ref_amt
        ws_ref.append([
            rdoc_id,
            dt_str,
            buyer["fio_initials"],
            phone_ref,
            f"{ref_amt:.2f}",
            f"Возврат по рекламации к сделке {deal_id}, акт № АР-{100 + r_i}",
        ])

    # Sheet 3 (HIDDEN!): СлужебныйРегистрПДн
    ws_hidden = wb.create_sheet(title="СлужебныйРегистрПДн")
    ws_hidden.sheet_state = "hidden"
    ws_hidden.append([
        "Табельный код",
        "ФИО сотрудника (синтетика)",
        "Личный телефон",
        "Личный E-mail",
        "СНИЛС (синтетика)",
        "Карта зарплатная (тест Луна)",
    ])
    hidden_sheet_pii = []
    for h_i in range(1, 26):
        ln = LAST_NAMES_M[(h_i + 7) % len(LAST_NAMES_M)].strip()
        fn = FIRST_NAMES_M[(h_i + 2) % len(FIRST_NAMES_M)]
        pt = PATRONYMICS_M[(h_i + 4) % len(PATRONYMICS_M)]
        h_fio = f"{ln} {fn} {pt}"
        h_p10 = f"995{6100000 + h_i * 5521:07d}"[:10]
        h_phone = f"+7 ({h_p10[:3]}) {h_p10[3:6]}-{h_p10[6:8]}-{h_p10[8:10]}"
        h_mail = f"staff.synth{h_i:02d}@example.net"
        h_snils = make_synthetic_snils(800 + h_i)
        h_card = make_test_card(rng, "4276" if h_i % 2 == 0 else "2200")
        ws_hidden.append([f"EMP-{h_i:03d}", h_fio, h_phone, h_mail, h_snils, h_card])
        hidden_sheet_pii.append({
            "emp_id": f"EMP-{h_i:03d}",
            "fio": h_fio,
            "phone": h_phone,
            "phone_digits": h_p10,
            "email": h_mail,
            "snils": h_snils,
            "card": h_card,
            "card_digits": h_card.replace(" ", ""),
        })

    xlsx_path = out_dir / "synthetic_1c_multisheet.xlsx"
    wb.save(xlsx_path)

    repeat_clusters = {
        b["buyer_id"]: {
            "phone_canon10": b["phone_canon10"],
            "email_canon": b["email_canon"],
            "crm_deal_ids": buyer_deals_map[b["buyer_id"]],
            "crm_phone_variants": buyer_phone_variants[b["buyer_id"]],
            "xlsx_paid_doc_ids": xlsx_buyer_docs[b["buyer_id"]],
        }
        for b in buyers
        if len(buyer_deals_map[b["buyer_id"]]) >= 2
    }

    ground_truth = {
        "dataset_notice": DATASET_NOTICE,
        "seed": SEED,
        "files": {
            "crm_csv": {
                "filename": csv_path.name,
                "sha256": sha256_file(csv_path),
                "rows": len(crm_rows),
                "columns": crm_header,
                "unique_buyers": len(buyers),
                "repeat_buyers_count": len(repeat_clusters),
                "structured_pii_cells_total": len(crm_rows) * 4,  # ФИО, Телефон, E-mail, ИНН
                "embedded_comment_pii_rows": len(embedded_comment_pii),
                "safe_comment_rows": len(crm_rows) - len(embedded_comment_pii),
                "luhn_matching_yclids_count": len(luhn_yclids),
                "luhn_matching_client_ids_count": len(luhn_client_ids),
                "control_sums": {
                    "gross_paid_rub": f"{crm_gross_paid:.2f}",
                    "refunds_rub": f"{crm_refunds:.2f}",
                    "net_revenue_rub": f"{(crm_gross_paid - crm_refunds):.2f}",
                },
            },
            "xlsx_1c": {
                "filename": xlsx_path.name,
                "sha256": sha256_file(xlsx_path),
                "sheets": [
                    {"title": "Оплаты1С", "state": "visible", "data_rows": 90, "merged_banner_rows": 2},
                    {"title": "Возвраты1С", "state": "visible", "data_rows": 15, "merged_banner_rows": 1},
                    {"title": "СлужебныйРегистрПДн", "state": "hidden", "data_rows": 25, "pii_cells": 125},
                ],
                "visible_structured_pii_cells": 90 * 4 + 15 * 2,  # Оплаты1С(ФИО,Тел,Email,ИНН=360) + Возвраты1С(ФИО,Тел=30) = 390
                "visible_embedded_note_pii_rows": len(xlsx_embedded_pii),
                "hidden_sheet_pii_cells": len(hidden_sheet_pii) * 5,
                "control_sums": {
                    "paid_rub": f"{xlsx_paid_sum:.2f}",
                    "refunds_rub": f"{xlsx_refund_sum:.2f}",
                    "net_revenue_rub": f"{(xlsx_paid_sum - xlsx_refund_sum):.2f}",
                },
            },
        },
        "buyers": buyers,
        "repeat_buyer_clusters": repeat_clusters,
        "crm_embedded_comment_pii": embedded_comment_pii,
        "xlsx_embedded_note_pii": xlsx_embedded_pii,
        "xlsx_hidden_sheet_pii": hidden_sheet_pii,
        "luhn_yclids": luhn_yclids,
        "luhn_client_ids": luhn_client_ids,
    }

    gt_path = out_dir / "ground_truth.json"
    gt_path.write_text(json.dumps(ground_truth, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return ground_truth


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Генератор синтетического бенчмарка обезличивания CRM/1С")
    parser.add_argument("--out", type=Path, default=Path(__file__).resolve().parent)
    gt = generate_all(parser.parse_args().out)
    print(json.dumps({
        "notice": gt["dataset_notice"],
        "seed": gt["seed"],
        "crm_csv": gt["files"]["crm_csv"],
        "xlsx_1c": gt["files"]["xlsx_1c"],
    }, ensure_ascii=False, indent=2))

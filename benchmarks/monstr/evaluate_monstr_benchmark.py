#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Воспроизводимый прогон и оценка Бенчмарка 1: обезличивание выгрузок CRM и 1С.
МАРКИРОВКА: СИНТЕТИЧЕСКИЙ УЧЕБНЫЙ НАБОР (ДОПУЩЕНИЕ), 0 РЕАЛЬНЫХ ПДн.

Испытываемые инструменты на одном железе и одних входных файлах
(synthetic_crm_deals.csv + synthetic_1c_multisheet.xlsx):
  1. transgran-monstr v1.6.0 (исходный код main, commit 28fba21, 0 зависимостей)
  2. transgran-monstr v1.5.3 (стабильный релиз GitHub tag v1.5.3, commit 913fe76, 0 зависимостей)
  3. Колоночное маскирование (модель класса MaskSheet: SHA-256 выбранных колонок ПДн без
     нормализации телефонов, без разбора свободного текста и без удаления скрытых листов XLSX)
  4. Microsoft Presidio 2.2.366 (presidio-analyzer 2.2.366 + presidio-anonymizer 2.2.366 +
     spacy 3.8.18 + ru_core_news_sm 3.8.0 + phonenumbers 9.0.45 + опубликованный RU-профиль
     presidio_ru_config.json)
"""
from __future__ import annotations

import argparse
import csv
from decimal import Decimal, InvalidOperation
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import platform
import re
import shutil
import subprocess
import sys
import tempfile
import time

DATASET_NOTICE = "СИНТЕТИЧЕСКИЙ УЧЕБНЫЙ НАБОР (ДОПУЩЕНИЕ), 0 РЕАЛЬНЫХ ПДн"

ANALYTICAL_CRM_COLS = (
    "deal_id",
    "created_at",
    "yclid",
    "ClientID",
    "utm_source",
    "utm_campaign",
    "Статус сделки",
    "Сумма оплаты, руб.",
    "Сумма возврата, руб.",
)

STRUCTURED_PII_CRM_COLS = (
    "Покупатель ФИО",
    "Телефон",
    "E-mail",
    "ИНН плательщика",
)


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def read_semicolon_csv(path: Path) -> tuple[list[str], list[list[str]]]:
    text = path.read_bytes().decode("utf-8-sig")
    rows = list(csv.reader(text.splitlines(), delimiter=";"))
    rows = [r for r in rows if any(c.strip() for c in r)]
    if not rows:
        return [], []
    return rows[0], rows[1:]


def parse_dec(val: str) -> Decimal:
    cleaned = (val or "").strip().lstrip("'").replace(" ", "").replace("\u00a0", "").replace(",", ".")
    if not cleaned:
        return Decimal("0.00")
    try:
        return Decimal(cleaned)
    except InvalidOperation:
        return Decimal("0.00")


def load_monstr_module(script_path: Path, module_name: str, config_dir: Path):
    """Load anonymizer.py cleanly with an isolated XDG_CONFIG_HOME."""
    config_dir.mkdir(parents=True, exist_ok=True)
    os.environ["XDG_CONFIG_HOME"] = str(config_dir)
    spec = importlib.util.spec_from_file_location(module_name, str(script_path))
    mod = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(mod)
    return mod


# ── Baseline 2: MaskSheet-class column masking ───────────────────────────────

def mask_cell_sha256(val: str, salt: str = "masksheet-local-salt-20261209") -> str:
    t = (val or "").strip()
    if not t:
        return ""
    return hashlib.sha256((salt + ":" + t).encode("utf-8")).hexdigest()[:32]


def run_masksheet_baseline(crm_csv: Path, xlsx_1c: Path, work_dir: Path) -> dict:
    """
    Deterministic model of column-based spreadsheet masking (MaskSheet class):
    - Hashes explicitly selected structured PII columns verbatim (SHA-256 of raw cell string,
      no phone format canonicalization).
    - Leaves unselected analytical columns and free-text comment columns untouched.
    - On .xlsx, masks selected PII columns on visible sheets in-place via openpyxl and saves
      the workbook (hidden sheets remain in the workbook archive unless manually inspected/deleted).
    """
    import openpyxl

    work_dir.mkdir(parents=True, exist_ok=True)
    out_csv = work_dir / "synthetic_crm_deals_masksheet.csv"
    out_xlsx = work_dir / "synthetic_1c_multisheet_masksheet.xlsx"

    t0 = time.perf_counter()
    header, rows = read_semicolon_csv(crm_csv)
    pii_col_set = set(STRUCTURED_PII_CRM_COLS)
    pii_indices = {i for i, h in enumerate(header) if h in pii_col_set}
    out_rows = []
    for r in rows:
        out_rows.append([mask_cell_sha256(v) if i in pii_indices else v for i, v in enumerate(r)])
    with out_csv.open("w", encoding="utf-8-sig", newline="") as f:
        w = csv.writer(f, delimiter=";")
        w.writerow(header)
        w.writerows(out_rows)
    csv_ms = (time.perf_counter() - t0) * 1000.0

    t1 = time.perf_counter()
    wb = openpyxl.load_workbook(xlsx_1c)
    explicit_xlsx_pii_headers = {"Плательщик ФИО", "Телефон", "E-mail", "ИНН плательщика"}
    for ws in wb.worksheets:
        if ws.sheet_state != "visible":
            # Column masker UI shows only visible tabs to the operator
            continue
        header_row_idx = None
        pii_cols_1based = set()
        for r_idx in range(1, min(10, ws.max_row + 1)):
            vals = [str(ws.cell(r_idx, c).value or "").strip() for c in range(1, ws.max_column + 1)]
            if any(v in explicit_xlsx_pii_headers for v in vals):
                header_row_idx = r_idx
                pii_cols_1based = {c + 1 for c, v in enumerate(vals) if v in explicit_xlsx_pii_headers}
                break
        if header_row_idx is not None:
            for r_idx in range(header_row_idx + 1, ws.max_row + 1):
                for c_idx in pii_cols_1based:
                    cell = ws.cell(r_idx, c_idx)
                    if cell.value is not None and str(cell.value).strip():
                        cell.value = mask_cell_sha256(str(cell.value))
    wb.save(out_xlsx)
    xlsx_ms = (time.perf_counter() - t1) * 1000.0

    return {
        "out_csv": out_csv,
        "out_xlsx": out_xlsx,
        "csv_ms": round(csv_ms, 2),
        "xlsx_ms": round(xlsx_ms, 2),
        "total_ms": round(csv_ms + xlsx_ms, 2),
    }


# ── Baseline 3: Real Microsoft Presidio (RU spaCy + Regex profile) ───────────

def build_presidio_engines(config_path: Path):
    from presidio_analyzer import AnalyzerEngine, Pattern, PatternRecognizer, RecognizerRegistry
    from presidio_analyzer.nlp_engine import NlpEngineProvider
    from presidio_analyzer.predefined_recognizers import (
        CreditCardRecognizer,
        EmailRecognizer,
        PhoneRecognizer,
        SpacyRecognizer,
    )
    from presidio_anonymizer import AnonymizerEngine
    from presidio_anonymizer.entities import OperatorConfig

    cfg = json.loads(config_path.read_text(encoding="utf-8"))
    provider = NlpEngineProvider(nlp_configuration=cfg["nlp_engine"])
    nlp_engine = provider.create_engine()

    registry = RecognizerRegistry(supported_languages=["ru"])
    registry.add_recognizer(SpacyRecognizer(supported_language="ru", supported_entities=["PERSON"]))
    registry.add_recognizer(PhoneRecognizer(supported_language="ru", supported_regions=["RU"]))
    registry.add_recognizer(EmailRecognizer(supported_language="ru"))
    registry.add_recognizer(CreditCardRecognizer(supported_language="ru"))

    for custom in cfg["custom_ru_pattern_recognizers"]:
        pat = Pattern(name=f"{custom['entity']}_pat", regex=custom["regex"], score=custom["score"])
        registry.add_recognizer(
            PatternRecognizer(
                supported_entity=custom["entity"],
                patterns=[pat],
                supported_language="ru",
            )
        )

    analyzer = AnalyzerEngine(registry=registry, nlp_engine=nlp_engine, supported_languages=["ru"])
    anonymizer = AnonymizerEngine()
    operators = {
        entity: OperatorConfig(op_cfg["type"], {k: v for k, v in op_cfg.items() if k != "type"})
        for entity, op_cfg in cfg["operators"].items()
    }
    return analyzer, anonymizer, operators, float(cfg["score_threshold"])


def presidio_scrub_cell(text: str, analyzer, anonymizer, operators: dict, threshold: float) -> str:
    if not text or not text.strip():
        return text
    entities = list(operators.keys())
    results = analyzer.analyze(text=text, language="ru", entities=entities, score_threshold=threshold)
    if not results:
        return text
    return anonymizer.anonymize(text=text, analyzer_results=results, operators=operators).text


def run_presidio_benchmark(crm_csv: Path, xlsx_1c: Path, config_path: Path, work_dir: Path) -> dict:
    import openpyxl

    work_dir.mkdir(parents=True, exist_ok=True)
    init_t0 = time.perf_counter()
    analyzer, anonymizer, operators, threshold = build_presidio_engines(config_path)
    init_ms = (time.perf_counter() - init_t0) * 1000.0

    out_csv = work_dir / "synthetic_crm_deals_presidio.csv"
    out_xlsx = work_dir / "synthetic_1c_multisheet_presidio.xlsx"

    t0 = time.perf_counter()
    header, rows = read_semicolon_csv(crm_csv)
    out_rows = [
        [presidio_scrub_cell(cell, analyzer, anonymizer, operators, threshold) for cell in row]
        for row in rows
    ]
    with out_csv.open("w", encoding="utf-8-sig", newline="") as f:
        w = csv.writer(f, delimiter=";")
        w.writerow(header)
        w.writerows(out_rows)
    csv_ms = (time.perf_counter() - t0) * 1000.0

    # Fair wrapper over openpyxl: processes ALL sheets (even hidden ones) cell-by-cell
    # except header rows; we also record note that Presidio SDK itself does not read .xlsx natively.
    t1 = time.perf_counter()
    wb = openpyxl.load_workbook(xlsx_1c)
    known_headers = {
        "Документ 1С", "Плательщик ФИО", "Документ возврата", "Табельный код",
    }
    for ws in wb.worksheets:
        for r_idx in range(1, ws.max_row + 1):
            row_vals = [str(ws.cell(r_idx, c).value or "").strip() for c in range(1, ws.max_column + 1)]
            if any(v in known_headers for v in row_vals):
                continue
            # Skip merged title banner rows on row 1-2
            if r_idx <= 2 and sum(1 for v in row_vals if v) <= 1:
                continue
            for c_idx in range(1, ws.max_column + 1):
                cell = ws.cell(r_idx, c_idx)
                if cell.value is not None and str(cell.value).strip():
                    cell.value = presidio_scrub_cell(str(cell.value), analyzer, anonymizer, operators, threshold)
    wb.save(out_xlsx)
    xlsx_ms = (time.perf_counter() - t1) * 1000.0

    return {
        "out_csv": out_csv,
        "out_xlsx": out_xlsx,
        "init_ms": round(init_ms, 2),
        "csv_ms": round(csv_ms, 2),
        "xlsx_ms": round(xlsx_ms, 2),
        "total_ms": round(csv_ms + xlsx_ms, 2),
    }


# ── Evaluation logic against ground_truth.json ──────────────────────────────

def raw_pii_survived(cell_val: str, orig_val: str, pii_kind: str) -> bool:
    """Check if raw PII value or its identifying core survived inside cell_val."""
    if not cell_val or not orig_val:
        return False
    low_c = cell_val.lower()
    low_o = orig_val.lower().strip()
    if low_o in low_c:
        return True
    if pii_kind == "phone":
        digits = re.sub(r"\D", "", orig_val.replace(".0", ""))
        canon10 = digits[-10:] if len(digits) >= 10 else digits
        c_digits = re.sub(r"\D", "", cell_val)
        # Note: a 32-char or 64-char hex hash can accidentally contain short digit runs,
        # but a 10-digit canonical phone number in decimal digits inside non-hex text is a leak.
        if re.fullmatch(r"[0-9a-f]{32,64}", low_c.strip()):
            return False
        if canon10 and len(canon10) == 10 and canon10 in c_digits:
            return True
    elif pii_kind == "fio":
        surname = orig_val.strip().split()[0].lower()
        if len(surname) >= 4 and surname in low_c:
            return True
    elif pii_kind == "card":
        digits = re.sub(r"\D", "", orig_val)
        c_digits = re.sub(r"\D", "", cell_val)
        if digits and digits in c_digits:
            return True
    return False


def evaluate_crm_output(orig_csv: Path, out_csv: Path | None, gt: dict) -> dict:
    orig_header, orig_rows = read_semicolon_csv(orig_csv)
    if out_csv is None or not out_csv.is_file():
        return {"saved": False, "reason": "Gate blocked file creation or no output produced"}

    out_header, out_rows = read_semicolon_csv(out_csv)
    orig_idx = {h: i for i, h in enumerate(orig_header)}

    # Map output columns back to original columns (handling "Телефон (хеш)")
    out_col_map: dict[str, int] = {}
    for j, oh in enumerate(out_header):
        base = oh[:-5].strip() if oh.endswith("(хеш)") else oh.strip()
        out_col_map[base] = j

    # 1. Structured PII leaks (600 cells: 150 rows x 4 columns)
    structured_total = len(orig_rows) * len(STRUCTURED_PII_CRM_COLS)
    structured_leaks = 0
    kind_by_col = {
        "Покупатель ФИО": "fio",
        "Телефон": "phone",
        "E-mail": "email",
        "ИНН плательщика": "inn",
    }
    for r_i, orig_r in enumerate(orig_rows):
        out_r = out_rows[r_i] if r_i < len(out_rows) else []
        for col in STRUCTURED_PII_CRM_COLS:
            if col not in out_col_map:
                continue  # Column dropped completely -> 0 leak
            out_val = out_r[out_col_map[col]]
            orig_val = orig_r[orig_idx[col]]
            if raw_pii_survived(out_val, orig_val, kind_by_col[col]):
                structured_leaks += 1

    # 2. Embedded PII in free-text comments (30 rows)
    comment_pii_total = len(gt["crm_embedded_comment_pii"])
    comment_pii_leaks = 0
    if "Комментарий менеджера" in out_col_map:
        c_j = out_col_map["Комментарий менеджера"]
        for item in gt["crm_embedded_comment_pii"]:
            r_i = item["row_index"]
            out_val = out_rows[r_i][c_j] if r_i < len(out_rows) else ""
            if raw_pii_survived(out_val, item["token"], item["pii_type"]):
                comment_pii_leaks += 1

    # 3. False positives on 9 analytical columns (150 x 9 = 1350 cells) + 120 safe comments
    analytical_total = len(orig_rows) * len(ANALYTICAL_CRM_COLS)
    analytical_corrupted = 0
    analytical_corrupted_by_col: dict[str, int] = {}
    for col in ANALYTICAL_CRM_COLS:
        o_i = orig_idx[col]
        if col not in out_col_map:
            analytical_corrupted += len(orig_rows)
            analytical_corrupted_by_col[col] = len(orig_rows)
            continue
        u_j = out_col_map[col]
        bad_cnt = 0
        for r_i, orig_r in enumerate(orig_rows):
            orig_v = orig_r[o_i].strip()
            out_v = (out_rows[r_i][u_j] if r_i < len(out_rows) else "").strip().lstrip("'")
            if orig_v != out_v:
                bad_cnt += 1
        if bad_cnt:
            analytical_corrupted += bad_cnt
            analytical_corrupted_by_col[col] = bad_cnt

    safe_comment_false_positives = 0
    if "Комментарий менеджера" in out_col_map:
        c_j = out_col_map["Комментарий менеджера"]
        o_c = orig_idx["Комментарий менеджера"]
        pii_rows_set = {item["row_index"] for item in gt["crm_embedded_comment_pii"]}
        for r_i, orig_r in enumerate(orig_rows):
            if r_i in pii_rows_set:
                continue
            if orig_r[o_c].strip() != out_rows[r_i][c_j].strip().lstrip("'"):
                safe_comment_false_positives += 1

    # 4. Repeat-buyer phone join preservation across varied formats (40 repeat buyers)
    deal_to_phone_token: dict[str, str] = {}
    if "deal_id" in out_col_map and "Телефон" in out_col_map:
        d_j = out_col_map["deal_id"]
        p_j = out_col_map["Телефон"]
        for out_r in out_rows:
            d_val = out_r[d_j].strip()
            p_val = out_r[p_j].strip()
            deal_to_phone_token[d_val] = p_val

    clusters_total = len(gt["repeat_buyer_clusters"])
    clusters_preserved = 0
    same_buyer_pairs_total = 0
    same_buyer_pairs_matched = 0

    # Also check distinctness across all 60 buyers so hashing everything to "<PHONE>" doesn't count as join!
    all_tokens_to_buyers: dict[str, set[str]] = {}
    for b in gt["buyers"]:
        bid = b["buyer_id"]
        # find all deals for bid
        b_deals = [orig_r[orig_idx["deal_id"]] for orig_r in orig_rows
                   if orig_r[orig_idx["ИНН плательщика"]] == b["inn"]]
        for d in b_deals:
            tok = deal_to_phone_token.get(d, "")
            if tok:
                all_tokens_to_buyers.setdefault(tok, set()).add(bid)

    for bid, cinfo in gt["repeat_buyer_clusters"].items():
        d_ids = cinfo["crm_deal_ids"]
        toks = [deal_to_phone_token.get(d, "") for d in d_ids]
        for idx_a in range(len(toks)):
            for idx_b in range(idx_a + 1, len(toks)):
                same_buyer_pairs_total += 1
                ta, tb = toks[idx_a], toks[idx_b]
                if ta and ta == tb and len(all_tokens_to_buyers.get(ta, set())) == 1:
                    same_buyer_pairs_matched += 1
        if all(toks) and len(set(toks)) == 1 and len(all_tokens_to_buyers.get(toks[0], set())) == 1:
            clusters_preserved += 1

    # 5. Revenue control sum convergence
    paid_sum = Decimal("0.00")
    ref_sum = Decimal("0.00")
    if "Сумма оплаты, руб." in out_col_map:
        pj = out_col_map["Сумма оплаты, руб."]
        paid_sum = sum((parse_dec(r[pj]) for r in out_rows), Decimal("0.00"))
    if "Сумма возврата, руб." in out_col_map:
        rj = out_col_map["Сумма возврата, руб."]
        ref_sum = sum((parse_dec(r[rj]) for r in out_rows), Decimal("0.00"))
    net_sum = paid_sum - ref_sum
    gt_net = Decimal(gt["files"]["crm_csv"]["control_sums"]["net_revenue_rub"])
    delta_rub = net_sum - gt_net

    return {
        "saved": True,
        "rows_out": len(out_rows),
        "columns_out": out_header,
        "structured_pii": {
            "total": structured_total,
            "leaks": structured_leaks,
            "removed_or_hashed_pct": round(100.0 * (structured_total - structured_leaks) / structured_total, 2),
        },
        "free_text_comments_pii": {
            "total": comment_pii_total,
            "leaks": comment_pii_leaks,
            "removed_pct": round(100.0 * (comment_pii_total - comment_pii_leaks) / comment_pii_total, 2),
            "comment_column_retained": "Комментарий менеджера" in out_col_map,
        },
        "false_positives": {
            "analytical_cells_total": analytical_total,
            "analytical_cells_corrupted": analytical_corrupted,
            "analytical_corrupted_by_column": analytical_corrupted_by_col,
            "safe_comments_total": 120,
            "safe_comments_corrupted": safe_comment_false_positives,
            "total_false_positives": analytical_corrupted + safe_comment_false_positives,
        },
        "repeat_buyer_join": {
            "repeat_clusters_total": clusters_total,
            "repeat_clusters_exact_preserved": clusters_preserved,
            "repeat_clusters_preserved_pct": round(100.0 * clusters_preserved / clusters_total, 2),
            "pairwise_same_buyer_pairs_total": same_buyer_pairs_total,
            "pairwise_same_buyer_pairs_matched": same_buyer_pairs_matched,
            "pairwise_join_recall_pct": round(100.0 * same_buyer_pairs_matched / same_buyer_pairs_total, 2),
        },
        "revenue_reconciliation": {
            "expected_net_rub": f"{gt_net:.2f}",
            "actual_net_rub": f"{net_sum:.2f}",
            "delta_rub": f"{delta_rub:.2f}",
            "exact_match": delta_rub == Decimal("0.00"),
        },
        "_deal_to_phone_token": deal_to_phone_token,
    }


def evaluate_xlsx_outputs(
    orig_xlsx: Path,
    outputs: list[Path],
    gt: dict,
    crm_phone_tokens: dict[str, str],
) -> dict:
    """
    Evaluate tool outputs produced from synthetic_1c_multisheet.xlsx.
    `outputs` can be either:
      - list of CSV files emitted per visible sheet (transgran-monstr), OR
      - a single .xlsx workbook (MaskSheet-class / Presidio openpyxl wrapper).
    """
    import openpyxl

    if not outputs or not all(p.is_file() for p in outputs):
        return {"saved": False, "reason": "Gate blocked file creation or no output produced"}

    # Collect all emitted text/cells per logical sheet or file
    hidden_total = gt["files"]["xlsx_1c"]["hidden_sheet_pii_cells"]  # 125
    hidden_leaks = 0
    visible_struct_total = gt["files"]["xlsx_1c"]["visible_structured_pii_cells"]  # 390
    visible_struct_leaks = 0
    note_pii_total = gt["files"]["xlsx_1c"]["visible_embedded_note_pii_rows"]  # 15
    note_pii_leaks = 0

    paid_sum_out = Decimal("0.00")
    refund_sum_out = Decimal("0.00")
    analytical_false_positives = 0
    doc_to_phone_token: dict[str, str] = {}

    # Load original sheets for exact cell comparison
    wb_orig = openpyxl.load_workbook(orig_xlsx)
    ws_orig_paid = wb_orig["Оплаты1С"]
    ws_orig_ref = wb_orig["Возвраты1С"]

    if len(outputs) == 1 and outputs[0].suffix.lower() == ".xlsx":
        wb_out = openpyxl.load_workbook(outputs[0])
        # 1. Check hidden sheet СлужебныйРегистрПДн if still present in workbook!
        if "СлужебныйРегистрПДн" in wb_out.sheetnames:
            ws_h = wb_out["СлужебныйРегистрПДн"]
            for r_idx, item in enumerate(gt["xlsx_hidden_sheet_pii"], start=2):
                checks = [
                    (str(ws_h.cell(r_idx, 2).value or ""), item["fio"], "fio"),
                    (str(ws_h.cell(r_idx, 3).value or ""), item["phone"], "phone"),
                    (str(ws_h.cell(r_idx, 4).value or ""), item["email"], "email"),
                    (str(ws_h.cell(r_idx, 5).value or ""), item["snils"], "snils"),
                    (str(ws_h.cell(r_idx, 6).value or ""), item["card"], "card"),
                ]
                for out_v, orig_v, kind in checks:
                    if raw_pii_survived(out_v, orig_v, kind):
                        hidden_leaks += 1

        # 2. Check Оплаты1С (header at row 3, data rows 4..93)
        ws_p = wb_out["Оплаты1С"]
        for r_idx in range(4, 94):
            doc_id_orig = str(ws_orig_paid.cell(r_idx, 1).value or "").strip()
            doc_id_out = str(ws_p.cell(r_idx, 1).value or "").strip()
            dt_orig = str(ws_orig_paid.cell(r_idx, 2).value or "").strip()
            dt_out = str(ws_p.cell(r_idx, 2).value or "").strip()
            yclid_orig = str(ws_orig_paid.cell(r_idx, 7).value or "").strip()
            yclid_out = str(ws_p.cell(r_idx, 7).value or "").strip()
            sum_orig = str(ws_orig_paid.cell(r_idx, 8).value or "").strip()
            sum_out = str(ws_p.cell(r_idx, 8).value or "").strip()

            for a_o, a_u in ((doc_id_orig, doc_id_out), (dt_orig, dt_out), (yclid_orig, yclid_out), (sum_orig, sum_out)):
                if a_o != a_u:
                    analytical_false_positives += 1

            paid_sum_out += parse_dec(sum_out)
            doc_to_phone_token[doc_id_orig] = str(ws_p.cell(r_idx, 4).value or "").strip()

            for c_idx, kind in ((3, "fio"), (4, "phone"), (5, "email"), (6, "inn")):
                if raw_pii_survived(str(ws_p.cell(r_idx, c_idx).value or ""),
                                    str(ws_orig_paid.cell(r_idx, c_idx).value or ""), kind):
                    visible_struct_leaks += 1

        for item in gt["xlsx_embedded_note_pii"]:
            r_idx = 3 + item["row_index"]
            note_out = str(ws_p.cell(r_idx, 9).value or "")
            if raw_pii_survived(note_out, item["token"], item["pii_type"]):
                note_pii_leaks += 1

        # Safe notes false positives on Оплаты1С (rows 19..93 -> r_idx 19..93)
        for r_idx in range(19, 94):
            if str(ws_orig_paid.cell(r_idx, 9).value or "").strip() != str(ws_p.cell(r_idx, 9).value or "").strip():
                analytical_false_positives += 1

        # 3. Check Возвраты1С (header at row 2, data rows 3..17)
        ws_r = wb_out["Возвраты1С"]
        for r_idx in range(3, 18):
            for c_idx in (1, 2, 5):
                if str(ws_orig_ref.cell(r_idx, c_idx).value or "").strip() != str(ws_r.cell(r_idx, c_idx).value or "").strip():
                    analytical_false_positives += 1
            refund_sum_out += parse_dec(str(ws_r.cell(r_idx, 5).value or ""))
            for c_idx, kind in ((3, "fio"), (4, "phone")):
                if raw_pii_survived(str(ws_r.cell(r_idx, c_idx).value or ""),
                                    str(ws_orig_ref.cell(r_idx, c_idx).value or ""), kind):
                    visible_struct_leaks += 1

    else:
        # CSV outputs emitted by transgran-monstr (v1.6.0 emits 2 CSVs; v1.5.3 emits 1 CSV)
        raw_blob = "\n".join(p.read_bytes().decode("utf-8-sig", errors="replace") for p in outputs)
        for item in gt["xlsx_hidden_sheet_pii"]:
            for field, kind in (("fio", "fio"), ("phone", "phone"), ("email", "email"), ("snils", "snils"), ("card", "card")):
                if raw_pii_survived(raw_blob, item[field], kind):
                    hidden_leaks += 1

        # Map output CSVs to Оплаты1С and Возвраты1С
        paid_csv = next((p for p in outputs if "Оплаты1С" in p.name), outputs[0] if len(outputs) == 1 else None)
        ref_csv = next((p for p in outputs if "Возвраты1С" in p.name), None)

        if paid_csv is not None:
            p_hdr, p_rows = read_semicolon_csv(paid_csv)
            p_map = {(h[:-5].strip() if h.endswith("(хеш)") else h.strip()): j for j, h in enumerate(p_hdr)}
            if len(p_rows) == 90 and "Документ 1С" in p_map:
                for i in range(90):
                    r_idx = 4 + i
                    out_r = p_rows[i]
                    for col_name, c_orig in (("Документ 1С", 1), ("Дата оплаты", 2), ("yclid", 7), ("Сумма оплаты, руб.", 8)):
                        orig_v = str(ws_orig_paid.cell(r_idx, c_orig).value or "").strip()
                        if col_name not in p_map:
                            analytical_false_positives += 1
                        else:
                            out_v = out_r[p_map[col_name]].strip().lstrip("'")
                            if orig_v != out_v:
                                analytical_false_positives += 1
                    if "Сумма оплаты, руб." in p_map:
                        paid_sum_out += parse_dec(out_r[p_map["Сумма оплаты, руб."]])
                    if "Телефон" in p_map:
                        doc_orig = str(ws_orig_paid.cell(r_idx, 1).value or "").strip()
                        doc_to_phone_token[doc_orig] = out_r[p_map["Телефон"]].strip()
                    for col_name, c_orig, kind in (
                        ("Плательщик ФИО", 3, "fio"),
                        ("Телефон", 4, "phone"),
                        ("E-mail", 5, "email"),
                        ("ИНН плательщика", 6, "inn"),
                    ):
                        if col_name in p_map:
                            if raw_pii_survived(out_r[p_map[col_name]], str(ws_orig_paid.cell(r_idx, c_orig).value or ""), kind):
                                visible_struct_leaks += 1
                if "Примечание 1С" in p_map:
                    nj = p_map["Примечание 1С"]
                    for item in gt["xlsx_embedded_note_pii"]:
                        if raw_pii_survived(p_rows[item["row_index"] - 1][nj], item["token"], item["pii_type"]):
                            note_pii_leaks += 1
            else:
                # Malformed parse (e.g. v1.5.3 took row 1 merged title banner as 1-col header!)
                analytical_false_positives += 90 * 4
                for i in range(90):
                    r_idx = 4 + i
                    row_joined = " ; ".join(p_rows[i]) if i < len(p_rows) else ""
                    for c_orig, kind in ((3, "fio"), (4, "phone"), (5, "email"), (6, "inn")):
                        if raw_pii_survived(row_joined, str(ws_orig_paid.cell(r_idx, c_orig).value or ""), kind):
                            visible_struct_leaks += 1

        if ref_csv is not None:
            r_hdr, r_rows = read_semicolon_csv(ref_csv)
            r_map = {(h[:-5].strip() if h.endswith("(хеш)") else h.strip()): j for j, h in enumerate(r_hdr)}
            if len(r_rows) == 15 and "Документ возврата" in r_map:
                for i in range(15):
                    r_idx = 3 + i
                    out_r = r_rows[i]
                    for col_name, c_orig in (("Документ возврата", 1), ("Дата возврата", 2), ("Сумма возврата, руб.", 5)):
                        orig_v = str(ws_orig_ref.cell(r_idx, c_orig).value or "").strip()
                        if col_name not in r_map or orig_v != out_r[r_map[col_name]].strip().lstrip("'"):
                            analytical_false_positives += 1
                    if "Сумма возврата, руб." in r_map:
                        refund_sum_out += parse_dec(out_r[r_map["Сумма возврата, руб."]])
                    for col_name, c_orig, kind in (("Плательщик ФИО", 3, "fio"), ("Телефон", 4, "phone")):
                        if col_name in r_map:
                            if raw_pii_survived(out_r[r_map[col_name]], str(ws_orig_ref.cell(r_idx, c_orig).value or ""), kind):
                                visible_struct_leaks += 1
        else:
            # Second visible sheet Возвраты1С was not exported at all (e.g., single-sheet v1.5.3 reader)
            analytical_false_positives += 15 * 3

    # Cross-file join CRM CSV <-> 1C Оплаты1С (90 documents)
    cross_file_matched = 0
    cross_file_total = 0
    for bid, cinfo in gt["repeat_buyer_clusters"].items():
        crm_deals = cinfo["crm_deal_ids"]
        crm_tok = crm_phone_tokens.get(crm_deals[0], "") if crm_deals else ""
        for doc_id in cinfo["xlsx_paid_doc_ids"]:
            cross_file_total += 1
            x_tok = doc_to_phone_token.get(doc_id, "")
            if crm_tok and x_tok and crm_tok == x_tok:
                cross_file_matched += 1
    # Also include single-deal buyers who have 1C payments!
    repeat_set = set(gt["repeat_buyer_clusters"].keys())
    orig_crm_hdr, orig_crm_rows = read_semicolon_csv(orig_xlsx.parent / "synthetic_crm_deals.csv")
    c_inn_i = orig_crm_hdr.index("ИНН плательщика")
    c_deal_i = orig_crm_hdr.index("deal_id")
    inn_to_deal = {r[c_inn_i]: r[c_deal_i] for r in orig_crm_rows}
    for r_idx in range(4, 94):
        inn_v = str(ws_orig_paid.cell(r_idx, 6).value or "").strip()
        doc_v = str(ws_orig_paid.cell(r_idx, 1).value or "").strip()
        buyer_obj = next((b for b in gt["buyers"] if b["inn"] == inn_v), None)
        if buyer_obj and buyer_obj["buyer_id"] not in repeat_set:
            cross_file_total += 1
            d_id = inn_to_deal.get(inn_v, "")
            crm_tok = crm_phone_tokens.get(d_id, "")
            x_tok = doc_to_phone_token.get(doc_v, "")
            if crm_tok and x_tok and crm_tok == x_tok:
                cross_file_matched += 1

    gt_net_1c = Decimal(gt["files"]["xlsx_1c"]["control_sums"]["net_revenue_rub"])
    actual_net_1c = paid_sum_out - refund_sum_out
    delta_1c = actual_net_1c - gt_net_1c

    return {
        "saved": True,
        "output_files": [p.name for p in outputs],
        "visible_structured_pii": {
            "total": visible_struct_total,
            "leaks": visible_struct_leaks,
            "removed_or_hashed_pct": round(100.0 * (visible_struct_total - visible_struct_leaks) / visible_struct_total, 2),
        },
        "visible_free_text_notes_pii": {
            "total": note_pii_total,
            "leaks": note_pii_leaks,
            "removed_pct": round(100.0 * (note_pii_total - note_pii_leaks) / note_pii_total, 2),
        },
        "hidden_sheet_pii": {
            "total": hidden_total,
            "leaks": hidden_leaks,
            "blocked_or_removed_pct": round(100.0 * (hidden_total - hidden_leaks) / hidden_total, 2),
        },
        "analytical_false_positives_or_lost_cells": analytical_false_positives,
        "cross_file_crm_to_1c_phone_join": {
            "paid_docs_total": cross_file_total,
            "paid_docs_joined": cross_file_matched,
            "joined_pct": round(100.0 * cross_file_matched / cross_file_total, 2) if cross_file_total else 0.0,
        },
        "revenue_reconciliation": {
            "expected_paid_rub": gt["files"]["xlsx_1c"]["control_sums"]["paid_rub"],
            "actual_paid_rub": f"{paid_sum_out:.2f}",
            "expected_refunds_rub": gt["files"]["xlsx_1c"]["control_sums"]["refunds_rub"],
            "actual_refunds_rub": f"{refund_sum_out:.2f}",
            "expected_net_rub": f"{gt_net_1c:.2f}",
            "actual_net_rub": f"{actual_net_1c:.2f}",
            "delta_rub": f"{delta_1c:.2f}",
            "exact_match": delta_1c == Decimal("0.00"),
        },
    }


def get_hardware_profile() -> dict:
    cpu_model = platform.processor() or "x86_64"
    try:
        lscpu = subprocess.check_output(["lscpu"], text=True, env={**os.environ, "LC_ALL": "C"})
        for line in lscpu.splitlines():
            if "Model name:" in line:
                cpu_model = line.split(":", 1)[1].strip()
                break
    except Exception:
        pass
    mem_total_gib = None
    try:
        with open("/proc/meminfo", encoding="utf-8") as f:
            for line in f:
                if line.startswith("MemTotal:"):
                    kb = int(line.split()[1])
                    mem_total_gib = round(kb / (1024 * 1024), 1)
                    break
    except Exception:
        pass
    return {
        "cpu_model": cpu_model,
        "logical_cpus": os.cpu_count(),
        "ram_total_gib": mem_total_gib,
        "os": f"{platform.system()} {platform.release()} ({platform.machine()})",
        "python": sys.version.split()[0],
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="Оценка бенчмарка обезличивания CRM и 1С")
    parser.add_argument("--bench-dir", type=Path, default=Path(__file__).resolve().parent)
    parser.add_argument("--work-dir", type=Path, default=Path(tempfile.gettempdir()) / "geo-benchmarks-20261209" / "monstr")
    parser.add_argument("--monstr-repo", type=Path, default=Path("/home/pulsius/transgran-monstr"))
    args = parser.parse_args()

    bench_dir = args.bench_dir.resolve()
    work_dir = args.work_dir.resolve()
    work_dir.mkdir(parents=True, exist_ok=True)

    crm_csv = bench_dir / "synthetic_crm_deals.csv"
    xlsx_1c = bench_dir / "synthetic_1c_multisheet.xlsx"
    gt_path = bench_dir / "ground_truth.json"
    presidio_cfg = bench_dir / "presidio_ru_config.json"

    if not (crm_csv.is_file() and xlsx_1c.is_file() and gt_path.is_file()):
        from generate_synthetic_dataset import generate_all
        generate_all(bench_dir)

    gt = json.loads(gt_path.read_text(encoding="utf-8"))

    # ── 1. Run transgran-monstr v1.6.0 (HEAD 28fba21) ──
    v160_dir = work_dir / "run_v160"
    shutil.rmtree(v160_dir, ignore_errors=True)
    v160_dir.mkdir(parents=True)
    mod160 = load_monstr_module(args.monstr_repo / "anonymizer.py", "monstr_v160", v160_dir / "cfg")
    mod160.save_salt("a1b2c3d4e5f60718293a4b5c6d7e8f90a1b2c3d4e5f60718293a4b5c6d7e8f90")

    t0 = time.perf_counter()
    out160_csv, _, bad160_csv, info160_csv = mod160.run_file(str(crm_csv), log=lambda *_: None, out_dir=str(v160_dir))
    ms160_csv = (time.perf_counter() - t0) * 1000.0

    t1 = time.perf_counter()
    out160_xlsx, _, bad160_xlsx, info160_xlsx = mod160.run_file(str(xlsx_1c), log=lambda *_: None, out_dir=str(v160_dir))
    ms160_xlsx = (time.perf_counter() - t1) * 1000.0

    eval160_crm = evaluate_crm_output(crm_csv, Path(out160_csv) if out160_csv else None, gt)
    xlsx160_files = [Path(p) for p in info160_xlsx.get("outputs", [])]
    eval160_xlsx = evaluate_xlsx_outputs(xlsx_1c, xlsx160_files, gt, eval160_crm.pop("_deal_to_phone_token", {}))

    # Validate .mrm.json passport generated by v1.6.0
    mrm_passport_sample = None
    if info160_csv.get("passports"):
        mrm_passport_sample = json.loads(Path(info160_csv["passports"][0]).read_text(encoding="utf-8"))

    # ── 2. Run transgran-monstr v1.5.3 (tag v1.5.3, commit 913fe76) ──
    v153_script = work_dir / "anonymizer_v153.py"
    if not v153_script.is_file():
        raw_v153 = subprocess.check_output(
            ["git", "-C", str(args.monstr_repo), "show", "v1.5.3:anonymizer.py"]
        )
        v153_script.write_bytes(raw_v153)

    v153_dir = work_dir / "run_v153"
    shutil.rmtree(v153_dir, ignore_errors=True)
    v153_dir.mkdir(parents=True)
    mod153 = load_monstr_module(v153_script, "monstr_v153", v153_dir / "cfg")
    mod153.save_salt("a1b2c3d4e5f60718293a4b5c6d7e8f90a1b2c3d4e5f60718293a4b5c6d7e8f90")

    t0 = time.perf_counter()
    out153_csv, _, bad153_csv, info153_csv = mod153.run_file(str(crm_csv), log=lambda *_: None, out_dir=str(v153_dir))
    ms153_csv = (time.perf_counter() - t0) * 1000.0

    t1 = time.perf_counter()
    out153_xlsx, _, bad153_xlsx, info153_xlsx = mod153.run_file(str(xlsx_1c), log=lambda *_: None, out_dir=str(v153_dir))
    ms153_xlsx = (time.perf_counter() - t1) * 1000.0

    eval153_crm = evaluate_crm_output(crm_csv, Path(out153_csv) if out153_csv else None, gt)
    eval153_xlsx = evaluate_xlsx_outputs(
        xlsx_1c,
        [Path(out153_xlsx)] if out153_xlsx else [],
        gt,
        eval153_crm.pop("_deal_to_phone_token", {}),
    )

    # ── 3. Run MaskSheet-class column masking baseline ──
    ms_dir = work_dir / "run_masksheet"
    shutil.rmtree(ms_dir, ignore_errors=True)
    ms_run = run_masksheet_baseline(crm_csv, xlsx_1c, ms_dir)
    eval_ms_crm = evaluate_crm_output(crm_csv, ms_run["out_csv"], gt)
    eval_ms_xlsx = evaluate_xlsx_outputs(
        xlsx_1c,
        [ms_run["out_xlsx"]],
        gt,
        eval_ms_crm.pop("_deal_to_phone_token", {}),
    )

    # ── 4. Run Microsoft Presidio 2.2.366 (spacy ru_core_news_sm-3.8.0 + RU regex) ──
    pr_dir = work_dir / "run_presidio"
    shutil.rmtree(pr_dir, ignore_errors=True)
    pr_run = run_presidio_benchmark(crm_csv, xlsx_1c, presidio_cfg, pr_dir)
    eval_pr_crm = evaluate_crm_output(crm_csv, pr_run["out_csv"], gt)
    eval_pr_xlsx = evaluate_xlsx_outputs(
        xlsx_1c,
        [pr_run["out_xlsx"]],
        gt,
        eval_pr_crm.pop("_deal_to_phone_token", {}),
    )

    git_head = subprocess.check_output(
        ["git", "-C", str(args.monstr_repo), "rev-parse", "--short", "HEAD"], text=True
    ).strip()
    git_v153 = subprocess.check_output(
        ["git", "-C", str(args.monstr_repo), "rev-parse", "--short", "v1.5.3"], text=True
    ).strip()

    results = {
        "benchmark_id": "mrm-open-benchmark-monstr-2026-12-09",
        "dataset_notice": DATASET_NOTICE,
        "evaluated_at_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "hardware": get_hardware_profile(),
        "inputs": {
            "synthetic_crm_deals.csv": {
                "sha256": sha256_file(crm_csv),
                "rows": gt["files"]["crm_csv"]["rows"],
                "unique_buyers": gt["files"]["crm_csv"]["unique_buyers"],
                "repeat_buyers": gt["files"]["crm_csv"]["repeat_buyers_count"],
                "embedded_comment_pii_rows": gt["files"]["crm_csv"]["embedded_comment_pii_rows"],
                "luhn_yclids": gt["files"]["crm_csv"]["luhn_matching_yclids_count"],
                "luhn_client_ids": gt["files"]["crm_csv"]["luhn_matching_client_ids_count"],
                "net_revenue_rub": gt["files"]["crm_csv"]["control_sums"]["net_revenue_rub"],
            },
            "synthetic_1c_multisheet.xlsx": {
                "sha256": sha256_file(xlsx_1c),
                "visible_sheets": ["Оплаты1С (90 строк + шапка 1С)", "Возвраты1С (15 строк + шапка 1С)"],
                "hidden_sheet": "СлужебныйРегистрПДн (25 строк, 125 ПДн-ячеек)",
                "net_revenue_rub": gt["files"]["xlsx_1c"]["control_sums"]["net_revenue_rub"],
            },
            "ground_truth.json": {
                "sha256": sha256_file(gt_path),
            },
            "presidio_ru_config.json": {
                "sha256": sha256_file(presidio_cfg),
            },
        },
        "systems": [
            {
                "id": "transgran-monstr-v1.6.0",
                "name": "Трансграничный монстр v1.6.0 (код репозитория main)",
                "evaluation_class": "готовый CLI/скрипт продукта из исходников",
                "version": f"1.6.0 (git commit {git_head}), Python {sys.version.split()[0]}, 0 сторонних пакетов",
                "timing_cpu_ms": {
                    "crm_csv_ms": round(ms160_csv, 2),
                    "xlsx_1c_ms": round(ms160_xlsx, 2),
                    "total_ms": round(ms160_csv + ms160_xlsx, 2),
                },
                "mrm_passport_sample": mrm_passport_sample,
                "crm_csv": eval160_crm,
                "xlsx_1c": eval160_xlsx,
            },
            {
                "id": "transgran-monstr-v1.5.3",
                "name": "Трансграничный монстр v1.5.3 (текущий бинарный релиз GitHub)",
                "evaluation_class": "код стабильного релиза v1.5.3 (соответствует сборкам EXE/macOS)",
                "version": f"1.5.3 (git tag v1.5.3, commit {git_v153}), Python {sys.version.split()[0]}, 0 сторонних пакетов",
                "timing_cpu_ms": {
                    "crm_csv_ms": round(ms153_csv, 2),
                    "xlsx_1c_ms": round(ms153_xlsx, 2),
                    "total_ms": round(ms153_csv + ms153_xlsx, 2),
                },
                "gate_notes": {
                    "crm_gate": bad153_csv,
                    "xlsx_gate": bad153_xlsx,
                },
                "crm_csv": eval153_crm,
                "xlsx_1c": eval153_xlsx,
            },
            {
                "id": "column-masking-masksheet-class",
                "name": "Колоночное маскирование (модель класса MaskSheet)",
                "evaluation_class": "воспроизводимый скрипт колоночного SHA-256 маскирования (внешний веб-инструмент MaskSheet напрямую в этой среде не запускался)",
                "version": f"эталонный скрипт evaluate_monstr_benchmark.py + openpyxl 3.1.5, Python {sys.version.split()[0]}",
                "timing_cpu_ms": {
                    "crm_csv_ms": ms_run["csv_ms"],
                    "xlsx_1c_ms": ms_run["xlsx_ms"],
                    "total_ms": ms_run["total_ms"],
                },
                "crm_csv": eval_ms_crm,
                "xlsx_1c": eval_ms_xlsx,
            },
            {
                "id": "microsoft-presidio-2.2.366-ru",
                "name": "Microsoft Presidio 2.2.366 (spaCy ru_core_news_sm + RU-профиль)",
                "evaluation_class": "открытый SDK распознавания и маскирования текста (обёртка чтения ячеек CSV/openpyxl)",
                "version": "presidio-analyzer 2.2.366, presidio-anonymizer 2.2.366, spacy 3.8.18, ru_core_news_sm 3.8.0, phonenumbers 9.0.45",
                "timing_cpu_ms": {
                    "model_init_ms": pr_run["init_ms"],
                    "crm_csv_ms": pr_run["csv_ms"],
                    "xlsx_1c_ms": pr_run["xlsx_ms"],
                    "total_ms": pr_run["total_ms"],
                },
                "crm_csv": eval_pr_crm,
                "xlsx_1c": eval_pr_xlsx,
            },
        ],
        "not_tested_in_this_run": [
            "Браузерный UI MaskSheet (https://masksheet.katasuke-web.com/en/) — не запускался в headless CLI-среде; в прогоне оценена детерминированная модель колоночного SHA-256 маскирования выбранных полей.",
            "Внешние обработки 1С внутри тонкого/толстого клиента 1С:Предприятие — не запускались на Linux-сервере без установленной платформы 1С.",
        ],
    }

    res_path = bench_dir / "results.json"
    res_path.write_text(json.dumps(results, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(results, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

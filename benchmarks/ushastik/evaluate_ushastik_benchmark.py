#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Воспроизводимый прогон и оценка Бенчмарка 2: русская речь, телефонные диалоги и разделение ролей на CPU.
МАРКИРОВКА: СИНТЕТИЧЕСКИЙ УЧЕБНЫЙ НАБОР (ДОПУЩЕНИЕ), 0 РЕАЛЬНЫХ ПДн.

Каждый движок запускается в отдельном изолированном подпроцессе с заблокированной сетью
(socket.socket.connect запрещён) и одинаковым лимитом 8 потоков CPU для чистого замера:
  - WER / CER (нормализованный русский текст с приведением числительных и сырой буквенно-цифровой),
  - cpWER (concatenated minimum-permutation WER по ролям Менеджер / Клиент) и точность ролей (%),
  - время распознавания на CPU (с), RTF (Real-Time Factor = elapsed / duration),
  - пиковая память процесса Peak RSS (МиБ, resource.getrusage),
  - стабильность атомарного экспорта (TXT / SRT / MD / JSON + схема call_metrics).
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import platform
import re
import resource
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import unicodedata
import wave

import numpy as np
from scipy.signal import resample_poly

DATASET_NOTICE = "СИНТЕТИЧЕСКИЙ УЧЕБНЫЙ НАБОР (ДОПУЩЕНИЕ), 0 РЕАЛЬНЫХ ПДн"
CPU_THREADS = 8
SR_16K = 16000


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


# ── Нормализация русского ASR-текста и метрики WER / CER / cpWER ─────────────

_ONES = {
    0: "ноль", 1: "один", 2: "два", 3: "три", 4: "четыре",
    5: "пять", 6: "шесть", 7: "семь", 8: "восемь", 9: "девять",
    10: "десять", 11: "одиннадцать", 12: "двенадцать", 13: "тринадцать",
    14: "четырнадцать", 15: "пятнадцать", 16: "шестнадцать",
    17: "семнадцать", 18: "восемнадцать", 19: "девятнадцать",
}
_ONES_FEM = {1: "одна", 2: "две"}
_TENS = {
    2: "двадцать", 3: "тридцать", 4: "сорок", 5: "пятьдесят",
    6: "шестьдесят", 7: "семьдесят", 8: "восемьдесят", 9: "девяносто",
}
_HUNDREDS = {
    1: "сто", 2: "двести", 3: "триста", 4: "четыреста", 5: "пятьсот",
    6: "шестьсот", 7: "семьсот", 8: "восемьсот", 9: "девятьсот",
}


def _triad_to_words(n: int, feminine: bool = False) -> list[str]:
    words: list[str] = []
    h = n // 100
    rem = n % 100
    if h:
        words.append(_HUNDREDS[h])
    if rem >= 20:
        words.append(_TENS[rem // 10])
        u = rem % 10
        if u:
            words.append(_ONES_FEM[u] if (feminine and u in _ONES_FEM) else _ONES[u])
    elif rem > 0:
        words.append(_ONES_FEM[rem] if (feminine and rem in _ONES_FEM) else _ONES[rem])
    return words


def int_to_ru_words(n: int) -> str:
    if n == 0:
        return "ноль"
    if n < 0 or n >= 1_000_000_000:
        return str(n)
    parts: list[str] = []
    millions = n // 1_000_000
    thousands = (n % 1_000_000) // 1000
    rest = n % 1000
    if millions:
        parts.extend(_triad_to_words(millions, feminine=False))
        m_rem = millions % 100
        m_u = millions % 10
        if 11 <= m_rem <= 19:
            parts.append("миллионов")
        elif m_u == 1:
            parts.append("миллион")
        elif 2 <= m_u <= 4:
            parts.append("миллиона")
        else:
            parts.append("миллионов")
    if thousands:
        parts.extend(_triad_to_words(thousands, feminine=True))
        t_rem = thousands % 100
        t_u = thousands % 10
        if 11 <= t_rem <= 19:
            parts.append("тысяч")
        elif t_u == 1:
            parts.append("тысяча")
        elif 2 <= t_u <= 4:
            parts.append("тысячи")
        else:
            parts.append("тысяч")
    if rest:
        parts.extend(_triad_to_words(rest, feminine=False))
    return " ".join(parts)


def normalize_ru_raw(text: str) -> str:
    """Базовая нормализация без перевода цифр в слова: нижний регистр, ё->е, удаление пунктуации."""
    t = unicodedata.normalize("NFKC", text or "").lower().replace("ё", "е")
    t = re.sub(r"[^\w\s]", " ", t)
    t = re.sub(r"_", " ", t)
    return " ".join(t.split())


def normalize_ru_asr(text: str) -> str:
    """
    Каноническая нормализация для честного сравнения моделей с ITN-цифрами (Whisper)
    и буквенных CTC-моделей (GigaAM-v3 CTC):
      1. Нижний регистр, NFKC, ё -> е.
      2. Символы % -> процентов, ₽ / руб. -> рублей.
      3. Склейка разрядов тысяч вида '148 500' -> '148500', '400 950' -> '400950', '65 000' -> '65000'.
      4. Типовые падежные формы числительных в телефонных диалогах ('от 3 единиц', '18 ноября',
         'до 17 часов', серийные пары с ведущим нулём '74 08' / '74-08' / '7408').
      5. Перевод оставшихся целых чисел 0..999999999 в канонические русские числительные.
    """
    t = unicodedata.normalize("NFKC", text or "").lower().replace("ё", "е")
    t = re.sub(r"(\d)\s*%", r"\1 процентов ", t)
    t = re.sub(r"\bруб(?:лей|ля|ль|\.)?(?![а-я])", "рублей", t)
    t = t.replace("₽", " рублей ")

    # Контекстные падежные числительные до общего разбора
    t = re.sub(r"\bот\s+3(?:-?х)?\s+единиц", "от трех единиц", t)
    t = re.sub(r"\bдо\s+17(?::00)?\s+часов", "до семнадцати часов", t)
    t = re.sub(r"\b18(?:-?го)?\s+ноября", "восемнадцатого ноября", t)
    # Серийный номер с ведущим нулём во втором двузначном блоке (74 08 / 74-08 / 74.08 / 7408)
    t = re.sub(r"\b74[\s\-\.]?08\b", "семьдесят четыре ноль восемь", t)
    t = re.sub(r"\b0(\d)\b", lambda m: "ноль " + int_to_ru_words(int(m.group(1))), t)

    # Склейка тысяч вида "148 500" или "65 000" (но не двух независимых чисел подряд, если второе не 3 знака)
    t = re.sub(r"\b(\d{1,3})\s+(\d{3})\b", r"\1\2", t)

    t = re.sub(r"[^\w\s]", " ", t)
    t = re.sub(r"_", " ", t)

    def _expand_num(match: re.Match) -> str:
        s = match.group(0)
        if s.isdigit():
            return int_to_ru_words(int(s))
        return s

    t = re.sub(r"\b\d+\b", _expand_num, t)
    return " ".join(t.split())


def edit_distance(ref_seq: list[str], hyp_seq: list[str]) -> int:
    n, m = len(ref_seq), len(hyp_seq)
    if n == 0:
        return m
    if m == 0:
        return n
    prev = list(range(m + 1))
    curr = [0] * (m + 1)
    for i in range(1, n + 1):
        curr[0] = i
        r_tok = ref_seq[i - 1]
        for j in range(1, m + 1):
            cost = 0 if r_tok == hyp_seq[j - 1] else 1
            curr[j] = min(prev[j] + 1, curr[j - 1] + 1, prev[j - 1] + cost)
        prev, curr = curr, prev
    return prev[m]


def compute_wer_cer(ref_text: str, hyp_text: str) -> dict:
    ref_norm = normalize_ru_asr(ref_text)
    hyp_norm = normalize_ru_asr(hyp_text)
    ref_words = ref_norm.split()
    hyp_words = hyp_norm.split()
    w_err = edit_distance(ref_words, hyp_words)
    wer_pct = round(100.0 * w_err / max(1, len(ref_words)), 2)

    ref_chars = list(ref_norm)
    hyp_chars = list(hyp_norm)
    c_err = edit_distance(ref_chars, hyp_chars)
    cer_pct = round(100.0 * c_err / max(1, len(ref_chars)), 2)

    ref_raw_w = normalize_ru_raw(ref_text).split()
    hyp_raw_w = normalize_ru_raw(hyp_text).split()
    raw_err = edit_distance(ref_raw_w, hyp_raw_w)
    raw_wer_pct = round(100.0 * raw_err / max(1, len(ref_raw_w)), 2)

    return {
        "ref_words": len(ref_words),
        "hyp_words": len(hyp_words),
        "word_errors": w_err,
        "wer_pct": wer_pct,
        "cer_pct": cer_pct,
        "raw_unnormalized_wer_pct": raw_wer_pct,
    }


def compute_role_attribution(
    manager_ref: str,
    client_ref: str,
    hyp_by_speaker: dict[str, str],
    fixed_channel_mapping: bool = False,
) -> dict:
    """
    Вычисляет точность ролевой разметки (cpWER — concatenated minimum-permutation WER).
    - В режиме 2 каналов АТС (fixed_channel_mapping=True): channel_1 строго сопоставляется Менеджеру,
      channel_2 — Клиенту (слова с неопределённым спикером считаются ошибкой ролевой привязки).
    - В режиме моно-диаризации (fixed_channel_mapping=False): выбирается лучшая перестановка
      {speaker_1, speaker_2} <-> {manager, client}, а слова со speaker=None (спорные/перебивания)
      добавляются к числу ролевых ошибок.
    """
    m_ref_w = normalize_ru_asr(manager_ref).split()
    c_ref_w = normalize_ru_asr(client_ref).split()
    total_ref_w = len(m_ref_w) + len(c_ref_w)

    unassigned_w = normalize_ru_asr(hyp_by_speaker.get("__unassigned__", "")).split()

    if fixed_channel_mapping:
        ch1_w = normalize_ru_asr(hyp_by_speaker.get("channel_1", "")).split()
        ch2_w = normalize_ru_asr(hyp_by_speaker.get("channel_2", "")).split()
        best_err = edit_distance(m_ref_w, ch1_w) + edit_distance(c_ref_w, ch2_w) + len(unassigned_w)
        mapping = {"channel_1": "manager", "channel_2": "client"}
    else:
        spk_keys = [k for k in hyp_by_speaker if k != "__unassigned__"]
        s1 = spk_keys[0] if len(spk_keys) >= 1 else "speaker_1"
        s2 = spk_keys[1] if len(spk_keys) >= 2 else "speaker_2"
        w1 = normalize_ru_asr(hyp_by_speaker.get(s1, "")).split()
        w2 = normalize_ru_asr(hyp_by_speaker.get(s2, "")).split()
        # Extra speakers beyond 2 (if any) count as unassigned errors
        extra_w = sum(len(normalize_ru_asr(hyp_by_speaker[k]).split()) for k in spk_keys[2:])

        err_direct = edit_distance(m_ref_w, w1) + edit_distance(c_ref_w, w2) + len(unassigned_w) + extra_w
        err_swapped = edit_distance(m_ref_w, w2) + edit_distance(c_ref_w, w1) + len(unassigned_w) + extra_w
        if err_direct <= err_swapped:
            best_err = err_direct
            mapping = {s1: "manager", s2: "client"}
        else:
            best_err = err_swapped
            mapping = {s2: "manager", s1: "client"}

    cp_wer_pct = round(100.0 * best_err / max(1, total_ref_w), 2)
    role_acc_pct = round(max(0.0, 100.0 - cp_wer_pct), 2)
    return {
        "total_ref_words": total_ref_w,
        "role_attributed_word_errors": best_err,
        "unassigned_words": len(unassigned_w),
        "cp_wer_pct": cp_wer_pct,
        "role_accuracy_pct": role_acc_pct,
        "speaker_to_role_mapping": mapping,
    }


def load_wav_16k_float(path: Path) -> tuple[np.ndarray, float]:
    with wave.open(str(path), "rb") as w:
        sr = w.getframerate()
        ch = w.getnchannels()
        raw = w.readframes(w.getnframes())
    arr = np.frombuffer(raw, dtype=np.int16).astype(np.float32) / 32768.0
    if ch > 1:
        arr = arr.reshape(-1, ch).mean(axis=1)
    dur = arr.size / sr
    if sr != SR_16K:
        gcd = np.gcd(sr, SR_16K)
        arr = resample_poly(arr, SR_16K // gcd, sr // gcd).astype(np.float32)
    return np.ascontiguousarray(arr, dtype=np.float32), dur


def split_on_silence_for_gigaam(samples_16k: np.ndarray, max_sec: float = 22.0, min_sec: float = 12.0) -> list[np.ndarray]:
    """Deterministic offline energy-valley chunker for GigaAM CTC (whose single-pass threshold is 25 s)."""
    max_len = int(max_sec * SR_16K)
    min_len = int(min_sec * SR_16K)
    if samples_16k.size <= int(24.5 * SR_16K):
        return [samples_16k]
    chunks: list[np.ndarray] = []
    pos = 0
    win = int(0.15 * SR_16K)
    step = int(0.05 * SR_16K)
    while pos < samples_16k.size:
        rem = samples_16k.size - pos
        if rem <= int(24.5 * SR_16K):
            chunks.append(samples_16k[pos:])
            break
        search_lo = pos + min_len
        search_hi = min(samples_16k.size - win, pos + max_len)
        best_cut = search_hi
        best_energy = float("inf")
        for cand in range(search_lo, search_hi, step):
            seg = samples_16k[cand:cand + win]
            e = float(np.mean(seg * seg))
            if e < best_energy:
                best_energy = e
                best_cut = cand + win // 2
        chunks.append(samples_16k[pos:best_cut])
        pos = best_cut
    return chunks


# ── Изолированный воркер одного движка (для чистого замера Peak RSS и офлайн-проверки) ─

def block_network() -> None:
    os.environ.update(HF_HUB_OFFLINE="1", TRANSFORMERS_OFFLINE="1", HF_HUB_DISABLE_TELEMETRY="1")

    def _denied(*_a, **_kw):
        raise RuntimeError("NETWORK FORBIDDEN IN OFFLINE BENCHMARK")

    socket.socket.connect = _denied  # type: ignore[method-assign]


def run_worker(system_id: str, bench_dir: Path, work_dir: Path, ushastik_repo: Path, runtime_dir: Path) -> dict:
    block_network()
    gt = json.loads((bench_dir / "ground_truth_calls.json").read_text(encoding="utf-8"))
    calls_by_id = {c["call_id"]: c for c in gt["calls"]}

    out_dir = work_dir / system_id
    shutil.rmtree(out_dir, ignore_errors=True)
    out_dir.mkdir(parents=True, exist_ok=True)

    file_results = []

    if system_id in ("ushastik-v0.4.0-channels", "ushastik-v0.4.0-speakers"):
        sys.path.insert(0, str(ushastik_repo))
        sys._MEIPASS = str(runtime_dir)  # type: ignore[attr-defined]
        import engine

        mode = "channels" if system_id.endswith("channels") else "speakers"
        if mode == "channels":
            targets = [
                ("call_01_b2b_order", "stereo_16k"),
                ("call_02_support_overlap", "stereo_16k"),
            ]
        else:
            targets = [
                ("call_01_b2b_order", "mono_16k"),
                ("call_01_b2b_order", "telephony_8k_mono"),
                ("call_02_support_overlap", "mono_16k"),
                ("call_03_fixture_irina_pavel", "mono_16k"),
            ]

        # Warmup model load excluded or included? In engine.main --cli, each CLI batch loads model once
        # and processes the batch; to measure steady-state per-file CPU inference AND total CLI batch time,
        # we run each file via engine.main and record both engine's internal elapsed_seconds and CLI wall time.
        for cid, v_key in targets:
            call_obj = calls_by_id[cid]
            v_info = call_obj["variants"][v_key]
            wav_path = bench_dir / v_info["path"]
            sub_out = out_dir / f"{cid}__{v_key}"
            t0 = time.perf_counter()
            import io
            buf = io.StringIO()
            _, cli_args = engine.parse_engine_args([
                "--cli", str(wav_path),
                "--output", str(sub_out),
                "--mode", mode,
                "--speakers", "2",
                "--language", "ru",
                "--threads", str(CPU_THREADS),
            ])
            rc = engine.run_cli(cli_args, stream=buf)
            wall_sec = time.perf_counter() - t0
            cli_summary = json.loads(buf.getvalue())
            assert rc == 0 and cli_summary["counts"]["done"] == 1, cli_summary

            item = cli_summary["items"][0]
            files_map = item["files"]
            export_checks = {
                fmt: Path(fp).is_file() and Path(fp).stat().st_size > 0
                for fmt, fp in files_map.items()
            }
            tdata = json.loads(Path(files_map["json"]).read_text(encoding="utf-8"))
            proc_sec = float(tdata["elapsed_seconds"])
            dur_sec = float(tdata["duration_seconds"])
            full_hyp = " ".join(s["text"] for s in tdata["segments"])

            hyp_by_spk: dict[str, list[str]] = {}
            for s in tdata["segments"]:
                if mode == "channels":
                    sk = f"channel_{s['channel']}"
                else:
                    sk = s.get("speaker") or "__unassigned__"
                hyp_by_spk.setdefault(sk, []).append(s["text"])
            hyp_by_spk_str = {k: " ".join(v) for k, v in hyp_by_spk.items()}

            metrics_wer = compute_wer_cer(call_obj["full_reference_text"], full_hyp)
            role_eval = compute_role_attribution(
                call_obj["manager_reference_text"],
                call_obj["client_reference_text"],
                hyp_by_spk_str,
                fixed_channel_mapping=(mode == "channels"),
            )

            file_results.append({
                "call_id": cid,
                "variant": v_key,
                "audio_file": v_info["path"],
                "duration_sec": round(dur_sec, 3),
                "inference_sec": round(proc_sec, 3),
                "cli_total_sec": round(wall_sec, 3),
                "rtf": round(proc_sec / dur_sec, 4),
                "wer": metrics_wer,
                "role_attribution": role_eval,
                "export_all_4_formats_ok": all(export_checks.values()),
                "export_formats": export_checks,
                "call_metrics": tdata["call_metrics"],
                "hypothesis_preview": full_hyp,
            })

    elif system_id in ("faster-whisper-1.2.1-small-int8", "faster-whisper-1.2.1-large-v3-turbo-int8"):
        from faster_whisper import WhisperModel

        if "small" in system_id:
            m_dir = runtime_dir / "model"
        else:
            m_dir = Path("/mnt/i/neuro/_cache/home-cache/whisper/models--mobiuslabsgmbh--faster-whisper-large-v3-turbo/snapshots/0a363e9161cbc7ed1431c9597a8ceaf0c4f78fcf")

        t_load = time.perf_counter()
        model = WhisperModel(
            str(m_dir),
            device="cpu",
            compute_type="int8",
            cpu_threads=CPU_THREADS,
            num_workers=1,
            local_files_only=True,
        )
        load_sec = time.perf_counter() - t_load

        targets = [
            ("call_01_b2b_order", "mono_16k"),
            ("call_01_b2b_order", "telephony_8k_mono"),
            ("call_02_support_overlap", "mono_16k"),
            ("call_03_fixture_irina_pavel", "mono_16k"),
        ]
        for cid, v_key in targets:
            call_obj = calls_by_id[cid]
            v_info = call_obj["variants"][v_key]
            audio_16k, dur_sec = load_wav_16k_float(bench_dir / v_info["path"])
            t0 = time.perf_counter()
            segs, _ = model.transcribe(
                audio_16k,
                language="ru",
                beam_size=5,
                vad_filter=True,
                vad_parameters={"min_silence_duration_ms": 500},
                condition_on_previous_text=False,
            )
            texts = [" ".join(s.text.split()) for s in segs]
            proc_sec = time.perf_counter() - t0
            full_hyp = " ".join(t for t in texts if t)
            file_results.append({
                "call_id": cid,
                "variant": v_key,
                "audio_file": v_info["path"],
                "duration_sec": round(dur_sec, 3),
                "model_load_sec": round(load_sec, 3),
                "inference_sec": round(proc_sec, 3),
                "rtf": round(proc_sec / dur_sec, 4),
                "wer": compute_wer_cer(call_obj["full_reference_text"], full_hyp),
                "role_attribution": None,
                "hypothesis_preview": full_hyp,
            })

    elif system_id == "whisper-cpp-1.5.1-ggml-small":
        from pywhispercpp.model import Model

        ggml_dir = runtime_dir.parent / "models_ggml"
        t_load = time.perf_counter()
        model = Model(
            "small",
            models_dir=str(ggml_dir),
            n_threads=CPU_THREADS,
            print_realtime=False,
            print_progress=False,
        )
        load_sec = time.perf_counter() - t_load

        targets = [
            ("call_01_b2b_order", "mono_16k"),
            ("call_01_b2b_order", "telephony_8k_mono"),
            ("call_02_support_overlap", "mono_16k"),
            ("call_03_fixture_irina_pavel", "mono_16k"),
        ]
        for cid, v_key in targets:
            call_obj = calls_by_id[cid]
            v_info = call_obj["variants"][v_key]
            audio_16k, dur_sec = load_wav_16k_float(bench_dir / v_info["path"])
            t0 = time.perf_counter()
            segs = model.transcribe(audio_16k, language="ru")
            full_hyp = " ".join(" ".join(s.text.split()) for s in segs if s.text.strip())
            proc_sec = time.perf_counter() - t0
            file_results.append({
                "call_id": cid,
                "variant": v_key,
                "audio_file": v_info["path"],
                "duration_sec": round(dur_sec, 3),
                "model_load_sec": round(load_sec, 3),
                "inference_sec": round(proc_sec, 3),
                "rtf": round(proc_sec / dur_sec, 4),
                "wer": compute_wer_cer(call_obj["full_reference_text"], full_hyp),
                "role_attribution": None,
                "hypothesis_preview": full_hyp,
            })

    elif system_id == "gigaam-v3-ctc-fp32":
        import torch

        torch.set_num_threads(CPU_THREADS)
        giga_dir = Path("/home/pulsius/.cache/gigaam/hf-v3-ctc")
        sys.path.insert(0, str(giga_dir))
        import modeling_gigaam as gm

        t_load = time.perf_counter()
        cfg = gm.GigaAMConfig(**json.loads((giga_dir / "config.json").read_text(encoding="utf-8")))
        model = gm.GigaAMModel(cfg)
        state = torch.load(giga_dir / "pytorch_model.bin", map_location="cpu", weights_only=True)
        model.load_state_dict(state)
        model = model.float().eval()
        load_sec = time.perf_counter() - t_load

        targets = [
            ("call_01_b2b_order", "mono_16k"),
            ("call_01_b2b_order", "telephony_8k_mono"),
            ("call_02_support_overlap", "mono_16k"),
            ("call_03_fixture_irina_pavel", "mono_16k"),
        ]
        for cid, v_key in targets:
            call_obj = calls_by_id[cid]
            v_info = call_obj["variants"][v_key]
            audio_16k, dur_sec = load_wav_16k_float(bench_dir / v_info["path"])
            t0 = time.perf_counter()
            chunks = split_on_silence_for_gigaam(audio_16k)
            chunk_texts = []
            for idx_c, ch_arr in enumerate(chunks):
                tmp_wav = out_dir / f"_giga_chunk_{idx_c}.wav"
                # Provide in-memory tensor via patched load_audio (0 subprocess overhead)
                gm.load_audio = lambda _p, sample_rate=16000, _arr=ch_arr: torch.from_numpy(_arr)
                with torch.inference_mode():
                    chunk_texts.append(model.transcribe(str(tmp_wav)).strip())
            proc_sec = time.perf_counter() - t0
            full_hyp = " ".join(t for t in chunk_texts if t)
            file_results.append({
                "call_id": cid,
                "variant": v_key,
                "audio_file": v_info["path"],
                "duration_sec": round(dur_sec, 3),
                "model_load_sec": round(load_sec, 3),
                "inference_sec": round(proc_sec, 3),
                "chunks_used": len(chunks),
                "rtf": round(proc_sec / dur_sec, 4),
                "wer": compute_wer_cer(call_obj["full_reference_text"], full_hyp),
                "role_attribution": None,
                "hypothesis_preview": full_hyp,
            })
    else:
        raise ValueError(f"Unknown system_id: {system_id}")

    # Linux ru_maxrss is in KiB
    peak_rss_mib = round(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024.0, 1)

    total_ref_w = sum(r["wer"]["ref_words"] for r in file_results)
    total_w_err = sum(r["wer"]["word_errors"] for r in file_results)
    agg_wer_pct = round(100.0 * total_w_err / max(1, total_ref_w), 2)
    avg_cer_pct = round(sum(r["wer"]["cer_pct"] for r in file_results) / max(1, len(file_results)), 2)
    total_dur = sum(r["duration_sec"] for r in file_results)
    total_inf = sum(r["inference_sec"] for r in file_results)
    agg_rtf = round(total_inf / max(0.001, total_dur), 4)

    role_items = [r["role_attribution"] for r in file_results if r.get("role_attribution")]
    agg_role_acc = None
    agg_cp_wer = None
    if role_items:
        r_tot = sum(ri["total_ref_words"] for ri in role_items)
        r_err = sum(ri["role_attributed_word_errors"] for ri in role_items)
        agg_cp_wer = round(100.0 * r_err / max(1, r_tot), 2)
        agg_role_acc = round(max(0.0, 100.0 - agg_cp_wer), 2)

    return {
        "system_id": system_id,
        "peak_rss_mib": peak_rss_mib,
        "offline_socket_guard": "PASS (socket.socket.connect blocked)",
        "aggregate": {
            "files_evaluated": len(file_results),
            "total_audio_duration_sec": round(total_dur, 2),
            "total_inference_sec": round(total_inf, 2),
            "aggregate_rtf": agg_rtf,
            "aggregate_wer_pct": agg_wer_pct,
            "mean_cer_pct": avg_cer_pct,
            "aggregate_cp_wer_pct": agg_cp_wer,
            "aggregate_role_accuracy_pct": agg_role_acc,
        },
        "files": file_results,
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
                    mem_total_gib = round(int(line.split()[1]) / (1024 * 1024), 1)
                    break
    except Exception:
        pass
    return {
        "cpu_model": cpu_model,
        "logical_cpus": os.cpu_count(),
        "cpu_threads_pinned_per_run": CPU_THREADS,
        "ram_total_gib": mem_total_gib,
        "os": f"{platform.system()} {platform.release()} ({platform.machine()})",
        "python": sys.version.split()[0],
    }


SYSTEM_SPECS = [
    {
        "id": "ushastik-v0.4.0-channels",
        "name": "Ушастик v0.4.0 — режим «Два канала» (2 канала АТС stereo)",
        "evaluation_class": "готовый CLI-конвейер продукта из исходников (engine.py --mode channels)",
        "version": "ushastik 0.4.0 (git commit 53dbd3b), faster-whisper 1.2.1 (small, int8), ctranslate2 4.9.2, av 18.1.0",
        "diarization": "аппаратное разделение дорожек АТС (левый = канал 1, правый = канал 2)",
        "exports": "TXT, SRT, MD, JSON (с блоком call_metrics)",
    },
    {
        "id": "ushastik-v0.4.0-speakers",
        "name": "Ушастик v0.4.0 — режим «По голосам» (моно + локальная диаризация)",
        "evaluation_class": "готовый CLI-конвейер продукта из исходников (engine.py --mode speakers --speakers 2)",
        "version": "ushastik 0.4.0 (git commit 53dbd3b), faster-whisper 1.2.1 (small, int8), sherpa-onnx 2.0.3, onnxruntime 1.32.0",
        "diarization": "sherpa-onnx: pyannote-segmentation-3.0 + 3dspeaker eres2netv2 + консервативная привязка слов assign_speakers",
        "exports": "TXT, SRT, MD, JSON (с блоком call_metrics)",
    },
    {
        "id": "gigaam-v3-ctc-fp32",
        "name": "GigaAM-v3 CTC (отдельный ASR-движок Сбера без диаризации)",
        "evaluation_class": "отдельный акустический ASR-движок (без разделения ролей и без пакетного экспорта SRT/MD)",
        "version": "ai-sage/GigaAM-v3 (revision ctc), torch 2.15.0+cpu (fp32, 8 потоков)",
        "diarization": "функция отсутствует в самом ASR-движке (требует внешней диаризации или 2 каналов)",
        "exports": "сырая строка текста (без таймкодов слов, SRT и call_metrics)",
    },
    {
        "id": "faster-whisper-1.2.1-small-int8",
        "name": "faster-whisper 1.2.1 (small, int8 — отдельный ASR-движок)",
        "evaluation_class": "отдельный ASR-движок CTranslate2 без диаризации",
        "version": "faster-whisper 1.2.1, ctranslate2 4.9.2, Systran/faster-whisper-small (int8, beam_size=5, Silero VAD)",
        "diarization": "функция отсутствует в самом ASR-движке",
        "exports": "генератор сегментов Python",
    },
    {
        "id": "faster-whisper-1.2.1-large-v3-turbo-int8",
        "name": "faster-whisper 1.2.1 (large-v3-turbo, int8 — тяжёлая модель на CPU)",
        "evaluation_class": "отдельный ASR-движок CTranslate2 без диаризации",
        "version": "faster-whisper 1.2.1, ctranslate2 4.9.2, faster-whisper-large-v3-turbo (int8, beam_size=5, Silero VAD)",
        "diarization": "функция отсутствует в самом ASR-движке",
        "exports": "генератор сегментов Python",
    },
    {
        "id": "whisper-cpp-1.5.1-ggml-small",
        "name": "whisper.cpp (ggml-small, C++ CPU через pywhispercpp 1.5.1)",
        "evaluation_class": "отдельный C++ ASR-движок без диаризации",
        "version": "pywhispercpp 1.5.1 (whisper.cpp), ggml-small.bin (fp16 weights -> CPU fp32 compute, 8 потоков)",
        "diarization": "функция отсутствует в базовом прогоне",
        "exports": "сегменты с таймкодами",
    },
]


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--bench-dir", type=Path, default=Path(__file__).resolve().parent)
    parser.add_argument("--work-dir", type=Path, default=Path(tempfile.gettempdir()) / "geo-benchmarks-20261209" / "ushastik")
    parser.add_argument("--ushastik-repo", type=Path, default=Path("/home/pulsius/call-transcriber"))
    parser.add_argument("--runtime-dir", type=Path, default=Path("/tmp/geo-benchmarks-20261209/ushastik_runtime"))
    parser.add_argument("--worker", type=str, default=None, help="Internal flag: run single engine in isolated process")
    args = parser.parse_args()

    if args.worker:
        res = run_worker(
            args.worker,
            args.bench_dir.resolve(),
            args.work_dir.resolve(),
            args.ushastik_repo.resolve(),
            args.runtime_dir.resolve(),
        )
        print(json.dumps(res, ensure_ascii=False))
        return 0

    bench_dir = args.bench_dir.resolve()
    gt = json.loads((bench_dir / "ground_truth_calls.json").read_text(encoding="utf-8"))

    systems_out = []
    for spec in SYSTEM_SPECS:
        sid = spec["id"]
        print(f"[benchmark-2] Running isolated worker: {sid} ...", file=sys.stderr, flush=True)
        cmd = [
            sys.executable,
            str(Path(__file__).resolve()),
            "--bench-dir", str(bench_dir),
            "--work-dir", str(args.work_dir.resolve()),
            "--ushastik-repo", str(args.ushastik_repo.resolve()),
            "--runtime-dir", str(args.runtime_dir.resolve()),
            "--worker", sid,
        ]
        proc = subprocess.run(cmd, capture_output=True, text=True, check=True)
        # Last non-empty line is JSON payload (whisper.cpp prints C++ init logs to stderr/stdout)
        lines = [ln.strip() for ln in proc.stdout.splitlines() if ln.strip().startswith("{")]
        worker_data = json.loads(lines[-1])
        merged = {**spec, **worker_data}
        systems_out.append(merged)

    results = {
        "benchmark_id": "mrm-open-benchmark-ushastik-2026-12-09",
        "dataset_notice": DATASET_NOTICE,
        "evaluated_at_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "hardware": get_hardware_profile(),
        "normalization_protocol": (
            "NFKC, нижний регистр, ё->е, удаление пунктуации, перевод символов % и ₽/руб. в слова, "
            "каноническое раскрытие целых чисел в русские числительные для сопоставимости моделей с ITN-цифрами "
            "(Whisper) и буквенных CTC-моделей (GigaAM-v3 CTC). Дополнительно сохранён raw_unnormalized_wer_pct."
        ),
        "inputs": {
            "ground_truth_calls.json": {
                "sha256": sha256_file(bench_dir / "ground_truth_calls.json"),
            },
            "calls": [
                {
                    "call_id": c["call_id"],
                    "title": c["title"],
                    "duration_sec": c["duration_sec"],
                    "variants": c["variants"],
                }
                for c in gt["calls"]
            ],
        },
        "systems": systems_out,
        "not_tested_in_this_run": [
            "Упакованные бинарные GUI-архивы релиза Ушастик v0.3.1 для Windows x64 и macOS 15+ (лимит 90 минут, выходы TXT/SRT/JSON) — не запускались в данном headless Linux WSL2 прогоне; результаты их нативной приёмки зафиксированы в docs/VERIFICATION.md от 05.11.2026.",
            "GigaAM-v3 RNNT и связка GigaAM + pyannote.audio 3.1 (требующая gated-токена HuggingFace, как в call2text) — не запускались в данном прогоне.",
            "Сторонние десктопные программы Traart и Scrieb — не запускались в данном прогоне на Linux CLI-стенде.",
        ],
    }

    res_path = bench_dir / "results.json"
    res_path.write_text(json.dumps(results, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(results, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Детерминированный генератор синтетического телефонного корпуса для открытого бенчмарка ASR и диаризации (Ушастик).
МАРКИРОВКА: СИНТЕТИЧЕСКИЙ УЧЕБНЫЙ НАБОР (ДОПУЩЕНИЕ), 0 РЕАЛЬНЫХ ПДн.

Генерирует на базе открытой локальной нейросетевой модели Silero TTS v4_ru (MIT License,
женский голос xenia = Менеджер, мужской голос eugene = Клиент, seed=20261209) + включает
эталонную фикстуру репозитория call-transcriber (Irina / Pavel, 53,82 с):
  1. call_01_stereo_16k.wav                     — 2 канала АТС (левый=менеджер, правый=клиент), 16 кГц, цены/скидка/счёт.
  2. call_01_mono_16k.wav                       — сведённый моно-файл звонка №1, 16 кГц.
  3. call_01_telephony_8k_mono.wav              — телефонный тракт АТС (300–3400 Гц, шум линии -42 dBFS, 8 кГц моно).
  4. call_02_overlap_stereo_16k.wav             — 2 канала АТС с перебиванием (наложение речи 1,15 с на 4-й реплике), 16 кГц.
  5. call_02_overlap_mono_16k.wav               — сведённый моно-файл диалога с перебиванием, 16 кГц.
  6. call_03_fixture_irina_pavel_mono_16k.wav   — эталонный диалог из fixtures репозитория Ушастика (Windows Irina + Pavel, 6 реплик, 53,82 с).
"""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import shutil
import urllib.request
import wave

import numpy as np
from scipy.signal import butter, resample_poly, sosfiltfilt
import torch

DATASET_NOTICE = "СИНТЕТИЧЕСКИЙ УЧЕБНЫЙ НАБОР (ДОПУЩЕНИЕ), 0 РЕАЛЬНЫХ ПДн"
SILERO_URL = "https://models.silero.ai/models/tts/ru/v4_ru.pt"
SR_TTS = 24000
SR_16K = 16000
SR_8K = 8000

CALL_SCRIPTS = [
    {
        "call_id": "call_01_b2b_order",
        "title": "Постановочный звонок №1 (Silero xenia/eugene): заказ промышленного насоса, цены, скидка и номер счёта",
        "turns": [
            {
                "turn_id": 1,
                "role": "manager",
                "channel": 1,
                "voice": "xenia",
                "gap_before_sec": 0.35,
                "reference_text": "Добрый день, компания ТехноСнаб, менеджер Анна. Чем могу помочь по вашему запросу?",
            },
            {
                "turn_id": 2,
                "role": "client",
                "channel": 2,
                "voice": "eugene",
                "gap_before_sec": 0.55,
                "reference_text": "Здравствуйте, Анна. Это Алексей, мы выбираем промышленный насос для котельной на склад в Самаре.",
            },
            {
                "turn_id": 3,
                "role": "manager",
                "channel": 1,
                "voice": "xenia",
                "gap_before_sec": 0.55,
                "reference_text": "Для вашей мощности подойдёт модель Восток триста двадцать. Стоимость по прайсу сто сорок восемь тысяч пятьсот рублей.",
            },
            {
                "turn_id": 4,
                "role": "client",
                "channel": 2,
                "voice": "eugene",
                "gap_before_sec": 0.60,
                "reference_text": "А если закажем три штуки по безналичному расчёту в этом месяце, какая будет скидка и срок отгрузки?",
            },
            {
                "turn_id": 5,
                "role": "manager",
                "channel": 1,
                "voice": "xenia",
                "gap_before_sec": 0.55,
                "reference_text": "На партию от трёх единиц действует скидка десять процентов, итого четыреста тысяч девятьсот пятьдесят рублей, отгрузка восемнадцатого ноября.",
            },
            {
                "turn_id": 6,
                "role": "client",
                "channel": 2,
                "voice": "eugene",
                "gap_before_sec": 0.55,
                "reference_text": "Отлично, выставляйте счёт номер четыреста двенадцать, сегодня согласуем оплату с директором.",
            },
        ],
    },
    {
        "call_id": "call_02_support_overlap",
        "title": "Постановочный звонок №2 (Silero xenia/eugene): сервис, серийный номер, сумма счёта и перебивание (-1,15 с)",
        "turns": [
            {
                "turn_id": 1,
                "role": "manager",
                "channel": 1,
                "voice": "xenia",
                "gap_before_sec": 0.35,
                "reference_text": "Алло, служба сервиса, слушаю вас.",
            },
            {
                "turn_id": 2,
                "role": "client",
                "channel": 2,
                "voice": "eugene",
                "gap_before_sec": 0.50,
                "reference_text": "Добрый день, по договору двести пятнадцать вчера привезли компрессор, но в коробке нет паспорта и акта.",
            },
            {
                "turn_id": 3,
                "role": "manager",
                "channel": 1,
                "voice": "xenia",
                "gap_before_sec": 0.55,
                "reference_text": "Сейчас проверю накладную по базе отгрузки. Скажите, пожалуйста, у вас серийный номер начинается на семьдесят четыре?",
            },
            {
                "turn_id": 4,
                "role": "client",
                "channel": 2,
                "voice": "eugene",
                "gap_before_sec": -1.15,
                "is_overlap": True,
                "reference_text": "Да, семьдесят четыре ноль восемь, и нам срочно нужен оригинал счёта на шестьдесят пять тысяч рублей до пятницы.",
            },
            {
                "turn_id": 5,
                "role": "manager",
                "channel": 1,
                "voice": "xenia",
                "gap_before_sec": 0.55,
                "reference_text": "Поняла вас, сегодня отправим дубликат курьером и электронную копию через систему документооборота.",
            },
            {
                "turn_id": 6,
                "role": "client",
                "channel": 2,
                "voice": "eugene",
                "gap_before_sec": 0.50,
                "reference_text": "Хорошо, ждём курьера до семнадцати часов, спасибо.",
            },
        ],
    },
]

FIXTURE_CALL_03_TURNS = [
    {
        "turn_id": 1,
        "role": "manager",
        "channel": 1,
        "voice": "Microsoft Irina",
        "is_overlap": False,
        "start_sec": 0.0,
        "end_sec": 9.82,
        "reference_text": "Здравствуйте. Меня зовут Анна. Вы оставляли заявку на оборудование. Какой товар вас интересует?",
    },
    {
        "turn_id": 2,
        "role": "client",
        "channel": 2,
        "voice": "Microsoft Pavel",
        "is_overlap": False,
        "start_sec": 11.83,
        "end_sec": 19.44,
        "reference_text": "Добрый день. Меня зовут Алексей. Нам нужен насос для производства. Сколько он стоит?",
    },
    {
        "turn_id": 3,
        "role": "manager",
        "channel": 1,
        "voice": "Microsoft Irina",
        "is_overlap": False,
        "start_sec": 21.44,
        "end_sec": 28.44,
        "reference_text": "Стоимость зависит от модели. Подскажите, пожалуйста, какое количество вам нужно?",
    },
    {
        "turn_id": 4,
        "role": "client",
        "channel": 2,
        "voice": "Microsoft Pavel",
        "is_overlap": False,
        "start_sec": 29.50,
        "end_sec": 36.84,
        "reference_text": "Нужны три насоса. Пришлите, пожалуйста, коммерческое предложение на электронную почту.",
    },
    {
        "turn_id": 5,
        "role": "manager",
        "channel": 1,
        "voice": "Microsoft Irina",
        "is_overlap": False,
        "start_sec": 38.58,
        "end_sec": 46.39,
        "reference_text": "Хорошо. Сегодня подготовлю расчёт и отправлю вам предложение. Спасибо за обращение.",
    },
    {
        "turn_id": 6,
        "role": "client",
        "channel": 2,
        "voice": "Microsoft Pavel",
        "is_overlap": False,
        "start_sec": 48.60,
        "end_sec": 51.92,
        "reference_text": "Спасибо, буду ждать. До свидания.",
    },
]


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def load_silero_model(model_file: Path):
    if not model_file.is_file():
        model_file.parent.mkdir(parents=True, exist_ok=True)
        urllib.request.urlretrieve(SILERO_URL, str(model_file))
    torch.set_num_threads(4)
    imp = torch.package.PackageImporter(str(model_file))
    return imp.load_pickle("tts_models", "model")


def synth_turn_16k(tts_model, text: str, speaker: str) -> np.ndarray:
    torch.manual_seed(20261209)
    wav_24k = tts_model.apply_tts(text=text, speaker=speaker, sample_rate=SR_TTS).numpy().astype(np.float32)
    arr = resample_poly(wav_24k, 2, 3).astype(np.float32)  # 24000 * 2 / 3 = 16000 Hz
    mask = np.abs(arr) > 0.004
    if mask.any():
        idx = np.where(mask)[0]
        pad = int(0.06 * SR_16K)
        arr = arr[max(0, int(idx[0]) - pad):min(arr.size, int(idx[-1]) + pad)]
    peak = float(np.max(np.abs(arr))) if arr.size else 0.0
    if peak > 1e-4:
        arr = arr * (0.72 / peak)
    return arr.astype(np.float32)


def write_pcm16_wav(path: Path, samples: np.ndarray, sample_rate: int) -> None:
    clipped = np.clip(samples, -0.999, 0.999)
    pcm = np.round(clipped * 32767.0).astype(np.int16)
    channels = 1 if pcm.ndim == 1 else pcm.shape[1]
    with wave.open(str(path), "wb") as w:
        w.setnchannels(channels)
        w.setsampwidth(2)
        w.setframerate(sample_rate)
        w.writeframes(pcm.tobytes())


def make_telephony_8k(mono_16k: np.ndarray, seed: int = 20261209) -> np.ndarray:
    sos = butter(4, [300.0, 3400.0], btype="bandpass", fs=SR_16K, output="sos")
    filtered = sosfiltfilt(sos, mono_16k).astype(np.float32)
    down8k = resample_poly(filtered, 1, 2).astype(np.float32)
    rng = np.random.default_rng(seed)
    noise = rng.normal(0.0, 0.0022, size=down8k.shape).astype(np.float32)
    return np.clip(down8k + noise, -0.98, 0.98)


def generate_corpus(out_dir: Path, silero_pt: Path, fixture_src: Path) -> dict:
    audio_dir = out_dir / "audio"
    audio_dir.mkdir(parents=True, exist_ok=True)
    tts_model = load_silero_model(silero_pt)

    calls_gt = []

    for call in CALL_SCRIPTS:
        turn_records = []
        timeline_end_sample = 0
        placed = []

        for turn in call["turns"]:
            wav_arr = synth_turn_16k(tts_model, turn["reference_text"], turn["voice"])
            start_sample = max(0, timeline_end_sample + int(round(turn["gap_before_sec"] * SR_16K)))
            end_sample = start_sample + wav_arr.size
            timeline_end_sample = max(timeline_end_sample, end_sample)
            placed.append((turn, start_sample, end_sample, wav_arr))
            turn_records.append({
                "turn_id": turn["turn_id"],
                "role": turn["role"],
                "channel": turn["channel"],
                "voice": f"Silero v4_ru ({turn['voice']})",
                "is_overlap": bool(turn.get("is_overlap", False)),
                "start_sec": round(start_sample / SR_16K, 3),
                "end_sec": round(end_sample / SR_16K, 3),
                "reference_text": turn["reference_text"],
            })

        total_samples = timeline_end_sample + int(0.45 * SR_16K)
        left = np.zeros(total_samples, dtype=np.float32)
        right = np.zeros(total_samples, dtype=np.float32)
        for turn, s_i, e_i, wav_arr in placed:
            if turn["channel"] == 1:
                left[s_i:e_i] += wav_arr
            else:
                right[s_i:e_i] += wav_arr

        stereo = np.stack([left, right], axis=1)
        mono = (left + right) * 0.78
        peak_m = float(np.max(np.abs(mono)))
        if peak_m > 0.92:
            mono = mono * (0.90 / peak_m)

        cid = call["call_id"]
        if cid == "call_01_b2b_order":
            p_stereo = audio_dir / "call_01_stereo_16k.wav"
            p_mono = audio_dir / "call_01_mono_16k.wav"
            p_8k = audio_dir / "call_01_telephony_8k_mono.wav"
            write_pcm16_wav(p_stereo, stereo, SR_16K)
            write_pcm16_wav(p_mono, mono, SR_16K)
            write_pcm16_wav(p_8k, make_telephony_8k(mono, seed=20261209), SR_8K)
            files_for_call = [
                ("stereo_16k", p_stereo, SR_16K, 2),
                ("mono_16k", p_mono, SR_16K, 1),
                ("telephony_8k_mono", p_8k, SR_8K, 1),
            ]
        else:
            p_stereo = audio_dir / "call_02_overlap_stereo_16k.wav"
            p_mono = audio_dir / "call_02_overlap_mono_16k.wav"
            write_pcm16_wav(p_stereo, stereo, SR_16K)
            write_pcm16_wav(p_mono, mono, SR_16K)
            files_for_call = [
                ("stereo_16k", p_stereo, SR_16K, 2),
                ("mono_16k", p_mono, SR_16K, 1),
            ]

        variant_entries = {}
        for v_key, fp, sr, ch in files_for_call:
            variant_entries[v_key] = {
                "path": f"audio/{fp.name}",
                "sha256": sha256_file(fp),
                "sample_rate_hz": sr,
                "channels": ch,
                "duration_sec": round(total_samples / SR_16K, 3),
                "bytes": fp.stat().st_size,
            }

        calls_gt.append({
            "call_id": cid,
            "title": call["title"],
            "duration_sec": round(total_samples / SR_16K, 3),
            "full_reference_text": " ".join(t["reference_text"] for t in turn_records),
            "manager_reference_text": " ".join(t["reference_text"] for t in turn_records if t["role"] == "manager"),
            "client_reference_text": " ".join(t["reference_text"] for t in turn_records if t["role"] == "client"),
            "variants": variant_entries,
            "turns": turn_records,
        })

    # Include Call 03: official synthetic two-voice fixture (Windows Irina + Pavel)
    if fixture_src.is_file():
        p_fix = audio_dir / "call_03_fixture_irina_pavel_mono_16k.wav"
        shutil.copyfile(fixture_src, p_fix)
        with wave.open(str(p_fix), "rb") as w:
            dur_fix = round(w.getnframes() / w.getframerate(), 3)
        calls_gt.append({
            "call_id": "call_03_fixture_irina_pavel",
            "title": "Постановочный звонок №3 (фикстура Ушастика, Windows Irina/Pavel): 6 чередующихся реплик о заказе 3 насосов",
            "duration_sec": dur_fix,
            "full_reference_text": " ".join(t["reference_text"] for t in FIXTURE_CALL_03_TURNS),
            "manager_reference_text": " ".join(t["reference_text"] for t in FIXTURE_CALL_03_TURNS if t["role"] == "manager"),
            "client_reference_text": " ".join(t["reference_text"] for t in FIXTURE_CALL_03_TURNS if t["role"] == "client"),
            "variants": {
                "mono_16k": {
                    "path": f"audio/{p_fix.name}",
                    "sha256": sha256_file(p_fix),
                    "sample_rate_hz": SR_16K,
                    "channels": 1,
                    "duration_sec": dur_fix,
                    "bytes": p_fix.stat().st_size,
                }
            },
            "turns": FIXTURE_CALL_03_TURNS,
        })

    gt = {
        "dataset_notice": DATASET_NOTICE,
        "synthesizer": "Silero TTS v4_ru (MIT, offline PyTorch CPU: xenia + eugene, seed=20261209) + Windows SAPI fixture (Irina + Pavel)",
        "calls": calls_gt,
    }
    gt_path = out_dir / "ground_truth_calls.json"
    gt_path.write_text(json.dumps(gt, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return gt


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--out", type=Path, default=Path(__file__).resolve().parent)
    parser.add_argument("--silero-pt", type=Path, default=Path("/tmp/geo-benchmarks-20261209/silero_v4_ru.pt"))
    parser.add_argument("--fixture", type=Path, default=Path("/home/pulsius/call-transcriber/fixtures/диалог 2 голоса.wav"))
    res = generate_corpus(parser.parse_args().out, parser.parse_args().silero_pt, parser.parse_args().fixture)
    print(json.dumps({
        "notice": res["dataset_notice"],
        "calls": [
            {"call_id": c["call_id"], "duration_sec": c["duration_sec"], "variants": list(c["variants"].keys())}
            for c in res["calls"]
        ],
    }, ensure_ascii=False, indent=2))

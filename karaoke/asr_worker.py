"""Standalone cancellable ML worker; optional backends never load at app startup."""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

# -I excludes the script directory; publish only this project's package root.
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from karaoke.hardware import devices


def _torch_home() -> str:
    env_val = os.environ.get("TORCH_HOME", "").strip()
    if env_val:
        return env_val
    try:
        import app_paths as _app_paths
        return str(_app_paths.torch_cache_dir())
    except Exception:
        return str(Path.home() / ".cache/si-hyx-karaoke/torch")


def _hf_home() -> str:
    env_val = os.environ.get("HF_HOME", "").strip()
    if env_val:
        return env_val
    try:
        import app_paths as _app_paths
        return str(_app_paths.hf_cache_dir())
    except Exception:
        return str(Path.home() / ".cache/si-hyx-karaoke/hf")


def separate(source, target, device):
    target = Path(target)
    if target.is_file():
        return
    target.parent.mkdir(parents=True, exist_ok=True)
    torch_dir = _torch_home()
    Path(torch_dir).mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="demucs-", dir=target.parent) as directory:
        work = Path(directory).resolve()
        if work.parent != target.parent.resolve():
            raise ValueError("Demucs temporary directory escaped its target directory")
        subprocess.run([sys.executable, "-I", "-m", "demucs", "-n", "htdemucs",
                        "--two-stems", "vocals", "--shifts", "0", "-d", device,
                        "-o", str(work), str(source)], check=True,
                       env={**os.environ, 'TORCH_HOME': torch_dir,
                            'OMP_NUM_THREADS': str(cpu_threads(12)),
                            'MKL_NUM_THREADS': str(cpu_threads(12))})
        vocals = work / "htdemucs" / Path(source).stem / "vocals.wav"
        temporary = target.with_suffix(".tmp.wav")
        shutil.copyfile(vocals, temporary)
        temporary.replace(target)


def cpu_threads(default=4):
    """Demucs benefits from 12 threads here; ASR retains its separate default."""
    available = os.cpu_count() or 1
    try:
        requested = int(os.environ.get('SI_HYX_ML_THREADS', default))
    except ValueError:
        requested = default
    return max(1, min(available, requested))


def transcribe(source, target, device, compute, language=None, model_name="medium", backend="faster-whisper"):
    if backend == "whisper.cpp":
        from karaoke.whisper_cpp import transcribe as cpp_transcribe
        rows = cpp_transcribe(source, language, model_name)
    else:
        rows = faster_transcribe(source, device, compute, language, model_name)
    if not rows:
        raise ValueError("Whisper: вокал не распознан")
    target = Path(target)
    temporary = target.with_suffix(".tmp.json")
    temporary.write_text(json.dumps(rows, ensure_ascii=False), encoding="utf-8")
    temporary.replace(target)


def faster_transcribe(source, device, compute, language, model_name):
    hf_dir = _hf_home()
    Path(hf_dir).mkdir(parents=True, exist_ok=True)
    os.environ["HF_HOME"] = hf_dir
    from faster_whisper import WhisperModel
    model = WhisperModel(model_name, device=device, compute_type=compute,
                         cpu_threads=cpu_threads(), download_root=hf_dir)
    # Five-beam search and conditioning on prior sung verses can spend minutes
    # repeating hallucinated lyrics. Every resulting line still passes acoustic
    # anchors and the app's mandatory 80% coverage check.
    segments, _ = model.transcribe(str(source), language=language, word_timestamps=True,
                                   vad_filter=False, beam_size=1,
                                   condition_on_previous_text=False)
    rows = []
    for segment in segments:
        rows.append({"start": segment.start, "end": segment.end, "text": segment.text,
                     "words": [{"start": word.start, "end": word.end, "word": word.word}
                               for word in segment.words or []]})
    return rows


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("action", choices=("devices", "separate", "transcribe", "languages"))
    parser.add_argument("source", nargs="?")
    parser.add_argument("target", nargs="?")
    parser.add_argument("--device", default="cpu")
    parser.add_argument("--compute", default="int8")
    parser.add_argument("--backend", default="faster-whisper")
    parser.add_argument("--language", default="auto")
    parser.add_argument("--model", default="medium")
    parser.add_argument("--ffmpeg", default="ffmpeg")
    args = parser.parse_args()
    if args.action == "devices":
        print(json.dumps(devices()))
    elif args.action == "separate":
        if args.backend == "kim-onnx":
            from karaoke.roformer import separate as kim_separate
            kim_separate(args.source, args.target, args.device, ffmpeg=args.ffmpeg)
        else:
            separate(args.source, args.target, args.device)
    elif args.action == "languages":
        from karaoke.languages import detect
        original = json.loads(Path(args.source).read_text(encoding="utf-8"))
        Path(args.target).write_text(json.dumps(detect(original)), encoding="utf-8")
    else:
        transcribe(args.source, args.target, args.device, args.compute,
                   None if args.language == "auto" else args.language, args.model, args.backend)


if __name__ == "__main__":
    main()

import base64
import re
import shutil
import subprocess
import tempfile
import uuid
from pathlib import Path
from urllib.parse import quote

import librosa
import numpy as np
from fastapi import FastAPI, File, Form, HTTPException, UploadFile
from fastapi.responses import HTMLResponse, Response
from fastapi.middleware.cors import CORSMiddleware
import uvicorn
import base64
import os
import re
import shutil
import subprocess
import tempfile
import uuid
from pathlib import Path
from urllib.parse import quote

import librosa
import numpy as np
import requests
from fastapi import FastAPI, File, Form, HTTPException, UploadFile
from fastapi.responses import HTMLResponse, Response
from fastapi.middleware.cors import CORSMiddleware
import uvicorn

EXTERNAL_SEPARATE_URL = os.getenv("EXTERNAL_SEPARATE_URL", "").strip()


def detect_musical_key(audio_path):

def detect_musical_key(audio_path):
    try:
        y, sr = librosa.load(str(audio_path), sr=22050, mono=True, duration=90.0)
        if y is None or len(y) == 0:
            return "C"
        chroma = librosa.feature.chroma_cqt(y=y, sr=sr).mean(axis=1)
        maj_p = np.array([6.35, 2.23, 3.48, 2.33, 4.38, 4.09, 2.52, 5.19, 2.39, 3.66, 2.29, 2.88])
        min_p = np.array([6.33, 2.68, 3.52, 5.38, 2.60, 3.53, 2.54, 4.75, 3.98, 2.69, 3.34, 3.17])
        names = ["C", "C#", "D", "Eb", "E", "F", "F#", "G", "Ab", "A", "Bb", "B"]
        best_score, best_key = -1e9, "C"
        c_norm = (chroma - chroma.mean()) / (chroma.std() + 1e-8)
        for i in range(12):
            m_r = np.roll(maj_p, i)
            m_r = (m_r - m_r.mean()) / (m_r.std() + 1e-8)
            sc_maj = float(np.dot(c_norm, m_r))
            if sc_maj > best_score:
                best_score, best_key = sc_maj, names[i]
            n_r = np.roll(min_p, i)
            n_r = (n_r - n_r.mean()) / (n_r.std() + 1e-8)
            sc_min = float(np.dot(c_norm, n_r))
            if sc_min > best_score:
                best_score, best_key = sc_min, names[i] + "m"
        return best_key
    except Exception:
        return "C"


app = FastAPI()
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)
BASE_DIR = Path(__file__).resolve().parent
SESSIONS_DIR = BASE_DIR / "sessions"
INDEX_HTML_PATH = BASE_DIR / "soundkokkok" / "www" / "index.html"
SESSIONS_DIR.mkdir(parents=True, exist_ok=True)


def has_demucs() -> bool:
    return shutil.which("demucs") is not None


def has_ffmpeg() -> bool:
    return shutil.which("ffmpeg") is not None


def has_yt_dlp() -> bool:
    return shutil.which("yt-dlp") is not None


def sanitize_filename_part(name: str) -> str:
    cleaned = "".join(
        c if c.isalnum() or c in (" ", "-", "_", ".", "(", ")", "[", "]") else "_"
        for c in (name or "song")
    )
    cleaned = cleaned.strip(" .")
    return cleaned[:80] or "song"


def build_content_disposition(download_name: str, fallback_ascii: str = "mixed_audio.mp3") -> dict[str, str]:
    safe_ascii = re.sub(r"[^A-Za-z0-9._\-]+", "_", fallback_ascii or "mixed_audio.mp3")
    safe_ascii = re.sub(r"_+", "_", safe_ascii).strip("_.") or "mixed_audio.mp3"
    if not safe_ascii.lower().endswith(".mp3"):
        safe_ascii = f"{safe_ascii}.mp3"

    utf8_name = (download_name or safe_ascii).replace('"', "").replace("\r", "").replace("\n", "")
    encoded_utf8 = quote(utf8_name, safe="._-()[] ")
    return {
        "Content-Disposition": f'attachment; filename="{safe_ascii}"; filename*=UTF-8\'\'{encoded_utf8}'
    }


def run_cmd_safely(cmd: list[str], timeout: int = 180) -> subprocess.CompletedProcess:
    return subprocess.run(
        cmd,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout,
    )


def encode_to_mp3(src_path: Path, dst_path: Path, filter_expr: str | None = None) -> None:
    dst_path.parent.mkdir(parents=True, exist_ok=True)
    if has_ffmpeg():
        cmd = ["ffmpeg", "-y", "-i", str(src_path)]
        if filter_expr:
            cmd += ["-af", filter_expr]
        cmd += ["-acodec", "libmp3lame", "-ab", "192k", str(dst_path)]
        proc = run_cmd_safely(cmd, timeout=180)
        if proc.returncode == 0 and dst_path.exists() and dst_path.stat().st_size > 1024:
            return
    shutil.copyfile(src_path, dst_path)


def shift_pitch_mp3(src_path: Path, dst_path: Path, semitones: int) -> None:
    dst_path.parent.mkdir(parents=True, exist_ok=True)
    if semitones == 0:
        if src_path.resolve() != dst_path.resolve():
            shutil.copyfile(src_path, dst_path)
        return
    if has_ffmpeg():
        factor = 2 ** (semitones / 12.0)
        afilter = f"asetrate=44100*{factor},aresample=44100,atempo={1 / factor}"
        cmd = [
            "ffmpeg",
            "-y",
            "-i",
            str(src_path),
            "-af",
            afilter,
            "-acodec",
            "libmp3lame",
            "-ab",
            "192k",
            str(dst_path),
        ]
        proc = run_cmd_safely(cmd, timeout=180)
        if proc.returncode == 0 and dst_path.exists() and dst_path.stat().st_size > 1024:
            return
    shutil.copyfile(src_path, dst_path)


def _ensure_valid_mp3(mp3_path: Path, fallback_source: Path, filter_expr: str | None = None) -> None:
    if mp3_path.exists() and mp3_path.stat().st_size > 1024:
        return
    encode_to_mp3(fallback_source, mp3_path, filter_expr)


def _find_demucs_stem_dir(demucs_work: Path, model_name: str, source_stem: str) -> Path | None:
    model_dir = demucs_work / model_name
    if not model_dir.exists():
        return None
    exact = model_dir / source_stem
    if exact.is_dir():
        return exact
    dirs = [p for p in model_dir.iterdir() if p.is_dir()]
    return dirs[0] if dirs else None


def prepare_stems_with_demucs(source_audio: Path, base_dir: Path) -> None:
    base_dir.mkdir(parents=True, exist_ok=True)
    if not EXTERNAL_SEPARATE_URL:
        raise RuntimeError(
            "외부 분리 서버(EXTERNAL_SEPARATE_URL)가 설정되지 않았어요. "
            "512MB 서버 메모리 보호를 위해 자체 demucs 실행은 비활성화되어 있어요."
        )

    endpoint = EXTERNAL_SEPARATE_URL.rstrip("/")
    if not endpoint.endswith("/separate"):
        endpoint = f"{endpoint}/separate"

    try:
        with source_audio.open("rb") as f:
            resp = requests.post(
                endpoint,
                files={"file": (source_audio.name, f, "application/octet-stream")},
                timeout=300,
            )
    except Exception as exc:
        raise RuntimeError(f"외부 분리 서버 연결에 실패했어요: {exc}") from exc

    if resp.status_code != 200:
        raise RuntimeError(
            f"외부 분리 서버가 오류를 반환했어요 (상태 코드 {resp.status_code}): {resp.text[:200]}"
        )

    content_type = (resp.headers.get("Content-Type") or "").lower()
    if "zip" in content_type or resp.content[:2] == b"PK":
        import io
        import zipfile

        with zipfile.ZipFile(io.BytesIO(resp.content)) as zf:
            zf.extractall(base_dir)
    else:
        raise RuntimeError(
            "외부 분리 서버 응답 형식이 아직 zip 스템 묶음과 맞지 않아요. "
            "외부 서버 응답 형식과 맞춰 주세요."
        )

    for stem_name in ["vocal.mp3", "full.mp3", "piano.mp3", "guitar.mp3", "bass.mp3", "drums.mp3"]:
        stem_path = base_dir / stem_name
        if not stem_path.exists() or stem_path.stat().st_size == 0:
            raise RuntimeError(f"외부 분리 결과에 '{stem_name}' 파일이 없거나 비어 있어요.")
    base_dir.mkdir(parents=True, exist_ok=True)
    vocal_out = base_dir / "vocal.mp3"
    piano_out = base_dir / "piano.mp3"
    guitar_out = base_dir / "guitar.mp3"
    bass_out = base_dir / "bass.mp3"
    drums_out = base_dir / "drums.mp3"
    mr_out = base_dir / "full.mp3"

    voc_src: Path | None = None
    drm_src: Path | None = None
    bas_src: Path | None = None
    oth_src: Path | None = None

    if not has_demucs():
        raise RuntimeError("demucs가 설치되어 있지 않아 음원 분리를 실행할 수 없어요.")

    demucs_work = base_dir / "_demucs_out"
    demucs_work.mkdir(parents=True, exist_ok=True)
    model_name = "htdemucs"
    cmd = [
        "demucs",
        "-n",
        model_name,
        "--mp3",
        "--mp3-bitrate",
        "192",
        "-o",
        str(demucs_work),
        str(source_audio),
    ]
    proc = run_cmd_safely(cmd, timeout=900)
    if proc.returncode != 0:
        err_tail = (proc.stderr or proc.stdout or "demucs 실행 실패").strip().splitlines()[-1]
        raise RuntimeError(f"demucs 분리 실패(메모리 부족 또는 오류 가능): {err_tail}")

    sdir = _find_demucs_stem_dir(demucs_work, model_name, source_audio.stem)
    if not sdir:
        raise RuntimeError("demucs 분리 결과 폴더를 찾지 못했어요.")

    for stem_name, target_attr in [
        ("vocals.mp3", "voc"),
        ("drums.mp3", "drm"),
        ("bass.mp3", "bas"),
        ("other.mp3", "oth"),
    ]:
        candidate = sdir / stem_name
        if candidate.exists() and candidate.stat().st_size > 1024:
            if target_attr == "voc":
                voc_src = candidate
            elif target_attr == "drm":
                drm_src = candidate
            elif target_attr == "bas":
                bas_src = candidate
            elif target_attr == "oth":
                oth_src = candidate

    if not (voc_src and drm_src and bas_src and oth_src):
        raise RuntimeError("일부 스템 파일이 제대로 생성되지 않아 분리를 중단했어요.")

    shutil.copyfile(voc_src, vocal_out)
    shutil.copyfile(drm_src, drums_out)
    shutil.copyfile(bas_src, bass_out)

    inst_inputs = [drm_src, bas_src, oth_src]
    if has_ffmpeg():
        mix_cmd = ["ffmpeg", "-y"]
        for p in inst_inputs:
            mix_cmd += ["-i", str(p)]
        mix_cmd += [
            "-filter_complex",
            f"amix=inputs={len(inst_inputs)}:duration=longest:normalize=0",
            "-acodec",
            "libmp3lame",
            "-ab",
            "192k",
            str(mr_out),
        ]
        run_cmd_safely(mix_cmd, timeout=180)
    else:
        shutil.copyfile(oth_src, mr_out)

    encode_to_mp3(oth_src, piano_out, "bandpass=f=700:width_type=h:w=900,volume=1.05")
    encode_to_mp3(oth_src, guitar_out, "bandpass=f=2200:width_type=h:w=1500,volume=1.05")

    _ensure_valid_mp3(mr_out, oth_src)
    _ensure_valid_mp3(vocal_out, voc_src)
    _ensure_valid_mp3(piano_out, oth_src, "bandpass=f=700:width_type=h:w=900,volume=1.0")
    _ensure_valid_mp3(guitar_out, oth_src, "bandpass=f=2200:width_type=h:w=1500,volume=1.0")
    _ensure_valid_mp3(bass_out, bas_src, "lowpass=f=260,volume=1.1")
    _ensure_valid_mp3(drums_out, drm_src, "highpass=f=60,lowpass=f=6500,volume=1.0")
    base_dir.mkdir(parents=True, exist_ok=True)
    vocal_out = base_dir / "vocal.mp3"
    piano_out = base_dir / "piano.mp3"
    guitar_out = base_dir / "guitar.mp3"
    bass_out = base_dir / "bass.mp3"
    drums_out = base_dir / "drums.mp3"
    mr_out = base_dir / "full.mp3"

    voc_src: Path | None = None
    drm_src: Path | None = None
    bas_src: Path | None = None
    oth_src: Path | None = None

    if has_demucs():
        demucs_work = base_dir / "_demucs_out"
        demucs_work.mkdir(parents=True, exist_ok=True)
        model_name = "htdemucs"
        cmd = [
            "demucs",
            "-n",
            model_name,
            "--mp3",
            "--mp3-bitrate",
            "192",
            "-o",
            str(demucs_work),
            str(source_audio),
        ]
        proc = run_cmd_safely(cmd, timeout=900)
        if proc.returncode == 0:
            sdir = _find_demucs_stem_dir(demucs_work, model_name, source_audio.stem)
            if sdir:
                if (sdir / "vocals.mp3").exists() and (sdir / "vocals.mp3").stat().st_size > 1024:
                    voc_src = sdir / "vocals.mp3"
                if (sdir / "drums.mp3").exists() and (sdir / "drums.mp3").stat().st_size > 1024:
                    drm_src = sdir / "drums.mp3"
                if (sdir / "bass.mp3").exists() and (sdir / "bass.mp3").stat().st_size > 1024:
                    bas_src = sdir / "bass.mp3"
                if (sdir / "other.mp3").exists() and (sdir / "other.mp3").stat().st_size > 1024:
                    oth_src = sdir / "other.mp3"

    if voc_src:
        shutil.copyfile(voc_src, vocal_out)
    if drm_src:
        shutil.copyfile(drm_src, drums_out)
    if bas_src:
        shutil.copyfile(bas_src, bass_out)

    inst_inputs = [p for p in [drm_src, bas_src, oth_src] if p is not None]
    if has_ffmpeg() and len(inst_inputs) >= 2:
        mix_cmd = ["ffmpeg", "-y"]
        for p in inst_inputs:
            mix_cmd += ["-i", str(p)]
        mix_cmd += [
            "-filter_complex",
            f"amix=inputs={len(inst_inputs)}:duration=longest:normalize=0",
            "-acodec",
            "libmp3lame",
            "-ab",
            "192k",
            str(mr_out),
        ]
        run_cmd_safely(mix_cmd, timeout=180)
    elif oth_src:
        shutil.copyfile(oth_src, mr_out)

    if oth_src:
        encode_to_mp3(oth_src, piano_out, "bandpass=f=700:width_type=h:w=900,volume=1.05")
        encode_to_mp3(oth_src, guitar_out, "bandpass=f=2200:width_type=h:w=1500,volume=1.05")

    _ensure_valid_mp3(mr_out, source_audio, "highpass=f=80,volume=0.95")
    _ensure_valid_mp3(vocal_out, source_audio, "highpass=f=180,lowpass=f=3800,volume=1.05")
    _ensure_valid_mp3(piano_out, oth_src or source_audio, "bandpass=f=700:width_type=h:w=900,volume=1.0")
    _ensure_valid_mp3(guitar_out, oth_src or source_audio, "bandpass=f=2200:width_type=h:w=1500,volume=1.0")
    _ensure_valid_mp3(bass_out, bas_src or source_audio, "lowpass=f=260,volume=1.1")
    _ensure_valid_mp3(drums_out, drm_src or source_audio, "highpass=f=60,lowpass=f=6500,volume=1.0")


def file_to_data_uri(mp3_path: Path) -> str:
    raw = mp3_path.read_bytes()
    b64 = base64.b64encode(raw).decode("ascii")
    return f"data:audio/mpeg;base64,{b64}"


def build_session_payload(session_id: str, song_base: str, semitones: int = 0) -> dict:
    session_dir = SESSIONS_DIR / session_id
    base_dir = session_dir / "base"
    key_dir = session_dir / f"key_{semitones:+d}"
    key_dir.mkdir(parents=True, exist_ok=True)

    track_names = ["vocal", "piano", "guitar", "bass", "drums"]
    full_base = base_dir / "full.mp3"
    if not full_base.exists() or full_base.stat().st_size == 0:
        raise FileNotFoundError("Base audio missing")

    full_key = key_dir / "full.mp3"
    shift_pitch_mp3(full_base, full_key, semitones)
    _ensure_valid_mp3(full_key, full_base)

    tracks_payload = {}
    for t in track_names:
        t_base = base_dir / f"{t}.mp3"
        _ensure_valid_mp3(t_base, full_base)
        t_key = key_dir / f"{t}.mp3"
        shift_pitch_mp3(t_base, t_key, semitones)
        _ensure_valid_mp3(t_key, t_base)
        tracks_payload[t] = {
            "audio": file_to_data_uri(t_key),
        }

    return {
        "status": "success",
        "sessionId": session_id,
        "songBase": song_base,
        "detectedKey": detect_musical_key(full_key),
        "semitones": semitones,
        "fullAudio": file_to_data_uri(full_key),
        "tracks": tracks_payload,
    }


def download_youtube_audio(youtube_url: str, target_dir: Path) -> tuple[Path, str]:
    if not has_yt_dlp():
        raise RuntimeError("yt-dlp is not installed")

    target_dir.mkdir(parents=True, exist_ok=True)
    title = "youtube_song"

    try:
        info_proc = run_cmd_safely(
            ["yt-dlp", "--no-playlist", "--print", "%(title)s", youtube_url],
            timeout=30,
        )
        if info_proc.returncode == 0 and info_proc.stdout.strip():
            title = info_proc.stdout.strip().splitlines()[-1]
    except Exception:
        pass

    out_template = str(target_dir / "yt_source.%(ext)s")
    dl_cmd = [
        "yt-dlp",
        "--no-playlist",
        "-f",
        "bestaudio/best",
        "-o",
        out_template,
        youtube_url,
    ]
    proc = run_cmd_safely(dl_cmd, timeout=180)
    if proc.returncode != 0:
        err_line = (proc.stderr or proc.stdout or "yt-dlp failed").strip().splitlines()[-1]
        raise RuntimeError(f"YouTube download failed: {err_line}")

    candidates = [p for p in target_dir.iterdir() if p.is_file() and p.name.startswith("yt_source")]
    if not candidates:
        raise RuntimeError("Downloaded YouTube audio not found")

    downloaded = candidates[0]
    raw_mp3 = target_dir / "source_raw.mp3"
    encode_to_mp3(downloaded, raw_mp3)
    if not raw_mp3.exists() or raw_mp3.stat().st_size == 0:
        raise RuntimeError("Converted MP3 is empty")

    return raw_mp3, sanitize_filename_part(title)


CANDIDATE_HTML_PATHS = [
    BASE_DIR / "soundkokkok" / "www" / "index.html",
    BASE_DIR / "soundkokok" / "www" / "index.html",
    BASE_DIR / "www" / "index.html",
    BASE_DIR / "index.html",
]


@app.get("/", response_class=HTMLResponse)
async def serve_index():
    for path in CANDIDATE_HTML_PATHS:
        if path.exists():
            return HTMLResponse(path.read_text(encoding="utf-8"))
    return HTMLResponse("<h1>index.html not found</h1>", status_code=404)
async def serve_index():
    if not INDEX_HTML_PATH.exists():
        return HTMLResponse("<h1>index.html not found</h1>", status_code=404)
    return HTMLResponse(INDEX_HTML_PATH.read_text(encoding="utf-8"))


@app.post("/separate")
async def separate_file(file: UploadFile = File(...)):
    try:
        session_id = uuid.uuid4().hex[:12]
        song_base = sanitize_filename_part(Path(file.filename or "song").stem)
        base_dir = SESSIONS_DIR / session_id / "base"
        base_dir.mkdir(parents=True, exist_ok=True)

        raw_path = base_dir / f"upload_{sanitize_filename_part(file.filename or 'audio')}"
        raw_bytes = await file.read()
        if not raw_bytes:
            return {"status": "error", "message": "Empty audio file"}
        raw_path.write_bytes(raw_bytes)

        prepare_stems_with_demucs(raw_path, base_dir)
        (SESSIONS_DIR / session_id / "meta.txt").write_text(song_base, encoding="utf-8")
        return build_session_payload(session_id, song_base, semitones=0)
    except Exception as e:
        return {"status": "error", "message": str(e)}


@app.post("/separate-youtube")
async def separate_youtube(youtube_url: str = Form(...)):
    clean_url = (youtube_url or "").strip()
    if not clean_url:
        return {"status": "error", "message": "Empty YouTube URL"}

    try:
        session_id = uuid.uuid4().hex[:12]
        base_dir = SESSIONS_DIR / session_id / "base"
        raw_mp3, song_base = download_youtube_audio(clean_url, base_dir)
        prepare_stems_with_demucs(raw_mp3, base_dir)
        (SESSIONS_DIR / session_id / "meta.txt").write_text(song_base, encoding="utf-8")
        return build_session_payload(session_id, song_base, semitones=0)
    except Exception as e:
        return {"status": "error", "message": str(e)}


@app.post("/transpose")
async def transpose_session(session_id: str = Form(...), semitones: int = Form(0)):
    try:
        semi = max(-6, min(6, int(semitones)))
        session_dir = SESSIONS_DIR / session_id
        if not session_dir.exists():
            return {"status": "error", "message": "Session not found"}

        meta_file = session_dir / "meta.txt"
        song_base = meta_file.read_text(encoding="utf-8").strip() if meta_file.exists() else "song"
        return build_session_payload(session_id, song_base, semitones=semi)
    except Exception as e:
        return {"status": "error", "message": str(e)}


@app.post("/mix")
async def mix_stems(
    session_id: str = Form(...),
    stems: str = Form("vocal,piano"),
    semitones: int = Form(0),
    song_base: str = Form("song"),
):
    try:
        semi = max(-6, min(6, int(semitones)))
        session_dir = SESSIONS_DIR / session_id
        if not session_dir.exists():
            raise HTTPException(status_code=404, detail="Session not found")

        build_session_payload(session_id, song_base, semitones=semi)
        key_dir = session_dir / f"key_{semi:+d}"

        stem_map = {
            "mr": key_dir / "full.mp3",
            "vocal": key_dir / "vocal.mp3",
            "piano": key_dir / "piano.mp3",
            "guitar": key_dir / "guitar.mp3",
            "bass": key_dir / "bass.mp3",
            "drums": key_dir / "drums.mp3",
        }

        requested = [s.strip().lower() for s in (stems or "").split(",") if s.strip()]
        valid_keys = [s for s in requested if s in stem_map and stem_map[s].exists()]
        selected_files = [stem_map[s] for s in valid_keys]
        if not selected_files:
            raise HTTPException(status_code=400, detail="No valid stems selected")

        with tempfile.NamedTemporaryFile(suffix=".mp3", delete=False) as tmp:
            mixed_path = Path(tmp.name)

        if len(selected_files) == 1:
            shutil.copyfile(selected_files[0], mixed_path)
        elif has_ffmpeg():
            cmd = ["ffmpeg", "-y"]
            for f in selected_files:
                cmd += ["-i", str(f)]
            cmd += [
                "-filter_complex",
                f"amix=inputs={len(selected_files)}:duration=longest:normalize=0",
                "-acodec",
                "libmp3lame",
                "-ab",
                "192k",
                str(mixed_path),
            ]
            proc = run_cmd_safely(cmd, timeout=180)
            if proc.returncode != 0 or not mixed_path.exists():
                err_tail = (proc.stderr or proc.stdout or "ffmpeg amix failed").strip().splitlines()[-1]
                raise RuntimeError(f"ffmpeg error: {err_tail}")
        else:
            shutil.copyfile(selected_files[0], mixed_path)

        audio_bytes = mixed_path.read_bytes()
        try:
            mixed_path.unlink(missing_ok=True)
        except Exception:
            pass

        safe_base = sanitize_filename_part(song_base)
        combo_tag = "_".join(valid_keys) or "mix"
        key_part = "" if semi == 0 else f"_{semi:+d}key"
        download_name = f"{safe_base}_{combo_tag}{key_part}.mp3"
        ascii_fallback = f"mix_{combo_tag}{key_part}.mp3"

        return Response(
            content=audio_bytes,
            media_type="audio/mpeg",
            headers=build_content_disposition(download_name, ascii_fallback),
        )
    except HTTPException:
        raise
    except Exception as e:
        print("[MIX ERROR]", repr(e))
        safe_detail = re.sub(r"[^\x20-\x7E]+", "?", str(e))[:160] or "Mix failed"
        raise HTTPException(status_code=500, detail=safe_detail)


@app.post("/trim")
async def trim_audio(
    session_id: str = Form(...),
    semitones: int = Form(0),
    start_sec: float = Form(0.0),
    end_sec: float = Form(15.0),
    song_base: str = Form("song"),
):
    try:
        semi = max(-6, min(6, int(semitones)))
        start_s = max(0.0, float(start_sec))
        end_s = max(start_s + 0.5, float(end_sec))
        duration = end_s - start_s

        session_dir = SESSIONS_DIR / session_id
        if not session_dir.exists():
            raise HTTPException(status_code=404, detail="Session not found")

        build_session_payload(session_id, song_base, semitones=semi)
        src_mp3 = session_dir / f"key_{semi:+d}" / "full.mp3"
        if not src_mp3.exists():
            raise HTTPException(status_code=404, detail="Audio file not found")

        with tempfile.NamedTemporaryFile(suffix=".mp3", delete=False) as tmp:
            trimmed_path = Path(tmp.name)

        if has_ffmpeg():
            cmd = [
                "ffmpeg",
                "-y",
                "-ss",
                f"{start_s:.3f}",
                "-t",
                f"{duration:.3f}",
                "-i",
                str(src_mp3),
                "-acodec",
                "libmp3lame",
                "-ab",
                "192k",
                str(trimmed_path),
            ]
            proc = run_cmd_safely(cmd, timeout=120)
            if proc.returncode != 0 or not trimmed_path.exists():
                shutil.copyfile(src_mp3, trimmed_path)
        else:
            shutil.copyfile(src_mp3, trimmed_path)

        audio_bytes = trimmed_path.read_bytes()
        try:
            trimmed_path.unlink(missing_ok=True)
        except Exception:
            pass

        safe_base = sanitize_filename_part(song_base)
        key_part = "" if semi == 0 else f"_{semi:+d}key"
        download_name = f"{safe_base}_{start_s:g}s-{end_s:g}s{key_part}.mp3"
        ascii_fallback = f"trim_{start_s:g}s-{end_s:g}s{key_part}.mp3"

        return Response(
            content=audio_bytes,
            media_type="audio/mpeg",
            headers=build_content_disposition(download_name, ascii_fallback),
        )
    except HTTPException:
        raise
    except Exception:
        raise HTTPException(status_code=500, detail="Trim failed")


if __name__ == "__main__":
    uvicorn.run(app, host="0.0.0.0", port=8000)

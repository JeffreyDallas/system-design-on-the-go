"""Dual-voice MP3 rendering with cached segments and ffmpeg assembly."""
from __future__ import annotations

import base64
import json
import shutil
import subprocess
from pathlib import Path

import httpx

from .costs import estimate_tts_cost
from .performance import build_performance_plan, validate_performance
from .util import MAX_EPISODE_SECONDS, ROOT, env, env_or, retry_call, sha256


def _retryable_http_error(exc: Exception) -> bool:
    if isinstance(exc, httpx.TransportError):
        return True
    if isinstance(exc, httpx.HTTPStatusError):
        return exc.response.status_code == 429 or exc.response.status_code >= 500
    return False


def validate_duration(seconds: float) -> float:
    if seconds <= 0:
        raise RuntimeError("Invalid synthesized audio duration")
    if seconds > MAX_EPISODE_SECONDS:
        raise RuntimeError(
            f"Synthesized episode is {seconds / 60:.1f} minutes; maximum is "
            f"{MAX_EPISODE_SECONDS / 60:.0f} minutes. Shorten the script and rerun."
        )
    return seconds


def _tts_segment(text: str, voice_id: str, output: Path) -> None:
    key = env("ELEVENLABS_API_KEY")
    model = env_or("ELEVENLABS_MODEL", "eleven_multilingual_v2")
    url = f"https://api.elevenlabs.io/v1/text-to-speech/{voice_id}"
    def request():
        with httpx.Client(timeout=120) as client:
            response = client.post(
                url,
                params={"output_format": "mp3_44100_128"},
                headers={"xi-api-key": key, "Content-Type": "application/json", "Accept": "audio/mpeg"},
                json={"text": text, "model_id": model},
            )
        response.raise_for_status()
        if not response.content.startswith((b"ID3", b"\xff\xfb", b"\xff\xf3", b"\xff\xf2")):
            raise ValueError("Speech API returned unrecognized audio bytes")
        return response.content
    audio = retry_call(request, label="ElevenLabs speech request", retry_if=_retryable_http_error)
    output.parent.mkdir(parents=True, exist_ok=True)
    part = output.with_suffix(".part")
    part.write_bytes(audio)
    part.replace(output)


def _local_tts_segment(text: str, voice_id: str, output: Path) -> None:
    """Use macOS's built-in voices for free local pipeline testing."""
    if not shutil.which("say"):
        raise RuntimeError("TTS_PROVIDER=local requires macOS 'say' on PATH")
    output.parent.mkdir(parents=True, exist_ok=True)
    aiff = output.with_suffix(".aiff")
    aiff_part = aiff.with_suffix(".aiff.part")
    mp3_part = output.with_suffix(".part")
    try:
        subprocess.run(
            ["say", "-v", voice_id, "-o", str(aiff_part), text],
            check=True, capture_output=True, text=True, timeout=300,
        )
        aiff_part.replace(aiff)
        subprocess.run(
            ["ffmpeg", "-hide_banner", "-loglevel", "error", "-y",
             "-i", str(aiff), "-codec:a", "libmp3lame", "-b:a", "128k",
             "-f", "mp3", str(mp3_part)],
            check=True, capture_output=True, text=True, timeout=300,
        )
        mp3_part.replace(output)
    finally:
        aiff_part.unlink(missing_ok=True)
        aiff.unlink(missing_ok=True)
        mp3_part.unlink(missing_ok=True)


def _google_tts_segment(text: str, voice_id: str, output: Path) -> None:
    """Use Google Cloud Text-to-Speech with an API key and a named voice."""
    key = env("GOOGLE_CLOUD_AUDIO_API_KEY")
    language_code = env_or("GOOGLE_TTS_LANGUAGE_CODE", "en-US")
    def request():
        response = httpx.post(
            "https://texttospeech.googleapis.com/v1/text:synthesize",
            headers={"x-goog-api-key": key},
            json={
                "input": {"text": text},
                "voice": {"languageCode": language_code, "name": voice_id},
                "audioConfig": {"audioEncoding": "MP3"},
            },
            timeout=120,
        )
        response.raise_for_status()
        try:
            return base64.b64decode(response.json()["audioContent"], validate=True)
        except (KeyError, TypeError, ValueError) as exc:
            raise RuntimeError("Google TTS returned an invalid audio response") from exc
    try:
        audio = retry_call(request, label="Google TTS request", retry_if=_retryable_http_error)
    except httpx.HTTPStatusError as exc:
        raise RuntimeError(f"Google TTS request failed (HTTP {exc.response.status_code})") from None
    except httpx.TransportError as exc:
        raise RuntimeError(f"Google TTS transport failed ({type(exc).__name__})") from None
    if not audio.startswith((b"ID3", b"\xff\xfb", b"\xff\xf3", b"\xff\xf2")):
        raise ValueError("Google TTS returned unrecognized audio bytes")
    output.parent.mkdir(parents=True, exist_ok=True)
    part = output.with_suffix(".part")
    part.write_bytes(audio)
    part.replace(output)


_qwen_model = None
_qwen_model_key = None


def _load_qwen_model(model_name: str):
    """Load Qwen3-TTS once per process, keeping it out of normal installs."""
    global _qwen_model, _qwen_model_key
    device = env_or("QWEN_TTS_DEVICE", "auto").lower()
    cache_key = f"{model_name}:{device}"
    if _qwen_model is not None and _qwen_model_key == cache_key:
        return _qwen_model
    try:
        import torch
        from qwen_tts import Qwen3TTSModel
    except ImportError as exc:
        raise RuntimeError(
            "TTS_PROVIDER=qwen3 requires the optional Qwen environment; "
            "install it with 'uv sync --extra qwen' or follow README.md"
        ) from exc
    if device == "auto":
        if torch.cuda.is_available():
            device = "cuda:0"
        else:
            # Qwen3-TTS can produce invalid sampling probabilities on MPS with
            # some Torch versions; CPU is slower but reliable as the fallback.
            device = "cpu"
    dtype = torch.float32 if device == "cpu" else torch.float16
    settings = {"device_map": device, "dtype": dtype}
    if device.startswith("cuda") and env_or("QWEN_TTS_FLASH_ATTENTION", "false").lower() == "true":
        settings["attn_implementation"] = "flash_attention_2"
    try:
        _qwen_model = Qwen3TTSModel.from_pretrained(model_name, **settings)
    except Exception as exc:
        raise RuntimeError(f"Unable to load Qwen3-TTS model {model_name}: {exc}") from None
    _qwen_model_key = cache_key
    return _qwen_model


def _qwen3_tts_segment(text: str, voice_id: str, output: Path, instruction: str = "") -> None:
    """Generate one MP3 segment with Qwen3-TTS CustomVoice."""
    model_name = env_or("QWEN_TTS_MODEL", "Qwen/Qwen3-TTS-12Hz-0.6B-CustomVoice")
    language = env_or("QWEN_TTS_LANGUAGE", "English")
    model = _load_qwen_model(model_name)
    try:
        wavs, sample_rate = model.generate_custom_voice(
            text=text,
            language=language,
            speaker=voice_id,
            instruct=instruction or env_or("QWEN_TTS_INSTRUCT", "Natural conversational podcast delivery"),
        )
    except Exception as exc:
        raise RuntimeError(f"Qwen3-TTS synthesis failed: {exc}") from None
    if not wavs:
        raise RuntimeError("Qwen3-TTS returned no audio")
    waveform = wavs[0]
    if hasattr(waveform, "detach"):
        waveform = waveform.detach().cpu().numpy()
    output.parent.mkdir(parents=True, exist_ok=True)
    wav_path = output.with_suffix(".wav")
    wav_part = wav_path.with_suffix(".wav.part")
    mp3_part = output.with_suffix(".part")
    try:
        import soundfile
        soundfile.write(wav_part, waveform, sample_rate, format="WAV", subtype="PCM_16")
        wav_part.replace(wav_path)
        subprocess.run(
            ["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", "-i", str(wav_path),
             "-codec:a", "libmp3lame", "-b:a", "128k", "-f", "mp3", str(mp3_part)],
            check=True, capture_output=True, text=True, timeout=300,
        )
        if not mp3_part.exists() or mp3_part.stat().st_size < 1000:
            raise RuntimeError("Qwen3-TTS produced an invalid MP3")
        mp3_part.replace(output)
    except ImportError as exc:
        raise RuntimeError("Qwen3-TTS requires the soundfile package") from exc
    finally:
        wav_part.unlink(missing_ok=True)
        wav_path.unlink(missing_ok=True)
        mp3_part.unlink(missing_ok=True)


def _provider_settings() -> tuple[str, str, str, object, str]:
    provider = env_or("TTS_PROVIDER", "elevenlabs").lower()
    if provider == "local":
        a = env_or("LOCAL_VOICE_A", "Samantha")
        b = env_or("LOCAL_VOICE_B", "Alex")
        return provider, a, b, _local_tts_segment, "macos-say"
    if provider == "google":
        a = env_or("GOOGLE_VOICE_A", "en-US-Neural2-F")
        b = env_or("GOOGLE_VOICE_B", "en-US-Neural2-J")
        return provider, a, b, _google_tts_segment, env_or("GOOGLE_TTS_LANGUAGE_CODE", "en-US")
    if provider == "qwen3":
        a = env_or("QWEN_TTS_VOICE_A", "Aiden")
        b = env_or("QWEN_TTS_VOICE_B", "Ryan")
        model = env_or("QWEN_TTS_MODEL", "Qwen/Qwen3-TTS-12Hz-0.6B-CustomVoice")
        return provider, a, b, _qwen3_tts_segment, model
    if provider == "elevenlabs":
        a, b = env("ELEVENLABS_VOICE_A"), env("ELEVENLABS_VOICE_B")
        return provider, a, b, _tts_segment, env_or("ELEVENLABS_MODEL", "eleven_multilingual_v2")
    raise ValueError("TTS_PROVIDER must be 'elevenlabs', 'google', 'qwen3', or 'local'")


def _silence_segment(milliseconds: int, output: Path) -> None:
    if milliseconds <= 0:
        return
    output.parent.mkdir(parents=True, exist_ok=True)
    part = output.with_suffix(".part")
    subprocess.run(
        ["ffmpeg", "-hide_banner", "-loglevel", "error", "-y",
         "-f", "lavfi", "-i", "anullsrc=r=44100:cl=mono",
         "-t", f"{milliseconds / 1000:.3f}", "-codec:a", "libmp3lame",
         "-b:a", "128k", "-f", "mp3", str(part)],
        check=True, capture_output=True, text=True, timeout=120,
    )
    part.replace(output)


def render_audio(episode: dict, folder: Path, performance: dict | None = None) -> tuple[Path, float]:
    if not shutil.which("ffmpeg") or not shutil.which("ffprobe"):
        raise RuntimeError("ffmpeg and ffprobe must be installed and on PATH")
    performance = validate_performance(performance or build_performance_plan(episode), episode)
    provider, a, b, synth, model = _provider_settings()
    if a == b:
        raise ValueError("Choose distinct voice IDs for speaker A and B")
    voice_map = {"A": a, "B": b}
    characters = sum(len(turn["text"]) for turn in episode["turns"])
    cache = ROOT / ".cache" / "tts"
    cache.mkdir(parents=True, exist_ok=True)
    files = []
    synthesized_characters = 0
    for index, (turn, cue) in enumerate(zip(episode["turns"], performance["turns"])):
        voice = voice_map[turn["speaker"]]
        if len(turn["text"]) > 3500:
            raise ValueError(f"Turn {index} too long; split the script before rendering")
        instruction = ""
        if provider == "qwen3":
            instruction = env_or(
                f"QWEN_TTS_INSTRUCT_{turn['speaker']}",
                env_or("QWEN_TTS_INSTRUCT", "Natural conversational podcast delivery"),
            )
        fingerprint = sha256(json.dumps(
            [provider, model, voice, instruction, turn["text"]], ensure_ascii=False,
        ).encode())
        path = cache / f"{fingerprint}.mp3"
        if not path.exists() or path.stat().st_size < 1000:
            if provider == "qwen3":
                synth(turn["text"], voice, path, instruction)
            else:
                synth(turn["text"], voice, path)
            synthesized_characters += len(turn["text"])
        pause_before = cue["pause_before_ms"]
        if pause_before:
            silence = cache / f"silence-{pause_before}.mp3"
            if not silence.exists() or silence.stat().st_size < 1000:
                _silence_segment(pause_before, silence)
            files.append(silence)
        files.append(path)
        pause_after = cue["pause_after_ms"]
        if pause_after:
            silence = cache / f"silence-{pause_after}.mp3"
            if not silence.exists() or silence.stat().st_size < 1000:
                _silence_segment(pause_after, silence)
            files.append(silence)
    render_audio.last_usage = {
        "provider": provider,
        "model": model,
        "characters": synthesized_characters,
        "reused_characters": characters - synthesized_characters,
        "estimated_cost_usd": estimate_tts_cost(provider, synthesized_characters),
    }
    concat = folder / "_concat.txt"
    # All generated paths are under the project; quote for ffmpeg concat demuxer.
    concat.write_text("".join("file '" + str(f).replace("'", "'\\''") + "'\n" for f in files), encoding="utf-8")
    final = folder / "episode.mp3"
    temp = folder / "episode.tmp.mp3"
    try:
        subprocess.run(
            ["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", "-f", "concat", "-safe", "0", "-i", str(concat), "-codec:a", "libmp3lame", "-b:a", "128k", str(temp)],
            check=True, capture_output=True, text=True, timeout=1200,
        )
        result = subprocess.run(
            ["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "default=noprint_wrappers=1:nokey=1", str(temp)],
            check=True, capture_output=True, text=True, timeout=60,
        )
        duration = float(result.stdout.strip())
        validate_duration(duration)
        if temp.stat().st_size < 1000:
            raise RuntimeError("Invalid synthesized audio file")
        temp.replace(final)
        return final, duration
    finally:
        concat.unlink(missing_ok=True)
        temp.unlink(missing_ok=True)


render_audio.last_usage = {}

"""Speech synthesis worker. Runs in the TTS venv (kokoro-onnx / piper), started by the daemon on demand.

Protocol on stdin/stdout, one JSON object per line:
  {"text": "...", "voice": "kokoro:bm_george", "speed": 1.05, "out": "/path/file.wav"}  ->  {"ok": true}
It loads a model the first time it is needed and exits after 15 idle minutes to free memory.
"""
import json
import os
import select
import sys
import wave

DIR = os.path.expanduser("~/.local/share/voice-control/tts")
IDLE = 900
_kokoro = None
_piper = {}


def kokoro(text, voice, speed, out):
    global _kokoro
    import numpy as np
    if _kokoro is None:
        from kokoro_onnx import Kokoro
        _kokoro = Kokoro(os.path.join(DIR, "kokoro-v1.0.onnx"), os.path.join(DIR, "voices-v1.0.bin"))
    if "+" in voice:                       # a blend: "bm_fable*0.7+bm_lewis*0.3"
        style = None
        for part in voice.split("+"):
            name, _, weight = part.partition("*")
            v = _kokoro.get_voice_style(name.strip()) * float(weight or 1)
            style = v if style is None else style + v
        voice = style
    samples, rate = _kokoro.create(text, voice=voice, speed=speed, lang="en-gb")
    pcm = (np.clip(samples, -1, 1) * 32767).astype("<i2").tobytes()
    with wave.open(out, "wb") as w:
        w.setnchannels(1); w.setsampwidth(2); w.setframerate(rate); w.writeframes(pcm)


def piper(text, voice, speed, out):
    from piper import PiperVoice
    from piper.config import SynthesisConfig
    name = {"alan": "en_GB-alan-medium"}.get(voice, voice)
    if name not in _piper:
        _piper[name] = PiperVoice.load(os.path.join(DIR, name + ".onnx"))
    with wave.open(out, "wb") as w:
        _piper[name].synthesize_wav(text, w, syn_config=SynthesisConfig(length_scale=1 / max(0.5, speed)))


def main():
    while True:
        ready, _, _ = select.select([sys.stdin], [], [], IDLE)
        if not ready:
            return
        line = sys.stdin.readline()
        if not line:
            return
        try:
            req = json.loads(line)
            engine, _, voice = req["voice"].partition(":")
            tmp = req["out"] + ".part"
            (piper if engine == "piper" else kokoro)(req["text"], voice, float(req.get("speed", 1.0)), tmp)
            os.replace(tmp, req["out"])
            res = {"ok": True}
        except Exception as e:  # noqa: BLE001  keep serving after one bad request
            res = {"ok": False, "error": f"{type(e).__name__}: {e}"}
        sys.stdout.write(json.dumps(res) + "\n")
        sys.stdout.flush()


if __name__ == "__main__":
    main()

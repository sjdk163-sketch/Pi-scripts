"""Spraaksegmenten (start, eind, tekst) uit een video met faster-whisper.
Gebruik: venv-whisper/bin/python whisper_tijden.py <video> <uit.srt> [model]"""
import subprocess, sys, tempfile, os
from faster_whisper import WhisperModel

def tijd(s):
    ms = int(round(s * 1000))
    h, ms = divmod(ms, 3600000); m, ms = divmod(ms, 60000); s, ms = divmod(ms, 1000)
    return f"{h:02d}:{m:02d}:{s:02d},{ms:03d}"

def main(video, uit, model="base.en"):
    with tempfile.TemporaryDirectory() as tmp:
        wav = os.path.join(tmp, "a.wav")
        subprocess.run(["/usr/lib/jellyfin-ffmpeg/ffmpeg", "-v", "quiet", "-y", "-i", video, "-map", "0:a:0",
                        "-ac", "1", "-ar", "16000", wav], check=True)
        m = WhisperModel(model, device="cpu", compute_type="int8", cpu_threads=4)
        segs, _ = m.transcribe(wav, language="en", vad_filter=True, beam_size=1, condition_on_previous_text=False)
        with open(uit, "w", encoding="utf-8") as f:
            for i, s in enumerate(segs, 1):
                f.write(f"{i}\n{tijd(s.start)} --> {tijd(s.end)}\n{s.text.strip()}\n\n")

if __name__ == "__main__":
    main(*sys.argv[1:])

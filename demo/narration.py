"""Narration for the DIB-Watch demo video with Higgs Audio v2 (local voice model). Runs on a machine
with a GPU and the Higgs Audio code (see higgs_client.py).  Copy this file, script.json and higgs_client.py there, then:

  python narration.py list                 # stock reference voices available
  python narration.py audition a,b,c       # first two lines in each voice, scored
  python narration.py lines VOICE [takes]  # every line, several takes each, scored; writes picks.json

Nobody listens during the build, so each take is transcribed (faster-whisper on CPU) and scored against the script.
The takes with the fewest wrong words stay in; among those, a copied voice (see STYLES) keeps the takes whose pitch
is close to the voice that was chosen by ear and takes the quickest, and a stock voice takes the one closest to the
typical pace. out/keep.json ({"line": take}) pins a take that a person has already heard and liked."""
import json, os, re, sys, glob
os.environ.setdefault("PYTORCH_CUDA_ALLOC_CONF", "expandable_segments:True")
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
OUT = f"{HERE}/out"
PROMPTS = os.environ.get("HIGGS_HOME", "/cache/higgs-audio") + "/examples/voice_prompts"
CALM = ("Audio is recorded in a quiet studio, close to the microphone. A calm, clear narrator presents a product "
        "demonstration at an even, unhurried pace.")
LIVELY = ("Audio is recorded in a professional studio, close to the microphone. An engaging, confident narrator presents a "
          "product demonstration video. The delivery is warm, dynamic and expressive, with natural variation in pitch and "
          "pace, clear emphasis on key words and numbers, and energy that keeps the listener interested.")
DEFAULT = {"scene": CALM, "temp": 0.6, "seed": 3000, "pitch": None}
# dib_ref_a: a nine-second reference clip (wav + txt in the model's voice_prompts folder, not in git). Picked by ear on
# 2026-12-18 from voice_test.py samples; "pitch" is the median pitch (Hz) of the two takes that were liked.
STYLES = {"dib_ref_a": {"scene": LIVELY, "temp": 0.9, "seed": 5000, "pitch": 162}}
LINES = json.load(open(f"{HERE}/script.json"))
NUM = set("zero one two three four five six seven eight nine ten twenty thirty forty fifty sixty seventy eighty ninety hundred "
          "thousand million billion trillion point dollars percent and of a fifth sixth fifteen u s usa".split())
words = lambda t: [w for w in re.sub(r"[^a-z0-9' ]+", " ", t.lower().replace("-", " ").replace("dibwatch", "dib watch").replace("usaspending", "u s a spending")).split()]
plain = lambda t: [w for w in words(t) if w not in NUM and not any(ch.isdigit() for ch in w)]   # numbers are checked by eye in the log

def wer(ref, hyp):
    r, h = plain(ref), plain(hyp)
    d = list(range(len(h) + 1))
    for i in range(1, len(r) + 1):
        prev, d[0] = d[0], i
        for j in range(1, len(h) + 1):
            prev, d[j] = d[j], min(d[j] + 1, d[j - 1] + 1, prev + (r[i - 1] != h[j - 1]))
    return d[len(h)] / max(1, len(r))

def trim(w, sr=24000, floor=0.01, pad=0.12):
    import numpy as np
    idx = np.where(np.abs(w) > floor)[0]
    if not len(idx): return w
    return w[max(0, idx[0] - int(pad * sr)): min(len(w), idx[-1] + int(pad * sr))]

def movement(path):
    """Median pitch (Hz), pitch spread and 10th-90th percentile range (semitones), loudness spread (dB) over voiced frames."""
    import numpy as np, librosa
    y, sr = librosa.load(path, sr=16000)
    f0, voiced, _ = librosa.pyin(y, fmin=60, fmax=420, sr=sr, frame_length=1024)
    rms = librosa.feature.rms(y=y, frame_length=1024, hop_length=256)[0][: len(f0)]
    ok = voiced[: len(rms)] & ~np.isnan(f0[: len(rms)])
    v = f0[: len(rms)][ok]
    if len(v) < 20: return {"f0": 0, "st_sd": 0, "st_range": 0, "db_sd": 0, "voiced": 0}
    st = 12 * np.log2(v / np.median(v)); db = 20 * np.log10(rms[ok] + 1e-6)
    return {"f0": round(float(np.median(v))), "st_sd": round(float(st.std()), 2),
            "st_range": round(float(np.percentile(st, 90) - np.percentile(st, 10)), 2),
            "db_sd": round(float(db.std()), 2), "voiced": round(float(ok.mean()), 2)}

def choose(cand, pace, target):
    best = min(r["wer"] for r in cand); good = [r for r in cand if r["wer"] <= best + 0.02]
    if not target: return min(good, key=lambda r: abs(r["wps"] - pace))
    near = [r for r in good if abs(r.get("f0", 0) - target) <= 0.06 * target]
    return max(near, key=lambda r: r["wps"]) if near else min(good, key=lambda r: abs(r.get("f0", 0) - target))

def main():
    cmd = sys.argv[1]
    if cmd == "list":
        print(sorted(os.path.basename(p)[:-4] for p in glob.glob(f"{PROMPTS}/*.wav"))); return
    import numpy as np, soundfile as sf
    import higgs_client as H
    from faster_whisper import WhisperModel
    stt = WhisperModel("small.en", device="cpu", compute_type="int8", cpu_threads=8)
    hear = lambda path: " ".join(s.text.strip() for s in stt.transcribe(path, beam_size=5)[0])
    c = H.client(); os.makedirs(OUT, exist_ok=True)
    def say(voice, text, seed):
        st = {**DEFAULT, **STYLES.get(voice, {})}; SCENE = st["scene"]
        messages, audio_ids = H.G.prepare_generation_context(scene_prompt=SCENE, ref_audio=voice, ref_audio_in_system_message=False,
                                                             audio_tokenizer=c._audio_tokenizer, speaker_tags=["SPEAKER0"])
        messages.insert(0, H.Message(role="system", content=f"Generate audio following instruction.\n\n<|scene_desc_start|>\n{SCENE}\n<|scene_desc_end|>"))
        w = H.turns(c, messages, audio_ids, [text], st["temp"], seed)[0]
        return trim(np.asarray(w.detach().cpu().numpy() if hasattr(w, "detach") else w, dtype=np.float32))
    if cmd == "audition":
        for voice in sys.argv[2].split(","):
            for key in ("title", "src3"):
                w = say(voice, LINES[key], 3000); path = f"{OUT}/audition-{voice}-{key}.wav"; sf.write(path, w, 24000)
                heard = hear(path)
                print(f"{voice:16} {key:6} {len(w)/24000:5.1f}s  {len(words(LINES[key]))/(len(w)/24000):.2f} w/s  wer {wer(LINES[key], heard):.2f}  | {heard}", flush=True)
        return
    voice, takes = sys.argv[2], int(sys.argv[3]) if len(sys.argv) > 3 else 3
    only = sys.argv[4].split(",") if len(sys.argv) > 4 else list(LINES)
    rows = json.load(open(f"{OUT}/takes.json")) if os.path.exists(f"{OUT}/takes.json") else []
    rows = [r for r in rows if r["key"] not in only]
    st = {**DEFAULT, **STYLES.get(voice, {})}
    keep = json.load(open(f"{OUT}/keep.json")) if os.path.exists(f"{OUT}/keep.json") else {}
    for key in only:
        for k in ([keep[key]] if key in keep else range(takes)):
            path = f"{OUT}/{key}-t{k}.wav"
            if not (key in keep and os.path.exists(path)):
                sf.write(path, say(voice, LINES[key], st["seed"] + k + (100 if len(sys.argv) > 5 else 0)), 24000)
            heard = hear(path); dur = sf.info(path).duration
            rows.append({"key": key, "take": k, "dur": round(dur, 2), "wps": round(len(words(LINES[key])) / dur, 2), "wer": round(wer(LINES[key], heard), 3), "heard": heard, **movement(path)})
            print(f"{key:7} t{k} {dur:5.1f}s {rows[-1]['wps']:.2f} w/s wer {rows[-1]['wer']:.2f} f0 {rows[-1]['f0']} | {heard}", flush=True)
    json.dump(rows, open(f"{OUT}/takes.json", "w"), indent=1)
    pace = float(np.median([r["wps"] for r in rows]))
    picks = {}
    for key in LINES:
        cand = [r for r in rows if r["key"] == key]
        if not cand: continue
        best = choose(cand, pace, st["pitch"]); picks[key] = best
        w = sf.read(f"{OUT}/{key}-t{best['take']}.wav")[0].astype(np.float32); loud = w[np.abs(w) > 0.01]   # every line at the same level
        w *= min(0.09 / max(1e-6, float(np.sqrt((loud ** 2).mean()))), 0.95 / max(1e-6, float(np.abs(w).max())))
        sf.write(f"{OUT}/{key}.wav", w, 24000)
    timing = {}   # word start times in each chosen take, so the editor can cue the screen to the words
    for key in picks:
        segs, _ = stt.transcribe(f"{OUT}/{key}.wav", beam_size=5, word_timestamps=True)
        timing[key] = [[w.word.strip(), round(w.start, 2), round(w.end, 2)] for sg in segs for w in sg.words]
    json.dump({"voice": voice, "pace": pace, "picks": picks, "words": timing}, open(f"{OUT}/picks.json", "w"), indent=1)
    print("typical pace", round(pace, 2), "w/s; total", round(sum(p["dur"] for p in picks.values()), 1), "s; worst wer", max(p["wer"] for p in picks.values()))

if __name__ == "__main__": main()

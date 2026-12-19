"""Voice audition for the DIB-Watch narration: the same lines in several voice set-ups, so a person can pick by ear.
Runs in the og-voice higgs pod next to narration.py (see README). Usage: python voice_test.py [takes] [keys]

Each variant is (reference voice, direction to the model, temperature). Every take is transcribed and measured:
words wrong, pace, and how much the pitch and loudness move (a rough stand-in for "lively", since nobody listens
during the build). Among the takes that read the script correctly, the one whose pitch moves most is kept."""
import json, os, sys
HERE = os.path.dirname(os.path.abspath(__file__)); sys.path.insert(0, HERE)
import numpy as np, soundfile as sf
import narration as N

LIVELY = N.LIVELY
BRISK = ("Audio is recorded in a professional studio, close to the microphone. An upbeat, confident narrator presents a "
         "product demonstration video at a brisk, energetic pace, with expressive intonation and clear emphasis on key "
         "words and numbers.")
VARIANTS = {   # reference clips dib_ref_*.wav/.txt go in the model's voice_prompts folder
    "ref_a": ("dib_ref_a", LIVELY, 0.9),
    "ref_b": ("dib_ref_b", LIVELY, 0.9),
    "stock": ("en_man", LIVELY, 0.9),
    "ref_c": ("dib_ref_b", BRISK, 0.9),
}
OUT = f"{HERE}/out/test"


movement = N.movement


def main():
    takes = int(sys.argv[1]) if len(sys.argv) > 1 else 4
    keys = sys.argv[2].split(",") if len(sys.argv) > 2 else ["title", "conc"]
    only = sys.argv[3].split(",") if len(sys.argv) > 3 else list(VARIANTS)
    import higgs_client as H
    from faster_whisper import WhisperModel
    stt = WhisperModel("small.en", device="cpu", compute_type="int8", cpu_threads=8)
    hear = lambda path: " ".join(s.text.strip() for s in stt.transcribe(path, beam_size=5)[0])
    os.makedirs(OUT, exist_ok=True)
    rows = []
    for name, path in [(os.path.basename(p)[:-4], p) for p in sys.argv[4:]] if len(sys.argv) > 4 else []:   # yardsticks
        d = sf.info(path).duration; heard = hear(path)
        rows.append({"variant": "yardstick", "key": name, "dur": round(d, 2), "wps": round(len(N.words(heard)) / d, 2), "heard": heard, **movement(path)})
        print("yardstick", name, json.dumps({k: v for k, v in rows[-1].items() if k not in ("variant", "key", "heard")}), "|", heard[:80], flush=True)
    c = H.client()
    def say(voice, scene, temp, text, seed):
        messages, audio_ids = H.G.prepare_generation_context(scene_prompt=scene, ref_audio=voice, ref_audio_in_system_message=False,
                                                             audio_tokenizer=c._audio_tokenizer, speaker_tags=["SPEAKER0"])
        messages.insert(0, H.Message(role="system", content=f"Generate audio following instruction.\n\n<|scene_desc_start|>\n{scene}\n<|scene_desc_end|>"))
        w = H.turns(c, messages, audio_ids, [text], temp, seed)[0]
        return N.trim(np.asarray(w.detach().cpu().numpy() if hasattr(w, "detach") else w, dtype=np.float32))
    for var in only:
        voice, scene, temp = VARIANTS[var]
        for key in keys:
            for k in range(takes):
                w = say(voice, scene, temp, N.LINES[key], 5000 + k); path = f"{OUT}/{var}-{key}-t{k}.wav"; sf.write(path, w, 24000)
                heard = hear(path); dur = len(w) / 24000
                rows.append({"variant": var, "key": key, "take": k, "dur": round(dur, 2), "wps": round(len(N.words(N.LINES[key])) / dur, 2),
                             "wer": round(N.wer(N.LINES[key], heard), 3), "heard": heard, **movement(path)})
                r = rows[-1]; print(f"{var:6} {key:6} t{k} {dur:5.1f}s {r['wps']:.2f} w/s wer {r['wer']:.2f} f0 {r['f0']} sd {r['st_sd']} range {r['st_range']} db {r['db_sd']} | {heard[:150]}", flush=True)
    picks = {}
    for var in only:
        parts = []
        f0s = [r["f0"] for r in rows if r["variant"] == var and r["f0"]]; mid = float(np.median(f0s)) if f0s else 0
        for key in keys:
            cand = [r for r in rows if r["variant"] == var and r["key"] == key]
            best = min(r["wer"] for r in cand)
            good = [r for r in cand if r["wer"] <= best + 0.02 and abs(r["f0"] - mid) <= 0.15 * mid] or [r for r in cand if r["wer"] <= best + 0.02]
            p = max(good, key=lambda r: r["st_range"]); picks[f"{var}/{key}"] = p
            parts += [sf.read(f"{OUT}/{var}-{key}-t{p['take']}.wav")[0], np.zeros(int(0.5 * 24000))]
        sf.write(f"{OUT}/{var}.wav", np.concatenate(parts[:-1]), 24000)
    json.dump({"rows": rows, "picks": picks}, open(f"{OUT}/test-{'-'.join(only)}.json", "w"), indent=1)
    for k, p in picks.items(): print("pick", k, f"t{p['take']} wer {p['wer']} {p['wps']} w/s f0 {p['f0']} range {p['st_range']} st")

if __name__ == "__main__": main()

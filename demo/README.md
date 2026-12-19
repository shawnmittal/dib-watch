# Demo video

`dib-watch-demo.mp4` (2:21, 1080p) is built from three parts. Nothing here is hand-edited, so it can be rebuilt after
the app or the script changes.

1. **Narration:** `script.json` holds the eleven lines. `narration.py` renders them with Higgs Audio v2 on a
   machine with a GPU (about 24 GB of video memory, so a model server sharing that card has to stop for about ten
   minutes). Each line gets five takes; each take is transcribed, and among the takes that read
   the script correctly the one closest in pitch to the chosen voice wins. Output: `build/audio/*.wav` and
   `picks.json` with word timings. Voice: `dib_ref_a`, a nine-second reference clip that Higgs copies (settings in
   `STYLES` in `narration.py`; the clip itself is not in git, it sits in `build/refs/` and in the model's
   `voice_prompts` folder). It was picked by ear from the samples `voice_test.py` makes.
   The first cut used the stock `en_man` voice; that audio is kept in `build/audio-en_man/`.
2. **Footage:** `make_video.py cards` steps the title, sources and closing cards (`cards.html`) frame by frame;
   `make_video.py app` drives the live dashboard in headless Chromium in real time, cued to the narration's word
   timings (the question bar needs Qwen up). `make_video.py bg` makes the map image behind the cards.
3. **Edit:** `make_video.py plan` writes `build/frames.txt` and `build/edit.sh`; run `edit.sh` with ffmpeg, on
   another machine if the encode would slow down the one serving the dashboard.

None of this is in `requirements.txt`. The footage needs Playwright with Chromium (see `tools/clickthrough.py`). The
narration needs a GPU, the Higgs Audio v2 code from Boson AI (set `HIGGS_HOME` to the checkout) with PyTorch,
soundfile and faster-whisper, and your own reference clip for the voice. The edit needs ffmpeg. `build/` and the mp4
are not in git.

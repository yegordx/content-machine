# researcher — the library

Finds videos, filters them and builds the library the brain writes from. Two processes:
`python -m researcher run` (collection, cheap) and `python -m researcher analyze` (analysis, heavy).

The funnel (each step is a status of an `exemplar`):

1. **collect** (`collect.py`, `sources/scrapecreators.py`) — radar phrases (`seed.yaml`), hashtags, sounds,
   competitors' feeds, brain requests, your links; a daily budget split by source groups.
2. **prefilter** (`prefilter.py`) — by metadata: duration, views, language, blacklists, AI labels (→ a signal, not a
   donor), school topics.
3. **queue** (`queue.py`) — the most promising first; your links jump the queue.
4. **download** (`download.py`) — the provider's link or yt-dlp.
5. **local analysis** (`analyze.py`) — faces (YuNet/SFace), pose and people (MediaPipe), cuts, camera motion and
   jerks, sharpness, light, rotation; duplicates by perceptual hashes (`dedup.py`).
6. **meaning** (`semantics.py`) — Gemini on 3 frames for every video, on the whole video for the promising ones:
   age, outfit level, setting, audio kind, beauty filter …
7. **fitness** (`producibility.py`) — the video against the `needs` of the recipes and generators in `knowledge/`.
8. **shots** (`shots.py`) — library videos are cut into shots (bounds by cuts and calm windows), described by Gemini
   and embedded; shots fit for the video model become story donors.
9. **creative breakdowns** (`creative.py`, `competitors.py`) — breakout videos of other authors (spikes over the
   author's median): structure, hook, why it worked, matched to `knowledge/formats/`.

Also: sound trends (`trends.py`), your links and replies (`owner.py`), `/find` and `/source` requests
(`requests.py`), the funnel report (`report.py`). Prompts — `knowledge/prompts/exemplar_*.md`,
`creative_breakdown.md`, `shot_describe.md`. Numbers — `knowledge/settings.yaml` → `researcher`, `director`.

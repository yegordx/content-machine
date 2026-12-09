# brain — what to make

`python -m brain run`: the posting plan once a day, repeats (and, if switched on, story ideas) on a schedule, the
dispatcher every few minutes.

| File | What |
|---|---|
| `plan.py` | slots two days ahead from the accounts' quota; the exact time inside a posting window and the owner's hours |
| `repeat.py` | **the main path**: picks a library video the character can repeat (look compatibility, channel language or no words, no on-screen text, no mirror, upright, with sound, never used), makes an approved idea for an open slot — no idea card |
| `ideas.py` | *(story experiment, `director.remake.ideas`)* picks a source (a breakout breakdown, your link, or the character's life + a proven mechanic), runs the scriptwriter and the critic, makes the idea and sends the card; edits by your reply |
| `donors.py` | 15–20 candidate donor videos: hard filters (one adult woman, shots fit for the video model, a compatible look, not used in 30 days), then closeness to the concept |
| `script.py` | the scriptwriter (`knowledge/prompts/remake_script.md` + the instructions in `DIGEST`): picks one donor and writes the video |
| `critic.py` | 8 yes/no questions (`knowledge/prompts/script_critic.md`); one return for a rewrite, then the idea is dropped |
| `dress.py` | the channel's dress code; softer for an account's first posts |
| `dispatcher.py` | an approved idea → a job in the nearest free slot (one live job per idea): a repeat → `video_by_example`, a story → `story_one_donor` |

A repeat spends money only after your 👍 on the **frame card** (≈ $0.05 spent by then); the finished video is a
second card. Settings: `knowledge/settings.yaml` → `brain.repeat` (`enabled`, `per_day`, `languages`).

The story experiment has an idea card instead: the original video, the donor frame, the script (shots, on-screen
texts, outfit, makeup, hooks, caption, sound), the critic's verdict and the price estimate.

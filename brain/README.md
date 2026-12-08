# brain — ideas before money

`python -m brain run`: the posting plan once a day, ideas on a schedule, the dispatcher every few minutes.

| File | What |
|---|---|
| `plan.py` | slots two days ahead from the accounts' quota; the exact time inside a posting window and the owner's hours |
| `ideas.py` | picks a source (a breakout breakdown, your link, or the character's life + a proven mechanic), runs the scriptwriter and the critic, makes the idea and sends the card; edits by your reply |
| `donors.py` | 15–20 candidate donor videos: hard filters (one adult woman, shots fit for the video model, a compatible look, not used in 30 days), then closeness to the concept |
| `script.py` | the scriptwriter (`knowledge/prompts/remake_script.md` + the instructions in `DIGEST`): picks one donor and writes the video |
| `critic.py` | 8 yes/no questions (`knowledge/prompts/script_critic.md`); one return for a rewrite, then the idea is dropped |
| `dress.py` | the channel's dress code; softer for an account's first posts |
| `dispatcher.py` | 👍 on an idea → a `story_one_donor` job in the nearest free slot (one live job per idea) |

The idea card: the original video, the donor frame, the script (shots, on-screen texts, outfit, makeup, hooks,
caption, sound), the critic's verdict and the price estimate. Nothing is paid before your 👍
(`knowledge/settings.yaml` → `brain.ideas.auto_approve: false`).

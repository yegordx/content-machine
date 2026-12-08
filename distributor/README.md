# distributor — ready to post

`python -m distributor run`. Posting is **manual** (no platform API, no auto-posting): the machine prepares
everything and reminds you.

- `package.py` — a folder per post in `storage/`, named by the posting time: `01.mp4`, `caption.txt`,
  `hashtags.txt`, `sound.txt` (the donor's sound link and start second), `text_on_screen.txt`, `post.txt` (a
  checklist with the AI label), `reels.txt` (the same for Instagram Reels); `plan.txt` for the day.
- `worker.py` — the notice with ⛔ "Do not post", reminders in the window, "the window closes", back to stock when
  missed; finds the post in your feed by caption, time and duration (or `/posted <link>`); `package-job` packs an
  approved test video by command.

# TikTok Sans — the font of the on-screen text in videos

- Source: Google Fonts, `ofl/tiktoksans` (https://github.com/google/fonts/tree/main/ofl/tiktoksans); the font project —
  https://github.com/tiktok/TikTokSans.
- License: SIL Open Font License 1.1 (`OFL.txt` next to this file). No Reserved Font Name. Text set with the font in a
  video is not restricted by the license; the font file itself is not sold separately.
- `TikTokSans[opsz,slnt,wdth,wght].ttf` — the variable font as downloaded. Its default instance is Light (wght 300) —
  ffmpeg takes exactly that one, so a static instance is made for the montage.
- `TikTokSans-Bold.ttf` — the instance wght 700, opsz 36, wdth 100, slnt 0 (fontTools `varLib.instancer`); a derivative
  under the OFL, distributed under the same license.

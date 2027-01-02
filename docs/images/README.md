# README images

| File | What it shows |
|---|---|
| `chat.webp`, `home.webp`, `avatars.webp`, `voice.webp`, `history.webp`, `settings.webp` | Screenshots of the real app |
| `social-preview.png` | The repository's link preview (GitHub → Settings → Social preview); the app's own is `frontend/app/opengraph-image.png` |
| `lipsync-demo.gif`, `moving-avatar-demo.mp4` | A moving avatar speaking a sentence, without and with sound |

Everything here is real output: the screenshots are of the app running against
a real backend, and the lip-sync frames are unedited output of this
repository's MuseTalk pipeline. Please keep it that way — a mock-up in the
README is a promise the software has to keep.

## Whose face

Only publish a face you have the right to publish. The screenshots use the
*Mona Lisa* (public domain). The lip-sync demo shows nobody: the
presenter and her clip were generated with FLUX.2 and LTX-2.5.
MuseTalk is trained on photographs, so a painting makes a poor lip-sync demo
even though it works fine as an avatar.

## Retaking the screenshots

With the app running (see the main README's Quick Start):

```bash
mkdir -p /tmp/shots && cd /tmp/shots && npm init -y >/dev/null && npm i playwright-core
cd -                       # back to the repository root
NODE_PATH=/tmp/shots/node_modules PHOTO=/path/to/portrait.jpg node docs/images/capture.mjs

# PNG → WebP at README size
for f in docs/images/raw/*.png; do
  ffmpeg -y -v error -i "$f" -vf scale=1600:-1 -c:v libwebp -quality 88 \
    "docs/images/$(basename "${f%.png}").webp"
done
rm -r docs/images/raw
```

The script signs in as a demo account (created on first run), uploads the
portrait, holds a two-turn conversation and captures each screen once the
notification toasts have cleared. `BASE`, `API`, `CHROME` and `AVATAR_NAME`
are overridable.

## Remaking the lip-sync demo

Give an avatar its two clips (main README, "Moving Avatars"), have the real
engine speak a sentence over them (`AVATAR_ENGINE=musetalk`; seconds on a GPU, about
half an hour on a CPU), and turn the resulting `clip.mp4` into both files:

```bash
ffmpeg -y -i clip.mp4 -c copy -movflags +faststart docs/images/moving-avatar-demo.mp4
ffmpeg -y -i clip.mp4 -filter_complex \
  "hqdn3d=2:2:6:6,fps=12.5,scale=360:-2:flags=lanczos,split[s0][s1];[s0]palettegen=max_colors=128:stats_mode=diff[p];[s1][p]paletteuse=dither=bayer:bayer_scale=5:diff_mode=rectangle" \
  -loop 0 docs/images/lipsync-demo.gif
```

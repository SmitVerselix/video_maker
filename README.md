# VOIDRUSH Video Maker

Paste a Hindi voiceover script → get a finished YouTube Short (or long video) plus the title, description, hashtags, tags, pinned comment, thumbnail and Instagram caption to post it with. Runs locally, free services only. See [PLAN.md](PLAN.md) for the full design.

**Status:** All 8 phases done. A script becomes a 1080×1920 Short or a 1920×1080 long video: Hindi voiceover, scenes with free photos, animated motion graphics and your own media (planned by Gemini), word-by-word highlighted captions (Devanagari or Roman Hinglish), original background music and sound effects made in code, VOIDRUSH branding (intro, end card, watermark, progress bar), plus a posting kit: 3 titles, description, hashtags, tags, pinned comment, Instagram caption, thumbnail and a YouTube Studio checklist.

## Make a Short

Run `./run.sh` (Windows: `run.bat`). The app opens at http://127.0.0.1:8000:

1. **Generate**: choose **Short (9:16)** or **Long video (16:9)**, paste the script, pick voice, caption style (हिंदी / Hinglish) and title language, optionally add your own clips or images, then click **Generate video**. Progress updates live. Rendering uses several CPU cores at once (see *Speed* below).
2. The **video page** opens with the player, **⬇ Video** / **⬇ Thumbnail** downloads, every posting field with a **Copy** button, and the YouTube Studio checklist. Tick **I've posted this on YouTube** when done.
3. **Library**: every video with its thumbnail. Filter by *Not posted* / *Posted*, search titles, **Make again** or **Delete**.
4. **Settings**: API keys and defaults (voice, caption style, title language).

## Make a Stickman video

The **Stickman** tab (next to Generate) makes the same kind of video, but every scene is an animated stick-figure cartoon instead of photos and motion graphics. The same character acts out the story: Gemini picks a pose for each scene (waving, pointing, thinking, celebrating, running, sitting at a desk, holding a trophy up…), a facial expression, up to two props (a phone, money, a trophy, a question mark in a thought bubble…), sometimes a friend or a cheering crowd, and a big highlighted label for key numbers. Without Gemini a simple varied plan is used.

The drawings are made in code on your computer: free, no extra keys, no waiting on an image service, and about as fast as a normal Short. Voice, captions, music, sound effects, branding, the posting kit, the Library, YouTube posting and **Make again** work as usual. Your own clips and images aren't used on this tab.

**Screenplays, in any format.** Besides a normal voiceover, the Stickman tab understands scripts with scenes, actions, a narrator and characters talking, however they're written: `Scene 1: …` headings, `Rahul: …` or `Rahul - …` lines, `[actions in brackets]`, `(parentheticals)`, `Narrator:` / `सूत्रधार:`, `Text:` lines, emojis, Hindi, Hinglish or English. For example:

```
Scene 1: Stickman is sleeping peacefully.
🎙️ Narrator: "Every morning, Stickman promises to wake up early!"
Scene 2: Alarm rings loudly.
Stickman: "Just 5 more minutes..."
Scene 3: His alarm clock grows legs and starts chasing him!
Stickman: "BRO! WHY IS MY ALARM ANGRY?!"
Text: "Never disrespect your alarm! 😂"
```

Gemini reads the script (a rule-based reader takes over without it) into scenes: the **directions** are drawn, never spoken (sleeping in bed, an alarm ringing, throwing it, the alarm running after him on little legs…); the **spoken lines** are voiced, each character in their own voice (the narrator keeps your chosen voice; English scripts use Indian English voices; objects sound higher), and whoever speaks moves their mouth; **`Text:`** lines appear as big on-screen text. Each scene lasts as long as its lines. A person who talks or is named in a scene appears next to the hero, and every character keeps a look (hair, cap or glasses).

**Backgrounds.** Every scene is set somewhere: a bedroom, living room, kitchen, office, classroom, shop, creator studio, stage, street, park or beach, by day, in the evening or at night, or plain paper for abstract points. Gemini picks the place from the directions and from what the characters say ("wake up" is the bedroom, an exam is the classroom), and keeps it until the story moves on. The backgrounds are painted in code in soft colours, and the figures get white faces and a thin white edge, so they always stand out. `screenplay.json` in the output folder shows how the script was read, the voices and the timing.

From the command line: `.venv/bin/python -m app.make --file script.txt --style stickman` (works with `--format long` too).

### Command line (optional)

```bash
.venv/bin/python -m app.make --file samples/day01_mrbeast.txt
.venv/bin/python -m app.make --file script.txt --captions roman --media my_clip.mp4 photo.jpg
.venv/bin/python -m app.make --file samples/long_creators.txt --format long
```

Videos made from the command line show up in the Library the next time the app starts.

| Option | Meaning |
|---|---|
| `--captions devanagari` / `roman` | Captions as written, or Roman Hinglish ("kaise bana?") |
| `--media FILE ...` | Your own images/clips; each goes into the scene it fits best |
| `--voice` | `hi-IN-MadhurNeural` (default) or `hi-IN-SwaraNeural` |
| `--style cinematic` / `stickman` | Photos + motion graphics, or animated stick-figure cartoons (same as the Stickman tab) |
| `--format short` / `long` | 1080×1920 Short, or 1920×1080 video with subtitles, `captions.srt` and chapters |
| `--post-language hinglish` / `hindi` / `mixed` | Language of the title, description, comment, Instagram caption and thumbnail |
| `--no-intro`, `--no-outro`, `--no-music`, `--no-sfx`, `--no-watermark`, `--no-progress` | Leave out that element for this video |

Defaults for all of these, plus colours, caption style, music/SFX levels and the FOLLOW button text, live in [assets/brand/theme.json](assets/brand/theme.json). To use your own logo, save a transparent PNG as `assets/brand/logo.png`.

Each output folder has `video.mp4`, `thumbnail.jpg` and `posting.md` (everything to copy into YouTube and Instagram, plus a Studio checklist). `scenes.json` shows which visual each scene got and why; `meta.json` has timings and sources. Always read the titles and description before posting: the tool blocks made-up numbers, but you're the final check.

The video and its working files (voice, word timings, captions) go to `output/videos/<timestamp>/`.

## Install

You need **Python 3.11+** and an internet connection. Nothing else: FFmpeg and the Hindi text libraries come with the Python packages.

**macOS / Linux**
```bash
git clone <repo-url> video_maker && cd video_maker
./setup.sh
./run.sh            # opens http://127.0.0.1:8000
```

**Windows**
```powershell
git clone <repo-url> video_maker; cd video_maker
.\setup.ps1         # or double-click setup.bat
.\run.ps1           # or double-click run.bat
```

Setup creates `.venv`, installs packages, creates `.env` (asks for API keys; press Enter to skip and add them later on the Settings page) and runs the health check.

## Useful commands

| Command | What it does |
|---|---|
| `.venv/bin/python -m app.doctor` | Check this machine is ready (`--online` also tests the Hindi voice) |
| `.venv/bin/python scripts/check_hindi_text.py` | Writes `output/checks/hindi_text.png`, comparing broken vs correct Hindi rendering |
| `.venv/bin/python scripts/check_tts.py [voice]` | Generates a Hindi voiceover and prints each word's timing |
| `.venv/bin/python -m pytest` | Offline tests |
| `.venv/bin/python -m pytest -m online -o addopts=""` | Tests that call Edge TTS |

On Windows use `.venv\Scripts\python.exe` instead of `.venv/bin/python`.

## API keys (free)

Add or change keys any time on the **Settings** page (`./run.sh`, then http://127.0.0.1:8000/settings): paste, **Save**, **Test keys**. Changes apply immediately with no restart. Keys are saved to `.env` on your computer (owner-only, git-ignored) and are never shown in full again.

| Key | Get it at |
|---|---|
| `GEMINI_API_KEY` (recommended) | https://aistudio.google.com/apikey |
| `PEXELS_API_KEY` (optional) | https://www.pexels.com/api/ (new keys paused as of Dec 2026) |
| `PIXABAY_API_KEY` (optional) | https://pixabay.com/api/docs/ |
| `POLLINATIONS_API_KEY` (optional) | https://enter.pollinations.ai. Only needed for AI images (off by default) |

Free photos come from Openverse and need no key.

Without keys everything still works: visuals are planned offline using free photos and motion graphics. Check your keys with `.venv/bin/python -m app.doctor --online`.


## Fonts

`assets/fonts/` bundles **Poppins** (Latin + Devanagari) under the SIL Open Font License ([OFL-Poppins.txt](assets/fonts/OFL-Poppins.txt)) and Google's **Material Icons** under Apache 2.0 ([LICENSE-MaterialIcons.txt](assets/fonts/LICENSE-MaterialIcons.txt)).

`python scripts/preview_graphics.py` writes a preview of all motion-graphic templates to `output/checks/graphics.png`.

## Post & schedule on YouTube

1. Create a Google OAuth client once: follow [docs/youtube-setup.md](docs/youtube-setup.md) (5–10 minutes, free).
2. **Settings → YouTube**: upload the client JSON, click **Connect YouTube**, and your channel appears.
3. On a finished video click **▶ Post to YouTube**: pick or edit the title, description and tags, choose **Post now**
   (Public / Unlisted / Private) or **Schedule** (your computer's timezone; YouTube publishes it even if this computer
   is off), answer *Made for kids* and *AI disclosure*, and upload. The thumbnail and (for long videos) Hindi subtitles
   are added automatically.
4. The video page and Library show the upload progress, the YouTube link, *Scheduled for …* / *Live*, and views,
   likes and comments. If a step fails (e.g. thumbnail on an unverified channel), **Retry** continues without
   uploading the video again.

## Getting relevant visuals

- **Real photos of the creators** in your script are added automatically when a free (CC0 / public-domain) photo exists on Wikimedia Commons, e.g. PewDiePie, Kai Cenat, IShowSpeed, Sidemen. Each photo is used at most twice per video. No credit line is needed.
- **Your own clips**: add them on the Generate page (or `--media`). One clip can serve several scenes, and each scene shows a *different moment* of it. Name files after the creator (`mrbeast-challenge.mp4`) so they land on the right scenes. Only use clips you have permission to use.

## Speed

Frames are drawn in several processes at once (about one per CPU core, max 6) and joined without re-encoding. Measured on a 6-core Intel i5 with other apps open: a 60-second Short renders in ~76 s instead of ~130 s single-process, and a 5½-minute long video takes roughly 2× its length. Set **Render speed** on the Settings page to choose the number yourself; `1` turns it off (useful if the computer gets hot). If the parallel path ever fails, the video is rendered in a single process instead.

## Troubleshooting

| Problem | What to do |
|---|---|
| "The voice service didn't respond" | Edge TTS needs internet. It retries 3 times automatically; check your connection and click **Try again**. |
| "Only N GB free on this disk" | Delete old videos from the **Library** (each Short is ~10 MB, long videos more) or free up space. |
| Visuals look generic / titles written offline | Add or test your Gemini key on **Settings → Test keys**. If Gemini was just busy, click **↻ Regenerate titles & thumbnail** on the video page (no re-render needed). |
| Hindi text looks broken | Run `.venv/bin/python scripts/check_hindi_text.py` and open `output/checks/hindi_text.png`. The green rows must look right. |
| Anything else | **Status** page → *Test online services*, or `.venv/bin/python -m app.doctor --online`. |

## Development

```bash
.venv/bin/python -m pip install -r requirements-dev.txt
.venv/bin/python -m pytest                          # offline tests
.venv/bin/python -m pytest -m online -o addopts=""  # tests that call Edge TTS
```

[docs/github-ci-workflow.yml](docs/github-ci-workflow.yml) is a GitHub Actions workflow that runs the setup script and the offline tests on Windows, macOS and Linux. To turn it on, create `.github/workflows/ci.yml` on github.com with its contents (pushing workflow files needs a token with the `workflow` scope).

# TubeFlow

A modern all-in-one video and music downloader built with Flask, yt-dlp and FFmpeg.

**Supported sites:** YouTube, TikTok, Instagram, Facebook, Snapchat, X / Twitter, Reddit, Vimeo, SoundCloud, Pinterest, Twitch and Dailymotion.

**Features**

- Video in 360p / 480p / 720p / 1080p / Best (MP4, H.264 + AAC when available)
- Audio as MP3, M4A, WAV, FLAC or Opus, with optional cover art (MP3 / M4A)
- Automatic site detection and a link preview (title, thumbnail, duration)
- Live progress, then a **Save file** button so the file lands on *your* device (works when hosted, not only locally)
- Multi-item posts (e.g. Instagram carousels) are bundled into one ZIP

> Only download content you own or have permission to save. Respect each site's terms and creators' rights.

## Run locally

```bash
pip install -r requirements.txt
# FFmpeg must be installed and on your PATH
python app.py          # http://localhost:10000
```

## Run with Docker

```bash
docker build -t tubeflow .
docker run -p 10000:10000 tubeflow
```

## Private or login-only posts (cookies)

Public posts work without any setup. Instagram, Facebook and Snapchat often require a
login, and YouTube may ask hosted servers to "confirm you're not a bot". For those, give
yt-dlp a cookies file:

1. Log in to the site in your browser and export cookies in **Netscape format**
   (a "cookies.txt" browser extension does this). Use a throwaway account if you can.
2. Set `COOKIES_FILE` to the file's path.
   - On Render: add it under **Environment > Secret Files** (it appears at
     `/etc/secrets/cookies.txt`) and set `COOKIES_FILE=/etc/secrets/cookies.txt`.
3. Running on your own computer? You can instead set `COOKIES_FROM_BROWSER=chrome`
   (or `firefox`, `edge`, ...).

Treat the cookies file like a password and never commit it to Git.

## Settings (environment variables)

| Variable | Default | Purpose |
| --- | --- | --- |
| `PORT` | `10000` | Port to listen on |
| `DOWNLOAD_DIR` | system temp folder | Where temporary files are kept |
| `COOKIES_FILE` | none | Netscape cookies file (see above) |
| `COOKIES_FROM_BROWSER` | none | Read cookies from a local browser |
| `MAX_ACTIVE_JOBS` | `2` | Downloads allowed at the same time |
| `JOB_TTL_SECONDS` | `1800` | How long finished files stay available |

## Adding another site

yt-dlp supports many more sites. Add an entry to `PLATFORMS` in `app.py`
(name, Font Awesome icon, and domains) and it appears in the UI automatically.

## Keep yt-dlp up to date

Sites change often. If downloads suddenly fail, rebuild with the latest yt-dlp
(`pip install -U yt-dlp`) before debugging anything else.

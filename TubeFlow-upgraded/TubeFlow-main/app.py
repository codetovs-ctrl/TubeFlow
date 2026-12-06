import os
import re
import shutil
import tempfile
import threading
import time
import uuid
import zipfile
from pathlib import Path
from urllib.parse import urlparse

import yt_dlp
from flask import Flask, abort, jsonify, render_template, request, send_file

app = Flask(__name__)

# ---------------------------------------------------------------------------
# Configuration (all optional, set as environment variables)
# ---------------------------------------------------------------------------
# DOWNLOAD_DIR          where temporary job folders are created
# COOKIES_FILE          path to a Netscape-format cookies.txt (needed for many
#                       Instagram / Facebook / Snapchat links and for YouTube
#                       when it asks "confirm you're not a bot")
# COOKIES_FROM_BROWSER  e.g. "chrome" or "firefox" (only useful when running
#                       on your own computer, not on a hosted server)
# MAX_ACTIVE_JOBS       how many downloads may run at the same time
# JOB_TTL_SECONDS       how long finished files stay available for saving
DOWNLOAD_DIR = Path(
    os.environ.get("DOWNLOAD_DIR")
    or Path(tempfile.gettempdir()) / "tubeflow-downloads"
)
DOWNLOAD_DIR.mkdir(parents=True, exist_ok=True)

MAX_ACTIVE_JOBS = int(os.environ.get("MAX_ACTIVE_JOBS", "2"))
JOB_TTL_SECONDS = int(os.environ.get("JOB_TTL_SECONDS", "1800"))
MAX_URL_LENGTH = 2048

# ---------------------------------------------------------------------------
# Supported platforms
# ---------------------------------------------------------------------------
# Only links on these domains are accepted. This keeps the server from being
# used to fetch arbitrary addresses. To add a site that yt-dlp supports, add
# an entry here (the icon is a Font Awesome class).
PLATFORMS = [
    {"id": "youtube", "name": "YouTube", "icon": "fa-brands fa-youtube",
     "domains": ["youtube.com", "youtu.be", "youtube-nocookie.com"]},
    {"id": "tiktok", "name": "TikTok", "icon": "fa-brands fa-tiktok",
     "domains": ["tiktok.com"]},
    {"id": "instagram", "name": "Instagram", "icon": "fa-brands fa-instagram",
     "domains": ["instagram.com", "instagr.am"]},
    {"id": "facebook", "name": "Facebook", "icon": "fa-brands fa-facebook",
     "domains": ["facebook.com", "fb.watch", "fb.com"]},
    {"id": "snapchat", "name": "Snapchat", "icon": "fa-brands fa-snapchat",
     "domains": ["snapchat.com"]},
    {"id": "twitter", "name": "X / Twitter", "icon": "fa-brands fa-x-twitter",
     "domains": ["twitter.com", "x.com"]},
    {"id": "reddit", "name": "Reddit", "icon": "fa-brands fa-reddit-alien",
     "domains": ["reddit.com", "redd.it"]},
    {"id": "vimeo", "name": "Vimeo", "icon": "fa-brands fa-vimeo-v",
     "domains": ["vimeo.com"]},
    {"id": "soundcloud", "name": "SoundCloud", "icon": "fa-brands fa-soundcloud",
     "domains": ["soundcloud.com"]},
    {"id": "pinterest", "name": "Pinterest", "icon": "fa-brands fa-pinterest",
     "domains": ["pinterest.com", "pin.it"]},
    {"id": "twitch", "name": "Twitch", "icon": "fa-brands fa-twitch",
     "domains": ["twitch.tv"]},
    {"id": "dailymotion", "name": "Dailymotion", "icon": "fa-solid fa-circle-play",
     "domains": ["dailymotion.com", "dai.ly"]},
]

VIDEO_QUALITIES = (360, 480, 720, 1080)
AUDIO_FORMATS = ("mp3", "m4a", "wav", "flac", "opus")
LOSSY_AUDIO = ("mp3", "m4a", "opus")
EMBEDDABLE_AUDIO = ("mp3", "m4a")  # formats that reliably accept cover art

AUDIO_EXTS = {".mp3", ".m4a", ".wav", ".flac", ".opus", ".ogg", ".aac"}
VIDEO_EXTS = {".mp4", ".mkv", ".webm", ".mov", ".m4v"}
IMAGE_EXTS = {".jpg", ".jpeg", ".png", ".webp"}  # photo posts / carousels


def detect_platform(url):
    """Return the matching platform dict, or None if the URL is not allowed."""
    if not url or len(url) > MAX_URL_LENGTH:
        return None
    try:
        parsed = urlparse(url)
        host = (parsed.hostname or "").lower()
    except ValueError:
        return None

    if parsed.scheme not in ("http", "https") or not host:
        return None

    for platform in PLATFORMS:
        for domain in platform["domains"]:
            if host == domain or host.endswith("." + domain):
                return platform
    return None


# ---------------------------------------------------------------------------
# Cookies (optional)
# ---------------------------------------------------------------------------
def _prepare_cookie_file():
    source = os.environ.get("COOKIES_FILE", "").strip()
    if not source:
        return None

    source_path = Path(source)
    if not source_path.is_file():
        print(f"[tubeflow] COOKIES_FILE not found: {source}", flush=True)
        return None

    # yt-dlp writes back to its cookie file, and secret-file mounts (for
    # example on Render) are read-only, so work from a writable copy.
    copy_path = Path(tempfile.gettempdir()) / "tubeflow-cookies.txt"
    shutil.copyfile(source_path, copy_path)
    return str(copy_path)


COOKIE_FILE = _prepare_cookie_file()
COOKIES_FROM_BROWSER = os.environ.get("COOKIES_FROM_BROWSER", "").strip().lower()


def base_options():
    options = {
        "noplaylist": True,
        "noprogress": True,
        "retries": 5,
        "fragment_retries": 5,
        "socket_timeout": 20,
    }
    if COOKIE_FILE:
        options["cookiefile"] = COOKIE_FILE
    elif COOKIES_FROM_BROWSER:
        options["cookiesfrombrowser"] = (COOKIES_FROM_BROWSER,)
    return options


# ---------------------------------------------------------------------------
# Friendly error messages
# ---------------------------------------------------------------------------
ANSI_RE = re.compile(r"\x1b\[[0-9;]*m")


def friendly_error(exc):
    text = ANSI_RE.sub("", str(exc)).strip()
    text = re.sub(r"^ERROR:\s*", "", text)
    low = text.lower()

    if "confirm you" in low and "not a bot" in low:
        return (
            "YouTube is asking this server to sign in (common on cloud hosts). "
            "Add a cookies file to fix it - see the README."
        )
    if any(k in low for k in (
        "login required", "log in", "login", "sign in", "private",
        "requires authentication", "empty media response",
        "restricted video", "cookies",
    )):
        return (
            "This post is private or needs a login. Public posts usually work; "
            "for others add a cookies file - see the README."
        )
    if "unsupported url" in low:
        return "That link doesn't point to a video or audio post I can download."
    if "429" in low or "too many requests" in low or ("rate" in low and "limit" in low):
        return "The site is rate-limiting this server. Wait a few minutes and try again."
    if "geo" in low or "not available in your country" in low:
        return "This content isn't available from the server's region."
    if "ffmpeg" in low and ("not found" in low or "not installed" in low):
        return "FFmpeg is required for this option but wasn't found on the server."
    if "requested format is not available" in low:
        return "That quality isn't available for this link. Try a different quality."
    if "video unavailable" in low or "has been removed" in low or "does not exist" in low:
        return "This content is unavailable or has been removed."

    return text[:300] or "Something went wrong while downloading."


# ---------------------------------------------------------------------------
# Jobs
# ---------------------------------------------------------------------------
jobs = {}
jobs_lock = threading.Lock()


def public_job(job):
    ready = bool(job.get("path")) and not job["running"] and not job["error"]
    return {
        "id": job["id"],
        "running": job["running"],
        "status": job["status"],
        "progress": job["progress"],
        "speed": job["speed"],
        "eta": job["eta"],
        "filename": job["filename"],
        "error": job["error"],
        "ready": ready,
        "download_url": f"/api/file/{job['id']}" if ready else "",
    }


def update_job(job_id, **values):
    with jobs_lock:
        job = jobs.get(job_id)
        if job:
            job.update(values)


def cleanup_jobs():
    """Delete finished jobs (and their files) that are past the TTL."""
    now = time.time()
    with jobs_lock:
        expired = [
            job_id for job_id, job in jobs.items()
            if not job["running"] and now - job["created"] > JOB_TTL_SECONDS
        ]
        for job_id in expired:
            jobs.pop(job_id, None)
    for job_id in expired:
        shutil.rmtree(DOWNLOAD_DIR / job_id, ignore_errors=True)


def clear_leftovers():
    """Remove job folders left behind by a previous run."""
    for child in DOWNLOAD_DIR.iterdir():
        if child.is_dir():
            shutil.rmtree(child, ignore_errors=True)


clear_leftovers()


def make_progress_hook(job_id, mode):
    def hook(data):
        status = data.get("status")

        if status == "downloading":
            total = data.get("total_bytes") or data.get("total_bytes_estimate") or 0
            done = data.get("downloaded_bytes") or 0
            if total:
                percent = done / total * 100
            elif data.get("fragment_count"):
                percent = (data.get("fragment_index") or 0) / data["fragment_count"] * 100
            else:
                percent = 0

            speed = data.get("speed")
            eta = data.get("eta")

            with jobs_lock:
                job = jobs.get(job_id)
                if not job:
                    return
                # Video and audio are fetched as separate streams, so keep the
                # bar moving forward only and reserve the last 5% for merging.
                scaled = round(min(percent, 100) * 0.95, 1)
                job.update(
                    status="Downloading audio..." if mode == "audio"
                    else "Downloading video...",
                    progress=max(job["progress"], scaled),
                    speed=f"{speed / 1024 / 1024:.2f} MB/s" if speed else "",
                    eta=f"{int(eta)}s" if eta else "",
                    filename=Path(data.get("filename", "")).name,
                )

        elif status == "finished":
            with jobs_lock:
                job = jobs.get(job_id)
                if not job:
                    return
                job.update(
                    status="Converting audio..." if mode == "audio"
                    else "Processing video...",
                    progress=max(job["progress"], 96),
                    speed="",
                    eta="",
                )

    return hook


def build_options(job_dir, job_id, mode, quality, audio_format, thumbnail):
    options = base_options()
    options["outtmpl"] = str(job_dir / "%(title).120B.%(ext)s")
    options["progress_hooks"] = [make_progress_hook(job_id, mode)]

    if mode == "audio":
        options["format"] = "bestaudio/best"

        codec_options = {"key": "FFmpegExtractAudio", "preferredcodec": audio_format}
        if audio_format in LOSSY_AUDIO:
            codec_options["preferredquality"] = "192"

        options["postprocessors"] = [
            codec_options,
            {"key": "FFmpegMetadata", "add_metadata": True},
        ]

        if thumbnail and audio_format in EMBEDDABLE_AUDIO:
            options["writethumbnail"] = True
            options["postprocessors"].extend([
                {"key": "FFmpegThumbnailsConvertor", "format": "jpg"},
                {"key": "EmbedThumbnail"},
            ])
    else:
        # Prefer H.264 + AAC in an MP4 so the file plays on every phone and
        # TV. Fall back step by step: any codec at that height, then a single
        # pre-merged file (TikTok, Instagram, Facebook and Snapchat usually
        # serve one), then simply the best that exists.
        if quality == "best":
            options["format"] = "bv*[ext=mp4]+ba[ext=m4a]/bv*+ba/b"
        else:
            options["format"] = (
                f"bv*[height<={quality}][ext=mp4]+ba[ext=m4a]/"
                f"bv*[height<={quality}]+ba/"
                f"b[height<={quality}]/b"
            )
        options["merge_output_format"] = "mp4"

    return options


def collect_outputs(job_dir, mode):
    allowed = AUDIO_EXTS if mode == "audio" else VIDEO_EXTS | IMAGE_EXTS
    return sorted(
        (p for p in job_dir.iterdir() if p.is_file() and p.suffix.lower() in allowed),
        key=lambda p: p.name,
    )


def run_job(job_id, url, mode, quality, audio_format, thumbnail):
    job_dir = DOWNLOAD_DIR / job_id
    try:
        job_dir.mkdir(parents=True, exist_ok=True)
        options = build_options(job_dir, job_id, mode, quality, audio_format, thumbnail)

        with yt_dlp.YoutubeDL(options) as ydl:
            info = ydl.extract_info(url, download=True)

        files = collect_outputs(job_dir, mode)
        if not files:
            raise RuntimeError("The download finished but no media file was produced.")

        if len(files) == 1:
            output = files[0]
        else:
            # Carousels / multi-item posts: bundle everything into one zip.
            title = (info or {}).get("title") or "download"
            safe_title = re.sub(r'[\\/:*?"<>|]+', "_", title)[:80].strip() or "download"
            output = job_dir / f"{safe_title}.zip"
            with zipfile.ZipFile(output, "w", zipfile.ZIP_STORED) as archive:
                for file in files:
                    archive.write(file, arcname=file.name)

        update_job(
            job_id,
            running=False,
            status="Ready to save",
            progress=100,
            speed="",
            eta="",
            filename=output.name,
            path=str(output),
            error="",
        )

    except Exception as exc:  # noqa: BLE001 - surface any yt-dlp failure to the UI
        update_job(
            job_id,
            running=False,
            status="Download failed",
            speed="",
            eta="",
            error=friendly_error(exc),
        )
        shutil.rmtree(job_dir, ignore_errors=True)


# ---------------------------------------------------------------------------
# Routes
# ---------------------------------------------------------------------------
@app.get("/")
def home():
    return render_template("index.html", platforms=PLATFORMS)


@app.post("/api/info")
def link_info():
    """Quick preview (title, thumbnail, duration) without downloading."""
    data = request.get_json(silent=True) or {}
    url = str(data.get("url", "")).strip()

    platform = detect_platform(url)
    if not platform:
        return jsonify(error="This link isn't from a supported site."), 400

    options = base_options()
    options["skip_download"] = True

    try:
        with yt_dlp.YoutubeDL(options) as ydl:
            info = ydl.extract_info(url, download=False)
        if info and info.get("entries"):
            entries = [e for e in info["entries"] if e]
            info = entries[0] if entries else info
    except Exception as exc:  # noqa: BLE001
        return jsonify(error=friendly_error(exc)), 422

    return jsonify(
        platform=platform["id"],
        title=info.get("title") or "",
        uploader=info.get("uploader") or info.get("channel") or "",
        duration=info.get("duration"),
        thumbnail=info.get("thumbnail") or "",
    )


@app.post("/api/download")
def start_download():
    data = request.get_json(silent=True) or {}

    url = str(data.get("url", "")).strip()
    mode = data.get("mode", "video")
    quality = data.get("quality", 720)
    audio_format = data.get("audio_format", "mp3")
    thumbnail = bool(data.get("thumbnail", True))

    if mode not in ("video", "audio"):
        return jsonify(error="Choose video or audio mode."), 400

    if mode == "video" and quality != "best" and quality not in VIDEO_QUALITIES:
        return jsonify(error="Choose a valid video quality."), 400

    if mode == "audio" and audio_format not in AUDIO_FORMATS:
        return jsonify(error="Choose a valid audio format."), 400

    if not detect_platform(url):
        return jsonify(
            error="Please enter a link from a supported site "
                  "(YouTube, TikTok, Instagram, Facebook, Snapchat and more)."
        ), 400

    cleanup_jobs()

    with jobs_lock:
        active = sum(1 for job in jobs.values() if job["running"])
        if active >= MAX_ACTIVE_JOBS:
            return jsonify(error="The server is busy. Please try again in a moment."), 429

        job_id = uuid.uuid4().hex
        jobs[job_id] = {
            "id": job_id,
            "running": True,
            "status": "Preparing download...",
            "progress": 0,
            "speed": "",
            "eta": "",
            "filename": "",
            "error": "",
            "path": "",
            "created": time.time(),
        }

    threading.Thread(
        target=run_job,
        args=(job_id, url, mode, quality, audio_format, thumbnail),
        daemon=True,
    ).start()

    return jsonify(message="Download started.", job_id=job_id), 202


@app.get("/api/progress/<job_id>")
def progress(job_id):
    with jobs_lock:
        job = jobs.get(job_id)
        if not job:
            return jsonify(error="This download has expired. Please start it again."), 404
        return jsonify(public_job(job))


@app.get("/api/file/<job_id>")
def get_file(job_id):
    with jobs_lock:
        job = jobs.get(job_id)
        path = job.get("path") if job else ""
        ready = bool(job) and not job["running"] and not job["error"] and bool(path)

    if not ready or not Path(path).is_file():
        abort(404)

    return send_file(path, as_attachment=True, download_name=Path(path).name)


if __name__ == "__main__":
    app.run(
        host="0.0.0.0",
        port=int(os.environ.get("PORT", "10000")),
        debug=False,
    )

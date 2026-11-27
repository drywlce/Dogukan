import hmac
import os
import re
import signal
import subprocess
import tempfile
import threading
from pathlib import Path
from urllib.parse import urlsplit, parse_qs

from flask import Flask, Response, request, abort, send_file

app = Flask(__name__)
app.config["MAX_CONTENT_LENGTH"] = 8192
key = os.environ["INVITE_KEY"]
if len(key) < 32 or not key.isascii():
    raise RuntimeError("En az 32 karakterlik bir davet anahtarı gerekli.")
slots = threading.BoundedSemaphore(2)


def video_url(raw):
    try:
        u = urlsplit(raw.strip())
    except (ValueError, AttributeError):
        return None
    if u.scheme != "https":
        return None
    host = u.netloc.lower().removeprefix("www.")
    path = u.path.rstrip("/")
    if host in {"youtube.com", "m.youtube.com", "youtu.be"}:
        if host == "youtu.be":
            video_id = path[1:]
        elif path == "/watch":
            video_id = parse_qs(u.query).get("v", [""])[0]
        elif re.fullmatch(r"/(shorts|live|embed)/[\w-]+", path):
            video_id = path.split("/")[-1]
        else:
            return None
        if re.fullmatch("[A-Za-z0-9_-]{11}", video_id):
            return "https://www.youtube.com/watch?v=" + video_id
    if host in {"x.com", "twitter.com", "mobile.twitter.com", "mobile.x.com"}:
        post = re.fullmatch(
            r"/(?:[A-Za-z0-9_]{1,15}/status|i/web/status)/([0-9]{1,20})(/video/[1-4])?",
            path,
        )
        if post:
            return "https://x.com/i/web/status/" + post[1] + (post[2] or "")
    if host == "instagram.com" and re.fullmatch(r"/(reel|p|tv)/[A-Za-z0-9_-]+", path):
        return "https://www.instagram.com" + path + "/"
    if host == "vimeo.com" and re.fullmatch(r"/[0-9]+", path):
        return "https://vimeo.com" + path
    return None


def youtube_error(details):
    details = details.lower().replace("’", "'")
    if "not a bot" in details or "http error 429" in details:
        return "YouTube sunucudan gelen isteği sınırladı veya doğrulama istedi. Daha sonra tekrar dene."
    if "private video" in details or "confirm your age" in details or "members-only" in details:
        return "YouTube bu video için hesap erişimi istiyor. Herkese açık başka bir video dene."
    if "http error 403" in details:
        return "YouTube video dosyasına erişimi reddetti (403)."
    if "requested format is not available" in details:
        return "YouTube bu video için indirilebilir bir biçim sunmadı."
    return "YouTube videosu alınamadı. Daha kısa, herkese açık başka bir videoyla dene."


@app.after_request
def privacy(response):
    response.headers.update({"Cache-Control": "no-store", "Referrer-Policy": "no-referrer",
                             "X-Robots-Tag": "noindex, nofollow", "X-Content-Type-Options": "nosniff",
                             "X-Frame-Options": "DENY"})
    return response


@app.route("/d/<token>/", methods=["GET", "POST"])
def download(token):
    if not hmac.compare_digest(token.encode(), key.encode()):
        abort(404)
    if request.method == "GET":
        return send_file(Path(__file__).with_name("index.html"))
    if request.headers.get("Sec-Fetch-Site") == "cross-site":
        abort(403)
    url = video_url(request.form.get("url", ""))
    if not url:
        return "YouTube, Instagram, X veya Vimeo üzerinden bir video bağlantısı gir.", 400
    if not slots.acquire(blocking=False):
        return "İndirici şu anda dolu. Biraz sonra tekrar dene.", 429
    try:
        with tempfile.TemporaryDirectory() as folder:
            cmd = ["yt-dlp", "--ignore-config", "--no-cache-dir", "--no-playlist",
                   "--playlist-items", "1", "--max-filesize", "200M", "--match-filter", "!is_live",
                   "-f", "bv*[height<=1080][ext=mp4]+ba[ext=m4a]/b[ext=mp4]/b",
                   "--merge-output-format", "mp4", "--restrict-filenames",
                   "--socket-timeout", "15", "--retries", "1", "-P", folder,
                   "-o", "%(title).75B-%(id)s.%(ext)s", "--", url]
            youtube = urlsplit(url).hostname == "www.youtube.com"
            if youtube:
                cmd[cmd.index("-f") + 1] += "/bv[height<=1080]+ba"
            if os.environ.get("KLIP_JS_RUNTIME") == "node":
                cmd[1:1] = ["--js-runtimes", "node"]
            process = subprocess.Popen(cmd, start_new_session=True, stdout=subprocess.DEVNULL,
                                       stderr=subprocess.PIPE if youtube else subprocess.DEVNULL)
            try:
                _, errors = process.communicate(timeout=240)
                status = process.returncode
            except subprocess.TimeoutExpired:
                os.killpg(process.pid, signal.SIGKILL)
                process.communicate()
                return "Hazırlama süresi doldu. Daha kısa bir video dene.", 504
            files = [p for p in Path(folder).iterdir() if p.suffix in {".mp4", ".webm", ".mkv", ".mov"}]
            if youtube and (status or len(files) != 1):
                return Response(youtube_error((errors or b"").decode(errors="replace")),
                                status=422, mimetype="text/plain")
            if status or len(files) != 1:
                return "Video alınamadı. Bağlantı giriş gerektiriyor, platform erişimi engelliyor veya video sınırı aşıyor olabilir.", 422
            file = files[0]
            if file.stat().st_size > 200 * 1024**2:
                return "Video 200 MB sınırını aşıyor.", 413
            # Linux keeps the open descriptor valid after temporary directory cleanup.
            return send_file(file, as_attachment=True, conditional=False, etag=False)
    finally:
        slots.release()

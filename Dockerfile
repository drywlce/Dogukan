FROM denoland/deno:bin AS deno
FROM python:3.12-slim
COPY --from=deno /deno /usr/local/bin/deno
RUN apt-get update && apt-get install -y --no-install-recommends ffmpeg && rm -rf /var/lib/apt/lists/* && pip install --no-cache-dir flask gunicorn "yt-dlp[default]"
WORKDIR /app
COPY app.py index.html ./
ENV HOME=/tmp
USER 65534:65534
CMD ["gunicorn","--bind","0.0.0.0:8080","--threads","4","--timeout","270","app:app"]

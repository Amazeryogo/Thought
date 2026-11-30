FROM python:3.12-slim

# git is needed for repository hosting, ffmpeg to turn video avatars into animated WebP
RUN apt-get update \
    && apt-get install -y --no-install-recommends git ffmpeg \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY . .
RUN chmod +x docker-entrypoint.sh

ENV PORT=8080 \
    IMAGES_PATH=IMAGES/ \
    REPOS_PATH=repos/ \
    QUIZ_PATH=QUIZ/ \
    FILES_PATH=FILES/ \
    PYTHONUNBUFFERED=1

# Persistent data: database, uploaded images, git repos, quiz files, shared files
VOLUME ["/app/DB", "/app/IMAGES", "/app/repos", "/app/QUIZ", "/app/FILES"]

EXPOSE 8080

ENTRYPOINT ["./docker-entrypoint.sh"]

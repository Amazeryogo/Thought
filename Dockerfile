FROM python:3.12-slim AS db
RUN apt-get update \
    && apt-get install -y --no-install-recommends gcc libc6-dev \
    && rm -rf /var/lib/apt/lists/*
COPY native/thoughtdb.c /src/thoughtdb.c
COPY native/_fast.c /src/_fast.c
RUN gcc -O2 -o /src/thoughtdb /src/thoughtdb.c -lpthread -lm \
    && gcc -O2 -shared -fPIC -I"$(python3 -c 'import sysconfig; print(sysconfig.get_paths()["include"])')" \
       -o /src/_fast.so /src/_fast.c

FROM python:3.12-slim

# git is needed for repository hosting, ffmpeg to turn video avatars into animated WebP
RUN apt-get update \
    && apt-get install -y --no-install-recommends git ffmpeg \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app

COPY requirements.txt requirements-equations.txt ./
RUN pip install --no-cache-dir -r requirements.txt
# Lovebomb draws equations in posts. Where its maths libraries can't install (a Pi Zero),
# Thought still builds and shows equations as plain text.
RUN pip install --no-cache-dir -r requirements-equations.txt \
    || echo "Lovebomb didn't install: equations will show as plain text"

COPY . .
COPY --from=db /src/thoughtdb /usr/local/bin/thoughtdb
COPY --from=db /src/_fast.so /app/thought/_fast.so
RUN chmod +x docker-entrypoint.sh

ENV PORT=8080 \
    IMAGES_PATH=IMAGES/ \
    REPOS_PATH=repos/ \
    FILES_PATH=FILES/ \
    PYTHONUNBUFFERED=1

# Persistent data: database, uploaded images, git repos, shared files
VOLUME ["/app/DB", "/app/IMAGES", "/app/repos", "/app/FILES"]

EXPOSE 8080

ENTRYPOINT ["./docker-entrypoint.sh"]

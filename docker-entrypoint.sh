#!/bin/bash
set -e

mkdir -p DB "$IMAGES_PATH" "$REPOS_PATH" "$FILES_PATH"

# thought/core.py reads the Flask secret from secretkey.txt. Use $SECRET_KEY if given,
# otherwise generate one once and keep it in the DB volume so logins survive restarts.
if [ -n "$SECRET_KEY" ]; then
    printf '%s' "$SECRET_KEY" > secretkey.txt
else
    if [ ! -f DB/.secretkey ]; then
        python3 -c "import secrets; print(secrets.token_hex(32), end='')" > DB/.secretkey
    fi
    cp DB/.secretkey secretkey.txt
fi

thoughtdb &

# Wait for DB to be ready
echo "Waiting for database server to start..."
for i in {1..10}; do
    python3 -c "import socket, json; s=socket.socket(); s.settimeout(1); s.connect(('127.0.0.1', 9001)); s.sendall(b'{\"cmd\": \"ping\", \"col\": \"test\"}\n'); print(s.recv(1024))" > /dev/null 2>&1 && break
    sleep 1
done

# Threads keep the site responsive while big uploads stream in. On a Pi Zero use WORKERS=1, THREADS=4.
exec gunicorn -w "${WORKERS:-2}" --threads "${THREADS:-8}" -b 0.0.0.0:"$PORT" --timeout 600 app:app

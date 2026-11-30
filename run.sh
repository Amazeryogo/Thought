export PORT="8080"
export IMAGES_PATH="IMAGES/" # add your own
export REPOS_PATH="repos/" # add your own
[ -x native/thoughtdb ] || gcc -O2 -o native/thoughtdb native/thoughtdb.c -lpthread -lm || exit 1
[ -f thought/_fast.so ] || gcc -O2 -shared -fPIC -I"$(python3 -c 'import sysconfig; print(sysconfig.get_paths()["include"])')" -o thought/_fast.so native/_fast.c 2>/dev/null
./native/thoughtdb &

# Wait for DB to be ready
echo "Waiting for database server to start..."
for i in {1..10}; do
    python3 -c "import socket, json; s=socket.socket(); s.settimeout(1); s.connect(('127.0.0.1', 9001)); s.sendall(b'{\"cmd\": \"ping\", \"col\": \"test\"}\n'); print(s.recv(1024))" > /dev/null 2>&1 && break
    sleep 1
done

exec gunicorn -w "${WORKERS:-2}" --threads "${THREADS:-8}" -b 0.0.0.0:"$PORT" --timeout 600 app:app
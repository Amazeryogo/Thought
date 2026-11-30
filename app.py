import os

from thought.routes import *

if __name__ == "__main__":
    from werkzeug.serving import run_simple
    port = int(os.environ.get("PORT", "8080"))
    print(f"Starting Thought at http://0.0.0.0:{port} on {bruh.now().time()}", flush=True)
    run_simple("0.0.0.0", port, app, threaded=True, use_reloader=False, use_debugger=False)

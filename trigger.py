import logging
import os
import subprocess
from http.server import BaseHTTPRequestHandler, HTTPServer

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
logger = logging.getLogger("trigger")

PORT = int(os.getenv("TRIGGER_PORT", "18080"))
ENDPOINT = os.getenv("TRIGGER_ENDPOINT", "/trigger")


class H(BaseHTTPRequestHandler):
    def do_POST(self):
        if self.path != ENDPOINT:
            self.send_response(404)
            self.end_headers()
            logger.warning(f"Invalid path requested: {self.path}")
            return
        length = int(self.headers.get("Content-Length", 0))
        body = self.rfile.read(length)
        with open("event.json", "wb") as f:
            f.write(body)
        env = os.environ.copy()
        env["K_EVENT_PATH"] = "./event.json"
        subprocess.Popen(["python", "src/main.py"], env=env)
        logger.info("Received event.json and started component-syncer process")
        self.send_response(200)
        self.end_headers()


if __name__ == "__main__":
    logger.info(f"Starting trigger server on port {PORT}, endpoint {ENDPOINT}")
    logger.info(f"Send POST requests with JSON payload to http://localhost:{PORT}{ENDPOINT}")
    HTTPServer(("0.0.0.0", PORT), H).serve_forever()

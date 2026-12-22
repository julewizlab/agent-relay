"""Short-lived pairing page. Never log, display or redirect credentials."""

import html
import secrets
import time
from http.server import BaseHTTPRequestHandler, HTTPServer
from urllib.parse import parse_qs


def local_pair(title, *, timeout=600, tunnel=False):
    field = "Webhook URL"
    credential = "Webhook key"
    path = "/" + secrets.token_urlsafe(24)
    csrf = secrets.token_urlsafe(24)
    pair = []
    mode = "Pair a dedicated Grok Bot routine. Use its webhook key only. Values stay in your login Keychain."
    if tunnel:
        field, credential = "Tunnel ID", "Restricted tunnel run key"
        mode = "Connect a dedicated private tunnel. Use only a key restricted to this tunnel."
    label = "Save to Mac Keychain"
    page = f"""<!doctype html><html lang="en"><meta charset="utf-8">
    <title>Agent Relay</title>
    <h1>{html.escape(title)}</h1><p>{mode}</p>
    <form action="{path}" method="post" autocomplete="off">
    <input type="hidden" name="request" value="{csrf}">
    <p><label>{html.escape(field)} <input name="value" type="password"
    autocomplete="off" required maxlength="4096"></label></p>
    <p><label>{html.escape(credential)} <input name="credential" type="password"
    autocomplete="new-password" required maxlength="4096"></label></p>
    <button type="submit">{label}</button></form></html>"""

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def setup(self):
            super().setup()
            self.connection.settimeout(5)

        def valid(self):
            return self.path == path and self.headers.get("Host") == host

        def send(self, code, text):
            b = text.encode()
            self.send_response(code)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Referrer-Policy", "same-origin")
            self.send_header(
                "Content-Security-Policy",
                "default-src 'none'; form-action 'self'; frame-ancestors 'none'; base-uri 'none'",
            )
            self.send_header("Content-Length", str(len(b)))
            self.end_headers()
            self.wfile.write(b)

        def do_GET(self):
            if not self.valid():
                return self.send(404, "")
            self.send(200, page)

        def do_POST(self):
            if (
                not self.valid()
                or self.headers.get("Origin") != "http://" + host
                or self.headers.get_content_type() != "application/x-www-form-urlencoded"
            ):
                return self.send(403, "Invalid origin.")
            try:
                size = int(self.headers.get("Content-Length", "0"))
                if not 0 < size <= 16000:
                    raise ValueError()
                data = parse_qs(
                    self.rfile.read(size).decode("ascii"), strict_parsing=True, max_num_fields=3
                )
                if data.get("request") != [csrf] or pair:
                    raise ValueError()
                values = [data[k][0].strip() for k in ("value", "credential")]
                if not all(values):
                    raise ValueError()
            except (ValueError, KeyError):
                return self.send(400, "Invalid request.")
            pair.extend(values)
            self.send(200, "Received. This form is closed. Check the installer for validation.")

    with HTTPServer(("127.0.0.1", 0), Handler) as server:
        host = "127.0.0.1:" + str(server.server_port)
        print("http://" + host + path, flush=True)
        end = time.monotonic() + timeout
        server.timeout = 1
        while not pair and time.monotonic() < end:
            server.handle_request()
    if not pair:
        raise SystemExit("Pairing timed out.")
    return tuple(pair)

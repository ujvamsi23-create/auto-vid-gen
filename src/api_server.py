"""Zero-dependency local monitoring dashboard and REST API for auto-vid-gen."""

from __future__ import annotations

import html
import json
import sqlite3
import threading
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

from src.config import Settings
from src.healthcheck import run_preflight, summarize_preflight


def _fetch_recent_episodes(settings: Settings, limit: int = 25) -> list[dict[str, Any]]:
    if not settings.db_path.exists():
        return []
    conn = sqlite3.connect(settings.db_path, timeout=10.0)
    conn.row_factory = sqlite3.Row
    try:
        rows = conn.execute(
            """
            SELECT run_id, topic, title, status, youtube_url, instagram_url, error_message, created_at
            FROM episodes
            ORDER BY id DESC
            LIMIT ?
            """,
            (limit,),
        ).fetchall()
        return [dict(row) for row in rows]
    finally:
        conn.close()


def _render_dashboard_html(episodes: list[dict[str, Any]], preflight: dict[str, Any], settings: Settings) -> str:
    rows_html = ""
    for ep in episodes:
        yt_link = f'<a href="{html.escape(ep["youtube_url"])}" target="_blank">YouTube</a>' if ep.get("youtube_url") else "-"
        ig_link = f'<a href="{html.escape(ep["instagram_url"])}" target="_blank">Instagram</a>' if ep.get("instagram_url") else "-"
        err = html.escape(ep.get("error_message") or "")
        rows_html += (
            "<tr>"
            f"<td>{html.escape(ep['created_at'][:19])}</td>"
            f"<td><strong>{html.escape(ep['title'])}</strong><br><small>{html.escape(ep['topic'])}</small></td>"
            f"<td><span class='badge'>{html.escape(ep['status'])}</span></td>"
            f"<td>{yt_link} / {ig_link}</td>"
            f"<td><small>{err}</small></td>"
            "</tr>"
        )
    if not rows_html:
        rows_html = "<tr><td colspan='5'>No runs recorded yet. Run <code>python main.py --run-once --skip-upload</code>.</td></tr>"

    checks_html = "".join(
        f"<li><strong>{html.escape(c['name'])}</strong>: "
        f"{'OK' if c['ok'] else 'FAIL'} — {html.escape(c['detail'])}</li>"
        for c in preflight["checks"]
    )

    return f"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="UTF-8" />
  <title>auto-vid-gen Control Center</title>
  <style>
    body {{ font-family: system-ui, -apple-system, sans-serif; background: #0b1020; color: #e5e7eb; margin: 0; padding: 24px; }}
    .wrap {{ max-width: 1100px; margin: 0 auto; }}
    .card {{ background: #131a2e; border: 1px solid #26314f; border-radius: 12px; padding: 20px; margin-bottom: 20px; }}
    h1, h2 {{ margin-top: 0; color: #f8fafc; }}
    table {{ width: 100%; border-collapse: collapse; }}
    th, td {{ text-align: left; padding: 10px; border-bottom: 1px solid #26314f; vertical-align: top; }}
    th {{ color: #93c5fd; font-size: 0.85rem; text-transform: uppercase; }}
    .badge {{ background: #1e3a8a; color: #dbeafe; padding: 3px 8px; border-radius: 999px; font-size: 0.78rem; }}
    button {{ background: #2563eb; color: white; border: none; padding: 10px 16px; border-radius: 8px; cursor: pointer; font-weight: 600; }}
    button:hover {{ background: #1d4ed8; }}
    a {{ color: #60a5fa; }}
  </style>
</head>
<body>
  <div class="wrap">
    <div class="card">
      <h1>auto-vid-gen Control Center</h1>
      <p>Niche: <strong>{html.escape(settings.niche)}</strong> | Visual Mode: <strong>{html.escape(settings.visual_mode)}</strong> | Schedule: <strong>{html.escape(settings.schedule_time)}</strong></p>
      <button onclick="triggerRun()">Trigger Dry-Run Now</button>
      <span id="runMsg" style="margin-left:12px;"></span>
    </div>
    <div class="card">
      <h2>System Preflight</h2>
      <ul>{checks_html}</ul>
    </div>
    <div class="card">
      <h2>Recent Episodes</h2>
      <table>
        <thead><tr><th>Created (UTC)</th><th>Title & Topic</th><th>Status</th><th>Links</th><th>Error</th></tr></thead>
        <tbody>{rows_html}</tbody>
      </table>
    </div>
  </div>
  <script>
    async function triggerRun() {{
      const el = document.getElementById('runMsg');
      el.textContent = 'Starting background run...';
      const res = await fetch('/api/trigger', {{ method: 'POST' }});
      const data = await res.json();
      el.textContent = data.message;
    }}
  </script>
</body>
</html>"""


def start_dashboard_server(settings: Settings, runner_factory: Any, host: str = "127.0.0.1", port: int = 8787) -> None:
    """Serve local status UI and JSON API endpoints."""
    run_lock = threading.Lock()

    class Handler(BaseHTTPRequestHandler):
        def _send_json(self, code: int, payload: dict[str, Any]) -> None:
            body = json.dumps(payload, indent=2).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self) -> None:
            if self.path == "/api/health":
                summary = summarize_preflight(run_preflight(settings))
                self._send_json(HTTPStatus.OK, summary)
                return
            if self.path == "/api/episodes":
                self._send_json(HTTPStatus.OK, {"episodes": _fetch_recent_episodes(settings)})
                return
            if self.path == "/":
                episodes = _fetch_recent_episodes(settings)
                preflight = summarize_preflight(run_preflight(settings))
                page = _render_dashboard_html(episodes, preflight, settings).encode("utf-8")
                self.send_response(HTTPStatus.OK)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(page)))
                self.end_headers()
                self.wfile.write(page)
                return
            self._send_json(HTTPStatus.NOT_FOUND, {"error": "Not found"})

        def do_POST(self) -> None:
            if self.path == "/api/trigger":
                if not run_lock.acquire(blocking=False):
                    self._send_json(HTTPStatus.CONFLICT, {"message": "A pipeline run is already active."})
                    return

                def _bg() -> None:
                    try:
                        runner = runner_factory()
                        runner.run_once()
                    finally:
                        run_lock.release()

                threading.Thread(target=_bg, daemon=True).start()
                self._send_json(HTTPStatus.ACCEPTED, {"message": "Pipeline run started in background."})
                return
            self._send_json(HTTPStatus.NOT_FOUND, {"error": "Not found"})

        def log_message(self, format: str, *args: Any) -> None:
            return

    server = ThreadingHTTPServer((host, port), Handler)
    print(f"Control Center listening on http://{host}:{port}")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        server.shutdown()

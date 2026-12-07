"""Exercise declared web expectations against an actual local HTTP server."""

from contextlib import redirect_stderr, redirect_stdout
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import io
import json
from pathlib import Path
import tempfile
from threading import Thread
import unittest
from unittest.mock import patch

from uasef import cli


PUBLIC_URL = "https://example.test/"
HTML = b"""<!doctype html><html lang="en"><head><title>Service status</title>
<meta name="description" content="Availability for our services">
<link rel="canonical" href="https://example.test/"></head>
<body><main>All <strong>systems</strong> operational.</main><a href="/help">Help</a>
<script>this string is not page content</script></body></html>"""
SITEMAP = b"""<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">
<url><loc>https://example.test/</loc></url></urlset>"""


class WebQualityTests(unittest.TestCase):
    def setUp(self):
        self.responses = {
            "/": (200, [("Content-Type", "text/html; charset=utf-8")], HTML),
            "/old": (308, [("Location", "/")], b""),
            "/missing": (404, [], b"Not found"),
            "/preview": (200, [("Content-Type", "text/html"), ("X-Robots-Tag", "noindex")], b"<html></html>"),
            "/sitemap.xml": (200, [("Content-Type", "application/xml")], SITEMAP),
        }
        self.requests = []
        suite = self

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                suite.requests.append(self.path)
                code, fields, body = suite.responses.get(self.path, (500, [], b"Unexpected request"))
                self.send_response(code)
                for key, value in fields:
                    self.send_header(key, value)
                if not any(key.casefold() == "content-length" for key, _ in fields):
                    self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *args):
                pass

        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        worker = Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True)
        worker.start()
        self.addCleanup(worker.join, 2)
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        self.origin = f"http://127.0.0.1:{server.server_port}"
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.manifest = Path(folder.name) / "web.json"
        self.route = {"path": "/", "status": 200, "html": {"title": "Service status",
                      "description": "Availability for our services", "canonical": PUBLIC_URL,
                      "indexable": True, "lang": "en", "links": ["/help"], "text": ["All systems operational."]},
                      "max_body_bytes": 2048, "max_response_ms": 5000}

    def run_check(self, routes, expected=0, origin=None):
        self.manifest.write_text(json.dumps({"schema_version": 1, "routes": routes}), encoding="utf-8")
        stdout, stderr = io.StringIO(), io.StringIO()
        with redirect_stdout(stdout), redirect_stderr(stderr):
            result = cli.main(["web", "check", "--base-url", origin or self.origin, "--manifest", str(self.manifest)])
        self.assertEqual(result, expected, (stdout.getvalue(), stderr.getvalue()))
        return json.loads(stdout.getvalue()) if stdout.getvalue() else stderr.getvalue()

    def test_checks_source_metadata_redirect_status_preview_and_sitemap(self):
        report = self.run_check([
            self.route,
            {"path": "/old", "status": 308, "location": "/"},
            {"path": "/missing", "status": 404},
            {"path": "/preview", "status": 200, "html": {"indexable": False}},
            {"path": "/sitemap.xml", "status": 200, "sitemap_urls": [PUBLIC_URL]},
        ])
        self.assertEqual(report["status"], "PASS")
        self.assertEqual(self.requests, ["/", "/old", "/missing", "/preview", "/sitemap.xml"])
        self.assertGreater(report["routes"][0]["body_bytes"], 0)
        self.assertEqual(report["external_checks"]["search_indexing"], "NOT RUN")

    def test_reports_canonical_noindex_and_source_content_regressions(self):
        invalid = HTML.replace(PUBLIC_URL.encode(), self.origin.encode()).replace(b"/help", b"/other")
        self.responses["/"] = (200, [("Content-Type", "text/html"), ("X-Robots-Tag", "googlebot: noindex")], invalid)
        self.route["html"]["text"].append("this string is not page content")
        report = self.run_check([self.route], expected=1)
        self.assertEqual(report["status"], "FAIL")
        self.assertEqual({failure["check"] for failure in report["routes"][0]["failures"]},
                         {"canonical", "indexable", "links", "text"})

    def test_scoped_robots_header_does_not_make_a_preview_private_to_all_crawlers(self):
        self.responses["/preview"] = (200, [("Content-Type", "text/html"),
                                             ("X-Robots-Tag", "googlebot: noindex")], b"<html></html>")
        report = self.run_check([{"path": "/preview", "status": 200, "html": {"indexable": False}}], expected=1)
        self.assertEqual(report["routes"][0]["failures"][0]["check"], "indexable")

    def test_budgets_and_exact_sitemap_are_enforced(self):
        self.route["max_body_bytes"] = 1
        report = self.run_check([self.route,
                                 {"path": "/sitemap.xml", "status": 200, "sitemap_urls": ["https://example.test/other"]}],
                                expected=1)
        self.assertIn("max_body_bytes", [failure["check"] for failure in report["routes"][0]["failures"]])
        self.assertEqual(report["routes"][1]["failures"][0]["check"], "sitemap_urls")

    def test_time_budget_uses_the_full_http_request_and_body_read(self):
        self.route["max_response_ms"] = 10
        with patch("uasef.web_quality.perf_counter", side_effect=(1.0, 1.025)):
            report = self.run_check([self.route], expected=1)
        self.assertEqual(report["routes"][0]["elapsed_ms"], 25)
        self.assertEqual(report["routes"][0]["failures"][0]["check"], "max_response_ms")

    def test_incomplete_response_is_failed_even_with_the_expected_status(self):
        self.responses["/short"] = (200, [("Content-Length", "20")], b"partial")
        report = self.run_check([{"path": "/short", "status": 200}], expected=1)
        self.assertEqual(report["routes"][0]["failures"][0]["check"], "request")

    def test_invalid_or_off_origin_requests_fail_before_network_access(self):
        for route in ({"path": "//example.test/", "status": 200},
                      {"path": "/", "status": True},
                      {"path": "/", "status": 200, "max_reponse_ms": 1000}):
            self.run_check([route], expected=2)
        self.run_check([self.route, self.route], expected=2)
        self.run_check([self.route], expected=2, origin=self.origin + "/unexpected")
        self.assertEqual(self.requests, [])

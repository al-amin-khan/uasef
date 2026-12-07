"""Check explicit route expectations against the server's HTTP responses."""

from contextlib import closing
from html.parser import HTMLParser
from http.client import HTTPConnection, HTTPException, HTTPSConnection
import json
from math import isfinite
from pathlib import Path
import re
from time import perf_counter
from urllib.parse import urlsplit
from xml.etree import ElementTree


MAX_BODY_BYTES = 2 * 1024 * 1024
SITEMAP_NAMESPACE = "{http://www.sitemaps.org/schemas/sitemap/0.9}"
ROUTE_FIELDS = {"path", "status", "location", "html", "sitemap_urls", "max_body_bytes", "max_response_ms"}
HTML_FIELDS = {"title", "description", "canonical", "indexable", "lang", "links", "text"}
BLOCKED_INDEXING = {"noindex", "none"}


def text(value):
    return isinstance(value, str) and bool(value.strip())


def text_list(value):
    return isinstance(value, list) and bool(value) and all(text(item) for item in value)


def http_url(value):
    if not text(value) or any(char.isspace() or ord(char) < 32 for char in value) or "\\" in value:
        raise ValueError("Expected an absolute HTTP(S) URL without credentials or a fragment")
    url = urlsplit(value)
    if (url.scheme not in ("http", "https") or not url.hostname or url.username is not None
            or "#" in value or (url.port is not None and url.port == 0)):
        raise ValueError("Expected an absolute HTTP(S) URL without credentials or a fragment")
    return url


def validate_html(value):
    if not isinstance(value, dict) or not value or value.keys() - HTML_FIELDS:
        raise ValueError("HTML expectations are empty or contain unknown fields")
    for key, expected in value.items():
        if key == "canonical":
            http_url(expected)
        elif key == "indexable":
            if type(expected) is not bool:
                raise ValueError("indexable must be true or false")
        elif not (text_list(expected) if key in ("links", "text") else text(expected)):
            raise ValueError(f"Invalid HTML expectation for {key}")


def load_routes(manifest):
    value = json.loads(Path(manifest).read_bytes())
    if (not isinstance(value, dict) or value.keys() != {"schema_version", "routes"}
            or type(value["schema_version"]) is not int or value["schema_version"] != 1
            or not isinstance(value["routes"], list) or not value["routes"]):
        raise ValueError("Expected a version 1 web manifest with a nonempty routes list")
    seen = set()
    for route in value["routes"]:
        if not isinstance(route, dict) or route.keys() - ROUTE_FIELDS:
            raise ValueError("Route contains unknown fields or is not an object")
        path, status = route.get("path"), route.get("status")
        if (not isinstance(path, str) or not path.startswith("/") or path.startswith("//") or not path.isascii()
                or re.search(r"[\x00-\x20\x7f#\\]", path) or path in seen):
            raise ValueError("Each route needs a unique, URL-encoded path on the base origin")
        seen.add(path)
        if type(status) is not int or not 200 <= status <= 599:
            raise ValueError(f"{path} needs an expected final HTTP status from 200 to 599")
        if "location" in route and (status not in (301, 302, 303, 307, 308) or not text(route["location"])):
            raise ValueError(f"{path} needs a redirect status and a nonempty Location expectation")
        if "html" in route:
            validate_html(route["html"])
        if "sitemap_urls" in route:
            urls = route["sitemap_urls"]
            if "html" in route or status != 200 or not text_list(urls) or len(urls) != len(set(urls)):
                raise ValueError(f"{path} needs a 200 status and distinct sitemap URLs")
            for url in urls:
                http_url(url)
        for key in ("max_body_bytes", "max_response_ms"):
            if key in route and (type(route[key]) is not int or route[key] < 1):
                raise ValueError(f"{path} needs a positive integer {key}")
        if route.get("max_body_bytes", 0) > MAX_BODY_BYTES:
            raise ValueError(f"{path} exceeds the supported body inspection limit of {MAX_BODY_BYTES} bytes")
    return value["routes"]


class Page(HTMLParser):
    IGNORED = {"script", "style", "template", "noscript"}
    BREAKS = {"article", "br", "div", "h1", "h2", "h3", "li", "main", "p", "section", "td"}

    def __init__(self):
        super().__init__()
        self.title = None
        self.titles = []
        self.descriptions = []
        self.canonicals = []
        self.robots = {}
        self.lang = ""
        self.links = set()
        self.body = []
        self.in_head = False
        self.in_body = False
        self.ignored = []

    def handle_starttag(self, tag, attrs):
        if tag in self.IGNORED:
            self.ignored.append(tag)
            return
        if self.ignored:
            return
        attrs = {name: value.strip() if value else "" for name, value in attrs}
        if tag == "html":
            self.lang = attrs.get("lang", "")
        elif tag == "head":
            self.in_head = True
        elif tag == "body":
            self.in_head = False
            self.in_body = True
        elif tag == "title" and self.in_head:
            self.title = []
        elif tag == "meta":
            name = attrs.get("name", "").casefold()
            content = attrs.get("content", "")
            if name == "description" and self.in_head:
                self.descriptions.append(content)
            if name in ("robots", "googlebot", "googlebot-news", "bingbot"):
                self.robots.setdefault(name, set()).update(re.split(r"[,\s]+", content.casefold()))
        elif tag == "link" and self.in_head and "canonical" in attrs.get("rel", "").casefold().split():
            self.canonicals.append(attrs.get("href", ""))
        elif tag == "a" and self.in_body and "href" in attrs:
            self.links.add(attrs["href"])
        if self.in_body and tag in self.BREAKS:
            self.body.append(" ")

    def handle_endtag(self, tag):
        if self.ignored:
            if tag == self.ignored[-1]:
                self.ignored.pop()
            return
        if tag == "title" and self.title is not None:
            self.titles.append(" ".join("".join(self.title).split()))
            self.title = None
        elif tag == "head":
            self.in_head = False
        elif tag == "body":
            self.in_body = False
        elif self.in_body and tag in self.BREAKS:
            self.body.append(" ")

    def handle_data(self, data):
        if not self.ignored:
            if self.title is not None:
                self.title.append(data)
            elif self.in_body:
                self.body.append(data)


def noindex_headers(headers):
    general = specific = False
    for header in headers:
        scoped = False
        for part in header.casefold().split(","):
            prefix, colon, directive = part.strip().partition(":")
            if colon:
                if prefix.strip() in ("max-snippet", "max-image-preview", "max-video-preview", "unavailable_after"):
                    continue
                scoped = True
                prefix = directive.strip()
            if prefix in BLOCKED_INDEXING:
                if scoped:
                    specific = True
                else:
                    general = True
    return general, specific


def report_html(expected, body, headers, fail):
    if headers.get_content_type() not in ("text/html", "application/xhtml+xml"):
        fail("content_type", "Expected an HTML response")
        return
    page = Page()
    try:
        page.feed(body.decode(headers.get_content_charset() or "utf-8"))
        page.close()
    except (ValueError, LookupError):
        fail("html", "Could not decode or parse HTML")
        return
    for key, actual in (("title", page.titles), ("description", page.descriptions), ("canonical", page.canonicals)):
        if key in expected and actual != [expected[key]]:
            fail(key, f"Expected exactly one matching {key} in the HTML head")
    if "lang" in expected and page.lang.casefold() != expected["lang"].casefold():
        fail("lang", "HTML language differs from the declared language")
    if "indexable" in expected:
        general, specific = noindex_headers(headers.get_all("X-Robots-Tag", []))
        general = general or bool(page.robots.get("robots", set()) & BLOCKED_INDEXING)
        blocked = general or specific or any(directives & BLOCKED_INDEXING for directives in page.robots.values())
        if expected["indexable"] and blocked:
            fail("indexable", "Found a blocking robots directive")
        elif not expected["indexable"] and not general:
            fail("indexable", "Expected a general noindex directive")
    if any(link not in page.links for link in expected.get("links", [])):
        fail("links", "One or more expected anchor hrefs are missing from the response body")
    source_text = " ".join("".join(page.body).split())
    if any(" ".join(fragment.split()) not in source_text for fragment in expected.get("text", [])):
        fail("text", "One or more expected text fragments are missing from the response body")


def report_sitemap(expected, body, fail):
    try:
        xml = body.decode("utf-8-sig")
        if "<!DOCTYPE" in xml.upper():
            raise ValueError("Sitemap DTDs are unsupported")
        root = ElementTree.fromstring(xml)
        if root.tag != SITEMAP_NAMESPACE + "urlset":
            raise ValueError("Expected a namespaced sitemap urlset")
        actual = []
        for item in root.findall(SITEMAP_NAMESPACE + "url"):
            nodes = item.findall(SITEMAP_NAMESPACE + "loc")
            if len(nodes) != 1 or not text(nodes[0].text):
                raise ValueError("Expected exactly one loc in each sitemap URL")
            actual.append(nodes[0].text.strip())
    except (ElementTree.ParseError, ValueError):
        fail("sitemap_urls", "Expected a valid UTF-8 sitemap urlset")
        return
    if sorted(actual) != sorted(expected):
        fail("sitemap_urls", "Sitemap URLs differ from the declared set or contain duplicates")


def check_route(origin, route, timeout):
    path = route["path"]
    row = {"path": path, "status": "PASS", "status_code": None, "elapsed_ms": None, "body_bytes": None, "failures": []}

    def fail(check, message):
        row["status"] = "FAIL"
        row["failures"].append({"check": check, "message": message})

    started = perf_counter()
    connection = HTTPSConnection if origin.scheme == "https" else HTTPConnection
    try:
        with closing(connection(origin.hostname, origin.port, timeout=timeout)) as client:
            client.request("GET", path, headers={"Accept-Encoding": "identity"})
            with client.getresponse() as response:
                row["status_code"] = response.status
                headers = response.headers
                limit = route.get("max_body_bytes", MAX_BODY_BYTES)
                body = response.read(limit + 1)
                if response.length not in (None, 0) and len(body) <= limit:
                    fail("request", "Response ended before its advertised Content-Length")
    except (OSError, HTTPException) as exc:
        row["elapsed_ms"] = round((perf_counter() - started) * 1000, 3)
        fail("request", f"HTTP request failed ({type(exc).__name__})")
        return row
    elapsed = (perf_counter() - started) * 1000
    row["elapsed_ms"] = round(elapsed, 3)
    row["body_bytes"] = len(body)
    if row["status_code"] != route["status"]:
        fail("status", f"Expected HTTP {route['status']}, received {row['status_code']}")
    if "location" in route and headers.get_all("Location", []) != [route["location"]]:
        fail("location", "Redirect Location differs from the declaration")
    if "max_response_ms" in route and elapsed > route["max_response_ms"]:
        fail("max_response_ms", f"Response exceeded {route['max_response_ms']} ms")
    if len(body) > limit:
        row["body_truncated"] = True
        fail("max_body_bytes", f"Response exceeded {limit} bytes")
    elif "html" in route or "sitemap_urls" in route:
        if headers.get("Content-Encoding", "identity").casefold() != "identity":
            fail("content_encoding", "Server did not provide an identity-encoded response")
        elif "html" in route:
            report_html(route["html"], body, headers, fail)
        else:
            report_sitemap(route["sitemap_urls"], body, fail)
    return row


def run(args):
    origin = http_url(args.base_url)
    if origin.path not in ("", "/") or "?" in args.base_url:
        raise ValueError("--base-url must be an HTTP(S) origin without a path or query")
    if not isfinite(args.timeout) or args.timeout <= 0:
        raise ValueError("--timeout must be a positive number of seconds")
    routes = [check_route(origin, route, args.timeout) for route in load_routes(args.manifest)]
    passed = all(row["status"] == "PASS" for row in routes)
    print(json.dumps({"schema_version": 1, "status": "PASS" if passed else "FAIL", "routes": routes,
                      "external_checks": {"search_indexing": "NOT RUN", "browser_accessibility": "NOT RUN",
                                          "browser_performance": "NOT RUN", "field_performance": "NOT RUN"}}, indent=2))
    return 0 if passed else 1


def attach(sub):
    commands = sub.add_parser("web", help="Verify declared HTTP route and source HTML expectations")
    actions = commands.add_subparsers(dest="web_action", required=True)
    action = actions.add_parser("check", help="Check a running web service and emit a JSON report")
    action.add_argument("--base-url", required=True, help="The HTTP(S) origin to check")
    action.add_argument("--manifest", required=True, help="Path to a web quality manifest")
    action.add_argument("--timeout", type=float, default=10, help="Socket timeout in seconds (default: 10)")
    action.set_defaults(func=run)

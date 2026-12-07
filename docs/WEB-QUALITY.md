# Web route verification

Use `uasef web check` against a running web service to verify declared
responses. Run it against a local server or a staging origin you operate.
Keep manifests and reports free of credentials and sensitive URL parameters.
Projects without web routes can omit this check.

```sh
uasef web check --base-url http://127.0.0.1:8000 --manifest web-quality.json
```

Use route paths relative to the supplied origin. The checker issues GET
requests and records redirect responses without following them. Declare a
destination route separately to verify its response. Keep intended public
URLs in canonical and sitemap expectations even when checking a local build.

```json
{
  "schema_version": 1,
  "routes": [
    {
      "path": "/",
      "status": 200,
      "html": {
        "title": "Service status",
        "description": "Availability for our services",
        "canonical": "https://status.example.com/",
        "indexable": true,
        "lang": "en",
        "links": ["/help"],
        "text": ["All systems operational."]
      },
      "max_body_bytes": 32768,
      "max_response_ms": 1000
    },
    {"path": "/old", "status": 308, "location": "/"},
    {"path": "/missing", "status": 404},
    {"path": "/preview", "status": 200, "html": {"indexable": false}},
    {"path": "/sitemap.xml", "status": 200, "sitemap_urls": ["https://status.example.com/"]}
  ]
}
```

- Every route has a unique `path` and expected `status`. Other fields apply
  only when declared. Redirect `location` matches the literal header.
- HTML expectations examine response source. Title, description, and the
  HTML canonical must match a single declaration in the head when specified.
  The checker compares language, anchor `href` values, and normalized body
  text when specified.
- `indexable: true` checks for blocking robots directives in source meta
  tags and response headers. `false` requires a general `noindex` or `none`
  directive. Protect private routes with access controls.
- `sitemap_urls` matches the complete URL set of a UTF-8 XML sitemap with a
  `urlset` root. Lists containing duplicate URLs fail. For a sitemap index,
  declare its individual sitemap routes.
- The byte budget covers the response body. The elapsed-time budget covers
  one HTTP request through the body read from the running checker. The HTTP
  client requests identity encoding and reads up to 2 MiB plus an overflow
  byte per response. Use `--timeout` to set the per-socket timeout and the
  verification policy's timeout to bound the overall CI command.

The JSON report includes observed status, elapsed milliseconds, bytes read,
and failures by route. A failed route exits with status 1. Invalid
configuration exits with status 2. Search indexing, browser accessibility,
browser timing, and field performance remain **NOT RUN** in this report.
Use the [SEO policy](../policies/seo.md) for separate crawl and post-deployment
search checks.

To require the check in CI, start and stop the test server in a project
script, run `uasef web check` from that script, and propagate its exit code.
Register the script under `checks` in `.uasef/verification-policy.json`.
UASEF's own application verification runs a local HTTP fixture with passing
routes and controlled regressions under `web-route-e2e`.

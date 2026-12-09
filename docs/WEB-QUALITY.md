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

## Browser checks

The browser runner lives in `tools/web-browser`. Use Node.js 22.12 or later and
install its locked dependencies from the checkout root.

```sh
npm ci --prefix tools/web-browser --ignore-scripts
npm exec --prefix tools/web-browser -- playwright install chromium --only-shell
node tools/web-browser/check.mjs --base-url http://127.0.0.1:8000 --manifest browser-quality.json
```

On Linux, add `--with-deps` to the browser install command if the browser
system libraries are missing. Point the checker at a disposable test
environment and choose keyboard actions that can safely run repeatedly.

```json
{
  "schemaVersion": 1,
  "routes": [{
    "path": "/",
    "keyboard": {"control": "#refresh", "result": "#status", "text": "Updated"},
    "maxLoadMs": 1500,
    "maxDOMContentLoadedMs": 1000,
    "structuredData": [{"type": "WebPage", "properties": ["name", "url"]}]
  }]
}
```

- The runner uses Chromium in a desktop viewport of 1280 × 800 and a
  mobile viewport of 390 × 844. It checks page overflow, runs axe,
  and reports violations with rule IDs and element targets. Axe items
  requiring human judgment appear under `manualReviewRules`.
- The keyboard journey uses CSS selectors. Tab must reach the control
  with an outline or shadow change that indicates keyboard focus. Enter
  must produce the expected visible text in the result element.
- The timing budgets apply to medians of three fresh browser contexts per
  route and viewport with service workers blocked. The report records all
  samples, Chromium version, and unthrottled CPU and network settings.
  Choose budgets for the project's workload and test environment.
- `structuredData` is optional. When present, each JSON-LD script must
  parse, and a declared Schema.org type must have an entity with the listed
  properties. Verify supported types and rich-result eligibility separately.
- For localized routes, optionally declare `alternates` as
  `{"self":"en","urls":{"en":"https://example.com/en","fr":"https://example.com/fr"}}`.
  Declare each language route in the manifest with its own `self` and the
  same URL map. The self URL's path and query must match the tested route,
  and the rendered document language must match `self`. The checker compares every rendered head tag, including
  self references and any declared `x-default`.

The report exits with status 1 when a check fails and status 2 on a
configuration or runner error. The repository's required application CI
publishes `web-browser-quality.json` with results from a passing fixture
and a broken fixture.

For a project's release evidence, record a human review of keyboard order,
focus visibility, zoom and reflow, and the axe items flagged for review.
Assign an owner to inspect indexing and applicable rich results after
deployment and review field performance once real-user measurements are
available. The browser report marks manual accessibility, live indexing,
and field performance **NOT RUN**.

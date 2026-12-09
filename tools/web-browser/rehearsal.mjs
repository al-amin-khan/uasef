import assert from 'node:assert/strict';
import { once } from 'node:events';
import { createServer } from 'node:http';
import { checkBrowser } from './check.mjs';

const urls = { en: 'https://status.example.com/en', fr: 'https://status.example.com/fr' };
const route = (lang, path, loadMs = 3000) => ({
  path, keyboard: { control: '#refresh', result: '#status', text: 'Updated' },
  maxLoadMs: loadMs, maxDOMContentLoadedMs: loadMs,
  structuredData: [{ type: 'WebPage', properties: ['name', 'url'] }],
  alternates: { self: lang, urls },
});
const page = (lang, broken) => `<!doctype html>
<html lang="${lang}">
<head>
<meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>Service status</title>
<style>button:focus-visible { ${broken ? 'outline:none;box-shadow:0 0 0 3px transparent' : 'outline:3px solid #153c80'} } ${broken ? 'main{min-width:900px}' : ''}</style>
${Object.entries(urls).filter(([language]) => !broken || language !== 'fr').map(([language, href]) =>
    `<link rel="alternate" hreflang="${language}" href="${href}">`).join('')}
<script type="application/ld+json">${JSON.stringify({
    '@context': 'https://schema.org',
    '@graph': [{ '@type': 'WebPage', name: 'Service status', ...(broken ? {} : { url: urls[lang] }) }],
  })}</script>
${broken ? '<script src="/slow.js" defer></script>' : ''}
</head>
<body><main><h1>Service status</h1>
<button id="refresh" onclick="${broken ? '' : "document.querySelector('#status').textContent='Updated'"}">${broken ? '' : 'Refresh'}</button>
<p id="status" role="status">Ready</p></main></body></html>`;

let brokenMode = false;
const server = createServer((request, response) => {
  if (request.url === '/slow.js') {
    setTimeout(() => {
      response.writeHead(200, { 'Content-Type': 'text/javascript' });
      response.end('// fixture delay');
    }, 100);
    return;
  }
  response.writeHead(200, { 'Content-Type': 'text/html; charset=utf-8' });
  response.end(page(request.url === '/fr' && !brokenMode ? 'fr' : 'en', brokenMode && request.url === '/en'));
});
server.listen(0, '127.0.0.1');
await once(server, 'listening');

const report = { schemaVersion: 1, commit: process.env.GITHUB_SHA ?? null, status: 'FAIL' };
try {
  const origin = `http://127.0.0.1:${server.address().port}`;
  const healthy = await checkBrowser(origin, { schemaVersion: 1, routes: [route('en', '/en'), route('fr', '/fr')] });
  report.healthy = healthy;
  await assert.rejects(checkBrowser(origin, { schemaVersion: 1, routes: [route('en', '/en'), route('fr', '/preview')] }),
    /URL path must match/);
  brokenMode = true;
  const broken = await checkBrowser(origin, { schemaVersion: 1, routes: [
    route('en', '/en', 40), route('fr', '/fr'),
  ] });
  report.broken = broken;
  assert.equal(healthy.status, 'PASS', JSON.stringify(healthy));
  assert.equal(healthy.routes.length, 4);
  assert.equal(broken.status, 'FAIL');
  const negativeRows = broken.routes.filter(result => result.path === '/en');
  assert.equal(negativeRows.length, 2);
  assert.ok(broken.routes.filter(row => row.path === '/fr').every(row =>
    row.failures.some(failure => failure.check === 'alternate_language')));
  for (const row of negativeRows) {
    const checks = row.failures.map(result => result.check);
    for (const expected of ['axe', 'keyboard_focus', 'keyboard_action', 'load_budget',
      'dom_content_loaded_budget', 'structured_data', 'alternates']) {
      assert.ok(checks.includes(expected), JSON.stringify(row));
    }
    if (row.viewport === 'mobile') assert.ok(checks.includes('horizontal_overflow'));
  }
  report.status = 'PASS';
} finally {
  console.log(JSON.stringify(report, null, 2));
  server.close();
}

import { readFile } from 'node:fs/promises';
import { pathToFileURL } from 'node:url';
import { parseArgs } from 'node:util';
import { AxeBuilder } from '@axe-core/playwright';
import { chromium } from 'playwright';

const viewports = [
  { name: 'desktop', viewport: { width: 1280, height: 800 } },
  { name: 'mobile', viewport: { width: 390, height: 844 }, isMobile: true, hasTouch: true },
];
const samples = 3;
const timeout = 15000;

function check(condition, message) {
  if (!condition) throw new Error(message);
}

const text = value => typeof value === 'string' && Boolean(value.trim());
const object = value => value && typeof value === 'object' && !Array.isArray(value);
const list = value => Array.isArray(value) && value.length > 0;

function httpUrl(value) {
  check(text(value), 'Expected an absolute HTTP(S) URL');
  const url = new URL(value);
  check(['http:', 'https:'].includes(url.protocol) && !url.username && !url.password && !url.hash,
    'Expected an absolute HTTP(S) URL without credentials or a fragment');
  return url;
}

function validate(baseUrl, manifest) {
  const origin = httpUrl(baseUrl);
  check(origin.pathname === '/' && !origin.search, '--base-url must be an HTTP(S) origin');
  check(manifest?.schemaVersion === 1 && list(manifest.routes), 'Expected a version 1 manifest with routes');
  const paths = new Set();
  for (const route of manifest.routes) {
    check(object(route) && text(route.path) && route.path.startsWith('/') && !route.path.startsWith('//')
      && !/[\\#\s]/u.test(route.path) && !paths.has(route.path), 'Expected unique same-origin route paths');
    paths.add(route.path);
    check(object(route.keyboard) && ['control', 'result', 'text'].every(key => text(route.keyboard[key])),
      `${route.path} needs keyboard control, result and text expectations`);
    for (const key of ['maxLoadMs', 'maxDOMContentLoadedMs']) {
      check(Number.isFinite(route[key]) && route[key] > 0, `${route.path} needs a positive ${key}`);
    }
    if (route.structuredData !== undefined) {
      check(list(route.structuredData) && route.structuredData.every(entry =>
        text(entry?.type) && list(entry.properties) && entry.properties.every(text)),
      `${route.path} needs structured data types and required properties`);
    }
    if (route.alternates !== undefined) {
      const { self, urls } = route.alternates ?? {};
      check(text(self) && self !== 'x-default' && object(urls) && Object.hasOwn(urls, self)
        && Object.keys(urls).length >= 2, `${route.path} needs self and alternate language URLs`);
      for (const [lang, url] of Object.entries(urls)) {
        check(/^[a-z][a-z0-9]*(?:-[a-z0-9]+)*$/.test(lang), `Invalid alternate language ${lang}`);
        httpUrl(url);
      }
      const declared = httpUrl(urls[self]);
      check(route.path === declared.pathname + declared.search,
        `${route.path}: self alternate URL path must match the tested route`);
    }
  }
  for (const route of manifest.routes.filter(item => item.alternates)) {
    const { urls } = route.alternates;
    for (const lang of Object.keys(urls).filter(key => key !== 'x-default')) {
      check(manifest.routes.some(candidate => candidate.alternates?.self === lang
        && canonicalMap(candidate.alternates.urls) === canonicalMap(urls)),
      `${route.path} is missing a reciprocal route declaration for ${lang}`);
    }
  }
  return origin;
}

const canonicalMap = urls => JSON.stringify(Object.entries(urls).sort());

const schemaContext = context => [context].flat().some(item =>
  ['https://schema.org', 'https://schema.org/', 'http://schema.org', 'http://schema.org/']
    .includes(object(item) ? item['@vocab'] : item));

function entities(value) {
  const pending = [[value, false]];
  const result = [];
  while (pending.length) {
    const [entry, inherited] = pending.pop();
    if (Array.isArray(entry)) {
      for (const item of entry) pending.push([item, inherited]);
    }
    if (object(entry)) {
      const matches = Object.hasOwn(entry, '@context') ? schemaContext(entry['@context']) : inherited;
      if (matches && entry['@type']) result.push(entry);
      for (const [key, item] of Object.entries(entry)) {
        if (key !== '@context') pending.push([item, matches]);
      }
    }
  }
  return result;
}

async function inspectSearch(page, route, fail) {
  if (route.structuredData) {
    const scripts = await page.locator('script[type="application/ld+json"]').allTextContents();
    let found;
    try {
      found = scripts.flatMap(script => entities(JSON.parse(script)));
    } catch (error) {
      if (!(error instanceof SyntaxError)) throw error;
      fail('structured_data', 'Invalid JSON-LD syntax');
    }
    if (found) {
      for (const { type, properties } of route.structuredData) {
        if (!found.some(entity => [entity['@type']].flat().includes(type)
          && properties.every(key => Object.hasOwn(entity, key)
            && entity[key] !== null && entity[key] !== '' && (!Array.isArray(entity[key]) || entity[key].length)))) {
          fail('structured_data', `Missing Schema.org ${type} with required properties ${properties.join(', ')}`);
        }
      }
    }
  }
  if (route.alternates) {
    const language = await page.locator('html').getAttribute('lang');
    if (language?.trim().toLowerCase() !== route.alternates.self) {
      fail('alternate_language', 'Document language differs from the declared locale');
    }
    const actual = await page.locator('head link[rel~="alternate"][hreflang]').evaluateAll(links =>
      links.map(link => [link.hreflang.trim().toLowerCase(), link.getAttribute('href')]));
    if (JSON.stringify(actual.sort()) !== canonicalMap(route.alternates.urls)) {
      fail('alternates', 'Rendered hreflang tags differ from the declared reciprocal set');
    }
  }
}

function focusAppearance(element) {
  const css = getComputedStyle(element);
  const context = document.createElement('canvas').getContext('2d');
  const hasAlpha = color => {
    context.clearRect(0, 0, 1, 1);
    context.fillStyle = 'transparent';
    context.fillStyle = color;
    context.fillRect(0, 0, 1, 1);
    return context.getImageData(0, 0, 1, 1).data[3] > 0;
  };
  // Computed shadow colors use functional CSS color serialization.
  const shadowColors = css.boxShadow.match(/(?:rgba?|hsla?|hwb|lab|lch|oklab|oklch|color)\([^)]*\)/gi) ?? [];
  return {
    outline: css.outline, outlineVisible: !['none', 'hidden'].includes(css.outlineStyle)
      && parseFloat(css.outlineWidth) > 0 && hasAlpha(css.outlineColor),
    shadow: css.boxShadow, shadowVisible: shadowColors.some(hasAlpha),
    focusVisible: element.matches(':focus-visible'),
    active: element === document.activeElement,
  };
}

async function inspectKeyboard(page, { control, result, text: expected }, fail) {
  const button = page.locator(control);
  const output = page.locator(result);
  if (await button.count() !== 1 || !await button.isVisible() || await output.count() !== 1) {
    fail('keyboard_focus', 'Expected one visible control and one result element');
    return;
  }
  const initial = await button.evaluate(focusAppearance);
  for (let tab = 0; tab < 30; tab++) {
    await page.keyboard.press('Tab');
    if (await button.evaluate(element => element === document.activeElement)) break;
  }
  const focused = await button.evaluate(focusAppearance);
  const outline = focused.outlineVisible && focused.outline !== initial.outline;
  const shadow = focused.shadowVisible && focused.shadow !== initial.shadow;
  if (!focused.focusVisible || (!outline && !shadow)) {
    fail('keyboard_focus', 'Tab did not reach a control with a visible outline or shadow change');
  }
  if (!focused.active) {
    fail('keyboard_action', 'The declared control did not receive focus');
    return;
  }
  const before = await output.textContent();
  await page.keyboard.press('Enter');
  try {
    check(!before?.includes(expected), 'The expected text already existed before activation');
    await page.waitForFunction(({ result, expected }) =>
      document.querySelector(result)?.textContent.includes(expected), { result, expected }, { timeout: 2000 });
    check(await output.isVisible(), 'The result is hidden');
  } catch {
    fail('keyboard_action', 'Enter did not produce the expected visible result');
  }
}

async function inspectPage(page, route, viewportWidth, row, fail) {
  const { width, overflow } = await page.evaluate(() => ({
    width: document.documentElement.clientWidth,
    overflow: document.documentElement.scrollWidth - document.documentElement.clientWidth,
  }));
  if (width > viewportWidth + 1) fail('viewport_width', `Layout viewport expanded to ${width} CSS pixels`);
  if (overflow > 1) fail('horizontal_overflow', `Page overflows viewport by ${overflow} CSS pixels`);
  const audit = await new AxeBuilder({ page }).analyze();
  row.manualReviewRules = audit.incomplete.map(({ id }) => id).sort();
  for (const { id, impact, nodes } of audit.violations) {
    fail('axe', id, { impact, targets: nodes.map(node => node.target) });
  }
  await inspectSearch(page, route, fail);
  await inspectKeyboard(page, route.keyboard, fail);
}

async function checkRoute(browser, origin, route, { name, ...options }) {
  const row = { path: route.path, viewport: name, failures: [], timings: [] };
  const fail = (check, message, details) => row.failures.push({ check, message, ...details });
  for (let sample = 0; sample < samples; sample++) {
    const context = await browser.newContext({ ...options, serviceWorkers: 'block' });
    context.setDefaultTimeout(timeout);
    try {
      const page = await context.newPage();
      const target = new URL(route.path, origin);
      const response = await page.goto(target.href, { waitUntil: 'load', timeout });
      if (!response?.ok() || page.url() !== target.href) {
        fail('navigation', `Expected a successful response at the declared URL, received ${response?.status() ?? 'none'}`);
        break;
      }
      await page.waitForFunction(() => performance.getEntriesByType('navigation')[0]?.loadEventEnd > 0);
      row.timings.push(await page.evaluate(() => {
        const navigation = performance.getEntriesByType('navigation')[0];
        return { loadMs: navigation.loadEventEnd, domContentLoadedMs: navigation.domContentLoadedEventEnd };
      }));
      if (sample === 0) await inspectPage(page, route, options.viewport.width, row, fail);
    } catch (error) {
      fail('browser', `${error.name}: ${error.message.split('\n')[0]}`);
      break;
    } finally {
      await context.close();
    }
  }
  if (row.timings.length === samples) {
    row.medians = {};
    for (const [metric, budget, rule] of [
      ['loadMs', route.maxLoadMs, 'load_budget'],
      ['domContentLoadedMs', route.maxDOMContentLoadedMs, 'dom_content_loaded_budget'],
    ]) {
      const median = row.timings.map(item => item[metric]).sort((left, right) => left - right)[1];
      row.medians[metric] = median;
      if (median > budget) fail(rule, `Median ${metric} exceeded ${budget} ms`);
    }
  }
  row.status = row.failures.length ? 'FAIL' : 'PASS';
  return row;
}

export async function checkBrowser(baseUrl, manifest) {
  const origin = validate(baseUrl, manifest);
  const browser = await chromium.launch();
  try {
    const routes = [];
    for (const route of manifest.routes) {
      for (const viewport of viewports) routes.push(await checkRoute(browser, origin, route, viewport));
    }
    return {
      schemaVersion: 1, status: routes.every(route => route.status === 'PASS') ? 'PASS' : 'FAIL',
      lab: { browser: 'Chromium', version: browser.version(), samples, cpuThrottled: false, networkThrottled: false,
        viewports: viewports.map(({ name, viewport }) => ({ name, ...viewport })) },
      externalChecks: { searchIndexing: 'NOT RUN', fieldPerformance: 'NOT RUN', manualAccessibility: 'NOT RUN' },
      routes,
    };
  } finally {
    await browser.close();
  }
}

if (process.argv[1] && import.meta.url === pathToFileURL(process.argv[1]).href) {
  try {
    const { values } = parseArgs({ options: { 'base-url': { type: 'string' }, manifest: { type: 'string' } } });
    const report = await checkBrowser(values['base-url'], JSON.parse(await readFile(values.manifest, 'utf8')));
    console.log(JSON.stringify(report, null, 2));
    process.exitCode = report.status === 'PASS' ? 0 : 1;
  } catch (error) {
    console.error(error.message);
    process.exitCode = 2;
  }
}

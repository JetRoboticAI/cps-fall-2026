import assert from 'node:assert/strict';
import { spawn } from 'node:child_process';
import { once } from 'node:events';
import { test } from 'node:test';
import { chromium } from 'playwright-core';

test('filter, open a pin, and persist an incorrect review against the demo database', { timeout: 45_000 }, async () => {
  const child = spawn(process.execPath, ['server.js'], {
    env: { ...process.env, DB_NAME: 'sidewalk_demo', HOST: '127.0.0.1', PORT: '0' },
    stdio: ['ignore', 'pipe', 'pipe']
  });
  const exit = once(child, 'exit');
  const baseUrl = await new Promise((resolve, reject) => {
    let output = '', errors = '';
    const timer = setTimeout(() => reject(new Error(errors || 'Server startup timed out')), 8_000);
    child.stdout.on('data', chunk => {
      output += chunk;
      const match = output.match(/http:\/\/127\.0\.0\.1:\d+/);
      if (match) {
        clearTimeout(timer);
        resolve(match[0]);
      }
    });
    child.stderr.on('data', chunk => { errors += chunk; });
    exit.then(() => { clearTimeout(timer); reject(new Error(errors || 'Server exited')); });
  }).catch(error => { child.kill('SIGTERM'); throw error; });
  let browser;
  try {
    browser = await chromium.launch({
      executablePath: process.env.CHROMIUM_PATH || '/usr/bin/chromium',
      args: ['--disable-dev-shm-usage']
    });
    const page = await browser.newPage({ timezoneId: 'America/Toronto' });
    const errors = [];
    page.on('pageerror', error => errors.push(error));
    await page.route('**/api/config', async route => {
      const original = await route.fetch();
      await route.fulfill({ json: { ...await original.json(), mapsKey: 'browser-test-stub' } });
    });
    await page.route('https://maps.googleapis.com/maps/api/js?*', route => route.fulfill({
      contentType: 'application/javascript',
      body: `
        class MockMap {
          constructor(container) { this.container = container; }
          fitBounds() {}
          setCenter() {}
          setZoom() {}
        }
        class MockMarker extends EventTarget {
          constructor(options) {
            super();
            this.pin = document.createElement('button');
            this.pin.type = 'button';
            this.pin.setAttribute('aria-label', options.title);
            options.map.container.append(this.pin);
            this.pin.addEventListener('click', () => this.dispatchEvent(new Event('gmp-click')));
          }
          set map(value) { if (!value) this.pin.remove(); }
          append(node) { this.pin.append(node); }
        }
        window.google = { maps: {
          LatLngBounds: class { extend() {} getCenter() { return {}; } },
          importLibrary: async name => name === 'maps' ? { Map: MockMap } : { AdvancedMarkerElement: MockMarker }
        }};
        window.sidewalkMapReady();
      `
    }));

    const now = new Date();
    const weekAgo = new Date(+now - 7 * 24 * 60 * 60 * 1000);
    const params = new URLSearchParams({ from: weekAgo.toISOString(), to: now.toISOString() });
    const endpoint = baseUrl + '/api/detections?' + params;
    const initial = (await (await fetch(endpoint)).json()).results;
    assert.ok(initial?.length >= 2, 'Seed at least two unreviewed demo events before running the test');

    await page.goto(baseUrl);
    assert.equal(await page.title(), 'Overflowing Garbage Bin Map');
    assert.equal(await page.getByRole('heading', { name: 'Overflowing Garbage Bin Map' }).count(), 1);
    assert.equal(await page.getByRole('banner').getByText('Demo data').count(), 0);
    await page.waitForFunction(count => document.querySelectorAll('#map button').length === count, initial.length);
    const expectedPins = initial.map(event => {
      const band = event.confidence < .70 ? 'low' : event.confidence < .85 ? 'medium' : 'high';
      return `map-pin band-${band}`;
    });
    assert.deepEqual(await page.locator('.map-pin').evaluateAll(dots => dots.map(dot => dot.className)), expectedPins);
    assert.ok((await page.locator('.map-pin').allTextContents()).every(text => text === ''));
    assert.equal(await page.getByRole('list', { name: 'Pin confidence bands' }).locator('li').count(), 3);
    await page.locator('#from').fill('2000-01-01T00:00');
    await page.locator('#to').fill('2000-01-02T00:00');
    await page.getByRole('button', { name: 'Apply range' }).click();
    await page.getByText('No detections in this time range.').waitFor();
    assert.equal(await page.locator('#map button').count(), 0);

    const [from, to] = await page.evaluate(instant => [-5, 5].map(minutes => {
      const date = new Date(+new Date(instant) + minutes * 60_000);
      return new Date(+date - date.getTimezoneOffset() * 60_000).toISOString().slice(0, 16);
    }), initial[0].detectedAt);
    await page.locator('#from').fill(from);
    await page.locator('#to').fill(to);
    await page.getByRole('button', { name: 'Apply range' }).click();
    await page.waitForFunction(() => document.querySelectorAll('#map button').length === 1);
    assert.equal(await page.locator('#results .result').count(), 1);

    await page.getByRole('button', { name: 'Last 7 days' }).click();
    await page.waitForFunction(count => document.querySelectorAll('#map button').length === count, initial.length);
    const pin = page.locator('#map button').first();
    await pin.click();
    await page.getByRole('dialog').waitFor();
    await page.waitForFunction(() => document.querySelector('#evidence').naturalWidth === 640);
    const target = initial[0];
    assert.match(await page.locator('#evidence').getAttribute('src'), new RegExp('/' + target.id + '/image$'));
    const protectedRoute = baseUrl + '/api/detections/' + target.id + '/incorrect';
    assert.equal((await fetch(protectedRoute, { method: 'PATCH' })).status, 403);

    const cityReportUrl = 'https://services.my.hamilton.ca/reportaproblem/';
    await page.context().route(cityReportUrl, route => route.fulfill({ body: 'City report page' }));
    const report = page.getByRole('link', { name: 'Report to City of Hamilton' });
    assert.equal(await report.getAttribute('href'), cityReportUrl);
    const [reportTab] = await Promise.all([page.waitForEvent('popup'), report.click()]);
    await reportTab.waitForURL(cityReportUrl);
    await reportTab.close();

    await page.getByRole('button', { name: 'Mark incorrect' }).click();
    await page.getByRole('button', { name: 'Confirm incorrect' }).click();
    await page.getByRole('dialog').waitFor({ state: 'hidden' });
    await page.waitForFunction(count => document.querySelectorAll('#map button').length === count, initial.length - 1);
    const after = (await (await fetch(endpoint)).json()).results;
    assert.equal(after.length, initial.length - 1);
    assert.ok(after.every(event => event.id !== target.id));
    assert.equal((await fetch(baseUrl + '/api/detections/' + target.id + '/image')).status, 404);
    await page.getByRole('link', { name: 'Detection records' }).click();
    await page.getByRole('table', { name: 'Detection records' }).waitFor();
    const reviewed = page.locator('#record-rows tr').filter({
      has: page.getByRole('rowheader', { name: target.id, exact: true })
    });
    await reviewed.getByText('incorrect', { exact: true }).waitFor();
    assert.equal(await reviewed.getByText('overflowing_bin', { exact: true }).count(), 1);
    assert.ok(await reviewed.getByText(/confidence [0-9]/).count());
    assert.equal(await reviewed.getByRole('link', { name: 'Open JPEG' }).getAttribute('href'),
      '/api/records/' + target.id + '/image');
    const reviewImage = await fetch(baseUrl + '/api/records/' + target.id + '/image');
    assert.equal(reviewImage.status, 200);
    assert.match(reviewImage.headers.get('content-type'), /^image\/jpeg/);
    assert.equal(await page.getByRole('link', { name: 'Back to the map' }).getAttribute('href'), '/');
    const deleteTarget = after[0];
    const deleteUrl = baseUrl + '/api/records/' + deleteTarget.id;
    assert.equal((await fetch(deleteUrl, { method: 'DELETE' })).status, 403);
    const deleteButton = page.getByRole('button', { name: 'Delete record ' + deleteTarget.id, exact: true });
    page.once('dialog', dialog => dialog.dismiss());
    await deleteButton.click();
    assert.equal(await deleteButton.count(), 1);
    page.once('dialog', dialog => dialog.accept());
    await deleteButton.click();
    await page.getByText('Record ' + deleteTarget.id + ' deleted from the map.').waitFor();
    const latestMap = (await (await fetch(endpoint)).json()).results;
    assert.ok(latestMap.every(event => event.id !== deleteTarget.id));
    assert.equal((await fetch(baseUrl + '/api/detections/' + deleteTarget.id + '/image')).status, 404);
    const records = (await (await fetch(baseUrl + '/api/records')).json()).results;
    const deleted = records.find(event => event.id === deleteTarget.id);
    assert.ok(deleted.deleted_at_utc && deleted.boxes.length && deleted.hasImage);
    assert.equal(deleted.review_status, 'unreviewed');
    assert.equal((await fetch(deleteUrl + '/image')).status, 200);
    await page.reload();
    await page.locator('tr.record-deleted').getByRole('rowheader', { name: deleteTarget.id, exact: true }).waitFor();
    assert.equal(await deleteButton.count(), 0);
    assert.deepEqual(errors, []);
  } finally {
    await browser?.close();
    child.kill('SIGTERM');
    await exit;
  }
});

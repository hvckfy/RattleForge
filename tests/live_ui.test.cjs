// Run from the checkout with node --test tests/live_ui.test.cjs and playwright-core.
const {test, before, after} = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const {chromium} = require('playwright-core');

function embedded(file, name) {
  const source = fs.readFileSync(path.join(__dirname, '../src/' + file + '.rt'), 'utf8');
  return source.split('const ' + name + ':&str=r#"')[1].split('"#;')[0];
}
const logs = embedded('actions', 'LOG_SCRIPT');
const refresh = embedded('markdown', 'REFRESH');
let browser;
before(async () => {browser = await chromium.launch({channel: 'chromium', headless: true});});
after(async () => {await browser?.close();});

async function view(t, body, script) {
  const page = await browser.newPage({offline: true});
  t.after(() => page.close());
  const errors = [];
  page.on('pageerror', e => errors.push(e.message));
  t.after(() => assert.deepEqual(errors, []));
  page.setDefaultTimeout(4000);
  await page.setContent('<base href="https://forge.invalid/a/b/actions/1"><main>' + body + '</main>');
  await page.evaluate(() => {
    window.feeds = [];
    window.pages = [];
    window.EventSource = class {
      static CLOSED = 2;
      readyState = 1;
      constructor(url) { this.url = String(url); feeds.push(this); }
      close() {this.readyState = 2;}
      emit(data, lastEventId = '') {this.onmessage({data, lastEventId});}
    };
    window.fetch = async input => {
      const url = new URL(input, document.baseURI);
      pages.push(url.search);
      const n = url.searchParams.get('log');
      if (!n && document.querySelector('#rf-log')) return new Response(document.documentElement.outerHTML);
      if (!n) return new Response('<main>Updated</main>');
      if (url.searchParams.get('offset') === '0') return new Response(n === '1' ? 'Old' : 'Я');
      return new Response('');
    };
  });
  await page.evaluate(({script, log}) => {
    const tag = document.createElement('script');
    tag.dataset[log ? 'live' : 'inbox'] = log ? 'true' : '8';
    tag.textContent = script;
    document.body.append(tag);
  }, {script, log: script === logs});
  await page.waitForFunction(() => feeds.length === 1);
  return page;
}

const attempts = '<a data-log-attempt="1" href="?log=1">1</a>' +
  '<a data-log-attempt="2" href="?log=2">2</a><pre id="rf-log">legacy</pre>';

test('UTF-8 byte offsets, reconnect and switching attempts without mixing log data', async t => {
  const page = await view(t, attempts, logs);
  assert.equal(await page.evaluate(() => feeds[0].url),
    'https://forge.invalid/a/b/actions/1/events?attempt=2&offset=2');
  await page.evaluate(() => {
    feeds[0].readyState = 0;
    feeds[0].onerror();
    feeds[0].emit('ping');
    feeds[0].emit(JSON.stringify('🙂\n'), '1.2.7');
  });
  assert.equal(await page.locator('#rf-log').textContent(), 'Я🙂\n');
  await page.locator('[data-log-attempt="1"]').click();
  await page.waitForFunction(() => document.querySelector('#rf-log').textContent === 'Old');
  await page.evaluate(() => feeds[0].emit('"late"', '1.2.11'));
  assert.equal(await page.locator('#rf-log').textContent(), 'Old');
  assert.equal(await page.evaluate(() => feeds[0].readyState), 2);
});

test('missing chunks fall back to the last received offset', async t => {
  const page = await view(t, attempts, logs);
  await page.evaluate(() => feeds[0].emit('"gap"', '1.2.15'));
  await page.waitForFunction(() => pages.length >= 3);
  assert.equal(await page.evaluate(() => pages[2]), '?log=2&offset=2');
  assert.equal(await page.locator('#rf-log').textContent(), 'Я');
  assert.equal(await page.evaluate(() => feeds[0].readyState), 2);
});

test('inbox updates only after invalidation and stops on page exit', async t => {
  const page = await view(t, 'Before', refresh);
  assert.equal(await page.evaluate(() => feeds[0].url), '/notifications/events?offset=8');
  await page.evaluate(() => feeds[0].emit('ping'));
  assert.equal(await page.evaluate(() => pages.length), 0);
  await page.evaluate(() => feeds[0].emit('refresh', 'inbox.9'));
  await page.waitForFunction(() => document.querySelector('main').textContent === 'Updated');
  assert.equal(await page.evaluate(() => feeds[0].readyState), 2);
});

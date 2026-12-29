// Optional local browser tests. Requires playwright-core and its Chromium build.
// Run from the repository root with node --test tests/pipeline_ui.test.cjs
const {test, before, after} = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const {chromium} = require('playwright-core');
const src = fs.readFileSync(path.join(__dirname, '../src/pipeline_ui.rt'), 'utf8');
const [, css, script] = src.match(/const CSS:&str=r###"([^]*?)"###;\s*pub const SCRIPT:&str=r###"([^]*?)"###;/);
const policy = {
  workflows: {pack: {inputs: ['OS'], jobs: {build: {runner: 'linux', run: 'make'}}}},
  templates: {base: {runner: 'linux', run: 'test'}},
  concurrency: {group: 'release', mode: 'queue'},
  triggers: {push: {branches: ['main']}, tag: {pattern: 'v*'}},
  environments: ['production'], protected_tags: ['v*'],
  jobs: {
    call: {uses: 'pack', with: {OS: 'linux'}},
    checks: {extends: 'base'},
    build: {runner: 'linux', run: 'first\nsecond', matrix: {OS: ['linux','macos']},
            artifacts: ['dist'], cache: {paths: ['build'], key: 'binary'}, needs: ['call']},
    deploy: {runner: 'dedicated', run: 'deploy', approval: 'trusted', target: 3, on: ['tag'],
             secrets: [4,8], environment: 'production'},
    publish: {runner: 'publisher', approval: 'required', api_scope: 'release', target: 5,
              on: ['tag'], needs: ['build'], import_artifacts: true, run: 'publish', environment: 'production'}
  }
};
let browser;
before(async () => {browser = await chromium.launch({channel:'chromium', headless:true})});
after(async () => {await browser?.close()});

async function open(t, text, lang='en') {
  const page = await browser.newPage({offline:true});
  t.after(() => page.close());
  const errors = [];
  page.on('pageerror', e => errors.push(e.message));
  t.after(() => assert.deepEqual(errors, []));
  page.setDefaultTimeout(2500);
  await page.setContent('<html lang="'+lang+'"><style>'+css+'</style><body>'+
    '<template id="builder-icons"><svg class="rf-plus"></svg><svg class="rf-trash"></svg></template>'+
    '<section class="pipelines ci-editor"><form><label>YAML'+
    '<textarea name="arg" rows="16" data-default="main"></textarea></label></form></section></body></html>');
  const source = page.locator('textarea[name=arg]');
  await source.fill(text);
  await page.addScriptTag({content:script});
  return {page, source};
}

test('editing one field preserves calls, inherited fields, approvals, matrices and commands', async t => {
  const {page,source} = await open(t, JSON.stringify(policy));
  const jobs = page.locator('.ci-job');
  assert.equal(await jobs.count(),5);
  for (const index of [0,1]) {
    assert.equal(await jobs.nth(index).locator('[data-field=run],[data-field=runner]').count(),0);
  }
  for (const index of [3,4]) {
    assert.equal(await jobs.nth(index).locator('[data-field=approval]').count(),0);
  }
  await jobs.nth(2).locator('summary').first().click();
  const command = jobs.nth(2).locator('[data-field=run]');
  assert.equal(await command.inputValue(), 'first\nsecond');
  await command.fill('one\ntwo');
  await page.getByRole('button',{name:'YAML',exact:true}).click();
  const expected = structuredClone(policy);
  expected.jobs.build.run = 'one\ntwo';
  assert.deepEqual(JSON.parse(await source.inputValue()),expected);
  await page.getByRole('button',{name:'Builder',exact:true}).click();
  await page.locator('[data-field=parallel]').fill('8');
  assert.deepEqual(JSON.parse(await source.inputValue()),{...expected, parallel:8});
  assert.equal(await page.evaluate(() => Array.from(new FormData(document.querySelector('form')).keys()).join()),'arg');
});

test('YAML and values the browser cannot round-trip stay in the source editor', async t => {
  const {page,source} = await open(t, JSON.stringify(policy),'ru');
  await page.getByRole('button',{name:'YAML',exact:true}).click();
  for (const raw of ['# comment\ntriggers: {manual: {}}\njobs: {}',
    '{"triggers":{},"jobs":{},"jobs":{}}',
    JSON.stringify(policy).replace('"target":3','"target":9223372036854775807')]) {
    await source.fill(raw);
    await page.getByRole('button',{name:'Конструктор'}).click();
    assert(await source.isVisible());
    assert.equal(await source.inputValue(), raw);
    assert(await page.getByRole('status').isVisible());
  }
});

test('editing a call jumps to YAML without changing the existing draft', async t => {
  const original = JSON.stringify(policy,null,2);
  const {page,source} = await open(t,original);
  for (const [index,job] of [[0,'call'],[2,'build']]) {
    await page.locator('.ci-job>summary').nth(index).click();
    await page.getByRole('button',{name:'Edit YAML · '+job}).click();
    assert(await source.isVisible());
    assert.equal(await source.inputValue(),original);
    assert.equal(await source.evaluate(el => el.selectionStart),original.lastIndexOf('"'+job+'":'));
    await page.getByRole('button',{name:'Builder',exact:true}).click();
  }
});

// Run: node --test n8n/tests/*.test.js
const test = require('node:test');
const assert = require('node:assert/strict');
const lib = require('../src/lib.js');

test('robots.txt: longest rule wins, and our own group replaces *', () => {
  const robots = 'User-agent: *\nDisallow: /private\nAllow: /private/ok\nDisallow: /*.pdf$\n\nUser-agent: GPTBot\nDisallow: /';
  assert.equal(lib.robotsAllows(robots, '/pricing'), true);
  assert.equal(lib.robotsAllows(robots, '/private/x'), false);
  assert.equal(lib.robotsAllows(robots, '/private/ok/x'), true);
  assert.equal(lib.robotsAllows(robots, '/a.pdf'), false);
  assert.equal(lib.robotsAllows(robots + '\nUser-agent: CompetitiveAnalysisPoC\nDisallow: /pricing', '/pricing'), false);
  assert.equal(lib.robotsAllows('User-agent: *\nDisallow:', '/'), true);
});

test('robots.txt: missing allows, unreachable blocks', () => {
  assert.equal(lib.robotsAllows(lib.robotsText({ statusCode: 404 }), '/'), true);
  assert.equal(lib.robotsAllows(lib.robotsText({ statusCode: 503 }), '/'), false);
  assert.equal(lib.robotsAllows(lib.robotsText({ error: {} }), '/'), false);
});

test('text extraction drops scripts and decodes entities', () => {
  const html = '<head><title>A &amp; B</title></head><script>bad()</script><p>From&nbsp;&#36;9 <b>monthly</b></p><p>Next</p>';
  assert.equal(lib.htmlToText(html), 'From $9 monthly\nNext');
  assert.equal(lib.pageTitle(html), 'A & B');
});

test('links: same site only, one per topic, capped', () => {
  const html = ['/pricing', '/pricing/enterprise', 'https://www.rival.com/features?x=1', 'https://other.com/about', '//cdn.com/about',
    'mailto:a@b.c', '/about', '/blog', '/customers', '/brochure-product.pdf'].map((h) => `<a class="x" href="${h}">x</a>`).join('');
  assert.deepEqual(lib.pickLinks(html, 'https://rival.com/', (p) => p !== '/about'), [
    'https://rival.com/pricing', 'https://rival.com/features', 'https://rival.com/customers', 'https://rival.com/blog']);
});

test('pages must be readable HTML', () => {
  const page = { statusCode: 200, headers: { 'content-type': 'text/html' }, data: `<p>${'word '.repeat(100)}</p>` };
  assert.ok(lib.readPage(page));
  assert.equal(lib.readPage({ ...page, statusCode: 403 }), null);
  assert.equal(lib.readPage({ ...page, data: '<div id="root"></div>' }), null);
});

test('Gemini answers and errors', () => {
  const answer = (text) => ({ steps: [{ type: 'thought' }, { type: 'model_output', content: [{ type: 'text', text }] }] });
  assert.deepEqual(lib.readGemini(answer('{"a":1}')), { ok: true, value: { a: 1 } });
  assert.equal(lib.readGemini(answer('{"a":')).code, 'llm_bad_output');
  assert.equal(lib.readGemini({ error: { httpCode: '429' } }).code, 'llm_rate_limited');
  assert.equal(lib.readGemini({ error: { message: '503 - overloaded' } }).code, 'llm_unavailable');
  assert.equal(lib.readGemini({ error: { status: 403 } }).code, 'llm_rejected');
});

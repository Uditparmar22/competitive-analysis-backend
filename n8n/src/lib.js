// Shared helpers. build.js copies this into each Code node, because Code nodes can't import files.
const USER_AGENT_TOKEN = 'competitiveanalysispoc';
const COMPANY_KEYS = ['company', 'competitor_1', 'competitor_2'];
const DIMENSIONS = ['products_features', 'target_customers', 'pricing', 'positioning', 'differentiators', 'go_to_market'];
const MAX_LINKS = 4;
const MAX_PAGE_CHARS = 12000;
const MIN_PAGE_CHARS = 200;
const MAX_ATTEMPTS = 12; // per Gemini step; also used by build.js

/** Text of a robots.txt response. null means unreachable, which RFC 9309 treats as "do not crawl". */
function robotsText(response) {
  const status = response && response.statusCode;
  if (status >= 200 && status < 300) return String(response.data || '');
  if (status >= 400 && status < 500) return '';
  return null;
}

/** RFC 9309: use our own group if there is one, otherwise "*". The longest matching rule wins. */
function robotsAllows(robots, path) {
  if (robots === null) return false;
  const groups = [];
  let group = null;
  let readingAgents = false;
  for (const raw of robots.split(/\r?\n/)) {
    const match = raw.replace(/#.*/, '').match(/^\s*([A-Za-z-]+)\s*:\s*(.*?)\s*$/);
    if (!match) continue;
    const field = match[1].toLowerCase();
    if (field === 'user-agent') {
      if (!readingAgents) groups.push((group = { agents: [], rules: [] }));
      group.agents.push(match[2].toLowerCase());
      readingAgents = true;
    } else if (field === 'allow' || field === 'disallow') {
      readingAgents = false;
      if (group && match[2]) group.rules.push({ allow: field === 'allow', pattern: match[2] });
    }
  }
  const own = groups.filter((g) => g.agents.includes(USER_AGENT_TOKEN));
  const rules = (own.length ? own : groups.filter((g) => g.agents.includes('*'))).flatMap((g) => g.rules);
  let best = null;
  for (const rule of rules) {
    const anchored = rule.pattern.endsWith('$');
    const body = anchored ? rule.pattern.slice(0, -1) : rule.pattern;
    const escaped = body.split('*').map((part) => part.replace(/[.+?^${}()|[\]\\]/g, '\\$&')).join('.*');
    if (!new RegExp('^' + escaped + (anchored ? '$' : '')).test(path)) continue;
    const longer = !best || rule.pattern.length > best.pattern.length;
    if (longer || (rule.pattern.length === best.pattern.length && rule.allow)) best = rule;
  }
  return best ? best.allow : true;
}

function splitUrl(url) {
  const match = String(url).match(/^(https?):\/\/([^/?#]+)([^?#]*)/i);
  return match && { origin: `${match[1].toLowerCase()}://${match[2].toLowerCase()}`, host: match[2].toLowerCase(), path: match[3] || '/' };
}

const bareHost = (host) => host.replace(/^www\./, '');

function decodeEntities(text) {
  const named = { amp: '&', lt: '<', gt: '>', quot: '"', apos: "'", nbsp: ' ', ndash: '-', mdash: '-', rsquo: "'", lsquo: "'", ldquo: '"', rdquo: '"', hellip: '...', euro: '€', pound: '£', copy: '(c)' };
  return text.replace(/&(#x[0-9a-f]+|#\d+|[a-z]+);/gi, (whole, code) => {
    if (code[0] !== '#') return named[code.toLowerCase()] ?? whole;
    const point = code[1].toLowerCase() === 'x' ? parseInt(code.slice(2), 16) : parseInt(code.slice(1), 10);
    return point > 0 && point <= 0x10ffff ? String.fromCodePoint(point) : ' ';
  });
}

function htmlToText(html) {
  return decodeEntities(
    html
      .replace(/<!--[\s\S]*?-->/g, ' ')
      .replace(/<(script|style|noscript|svg|template|head|iframe)\b[\s\S]*?<\/\1\s*>/gi, ' ')
      .replace(/<\/?(p|div|section|article|header|footer|main|nav|ul|ol|li|h[1-6]|table|tr|br|hr|blockquote|figure|form)\b[^>]*>/gi, '\n')
      .replace(/<[^>]+>/g, ' ')
  )
    .split('\n')
    .map((line) => line.replace(/\s+/g, ' ').trim())
    .filter(Boolean)
    .join('\n');
}

function pageTitle(html) {
  const match = html.match(/<title[^>]*>([\s\S]*?)<\/title>/i);
  return match ? decodeEntities(match[1]).replace(/\s+/g, ' ').trim().slice(0, 200) : '';
}

/** Up to MAX_LINKS same-site pages, one per topic, most useful topics first. */
function pickLinks(html, pageUrl, isAllowed) {
  const base = splitUrl(pageUrl);
  const topics = [/pricing|plans/, /features|product/, /customers|case-stud|use-cases|solutions/, /about|company/, /compare|-vs-|alternative/, /blog|news|press/];
  const paths = new Set();
  for (const [, , href] of html.matchAll(/<a\b[^>]*?\bhref\s*=\s*(["'])(.*?)\1/gi)) {
    const link = decodeEntities(href.trim());
    let path = null;
    if (/^https?:\/\//i.test(link)) {
      const target = splitUrl(link);
      if (target && bareHost(target.host) === bareHost(base.host)) path = target.path;
    } else if (/^\/(?!\/)/.test(link)) {
      path = link.replace(/[?#].*/, '');
    } else if (/^[a-z0-9][^:]*$/i.test(link)) {
      path = '/' + link.replace(/[?#].*/, '');
    }
    if (path && path !== '/' && !/\.(pdf|png|jpe?g|svg|zip|xml|css|js)$/i.test(path)) paths.add(path);
  }
  const candidates = [...paths].filter(isAllowed).sort((a, b) => a.length - b.length);
  const picked = [];
  for (const topic of topics) {
    const found = candidates.find((path) => topic.test(path.toLowerCase()) && !picked.includes(path));
    if (found && picked.length < MAX_LINKS) picked.push(found);
  }
  return picked.map((path) => base.origin + path);
}

/** A page we can quote from, or null. */
function readPage(response) {
  if (!response || response.statusCode !== 200) return null;
  const type = String((response.headers || {})['content-type'] || '');
  const html = String(response.data || '');
  if (!/html/i.test(type)) return null;
  const text = htmlToText(html);
  return text.length < MIN_PAGE_CHARS ? null : {
    title: pageTitle(html), text: text.slice(0, MAX_PAGE_CHARS), truncated: text.length > MAX_PAGE_CHARS,
  };
}

/** Must match normalise() in backend/app/services/report.py. */
function normalise(text) {
  return String(text)
    .replace(/[‘’]/g, "'")
    .replace(/[“”]/g, '"')
    .replace(/[–—]/g, '-')
    .replace(/\s+/g, ' ')
    .trim()
    .toLowerCase();
}

function failure(code, message) {
  return { ok: false, code, message };
}

/** Parse a Gemini Interactions API response into { ok, value } or a failure. */
function readGemini(response) {
  if (!response || response.error) {
    const error = (response && response.error) || {};
    const found = [error.httpCode, error.status, error.statusCode, error.code].map(Number).find((n) => n >= 400);
    const status = found || Number((String(error.message || '').match(/\b([45]\d\d)\b/) || [])[1]) || 0;
    if (status === 429) return failure('llm_rate_limited', 'The Gemini quota is used up. Try again later.');
    if ([400, 401, 403, 404].includes(status)) {
      return failure('llm_rejected', `Gemini refused the request (HTTP ${status}). Check the API key and model.`);
    }
    return failure('llm_unavailable', `Gemini could not be reached${status ? ` (HTTP ${status})` : ''}.`);
  }
  const text = (response.steps || [])
    .filter((step) => step.type === 'model_output')
    .flatMap((step) => step.content || [])
    .filter((part) => part.type === 'text')
    .map((part) => part.text)
    .join('');
  try {
    return { ok: true, value: JSON.parse(text) };
  } catch {
    return failure('llm_bad_output', 'Gemini did not return a complete JSON answer.');
  }
}

/** The model is added per attempt by the Gemini nodes. */
function geminiRequest(instructions, input, schema) {
  return {
    store: false,
    system_instruction: instructions,
    input,
    generation_config: { thinking_level: 'low' }, // the evidence is already gathered; long thinking caused timeouts
    response_format: { type: 'text', mime_type: 'application/json', schema },
  };
}
// --- end of shared code ---
module.exports = { MAX_ATTEMPTS, robotsText, robotsAllows, htmlToText, pageTitle, pickLinks, readPage, normalise, readGemini };

#!/usr/bin/env node
// Assembles workflows/competitive-analysis.json from src/*.js. Run: node n8n/build.js
const fs = require('node:fs');
const path = require('node:path');
const { MAX_ATTEMPTS } = require('./src/lib.js');

const source = (name) => fs.readFileSync(path.join(__dirname, 'src', name), 'utf8');
const lib = source('lib.js').split('// --- end of shared code ---')[0];

const BACKEND = 'http://backend:8000/internal';
const USER_AGENT = 'CompetitiveAnalysisPoC/1.0 (recruitment proof of concept)';
const credentials = {
  jwt: { jwtAuth: { id: 'caWebhookJwt0001', name: 'Backend webhook JWT' } },
  backend: { httpHeaderAuth: { id: 'caBackendToken01', name: 'Backend service token' } },
  gemini: { httpHeaderAuth: { id: 'caGeminiApiKey01', name: 'Gemini API key' } },
};

const nodes = [];
const connections = {};
function add(name, type, typeVersion, position, parameters, extra = {}) {
  const id = name.toLowerCase().replace(/[^a-z0-9]+/g, '-');
  nodes.push({ id, name, type: `n8n-nodes-base.${type}`, typeVersion, position, parameters, ...extra });
}
function connect(from, to, output = 0) {
  const main = ((connections[from] ??= { main: [] }).main);
  while (main.length <= output) main.push([]);
  main[output].push({ node: to, type: 'main', index: 0 });
}
const code = (name, file, position) => add(name, 'code', 2, position, { jsCode: `${lib}\n${source(file)}` });

const equals = (leftValue, rightValue, type) => ({
  options: { caseSensitive: true, leftValue: '', typeValidation: 'strict', version: 2 },
  conditions: [{ id: `${rightValue}`, leftValue, rightValue, operator: type === 'boolean' ? { type, operation: 'true', singleValue: true } : { type, operation: 'equals' } }],
  combinator: 'and',
});
const ifOk = (name, position) => add(name, 'if', 2.2, position, { conditions: equals('={{ $json.ok }}', '', 'boolean'), options: {} });

const callBackend = (name, position, route, body, { retry = true } = {}) =>
  add(name, 'httpRequest', 4.2, position, {
    method: 'POST', url: `=${BACKEND}${route}`,
    authentication: 'genericCredentialType', genericAuthType: 'httpHeaderAuth',
    sendBody: true, specifyBody: 'json', jsonBody: `={{ JSON.stringify(${body}) }}`,
    options: { timeout: 110000 },
  }, { credentials: credentials.backend, ...(retry && { retryOnFail: true, maxTries: 3, waitBetweenTries: 2000 }) });

const fetchPage = (name, position, url) =>
  add(name, 'httpRequest', 4.2, position, {
    url, sendHeaders: true, headerParameters: { parameters: [{ name: 'User-Agent', value: USER_AGENT }] },
    options: {
      timeout: 20000,
      batching: { batch: { batchSize: 1, batchInterval: 1000 } },
      redirect: { redirect: { maxRedirects: 5 } },
      response: { response: { fullResponse: true, neverError: true, responseFormat: 'text', outputPropertyName: 'data' } },
    },
  }, { onError: 'continueRegularOutput' });

/**
 * A Gemini call with its own retry loop. Failed items leave by the error output, wait, and come back.
 * $runIndex counts the attempts, and each attempt uses the next model in the item's list.
 * n8n's built-in retry isn't used: it doesn't retry when a node may continue after an error.
 */
function callGemini(name, [x, y]) {
  add(name, 'httpRequest', 4.2, [x, y], {
    method: 'POST', url: 'https://generativelanguage.googleapis.com/v1beta/interactions',
    authentication: 'genericCredentialType', genericAuthType: 'httpHeaderAuth',
    sendHeaders: true, headerParameters: { parameters: [{ name: 'Api-Revision', value: '2026-05-20' }] },
    sendBody: true, specifyBody: 'json',
    jsonBody: '={{ JSON.stringify({ ...$json.request, model: $json.models[$runIndex % $json.models.length] }) }}',
    options: { timeout: 100000, batching: { batch: { batchSize: 1, batchInterval: 3000 } } },
  }, { credentials: credentials.gemini, onError: 'continueErrorOutput' });

  const retry = `Retry? (${name})`;
  const wait = `Wait (${name})`;
  // Retry for up to 10 minutes after the research finished, which fits the backend's 15-minute deadline.
  // A 4xx error other than 429 won't fix itself, so it isn't retried.
  const inTime = "Date.now() - Date.parse($('Collect evidence').first().json.sources[0].fetched_at) < 600000";
  const retryable = `={{ $runIndex < ${MAX_ATTEMPTS - 1} && ${inTime} && !/^4(?!29)\\d\\d/.test($json.error.message || '') }}`;
  add(retry, 'if', 2.2, [x, y + 240], { conditions: equals(retryable, '', 'boolean'), options: {} });
  add(wait, 'wait', 1.1, [x - 110, y + 420], { resume: 'timeInterval', amount: 15, unit: 'seconds' }, { webhookId: wait.toLowerCase().replace(/[^a-z]+/g, '-') });
  connect(name, retry, 1);
  connect(retry, wait, 0);
  connect(wait, name);
  connect(retry, 'Explain Gemini failure', 1);
}

// Entry point, shared by every customer
add('Webhook', 'webhook', 2, [0, 300], { httpMethod: 'POST', path: 'competitive-analysis', authentication: 'jwtAuth', responseMode: 'onReceived', options: {} },
  { webhookId: 'competitive-analysis', credentials: credentials.jwt });
add('Analyze or deliver', 'switch', 3.2, [220, 300], {
  rules: { values: ['analyze', 'deliver'].map((action) => ({ conditions: equals('={{ $json.body.action }}', action, 'string'), renameOutput: true, outputKey: action })) },
  options: {},
});
connect('Webhook', 'Analyze or deliver');

// Analyze
const ANALYSIS = "/analyses/{{ $('Webhook').first().json.body.analysis_id }}";
callBackend('Report running', [440, 200], `${ANALYSIS}/running`, '{ execution_id: $execution.id }');
code('List companies', 'list_companies.js', [660, 200]);
fetchPage('Fetch robots.txt', [880, 200], '={{ $json.robots_url }}');
code('Select homepages', 'select_homepages.js', [1100, 200]);
fetchPage('Fetch homepages', [1320, 200], '={{ $json.url }}');
code('Select pages', 'select_pages.js', [1540, 200]);
fetchPage('Fetch pages', [1760, 200], '={{ $json.url }}');
code('Collect evidence', 'collect_evidence.js', [1980, 200]);
ifOk('Enough evidence?', [2200, 200]);
callGemini('Gemini: extract facts', [2420, 100]);
code('Verify facts', 'verify_facts.js', [2640, 100]);
ifOk('Facts verified?', [2860, 100]);
callGemini('Gemini: write report', [3080, 0]);
code('Prepare result', 'prepare_result.js', [3300, 0]);
ifOk('Report written?', [3520, 0]);
callBackend('Send result', [3740, -100], `${ANALYSIS}/result`, '$json.result');
code('Explain Gemini failure', 'explain_failure.js', [3300, 420]);
callBackend('Report failure', [3740, 420], `${ANALYSIS}/failed`, '{ execution_id: $execution.id, code: $json.code, message: $json.message }');

const chain = ['Report running', 'List companies', 'Fetch robots.txt', 'Select homepages', 'Fetch homepages', 'Select pages', 'Fetch pages',
  'Collect evidence', 'Enough evidence?', 'Gemini: extract facts', 'Verify facts', 'Facts verified?', 'Gemini: write report', 'Prepare result', 'Report written?', 'Send result'];
connect('Analyze or deliver', chain[0], 0);
chain.slice(1).forEach((name, i) => connect(chain[i], name));
['Enough evidence?', 'Facts verified?', 'Report written?'].forEach((name) => connect(name, 'Report failure', 1));

connect('Explain Gemini failure', 'Report failure');

// Deliver: n8n knows only the delivery ID. No retry, so an email can't be sent twice.
callBackend('Ask backend to send email', [440, 500], "/deliveries/{{ $('Webhook').first().json.body.delivery_id }}/send", '{ execution_id: $execution.id }', { retry: false });
connect('Analyze or deliver', 'Ask backend to send email', 1);

// Safety net for unexpected errors in this same workflow
add('Error Trigger', 'errorTrigger', 1, [0, 740], {});
callBackend('Report crashed execution', [220, 740], '/executions/{{ $json.execution.id }}/failed', "{ message: String($json.execution.error?.message || 'Unknown error').slice(0, 500) }");
connect('Error Trigger', 'Report crashed execution');

const workflow = { id: 'competitiveAnlys', name: 'Competitive analysis', active: false, nodes, connections, settings: { executionOrder: 'v1', timezone: 'UTC' }, pinData: {} };
fs.writeFileSync(path.join(__dirname, 'workflows', 'competitive-analysis.json'), JSON.stringify(workflow, null, 2) + '\n');
console.log(`Built workflow with ${nodes.length} nodes`);

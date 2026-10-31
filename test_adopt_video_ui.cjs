// Exercise the actual page script with a minimal DOM and controlled API failures.
// This does not replace visual/browser verification.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const vm = require('node:vm');

class Element {
  constructor(tag) { this.tagName = tag; this.children = []; this.attributes = {}; this._text = ''; }
  set textContent(value) { this._text = String(value); this.children = []; }
  get textContent() { return this._text + this.children.map(c => c.textContent ?? String(c)).join(''); }
  append(...nodes) { this.children.push(...nodes); }
  replaceChildren(...nodes) { this._text = ''; this.children = nodes; }
  setAttribute(key, value) { this.attributes[key] = value; }
  focus() {}
  scrollIntoView() {}
}

function page(responses, hash = '') {
  const elements = new Map(['#detail', '#inspect', '#error', '#checks', '#capacity', '#link-support', '#source-limits', '#jobs', '#consent', '#inspect-button', '#url', '#preview', '#intake-status', '#upload', '#file', '#upload-button'].map(id => [id, new Element('div')]));
  elements.get('#file').files = [];
  const requests = [];
  const document = {
    createElement: tag => new Element(tag),
    createTextNode: text => ({textContent: text}),
    querySelector: selector => elements.get(selector),
  };
  const context = vm.createContext({document, console, navigator: {}, location: {hash},
    fetch: async (url, options = {}) => {
      requests.push({url, options});
      const value = responses[url];
      if (value instanceof Error) throw value;
      if (value === undefined) throw Error('Unexpected API request: ' + url);
      return {ok: true, json: async () => value};
    },
  });
  const html = fs.readFileSync(path.join(__dirname, 'adopt_video.html'), 'utf8');
  const script = html.match(/<script>([\s\S]*?)<\/script>/)[1]
    .replace('refresh();setInterval(refresh,2000);', '');
  vm.runInContext(script, context);
  return {elements, context, requests, render: async job => {
    context.fixtureJob = job;
    await vm.runInContext('selected=fixtureJob.id; capabilities={organize:true,skill_repo:true}; render(fixtureJob)', context);
    return elements.get('#detail');
  }};
}

function job(overrides = {}) {
  return {id: 'VID-0123456789abcdef', title: 'Saved reel', updated: 1,
    state: 'transcript_ready', stage: 'plan', message: 'Transcript ready.',
    stages: ['download', 'audio', 'transcribe', 'plan', 'package'],
    transcript: {status: 'ready'}, files: {segments: '/segments'}, ...overrides};
}

const segments = [{id: 'S0001', start_ms: 0, end_ms: 1000, text: 'Actual transcript evidence.'}];

test('expanded-link readiness reflects the running server capability', () => {
  const ui = page({});
  ui.context.preflight = {tools: {}, whisper_model_present: true, worker_running: true, free_bytes: 10 * 1024**3};
  vm.runInContext('readiness(preflight)', ui.context);
  assert.equal(ui.elements.get('#link-support').hidden, false);
  assert.match(ui.elements.get('#source-limits').textContent, /Up to 20 minutes/);
  ui.context.preflight.capabilities = {public_video_pages: true, long_video: true, repository_references: true, transcript_first: true};
  ui.context.preflight.limits = {minutes: 90, video_mib: 500};
  vm.runInContext('readiness(preflight)', ui.context);
  assert.equal(ui.elements.get('#link-support').hidden, true);
  assert.match(ui.elements.get('#source-limits').textContent, /Up to 90 minutes/);
});

test('a private job link opens its transcript rather than the latest job', async () => {
  const target = job({title: 'Requested pilot'});
  const newer = job({id: 'VID-aaaaaaaaaaaaaaaa', title: 'Newer unrelated video', files: {}});
  const ui = page({'/segments': segments, '/api/video/state': {token: 'fixture', jobs: [newer, target],
    preflight: {tools: {}, worker_running: true, free_bytes: 10 * 1024**3,
      capabilities: {public_video_pages: true, organize: true}}}}, '#' + target.id);
  await vm.runInContext('refresh()', ui.context);
  assert.match(ui.elements.get('#detail').textContent, /Requested pilot/);
  assert.match(ui.elements.get('#detail').textContent, /Actual transcript evidence\./);
  assert.doesNotMatch(ui.elements.get('#detail').textContent, /Newer unrelated video/);
});

function descendants(element) {
  return [element, ...element.children.flatMap(child => child instanceof Element ? descendants(child) : [])];
}

test('a failed secondary artifact does not hide the transcript', async () => {
  const ui = page({'/segments': segments, '/plan': new Error('Plan unavailable')});
  const root = await ui.render(job({state: 'plan_review', files: {segments: '/segments', plan: '/plan'}}));
  assert.match(root.textContent, /Actual transcript evidence\./);
  assert.match(root.textContent, /Plan unavailable/);
});

test('transcript displays before a slow secondary artifact finishes loading', async () => {
  let finishPlan;
  const pending = new Promise(resolve => { finishPlan = resolve; });
  const ui = page({'/segments': segments, '/plan': pending});
  const rendering = ui.render(job({state: 'plan_review', files: {segments: '/segments', plan: '/plan'}}));
  await new Promise(resolve => setImmediate(resolve));
  assert.match(ui.elements.get('#detail').textContent, /Actual transcript evidence\./);
  finishPlan({title: 'Draft plan', goal: 'Review evidence', inputs: [], steps: [],
    success_criteria: [], open_questions: [], structure_principle: 'ICM'});
  await rendering;
});

test('partial transcript remains readable with organize and repo actions gated', async () => {
  const ui = page({'/segments': segments});
  const root = await ui.render(job({state: 'needs_attention', stage: 'transcribe',
    transcript: {status: 'partial', processed_seconds: 30, total_seconds: 60}}));
  assert.match(root.textContent, /Actual transcript evidence\./);
  assert.match(root.textContent, /0:30 of 1:00 processed/);
  assert.match(root.textContent, /Processing stopped; completed text is saved/);
  const buttons = descendants(root).filter(e => e.tagName === 'button').map(e => e.textContent);
  assert(!buttons.includes('Organize transcript'));
  assert(!buttons.includes('Build skill repository'));
});

test('a completed transcript offers organize while preserving literal source text', async () => {
  const ui = page({'/segments': [{...segments[0], text: '<script>untrusted()</script>'}]});
  const root = await ui.render(job());
  assert.match(root.textContent, /<script>untrusted\(\)<\/script>/);
  assert(descendants(root).some(e => e.tagName === 'button' && e.textContent === 'Organize transcript'));
  assert(!descendants(root).some(e => e.tagName === 'script'));
});

test('caption provenance and incomplete coverage are visible and planning stays gated', async () => {
  const ui = page({'/segments': segments});
  const root = await ui.render(job({state: 'needs_attention', stage: 'audio-source',
    transcript: {status: 'partial', origin: 'source_captions', caption_kind: 'auto', language: 'fr',
      translated: true, coverage_note: 'Caption timing does not establish full-source coverage.',
      processed_seconds: 8, total_seconds: 180}, files: {segments: '/segments', transcript: '/text'}}));
  assert.match(root.textContent, /Automatic captions · fr · translated/);
  assert.match(root.textContent, /does not establish full-source coverage/);
  const controls = descendants(root);
  assert(controls.some(e => e.href === '/text?download=1' && e.textContent === 'Download partial TXT'));
  assert(!controls.some(e => e.textContent === 'Organize transcript'));
});

test('repo references show quotes and timestamps without activating unsafe URLs', async () => {
  const ui = page({'/segments': segments, '/references': {note: 'Unverified source claims.',
    repositories: [{url: 'https://github.com/acme/tool', evidence: [{kind: 'transcript',
      segment_id: 'S0001', start_ms: 3540000, quote: '<script>untrusted()</script>'}]},
      {url: 'javascript:untrusted()', evidence: []}],
    unresolved_mentions: [{start_ms: 3550000, quote: 'Another repo is named in speech.'}]}});
  const root = await ui.render(job({files: {segments: '/segments', references: '/references'}}));
  assert.match(root.textContent, /Repositories mentioned/);
  assert.match(root.textContent, /https:\/\/github.com\/acme\/tool/);
  assert.match(root.textContent, /S0001 · 59:00/);
  assert.match(root.textContent, /Another repo is named in speech/);
  assert(!descendants(root).some(e => e.href?.startsWith('javascript:')));
  assert(!descendants(root).some(e => e.tagName === 'script'));
});

test('a failed repo-reference artifact leaves the transcript visible', async () => {
  const ui = page({'/segments': segments, '/references': new Error('References unavailable')});
  const root = await ui.render(job({files: {segments: '/segments', references: '/references'}}));
  assert.match(root.textContent, /Actual transcript evidence\./);
  assert.match(root.textContent, /References unavailable/);
});

test('one explicit consented action inspects then queues only the returned source nonce', async () => {
  const queued = job({state: 'queued', stage: 'captions', files: {}, transcript: {status: 'pending'}});
  const preflight = {tools: {}, worker_running: true, free_bytes: 10 * 1024**3,
    capabilities: {transcript_first: true, public_video_pages: true, long_video: true, repository_references: true}};
  const ui = page({'/api/video/inspect': {preview: {inspection: 'server-source-nonce', title: 'Source preview',
      source_url: 'https://example.org/video', notice: 'Captions or audio only.'}},
    '/api/video/jobs': {job: queued}, '/api/video/state': {token: 'csrf', preflight, jobs: [queued]}});
  ui.elements.get('#url').value = ' https://example.org/video ';
  ui.elements.get('#consent').checked = true;
  vm.runInContext("token='csrf';canTranscribe=true", ui.context);
  await vm.runInContext("document.querySelector('#inspect').onsubmit({preventDefault(){}})", ui.context);
  assert.deepEqual(ui.requests.slice(0, 2).map(r => r.url), ['/api/video/inspect', '/api/video/jobs']);
  assert.deepEqual(JSON.parse(ui.requests[0].options.body), {url: 'https://example.org/video'});
  assert.deepEqual(JSON.parse(ui.requests[1].options.body), {inspection: 'server-source-nonce', confirmed: true});
  assert.equal(ui.requests[1].options.headers['X-Adopt-Token'], 'csrf');
  assert.match(ui.elements.get('#intake-status').textContent, /Transcript job started/);
  assert(!ui.requests.some(r => /organize|build-repo/.test(r.url)));
});

test('source failure never enqueues a job and restores the transcript action', async () => {
  const ui = page({'/api/video/inspect': new Error('Source access was refused: HTTP 403')});
  ui.elements.get('#url').value = 'https://example.org/video';
  ui.elements.get('#consent').checked = true;
  vm.runInContext('canTranscribe=true', ui.context);
  await vm.runInContext("document.querySelector('#inspect').onsubmit({preventDefault(){}})", ui.context);
  assert.equal(ui.requests.length, 1);
  assert.match(ui.elements.get('#error').textContent, /HTTP 403/);
  assert.equal(ui.elements.get('#inspect-button').textContent, 'Download & extract transcript');
  assert.equal(ui.elements.get('#inspect-button').disabled, false);
});

test('an inactive transcript worker or missing source consent cannot start a download', async () => {
  const ui = page({});
  await vm.runInContext("document.querySelector('#inspect').onsubmit({preventDefault(){}})", ui.context);
  assert.match(ui.elements.get('#error').textContent, /worker needs to be ready/);
  vm.runInContext('canTranscribe=true', ui.context);
  await vm.runInContext("document.querySelector('#inspect').onsubmit({preventDefault(){}})", ui.context);
  assert.match(ui.elements.get('#error').textContent, /Confirm that you may download/);
  assert.equal(ui.requests.length, 0);
});

test('live saved-audio recovery shows progress instead of a stopped transcript or duplicate retry', async () => {
  const ui = page({'/segments': segments});
  const root = await ui.render(job({state: 'needs_attention', stage: 'download',
    transcript: {status: 'partial', recovery_status: 'running', processed_seconds: 30, total_seconds: 60}}));
  assert.match(root.textContent, /Updates automatically/);
  assert.doesNotMatch(root.textContent, /Processing stopped/);
  assert(!descendants(root).some(e => e.tagName === 'button' && e.textContent === 'Retry saved job'));
});

test('a recovered transcript is visibly ready while its original automatic failure remains explained', async () => {
  const ui = page({'/segments': segments});
  const root = await ui.render(job({state: 'needs_attention', stage: 'download',
    message: 'Transcript ready from saved audio. The original automatic merge failure remains unresolved.',
    transcript: {status: 'ready', recovery_status: 'complete'},
    files: {segments: '/segments', transcript: '/text', audio: '/audio'}}));
  assert(descendants(root).some(e => e.tagName === 'span' && e.textContent === 'Transcript ready'));
  assert.match(root.textContent, /original automatic merge failure remains unresolved/);
  assert(descendants(root).some(e => e.href === '/text?download=1' && e.textContent === 'Download TXT'));
  assert(descendants(root).some(e => e.href === '/audio?download=1' && e.textContent === 'Download audio'));
  assert(!descendants(root).some(e => e.tagName === 'button' && e.textContent === 'Retry saved job'));
});

test('a consented local file uploads raw, then queues only the returned upload nonce', async () => {
  const queued = job({state: 'queued', stage: 'captions', files: {}, transcript: {status: 'pending'}});
  const preflight = {tools: {}, worker_running: true, free_bytes: 10 * 1024**3,
    capabilities: {transcript_first: true, public_video_pages: true, long_video: true, repository_references: true}};
  const ui = page({'/api/video/upload': {preview: {inspection: 'upload-nonce', title: 'Voice memo.m4a',
      source_url: 'Local file · audio', duration: 75, notice: 'The file stays on this machine.'}},
    '/api/video/jobs': {job: queued}, '/api/video/state': {token: 'csrf', preflight, jobs: [queued]}});
  const file = {name: 'Voice memo.m4a', size: 3 * 1048576};
  ui.elements.get('#file').files = [file];
  ui.elements.get('#consent').checked = true;
  vm.runInContext("token='csrf';canTranscribe=true", ui.context);
  await vm.runInContext("document.querySelector('#upload').onsubmit({preventDefault(){}})", ui.context);
  assert.deepEqual(ui.requests.slice(0, 2).map(r => r.url), ['/api/video/upload', '/api/video/jobs']);
  assert.equal(ui.requests[0].options.body, file);
  assert.equal(ui.requests[0].options.headers['X-Filename'], 'Voice%20memo.m4a');
  assert.equal(ui.requests[0].options.headers['X-Adopt-Token'], 'csrf');
  assert.deepEqual(JSON.parse(ui.requests[1].options.body), {inspection: 'upload-nonce', confirmed: true});
  assert.match(ui.elements.get('#intake-status').textContent, /Transcript job started/);
  assert.match(ui.elements.get('#preview').textContent, /Local file · audio/);
});

test('upload needs a ready worker, consent and a chosen file', async () => {
  const ui = page({});
  await vm.runInContext("document.querySelector('#upload').onsubmit({preventDefault(){}})", ui.context);
  assert.match(ui.elements.get('#error').textContent, /worker needs to be ready/);
  vm.runInContext('canTranscribe=true', ui.context);
  await vm.runInContext("document.querySelector('#upload').onsubmit({preventDefault(){}})", ui.context);
  assert.match(ui.elements.get('#error').textContent, /Confirm that you may transcribe/);
  ui.elements.get('#consent').checked = true;
  await vm.runInContext("document.querySelector('#upload').onsubmit({preventDefault(){}})", ui.context);
  assert.match(ui.elements.get('#error').textContent, /Choose a file first/);
  assert.equal(ui.requests.length, 0);
});

test('a rejected upload never enqueues and restores the upload button', async () => {
  const ui = page({'/api/video/upload': new Error('This file has no readable audio track.')});
  ui.elements.get('#file').files = [{name: 'silent.mp4', size: 1048576}];
  ui.elements.get('#consent').checked = true;
  vm.runInContext('canTranscribe=true', ui.context);
  await vm.runInContext("document.querySelector('#upload').onsubmit({preventDefault(){}})", ui.context);
  assert.equal(ui.requests.length, 1);
  assert.match(ui.elements.get('#error').textContent, /no readable audio/);
  assert.equal(ui.elements.get('#upload-button').textContent, 'Upload & transcribe file');
  assert.equal(ui.elements.get('#upload-button').disabled, false);
});

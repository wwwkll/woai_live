import assert from 'node:assert/strict';
import {randomUUID} from 'node:crypto';
import {readFile, unlink} from 'node:fs/promises';
import test from 'node:test';
import {apply, documentResult, taskMessage} from '../scripts/drama-pipeline-harness.mjs';

const parent = {id: 'main-chat'};
const sequence = ['script', 'director', 'world', 'storyboard', 'image_plan', 'image_prepare', 'image',
                  'image_review', 'keyframe_confirm', 'video_prompt'];
const scope = {project_id: 'project', episode_id: 'episode'};
const adopted = {document_id: 'storyboard-rev1', revision: 1};
const imageReviewRun = `drama-pipeline-${'1'.repeat(32)}`;

test('an early closing brace can be repaired if the two objects have disjoint fields', () => {
  assert.deepEqual(documentResult('{"edits":{"S07接续":"保持镜头"}},"resolutions":{}}'),
    {edits: {S07接续: '保持镜头'}, resolutions: {}});
  assert.throws(() => documentResult('{"edits":{}},"edits":{"S01":"不覆盖"}}'), SyntaxError);
});

test('V5 director dispatch uses the configured instructions and independent document contract', () => {
  const task = {task_id: 'p1', phase: 'ideas', artistic_flow: true, delivery: 'document',
    instruction: '先交独立规划 JSON', outputs: ['初版艺术创作规划']};
  const modern = taskMessage('run', 'chat', task);
  assert.match(modern, /先交独立规划 JSON/);
  assert.doesNotMatch(modern, /发展版独立创意库|以 outputs 中的名称为 JSON 对象的键/);
  const legacy = taskMessage('run', 'chat', {...task, artistic_flow: false});
  assert.match(legacy, /发展版独立创意库/);
});

function released(stage, adoptedDocument, documents, runId = `run-${stage}`) {
  return {...scope, stage, adopted: adoptedDocument, documents, run_id: runId, status: 'released'};
}

test('continuous Harness production waits for the selected keyframe and resumes the same scope', async () => {
  const tools = new Map();
  const requests = [];
  const native = {rootOf: agent => agent};
  apply({get: name => (name === 'subagents' ? native : undefined), on() {},
         tools: {register: tool => tools.set(tool.name, tool)}});
  const run = tools.get('woai_run_director_workflow');
  const originalFetch = globalThis.fetch;
  let confirmed = false;
  const review = released('image_review', adopted, {keyframes: [{segment_id: 'seg-1', status: 'pending'}], waiting: []},
                          imageReviewRun);
  globalThis.fetch = async (url, options) => {
    const path = new URL(url).pathname;
    if (path === '/api/bootstrap') return Response.json({token: 'test'});
    const input = JSON.parse(options.body);
    if (path.endsWith('/query')) return Response.json({ok: true, data: {chain: sequence}});
    assert.equal(input.conversation, parent.id);
    if (path.endsWith('/resume')) return Response.json({ok: true, data: review});
    const stage = input.stage ?? 'world';
    requests.push({stage, input});
    const data = {
      world: released('world', {document_id: 'director'}, {world: {id: 'world-rev1'}}),
      storyboard: released('storyboard', {document_id: 'director'}, {storyboard: {id: adopted.document_id}}),
      image_plan: released('image_plan', adopted, {image_plan: {id: 'plan-rev1'}}),
      image_prepare: released('image_prepare', adopted, {image_requests: ['first-image']}),
      image: {stage: 'image', status: 'ready'},
      image_review: review,
      video_prompt: confirmed ? released('video_prompt', adopted, {video_prompt: {id: 'final-prompt'}}) :
        {status: 'waiting', missing: ['关键帧尚未确认']},
    }[stage];
    return Response.json({ok: true, data});
  };
  try {
    const execution = {agent: parent, rootCallId: 'run-all', signal: AbortSignal.timeout(5000)};
    const waiting = await run.execute({...scope, director_document_id: 'director', segment_id: 'seg-1', through: true}, execution);
    assert.equal(waiting.status, 'waiting');
    assert.deepEqual(requests.map(item => item.stage),
      ['world', 'storyboard', 'image_plan', 'image_prepare', 'image', 'image_review', 'video_prompt']);
    assert.equal(requests[3].input.image_plan_document_id, 'plan-rev1');
    assert.equal(requests[3].input.segment_id, 'seg-1');
    assert.equal(requests[5].input.image_preparation_run_id, 'run-image_prepare');
    assert.equal(requests[6].input.storyboard_document_id, adopted.document_id);
    assert.equal(requests[6].input.segment_id, 'seg-1');
    confirmed = true;
    const final = await run.execute({run_id: imageReviewRun, through: true}, execution);
    assert.equal(final.status, 'released');
    assert.equal(final.steps.at(-1).documents.video_prompt.id, 'final-prompt');
    assert.equal(requests.at(-1).input.request_id, requests.at(-2).input.request_id);
  } finally {
    globalThis.fetch = originalFetch;
  }
});

test('partial generation reviews ready frames and resumes unfinished shots without revisiting completed work', async () => {
  const tools = new Map();
  const native = {rootOf: agent => agent};
  apply({get: name => name === 'subagents' ? native : undefined, on() {},
    tools: {register: tool => tools.set(tool.name, tool)}});
  const run = tools.get('woai_run_director_workflow');
  const initialPrep = `drama-pipeline-${'2'.repeat(32)}`;
  const continuedPrep = `drama-pipeline-${'3'.repeat(32)}`;
  const continuedReview = `drama-pipeline-${'4'.repeat(32)}`;
  const first = released('image_review', adopted, {keyframes: [{id: 'frame-1', segment_id: 'seg-1'}], waiting: []}, imageReviewRun);
  const second = released('image_review', adopted, {keyframes: [{id: 'frame-2', segment_id: 'seg-2'}], waiting: []}, continuedReview);
  const missing = ['S02：缺参考图'];
  const calls = [];
  let supplied = false;
  const originalFetch = globalThis.fetch;
  globalThis.fetch = async (url, options) => {
    const path = new URL(url).pathname;
    if (path === '/api/bootstrap') return Response.json({token: 'test'});
    const input = JSON.parse(options.body);
    let data;
    if (path.endsWith('/query')) {
      data = {chain: sequence};
    } else if (path.endsWith(`/director-run/${initialPrep}/resume`)) {
      data = released('image_prepare', adopted, {image_requests: supplied ? ['A', 'B'] : ['A']},
        supplied ? continuedPrep : initialPrep);
    } else if (path.endsWith('/director-image-jobs')) {
      calls.push(['image', input.image_preparation_run_id]);
      data = supplied ? {status: 'ready'} : {status: 'waiting', reviewable: ['A'], missing};
    } else if (input.stage === 'image_review') {
      calls.push(['review', input.image_preparation_run_id]);
      data = supplied ? {...second, review_runs: [second, first]} : first;
    } else if (input.stage === 'video_prompt') {
      calls.push(['video', input.segment_id, input.request_id]);
      data = released('video_prompt', adopted, {video_prompt: {id: `prompt-${input.segment_id}`}});
    } else {
      throw new Error(`Unexpected request ${path}`);
    }
    return Response.json({ok: true, data});
  };
  try {
    const execution = {agent: parent, rootCallId: 'partial-frames', signal: AbortSignal.timeout(5000)};
    const waiting = await run.execute({run_id: initialPrep, through: true}, execution);
    assert.equal(waiting.status, 'waiting');
    assert.equal(waiting.run_id, initialPrep);
    assert.deepEqual(waiting.missing, missing);
    assert.equal(waiting.review.run_id, imageReviewRun);
    assert.deepEqual(calls, [['image', initialPrep], ['review', initialPrep],
      ['video', 'seg-1', `${imageReviewRun}:video:seg-1`]]);
    supplied = true;
    const complete = await run.execute({run_id: waiting.run_id, through: true}, execution);
    assert.equal(complete.status, 'released');
    assert.deepEqual(calls.slice(3), [['image', continuedPrep], ['review', continuedPrep],
      ['video', 'seg-2', `${continuedReview}:video:seg-2`], ['video', 'seg-1', `${imageReviewRun}:video:seg-1`]]);
    assert.deepEqual(complete.steps[2].documents.keyframes.map(frame => frame.id), ['frame-2', 'frame-1']);
  } finally {
    globalThis.fetch = originalFetch;
  }
});

test('overlapping reviews both connect so queued work cannot block the review holding its slot', async () => {
  const tools = new Map();
  const originalFetch = globalThis.fetch;
  const native = {rootOf: agent => agent};
  const runs = [`drama-pipeline-${'6'.repeat(32)}`, `drama-pipeline-${'7'.repeat(32)}`];
  const connections = new Map();
  apply({get: service => service === 'subagents' ? native : undefined, on() {},
    tools: {register: tool => tools.set(tool.name, tool)}});
  globalThis.fetch = async (url, options) => {
    const path = new URL(url).pathname;
    if (path === '/api/bootstrap') return Response.json({token: 'test'});
    if (path.endsWith('/director-run/start')) return Response.json({ok: true, data: {review_runs: runs.map(run_id => ({
      ...scope, stage: 'image_review', status: 'running', run_id}))}});
    const id = path.split('/').at(-1);
    assert.ok(runs.includes(id));
    return new Promise((resolve, reject) => {
      options.signal.addEventListener('abort', () => reject(options.signal.reason), {once: true});
      connections.set(id, resolve);
      if (connections.size === 2) {
        for (const [runId, accept] of connections) {
          const result = released('image_review', adopted, {keyframes: [], waiting: []}, runId);
          accept(new Response(`data: ${JSON.stringify(result)}\n\n`, {headers: {'content-type': 'text/event-stream'}}));
        }
      }
    });
  };
  try {
    const result = await tools.get('woai_run_director_workflow').execute({...scope, stage: 'image_review'},
      {agent: parent, rootCallId: 'overlap', signal: AbortSignal.timeout(2000)});
    assert.deepEqual([...connections.keys()], runs);
    assert.ok(result.review_runs.every(run => run.status === 'released'));
  } finally {
    globalThis.fetch = originalFetch;
  }
});

test('approved preparation saves the script and instructions before any image submission', async () => {
  const tools = new Map();
  const originalFetch = globalThis.fetch;
  const id = `drama-pipeline-${randomUUID().replaceAll('-', '')}`;
  const script = 'param([switch]$Submit)\n';
  const instructions = '查看需求清单，等待提交。\n';
  const files = [new URL(`../temp/生图批次-${id}.ps1`, import.meta.url),
    new URL(`../temp/生图批次-${id}-说明.md`, import.meta.url)];
  const calls = [];
  const native = {rootOf: agent => agent};
  apply({get: service => service === 'subagents' ? native : undefined, on() {},
    tools: {register: tool => tools.set(tool.name, tool)}});
  globalThis.fetch = async (url) => {
    const path = new URL(url).pathname;
    calls.push(path);
    if (path === '/api/bootstrap') return Response.json({token: 'test'});
    assert.ok(path.endsWith('/director-run/start'));
    return Response.json({ok: true, data: released('image_prepare', adopted,
      {batch_delivery: {script, instructions}}, id)});
  };
  try {
    const result = await tools.get('woai_run_director_workflow').execute({...scope, stage: 'image_prepare'},
      {agent: parent, rootCallId: 'files', signal: AbortSignal.timeout(2000)});
    assert.deepEqual(await Promise.all(files.map(file => readFile(file, 'utf8'))), [script, instructions]);
    assert.ok(result.documents.batch_delivery.files.script.endsWith(`${id}.ps1`));
    assert.deepEqual(calls, ['/api/bootstrap', '/api/drama-mcp/director-run/start']);
  } finally {
    globalThis.fetch = originalFetch;
    await Promise.all(files.map(file => unlink(file).catch(error => { if (error.code !== 'ENOENT') throw error; })));
  }
});

test('the assigned child can read an adopted image and take a local white-model screenshot', async () => {
  const tools = new Map();
  const listeners = new Map();
  const child = {id: 'review-child', ctx: {tools: {restrict: ({allow}) => {
    assert.ok(allow.includes('woai_read_drama_material'));
    return () => {};
  }}}};
  const runId = `drama-pipeline-${'a'.repeat(32)}`;
  const taskId = 'b'.repeat(32);
  const signal = AbortSignal.timeout(5000);
  const pending = {...scope, run_id: runId, status: 'running', stage: 'image_prepare', receipts: [],
                   active: [{task_id: taskId, agent: child.id}]};
  const originalFetch = globalThis.fetch;
  const image = {type: 'image', name: 'capture', mediaType: 'image/png', data: 'sample'};
  let statusStream;
  function finish(status) {
    statusStream.enqueue(new TextEncoder().encode(`data: ${JSON.stringify({...pending, status})}\n\n`));
    statusStream.close();
  }
  const native = {
    rootOf: () => parent, listDescendants: async () => [],
    async startActivation({childId, prompt}) {
      assert.equal(childId, child.id);
      assert.match(prompt[0].text, /woai_read_drama_material/);
      listeners.get('agent/created')({agent: child});
      const tool = tools.get('woai_read_drama_material');
      await assert.rejects(tool.execute({material_id: 'asset:capture'}, {agent: parent, signal}), /子 Agent/);
      const proof = await tool.execute({material_id: 'asset:capture'}, {agent: child, signal});
      assert.deepEqual(tool.output.render({}, proof)[1], {...image, admitted: true});
      const model = await tool.execute({material_id: 'model:base', camera: {position: [5, 3, 5], target: [0, 0, 0]}},
                                       {agent: child, signal});
      assert.ok(model.media[0].data.startsWith('iVBORw0KGgo'));
      assert.equal(model.media[0].admitted, true);
      finish('released');
      return {result: new Promise(() => {})};
    },
  };
  const services = {subagents: native, attachments: {admitPromptContent: async parts =>
    parts.map(part => ({...part, admitted: true}))}};
  apply({get: key => services[key], on: (name, listener) => listeners.set(name, listener),
         tools: {register: tool => tools.set(tool.name, tool)}});
  globalThis.fetch = async (url, options) => {
    const path = new URL(url).pathname;
    if (path === '/api/bootstrap') return Response.json({token: 'test'});
    if (path.endsWith('/start')) return Response.json({ok: true, data: pending});
    if (path.endsWith(`/director-events/${runId}`)) return new Response(new ReadableStream({start(controller) {
      statusStream = controller;
      controller.enqueue(new TextEncoder().encode(`data: ${JSON.stringify(pending)}\n\n`));
    }}), {headers: {'content-type': 'text/event-stream'}});
    if (path.endsWith('/claim')) return Response.json({ok: true, data: {
      task_id: taskId, agent: child.id, project: scope, phase: 'production_evidence_review', delivery: 'tool',
      name: '白模与摆位审核', outputs: ['clause', 'verdict'], clause: {number: '1.3'}, materials: [{id: 'asset:capture'}],
    }});
    if (path.endsWith('/material')) {
      const input = JSON.parse(options.body);
      assert.equal(input.task_id, taskId);
      assert.equal(input.conversation, parent.id);
      assert.equal(input.agent, child.id);
      if (input.view_model) return Response.json({ok: true, data: {name: '主白模', version: '1', model_chain: [
        {objects: [{id: 'b', name: '台阶', shape: 'box', position: [0, 0, 0], size: [2, 1, 2]}]},
      ]}});
      return Response.json({ok: true, data: {name: '截图', media: [image]}});
    }
    if (path.endsWith('/fail')) {
      finish('paused');
      return Response.json({ok: true, data: {}});
    }
    throw new Error(`Unexpected endpoint ${path}`);
  };
  try {
    const run = tools.get('woai_run_director_workflow');
    const result = await run.execute({...scope, stage: 'image_prepare'}, {agent: parent, rootCallId: 'white-audit', signal});
    assert.equal(result.status, 'released');
    await assert.rejects(tools.get('woai_read_drama_material').execute({material_id: 'asset:capture'},
                         {agent: child, signal}), /子 Agent/);
  } finally {
    globalThis.fetch = originalFetch;
  }
});

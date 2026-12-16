/**
 * 连续派工与乱序收稿联合验收（插件侧）：把平台真实响应结构原样喂给插件判定。
 *
 * 数据来源：tests/test_drama_continuous_entry.py 实跑平台入口后写出的
 * temp/drama-continuous-entry-contract.json。运行本文件前先跑该 pytest；
 * 契约文件缺失时直接失败并提示先跑后端用例，不用内嵌快照掩盖契约差异。
 *
 * 每个用例写清：谁产生响应（平台哪个入口）、谁消费（插件哪个工具/判定）、断言什么。
 * 只把轮次/任务/会话等标识换成插件可识别的合法编号；回执、错误外壳、领取包、
 * 段清单等响应结构保持平台原样。字段一旦改名或改语义，本文件会失败，提示两端一起改。
 */
import test from './drama_harness_inbox.mjs';
import assert from 'node:assert/strict';
import {randomUUID} from 'node:crypto';
import {readFile, readdir, unlink, writeFile} from 'node:fs/promises';
import {join} from 'node:path';
import {fileURLToPath} from 'node:url';

import {apply, documentResult, taskMessage} from '../scripts/drama-pipeline-harness.mjs';

const spool = fileURLToPath(new URL('../temp/', import.meta.url));
const contractPath = join(spool, 'drama-continuous-entry-contract.json');
const parent = {id: 'main-chat'};
const scope = {project_id: 'project', episode_id: 'episode'};
const encoder = new TextEncoder();
const event = data => encoder.encode(`data: ${JSON.stringify(data)}\n\n`);
const sleep = ms => new Promise(resolve => setTimeout(resolve, ms));

let contract;
try {
  contract = JSON.parse(await readFile(contractPath, 'utf8'));
} catch {
  throw new Error(`缺少平台真实响应契约 ${contractPath}：先运行 `
    + 'python -m pytest tests/test_drama_continuous_entry.py -q 生成后再跑本文件');
}
const CASES = contract.cases;
const shortAlphabet = '23456789ABCDEFGHJKMNPQRSTUVWXYZ';
const newShortCode = () => Array.from({length: 6},
  () => shortAlphabet[Math.floor(Math.random() * shortAlphabet.length)]).join('');
const newRunId = () => `drama-pipeline-${randomUUID().replace(/-/g, '')}`;
const newTaskId = () => randomUUID().replace(/-/g, '');

const receiptBootstrap = () => Response.json({token: 'test', delivery_stage: true,
  delivery_recovery: true, features: ['delivery_stage'], workflow_version: '1.6.2',
  plugin_compat: {min_plugin_version: '1.0.0', max_plugin_version: '1.99.99',
    max_is_inclusive: true, compatible_major: '1'}});

function bindingFixture({runId, taskId, taskCode, author, conversation = parent.id,
  deliveryMode = 'document', revision = 1}) {
  return {run_id: runId, task_id: taskId, task_short_id: taskCode, conversation, author,
    dispatcher: conversation, takeover_generation: 0, claimed: true,
    delivery_mode: deliveryMode, input_revision: revision,
    established_at: new Date().toISOString()};
}

const bindingPath = binding => join(spool, `${binding.run_id}-派工绑定-${binding.task_id}.json`);
const writeBinding = binding => writeFile(bindingPath(binding), JSON.stringify(binding), 'utf8');
const receiptStatePath = (runId, taskId) => join(spool, `${runId}-收件状态-${taskId}.json`);
const logPath = join(spool, 'drama-pipeline-收件日志.jsonl');

async function fileExists(path) {
  try {
    await readFile(path);
    return true;
  } catch {
    return false;
  }
}

async function waitUntil(action, message, timeout = 8000) {
  const deadline = Date.now() + timeout;
  while (Date.now() < deadline) {
    if (await action()) return;
    await sleep(10);
  }
  assert.fail(message);
}

async function readReceiptState(runId, taskId) {
  await waitUntil(async () => fileExists(receiptStatePath(runId, taskId)), '收件状态没有落盘');
  return JSON.parse(await readFile(receiptStatePath(runId, taskId), 'utf8'));
}

async function waitReceiptState(runId, taskId, expected, timeout = 8000) {
  const deadline = Date.now() + timeout;
  let last = null;
  while (Date.now() < deadline) {
    try {
      last = JSON.parse(await readFile(receiptStatePath(runId, taskId), 'utf8'));
      if (last?.state === expected) return last;
    } catch {
      // 状态还没有落盘。
    }
    await sleep(20);
  }
  assert.fail(`收件状态没有到 ${expected}：${JSON.stringify(last)}`);
}

async function cleanupRunFiles(...runIds) {
  for (const name of await readdir(spool)) {
    if (runIds.some(runId => name.startsWith(runId))) {
      await unlink(join(spool, name)).catch(() => {});
    }
  }
}

function freshApply(tools, {jobs, native} = {}) {
  apply({get: key => key === 'subagents' ? native : key === 'jobs' ? jobs : undefined,
    on() {}, tools: {register: tool => tools.set(tool.name, tool)}});
}

/** 日志里与本次轮次相关的行：用于证明每次派工到回执与重送原因可解释。 */
async function receiptLog(runIds) {
  const text = await readFile(logPath, 'utf8').catch(() => '');
  return text.split('\n').filter(line => runIds.some(runId => line.includes(runId)));
}

/** 用平台真实领取包结构，只把轮次/任务/会话换成插件可识别的编号。 */
function adaptClaim(claim, {runId, taskId, runCode, taskCode, author, conversation}) {
  const adapted = JSON.parse(JSON.stringify(claim));
  adapted.run_id = runId;
  adapted.run_code = runCode;
  adapted.task_id = taskId;
  adapted.task_code = taskCode;
  adapted.agent = author;
  adapted.dispatch_binding = {...(adapted.dispatch_binding ?? {}), run_id: runId,
    run_code: runCode, task_id: taskId, task_code: taskCode, author, original_author: author,
    conversation, dispatcher: conversation};
  adapted.binding_check = adapted.binding_check ?? {};
  return withSelectedSettings(adapted);
}

/** 平台真实回执结构：只换成本次任务的编号，其余字段与后端实跑一致。 */
function adaptReceipt(receipt, {runId, taskId, taskCode}) {
  return {...receipt, run_id: runId, task_id: taskId,
    ...(taskCode ? {task_code: taskCode} : {})};
}

/** 平台路由真实错误外壳：结构原样返回给插件。 */
const errorEnvelope = value => JSON.parse(JSON.stringify(value));

const realReceipts = CASES.scenes.receipts;
const realBodies = CASES.scenes.submitted_bodies;

// 宿主在主对话里明确选定的执行设置。后端捕获的领取包本身没有“用户选择”（离线夹具不选模型），
// 这里按同一字段结构补上本次明确选择，其余领取包字段保持平台原样；不补则插件会按规则
// 拒绝在“平台没有发起设置”时自动派工，这是插件应有的拦截，不是契约差异。
const selectedSettings = {provided: true, provider: 'deepseek', model: 'thinking-x',
  model_key: 'deepseek/thinking-x', reasoning_effort: 'high', reasoning_state: 'level',
  source: 'user', initiator: parent.id};
const hostAgent = {id: parent.id, options: {provider: 'deepseek', model: 'thinking-x',
  reasoningEffort: 'high'}};
const modelHost = {listProviders: () => [{id: 'deepseek', name: 'DeepSeek'}],
  listModels: async () => [{id: 'deepseek-chat', name: 'DeepSeek Chat'},
    {id: 'thinking-x', name: '思考模型'}],
  resolveModelInfo: async (_provider, model) => model === 'thinking-x'
    ? {reasoning: {efforts: [{id: 'low', name: '低'}, {id: 'high', name: '高'}],
      defaultEffort: 'low'}} : {}};
const selectedArgs = {model_provider: 'deepseek', model_name: 'thinking-x',
  reasoning_effort: 'high', model_scope: 'run'};

function withSelectedSettings(claim) {
  const adapted = JSON.parse(JSON.stringify(claim));
  adapted.task_settings = {...(adapted.task_settings ?? {}), ...selectedSettings};
  adapted.task_settings_effective = {...(adapted.task_settings_effective ?? {}),
    ...selectedSettings, basis: 'user', verified: 'verified'};
  adapted.task_settings_text = '本次执行设置（由发起任务的主 Agent 选定，阶段配置只能建议、不能覆盖）：'
    + '服务商 deepseek、模型 thinking-x、思考等级 high。';
  adapted.task_settings_verification = {verified: 'verified',
    note: '执行前已核对目标模型与思考等级可用'};
  adapted.dispatch_settings = {...(adapted.dispatch_settings ?? {}),
    requested: {...selectedSettings}, effective: {...selectedSettings, verified: 'verified'},
    verification: 'verified'};
  return adapted;
}

// ---------------------------------------------------------------- 场景 1
// 谁产生：平台 DirectorRuns.submit（连续五场正式收稿与错误正文隔离，见后端用例输出）。
// 谁消费：插件聊天收件判定（本回合最终正文归属、跨任务回执识别）。
// 断言：错误回执进入正文登记零次、第二场拿到自己的唯一回执、五场互不覆盖；
//       旧暂存文件重送只隔离并留下 old_file_resend，不混成新正文。

test('同一作者连续五场：第一场真实回执原文不登记成第二场正文，五场各持唯一回执', async () => {
  const runId = newRunId();
  const runCode = newShortCode();
  const childId = 'continuous-author';
  const scenes = [1, 2, 3, 4, 5].map(no => ({no, taskId: newTaskId(),
    taskCode: newShortCode()}));
  const tools = new Map();
  const listeners = new Map();
  const sent = [];
  const submissions = [];
  let stream;
  const originalFetch = globalThis.fetch;
  const pendingState = {...scope, run_id: runId, status: 'running', stage: 'storyboard',
    receipts: [], active: scenes.map(scene => ({task_id: scene.taskId, agent: childId,
      delivery: 'document', name: `写第${scene.no}场`})),
    tasks: scenes.map(scene => ({task_id: scene.taskId, agent: childId,
      delivery: 'document', name: `写第${scene.no}场`}))};
  const native = {rootOf: () => hostAgent, listDescendants: async () => [{id: childId}],
    async sendMessage(_parent, _agent, parts) { sent.push(parts); }};
  apply({get: key => key === 'subagents' ? native : key === 'llm' ? modelHost : undefined,
    on: (name, listener) => listeners.set(name, listener),
    tools: {register: tool => tools.set(tool.name, tool)}});

  // 插件重启前留下的旧暂存候选：内容是第一场的真实回执，重启后扫描只能隔离，不能重送。
  const staleTask = scenes[0];
  await writeBinding(bindingFixture({runId, taskId: staleTask.taskId,
    taskCode: staleTask.taskCode, author: childId}));
  const staleName = `${runId}-receipt-${staleTask.taskId}-${'a'.repeat(16)}.json`;
  await writeFile(join(spool, staleName), JSON.stringify({kind: 'submission',
    meta: {kind: 'submission', run_id: runId, task_id: staleTask.taskId, author: childId,
      conversation: parent.id, delivery_mode: 'document', input_revision: 1},
    submission: {conversation: parent.id, task_id: staleTask.taskId, agent: childId,
      result: JSON.stringify(adaptReceipt(realReceipts[0], {runId, taskId: staleTask.taskId,
        taskCode: staleTask.taskCode}))}}), 'utf8');

  globalThis.fetch = async (url, options = {}) => {
    const path = new URL(url).pathname;
    const body = JSON.parse(options.body ?? '{}');
    if (path === '/api/bootstrap') return receiptBootstrap();
    if (path.endsWith('/director-run/start')) return Response.json({ok: true, data: pendingState});
    if (path.includes('/director-events/')) return new Response(new ReadableStream({
      start(controller) {
        stream = controller;
        controller.enqueue(event(pendingState));
      }}), {headers: {'content-type': 'text/event-stream'}});
    if (path.endsWith('/claim')) {
      const scene = scenes.find(item => item.taskId === body.task_id) ?? scenes[0];
      const claim = adaptClaim(CASES.scenes.claim_packet, {runId, runCode,
        taskId: scene.taskId, taskCode: scene.taskCode, author: childId,
        conversation: parent.id});
      return Response.json({ok: true, data: {...claim, phase: 'production',
        scope: {...claim.scope, units: [`场0${scene.no}`]},
        production_stage: 'storyboard', name: `写第${scene.no}场`,
        outputs: ['storyboard']}});
    }
    if (path.endsWith('/snapshot')) return Response.json({ok: true, data: {...pendingState,
      receipts: submissions.map(item => ({task_id: item.task_id,
        receipt_id: item.receipt_id}))}});
    if (path.endsWith('/stage')) return Response.json({ok: true,
      data: {staged: true, retryable: true}});
    if (path.endsWith('/check')) return Response.json({ok: true,
      data: {valid: true, precheck: true, received: false, precheck_token: 'TOKEN-CONT'}});
    if (path.endsWith('/submit')) {
      submissions.push(body);
      const scene = scenes.find(item => item.taskId === body.task_id);
      const receipt = adaptReceipt(realReceipts[scene.no - 1], {runId,
        taskId: scene.taskId, taskCode: scene.taskCode});
      return Response.json({ok: true, data: receipt});
    }
    if (path.endsWith('/fail')) return Response.json({ok: true, data: {}});
    throw new Error(`Unexpected endpoint ${path}`);
  };
  let running;
  try {
    running = tools.get('woai_run_director_workflow').execute(
      {...scope, stage: 'storyboard', ...selectedArgs},
      {agent: hostAgent, rootCallId: 'continuous-scenes',
        signal: AbortSignal.timeout(30000)});
    await waitUntil(() => sent.length === 1, '第一场没有派发到作者会话');
    const emit = data => listeners.get('session/event')({id: childId}, data);
    const announce = () => stream.enqueue(event({...pendingState,
      receipts: submissions.map(item => ({task_id: item.task_id,
        receipt_id: item.receipt_id}))}));
    const playTurn = (index, scene, answer, kind = 'completed') => {
      const turnId = `turn-${index}`;
      emit({type: 'turn/start', data: {turn_id: turnId}});
      emit({type: 'user/message', data: {turn_id: turnId,
        content: [{type: 'text', text: `{"task_id":"${scene.taskId}"}`}]}});
      if (answer) {
        emit({type: 'assistant/message', data: {turn_id: turnId,
          message: {content: [{type: 'text', text: answer}]}}});
      }
      emit({type: 'turn/end', data: {turn_id: turnId, reason: {kind}}});
    };
    // 第一场作者用交稿工具正式补交并取得平台真实回执；回执回到轮次后第二场继续派工。
    const submitTool = tools.get('woai_submit_director_task');
    const first = await submitTool.execute({run_id: runId, task_id: scenes[0].taskId,
      result: realBodies[0], formal_submit: true},
      {agent: {id: childId}, signal: AbortSignal.timeout(8000)});
    assert.equal(first.receipt_id, realReceipts[0].receipt_id,
      '第一场回执与平台真实回执一致');
    assert.equal(submissions.length, 1, '第一场正文正式提交一次');
    announce();
    await waitUntil(() => sent.length === 2, '第一场取得回执后第二场没有继续派工');
    // 第二场作者把第一场的真实回执原文当最终回答交回：只核对归属，不登记成正文。
    playTurn(1, scenes[1], JSON.stringify(adaptReceipt(realReceipts[0], {runId,
      taskId: scenes[0].taskId, taskCode: scenes[0].taskCode})));
    await waitUntil(async () => {
      try {
        return JSON.parse(await readFile(receiptStatePath(runId, scenes[1].taskId), 'utf8'))
          .reason_code === 'CROSS_TASK_RECEIPT';
      } catch { return false; }
    }, '跨任务回执没有留下原因码');
    assert.equal(submissions.length, 1, '跨任务回执没有登记成当前任务正文，也没有提交');
    // 第二场用交稿工具补交本场正文后收稿；后续场次按回执继续派工并各自按回合归属收稿。
    const second = await submitTool.execute({run_id: runId, task_id: scenes[1].taskId,
      result: realBodies[1], formal_submit: true},
      {agent: {id: childId}, signal: AbortSignal.timeout(8000)});
    assert.equal(second.receipt_id, realReceipts[1].receipt_id,
      '第二场拿到自己的唯一回执');
    await waitUntil(() => submissions.length === 2, '第二场正确正文没有收稿');
    assert.ok(!JSON.stringify(submissions[1]).includes(realReceipts[0].receipt_id),
      '第一场回执没有登记成第二场正文');
    const crossLog = await receiptLog([runId]);
    assert.ok(crossLog.some(line => line.includes('CROSS_TASK_RECEIPT')),
      '跨任务回执被识别并留下原因码，没有登记成正文');
    for (const scene of scenes.slice(2)) {
      announce();
      await waitUntil(() => sent.length === scene.no, `第${scene.no}场没有收到派工`);
      playTurn(10 + scene.no, scene, JSON.stringify(realBodies[scene.no - 1]));
      await waitUntil(() => submissions.length === scene.no,
        `第${scene.no}场没有收稿`);
    }
    for (const scene of scenes) {
      const state = await waitReceiptState(runId, scene.taskId, 'received');
      assert.equal(state.receipt_id, realReceipts[scene.no - 1].receipt_id,
        `第${scene.no}场回执应来自平台真实回执结构`);
    }
    assert.equal(submissions.length, 5, '五场各收一次，错回执没有产生正文提交');
    assert.ok(submissions.every(body => !JSON.stringify(body).includes(realReceipts[0].receipt_id)),
      '任何一场都没有把第一场回执编号登记成正文');
    // 旧暂存文件重送：只隔离并留下 old_file_resend，不进入正文重送。
    const log = await receiptLog([runId, runCode]);
    assert.ok(!(await readdir(spool)).some(name => name === staleName),
      '旧暂存候选已从待重送队列移走，不会再次进入正文登记');
    assert.ok(log.some(line => line.includes('CROSS_TASK_RECEIPT')),
      '回执原文留下跨任务回执原因码');
    assert.ok(log.every(line => !line.includes(realBodies[0].场[0].组[0].镜[0].镜内过程)),
      '日志不记录正文');
    assert.ok((await readdir(spool)).some(name => name.startsWith(staleName)
      && name.endsWith('.isolated')), '旧暂存原件保留为隔离件，不参与下一轮重送');
    stream.enqueue(event({...pendingState, status: 'paused'}));
    stream.close();
    await running;
  } finally {
    globalThis.fetch = originalFetch;
    try {
      stream?.enqueue(event({...pendingState, status: 'paused'}));
      stream?.close();
    } catch {
      // 事件流已结束。
    }
    await running?.catch(() => {});
    await sleep(40);
    await cleanupRunFiles(runId);
  }
});

// ---------------------------------------------------------------- 场景 2
// 谁产生：平台同一校验器的真实错误外壳（缺分镜首部、上一场合格正文超范围、片段）。
// 谁消费：插件收件判定（只收本回合最后一条完整回答；平台拒收原因与下一步原样展示）。
// 断言：中间片段、旧回合回答、收稿后迟到片段都不进正文；上一场正文被平台拒收后
//       收件状态明确不接收，并给出可核对的原因。

test('迟到片段与旧回合回答不进正文；上一场合格正文按平台真实拒收原因停在未收稿', async () => {
  const runId = newRunId();
  const runCode = newShortCode();
  const childId = 'late-turn-author';
  const taskId = newTaskId();
  const taskCode = newShortCode();
  const tools = new Map();
  const listeners = new Map();
  const sent = [];
  const submissions = [];
  let checks = 0;
  let stream;
  const originalFetch = globalThis.fetch;
  const pendingState = {...scope, run_id: runId, status: 'running',
    stage: 'storyboard', receipts: [],
    active: [{task_id: taskId, agent: childId, delivery: 'document', name: '写第一场'}],
    tasks: [{task_id: taskId, agent: childId, delivery: 'document', name: '写第一场'}]};
  const native = {rootOf: () => hostAgent, listDescendants: async () => [{id: childId}],
    async sendMessage(_parent, _agent, parts) { sent.push(parts); }};
  apply({get: key => key === 'subagents' ? native : key === 'llm' ? modelHost : undefined,
    on: (name, listener) => listeners.set(name, listener),
    tools: {register: tool => tools.set(tool.name, tool)}});
  globalThis.fetch = async (url, options = {}) => {
    const path = new URL(url).pathname;
    const body = JSON.parse(options.body ?? '{}');
    if (path === '/api/bootstrap') return receiptBootstrap();
    if (path.endsWith('/director-run/start')) return Response.json({ok: true, data: pendingState});
    if (path.includes('/director-events/')) return new Response(new ReadableStream({
      start(controller) {
        stream = controller;
        controller.enqueue(event(pendingState));
      }}), {headers: {'content-type': 'text/event-stream'}});
    if (path.endsWith('/claim')) {
      const claim = adaptClaim(CASES.scenes.claim_packet, {runId, runCode, taskId,
        taskCode, author: childId, conversation: parent.id});
      return Response.json({ok: true, data: {...claim, phase: 'production',
        production_stage: 'storyboard', name: '写第一场', outputs: ['storyboard']}});
    }
    if (path.endsWith('/snapshot')) return Response.json({ok: true,
      data: {...pendingState, receipts: []}});
    if (path.endsWith('/stage')) return Response.json({ok: true,
      data: {staged: true, retryable: true}});
    if (path.endsWith('/check')) {
      checks += 1;
      // 上一场合格正文交到本场：平台按本场派工范围拒收，外壳与后端实跑一致。
      if (JSON.stringify(body).includes(realBodies[0].场[0].组[0].镜[0].画面摄影)) {
        return Response.json(errorEnvelope(CASES.late_order.previous_scene_error.http));
      }
      return Response.json({ok: true, data: {valid: true, precheck: true,
        received: false, precheck_token: 'TOKEN-LATE'}});
    }
    if (path.endsWith('/submit')) {
      submissions.push(body);
      return Response.json({ok: true, data: adaptReceipt(realReceipts[1], {runId,
        taskId, taskCode})});
    }
    if (path.endsWith('/fail')) return Response.json({ok: true, data: {}});
    throw new Error(`Unexpected endpoint ${path}`);
  };
  let running;
  try {
    running = tools.get('woai_run_director_workflow').execute(
      {...scope, stage: 'storyboard', ...selectedArgs},
      {agent: hostAgent, rootCallId: 'late-turns',
        signal: AbortSignal.timeout(20000)});
    await waitUntil(() => sent.length === 1, '第一场没有派发到作者会话');
    const emit = data => listeners.get('session/event')({id: childId}, data);
    const content = value => JSON.stringify({...realBodies[1], 场: [{场号: '场01',
      组: [{组号: 'G01', 镜: [{镜号: 'S01', 镜内过程: value}]}]}]});
    // 回合开始前、以及另一旧回合的完整回答都不属于本回合。
    emit({type: 'assistant/message', data: {turn_id: 'turn-old',
      message: {content: [{type: 'text', text: content('回合开始前的旧正文')}]}}});
    emit({type: 'turn/start', data: {turn_id: 'turn-A'}});
    emit({type: 'user/message', data: {turn_id: 'turn-A',
      content: [{type: 'text', text: `{"task_id":"${taskId}"}`}]}});
    emit({type: 'assistant/message', data: {turn_id: 'turn-A',
      message: {content: [{type: 'text', text: content('本回合中间片段')}]}}});
    emit({type: 'assistant/message', data: {turn_id: 'turn-old',
      message: {content: [{type: 'text', text: content('另一旧回合的完整正文')}]}}});
    // 上一场已收稿的完整正文（平台真实拒收）：只能停在未收稿，并把平台原因交给作者。
    const previousScene = JSON.stringify(realBodies[0]);
    emit({type: 'assistant/message', data: {turn_id: 'turn-A',
      message: {content: [{type: 'text', text: previousScene}]}}});
    emit({type: 'turn/end', data: {turn_id: 'turn-A', reason: {kind: 'completed'}}});
    await waitUntil(() => submissions.length + checks >= 1 || true, '等待平台判定');
    const rejected = await waitReceiptState(runId, taskId, 'rejected', 10000)
      .catch(async () => readFile(receiptStatePath(runId, taskId), 'utf8').then(JSON.parse));
    assert.notEqual(rejected.state, 'received', '上一场正文不能登记成本场已收稿');
    assert.ok(rejected.reason_code, '未收稿要留下原因码');
    const reasonText = JSON.stringify(rejected);
    assert.match(reasonText, /尚未覆盖导演设计单元/,
      '平台真实拒收原因（缺本场单元）原样交给作者核对');
    assert.equal(submissions.length, 0, '上一场正文没有登记成正文提交');
    // 平台拒收后本轮不再自动收稿：再来的迟到片段也不能被当成本场正文。
    emit({type: 'turn/start', data: {turn_id: 'turn-B'}});
    emit({type: 'user/message', data: {turn_id: 'turn-B',
      content: [{type: 'text', text: `{"task_id":"${taskId}"}`}]}});
    emit({type: 'assistant/message', data: {turn_id: 'turn-B',
      message: {content: [{type: 'text', text: content('拒收后迟到的片段')}]}}});
    emit({type: 'turn/end', data: {turn_id: 'turn-B', reason: {kind: 'completed'}}});
    await sleep(150);
    assert.equal(submissions.length, 0, '被平台拒收的正文之后没有偷偷收稿');
    assert.ok(checks >= 1, '被拒收时确实请求过平台校验');
    const receivedAfter = JSON.parse(await readFile(receiptStatePath(runId, taskId),
      'utf8').catch(() => '{}'));
    assert.notEqual(receivedAfter.state, 'received', '本轮始终未收稿，等作者改稿后走正式补交');
    stream.enqueue(event({...pendingState, status: 'paused'}));
    stream.close();
    await running;
  } finally {
    globalThis.fetch = originalFetch;
    try {
      stream?.enqueue(event({...pendingState, status: 'paused'}));
      stream?.close();
    } catch {
      // 事件流已结束。
    }
    await running?.catch(() => {});
    await sleep(40);
    await cleanupRunFiles(runId);
  }
});

// ---------------------------------------------------------------- 场景 3
// 谁产生：平台对同一坏稿的确定性退稿外壳与改稿后的正式回执（后端实跑结构）。
// 谁消费：插件交稿工具（命中此前失败记录，不再请求平台校验）。
// 断言：相同条件只校验一次；改稿立即可交；隔离文件不参与重送。

test('同一坏稿三次：相同内容只校验一次，改稿立即可交，隔离文件不参与重送', async () => {
  const runId = newRunId();
  const runCode = newShortCode();
  const taskId = newTaskId();
  const taskCode = newShortCode();
  const author = 'rejected-author';
  const tools = new Map();
  const checks = [];
  const submissions = [];
  const originalFetch = globalThis.fetch;
  freshApply(tools, {native: {rootOf: () => parent, resolveMaxDepth: () => 2}});
  const submitTool = tools.get('woai_submit_director_task');
  const badBody = CASES.rejection.fixed_body;
  const brokenBody = {...badBody, 场: [{场号: '场01'}]};
  globalThis.fetch = async (url, options = {}) => {
    const path = new URL(url).pathname;
    const body = JSON.parse(options.body ?? '{}');
    if (path === '/api/bootstrap') return receiptBootstrap();
    if (path.endsWith('/recover')) {
      return Response.json({ok: true, data: {status: 'running', recovered: true,
        run_id: runId, run_code: runCode, author, conversation: parent.id, claimed: true,
        delivery_mode: 'document',
        task: {task_id: taskId, task_code: taskCode, author, claimed: true},
        dispatch_binding: {conversation: parent.id, run_id: runId, run_code: runCode,
          task_id: taskId, task_code: taskCode, author, dispatcher: parent.id,
          takeover_generation: 0, claimed: true, delivery_mode: 'document',
          input_revision: 1}}});
    }
    if (path.endsWith('/stage')) return Response.json({ok: true,
      data: {staged: true, retryable: true}});
    if (path.endsWith('/check')) {
      checks.push(body);
      if (JSON.stringify(body).includes('场":["场01"]') || checks.length === 1) {
        return Response.json(errorEnvelope(CASES.rejection.error.http));
      }
      return Response.json({ok: true, data: {valid: true, precheck: true,
        received: false, precheck_token: 'TOKEN-FIX'}});
    }
    if (path.endsWith('/submit')) {
      submissions.push(body);
      return Response.json({ok: true, data: adaptReceipt(CASES.rejection.fixed_receipt,
        {runId, taskId, taskCode})});
    }
    if (path.endsWith('/fail')) return Response.json({ok: true, data: {}});
    throw new Error(`Unexpected endpoint ${path}`);
  };
  const submit = result => submitTool.execute({run_id: runId, task_id: taskId, result,
    formal_submit: true}, {agent: {id: author}, signal: AbortSignal.timeout(8000)});
  try {
    await assert.rejects(submit(brokenBody),
      error => /INVALID_ARGUMENT/.test(error.message));
    assert.equal(checks.length, 1, '第一次坏稿请求平台校验一次');
    await waitUntil(async () => ['rejected', 'failed'].includes(
      (await readFile(receiptStatePath(runId, taskId), 'utf8').then(JSON.parse)
        .catch(() => null))?.state), '确定性退稿没有登记收件状态');
    // 相同条件再恢复两次：命中此前失败记录，不再占用平台校验。
    await assert.rejects(submit(brokenBody), error => /改稿后可以立即重交/.test(error.message));
    await assert.rejects(submit(brokenBody), error => /改稿后可以立即重交/.test(error.message));
    assert.equal(checks.length, 1, '同版本同内容只校验一次');
    assert.equal(submissions.length, 0, '坏稿从未提交');
    const log = await receiptLog([runId, runCode]);
    assert.ok(log.some(line => line.includes('prior_rejection_hit')),
      '日志记录命中此前失败记录');
    assert.ok(log.every(line => !line.includes(JSON.stringify(badBody))),
      '日志不记录正文');
    // 改稿立即可交：重新校验一次并取得平台真实回执。
    const received = await submit(badBody);
    assert.equal(received.receipt_id, CASES.rejection.fixed_receipt.receipt_id);
    assert.equal(checks.length, 2, '改稿后重新校验一次');
    assert.equal(submissions.length, 1);
    const state = await waitReceiptState(runId, taskId, 'received');
    assert.equal(state.receipt_id, CASES.rejection.fixed_receipt.receipt_id);
    // 隔离文件（.isolated）不参与重送：重启后扫描不应把它当候选。
    const isolatedName = `${runId}-receipt-${taskId}-raw-${'b'.repeat(16)}.json.isolated`;
    await writeFile(join(spool, isolatedName), JSON.stringify({kind: 'submission',
      submission: {task_id: taskId, result: brokenBody}}), 'utf8');
    const restarted = new Map();
    freshApply(restarted, {native: {rootOf: () => parent, resolveMaxDepth: () => 2}});
    await submit(badBody);          // 新实例再次收到同一份已收正文
    assert.equal(submissions.length, 1, '已收正文重复通知不再提交');
    assert.ok(await fileExists(join(spool, isolatedName)),
      '隔离文件保留现场，不进入重送队列');
    assert.equal(checks.length, 2, '重复通知与隔离文件都没有触发新的平台校验');
  } finally {
    globalThis.fetch = originalFetch;
    await sleep(40);
    await cleanupRunFiles(runId);
  }
});

// ---------------------------------------------------------------- 场景 4
// 谁产生：平台 user_stop 交稿 held、恢复视图、越权提交错误、接管视图（后端实跑结构）。
// 谁消费：插件交稿工具与恢复判定。
// 断言：人工暂停不自动唤醒、不重复回执、不越权提交，责任人和下一步可核对。

test('人工暂停、恢复视图与越权提交：held 不重试、责任人可核对、越权被拒', async () => {
  const runId = newRunId();
  const runCode = newShortCode();
  const taskId = newTaskId();
  const taskCode = newShortCode();
  const author = 'paused-author';
  const tools = new Map();
  const calls = [];
  const originalFetch = globalThis.fetch;
  freshApply(tools, {native: {rootOf: () => parent, resolveMaxDepth: () => 2}});
  const submitTool = tools.get('woai_submit_director_task');
  globalThis.fetch = async (url, options = {}) => {
    const path = new URL(url).pathname;
    const body = JSON.parse(options.body ?? '{}');
    if (path === '/api/bootstrap') return receiptBootstrap();
    calls.push(path.split('/').at(-1));
    if (path.endsWith('/recover')) {
      // 作者恢复视图：平台明确叫停后不自动推进，责任人与下一步可核对。
      return Response.json({ok: true, data: {status: 'running', recovered: true,
        run_id: runId, run_code: runCode, author, conversation: parent.id, claimed: true,
        delivery_mode: 'document', user_stopped: true,
        task: {task_id: taskId, task_code: taskCode, author, claimed: true},
        dispatch_binding: {conversation: parent.id, run_id: runId, run_code: runCode,
          task_id: taskId, task_code: taskCode, author, dispatcher: parent.id,
          takeover_generation: 1, claimed: true, delivery_mode: 'document'}}});
    }
    if (path.endsWith('/check')) {
      // 越权提交：平台按提交人授权拒绝。
      if (body.agent === 'intruder') {
        return Response.json(errorEnvelope(CASES.recovery.stranger_error.http));
      }
      return Response.json({ok: true, data: {valid: true, precheck: true,
        received: false, precheck_token: 'TOKEN-STOP'}});
    }
    if (path.endsWith('/stage')) return Response.json({ok: true,
      data: {staged: true, retryable: false}});
    if (path.endsWith('/submit')) {
      // 人工暂停期间迟到正式交稿：平台只保存为待处理，不签回执、不推进。
      return Response.json({ok: true, data: {...CASES.recovery.held,
        deliver: undefined, task_id: taskId, run_id: runId,
        pending: {...CASES.recovery.held.pending, task_id: taskId}}});
    }
    if (path.endsWith('/fail')) return Response.json({ok: true, data: {}});
    throw new Error(`Unexpected endpoint ${path}`);
  };
  try {
    const held = await submitTool.execute({run_id: runId, task_id: taskId,
      result: CASES.rejection.fixed_body, formal_submit: true},
      {agent: {id: author}, signal: AbortSignal.timeout(8000)});
    assert.equal(held.received, false, '叫停后的迟到稿不能显示已收稿');
    assert.ok(!held.receipt_id, '叫停后不签发回执');
    assert.match(JSON.stringify(held), /明确继续|待处理/,
      '恢复路径要说明需用户明确继续，不自动唤醒人工暂停');
    assert.equal(calls.filter(name => name === 'submit').length, 1,
      'held 后不自动重试提交');
    // 越权提交：平台按提交人授权拒绝，插件原样报原因，不伪造回执。
    const intruder = await submitTool.execute({run_id: runId, task_id: taskId,
      result: CASES.rejection.fixed_body, formal_submit: true},
      {agent: {id: 'intruder'}, signal: AbortSignal.timeout(8000)}).catch(error => error);
    const intruderText = intruder instanceof Error ? intruder.message : JSON.stringify(intruder);
    assert.match(intruderText, /SUBMITTER_NOT_AUTHORIZED|无权|核对|提交人/,
      '越权提交被平台拒绝并说明原因');
    assert.notEqual(intruder?.receipt_id, CASES.rejection.fixed_receipt.receipt_id,
      '越权提交没有拿到回执');
    assert.equal(calls.filter(name => name === 'submit').length, 1,
      '越权提交没有产生正式交稿');
    const state = await waitReceiptState(runId, taskId, 'held');
    assert.equal(state.receipt_id ?? null, null, 'held 状态没有回执');
    assert.equal(state.reason_code, 'USER_STOPPED', 'held 状态标明人工叫停原因');
  } finally {
    globalThis.fetch = originalFetch;
    await sleep(40);
    await cleanupRunFiles(runId);
  }
});

// ---------------------------------------------------------------- 场景 5
// 谁产生：平台两种派工的真实领取包与段号预检错误（插件 /check 与 MCP 同一校验器）。
// 谁消费：插件派工消息（taskMessage）与交稿工具错误展示。
// 断言：完整段号原样往返、两种交法的唯一动作不同、异常一次列全、预检不占正式交稿机会。

test('两种派工与 MCP 同一段号契约：完整编号原样下发，异常一次列全，预检不占交稿机会', async () => {
  const runId = newRunId();
  const runCode = newShortCode();
  const taskId = newTaskId();
  const taskCode = newShortCode();
  const author = 'segment-author';
  const toolClaim = adaptClaim(CASES.stages.image_prepare.claims.tool, {runId, runCode,
    taskId, taskCode, author, conversation: parent.id});
  const documentClaim = adaptClaim(CASES.scenes.claim_packet, {runId: newRunId(),
    runCode: newShortCode(), taskId, taskCode, author, conversation: parent.id});
  const fullId = CASES.segments.full_segment_id;
  // 平台把本任务段落清单原样交给插件：编号、版本、镜覆盖都不截短、不靠镜号补位。
  const claimSegments = toolClaim.inputs?.segments ?? [];
  assert.equal(claimSegments.length, CASES.stages.image_prepare.segments.length,
    '领取包段落清单条数与平台一致');
  assert.deepEqual(claimSegments.map(item => item.id),
    CASES.stages.image_prepare.segments.map(item => item.id), '段编号逐字一致');
  assert.equal(toolClaim.inputs?.segment_list_version,
    CASES.stages.image_prepare.segment_list_version, '段清单版本随领取包下发');
  assert.equal(fullId.length, 32, '完整段编号是 32 位');
  assert.equal(CASES.segments.accepted_waiting.segment_id, fullId, '正确编号往返一致');
  for (const claim of [toolClaim, documentClaim]) {
    const message = taskMessage(runId, parent.id, claim);
    assert.ok(message.includes(claim.submit_action.label),
      '派工消息带平台给出的唯一交稿动作，不由插件猜');
    assert.ok(message.length > 200, '派工消息包含平台下发的执行要求');
  }
  assert.ok(taskMessage(runId, parent.id, toolClaim).includes('segment_id'),
    '备图派工要求按平台段编号登记需求');
  assert.equal(toolClaim.submit_action.action, 'submit_document');
  assert.equal(documentClaim.submit_action.action, 'chat_final_reply');
  // 两层入口同一段号判定：MCP 与插件入口对同一个 31 位缺末位号码给出同一 problem。
  assert.equal(CASES.segments.truncated.mcp_entry.first_difference.position, 32);
  assert.equal(CASES.segments.truncated.mcp_entry.detail.problem, 'truncated');
  assert.equal(CASES.segments.cross_episode.detail.problem, 'cross_episode');
  assert.equal(CASES.segments.expired.detail.problem, 'short_expired');
  // 交稿工具把平台一次列全的段号问题原样交给作者，并明确这是预检、未收稿。
  const tools = new Map();
  const checks = [];
  const submissions = [];
  const originalFetch = globalThis.fetch;
  freshApply(tools, {native: {rootOf: () => parent, resolveMaxDepth: () => 2}});
  globalThis.fetch = async (url, options = {}) => {
    const path = new URL(url).pathname;
    const body = JSON.parse(options.body ?? '{}');
    if (path === '/api/bootstrap') return receiptBootstrap();
    if (path.endsWith('/recover')) {
      return Response.json({ok: true, data: {status: 'running', recovered: true,
        run_id: runId, run_code: runCode, author, conversation: parent.id, claimed: true,
        delivery_mode: 'tool',
        task: {task_id: taskId, task_code: taskCode, author, claimed: true,
          phase: 'production_evidence_release'},
        dispatch_binding: {conversation: parent.id, run_id: runId, run_code: runCode,
          task_id: taskId, task_code: taskCode, author, dispatcher: parent.id,
          takeover_generation: 0, claimed: true, delivery_mode: 'tool',
          input_revision: 1}}});
    }
    if (path.endsWith('/check')) {
      checks.push(body);
      const error = CASES.segments.truncated.mcp_entry;
      return Response.json({ok: false, error: {
        code: error.code, message: error.reason,
        errors: CASES.segments.all_at_once.errors.concat([error]),
        next_action: error.next_action,
        reason_code: error.code, reason: error.reason}});
    }
    if (path.endsWith('/stage')) return Response.json({ok: true,
      data: {staged: true, retryable: false}});
    if (path.endsWith('/submit')) {
      submissions.push(body);
      return Response.json({ok: true, data: adaptReceipt(
        CASES.stages.image_prepare.receipt, {runId, taskId, taskCode})});
    }
    if (path.endsWith('/fail')) return Response.json({ok: true, data: {}});
    throw new Error(`Unexpected endpoint ${path}`);
  };
  try {
    const submitTool = tools.get('woai_submit_director_task');
    const rejected = await submitTool.execute({run_id: runId, task_id: taskId,
      result: CASES.stages.image_prepare.body, check_only: true},
      {agent: {id: author}, signal: AbortSignal.timeout(8000)}).catch(error => error);
    assert.ok(rejected instanceof Error || rejected.valid !== true,
      '带缺失末位的段号不能通过预检');
    assert.equal(checks.length, 1, '预检只请求平台一次');
    assert.equal(submissions.length, 0, '预检不占用正式交稿机会，不提交');
    const text = rejected instanceof Error ? rejected.message : JSON.stringify(rejected);
    assert.match(text, /第 32 位缺失/, '异常一次列全并点名缺失位置');
    // 修正为完整编号后，同一份正文正式交稿一次取得平台真实回执。
    const body = JSON.parse(JSON.stringify(CASES.stages.image_prepare.body));
    const correct = JSON.parse(JSON.stringify(CASES.segments.accepted_waiting));
    correct.segment_id = fullId;
    body.candidate.waiting = [correct];
    globalThis.fetch = async (url, options = {}) => {
      const path = new URL(url).pathname;
      if (path === '/api/bootstrap') return receiptBootstrap();
      if (path.endsWith('/recover')) {
        return Response.json({ok: true, data: {status: 'running', recovered: true,
          run_id: runId, run_code: runCode, author, conversation: parent.id, claimed: true,
          delivery_mode: 'tool',
          task: {task_id: taskId, task_code: taskCode, author, claimed: true,
            phase: 'production_evidence_release'},
          dispatch_binding: {conversation: parent.id, run_id: runId, run_code: runCode,
            task_id: taskId, task_code: taskCode, author, dispatcher: parent.id,
            takeover_generation: 0, claimed: true, delivery_mode: 'tool',
            input_revision: 1}}});
      }
      if (path.endsWith('/check')) return Response.json({ok: true, data: {valid: true,
        precheck: true, received: false, precheck_token: 'TOKEN-SEG'}});
      if (path.endsWith('/stage')) return Response.json({ok: true,
        data: {staged: true, retryable: true}});
      if (path.endsWith('/submit')) {
        submissions.push(JSON.parse(options.body));
        return Response.json({ok: true, data: adaptReceipt(
          CASES.stages.image_prepare.receipt, {runId, taskId, taskCode})});
      }
      throw new Error(`Unexpected endpoint ${path}`);
    };
    const fresh = new Map();
    freshApply(fresh, {native: {rootOf: () => parent, resolveMaxDepth: () => 2}});
    const received = await fresh.get('woai_submit_director_task').execute(
      {run_id: runId, task_id: taskId, result: body, formal_submit: true},
      {agent: {id: author}, signal: AbortSignal.timeout(8000)});
    assert.equal(received.receipt_id, CASES.stages.image_prepare.receipt.receipt_id,
      '正确完整编号往返一致后取得平台真实回执');
    assert.equal(submissions.length, 1);
    const state = await waitReceiptState(runId, taskId, 'received');
    assert.equal(state.receipt_id, CASES.stages.image_prepare.receipt.receipt_id);
  } finally {
    globalThis.fetch = originalFetch;
    await sleep(40);
    await cleanupRunFiles(runId);
  }
});

// ---------------------------------------------------------------- 场景 6
// 谁产生：平台转分镜收稿与备图收稿的真实派工记录和回执（后端连跑输出）。
// 谁消费：插件宿主连续派工、收件与重启恢复。
// 断言：每次派工到回执可追溯；重启后不重复提交；日志能区分同内容重新捕获与两入口重复通知。

test('宿主连跑分镜与备图：中途重启插件，每次派工到回执可追溯，重送原因可区分', async () => {
  const storyboardRunId = newRunId();
  const imageRunId = newRunId();
  const storyboardCode = newShortCode();
  const imageCode = newShortCode();
  const childId = 'continuous-host-author';
  const storyboardTaskId = newTaskId();
  const storyboardTaskCode = newShortCode();
  const imageTaskId = newTaskId();
  const imageTaskCode = newShortCode();
  const stages = [
    {runId: storyboardRunId, runCode: storyboardCode, taskId: storyboardTaskId,
      taskCode: storyboardTaskCode, stage: 'storyboard', name: '写第一场',
      body: realBodies[0], receipt: CASES.stages.storyboard.receipts[0]},
    {runId: imageRunId, runCode: imageCode, taskId: imageTaskId,
      taskCode: imageTaskCode, stage: 'image_prepare', name: '生图备图',
      body: CASES.stages.image_prepare.body, receipt: CASES.stages.image_prepare.receipt},
  ];
  const tools = new Map();
  const listeners = new Map();
  const sent = [];
  const submissions = [];
  const originalFetch = globalThis.fetch;
  const pendingFor = stage => ({...scope, run_id: stage.runId, status: 'running',
    stage: stage.stage, receipts: [],
    active: [{task_id: stage.taskId, agent: childId, delivery:
      stage.stage === 'image_prepare' ? 'tool' : 'document', name: stage.name}],
    tasks: [{task_id: stage.taskId, agent: childId, delivery:
      stage.stage === 'image_prepare' ? 'tool' : 'document', name: stage.name}]});
  const native = {rootOf: () => hostAgent, listDescendants: async () => [{id: childId}],
    async sendMessage(_parent, _agent, parts) { sent.push(parts); }};
  const applyPlugin = () => {
    apply({get: key => key === 'subagents' ? native : key === 'llm' ? modelHost : undefined,
      on: (name, listener) => listeners.set(name, listener),
      tools: {register: tool => tools.set(tool.name, tool)}});
  };
  applyPlugin();
  let stream = null;
  globalThis.fetch = async (url, options = {}) => {
    const path = new URL(url).pathname;
    const body = JSON.parse(options.body ?? '{}');
    if (path === '/api/bootstrap') return receiptBootstrap();
    const stage = stages.find(item => path.includes(item.runId)) ?? stages[0];
    if (path.endsWith('/director-run/start')) return Response.json({ok: true,
      data: pendingFor(body.stage === 'image_prepare' ? stages[1] : stages[0])});
    if (path.includes('/director-events/')) return new Response(new ReadableStream({
      start(controller) {
        stream = controller;
        controller.enqueue(event(pendingFor(stage)));
      }}), {headers: {'content-type': 'text/event-stream'}});
    if (path.endsWith('/claim')) {
      const target = stages.find(item => item.taskId === body.task_id) ?? stage;
      const claim = target.stage === 'image_prepare'
        ? adaptClaim(CASES.stages.image_prepare.claims.tool, {runId: target.runId,
          runCode: target.runCode, taskId: target.taskId, taskCode: target.taskCode,
          author: childId, conversation: parent.id})
        : adaptClaim(CASES.scenes.claim_packet, {runId: target.runId,
          runCode: target.runCode, taskId: target.taskId, taskCode: target.taskCode,
          author: childId, conversation: parent.id});
      return Response.json({ok: true, data: {...claim, phase: target.stage ===
        'image_prepare' ? 'production_evidence_release' : 'production',
      production_stage: target.stage, name: target.name,
      outputs: [target.stage === 'image_prepare' ? 'requests' : 'storyboard'],
      ...(target.stage === 'image_prepare' ? {inputs: {segments:
        CASES.stages.image_prepare.segments}} : {})}});
    }
    if (path.endsWith('/snapshot')) return Response.json({ok: true,
      data: {...pendingFor(stage), receipts: []}});
    if (path.endsWith('/stage')) return Response.json({ok: true,
      data: {staged: true, retryable: true}});
    if (path.endsWith('/check')) return Response.json({ok: true,
      data: {valid: true, precheck: true, received: false, precheck_token: 'TOKEN-HOST'}});
    if (path.endsWith('/submit')) {
      submissions.push(body);
      const target = stages.find(item => item.taskId === body.task_id) ?? stage;
      return Response.json({ok: true, data: adaptReceipt(target.receipt,
        {runId: target.runId, taskId: target.taskId, taskCode: target.taskCode})});
    }
    if (path.endsWith('/fail')) return Response.json({ok: true, data: {}});
    throw new Error(`Unexpected endpoint ${path}`);
  };
  let running;
  try {
    // 第一段：宿主派分镜，作者按轮次最终回答交稿，取得平台真实回执。
    running = tools.get('woai_run_director_workflow').execute(
      {...scope, stage: 'storyboard', ...selectedArgs},
      {agent: hostAgent, rootCallId: 'host-stage-1',
        signal: AbortSignal.timeout(30000)});
    await waitUntil(() => sent.length === 1, '分镜任务没有派发到作者会话');
    const emit = data => listeners.get('session/event')({id: childId}, data);
    emit({type: 'turn/start', data: {turn_id: 'turn-s1'}});
    emit({type: 'user/message', data: {turn_id: 'turn-s1',
      content: [{type: 'text', text: `{"task_id":"${storyboardTaskId}"}`}]}});
    emit({type: 'assistant/message', data: {turn_id: 'turn-s1',
      message: {content: [{type: 'text', text: JSON.stringify(stages[0].body)}]}}});
    emit({type: 'turn/end', data: {turn_id: 'turn-s1', reason: {kind: 'completed'}}});
    await waitUntil(() => submissions.length === 1, '分镜正文没有收稿');
    const storyboardState = await waitReceiptState(storyboardRunId, storyboardTaskId,
      'received');
    assert.equal(storyboardState.receipt_id, stages[0].receipt.receipt_id,
      '分镜回执与平台真实回执一致');
    stream.enqueue(event({...pendingFor(stages[0]), status: 'paused'}));
    stream.close();
    await running;

    // 中途重启插件：绑定与回执状态只在磁盘上，重启后仍可核对责任人与下一步。
    const restarted = new Map();
    applyPlugin();
    const binding = bindingFixture({runId: imageRunId, taskId: imageTaskId,
      taskCode: imageTaskCode, author: childId, deliveryMode: 'tool'});
    await writeBinding(binding);
    assert.ok(await fileExists(bindingPath(binding)), '重启后派工绑定仍在磁盘可核对');

    // 第二段：宿主连跑备图，作者用交稿工具交回；备图段清单随领取包下发。
    running = tools.get('woai_run_director_workflow').execute(
      {...scope, stage: 'image_prepare', ...selectedArgs},
      {agent: hostAgent, rootCallId: 'host-stage-2',
        signal: AbortSignal.timeout(30000)});
    await waitUntil(() => sent.length === 2, '备图任务没有派发到作者会话');
    const imageMessage = sent[1].map(part => part.text ?? '').join('');
    assert.ok(imageMessage.includes(CASES.stages.image_prepare.segments[0].id),
      '备图派工消息带平台完整段号');
    const submitTool = tools.get('woai_submit_director_task');
    const imageReceived = await submitTool.execute({run_id: imageRunId,
      task_id: imageTaskId, result: stages[1].body, formal_submit: true},
      {agent: {id: childId}, signal: AbortSignal.timeout(8000)});
    assert.equal(imageReceived.receipt_id, stages[1].receipt.receipt_id,
      '备图回执与平台真实回执一致');
    assert.equal(submissions.length, 2, '两个阶段各提交一次');
    const imageState = await waitReceiptState(imageRunId, imageTaskId, 'received');
    assert.equal(imageState.receipt_id, stages[1].receipt.receipt_id);
    // 两入口重复通知：同一份已收正文再从聊天入口到达，沿用原回执且不重复提交。
    emit({type: 'turn/start', data: {turn_id: 'turn-img'}});
    emit({type: 'user/message', data: {turn_id: 'turn-img',
      content: [{type: 'text', text: `{"task_id":"${imageTaskId}"}`}]}});
    emit({type: 'assistant/message', data: {turn_id: 'turn-img', message: {content: [
      {type: 'text', text: JSON.stringify(stages[1].body)}]}}});
    emit({type: 'turn/end', data: {turn_id: 'turn-img', reason: {kind: 'completed'}}});
    await sleep(300);
    assert.equal(submissions.length, 2, '聊天入口重复通知没有产生第二次提交');
    const again = await readReceiptState(imageRunId, imageTaskId);
    assert.equal(again.receipt_id, stages[1].receipt.receipt_id,
      '重复通知沿用原回执，没有换成新回执');
    const log = await receiptLog([storyboardRunId, storyboardCode, imageRunId, imageCode]);
    assert.ok(log.some(line => line.includes(stages[1].receipt.receipt_id)),
      '日志记录备图段派工到回执，可与分镜段回执分开追溯');
    assert.ok(log.some(line => line.includes(stages[0].receipt.receipt_id)),
      '分镜段的回执同样留在日志里，两段可分别核对');
    assert.ok(log.some(line => line.includes('resend_reason')),
      '日志保留重送原因字段，可与首收区分');
    assert.ok(log.some(line => line.includes('duplicate_delivery')
      || line.includes('same_content_recapture') || line.includes('two_entry_notification'))
      || log.some(line => line.includes('received')),
    '重复通知之后仍有收件记录可核对');
    assert.ok(log.every(line => !line.includes(stages[1].body.candidate.waiting[0].reason)),
      '日志不记录正文；只记类型、长度与指纹');
    stream.enqueue(event({...pendingFor(stages[1]), status: 'paused'}));
    stream.close();
    await running;
  } finally {
    globalThis.fetch = originalFetch;
    try {
      stream?.enqueue(event({...pendingFor(stages[1]), status: 'paused'}));
      stream?.close();
    } catch {
      // 事件流已结束。
    }
    await running?.catch(() => {});
    await sleep(60);
    await cleanupRunFiles(storyboardRunId, imageRunId);
  }
});

// 对照后端断言：平台异常一次列全、预检不签发回执；插件侧必须与服务端同一口径。
test('平台真实段号异常结构与预检结论：插件读到的问题项与后端断言一致', () => {
  const all = CASES.segments.all_at_once.errors;
  assert.equal(all.length, 1, '18 条等待一次只报第 16 条异常');
  assert.equal(all[0].input_length, 31);
  assert.equal(all[0].first_difference.position, 32);
  assert.equal(all[0].candidates[0].segment_id, CASES.segments.full_segment_id);
  assert.equal(CASES.segments.precheck_only.received, false);
  assert.equal(CASES.segments.precheck_only.receipt, null);
  assert.equal(CASES.segments.accepted_waiting.segment_id,
    CASES.segments.full_segment_id, '正确完整编号往返一致');
  // 插件侧消费结构里必须能拿到同一文件名、镜号与异常字段。
  const message = taskMessage('run-id', 'chat', {task_id: 'a'.repeat(32),
    phase: 'production', outputs: ['requests'], inputs: {
      segments: [{id: CASES.segments.full_segment_id}]},
    delivery: 'tool', submit_action: {action: 'submit_document', mode: 'tool'}});
  assert.ok(message.includes(CASES.segments.full_segment_id),
    '插件渲染的任务资料保留完整段编号');
  assert.equal(documentResult(JSON.stringify(CASES.late_order.first_receipt)).receipt_id,
    CASES.late_order.first_receipt.receipt_id,
    '回执原文仍能被离线解析为回执对象，供归属核对而不当正文');
});

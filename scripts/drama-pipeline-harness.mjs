import {createHash, randomUUID} from 'node:crypto';
import {readFileSync} from 'node:fs';
import {appendFile, open, readFile, readdir, rename, unlink, writeFile} from 'node:fs/promises';
import {join} from 'node:path';
import {fileURLToPath} from 'node:url';

export const name = 'woai-drama-pipeline';
export const inject = ['tools'];
/** 插件实际加载版本：单一来源的语义版本，供 B4 与后端 plugin_compat 兼容范围比较。 */
export const version = '1.6.2';
/**
 * 本次加载的插件构建标识：按模块自身文件内容取 sha256 前 12 位，并在模块加载时记录时间。
 * 只读、不随文件后续修改变化；重载后调用一次 woai_get_drama_workflow 即可核对实际加载的是哪份代码，
 * 不用文件修改时间或版本号冒充构建标识。
 */
export const pluginBuild = (() => {
  try {
    const source = fileURLToPath(import.meta.url.split('?')[0]);
    return createHash('sha256').update(readFileSync(source)).digest('hex').slice(0, 12);
  } catch {
    return 'unavailable';
  }
})();
export const pluginLoadedAt = new Date().toISOString();

const spool = fileURLToPath(new URL('../temp/', import.meta.url));
// 恢复查询返回隔离历史列表。只有单条判定对象表示本次交付被隔离。
function currentIsolation(value) {
  return value && typeof value === 'object' && !Array.isArray(value) ? value : null;
}

/**
 * 隔离结果的可读口径：原因码、原因和下一步原样展示；平台只给空结果或历史列表时，
 * 明确写“平台未给出原因，已留痕待排查”，不让作者对着空原因反复重交。
 */
function isolationOutput(value, {reasonCode = 'ISOLATED', reason, nextAction, candidates, superseded = false,
  retryable} = {}) {
  const raw = value && typeof value === 'object' ? value : null;
  const entry = raw && Array.isArray(raw) ? (raw.length ? raw[0] : null) : raw;
  const code = entry?.reason_code ?? entry?.code ?? reasonCode;
  const text = entry?.reason ?? entry?.message ?? reason
    ?? (superseded ? '该稿已被新稿或新修订取代' : '平台未给出原因，已留痕待排查');
  const next = entry?.next_action ?? nextAction;
  const retry = entry?.retryable ?? retryable;
  return {reason_code: code, reason: text,
    ...(next ? {next_action: next} : {}),
    ...(retry !== undefined ? {retryable: retry} : {}),
    ...(entry?.superseded !== undefined || superseded ? {superseded: entry?.superseded ?? superseded} : {}),
    ...(entry?.at ? {at: entry.at} : {}),
    ...((entry?.candidates ?? candidates) ? {candidates: entry?.candidates ?? candidates} : {})};
}

// 轮次与任务编号同时接受历史长编号和平台登记的六位短编号（大写字母与数字，排除易混字符）。
const runPattern = /^(drama-pipeline-[a-f0-9]{32}|[2-9A-HJKMNP-Z]{6})$/;
const taskPattern = /^([a-f0-9]{32}|[2-9A-HJKMNP-Z]{6})$/;
// 平台六位短编号规则（与 backend/drama/short_ids.py 一致）：大写字母与数字，排除易混字符。
const shortCodePattern = /^[2-9A-HJKMNP-Z]{6}$/;
// 文稿交付阶段：平台把最终正文交给插件收取，交稿工具只做预检；世界放行属于文稿交付。
const documentDeliveryPhases = new Set(['world_release']);
/** 平台会明确拒绝、且重传也不会成功的错误码：出现时先修复身份、版本或档案条件，不自动重投。 */
const nonRetryableCodes = new Set(['RUN_NOT_FOUND', 'NOT_FOUND', 'TASK_NOT_IN_RUN', 'DISPATCH_SESSION_MISMATCH',
  'AUTHOR_MISMATCH', 'SCOPE_MISMATCH', 'NOT_AUTHORIZED', 'NOT_CLAIMED', 'WORLD_SNAPSHOT_MISSING', 'WORLD_SNAPSHOT_INVALID',
  'WORLD_VERSION_CHANGED', 'WORLD_LEGACY_FIELD_RESIDUE', 'WORLD_ASSET_CONFLICT', 'WORLD_REFERENCE_CONFLICT',
  'WORLD_INPUT_CHANGED', 'INVALID_CODE', 'AUTHORIZATION_EXPIRED',
  'ALREADY_RECEIVED', 'INVALID_ARGUMENT', 'STORYBOARD_SYNC_CONFLICT', 'VERSION_CONFLICT', 'REVISION_CONFLICT',
  'PARSE_ERROR', 'RECEIVED_STORYBOARD_CONFLICT', 'REVIEWER_REQUIRED', 'REVIEW_AUTHOR_CONFLICT']);
/** 错误码对应的下一步：分别覆盖轮次、任务、调度会话、作者、领取、档案快照、档案版本和旧字段残留。 */
const deliveryErrorAdvice = {
  RUN_NOT_FOUND: '先核对原轮次和任务短码、当前会话授权范围；创作可由获授权的主 Agent 或调度者续交，审核结论只由当前任务的独立审核员提交',
  NOT_FOUND: '平台没有返回该轮次或当前会话不在本轮授权范围：先核对任务短码与所属项目；确认任务存在时请换到本轮有权限的会话，或由调度者恢复派工后再交',
  TASK_NOT_IN_RUN: '任务不属于该轮次，请用本条派工消息里的任务短码重新核对；不要改交其他任务',
  DISPATCH_SESSION_MISMATCH: '平台未认可本次提交会话：请核对任务短码与当前会话；如本轮已改派或接管，请由调度者按当前领取记录恢复后再交，作者只按原任务交稿',
  AUTHOR_MISMATCH: '请核对任务短码与授权范围。创作稿可由本轮获授权的主 Agent 或调度者续交；审核结论只能由本任务的独立审核员交',
  SCOPE_MISMATCH: '请核对本轮任务短码、当前调度者和派工。未派工请当前负责人恢复原轮次监督；审核结论不能代交，交接不是改派单个审核员',
  NOT_AUTHORIZED: '当前会话不在本轮授权范围：请主 Agent 或当前调度者核对派工；创作稿可授权接手，审核只由本任务独立审核员交',
  REVIEWER_REQUIRED: '只由本任务的独立审核员交结论，不要让创作人或调度者代交。未派工请当前负责人按原轮次恢复监督',
  REVIEW_AUTHOR_CONFLICT: '交接只更换整轮负责人，不是更换审核员。未派工请当前负责人按原轮次恢复监督，不要反复交接',
  REVIEW_QUEUE_WAIT: '等平台按审核容量补位或前一项完成，再按原任务领取，不另开审核',
  RECEIVED_STORYBOARD_CONFLICT: '已收批次之间存在冲突。停止更改本批编号，请负责人预览本阶段重跑影响，不纠正创作回执',
  SESSION_NOT_AUTHORIZED: '当前会话不在本轮授权范围：请让主 Agent 或当前调度者用 takeover 接管或 reassign 授权接手后再交；老司机会话不可用时由主 Agent 在原轮次接管',
  NOT_CLAIMED: '任务尚未领取，请让调度会话先恢复本任务的领取，再按原任务补交；不要另开轮次',
  INVALID_CODE: '编号无效：六位短编号只能由大写字母和数字组成且排除易混字符，请按派工消息里的编号原样填写；不要把轮次、任务、项目或档案编号混用，也不要按长度猜归属',
  AUTHORIZATION_EXPIRED: '本轮调度授权已失效：请让当前调度者按最新领取记录恢复派工后重新领取，作者不要自行改对话或另开轮次；恢复后按原任务编号继续',
  WORLD_SNAPSHOT_MISSING: '缺少开工档案快照（字段缺失或条目不可用），只验不能放行；请先核对当前资产档案并逐项确认沿用，确认记录写回后再重新预检',
  WORLD_SNAPSHOT_INVALID: '开工快照的类型或条目不可用，原值已保留；请核对报出的字段与当前档案版本后逐项确认沿用，不要静默改写开工快照',
  WORLD_VERSION_CHANGED: '档案版本已变化或预览令牌已失效，请按最新候选与当前版本重新预检，再带新的预览令牌确认沿用；预检与正式提交都会在事务内重查，并发变化会被再次拦下',
  WORLD_LEGACY_FIELD_RESIDUE: '复用记录仍有旧字段残留，请按返回位置移除旧的新建初始状态或旧引用后重交，不要用旧值覆盖当前档案',
  WORLD_ASSET_CONFLICT: '档案同名或类型冲突，请先按返回的候选编号与当前版本逐项确认沿用，或交人工判断实体身份，不要仅凭同名合并',
  WORLD_REFERENCE_CONFLICT: '档案引用冲突，请按返回位置修正引用后再预检，不要覆盖其他集的记录',
  WORLD_INPUT_CHANGED: '输入稿或采用修订已变化，请按当前版本重新预检，旧预检结果已失效',
};
const isolationCodes = new Set(['AUTHOR_MISMATCH', 'DISPATCH_SESSION_MISMATCH', 'NOT_AUTHORIZED', 'NOT_CLAIMED',
  'TASK_NOT_IN_RUN', 'RUN_NOT_FOUND', 'AUTHORIZATION_EXPIRED',
  'WORLD_SNAPSHOT_MISSING', 'WORLD_SNAPSHOT_INVALID', 'WORLD_VERSION_CHANGED',
  'WORLD_LEGACY_FIELD_RESIDUE', 'WORLD_ASSET_CONFLICT', 'WORLD_REFERENCE_CONFLICT', 'WORLD_INPUT_CHANGED']);
const dispatchToolName = 'woai_run_director_workflow';
const orphanRecoveryToolName = 'woai_recover_orphaned_run';
const objectSchema = {type: 'object', properties: {}, additionalProperties: true};
const nameKeys = [
  ['production_review', 'review'], ['production_revision', 'revision'], ['production_release', 'release'],
  ['production_evidence_review', 'evidence'], ['production_evidence_release', 'evidence'],
];
const stageNames = {
  script: 'script', director: 'director', world: 'world', storyboard: 'board',
  image_plan: 'plan', image_prepare: 'prepare', image: 'image', image_review: 'imagereview',
  video_prompt: 'videoprompt',
};

// ---------------------------------------------------------------- 收件状态（与派工绑定分开保存）
// 派工绑定回答“谁负责这个任务”；收件状态回答“这一轮实际收到了什么、走到哪一步、为什么没提交”。
// 两者分开保存：只恢复绑定不能宣称正在收件，重启后按平台当前任务与宿主能力重建。
const receiptStateLabels = {
  binding_only: '仅恢复绑定，未收件',
  awaiting_body: '未收到正文',
  received_body: '已收到正文',
  saved: '已保存未提交',
  staged: '已暂存未提交',
  rejected: '校验拒绝',
  isolated: '已隔离，未收稿',
  awaiting_confirmation: '等待确认',
  received: '已收稿',
  received_missing_receipt: '平台已收稿但本地缺回执',
  held: '已叫停，稿件已保存为待处理内容',
  interrupted: '人工打断',
  failed: '收件失败',
};

const receiptStateFilePattern = '-收件状态-';

function receiptStateLabel(state) {
  return receiptStateLabels[state] ?? '收件状态未知';
}

// 收件状态推进方向：终态与已核对状态不允许被晚到的低阶段写入覆盖，避免“已收稿”被迟到的暂存/保存改回去。
const receiptSoftStates = new Set(['binding_only', 'awaiting_body', 'saved', 'staged', 'received_body']);
function receiptStateIsDowngrade(previous, next) {
  if (!previous || !next || previous === next) return false;
  // 已经收稿或叫停待处理这类终态，不能被迟到的“只登记/只保存”覆盖。
  // 隔离与校验拒绝是单份候选的结论，改稿后仍要允许推进，不当作终态。
  if (receiptSoftStates.has(next)
    && ['received', 'received_missing_receipt', 'held'].includes(previous)) return true;
  // 已经收稿后的记录不能被失败/打断/隔离改回去；进入“等待确认”是新稿待处理结论，允许保留已收事实并注明。
  if (['received', 'received_missing_receipt'].includes(previous)
    && ['failed', 'interrupted', 'rejected', 'isolated'].includes(next)) return true;
  return false;
}

/**
 * 规范化内容摘要：忽略 JSON 键顺序、行尾空白和换行风格差异，用于判断是否同一份稿。
 * 同稿只收一次、不同稿不覆盖都以这份摘要为准，避免同一正文因排版不同被当成两份。
 */
function canonicalContent(value) {
  if (value === null || value === undefined) return '';
  if (typeof value === 'string') {
    const text = value.replace(/\r\n?/g, '\n').replace(/^\uFEFF/, '');
    const trimmed = text.trim();
    if (/^[[{]/.test(trimmed)) {
      try {
        return canonicalContent(JSON.parse(trimmed));
      } catch {
        // 不是完整 JSON 时按文本处理，保留可读正文。
      }
    }
    return trimmed.split('\n').map(line => line.trimEnd()).join('\n');
  }
  if (typeof value === 'number' || typeof value === 'boolean') return JSON.stringify(value);
  if (Array.isArray(value)) return `[${value.map(item => canonicalContent(item)).join(',')}]`;
  if (typeof value === 'object') {
    return `{${Object.keys(value).sort()
      .map(key => `${JSON.stringify(key)}:${canonicalContent(value[key])}`).join(',')}}`;
  }
  return String(value);
}

function contentDigest(value) {
  return createHash('sha256').update(canonicalContent(value)).digest('hex');
}

function contentLength(value) {
  if (typeof value === 'string') return value.length;
  try {
    return JSON.stringify(value).length;
  } catch {
    return canonicalContent(value).length;
  }
}

/**
 * 平台原始内容指纹：与平台侧 digest 同口径（键排序、无空格、非 ASCII 原样）。
 * 只在回读已有回执时用于“原始内容是否同一份”的快速核对；规范化同稿仍由平台判定。
 */
function platformRawFingerprint(value) {
  const canonical = (input) => {
    if (input === null || input === undefined) return 'null';
    if (typeof input === 'number') return Number.isFinite(input) ? JSON.stringify(input) : 'null';
    if (typeof input === 'boolean' || typeof input === 'string') return JSON.stringify(input);
    if (Array.isArray(input)) return `[${input.map(item => canonical(item)).join(',')}]`;
    if (typeof input === 'object') {
      return `{${Object.keys(input).sort()
        .map(key => `${JSON.stringify(key)}:${canonical(input[key])}`).join(',')}}`;
    }
    return 'null';
  };
  return createHash('sha256').update(canonical(value)).digest('hex');
}

/**
 * 平台内容核对结论：同稿、异稿或无法确认。
 * 平台按原始与规范化两种结果判定同稿，插件只读平台结论，不自己拼字段猜。
 */
function contentVerdict(payload) {
  const verdict = payload?.content_verdict ?? {};
  const same = payload?.same_content === true || verdict.same_content === true
    || payload?.content_match === 'same' || verdict.content_match === 'same';
  const different = !same && (payload?.already_received === true || payload?.content_match === 'different'
    || verdict.content_match === 'different' || payload?.reason_code === 'CONTENT_MISMATCH'
    || verdict.reason_code === 'CONTENT_MISMATCH');
  const fields = {};
  for (const key of ['submitted_fingerprint', 'submitted_normalized_fingerprint',
    'received_fingerprint', 'received_normalized_fingerprint']) {
    const value = payload?.[key] ?? verdict?.[key];
    if (typeof value === 'string' && value) fields[key] = value;
  }
  const matchedBy = payload?.matched_by ?? verdict.matched_by ?? null;
  return {same, different, matchedBy, fields,
    receiptId: payload?.receipt?.receipt_id ?? verdict.receipt_id ?? payload?.receipt_id ?? null};
}

/**
 * 失败原因分类：写盘、解析、宿主、网络和平台拒绝分别给出可定位原因码，
 * 收件链路禁止用空捕获把最终错误吞掉。
 */
function failureCode(cause, fallback = 'RECEIPT_FAILED') {
  const code = String(cause?.code ?? '');
  if (cause instanceof SyntaxError || code === 'PARSE_ERROR') return 'PARSE_FAILED';
  if (['EACCES', 'EPERM', 'ENOSPC', 'EIO', 'EROFS'].includes(code)) return 'SPOOL_WRITE_FAILED';
  if (['ABORT_ERR', 'ETIMEDOUT', 'ECONNRESET', 'ECONNREFUSED', 'ENOTFOUND', 'EAI_AGAIN'].includes(code)
    || cause?.name === 'AbortError' || cause?.name === 'TimeoutError'
    || /fetch failed|network|socket|连接中断|工作流读取失败|无法连接本机短剧平台/i.test(String(cause?.message ?? ''))) {
    return 'NETWORK';
  }
  if (/^[A-Z][A-Z0-9_]+$/.test(code)) return code;
  if (cause?.rejected) return 'REJECTED';
  return fallback;
}

function failureReason(cause) {
  const code = failureCode(cause);
  return {reason_code: code,
    reason: String(cause?.message ?? cause ?? '').slice(0, 200) || '未提供具体错误',
    retryable: code === 'NETWORK'};
}

// ---------------------------------------------------------------- 收件候选分类
// 收件登记前先分清“它到底是什么”：结构化正文、顶层回执、工具状态还是纯提示文字。
// 回执只用于核对所属任务，绝不作为正文；分类与结构校验版本变化时允许重新核验旧失败记录。
const deliveryValidationVersion = '1.6.2-p0-1';
// 后台监督作业归属口径：有会话托管时记录真实会话编号；无主作业明确记为 unowned；
// 旧记录中的 none 表示“未记录归属”，读取时按无主处理，不能直接当成无主新事实展示。
const supervisorOwnerUnowned = 'unowned';
const supervisorOwnerUnrecorded = 'none';
const dispatchDeliveryStates = ['not_sent', 'sent', 'delivered', 'failed', 'unknown'];
const dispatchDeliveryLabels = {not_sent: '派工尚未发出', sent: '派工已发出，尚未确认送达',
  delivered: '派工已送达', failed: '派工投递失败', unknown: '派工投递结果未知'};

/**
 * 工具返回值无损 JSON 化：宿主会对返回值做无损 JSON 检查，非有限数字、稀疏数组、循环引用、
 * 大整数或带非普通原型的对象都会被拒绝。这里不静默改值或吞字段：无法无损表达时抛出带字段路径的
 * 可读错误（只含路径与原因，不含字段正文、凭证或原值）；可选的缺失字段（undefined/函数/符号）直接省略，
 * 但版本/身份等必需字段缺失或不可表示时同样报错。
 */
export class LosslessJsonError extends Error {
  constructor(path, reason, code = 'TOOL_RESULT_UNREPRESENTABLE') {
    super(`工具返回值无法无损序列化：字段 ${path || '$'} ${reason}`);
    this.name = 'LosslessJsonError';
    this.code = code;
    this.path = path || '$';
    this.reason = reason;
  }
}

// 出现在结果里就必须可无损表达的版本/身份字段：显式给了 undefined 或不可表示的值时不能悄悄省略。
const losslessRequiredKeys = new Set(['version', 'plugin_version', 'plugin_build', 'plugin_loaded_at',
  'backend_version', 'validation_version', 'schema_version']);

function losslessFieldPath(path, key, index) {
  if (index !== undefined) return `${path}[${index}]`;
  return /^[A-Za-z_$][A-Za-z0-9_$]*$/.test(String(key))
    ? `${path}.${key}` : `${path}[${JSON.stringify(String(key))}]`;
}

export function losslessJsonValue(value, ancestors = new WeakSet(), path = '$', depth = 0) {
  if (value === null || typeof value === 'string' || typeof value === 'boolean') return value;
  if (typeof value === 'number') {
    if (!Number.isFinite(value)) throw new LosslessJsonError(path, '不是有限数字');
    return Object.is(value, -0) ? 0 : value;
  }
  if (typeof value === 'bigint') throw new LosslessJsonError(path, '是大整数，不能无损表示为普通 JSON 数字');
  if (typeof value !== 'object') throw new LosslessJsonError(path, '不可无损表示（函数、符号或未定义值）');
  if (depth >= 60) throw new LosslessJsonError(path, '嵌套层级过深');
  if (value instanceof Date) {
    if (!Number.isFinite(value.getTime())) throw new LosslessJsonError(path, '是无效日期');
    return value.toISOString();
  }
  if (ancestors.has(value)) throw new LosslessJsonError(path, '形成循环引用');
  const prototype = Object.getPrototypeOf(value);
  if (!Array.isArray(value) && prototype !== Object.prototype && prototype !== null) {
    const name = value?.constructor?.name;
    throw new LosslessJsonError(path,
      `是带特殊原型的对象${name && name !== 'Object' ? `（${String(name)}）` : ''}，不能无损序列化`);
  }
  ancestors.add(value);
  try {
    if (Array.isArray(value)) {
      const array = [];
      for (let index = 0; index < value.length; index += 1) {
        const itemPath = losslessFieldPath(path, null, index);
        if (!Object.prototype.hasOwnProperty.call(value, index)) {
          throw new LosslessJsonError(itemPath, '是稀疏数组的空位');
        }
        const item = value[index];
        if (item === undefined || typeof item === 'function' || typeof item === 'symbol') {
          throw new LosslessJsonError(itemPath, '不可无损表示（未定义值、函数或符号）');
        }
        array.push(losslessJsonValue(item, ancestors, itemPath, depth + 1));
      }
      return array;
    }
    const object = {};
    let keys;
    try { keys = Object.keys(value); } catch {
      throw new LosslessJsonError(path, '字段不可读取');
    }
    for (const key of keys) {
      const itemPath = losslessFieldPath(path, key);
      let raw;
      try { raw = value[key]; } catch {
        throw new LosslessJsonError(itemPath, '读取失败');
      }
      if (raw === undefined || typeof raw === 'function' || typeof raw === 'symbol') {
        if (losslessRequiredKeys.has(String(key))) {
          throw new LosslessJsonError(itemPath, '是必需的版本/身份字段，但缺失或不可无损表示');
        }
        continue;
      }
      const item = losslessJsonValue(raw, ancestors, itemPath, depth + 1);
      // 定义而非赋值，避免 __proto__ 等字段改写原型。
      Object.defineProperty(object, key, {value: item, enumerable: true, writable: true, configurable: true});
    }
    return object;
  } finally {
    ancestors.delete(value);
  }
}

function supervisorOwnerValue(value) {
  if (typeof value !== 'string') return null;
  const trimmed = value.trim();
  if (!trimmed || trimmed === supervisorOwnerUnrecorded || trimmed === 'null'
    || trimmed === 'undefined') return null;
  return trimmed;
}
function supervisorOwnerIsUnowned(value) {
  return value === supervisorOwnerUnowned || !supervisorOwnerValue(value);
}
function supervisorOwnerKind(value) {
  if (value === supervisorOwnerUnowned) return 'unowned';
  return supervisorOwnerValue(value) ? 'session' : 'unrecorded';
}
/** 交付渠道：与平台约定同一口径，文稿最终回答记 chat_final_reply，工具/动作入口记各自渠道。 */
function deliveryChannelFor(source) {
  const key = String(source ?? '').trim().toLowerCase();
  if (['tool', 'tool_submit', 'tool-submit'].includes(key)) return 'tool_submit';
  if (key === 'mcp_submit') return 'mcp_submit';
  if (key === 'mcp_claim') return 'mcp_claim';
  return 'chat_final_reply';
}
/** 平台重送原因统一用后端可识别的小写枚举；本地调试原因码不直接外发。 */
function platformResendReason(reason) {
  if (typeof reason !== 'string' || !reason) return undefined;
  const mapped = {
    SAME_CONTENT_RECAPTURED: 'same_content_recapture',
    TWO_ENTRY_DUPLICATE: 'two_entry_notification',
    REPLAY_OLD_FILE: 'old_file_resend',
    OLD_FILE_RESEND: 'old_file_resend',
  }[reason];
  if (mapped) return mapped;
  return /^[a-z][a-z_]+$/.test(reason) ? reason : undefined;
}
const receiptIdFieldKeys = ['receipt_id', 'receipt_no', 'receiptId', '回执号', '回执编号', '回执'];
const receiptTaskFieldKeys = ['task_id', 'taskId', 'task_code', 'task_short_id', '任务编号', '任务短码'];
const receiptStatusFieldKeys = ['status_text', 'received', 'received_at', 'status', 'state', '收稿状态',
  'delivery_state', 'receipt_status', 'success'];
const receiptFingerprintFieldKeys = ['raw_fingerprint', 'normalized_fingerprint', 'fingerprint',
  'content_digest', 'result_digest', 'digest'];
const deliveryStatusObjectKeys = new Set([...receiptIdFieldKeys, ...receiptTaskFieldKeys,
  ...receiptStatusFieldKeys, ...receiptFingerprintFieldKeys, 'ok', 'check_only', 'check_passed', 'precheck',
  'valid', 'already_received', 'receipt', 'receipt_state', 'receipt_label', 'next_action', 'note', 'reason',
  'reason_code', 'content_verdict', 'same_content', 'content_match', 'submitted_fingerprint',
  'received_fingerprint', 'waiting_material', 'isolated', 'needs_author_confirmation', 'candidates',
  'delivery_mode', 'formal_submit', 'run_id', 'run_code', 'task_code', 'phase', 'input_revision', 'delivery']);

function firstField(object, keys) {
  for (const key of keys) {
    if (!Object.hasOwn(object, key)) continue;
    const value = object[key];
    if (value === undefined || value === null) continue;
    if (typeof value === 'string' && !value.trim()) continue;
    return {key, value};
  }
  return null;
}

function taskReferenceText(value) {
  if (typeof value === 'string') return value.trim();
  if (typeof value === 'number' && Number.isFinite(value)) return String(value);
  return '';
}

/**
 * 顶层回执识别：必须有回执编号，并同时具备任务编号、收稿状态或内容指纹中的至少一项组合特征。
 * 只看顶层字段，正文里引用的回执不会让整篇正文被误判成回执。
 */
function topLevelReceipt(parsed) {
  if (!parsed || typeof parsed !== 'object' || Array.isArray(parsed)) return null;
  const id = firstField(parsed, receiptIdFieldKeys);
  if (!id) return null;
  const task = firstField(parsed, receiptTaskFieldKeys);
  const status = firstField(parsed, receiptStatusFieldKeys);
  const fingerprint = firstField(parsed, receiptFingerprintFieldKeys);
  if (!task && !status && !fingerprint) return null;
  return {receipt_id: taskReferenceText(id.value),
    task_ref: task ? taskReferenceText(task.value) : '',
    status: status ? String(status.value) : '',
    fingerprint: fingerprint ? String(fingerprint.value) : '',
    evidence: [id.key, task?.key, status?.key, fingerprint?.key].filter(Boolean)};
}

/** 工具状态/预检结果对象：只有状态字段、没有阶段正文结构时，不作为正文登记。 */
function toolStatusObject(parsed) {
  if (!parsed || typeof parsed !== 'object' || Array.isArray(parsed)) return null;
  const keys = Object.keys(parsed);
  if (!keys.length) return null;
  if (!keys.some(key => ['status_text', 'check_only', 'check_passed', 'precheck', 'receipt_state',
    'next_action', 'already_received', 'waiting_material'].includes(key))) return null;
  if (!keys.every(key => deliveryStatusObjectKeys.has(key))) return null;
  return {keys};
}

/** 纯提示文字：不构成结构化正文的短状态/提示语，不作为正文，也不进入重送队列。 */
function promptTextCandidate(candidate) {
  if (typeof candidate !== 'string') return null;
  const text = candidate.trim();
  if (!text || text.length > 800 || /^[[{]/.test(text)) return null;
  if (!/(已收|已提交|已交|已登记|已完成|收到|请查收|请核对|等待|下一步|回执|任务编号|无法|未收稿|暂存|预检)/.test(text)) {
    return null;
  }
  if (/\n/.test(text) && text.length > 200) return null;
  return {length: text.length};
}

/**
 * 交稿工具之后的聊天摘要/状态说明（例如“正式提交已按定稿原样……”）：
 * 只说明本次提交的处理结果，不是新的正文候选。它不进入正文解析、不产生新候选、
 * 也不覆盖此前的退稿原因；原文只留隔离记录供核对。
 */
function statusNoteCandidate(candidate) {
  if (typeof candidate !== 'string') return null;
  const text = candidate.trim();
  if (!text || text.length > 2000 || /^[[{]/.test(text)) return null;
  if (!/(正式提交已按|按定稿原样|已按定稿|已按原样|提交已按|提交已按原样|已按.*原样(?:收下|提交|处理)|正式提交.*(?:完成|成功|原样)|交稿.*(?:完成|成功|已按))/u.test(text)) {
    return null;
  }
  // 带场次/结构化段落标记的文本仍按正文核对，避免把“状态说明 + 正文”整体当成摘要丢掉。
  if (/(?:^|\n)\s*(?:第[一二三四五六七八九十\d]+场|场\s*\d|首部|一_|二_|["“]场["”]\s*:)/u.test(text)) return null;
  return {length: text.length};
}

/**
 * 首个可操作的校验错误：平台返回 errors[] 时取第一条能定位字段或给出原因的错误；
 * 只保留定位与修复所需字段（字段、原因、预期、可选值），不保留收到的正文。
 * 没有逐项错误时回退到顶层字段、原因与缺项清单。
 */
function firstActionableError(details) {
  if (!details || typeof details !== 'object') return null;
  const issues = Array.isArray(details.errors) && details.errors.length ? details.errors : [details];
  for (const issue of issues) {
    if (!issue || typeof issue !== 'object') continue;
    const field = issue.field ?? issue.path;
    const reason = issue.reason ?? issue.message ?? (field ? undefined : undefined);
    if (!field && !reason) continue;
    const picked = {};
    if (field) picked.field = field;
    if (reason && reason !== details.message) picked.reason = reason;
    const expected = issue.expected ?? issue.expected_structure;
    if (expected !== undefined) picked.expected = expected;
    const allowed = issue.allowed_values;
    if (Array.isArray(allowed) && allowed.length) picked.allowed_values = allowed;
    const example = issue.example ?? issue.correct_example;
    if (example !== undefined) picked.example = example;
    if (Object.keys(picked).length) return picked;
  }
  const picked = {};
  if (typeof details.field === 'string' && details.field) picked.field = details.field;
  if (typeof details.reason === 'string' && details.reason) picked.reason = details.reason;
  for (const key of ['missing', 'extra', 'duplicate', 'wrong_round']) {
    const value = details[key];
    if (Array.isArray(value) && value.length) {
      picked[key] = value.map(item => typeof item === 'string' ? item : JSON.stringify(item));
      break;
    }
  }
  return Object.keys(picked).length ? picked : null;
}

/** 一次交付的稳定编号：同一任务、输入修订、派工代次和内容指纹归并为一组事件；状态说明不占用交付编号。 */
function deliveryIdFor({runId, taskId, digest, rawFingerprint, inputRevision, generation}) {
  const seed = JSON.stringify([runId ?? '', taskId ?? '', digest ?? '', rawFingerprint ?? '',
    inputRevision ?? '', generation ?? '']);
  return createHash('sha256').update(seed).digest('hex').slice(0, 16);
}

/** 从场号、场段或派工范围文字里取场次数字：第2场、场02、场02-段01 都归为 2。 */
function sceneNumbersFrom(value) {
  const numbers = new Set();
  const add = text => {
    if (typeof text === 'number' && Number.isFinite(text)) {
      numbers.add(String(Math.trunc(text)));
      return;
    }
    if (typeof text !== 'string') return;
    for (const match of text.matchAll(/第\s*0*(\d+)\s*场/g)) numbers.add(String(Number(match[1])));
    for (const match of text.matchAll(/场\s*0*(\d+)/g)) numbers.add(String(Number(match[1])));
    if (/^\s*0*\d+\s*$/.test(text)) numbers.add(String(Number(text)));
  };
  if (Array.isArray(value)) value.forEach(add); else add(value);
  return [...numbers];
}

/** 从任务资料里收集场次线索：场段、场号、导演单场的场段都算，单元编号本身不带场号。 */
function collectSceneHints(raw) {
  const hints = [];
  const visit = (node, depth = 0) => {
    if (node === null || node === undefined || depth > 6) return;
    if (typeof node === 'string') {
      hints.push(node);
      return;
    }
    if (Array.isArray(node)) {
      for (const item of node) visit(item, depth + 1);
      return;
    }
    if (typeof node !== 'object') return;
    for (const key of ['场段', '场号', '场', 'scene_no', 'scene', 'scene_code']) {
      const value = node[key];
      if (typeof value === 'string' || typeof value === 'number') hints.push(String(value));
    }
    for (const key of ['一_逐段连续拍法', '首部', '场', '设计单元', 'director', 'inputs', 'scope', 'ranges', 'units']) {
      if (node[key] !== undefined) visit(node[key], depth + 1);
    }
  };
  visit(raw);
  return [...new Set(hints)];
}

/** 派工时的范围快照：批次行段、单元清单、整集标记和场次线索，随暂存一起保存，恢复时仍按原范围核对。 */
function deliveryScopeSnapshot(task) {
  const scope = task?.scope && typeof task.scope === 'object' ? task.scope : {};
  const hints = [...new Set([...collectSceneHints(scope), ...collectSceneHints(task?.inputs?.director),
    ...collectSceneHints(task?.director)])];
  return {
    ...(Number.isInteger(scope.start) ? {start: scope.start} : {}),
    ...(Number.isInteger(scope.end) ? {end: scope.end} : {}),
    ...(Array.isArray(scope.units) ? {units: scope.units.filter(item => typeof item === 'string')} : {}),
    ...(scope.whole_episode === true ? {whole_episode: true} : {}),
    ...(hints.length ? {scene_hints: hints} : {}),
  };
}

/** 收件校验上下文：本次任务属于哪个阶段、派工范围是什么；缺任务资料时回退派工绑定上的范围快照。 */
function deliveryContext(task, binding) {
  const scope = task?.scope && typeof task.scope === 'object' ? task.scope
    : (binding?.dispatch_scope ?? {});
  return {
    stage: task?.production_stage ?? task?.stage ?? binding?.production_stage ?? null,
    phase: task?.phase ?? binding?.phase ?? null,
    scope,
    scene_hints: [...new Set([...(binding?.dispatch_scope?.scene_hints ?? []),
      ...collectSceneHints(scope), ...collectSceneHints(task?.inputs?.director),
      ...collectSceneHints(task?.director)])],
    // 恢复续写时旧派工范围快照可能已不在内存；本地只做保底核对，无法确认的范围交给平台正式校验。
    recovered: Boolean(task?.recovery_continue || binding?.recovery_continue),
  };
}

/** 分镜派工范围：场次与导演单元必须落在本次派工内；无法确认时交责任人核对，不能只看“首部存在”。 */
function storyboardScopeProblem(context, parsed) {
  const scope = context.scope ?? {};
  const expectedScenes = new Set((context.scene_hints ?? []).flatMap(sceneNumbersFrom));
  const actualScenes = new Set((Array.isArray(parsed?.场) ? parsed.场 : [])
    .flatMap(scene => sceneNumbersFrom(scene?.场号 ?? scene?.场 ?? '')));
  const units = Array.isArray(scope.units) ? scope.units : [];
  const refs = [];
  for (const scene of Array.isArray(parsed?.场) ? parsed.场 : []) {
    for (const group of Array.isArray(scene?.组) ? scene.组 : []) {
      for (const shot of Array.isArray(group?.镜) ? group.镜 : []) {
        for (const key of ['导演场段或单元原编号', '单元原编号']) {
          if (typeof shot?.[key] === 'string') refs.push(shot[key]);
        }
      }
    }
  }
  if (units.length && refs.length && !units.some(unit => refs.some(ref => ref.includes(unit)))) {
    return {reason_code: 'STAGE_SCOPE_MISMATCH',
      reason: `正文引用的导演场段或单元原编号不属于本次派工范围（本次应为 ${units.slice(0, 6).join('、')}`
        + `${units.length > 6 ? ' 等' : ''}）`};
  }
  // 只有“写新分镜”的首次派工按场次严格拦截；返修、放行阶段由平台按候选稿核对范围。
  if (context.phase !== 'production' || scope.whole_episode) return null;
  if (!expectedScenes.size) {
    // 宿主重启后续写旧任务时，旧范围快照可能只在平台侧；本地不凭猜测拦稿，交平台按原派工范围校验。
    if (context.recovered) return null;
    return {reason_code: 'STAGE_SCOPE_UNVERIFIED', needs_human: true,
      reason: '本次派工没有可确认的场次信息，不能只按“首部存在”放行，请由当前责任人核对来源'};
  }
  if (!actualScenes.size) {
    if (context.recovered) return null;
    return {reason_code: 'STAGE_SCOPE_UNVERIFIED', needs_human: true,
      reason: '正文没有可确认的场号，无法确认是否属于本次派工场次，请由当前责任人核对来源'};
  }
  const outside = [...actualScenes].filter(number => !expectedScenes.has(number));
  if (outside.length) {
    return {reason_code: 'STAGE_SCOPE_MISMATCH',
      reason: `本次派工范围是第 ${[...expectedScenes].join('、')} 场，收到正文包含第 ${outside.join('、')} 场`};
  }
  return null;
}

/** 按所属阶段检查正文结构；平台仍会执行完整业务校验，这里只拦住“明显不是本阶段正文”的候选。 */
function stageBodyProblem(context, parsed) {
  const stage = context?.stage;
  if (!stage) return null;
  if (stage === 'storyboard') {
    if (!parsed || typeof parsed !== 'object' || Array.isArray(parsed)) {
      return {reason_code: 'STAGE_STRUCTURE_INVALID',
        reason: '分镜正文必须是包含首部、场和二_制作交接的结构化对象'};
    }
    // 首轮“写新分镜”按结构严格拦截；返修与放行阶段由平台按候选稿核对，避免抢在平台前误判。
    if (context.phase === 'production') {
      if (!parsed['首部'] || typeof parsed['首部'] !== 'object' || Array.isArray(parsed['首部'])) {
        return {reason_code: 'STAGE_STRUCTURE_INVALID',
          reason: '分镜正文缺少首部结构；不能用摘要、回执或提示文字代替'};
      }
      if (!Array.isArray(parsed['场']) || parsed['场'].length === 0) {
        return {reason_code: 'STAGE_STRUCTURE_INVALID', reason: '分镜正文缺少场，或场的列表为空'};
      }
      if (!Array.isArray(parsed['二_制作交接'])) {
        return {reason_code: 'STAGE_STRUCTURE_INVALID', reason: '分镜正文缺少二_制作交接结构；空交接要写空列表'};
      }
    }
    return storyboardScopeProblem(context, parsed);
  }
  if (stage === 'script' && context.phase === 'production'
    && parsed && typeof parsed === 'object' && !Array.isArray(parsed)) {
    const scope = context.scope ?? {};
    const start = Number.isInteger(parsed.start) ? parsed.start : null;
    const end = Number.isInteger(parsed.end) ? parsed.end : null;
    if (Number.isInteger(scope.start) && Number.isInteger(scope.end) && start !== null && end !== null
      && (start < scope.start || end > scope.end || start > end)) {
      return {reason_code: 'STAGE_SCOPE_MISMATCH',
        reason: `本次剧本批次派工范围是原文第 ${scope.start}-${scope.end} 行，收到正文声明第 ${start}-${end} 行`};
    }
    return null;
  }
  return null;
}

/**
 * 登记前分类：顶层回执、工具状态、纯提示文字都不算正文；正文再按阶段检查结构与派工范围。
 * 分类只看顶层字段，候选原文由调用方隔离留痕，不进入可重送队列。
 */
function classifyDeliveryCandidate({candidate, parsedValue, taskId, taskRefs, context}) {
  if (parsedValue && typeof parsedValue === 'object' && !Array.isArray(parsedValue)) {
    const receipt = topLevelReceipt(parsedValue);
    if (receipt) {
      const sameTask = Boolean(receipt.task_ref && [taskId, ...(taskRefs ?? [])]
        .filter(Boolean).some(ref => sameIdentifier(receipt.task_ref, ref)));
      return {kind: 'receipt', receipt, same_task: sameTask, parsed: parsedValue};
    }
    const status = toolStatusObject(parsedValue);
    if (status) return {kind: 'tool_status', parsed: parsedValue};
  } else if (statusNoteCandidate(candidate)) {
    return {kind: 'status_note', parsed: null};
  } else if (promptTextCandidate(candidate)) {
    return {kind: 'prompt_text', parsed: null};
  }
  return {kind: 'body', parsed: parsedValue, problem: stageBodyProblem(context, parsedValue)};
}

/** 用户消息里只认本次任务的编号：长短码等价，忽略空格与 JSON 排版；仅发“继续”不算认领正文。 */
function messageClaimsTask(text, pending) {
  if (typeof text !== 'string' || !text) return false;
  const compact = text.replace(/\s+/g, '').toUpperCase();
  if (!compact) return false;
  const ids = [pending?.taskId, pending?.taskCode, pending?.handoffCode]
    .filter(id => typeof id === 'string' && id).map(id => id.toUpperCase());
  return ids.some(code => [`"TASK_ID":"${code}"`, `"TASKID":"${code}"`, `TASK_ID:${code}`, `TASKID:${code}`,
    `任务编号:${code}`, `任务短码:${code}`, `任务:${code}`].some(pattern => compact.includes(pattern)));
}

/** 宿主事件里的本回合标识：只认明确的回合字段，不拿消息编号冒充回合编号。 */
function eventTurnToken(event) {
  const data = event?.data ?? {};
  const value = data.turn_id ?? data.turnId ?? data.turn_token ?? data.turnToken
    ?? (data.turn && typeof data.turn === 'object' ? data.turn.id : data.turn);
  return value === undefined || value === null ? null : String(value);
}

/** 宿主事件里的消息编号：用于核对“这条回答是不是之前已经归给过别的任务”。 */
function eventMessageId(event) {
  const data = event?.data ?? {};
  const value = data.message?.id ?? data.message_id ?? data.messageId;
  return value === undefined || value === null ? null : String(value);
}

/** Reading label of one dispatched task, kept in the child's own description. */
function taskLabel(task) {
  const clause = task.clause?.number ? ` ${task.clause.number}` : '';
  const scope = task.scope?.start && task.scope?.end ? ` ${task.scope.start}-${task.scope.end}` : '';
  return `${task.name ?? '短剧任务'}${clause}${scope}`.trim().slice(0, 60);
}

/** Stable, unique child name so dispatch is findable under the launching conversation. */
function taskName(task) {
  const id = String(task.task_id ?? '').replace(/[^a-f0-9]/g, '');
  const tail = id.slice(-4) || 'task';
  const clause = String(task.clause?.number ?? '').replace(/\./g, '-').replace(/[^0-9-]/g, '');
  const batch = task.scope?.start ? String(task.scope.start) : '';
  const stage = stageNames[task.production_stage] ?? '';
  const role = stage || (nameKeys.find(([phase]) => phase === task.phase)?.[1] ?? task.phase ?? 'task')
    .toLowerCase().replace(/[^a-z]/g, '').slice(0, 10) || 'task';
  const name = [role, clause || batch, tail].filter(part => part !== '').join('-').slice(0, 32);
  return /^[a-z][a-z0-9-]{0,31}$/.test(name) ? name : `task-${tail}`;
}

/** 中断原因统一成可读文字，避免把对象直接抛给宿主显示成 [object Object]。 */
function toError(cause) {
  if (cause instanceof Error) return cause;
  let text = '';
  if (typeof cause === 'string') text = cause;
  else if (cause) {
    text = cause.message ?? '';
    if (!text) {
      try { text = JSON.stringify(cause); } catch { text = ''; }
    }
  }
  return new Error(text || '短剧工作流已中断');
}

/** 把带可选后缀的语义版本解析成可比较的三段数字；无法解析时返回 null。 */
function versionTuple(text) {
  const match = /^\s*v?(\d+)\.(\d+)\.(\d+)/.exec(String(text ?? ''));
  return match ? match.slice(1).map(Number) : null;
}

function compareVersions(left, right) {
  for (let index = 0; index < 3; index += 1) {
    if (left[index] !== right[index]) return left[index] < right[index] ? -1 : 1;
  }
  return 0;
}

/** 读取平台声明的插件兼容范围；字段缺失或格式不认识时返回 null，不据此拦截派工。 */
export function pluginCompatibility(payload) {
  const compat = payload?.plugin_compat;
  if (!compat || typeof compat !== 'object') return null;
  const min = versionTuple(compat.min_plugin_version);
  const max = versionTuple(compat.max_plugin_version);
  if (!min || !max) return null;
  const major = Number(compat.compatible_major);
  return {min, max, minText: String(compat.min_plugin_version),
    maxText: String(compat.max_plugin_version),
    inclusive: compat.max_is_inclusive !== false,
    major: Number.isInteger(major) ? major : null};
}

/**
 * B4：按本机启动引导的兼容范围核对当前对话实际加载的插件版本。
 * 兼容范围缺失时不拦截；不兼容时说明需重载插件、重启宿主或新开对话。
 */
export function assertPluginCompatible(payload, loaded = version) {
  const compat = pluginCompatibility(payload);
  if (!compat) return null;
  const current = versionTuple(loaded);
  if (!current) return compat;
  const below = compareVersions(current, compat.min) < 0;
  const above = compat.inclusive ? compareVersions(current, compat.max) > 0
    : compareVersions(current, compat.max) >= 0;
  const majorMismatch = compat.major !== null && current[0] !== compat.major;
  if (below || above || majorMismatch) {
    const majorText = compat.major === null ? '' : `，主版本 ${compat.major}`;
    const error = new Error(`当前对话实际加载的短剧插件版本为 ${loaded}，本机短剧平台要求的兼容范围为 `
      + `${compat.minText} 至 ${compat.maxText}${majorText}，功能不兼容；请重新加载插件并重启宿主，`
      + '或新开对话后再继续。旧对话不能沿用不兼容的插件行为，恢复后仍按当前 Harness 最深层级限制派工。');
    error.code = 'PLUGIN_INCOMPATIBLE';
    error.compat = {plugin_version: loaded, min: compat.minText, max: compat.maxText};
    throw error;
  }
  return compat;
}

/** 交稿格式退回时按平台实际返回拼出字段路径、内容或类型、预期结构和局部示例。 */
function issueLines(details) {
  const issues = Array.isArray(details?.errors) && details.errors.length ? details.errors : [details];
  const lines = [];
  const seen = new Set();
  for (const issue of issues) {
    if (!issue || typeof issue !== 'object') continue;
    const field = issue.field ?? issue.path;
    if (field && !seen.has(`field:${field}`)) {
      lines.push(`字段路径：${field}`);
      seen.add(`field:${field}`);
    }
    const received = issue.received ?? issue.actual ?? issue.value;
    if (received !== undefined && !seen.has('received')) {
      const type = Array.isArray(received) ? '数组' : received === null ? 'null'
        : typeof received === 'object' ? '对象' : typeof received === 'string' ? '字符串'
          : typeof received === 'number' ? '数字' : '布尔值';
      lines.push(`收到的内容或类型：${typeof received === 'string' ? received : `${type} ${JSON.stringify(received)}`}`);
      seen.add('received');
    }
    const expected = issue.expected ?? issue.expected_structure;
    if (expected !== undefined && !seen.has('expected')) {
      lines.push(`预期结构：${typeof expected === 'string' ? expected : JSON.stringify(expected)}`);
      seen.add('expected');
    }
    const example = issue.example ?? issue.correct_example;
    if (example !== undefined && !seen.has('example')) {
      lines.push(`局部正确示例：${typeof example === 'string' ? example : JSON.stringify(example)}`);
      seen.add('example');
    }
    const reason = issue.reason;
    if (reason && reason !== details?.message && !seen.has(`reason:${reason}`)) {
      lines.push(`要求：${reason}`);
      seen.add(`reason:${reason}`);
    }
    const allowed = issue.allowed_values;
    if (Array.isArray(allowed) && allowed.length && !seen.has('allowed')) {
      lines.push(`可选值：${allowed.join('、')}`);
      seen.add('allowed');
    }
  }
  // B8：平台按问题短序号填写表退回时，逐项报缺少、多填、重复和错轮，并给出本次交稿示例。
  const detail = details && typeof details === 'object' ? details : {};
  for (const [key, label] of [['missing', '缺少项'], ['extra', '多填项'], ['duplicate', '重复项'],
    ['wrong_round', '错轮项'], ['required_numbers', '应有编号']]) {
    const value = detail[key];
    if (value === undefined || value === null) continue;
    const text = Array.isArray(value) ? value.map(item =>
      typeof item === 'string' ? item : JSON.stringify(item)).join('、') : String(value);
    if (text) lines.push(`${label}：${text}`);
  }
  if (detail.resolutions_sample !== undefined && detail.resolutions_sample !== null) {
    lines.push(`交稿示例：${typeof detail.resolutions_sample === 'string'
      ? detail.resolutions_sample : JSON.stringify(detail.resolutions_sample)}`);
  }
  return lines;
}

/** 分镜段落清单冲突：按平台实际返回拼出当前修订、原段数、当前段数和首处差异。 */
function snapshotConflictLines(details) {
  if (!details || typeof details !== 'object') return [];
  const mismatch = details.first_mismatch ?? details.mismatch ?? details.snapshot_mismatch ?? null;
  const lines = [];
  const revision = details.revision ?? details.current_revision
    ?? (mismatch && typeof mismatch === 'object' ? mismatch.revision : undefined);
  if (revision !== undefined) lines.push(`当前修订：${revision}`);
  const original = details.original_segment_count ?? details.original_count ?? details.expected_count
    ?? (mismatch && typeof mismatch === 'object' ? mismatch.expected_count ?? mismatch.original_count : undefined);
  const current = details.current_segment_count ?? details.current_count ?? details.actual_count
    ?? (mismatch && typeof mismatch === 'object' ? mismatch.actual_count ?? mismatch.current_count : undefined);
  if (original !== undefined) lines.push(`原段数：${original}`);
  if (current !== undefined) lines.push(`当前段数：${current}`);
  const first = details.first_difference ?? details.first_diff;
  if (first !== undefined) {
    lines.push(`首处差异：${typeof first === 'string' ? first : JSON.stringify(first)}`);
  } else if (mismatch && typeof mismatch === 'object' && (mismatch.position !== undefined ||
    mismatch.index !== undefined)) {
    const position = mismatch.position ?? Number(mismatch.index) + 1;
    if (mismatch.kind === 'length') {
      lines.push(`首处差异：第 ${position} 段起段数不同，作者核对版 ${mismatch.expected_count} 段、`
        + `当前 ${mismatch.actual_count} 段`);
    } else {
      const expected = mismatch.expected === undefined ? '无' : JSON.stringify(mismatch.expected);
      const actual = mismatch.actual === undefined ? '无' : JSON.stringify(mismatch.actual);
      const fields = Array.isArray(mismatch.fields) && mismatch.fields.length
        ? `${mismatch.fields.join('、')} 不一致：` : '';
      lines.push(`首处差异：第 ${position} 段（段号 ${mismatch.segment_no ?? '未知'}）${fields}`
        + `原为 ${expected}，当前为 ${actual}`);
    }
  }
  return lines;
}

/** 自检说明按短序号核对时的退回明细：缺项、多填、重复、错轮、本轮应有序号和可直接填写的样例。 */
function resolutionLines(details) {
  if (!details || typeof details !== 'object') return [];
  const lines = [];
  const numbers = values => (Array.isArray(values) ? values : [])
    .filter(value => value !== undefined && value !== null && value !== '')
    .map(value => typeof value === 'object' ? JSON.stringify(value) : String(value));
  const missing = numbers(details.missing);
  if (missing.length) lines.push(`自检说明缺失第 ${missing.join('、')} 项`);
  const missingNotes = numbers(details.missing_notes);
  if (missingNotes.length) lines.push(`第 ${missingNotes.join('、')} 项未填处理说明`);
  const extra = numbers(details.extra);
  if (extra.length) lines.push(`多填了不属于本轮的字段 ${extra.join('、')}`);
  const duplicate = numbers(details.duplicate);
  if (duplicate.length) lines.push(`重复填写第 ${duplicate.join('、')} 项`);
  const wrongRound = numbers(details.wrong_round);
  if (wrongRound.length) lines.push(`第 ${wrongRound.join('、')} 项不属于本轮审核问题（错轮）`);
  const required = numbers(details.required_numbers);
  if (required.length) lines.push(`本轮应逐项填写的短序号：${required.join('、')}`);
  const sample = details.resolutions_sample;
  if (sample !== undefined) {
    lines.push(`本次可直接照填的自检说明：${typeof sample === 'string' ? sample : JSON.stringify(sample)}`);
  }
  const table = Array.isArray(details.issue_table) ? details.issue_table : [];
  if (table.length) {
    const rows = table.slice(0, 20).map(row => {
      const number = row?.number ?? '';
      const clause = row?.clause ? `条款 ${row.clause}` : '';
      const location = row?.location ? `位置 ${typeof row.location === 'string' ? row.location : JSON.stringify(row.location)}` : '';
      return [`第 ${number} 项`, clause, location].filter(Boolean).join('，');
    });
    if (rows.length) lines.push(`本轮问题填写表：${rows.join('；')}${table.length > rows.length ? ' 等' : ''}`);
  }
  return lines;
}

/**
 * 平台错误按业务可读口径拼装：保留平台原文，再补错误码、可执行的下一步和隔离/候选说明。
 * 无权限时不追加会泄露其他会话或项目资料的候选与隔离明细，由调用方用 hidden 关闭。
 */
function errorText(payload, {hidden = false} = {}) {
  const message = typeof payload?.message === 'string' && payload.message
    ? payload.message : '短剧平台未能处理工作流请求';
  const lines = [...issueLines(payload), ...snapshotConflictLines(payload), ...resolutionLines(payload)];
  const code = payload?.code ?? payload?.reason_code;
  if (typeof code === 'string' && code) lines.push(`错误码 ${code}`);
  const advice = payload?.next_action ? null : deliveryErrorAdvice[payload?.reason_code] ?? deliveryErrorAdvice[code];
  if (advice) lines.push(`下一步：${advice}`);
  if (typeof payload?.next_action === 'string' && payload.next_action) lines.push(`平台下一步：${payload.next_action}`);
  if (payload?.world_check && typeof payload.world_check === 'object') {
    const errors = payload.world_check.errors ?? payload.world_check.diff;
    if (Array.isArray(errors) && errors.length) {
      lines.push(`档案差异：${errors.map(item => typeof item === 'string' ? item
        : item?.reason ?? item?.path ?? JSON.stringify(item)).slice(0, 8).join('；')}`);
    }
  }
  if (!hidden && Array.isArray(payload?.candidates) && payload.candidates.length) {
    const candidates = payload.candidates.map(item => typeof item === 'string' ? item
      : item?.task_code ?? item?.task_short_id ?? item?.task_id ?? JSON.stringify(item));
    lines.push(`可核对的任务短码：${candidates.join('、')}`);
  }
  if (!hidden && Array.isArray(payload?.isolated) && !payload.isolated.length) {
    // 平台只回空隔离结果时也要写明留痕状态，不能把空原因当成无需处理。
    lines.push('已隔离留痕：平台未给出原因，已留痕待排查，请勿反复重交，先由调度者核对隔离记录');
  } else if (!hidden && currentIsolation(payload?.isolated)) {
    const detail = isolationOutput(payload.isolated, {reasonCode: 'ISOLATED'});
    lines.push(`已隔离留痕：${detail.reason_code}${detail.reason ? `：${detail.reason}` : ''}`
      + (detail.next_action ? `；下一步：${detail.next_action}` : ''));
  }
  if (!hidden && payload?.superseded) lines.push('该稿已被新稿或新修订取代，不再自动重传');
  return lines.length ? `${message}（${lines.join('；')}）` : message;
}

/** 派工绑定：领取包、派工包或恢复接口带 dispatch_binding 时读出并归一化；字段缺失返回 null 走兼容回退。 */
export function dispatchBinding(source) {
  const raw = source?.dispatch_binding;
  if (!raw || typeof raw !== 'object') return null;
  const text = (value, keys) => {
    for (const key of keys) if (typeof value?.[key] === 'string' && value[key]) return value[key];
    return undefined;
  };
  const conversation = text(raw, ['conversation', 'scheduler_conversation', 'driver']);
  const runId = text(raw, ['run_id']);
  const runCode = text(raw, ['run_code']);
  const taskId = text(raw, ['task_id']);
  const taskCode = text(raw, ['task_code', 'task_short_id']);
  const author = text(raw, ['author', 'author_session', 'author_session_id']);
  const dispatcher = text(raw, ['dispatcher', 'current_dispatcher', 'scheduler']);
  const deliveryMode = text(raw, ['delivery_mode', 'delivery']);
  const state = text(raw, ['state']);
  const generation = raw.takeover_generation ?? raw.generation;
  // 派工代次是本次派工事实的一部分；平台领取包/恢复视图直接给 dispatch_generation 时原样带出，
  // 旧记录只有 takeover_generation/generation 时才退回旧字段，不能拿写作代次冒充派工代次。
  const dispatchGeneration = raw.dispatch_generation ?? generation;
  const inputRevision = raw.input_revision ?? raw.adopted_revision;
  const claimed = typeof raw.claimed === 'boolean' ? raw.claimed : undefined;
  const expired = typeof raw.expired === 'boolean' ? raw.expired : undefined;
  const claimedAt = raw.claimed_at;
  const establishedAt = raw.established_at;
  // 回合归属与交付要求：恢复和收件都按平台下发的同一份口径核对，不靠本地猜。
  const turnId = text(raw, ['turn_id', 'turnId']);
  const episodeId = text(raw, ['episode_id', 'episodeId']);
  const requiredDelivery = text(raw, ['required_delivery', 'requiredDelivery']);
  const lastChannel = text(raw, ['last_channel', 'lastChannel']);
  const submitAction = raw.submit_action && typeof raw.submit_action === 'object' ? raw.submit_action : null;
  const scope = raw.scope && typeof raw.scope === 'object' ? raw.scope : null;
  const bindingCheck = raw.binding_check && typeof raw.binding_check === 'object' ? raw.binding_check : null;
  if (![conversation, runId, runCode, taskId, taskCode, author, dispatcher, deliveryMode, state].some(Boolean)
    && generation === undefined && inputRevision === undefined && claimed === undefined && expired === undefined) return null;
  return {
    ...(conversation ? {conversation} : {}),
    ...(runId ? {run_id: runId} : {}),
    ...(runCode ? {run_code: runCode} : {}),
    ...(taskId ? {task_id: taskId} : {}),
    ...(taskCode ? {task_code: taskCode} : {}),
    ...(author ? {author} : {}),
    ...(dispatcher ? {dispatcher} : {}),
    ...(deliveryMode ? {delivery_mode: deliveryMode} : {}),
    ...(state ? {state} : {}),
    ...(generation !== undefined && generation !== null ? {takeover_generation: generation} : {}),
    ...(dispatchGeneration !== undefined && dispatchGeneration !== null
      ? {dispatch_generation: dispatchGeneration} : {}),
    ...(raw.writer_generation !== undefined ? {writer_generation: raw.writer_generation} : {}),
    ...(inputRevision !== undefined && inputRevision !== null ? {input_revision: inputRevision} : {}),
    ...(claimed !== undefined ? {claimed} : {}),
    ...(claimedAt !== undefined ? {claimed_at: claimedAt} : {}),
    ...(establishedAt !== undefined ? {established_at: establishedAt} : {}),
    ...(expired !== undefined ? {expired} : {}),
    ...(turnId ? {turn_id: turnId} : {}),
    ...(episodeId ? {episode_id: episodeId} : {}),
    ...(requiredDelivery ? {required_delivery: requiredDelivery} : {}),
    ...(lastChannel ? {last_channel: lastChannel} : {}),
    ...(submitAction ? {submit_action: submitAction} : {}),
    ...(scope ? {scope} : {}),
    ...(bindingCheck ? {binding_check: bindingCheck} : {}),
  };
}

/** 编号比较：长短编号原样，六位短码大小写不敏感；不按字符长度猜测归属。 */
export function sameIdentifier(left, right) {
  if (typeof left !== 'string' || typeof right !== 'string') return false;
  const first = left.trim();
  const second = right.trim();
  if (!first || !second) return false;
  if (first === second) return true;
  if (shortCodePattern.test(first) || shortCodePattern.test(second)) return first.toUpperCase() === second.toUpperCase();
  return first.toLowerCase() === second.toLowerCase();
}

/**
 * 成员身份回读：只把平台成员表里的真实会话编号当作可授权身份；显示名匹配只在能唯一映射到
 * 真实成员时用于还原，找不到映射就标为未核实，绝不由插件自行授权。成员表缺失时沿用平台字段。
 */
function resolveMemberIdentity(members, candidate) {
  const list = Array.isArray(members) ? members : [];
  if (typeof candidate !== 'string' || !candidate.trim()) {
    return {agent: null, verified: false, source: 'missing'};
  }
  const real = list.find(item => sameIdentifier(item?.agent, candidate));
  if (real) return {agent: real.agent, display_name: real.display_name ?? null, verified: true, source: 'member_id'};
  const byLabel = list.find(item => item?.display_name && item.display_name === candidate);
  if (byLabel) return {agent: byLabel.agent, display_name: byLabel.display_name ?? candidate,
    verified: true, source: 'member_display_name'};
  if (!list.length) return {agent: candidate, verified: true, source: 'platform_field'};
  return {agent: candidate, verified: false, source: 'unregistered_identity'};
}

/**
 * 无派工绑定且平台无法按任务短码定位时的可执行说明：不猜对话、不改用根会话或派工消息里的旧对话号。
 * 平台按可见性/权限拒绝时明确说“当前会话不在本轮授权范围”，不显示成轮次不存在或编号写错；
 * 投递权限由平台判定，这里给出可交稿身份、授权接手和换会话的具体入口。
 */
function bindingRecoveryError(cause, {runRef, taskRef, unknown = false} = {}) {
  const refs = [runRef ? `轮次短码 ${runRef}` : '', taskRef ? `任务短码 ${taskRef}` : '']
    .filter(Boolean).join('、');
  const code = cause?.code ?? 'BINDING_UNRECOVERABLE';
  const notVisible = ['RUN_NOT_FOUND', 'NOT_FOUND'].includes(code)
    && /不属于当前|不可见|授权范围/.test(cause?.details?.message ?? '');
  const scopeDenied = notVisible || ['DISPATCH_SESSION_MISMATCH', 'AUTHOR_MISMATCH',
    'SCOPE_MISMATCH', 'NOT_AUTHORIZED', 'SESSION_NOT_AUTHORIZED', 'UNAUTHORIZED', 'FORBIDDEN']
    .includes(code);
  const detail = cause?.message ? `平台原因码 ${code}：${cause.message}。` : '';
  const message = cause?.details?.next_action ? detail : scopeDenied
    ? (notVisible ? '请先核对原轮次和任务编号；若已核实任务仍在，则是授权范围问题，不是轮次不存在。'
      : '当前会话没有通过本轮授权范围核对。')
      + detail
      + `请当前调度者按${refs || '任务短码'}核对领取与派工。创作可由原作者、已授权的主 Agent 续交或按需 reassign；`
      + '审核结论只能由本任务独立审核员提交，未派工时按原轮次恢复监督。只有确需更换失联负责人时才申请 takeover。'
    : '平台没有按本次提供的编号返回该任务所属轮次，插件没有改用根会话、旧对话号或其他会话猜归属。'
      + (unknown ? '平台没有提供派工恢复入口，或恢复请求连接中断。' : detail)
      + `请核对派工消息里的${refs || '任务短码'}后重试；仍未定位时由调度者在原轮次恢复派工/授权接手后再交。`;
  const error = new Error(message);
  error.code = code;
  error.details = cause?.details ?? {code};
  error.rejected = true;
  return error;
}

/** 任务输入修订：平台下发哪个字段就用哪个，缺失时返回 undefined，不猜版本。 */
function taskInputRevision(task) {
  for (const key of ['input_revision', 'adopted_revision', 'source_revision', 'revision']) {
    const value = task?.[key];
    if (typeof value === 'number' && Number.isFinite(value)) return value;
    if (typeof value === 'string' && value.trim()) return value.trim();
  }
  return undefined;
}

/** 暂存记录里的身份与版本信息：只写入实际存在的字段，旧文件没有这些字段时按原口径兼容。 */
function bindingMeta(binding, extra = {}) {
  if (!binding) return {...extra};
  return {
    ...(binding.run_id ? {run_id: binding.run_id} : {}),
    ...(binding.run_code ? {run_code: binding.run_code} : {}),
    ...(binding.task_short_id || binding.task_code ? {task_code: binding.task_short_id ?? binding.task_code} : {}),
    ...(binding.author ? {author: binding.author} : {}),
    ...(binding.dispatcher ? {dispatcher: binding.dispatcher} : {}),
    ...(binding.writer_generation !== undefined ? {writer_generation: binding.writer_generation} : {}),
    ...(binding.takeover_generation !== undefined ? {takeover_generation: binding.takeover_generation} : {}),
    ...(binding.claimed !== undefined ? {claimed: binding.claimed} : {}),
    ...(binding.delivery_mode ? {delivery_mode: binding.delivery_mode} : {}),
    ...(binding.input_revision !== undefined ? {input_revision: binding.input_revision} : {}),
    ...extra,
  };
}

/** 平台把“等补料”作为退回原因而不是交稿失败；读出缺料清单，缺字段时返回 null。 */
function waitingMaterial(cause) {
  const details = cause?.details ?? {};
  const list = details.waiting_material ?? details.missing_material;
  if (!Array.isArray(list) || !list.length) return null;
  return list.map(item => typeof item === 'string' ? item : JSON.stringify(item));
}

/** 平台可能下发的纠正编号：任务领取信息里存在才在补交时带上，缺失不影响。 */
function taskCorrection(task) {
  const id = task?.correction_id ?? task?.correction_pending ?? task?.correction?.id;
  return typeof id === 'string' && id ? id : undefined;
}

/** 平台可能下发的分镜段落清单快照字段：存在才在交稿时原样带回，缺失不影响。 */
function taskSnapshot(task) {
  const snapshot = {};
  for (const key of ['segment_snapshot', 'storyboard_segments', 'storyboard_snapshot']) {
    if (task?.[key] !== undefined && task[key] !== null) snapshot[key] = task[key];
  }
  return snapshot;
}

// ---------------------------------------------------------------- 执行设置（服务商、模型、思考强度）

/** 关闭思考在宿主模型清单里可能使用的思考等级标识；只在清单明确列出时才算支持关闭。 */
const offEffortIds = new Set(['off', 'none', 'disabled', '关闭']);

/** 思考强度的四种状态：未提供、自动、关闭、指定等级。阶段配置只能建议，不能覆盖发起设置。 */
function reasoningState(value) {
  if (value === undefined || value === null || value === '') return 'not_provided';
  const text = String(value).trim();
  if (!text) return 'not_provided';
  if (text === 'auto' || text === '自动') return 'auto';
  if (offEffortIds.has(text.toLowerCase()) || text === 'false') return 'off';
  return 'level';
}

function reasoningLabel(value) {
  return {not_provided: '未提供', auto: '自动', off: '关闭思考'}[reasoningState(value)]
    ?? `等级 ${value}`;
}

/** 宿主当前有效的执行设置：优先读取 Agent 当前的模型选择，再回退创建时的执行参数。 */
function currentSelection(agent) {
  try {
    const current = agent?.model?.current?.();
    if (current && typeof current === 'object' && typeof current.provider === 'string' && current.provider &&
        typeof current.model === 'string' && current.model) {
      return {provider: current.provider, model: current.model,
        ...(current.reasoningEffort !== undefined ? {reasoningEffort: current.reasoningEffort} : {})};
    }
  } catch {
    // 宿主没有模型选择服务时回退执行参数，不因此阻断派工。
  }
  const options = agent?.options ?? {};
  const provider = options.provider ?? options.modelProvider;
  const model = options.model ?? options.modelKey;
  const effort = options.reasoningEffort ?? options.reasoning_effort ?? options.thinking;
  if (![provider, model].some(value => typeof value === 'string' && value)) return null;
  return {
    ...(typeof provider === 'string' && provider ? {provider} : {}),
    ...(typeof model === 'string' && model ? {model} : {}),
    ...(typeof effort === 'string' && effort ? {reasoningEffort: effort} : {}),
  };
}

/**
 * 主 Agent 发起任务时选定的执行设置：未传思考强度按服务商默认（自动）如实上报，
 * 关闭思考和指定等级原样保留；阶段配置只能建议，不能覆盖这组设置。
 */
function hostTaskSettings(agent) {
  const selection = currentSelection(agent);
  if (!selection) return null;
  const effort = selection.reasoningEffort;
  const state = effort === undefined ? 'auto' : reasoningState(effort);
  return {
    provided: true,
    ...(selection.provider ? {provider: selection.provider} : {}),
    ...(selection.model ? {model: selection.model} : {}),
    ...(selection.provider && selection.model ? {model_key: `${selection.provider}/${selection.model}`} : {}),
    reasoning_effort: state === 'level' ? effort : state,
    reasoning_state: state,
    source: 'user',
  };
}

/**
 * 平台任务的执行设置：优先读平台固定的 task_settings，缺失时回退旧字段。
 * 只读取实际存在的项；没有可识别内容时返回 null，不补猜等级或模型。
 */
export function taskSettings(source) {
  if (!source || typeof source !== 'object') return null;
  const settings = source.task_settings && typeof source.task_settings === 'object'
    ? source.task_settings : null;
  const provider = settings?.provider ?? source.provider ?? source.model_provider;
  const model = settings?.model ?? settings?.model_key ?? source.model ?? source.model_name;
  const effort = settings?.reasoning_effort ?? source.reasoning_effort ?? source.reasoningEffort;
  const state = settings?.reasoning_state ?? reasoningState(effort);
  const known = [provider, model].some(value => typeof value === 'string' && value) || state !== 'not_provided';
  if (!known) return null;
  const label = reasoningLabel(state === 'level' ? effort : state);
  return {
    ...(typeof provider === 'string' && provider ? {provider} : {}),
    ...(typeof model === 'string' && model ? {model} : {}),
    reasoning_state: state,
    reasoning_label: label,
    ...(state === 'level' && effort !== undefined ? {reasoning_effort: String(effort)} : {}),
    ...(state !== 'level' ? {reasoning_effort: state} : {}),
    ...(settings?.source ? {source: settings.source} : {}),
    ...(settings?.provided === false ? {provided: false} : {}),
  };
}

/** 发起执行设置与授权记录：只有同时选齐服务商、模型、思考强度与范围才算用户明确授权。 */
function taskAuthorization(source) {
  const raw = source?.task_settings_authorization;
  if (!raw || typeof raw !== 'object') return null;
  const target = raw.target && typeof raw.target === 'object' ? raw.target : {};
  return {target: {
    ...(typeof target.provider === 'string' && target.provider ? {provider: target.provider} : {}),
    ...(typeof target.model === 'string' && target.model ? {model: target.model} : {}),
    ...(target.reasoning_effort !== undefined ? {reasoning_effort: target.reasoning_effort} : {}),
  }, ...(raw.scope ? {scope: raw.scope} : {}), ...(raw.source ? {source: raw.source} : {}),
  ...(raw.authorized_at ? {authorized_at: raw.authorized_at} : {}),
  ...(raw.expires_at ? {expires_at: raw.expires_at} : {}), ...(raw.reason ? {reason: raw.reason} : {}),
  ...(raw.on_expiry ? {on_expiry: raw.on_expiry} : {})};
}

/** 用户授权是否仍在有效期内；到期后恢复原任务设置（平台口径 on_expiry=restore），不再沿用。 */
function authorizationActive(authorization, now = Date.now()) {
  if (!authorization) return false;
  const expires = Number(authorization.expires_at);
  if (!Number.isFinite(expires) || expires <= 0) return true;
  return now < (expires > 1e12 ? expires : expires * 1000);
}

/** 两项设置的差异：阶段配置与建议值不能覆盖发起设置，单独改思考强度也按切换处理。 */
function settingsConflict(authorized, actual) {
  if (!authorized || !actual) return [];
  const conflicts = [];
  for (const [key, label] of [['provider', '服务商'], ['model', '模型']]) {
    const left = authorized[key];
    const right = actual[key];
    if (left && right && left !== right) conflicts.push(`${label}：${left} ≠ ${right}`);
  }
  const leftEffort = authorized.reasoning_state === 'level'
    ? `level:${authorized.reasoning_effort}` : authorized.reasoning_state;
  const rightEffort = actual.reasoning_state === 'level'
    ? `level:${actual.reasoning_effort}` : actual.reasoning_state;
  if (leftEffort && rightEffort && leftEffort !== rightEffort) {
    conflicts.push(`思考强度：${authorized.reasoning_label ?? leftEffort} ≠ ${actual.reasoning_label ?? rightEffort}`);
  }
  return conflicts;
}

/** 执行设置的中文摘要；缺项时明写“无法核实”，不猜等级。 */
export function executionSettingsText(settings) {
  if (!settings) {
    return '无法核实：平台没有返回本次任务的执行设置，需要用户明确指定服务商、模型和思考强度。';
  }
  const state = settings.reasoning_state ?? reasoningState(settings.reasoning_effort);
  const label = state === 'level' ? `等级 ${settings.reasoning_effort}`
    : {auto: '自动', off: '关闭思考', not_provided: '未提供'}[state] ?? '无法核实';
  const parts = [`服务商 ${settings.provider ?? '无法核实'}`, `模型 ${settings.model ?? '无法核实'}`,
    `思考强度 ${label}`];
  if (settings.basis === 'authorization') parts.push(`来源 用户授权（范围 ${settings.scope ?? 'run'}）`);
  if (settings.verified === 'verified') parts.push('执行前已核对目标模型与思考等级可用');
  else if (settings.verification_note) parts.push(`实际设置无法核实：${settings.verification_note}`);
  return parts.join('、');
}

/** 平台逐次派工记录：发起设置、实际设置、授权来源、适用范围与执行时间；缺项标“无法核实”。 */
function dispatchSettingsView(source) {
  const record = source?.dispatch_settings;
  if (!record || typeof record !== 'object') return null;
  return {
    requested: record.requested ?? '无法核实',
    effective: record.effective ?? '无法核实',
    authorization_source: record.authorization_source ?? '无法核实',
    scope: record.scope ?? '无法核实',
    dispatched_at: record.dispatched_at ?? '无法核实',
    verification: record.verification ?? '无法核实',
    ...(record.model_key ? {model_key: record.model_key} : {}),
  };
}

/** 派工记录里的发起/实际设置可能是平台对象，转成可读设置而不是 [object Object]。 */
function dispatchSettingValue(value) {
  if (typeof value === 'string' && value) return value;
  if (!value || typeof value !== 'object') return '无法核实';
  const state = value.reasoning_state ?? reasoningState(value.reasoning_effort);
  const label = state === 'level' ? `等级 ${value.reasoning_effort}`
    : {auto: '自动', off: '关闭思考', not_provided: '未提供'}[state] ?? '无法核实';
  const parts = [];
  if (value.provider) parts.push(`服务商 ${value.provider}`);
  if (value.model) parts.push(`模型 ${value.model}`);
  parts.push(`思考强度 ${label}`);
  if (value.basis === 'authorization') parts.push('来源 用户授权');
  return parts.join('、');
}

/** 派工记录的中文摘要，供派工说明和主 Agent 查看发起、实际、授权与执行时间。 */
function dispatchSettingsText(record) {
  if (!record) return '';
  return `派工记录：发起 ${dispatchSettingValue(record.requested)}；实际 ${dispatchSettingValue(record.effective)}；`
    + `授权来源 ${record.authorization_source ?? '无法核实'}；生效范围 ${record.scope ?? '无法核实'}；`
    + `执行时间 ${record.dispatched_at ?? '无法核实'}；执行前核对 ${record.verification ?? '无法核实'}`;
}

/** 模型清单项统一成平台契约字段；能力信息缺失时标“能力未知”，不猜等级。 */
function modelItem(item, overrides = {}) {
  if (!item || typeof item !== 'object') return null;
  const provider = item.provider ?? item.model_provider ?? item.provider_label;
  const model = item.model ?? item.model_name ?? (typeof item.name === 'string' ? item.name : undefined);
  if (typeof model !== 'string' || !model) return null;
  const reasoning = item.reasoning && typeof item.reasoning === 'object' ? item.reasoning : null;
  const rawLevels = Array.isArray(item.levels) ? item.levels
    : Array.isArray(item.reasoning_efforts) ? item.reasoning_efforts
      : Array.isArray(reasoning?.efforts) ? reasoning.efforts : undefined;
  const levels = rawLevels ? rawLevels.map(level => typeof level === 'string' ? level : level?.id)
    .filter(value => typeof value === 'string' && value) : undefined;
  const known = typeof item.capabilities_known === 'boolean' ? item.capabilities_known
    : typeof item.capability_known === 'boolean' ? item.capability_known
      : Boolean(reasoning || (levels && levels.length));
  const supportsOff = typeof item.supports_off === 'boolean' ? item.supports_off
    : levels ? levels.some(level => offEffortIds.has(String(level).toLowerCase())) : undefined;
  const supportsAuto = typeof item.supports_auto === 'boolean' ? item.supports_auto
    : reasoning ? true : undefined;
  const available = typeof item.available === 'boolean' ? item.available : overrides.available;
  const current = Boolean(item.current || overrides.current);
  return {
    ...(typeof provider === 'string' && provider ? {provider} : {}),
    model,
    ...(typeof item.name === 'string' && item.name && item.name !== model ? {name: item.name} : {}),
    ...(levels && levels.length ? {levels} : {}),
    ...(typeof supportsOff === 'boolean' ? {supports_off: supportsOff} : {}),
    ...(typeof supportsAuto === 'boolean' ? {supports_auto: supportsAuto} : {}),
    ...(typeof available === 'boolean' ? {available} : {}),
    capabilities_known: Boolean(known),
    ...(typeof item.status === 'string' ? {status: item.status}
      : overrides.status ? {status: overrides.status} : {}),
    ...(typeof item.status_label === 'string' ? {status_label: item.status_label} : {}),
    ...(typeof item.availability_basis === 'string' ? {availability_basis: item.availability_basis}
      : typeof item.basis === 'string' ? {availability_basis: item.basis}
        : overrides.availability_basis ? {availability_basis: overrides.availability_basis} : {}),
    ...(current ? {current: true} : {}),
  };
}

/** 平台返回的模型清单：兼容 {models:[...]} 与裸数组，读取 data.models 优先。 */
function modelList(payload) {
  const list = Array.isArray(payload?.models) ? payload.models
    : Array.isArray(payload) ? payload : [];
  return list.map(item => modelItem(item)).filter(Boolean);
}

/**
 * 宿主已接入的模型清单：优先按服务商分组读取宿主模型注册表，能力信息按需解析。
 * 模型清单只列出名称时不猜思考等级，标为能力未知；查询不发起推理请求。
 */
async function hostModelCatalog(ctx, agent, {resolveCapabilities = 'current', signal} = {}) {
  const items = [];
  const failures = [];
  const selection = currentSelection(agent) ?? {};
  const shouldResolve = (provider, model) => resolveCapabilities === 'all'
    || (provider === selection.provider && model === selection.model);
  const llm = (() => {
    try { return ctx.get('llm'); } catch { return null; }
  })();
  const enrich = async item => {
    if (!item) return null;
    // 能力解析结果和不可用原因优先于“清单已列出”的原始依据。
    const {availability_basis: listedBasis, ...base} = item;
    if (!llm || typeof llm.resolveModelInfo !== 'function') {
      return modelItem({...base, capabilities_known: false},
        {availability_basis: '宿主没有提供模型能力查询，无法核实思考等级，不猜等级'});
    }
    if (!shouldResolve(base.provider, base.model)) {
      return modelItem({...base, capabilities_known: false},
        {availability_basis: '清单只列出模型名称；切换前刷新清单再核对思考等级'});
    }
    try {
      const info = await llm.resolveModelInfo(base.provider, base.model, signal);
      const capabilities = Boolean(info?.reasoning);
      return modelItem({...base, reasoning: info?.reasoning, capabilities_known: capabilities},
        {availability_basis: base.current ? '当前对话实际使用，宿主已返回模型能力'
          : (listedBasis ?? '宿主模型清单列出，已核对能力')});
    } catch (cause) {
      return modelItem({...base, capabilities_known: false},
        {availability_basis: `宿主无法返回该模型能力：${toError(cause).message}`});
    }
  };
  if (llm && typeof llm.listProviders === 'function' && typeof llm.listModels === 'function') {
    let providers;
    try {
      providers = llm.listProviders() ?? [];
    } catch (cause) {
      failures.push({scope: 'providers', reason: toError(cause).message});
      providers = [];
    }
    for (const provider of providers) {
      const providerId = typeof provider?.id === 'string' ? provider.id : '';
      if (!providerId) continue;
      let models;
      try {
        models = (await llm.listModels(providerId)) ?? [];
      } catch (cause) {
        failures.push({provider: providerId, reason: toError(cause).message});
        continue;
      }
      for (const model of models) {
        const modelId = model?.id ?? model?.model;
        const base = modelItem({provider: providerId, model: modelId, name: model?.name,
          available: true, availability_basis: `宿主模型清单列出服务商 ${providerId}`});
        if (base) items.push(await enrich(base));
      }
    }
  } else {
    for (const key of ['models', 'modelCatalog', 'modelRouter', 'modelRoutes', 'modelProviders']) {
      let service;
      try { service = ctx.get(key); } catch { continue; }
      if (!service) continue;
      try {
        const value = typeof service.listModels === 'function' ? service.listModels()
          : typeof service.catalog === 'function' ? service.catalog()
            : typeof service.list === 'function' ? service.list()
              : typeof service.routes === 'function' ? service.routes() : undefined;
        items.push(...modelList(value).map(item => modelItem(item, {available: true})));
      } catch {
        // 旧宿主模型服务不可用时按无法核实处理，不阻断派工。
      }
    }
    if (Array.isArray(agent?.options?.availableModels)) {
      items.push(...modelList(agent.options.availableModels).map(item => modelItem(item, {available: true})));
    }
    if (agent?.options?.modelCatalog) {
      items.push(...modelList(agent.options.modelCatalog).map(item => modelItem(item, {available: true})));
    }
  }
  if (selection.provider && selection.model) {
    const own = modelItem({provider: selection.provider, model: selection.model, available: true,
      capabilities_known: false, current: true, status: 'current',
      availability_basis: '当前对话实际使用的执行设置'});
    items.push(await enrich(own));
  }
  const merged = new Map();
  for (const item of items.filter(Boolean)) {
    const key = `${item.provider ?? ''}:${item.model}`;
    const previous = merged.get(key);
    if (!previous || (!previous.current && item.current)) merged.set(key, item);
  }
  return {items: [...merged.values()], failures};
}

/** 用户明确选择的目标组合：缺任何一项都不算授权，交由调用方解释原因。 */
function authorizationFields(args) {
  const provider = typeof args.model_provider === 'string' ? args.model_provider.trim() : '';
  const model = typeof args.model_name === 'string' ? args.model_name.trim() : '';
  const effort = typeof args.reasoning_effort === 'string' ? args.reasoning_effort.trim() : '';
  const scope = typeof args.model_scope === 'string' ? args.model_scope.trim() : '';
  if (![provider, model, effort, scope].some(Boolean)) return {};
  const missing = [];
  if (!provider) missing.push('服务商（model_provider）');
  if (!model) missing.push('模型（model_name）');
  if (!effort) missing.push('思考强度（reasoning_effort）');
  if (!scope) missing.push('生效范围（model_scope）');
  if (missing.length) return {missing};
  return {authorization: {
    target: {provider, model, reasoning_effort: effort},
    scope, source: 'user',
    authorized_at: Math.floor(Date.now() / 1000),
    reason: typeof args.reason === 'string' && args.reason ? args.reason : '用户明确选择目标模型、思考强度和生效范围',
    on_expiry: 'restore',
  }};
}

/**
 * 发起/续跑随请求提交的执行设置、用户授权与宿主模型清单。
 * 清单缺失或能力未知时不阻断派工，由平台标“无法核实”；用户未给齐切换目标时明确拒绝。
 */
async function settingsRequestFields(ctx, agent, args, {signal, platform, root} = {}) {
  const fields = {};
  // 子 Agent 只是代发起任务：执行设置和模型清单取树根会话当前选择，不把子会话自己的模型或思考强度
  // 当成用户给本任务选定的设置；用户显式给出的切换授权仍按原规则单独提交并在有效期内覆盖。
  const sourceAgent = root ?? agent;
  const settings = hostTaskSettings(sourceAgent);
  if (settings) {
    fields.task_settings = {...settings,
      ...(platform?.workflow_version ? {workflow_version: platform.workflow_version} : {}),
      ...(typeof sourceAgent?.id === 'string' && sourceAgent.id ? {initiator: sourceAgent.id} : {})};
  }
  const {authorization, missing} = authorizationFields(args);
  if (missing) {
    return {error: '要切换本次任务的执行设置，必须由用户明确给出目标服务商、模型、思考强度和生效范围；'
      + `还缺 ${missing.join('、')}。普通“继续”、Agent 自己的判断、超时和配置默认值都不能代替用户授权。`};
  }
  if (authorization) fields.task_settings_authorization = authorization;
  const catalog = await hostModelCatalog(ctx, sourceAgent, {signal, resolveCapabilities: 'current'});
  const list = catalog.items.map(item => ({
    ...(item.provider ? {provider: item.provider} : {}),
    model: item.model,
    available: item.available !== false,
    ...(item.levels?.length ? {levels: item.levels} : {}),
    ...(typeof item.supports_off === 'boolean' ? {supports_off: item.supports_off} : {}),
    ...(typeof item.supports_auto === 'boolean' ? {supports_auto: item.supports_auto} : {}),
    capabilities_known: item.capabilities_known !== false,
  }));
  if (list.length) fields.available_models = list;
  return {fields, settings, catalog};
}

/** 领取包里的实际执行设置：优先平台给出的实际设置，缺失回退发起设置与旧字段；授权在有效期内覆盖。 */
export function claimTaskSettings(task) {
  const explicit = Boolean(task && (Object.hasOwn(task, 'task_settings')
    || Object.hasOwn(task, 'task_settings_effective')));
  const effective = task?.task_settings_effective && typeof task.task_settings_effective === 'object'
    ? task.task_settings_effective : null;
  const base = effective ? {
    provided: effective.provided !== false,
    ...(typeof effective.provider === 'string' && effective.provider ? {provider: effective.provider} : {}),
    ...(typeof effective.model === 'string' && effective.model ? {model: effective.model} : {}),
    reasoning_state: effective.reasoning_state ?? reasoningState(effective.reasoning_effort),
    ...(effective.reasoning_effort !== undefined ? {reasoning_effort: effective.reasoning_effort} : {}),
    ...(effective.basis ? {basis: effective.basis} : {}),
    ...(effective.source ? {source: effective.source} : {}),
    ...(effective.scope ? {scope: effective.scope} : {}),
    ...(effective.verified ? {verified: effective.verified} : {}),
    ...(effective.verification_note ? {verification_note: effective.verification_note} : {}),
  } : (taskSettings(task) ?? {provided: false, reasoning_state: 'not_provided'});
  const authorization = taskAuthorization(task);
  const active = authorizationActive(authorization);
  let settings = {...base};
  if (authorization && active) {
    const target = authorization.target;
    settings = {...settings,
      ...(target.provider ? {provider: target.provider} : {}),
      ...(target.model ? {model: target.model} : {}),
      ...(target.reasoning_effort !== undefined ? {
        reasoning_effort: target.reasoning_effort,
        reasoning_state: reasoningState(target.reasoning_effort),
      } : {}),
      basis: 'authorization', source: authorization.source ?? 'user', scope: authorization.scope ?? 'run'};
  }
  settings.reasoning_label = reasoningLabel(settings.reasoning_state === 'level'
    ? settings.reasoning_effort : settings.reasoning_state);
  // 阶段配置里的模型和思考强度只能作为建议，不能顶替用户选定的执行设置。
  const stageSuggested = effective?.basis === 'stage_config';
  const known = !stageSuggested && (Boolean(settings.provider || settings.model)
    || ['auto', 'off', 'level'].includes(settings.reasoning_state));
  const verification = task?.settings_verification && typeof task.settings_verification === 'object'
    ? {...task.settings_verification} : null;
  const blocked = [];
  if (Array.isArray(verification?.blocked)) blocked.push(...verification.blocked.filter(Boolean));
  // 执行前重新核对：平台按授权生效的实际设置必须与用户授权目标一致，否则先阻止派工。
  if (authorization && active && effective?.basis === 'authorization') {
    const conflicts = settingsConflict({
      ...authorization.target,
      reasoning_state: reasoningState(authorization.target.reasoning_effort),
      reasoning_label: reasoningLabel(authorization.target.reasoning_effort),
    }, {
      ...base,
      reasoning_state: base.reasoning_state ?? reasoningState(base.reasoning_effort),
    });
    if (conflicts.length) {
      blocked.push(`用户授权的目标组合与实际生效设置不一致（${conflicts.join('；')}），`
        + '请让用户重新确认服务商、模型、思考强度和生效范围后再派工');
    }
  }
  if (explicit && !known) {
    blocked.push(stageSuggested
      ? `平台没有本任务的发起执行设置，阶段配置建议的模型${settings.model ? `（${settings.model}）` : ''}`
        + '和思考强度只能作为建议，不能代替用户选择；请展示已知信息，让用户明确指定服务商、模型、'
        + '思考强度和生效范围后，再用续跑入口传入并继续'
      : '平台没有返回本任务可用的发起执行设置（服务商、模型、思考强度），'
        + '不能按阶段配置或默认值代替用户选择；请展示已知信息，让用户明确指定服务商、模型、思考强度和生效范围后，'
        + '再用续跑入口传入并继续');
  }
  return {
    explicit, settings: known ? settings : null, authorization,
    authorization_active: active, authorization_expired: Boolean(authorization && !active),
    verification, dispatch: dispatchSettingsView(task), blocked,
  };
}

/** 重建或新建子会话时沿用的执行设置：服务商、模型、思考强度与输出上限按实际设置传入。 */
function childAgentOptions(settings, task) {
  const options = {};
  if (settings?.provider) options.provider = settings.provider;
  if (settings?.model) options.model = settings.model;
  const state = settings?.reasoning_state;
  if (state === 'level' && settings.reasoning_effort !== undefined) {
    options.reasoningEffort = String(settings.reasoning_effort);
  } else if (state === 'off') {
    // 关闭思考原样传给宿主；宿主不认识该等级时由创建失败如实报告，不静默改用默认等级。
    options.reasoningEffort = 'off';
  }
  if (task?.max_output_tokens) options.maxTokens = task.max_output_tokens;
  return options;
}

/** 当前 Agent 的实际派工层级：主对话为第 0 层，直接子 Agent 为第 1 层。 */
function delegationDepth(agent) {
  const header = agent?.session?.header?.delegationDepth;
  const runtime = agent?.options?.subagentDepth;
  const depth = Math.max(Number.isSafeInteger(header) ? header : 0, Number.isSafeInteger(runtime) ? runtime : 0);
  return depth > 0 ? depth : 0;
}

/** 宿主当前允许的最深层级；宿主不提供该能力时不额外限制。 */
function dispatchLimit(runtime) {
  try {
    return typeof runtime?.resolveMaxDepth === 'function' ? runtime.resolveMaxDepth() : undefined;
  } catch {
    return undefined;
  }
}

/** 还能创建下一层才允许发起派工；达到上限时说明原因。 */
function assertDispatchAllowed(runtime, agent) {
  const limit = dispatchLimit(runtime);
  const depth = delegationDepth(agent);
  if (limit !== undefined && depth >= limit) {
    throw new Error(`当前是第 ${depth} 层 Agent，Harness 允许的最深层级为 ${limit}，已无法再向下派工；请由仍能派工的上级继续`);
  }
}

/** 中断原因按“用户停止 / 宿主取消 / 超时 / 断线 / 平台退回 / 子会话结束”分开登记。 */
function interruptionKind(cause, fallback = 'unknown') {
  if (cause?.rejected) return 'rejected';
  const text = String(cause?.message ?? cause ?? '').toLowerCase();
  if (/inactive context|not active/.test(text)) return 'disconnect';
  if (/abort|cancel|取消|中断/.test(text)) return 'host_cancel';
  if (/fetch|network|connect|socket|timeout|timed out|连接|超时/.test(text)) return 'disconnect';
  return fallback;
}

function pendingPrefix(runId) {
  if (!runPattern.test(runId)) throw new Error('无效的导演工作流编号');
  return `${runId}-receipt-`;
}

async function saveBatchDelivery(status) {
  const batch = status.documents?.batch_delivery;
  if (status.stage !== 'image_prepare' || status.status !== 'released' || !batch) return status;
  if (!runPattern.test(status.run_id)) throw new Error('生图批次编号不正确');
  const base = join(spool, `生图批次-${status.run_id}`);
  const files = {script: `${base}.ps1`, instructions: `${base}-说明.md`};
  await Promise.all(Object.keys(files).map(async key => {
    const temporary = `${files[key]}.${randomUUID()}.tmp`;
    try {
      await writeFile(temporary, batch[key], {encoding: 'utf8', flag: 'wx'});
      await rename(temporary, files[key]);
    } finally {
      await unlink(temporary).catch(error => { if (error.code !== 'ENOENT') throw error; });
    }
  }));
  return {...status, documents: {...status.documents, batch_delivery: {...batch, files}}};
}

/** 原子写文件：先写临时文件再改名，避免同进程外的读取看到半截内容。 */
async function writeAtomic(file, text, {strict = false} = {}) {
  const temporary = `${file}.${randomUUID()}.tmp`;
  const handle = await open(temporary, 'wx');
  try {
    await handle.writeFile(text, 'utf8');
    await handle.sync();
  } finally {
    await handle.close();
  }
  try {
    await rename(temporary, file);
  } catch (error) {
    await unlink(temporary).catch(() => {});
    if (strict || !['EEXIST', 'EPERM'].includes(error.code)) throw error;
  }
  return file;
}

/**
 * 正式待交稿：文件名沿用“轮次-任务-正文摘要”，文件内同时保存 metadata 与按入口提交所需的 submission。
 * metadata 记录正文摘要、输入修订、作者、调度代次、交付方式和失败原因，供恢复时核对身份与版本。
 */
async function saveSubmission(runId, submission, meta = {}) {
  if (!taskPattern.test(submission.task_id)) throw new Error('无效的导演任务编号');
  const hash = createHash('sha256').update(JSON.stringify(submission.result)).digest('hex');
  const file = join(spool, `${pendingPrefix(runId)}${submission.task_id}-${hash}.json`);
  const record = {kind: 'submission',
    meta: {...meta, run_id: runId, task_id: submission.task_id, digest: hash,
      created_at: new Date().toISOString()}, submission};
  return writeAtomic(file, JSON.stringify(record));
}

/**
 * 自动收件先把作者最终回答原样落盘，再做解析、预检、提交和取回执。
 * 中途失败时正文不丢，恢复时可免唤醒作者直接用暂存内容补交。
 */
async function saveRawDelivery(runId, submission, candidate, meta = {}) {
  if (!taskPattern.test(submission.task_id)) throw new Error('无效的导演任务编号');
  const hash = createHash('sha256').update(String(candidate)).digest('hex');
  const file = join(spool, `${pendingPrefix(runId)}${submission.task_id}-raw-${hash}.json`);
  const record = {kind: 'raw-delivery', candidate, conversation: submission.conversation,
    task_id: submission.task_id, agent: submission.agent,
    ...(submission.segment_snapshot ? {segment_snapshot: submission.segment_snapshot} : {}),
    ...(submission.storyboard_segments ? {storyboard_segments: submission.storyboard_segments} : {}),
    ...(submission.storyboard_snapshot ? {storyboard_snapshot: submission.storyboard_snapshot} : {}),
    ...(submission.correction_id ? {correction_id: submission.correction_id} : {}),
    ...meta, digest: hash, created_at: new Date().toISOString()};
  return writeAtomic(file, JSON.stringify(record));
}

/** 派工绑定文件名：按任务内部标识持久保存，轮次编号放在最前，便于按轮次清理。 */
function bindingFile(runId, taskId) {
  return join(spool, `${runId}-派工绑定-${taskId}.json`);
}

/** 持久化派工绑定：调度会话、作者、调度者、任务短码、接管代次与领取状态，重启后据此恢复。 */
async function persistBinding(binding) {
  if (!runPattern.test(binding.run_id) || !taskPattern.test(binding.task_id)) return null;
  return writeAtomic(bindingFile(binding.run_id, binding.task_id), JSON.stringify(binding));
}

async function removeBindingFile(binding) {
  if (!binding?.run_id || !binding?.task_id) return;
  await unlink(bindingFile(binding.run_id, binding.task_id)).catch(error => {
    if (error.code !== 'ENOENT') throw error;
  });
}

/** 读取磁盘上的派工绑定：只在内存绑定缺失或需要跨重启恢复时调用，不轮询。 */
async function loadStoredBindings() {
  const bindings = [];
  for (const name of await readdir(spool).catch(() => [])) {
    if (!name.includes('-派工绑定-') || !name.endsWith('.json')) continue;
    try {
      const binding = JSON.parse(await readFile(join(spool, name), 'utf8'));
      if (binding && typeof binding === 'object' && binding.task_id && binding.run_id) bindings.push(binding);
    } catch {
      // 无法解析的绑定文件不阻断恢复，保留原文件供排查。
    }
  }
  return bindings;
}


async function* eventFrames(response) {
  const reader = response.body.pipeThrough(new TextDecoderStream()).getReader();
  let pending = '';
  try {
    for (;;) {
      const {done, value} = await reader.read();
      if (done) return;
      pending += value;
      let boundary;
      while ((boundary = pending.indexOf('\n\n')) !== -1) {
        const frame = pending.slice(0, boundary);
        pending = pending.slice(boundary + 2);
        if (frame.startsWith('data: ')) yield JSON.parse(frame.slice(6));
      }
    }
  } finally {
    await reader.cancel().catch(() => {});
    reader.releaseLock();
  }
}

/**
 * 本轮问题填写表：优先用平台下发的 issue_table（短序号 1..n），旧口径回退问题编号。
 * 自检说明的键只在当前任务内映射，其他轮次或任务的编号不能串用。
 */
function issueRows(task) {
  const table = Array.isArray(task.issue_table) ? task.issue_table : [];
  if (table.length) {
    return table.map((row, index) => ({
      key: String(row?.number ?? index + 1),
      ...(row?.clause ? {clause: String(row.clause)} : {}),
      ...(row?.location ? {location: typeof row.location === 'string'
        ? row.location : JSON.stringify(row.location)} : {}),
    }));
  }
  return (task.issues ?? []).map(issue => ({key: String(issue?.id ?? issue?.no ?? ''), legacy: true,
    ...(issue?.clause ? {clause: String(issue.clause)} : {})}))
    .filter(row => row.key !== '');
}

/** 自检说明样例：零问题用空对象，有问题按短序号或旧问题编号预列；平台给了样例时直接沿用。 */
function deliveryResolutions(task, rows) {
  const sample = task.resolutions_sample;
  if (sample && typeof sample === 'object') return JSON.stringify(sample);
  if (!rows.length) return '{}';
  return `{${rows.map(row => `"${row.key}":"已按第 ${row.key} 项处理并核对前后衔接"`).join(',')}}`;
}

/** 问题填写表的中文行：短序号映射到本轮完整问题编号，提交前不改编号本身。 */
function issueTableText(task, rows) {
  if (!rows.length || rows.every(row => row.legacy)) return '';
  const lines = rows.slice(0, 20).map(row => `第 ${row.key} 项`
    + (row.clause ? `（条款 ${row.clause}` : '')
    + (row.location ? `${row.clause ? '，' : '（'}位置 ${String(row.location).slice(0, 60)}` : '')
    + (row.clause || row.location ? '）' : ''));
  return `本轮问题填写表：${lines.join('；')}${rows.length > lines.length ? ` 等共 ${rows.length} 项` : ''}。`;
}

/** B8 交稿示例：按阶段给出本次可直接填写的结构；字段与平台检查器共用同一份业务定义。 */
function deliverySample(task) {
  const rows = issueRows(task);
  const resolutions = deliveryResolutions(task, rows);
  const shortNumbers = rows.length > 0 && rows.every(row => !row.legacy);
  const issueNote = rows.length
    ? (shortNumbers
      ? `本次有 ${rows.length} 条审核问题，resolutions 的键直接用短序号 ${rows.map(row => row.key).join('、')}，`
        + '平台提交前会映射到本轮完整问题编号；没有问题才用空对象。'
      : `本次有 ${rows.length} 条审核问题，resolutions 的键直接预列实际编号 ${rows.map(row => row.key).join('、')}；没有问题才用空对象。`)
      + (issueTableText(task, rows) ? `\n${issueTableText(task, rows)}` : '')
    : '本次没有问题，resolutions 写空对象 {}，不要写成空数组 []。';
  if (task.phase === 'release') {
    return '本次可直接照填的交稿示例（终稿与逐处修订二选一，self_checked 和 resolutions 放在最外层）：\n'
      + `- 完整终稿：{"design": "按原批次顺序的完整正式稿", "self_checked": true, "resolutions": ${resolutions}}\n`
      + '- 逐处修订：{"changes": [{"batch": 1, "path": ["正式导演设计", "一_逐段连续拍法", 0, "实际字段"], '
      + `"value": "替换后的值"}], "self_checked": true, "resolutions": ${resolutions}}\n`
      + `design 与 changes 只能选一项，不能同时交。${issueNote}`
      + '格式退回会给出字段路径、收到的内容或类型、预期结构和局部正确示例；例如收到 {"resolutions":[]} 时，'
      + '说明本次有 0 条问题，请把最外层的 resolutions 改为 {}。';
  }
  if (task.phase === 'production_release' || task.phase === 'production_evidence_release') {
    return '本次可直接照填的交稿示例（三种只能选一种，self_checked 和 resolutions 放在最外层）：\n'
      + `- 无修改：{"self_checked": true, "resolutions": ${resolutions}}\n`
      + '- 逐处修改：{"changes": [{"batch": 1, "path": ["实际字段", 0], "value": "替换后的值"}], '
      + `"self_checked": true, "resolutions": ${resolutions}}\n`
      + `- 全文替换：{"candidate": "完整成稿", "self_checked": true, "resolutions": ${resolutions}}\n${issueNote}`;
  }
  return '';
}

/** 固定任务编号：六位编号存在时一并给出，两个入口都可直接引用任务和交接。 */
function taskIdentifiers(runId, conversation, task, runCode) {
  const identifiers = {run_id: runId, conversation, task_id: task.task_id};
  const candidates = [['run_code', runCode], ['task_code', task.task_code],
    ['handoff_code', task.handoff_code]];
  for (const [key, value] of candidates) {
    if (typeof value === 'string' && runPattern.test(value)) identifiers[key] = value;
  }
  return identifiers;
}

export function taskMessage(runId, conversation, task, options = {}) {
  const clauseNumbers = Array.isArray(task.clause?.numbers) ? task.clause.numbers : [];
  const review = clauseNumbers.length ? `只独立审核当前任务范围。交 clause（固定写 "${task.clause?.number}"）、verdict（pass / issues / not_applicable）、reason 和 issues，并按 clauses 逐条给结论：每项为 {number, verdict, reason}，number 必须覆盖本任务条款清单 ${clauseNumbers.join('、')} 的全部条款，不能只给总评；任一条为 issues 时总 verdict 为 issues，全部通过或不适用时 issues 为空列表。每条问题写 clause（实际条款号；没有具体条款时填组号 "${task.clause?.number}"）、location、evidence、change。` : `只独立审核当前条款。交 clause（固定写 "${task.clause?.number}"）、verdict（pass / issues / not_applicable）、reason 和 issues。每条问题写 location、evidence、change。通过或不适用时 issues 为空列表。`;
  const world = `交 outputs 中的两个对象。${task.outputs?.[0] ?? '世界设计'}含 assets 和 relations 两个列表。每项资产写 name、type，新资产还写 description、initial_state，概念资产填 abstract: true。沿用资产写已有档案的 profile_id，保留已有说明和初始状态；有变化填 episode_end_state。每条关联写 from、to（使用资产的 name）、label、description。${task.outputs?.[1] ?? ''}含 scenes（每条填 scene、handoff，交代场级群体、资产、已知一致性要求或缺项）和 pending（每条填 location、evidence、next_step、blocking 布尔值）。不编辑上游。逐场反查导演稿和剧本交接。此阶段交文字记录，实际图片需求由分镜提出。`;
  const worldChanges = `changes 是对象数组，每项严格为 {"batch":1,"path":["${task.outputs?.[0] ?? '世界设计'}","assets",0,"description"],"value":"修订后的文字"}。path 直接复制初稿键名，数组从 0 起。改名或删档同时修正关联两端。也可在 world 交完整记录。`;
  const worldChecks = 'checks 是由 check_numbers 中实际检查编号到 {result,evidence} 的对象。result 填 passed、failed 或 not_applicable。9.15、9.16 必须通过。未进入分镜后素材规划时，缺定妆或白模、实测衣料效果可留到生图，只要已有文字足以供分镜使用则记不阻挡。';
  const imagePreflight = '每条 requests 须另交图号绑定表（每行 {number,order,asset_id,purpose,version}，从 1 按实际传入图组顺序编号，无参考图交空列表）、路线记录（{category,world_tier,skill,reason}）和生成前检查表。检查表按以下键逐项填 {result,evidence}：路线与可用资产、底图来源与复用、参考图与用途、白模颜色与人物、主角完整入画、朝向与方位、入画人数、道具与持物、可见面与机位高度、文字与白模冲突。result 填 passed 或 not_applicable，并写实际依据；未核对或仍有冲突留在 waiting。实际有图时正文按顺序明确点名每一图号。';
  const production = {
    script: '只写任务资料 scope 给出的本批起止行，不写整集。start 必须等于 scope.start，end 不得超过 scope.end；写到 scope.end 但本集未完时 episode_complete 填 false。按本批实际原文逐行续写。交 {script, start, end, episode_complete, handoff}。script 是正文字符串，start/end 是本批实际转写的起止行号，episode_complete 表示是否确实写完本集。handoff 给结束状态、后续接续及已知场地道具。',
    storyboard: '逐一承接 scope 中的实际导演单元。提交规则 8.1 的标准 JSON，包括首部、场和二_制作交接。各场包含组，各组包含镜。每镜写实际导演单元原编号及采用整数秒，镜号沿用上一批之后的连续序号。分批时同场可沿用，先核对 inputs.previous_storyboard_locations 的已收批次清单，同一场内组号不可重复（包括本批和已收各批）。如果平台指出已收批次之间冲突，向负责人报告冲突批次和编号，不要反复改本批。整篇上传时插件会附带本任务领取到的分镜段落清单快照；平台提示段落清单与当前版本不一致时，按返回的当前修订、原段数、当前段数和首处差异核对后重交。',
    image_plan: '沿用以下 JSON 顶层键名和数组类型：{"本集素材规划表":[],"复用关系":[],"待生成素材":[],"生成段":[],"机位档案":[]}。规划表每镜一行，镜头字段以实际镜号开头，再写形态、场景档位、机位、已有实图及需求。路线字段填 {category,skill,reason,world_tier}，category 取 A/B/C/D/E/F/G/G2/H，计划采用白模的镜头必须写实际路线。生成段填写 scene、duration、shot_coverage；scene 和 shot 逐字复制 inputs.shot_manifest 中的编号，不能加地名。覆盖项用 {shot,start,end}；每个原镜从 0 秒开始，拆段时才从上一段的同镜 end 接续，直到该镜的 source_duration。按采用镜序完整覆盖，段总秒数为各覆盖项 end 减 start 之和，且不超过 max_seconds。机位档案每项填实际 profile_id、state_id、camera_id、position、view、direction、angle_group；档案和状态编号从 inputs.scene_profiles 复制。已有历史资料从 inputs.historical_images 核对来源。需要回填图片的规划行及空景复用关系填写对应 camera（profile_id、state_id、camera_id）。',
    image_prepare: '交 {requests,waiting,reused}。只处理 inputs.segments 中列出的生成段。requests 为当前可登记的实际生图需求，各条填写 segment_id、type、cat1、need、desc、gen_prompt、gen_mode、image_workflow_id、image_no、references 和目标镜号 shot 及帧序 frame。按本图路线和生成形式从 inputs.image_workflows 复制工作流编号，不自拟、不套用旧 Flux。没有适用模板时说明缺项，不拿其他模型替代。gen_mode 为 text_to_image、image_to_image 或 reference_to_image。段级格图使用 grid 登记格位。有已登记机位时写 camera，沿用规划中的 profile_id、state_id、camera_id。使用白模截图的 reference 须以 asset_id 和 white_model_capture_id 绑定 inputs.white_model_captures 中同一镜帧已登记的文件。缺少实际参考、截图或影响提示词的条件时，只在该生成段范围内交 waiting（每项填实际 segment_id、scope 和 reason，已知具体镜帧时填写 shot 和 frame）。续作按 inputs.pending_preparation 补齐，inputs.registered_images 中的需求直接沿用。按 inputs.historical_images 打开实际图片，比对机位、场地状态和人物动作，满足本镜要求时在 reused 交 {kind,asset_id,version,camera,segment_id,shot,frame,reason}，kind 填空景底图或关键帧。同一帧复用成品后沿用该图。inputs.recheck_requests 中的需求按实际采用的新素材重新选路线和参考图，保留 image_no。回判后改为复用时，在 reused 填受影响图片的原 image_no。' + imagePreflight,
    image_review: '本轮按任务附带的实际成品和参考图核对。原作者回读后在 candidate 内交 {approved,waiting}，approved 是可提交用户确认的实际生图需求编号，需返修或缺实图的需求在 waiting 说明。',
    video_prompt: '交 {prompt,slots,refs}。prompt 是根据本段分镜编写的 H3 实际正文，slots 为素材槽位对象，ref_image_1 固定使用 inputs.first_picture 的确认成品，其他槽位及 refs 只引用实际可用素材编号。',
    adopted_review: '原作者在 candidate.body 交自检后的完整正文，保留未受意见影响的内容；涉及视频提示词时按 inputs.first_picture 核对实际起始画面。',
  }[task.production_stage];
  const productionEdits = '只改实际受影响字段，changes 每项为 {batch,path,value}，batch 从 1 起、除剧本外填 1。path 采用当前稿件里的实际键。分镜依据 storyboard_locations 中的真实编号，可用 ["场",{"场号":"场01"},"组",{"组号":"G01"},"镜",{"镜号":"S01"},"接续"] 指向原位。制作交接行用 handoff_locations 给出的从 0 起的实际位置，例如 ["二_制作交接",0,"状态"]。保留成立的镜号与组号，H3 生成时长限制由素材规划登记同镜内覆盖，成片采用镜头可保留其实际时长。已有采用依据与审核意见不符时，在该条处理中给出事实和定位。';
  const revisionDelivery = task.production_stage === 'storyboard'
    ? '优先交 {edits,resolution_groups}。edits 是按稿件编号填写的对象，例如 {"S01":{"接续":"实际修订的正文"},"G01":{"组级补充":"实际修订的正文"},"交接0":{"状态":"实际状态"}}。交接编号取 handoff_locations。只需改现有字段，编号本身不改。确需改结构时提交 changes。'
    : '交 {changes,resolution_groups}。';
  const resolutionRule = Array.isArray(task.issue_table) && task.issue_table.length
    ? 'resolutions 的键按本次下发的问题短序号 1..n 逐项填写，平台会映射到本轮完整问题编号，不要填写其他轮次或任务的编号'
    : 'resolutions 的键必须与 issues 中的所有 id 完全一致';
  const instruction = {
    ideas: '同一任务先按创意探索写，再按创意发展处理。分别交发展版独立创意库和独立创意发展记录。',
    analysis: '按采用剧本及发展版创意提交《导演分析稿》。',
    design: '按分析稿写当前分派范围的正式导演设计和制作交接。无素材时交空列表。',
    review,
    world,
    world_review: review + ' 如资料不足，在 issues 中注明缺少的证据和影响范围。只判断与本次任务有关的文字记录，白模检查按分镜后实际需求开展。',
    world_revision: `处理本批 ${task.issues?.length} 条独立审核意见。交 {changes,resolution_groups}。${worldChanges} resolution_groups 每项填 {numbers:[实际问题序号],note:"实际处理结果"}。issues 中的 no 必须各出现一次。完成当前批后平台以修订结果派发下一批。`,
    world_release: task.revisions_complete
      ? `多批返修回执已经收齐。回读 candidate，交 {checks,self_checked:true}，无需重复问题列表。必要的收尾校正用 changes 提交。${worldChanges} ${worldChecks}`
      : `处理同一轮的 ${task.issues?.length} 条意见，交 {changes,resolution_groups,checks,self_checked:true}。${worldChanges} resolution_groups 每项填 {numbers:[实际问题序号],note:"实际处理结果"}。issues 的每个 no 须出现一次。${worldChecks}`,
    production,
    production_evidence_review: review + ' 按 scope 核对主白模、单个派生摆位与截图，或同场各帧和机位的关系。用资料清单领取对应模型，打开实际图片核对。需要补拍时，用 woai_read_drama_material 对该模型提供 camera，以透视机位取证，可同时填 label_objects 生成物件标注图。仍缺证据时报告缺件和受影响的镜帧。',
    production_evidence_release: `由原作者处理本轮白模与摆位意见，打开最终采用的实际截图自检。交 {candidate,self_checked:true,resolution_groups}，每条意见序号在 resolution_groups 中出现一次。没有意见交空列表。更新截图时用同一生成段、镜头及帧序的已登记新版本；条件仍不足的需求移到 waiting。审核通过的白模与摆位再交生图提示词审核。${production}`,
    production_review: task.production_stage === 'image_review'
      ? review + ' 审核对象以 candidate.images 为准，inputs.comparison_images 仅用于同场或跨镜对照。'
      : review,
    production_revision: `处理本批实际审核意见并回读。${revisionDelivery} ${productionEdits} resolution_groups 每项填 {numbers,note}，本批 issues 中各 no 必须出现一次。`,
    production_release: task.revisions_complete
      ? `已处理同一轮全部审核意见。请回读已修订的 candidate 并自检，确认后交 {self_checked:true}，必要的收尾修改可用 changes。${productionEdits}`
      : `处理同一轮全部意见，回读完整产物后交 {candidate,resolutions,self_checked:true}。candidate 沿用初稿结构。正文较长时用 changes 代替 candidate。${productionEdits} 可以用 resolution_groups 代替 resolutions，每项为 {numbers,note}，issues 中各 no 只能填一次；没有问题交空对象。${production}`,
    release: '由你处理同一轮全部意见后回读最终稿。交 changes（逐处修订，每项含从 1 起的 batch、字段路径数组 path、替换后的 value），或交 design（按原批次顺序的完整成稿）。scene_locations_by_batch 按批次列出原稿里的场段和设计单元，第一项为第 1 批。逐处修订优先按原稿编号定位，例如 ["正式导演设计","一_逐段连续拍法",{"场段":"场01-段03"},"设计单元",{"单元编号":"单元09"},"角色状态"]。每个选择项在它所在的数组中须恰好匹配一项；用数字时从所在数组的 0 位算起，不能用场段或设计单元的全局编号作下标。若提供了非空 delivery_error，先核对原稿中的对应位置。另交 resolutions 和 self_checked: true。' + resolutionRule + '，值为实际修订和核对说明。交稿退回原因仅用于定位校验问题，不添加到 resolutions。自检没有变化时直接确认原稿，不重交全文；局部修订只交实际变化的 changes，保留未涉及的正文；确需全文替换时先说明删改范围，缺必交内容或用摘要代替正文会被退回。',
  }[task.phase];
  const delivery = task.delivery === 'document'
    ? '将实际交付写成一个完整合法的 JSON 对象，作为最终回答的全部内容。插件负责落盘、交稿并核对回执。'
    : '完成后调用 woai_submit_director_task，把实际交付放在 result 并确认收到回执。'
      + '轮次、任务和对话由插件按本次派工自动关联，不必抄写编号；需要先看格式和完整性时传 check_only=true，检查不产生回执。';
  // 平台领取包给出唯一交稿动作：文稿交聊天最终回答，工具交交稿工具；改派切换时明确标出，不让作者猜。
  const submitAction = task.submit_action && typeof task.submit_action === 'object'
    ? `本次唯一交稿动作：${task.submit_action.label ?? task.submit_action.action ?? ''}`
      + `（${task.submit_action.action ?? task.submit_action.mode ?? '按本任务要求'}）`
      + (task.submit_action.switched_by_reassignment ? '，因改派已切换交付方式' : '')
      + (task.submit_action.accepts_chat_final_reply === true
        ? '；把本回合最终完整正文交回聊天即可'
          + (task.submit_action.requires_full_text ? '，必须交完整正文，不能用摘要或回执代替' : '') + '。'
        : task.submit_action.tool_entry_available === true
          ? '；调用交稿工具提交，不要把结果只贴在聊天里。' : '；按平台要求提交。')
      + '\n'
    : '';
  const creative = !task.artistic_flow && ['ideas', 'analysis', 'design'].includes(task.phase)
    ? '以 outputs 中的名称为 JSON 对象的键，对应值是结构化对象或列表。' : '';
  const materials = task.materials?.length
    ? '按实际需要打开资料和图片。未随任务附带的资料调用 woai_read_drama_material，material_id 使用当前任务 materials 中的实际编号。可按 start/end 读行段，Skill 可用 file 指定文件。\n' : '';
  const directorInstruction = {
    review: review + ' 如缺少本次实际采用的原文范围或其他证据，说明受影响的判断。',
    release: '处理并回读同一轮审核意见。交 self_checked=true 与 resolutions，逐项写实际处理结果。正式稿原位修订用 changes，batch 为 1，path 以 design 中显示的实际顶层键开头，也可按 design 的批次结构交完整正式稿。分析稿需同步改动时，在 analysis 交修订后的完整分析稿。',
  }[task.phase];
  const guide = task.artistic_flow ? [task.instruction, directorInstruction].filter(Boolean).join('\n') : instruction;
  const sample = deliverySample(task);
  const identifiers = taskIdentifiers(runId, conversation, task, options.runCode);
  const correction = taskCorrection(task)
    ? `本次为旧回执纠正后的补交，交稿时带 correction_id=${taskCorrection(task)}（交稿工具可直接填该字段）。\n` : '';
  const waiting = Array.isArray(task.waiting_material) && task.waiting_material.length
    ? `平台登记本任务在等补料：${task.waiting_material
      .map(item => typeof item === 'string' ? item : JSON.stringify(item)).join('；')}。补齐前不算交稿失败。\n` : '';
  // 本次执行设置与逐次派工记录：随派工保存并原样告知作者，阶段配置只作建议，不能覆盖。
  const claimed = claimTaskSettings(task);
  const settings = claimed.settings ?? taskSettings(task);
  const settingsText = settings
    ? `本次执行设置（由发起任务的主 Agent 选定，阶段配置只能建议、不能覆盖）：${executionSettingsText(settings)}。\n`
      + (claimed.verification?.verified === 'verified'
        ? '执行前已核对目标模型与思考等级可用。\n'
        : claimed.verification?.note ? `执行前核对：${claimed.verification.note}。\n` : '')
    : '';
  const dispatch = claimed.dispatch ? `${dispatchSettingsText(claimed.dispatch)}\n` : '';
  const boundary = '读取边界：只读本次任务附带的资料、任务资料里列出的材料，以及本项目前几集已放行的剧本、导演稿等成稿；其他阶段的规则与提示词、停用或旧版规则、未放行的过程稿一律不读。需要别阶段的资料时先向派工方说明，不要自己去规则库里翻。';
  return `你是平台已指派到本任务的子 Agent。平台已完成开工并固定本次采用资料。${guide}\n` +
    boundary + '\n' + settingsText + dispatch + creative + delivery + '\n' + (sample ? sample + '\n' : '')
    + submitAction
    + waiting + correction
    + materials + '固定任务编号\n' +
    JSON.stringify(identifiers) + '\n六位编号可直接用于两个入口的任务和交接引用；正文中的场号、镜号和条款号仍按业务规则填写。\n'
    + '任务资料\n' + JSON.stringify(task);
}

export function documentResult(candidate) {
  const text = candidate.trim();
  const fenced = /^```(?:json)?\s*\n([\s\S]*?)\n```$/i.exec(text);
  const raw = (fenced?.[1] ?? text).trim();
  try {
    return JSON.parse(raw);
  } catch (cause) {
    const boundary = /after JSON at position (\d+)/.exec(cause.message);
    if (boundary) {
      const offset = Number(boundary[1]);
      // A complete top-level object followed by a comma can have one premature closing brace.
      if (raw.slice(offset - 1, offset + 1) === '},') {
        const head = JSON.parse(raw.slice(0, offset));
        const tail = JSON.parse(`{${raw.slice(offset + 1)}`);
        if (head && !Array.isArray(head) && typeof head === 'object' &&
            Object.keys(tail).every(key => !Object.hasOwn(head, key))) return {...head, ...tail};
      }
    }
    // Some model responses append one closing brace after an otherwise complete object.
    if (!raw.endsWith('}}')) throw cause;
    return JSON.parse(raw.slice(0, -1));
  }
}

function taskOutput(events, taskId) {
  const marker = `"task_id":"${taskId}"`;
  let active = false;
  let text = '';
  let completed = '';
  for (const event of events) {
    if (event.type === 'turn/start') {
      active = false;
      text = '';
    } else if (event.type === 'user/message' && event.data.content.some(block =>
      block.type === 'text' && block.text.includes(marker))) {
      active = true;
    } else if (active && event.type === 'assistant/message') {
      text = (event.data.message?.content ?? []).filter(block => block.type === 'text').map(block => block.text).join('');
    } else if (active && event.type === 'turn/end') {
      if (event.data.reason.kind === 'completed') completed = text;
      active = false;
    }
  }
  return completed;
}

async function modelView(chain, material, camera, labelObjects) {
  const {position, target, fov = 50} = camera;
  const validVector = vector => Array.isArray(vector) && vector.length === 3 && vector.every(Number.isFinite);
  if (!validVector(position) || !validVector(target) || position.every((value, index) => value === target[index]) ||
      !Number.isFinite(fov) || fov < 10 || fov > 120) {
    throw new Error('补拍须指定不同的机位和看向坐标，视角范围为 10 至 120 度');
  }
  const [{mergeSceneLayout}, {renderCameras, renderLabelColors}] = await Promise.all([
    import('../blockout-studio/lib/store.mjs'), import('../blockout-studio/lib/renderer.mjs'),
  ]);
  const merged = chain.map(model => ({...model, objects: model.objects ?? [], cameras: model.cameras ?? []}))
    .reduce(mergeSceneLayout);
  if (merged.objects.some(object => object.modelId && !/^[a-zA-Z0-9_-]+$/.test(object.modelId))) {
    throw new Error('采用白模含无法读取的模型引用，请核对登记资料');
  }
  const view = {id: 'review', projection: 'perspective', position, target, fov};
  const size = {width: 960, height: 540};
  const {shots} = await renderCameras({merged, cameras: [view], ...size});
  const image = (name, png) => ({type: 'image', name, mediaType: 'image/png', data: png.toString('base64')});
  const media = [image(`${material.name} ${material.version} 核对截图`, shots[0].png)];
  let legend;
  if (labelObjects) {
    const labels = await renderLabelColors({merged, camera: view, mode: 'object', ...size});
    legend = labels.legend;
    media.push(image(`${material.name} ${material.version} 物件标注`, labels.png));
  }
  return {...material, camera: view, legend, media};
}

export function apply(ctx, config = {}) {
  const port = config.port ?? 8765;
  if (!Number.isInteger(port) || port < 1 || port > 65535) {
    throw new Error('短剧平台端口必须是 1 到 65535 之间的整数');
  }
  const base = `http://127.0.0.1:${port}`;
  // 等待诊断与窄守卫的阈值：默认值固定在插件内，允许用已有配置覆盖；不改 profile。
  // 30 秒以内始终视为短等放行；超过阈值（默认 60 秒）且能确定没有可等对象时才拒绝。
  const waitGuardEnabled = config.waitGuardEnabled !== false;
  const waitGuardThresholdMs = Math.max(30000,
    Number.isFinite(config.waitGuardThresholdMs) && config.waitGuardThresholdMs >= 30000
      ? Math.floor(config.waitGuardThresholdMs) : 60000);
  const dispatcherWakeWaitMs = Math.max(1000,
    Number.isFinite(config.dispatcherWakeWaitMs) && config.dispatcherWakeWaitMs >= 1000
      ? Math.floor(config.dispatcherWakeWaitMs) : 20000);
  const output = {
    schema: objectSchema,
    render: (_args, result) => [{type: 'text', text: JSON.stringify(result)}],
  };
  /** 版本与构建身份：每次工具结果都必须带齐，缺任一项就给出可读错误，不用空字段或旧值顶替。 */
  function toolIdentity() {
    if (!version || !/^[0-9a-f]{12}$/.test(String(pluginBuild ?? '')) || !pluginLoadedAt) {
      throw new LosslessJsonError('$.plugin_build',
        '必需的插件版本/身份字段不可用：无法计算当前插件文件的构建标识或加载时间，请重新加载插件后再试',
        'TOOL_RESULT_IDENTITY_UNAVAILABLE');
    }
    return {plugin_version: version, plugin_build: pluginBuild, plugin_loaded_at: pluginLoadedAt};
  }
  function losslessFailureResult(cause) {
    // 只返回字段路径与原因，不带原值、正文或凭证；错误结果同样保持可无损序列化。
    return {isError: true, error: {code: cause.code ?? 'TOOL_RESULT_UNREPRESENTABLE',
      message: cause.message, path: cause.path ?? '$'}};
  }
  /**
   * 统一包装工具返回值：宿主对工具结果做无损 JSON 检查，任何一个不可无损表达的字段都会导致
   * 整次调用被拒绝。这里统一做严格无损转换并补齐版本/身份字段；无法表达或身份缺失时返回
   * 带字段路径的可读错误，不静默丢字段，也不把业务异常吞成空结果。
   */
  function registerTool(definition) {
    const execute = definition.execute;
    if (typeof execute !== 'function') {
      ctx.tools.register(definition);
      return;
    }
    ctx.tools.register({...definition, async execute(input, execution) {
      try {
        const raw = await execute.call(definition, input, execution);
        const normalized = losslessJsonValue(raw);
        if (!normalized || typeof normalized !== 'object' || Array.isArray(normalized)) {
          throw new LosslessJsonError('$', '顶层结果必须是对象，才能携带插件版本与身份字段');
        }
        return losslessJsonValue({...normalized, ...toolIdentity()});
      } catch (cause) {
        if (cause instanceof LosslessJsonError) return losslessFailureResult(cause);
        throw cause;
      }
    }});
  }
  // 最近一次启动引导里的服务与版本信息；只用于展示和兼容核对，不保存凭证。
  let platformInfo = null;

  async function request(path, args, signal, stream = false) {
    const requestSignal = stream ? signal : AbortSignal.any([signal, AbortSignal.timeout(15000)]);
    const bootstrap = await fetch(`${base}/api/bootstrap`, {signal: requestSignal, redirect: 'error'});
    if (!bootstrap.ok) {
      throw new Error(`无法连接本机短剧平台（${bootstrap.status}）`);
    }
    const bootstrapPayload = await bootstrap.json();
    const {token} = bootstrapPayload;
    if (typeof token !== 'string' || !token) {
      throw new Error('本机短剧平台未返回控制凭证');
    }
    // B4：派工前按启动引导里的插件兼容范围核对实际加载版本；字段缺失时不拦截。
    platformInfo = bootstrapPayload;
    assertPluginCompatible(bootstrapPayload);
    const response = await fetch(`${base}/api/drama-mcp/${path}`, {
      method: 'POST',
      headers: {'content-type': 'application/json', 'x-control-token': token},
      body: JSON.stringify(args),
      signal: requestSignal,
      redirect: 'error',
    });
    if (!response.ok) {
      throw new Error(`工作流读取失败（${response.status}）`);
    }
    if (stream && response.headers.get('content-type')?.includes('text/event-stream')) return response;
    const result = await response.json();
    if (!result.ok) {
      // 统一失败结构：平台把逐项校验、原因码与下一步放在 error.details 里；
      // 这里合并到顶层，调用方既能按 code 分类，也能直接读取 errors/first_error/reason_code。
      const failure = result.error && typeof result.error === 'object' ? result.error : {};
      const inner = failure.details && typeof failure.details === 'object' ? failure.details : {};
      const merged = {...failure, ...inner,
        code: failure.code ?? inner.code,
        message: failure.message ?? inner.message};
      const codes = [failure.code, inner.code, inner.reason_code, failure.reason_code].filter(Boolean);
      const originalCode = failure.code ?? inner.code;
      const failureText = [failure.message, inner.message, inner.reason, inner.detail]
        .filter(value => typeof value === 'string').join('；');
      // 旧平台常把“当前会话未登记/不在授权范围”也放在 NOT_FOUND 里；以业务原因和原码分开呈现，
      // 避免把权限或成员登记问题误报成“任务/轮次不存在”。真正查无此任务时仍保留 NOT_FOUND。
      const permissionDenied = ['NOT_FOUND', 'RUN_NOT_FOUND', 'TASK_NOT_IN_RUN'].includes(originalCode)
        && /不由当前对话推进|不在本轮授权范围|未登记|未授权|无权限|没有.{0,6}权限|not authorized|not registered|not a member|permission/i
          .test(failureText);
      const effective = permissionDenied
        ? {...merged, code: 'NOT_AUTHORIZED', platform_code: originalCode,
          platform_message: failure.message ?? inner.message}
        : merged;
      const error = new Error(errorText(effective));
      error.rejected = codes.some(code => ['INVALID_ARGUMENT', 'SCOPE_MISMATCH', 'STORYBOARD_SYNC_CONFLICT',
        'VERSION_CONFLICT', 'REVISION_CONFLICT', 'VALIDATION_FAILED', 'RECEIVED_STORYBOARD_CONFLICT',
        'REVIEWER_REQUIRED', 'REVIEW_AUTHOR_CONFLICT'].includes(code));
      error.alreadyReceived = codes.includes('ALREADY_RECEIVED');
      error.code = permissionDenied ? 'NOT_AUTHORIZED'
        : codes.includes('RECEIVED_STORYBOARD_CONFLICT') ? 'RECEIVED_STORYBOARD_CONFLICT' : originalCode;
      error.platformCode = originalCode;
      error.failureKind = permissionDenied ? 'permission_denied'
        : ['NOT_FOUND', 'RUN_NOT_FOUND', 'TASK_NOT_IN_RUN'].includes(originalCode) ? 'not_found' : null;
      error.reasonCode = inner.reason_code ?? failure.reason_code ?? null;
      error.details = effective;
      throw error;
    }
    if (result.data && typeof result.data === 'object') assertPluginCompatible(result.data);
    return result.data;
  }

  function query(action, args, execution) {
    return request('query', {...args, action}, execution.signal);
  }

  /**
   * 正式提交只负责请求平台，不删除本地暂存；由调用方在确认回执、沿用原回执或隔离之后清理，
   * 避免“提交结果未知”时把还能补交的正文删掉。
   */
  async function upload(runId, submission, signal) {
    return request(`director-run/${runId}/submit`, submission, signal);
  }

  /** 平台是否提供暂存登记入口：启动引导明确声明才调用，旧平台缺该字段时按原口径直接提交。 */
  function deliveryStageSupported() {
    const info = platformInfo ?? {};
    if (info.delivery_stage === true || info.delivery_stage_api === true) return true;
    return Array.isArray(info.features)
      && info.features.some(name => ['delivery_stage', 'stage', 'delivery-recovery'].includes(name));
  }

  /** 平台是否提供派工恢复入口；未声明时不额外请求，交给旧口径核对后再按错误码决定是否恢复。 */
  function deliveryRecoverySupported() {
    const info = platformInfo ?? {};
    if (info.delivery_recovery === true || info.dispatch_recovery === true) return true;
    return Array.isArray(info.features)
      && info.features.some(name => ['delivery_recovery', 'dispatch_recovery', 'recover'].includes(name));
  }

  /** 暂存登记：平台新增 stage 入口时用于去重、隔离和多候选差异；旧平台缺该入口时直接跳过。 */
  async function stageDraft(runId, submission, meta, signal) {
    // 还没连过平台（平台信息为空）时无法判断能力，先尝试一次；旧接口返回拒绝会在这里吞掉，
    // 不阻断本地暂存与正式提交。已确认旧平台且没有平台派工绑定时才跳过，避免多余请求。
    if (platformInfo && !deliveryStageSupported() && !meta?.platform_bound) return null;
    const binding = submission.dispatch_binding ?? meta?.dispatch_binding;
    try {
      return await request(`director-run/${runId}/stage`, {
        task_id: submission.task_id,
        conversation: submission.conversation,
        agent: submission.agent,
        ...(meta?.author ? {author: meta.author} : {}),
        ...(binding ? {dispatch_binding: binding} : {}),
        ...(meta?.dispatcher ? {dispatcher: meta.dispatcher} : {}),
        result: submission.result,
        ...(meta?.digest ? {digest: meta.digest} : {}),
        ...(meta?.input_revision !== undefined ? {input_revision: meta.input_revision} : {}),
        ...(meta?.delivery_mode ?? binding?.delivery_mode
          ? {delivery_mode: meta?.delivery_mode ?? binding.delivery_mode} : {}),
        ...(meta?.takeover_generation !== undefined ? {takeover_generation: meta.takeover_generation} : {}),
        ...(meta?.transport_error ? {transport_error: meta.transport_error} : {}),
        ...(meta?.note ? {note: meta.note} : {}),
        plugin_version: version,
        check_version: deliveryValidationVersion,
        ...(meta?.check_version ? {check_version: meta.check_version} : {}),
        ...(meta?.delivery_channel ? {delivery_channel: meta.delivery_channel} : {}),
        ...(meta?.required_delivery ? {required_delivery: meta.required_delivery} : {}),
        ...(meta?.resend_reason && platformResendReason(meta.resend_reason)
          ? {resend_reason: platformResendReason(meta.resend_reason)} : {}),
      }, signal);
    } catch (cause) {
      // 旧平台没有暂存登记入口：不阻断本地暂存与正式提交，仍按回执核对；明确拒绝则交给调用方处理。
      if (cause?.code && nonRetryableCodes.has(cause.code) && cause.code !== 'INVALID_ARGUMENT') throw cause;
      return null;
    }
  }

  /** 磁盘和内存里的派工绑定合并去重，供重启恢复和多项匹配时核对。 */
  async function allBindings() {
    const merged = new Map();
    for (const binding of [...bindings.values(), ...(await loadStoredBindings().catch(() => []))]) {
      if (!binding?.run_id || !binding?.task_id) continue;
      merged.set(`${binding.run_id}:${binding.task_id}`, binding);
    }
    return [...merged.values()];
  }

  /** 按作者、轮次、任务筛选绑定：长短编号都接受，任务短码与内部编号等价。 */
  async function matchingBindings({author, runId, taskId} = {}) {
    const matches = [];
    for (const binding of await allBindings()) {
      if (author && binding.author && !sameIdentifier(binding.author, author)) continue;
      if (runId && ![binding.run_id, binding.run_code].some(id => sameIdentifier(id, runId))) continue;
      if (taskId && ![binding.task_id, binding.task_short_id, binding.task_code]
        .some(id => sameIdentifier(id, taskId))) continue;
      matches.push(binding);
    }
    return matches;
  }

  function bindingShortCode(binding) {
    if (typeof binding?.task_short_id === 'string' && binding.task_short_id) return binding.task_short_id;
    if (typeof binding?.task_code === 'string' && binding.task_code) return binding.task_code;
    return shortCodePattern.test(binding?.task_id ?? '') ? binding.task_id : binding?.task_id;
  }

  /** 轮次别名：派工绑定同时保存长编号与短码，恢复暂存时按解析后的内部编号归并。 */
  async function runAliases(runId) {
    const aliases = new Set([runId]);
    for (const binding of await allBindings()) {
      if (sameIdentifier(binding.run_id, runId) || sameIdentifier(binding.run_code, runId)) {
        for (const id of [binding.run_id, binding.run_code]) if (typeof id === 'string' && id) aliases.add(id);
      }
    }
    return [...aliases];
  }

  function recordMatchesRun(record, aliases) {
    const runIds = [record?.meta?.run_id ?? record?.run_id, record?.meta?.run_code ?? record?.run_code]
      .filter(Boolean);
    return runIds.some(id => aliases.some(alias => sameIdentifier(id, alias)));
  }

  /** 列出本轮暂存：新文件带 metadata，旧文件按原顶层字段兼容读取；文件名长短编号都能归并。 */
  async function spoolEntries(aliases, {raw = false} = {}) {
    const entries = [];
    for (const name of await readdir(spool).catch(() => [])) {
      if (!name.endsWith('.json') || !name.includes('-receipt-')) continue;
      if (raw !== name.includes('-raw-')) continue;
      const file = join(spool, name);
      const fileNameMatches = aliases.some(alias => name.startsWith(`${alias}-receipt-`));
      let record;
      try {
        record = JSON.parse(await readFile(file, 'utf8'));
      } catch {
        if (raw) entries.push({name, file, record: null});
        continue;
      }
      if (record?.kind === 'raw-delivery' && !raw) continue;
      if (record?.kind !== 'raw-delivery' && raw) continue;
      if (!fileNameMatches && !recordMatchesRun(record, aliases)) continue;
      entries.push({name, file, record});
    }
    return entries;
  }

  /** 兼容旧暂存的正文对象：新格式带 submission 与 meta，旧格式就是提交体本身。 */
  function spoolPayload(entry) {
    const record = entry.record;
    if (!record || typeof record !== 'object') return null;
    if (record.kind === 'submission' && record.submission && typeof record.submission === 'object') {
      return {meta: {...(record.meta ?? {}), kind: 'submission'}, submission: record.submission};
    }
    if (record.kind === 'raw-delivery') {
      const submission = {
        ...(record.segment_snapshot ? {segment_snapshot: record.segment_snapshot} : {}),
        ...(record.storyboard_segments ? {storyboard_segments: record.storyboard_segments} : {}),
        ...(record.storyboard_snapshot ? {storyboard_snapshot: record.storyboard_snapshot} : {}),
        ...(record.correction_id ? {correction_id: record.correction_id} : {}),
        conversation: record.conversation, task_id: record.task_id, agent: record.agent,
      };
      return {meta: record, submission, raw: true};
    }
    // 旧待交稿文件没有包装层，顶层就是提交体；没有任务编号的无法安全重放。
    if (record.task_id && record.result !== undefined) return {meta: null, submission: record};
    return null;
  }

  /** 按轮次和任务找暂存对应的派工绑定；找不到时返回 null，由旧口径的对话归属兼容。 */
  async function bindingForSpool(meta, submission, aliases) {
    const taskId = meta?.task_id ?? submission?.task_id;
    const runIds = [meta?.run_id, meta?.run_code].filter(Boolean);
    for (const binding of await allBindings()) {
      const runMatches = aliases.some(alias => sameIdentifier(binding.run_id, alias)
        || sameIdentifier(binding.run_code, alias))
        || runIds.some(id => sameIdentifier(binding.run_id, id) || sameIdentifier(binding.run_code, id));
      if (!runMatches) continue;
      if ([binding.task_id, binding.task_short_id, binding.task_code]
        .some(id => sameIdentifier(id, taskId))) return binding;
    }
    return null;
  }

  /**
   * 重传前的安全判定：身份、交付方式、接管代次或输入修订不符，以及明确不可重试的失败稿，
   * 一律隔离留痕；只有版本与身份都正确、且属于网络中断等可重试情形才允许自动重传。
   */
  function replayVerdict({meta, submission, binding, conversation}) {
    if (!meta && !binding) {
      // 旧暂存没有身份元数据：沿用原对话归属，不按时间或“对话看起来正确”猜。
      return submission.conversation === conversation ? {ok: true} : {skip: true};
    }
    // 新式暂存稿带身份与版本，但缺少当前派工绑定：无法核对领取和输入修订，不自动重传，隔离等原作者确认。
    if (meta?.kind === 'submission' && !binding) {
      return {isolate: {reason_code: 'BINDING_MISSING',
        reason: '暂存稿带身份与版本信息，但缺少当前派工绑定，无法核对领取状态和输入修订，不自动重传'}};
    }
    const author = meta?.author ?? binding?.author;
    if (author && submission.agent && !sameIdentifier(author, submission.agent)) {
      return {isolate: {reason_code: 'AUTHOR_MISMATCH',
        reason: '暂存稿的作者与当前派工绑定的原作者不一致，不自动重传'}};
    }
    if (binding?.expired) {
      return {isolate: {reason_code: 'BINDING_EXPIRED', reason: '派工绑定已过期，需恢复派工后再补交'}};
    }
    if (binding?.claimed === false) {
      return {isolate: {reason_code: 'NOT_CLAIMED', reason: '任务尚未领取，暂存稿不自动重传'}};
    }
    const recordDelivery = meta?.delivery_mode;
    if (recordDelivery && binding?.delivery_mode && recordDelivery !== binding.delivery_mode) {
      return {isolate: {reason_code: 'DELIVERY_MODE_CHANGED',
        reason: `暂存稿的交付方式（${recordDelivery}）与当前绑定（${binding.delivery_mode}）不一致`}};
    }
    if (binding?.writer_generation > 0 &&
      (submission.dispatch_binding?.writer_generation ?? meta?.writer_generation) !== binding.writer_generation) {
      return {isolate: {reason_code: 'WRITER_CHANGED', reason: '任务已改派，旧领取记录的暂存稿不自动重传'}};
    }
    if (meta?.takeover_generation !== undefined && binding?.takeover_generation !== undefined
      && String(meta.takeover_generation) !== String(binding.takeover_generation)) {
      return {isolate: {reason_code: 'TAKEOVER_GENERATION_CHANGED',
        reason: '暂存稿产生于旧的接管代次，当前调度代次已变化'}};
    }
    if (meta?.input_revision !== undefined && binding?.input_revision !== undefined
      && String(meta.input_revision) !== String(binding.input_revision)) {
      return {isolate: {reason_code: 'INPUT_REVISION_CHANGED',
        reason: `暂存稿的输入修订（${meta.input_revision}）已不是当前修订（${binding.input_revision}）`}};
    }
    if (meta?.failure && meta.failure.retryable === false) {
      return {isolate: {reason_code: meta.failure.reason_code ?? 'NOT_RETRYABLE',
        reason: meta.failure.reason ?? '该失败不可重试，暂存稿隔离留痕'}, superseded: Boolean(meta.superseded)};
    }
    if (binding?.conversation && submission.conversation
      && !sameIdentifier(binding.conversation, submission.conversation)) {
      return {isolate: {reason_code: 'DISPATCH_SESSION_MISMATCH',
        reason: '暂存稿记录的调度会话与当前派工绑定不一致'}};
    }
    return {ok: true};
  }

  /** 隔离暂存稿：原文件保留为 .isolated 并在内容里写入原因，不需要现场手删。 */
  async function isolateSpoolFile(file, {reasonCode, reason, receipt}) {
    const isolated = {reason_code: reasonCode, reason, at: new Date().toISOString(),
      ...(receipt ? {receipt} : {})};
    try {
      const data = JSON.parse(await readFile(file, 'utf8'));
      const patched = data && typeof data === 'object' ? {...data, isolated: {...(data.isolated ?? {}), ...isolated}}
        : {isolated};
      await writeAtomic(file, JSON.stringify(patched));
    } catch {
      // 内容无法解析时仍保留原文件，至少按扩展名标出隔离状态。
    }
    const target = `${file}.isolated`;
    await rename(file, target).catch(error => { if (error.code !== 'ENOENT') throw error; });
    return target;
  }

  /**
   * 恢复前先核对正式回执：已有回执时按平台结论区分同稿、异稿和无法确认，
   * 同稿才沿用原回执，异稿保留原回执并交回差异，不凭任务号直接算已收稿。
   */
  async function existingReceipt(runId, taskId, conversation, submission, signal, options = {}) {
    const readback = await readbackSubmission(runId, taskId, conversation, submission, signal, options);
    if (!readback.receipt) return null;
    return readback;
  }

  /**
   * 无内存/磁盘绑定时向平台恢复派工关系：用宿主可信作者身份（execution.agent.id）和轮次/任务短码
   * 定位原任务，取回调度会话、作者、领取状态、writer_generation、input_revision 与交付方式。
   * 恢复请求的 conversation 传作者身份（绝不传根会话），dispatcher 只在已知绑定时才带；
   * 平台明确拒绝身份或编号时返回精确错误，旧平台没有恢复入口或连接中断时返回 unknown，不猜归属。
   * ref 可传轮次长/短编号，也可只传任务短码（平台按任务短码定位所属轮次）。
   */
  async function recoverBinding(ref, taskId, agent, signal, options = {}) {
    const author = typeof agent?.id === 'string' ? agent.id : '';
    if (!author) return {unknown: true, cause: new Error('当前工具调用没有可信的作者身份')};
    try {
      const view = await request(`director-run/${ref}/recover`, {
        conversation: author,
        ...(options.omitAgent ? {} : {agent: author}),
        ...(taskId ? {task_id: taskId} : {}),
        ...(options.dispatcher ? {dispatcher: options.dispatcher} : {}),
        ...(options.projectId ? {project_id: options.projectId} : {}),
        ...(options.takeoverGeneration !== undefined ? {takeover_generation: options.takeoverGeneration} : {}),
      }, signal);
      const raw = dispatchBinding(view) ?? dispatchBinding(view?.task);
      const task = view?.task && typeof view.task === 'object' ? view.task : {};
      const phase = task.phase ?? view?.phase;
      const deliveryMode = raw?.delivery_mode ?? task.delivery_mode ?? task.delivery ?? view?.delivery_mode
        ?? (documentDeliveryPhases.has(phase) ? 'document' : undefined);
      const inputRevision = raw?.input_revision
        ?? [task.input_revision, task.adopted_revision, view?.input_revision]
          .find(value => typeof value === 'number' || (typeof value === 'string' && value.trim()));
      const rawAuthor = view?.author ?? raw?.author ?? task.agent ?? null;
      const authorIdentity = resolveMemberIdentity(view?.members ?? raw?.members, rawAuthor);
      const binding = {
        run_id: raw?.run_id ?? task.run_id ?? view?.run_id ?? ref,
        ...(raw?.run_code ?? view?.run_code ? {run_code: raw?.run_code ?? view?.run_code} : {}),
        task_id: raw?.task_id ?? task.task_id ?? task.id ?? taskId,
        ...(raw?.task_code ?? raw?.task_short_id ?? task.task_code ?? task.task_short_id ?? view?.task_code
          ? {task_short_id: raw?.task_code ?? raw?.task_short_id ?? task.task_code ?? task.task_short_id
            ?? view?.task_code} : {}),
        ...(authorIdentity.agent ?? rawAuthor
          ? {author: authorIdentity.agent ?? rawAuthor} : {}),
        ...(authorIdentity.display_name ? {author_display_name: authorIdentity.display_name} : {}),
        author_verified: authorIdentity.verified,
        author_binding_source: authorIdentity.source,
        ...(raw?.dispatcher ?? view?.dispatcher ?? task.dispatcher
          ? {dispatcher: raw?.dispatcher ?? view?.dispatcher ?? task.dispatcher} : {}),
        ...(raw?.conversation ?? view?.conversation ?? task.conversation
          ? {conversation: raw?.conversation ?? view?.conversation ?? task.conversation} : {}),
        ...(raw?.writer_generation !== undefined ? {writer_generation: raw.writer_generation} : {}),
        ...(raw?.takeover_generation !== undefined || view?.takeover_generation !== undefined
          ? {takeover_generation: raw?.takeover_generation ?? view?.takeover_generation} : {}),
        ...(raw?.dispatch_generation !== undefined || view?.dispatch_generation !== undefined
          ? {dispatch_generation: raw?.dispatch_generation ?? view?.dispatch_generation} : {}),
        ...(inputRevision !== undefined ? {input_revision: inputRevision} : {}),
        ...(raw?.claimed !== undefined || view?.claimed !== undefined || task.claimed !== undefined
          ? {claimed: raw?.claimed ?? view?.claimed ?? task.claimed} : {}),
        ...(deliveryMode ? {delivery_mode: deliveryMode} : {}),
        ...(phase ? {phase} : {}),
        ...(raw?.turn_id ?? view?.turn_id ?? task.turn_id
          ? {turn_id: raw?.turn_id ?? view?.turn_id ?? task.turn_id} : {}),
        ...(raw?.episode_id ?? view?.episode_id ?? task.episode_id
          ? {episode_id: raw?.episode_id ?? view?.episode_id ?? task.episode_id} : {}),
        ...(raw?.required_delivery ?? view?.required_delivery ?? task.required_delivery
          ? {required_delivery: raw?.required_delivery ?? view?.required_delivery ?? task.required_delivery} : {}),
        ...(raw?.last_channel ?? view?.last_channel ?? task.last_channel
          ? {last_channel: raw?.last_channel ?? view?.last_channel ?? task.last_channel} : {}),
        ...(view?.submit_action ?? raw?.submit_action ?? task.submit_action
          ? {submit_action: view?.submit_action ?? raw?.submit_action ?? task.submit_action} : {}),
        ...(raw?.dispatch_generation !== undefined || view?.dispatch_generation !== undefined
          ? {dispatch_generation: raw?.dispatch_generation ?? view?.dispatch_generation} : {}),
        ...(view?.binding_check ? {binding_check: view.binding_check} : {}),
        ...(raw?.state ?? view?.recovery_state ?? view?.state
          ? {state: raw?.state ?? view?.recovery_state ?? view?.state} : {}),
        ...(raw?.expired !== undefined || view?.expired !== undefined
          ? {expired: raw?.expired ?? view?.expired} : {}),
        source: 'platform',
      };
      const statusText = typeof view?.status === 'string' ? view.status : '';
      // 平台给的绑定核对结论单独留痕：本地绑定是否缺失、是否需要重新领取、接手提示与来源。
      if (view?.binding_check && typeof view.binding_check === 'object') {
        appendReceiptLog({run: binding.run_id, task: binding.task_id, step: 'binding_check',
          reason_code: view.binding_check.consistent === false ? 'BINDING_INCONSISTENT'
            : view.binding_check.claim_required === true ? 'CLAIM_REQUIRED' : 'BINDING_OK',
          result: view.binding_check.restored_from ?? null, source: 'platform'});
      }
      const blocked = {
        '身份错误': 'AUTHOR_MISMATCH', '档案冲突': 'WORLD_ASSET_CONFLICT', '人工停机': 'PAUSED',
        '等待补料': 'WAITING_MATERIAL',
      }[statusText];
      if (blocked) {
        return {error: denialError(`${blocked}：${view?.next_action ?? statusText}`,
          {code: blocked, next_action: view?.next_action, candidates: view?.candidates})};
      }
      if (!authorIdentity.verified) {
        appendReceiptLog({run: binding.run_id, task: binding.task_id, step: 'binding_identity_unverified',
          operation: 'recover', source: 'platform', reason_code: 'AUTHOR_NOT_REGISTERED',
          result: 'display_only', author: binding.author});
      }
      return {binding, view,
        ...(authorIdentity.verified ? {} : {authorUnverified: {reason_code: 'AUTHOR_NOT_REGISTERED',
          platform_author: rawAuthor, message: '平台成员表里没有与该身份对应的真实会话；显示名不能用于授权或交稿，'
            + '请由当前调度者用真实会话编号改派并登记成员'}}),
        isolated: currentIsolation(view?.isolated),
        ...(view?.needs_author_confirmation ? {needsConfirmation: true} : {}),
        ...(view?.receipt || statusText === '已收稿' ? {received: view?.receipt ?? true} : {})};
    } catch (cause) {
      if (cause?.code && (nonRetryableCodes.has(cause.code)
        || ['RUN_NOT_FOUND', 'TASK_NOT_IN_RUN', 'AUTHOR_MISMATCH', 'DISPATCH_SESSION_MISMATCH',
          'NOT_CLAIMED'].includes(cause.code))) {
        return {error: cause};
      }
      // 旧平台没有恢复入口或网络中断：无法证明归属时不猜，交回调用方给出可执行错误。
      return {unknown: true, cause};
    }
  }

  /**
   * 恢复结果分流：已收稿、已隔离、需作者确认直接作为本次交付结果；可继续时返回恢复出的绑定。
   * 交稿权限由平台按本轮操作权限判定（原作者、主 Agent、当前调度者和其他获授权 Agent 都可交稿，
   * 独立审核员不能交创作/返修稿），插件只登记绑定供暂存、重放和后续补交沿用，不因“不是原作者”预先拦截。
   */
  function recoveredTarget(recovered, agent, {runRef, taskRef, root, snapshot} = {}) {
    if (recovered?.error) throw bindingRecoveryError(recovered.error, {runRef, taskRef});
    if (recovered?.unknown) throw bindingRecoveryError(recovered.cause, {runRef, taskRef, unknown: true});
    if (recovered?.isolated) {
      const detail = isolationOutput(recovered.isolated, {reasonCode: 'RECOVERY_ISOLATED'});
      return {view: {isolated: detail, check_only: false,
        status_text: `已隔离，未收稿：${detail.reason_code}：${detail.reason}`
          + (detail.next_action ? `；下一步：${detail.next_action}` : '')
          + '。原稿已留痕，不需要现场手删文件；请按原因修正后由原作者或授权人重新提交。'}};
    }
    if (recovered?.needsConfirmation) {
      return {view: {needs_author_confirmation: true, check_only: false,
        candidates: recovered.view?.candidates,
        status_text: '尚未正式收稿：平台发现多份不同候选，需要原作者或本轮授权人核对差异后明确确认其中一份。'}};
    }
    if (recovered?.received) {
      const receipt = typeof recovered.received === 'object' ? recovered.received : recovered.view?.receipt;
      return {view: receiptView({...(receipt ?? {}), ...(recovered.view?.reused ? {reused: true} : {})},
        {document: false})};
    }
    const binding = recovered?.binding;
    // 恢复结果只需能定位任务与交付方式；调度会话缺失时仍按当前会话身份提交，由平台判定权限。
    if (!binding?.run_id || !binding?.task_id) {
      throw bindingRecoveryError(null, {runRef, taskRef, unknown: true});
    }
    rememberBinding(binding);
    rememberAssignment(agent.id, {runId: binding.run_id, conversation: binding.conversation,
      taskId: binding.task_id,
      delivery: binding.delivery_mode ?? (documentDeliveryPhases.has(binding.phase) ? 'document' : undefined),
      agent: agent.id, binding, snapshot: snapshot ?? {}});
    return {binding};
  }

  /**
   * 暂存登记结果：平台明确判定隔离、需作者确认、已有同稿回执或不允许自动重试时，
   * 交回调用方决定清理、留痕或保留；正常首次暂存只是“已登记”，不等于隔离，也不产生回执。
   * mode=active 表示当前主动交付（暂存成功后继续预检与正式提交）；
   * mode=replay 表示恢复期自动重传（只有平台明确允许自动重试才继续）。
   */
  function stagedView(staged, {mode = 'active'} = {}) {
    if (!staged || typeof staged !== 'object') return null;
    const isolated = currentIsolation(staged.isolated);
    // 只有平台给出隔离记录或被新稿取代才算隔离；retryable=false 只说明“不自动重传”，不是隔离。
    if (isolated || staged.superseded) {
      return {isolated: isolationOutput(isolated, {
        reasonCode: staged.reason_code ?? (staged.superseded ? 'SUPERSEDED' : 'STAGED_ISOLATED'),
        reason: staged.note ?? staged.reason
          ?? (staged.superseded ? '该稿已被新稿或新修订取代' : '平台暂存登记判定该稿不能自动提交；平台未给出原因，已留痕待排查'),
        nextAction: staged.next_action, candidates: staged.candidates,
        superseded: Boolean(staged.superseded)}),
      candidates: staged.candidates};
    }
    if (staged.needs_author_confirmation && staged.received !== true) {
      return {needs_author_confirmation: true, candidates: staged.candidates,
        note: staged.note ?? '同一任务存在多份不同候选，需原作者确认'};
    }
    // 已收稿：必须有可核对的正式回执，否则不能显示已收稿，只保留原文等待核对。
    if (staged.received === true) {
      if (staged.receipt && (staged.receipt.receipt_id || staged.same_content === true)) {
        return {received: true, reused: staged.reused === true, receipt: staged.receipt,
          content: contentVerdict(staged)};
      }
      return {hold: true, reasonCode: 'RECEIPT_UNVERIFIED',
        note: '平台标记该任务已收到内容，但没有返回可核对的正式回执；本次不显示已收稿，原文保留待核对'};
    }
    if (staged.staged === false) {
      return {hold: true, reasonCode: 'STAGE_NOT_REGISTERED',
        note: staged.note ?? '平台没有登记本次暂存；本次不显示已收稿，原文保留待核对'};
    }
    if (mode === 'replay') {
      const retryAllowed = staged.auto_retry_allowed === true || staged.retryable === true;
      if (!retryAllowed) {
        return {hold: true, reasonCode: 'AUTO_RETRY_NOT_ALLOWED',
          note: staged.note ?? '平台已登记暂存，但本次不允许自动重试；原稿保留，等作者确认或明确继续后再处理'};
      }
    }
    return null;
  }

  /** 暂存候选先向平台登记：去重、隔离、多候选差异由平台判定，插件不再自行挑选。 */
  async function stageSpoolCandidate(runId, candidate, signal) {
    return stagedView(await stageDraft(runId, candidate.submission, {
      ...(candidate.meta ?? {}),
      digest: candidate.digest,
      // 恢复重放属于旧文件重送，必须明确标出来，避免与实时重新捕获混成同一种隔离记录。
      resend_reason: 'old_file_resend',
      platform_bound: candidate.binding?.source === 'platform',
      ...(candidate.binding ? {dispatch_binding: candidate.binding,
        dispatcher: candidate.binding.dispatcher, author: candidate.binding.author} : {}),
      ...(candidate.meta?.failure ? {transport_error: candidate.meta.failure} : {}),
    }, signal), {mode: 'replay'});
  }

  /**
   * 历史暂存重送前先分类：回执/工具状态/提示文字不是可交正文，同版本已被明确拒绝的内容不再重投；
   * 命中的候选原件隔离留痕，不进入下一轮扫描。返回 {notice, digest} 表示本次已处理完，不进组。
   */
  async function filterReplayCandidate({runId, taskId, entry, meta, submission, candidateText,
    parsedValue, binding}) {
    const context = {stage: meta?.production_stage ?? binding?.production_stage ?? null,
      phase: meta?.phase ?? binding?.phase ?? null,
      scope: meta?.dispatch_scope ?? binding?.dispatch_scope ?? {},
      scene_hints: meta?.dispatch_scope?.scene_hints ?? binding?.dispatch_scope?.scene_hints ?? []};
    const refs = [taskId, binding?.task_id, binding?.task_short_id, binding?.task_code,
      submission?.task_code].filter(Boolean);
    const classification = classifyDeliveryCandidate({candidate: candidateText, parsedValue, taskId,
      taskRefs: refs, context});
    const digest = contentDigest(candidateText ?? parsedValue ?? '');
    const inputRevision = meta?.input_revision ?? binding?.input_revision;
    const isolate = async (reasonCode, reason) => {
      await isolateSpoolFile(entry.file, {reasonCode, reason});
      appendReceiptLog({run: runId, task: taskId, step: 'replay_classify', source: 'replay',
        candidate_type: classification.kind, length: contentLength(candidateText ?? ''),
        normalized_fingerprint: digest, input_revision: inputRevision ?? null,
        reason_code: reasonCode, resend_reason: 'old_file_resend', result: 'isolated'});
      return {notice: `暂存内容 ${entry.name} 已隔离：${reason}`};
    };
    if (classification.kind === 'receipt') {
      const receipt = classification.receipt;
      return isolate(classification.same_task ? 'RECEIPT_AS_BODY' : 'CROSS_TASK_RECEIPT',
        `暂存内容实际是${classification.same_task ? '本任务' : '另一项任务'}的成功回执`
        + `（回执号 ${receipt.receipt_id || '未提供'}，回执所属任务 ${receipt.task_ref || '未提供'}），`
        + '回执只用于核对任务归属，不能作为正文重送');
    }
    if (classification.kind === 'tool_status') {
      return isolate('TOOL_STATUS_NOT_BODY', '暂存内容实际是交稿工具状态或预检结果，不是正文');
    }
    if (classification.kind === 'prompt_text') {
      return isolate('PROMPT_TEXT_NOT_BODY', '暂存内容实际是提示或状态文字，不是结构化正文');
    }
    if (classification.problem) {
      return isolate(classification.problem.reason_code, classification.problem.reason);
    }
    const rejection = await priorRejection(runId, taskId, {digest, inputRevision});
    if (rejection) {
      return isolate('PRIOR_REJECTION',
        `同版本同内容此前已被明确拒绝，登记前命中失败记录，不重复校验：${rejection.message ?? ''}`);
    }
    return {digest, context, inputRevision};
  }

  async function replay(runId, conversation, signal) {
    const notices = [];
    const aliases = await runAliases(runId);
    const groups = new Map();
    for (const entry of await spoolEntries(aliases)) {
      const payload = spoolPayload(entry);
      if (!payload) continue;
      const {meta, submission} = payload;
      if (!submission?.task_id || !taskPattern.test(submission.task_id)) {
        await isolateSpoolFile(entry.file, {reasonCode: 'INVALID_TASK_ID',
          reason: '暂存稿缺少有效任务编号，不能安全归属'});
        notices.push(`暂存稿 ${entry.name} 缺少有效任务编号，已隔离`);
        continue;
      }
      const binding = await bindingForSpool(meta, submission, aliases);
      const verdict = replayVerdict({meta, submission, binding, conversation});
      if (verdict.skip) continue;
      if (verdict.isolate) {
        await isolateSpoolFile(entry.file, {reasonCode: verdict.isolate.reason_code,
          reason: verdict.isolate.reason});
        notices.push(`暂存稿 ${entry.name} 已隔离：${verdict.isolate.reason}`);
        continue;
      }
      // 重送前分类：顶层回执、工具状态、提示文字和已明确拒绝的旧内容不进入正文重送。
      let parsedResult = submission.result;
      if (typeof parsedResult === 'string') {
        try {
          parsedResult = documentResult(parsedResult);
        } catch {
          // 解析失败由后面的正文重送路径按原口径单独留痕。
        }
      }
      const filtered = await filterReplayCandidate({runId, taskId: submission.task_id, entry, meta,
        submission, candidateText: typeof submission.result === 'string'
          ? submission.result : JSON.stringify(submission.result),
        parsedValue: parsedResult, binding});
      if (filtered.notice) {
        notices.push(filtered.notice);
        continue;
      }
      const readback = await existingReceipt(runId, submission.task_id, conversation, submission, signal,
        {localDigests: [meta?.digest, contentDigest(submission.result)].filter(Boolean)});
      if (readback?.same) {
        await rename(entry.file, `${entry.file}.received`).catch(() => {});
        if (binding) await forgetBinding(binding);
        continue;
      }
      if (readback) {
        // 已有回执但不同稿或无法确认：保留原文为差异候选，不重投、不借用旧回执。
        const suffix = readback.same === false ? 'conflict' : 'unverified';
        await rename(entry.file, `${entry.file}.${suffix}`).catch(() => {});
        notices.push(`暂存稿 ${entry.name} 未自动重传：该任务已有正式回执，`
          + (readback.same === false ? '本次正文与已收内容不同' : '本次正文无法确认与已收内容相同')
          + '；原文已保留为差异候选，需要时请由原作者或主 Agent 明确处理');
        continue;
      }
      const key = `${submission.task_id}`;
      if (!groups.has(key)) groups.set(key, []);
      groups.get(key).push({entry, meta, submission, binding, digest: filtered.digest
        ?? meta?.digest ?? contentDigest(submission.result)});
    }
    for (const candidates of groups.values()) {
      const digests = new Map();
      for (const candidate of candidates) {
        if (!digests.has(candidate.digest)) digests.set(candidate.digest, []);
        digests.get(candidate.digest).push(candidate);
      }
      // 多个不同候选仍然有效时不按时间最新挑选，全部隔离交原作者确认；同内容重复只保留一份。
      if (digests.size > 1) {
        for (const candidate of candidates) {
          await isolateSpoolFile(candidate.entry.file, {reasonCode: 'MULTIPLE_CANDIDATES',
            reason: '同一任务存在多份不同内容的暂存稿，需原作者确认后再补交'});
        }
        notices.push(`任务 ${bindingShortCode(candidates[0].binding) ?? candidates[0].submission.task_id}`
          + ' 有多份不同暂存稿，已隔离待原作者确认，未自动重传');
        continue;
      }
      const same = [...digests.values()][0];
      const chosen = same[0];
      for (const duplicate of same.slice(1)) {
        await rename(duplicate.entry.file, `${duplicate.entry.file}.duplicate`).catch(() => {});
      }
      try {
        const staged = await stageSpoolCandidate(runId, chosen, signal);
        if (staged?.received || staged?.reused) {
          await unlink(chosen.entry.file).catch(() => {});
          if (chosen.binding) await forgetBinding(chosen.binding);
          continue;
        }
        if (staged?.isolated) {
          await isolateSpoolFile(chosen.entry.file, {reasonCode: staged.isolated.reason_code,
            reason: staged.isolated.reason});
          notices.push(`暂存稿 ${chosen.entry.name} 已隔离：${staged.isolated.reason}`);
          continue;
        }
        if (staged?.needs_author_confirmation) {
          await isolateSpoolFile(chosen.entry.file, {reasonCode: 'MULTIPLE_CANDIDATES',
            reason: '平台判定存在多份不同候选，需原作者确认'});
          notices.push(`暂存稿 ${chosen.entry.name} 需原作者确认，未自动重传`);
          continue;
        }
        if (staged?.hold) {
          // 平台已登记暂存但本次不允许自动重试：原稿保留原样，不隔离、不显示已收稿。
          notices.push(`暂存稿 ${chosen.entry.name} 保留未重传：${staged.note}`);
          continue;
        }
        await precheck(runId, chosen.submission, signal);
        const pending = await saveSubmission(runId, chosen.submission, chosen.meta ?? {});
        await upload(runId, chosen.submission, signal);
        await unlink(pending).catch(() => {});
        await unlink(chosen.entry.file).catch(() => {});
        if (chosen.binding) await forgetBinding(chosen.binding);
      } catch (cause) {
        if (cause.alreadyReceived) {
          await rename(chosen.entry.file, `${chosen.entry.file}.conflict`).catch(() => {});
          continue;
        }
        if (cause.code && isolationCodes.has(cause.code)) {
          await isolateSpoolFile(chosen.entry.file, {reasonCode: cause.code, reason: cause.message});
          notices.push(`暂存稿 ${chosen.entry.name} 已隔离：${cause.message}`);
          continue;
        }
        if (cause.rejected) {
          await rename(chosen.entry.file, `${chosen.entry.file}.rejected`).catch(() => {});
          continue;
        }
        // 网络或未知失败：保留正文，等下一次重连再补交。
        throw cause;
      }
    }
    notices.push(...await replayRaw(runId, conversation, signal));
    return notices;
  }

  /** 中断恢复：先核对正文归属，再用已持久保存的最终回答重新解析、预检并补交，不唤醒作者重写。 */
  async function replayRaw(runId, conversation, signal) {
    const notices = [];
    const aliases = await runAliases(runId);
    const groups = new Map();
    for (const entry of await spoolEntries(aliases, {raw: true})) {
      const payload = spoolPayload(entry);
      if (!payload) {
        if (!entry.record) await rename(entry.file, `${entry.file}.unreadable`).catch(() => {});
        continue;
      }
      const {meta, submission} = payload;
      if (!submission?.task_id || !taskPattern.test(submission.task_id)) {
        await isolateSpoolFile(entry.file, {reasonCode: 'INVALID_TASK_ID',
          reason: '暂存正文缺少有效任务编号，不能安全归属'});
        continue;
      }
      const binding = await bindingForSpool(meta, submission, aliases);
      const verdict = replayVerdict({meta, submission, binding, conversation});
      if (verdict.skip) continue;
      if (verdict.isolate) {
        await isolateSpoolFile(entry.file, {reasonCode: verdict.isolate.reason_code,
          reason: verdict.isolate.reason});
        notices.push(`暂存正文 ${entry.name} 已隔离：${verdict.isolate.reason}`);
        continue;
      }
      try {
        submission.result = documentResult(String(meta?.candidate ?? entry.record.candidate ?? ''));
      } catch {
        // 解析失败单独保留正文并标出环节，避免反复重投同一份无法解析的内容。
        await rename(entry.file, `${entry.file}.parse-failed`).catch(() => {});
        continue;
      }
      const candidateText = String(meta?.candidate ?? entry.record.candidate ?? '');
      // 重送前分类：回执/工具状态/提示文字不是正文；同版本已明确拒绝的旧稿不再重投。
      const filtered = await filterReplayCandidate({runId, taskId: submission.task_id, entry, meta,
        submission, candidateText, parsedValue: submission.result, binding});
      if (filtered.notice) {
        notices.push(filtered.notice);
        continue;
      }
      const readback = await existingReceipt(runId, submission.task_id, conversation, submission, signal,
        {localDigests: [meta?.digest, contentDigest(submission.result)].filter(Boolean)});
      if (readback?.same) {
        await rename(entry.file, `${entry.file}.received`).catch(() => {});
        if (binding) await forgetBinding(binding);
        continue;
      }
      if (readback) {
        const suffix = readback.same === false ? 'conflict' : 'unverified';
        await rename(entry.file, `${entry.file}.${suffix}`).catch(() => {});
        notices.push(`暂存正文 ${entry.name} 未自动重传：该任务已有正式回执，`
          + (readback.same === false ? '本次正文与已收内容不同' : '本次正文无法确认与已收内容相同')
          + '；原文已保留为差异候选，需要时请由原作者或主 Agent 明确处理');
        continue;
      }
      const digest = filtered.digest ?? contentDigest(submission.result);
      if (!groups.has(submission.task_id)) groups.set(submission.task_id, []);
      groups.get(submission.task_id).push({entry, meta, submission, binding, digest});
    }
    for (const candidates of groups.values()) {
      const digests = new Set(candidates.map(candidate => candidate.digest));
      if (digests.size > 1) {
        for (const candidate of candidates) {
          await isolateSpoolFile(candidate.entry.file, {reasonCode: 'MULTIPLE_CANDIDATES',
            reason: '同一任务存在多份不同正文，需原作者确认后再补交'});
        }
        notices.push('同一任务存在多份不同暂存正文，已隔离待原作者确认');
        continue;
      }
      const chosen = candidates[0];
      for (const duplicate of candidates.slice(1)) {
        await rename(duplicate.entry.file, `${duplicate.entry.file}.duplicate`).catch(() => {});
      }
      let pending = null;
      try {
        const staged = await stageSpoolCandidate(runId, chosen, signal);
        if (staged?.received || staged?.reused) {
          await unlink(chosen.entry.file).catch(() => {});
          if (chosen.binding) await forgetBinding(chosen.binding);
          continue;
        }
        if (staged?.isolated) {
          await isolateSpoolFile(chosen.entry.file, {reasonCode: staged.isolated.reason_code,
            reason: staged.isolated.reason});
          notices.push(`暂存正文 ${chosen.entry.name} 已隔离：${staged.isolated.reason}`);
          continue;
        }
        if (staged?.needs_author_confirmation) {
          await isolateSpoolFile(chosen.entry.file, {reasonCode: 'MULTIPLE_CANDIDATES',
            reason: '平台判定存在多份不同候选，需原作者确认'});
          notices.push(`暂存正文 ${chosen.entry.name} 需原作者确认，未自动重传`);
          continue;
        }
        if (staged?.hold) {
          notices.push(`暂存正文 ${chosen.entry.name} 保留未重传：${staged.note}`);
          continue;
        }
        await precheck(runId, chosen.submission, signal);
        pending = await saveSubmission(runId, chosen.submission, chosen.meta ?? {});
        await upload(runId, chosen.submission, signal);
        await unlink(pending).catch(() => {});
        await unlink(chosen.entry.file).catch(() => {});
        if (chosen.binding) await forgetBinding(chosen.binding);
      } catch (cause) {
        if (pending) await unlink(pending).catch(() => {});
        if (cause.alreadyReceived) {
          await rename(chosen.entry.file, `${chosen.entry.file}.conflict`).catch(() => {});
          continue;
        }
        if (cause.code && isolationCodes.has(cause.code)) {
          await isolateSpoolFile(chosen.entry.file, {reasonCode: cause.code, reason: cause.message});
          notices.push(`暂存正文 ${chosen.entry.name} 已隔离：${cause.message}`);
          continue;
        }
        if (cause.rejected) {
          await rename(chosen.entry.file, `${chosen.entry.file}.rejected`).catch(() => {});
          continue;
        }
        // 网络或未知失败：保留正文与待交稿，等下一次重连再补交。
        throw cause;
      }
    }
    return notices;
  }

  /** 正式提交前的自动检查：交稿工具、MCP 正式提交和插件收取文档共用这一道。 */
  function precheck(runId, submission, signal) {
    return request(`director-run/${runId}/check`, submission, signal);
  }

  /** 放行前确认沿用当前档案：与预检同一份候选和预览令牌，确认后平台才写采用记录。 */
  function confirmReuse(runId, submission, signal) {
    return request(`director-run/${runId}/world_confirm`, submission, signal);
  }

  /** 把逐项档案差异写成模型可读的短句：位置、原因、候选与版本、可做的操作。 */
  function reuseBlockersText(blockers, limit = 4) {
    if (!Array.isArray(blockers) || blockers.length === 0) return '';
    return blockers.slice(0, limit).map(item => {
      const where = item?.location || item?.field || '差异项';
      const versions = (Array.isArray(item?.candidates) ? item.candidates : [])
        .map(candidate => `${candidate?.name ?? '同名档案'}（当前版本 ${candidate?.current_version ?? '未知'}）`)
        .join('、');
      const actions = Array.isArray(item?.allowed_actions) && item.allowed_actions.length
        ? `；可做：${item.allowed_actions.join('/')}` : '';
      return `${where}：${item?.reason ?? '需确认'}${versions ? `；候选：${versions}` : ''}${actions}`;
    }).join('；');
  }

  /** 确认沿用结果的可读口径：确认了什么、还剩哪些差异、下一步带哪些字段重试。 */
  function confirmView(result) {
    const confirmed = result?.confirmed === true;
    const blockers = Array.isArray(result?.blockers) ? result.blockers
      : (Array.isArray(result?.reuse_preview?.blockers) ? result.reuse_preview.blockers : []);
    const lines = reuseBlockersText(blockers);
    const previewVersion = result?.preview_version ?? result?.reuse_preview?.preview_version;
    return {...result, confirmed, check_only: false,
      ...(previewVersion ? {preview_version: previewVersion} : {}),
      status_text: confirmed
        ? `档案沿用已确认${result?.already_confirmed ? '（此前已确认，未重复写入）' : ''}：原稿、开工快照与已签发回执均未改动，正式收稿仍按原交付方式。`
          + (blockers.length ? `仍有 ${blockers.length} 项差异需继续确认：${lines}。` : '当前没有剩余档案差异，可以重新预检后交稿。')
        : `档案沿用未确认${result?.code ? `（${result.code}）` : ''}：${(result?.reason ?? lines) || '仍有差异'}`
          + (lines ? `；${lines}` : '')
          + `。请按返回的候选、当前版本${previewVersion ? '和预览令牌' : ''}修正 adoptions 后重新确认，不需要重新开工。`};
  }

  /** 每次发送前重新取宿主当前有效执行环境，不沿用已经结束的工具调用上下文。 */
  function liveAgent(id) {
    try {
      return ctx.get('agents')?.get?.(id) ?? null;
    } catch {
      return null;
    }
  }
  /**
   * 可以作为宿主发送者调用的 Agent：注册表里存在且尚未结束。
   * 已结束的子会话仍能被父会话重新唤醒，因此它可以是收件人，但不能作为本次派工的发送者；
   * 否则宿主会以“不是当前有效调用方”拒绝，形成已领取却未送达的空档。
   */
  function callerAgent(id) {
    const agent = liveAgent(id);
    if (!agent) return null;
    const status = String(agent.status ?? '').toLowerCase();
    if (['inactive', 'released', 'disposed', 'closed', 'ended', 'terminated', 'stopped', 'aborted'].includes(status)) {
      return null;
    }
    return agent;
  }
  /** 测试/特殊宿主未提供 agents 注册表时，传入的负责人对象视为在线；有注册表则必须以注册表为准。 */
  function agentsRegistryAvailable() {
    try {
      const registry = ctx.get('agents');
      return Boolean(registry && typeof registry.get === 'function');
    } catch {
      return false;
    }
  }
  function schedulingAgent(agent) {
    if (!agent?.id) return agent ?? null;
    return agentsRegistryAvailable() ? liveAgent(agent.id) : agent;
  }
  function schedulingAgentById(id, hint) {
    if (!id) return hint ?? null;
    if (agentsRegistryAvailable()) return liveAgent(id);
    return hint ?? null;
  }

  /** 负责人在线时取得真实树根；负责人释放后不能再对旧对象调用，失败时明确返回空。 */
  function rootOfAgent(agent) {
    try {
      return ctx.get('subagents')?.rootOf?.(agent) ?? null;
    } catch {
      return null;
    }
  }
  function agentIdOf(value) {
    if (typeof value === 'string') return value.trim() || null;
    return value?.id ?? null;
  }
  /**
   * 后台监督作业的托管会话：优先当前已登记轮次的树根（总负责人），其次负责人的树根；
   * 只有负责人本身就是顶层会话时才由负责人托管。宿主没有全局作业控制器时，无主作业不可用，
   * 树根离线就明确登记等待宿主，不拿分集负责人或一次性派工会话冒充持久托管。
   * 测试/旧宿主没有 agents 注册表时沿用传入的树根编号，保持可验证的原链路。
   */
  function resolveSupervisorOwner(parent, rootSessionId) {
    const liveCandidate = id => {
      if (!id) return null;
      if (agentsRegistryAvailable()) return liveAgent(id);
      return {id};
    };
    const candidates = [];
    const push = (id, source) => {
      const normalized = supervisorOwnerValue(id);
      if (!normalized) return;
      if (candidates.some(item => sameIdentifier(item.id, normalized))) return;
      candidates.push({id: normalized, source});
    };
    push(rootSessionId, 'root_session');
    let resolvedRootId = null;
    try {
      const parentAgent = parent?.id ? (agentsRegistryAvailable() ? liveAgent(parent.id) : parent) : null;
      resolvedRootId = agentIdOf(parentAgent ? rootOfAgent(parentAgent) : null);
    } catch { resolvedRootId = null; }
    if (resolvedRootId && (!parent?.id || !sameIdentifier(resolvedRootId, parent.id))) {
      push(resolvedRootId, 'root_of_dispatcher');
    }
    if (parent?.id) push(parent.id, 'dispatcher');
    for (const candidate of candidates) {
      const live = liveCandidate(candidate.id);
      if (!live) continue;
      if (candidate.source === 'dispatcher') {
        // 负责人本身不是顶层会话时不能托管：否则分集负责人释放会连带终止监督。
        let ownerRootId = null;
        try {
          ownerRootId = agentIdOf(rootOfAgent(live));
        } catch { ownerRootId = null; }
        if (ownerRootId && !sameIdentifier(ownerRootId, candidate.id)) continue;
        if (!ownerRootId && agentsRegistryAvailable()) continue;
      }
      return {owner: candidate.id, rootId: candidate.id, source: candidate.source};
    }
    return {owner: null, rootId: supervisorOwnerValue(rootSessionId) ?? supervisorOwnerValue(resolvedRootId), source: 'unavailable'};
  }
  function jobOwnerCaller(owner) {
    return supervisorOwnerValue(owner) ? owner : undefined;
  }
  /**
   * 后台监督作业建立失败的原因分类：额度已满、宿主控制器不可用、托管会话不可用和一般失败
   * 分开登记，重试策略与提示不同；未知错误如实保留原码，不能统一说成“宿主暂不可用”。
   */
  function supervisorStartFailure(cause, owner) {
    const raw = failureCode(cause, 'SUPERVISOR_START_FAILED');
    const message = String(cause?.message ?? cause ?? '').slice(0, 300);
    if (raw === 'JOB_LIMIT_REACHED' || /JOB_LIMIT_REACHED|额度已满|limit reached/i.test(message)) {
      return {reason_code: 'JOB_LIMIT_REACHED', raw_code: raw, owner: owner ?? null,
        reason: '后台监督未建立：后台作业额度已满（同一托管会话或无主作业默认最多 10 个）；平台待办保留，不占用当前回合',
        retryable: true, message};
    }
    if (raw === 'JOB_CONTROLLER_UNAVAILABLE' || /JOB_CONTROLLER_UNAVAILABLE|controller unavailable/i.test(message)) {
      return {reason_code: 'JOB_CONTROLLER_UNAVAILABLE', raw_code: raw, owner: owner ?? null,
        reason: owner
          ? `后台监督未建立：当前宿主没有为托管会话 ${owner} 提供后台作业控制器；平台待办保留，不占用当前回合`
          : '后台监督未建立：当前宿主没有可用的后台作业控制器（无主作业不可用，且树根/总负责人未托管）；平台待办保留，不占用当前回合',
        retryable: false, message};
    }
    if (['JOB_OWNER_NOT_LIVE', 'JOB_OWNER_REGISTRY_UNAVAILABLE'].includes(raw)
      || /JOB_OWNER_NOT_LIVE|JOB_OWNER_REGISTRY_UNAVAILABLE|owner.*not live/i.test(message)) {
      return {reason_code: 'SUPERVISOR_OWNER_UNAVAILABLE', raw_code: raw, owner: owner ?? null,
        reason: '后台监督未建立：树根/总负责人会话当前不在线或不可用，无法托管跨释放的后台作业；平台待办保留，下一次宿主事件（树根上线）会重试',
        retryable: true, message};
    }
    return {reason_code: 'SUPERVISOR_JOB_UNAVAILABLE', raw_code: raw, owner: owner ?? null,
      reason: '后台监督未建立：宿主作业服务未接受本次监督作业；平台待办保留，下一次事件会重试',
      retryable: true, message};
  }
  /**
   * 控制器不可用时，同一归属下不随每次跟随调用重复尝试建作业；只有托管归属变化（树根/总负责人上线）、
   * 明确恢复/接管/启动事件才重试。无主可用或额度已满等其他失败仍由下一次事件重试。
   */
  function supervisorPendingRetryAllowed(watcher, owner, trigger) {
    const previous = watcher?.supervisor_start_error;
    if (!previous || previous.reason_code !== 'JOB_CONTROLLER_UNAVAILABLE') return true;
    if (previous.owner !== (owner ?? null)) return true;
    return ['recovery', 'startup', 'agent_created', 'takeover'].includes(String(trigger ?? ''));
  }
  /** 登记监督未建立：同一原因/归属的重复失败只更新计数与最近时间，不反复发同一提醒。 */
  function noteSupervisorStartFailure(watcher, failure, {conversation, runId, trigger, cause} = {}) {
    if (!watcher) return null;
    const now = new Date().toISOString();
    const previous = watcher.supervisor_start_error;
    const duplicate = previous && previous.reason_code === failure.reason_code
      && (previous.owner ?? null) === (failure.owner ?? null)
      && watcher.supervisor_state === 'pending';
    watcher.supervisor_state = 'pending';
    watcher.supervisor_stage = 'pending_start';
    watcher.supervisor_established = false;
    watcher.supervisor_established_conditions = null;
    watcher.supervisor_platform_confirmed = false;
    watcher.supervisor_first_snapshot_at = null;
    watcher.supervisor_host_tracked = false;
    watcher.supervisor_job_id = null;
    watcher.supervisor_job_owner = null;
    watcher.supervisor_owner_attempted = failure.owner ?? null;
    watcher.supervisor_start_error = {
      reason_code: failure.reason_code, raw_code: failure.raw_code ?? null,
      reason: failure.reason, message: failure.message ?? null,
      owner: failure.owner ?? null, at: previous?.at ?? now, last_attempt_at: now,
      attempts: (previous?.attempts ?? 0) + 1, trigger: trigger ?? null,
      host_error_code: failure.raw_code ?? null,
    };
    watcher.next_step = failure.reason;
    watcher.updated_at = now;
    const entry = recoveryWaitEntry(conversation, runId, failure.reason_code, failure.reason,
      failure.reason_code === 'JOB_CONTROLLER_UNAVAILABLE'
        ? '等待宿主提供可用作业控制器或树根/总负责人上线后再继续；不要用长等待代替推进。'
        : failure.reason_code === 'SUPERVISOR_OWNER_UNAVAILABLE'
          ? '等待树根/总负责人上线或明确恢复事件后再继续；不要用长等待代替推进。'
          : '下一次宿主事件或作业额度释放后自动重试；不要用长等待代替推进。');
    if (watcher.waiting_host?.reason_code !== failure.reason_code) watcher.waiting_host = entry;
    if (!duplicate) {
      void notifyWatcher(watcher, {kind: 'supervision_pending',
        text: `轮次 ${watcher.run_code ?? runId} 后台监督暂未建立：${failure.reason}。${entry.next_action}`,
        key: `supervision_pending:${runId}:${failure.reason_code}:${failure.owner ?? 'none'}:${watcher.supervisor_generation ?? 0}`},
        {conversation, wake: true});
      appendReceiptLog({run: runId, step: 'supervisor_pending', operation: 'supervise', source: 'plugin',
        reason_code: failure.reason_code, recovery_trigger: trigger ?? null,
        supervisor_job_owner: watcher.supervisor_owner_attempted ?? null,
        host_error_code: failure.raw_code ?? null,
        attempts: watcher.supervisor_start_error.attempts, result: 'pending'});
    }
    return watcher;
  }
  function supervisorJobTracked(jobId, owner) {
    if (!jobId) return false;
    const jobs = jobsService();
    if (!jobs) return Boolean(supervisorJobs.get(jobId));
    const caller = jobOwnerCaller(owner);
    try {
      if (typeof jobs.get === 'function') {
        const job = jobs.get(jobId, caller);
        if (job && (job.id === jobId || supervisorJobs.has(jobId))) return true;
      }
    } catch { /* 归属隔离或已结束：继续核对列表 */ }
    try {
      if (typeof jobs.list === 'function') {
        const list = jobs.list(caller);
        if (Array.isArray(list) && list.some(job => job?.id === jobId)) return true;
      }
    } catch { /* 列表不可用时按未确认处理 */ }
    return false;
  }

  /** 调度会话（发起本次派工的主对话）已结束；作者会话能否恢复不能代替调度能力。 */
  function schedulerLost(parent) {
    const live = liveAgent(parent?.id);
    return Boolean(live && ['ended', 'closed', 'terminated', 'aborted'].includes(String(live.status)));
  }

  /**
   * 只检查结果的可读口径：明确区分“仅预检，未收稿”“已收稿（旧回执未检查本次内容）”
   * 和仍需返回完整正文，不能把只检查说成正式收稿。
   */
  /**
   * 预检/正式提交结果视图：平台已收稿时区分“同一份稿”和“另一份稿”，
   * 同一份才可沿用原回执，另一份只作参考、本次明确未收稿；无法确认时按未核对处理。
   */
  function checkedView(checked, {checkOnly = false, document = false, deliveryMode, receipt} = {}) {
    const verdict = contentVerdict(checked);
    const alreadyReceived = checked?.already_received === true || checked?.received === true
      || verdict.same || verdict.different;
    const receivedSame = verdict.same && checked?.received === true;
    const receivedDifferent = !verdict.same && (verdict.different
      || (checked?.already_received === true && checked?.received !== true));
    const receivedUnknown = alreadyReceived && verdict.same !== true && verdict.different !== true;
    const waiting = Array.isArray(checked?.waiting_material) && checked.waiting_material.length
      ? checked.waiting_material : null;
    const view = {...checked, check_only: Boolean(checkOnly),
      ...(deliveryMode ? {delivery_mode: deliveryMode} : {}),
      check_passed: receivedSame || receivedDifferent || receivedUnknown || waiting
        ? false : checked?.valid !== false,
      ...(verdict.same ? {same_content: true, content_match: 'same',
        ...(verdict.matchedBy ? {matched_by: verdict.matchedBy} : {})} : {}),
      ...(verdict.different ? {same_content: false, content_match: 'different'} : {}),
      ...verdict.fields,
      ...(receivedSame ? {already_received: true, receipt: checked?.receipt ?? null} : {}),
      ...(receivedDifferent || receivedUnknown
        ? {already_received: true, receipt: null,
          existing_receipt: checked?.received_receipt ?? checked?.receipt ?? null,
          received_receipt: checked?.received_receipt ?? checked?.receipt ?? null}
        : {}),
      ...(waiting ? {waiting_material: waiting} : {})};
    if (verdict.receiptId && !view.receipt_id) view.receipt_id = verdict.receiptId;
    view.status_text = waiting
      ? `仅预检，未收稿：本任务在等补料 ${waiting.join('；')}；补齐前不算交稿失败，补齐后再交本项。`
      : receivedSame
        ? '该任务已收的是同一份稿：本次正文与已收内容一致，只读沿用原回执，不重复签发、不产生新交付；'
          + '本次仍属仅预检，未新增收稿。如需修改请按修订任务提交。'
        : receivedDifferent
          ? `该任务此前已收的是另一份稿，本次正文与已收内容不同：不能按已收稿通过，也不能凭旧回执通过`
            + `（旧回执只归属已收那份，本次没有写回任何回执）；本次仅预检，未收稿，本稿保留待处理。`
            + '旧回执纠正只适用于独立审核结论。要改创作稿请负责人先预览本阶段重跑影响，不自动覆盖。'
          : receivedUnknown
            ? '该任务已有正式回执，但平台没有给出足够信息判断本次正文是否同一份：不能按已收稿通过；'
              + '本次仅预检，未收稿，原稿保留待核对，不要凭旧回执当本次交付。'
            : checked?.valid === false
              ? '仅预检，未收稿：检查未通过，按返回的字段路径、收到的类型和局部示例修正后重交。'
              : '仅预检，未收稿：检查通过，已核对格式与完整性，尚未保存正式交付、不签发回执、不占审核次数。';
    if (typeof checked?.note === 'string' && checked.note) view.status_text += `平台说明：${checked.note}`;
    // 世界放行未通过：把逐项候选、当前版本、原因与允许操作写进口径，避免模型只看到“未通过”。
    const blockers = Array.isArray(checked?.blockers) ? checked.blockers
      : (Array.isArray(checked?.reuse_preview?.blockers) ? checked.reuse_preview.blockers : []);
    if (checked?.valid === false && blockers.length) {
      view.status_text += `还有 ${blockers.length} 项档案差异未确认：${reuseBlockersText(blockers)}。`
        + '确认沿用后请把 adoptions（档案编号、当前版本）和 preview_version 一起带给本工具，'
        + '由插件在同一轮次写回确认记录；确认只记采用，不改原稿、开工快照与已签发回执。';
    }
    if (checked?.preview_version && !view.preview_version) {
      view.preview_version = checked.preview_version;
    }
    if (document) {
      // 只有确认本任务存在活跃接收者且对应本次回合，才提示把完整正文交回聊天；
      // 没有接收者时明确仍“未收稿”，并给出可执行的正式补交方式。
      view.receipt_state = receipt?.state ?? 'awaiting_body';
      view.receipt_label = receiptStateLabel(view.receipt_state);
      view.receiver_active = receipt?.receiver_active === true;
      view.chat_delivery = receipt?.chat_delivery === true;
      if (!view.receiver_active) {
        view.status_text += '当前没有确认到本任务的活跃接收者，正文交回聊天不会被收取。';
      }
      if (receipt?.next_action) view.next_action = receipt.next_action;
      view.note = receiptNote(receipt, {document: true});
    }
    return view;
  }

  const supervisors = new Map();
  // 恢复监督：每个对话一条独立恢复事件通道；同一轮次+派工代次只保留一个有效监督。
  // 状态落盘在 temp/，重启后只对仍有待恢复轮次的对话重开通道，不设置固定查库定时器。
  const recoveryWatchers = new Map();
  const failureFlushes = new Set();
  const recoveryChannels = new Map();
  const recoveryNotices = new Map();
  const recoverySeen = new Map();
  const recoveryHints = new Map();
  const recoveryCursors = new Map();
  const recoveryWriteChains = new Map();
  const recoveryDebounces = new Map();
  const supervisorSlots = new Map();
  // 无主监督作业登记：作业编号 -> 轮次/对话/树根/启动时间；用于退出留痕、重载对账与旧作业清理。
  const supervisorJobs = new Map();
  // 等待诊断：按对话保存最近记录；waitCalls 按一次工具调用关联起止，不保存消息正文与凭证。
  const recoveryWaits = new Map();
  const waitCalls = new Map();
  // 负责人/树根上线事件可唤醒正在等待发送者的监督，无需轮询。
  const supervisorKicks = new Map();
  // 插件重载后：旧无主作业仍存活时，优先接管/继续；不能接续或已到期的旧代次明确停止后重建。
  const adoptedRuns = new Map();
  const pendingInternalKills = new Set();
  let jobEventsDisposer = null;
  let orphanReconcileDone = false;
  // 等待诊断与窄范围守卫：记录每次 wait_agent 的起止、预期回复方、是否有人管；用户打断与超时分开。
  const userInterruptAt = new Map();
  let waitHooksInstalled = false;
  let waitGuardInstalled = false;
  let recoveryLoaded = false;
  let recoveryLoading = null;
  // 同一作者跨轮次串行。派发返回不代表已交稿，必须等到平台回执或轮次结束。
  const authorQueues = new Map();
  const serialRuns = new Map();
  function reserveAuthor(agent) {
    const previous = authorQueues.get(agent) ?? Promise.resolve();
    let release;
    const done = new Promise(resolve => { release = resolve; });
    const tail = previous.then(() => done);
    authorQueues.set(agent, tail);
    return {previous, release: () => {
      release();
      void tail.then(() => { if (authorQueues.get(agent) === tail) authorQueues.delete(agent); });
    }};
  }
  const assigned = new Map();
  // 支持多个主对话并存：每个轮次绑定实际发起开工的会话，任务归属按该会话校验。
  const runConversations = new Set();
  const restricted = new Map();
  const pendingTurns = new Map();
  // 同一执行会话可能同时绑定多个任务（恢复时两场共用同一作者）：待收回合按会话分组保存，
  // 最终回答先按本回合的派工消息归属到具体任务，无法唯一归属就保留候选并提示核对来源。
  const sessionPendings = new Map();
  const currentTurns = new Map();
  function pendingsOf(agent) {
    return [...(sessionPendings.get(agent) ?? [])];
  }
  function addPending(pending) {
    if (!pending?.agent) return;
    if (!sessionPendings.has(pending.agent)) sessionPendings.set(pending.agent, new Set());
    sessionPendings.get(pending.agent).add(pending);
    pendingTurns.set(pending.agent, pending);
  }
  function removePending(pending) {
    if (!pending?.agent) return;
    const set = sessionPendings.get(pending.agent);
    if (set) {
      set.delete(pending);
      if (!set.size) sessionPendings.delete(pending.agent);
    }
    if (pendingTurns.get(pending.agent) === pending) {
      const next = [...(sessionPendings.get(pending.agent) ?? [])]
        .filter(item => !item.settled).sort((left, right) =>
          (right.dispatchSequence ?? 0) - (left.dispatchSequence ?? 0))[0];
      if (next) pendingTurns.set(pending.agent, next);
      else pendingTurns.delete(pending.agent);
    }
  }
  // 回合归属：每个“执行会话 + 本回合标识”只属于一次派工。上一回合的迟到事件归回原任务，
  // 宿主不给可靠回合标识时按回答消息的编号关联取证；仍无法唯一定位就保留候选并提示核对来源。
  const turnOwners = new Map();
  const sessionTurnCounters = new Map();
  const sessionMessageOwners = new Map();
  let dispatchSequence = 0;
  // 同一交付只产生一次有效提交：以任务、输入修订、派工代次、交付类型和规范化内容指纹关联。
  const completedDeliveries = new Map();
  const inflightDeliveries = new Map();
  // 明确拒绝的失败记录：同版本同内容再次送到时，登记正文前直接返回原字段错误；改稿或规则版本变化允许重核。
  const rejectionRecords = new Map();
  let rejectionsLoaded = false;
  let rejectionsLoading = null;
  // 后台监督：平台受理后由独立于本次工具调用的任务继续收稿，同一轮次只保留一个订阅。
  const backgroundRuns = new Map();
  // B7：按“轮次:任务”跨重连保留恢复结果：补交提醒只发一次、自动重建最多一次、人工停止后不再自动唤醒。
  const remindOnce = new Set();
  const rebuildRecords = new Map();
  const userStopped = new Set();
  // 单回合输出上限自动续写：同一任务、同一派工代次内最多自动续写两次；用尽后按输出上限结束收件。
  const outputLimitContinuations = new Map();
  const outputLimitMaxContinuations = 2;
  const taskKey = (runId, taskId) => `${runId}:${taskId}`;
  /** 取本任务当前派工代次的续写进度；换了派工代次才清零，同一代次跨重连保留已用次数。 */
  function outputLimitState(pending) {
    const key = taskKey(pending.runId, pending.taskId);
    const generation = pending.dispatchGeneration ?? pending.dispatchSequence ?? null;
    const generationKey = generation === null || generation === undefined ? '' : String(generation);
    let state = outputLimitContinuations.get(key);
    if (!state || state.generation !== generationKey) {
      state = {generation: generationKey, count: 0, recovered_logged: false};
      outputLimitContinuations.set(key, state);
    }
    return state;
  }
  // 派工绑定：调度会话（司机/根会话）、作者会话、调度者、任务短码、接管代次与领取状态。
  // 内存只用于本次进程的快速校验；同时按任务内部标识写到 temp/，重启或换对话后可向平台恢复。
  const bindings = new Map();
  const bindingJobs = new Set();
  // 只恢复当前节点、放行即停：该轮次后续交稿都带 stop_after_release，不连带启动分镜等下游。
  const recoverOnlyRuns = new Set();
  function trackBindingJob(promise) {
    bindingJobs.add(promise);
    void promise.finally(() => bindingJobs.delete(promise));
  }
  // 磁盘写按“轮次:任务”串行：同一任务的记住与清理严格按调用顺序生效，晚到的旧写入不会把已删文件写回来。
  const bindingChains = new Map();
  const bindingTombstones = new Set();
  function bindingKeyOf(binding) {
    return `${binding.run_id}:${binding.task_id}`;
  }
  function queueBindingJob(key, action) {
    const previous = bindingChains.get(key) ?? Promise.resolve();
    const result = previous.then(action, action);
    const tracked = result.catch(() => {});
    bindingChains.set(key, tracked);
    trackBindingJob(tracked);
    void tracked.then(() => {
      if (bindingChains.get(key) === tracked) bindingChains.delete(key);
      if (!bindingTombstones.has(key)) return;
      // 清理成功后墓碑已无用；只有在内存里重新记住该任务时才允许再写盘。
      if (!bindings.has(key)) bindingTombstones.delete(key);
    });
    return result;
  }
  /** 记住一条派工绑定并按顺序落盘；同一任务的清理晚于记住时，落盘会跳过，不会复活旧文件。 */
  function rememberBinding(binding) {
    if (!binding?.run_id || !binding?.task_id) return;
    const key = bindingKeyOf(binding);
    bindingTombstones.delete(key);
    bindings.set(key, binding);
    return queueBindingJob(key, () => (bindingTombstones.has(key) ? null : persistBinding(binding)))
      .catch(() => {});
  }
  /** 任务结束再清理绑定：内存和磁盘都移除，避免旧绑定被下次恢复误用。 */
  function forgetBinding(binding) {
    if (!binding?.run_id || !binding?.task_id) return Promise.resolve();
    const key = bindingKeyOf(binding);
    const scope = assigned.get(binding.author);
    if (scope?.manual && scope.binding === binding) clearAssignment(binding.author);
    bindings.delete(key);
    bindingTombstones.add(key);
    return queueBindingJob(key, async () => {
      // 同一任务还有别的轮次绑定在用时不能删文件。
      const stillBound = [...bindings.values()].some(item => sameIdentifier(item.task_id, binding.task_id));
      if (stillBound) return null;
      return removeBindingFile(binding);
    }).catch(() => {});
  }
  async function forgetBindingsOfTask(runId, taskId) {
    const pending = [];
    for (const binding of await matchingBindings({runId, taskId})) pending.push(forgetBinding(binding));
    await Promise.allSettled(pending);
  }

  // 平台只认轮次内部编号；用户或列表面板常给短编号。恢复范围与人工停止按平台解析后的编号登记，
  // 同时保留输入的短编号做别名，长/短编号任一顺序都能对上。
  function runIdentityIds(...values) {
    const ids = [];
    for (const value of values) {
      if (typeof value === 'string' && value && !ids.includes(value)) ids.push(value);
    }
    return ids;
  }
  function rememberRecoverOnly(...values) {
    for (const id of runIdentityIds(...values)) recoverOnlyRuns.add(id);
  }
  function forgetRecoverOnly(...values) {
    const ids = runIdentityIds(...values);
    for (const stored of [...recoverOnlyRuns]) {
      if (ids.some(id => sameIdentifier(stored, id))) recoverOnlyRuns.delete(stored);
    }
  }
  function isRecoverOnly(...values) {
    const ids = runIdentityIds(...values);
    if (!ids.length) return false;
    return [...recoverOnlyRuns].some(stored => ids.some(id => sameIdentifier(stored, id)));
  }
  function clearUserStopped(...values) {
    const ids = runIdentityIds(...values);
    if (!ids.length) return;
    for (const item of [...userStopped]) {
      if (ids.some(id => item.startsWith(`${id}:`))) userStopped.delete(item);
    }
  }

  // ---------------------------------------------------------------- 收件状态（绑定与收件分开）
  // 收件状态按轮次+任务+领取代次+输入版本+宿主回合保存，和派工绑定分开落盘。
  // 绑定的恢复只说明“谁负责”，不能说明“现在有人接收正文”，更不代表“正在收件”。
  const receipts = new Map();
  const receiptJobs = new Set();
  // 同一任务的收件状态写入串行且每次写最新状态：连续更新不会因写盘先后颠倒把旧状态写回去。
  const receiptChains = new Map();
  const receiptLogPath = join(spool, 'drama-pipeline-收件日志.jsonl');
  let receiptsLoaded = false;
  let receiptsLoading = null;
  let receiptLogFailure = null;

  function receiptKey(runId, taskId) {
    return `${runId}:${taskId}`;
  }

  function receiptFile(runId, taskId) {
    return join(spool, `${runId}-收件状态-${taskId}.json`);
  }

  function receiptShortCode(record) {
    return record?.task_code ?? record?.task_short_id ?? record?.task_id ?? '';
  }

  function runShortCode(record) {
    return record?.run_code ?? record?.run_id ?? '';
  }

  /**
   * 收件日志：带插件与后端实际版本、轮次、任务、交付编号、代次、回合、调用入口、操作、来源、
   * 候选类型、长度、指纹、响应原因、首个错误定位、重送理由、校验版本、结果和回执号。
   * 日志只记定位与结果，不写正文或凭据；正文只留在隔离文件里供责任人核对。
   */
  function appendReceiptLog(entry) {
    const safe = {};
    const forbidden = /^(candidate|body|content|raw|text|result_text|payload|response_body|token|control_token|authorization|password|credential|api_key|headers|messages?)$/i;
    for (const [key, value] of Object.entries(entry ?? {})) {
      if (forbidden.test(key)) continue;
      safe[key] = value;
    }
    const operation = safe.operation ?? safe.step ?? null;
    const line = JSON.stringify({at: new Date().toISOString(),
      plugin_version: version,
      backend_version: platformInfo?.build_version ?? platformInfo?.build_number ?? null,
      validation_version: deliveryValidationVersion,
      ...(operation ? {operation} : {}),
      ...(safe.source ? {entry: safe.source} : {}),
      ...safe});
    void appendFile(receiptLogPath, `${line}\n`, 'utf8').catch(cause => {
      // 日志写入失败不改变收件结论；原因留在内存供排查，不把日志故障当成收件失败。
      receiptLogFailure = failureCode(cause);
    });
  }

  // ---------------------------------------------------------------- 明确拒绝的失败记录
  // 同版本、同输入修订、同规范化内容的确定性退稿只核对一次；改稿或规则/输入版本变化后允许重新核验。
  function rejectionFile(runId, taskId) {
    return join(spool, `${runId}-收件失败-${taskId}.json`);
  }

  function rejectionKey({digest, inputRevision}) {
    return `${digest}:${inputRevision ?? ''}:${deliveryValidationVersion}`;
  }

  function rejectionMap(runId, taskId) {
    const key = receiptKey(runId, taskId);
    if (!rejectionRecords.has(key)) rejectionRecords.set(key, new Map());
    return rejectionRecords.get(key);
  }

  async function ensureRejections() {
    if (rejectionsLoaded) return;
    if (rejectionsLoading) return rejectionsLoading;
    rejectionsLoading = (async () => {
      for (const name of await readdir(spool).catch(() => [])) {
        if (!name.includes('-收件失败-') || !name.endsWith('.json')) continue;
        try {
          const record = JSON.parse(await readFile(join(spool, name), 'utf8'));
          if (!record?.run_id || !record?.task_id || !Array.isArray(record.rejections)) continue;
          const map = rejectionMap(record.run_id, record.task_id);
          for (const item of record.rejections) {
            if (item?.digest) map.set(rejectionKey(item), item);
          }
        } catch {
          // 失败记录无法解析时不阻断收件，保留原文件供排查。
        }
      }
      rejectionsLoaded = true;
    })();
    try {
      await rejectionsLoading;
    } finally {
      rejectionsLoading = null;
    }
  }

  /** 登记正文前查明确拒绝记录：改稿立即可交，输入修订或校验规则版本变化时允许重新核验。 */
  async function priorRejection(runId, taskId, {digest, inputRevision}) {
    await ensureRejections();
    const service = rejectionMap(runId, taskId);
    const record = service.get(rejectionKey({digest, inputRevision}));
    if (!record) return null;
    appendReceiptLog({run: runId, task: taskId, step: 'prior_rejection_hit',
      candidate_type: 'body', length: record.length,
      normalized_fingerprint: digest, input_revision: inputRevision,
      validation_version: deliveryValidationVersion,
      reason_code: 'PRIOR_REJECTION', result: 'rejected'});
    return record;
  }

  /** 记录一次明确拒绝：只保存字段级错误和指纹，不保存正文与凭据。 */
  async function recordRejection(runId, taskId, {digest, inputRevision, length, cause}) {
    const details = cause?.details ?? {};
    const sanitized = {};
    for (const key of ['code', 'field', 'reason', 'allowed_values', 'errors', 'expected', 'example',
      'first_mismatch', 'current_revision', 'original_segment_count', 'current_segment_count',
      'waiting_material']) {
      if (details[key] !== undefined) sanitized[key] = details[key];
    }
    const item = {digest, input_revision: inputRevision ?? null, length: length ?? null,
      validation_version: deliveryValidationVersion,
      reason_code: cause?.code ?? failureCode(cause, 'REJECTED'),
      message: String(cause?.message ?? cause ?? '').slice(0, 400),
      details: sanitized, at: new Date().toISOString()};
    const map = rejectionMap(runId, taskId);
    map.set(rejectionKey({digest, inputRevision}), item);
    const record = {...(map.size ? {run_id: runId, task_id: taskId} : {}),
      rejections: [...map.values()]};
    try {
      await writeAtomic(rejectionFile(runId, taskId), JSON.stringify(record));
    } catch (failure) {
      appendReceiptLog({run: runId, task: taskId, step: 'persist_rejection',
        reason_code: failureCode(failure, 'SPOOL_WRITE_FAILED')});
    }
    return item;
  }

  /** 命中失败记录时按原字段错误返回，并说明改稿后可以立即重交。 */
  function priorRejectionError(record) {
    const detail = record?.details ?? {};
    const error = new Error(`${record?.message ?? '该内容已被平台明确拒绝'}`
      + `（原因码 ${record?.reason_code ?? 'REJECTED'}；本次内容、输入修订与校验规则版本均未变化，`
      + '已命中此前的明确失败记录，登记正文前就返回原字段错误，不重复消耗校验；改稿后可以立即重交）');
    error.code = record?.reason_code ?? 'REJECTED';
    error.details = detail;
    error.rejected = true;
    error.alreadyRejected = true;
    return error;
  }

  function deliveryClaimKey({runId, taskId, digest, inputRevision, generation, delivery}) {
    return `${runId}:${taskId}:${inputRevision ?? ''}:${generation ?? ''}:${delivery ?? 'document'}:${digest}`;
  }

  function claimTaskKey({runId, taskId}) {
    return `${runId}:${taskId}`;
  }

  /** 两入口重复通知同一交付时，返回第一次有效提交的结果；不重复上传、不覆盖已收稿件。 */
  function duplicateDeliveryView(previous, source) {
    const resendReason = previous?.source === source
      ? 'same_content_recapture' : 'two_entry_notification';
    appendReceiptLog({run: previous?.runId, task: previous?.taskId, step: 'duplicate_delivery',
      source, candidate_type: 'body', length: previous?.length,
      normalized_fingerprint: previous?.digest,
      first_source: previous?.source, resend_reason: resendReason,
      reason_code: resendReason, result: previous?.state ?? 'duplicate'});
    return {...(previous?.result ?? {}), duplicate_notification: true,
      ...(previous?.state === 'received' ? {reused: true} : {}),
      duplicate_source: source, first_source: previous?.source,
      resend_reason: resendReason,
      status_text: `${previous?.result?.status_text ?? '同一份正文已经收过'}`
        + `（同一份正文已由${previous?.source === 'tool' ? '交稿工具' : previous?.source === 'chat'
          ? '聊天收件' : '恢复重送'}入口处理，本次属于重复通知，没有重复提交、也没有覆盖已收稿件。）`};
  }

  function trackReceiptJob(promise) {
    receiptJobs.add(promise);
    void promise.then(() => receiptJobs.delete(promise), () => receiptJobs.delete(promise));
    return promise;
  }

  function persistReceipt(record) {
    const key = receiptKey(record.run_id, record.task_id);
    const previous = receiptChains.get(key) ?? Promise.resolve();
    // 执行时再取内存里的最新状态，前一次写盘慢也不会把更早的状态落到文件里。
    const run = previous.then(async () => {
      const latest = receipts.get(key);
      if (!latest) return;
      await writeAtomic(receiptFile(latest.run_id, latest.task_id), JSON.stringify(latest));
    });
    const quiet = run.catch(() => {});
    receiptChains.set(key, quiet);
    void quiet.then(() => { if (receiptChains.get(key) === quiet) receiptChains.delete(key); });
    return trackReceiptJob(run.catch(cause => {
      record.persist_error = failureCode(cause);
      appendReceiptLog({run: runShortCode(record), task: receiptShortCode(record),
        step: 'persist_receipt', digest_length: record.digest_length ?? 0,
        reason_code: 'SPOOL_WRITE_FAILED'});
      throw cause;
    }));
  }

  /** 重启后读取上次收件进度：只恢复“上次走到哪一步”，接收者一律清空，不能宣称正在收件。 */
  async function ensureReceipts() {
    if (receiptsLoaded) return;
    if (receiptsLoading) return receiptsLoading;
    receiptsLoading = (async () => {
      for (const name of await readdir(spool).catch(cause => {
        appendReceiptLog({step: 'list_spool', reason_code: failureCode(cause, 'SPOOL_READ_FAILED')});
        return [];
      })) {
        if (!name.includes(receiptStateFilePattern) || !name.endsWith('.json')) continue;
        try {
          const record = JSON.parse(await readFile(join(spool, name), 'utf8'));
          if (!record?.run_id || !record?.task_id) continue;
          const keepState = ['received', 'received_missing_receipt', 'held'].includes(record.state);
          const restored = {...record, receiver_active: false, receiver: null, restarted: true,
            ...(keepState ? {} : {
              reason_code: ['saved', 'staged'].includes(record.state) ? 'PLUGIN_RESTART_SAVED' : 'PLUGIN_RESTART',
              reason: '插件已重启：收件进度保留，但当前没有确认的活跃接收者，正文交回聊天不会被收取',
            }),
            updated_at: new Date().toISOString()};
          restored.label = receiptStateLabel(restored.state);
          receipts.set(receiptKey(record.run_id, record.task_id), restored);
          appendReceiptLog({run: runShortCode(restored), task: receiptShortCode(restored),
            step: 'restore_receipt', digest_length: restored.digest_length ?? 0,
            reason_code: restored.reason_code ?? 'RESTORED'});
        } catch (cause) {
          appendReceiptLog({step: 'load_receipt', reason_code: failureCode(cause)});
        }
      }
      receiptsLoaded = true;
    })();
    try {
      await receiptsLoading;
    } finally {
      receiptsLoading = null;
    }
  }

  function receiptFor(runId, taskId) {
    return receipts.get(receiptKey(runId, taskId)) ?? null;
  }

  /**
   * 更新一条收件进度并落盘；身份、版本、代次、宿主回合和摘要只在有值时覆盖。
   * 当前错误与历史分开：失败/退稿/待确认写当前错误并保留首个可修错误；正式收稿后清空当前错误，
   * 旧错误留在 error_history。迟到的解析失败或状态说明不能覆盖已有退稿原因。
   */
  function updateReceipt({runId, taskId, binding, task, conversation, author, delivery, turn, state,
    reasonCode, reason, digest, digestLength, step, receiptId, source, candidateType, rawFingerprint,
    normalizedFingerprint, resendReason, firstError, extra = {}, preserveError = false, operation,
    deliveryId, supervisorExit, recoveryTrigger}) {
    if (!runId || !taskId) return null;
    const key = receiptKey(runId, taskId);
    const previous = receipts.get(key) ?? {};
    const now = new Date().toISOString();
    // 迟到的低阶段写入不能把已收稿或已核对状态改回去：保留原状态与原因，只合并其余事实。
    const downgraded = Boolean(state && previous.state && receiptStateIsDowngrade(previous.state, state));
    // 已有明确退稿原因时，后续因状态说明/解析失败产生的写入不能覆盖根因，只作为被忽略的尝试留痕。
    const parseAfterRejection = Boolean(previous.state === 'rejected' && !firstError
      && ['failed', 'isolated', 'rejected'].includes(state)
      && ['PARSE_FAILED', 'RECEIPT_INCOMPLETE', 'HOST_EVENT_FAILED', 'UNKNOWN'].includes(reasonCode));
    const ignored = downgraded || preserveError || parseAfterRejection;
    const effectiveState = ignored ? undefined : state;
    const finalState = effectiveState ?? previous.state;
    const terminal = ['received', 'received_missing_receipt', 'held'].includes(finalState);
    const errorState = !ignored && ['rejected', 'failed', 'isolated', 'awaiting_confirmation'].includes(effectiveState);
    // 当前错误：只在真正处于受阻状态时写入；收到正式回执后清空。首个可修错误来自本次或此前退稿。
    const priorError = previous.current_error
      ?? (previous.state === 'rejected'
        ? {reason_code: previous.reason_code, reason: previous.reason,
          ...(previous.first_error ? {first_error: previous.first_error} : {}),
          at: previous.updated_at ?? null, step: previous.step ?? null}
        : null);
    const errorHistory = Array.isArray(previous.error_history) ? [...previous.error_history] : [];
    let currentError = previous.current_error;
    let first = firstError ?? previous.first_error ?? null;
    if (errorState) {
      const nextError = {reason_code: reasonCode ?? previous.reason_code ?? null,
        reason: reason ?? previous.reason ?? null,
        ...(first ? {first_error: first} : {}),
        at: now, step: step ?? null, source: source ?? null};
      const changed = previous.current_error && (previous.current_error.reason_code !== nextError.reason_code
        || previous.current_error.reason !== nextError.reason
        || previous.current_error.first_error?.field !== nextError.first_error?.field);
      if (changed) errorHistory.push(previous.current_error);
      currentError = nextError;
    } else if (ignored && parseAfterRejection) {
      errorHistory.push({ignored_state: state, ignored_reason_code: reasonCode ?? null,
        ignored_at: now, step: step ?? null, source: source ?? null,
        preserved_reason_code: previous.reason_code ?? null});
      currentError = previous.current_error ?? priorError;
      first = previous.first_error ?? first;
    } else if (terminal && !ignored) {
      if (previous.current_error) errorHistory.push(previous.current_error);
      else if (previous.state === 'rejected' && previous.reason_code) {
        errorHistory.push({reason_code: previous.reason_code, reason: previous.reason,
          ...(previous.first_error ? {first_error: previous.first_error} : {}),
          at: previous.updated_at ?? null});
      }
      currentError = undefined;
      first = undefined;
    }
    // 按一次交付归并事件：同一任务/输入修订/代次/内容指纹只登记一个交付编号，状态说明不占用编号。
    const resolvedDeliveryId = deliveryId ?? (digest && !ignored
      ? deliveryIdFor({runId, taskId, digest, rawFingerprint, inputRevision:
        binding?.input_revision ?? taskInputRevision(task) ?? previous.input_revision,
      generation: binding?.dispatch_generation ?? binding?.takeover_generation
        ?? binding?.writer_generation ?? previous.takeover_generation})
      : previous.delivery_id);
    const deliveries = Array.isArray(previous.deliveries) ? [...previous.deliveries] : [];
    if (resolvedDeliveryId && !deliveries.some(item => item.delivery_id === resolvedDeliveryId)) {
      deliveries.push({delivery_id: resolvedDeliveryId,
        fingerprint: normalizedFingerprint ?? digest ?? previous.normalized_fingerprint ?? null,
        raw_fingerprint: rawFingerprint ?? previous.raw_fingerprint ?? null,
        input_revision: binding?.input_revision ?? previous.input_revision ?? null,
        source: source ?? previous.message_source ?? null, first_at: now});
    }
    const record = {...previous,
      run_id: runId, task_id: taskId,
      ...(binding?.run_code ?? previous.run_code ? {run_code: binding?.run_code ?? previous.run_code} : {}),
      ...(binding?.task_short_id ?? binding?.task_code ?? previous.task_code
        ? {task_code: binding?.task_short_id ?? binding?.task_code ?? previous.task_code} : {}),
      ...(binding?.conversation ?? conversation ?? previous.conversation
        ? {conversation: binding?.conversation ?? conversation ?? previous.conversation} : {}),
      ...(author ?? binding?.author ?? previous.author ? {author: author ?? binding?.author ?? previous.author} : {}),
      ...(delivery ?? previous.delivery_mode ? {delivery_mode: delivery ?? previous.delivery_mode} : {}),
      ...(binding?.writer_generation !== undefined ? {writer_generation: binding.writer_generation}
        : previous.writer_generation !== undefined ? {writer_generation: previous.writer_generation} : {}),
      ...(binding?.takeover_generation !== undefined ? {takeover_generation: binding.takeover_generation}
        : previous.takeover_generation !== undefined ? {takeover_generation: previous.takeover_generation} : {}),
      ...(binding?.input_revision !== undefined ? {input_revision: binding.input_revision}
        : task ? {input_revision: taskInputRevision(task)}
        : previous.input_revision !== undefined ? {input_revision: previous.input_revision} : {}),
      ...(turn ? {host_turn: turn, receiver_active: true} : {}),
      ...(effectiveState ? {state: effectiveState, label: receiptStateLabel(effectiveState)} : {}),
      ...(ignored ? {ignored_state: state, ignored_reason_code: reasonCode ?? null, ignored_at: now} : {}),
      ...(!ignored && reasonCode ? {reason_code: reasonCode} : {}),
      ...(!ignored && reason ? {reason} : {}),
      ...(digest && !ignored ? {digest} : {}),
      ...(digestLength !== undefined && !ignored ? {digest_length: digestLength} : {}),
      ...(receiptId && !ignored ? {receipt_id: receiptId} : {}),
      ...(source && !ignored ? {message_source: source} : {}),
      ...(candidateType && !ignored ? {candidate_type: candidateType} : {}),
      ...(rawFingerprint && !ignored ? {raw_fingerprint: rawFingerprint} : {}),
      ...(normalizedFingerprint && !ignored ? {normalized_fingerprint: normalizedFingerprint} : {}),
      ...(resendReason && !ignored ? {resend_reason: resendReason} : {}),
      ...(resolvedDeliveryId ? {delivery_id: resolvedDeliveryId} : {}),
      deliveries,
      ...(first ? {first_error: first} : {}),
      ...(currentError ? {current_error: currentError} : {}),
      error_history: errorHistory.slice(-10),
      ...(previous.created_at ? {} : {created_at: now}),
      ...extra,
      updated_at: now,
    };
    // 本次写入以本次交付为准：没有带候选类型/指纹时清掉上一份候选的旧值，
    // 避免正确收稿或新退稿记录混入旧候选类型、旧指纹或上一次交付的回合信息。
    if (!ignored) {
      if (!rawFingerprint) delete record.raw_fingerprint;
      if (!normalizedFingerprint) delete record.normalized_fingerprint;
      if (!candidateType) delete record.candidate_type;
      if (!resendReason) delete record.resend_reason;
    }
    const effectiveAuthor = author ?? binding?.author ?? previous.author;
    const authorChanged = Boolean(previous.author && effectiveAuthor
      && !sameIdentifier(previous.author, effectiveAuthor));
    const turnAuthorChanged = Boolean(previous.host_turn?.session && effectiveAuthor
      && !sameIdentifier(previous.host_turn.session, effectiveAuthor));
    // 收稿后保留同一作者的回合来源便于核对；只有换作者或重新登记接收者时才清掉旧回合，
    // 避免新作者的回执继续显示上一作者的回合。接收标记在终态一律清除。
    if (step === 'register_receiver' || authorChanged || turnAuthorChanged) {
      delete record.host_turn;
      delete record.turn_token;
    }
    if (terminal || step === 'register_receiver' || authorChanged) delete record.receiver_active;
    if (!currentError) {
      delete record.current_error;
      delete record.first_error;
    }
    record.label = receiptStateLabel(record.state);
    receipts.set(key, record);
    persistReceipt(record).catch(cause => {
      record.persist_error = failureCode(cause);
    });
    appendReceiptLog({run: runShortCode(record), task: receiptShortCode(record),
      turn: turn?.index ?? record.host_turn?.index ?? null, step: step ?? 'receipt',
      operation: operation ?? step ?? 'receipt',
      delivery_id: resolvedDeliveryId ?? null,
      digest_length: record.digest_length ?? 0,
      reason_code: record.reason_code ?? record.state ?? 'RECEIPT',
      response_reason: reasonCode ?? null,
      first_error_field: first?.field ?? null, first_error_reason: first?.reason ?? null,
      source: source ?? record.message_source ?? null, candidate_type: candidateType ?? record.candidate_type ?? null,
      raw_fingerprint: rawFingerprint ?? record.raw_fingerprint ?? null,
      normalized_fingerprint: normalizedFingerprint ?? record.normalized_fingerprint ?? null,
      resend_reason: resendReason ?? record.resend_reason ?? null,
      ...(supervisorExit ? {supervisor_exit: supervisorExit} : {}),
      ...(recoveryTrigger ? {recovery_trigger: recoveryTrigger} : {}),
      result: record.state, receipt: record.receipt_id ?? null});
    // 自动续写后的正式收稿只记一次“续写后成功”结论，不另占一次交付或正文计数。
    if (!ignored && ['received', 'received_missing_receipt'].includes(record.state)) {
      const outputState = outputLimitContinuations.get(key);
      if (outputState?.count > 0 && !outputState.recovered_logged) {
        outputState.recovered_logged = true;
        appendReceiptLog({run: runShortCode(record), task: receiptShortCode(record),
          turn: turn?.index ?? record.host_turn?.index ?? null, step: 'output_limit_success',
          operation: 'output_limit', reason_code: 'OUTPUT_LIMIT_RECOVERED',
          continuation_count: outputState.count, send_result: 'not_needed',
          result: 'received', counts_as_delivery: false});
      }
    }
    // 正式收稿本身是核对恢复范围的时机：监督可能已退出或本轮还有待推进任务，由独立恢复通道继续核对。
    if (!ignored && receiptId && effectiveState === 'received') {
      const active = watcherFor(runId, conversation);
      if (active?.dispatch_facts) {
        active.dispatch_facts = active.dispatch_facts.filter(fact => !sameIdentifier(fact.task_id, taskId));
      }
      const target = author ?? binding?.author ?? conversation ?? record.conversation;
      if (target) scheduleRecoveryForAgent(liveAgent(target) ?? {id: target},
        {trigger: 'formal_receipt', runId});
    }
    return record;
  }

  /** 当前活跃接收者只认内存里正在等待本次回合完成的记录；恢复出的绑定一律不算。 */
  function activeReceiver(runId, taskId) {
    for (const set of sessionPendings.values()) {
      for (const pending of set) {
        if (!pending || pending.receiving === false) continue;
        if (!sameIdentifier(pending.runId, runId) || !sameIdentifier(pending.taskId, taskId)) continue;
        return pending;
      }
    }
    return null;
  }

  /** 宿主是否具备在聊天里接收最终回答的能力（事件监听）；缺失时只能走正式补交。 */
  function hostCanListen() {
    return typeof ctx.on === 'function';
  }

  /**
   * 收件状态视图：区分未收到正文、已保存未提交、校验拒绝、等待确认、
   * 平台已收稿但本地缺回执；只有确认活跃接收者且对应本次回合时才提示聊天交回正文。
   */
  async function receiptStatusView({runId, taskId, binding, delivery, task, document = false}) {
    await ensureReceipts();
    let record = receiptFor(runId, taskId);
    const receiver = activeReceiver(runId, taskId);
    const chatDelivery = Boolean(receiver && hostCanListen());
    if (!record && binding) {
      record = updateReceipt({runId, taskId, binding, task, delivery: delivery ?? binding.delivery_mode,
        state: 'binding_only', reasonCode: 'BINDING_ONLY',
        reason: '当前只有派工绑定，没有确认的活跃接收者；正文交回聊天不会被收取',
        step: 'binding_only'});
    }
    const state = record?.state ?? 'awaiting_body';
    const view = {
      state, label: receiptStateLabel(state),
      receiver_active: chatDelivery,
      ...(receiver?.turn ? {host_turn: receiver.turn, turn_token: receiver.turnToken} : {}),
      ...(record?.reason_code ? {reason_code: record.reason_code} : {}),
      ...(record?.reason ? {reason: record.reason} : {}),
      ...(record?.receipt_id ? {receipt_id: record.receipt_id} : {}),
      ...(record?.digest_length !== undefined ? {digest_length: record.digest_length} : {}),
    };
    if (document) {
      view.chat_delivery = chatDelivery;
      view.formal_submit = true;
      view.next_action = chatDelivery
        ? '把完整结构化正文作为最终回答交回当前聊天，由插件在本回合收取并正式收稿'
        : '用本工具的正式补交模式（formal_submit=true）按同一任务提交完整正文；'
          + `当前没有确认的活跃接收者${record?.reason_code ? `（原因码 ${record.reason_code}）` : ''}，直接交回聊天不会被收取`;
    }
    return view;
  }

  /** 文稿交付提示：有活跃接收者才提示聊天交回；没有时明确未收稿并给正式补交入口。 */
  function receiptNote(receipt, {document = false} = {}) {
    if (!document) return null;
    if (receipt?.receiver_active) {
      return '本次仅预检，未收稿；插件正在本任务的宿主回合（第 '
        + `${receipt.host_turn ?? 1} 回合）等待最终回答，请把完整结构化正文作为最终回答交回聊天，`
        + '由插件收取后再正式收稿。';
    }
    return '本次仅预检，未收稿；没有确认到本任务的活跃接收者'
      + `${receipt?.reason_code ? `（原因码 ${receipt.reason_code}）` : ''}，现在把正文交回聊天不会被收取。`
      + '请用本工具的正式补交模式（formal_submit=true）按同一任务提交完整正文，'
      + '插件会直接预检、正式收稿并取得回执；仅预检和仅暂存都不会占用回执。';
  }

  function attachReceipt(view, record) {
    if (!view || !record) return view;
    return {...view,
      receipt_state: record.state,
      receipt_label: receiptStateLabel(record.state),
      ...(record.reason_code ? {receipt_reason_code: record.reason_code} : {}),
      ...(record.reason ? {receipt_reason: record.reason} : {}),
      ...(record.digest ? {content_digest: record.digest} : {})};
  }

  /** 构建文稿交付信封：自动收件与正式补交共用同一份绑定、版本、快照和停止边界。 */
  function documentEnvelope({runId, taskId, agent, binding, conversation, task, snapshot, correctionId}) {
    const envelope = {...(snapshot ?? {}),
      ...(correctionId ? {correction_id: correctionId} : {}),
      ...(isRecoverOnly(runId, binding?.run_id, binding?.run_code) ? {stop_after_release: true} : {}),
      ...(binding ? {dispatch_binding: binding} : {}),
      conversation: conversation ?? binding?.conversation ?? agent?.id,
      task_id: taskId, agent};
    const meta = bindingMeta(binding, {author: binding?.author ?? agent, delivery_mode: 'document',
      input_revision: binding?.input_revision ?? taskInputRevision(task),
      ...(binding?.dispatcher ? {dispatcher: binding.dispatcher} : {}),
      platform_bound: binding?.source === 'platform'});
    return {envelope, meta};
  }

  /** 非正文候选的隔离件：原件按 .json.isolated 留痕，不进入可重送队列。 */
  async function saveIsolatedCandidate(runId, taskId, candidate, meta, detail) {
    const hash = createHash('sha256').update(String(candidate)).digest('hex');
    const file = join(spool, `${runId}-receipt-${taskId}-raw-${hash}.json.isolated`);
    const record = {kind: 'raw-delivery', candidate, task_id: taskId, run_id: runId,
      digest: hash, isolated: detail, created_at: new Date().toISOString(), ...meta};
    try {
      return await writeAtomic(file, JSON.stringify(record));
    } catch (cause) {
      appendReceiptLog({run: runId, task: taskId, step: 'isolate_candidate',
        reason_code: failureCode(cause, 'SPOOL_WRITE_FAILED')});
      return null;
    }
  }

  /**
   * 可信回合或正式补交收到候选后的第一步：先分类、再按同版本失败记录拦截，最后才原样保存正文。
   * 顶层回执、工具状态、纯提示文字和派工范围不符的正文不登记为可交正文，原件只留在隔离记录。
   */
  async function prepareDocumentDelivery({runId, taskId, agent, candidate, binding, conversation,
    task, snapshot, correctionId, source = 'chat'}) {
    const {envelope, meta} = documentEnvelope({runId, taskId, agent, binding, conversation, task,
      snapshot, correctionId});
    const context = deliveryContext(task, binding);
    const refs = [taskId, task?.task_id, task?.task_code, binding?.task_id, binding?.task_short_id,
      binding?.task_code, task?.task_short_id].filter(value => typeof value === 'string' && value);
    let parsedValue = null;
    let parseError = null;
    try {
      parsedValue = documentResult(String(candidate));
    } catch (cause) {
      parseError = cause;
    }
    const classification = classifyDeliveryCandidate({candidate, parsedValue, taskId, taskRefs: refs,
      context});
    const digest = contentDigest(candidate);
    const length = contentLength(candidate);
    const inputRevision = binding?.input_revision ?? taskInputRevision(task);
    const rawFingerprint = createHash('sha256').update(String(candidate)).digest('hex');
    const dispatchGeneration = binding?.dispatch_generation ?? binding?.takeover_generation
      ?? binding?.writer_generation;
    // 只有正文候选占用交付编号；状态说明、提示文字、回执等不产生候选，也不计入交付数。
    const deliveryId = classification.kind === 'body'
      ? deliveryIdFor({runId, taskId, digest, rawFingerprint, inputRevision,
        generation: dispatchGeneration}) : null;
    const enrichedMeta = {...meta, source, candidate_type: classification.kind,
      delivery_channel: deliveryChannelFor(source),
      ...(deliveryId ? {delivery_id: deliveryId} : {}),
      ...(binding?.submit_action?.mode ? {required_delivery: binding.submit_action.mode} : {}),
      ...(context.stage ? {production_stage: context.stage} : {}),
      ...(context.phase ? {phase: context.phase} : {}),
      dispatch_scope: {...(binding?.dispatch_scope ?? {}), ...deliveryScopeSnapshot(task)},
      ...(dispatchGeneration !== undefined ? {dispatch_generation: dispatchGeneration} : {}),
      ...(binding?.dispatch_sequence !== undefined ? {dispatch_sequence: binding.dispatch_sequence} : {}),
      input_revision: inputRevision, raw_fingerprint: rawFingerprint, normalized_fingerprint: digest};
    const logBase = {run: runId, task: taskId, ...(binding?.task_short_id ?? task?.task_code
      ? {task_code: binding?.task_short_id ?? task?.task_code} : {}),
      ...(binding?.run_code ?? task?.run_code ? {run_code: binding?.run_code ?? task?.run_code} : {}),
      dispatch_generation: dispatchGeneration ?? null,
      ...(deliveryId ? {delivery_id: deliveryId} : {}),
      ...(classification.kind === 'status_note' ? {counts_as_delivery: false} : {}),
      input_revision: inputRevision ?? null, source, length,
      raw_fingerprint: rawFingerprint, normalized_fingerprint: digest};
    const blocked = async (code, reason, {state = 'isolated', candidateType = classification.kind,
      receipt = null, needsHuman = false, nextAction} = {}) => {
      const detail = {reason_code: code, reason, at: new Date().toISOString(),
        candidate_type: candidateType, ...(receipt ? {receipt} : {}),
        ...(nextAction ? {next_action: nextAction} : {})};
      const taskCode = binding?.task_short_id ?? task?.task_code ?? taskId;
      const message = `${code}：${reason}`;
      const error = new Error(message);
      error.code = code;
      error.details = {...detail, ...(needsHuman ? {needs_human: true} : {})};
      error.rejected = true;
      // 分类拦截不是交稿失败：不改变任务状态、不登记失败，只等作者补交正确正文。
      error.notBody = true;
      // 分类结果在登记正文前拦截：原件只进隔离记录，正文登记次数为零。
      await saveIsolatedCandidate(runId, taskId, candidate, enrichedMeta, detail);
      updateReceipt({runId, taskId, binding, task, conversation, author: binding?.author ?? agent,
        delivery: 'document', state, reasonCode: code, reason,
        digest, digestLength: length, step: 'classify_candidate',
        source, candidateType: candidateType, rawFingerprint, normalizedFingerprint: digest,
        receiptId: receipt?.receipt_id, extra: {candidate_type: candidateType,
          ...(needsHuman ? {needs_human: true} : {}), task_code: taskCode}});
      appendReceiptLog({...logBase, step: 'classify_candidate', candidate_type: candidateType,
        result: state, reason_code: code, receipt: receipt?.receipt_id ?? null});
      throw error;
    };
    if (classification.kind === 'receipt') {
      const receipt = classification.receipt;
      if (classification.same_task) {
        await blocked('RECEIPT_AS_BODY',
          `收到的是本任务的成功回执（回执号 ${receipt.receipt_id || '未提供'}），回执只用于核对任务归属，`
          + '不是正文，本次没有登记正文。需要确认是否已收稿请按回执回读核对；正文请重新交完整结构化内容。',
          {receipt});
      }
      await blocked('CROSS_TASK_RECEIPT',
        `收到的是另一项任务的成功回执（回执号 ${receipt.receipt_id || '未提供'}，`
        + `回执所属任务 ${receipt.task_ref || '未提供'}）：当前任务 ${refs[0]}，回执所属任务 `
        + `${receipt.task_ref || '未提供'}。本次没有把回执登记成当前任务正文；请让原作者按当前任务补交完整正文，`
        + '并用回执回读核对原任务是否已收稿，不要用上一场的回执充当本场正文。',
        {receipt});
    }
    if (classification.kind === 'tool_status') {
      await blocked('TOOL_STATUS_NOT_BODY', '收到的是交稿工具的状态或预检结果，不是正文；本次没有登记正文。'
        + '请把完整结构化正文作为最终回答交回，或改用正式补交。');
    }
    if (classification.kind === 'status_note') {
      // 工具交稿后的聊天摘要（如“正式提交已按定稿原样……”）只作状态说明留档：
      // 不登记正文、不产生新候选、不进入解析；已有退稿原因或已收稿事实保留为当前事实。
      await ensureReceipts();
      const prior = receiptFor(runId, taskId);
      const keptError = prior?.current_error ?? (prior?.state === 'rejected' ? {
        reason_code: prior.reason_code, reason: prior.reason, first_error: prior.first_error,
      } : null);
      const detail = {reason_code: 'STATUS_NOTE_NOT_BODY',
        reason: '收到的是交稿工具之后的聊天摘要/状态说明，不是正文；未产生新候选，也未进入正文解析',
        at: new Date().toISOString(), candidate_type: 'status_note',
        ...(prior?.state ? {receipt_state: prior.state} : {}),
        ...(keptError ? {kept_current_error: keptError} : {})};
      await saveIsolatedCandidate(runId, taskId, candidate, enrichedMeta, detail);
      appendReceiptLog({...logBase, step: 'status_note_ignored', candidate_type: 'status_note',
        result: 'not_body', reason_code: 'STATUS_NOTE_NOT_BODY', counts_as_delivery: false,
        ...(prior?.reason_code ? {kept_reason_code: prior.reason_code} : {}),
        ...(prior?.state ? {kept_state: prior.state} : {})});
      const error = new Error('STATUS_NOTE_NOT_BODY：收到的是交稿工具之后的聊天摘要/状态说明，不是正文；'
        + '本次没有登记为新候选，也没有覆盖此前的退稿原因。请按退稿信息修改后交完整正文。');
      error.code = 'STATUS_NOTE_NOT_BODY';
      error.rejected = true;
      // 分类拦截不是交稿失败：不改变任务状态，不把“解析失败”写成当前阻塞原因。
      error.notBody = true;
      error.statusNote = true;
      error.details = detail;
      throw error;
    }
    if (classification.kind === 'prompt_text') {
      await blocked('PROMPT_TEXT_NOT_BODY', '收到的是提示或状态文字，没有可核对的结构化正文；本次没有登记正文。'
        + '请交完整结构化正文，不要用“已完成/请查收”一类文字代替。');
    }
    if (classification.problem) {
      const problem = classification.problem;
      await blocked(problem.reason_code, problem.reason, {state: problem.needs_human
        ? 'awaiting_confirmation' : 'isolated', needsHuman: Boolean(problem.needs_human),
      nextAction: problem.needs_human
        ? '请由当前责任人核对正文来源和所属场次后再交；核对前不自动提交' : undefined});
    }
    const rejection = await priorRejection(runId, taskId, {digest, inputRevision});
    if (rejection) {
      updateReceipt({runId, taskId, binding, task, conversation, author: binding?.author ?? agent,
        delivery: 'document', state: 'rejected', reasonCode: rejection.reason_code ?? 'REJECTED',
        reason: `同版本同内容此前已被明确拒绝：${rejection.message ?? ''}`,
        digest, digestLength: length, step: 'prior_rejection', source,
        candidateType: 'body', rawFingerprint, normalizedFingerprint: digest});
      const error = priorRejectionError(rejection);
      error.details = {...(error.details ?? {}), retryable: false, already_rejected: true,
        next_action: '改稿后可以立即重交；输入修订或校验规则版本变化时允许重新核验'};
      throw error;
    }
    const raw = await saveRawDelivery(runId, envelope, candidate, {...enrichedMeta, digest});
    appendReceiptLog({...logBase, step: 'candidate_classified', candidate_type: 'body',
      reason_code: 'BODY', result: 'body'});
    return {raw, envelope, meta: enrichedMeta, digest, length, parsed: parsedValue, parseError,
      classification, context, source, inputRevision, rawFingerprint};
  }

  /**
   * 正式回执回读：响应丢失或结果未知时先查平台已有回执，并核对“是不是本次这份稿”。
   * 同稿只能由平台按原始与规范化结果判定：先按平台原始指纹、旧版内容摘要快速比对，
   * 再调只读预检取同一口径；无法确认时返回 unknown，调用方必须保留原文，不能只凭任务号显示已收稿。
   */
  function platformReceiptDigest(receipt) {
    for (const key of ['content_digest', 'result_digest', 'digest', 'content_sha256']) {
      const value = receipt?.[key];
      if (typeof value === 'string' && value) return value;
    }
    return null;
  }

  async function readbackSubmission(runId, taskId, conversation, submission, signal,
    {localDigest, localDigests = []} = {}) {
    let snapshot;
    try {
      snapshot = await request(`director-run/${runId}/snapshot`,
        {conversation, dispatcher: conversation, task_id: taskId}, signal);
    } catch (cause) {
      return {unknown: true, reason: failureReason(cause), code: failureCode(cause)};
    }
    const receipts = Array.isArray(snapshot?.receipts) ? snapshot.receipts : [];
    const receipt = receipts.find(item => sameIdentifier(item?.task_id, taskId)
      || sameIdentifier(item?.task_code, taskId)) ?? null;
    if (!receipt) return {none: true};
    // 平台回执的原始内容指纹与本次提交同口径（键排序、无空格），一致即可认定同稿。
    const rawFingerprint = platformRawFingerprint(submission?.result);
    if (receipt.fingerprint && rawFingerprint && receipt.fingerprint === rawFingerprint) {
      return {receipt, same: true, matched_by: 'raw', verdict: {same_content: true, content_match: 'same',
        matched_by: 'raw', submitted_fingerprint: rawFingerprint, received_fingerprint: receipt.fingerprint}};
    }
    // 旧版回执只带内容摘要（与插件本地摘要同口径）时按摘要比对；不同实现不能冒充同稿。
    const legacyDigest = platformReceiptDigest(receipt);
    const digests = [localDigest, ...localDigests].filter(Boolean);
    if (legacyDigest && digests.includes(legacyDigest)) {
      return {receipt, same: true, matched_by: 'digest', verdict: {same_content: true,
        content_match: 'same', matched_by: 'digest'}};
    }
    // 原始内容不同或回执没有指纹：是否同一份内容交给平台按规范化结果判定（只读预检，不写回执）。
    try {
      const checked = await precheck(runId, submission, signal);
      const verdict = contentVerdict(checked);
      if (verdict.same) return {receipt: checked?.receipt ?? receipt, same: true,
        matched_by: verdict.matchedBy ?? 'normalized', verdict: checked};
      if (verdict.different) return {receipt, same: false, verdict: checked};
      return {receipt, unknown: true, reason: '平台已收稿，但本次正文是否同一份无法确认'};
    } catch (cause) {
      const extra = {...(cause?.details ?? {}), ...(cause?.extra ?? {})};
      const verdict = contentVerdict(extra);
      if (verdict.same) return {receipt: extra.receipt ?? receipt, same: true,
        matched_by: verdict.matchedBy ?? 'normalized', verdict: extra};
      if (verdict.different) return {receipt, same: false, verdict: extra};
      return {receipt, unknown: true, reason: failureReason(cause), code: failureCode(cause)};
    }
  }

  /**
   * 两个收件入口（聊天收件、formal_submit 正式补交）共用同一交付判定：
   * 同一份交付只产生一次有效提交；不同正文同时到达时保留旧记录并列出两侧来源和差异。
   */
  async function deliverDocumentDelivery({runId, taskId, agent, candidate, prepared, signal, source}) {
    const saved = prepared;
    const deliverySource = source ?? saved?.source ?? 'chat';
    const digest = saved?.digest ?? contentDigest(candidate);
    const inputRevision = saved?.inputRevision ?? saved?.meta?.input_revision;
    const generation = saved?.meta?.dispatch_generation;
    const key = deliveryClaimKey({runId, taskId, digest, inputRevision, generation, delivery: 'document'});
    const sameKey = completedDeliveries.get(key);
    if (sameKey) {
      await unlink(saved?.raw).catch(() => {});
      return duplicateDeliveryView(sameKey, deliverySource);
    }
    const inflight = inflightDeliveries.get(key);
    if (inflight) {
      await unlink(saved?.raw).catch(() => {});
      return inflight;
    }
    const scope = claimTaskKey({runId, taskId});
    // 两入口中一侧缺少派工代次时仍要认得出是同一份交付：按任务 + 内容 + 输入修订兜底，
    // 代次两侧都明确时才要求一致，避免同一份稿被两个入口各提交一次。
    for (const [claimKey, value] of [...completedDeliveries.entries(),
      ...inflightDeliveries.entries()]) {
      if (!claimKey.startsWith(`${scope}:`) || claimKey === key) continue;
      const item = value?.claim ?? {};
      if (item.digest !== digest) continue;
      if ((item.inputRevision ?? null) !== (inputRevision ?? null)) continue;
      const bothKnown = item.generation !== undefined && item.generation !== null
        && generation !== undefined && generation !== null;
      if (bothKnown && item.generation !== generation) continue;
      await unlink(saved?.raw).catch(() => {});
      return completedDeliveries.has(claimKey) ? duplicateDeliveryView(value, deliverySource)
        : value;
    }
    const contenders = [
      ...[...completedDeliveries.entries()].filter(([claimKey]) => claimKey.startsWith(`${scope}:`)),
      ...[...inflightDeliveries.entries()].filter(([claimKey]) => claimKey.startsWith(`${scope}:`)),
    ].filter(([claimKey]) => claimKey !== key)
      .map(([claimKey, value]) => ({key: claimKey, ...(value?.claim ?? {})}));
    const conflict = contenders.find(item => item.digest && item.digest !== digest
      && (item.inputRevision ?? null) === (inputRevision ?? null)
      && (item.generation ?? null) === (generation ?? null));
    if (conflict) {
      await rename(saved?.raw, `${saved?.raw}.conflict`).catch(cause => appendReceiptLog({run: runId,
        task: taskId, step: 'keep_conflict', reason_code: failureCode(cause, 'SPOOL_WRITE_FAILED')}));
      const reason = '尚未正式收稿：同一任务已有另一份正文的正式回执或在途提交，原回执保留，不会自动覆盖。'
        + `本次正文（来源 ${deliverySource}，长度 ${saved?.length ?? contentLength(candidate)}，`
        + `规范化指纹 ${String(digest).slice(0, 12)}…）与已到正文（来源 ${conflict.source ?? '未知'}，`
        + `长度 ${conflict.length ?? '未知'}，规范化指纹 ${String(conflict.digest).slice(0, 12)}…）不同；`
        + '两份都已留痕，请由当前责任人核对来源和差异后明确选择保留哪一份。';
      const waiting = updateReceipt({runId, taskId, binding: saved?.envelope?.dispatch_binding,
        author: saved?.envelope?.dispatch_binding?.author ?? agent, delivery: 'document',
        state: 'awaiting_confirmation', reasonCode: 'DIFFERENT_CONTENT', reason,
        digest, digestLength: saved?.length, step: 'concurrent_different', source: deliverySource,
        candidateType: 'body', resendReason: 'CONCURRENT_DIFFERENT'});
      appendReceiptLog({run: runId, task: taskId, step: 'concurrent_different',
        source: deliverySource, candidate_type: 'body', length: saved?.length,
        normalized_fingerprint: digest, first_source: conflict.source,
        resend_reason: 'CONCURRENT_DIFFERENT', result: 'awaiting_confirmation'});
      const error = denialError(reason, {needs_author_confirmation: true, conflict: true,
        current: {source: deliverySource, digest, length: saved?.length},
        candidates: [{source: conflict.source, digest: conflict.digest, length: conflict.length}]});
      error.receiptRecord = waiting;
      throw error;
    }
    const claim = {runId, taskId, digest, inputRevision, generation, length: saved?.length,
      source: deliverySource};
    const running = (async () => {
      try {
        const view = await deliverDocumentDeliveryCore({runId, taskId, agent, candidate,
          prepared: saved, signal, source: deliverySource});
        completedDeliveries.set(key, {...claim, result: view,
          state: view?.receipt_state ?? 'received'});
        return view;
      } catch (cause) {
        // 响应丢失但回读确认已收稿：仍按同一交付记一次成功，后到的重复通知不再提交。
        if (cause?.receiptRecord?.state === 'received' || cause?.receiptView?.receipt_state === 'received') {
          completedDeliveries.set(key, {...claim, result: cause.receiptView ?? {},
            state: 'received'});
        }
        const rejection = cause?.code && cause?.rejected && !cause?.alreadyRejected
          && ['INVALID_ARGUMENT', 'DELIVERY_INCOMPLETE', 'STORYBOARD_SYNC_CONFLICT', 'SCOPE_MISMATCH',
            'VERSION_CONFLICT', 'REVISION_CONFLICT', 'REJECTED'].includes(cause.code)
          ? cause : null;
        if (rejection) {
          await recordRejection(runId, taskId, {digest, inputRevision, length: saved?.length,
            cause: rejection});
        }
        throw cause;
      }
    })();
    inflightDeliveries.set(key, running);
    try {
      return await running;
    } finally {
      inflightDeliveries.delete(key);
    }
  }

  /**
   * 文稿正式收件核心：自动收件与显式正式补交共用同一份归属、授权、版本、校验与问题清单。
   * 顺序：同稿本地回执 → 平台回执回读 → 暂存登记 → 预检 → 正式提交；
   * 每步单独记录收件状态与原因码，暂存/预检绝不显示“已收稿”。
   */
  async function deliverDocumentDeliveryCore({runId, taskId, agent, candidate, prepared, signal, source}) {
    const saved = prepared;
    const binding = saved.envelope?.dispatch_binding ?? null;
    const conversation = saved.envelope?.conversation ?? agent;
    const priorRecord = receiptFor(runId, taskId);
    let file = null;
    const record = updateReceipt({runId, taskId, binding, author: binding?.author ?? agent,
      delivery: 'document', state: 'received_body', reasonCode: 'RAW_SAVED',
      reason: '正文已原样安全留存，摘要已生成，开始核对平台回执',
      digest: saved.digest, digestLength: saved.length, step: 'raw_saved'});
    try {
      const submission = {...saved.envelope, result: documentResult(candidate)};
      // 规范化内容摘要：同稿只收一次、不同稿不覆盖都以它为准。
      const digest = contentDigest(submission.result);
      // 平台要求：预检/暂存/提交都要带实际交付渠道和版本，用于区分哪个入口、哪版插件收的。
      submission.delivery_channel = saved.meta?.delivery_channel
        ?? deliveryChannelFor(source ?? saved.source);
      submission.plugin_version = version;
      submission.check_version = deliveryValidationVersion;
      const requiredDelivery = saved.meta?.required_delivery ?? binding?.required_delivery
        ?? binding?.submit_action?.mode;
      if (requiredDelivery) submission.required_delivery = requiredDelivery;
      if (saved.meta?.resend_reason && platformResendReason(saved.meta.resend_reason)) {
        submission.resend_reason = platformResendReason(saved.meta.resend_reason);
      } else if (priorRecord && ['failed', 'saved', 'staged', 'rejected', 'isolated', 'received_body']
        .includes(priorRecord.state) && priorRecord.digest === digest) {
        // 同一份内容此前已留存但没拿到回执，本次是实时重新捕获，不是旧文件重送。
        submission.resend_reason = 'same_content_recapture';
      }
      const contentMeta = {...saved.meta, digest};
      // 1）同稿只收一次：本地已正式收过同一份稿，直接沿用原回执。
      const previous = receiptFor(runId, taskId);
      if (previous?.state === 'received' && previous.digest === digest) {
        await unlink(saved.raw).catch(cause => appendReceiptLog({run: runId, task: taskId,
          step: 'cleanup_raw', reason_code: failureCode(cause, 'SPOOL_CLEANUP_FAILED')}));
        const receipt = {...(previous.receipt ?? {}), ...(previous.receipt_id ? {receipt_id: previous.receipt_id} : {})};
        return attachReceipt({submission, receipt, reused: true,
          ...receiptView({...receipt, reused: true}, {document: true, prefilled: true})}, previous);
      }
      // 2）先回读平台已有回执：同稿才沿用；异稿或无法确认都保留原回执与本次原文，不覆盖。
      const readback = await readbackSubmission(runId, taskId, conversation, submission, signal,
        {localDigest: digest});
      if (readback.receipt) {
        if (readback.same) {
          await unlink(saved.raw).catch(cause => appendReceiptLog({run: runId, task: taskId,
            step: 'cleanup_raw', reason_code: failureCode(cause, 'SPOOL_CLEANUP_FAILED')}));
          const received = updateReceipt({runId, taskId, binding, author: binding?.author ?? agent,
            delivery: 'document', state: 'received', reasonCode: 'RECEIPT_REUSED',
            reason: '平台已有同一份内容的正式回执，本次沿用，不重复收稿',
            receiptId: readback.receipt.receipt_id, step: 'readback_reused'});
          return attachReceipt({submission, receipt: {...readback.receipt, reused: true},
            readback: true, content_verdict: readback.verdict,
            ...receiptView({...readback.receipt, reused: true}, {document: true, prefilled: true})},
          received);
        }
        // 已有回执但不同稿或无法确认同稿：保留原回执，新稿作为差异候选，要求明确处理。
        await rename(saved.raw, `${saved.raw}.conflict`).catch(cause => appendReceiptLog({run: runId,
          task: taskId, step: 'keep_conflict', reason_code: failureCode(cause, 'SPOOL_WRITE_FAILED')}));
        const waiting = updateReceipt({runId, taskId, binding, author: binding?.author ?? agent,
          delivery: 'document', state: 'awaiting_confirmation', reasonCode: 'DIFFERENT_CONTENT',
          reason: readback.same === false
            ? '同一任务已有正式回执，本次正文与已收内容不同；原回执保留，新稿留存为差异候选'
            : '同一任务已有正式回执，但无法确认本次正文与已收内容相同；原回执保留，新稿留存待核对',
          digest, digestLength: saved.length, step: 'readback_conflict'});
        return attachReceipt({submission, needs_author_confirmation: true, conflict: true,
          candidates: [readback.receipt], ...(readback.verdict ? {content_verdict: readback.verdict} : {}),
          status_text: `尚未正式收稿：同一任务已有正式回执${readback.receipt.receipt_id
            ? `（原回执 ${readback.receipt.receipt_id}）` : ''}，`
            + (readback.same === false ? '本次正文与已收内容不同' : '本次正文无法确认与已收内容相同')
            + '。平台保留原回执，不会自动覆盖；本次正文已原样留存为差异候选。'
            + '独立审核结论可走旧回执纠正；创作稿请负责人先预览重跑影响，不能改选已签稿。'}, waiting);
      }
      // 3）暂存登记：平台判定去重、隔离或多候选；仅暂存不代表已收稿。
      const staged = stagedView(await stageDraft(runId, submission, contentMeta, signal), {mode: 'active'});
      if (staged?.isolated) {
        await isolateSpoolFile(saved.raw, {reasonCode: staged.isolated.reason_code,
          reason: staged.isolated.reason});
        const rejected = updateReceipt({runId, taskId, binding, author: binding?.author ?? agent,
          delivery: 'document', state: 'rejected', reasonCode: staged.isolated.reason_code,
          reason: staged.isolated.reason, digest, digestLength: saved.length, step: 'stage_isolated'});
        throw Object.assign(denialError(`已隔离，未收稿：${staged.isolated.reason
          ?? staged.isolated.reason_code}`, {isolated: staged.isolated}), {receiptRecord: rejected});
      }
      if (staged?.needs_author_confirmation) {
        await rename(saved.raw, `${saved.raw}.confirming`).catch(cause => appendReceiptLog({run: runId,
          task: taskId, step: 'keep_confirming', reason_code: failureCode(cause, 'SPOOL_WRITE_FAILED')}));
        const waiting = updateReceipt({runId, taskId, binding, author: binding?.author ?? agent,
          delivery: 'document', state: 'awaiting_confirmation', reasonCode: 'MULTIPLE_CANDIDATES',
          reason: '同一任务存在多份不同候选，平台没有自动选择', digest, digestLength: saved.length,
          step: 'stage_confirming'});
        throw Object.assign(denialError('同一任务存在多份不同候选，需要原作者的明确选择后再交，本次没有自动选择',
          {needs_author_confirmation: true, candidates: staged.candidates}), {receiptRecord: waiting});
      }
      if (staged?.received || staged?.reused) {
        await unlink(saved.raw).catch(cause => appendReceiptLog({run: runId, task: taskId,
          step: 'cleanup_raw', reason_code: failureCode(cause, 'SPOOL_CLEANUP_FAILED')}));
        if (binding) await forgetBinding(binding);
        const received = updateReceipt({runId, taskId, binding, author: binding?.author ?? agent,
          delivery: 'document', state: 'received', reasonCode: 'RECEIPT_REUSED',
          reason: '平台暂存登记判定已有正式回执，本次沿用', receiptId: staged.receipt?.receipt_id,
          digest, digestLength: saved.length, step: 'stage_reused'});
        return attachReceipt({submission, receipt: staged.receipt,
          ...receiptView({...(staged.receipt ?? {}), ...(staged.reused ? {reused: true} : {})},
            {document: true, prefilled: true})}, received);
      }
      const stagedRecord = updateReceipt({runId, taskId, binding, author: binding?.author ?? agent,
        delivery: 'document', state: 'staged', reasonCode: 'STAGED',
        reason: '平台已登记暂存稿，尚未正式提交，不算已收稿', digest, digestLength: saved.length,
        step: 'staged'});
      if (staged?.hold) {
        // 平台登记状态无法核对：不显示已收稿，原文留在暂存位置，原因与下一步一起交回。
        throw Object.assign(denialError(`尚未正式收稿：${staged.note}`, {
          receipt_state: 'staged', reason_code: staged.reasonCode}), {receiptRecord: stagedRecord});
      }
      // 4）预检：正式写入前先自动检查本次正文；预检通过后再提交。
      const checked = await precheck(runId, submission, signal);
      if (checked?.received === true && contentVerdict(checked).different !== true) {
        const verdict = contentVerdict(checked);
        await unlink(saved.raw).catch(cause => appendReceiptLog({run: runId, task: taskId,
          step: 'cleanup_raw', reason_code: failureCode(cause, 'SPOOL_CLEANUP_FAILED')}));
        if (binding) await forgetBinding(binding);
        const received = updateReceipt({runId, taskId, binding, author: binding?.author ?? agent,
          delivery: 'document', state: 'received', reasonCode: 'RECEIPT_EXISTS',
          reason: verdict.same ? '平台回复已收的是同一份稿，本次沿用原回执，不重复交付'
            : '平台按原回执回复，本次内容没有作为正式交付检查',
          receiptId: checked.receipt?.receipt_id, digest, digestLength: saved.length, step: 'check_received'});
        return attachReceipt({submission, receipt: checked.receipt ?? null,
          ...(verdict.same ? {same_content: true, matched_by: verdict.matchedBy,
            content_verdict: checked} : {}),
          ...checkedView(checked, {checkOnly: false, document: true, deliveryMode: 'document',
            receipt: await receiptStatusView({runId, taskId, binding, document: true})})}, received);
      }
      if (checked?.precheck_token) submission.precheck_token = checked.precheck_token;
      if (checked?.dispatch_binding) submission.dispatch_binding = checked.dispatch_binding;
      file = await saveSubmission(runId, submission, contentMeta);
      // 5）正式提交并在同一事务里取得回执。
      const receipt = await upload(runId, submission, signal);
      const isolated = currentIsolation(receipt?.isolated);
      if (isolated) {
        await isolateSpoolFile(file, {reasonCode: isolated.reason_code, reason: isolated.reason});
        await unlink(saved.raw).catch(() => {});
        const rejected = updateReceipt({runId, taskId, binding, author: binding?.author ?? agent,
          delivery: 'document', state: 'rejected', reasonCode: isolated.reason_code,
          reason: isolated.reason, digest, digestLength: saved.length, step: 'submit_isolated',
          firstError: firstActionableError(isolated)});
        return attachReceipt({submission, receipt,
          ...receiptView(receipt, {document: true})}, rejected);
      }
      if (receipt?.needs_author_confirmation) {
        await rename(saved.raw, `${saved.raw}.confirming`).catch(cause => appendReceiptLog({run: runId,
          task: taskId, step: 'keep_confirming', reason_code: failureCode(cause, 'SPOOL_WRITE_FAILED')}));
        await unlink(file).catch(() => {});
        const waiting = updateReceipt({runId, taskId, binding, author: binding?.author ?? agent,
          delivery: 'document', state: 'awaiting_confirmation', reasonCode: 'NEEDS_CONFIRMATION',
          reason: '平台要求先确认候选，尚未正式收稿', digest, digestLength: saved.length,
          step: 'submit_confirming'});
        return attachReceipt({submission, receipt, ...receiptView(receipt, {document: true})}, waiting);
      }
      // 叫停期间迟到交稿：平台只保存为待处理内容、没有回执，既不是已收稿也不是失败。
      const held = heldSubmission(receipt);
      if (held) {
        await rename(file, `${file}.held`).catch(() => {});
        await rename(saved.raw, `${saved.raw}.held`).catch(() => {});
        const record = updateReceipt({runId, taskId, binding, author: binding?.author ?? agent,
          delivery: 'document', state: 'held', reasonCode: held.reason_code, reason: held.reason,
          digest, digestLength: saved.length, step: 'submit_held_user_stop'});
        return attachReceipt({submission, receipt, ...heldView(receipt)}, record);
      }
      await unlink(file).catch(() => {});
      await unlink(saved.raw).catch(() => {});
      if (binding) await forgetBinding(binding);
      if (!receipt?.receipt_id) {
        // 平台已确认收稿但没有回执编号：单独状态留痕，等待回读，不重复提交。
        const missing = updateReceipt({runId, taskId, binding, author: binding?.author ?? agent,
          delivery: 'document', state: 'received_missing_receipt', reasonCode: 'RECEIPT_MISSING',
          reason: '平台已确认收稿但没有返回回执编号；按已收稿留痕，先回读核对，不重复提交',
          digest, digestLength: saved.length, step: 'submit_missing_receipt'});
        return attachReceipt({submission, receipt, ...receiptView(receipt, {document: true}),
          status_text: '平台已收稿但本地缺回执：平台已确认收稿，但没有返回回执编号；'
            + '已按已收稿留痕，请用运行一览回读核对，不要重复提交同一份稿。'}, missing);
      }
      const received = updateReceipt({runId, taskId, binding, author: binding?.author ?? agent,
        delivery: 'document', state: 'received', reasonCode: 'RECEIVED',
        reason: '平台已正式收稿并签发回执', receiptId: receipt.receipt_id, digest,
        digestLength: saved.length, step: 'received'});
      const recoveryNote = await retainReceiptSuccessor(receipt, agent);
      return attachReceipt({submission, receipt, ...receiptView(receipt, {document: true, recoveryNote})}, received);
    } catch (cause) {
      const waiting = waitingMaterial(cause);
      const isolated = cause.details?.isolated;
      if (file && (cause.rejected || cause.alreadyReceived || waiting)) {
        await unlink(file).catch(() => {});
      }
      if (cause.details?.needs_author_confirmation) {
        // 多候选或需作者确认：本次没有自动选择，收件状态保持“等待确认”，不能记成校验拒绝。
        cause.receiptRecord = updateReceipt({runId, taskId, binding, author: binding?.author ?? agent,
          delivery: 'document', state: 'awaiting_confirmation', reasonCode: 'MULTIPLE_CANDIDATES',
          reason: cause.message, digest: contentDigest(documentResult(candidate)), step: 'stage_confirming'});
      } else if (cause.alreadyReceived) {
        await rename(saved.raw, `${saved.raw}.conflict`).catch(() => {});
        const waitingRecord = updateReceipt({runId, taskId, binding, author: binding?.author ?? agent,
          delivery: 'document', state: 'awaiting_confirmation', reasonCode: 'DIFFERENT_CONTENT',
          reason: '同一任务已有不同正文的正式回执，本次正文没有写入', step: 'submit_conflict'});
        cause.conflict = true;
        cause.receiptRecord = waitingRecord;
      } else if (isolated && (isolated.retryable === false || isolationCodes.has(isolated.reason_code))
        || cause.code && isolationCodes.has(cause.code)) {
        await isolateSpoolFile(saved.raw, {reasonCode: isolated?.reason_code ?? cause.code,
          reason: isolated?.reason ?? cause.message, receipt: isolated?.receipt});
        cause.receiptRecord = updateReceipt({runId, taskId, binding, author: binding?.author ?? agent,
          delivery: 'document', state: 'rejected', reasonCode: isolated?.reason_code ?? cause.code,
          reason: isolated?.reason ?? cause.message, step: 'submit_isolated',
          firstError: firstActionableError(cause.details ?? isolated)});
      } else if (waiting) {
        updateReceipt({runId, taskId, binding, author: binding?.author ?? agent, delivery: 'document',
          state: 'saved', reasonCode: 'WAITING_MATERIAL', reason: `等待补料：${waiting.join('；')}`,
          step: 'waiting_material'});
      } else if (cause.rejected) {
        await rename(saved.raw, `${saved.raw}.rejected`).catch(() => {});
        cause.receiptRecord = updateReceipt({runId, taskId, binding, author: binding?.author ?? agent,
          delivery: 'document', state: 'rejected', reasonCode: cause.code ?? 'REJECTED',
          reason: cause.message, step: 'submit_rejected',
          firstError: firstActionableError(cause.details ?? cause.extra)});
      } else if (cause instanceof SyntaxError || failureCode(cause) === 'PARSE_FAILED') {
        await rename(saved.raw, `${saved.raw}.parse-failed`).catch(() => {});
        cause.receiptRecord = updateReceipt({runId, taskId, binding, author: binding?.author ?? agent,
          delivery: 'document', state: 'rejected', reasonCode: 'PARSE_FAILED',
          reason: `正文解析失败：${toError(cause).message}`, step: 'parse_failed'});
      } else if (failureCode(cause) === 'NETWORK') {
        // 响应丢失：回读平台并按平台结论核对是否本次这份稿；只有确认同稿才显示已收稿。
        const readback = await readbackSubmission(runId, taskId, conversation,
          {...saved.envelope, result: documentResult(candidate)}, signal,
          {localDigest: contentDigest(documentResult(candidate))});
        if (readback.same) {
          await unlink(saved.raw).catch(() => {});
          if (binding) await forgetBinding(binding);
          const received = updateReceipt({runId, taskId, binding, author: binding?.author ?? agent,
            delivery: 'document', state: 'received', reasonCode: 'RECEIPT_READBACK',
            reason: '提交响应丢失，回读平台确认已有同一份内容的正式回执，本次按回读结果确认',
            receiptId: readback.receipt?.receipt_id, step: 'readback_after_network'});
          cause.receiptRecord = received;
          cause.receiptView = attachReceipt({receipt: {...readback.receipt, readback: true},
            readback: true, content_verdict: readback.verdict,
            ...receiptView({...readback.receipt, reused: true}, {document: true, prefilled: true})}, received);
          throw cause;
        }
        if (readback.receipt) {
          // 平台已有回执，但本次正文不同或无法确认：保留原文为差异候选，不能借旧回执算成功。
          await rename(saved.raw, `${saved.raw}.${readback.same === false ? 'conflict' : 'unverified'}`)
            .catch(() => {});
          const waitingRecord = updateReceipt({runId, taskId, binding, author: binding?.author ?? agent,
            delivery: 'document', state: 'awaiting_confirmation',
            reasonCode: readback.same === false ? 'DIFFERENT_CONTENT' : 'RECEIPT_UNVERIFIED',
            reason: readback.same === false
              ? '提交结果未知，回读发现该任务已有另一份内容的正式回执；原回执保留，本次正文留存为差异候选'
              : '提交结果未知，回读发现该任务已有正式回执但无法确认是否本次这份；原文保留待核对',
            digest: contentDigest(documentResult(candidate)), step: 'readback_mismatch'});
          cause.receiptRecord = waitingRecord;
          throw cause;
        }
        cause.receiptRecord = updateReceipt({runId, taskId, binding, author: binding?.author ?? agent,
          delivery: 'document', state: 'saved', reasonCode: 'NETWORK',
          reason: readback.unknown
            ? '提交结果未知：回读平台时没有取得可核对的回执，正文已保存，未显示已收稿'
            : '提交结果未知：已回读平台，未发现本任务正式回执；正文已保存，未显示已收稿',
          step: 'network_unknown'});
      } else {
        cause.receiptRecord = updateReceipt({runId, taskId, binding, author: binding?.author ?? agent,
          delivery: 'document', state: 'failed', reasonCode: failureCode(cause, 'HOST_EVENT_FAILED'),
          reason: toError(cause).message, step: 'deliver_failed'});
      }
      throw cause;
    }
  }

  /** 把领取包/恢复结果整理成可持久化的绑定；平台字段缺失时回退本地派工信息。 */
  function normalizeBinding({runId, task, conversation, dispatcher, platform, inputRevision,
    dispatchSequence, executionSession, establishedAt}) {
    const claimedAt = platform?.claimed_at;
    const delivery = platform?.delivery_mode ?? task?.delivery;
    const scopeSnapshot = deliveryScopeSnapshot(task);
    return {
      run_id: platform?.run_id ?? runId,
      ...(platform?.run_code ?? task?.run_code ? {run_code: platform?.run_code ?? task.run_code} : {}),
      task_id: platform?.task_id ?? task?.task_id,
      ...(platform?.task_code ?? platform?.task_short_id ?? task?.task_code
        ? {task_short_id: platform?.task_code ?? platform?.task_short_id ?? task.task_code} : {}),
      ...(platform?.conversation ?? conversation ? {conversation: platform?.conversation ?? conversation} : {}),
      ...(platform?.author ?? task?.agent ? {author: platform?.author ?? task.agent} : {}),
      ...(platform?.dispatcher ?? dispatcher ? {dispatcher: platform?.dispatcher ?? dispatcher} : {}),
      ...(platform?.writer_generation !== undefined ? {writer_generation: platform.writer_generation} : {}),
      ...(platform?.takeover_generation !== undefined || task?.takeover_generation !== undefined
        ? {takeover_generation: platform?.takeover_generation ?? task.takeover_generation} : {}),
      // 派工代次：本次派工按平台下发的最新改写/接管代次记录，恢复和两入口判定都带同一份。
      ...(platform?.dispatch_generation !== undefined || platform?.takeover_generation !== undefined
        || task?.takeover_generation !== undefined
        ? {dispatch_generation: platform?.dispatch_generation ?? platform?.takeover_generation
          ?? task.takeover_generation} : {}),
      ...(dispatchSequence !== undefined ? {dispatch_sequence: dispatchSequence} : {}),
      ...(executionSession ?? platform?.author ?? task?.agent
        ? {execution_session: executionSession ?? platform?.author ?? task.agent} : {}),
      ...(platform?.production_stage ?? platform?.stage ?? task?.production_stage ?? task?.stage
        ? {production_stage: platform?.production_stage ?? platform?.stage
          ?? task.production_stage ?? task.stage} : {}),
      ...(platform?.phase ?? task?.phase ? {phase: platform?.phase ?? task.phase} : {}),
      ...(Object.keys(scopeSnapshot).length ? {dispatch_scope: scopeSnapshot} : {}),
      claimed: platform?.claimed !== false,
      ...(claimedAt !== undefined ? {claimed_at: claimedAt} : {}),
      ...(delivery ? {delivery_mode: delivery} : {}),
      ...(platform?.state ? {state: platform.state} : {}),
      ...(platform?.expired !== undefined ? {expired: platform.expired} : {}),
      ...(inputRevision !== undefined ? {input_revision: inputRevision} : {}),
      // 平台下发的回合归属、交付要求与最近渠道：随绑定保存，收件和恢复都按同一份核对。
      ...(platform?.turn_id ?? task?.turn_id ? {turn_id: platform?.turn_id ?? task.turn_id} : {}),
      ...(platform?.episode_id ?? task?.episode_id ? {episode_id: platform?.episode_id ?? task.episode_id} : {}),
      ...(platform?.required_delivery ?? task?.required_delivery
        ? {required_delivery: platform?.required_delivery ?? task.required_delivery} : {}),
      ...(platform?.last_channel ?? task?.last_channel
        ? {last_channel: platform?.last_channel ?? task.last_channel} : {}),
      ...(platform?.submit_action ?? task?.submit_action
        ? {submit_action: platform?.submit_action ?? task.submit_action} : {}),
      ...((platform?.scope ?? task?.scope) && typeof (platform?.scope ?? task?.scope) === 'object'
        ? {scope: platform?.scope ?? task.scope} : {}),
      ...(platform?.binding_check ?? task?.binding_check
        ? {binding_check: platform?.binding_check ?? task.binding_check} : {}),
      source: platform ? 'platform' : 'local',
      // 建立时间是领取/派工当时的事实，读取快照时沿用平台或原任务记录，不改成当前读取时刻。
      established_at: platform?.established_at ?? task?.established_at
        ?? platform?.claimed_at ?? task?.claimed_at ?? establishedAt ?? new Date().toISOString(),
    };
  }
  /** 作者身份核对：只认登记的原作者会话，司机和同树其他会话都不自动获得代交权。 */
  function authorDenial(binding, agent, root, {hidden = false} = {}) {
    if (!binding?.author || sameIdentifier(binding.author, agent?.id)) return null;
    const isScheduler = [binding.conversation, binding.dispatcher, root]
      .some(id => sameIdentifier(id, agent?.id));
    const nextSteps = '两条可执行的路：一是唤醒原作者，由原作者按任务短码补交；'
      + '二是由当前调度者用 reassign 带接手原因改派或接手，再由接手者按任务短码交稿。'
      + '未显式接手前不会代交。';
    if (isScheduler) {
      return 'AUTHOR_MISMATCH：本任务由司机/调度会话负责调度，未经改派不能代替当前责任人交稿。'
        + nextSteps + '独立审核任务另走审核交接。';
    }
    return 'AUTHOR_MISMATCH：当前会话不是本任务的作者，不能代交；同一对话树下的其他会话也不自动获得代交权。'
      + nextSteps;
  }
  /** 领取状态核对：未领取时不能交稿，也不把暂存稿当正式交付。 */
  function claimDenial(binding) {
    if (!binding || binding.claimed !== false) return null;
    return 'NOT_CLAIMED：本任务尚未领取，不能交稿；请让调度会话先恢复本任务的领取，再按原任务补交，平台保留原任务与已有回执。';
  }
  /** 把带错误码前缀的可读拒绝转成异常；身份、领取类错误按不可自动重试处理。 */
  function denialError(message, details) {
    const match = /^([A-Z_]+)：/.exec(String(message ?? ''));
    const code = match?.[1] ?? 'SCOPE_MISMATCH';
    const error = new Error(message);
    error.code = code;
    error.details = details ?? {code};
    error.rejected = true;
    return error;
  }
  /** 无内存绑定时，可重试的提交错误先按平台恢复接口核对归属，再决定是否补交。 */
  function recoverableSubmissionError(cause) {
    return ['RUN_NOT_FOUND', 'NOT_FOUND', 'TASK_NOT_IN_RUN', 'DISPATCH_SESSION_MISMATCH',
      'AUTHOR_MISMATCH', 'SCOPE_MISMATCH', 'NOT_AUTHORIZED', 'NOT_CLAIMED'].includes(cause?.code);
  }
  /**
   * 叫停期间迟到交稿：平台明确“没收稿、只保存为待处理内容、不可自动重试”，也没有回执。
   * 这类结果既不是已收稿，也不是失败；按平台字段单独识别，避免收尾分支把它当“缺回执的已收稿”。
   */
  function heldSubmission(receipt) {
    if (!receipt || typeof receipt !== 'object' || receipt.receipt_id) return null;
    const held = receipt.held === true || receipt.saved_pending === true
      || receipt.user_stopped === true || receipt.state === 'held_user_stop'
      || (receipt.stop && receipt.stop.stopped === true);
    if (!held || receipt.received === true) return null;
    return {
      held: true,
      received: false,
      held_count: receipt.held_count,
      pending: receipt.pending,
      stop: receipt.stop,
      state: receipt.state ?? 'held_user_stop',
      state_label: receipt.state_label ?? '已叫停，稿件已保存为待处理内容',
      reason_code: receipt.reason_code ?? 'USER_STOPPED',
      reason: receipt.reason ?? '本轮已由用户明确叫停；本次正文只保存为待处理内容，未收稿',
      next_action: receipt.next_action,
      retryable: false,
      auto_retry_allowed: false,
    };
  }

  /** 待处理结果的可读口径：已保存、已叫停、未收稿、不要重试，也不能当成交稿失败。 */
  function heldView(receipt) {
    const held = heldSubmission(receipt) ?? {held: true, received: false};
    return {...receipt, ...held,
      status_text: '已保存为待处理内容，本轮已叫停，未收稿：'
        + `${held.reason ?? '本轮已由用户明确叫停'}；平台没有签发回执，也没有推进或发布。`
        + '不要重试，也不要当成交稿失败；等用户在主对话明确继续（恢复调度）后，'
        + '再核对待处理内容并转正式收稿，继续前不需要重新提交同一份稿。'
        + (held.next_action ? `下一步：${held.next_action}。` : '')};
  }

  /** 正式收稿口径：区分已正式收稿、沿用原回执、需作者确认和已隔离未收稿。 */
  // 新回执可能来自重启后恢复的原作者，此时本机并没有对应 watcher。
  // 只为当前调度会话自己实际提交、平台明确仍可前进的一次新回执补登记；不以历史回执授权。
  async function retainReceiptSuccessor(receipt, caller) {
    const waiting = receipt?.waiting ?? receipt?.supervision?.waiting;
    const next = waiting?.recovery_situation?.next_task ?? receipt?.recovery?.next_task;
    const owner = waiting?.responsible?.dispatcher ?? receipt?.recipient;
    const runId = receipt?.run_id;
    if (!receipt?.receipt_id || receipt.reused || receipt.readback || !runId || !owner
        || !next?.task_id || next.claimed || next.state !== 'ready'
        || waiting?.state !== 'no_executor' || waiting.reason_code !== 'NO_ACTIVE_SUPERVISOR'
        || receipt?.supervision?.watch?.active || receipt?.supervision?.watch?.exit_reason
        || receipt.paused || receipt.blocked_by?.length || receipt.eligibility?.advance?.allowed !== true) return null;
    const advice = '下一任务 ' + (next.task_code ?? next.task_id)
      + ' 尚未领取，未建立有效监督。请当前负责人只传原 run_id 恢复调度，不要改派作者或重复交稿。';
    if (!sameIdentifier(owner, caller?.id ?? caller) || !sameIdentifier(receipt.submitted_by, owner)
        || !sameIdentifier(receipt.dispatch_binding?.dispatcher, owner)) return advice;
    try {
      await loadRecoveryState();
      const slot = supervisorSlots.get(runId);
      if (slot && !slot.settled) return null;
      const previous = watcherFor(runId, owner);
      if (previous && (previous.manual_stop && !previous.manual_stop.cleared_at
          || previous.dispatcher && !sameIdentifier(previous.dispatcher, owner)
          || previous.status === 'paused' || !recoveryRunActive(previous))) return advice;
      const watcher = previous ?? {run_id: runId, run_code: receipt.run_code, conversation: owner,
        dispatcher: owner, owner, active: true, status: 'running', source: 'formal_receipt',
        created_at: new Date().toISOString()};
      watcher.next_task = next;
      watcher.next_task_claimed = false;
      watcher.updated_at = new Date().toISOString();
      recoveryWatchersFor(owner).set(runId, watcher);
      await persistRecoveryState(owner, {strict: true});
      scheduleRecoveryForAgent(liveAgent(owner) ?? {id: owner}, {trigger: 'formal_receipt', runId});
      return '下一任务 ' + (next.task_code ?? next.task_id)
        + ' 尚未领取；已登记原轮次恢复核对，以平台的开工证据为准。若仍无监督，当前负责人只传原 run_id 恢复调度。';
    } catch (cause) {
      // 收稿已成功：恢复失败也不得让调用者误把收稿当失败再交一遍。
      appendReceiptLog({run: runId, task: next.task_id, step: 'receipt_recovery_pending',
        operation: 'recovery', reason_code: failureCode(cause, 'RECOVERY_CHECKPOINT_FAILED')});
      return advice;
    }
  }
  function receiptView(receipt, {
    reused = Boolean(receipt?.reused), document = false, recoveryNote = null,
  } = {}) {
    const isolated = currentIsolation(receipt?.isolated);
    const confirmation = receipt?.needs_author_confirmation === true;
    const detail = isolated ? isolationOutput(isolated, {reasonCode: 'RECEIPT_ISOLATED'}) : null;
    const view = {...receipt,
      ...(reused ? {reused: true} : {}),
      ...(detail ? {isolated: detail} : {}),
      ...(confirmation ? {needs_author_confirmation: true} : {}),
      delivery_mode: document ? 'document' : 'tool'};
    if (detail) {
      view.status_text = `已隔离，未收稿：${detail.reason_code}：${detail.reason}`
        + (detail.next_action ? `；下一步：${detail.next_action}` : '')
        + '。原稿已留痕，不需要现场手删文件；请按原因修正后由当前责任人重新提交。';
    } else if (confirmation) {
      view.status_text = '已提交但尚未正式收稿：平台发现多份不同候选或需要作者确认，请原作者核对差异后明确确认其中一份。';
    } else if (reused) {
      view.status_text = '已收稿：已正式收稿并沿用原回执，平台未重复写入；放行和写入项目以平台后续状态为准。';
    } else {
      view.status_text = '已收稿：已正式收稿并取得回执；放行和写入项目以平台后续状态为准。';
      if (recoveryNote) view.status_text += recoveryNote;
    }
    return view;
  }

  // 只释放本插件因交稿临时建立的限制，不动宿主层级限制。会话重建时同 id 可能对应新实例。
  function releaseSubmissionTools(id, instance) {
    const prior = restricted.get(id);
    if (!prior || (instance && prior.agent !== instance)) return;
    restricted.delete(id);
    try { prior.release?.(); } catch {
      appendReceiptLog({step: 'submission_scope', reason_code: 'SCOPE_RELEASE_FAILED', result: 'failed'});
    }
  }
  function rememberAssignment(id, scope) {
    assigned.set(id, scope);
    if (scope.binding?.dispatcher && sameIdentifier(scope.binding.dispatcher, id)) releaseSubmissionTools(id);
  }
  function clearAssignment(id) {
    assigned.delete(id);
    const live = restricted.get(id)?.agent;
    if (live && (live.status === 'running' || live.status === 'busy' || live.running === true || live.busy === true)) return;
    releaseSubmissionTools(id);
  }
  function scopeSubmission(agent) {
    const scope = assigned.get(agent.id);
    const mode = scope?.delivery;
    const previous = restricted.get(agent.id);
    // 调度者合法自行接手也必须保留派工、确认候选和恢复能力。
    if (!mode || (scope.binding?.dispatcher && sameIdentifier(scope.binding.dispatcher, agent.id))) {
      releaseSubmissionTools(agent.id);
      return;
    }
    if (previous?.agent === agent && previous.mode === mode) return;
    releaseSubmissionTools(agent.id);
    try {
      const allow = ['woai_read_drama_material', 'woai_submit_director_task'];
      const release = agent.ctx.tools.restrict({allow});
      restricted.set(agent.id, {agent, mode, release});
    } catch {
      // 宿主重启后恢复出来的子会话上下文已结束，不能在其上建作用域；
      // 交稿范围仍由执行入口按派工归属校验，这里跳过不阻断派工。
      restricted.delete(agent.id);
    }
  }

  /** 达到层级上限的 Agent 不再看到派工工具；执行入口处还会再校验一次。 */
  function restrictDispatch(agent) {
    const limit = dispatchLimit(ctx.get('subagents'));
    if (limit === undefined || delegationDepth(agent) < limit) return;
    try {
      agent.ctx.tools.restrict({deny: new Set([dispatchToolName, orphanRecoveryToolName])});
    } catch {
      // 宿主未注册该工具或不允许单独隐藏时，由执行入口拒绝。
    }
  }

  function kickSupervisorsForAgent(agent) {
    const id = agent?.id;
    if (!id) return;
    for (const [runId, kick] of supervisorKicks) {
      const watcher = watcherFor(runId);
      if (!watcher) continue;
      const related = [watcher.dispatcher, watcher.parent_session, watcher.root_session,
        watcher.conversation, watcher.responsible?.dispatcher].some(value =>
        value && sameIdentifier(value, id));
      if (!related) continue;
      setTimeout(() => {
        try { kick(); } catch { /* 下一次事件会重试 */ }
      }, 0);
    }
  }
  function isUserInterruptEvent(event) {
    if (event?.type !== 'turn/end') return false;
    const reason = event.reason ?? event.data?.reason ?? {};
    if (reason.kind !== 'aborted') return false;
    return reason.reason?.kind === 'user' || reason.reason === 'user'
      || reason.user === true || reason.by === 'user' || event.by === 'user';
  }
  ctx.on('agent/created', ({agent}) => {
    scopeSubmission(agent);
    restrictDispatch(agent);
    kickSupervisorsForAgent(agent);
    scheduleRecoveryForAgent(agent, {trigger: 'agent_created'});
  });
  ctx.on('agent/disposed', ({agent}) => {
    const id = agent?.id;
    if (!id) return;
    releaseSubmissionTools(id, agent);
    try {
      interruptWaitRecords(id, {outcome: 'disposed', endReason: 'agent_disposed', onlyOpen: true});
      let related = false;
      const now = new Date().toISOString();
      for (const map of recoveryWatchers.values()) {
        for (const watcher of map.values()) {
          if (!recoveryRunActive(watcher)) continue;
          const fields = [watcher.dispatcher, watcher.parent_session, watcher.root_session,
            watcher.conversation, watcher.responsible?.dispatcher];
          if (!fields.some(value => value && sameIdentifier(value, id))) continue;
          related = true;
          watcher.last_event = sameIdentifier(watcher.dispatcher, id)
            ? 'dispatcher_released' : 'related_agent_released';
          watcher.last_event_at = now;
          if (sameIdentifier(watcher.dispatcher, id)) watcher.dispatcher_online = false;
          void noteRecovery(watcher.conversation, {kind: sameIdentifier(watcher.dispatcher, id)
            ? 'dispatcher_released' : 'agent_released', operation: 'recovery', source: 'event',
          run_id: watcher.run_id, run: watcher.run_id, agent: id,
          key: `released:${watcher.run_id}:${id}:${Math.floor(Date.now() / 1000)}`,
          text: sameIdentifier(watcher.dispatcher, id)
            ? '当前调度者会话已释放；平台待办保留，等待树根唤醒或下一次事件重建监督'
            : '相关会话已释放；平台待办保留，等待下一次事件'});
        }
      }
      kickSupervisorsForAgent(agent);
      if (related) scheduleRecoveryForAgent(agent, {trigger: 'agent_disposed'});
    } catch (cause) {
      appendReceiptLog({step: 'agent_disposed_failed', operation: 'recovery', source: 'event',
        reason_code: failureCode(cause, 'AGENT_DISPOSED_FAILED')});
    }
  });
  installWaitRuntime();

  /**
   * 两个完成回调（宿主回合事件与子会话结果）共用一个收件过程。
   * 候选正文只在可信回合里收集；空回调先到时等一个事件循环，避免抢先销毁另一条有效结果；
   * 万一“无正文”已先收尾，而另一条回调随后带回正文，只补一次收件，不重放已完成步骤。
   */
  function completeTurn(pending, payload = {}) {
    if (!pending) return;
    if (pending.settled) {
      if (!payload.candidate || ['aborted', 'user_stop', 'error'].includes(payload.kind)
        || payload.kind === 'output_limit') return;
      pending.lateCandidate = true;
      updateReceipt({runId: pending.runId, taskId: pending.taskId, author: pending.agent,
        state: 'received_body', reasonCode: 'LATE_CANDIDATE',
        reason: '完成回调先后颠倒：另一条回调随后带回有效正文，补做一次收件',
        digest: contentDigest(payload.candidate), digestLength: contentLength(payload.candidate),
        step: 'late_candidate'});
      void Promise.resolve(pending.finish(pending.reason ?? '子 Agent 已结束', payload.candidate,
        payload.kind ?? 'completed')).catch(cause => updateReceipt({runId: pending.runId,
        taskId: pending.taskId, state: 'failed', reasonCode: failureCode(cause, 'HOST_EVENT_FAILED'),
        reason: toError(cause).message, step: 'late_candidate'}));
      return;
    }
    pending.completions = pending.completions ?? [];
    pending.completions.push({source: payload.source, kind: payload.kind,
      hasCandidate: Boolean(payload.candidate)});
    if (payload.candidate) pending.candidate = payload.candidate;
    if (payload.reason) pending.reason = payload.reason;
    if (payload.kind) pending.kind = payload.kind;
    if (pending.candidate) {
      clearTimeout(pending.settleTimer);
      void finalizeTurn(pending);
      return;
    }
    // 空回调先到：先让出一个事件循环，让另一条可能带正文的回调进入；
    // 若另一条确实稍后才到，由“完成回调先后颠倒”的补收路径补一次，不丢正文。
    clearTimeout(pending.settleTimer);
    pending.settleTimer = setTimeout(() => void finalizeTurn(pending), 0);
  }

  async function finalizeTurn(pending) {
    if (!pending || pending.settled) return;
    pending.settled = true;
    clearTimeout(pending.settleTimer);
    for (const [key, turn] of turnOwners) {
      if (turn?.pending === pending) turnOwners.delete(key);
    }
    const active = currentTurns.get(pending.agent);
    if (active?.pending === pending) currentTurns.delete(pending.agent);
    removePending(pending);
    const candidate = pending.kind === 'completed' || pending.kind === undefined
      ? pending.candidate : undefined;
    try {
      await pending.finish(pending.reason ?? '子 Agent 已结束，任务尚无回执', candidate,
        pending.kind ?? 'unknown');
    } catch (cause) {
      const detail = failureReason(cause);
      updateReceipt({runId: pending.runId, taskId: pending.taskId, author: pending.agent,
        state: 'failed', reasonCode: detail.reason_code === 'RECEIPT_FAILED'
          ? 'HOST_EVENT_FAILED' : detail.reason_code,
        reason: `收件过程失败：${detail.reason}`, step: 'finalize_turn'});
    }
  }

  /** 上一回合的迟到事件不接给当前任务：有原回合就归回原回合，没有就只留日志。 */
  function routeLateTurnEvent(turn, text) {
    if (!turn) return;
    appendReceiptLog({run: turn.pending?.runCode ?? null, task: turn.pending?.taskCode ?? null,
      turn: turn.pending?.turn ?? null, dispatch_generation: turn.pending?.dispatchGeneration ?? null,
      step: 'late_turn_event', source: 'event', candidate_type: 'late_event',
      length: contentLength(text ?? ''), reason_code: 'LATE_EVENT_RETURNED'});
    if (turn.active && text && turn.pending?.delivery === 'document') {
      turn.fragments = (turn.fragments ?? 0) + 1;
      turn.candidate = text;
    }
  }

  /**
   * 无法按任务归属的最终回答：可能是上一场回执被作者复述，也可能是宿主没有关联派工消息。
   * 保留候选供责任人核对来源，绝不默认归给最后一个派工的任务。
   */
  function recordUnattributedFinalAnswer(sessionId, candidate) {
    if (!candidate) return;
    const digest = contentDigest(candidate);
    const hash = createHash('sha256').update(String(candidate)).digest('hex');
    const file = join(spool, `drama-pipeline-未归属回答-${sessionId}-${hash}.json.isolated`);
    const record = {kind: 'unattributed-final-answer', agent: sessionId, candidate,
      digest, length: contentLength(candidate), created_at: new Date().toISOString(),
      reason_code: 'UNATTRIBUTED_TURN',
      reason: '最终回答没有对应的本回合派工消息，无法唯一归属任务'};
    void writeAtomic(file, JSON.stringify(record)).catch(cause => appendReceiptLog({step: 'keep_unattributed',
      reason_code: failureCode(cause, 'SPOOL_WRITE_FAILED')}));
    appendReceiptLog({step: 'unattributed_final_answer', source: 'event', agent: sessionId,
      candidate_type: 'body', length: contentLength(candidate), normalized_fingerprint: digest,
      reason_code: 'UNATTRIBUTED_TURN', result: 'kept_for_review'});
    for (const pending of pendingsOf(sessionId)) {
      if (pending.settled) continue;
      updateReceipt({runId: pending.runId, taskId: pending.taskId, author: pending.agent,
        delivery: pending.delivery, state: 'awaiting_confirmation',
        reasonCode: 'UNATTRIBUTED_TURN',
        reason: '收到一条无法按任务归属的最终回答，已保留候选但未登记为任何任务正文；'
          + '请核对这条回答属于哪一场、是不是上一场的回执，再由当前责任人补交本场正文',
        step: 'unattributed_turn', source: 'event', candidateType: 'body'});
    }
  }

  ctx.on('session/event', (session, event) => {
    try {
      const agent = session.id;
      if (event?.type === 'turn/end' && !assigned.has(agent)) releaseSubmissionTools(agent);
      if (event?.type === 'user/message') {
        userInterruptAt.delete(agent);
        try { touchOpenWaits(agent, 'user_message', event.at ?? new Date().toISOString()); } catch { /* 诊断 */ }
        const live = liveAgent(agent) ?? {id: agent};
        kickSupervisorsForAgent(live);
        scheduleRecoveryForAgent(live, {trigger: 'host_event'});
      } else if (event?.type === 'turn/start') {
        scheduleRecoveryForAgent(liveAgent(agent) ?? {id: agent}, {trigger: 'host_event'});
      } else if (event?.type === 'turn/end' && isUserInterruptEvent(event)) {
        // 用户打断与普通超时分开记账；打断不会被当成“自动继续”的许可。
        userInterruptAt.set(agent, Date.now());
        try { interruptWaitRecords(agent, {outcome: 'user_interrupt', endReason: 'user_interrupt'}); } catch { /* 诊断 */ }
        scheduleRecoveryForAgent(liveAgent(agent) ?? {id: agent}, {trigger: 'user_interrupt'});
      } else if (event?.type === 'turn/end') {
        if (event?.reason?.kind === 'aborted') {
          try { interruptWaitRecords(agent, {outcome: 'aborted', endReason: 'turn_aborted'}); } catch { /* 诊断 */ }
        }
        scheduleRecoveryForAgent(liveAgent(agent) ?? {id: agent}, {trigger: 'host_event'});
      }
      if (!pendingsOf(agent).length) return;
      const token = eventTurnToken(event);
      const ownerKey = token ? `${agent}:${token}` : null;
      const registered = ownerKey ? turnOwners.get(ownerKey) : null;
      const current = currentTurns.get(agent) ?? null;
      const turn = registered ?? current;
      if (event.type === 'turn/start') {
        if (registered) {
          // 迟到的回合开始：只回到原回合，不接到当前任务。
          registered.turn = (registered.turn ?? 0) + 1;
          registered.active = true;
          appendReceiptLog({run: registered.pending?.runCode ?? null, task: registered.pending?.taskCode ?? null,
            turn: registered.turn, step: 'late_turn_start', source: 'event',
            candidate_type: 'late_event', reason_code: 'LATE_EVENT_RETURNED'});
          return;
        }
        let localSeq = sessionTurnCounters.get(agent) ?? 0;
        if (!token) {
          localSeq += 1;
          sessionTurnCounters.set(agent, localSeq);
        }
        const turnToken = token ? `host:${token}` : `local:${agent}:${localSeq}`;
        const started = {agent, token: turnToken, hostToken: token, active: true, pending: null,
          candidate: '', fragments: 0, turn: 0, started_at: new Date().toISOString()};
        currentTurns.set(agent, started);
        turnOwners.set(ownerKey ?? `${agent}:${turnToken}`, started);
        appendReceiptLog({turn: 0, step: 'turn_start', source: 'event', candidate_type: 'turn',
          reason_code: 'TURN_STARTED'});
        // 回合开始是作者真正开始的宿主证据；与派工投递“已送达”分开记录，不靠领取态推断。
        void reportAuthorStartedEvidence(agent, event);
        return;
      }
      if (!turn) return;
      // 带回合编号但不属于当前回合、也不属于已登记原回合的事件：属于旧回合或未知来源，不接给当前任务。
      if (event.type !== 'turn/start' && token && current?.hostToken && current.hostToken !== token
        && !registered) {
        appendReceiptLog({turn: turn.pending?.turn ?? null, step: 'stale_turn_event', source: 'event',
          length: contentLength((event.data?.message?.content ?? []).filter(block => block.type === 'text')
            .map(block => block.text).join('')), reason_code: 'STALE_TURN'});
        return;
      }
      if (event.type === 'user/message') {
        if (registered && registered !== current) {
          appendReceiptLog({step: 'late_user_message', source: 'event',
            reason_code: 'LATE_EVENT_RETURNED'});
          return;
        }
        const text = (event.data?.content ?? []).filter(block => block.type === 'text')
          .map(block => block.text).join('\n');
        const matches = pendingsOf(agent).filter(pending => !pending.settled
          && pending.receiving !== false && messageClaimsTask(text, pending)
          // 平台派工给出的回合编号必须与本次宿主回合一致；不一致说明不是这轮派工的回答。
          && (!pending.expectedTurnId || !turn.hostToken || pending.expectedTurnId === turn.hostToken))
          .sort((left, right) => (right.dispatchSequence ?? 0) - (left.dispatchSequence ?? 0));
        const target = matches[0] ?? null;
        turn.pending = target;
        turn.hasTask = Boolean(target);
        if (target) {
          target.hasTask = true;
          target.turn = (target.turn ?? 0) + 1;
          target.turnActive = true;
          target.turnToken = turn.token;
          if (!target.authorStartedAt) {
            target.authorStartedAt = new Date().toISOString();
            void reportAuthorStartedEvidence(agent, event, {runId: target.runId, taskId: target.taskId});
          }
          appendReceiptLog({run: target.runCode ?? target.runId, task: target.taskCode ?? target.taskId,
            turn: target.turn, dispatch_generation: target.dispatchGeneration ?? null,
            input_revision: target.inputRevision ?? null, step: 'user_message_match', source: 'event',
            length: contentLength(text), reason_code: 'MATCHED'});
          updateReceipt({runId: target.runId, taskId: target.taskId, author: target.agent,
            state: 'awaiting_body', reasonCode: 'RECEIVING',
            reason: '已确认本任务的宿主回合正在等待最终回答',
            turn: {index: target.turn, session: agent, token: turn.token,
              dispatch_generation: target.dispatchGeneration ?? null,
              input_revision: target.inputRevision ?? null,
              started_at: turn.started_at}, step: 'turn_start', source: 'event',
            candidateType: 'turn'});
        } else {
          appendReceiptLog({turn: turn.pending?.turn ?? null, step: 'user_message_match', source: 'event',
            length: contentLength(text), reason_code: 'NOT_TASK_REPLY'});
        }
        return;
      }
      if (event.type === 'assistant/message') {
        const text = (event.data?.message?.content ?? []).filter(block => block.type === 'text')
          .map(block => block.text).join('');
        if (registered && registered !== current) {
          routeLateTurnEvent(registered, text);
          return;
        }
        if (!turn.active) {
          appendReceiptLog({turn: turn.pending?.turn ?? null, step: 'event_outside_turn', source: 'event',
            length: contentLength(text), reason_code: 'EVENT_OUTSIDE_TURN'});
          return;
        }
        const messageId = eventMessageId(event);
        const owners = sessionMessageOwners.get(agent) ?? new Map();
        const previousOwner = messageId ? owners.get(messageId) : null;
        if (previousOwner && turn.pending && previousOwner.taskId !== turn.pending.taskId) {
          appendReceiptLog({turn: turn.pending?.turn ?? null, step: 'late_message', source: 'event',
            length: contentLength(text), reason_code: 'LATE_EVENT_RETURNED',
            first_task: previousOwner.taskId});
          return;
        }
        // 流式片段先累计，等本回合结束再作为最终正文收；只取本回合最后一条完整回答。
        // 没有归属任务的回合也先留着候选，用于核对来源，不直接丢掉。
        turn.fragments = (turn.fragments ?? 0) + 1;
        turn.candidate = text;
        if (messageId) {
          owners.set(messageId, {taskId: turn.pending?.taskId ?? null, runId: turn.pending?.runId ?? null,
            turnToken: turn.token});
          sessionMessageOwners.set(agent, owners);
        }
        return;
      }
      if (event.type === 'turn/end') {
        if (registered && registered !== current) {
          appendReceiptLog({step: 'late_turn_end', source: 'event',
            reason_code: 'LATE_EVENT_RETURNED'});
          return;
        }
        turn.active = false;
        const reason = event.data?.reason ?? {};
        const kind = reason.kind === 'completed' ? 'completed'
          : reason.kind === 'aborted' ? (isUserInterruptEvent(event) ? 'user_stop' : 'aborted')
            : reason.kind === 'max-tokens' ? 'output_limit' : 'error';
        if (turn.pending) {
          // 工具交付后的聊天总结只是状态说明：既不是新候选，也不能按“无回执”覆盖工具已返回的退稿原因。
          // 单回合输出上限不是正常总结，先交给收件核对回执或安排续写，不能当状态说明直接吞掉。
          const toolStatusNote = kind === 'completed' && turn.pending.delivery !== 'document'
            ? statusNoteCandidate(turn.candidate) : null;
          if (toolStatusNote) {
            turn.active = false;
            appendReceiptLog({run: turn.pending.runId, task: turn.pending.taskId,
              turn: turn.pending.turn, dispatch_generation: turn.pending.dispatchGeneration ?? null,
              step: 'status_note_ignored', source: 'event', candidate_type: 'status_note',
              length: toolStatusNote.length, reason_code: 'STATUS_NOTE_NOT_BODY',
              result: 'not_body', counts_as_delivery: false});
            clearTimeout(turn.pending.settleTimer);
            turn.pending.settled = true;
            removePending(turn.pending);
            currentTurns.delete(agent);
            return;
          }
          // 只有文稿任务把本回合最终回答当正文；工具交付仍由作者调用交稿工具提交。
          const ownCandidate = turn.pending.delivery === 'document' ? turn.candidate : '';
          completeTurn(turn.pending, {source: 'event', kind,
            ...(kind === 'completed' && ownCandidate ? {candidate: ownCandidate} : {}),
            reason: reason.error?.message ?? `子 Agent 已结束，任务尚无回执（${reason.kind}）`});
        } else if (kind === 'completed' && turn.candidate) {
          // 工具交稿后的聊天摘要不是正文：不登记为未归属候选，也不改写任何任务的退稿原因。
          const statusNote = statusNoteCandidate(turn.candidate);
          if (statusNote) {
            appendReceiptLog({step: 'status_note_ignored', source: 'event',
              candidate_type: 'status_note', length: statusNote.length,
              reason_code: 'STATUS_NOTE_NOT_BODY', result: 'not_body', counts_as_delivery: false});
          } else {
            recordUnattributedFinalAnswer(agent, turn.candidate);
          }
        }
        currentTurns.delete(agent);
        return;
      }
    } catch (cause) {
      // 宿主事件异常单独记原因码，不吞掉后续收件流程的最终错误。
      appendReceiptLog({step: 'host_event', reason_code: failureCode(cause, 'HOST_EVENT_FAILED')});
    }
  });

  async function supervise(runId, parent, signal, options = {}) {
    const supervisionToken = Symbol('assignment');
    // 负责人可能只是冷会话占位（负责人离线、树根在线）；监督的会话归属必须取已登记轮次的会话，
    // 否则等待记录与通知会落到冷会话 id 下，当前负责人/树根看不到。
    const conversation = watcherConversation(runId, parent.id) ?? parent.id;
    const subagents = ctx.get('subagents');
    const observed = new Set();
    const running = new Map();
    // 重建监督时平台已领取/在跑的任务：只跟踪，不重复领取、不重复派发。
    const trackedClaims = new Set();
    // 平台暂时拒绝领取的任务：记录拒绝时的业务序号，只在新事件/新快照推进后重试一次，不在同一状态反复尝试。
    const deferredClaims = new Map();
    const waitingTasks = new Set();
    const deadlines = new Map();
    const retryTimers = new Map();
    const interruptionsSeen = new Map();
    const activeTurns = new Map();
    const reservations = new Map();
    const controller = new AbortController();
    const baseSignal = signal ?? new AbortController().signal;
    const workSignal = AbortSignal.any([baseSignal, controller.signal]);
    const trigger = options.trigger ?? 'follow';
    const supervisorId = options.supervisorId
      ?? `harness-${conversation}-${runId}-${randomUUID().slice(0, 8)}`;
    const watcherStart = watcherFor(runId, conversation);
    const rootSessionId = options.rootSession ?? watcherStart?.root_session ?? null;
    const parentRunId = options.parentRunId ?? watcherStart?.parent_run_id ?? null;
    let actorHint = options.actor ?? null;
    let wakeTimer = null;
    let supervisorGeneration = options.supervisorGeneration;
    let latest = options.status ?? undefined;
    let watchEstablished = false;
    let watchSupported = false;
    let superseded = false;
    let claimChain = Promise.resolve();
    let exitReason = null;
    let error;
    /** 负责人优先；负责人离线但树根在线时由树根作为宿主发送者；两者都不在线返回空。 */
    function rootLive() {
      const stored = rootSessionId ? schedulingAgentById(rootSessionId, null) : null;
      if (stored) return stored;
      const hinted = actorHint?.id ? schedulingAgent(actorHint) : null;
      return hinted ?? null;
    }
    function deliveryReadiness() {
      // 同步回合内调用工具时，负责人此刻正在执行（即使测试宿主没有把它放进注册表）；
      // 后台作业/恢复场景的 actor 只是快照，必须以注册表实时在线状态为准。
      if (options.actorCurrent && actorHint?.id && sameIdentifier(actorHint.id, parent.id)) {
        return {actor: actorHint, mode: 'dispatcher'};
      }
      // 没有 agents 注册表的测试宿主：传入的负责人就是当前执行上下文；真实宿主以注册表在线状态为准。
      // 已结束的子会话仍在注册表里，但不能作为派工发送者，必须先走“树根唤醒负责人”的分支。
      const liveDispatcher = callerAgent(parent.id)
        ?? (agentsRegistryAvailable() ? null : (schedulingAgent(actorHint) ?? parent));
      if (liveDispatcher) return {actor: liveDispatcher, mode: 'dispatcher'};
      const root = rootLive();
      if (!root) return {actor: null, mode: 'none'};
      const watcher = watcherFor(runId, conversation);
      const wake = watcher?.dispatcher_wake;
      // 旧代次监督留下的唤醒或兜底记录在宿主重启后不能直接沿用，否则新监督不会再唤醒
      // 负责人，而是立刻越过负责人向作者派工；只有本代次登记的等待/兜底才生效。
      const sameWake = wake?.at && wake.supervisor_generation != null
        && String(wake.supervisor_generation) === String(supervisorGeneration ?? '');
      if (sameWake && (wake.fallback_at || Date.now() - Date.parse(wake.at) >= dispatcherWakeWaitMs)) {
        return {actor: root, mode: 'root_fallback'};
      }
      if (sameWake) return {actor: null, mode: 'waking'};
      return {actor: root, mode: 'root'};
    }
    async function kickAfterWake(delayMs) {
      if (wakeTimer) clearTimeout(wakeTimer);
      wakeTimer = setTimeout(() => {
        wakeTimer = null;
        if (workSignal.aborted) return;
        try { schedule(); } catch { /* 下一事件会再次核对 */ }
      }, delayMs);
      wakeTimer.unref?.();
    }
    /**
     * 派工前解析发送者：负责人离线时优先由在线树根唤醒负责人并等其回来；
     * 唤醒失败或等待超时才由树根直接联系作者兜底；返回空表示已登记等待，本次不领取。
     */
    async function prepareDelivery() {
      const readiness = deliveryReadiness();
      if (readiness.mode === 'waking') return null;
      if (readiness.mode === 'dispatcher') {
        return {actor: readiness.actor, mode: readiness.mode, fallback: false};
      }
      if (readiness.mode === 'root_fallback') {
        // 负责人等待超时：由树根直接联系作者兜底，并留下退出唤醒等待、改用树根代发的明确记录。
        const watcher = watcherFor(runId, conversation);
        if (watcher) {
          const at = new Date().toISOString();
          watcher.dispatcher_wake = {...(watcher.dispatcher_wake ?? {}), fallback_at: at,
            status: 'fallback', mode: 'root_direct_fallback',
            fallback_sender: readiness.actor?.id ?? null};
          watcher.waiting_host = recoveryWaitEntry(conversation, runId, 'ROOT_FALLBACK_DISPATCH',
            `负责人 ${parent.id} 未在等待时间内返回，已由树根直接联系作者兜底；平台调度身份仍是 ${parent.id}`,
            '等待作者交稿或负责人回来后接管；树根只作宿主发送者，不改变平台调度身份');
          watcher.next_step = '负责人未在等待时间内返回，已由树根直接联系作者兜底；平台调度身份仍为负责人';
          watcher.next_step_owner = parent.id;
          watcher.updated_at = at;
          appendReceiptLog({run: runId, step: 'dispatcher_fallback', operation: 'supervise',
            source: 'plugin', recovery_trigger: trigger ?? null, host_sender: readiness.actor?.id ?? null,
            dispatcher: parent.id, reason_code: 'ROOT_DIRECT_FALLBACK', result: 'fallback_root_direct'});
          void noteRecovery(conversation, {kind: 'dispatcher_fallback', operation: 'supervise',
            source: 'plugin', run_id: runId, run_code: watcher.run_code ?? null,
            reason_code: 'ROOT_DIRECT_FALLBACK', key: `dispatcher_fallback:${runId}:${at}`,
            text: `负责人未在等待时间内返回，由树根 ${readiness.actor?.id ?? ''} 直接联系作者兜底；平台调度身份仍是 ${parent.id}`,
            result: 'fallback', deferPersist: true});
          void persistRecoveryState(conversation).catch(() => {});
        }
        return {actor: readiness.actor, mode: readiness.mode, fallback: true};
      }
      if (readiness.mode === 'none') {
        const watcher = watcherFor(runId, conversation);
        if (watcher) {
          registerWaitingHost(conversation, watcher, runId, 'HOST_SESSION_NOT_READY',
            `轮次可继续，但负责人 ${parent.id} 与树根都未在线；已保留待办，下一次宿主事件继续`);
          await persistRecoveryState(conversation).catch(() => {});
        }
        return null;
      }
      // 负责人离线、树根在线：先由树根冷恢复负责人，让负责人继续作为派工方。
      const watcher = watcherFor(runId, conversation);
      const root = readiness.actor;
      const wakeAt = new Date().toISOString();
      const attempts = (watcher?.dispatcher_wake?.attempts ?? 0) + 1;
      const pendingTask = watcher?.next_task ?? null;
      const pendingTaskLabel = pendingTask?.task_code ?? pendingTask?.name ?? '待推进任务';
      try {
        if (!root || typeof subagents?.sendMessage !== 'function') throw new Error('树根或消息通道不可用');
        await subagents.sendMessage(root, parent.id, [{type: 'text',
          text: `后台监督仍在运行：轮次 ${watcher?.run_code ?? runId} 的下一任务 ${pendingTaskLabel} `
            + (pendingTask?.claimed ? '已领取，待核对投递。' : '待核对领取和投递。')
            + `负责人当前不在线，这条消息由树根 ${root.id ?? '树根'} 唤醒。`
            + '请保持当前回合在线以便后台监督投递；回执仍按平台工具提交，不重复派工、补交或改状态。'
            + '仅在已确认有执行者时用 wait_agent 短等（30 秒以内），未确认开工时请核对监督与待处理通知。'}],
        {signal: AbortSignal.timeout(5000)});
        if (watcher) {
          watcher.dispatcher_wake = {at: wakeAt, attempts, target: parent.id, sender: root.id,
            status: 'sent', mode: 'root_wake_dispatcher',
            supervisor_generation: supervisorGeneration ?? null};
          watcher.waiting_host = recoveryWaitEntry(conversation, runId, 'WAITING_DISPATCHER',
            `负责人 ${parent.id} 暂离线，已由树根唤醒；等待负责人回来后继续派工`,
            '等待负责人上线事件；超时后由树根直接联系作者兜底。');
          watcher.next_step = '负责人离线，已由树根唤醒；等待负责人回来继续派工';
          watcher.next_step_owner = parent.id;
          watcher.updated_at = wakeAt;
        }
        appendReceiptLog({run: runId, step: 'dispatcher_woken', operation: 'supervise', source: 'plugin',
          recovery_trigger: trigger ?? null, host_sender: root.id ?? null, dispatcher: parent.id,
          reason_code: 'ROOT_WAKE_DISPATCHER', result: 'sent'});
        void noteRecovery(conversation, {kind: 'dispatcher_woken', operation: 'supervise', source: 'plugin',
          run_id: runId, run_code: watcher?.run_code ?? null, reason_code: 'ROOT_WAKE_DISPATCHER',
          key: `dispatcher_woken:${runId}:${wakeAt}`,
          text: `负责人离线，已由树根 ${root.id} 唤醒负责人继续派工`, result: 'woken', deferPersist: true});
        kickAfterWake(dispatcherWakeWaitMs + 50);
        if (watcher) await persistRecoveryState(conversation).catch(() => {});
        return null;
      } catch (cause) {
        // 负责人无法冷恢复：树根直接联系作者兜底，平台身份仍保持负责人。
        if (watcher) {
          watcher.dispatcher_wake = {at: wakeAt, attempts, target: parent.id, sender: root?.id ?? null,
            status: 'failed', error: failureCode(cause, 'DISPATCHER_WAKE_FAILED'),
            mode: 'root_direct_fallback', supervisor_generation: supervisorGeneration ?? null};
        }
        appendReceiptLog({run: runId, step: 'dispatcher_wake_failed', operation: 'supervise',
          source: 'plugin', recovery_trigger: trigger ?? null, host_sender: root?.id ?? null,
          dispatcher: parent.id, reason_code: failureCode(cause, 'DISPATCHER_WAKE_FAILED'),
          result: 'fallback_root_direct'});
        return {actor: root, mode: 'root_fallback', fallback: true};
      }
    }

    supervisorKicks.set(runId, () => { if (!workSignal.aborted) schedule(); });
    const watcherOnStart = watcherFor(runId, conversation);
    if (watcherOnStart) {
      watcherOnStart.parent_session = watcherOnStart.parent_session ?? conversation;
      if (!watcherOnStart.root_session && rootSessionId) watcherOnStart.root_session = rootSessionId;
      watcherOnStart.dispatcher = watcherOnStart.dispatcher ?? parent.id;
      watcherOnStart.updated_at = new Date().toISOString();
    }

    function markSuperseded(cause) {
      superseded = true;
      exitReason = cause?.details?.reason_code ?? cause?.reason_code ?? 'SUPERVISOR_SUPERSEDED';
      if (cause && typeof cause === 'object') {
        cause.superseded = true;
        try { cause.reason_code = exitReason; } catch { /* 忽略只读错误对象 */ }
      }
      if (!controller.signal.aborted) controller.abort(cause ?? Object.assign(new Error('SUPERVISOR_SUPERSEDED'),
        {superseded: true, reason_code: exitReason}));
    }
    function isSupersededCause(cause) {
      return cause?.superseded === true || cause?.code === 'SUPERVISOR_SUPERSEDED'
        || cause?.details?.reason_code === 'SUPERVISOR_SUPERSEDED'
        || cause?.details?.details?.reason_code === 'SUPERVISOR_SUPERSEDED';
    }
    /**
     * 自动推进闸门：平台明确不允许自动恢复、登记了阻止原因，或当前不允许推进下一任务时，
     * 监督不能因为“轮次还在运行”就自行领取下一任务。平台未给出这些字段时保持原行为。
     */
    function advanceGate() {
      const meta = recoveryMeta(latest ?? {});
      const watcher = watcherFor(runId, conversation);
      return autoSuperviseBlock(meta, {...(watcher ?? {}),
        eligibility: latest?.eligibility ?? watcher?.eligibility});
    }
    function noteAdvanceBlocked(gate) {
      const conv = watcherConversation(runId, conversation);
      const watcher = watcherFor(runId, conv);
      if (watcher) {
        watcher.supervisor_blocked = {reason_code: gate.reason_code, reason: gate.reason,
          at: new Date().toISOString(), trigger};
        watcher.waiting_host = watcher.waiting_host ?? null;
        watcher.updated_at = new Date().toISOString();
      }
      if (gate.reason_code !== 'RUN_NOT_RUNNING') {
        void noteRecovery(conv, {kind: 'auto_resume_blocked', event: 'auto_resume_blocked',
          operation: 'advance', source: 'plugin', trigger, run_id: runId,
          run_code: watcher?.run_code ?? latest?.run_code ?? null,
          reason_code: gate.reason_code, result: 'blocked', deferPersist: true,
          key: `advance_blocked:${runId}:${gate.reason_code}:${watcher?.dispatch_generation ?? ''}`,
          text: `未自动领取下一任务：${gate.reason}`});
      }
      if (conv) void persistRecoveryState(conv);
    }
    /** 领取带乐观版本与监督身份：同一轮次+代次只有当前监督能登记；被新监督取代时停下而不判任务失败。 */
    function claimTask(taskId, {fullContext = false} = {}) {
      const attempt = async () => {
        let expected = Number.isInteger(latest?.sequence) ? latest.sequence : undefined;
        for (let round = 0; round < 3; round += 1) {
          const body = {conversation, dispatcher: parent.id, task_id: taskId,
            ...(expected !== undefined ? {expected_sequence: expected} : {}),
            supervisor_id: supervisorId,
            ...(supervisorGeneration !== undefined ? {supervisor_generation: supervisorGeneration} : {}),
            ...(fullContext ? {full_context: true} : {})};
          try {
            const packet = await request(`director-run/${runId}/claim`, body, workSignal);
            if (Number.isInteger(packet?.sequence)) latest = {...(latest ?? {}), sequence: packet.sequence};
            else if (expected !== undefined) latest = {...(latest ?? {}), sequence: expected + 1};
            return packet;
          } catch (cause) {
            if (isSupersededCause(cause)) { markSuperseded(cause); throw cause; }
            if (cause?.code === 'VERSION_CONFLICT' && round < 2) {
              const snapshot = await request(`director-run/${runId}/snapshot`,
                {conversation, dispatcher: parent.id}, workSignal).catch(() => null);
              if (snapshot) { latest = {...(latest ?? {}), ...snapshot}; hydrateBindings(latest); }
              const next = cause?.details?.details?.sequence ?? cause?.details?.sequence
                ?? snapshot?.sequence ?? latest?.sequence;
              if (Number.isInteger(next)) expected = next;
              continue;
            }
            throw cause;
          }
        }
        throw new Error('VERSION_CONFLICT：轮次版本连续变化，领取未完成；请刷新状态后重试');
      };
      const run = claimChain.then(attempt, attempt);
      claimChain = run.catch(() => {});
      return run;
    }

    async function fail(taskId, reason, reasonKind = 'unknown', automaticRetry = undefined) {
      if (superseded || isSupersededCause(workSignal.reason)) return;
      const binding = bindings.get(taskKey(runId, taskId)) ?? null;
      const conv = watcherConversation(runId, conversation) ?? conversation;
      const watcher = watcherFor(runId, conv);
      const reportId = createHash('sha256').update(JSON.stringify([runId, taskId,
        binding?.takeover_generation ?? options.takeoverGeneration ?? null,
        binding?.dispatch_generation ?? null, reasonKind, reason])).digest('hex');
      const body = {conversation, dispatcher: parent.id, task_id: taskId,
        error: reason, reason_kind: reasonKind, failure_report_id: reportId,
        ...(automaticRetry === false ? {automatic_retry: false} : {}),
        ...(binding ? {dispatch_binding: binding} : {})};
      try {
        await reportWorkflowFailure(runId, watcher, conv, body, binding?.author);
      } finally {
        clearTimeout(deadlines.get(taskId));
        deadlines.delete(taskId);
        releaseReservation(taskId);
      }
    }
    /** 释放本次任务占用的作者队列，让等待/唤醒或后续事件能够重新领取；未进入收件的早退路径必须释放。 */
    function releaseReservation(taskId) {
      const reservation = reservations.get(taskId);
      if (!reservation) return;
      reservations.delete(taskId);
      try { reservation.release(); } catch { /* 队列已释放 */ }
    }

    /**
     * 自动收件入口：只做归属/领取核对和“先留存正文”，随后交给与正式补交共用的收件核心。
     * prepared 由可信回合在核对网络之前先保存，避免先查网络后丢正文。
     */
    async function submitDocument(taskId, agent, candidate, prepared = null, ownership = null) {
      // 最高优先级的核对：作者会话必须与派工绑定的原作者一致；无绑定走旧口径由平台核对。
      const scope = ownership ?? assigned.get(agent) ?? {};
      const binding = scope.binding ?? null;
      const denial = claimDenial(binding) ?? authorDenial(binding, {id: agent}, parent?.id);
      if (denial) {
        const error = new Error(denial);
        error.code = denial.startsWith('NOT_CLAIMED') ? 'NOT_CLAIMED' : 'AUTHOR_MISMATCH';
        error.rejected = true;
        throw error;
      }
      let saved = prepared;
      if (!saved) {
        try {
          saved = await prepareDocumentDelivery({runId, taskId, agent, candidate, binding,
            conversation: binding?.conversation ?? conversation, task: scope.task,
            snapshot: scope.snapshot, correctionId: scope.correction_id, source: 'chat'});
        } catch (cause) {
          updateReceipt({runId, taskId, binding, author: binding?.author ?? agent, delivery: 'document',
            state: 'failed', reasonCode: failureCode(cause, 'SPOOL_WRITE_FAILED'),
            reason: `正文留存失败，未向平台提交：${toError(cause).message}`, step: 'save_raw'});
          throw cause;
        }
        updateReceipt({runId, taskId, binding, author: binding?.author ?? agent, delivery: 'document',
          state: 'saved', reasonCode: 'RAW_SAVED',
          reason: '正文已原样安全留存，摘要已生成，尚未向平台提交',
          digest: saved.digest, digestLength: saved.length, step: 'save_raw'});
      }
      return deliverDocumentDelivery({runId, taskId, agent, candidate, prepared: saved,
        signal: workSignal, source: 'chat'});
    }

    /**
     * 单回合输出上限不是用户叫停：已有回执时直接按收稿结束；没有回执时向原作者自动续写，
     * 同一任务、同一派工代次最多两次；用尽、负责人与树根均不在线或发送失败都按输出上限失败收口。
     */
    async function continueAfterOutputLimit(taskId, agent, reason, delivery, pending) {
      const scope = assigned.get(agent) ?? {};
      const tracking = pending ?? activeTurns.get(agent) ?? {runId, taskId, agent, delivery,
        dispatchGeneration: scope.binding?.dispatch_generation ?? scope.binding?.takeover_generation
          ?? scope.binding?.writer_generation,
        dispatchSequence: scope.binding?.dispatch_sequence};
      const state = outputLimitState(tracking);
      const logBase = {run: tracking.runCode ?? runId, task: tracking.taskCode ?? taskId,
        turn: tracking.turn ?? null, dispatch_generation: tracking.dispatchGeneration ?? null,
        operation: 'output_limit'};
      appendReceiptLog({...logBase, step: 'output_limit_detected',
        reason_code: 'AUTHOR_OUTPUT_LIMIT', continuation_count: state.count,
        send_result: 'not_started', result: 'detected', counts_as_delivery: false});
      if (state.count >= outputLimitMaxContinuations) {
        const message = `作者连续达到单回合输出上限，已自动续写 ${state.count} 次，非用户叫停；`
          + '失败步骤：等待作者交回完整正文；待补交范围：本任务全部未交内容；'
          + '恢复入口：请回到原对话或新开对话按原轮次继续，平台任务与已保存内容保留。';
        appendReceiptLog({...logBase, step: 'output_limit_exhausted',
          reason_code: 'OUTPUT_LIMIT_EXHAUSTED', continuation_count: state.count,
          send_result: 'not_sent', result: 'failed', counts_as_delivery: false});
        updateReceipt({runId, taskId, author: agent, delivery, state: 'failed',
          reasonCode: 'OUTPUT_LIMIT_EXHAUSTED', reason: message, step: 'output_limit_exhausted'});
        await fail(taskId, message, 'output_limit', false);
        return;
      }
      // 每次发送前重新取当前有效执行环境；负责人离线时可让在线树根代发，两者都不在线时按输出上限失败。
      const sender = liveAgent(parent.id) ?? rootLive()
        ?? (agentsRegistryAvailable() ? null : parent);
      if (!sender) {
        const message = '作者达到单回合输出上限，但负责人与树根均不在线，无法自动续写（非用户叫停）；'
          + '失败步骤：自动续写发送；待补交范围：本任务全部未交内容；'
          + '恢复入口：请由用户打开原对话或新开对话按原轮次继续，平台任务保留。';
        appendReceiptLog({...logBase, step: 'output_limit_send',
          reason_code: 'OUTPUT_LIMIT_NO_SENDER', continuation_count: state.count,
          send_result: 'no_sender', result: 'failed', counts_as_delivery: false});
        updateReceipt({runId, taskId, author: agent, delivery, state: 'failed',
          reasonCode: 'OUTPUT_LIMIT_NO_SENDER', reason: message, step: 'output_limit_send'});
        await fail(taskId, message, 'output_limit', false);
        return;
      }
      if (pending) {
        // 续写是一次新的宿主回合：重新挂回本次派工记录，让下一轮的正文仍按同一任务归属；
        // 同时推进完成代次，避免上一回合迟到的 activation 结果被当成新回合结果。
        pending.hasTask = false;
        pending.candidate = '';
        pending.settled = false;
        pending.kind = undefined;
        pending.reason = undefined;
        pending.completions = [];
        pending.turnActive = false;
        pending.turnToken = null;
        pending.fragments = 0;
        pending.receiving = true;
        pending.expectedTurnId = null;
        if (pending.turnTokens instanceof Set) pending.turnTokens.clear();
        pending.completionEpoch = (pending.completionEpoch ?? 0) + 1;
        addPending(pending);
      }
      const short = tracking.taskCode ?? null;
      const label = short && !sameIdentifier(short, taskId)
        ? `任务编号:${taskId}（短码 ${short}）` : `任务编号:${taskId}`;
      const text = `${label}。上一回合达到单回合输出上限（max-tokens），本回合直接完成并交回完整正文：`
        + '直接输出最终完整正文，不重复已读资料、不在正文前展开长分析；不能完成则说明已完成范围与剩余部分。'
        + (delivery === 'document'
          ? '这是文稿交付任务：把完整正文作为最终回答交回聊天，由插件收取，不要只交摘要或回执。'
          : '这是工具交付任务：请调用 woai_submit_director_task 按原任务编号交回完整正文，不要只交摘要或回执。')
        + '任务、资料与已交范围不变，不要重新领取或重复已完成部分。';
      try {
        await subagents.sendMessage(sender, agent, [{type: 'text', text}], {signal: workSignal});
      } catch (cause) {
        const detail = toError(cause).message;
        const message = `作者达到单回合输出上限，自动续写发送失败（非用户叫停）；失败步骤：自动续写发送；`
          + `待补交范围：本任务全部未交内容；原始错误：${detail}。`
          + '恢复入口：请回到原对话或新开对话按原轮次继续，平台任务保留。';
        appendReceiptLog({...logBase, step: 'output_limit_send',
          reason_code: failureCode(cause, 'OUTPUT_LIMIT_SEND_FAILED'), continuation_count: state.count,
          send_result: 'failed', result: 'failed', counts_as_delivery: false});
        updateReceipt({runId, taskId, author: agent, delivery, state: 'failed',
          reasonCode: 'OUTPUT_LIMIT_SEND_FAILED', reason: message, step: 'output_limit_send'});
        if (pending) {
          removePending(pending);
          pending.settled = true;
          if (activeTurns.get(agent) === pending) activeTurns.delete(agent);
        }
        await fail(taskId, message, 'output_limit', false);
        return;
      }
      state.count += 1;
      state.recovered_logged = false;
      appendReceiptLog({...logBase, step: 'output_limit_continue',
        reason_code: 'OUTPUT_LIMIT_CONTINUED', continuation_count: state.count,
        send_result: 'sent', result: 'awaiting_body', counts_as_delivery: false});
      updateReceipt({runId, taskId, author: agent, delivery, state: 'awaiting_body',
        reasonCode: 'OUTPUT_LIMIT_CONTINUED',
        reason: `作者达到单回合输出上限，已自动续写第 ${state.count} 次，等待本回合完整正文`,
        step: 'output_limit_continue'});
    }

    /**
     * 从原作者旧会话取回本次派工的原任务说明。宿主重启后旧子会话上下文不可投递时，
     * 重建作者必须带上原任务资料与交稿要求，不能只发一句“继续”让作者凭空补写。
     */
    async function interruptedTaskPrompt(agent, taskId) {
      const reader = ctx.get('sessionQuery');
      if (!reader?.observeSession) return null;
      let session;
      try {
        session = await reader.observeSession(agent, {signal: workSignal});
      } catch {
        return null;
      }
      try {
        for (const event of Array.isArray(session?.events) ? session.events : []) {
          if (event?.type !== 'user/message') continue;
          const content = event?.data?.content ?? event?.content;
          const text = typeof content === 'string' ? content
            : Array.isArray(content) ? content.filter(block => block?.type === 'text')
              .map(block => block?.text ?? '').join('') : '';
          if (!text || text.includes('<system-reminder>') || text.includes('Time sampled while preparing')) continue;
          if (text.includes(taskId) && (text.includes('固定任务编号') || text.includes(`任务编号:${taskId}`))) {
            return text;
          }
        }
        return null;
      } finally {
        try { session?.[Symbol.dispose]?.(); } catch { /* 只读副本 */ }
      }
    }

    /**
     * 监督重建时，原作者可能已经结束回合并留下完整最终回答，只是原监督因宿主重启或监督更替没来得及收取。
     * 从作者会话取回本任务最近一次已正常结束的回答，避免让作者重复生成，也避免把已产出的正文丢掉。
     * 只认本任务派工/续写消息之后的完整回答；后续又发了续写但尚未结束时，仍保留上一段已完成回答。
     */
    async function finishedTaskReply(agent, taskId) {
      const reader = ctx.get('sessionQuery');
      if (!reader?.observeSession) return null;
      let session;
      try {
        session = await reader.observeSession(agent, {signal: workSignal});
      } catch {
        return null;
      }
      try {
        let current = null;
        let best = null;
        const systemNote = text => text.includes('<system-reminder>') || text.includes('Time sampled while preparing');
        const textOf = content => typeof content === 'string' ? content
          : Array.isArray(content) ? content.filter(block => block?.type === 'text')
            .map(block => block?.text ?? '').join('') : '';
        for (const event of Array.isArray(session?.events) ? session.events : []) {
          if (event?.type === 'user/message') {
            const text = textOf(event?.data?.content ?? event?.content);
            if (!text || systemNote(text)) continue;
            const matches = text.includes(taskId)
              && (text.includes('固定任务编号') || text.includes(`任务编号:${taskId}`));
            current = {matched: matches, candidate: '', kind: null};
            continue;
          }
          if (!current?.matched) continue;
          if (event?.type === 'assistant/message') {
            const text = textOf(event?.data?.message?.content ?? event?.data?.content ?? event?.content);
            if (text) current.candidate = text;
          } else if (event?.type === 'turn/end') {
            current.kind = event?.data?.reason?.kind ?? null;
            if (current.kind === 'completed' && current.candidate) {
              best = {candidate: current.candidate, kind: 'completed'};
            }
          }
        }
        return best;
      } finally {
        try { session?.[Symbol.dispose]?.(); } catch { /* 只读副本 */ }
      }
    }

    /** 结束本次恢复登记：移出待收与占用，不把未发出的续写留成“活跃接收者”。 */
    function clearRecoveryPending(pending, agent, scopeForTask, taskId) {
      removePending(pending);
      pending.settled = true;
      if (activeTurns.get(agent) === pending) activeTurns.delete(agent);
      if (assigned.get(agent) === scopeForTask) clearAssignment(agent);
      outputLimitContinuations.delete(taskKey(runId, taskId));
    }

    /**
     * 宿主重启或监督重建后，平台已领取任务若明确记录“作者回合已中断、尚无回执”，且原作者当前不在运行：
     * 在同一任务、同一作者、同一派工代次上自动续写。只发续写消息并登记收件，不重新领取、不换人、
     * 不新建同阶段轮次；旧范围快照缺失时由平台按原派工范围校验，不凭猜测拦稿。
     * 旧作者会话已不可投递时，按原责任人编号重建一次，并带上旧会话里的原任务说明续写。
     */
    async function continueInterruptedClaim(task) {
      if (workSignal.aborted || superseded || !task?.task_id || !task?.agent) return;
      if (sameIdentifier(task.agent, parent.id)) return;
      const taskId = task.task_id;
      const agent = task.agent;
      if (latest?.receipts?.some(item => sameIdentifier(item?.task_id, taskId))) return;
      if (running.has(agent) || activeTurns.has(agent)) return;
      if (pendingsOf(agent).some(item => sameIdentifier(item.taskId, taskId))) return;
      const recovery = latest?.recovery ?? {};
      const waiting = recovery.waiting ?? latest?.waiting ?? {};
      const errorText = String(recovery.error ?? recovery.error_message ?? '');
      if (!errorText || !/尚无回执|没有回执|max-tokens|输出上限|子 Agent 已结束|未交稿|等待原作者交稿/.test(errorText)) {
        // 重载时只看到“已领”不等于仍在执行，也不足以判死或重派。把无法确认的任务交还负责人核对。
        const watcher = watcherFor(runId, conversation);
        const bound = latest?.dispatch_bindings?.find?.(item => sameIdentifier(item.task_id, taskId));
        const sent = dispatchDeliveryRecord(latest, taskId, watcher);
        if (watcher && agentsRegistryAvailable() && !liveAgent(agent) && !task.interruption
            && bound?.claimed && bound.author_started !== true
            && !['sent', 'delivered'].includes(sent?.state)) {
          const code = task.task_code ?? task.code ?? bound.task_code ?? taskId;
          await notifyWatcher(watcher, {kind: 'task_interrupted', origin_agent: agent,
            key: `unverified_claim:${runId}:${taskId}:${bound.dispatch_generation ?? 0}`,
            text: `轮次 ${watcher.run_code ?? runId} 的任务 ${code} 已领取，当前未找到执行会话或本次开工证据。`
              + '投递结果未确认，不重复派工；请当前负责人核对原任务的宿主记录、投递与回执。'},
          {conversation, wake: true});
        }
        return;
      }
      const waitingTaskId = waiting?.task_id ?? recovery?.target?.task_id ?? recovery?.target?.taskId ?? null;
      const activeIds = Array.isArray(latest?.active) ? latest.active.map(item => item.task_id) : [];
      if (waitingTaskId) {
        if (!sameIdentifier(waitingTaskId, taskId)) return;
      } else if (!(activeIds.length === 1 && sameIdentifier(activeIds[0], taskId))) {
        return;
      }
      const live = liveAgent(agent);
      if (live && (live.status === 'running' || live.status === 'busy'
        || live.running === true || live.busy === true)) return;
      const binding = bindings.get(taskKey(runId, taskId)) ?? null;
      const delivery = binding?.delivery_mode ?? binding?.required_delivery ?? task.delivery
        ?? (latest?.stage === 'storyboard' ? 'document' : 'tool');
      const taskCode = task.task_code ?? task.code ?? binding?.task_short_id ?? binding?.task_code ?? null;
      const runCode = latest?.run_code ?? latest?.code ?? binding?.run_code ?? null;
      const stage = latest?.stage ?? binding?.production_stage ?? null;
      // 写新分镜的旧任务按 production 处理；其余阶段沿用绑定值，缺省时交平台校验。
      const phase = binding?.phase ?? recovery?.target?.phase ?? recovery?.phase
        ?? (stage === 'storyboard' && binding?.scope?.batch !== undefined ? 'production' : null);
      const recoveredTask = {...task, task_id: taskId, id: taskId, agent,
        task_code: taskCode, code: taskCode, run_id: runId, run_code: runCode,
        delivery, delivery_mode: delivery, phase, production_stage: stage, stage,
        scope: binding?.scope ?? {},
        ...(latest?.task_settings ? {task_settings: latest.task_settings} : {}),
        ...(latest?.task_settings_effective ? {task_settings_effective: latest.task_settings_effective} : {}),
        ...(latest?.task_settings_authorization
          ? {task_settings_authorization: latest.task_settings_authorization} : {}),
        ...(latest?.settings_verification ? {settings_verification: latest.settings_verification} : {}),
        recovery_continue: true};
      const recoveredBinding = {...(binding ?? {}), run_id: runId, task_id: taskId,
        task_short_id: taskCode, author: binding?.author ?? agent, delivery_mode: delivery,
        production_stage: stage, ...(phase ? {phase} : {}), recovery_continue: true};
      const base = {run: runCode ?? runId, task: taskCode ?? taskId, run_id: runId, task_id: taskId,
        task_code: taskCode, author_session: agent, operation: 'recovery_continue',
        source: 'plugin', trigger, recovery_trigger: trigger,
        dispatch_generation: recoveredBinding.dispatch_generation ?? recoveredBinding.takeover_generation
          ?? recoveredBinding.writer_generation ?? null, counts_as_delivery: false};
      appendReceiptLog({...base, step: 'recovery_continue_detected',
        reason_code: 'AUTHOR_TURN_INTERRUPTED', result: 'detected'});
      const sender = liveAgent(parent.id) ?? rootLive() ?? (agentsRegistryAvailable() ? null : parent);
      if (!sender) {
        appendReceiptLog({...base, step: 'recovery_continue_send',
          reason_code: 'RECOVERY_CONTINUE_NO_SENDER', send_result: 'no_sender', result: 'failed'});
        const watcherNow = watcherFor(runId, conversation);
        if (watcherNow) {
          watcherNow.waiting_host = recoveryWaitEntry(conversation, runId, 'RECOVERY_CONTINUE_NO_SENDER',
            `任务 ${taskCode ?? taskId} 的作者回合已中断，但负责人与树根均不在线，无法在原任务上自动续写`,
            '请由用户打开原对话或新对话恢复原轮次；平台任务与已收内容保留，不要另开轮次或人工补交');
          watcherNow.next_step = `任务 ${taskCode ?? taskId} 的作者回合中断，等待负责人或树根上线后按原任务续写`;
          watcherNow.next_step_owner = watcherNow.dispatcher ?? parent.id;
          watcherNow.updated_at = new Date().toISOString();
          void persistRecoveryState(conversation).catch(() => {});
        }
        return;
      }
      const scopeForTask = {supervisionToken, runId, conversation, taskId, delivery, agent, task: recoveredTask,
        binding: recoveredBinding, snapshot: taskSnapshot(recoveredTask), recovery_continue: true};
      rememberAssignment(agent, scopeForTask);
      const pending = {taskId, runId, runCode, taskCode, agent, inputRevision:
        recoveredBinding.input_revision ?? taskInputRevision(recoveredTask),
        dispatchGeneration: recoveredBinding.dispatch_generation ?? recoveredBinding.takeover_generation
          ?? recoveredBinding.writer_generation,
        dispatchSequence: recoveredBinding.dispatch_sequence,
        expectedTurnId: null, executionSession: recoveredBinding.execution_session ?? agent,
        dispatchedAt: new Date().toISOString(), hasTask: false, delivery, turn: 0,
        turnActive: false, turnToken: null, turnTokens: new Set(), fragments: 0, receiving: true,
        deliveryState: 'not_sent', deliveryAt: null, authorStartedAt: null,
        startedAt: new Date().toISOString(), completions: [], completionEpoch: 0, finish: () => {}};
      pending.finish = (reason, candidate, kind = 'unknown') =>
        verifyTurn(taskId, agent, reason, candidate, kind, delivery, pending, scopeForTask);
      outputLimitState(pending);
      activeTurns.set(agent, pending);
      addPending(pending);
      // 监督重建时先核对作者会话是否已有完整交付：有就直接按原任务收取，不再发续写让作者重写。
      const finished = delivery === 'document' ? await finishedTaskReply(agent, taskId) : null;
      if (finished?.candidate) {
        pending.hasTask = true;
        pending.turn = 1;
        pending.authorStartedAt = new Date().toISOString();
        pending.candidate = finished.candidate;
        pending.kind = 'completed';
        pending.deliveryState = 'delivered';
        pending.deliveryAt = new Date().toISOString();
        appendReceiptLog({...base, step: 'recovery_collect', reason_code: 'FINISHED_REPLY_COLLECTED',
          result: 'collected', length: contentLength(finished.candidate), counts_as_delivery: true});
        updateReceipt({runId, taskId, author: agent, delivery, state: 'saved',
          reasonCode: 'RECOVERY_HISTORY', reason: '监督重建时从原作者会话取回已结束但尚未收取的最终回答，按原任务提交',
          digest: contentDigest(finished.candidate), digestLength: contentLength(finished.candidate),
          step: 'recovery_collect', candidateType: 'body'});
        completeTurn(pending, {source: 'recovery_history', kind: 'completed',
          candidate: finished.candidate, reason: '监督重建时取回原作者已完成的最终回答'});
        return;
      }
      const short = taskCode ?? null;
      const label = short && !sameIdentifier(short, taskId) ? `任务编号:${taskId}（短码 ${short}）` : `任务编号:${taskId}`;
      const claimedSettings = claimTaskSettings(recoveredTask);
      const settings = claimedSettings.settings;
      const settingsLine = settings
        ? `平台当前记录的执行设置：${executionSettingsText(settings)}。` : '';
      const proxyNote = !sameIdentifier(sender.id, parent.id)
        ? `说明：当前由树根 ${sender.id} 代发续写；平台调度身份仍是 ${parent.id}，回执仍按原任务交回。` : '';
      const text = `${label}。宿主重启后上一回合中断（不是用户叫停），任务仍由你负责，平台任务、资料和已交范围不变。`
        + `${settingsLine ? `${settingsLine}` : ''}`
        + '请在原任务上继续：直接输出最终完整正文并作为本回合最终回答交回聊天，不重复已读资料、不在正文前展开长分析；'
        + (delivery === 'document'
          ? '这是文稿交付任务：把完整正文作为最终回答交回聊天，由插件收取，不要只交摘要或回执。'
          : '这是工具交付任务：请调用 woai_submit_director_task 按原任务编号交回完整正文，不要只交摘要或回执。')
        + '不要重新领取、不要换任务、不要另开轮次；不能完成则说明已完成范围与剩余部分。'
        + (proxyNote ? `\n${proxyNote}` : '');
      try {
        await subagents.sendMessage(sender, agent, [{type: 'text', text}], {signal: workSignal});
      } catch (cause) {
        const sendDetail = toError(cause).message;
        if (!/inactive context|not active/i.test(sendDetail)) {
          // 发送报错不一定是未送达：保留接收登记，等作者回合/回执或下一次事件核对，不重复发送、不判失败。
          appendReceiptLog({...base, step: 'recovery_continue_send',
            reason_code: 'RECOVERY_CONTINUE_SEND_UNKNOWN', send_result: 'unknown',
            result: 'unknown', error: sendDetail});
          const watcherUnknownNow = watcherFor(runId, conversation);
          if (watcherUnknownNow) {
            watcherUnknownNow.waiting_host = recoveryWaitEntry(conversation, runId,
              'RECOVERY_CONTINUE_SEND_UNKNOWN',
              `任务 ${taskCode ?? taskId} 的自动续写发送结果未知：宿主可能已接受；先等待作者回合或平台回执，不重复发送、不重新领取`,
              '等待作者续写交稿或平台回执；不重复领取、不重复派发、不判失败');
            watcherUnknownNow.next_step = `任务 ${taskCode ?? taskId} 的自动续写结果未知，等待作者回合或回执核对`;
            watcherUnknownNow.next_step_owner = watcherUnknownNow.dispatcher ?? parent.id;
            watcherUnknownNow.updated_at = new Date().toISOString();
            void persistRecoveryState(conversation).catch(() => {});
          }
          return;
        }
        // 宿主重启后旧子会话上下文不可投递：按原责任人编号重建一次，用旧会话里的原任务说明续写，不重新领取。
        appendReceiptLog({...base, step: 'recovery_continue_send',
          reason_code: 'AUTHOR_SESSION_INACTIVE', send_result: 'inactive', result: 'rebuilding',
          error: sendDetail});
        const original = await interruptedTaskPrompt(agent, taskId);
        const settings = claimTaskSettings(recoveredTask).settings;
        const failRecovery = async (reasonCode, message) => {
          clearRecoveryPending(pending, agent, scopeForTask, taskId);
          const watcherFailed = watcherFor(runId, conversation);
          if (watcherFailed) {
            watcherFailed.waiting_host = recoveryWaitEntry(conversation, runId, reasonCode, message,
              '平台任务与已收内容保留；本轮按中断失败处理，可由负责人核对后用恢复入口继续，不重新领取、不另开轮次');
            watcherFailed.next_step = `任务 ${taskCode ?? taskId} 的自动续写未能恢复，等待负责人核对`;
            watcherFailed.next_step_owner = watcherFailed.dispatcher ?? parent.id;
            watcherFailed.updated_at = new Date().toISOString();
            void persistRecoveryState(conversation).catch(() => {});
          }
          appendReceiptLog({...base, step: 'recovery_rebuild', reason_code: reasonCode,
            send_result: 'failed', result: 'failed', error: sendDetail});
          await fail(taskId, message, 'disconnect', false);
        };
        if (!original || !settings) {
          const missing = !original ? '原任务说明（旧会话没有可读取的原派工内容）' : '本任务执行设置';
          await failRecovery('RECOVERY_REBUILD_UNAVAILABLE',
            `原作者会话已不可投递，且无法取得${missing}，未能在原任务上自动续写；`
            + '失败步骤：重建执行会话前核对；待补交范围：本任务全部未交内容。'
            + '不会改用其他服务商、默认模型或重领任务；平台任务保留，请负责人核对后用恢复入口继续。');
          return;
        }
        if (typeof subagents.startActivation !== 'function') {
          await failRecovery('RECOVERY_REBUILD_UNAVAILABLE',
            '当前宿主不支持按原责任人重建子会话，未能在原任务上自动续写；平台任务保留，请负责人核对后用恢复入口继续。');
          return;
        }
        const rebuildText = `${original}\n\n【宿主重启后的续写说明】\n${text}`;
        const spec = {parent: sender, childId: agent, provider: config.provider ?? 'spawn',
          label: taskLabel(recoveredTask), prompt: [{type: 'text', text: rebuildText}],
          signal: workSignal, delivery: 'caller', replaces: agent,
          ...(dispatchLimit(subagents) !== undefined ? {maxDepth: dispatchLimit(subagents)} : {}),
          agentOptions: childAgentOptions(settings, recoveredTask)};
        appendReceiptLog({...base, step: 'recovery_rebuild', reason_code: 'RECOVERY_REBUILDING_AUTHOR',
          send_result: 'sending', result: 'sending', replaced: agent,
          settings: executionSettingsText(settings)});
        let active;
        try {
          active = await subagents.startActivation({...spec, name: taskName(recoveredTask)});
        } catch (rebuildCause) {
          if (!/DUPLICATE_AGENT_NAME|INVALID_AGENT_NAME/.test(String(rebuildCause?.message ?? ''))) {
            await failRecovery('RECOVERY_REBUILD_FAILED',
              `原作者会话已不可投递，按原责任人（${agent}）重建仍失败：${toError(rebuildCause).message}；`
              + '失败步骤：重建执行会话；待补交范围：本任务全部未交内容。'
              + '不会改用其他服务商或默认模型，也不反复重建；平台任务保留，请负责人核对后用恢复入口继续。');
            return;
          }
          try {
            active = await subagents.startActivation(spec);
          } catch (retryCause) {
            await failRecovery('RECOVERY_REBUILD_FAILED',
              `原作者会话已不可投递，按原责任人（${agent}）重建仍失败：${toError(retryCause).message}；`
              + '失败步骤：重建执行会话；待补交范围：本任务全部未交内容。不会改用其他服务商或默认模型，也不反复重建；平台任务保留。');
            return;
          }
        }
        if (!active?.result) {
          await failRecovery('RECOVERY_REBUILD_FAILED',
            `原作者会话已不可投递，按原责任人（${agent}）重建后未取得子会话结果通道；`
            + '失败步骤：重建执行会话；待补交范围：本任务全部未交内容。平台任务保留，请负责人核对。');
          return;
        }
        pending.deliveryState = 'delivered';
        pending.deliveryAt = new Date().toISOString();
        const state = outputLimitState(pending);
        state.count = Math.max(1, state.count);
        appendReceiptLog({...base, step: 'recovery_continue', reason_code: 'RECOVERY_CONTINUED',
          send_result: 'rebuilt', result: 'awaiting_body', continuation_count: state.count,
          rebuilt: true, replaced: agent, settings: executionSettingsText(settings),
          dispatch_generation: pending.dispatchGeneration ?? null});
        updateReceipt({runId, taskId, binding: recoveredBinding, task: recoveredTask,
          conversation, author: agent, delivery, state: 'awaiting_body',
          reasonCode: 'RECOVERY_REBUILT_AUTHOR',
          reason: '原作者的旧会话已不可投递，已按原责任人编号重建并带上原任务说明续写，等待本回合完整正文',
          step: 'recovery_rebuild'});
        const watcherRebuilt = watcherFor(runId, conversation);
        if (watcherRebuilt) {
          watcherRebuilt.waiting_host = recoveryWaitEntry(conversation, runId, 'RECOVERY_AUTHOR_REBUILT',
            `任务 ${taskCode ?? taskId} 的原作者旧会话已不可投递，已按原责任人编号重建并续写；等待作者交回完整正文`,
            '等待作者续写交稿或平台回执；收到回执后按平台结果继续，不重新领取、不换人');
          watcherRebuilt.next_step = `任务 ${taskCode ?? taskId} 的作者会话已重建并续写，等待交稿`;
          watcherRebuilt.next_step_owner = watcherRebuilt.dispatcher ?? parent.id;
          watcherRebuilt.updated_at = new Date().toISOString();
        }
        void noteRecovery(conversation, {kind: 'recovery_continue', event: 'recovery_continue',
          operation: 'recovery_continue', source: 'plugin', trigger, run_id: runId,
          run_code: runCode, task_id: taskId, task_code: taskCode,
          key: `recovery_continue:${runId}:${taskId}:${supervisorGeneration ?? ''}`,
          result: 'rebuilt', deferPersist: true,
          text: `任务 ${taskCode ?? taskId} 的作者会话因宿主重启中断，已按原责任人重建并自动续写；等待完整正文`});
        if (conversation) void persistRecoveryState(conversation).catch(() => {});
        const activationEpoch = pending.completionEpoch ?? 0;
        void active.result.then(result => {
          if ((pending.completionEpoch ?? 0) !== activationEpoch) return;
          const candidate = delivery === 'document' && result.stopReason === 'completed'
            ? result.output?.filter(block => block.type === 'text').map(block => block.text).join('') : undefined;
          const kind = result.stopReason === 'completed' ? 'completed'
            : result.stopReason === 'aborted' ? 'aborted'
              : result.stopReason === 'max-tokens' ? 'output_limit' : 'error';
          completeTurn(pending, {source: 'activation', kind,
            ...(candidate !== undefined ? {candidate} : {}),
            reason: result.diagnostic ?? `子 Agent 已结束，任务尚无回执（${result.stopReason}）`});
        }).catch(activationCause => {
          if ((pending.completionEpoch ?? 0) !== activationEpoch) return;
          appendReceiptLog({run: runCode ?? runId, task: taskCode ?? taskId, step: 'activation_result',
            reason_code: failureCode(activationCause, 'HOST_EVENT_FAILED')});
          completeTurn(pending, {source: 'activation', kind: 'error',
            reason: `子会话结果读取失败：${toError(activationCause).message}`});
        });
        return;
      }
      const state = outputLimitState(pending);
      // 被宿主重启打断的这一回合也算一次续写：本任务同一派工代次最多自动续写两次的额度从此累计。
      state.count = Math.max(1, state.count);
      state.recovered_logged = false;
      appendReceiptLog({...base, step: 'recovery_continue', reason_code: 'RECOVERY_CONTINUED',
        send_result: 'sent', result: 'awaiting_body', continuation_count: state.count,
        dispatch_generation: pending.dispatchGeneration ?? null});
      updateReceipt({runId, taskId, binding: recoveredBinding, task: recoveredTask,
        conversation, author: agent, delivery, state: 'awaiting_body',
        reasonCode: 'RECOVERY_CONTINUED',
        reason: '作者回合因宿主重启中断，已在原任务、原作者上自动续写，等待本回合完整正文',
        step: 'recovery_continue'});
      const watcherNow = watcherFor(runId, conversation);
      if (watcherNow) {
        watcherNow.waiting_host = recoveryWaitEntry(conversation, runId, 'RECOVERY_AUTHOR_CONTINUE',
          `已发现任务 ${taskCode ?? taskId} 的作者回合因宿主重启中断，已在原任务、原作者上自动续写；等待作者交回完整正文`,
          '等待作者续写交稿或平台回执；收到回执后按平台结果继续，不重新领取、不换人');
        watcherNow.next_step = `任务 ${taskCode ?? taskId} 的作者回合中断，已在原任务上自动续写，等待交稿`;
        watcherNow.next_step_owner = watcherNow.dispatcher ?? parent.id;
        watcherNow.updated_at = new Date().toISOString();
      }
      void noteRecovery(conversation, {kind: 'recovery_continue', event: 'recovery_continue',
        operation: 'recovery_continue', source: 'plugin', trigger, run_id: runId,
        run_code: runCode, task_id: taskId, task_code: taskCode,
        key: `recovery_continue:${runId}:${taskId}:${supervisorGeneration ?? ''}`,
        result: 'sent', deferPersist: true,
        text: `任务 ${taskCode ?? taskId} 的作者回合因宿主重启中断，已在原任务、原作者上自动续写；不重新领取、不换人`});
      if (conversation) void persistRecoveryState(conversation).catch(() => {});
    }

    async function verifyTurn(taskId, agent, reason, candidate, kind = 'unknown', delivery = 'tool',
      pending = null, ownership = null) {
      if (workSignal.aborted) return;
      let prepared = null;
      try {
        // 可信回合收到候选：先在本地安全留存原样正文与摘要，再做依赖网络的回执核对。
        if (candidate) {
          const scope = ownership ?? assigned.get(agent) ?? {};
          const binding = scope.binding ?? null;
          try {
            prepared = await prepareDocumentDelivery({runId, taskId, agent, candidate, binding,
              conversation: binding?.conversation ?? conversation, task: scope.task,
              snapshot: scope.snapshot, correctionId: scope.correction_id, source: 'chat'});
            updateReceipt({runId, taskId, binding, author: binding?.author ?? agent,
              delivery: 'document', state: 'saved', reasonCode: 'RAW_SAVED',
              reason: '可信回合收到候选，已先原样留存正文与摘要，再核对平台回执',
              digest: prepared.digest, digestLength: prepared.length, step: 'save_raw'});
          } catch (cause) {
            // 候选不是正文（回执、工具状态、提示文字或派工范围不符）：已隔离留痕，不判交稿失败，
            // 继续等作者补交正确正文，不吞掉原任务、也不把错误候选登记成正文。
            if (cause.notBody) {
              if (pending && !workSignal.aborted) {
                pending.settled = false;
                pending.candidate = '';
                pending.hasTask = false;
                addPending(pending);
              }
              return;
            }
            const detail = failureReason(cause);
            updateReceipt({runId, taskId, author: agent, delivery: 'document', state: 'failed',
              reasonCode: detail.reason_code === 'RECEIPT_FAILED' ? 'SPOOL_WRITE_FAILED' : detail.reason_code,
              reason: `正文留存失败，未向平台提交：${detail.reason}`, step: 'save_raw'});
            throw cause;
          }
        }
        const status = await request(`director-run/${runId}/snapshot`, {conversation,
          dispatcher: parent.id}, workSignal);
        const existing = status.receipts.find(receipt => receipt.task_id === taskId);
        if (existing) {
          updateReceipt({runId, taskId, author: agent, delivery: 'document', state: 'received',
            reasonCode: 'RECEIPT_EXISTS', reason: '平台已有本任务回执，本次不再重复提交',
            receiptId: existing.receipt_id, digest: prepared?.digest,
            digestLength: prepared?.length, step: 'existing_receipt'});
          // 正式回执先到、随后回合以输出上限结束：只确认回执，不再续写，也不重复收稿。
          if (kind === 'output_limit') {
            const outputState = outputLimitContinuations.get(taskKey(runId, taskId));
            appendReceiptLog({run: pending?.runCode ?? runId, task: pending?.taskCode ?? taskId,
              turn: pending?.turn ?? null, dispatch_generation: pending?.dispatchGeneration ?? null,
              step: 'output_limit_detected', operation: 'output_limit',
              reason_code: 'OUTPUT_LIMIT_RECEIPT_EXISTS',
              continuation_count: outputState?.count ?? 0, send_result: 'not_needed',
              result: 'receipt_exists', counts_as_delivery: false});
            if (!(outputState?.count > 0)) {
              appendReceiptLog({run: pending?.runCode ?? runId, task: pending?.taskCode ?? taskId,
                turn: pending?.turn ?? null, dispatch_generation: pending?.dispatchGeneration ?? null,
                step: 'output_limit_success', operation: 'output_limit',
                reason_code: 'OUTPUT_LIMIT_RECEIPT_EXISTS', continuation_count: 0,
                send_result: 'not_needed', result: 'received', counts_as_delivery: false});
            }
          }
          return;
        }
        if (candidate) {
          try {
            await submitDocument(taskId, agent, candidate, prepared, ownership);
            return;
          } catch (cause) {
            // 候选不是正文（回执、工具状态、提示文字或派工范围不符）：已隔离留痕，不判交稿失败，
            // 继续在本任务上等作者补交正确正文，不把错误候选登记成正文、也不重复提交。
            if (cause.notBody) {
              if (pending && !workSignal.aborted) {
                pending.settled = false;
                pending.candidate = '';
                pending.hasTask = false;
                addPending(pending);
              }
              return;
            }
            // 缺料是等待原因而不是交稿失败：保留任务，等平台补料事件后继续。
            if (waitingMaterial(cause)) return;
            // 响应丢失后回读确认已收稿：按成功处理，不登记交稿失败。
            if (cause.receiptView) return;
            // 已有不同正文的正式回执：不能覆盖，要求显式纠正，本次正文已暂存供核对。
            if (cause.conflict || cause.alreadyReceived) {
              await fail(taskId, `同一任务已有不同正文的正式回执，本次正文没有写入，平台保留原回执；`
                + '本次收到的完整正文已暂存，不会丢失；失败步骤：提交取回执；'
                + '独立审核结论可走旧回执纠正后补交；创作稿请负责人先预览重跑影响，插件不会自动覆盖。', 'rejected');
              return;
            }
            reason = cause.rejected ? `整篇交稿未通过：${cause.message}` : cause.message;
            kind = interruptionKind(cause, 'rejected');
          }
        }
        // 人工打断只保留平台任务与已保存正文，不判交稿失败、不自动重放。
        if (kind === 'user_stop') {
          userStopped.add(taskKey(runId, taskId));
          updateReceipt({runId, taskId, author: agent, delivery,
            state: 'interrupted', reasonCode: 'USER_STOP',
            reason: '人工打断：保留现场与已保存正文，不自动重放；用户明确继续后再派工',
            digest: prepared?.digest, digestLength: prepared?.length, step: 'user_stop'});
          await fail(taskId, `人工打断：${reason || '子 Agent 被手动中断'}；任务保留在平台，用户明确说继续后再派工`, 'user_stop');
          return;
        }
        // 单回合输出上限不是人工打断，也不是正常结束：先核对回执（上面已处理），再自动续写。
        if (kind === 'output_limit') {
          await continueAfterOutputLimit(taskId, agent, reason, delivery, pending);
          return;
        }
        // 子会话正常结束却没有回执：先唤醒原会话补交一次，仍不交才留下待补交项。
        if (kind === 'completed' && delivery === 'tool' && !remindOnce.has(taskKey(runId, taskId))) {
          remindOnce.add(taskKey(runId, taskId));
          if (schedulerLost(parent)) {
            await fail(taskId, `调度会话已失效：发起本次派工的主对话已结束，无法提醒原作者补交；`
              + `失败步骤：补交提醒；待补交范围：本任务全部未交内容；原始错误：${reason || '主对话会话已结束'}。`
              + '请回到原对话或新开对话按原轮次继续，平台任务保留。', 'disconnect', false);
            return;
          }
          if (pending) {
            // 补交是一次新的子会话执行：重新挂回本次派工记录，下一轮的结束仍按本任务核对。
            pending.hasTask = false;
            pending.candidate = '';
            pending.settled = false;
            pending.completionEpoch = (pending.completionEpoch ?? 0) + 1;
            addPending(pending);
          }
          try {
            // 每次发送前重新取当前有效执行环境，不沿用已经结束的工具调用上下文。
            // 负责人离线时可让在线树根代发补交提醒；两者都不在线时保留任务等待下一事件，不判失败。
            const sender = liveAgent(parent.id) ?? rootLive()
        ?? (agentsRegistryAvailable() ? null : parent);
            if (!sender) {
              const watcher = watcherFor(runId, conversation);
              registerWaitingHost(conversation, watcher, runId, 'HOST_SESSION_NOT_READY',
                '作者已结束但需要补交提醒；负责人与树根都不在线，平台待办保留，下一次宿主事件继续');
              return;
            }
            await subagents.sendMessage(sender, agent, [{type: 'text',
              text: `本任务（${taskId}）没有有效回执。请调用 woai_submit_director_task 按原任务编号补交；`
                + (delivery === 'document'
                  ? '文稿任务请把完整正文作为最终回答交回聊天，由插件收取；'
                    + '也可以带 formal_submit=true 在同一任务上直接正式补交。'
                  : '')
                + '若确有未完成范围，说明中断位置和下一步，不要重复已交部分。'}], {signal: workSignal});
            return;
          } catch (cause) {
            // 原会话不能再唤醒时按子会话已结束处理；原因码写入收件日志。
            appendReceiptLog({run: runId, task: taskId, step: 'remind_submit',
              reason_code: failureCode(cause, 'HOST_EVENT_FAILED')});
          }
        }
        updateReceipt({runId, taskId, author: agent, delivery,
          state: 'saved', reasonCode: kind === 'completed' ? 'CHILD_ENDED_NO_RECEIPT' : 'RECEIPT_INCOMPLETE',
          reason: `${reason || '子 Agent 已结束，任务尚无回执'}；正文与进度保留，等待补交`,
          digest: prepared?.digest, digestLength: prepared?.length, step: 'no_receipt'});
        await fail(taskId, `${reason || '子 Agent 已结束，任务尚无回执'}；失败步骤：等待原作者交稿；`
          + '待补交范围：本任务全部未交内容；进度保留在平台，收到恢复事件后继续',
          kind === 'completed' ? 'child_ended'
            : kind === 'aborted' ? 'host_cancel' : kind === 'error' ? 'provider_error' : kind);
      } catch (cause) {
        if (!superseded && !isSupersededCause(cause)) {
          await fail(taskId, toError(cause).message, interruptionKind(cause, 'unknown'));
        }
      }
    }

    /** 平台快照/视图带派工绑定时补回本地绑定：恢复和后台收件都按同一份绑定核对。 */
    function hydrateBindings(status) {
      if (!status || typeof status !== 'object') return;
      for (const task of [
        ...(Array.isArray(status.active) ? status.active : []),
        ...(Array.isArray(status.tasks) ? status.tasks : []),
      ]) {
        const platform = dispatchBinding(task);
        if (!platform?.task_id) continue;
        const key = `${platform.run_id ?? runId}:${platform.task_id}`;
        if (bindings.has(key)) continue;
        const rawAuthor = platform.author ?? task.agent;
        const authorIdentity = resolveMemberIdentity(status.members, rawAuthor);
        const binding = normalizeBinding({runId, task: {...task, task_id: platform.task_id,
          agent: authorIdentity.agent ?? rawAuthor}, conversation, dispatcher: parent.id,
        platform: {...platform, ...(authorIdentity.agent ? {author: authorIdentity.agent} : {})},
        inputRevision: taskInputRevision(task)});
        binding.author_verified = authorIdentity.verified;
        binding.author_binding_source = authorIdentity.source;
        if (authorIdentity.display_name) binding.author_display_name = authorIdentity.display_name;
        rememberBinding(binding);
      }
      for (const platform of Array.isArray(status.dispatch_bindings) ? status.dispatch_bindings : []) {
        const binding = normalizeBinding({runId, task: {}, conversation, dispatcher: parent.id,
          platform: dispatchBinding({dispatch_binding: platform}) ?? platform});
        if (binding.task_id) rememberBinding(binding);
      }
    }

    function schedule() {
      if (!latest) return;
      // 之前因等待负责人/树根而未领取的任务：只有对应发送者确实可用时才重新进入领取；
      // 唤醒中的任务保持挂起，避免在同一轮事件里反复唤醒或直接抢占。
      if (waitingTasks.size) {
        const readiness = deliveryReadiness();
        if (readiness.actor) {
          for (const taskId of [...waitingTasks]) {
            waitingTasks.delete(taskId);
            observed.delete(taskId);
          }
        } else if (readiness.mode === 'none') {
          const watcher = watcherFor(runId, conversation);
          if (watcher && watcher.waiting_host?.reason_code === 'WAITING_DISPATCHER') {
            registerWaitingHost(conversation, watcher, runId, 'HOST_SESSION_NOT_READY',
              '等待负责人与树根上线；平台待办保留，下一次宿主事件继续');
          }
        }
      }
      hydrateBindings(latest);
      // 只有业务序号推进（新快照/新事件）才重新尝试之前被平台暂拒的领取；同一状态内不重复尝试。
      for (const [taskId, seq] of [...deferredClaims]) {
        if (latest?.sequence !== seq) {
          deferredClaims.delete(taskId);
          observed.delete(taskId);
          waitingTasks.delete(taskId);
        }
      }
      // 平台首帧/恢复回包形状不同：轮次状态用统一判定，receipts/active 缺失时按空数组处理，不因形状不全抛错。
      if (workSignal.aborted || !recoveryIsRunning(recoveryMeta(latest))) return;
      const gate = advanceGate();
      if (!gate.ok) {
        noteAdvanceBlocked(gate);
        return;
      }
      // 平台已放行后清掉上一次的阻止记录，避免状态里继续显示已经解除的原因。
      const blockedWatcher = watcherFor(runId, conversation);
      if (blockedWatcher?.supervisor_blocked) {
        blockedWatcher.supervisor_blocked = null;
        blockedWatcher.updated_at = new Date().toISOString();
      }
      for (const receipt of (Array.isArray(latest.receipts) ? latest.receipts : [])) {
        clearTimeout(deadlines.get(receipt.task_id));
        deadlines.delete(receipt.task_id);
        reservations.get(receipt.task_id)?.release();
        reservations.delete(receipt.task_id);
        // 已收稿的任务不再需要补交提醒、重建或续写记录；派工绑定在任务结束这一刻清理。
        remindOnce.delete(taskKey(runId, receipt.task_id));
        rebuildRecords.delete(taskKey(runId, receipt.task_id));
        outputLimitContinuations.delete(taskKey(runId, receipt.task_id));
        void forgetBindingsOfTask(runId, receipt.task_id);
        for (const [agent, scope] of assigned) {
          if (scope.runId === runId && sameIdentifier(scope.taskId, receipt.task_id)) clearAssignment(agent);
        }
      }
      // 领取下一批必须有“当前态依据”：当前任务列表明确，或上一批已收稿；recover/watch 只有
      // next_task ready 而 active 未知时不得把缺失当“无活动任务”。强证据（claimed/已受理未收/
      // next_task 已领取）优先：仍有一批已领取未收时只登记待办、等首帧，不提前领取下一批。
      const nextBatch = nextBatchEvidence(latest);
      const localWatcher = watcherFor(runId, conversation);
      // 恢复/监听回包可能不带当前任务列表；本地已确认“下一批已领取”的同一任务，在平台给出
      // 明确的当前任务列表之前不能被当成待领取，否则会重复领取、重复派发。
      const localNextClaimed = !nextBatch.activeProvided && localWatcher?.next_task_claimed === true
        && sameIdentifier(localWatcher?.next_task?.task_id, nextBatch.nextTask?.task_id);
      const activeTasks = nextBatch.active;
      const nextTask = nextBatch.nextTask;
      const watcherNow = watcherFor(runId, conversation);
      const claimedActive = activeTasks.filter(task => taskClaimedInView(latest, task.task_id));
      // 已领取但明确未送达（领取后未发出，或宿主以“不是有效调用方”拒绝）的任务按同一任务自动重派；
      // 不新建任务、不换作者、不重新领取未送达范围。generic unknown 仍等作者回合/回执，不重复派工。
      const claimedNext = nextTask?.task_id
        && (nextBatch.nextClaimed || localNextClaimed || taskClaimedInView(latest, nextTask.task_id))
        ? [nextTask] : [];
      const retryCandidates = [];
      for (const task of [...claimedActive, ...claimedNext]) {
        if (!task?.task_id || sameIdentifier(task.agent, parent.id)) continue;
        if (retryCandidates.some(item => sameIdentifier(item.task_id, task.task_id))) continue;
        if (dispatchNeedsRedelivery(latest, task.task_id, watcherNow)) retryCandidates.push(task);
      }
      const retryTaskIds = new Set(retryCandidates.map(task => String(task.task_id)));
      const pendingActive = [
        ...activeTasks.filter(task => !taskClaimedInView(latest, task.task_id)),
        ...retryCandidates,
      ];
      const nextTaskActive = activeTasks.some(task => sameIdentifier(task.task_id, nextTask?.task_id));
      const nextUnclaimed = watchEstablished && nextTask?.task_id && nextTask?.agent
        && !nextTaskActive && !pendingActive.length && !claimedActive.length
        && nextBatch.allow && !nextBatch.nextClaimed && !localNextClaimed
        && !taskClaimedInView(latest, nextTask.task_id)
        ? [{...nextTask, _from_next_task: true}] : [];
      const newlyTracked = [];
      for (const task of claimedActive) {
        if (sameIdentifier(task.agent, parent.id)) continue;
        if (retryTaskIds.has(String(task.task_id))) continue;
        if (!trackedClaims.has(task.task_id)) {
          trackedClaims.add(task.task_id);
          newlyTracked.push(task);
        }
      }
      if (newlyTracked.length) {
        const watcher = watcherFor(runId, conversation);
        const names = newlyTracked.map(item => item.task_code ?? item.task_id).join('、');
        const nextLabel = nextTask?.task_id && nextTask?.agent
          && !newlyTracked.some(item => sameIdentifier(item.task_id, nextTask.task_id))
          ? `；下一任务 ${nextTask.task_code ?? nextTask.task_id} 待当前任务完成后按平台就绪状态再领取` : '';
        if (watcher) {
          watcher.existing_claims = newlyTracked.map(item => ({task_id: item.task_id,
            task_code: item.task_code ?? null, agent: item.agent ?? null, claimed: true,
            tracked_at: new Date().toISOString(), supervisor_generation: supervisorGeneration ?? null}));
          watcher.next_task_waiting = null;
          watcher.next_step = `已领取任务 ${names}；领取不等于开工。核对原会话和回执，只跟踪、不重复领取或派发${nextLabel}`;
          watcher.next_step_owner = watcher.next_step_owner ?? watcher.dispatcher ?? parent.id;
          watcher.updated_at = new Date().toISOString();
        }
        void noteRecovery(conversation, {kind: 'existing_claim_tracked', event: 'existing_claim_tracked',
          operation: 'track', source: 'plugin', trigger, run_id: runId,
          run_code: watcher?.run_code ?? latest?.run_code ?? null,
          task_id: newlyTracked[0].task_id, task_code: newlyTracked[0].task_code ?? null,
          key: `track:${runId}:${newlyTracked[0].task_id}:${supervisorGeneration ?? ''}`,
          result: 'tracked', deferPersist: true,
          text: `发现已领取任务 ${names}，只跟踪、不重复领取、不重复派发${nextLabel}`});
        if (conversation) void persistRecoveryState(conversation).catch(() => {});
        // 平台已记录“作者回合中断、尚无回执”的已领取任务：不等待人工催派，按原任务自动续写。
        for (const candidate of newlyTracked) {
          void continueInterruptedClaim(candidate).catch(cause => {
            appendReceiptLog({run: latest?.run_code ?? runId, task: candidate.task_code ?? candidate.task_id,
              task_id: candidate.task_id, operation: 'recovery_continue', source: 'plugin', trigger,
              step: 'recovery_continue_error', reason_code: failureCode(cause, 'RECOVERY_CONTINUE_FAILED'),
              result: 'failed', counts_as_delivery: false});
          });
        }
      }
      const waitingWatcher = watcherFor(runId, conversation);
      if (nextBatch.allow) {
        // 当前态已明确（已收稿或首帧确认无活动任务）：清掉“等待首帧”的临时事实，按正常领取/跟踪继续。
        if (waitingWatcher?.next_task_waiting) {
          waitingWatcher.next_task_waiting = null;
          waitingWatcher.updated_at = new Date().toISOString();
          if (conversation) void persistRecoveryState(conversation).catch(() => {});
        }
      } else if (nextTask?.task_id && !claimedActive.length && !pendingActive.length) {
        // 当前态不足：只登记待办事实与下一步，保持监督，等首帧快照确认后再决定领取。
        const hint = applyNextTaskWaiting(conversation, waitingWatcher, latest,
          {trigger, supervisorGeneration});
        if (hint && conversation) void persistRecoveryState(conversation).catch(() => {});
      }
      const interruptions = new Map((latest.task_interruptions ?? []).map(item => [item.task_id, item]));
      for (const task of [...pendingActive, ...nextUnclaimed]) {
        const interruption = interruptions.get(task.task_id) ?? task.interruption;
        if (interruption?.report_id && interruptionsSeen.get(task.task_id) !== interruption.report_id) {
          interruptionsSeen.set(task.task_id, interruption.report_id);
          observed.delete(task.task_id);
          trackedClaims.delete(task.task_id);
          remindOnce.delete(taskKey(runId, task.task_id));
          for (const [agent, scope] of assigned) {
            if (scope.runId === runId && sameIdentifier(scope.taskId, task.task_id)) clearAssignment(agent);
          }
          const interruptedBinding = bindings.get(taskKey(runId, task.task_id));
          if (interruptedBinding) void forgetBinding(interruptedBinding);
        }
        if (interruption?.state === 'needs_attention') continue;
        const delay = (Number(interruption?.retry_at) || 0) * 1000 - Date.now();
        if (interruption?.state === 'retry_wait' && delay > 0) {
          if (!retryTimers.has(task.task_id)) {
            retryTimers.set(task.task_id, setTimeout(() => {
              retryTimers.delete(task.task_id);
              schedule();
            }, delay + 50));
          }
          continue;
        }
        // 调度者已经自行领取，不能再把自己作为子会话启动。
        if (sameIdentifier(task.agent, parent.id)) continue;
        if (observed.has(task.task_id) || running.has(task.agent)) continue;
        observed.add(task.task_id);
        running.set(task.agent, task.task_id);
        const reservation = reserveAuthor(task.agent);
        reservations.set(task.task_id, reservation);
        void reservation.previous.then(async () => {
          if (workSignal.aborted || !reservations.has(task.task_id)) return;
          deadlines.set(task.task_id, setTimeout(() => {
            void fail(task.task_id, '子 Agent 未在等待时间内交稿，原执行可能仍在进行；保留任务并通知负责人核对，不自动重复派工', 'timeout_unknown');
          }, config.taskTimeoutMs ?? 600000));
          await dispatch(task.task_id);
        }).catch(cause => fail(task.task_id, toError(cause).message, interruptionKind(cause, 'unknown'))).finally(() => {
          running.delete(task.agent);
          // 等待唤醒、平台阻止、已交平台判失败等没有进入收件的早退路径：释放作者队列，避免后续事件卡在旧队列上。
          const held = [...assigned.values()].some(scope => scope.runId === runId
            && sameIdentifier(scope.taskId, task.task_id));
          if (!held) {
            clearTimeout(deadlines.get(task.task_id));
            deadlines.delete(task.task_id);
            releaseReservation(task.task_id);
          }
          schedule();
        });
      }
    }

    // 派工投递事实：本地立即记录，并以同一监督身份上报平台（复用 watch 更新，不新建监督代次）。
    // 未发出/已发出/已送达/失败/未知分别保留；delivered 只表示宿主接受了本次派工，不代表作者已开工。
    let deliveryReportChain = Promise.resolve();
    function dispatchDeliveryContext() {
      const conv = watcherConversation(runId, conversation) ?? conversation;
      return {conversation: conv, watcher: watcherFor(runId, conv)};
    }
    function dispatchDeliveryEntry(taskId, task, state, extra = {}) {
      const atMs = extra.at ? new Date(extra.at).getTime() : Date.now();
      const at = Number.isFinite(atMs) ? Math.floor(atMs / 1000) : Math.floor(Date.now() / 1000);
      const taskCode = task?.task_code ?? task?.code ?? extra.taskCode ?? null;
      const generation = Number(supervisorGeneration);
      return {task_id: taskId, ...(taskCode ? {task_code: taskCode} : {}), state,
        state_label: dispatchDeliveryLabels[state] ?? state, at,
        ...(extra.step ? {step: String(extra.step).slice(0, 64)} : {}),
        ...(extra.error ? {error: String(extra.error).slice(0, 300)} : {}),
        source: 'plugin',
        ...((extra.authorSession ?? task?.agent) ? {author_session: extra.authorSession ?? task?.agent} : {}),
        supervisor_id: supervisorId,
        ...(Number.isInteger(generation) && generation > 0 ? {supervisor_generation: generation} : {}),
        ...(extra.dispatchGeneration !== undefined && extra.dispatchGeneration !== null
          ? {dispatch_generation: extra.dispatchGeneration} : {})};
    }
    async function reportDispatchDelivery(taskId, task, state, extra = {}) {
      if (!dispatchDeliveryStates.includes(state)) return null;
      const entry = dispatchDeliveryEntry(taskId, task, state, extra);
      const {conversation: conv, watcher} = dispatchDeliveryContext();
      if (extra.pending) {
        extra.pending.deliveryState = state;
        extra.pending.deliveryAt = entry.at;
        if (extra.at) extra.pending.deliveryEvidenceAt = extra.at;
        if (extra.step) extra.pending.deliveryStep = entry.step ?? null;
      }
      if (watcher) {
        focusDispatch(watcher, entry);
        watcher.dispatch_delivery_history = [...(Array.isArray(watcher.dispatch_delivery_history)
          ? watcher.dispatch_delivery_history : []), entry].slice(-20);
        watcher.updated_at = new Date().toISOString();
      }
      const payload = {conversation: conv, dispatcher: parent.id, supervisor_id: supervisorId,
        state: 'established', ...(entry.supervisor_generation
          ? {supervisor_generation: entry.supervisor_generation} : {}), dispatch_delivery: entry};
      const send = async () => {
        try {
          const response = await request(`director-run/${runId}/watch`, payload, AbortSignal.timeout(4000));
          if (watcher && response?.dispatch_delivery && typeof response.dispatch_delivery === 'object'
            && response.dispatch_delivery.recorded !== false) {
            const current = watcher.dispatch_delivery;
            if (sameDispatch(current, entry) && current.state === entry.state) {
              focusDispatch(watcher, response.dispatch_delivery);
            }
            watcher.dispatch_delivery_confirmed_at = new Date().toISOString();
          }
          return response;
        } catch (cause) {
          appendReceiptLog({run: runId, task: entry.task_code ?? taskId, step: 'dispatch_delivery_report_failed',
            source: 'plugin', dispatch_delivery_state: state,
            reason_code: failureCode(cause, 'DISPATCH_DELIVERY_REPORT_FAILED')});
          return null;
        }
      };
      deliveryReportChain = deliveryReportChain.then(send, send).catch(() => null);
      await deliveryReportChain;
      if (conv && watcher) void persistRecoveryState(conv).catch(() => {});
      return entry;
    }

    async function dispatch(taskId) {
      const key = taskKey(runId, taskId);
      // 人工打断后不再自动唤醒；用户明确继续时由续跑入口清除停止记录。
      if (userStopped.has(key)) return;
      // 已排队的领取在真正发出前再核对一次：期间出现暂停、放行即停或推进禁止时不再领取。
      // 解除阻止后的新事件要能重新领取，因此这里退回本次观察标记。
      const gate = advanceGate();
      if (!gate.ok) { noteAdvanceBlocked(gate); observed.delete(taskId); return; }
      // 先解析真实发送者：负责人离线时优先由树根唤醒负责人；没有可执行发送者时不领取。
      const delivery = await prepareDelivery();
      if (!delivery) {
        waitingTasks.add(taskId);
        return;
      }
      const dispatchSender = delivery.actor;
      if (delivery.mode === 'dispatcher') {
        const watcherNow = watcherFor(runId, conversation);
        if (watcherNow?.dispatcher_wake && !watcherNow.dispatcher_wake.fallback_at) {
          watcherNow.dispatcher_wake = {...watcherNow.dispatcher_wake,
            success_at: new Date().toISOString(), status: 'returned'};
          if (watcherNow.waiting_host?.reason_code === 'WAITING_DISPATCHER') watcherNow.waiting_host = null;
          watcherNow.updated_at = new Date().toISOString();
          void persistRecoveryState(conversation).catch(() => {});
        }
      }
      let task;
      try {
        task = await claimTask(taskId);
      } catch (cause) {
        if (isSupersededCause(cause) || superseded) { markSuperseded(cause); return; }
        const deferred = claimDeferredCause(cause);
        if (deferred) {
          // 平台明确暂不允许领取（有其他已领取任务/监督未就绪等）：登记等待与下一步，不判失败、不在同一状态重复尝试。
          observed.add(taskId);
          deferredClaims.set(taskId, latest?.sequence ?? null);
          const conv = watcherConversation(runId, conversation) ?? conversation;
          const watcher = watcherFor(runId, conv);
          const knownTask = [...(Array.isArray(latest?.active) ? latest.active : []), nextTaskOfView(latest)]
            .find(item => item && sameIdentifier(item.task_id, taskId));
          const taskCode = knownTask?.task_code ?? taskId;
          const nextAction = '等待当前已领取任务交稿、平台回执或新的恢复事件后再领取；不会重复领取已领取任务';
          if (watcher) {
            watcher.claim_deferred = {task_id: taskId, task_code: knownTask?.task_code ?? null,
              reason_code: deferred.reason_code, reason: deferred.reason,
              at: new Date().toISOString(), supervisor_generation: supervisorGeneration ?? null,
              business_sequence: latest?.sequence ?? null, next_action: nextAction};
            watcher.next_step = `平台暂不允许领取任务 ${taskCode}：${deferred.reason}；${nextAction}`;
            watcher.next_step_owner = watcher.next_step_owner ?? watcher.dispatcher ?? parent.id;
            watcher.waiting_host = watcher.waiting_host ?? null;
            watcher.updated_at = new Date().toISOString();
          }
          void noteRecovery(conv, {kind: 'claim_deferred', event: 'claim_deferred', operation: 'claim',
            source: 'plugin', trigger, run_id: runId,
            run_code: watcher?.run_code ?? latest?.run_code ?? null,
            task_id: taskId, task_code: knownTask?.task_code ?? null,
            reason_code: deferred.reason_code,
            key: `claim_deferred:${runId}:${taskId}:${supervisorGeneration ?? ''}:${latest?.sequence ?? ''}`,
            text: `平台暂不允许领取任务 ${taskCode}：${deferred.reason}；${nextAction}`,
            result: 'deferred', deferPersist: true});
          if (conv) void persistRecoveryState(conv).catch(() => {});
          return;
        }
        throw cause;
      }
      waitingTasks.delete(taskId);
      const claimedWatcher = watcherFor(runId, conversation);
      if (claimedWatcher?.waiting_host?.reason_code === 'ROOT_FALLBACK_DISPATCH') {
        // 树根兜底领取成功：不再处于“等待树根代发”，后续由收稿/监督继续，保留 dispatcher_wake 兜底记录。
        claimedWatcher.waiting_host = null;
        claimedWatcher.updated_at = new Date().toISOString();
      }
      if (claimedWatcher?.next_task_waiting) {
        // 首帧已确认并成功领取下一批：清掉“等待首帧”的临时事实，改由领取/收稿记录表达。
        claimedWatcher.next_task_waiting = null;
        claimedWatcher.updated_at = new Date().toISOString();
      }
      if (watchSupported) recordClaimNotice(runId, task, {conversation, parent, trigger});
      if (task.receipt) return;
      // 平台派工绑定优先：领取包同时给出调度的司机/根会话和原作者会话，作者身份与调度身份分开核对。
      let platform = dispatchBinding(task);
      if (platform?.author && task.agent && !sameIdentifier(platform.author, task.agent)) {
        task = {...task, agent: platform.author};
      }
      // 平台把唯一交稿动作和回合编号放在领取包里：派工消息按它说明交法，收件按它核对回合。
      if (!task.submit_action && platform?.submit_action) task = {...task, submit_action: platform.submit_action};
      if (!task.turn_id && platform?.turn_id) task = {...task, turn_id: platform.turn_id};
      let binding = normalizeBinding({runId, task, conversation, dispatcher: parent.id, platform,
        inputRevision: taskInputRevision(task), dispatchSequence: dispatchSequence += 1,
        executionSession: task.agent});
      rememberBinding(binding);
      if (sameIdentifier(task.agent, parent.id)) return;
      // B10：领取到的分镜段落清单快照随本次派工保存，整篇交稿时原样带回。
      // 执行设置：平台领取包的实际设置优先；恢复老轮次缺设置或授权目标不可用时先阻止派工，不猜、不换服务商。
      const claimed = claimTaskSettings(task);
      rememberAssignment(task.agent, {supervisionToken, runId, conversation: binding.conversation ?? conversation, taskId,
        delivery: binding.delivery_mode ?? task.delivery, agent: task.agent, task, binding,
        snapshot: taskSnapshot(task), settings: claimed.settings, verification: claimed.verification,
        dispatch: claimed.dispatch, ...(taskCorrection(task) ? {correction_id: taskCorrection(task)} : {})});
      // 本次派工自己的归属快照：同一会话可能同时绑定多个任务，收件不取会话上最后派工的那一个。
      let ownership = assigned.get(task.agent);
      if (claimed.blocked.length) {
        await fail(taskId, `派工前执行设置核对未通过：${claimed.blocked.join('；')}。`
          + '本次保留轮次和已收成果，不重试派工、不按阶段配置或默认值代替用户选择；'
          + '请让用户明确指定服务商、模型、思考强度和生效范围后，用续跑入口重新发起。', 'unknown');
        return;
      }
      let live = liveAgent(task.agent);
      // 冷负责人/旧负责人不能作为宿主调用方；只读目录与新作者parent都用当前真实发送者。
      const descendants = live ? [] : await subagents.listDescendants(dispatchSender.id, workSignal);
      // 已结束/休眠的作者没有待结束回合，直接派工；只有作者真实占用回合时才等它空闲，
      // 否则会把“负责人刚被唤醒”的短暂在线时间耗掉，导致负责人已结束、派工还没发出。
      const authorBusy = live && (live.status === 'running' || live.status === 'busy'
        || live.running === true || live.busy === true);
      if (authorBusy) await live.whenIdle();
      if (task.delivery === 'document' && (live || descendants.some(item => item.id === task.agent))) {
        const reader = ctx.get('sessionQuery');
        const session = await reader?.observeSession(task.agent, {signal: workSignal});
        if (session) {
          try {
            const candidate = taskOutput(session.events, taskId);
            if (candidate) {
              await submitDocument(taskId, task.agent, candidate, null, ownership);
              return;
            }
          } catch (cause) {
            if (workSignal.aborted) throw cause;
            // 缺料是等待原因而不是交稿失败：保留任务，等平台补料事件后继续。
            if (waitingMaterial(cause)) return;
            // 分镜段落清单冲突等明确退回：如实登记，不能反复重投同一份旧稿。
            if (cause.rejected) {
              await fail(taskId, `整篇交稿未通过：${cause.message}`, 'rejected');
              return;
            }
          } finally {
            session[Symbol.dispose]();
          }
        }
      }
      const pending = {taskId, runId, runCode: task.run_code ?? latest?.code,
        taskCode: binding.task_short_id ?? task.task_code,
        handoffCode: task.handoff_code ?? task.handover_code, agent: task.agent,
        inputRevision: binding.input_revision ?? taskInputRevision(task),
        dispatchGeneration: binding.dispatch_generation ?? binding.takeover_generation
          ?? binding.writer_generation,
        dispatchSequence: binding.dispatch_sequence,
        expectedTurnId: binding.turn_id ?? null,
        executionSession: binding.execution_session ?? task.agent,
        dispatchedAt: new Date().toISOString(),
        hasTask: false, delivery: task.delivery, turn: 0, turnActive: false, turnToken: null,
        turnTokens: new Set(), fragments: 0, receiving: true,
        deliveryState: 'not_sent', deliveryAt: null, authorStartedAt: null,
        startedAt: new Date().toISOString(), completions: [], completionEpoch: 0, finish: () => {}};
      pending.finish = (reason, candidate, kind = 'unknown') =>
        verifyTurn(taskId, task.agent, reason, candidate, kind, task.delivery, pending, ownership);
      // 同一任务换了派工代次才清零续写次数；同一代次重连后继续累计。
      outputLimitState(pending);
      activeTurns.set(task.agent, pending);
      addPending(pending);
      const deliveryGeneration = binding.dispatch_generation ?? binding.takeover_generation
        ?? binding.writer_generation;
      // 领取成功但尚未发出：平台可区分“已领未发”，不会把已领取当成已派工或作者已开始。
      await reportDispatchDelivery(taskId, task, 'not_sent', {step: '任务已领取，尚未发出派工',
        pending, dispatchGeneration: deliveryGeneration, authorSession: task.agent});
      // 同一作者并发多任务时，收件按本次派工自己的绑定核对归属，不取会话上最后派工的任务。
      ownership = assigned.get(task.agent);
      // 登记活跃接收者：这是“现在有接收者、对应本回合”的唯一依据；与派工绑定分开保存。
      updateReceipt({runId, taskId, binding, task, conversation: binding.conversation ?? conversation,
        author: task.agent, delivery: task.delivery, state: 'awaiting_body',
        reasonCode: 'AWAITING_BODY', reason: '已登记活跃接收者，等待作者在聊天中交回完整正文',
        step: 'register_receiver'});
      live = liveAgent(task.agent);
      if (!live && !descendants.some(item => item.id === task.agent) && !task.project && task.phase !== 'release') {
        try {
          task = await claimTask(taskId, {fullContext: true});
        } catch (cause) {
          if (isSupersededCause(cause) || superseded) { markSuperseded(cause); return; }
          throw cause;
        }
        if (watchSupported) recordClaimNotice(runId, task, {conversation, parent, trigger});
        if (task.receipt) return;
        // 补充领取可能带回更完整的派工绑定：以平台当前记录为准更新持久绑定。
        const refreshed = dispatchBinding(task);
        if (refreshed) {
          if (refreshed.author && task.agent && !sameIdentifier(refreshed.author, task.agent)) {
            task = {...task, agent: refreshed.author};
          }
          binding = normalizeBinding({runId, task, conversation, dispatcher: parent.id, platform: refreshed,
            inputRevision: taskInputRevision(task), dispatchSequence: binding.dispatch_sequence,
            executionSession: task.agent, establishedAt: binding.established_at});
          rememberBinding(binding);
          rememberAssignment(task.agent, {...(assigned.get(task.agent) ?? {}), supervisionToken, conversation: binding.conversation ?? conversation,
            delivery: binding.delivery_mode ?? task.delivery, task, binding});
        }
      }
      const runCode = task.run_code ?? latest?.code;
      let parts = [{type: 'text', text: taskMessage(runId, conversation, task, {runCode})},
        ...(delivery.fallback || !sameIdentifier(dispatchSender.id, parent.id) && delivery.mode === 'root_fallback'
          ? [{type: 'text', text: `说明：当前由树根 ${dispatchSender.id} 代发本任务；平台调度身份仍是 ${parent.id}，`
            + '回执仍通过平台交稿工具提交，不要改投其他会话。'}] : [])];
      if (task.media_count) {
        const attachments = ctx.get('attachments');
        if (!attachments?.admitPromptContent) throw new Error('当前 Harness 缺少图像附件服务，图片审核等待恢复');
        const evidence = await request(`director-run/${runId}/evidence`, claim, workSignal);
        parts = await attachments.admitPromptContent([...parts, ...evidence]);
      }
      // 发送前重新取宿主当前有效执行环境：负责人已结束时不能沿用旧对象，必须用当前解析出的树根发送者。
      const sender = callerAgent(parent.id) ?? dispatchSender;
      const alive = Boolean(live || descendants.some(item => item.id === task.agent));
      // Harness 重启后恢复出来的旧子会话上下文已结束，宿主会拒绝在这种上下文上建作用域或投递消息；
      // 先尝试恢复原会话，确实无法恢复时按原责任人编号在有效上级环境重建一次，任务与派工口径不变。
      let delivered = false;
      let deliveryDeliveredReported = false;
      if (alive) {
        await reportDispatchDelivery(taskId, task, 'sent', {step: '投递任务说明', pending,
          dispatchGeneration: deliveryGeneration});
        try {
          if (live) scopeSubmission(live);
          await subagents.sendMessage(sender, task.agent, parts, {signal: workSignal});
          delivered = true;
        } catch (cause) {
          const sendError = String(cause?.message ?? cause);
          // 负责人刚结束、树根代发又无权限时：宿主在入口直接拒绝，明确没有送达。
          // 不能让这种失败停在“未知”；按同一任务登记未发出，并自动唤醒负责人后重派。
          if (/exact live caller|subagent tree access/i.test(sendError) && !delivery.fallback) {
            await reportDispatchDelivery(taskId, task, 'not_sent', {step: '发送者已结束，派工未发出',
              error: toError(cause).message, pending, dispatchGeneration: deliveryGeneration});
            waitingTasks.add(taskId);
            const retry = await prepareDelivery().catch(() => null);
            kickAfterWake(retry ? 50 : dispatcherWakeWaitMs + 50);
            return;
          }
          if (!/inactive context|not active/i.test(sendError)) {
            // 发送报错不一定是未送达（可能宿主已接受但响应丢失）：不判失败、不重复领取，
            // 记录 unknown 并保留接收登记，等作者回合/回执或下一次事件核对后再决定是否补发。
            await reportDispatchDelivery(taskId, task, 'unknown', {step: '投递任务说明',
              error: toError(cause).message, pending, dispatchGeneration: deliveryGeneration});
            const convUnknown = watcherConversation(runId, conversation) ?? conversation;
            const watcherUnknown = watcherFor(runId, convUnknown);
            if (watcherUnknown) {
              const entry = recoveryWaitEntry(convUnknown, runId, 'DISPATCH_DELIVERY_UNKNOWN',
                '派工投递结果未知：宿主可能已接受本次派工；先核对作者会话与平台回执，不重复领取、不判失败',
                '等待作者回合、正式回执或下一次恢复事件；收到作者回合/回执即按事实更新，不对已确认送达/已开始的任务重复派工。');
              watcherUnknown.waiting_host = entry;
              watcherUnknown.next_step = entry.reason;
              watcherUnknown.next_step_owner = watcherUnknown.dispatcher ?? parent.id;
              watcherUnknown.updated_at = new Date().toISOString();
              void noteRecovery(convUnknown, {kind: 'dispatch_delivery_unknown', operation: 'dispatch',
                source: 'plugin', trigger, run_id: runId, task_id: taskId,
                task_code: task.task_code ?? null, reason_code: 'DISPATCH_DELIVERY_UNKNOWN',
                key: `dispatch_unknown:${runId}:${taskId}:${watcherUnknown.supervisor_generation ?? ''}`,
                text: `派工投递结果未知（任务 ${task.task_code ?? taskId}）：先核对作者会话与回执，不重复领取、不判失败`,
                result: 'unknown', deferPersist: true});
              void notifyWatcher(watcherUnknown, {kind: 'task_interrupted',
                text: `派工投递结果未知（任务 ${task.task_code ?? taskId}）：宿主可能已接受，正在核对作者会话与回执；不会重复领取或判失败。`,
                key: `dispatch_unknown_notice:${runId}:${taskId}:${deliveryGeneration ?? ''}`}, {conversation: convUnknown, wake: true});
              await persistRecoveryState(convUnknown).catch(() => {});
            }
            appendReceiptLog({run: runId, task: task.task_code ?? taskId, step: 'dispatch_delivery_unknown',
              operation: 'dispatch', source: 'plugin', trigger, reason_code: 'DISPATCH_DELIVERY_UNKNOWN',
              result: 'unknown'});
            return;
          }
          // 区分调度会话失效与作者会话失效：前者先恢复调度能力，不能反复重建作者。
          if (schedulerLost(parent)) {
            await reportDispatchDelivery(taskId, task, 'failed', {step: '投递任务说明',
              error: toError(cause).message, pending, dispatchGeneration: deliveryGeneration});
            await fail(taskId, `调度会话已失效：发起本次派工的主对话已结束，无法向原作者派工；`
              + `失败步骤：投递任务说明；待补交范围：本任务全部未交内容；原始错误：${toError(cause).message}。`
              + '请回到原对话或新开对话按原轮次继续，平台任务保留。', 'disconnect', false);
            return;
          }
        }
      }
      if (!delivered) {
        const record = rebuildRecords.get(key) ?? {attempts: 0};
        if (record.attempts >= 1) {
          // 一次自动重建仍无法投递：保留原始错误、失败步骤与待补交范围，等明确的恢复事件。
          await fail(taskId, `原作者会话无法恢复：本次恢复已自动重建过一次（替代关系：原会话 ${record.replaced ?? task.agent}），`
            + '仍无法投递任务说明；失败步骤：重建后投递；待补交范围：本任务全部未交内容；'
            + `原始错误：${record.original_error ?? '原作者会话不可用'}。请由当前仍能派工的上级按原责任人处理，平台任务保留。`,
            'disconnect', false);
          return;
        }
        record.attempts = 1;
        record.replaced = task.agent;
        record.failed_step = '投递任务说明';
        record.pending_scope = '本任务全部未交内容';
        record.original_error = live ? '原会话上下文不可用' : '原会话已不存在';
        rebuildRecords.set(key, record);
        const spec = {parent: sender, childId: task.agent, provider: config.provider ?? 'spawn',
          label: taskLabel(task), prompt: parts,
          signal: workSignal, delivery: 'caller', replaces: task.agent,
          ...dispatchLimit(subagents) !== undefined ? {maxDepth: dispatchLimit(subagents)} : {},
          // 重建子会话沿用平台领取包的实际执行设置，不退回旧字段或阶段配置的默认值。
          agentOptions: childAgentOptions(claimed.settings ?? taskSettings(task), task)};
        let active;
        await reportDispatchDelivery(taskId, task, 'sent', {step: '重建执行会话并投递任务说明',
          pending, dispatchGeneration: deliveryGeneration});
        try {
          active = await subagents.startActivation({...spec, name: taskName(task)});
        } catch (cause) {
          // 名字只用于在对话里辨认；与已有子 Agent 重名时退回默认名字，不阻断派工。
          if (!/DUPLICATE_AGENT_NAME|INVALID_AGENT_NAME/.test(String(cause?.message ?? ''))) {
            record.original_error = toError(cause).message;
            const settingsText = claimed.settings
              ? executionSettingsText(claimed.settings) : '无法核实：平台没有返回可用的发起执行设置';
            await reportDispatchDelivery(taskId, task, 'failed', {step: '重建执行会话',
              error: record.original_error, pending, dispatchGeneration: deliveryGeneration});
            await fail(taskId, `原作者会话无法恢复：按原责任人重建失败；失败步骤：重建执行会话；`
              + `当前执行设置：${settingsText}；待补交范围：本任务全部未交内容；原始错误：${record.original_error}。`
              + '不会改用其他服务商或默认模型，也不反复重建；等待用户明确指定的恢复事件，平台任务保留。', 'disconnect', false);
            return;
          }
          active = await subagents.startActivation(spec);
        }
        delivered = true;
        deliveryDeliveredReported = true;
        await reportDispatchDelivery(taskId, task, 'delivered', {step: '宿主已接受重建会话的派工',
          pending, dispatchGeneration: deliveryGeneration});
        const activationEpoch = pending.completionEpoch ?? 0;
        void active.result.then(result => {
          if ((pending.completionEpoch ?? 0) !== activationEpoch) return;
          const candidate = task.delivery === 'document' && result.stopReason === 'completed'
            ? result.output?.filter(block => block.type === 'text').map(block => block.text).join('') : undefined;
          const kind = result.stopReason === 'completed' ? 'completed'
            : result.stopReason === 'aborted' ? 'aborted'
              : result.stopReason === 'max-tokens' ? 'output_limit' : 'error';
          completeTurn(pending, {source: 'activation', kind,
            ...(candidate !== undefined ? {candidate} : {}),
            reason: result.diagnostic ?? `子 Agent 已结束，任务尚无回执（${result.stopReason}）`});
        }).catch(cause => {
          if ((pending.completionEpoch ?? 0) !== activationEpoch) return;
          appendReceiptLog({run: task.run_code ?? runId, task: pending.taskCode ?? taskId,
            step: 'activation_result', reason_code: failureCode(cause, 'HOST_EVENT_FAILED')});
          completeTurn(pending, {source: 'activation', kind: 'error',
            reason: `子会话结果读取失败：${toError(cause).message}`});
        });
      }
      if (delivered && !deliveryDeliveredReported) {
        await reportDispatchDelivery(taskId, task, 'delivered', {step: '宿主已接受派工消息',
          pending, dispatchGeneration: deliveryGeneration});
      }
    }

    // 监督登记先于领取：同一轮次+派工代次只保留一个有效监督；旧监督以后再领取/登记会被平台取代。
    // 旧平台没有该入口时不阻断原监督链路（兼容旧服务端）；已确认能力后以平台结论为准。
    try {
      const evidenceWatcher = watcherFor(runId, conversation);
      const evidenceStartedMs = evidenceWatcher?.author_started_at
        ? new Date(evidenceWatcher.author_started_at).getTime() : NaN;
      const watched = await request(`director-run/${runId}/watch`, {
        conversation, dispatcher: parent.id, supervisor_id: supervisorId, state: 'established',
        ...(options.takeoverGeneration !== undefined ? {takeover_generation: options.takeoverGeneration} : {}),
        ...(Number.isInteger(options.status?.sequence) ? {after_sequence: options.status.sequence} : {}),
        // 新监督接续时补报已由宿主回合证实的作者开始事实，不把“已领取”当作者已开始。
        ...(Number.isFinite(evidenceStartedMs) ? {author_started: true,
          author_started_at: Math.floor(evidenceStartedMs / 1000),
          ...(evidenceWatcher.author_started_session ? {author_session: evidenceWatcher.author_started_session} : {})} : {}),
      }, workSignal);
      watchSupported = true;
      if (watched?.watch && watched.watch.active === false) {
        markSuperseded({superseded: true, reason_code: 'SUPERVISOR_SUPERSEDED'});
      } else {
        watchEstablished = true;
        supervisorGeneration = watched?.watch?.supervisor_generation
          ?? watched?.recovery_state?.supervisor_generation ?? supervisorGeneration;
        if (Number.isInteger(watched?.sequence)) latest = {...(latest ?? {}), sequence: watched.sequence};
        if (!latest?.status && watched?.status) latest = {...(latest ?? {}), status: watched.status};
        await applyWatchResult(runId, parent, watched, {trigger, supervisorId,
          supervisorGeneration, conversation, parentRunId});
      }
    } catch (cause) {
      if (isSupersededCause(cause)) {
        markSuperseded(cause);
      } else {
        appendReceiptLog({run: runId, step: 'watch_unavailable', operation: 'watch', source: 'plugin',
          reason_code: failureCode(cause, 'WATCH_UNAVAILABLE'), recovery_trigger: trigger,
          supervisor_id: supervisorId, result: 'unsupported'});
      }
    }
    if (superseded) {
      appendReceiptLog({run: runId, step: 'supervisor_superseded', operation: 'watch', source: 'plugin',
        reason_code: exitReason ?? 'SUPERVISOR_SUPERSEDED', recovery_trigger: trigger,
        supervisor_id: supervisorId, supervisor_generation: supervisorGeneration ?? null,
        supervisor_exit: 'superseded', result: 'superseded'});
      return {run_id: runId, status: 'superseded', supervisor_exit: 'superseded',
        reason_code: exitReason ?? 'SUPERVISOR_SUPERSEDED',
        next_action: '同一轮次已有更新的有效监督；本次监督未领取、未收稿，按恢复事件继续。'};
    }

    let replayNotices = [];
    let replayed = false;
    let terminalStatus = null;
    let streamFailure = null;
    try {
      for (let reconnect = 0; reconnect <= 3; reconnect += 1) {
        try {
          const response = await request(`director-events/${runId}`, {conversation}, workSignal, true);
          for await (const status of eventFrames(response)) {
            if (!status || typeof status !== 'object' || Array.isArray(status)) continue;
            latest = status;
            const observed = watchSupported
              ? await observeRunStatus(runId, status, {conversation, parent, trigger}) : null;
            // 首帧/后续帧到达后核对“作业可追踪 + 平台确认当前代次 + 首帧已收到”三条件；缺一不报已建立。
            await establishSupervisorFromStatus(runId, status, {conversation, parent, trigger, supervisorId});
            const watchedState = String(observed?.status ?? '');
            if (status.status !== 'running' || recoveryEndedStatuses.has(watchedState)
              || watchedState === 'paused') {
              terminalStatus = status.status !== 'running' ? status
                : (watchedState ? {...status, status: watchedState} : status);
              // 轮次暂停或结束后不必再保留本轮的提醒；人工停止记录等用户明确继续时清除。
              for (const item of remindOnce) if (item.startsWith(`${runId}:`)) remindOnce.delete(item);
              for (const item of rebuildRecords.keys()) if (item.startsWith(`${runId}:`)) rebuildRecords.delete(item);
              // 轮次结束时等待绑定清理落盘，避免下一次恢复误用已结束任务的旧绑定。
              await Promise.allSettled([...bindingJobs]);
              return replayNotices.length ? {...status, delivery_notices: replayNotices} : status;
            }
            schedule();
            // 先恢复派工再重放暂存：避免磁盘上大量历史暂存拖慢首个事件后的派工，造成作者提前结束而无人接住。
            if (!replayed) {
              replayed = true;
              replayNotices = await replay(runId, conversation, workSignal);
            }
          }
        } catch (cause) {
          if (isSupersededCause(cause) || superseded || workSignal.reason?.superseded) {
            superseded = true;
            exitReason = exitReason ?? 'SUPERVISOR_SUPERSEDED';
            return {run_id: runId, status: 'superseded', supervisor_exit: 'superseded',
              reason_code: exitReason,
              next_action: '同一轮次已有更新的有效监督；本次监督退出且不判任务失败，按恢复事件继续。'};
          }
          if (workSignal.aborted || reconnect === 3) throw toError(error ?? cause);
        }
        if (reconnect < 3) replayNotices = [...replayNotices, ...await replay(runId, conversation, workSignal)];
      }
      throw new Error('平台事件流已中断，可按原工作流编号继续');
    } catch (cause) {
      streamFailure = toError(cause);
      throw cause;
    } finally {
      const exitedByAbort = workSignal.aborted;
      if (wakeTimer) { clearTimeout(wakeTimer); wakeTimer = null; }
      const abortObject = workSignal.reason && typeof workSignal.reason === 'object' ? workSignal.reason : null;
      const abortCode = abortObject?.reason_code ?? abortObject?.details?.reason_code ?? null;
      controller.abort();
      for (const deadline of deadlines.values()) clearTimeout(deadline);
      for (const retry of retryTimers.values()) clearTimeout(retry);
      for (const item of reservations.values()) item.release();
      for (const agent of [...activeTurns.keys()]) {
        for (const pending of pendingsOf(agent)) {
          if (!sameIdentifier(pending.runId, runId)) continue;
          pending.receiving = false;
          removePending(pending);
        }
        if (!pendingsOf(agent).length) {
          currentTurns.delete(agent);
          pendingTurns.delete(agent);
        }
      }
      for (const [agent, task] of assigned) {
        if (task.runId === runId && task.supervisionToken === supervisionToken) clearAssignment(agent);
      }
      await Promise.allSettled([...bindingJobs]);
      const watcherAfter = watcherFor(runId, conversation);
      const exitSlot = supervisorSlots.get(runId);
      const exitJobId = options.jobId ?? exitSlot?.jobId ?? watcherAfter?.supervisor_job_id ?? null;
      const pausedAtExit = terminalStatus?.status === 'paused' || watcherAfter?.status === 'paused'
        || abortCode === 'run_paused';
      const abortExit = abortCode === 'SUPERVISOR_MANUAL_STOP' || abortObject?.manualStop
        ? 'manual_stop'
        : abortCode === 'PLUGIN_RELOADED' || abortObject?.internalStop
          ? 'plugin_reloaded'
          : abortCode === 'HOST_RELEASED' || abortObject?.hostRelease
            ? 'host_released'
            : abortCode === 'run_paused' ? 'run_paused'
              : abortCode === 'run_ended' ? 'run_ended'
                : abortCode === 'SUPERVISOR_SUPERSEDED' ? 'superseded' : null;
      const exitName = superseded || abortExit === 'superseded' ? 'superseded'
        : abortExit ?? (pausedAtExit ? 'run_paused' : terminalStatus ? 'run_ended'
          : exitedByAbort ? 'host_released' : 'stream_ended');
      if (watchSupported || watchEstablished || watcherAfter || exitJobId || abortExit) {
        const hostSender = liveAgent(parent.id)?.id ?? rootLive()?.id
        ?? (agentsRegistryAvailable() ? null : parent.id);
        await recordSupervisorExit(runId, {conversation, supervisorId, supervisorGeneration, trigger,
          exit: exitName, status: terminalStatus?.status ?? latest?.status, terminal: terminalStatus,
          jobId: exitJobId,
          jobOwner: supervisorOwnerValue(exitSlot?.jobOwner) ?? supervisorOwnerValue(watcherAfter?.supervisor_job_owner)
            ?? (exitJobId ? (exitSlot?.owner ?? supervisorOwnerUnowned) : null),
          dispatcher: watcherAfter?.dispatcher ?? parent.id, hostSender,
          lastConfirmedSequence: Number.isInteger(latest?.sequence) ? latest.sequence : undefined,
          reportWatch: watchEstablished && watchSupported,
          detail: streamFailure?.message?.slice(0, 300),
          reasonCode: abortCode ?? (streamFailure ? failureCode(streamFailure, 'WORKFLOW_STREAM_ENDED') : undefined)
        }).catch(() => {});
      }
      const kick = supervisorKicks.get(runId);
      if (kick) supervisorKicks.delete(runId);
    }
  }

  registerTool({
    name: 'woai_get_drama_workflow',
    description: '读取短剧平台配置的完整工作流，取得可用的开工方式、工序依赖、交付要求和审核口径。'
      + '返回带 plugin_build（按插件文件内容计算的构建标识）与 plugin_loaded_at（本次加载时间）、'
      + 'plugin_version，供重载后核对实际加载的插件代码。',
    parameters: {type: 'object', properties: {}, additionalProperties: false},
    output,
    timeoutMs: 15000,
    async execute(_args, execution) {
      const workflow = await query('get_workflow', {}, execution);
      if (workflow?.schema_version !== 1) {
        throw new Error('短剧平台返回了不兼容的工作流格式');
      }
      return {...workflow, plugin_version: version, plugin_build: pluginBuild,
        plugin_loaded_at: pluginLoadedAt};
    },
  });

  registerTool({
    name: 'woai_prepare_drama_workflow',
    description: '按项目和所选采用剧本、导演稿或原文检查短剧工作流开工条件，返回实际起点或待补资料。',
    parameters: {
      type: 'object', additionalProperties: false, required: ['project_id'],
      properties: {
        project_id: {type: 'string', description: '短剧项目编号'},
        episode_id: {type: 'string', description: '采用剧本所属的集编号'},
        script_document_id: {type: 'string', description: '采用剧本编号'},
        director_document_id: {type: 'string', description: '物理世界整理采用的导演稿编号'},
        document_id: {type: 'string', description: '选定原文编号'},
        revision: {type: 'integer', minimum: 1, description: '所选原文、采用剧本或导演稿的修订号'},
        start: {type: 'integer', minimum: 1, description: '原文起始行'},
        end: {type: 'integer', minimum: 1, description: '原文结束行'},
      },
    },
    output,
    timeoutMs: 15000,
    execute(args, execution) {
      return query('prepare_workflow', args, execution);
    },
  });

  registerTool({
    name: 'woai_list_drama_models',
    description: '查询当前 Harness 已接入的服务商和模型清单：按服务商区分同名模型，列出名称、支持的思考等级、'
      + '是否支持关闭或自动、当前选择和可用性依据；只读，不发起推理请求，不回显连接凭证。'
      + '切换模型或思考强度前先刷新清单，并让用户明确选择目标模型、等级和生效范围。',
    parameters: {type: 'object', properties: {}, additionalProperties: false},
    output,
    timeoutMs: 15000,
    isConcurrencySafe: () => true,
    async execute(_args, execution) {
      const catalog = await hostModelCatalog(ctx, execution.agent,
        {resolveCapabilities: 'all', signal: execution.signal});
      const current = currentSelection(execution.agent);
      const known = catalog.items.filter(item => item.capabilities_known);
      return {
        models: catalog.items,
        current: current ? {...current,
          ...(current.reasoningEffort !== undefined
            ? {reasoning_effort: String(current.reasoningEffort),
              reasoning_label: reasoningLabel(current.reasoningEffort)} : {})} : null,
        ...(catalog.failures.length ? {failures: catalog.failures} : {}),
        query_scope: catalog.items.length
          ? `宿主模型注册表返回 ${catalog.items.length} 个模型${catalog.failures.length
            ? `，另有 ${catalog.failures.length} 个服务商清单读取失败` : ''}；`
            + '可用性依据来自宿主清单，本次查询没有向模型发起推理请求'
          : '没有读到宿主模型清单：无法确认当前环境的完整模型范围，不猜等级；'
            + '请让用户直接指定服务商、模型和思考强度',
        note: known.length
          ? `已核对思考能力的模型 ${known.length} 个；其余模型能力未知，切换前再刷新清单或让用户确认等级。`
          : '宿主没有返回思考等级能力：无法核实是否支持关闭或自动，不猜等级。',
      };
    },
  });

  // ---------------------------------------------------------------- 待确认改派与候选稿
  // 待确认改派只登记“谁被邀请接手”，不改变旧责任人；目标会话带真实身份确认后才切换。
  const pendingReassignments = new Map();
  const pendingReassignPrefix = 'drama-pipeline-待确认改派-';
  const pendingReassignFile = (runId, taskId) => join(spool, `${pendingReassignPrefix}${runId}-${taskId}.json`);
  function pendingReassignKey(record) {
    return record?.pending_id || `${record?.run_id}:${record?.task_id}`;
  }
  async function rememberPendingReassign(record) {
    if (!record?.run_id || !record?.task_id) return;
    pendingReassignments.set(pendingReassignKey(record), record);
    if (record.pending_id) {
      pendingReassignments.set(`${record.run_id}:${record.task_id}`, record);
    }
    try {
      await writeAtomic(pendingReassignFile(record.run_id, record.task_id), JSON.stringify(record));
    } catch {
      // 待确认记录落盘失败不改变平台事实；内存与平台记录仍可完成确认。
    }
  }
  async function forgetPendingReassign(record) {
    if (!record) return;
    pendingReassignments.delete(pendingReassignKey(record));
    pendingReassignments.delete(`${record.run_id}:${record.task_id}`);
    if (record.pending_id) pendingReassignments.delete(`${record.run_id}:${record.task_id}:${record.pending_id}`);
    await unlink(pendingReassignFile(record.run_id, record.task_id)).catch(error => {
      if (error.code !== 'ENOENT') throw error;
    });
  }
  async function pendingReassignFor({pendingId, runId, taskId} = {}) {
    const fromMemory = [...new Set(pendingReassignments.values())].filter(item =>
      (!pendingId || sameIdentifier(item.pending_id, pendingId))
      && (!runId || sameIdentifier(item.run_id, runId) || sameIdentifier(item.run_code, runId))
      && (!taskId || sameIdentifier(item.task_id, taskId) || sameIdentifier(item.task_code, taskId)));
    if (fromMemory.length) return fromMemory.sort((a, b) => (b.created_at ?? 0) - (a.created_at ?? 0))[0];
    for (const name of await readdir(spool).catch(() => [])) {
      if (!name.startsWith(pendingReassignPrefix) || !name.endsWith('.json')) continue;
      try {
        const record = JSON.parse(await readFile(join(spool, name), 'utf8'));
        if (!record?.pending_id) continue;
        if (pendingId && !sameIdentifier(record.pending_id, pendingId)) continue;
        if (runId && ![record.run_id, record.run_code].some(id => sameIdentifier(id, runId))) continue;
        if (taskId && ![record.task_id, record.task_code].some(id => sameIdentifier(id, taskId))) continue;
        return record;
      } catch {
        // 损坏的待确认记录不阻断平台确认；平台待确认编号仍是最终依据。
      }
    }
    return null;
  }
  const hostEndedStatuses = new Set(['ended', 'closed', 'terminated', 'aborted', 'deleted', 'disposed',
    'failed', 'error']);
  function hostAgentId(agent) {
    for (const value of [agent?.id, agent?.agentId, agent?.sessionId, agent?.agent_id]) {
      if (typeof value === 'string' && value.trim()) return value.trim();
    }
    return '';
  }
  function hostAgentName(agent) {
    for (const value of [agent?.name, agent?.displayName, agent?.display_name, agent?.title, agent?.label,
      agent?.agentName, agent?.agent_name, agent?.config?.name, agent?.config?.displayName,
      agent?.info?.name, agent?.meta?.name]) {
      if (typeof value === 'string' && value.trim()) return value.trim();
    }
    return '';
  }
  function hostAgentView(agent, fallbackId) {
    return {id: hostAgentId(agent) || fallbackId || '', name: hostAgentName(agent),
      status: typeof agent?.status === 'string' ? agent.status : undefined};
  }
  /**
   * 从宿主读取当前会话清单：精确 ID 以宿主有效会话或子会话树为准；显示名只作查找线索，
   * 命中后仍要换成宿主返回的真实会话 ID 才用于领取与登记。宿主不提供清单能力时明确返回不可解析。
   */
  async function hostSessions(parent, signal) {
    const runtime = ctx.get('subagents') ?? {};
    const agents = ctx.get('agents');
    const byId = new Map();
    const add = (agent, fallbackId) => {
      const view = hostAgentView(agent, fallbackId);
      if (!view.id) return;
      const prior = byId.get(view.id) ?? {};
      byId.set(view.id, {...prior, ...view, name: view.name || prior.name || '',
        status: view.status ?? prior.status});
    };
    if (agents && typeof agents.entries === 'function') {
      for (const [key, agent] of agents.entries()) add(agent, key);
    } else if (agents && typeof agents.values === 'function') {
      for (const agent of agents.values()) add(agent);
    }
    let treeListed = false;
    if (typeof runtime.listDescendants === 'function') {
      try {
        const list = await runtime.listDescendants(parent.id, signal);
        treeListed = Array.isArray(list);
        for (const item of Array.isArray(list) ? list : []) {
          add(item?.agent ?? item, item?.id ?? item?.agentId ?? item?.agent?.id);
        }
      } catch {
        // 宿主清单暂时不可读时按无法解析处理，不把显示名当真实身份。
      }
    }
    const own = liveAgent(parent.id);
    if (own) add(own, parent.id);
    if (parent?.id && !byId.has(parent.id)) add(parent, parent.id);
    const registryHasNames = [...byId.values()].some(item => item.name);
    return {byId, treeListed,
      canResolveAlias: treeListed || registryHasNames || typeof runtime.listAgents === 'function'};
  }
  function targetCandidateList(sessions, excludeId, limit = 12) {
    return [...sessions.values()]
      .filter(item => item && item.id && !sameIdentifier(item.id, excludeId) && !hostEndedStatuses.has(item.status))
      .map(item => ({agent_id: item.id, display_name: item.name || '',
        ...(item.status ? {status: item.status} : {})}))
      .slice(0, limit);
  }
  function resolveDispatchHandoverTarget(runtime, parent, root, id) {
    // 必须用实际宿主会话，不拿请求里的显示名、头部布尔值或本轮旧派工记录当作存在证明。
    const agent = id === parent.id ? parent : callerAgent(id);
    if (!agent || agent.id !== id || hostEndedStatuses.has(String(agent.status ?? '').toLowerCase())) {
      const error = denialError('HANDOVER_TARGET_NOT_VERIFIED：宿主当前找不到可接手的会话，请核对精确编号或先唤醒目标。原负责人未变。',
        {reason_code: 'HANDOVER_TARGET_NOT_VERIFIED'});
      error.code = 'HANDOVER_TARGET_NOT_VERIFIED';
      throw error;
    }
    if (runtime.rootOf(agent)?.id !== root.id) {
      throw denialError('SCOPE_MISMATCH：接手会话不在当前派工树；失联轮次须由管理员向指定会话登记授权。原负责人未变。',
        {reason_code: 'DISPATCH_HANDOVER_SCOPE'});
    }
    assertDispatchAllowed(runtime, agent);
    return {agent_id: agent.id, verified: true, delegate_capable: true, source: 'host_agent_registry'};
  }
  async function verifyOrphanOwnerMissing(runtime, root, owner, signal) {
    function refuse(code, reason) {
      const error = denialError(`${code}：${reason}。没有修改负责人或已收回执。`, {reason_code: code});
      error.code = code;
      throw error;
    }
    if (!owner || !agentsRegistryAvailable() || typeof runtime.listDescendants !== 'function') {
      refuse('ORPHAN_LIVENESS_UNVERIFIED', '宿主无法核实当前负责人，请不要把无法查询当作会话不存在');
    }
    if (liveAgent(owner)) {
      refuse('ORPHAN_OWNER_PRESENT', '当前负责人的宿主会话仍存在，请正常唤醒或转交');
    }
    const lookupSignal = AbortSignal.any([signal, AbortSignal.timeout(6000)]);
    let descendants;
    try {
      descendants = await runtime.listDescendants(root.id, lookupSignal);
    } catch {
      refuse('ORPHAN_LIVENESS_UNVERIFIED', '宿主派工树暂不可读');
    }
    if (!Array.isArray(descendants)) {
      refuse('ORPHAN_LIVENESS_UNVERIFIED', '宿主没有返回可靠的派工树记录');
    }
    if (descendants.some(item => sameIdentifier(hostAgentId(item?.agent ?? item) || hostAgentId(item), owner))) {
      refuse('ORPHAN_OWNER_PRESENT', '派工树中仍有当前负责人的会话记录，请核实是否可以唤醒');
    }
    const reader = ctx.get('sessionQuery');
    if (typeof reader?.observeSession !== 'function') {
      refuse('ORPHAN_LIVENESS_UNVERIFIED', '宿主不能核对离线会话是否可以恢复');
    }
    let session, missing = false;
    try {
      session = await reader.observeSession(owner, {signal: lookupSignal});
      missing = session === null;
    } catch (error) {
      missing = ['SESSION_NOT_FOUND', 'AGENT_NOT_FOUND'].includes(error?.code)
        || /^session (?:with id )?[^\r\n]{0,150} not found$/i.test(String(error?.message ?? '').trim());
      if (!missing) {
        refuse('ORPHAN_LIVENESS_UNVERIFIED', '无法核实当前负责人是否还存在于宿主会话档案');
      }
    }
    if (session) {
      try {
        if (typeof session[Symbol.asyncDispose] === 'function') await session[Symbol.asyncDispose]();
        else session[Symbol.dispose]?.();
      } catch { /* 只释放只读观察 */ }
      refuse('ORPHAN_OWNER_PRESENT', '当前负责人还有可读的宿主会话档案，请核对恢复或正常转交');
    }
    if (!missing) {
      refuse('ORPHAN_LIVENESS_UNVERIFIED', '会话档案查询未给出可确认的“不存在”结果');
    }
    if (liveAgent(owner)) {
      refuse('ORPHAN_OWNER_PRESENT', '核对期间原负责人的宿主会话已经恢复');
    }
    return {agent_id: owner, state: 'not_found', live_registry: true,
      persistent_tree: true, session_query: true};
  }
  /**
   * 改派目标解析结论：verified 才携带真实 ID 与 target_resolution；pending 只送显示名让目标确认；
   * ambiguous/missing/ended 直接拒绝，旧绑定与旧稿保持不动。appointment 是调度者自己的再次确认。
   */
  async function resolveReassignTarget(args, parent, signal) {
    const raw = typeof args.reassign_to === 'string' ? args.reassign_to.trim() : '';
    const displayName = typeof args.reassign_display_name === 'string' ? args.reassign_display_name.trim() : '';
    if (!raw && (displayName || args.confirm_required === true || args.reassign_to != null)) {
      if (!displayName || args.confirm_required !== true) {
        return {mode: 'error', reason_code: 'TARGET_NOT_VERIFIED', candidates: [],
          reason: '请填真实会话编号，或同时传 reassign_display_name 与 confirm_required=true；不会自动改派给调度者。'};
      }
      return {mode: 'pending', label: displayName, display_name: displayName, label_only: true,
        resolution: 'pending_confirmation', candidates: []};
    }
    if (!raw) {
      const self = hostAgentView(liveAgent(parent.id) ?? parent, parent.id);
      return {mode: 'verified', agent_id: parent.id, display_name: displayName || self.name || '',
        resolution: 'self', candidates: []};
    }
    const sessions = await hostSessions(parent, signal);
    const exact = sessions.byId.get(raw) ?? (liveAgent(raw) ? hostAgentView(liveAgent(raw), raw) : null);
    if (exact) {
      if (hostEndedStatuses.has(exact.status)) {
        return {mode: 'error', reason_code: 'TARGET_SESSION_ENDED',
          reason: `目标会话 ${raw} 已结束，不能接手；旧责任人、旧稿与旧绑定保持不动`,
          candidates: targetCandidateList(sessions.byId, parent.id)};
      }
      return {mode: 'verified', agent_id: raw, display_name: displayName || exact.name || '',
        host_display_name: exact.name || '', resolution: 'id', candidates: []};
    }
    const labels = [...new Set([raw, displayName].filter(Boolean))];
    const matches = [...sessions.byId.values()].filter(item =>
      labels.some(label => item.name && (item.name === label || item.name.toLowerCase() === label.toLowerCase())));
    const usable = matches.filter(item => !hostEndedStatuses.has(item.status));
    if (usable.length > 1) {
      return {mode: 'error', reason_code: 'TARGET_AMBIGUOUS',
        reason: `显示名“${displayName || raw}”匹配到多个真实会话，未改派；请用真实会话编号指定接手人`,
        candidates: usable.map(item => ({agent_id: item.id, display_name: item.name || '',
          ...(item.status ? {status: item.status} : {})}))};
    }
    if (usable.length === 1 && matches.length === 1) {
      const target = usable[0];
      return {mode: 'verified', agent_id: target.id, display_name: displayName || target.name || '',
        host_display_name: target.name || '', resolution: 'display_name', candidates: []};
    }
    if (matches.length) {
      return {mode: 'error', reason_code: 'TARGET_SESSION_ENDED',
        reason: `显示名“${displayName || raw}”对应的会话已结束，不能接手；旧责任人、旧稿与旧绑定保持不动`,
        candidates: targetCandidateList(sessions.byId, parent.id)};
    }
    // 宿主能核实时，找不到就是找不到；宿主不能解析显示名时，只登记待确认，不猜真实身份。
    if (sessions.canResolveAlias && args.confirm_required !== true) {
      return {mode: 'error', reason_code: 'TARGET_NOT_FOUND',
        reason: `宿主当前找不到显示名“${displayName || raw}”对应的真实会话，未改派；`
          + '请用真实会话编号指定接手人；若目标在其他对话树或需本人确认，请带 reassign_display_name 与 confirm_required=true 发起待确认改派',
        candidates: targetCandidateList(sessions.byId, parent.id)};
    }
    return {mode: 'pending', label: displayName || raw, display_name: displayName || raw,
      resolution: 'pending_confirmation', candidates: targetCandidateList(sessions.byId, parent.id)};
  }
  function currentTaskAssignment(view, taskId) {
    const bindingsView = Array.isArray(view?.dispatch_bindings) ? view.dispatch_bindings : [];
    const match = bindingsView.find(item => [item?.task_id, item?.task_code, item?.task_short_id]
      .some(id => id && sameIdentifier(id, taskId)));
    if (match) {
      return {author: match.author ?? null,
        writerGeneration: Number.isInteger(match.writer_generation) ? match.writer_generation : undefined};
    }
    const active = (Array.isArray(view?.active) ? view.active : [])
      .find(item => [item?.task_id, item?.task_code, item?.task_short_id].some(id => id && sameIdentifier(id, taskId)));
    return {author: active?.agent ?? active?.author ?? null,
      writerGeneration: Number.isInteger(active?.writer_generation) ? active.writer_generation : undefined};
  }
  async function requestReassign(args, parent, signal) {
    const target = await resolveReassignTarget(args, parent, signal);
    if (target.mode === 'error') {
      const error = denialError(`TARGET_NOT_VERIFIED：${target.reason}`, {reason_code: target.reason_code,
        candidates: target.candidates, target_resolution: {verified: false, candidates: target.candidates}});
      error.code = 'TARGET_NOT_VERIFIED';
      throw error;
    }
    const path = `director-run/${args.run_id}`;
    const view = await request(path + '/snapshot', {conversation: parent.id, dispatcher: parent.id}, signal);
    const current = currentTaskAssignment(view, args.task_id);
    if (target.mode === 'verified' && current.author && sameIdentifier(current.author, target.agent_id)) {
      return {run_id: args.run_id, task_id: args.task_id, already_assigned: true,
        author: target.agent_id, ...(target.display_name ? {display_name: target.display_name} : {}),
        verified: true, reassign: {from: current.author, to: target.agent_id, unchanged: true,
          target_resolution: {agent_id: target.agent_id, display_name: target.display_name || target.agent_id,
            verified: true}},
        next_action: '目标已是当前责任人，本次没有重复改派；请按原绑定与最新任务编号继续交稿。'};
    }
    const expectedSequence = Number.isInteger(args.expected_sequence) ? args.expected_sequence : view.sequence;
    const writerGeneration = Number.isInteger(args.expected_writer_generation)
      ? args.expected_writer_generation : current.writerGeneration;
    if (Number.isInteger(args.expected_writer_generation) && Number.isInteger(current.writerGeneration)
      && args.expected_writer_generation !== current.writerGeneration) {
      throw denialError('VERSION_CONFLICT：当前作者代次已变化，改派未提交；请刷新任务状态后重试。',
        {code: 'VERSION_CONFLICT', current_writer_generation: current.writerGeneration,
          expected_writer_generation: args.expected_writer_generation});
    }
    const base = {conversation: parent.id, dispatcher: parent.id, task_id: args.task_id,
      reason: args.reason.trim(), ...(expectedSequence !== undefined ? {expected_sequence: expectedSequence} : {})};
    let packet;
    if (target.mode === 'pending') {
      packet = await request(path + '/claim', {...base, reassign_to: target.label_only ? null : target.label,
        ...(Number.isInteger(writerGeneration) ? {expected_writer_generation: writerGeneration} : {}),
        reassign_display_name: target.display_name || target.label, confirm_required: true}, signal);
    } else {
      const targetResolution = {agent_id: target.agent_id, display_name: target.display_name || target.agent_id,
        verified: true, ...(target.candidates?.length ? {candidates: target.candidates} : {})};
      packet = await request(path + '/claim', {...base, reassign_to: target.agent_id,
        ...(args.confirm_required === true ? {confirm_required: true} : {}),
        ...(target.display_name ? {reassign_display_name: target.display_name} : {}),
        target_resolution: targetResolution,
        ...(Number.isInteger(writerGeneration) ? {expected_writer_generation: writerGeneration} : {}),
        full_context: true}, signal);
    }
    if (packet?.pending === true || packet?.reassign_pending) {
      const pending = packet.reassign_pending ?? {};
      const record = {pending_id: pending.pending_id, run_id: args.run_id,
        run_code: packet.run_code ?? view.run_code ?? null, task_id: args.task_id,
        task_code: pending.task_code ?? packet.task_code ?? args.task_id,
        conversation: parent.id, dispatcher: parent.id,
        target_label: pending.target_label ?? target.label, display_name: target.display_name || target.label,
        writer_generation: pending.writer_generation ?? current.writerGeneration,
        dispatch_generation: pending.dispatch_generation, expires_at: pending.expires_at,
        created_at: Date.now(), status: pending.status ?? 'pending_target_confirm'};
      await rememberPendingReassign(record);
      appendReceiptLog({run: args.run_id, task: args.task_id, step: 'reassign_pending',
        operation: 'reassign', source: 'plugin',
        reason_code: 'TARGET_CONFIRMATION_REQUIRED', target_label: record.target_label,
        result: 'pending'});
      return {...packet, pending: true, reassign_pending: {
        ...(packet.reassign_pending ?? {}), pending_id: record.pending_id,
        target_label: record.target_label, task_code: record.task_code, expires_at: record.expires_at},
        reassign: {from: current.author ?? null, to: null, pending: true,
          target_label: record.target_label, display_name: record.display_name,
          verified: false, resolution: 'pending_confirmation', task_id: record.task_id,
          task_code: record.task_code},
        next_action: `已登记待确认改派 ${record.pending_id ?? ''}（目标“${record.display_name}”）；`
          + '在目标会话本人确认前，旧责任人、旧稿与旧绑定继续有效。请把待确认编号转交目标会话，'
          + '由目标会话在自己的会话里调用本工具 action=confirm_reassign 并带 pending_id 与真实身份确认；'
          + '目标确认前不要按新责任人交稿。'};
    }
    const platform = dispatchBinding(packet);
    const member = packet?.member_registration ?? {};
    if (!platform?.claimed || !sameIdentifier(platform.author, target.agent_id)) {
      throw new Error('TARGET_NOT_VERIFIED：平台未按宿主核实的真实会话登记接手人，本次未更新本地绑定；'
        + '请刷新任务状态后重新发起改派，旧责任人按平台记录处理');
    }
    if (member.agent && !sameIdentifier(member.agent, target.agent_id)) {
      throw new Error('TARGET_NOT_VERIFIED：平台登记成员与宿主核实的真实会话不一致，本次未更新本地绑定；'
        + '请核对后重新发起改派');
    }
    if (packet?.target?.agent_id && !sameIdentifier(packet.target.agent_id, target.agent_id)) {
      throw new Error('TARGET_NOT_VERIFIED：平台回包目标与宿主核实的真实会话不一致，本次未更新本地绑定');
    }
    const binding = normalizeBinding({runId: platform.run_id ?? args.run_id, task: packet,
      conversation: parent.id, dispatcher: parent.id, platform,
      inputRevision: taskInputRevision(packet),
      establishedAt: assigned.get(current.author)?.binding?.established_at});
    for (const [id, scope] of assigned) {
      if (scope.runId === binding.run_id && sameIdentifier(scope.taskId, binding.task_id)) clearAssignment(id);
    }
    rememberBinding(binding);
    if (target.display_name) {
      binding.author_display_name = target.display_name;
      binding.display_only_fields = {author_display_name: true};
    }
    const record = {run_id: binding.run_id, task_id: binding.task_id, conversation: parent.id,
      dispatcher: parent.id, target_label: target.display_name || target.agent_id};
    await forgetPendingReassign(record);
    rememberAssignment(target.agent_id, {runId: binding.run_id, taskId: binding.task_id,
      binding, manual: true, agent: target.agent_id, task: packet,
      delivery: binding.delivery_mode, conversation: binding.conversation,
      snapshot: taskSnapshot(packet)});
    appendReceiptLog({run: binding.run_id, task: binding.task_id, step: 'reassign_confirmed',
      operation: 'reassign', source: 'plugin', reason_code: 'REASSIGNED',
      writer_generation: platform.writer_generation, target_verified: true, result: 'reassigned'});
    return {...packet,
      reassign: {from: current.author ?? null, to: target.agent_id, display_name: target.display_name || '',
        verified: true, resolution: target.resolution, writer_generation: platform.writer_generation,
        member_registration: packet.member_registration ?? null,
        target_resolution: {agent_id: target.agent_id, display_name: target.display_name || target.agent_id,
          verified: true}},
      next_action: target.agent_id === parent.id
        ? '请按本次资料核对后交稿，放行任务须自行完成自检。'
        : '请将本次完整派工资料送达接手者，由接手者按任务短码、用真实会话身份交稿；'
          + '显示名只作称呼，不用于领取或授权。'};
  }
  async function requestConfirmReassign(args, execution) {
    const agent = execution.agent;
    const parent = agent;
    if (!agent?.id) throw new Error('确认改派需要宿主可信的当前会话身份');
    if (typeof args.run_id !== 'string' || !runPattern.test(args.run_id)) {
      throw new Error('请提供本轮的六位或长轮次编号');
    }
    const pendingId = typeof args.pending_id === 'string' ? args.pending_id.trim() : '';
    if (!pendingId && !args.task_id) {
      throw new Error('确认改派须带 pending_id；如不知道编号，请带 run_id 与 task_id 由插件核对待确认记录');
    }
    const pending = await pendingReassignFor({pendingId: pendingId || undefined, runId: args.run_id,
      taskId: typeof args.task_id === 'string' ? args.task_id.trim() : undefined});
    const effectivePendingId = pendingId || pending?.pending_id;
    if (!effectivePendingId) {
      throw denialError('CONFIRM_REASSIGN_NO_PENDING：没有找到待确认改派记录；请让当前调度者先发起改派，'
        + '由目标会话本人再确认，插件不会凭显示名切换责任人');
    }
    if (pending && sameIdentifier(pending.dispatcher, agent.id)) {
      throw denialError('SCOPE_MISMATCH：待确认改派须由目标会话本人确认，发起改派的调度者不能代目标确认；'
        + '旧责任人、旧稿与旧绑定保持不动');
    }
    const path = `director-run/${pending?.run_id ?? args.run_id}`;
    const body = {conversation: agent.id, pending_id: effectivePendingId,
      ...(pending?.dispatcher ? {dispatcher: pending.dispatcher} : {}),
      ...(Number.isInteger(args.expected_sequence) ? {expected_sequence: args.expected_sequence} : {})};
    const result = await request(path + '/confirm_reassign', body, execution.signal);
    const platform = dispatchBinding(result);
    const member = result?.member_registration ?? {};
    const change = result?.writer_change ?? {};
    if (!platform?.claimed || !platform.author || !sameIdentifier(platform.author, agent.id)) {
      throw new Error('TARGET_NOT_VERIFIED：平台未把真实目标登记为当前作者，本次未登记本地绑定；'
        + '请核对待确认编号与目标会话身份');
    }
    if (member.agent && !sameIdentifier(member.agent, agent.id)) {
      throw new Error('TARGET_NOT_VERIFIED：平台登记成员与确认会话不一致，本次未登记本地绑定');
    }
    if (change.to && !sameIdentifier(change.to, agent.id)) {
      throw new Error('TARGET_NOT_VERIFIED：平台改派记录的目标与确认会话不一致，本次未登记本地绑定');
    }
    const runId = platform.run_id ?? args.run_id;
    const binding = normalizeBinding({runId, task: result, platform,
      conversation: pending?.conversation ?? platform.conversation ?? platform.dispatcher ?? agent.id,
      dispatcher: platform.dispatcher ?? pending?.dispatcher ?? agent.id,
      inputRevision: taskInputRevision(result), executionSession: agent.id});
    for (const [id, scope] of assigned) {
      if (scope.runId === runId && sameIdentifier(scope.taskId, binding.task_id)) clearAssignment(id);
    }
    rememberBinding(binding);
    rememberAssignment(agent.id, {runId: binding.run_id, taskId: binding.task_id, binding, manual: true,
      agent: agent.id, task: result, delivery: binding.delivery_mode,
      conversation: binding.conversation, snapshot: taskSnapshot(result)});
    await forgetPendingReassign(pending ?? {run_id: runId, task_id: binding.task_id});
    appendReceiptLog({run: runId, task: binding.task_id, step: 'reassign_confirmed',
      operation: 'confirm_reassign', source: 'plugin', reason_code: 'REASSIGN_CONFIRMED',
      target_verified: true, writer_generation: platform.writer_generation,
      result: 'confirmed'});
    return {...result, reassign_confirmed: true,
      reassign: {from: change.from ?? pending?.previous_author ?? null, to: agent.id,
        display_name: member.display_name ?? pending?.display_name ?? '', verified: true,
        resolution: 'target_confirmation', writer_generation: platform.writer_generation},
      next_action: '已确认为本任务当前责任人；请按最新绑定与任务编号交稿，'
        + '后续提交用当前真实会话身份作 conversation、dispatch_binding.author 作 agent、dispatch_binding.dispatcher 作 dispatcher。'};
  }

  // ---------------------------------------------------------------- 候选稿查询/确认与内容补取
  // 平台只保存内容指纹；插件按指纹从本地暂存取回正文补阅读差异。取不回时明确说“内容不可用”，
  // 不编造差异；用户坚持按编号选择时须明确带 acknowledge_unavailable。
  async function localCandidateMap(runId, taskId) {
    const aliases = await runAliases(runId);
    const byFingerprint = new Map();
    for (const entry of await spoolEntries(aliases, {raw: true})) {
      const record = entry.record;
      if (!record || typeof record.candidate !== 'string') continue;
      if (record.task_id && !sameIdentifier(record.task_id, taskId)) continue;
      const rawKey = String(record.raw_fingerprint ?? createHash('sha256').update(record.candidate).digest('hex'));
      const normalizedKey = String(record.normalized_fingerprint ?? contentDigest(record.candidate));
      const view = {...record, candidate: record.candidate, spool_file: entry.name};
      byFingerprint.set(rawKey, view);
      byFingerprint.set(normalizedKey, view);
    }
    for (const entry of await spoolEntries(aliases, {raw: false})) {
      const payload = spoolPayload(entry);
      const text = typeof payload?.submission?.result === 'string' ? payload.submission.result
        : payload?.submission?.result === undefined ? null : JSON.stringify(payload.submission.result);
      if (!payload?.submission || text === null) continue;
      if (payload.submission.task_id && !sameIdentifier(payload.submission.task_id, taskId)) continue;
      const rawKey = createHash('sha256').update(text).digest('hex');
      const normalizedKey = contentDigest(text);
      const view = {candidate: text, spool_file: entry.name, ...(payload.meta ?? {})};
      if (!byFingerprint.has(rawKey)) byFingerprint.set(rawKey, view);
      if (!byFingerprint.has(normalizedKey)) byFingerprint.set(normalizedKey, view);
    }
    return {byFingerprint, aliases};
  }
  function firstDifference(left, right) {
    const leftLines = String(left).split('\n');
    const rightLines = String(right).split('\n');
    let prefix = 0;
    while (prefix < leftLines.length && prefix < rightLines.length
      && leftLines[prefix] === rightLines[prefix]) prefix += 1;
    let suffix = 0;
    while (suffix < leftLines.length - prefix && suffix < rightLines.length - prefix
      && leftLines[leftLines.length - 1 - suffix] === rightLines[rightLines.length - 1 - suffix]) suffix += 1;
    const leftFirst = leftLines[prefix] ?? '';
    const rightFirst = rightLines[prefix] ?? '';
    return {common_prefix_lines: prefix, common_suffix_lines: suffix,
      left_lines: leftLines.length, right_lines: rightLines.length,
      first_difference_line: prefix + 1,
      left_excerpt: leftFirst.slice(0, 160), right_excerpt: rightFirst.slice(0, 160)};
  }
  async function candidateReport(runId, taskId, platform, binding) {
    const raw = platform && typeof platform === 'object' ? platform : {};
    const original = Array.isArray(raw.candidates) ? raw.candidates : [];
    const local = await localCandidateMap(runId, taskId);
    const resolved = new Map();
    const candidates = [];
    for (const candidate of original) {
      const code = candidate?.candidate_code ?? candidate?.code ?? null;
      const fingerprints = [candidate?.fingerprint, candidate?.normalized_fingerprint,
        candidate?.content_fingerprint].filter(value => typeof value === 'string' && value);
      let found = null;
      for (const fp of fingerprints) {
        if (local.byFingerprint.has(fp)) { found = local.byFingerprint.get(fp); break; }
      }
      if (!found && code && candidate?.content_ref) {
        const ref = String(candidate.content_ref);
        if (/^[A-Za-z0-9._-]+$/.test(ref)) {
          try {
            const text = await readFile(join(spool, ref), 'utf8');
            const parsed = JSON.parse(text);
            const body = typeof parsed?.candidate === 'string' ? parsed.candidate
              : typeof parsed?.submission?.result === 'string' ? parsed.submission.result
                : parsed?.submission?.result !== undefined ? JSON.stringify(parsed.submission.result) : null;
            if (body !== null) found = {candidate: body, spool_file: ref};
          } catch {
            // content_ref 指向的内容不在本机或不可读：按内容不可用处理，不伪造差异。
          }
        }
      }
      const entry = {...candidate, candidate_code: code,
        ...(code ? {short_code: code} : {}),
        version: {input_revision: candidate?.input_revision ?? raw.input_revision,
          check_version: candidate?.check_version ?? raw.check_version,
          candidate_set_version: raw.candidate_set_version,
          dispatch_generation: raw.dispatch_generation, writer_generation: raw.writer_generation},
        readable_location: {...(candidate?.readable_location ?? {}),
          run_code: raw.run_code ?? candidate?.readable_location?.run_code ?? runId,
          task_code: raw.task_code ?? raw.task_short_id ?? candidate?.readable_location?.task_code ?? taskId,
          phase: raw.phase ?? candidate?.readable_location?.phase,
          submitted_at: candidate?.submitted_at ?? candidate?.readable_location?.submitted_at,
          author: candidate?.author ?? candidate?.submitted_by ?? candidate?.readable_location?.author,
          source: candidate?.source ?? 'staged',
          fingerprint: candidate?.fingerprint ?? candidate?.normalized_fingerprint,
          ...(found?.spool_file ? {local_spool_file: found.spool_file} : {})},
        content_available: Boolean(found?.candidate),
        ...(found?.candidate !== undefined ? {content_length: contentLength(found.candidate),
          content_source: 'local_spool'} : {})};
      resolved.set(code, found?.candidate ?? null);
      candidates.push(entry);
    }
    // 用本地正文补差异：同指纹视为同稿，不同指纹逐行定位首个差异；取不到正文时不生成差异。
    for (const candidate of candidates) {
      const originalDiff = candidate.diff && typeof candidate.diff === 'object' ? candidate.diff : {};
      const own = resolved.get(candidate.candidate_code);
      const others = candidates.filter(item => item.candidate_code !== candidate.candidate_code);
      const comparable = [];
      let diffEntry = null;
      if (own !== null) {
        for (const other of others) {
          const otherBody = resolved.get(other.candidate_code);
          if (otherBody === null || otherBody === undefined) continue;
          const comparison = firstDifference(own, otherBody);
          comparable.push({candidate_code: other.candidate_code, same: own === otherBody, ...comparison});
          if (!diffEntry && own !== otherBody) diffEntry = comparison;
        }
      }
      const diff = own !== null && comparable.length
        ? {...originalDiff, available: true, source: 'plugin_local_spool',
          basis: '本地暂存正文逐行核对（平台只保存内容指纹）',
          ...(diffEntry ?? {first_difference_line: null}),
          comparisons: comparable.map(item => ({candidate_code: item.candidate_code, same: item.same,
            first_difference_line: item.first_difference_line})),
          compare_by: ['normalized_fingerprint', 'fingerprint']}
        : {...originalDiff, available: false,
          source: originalDiff.source ?? 'platform',
          reason: originalDiff.reason ?? (others.length
            ? '本地暂存正文已不可取回，无法生成内容差异；平台仅提供指纹比较'
            : '只有一份候选，无需比较内容差异'),
          compare_by: originalDiff.compare_by ?? ['normalized_fingerprint', 'fingerprint']};
      candidate.diff = diff;
    }
    // 候选集合：有效稿才进入 candidates；确定性退稿、旧修订/旧派工稿与重复同稿进入 excluded，
    // 并给出排除原因。新平台直接返回 excluded；旧平台把退稿仍混在 candidates 时按本机失败记录补标，
    // 让作者看到“哪份已排除、为什么”，重复登记的同稿不重复计数、也不重复要求确认。
    const rejectionValues = [];
    try {
      await ensureRejections();
      rejectionValues.push(...rejectionMap(runId, taskId).values());
    } catch {
      // 失败记录暂时不可读时不影响平台已给出的排除结论。
    }
    const deterministicCodes = new Set(['validation_failed', 'world_snapshot_missing', 'world_snapshot_invalid',
      'world_version_changed', 'world_legacy_residue', 'world_conflict', 'invalid_argument', 'delivery_incomplete',
      'storyboard_sync_conflict', 'validation_failed', 'rejected', 'world_legacy_field_residue',
      'world_snapshot_missing', 'world_snapshot_invalid', 'world_version_changed', 'world_conflict']);
    const exclusionReasons = {
      input_changed: '旧输入修订下的稿件，不进入当前候选',
      dispatch_changed: '旧作者派工下的稿件，不进入当前候选',
      check_version_changed: '旧校验版本下的稿件，需按当前规则重新预检后使用',
      duplicate_content: '与已列候选为同内容重复登记，不重复计数',
    };
    function exclusionLabel(entry) {
      const code = String(entry?.exclusion_reason_code ?? entry?.reason_code ?? '').toLowerCase();
      if (code === 'duplicate_content') return '已排除：重复登记同稿';
      if (deterministicCodes.has(code) || entry?.first_error || entry?.fixable !== undefined) {
        return '已排除：确定性退稿';
      }
      return entry?.needs_precheck ? '已排除：需重新预检' : '已排除，不进入当前候选';
    }
    function exclusionEntry(entry, extra = {}) {
      const fp = entry?.fingerprint ?? entry?.normalized_fingerprint ?? entry?.content_fingerprint ?? null;
      const code = entry?.candidate_code ?? entry?.code ?? extra.candidate_code ?? null;
      const reasonCode = entry?.reason_code ?? entry?.exclusion_reason_code ?? 'EXCLUDED';
      const firstError = entry?.first_error ?? (Array.isArray(entry?.errors) ? entry.errors[0] : null)
        ?? (Array.isArray(entry?.details?.errors) ? entry.details.errors[0] : null);
      const submitted = entry?.submitted_at ?? entry?.excluded_at ?? entry?.at ?? extra.submitted_at ?? null;
      const source = entry?.source ?? extra.source ?? 'staged';
      const result = {...entry, candidate_code: code, ...(code ? {short_code: code} : {}),
        ...(fp ? {fingerprint_short: String(fp).slice(0, 8)} : {}),
        fingerprint: entry?.fingerprint ?? null, normalized_fingerprint: entry?.normalized_fingerprint ?? null,
        source, submitted_at: submitted,
        ...(firstError ? {first_error: firstError} : {}),
        version: {input_revision: entry?.input_revision ?? raw.input_revision,
          check_version: entry?.check_version ?? raw.check_version,
          candidate_set_version: raw.candidate_set_version,
          dispatch_generation: raw.dispatch_generation, writer_generation: raw.writer_generation},
        readable_location: {...(entry?.readable_location ?? {}), run_code: raw.run_code ?? runId,
          task_code: raw.task_code ?? raw.task_short_id ?? taskId, phase: raw.phase ?? entry?.readable_location?.phase,
          submitted_at: submitted, author: entry?.author ?? entry?.submitted_by ?? entry?.readable_location?.author,
          source, fingerprint: fp,
          ...(entry?.content_ref ? {content_ref: entry.content_ref} : {}),
          ...(extra.local_spool_file ? {local_spool_file: extra.local_spool_file} : {})},
        exclusion_reason_code: reasonCode,
        exclusion_reason: entry?.reason ?? entry?.message ?? firstError?.message
          ?? exclusionReasons[String(reasonCode).toLowerCase()] ?? '该稿不进入当前候选，请按排除原因处理',
        excluded: true, selectable: false, ...extra};
      result.exclusion_label = exclusionLabel({...result, first_error: firstError,
        fixable: entry?.fixable});
      return result;
    }
    function candidateFingerprints(candidate, own) {
      return new Set([candidate?.fingerprint, candidate?.normalized_fingerprint,
        candidate?.content_fingerprint, candidate?.raw_fingerprint, own?.fingerprint,
        own?.normalized_fingerprint, own?.raw_fingerprint].filter(value => typeof value === 'string' && value));
    }
    const rawSelected = raw.selected && typeof raw.selected === 'object' ? raw.selected : null;
    const selectedCode = typeof raw.selected === 'string' ? raw.selected
      : raw.selected_candidate_code ?? rawSelected?.candidate_code ?? null;
    const excluded = [];
    const excludedByCode = new Map();
    const excludedByFp = new Map();
    for (const item of Array.isArray(raw.excluded) ? raw.excluded : []) {
      if (!item || typeof item !== 'object') continue;
      const entry = exclusionEntry(item);
      excluded.push(entry);
      if (entry.candidate_code) excludedByCode.set(entry.candidate_code, entry);
      for (const fp of [item.fingerprint, item.normalized_fingerprint, item.content_fingerprint]) {
        if (typeof fp === 'string' && fp) excludedByFp.set(fp, entry);
      }
    }
    for (const candidate of candidates) {
      const own = resolved.get(candidate.candidate_code);
      const fps = candidateFingerprints(candidate, own);
      let matched = candidate.candidate_code ? excludedByCode.get(candidate.candidate_code) : null;
      if (!matched) {
        for (const fp of fps) {
          if (excludedByFp.has(fp)) { matched = excludedByFp.get(fp); break; }
        }
      }
      if (!matched) {
        const local = rejectionValues.find(record => deterministicCodes.has(String(record?.reason_code ?? '').toLowerCase())
          && fps.has(record?.digest));
        if (local) {
          const firstError = local?.details?.first_error
            ?? (Array.isArray(local?.details?.errors) ? local.details.errors[0] : null);
          matched = exclusionEntry({fingerprint: candidate.fingerprint,
            normalized_fingerprint: candidate.normalized_fingerprint,
            input_revision: local.input_revision ?? candidate.input_revision,
            submitted_at: local.at ?? candidate.submitted_at, author: candidate.author ?? candidate.submitted_by,
            source: candidate.source ?? 'staged', content_ref: candidate.content_ref,
            length: local.length ?? candidate.length, reason_code: local.reason_code,
            reason: local.message, first_error: firstError, fixable: true,
            ...(own?.spool_file ? {local_spool_file: own.spool_file} : {})},
            {candidate_code: candidate.candidate_code, local_rejection: true, rejection_at: local.at});
          excluded.push(matched);
        }
      }
      if (matched) {
        candidate.excluded = true;
        candidate.selectable = false;
        candidate.exclusion_reason_code = matched.exclusion_reason_code;
        candidate.exclusion_reason = matched.exclusion_reason;
        candidate.exclusion_label = matched.exclusion_label;
        Object.assign(matched, {
          candidate_code: matched.candidate_code ?? candidate.candidate_code,
          ...(matched.candidate_code ?? candidate.candidate_code
            ? {short_code: matched.candidate_code ?? candidate.candidate_code} : {}),
          fingerprint: matched.fingerprint ?? candidate.fingerprint ?? null,
          normalized_fingerprint: matched.normalized_fingerprint ?? candidate.normalized_fingerprint ?? null,
          source: matched.source ?? candidate.source ?? 'staged',
          submitted_at: matched.submitted_at ?? candidate.submitted_at ?? null,
          readable_location: {...(candidate.readable_location ?? {}),
            ...(matched.readable_location ?? {}),
            ...(candidate.readable_location?.local_spool_file
              ? {local_spool_file: candidate.readable_location.local_spool_file} : {})},
          ...(candidate.diff ? {diff: candidate.diff} : {})});
        matched.exclusion_label = exclusionLabel(matched);
        if (matched.candidate_code) excludedByCode.set(matched.candidate_code, matched);
      }
    }
    // 按规范化内容去重：同内容只保留一份（优先保留已明确选择的那份），其余标为重复登记。
    const groups = new Map();
    for (const candidate of candidates) {
      if (candidate.excluded) continue;
      const key = candidate.normalized_fingerprint ?? candidate.fingerprint
        ?? candidate.content_fingerprint ?? candidate.candidate_code;
      if (!groups.has(key)) groups.set(key, []);
      groups.get(key).push(candidate);
    }
    const keep = new Set();
    for (const group of groups.values()) {
      const chosen = group.find(candidate => candidate.candidate_code === selectedCode) ?? group[0];
      keep.add(chosen);
      for (const candidate of group) {
        if (candidate === chosen) continue;
        candidate.excluded = true;
        candidate.selectable = false;
        candidate.exclusion_reason_code = 'DUPLICATE_CONTENT';
        candidate.exclusion_reason = `与候选 ${chosen.candidate_code ?? chosen.fingerprint_short ?? '同稿'} `
          + '内容相同，属于重复登记，不重复计数';
        candidate.exclusion_label = '已排除：重复登记同稿';
        const duplicate = exclusionEntry({...candidate, reason_code: 'DUPLICATE_CONTENT',
          reason: candidate.exclusion_reason, source: candidate.source, submitted_at: candidate.submitted_at},
          {candidate_code: candidate.candidate_code, duplicate_of: chosen.candidate_code,
            local_spool_file: resolved.get(candidate.candidate_code)?.spool_file ?? undefined});
        duplicate.diff = candidate.diff;
        excluded.push(duplicate);
        if (candidate.candidate_code) excludedByCode.set(candidate.candidate_code, duplicate);
      }
    }
    const effective = candidates.filter(candidate => !candidate.excluded && keep.has(candidate));
    const effectiveFps = new Set();
    for (const candidate of effective) {
      for (const fp of candidateFingerprints(candidate, resolved.get(candidate.candidate_code))) effectiveFps.add(fp);
    }
    const selectedValid = selectedCode
      ? effective.find(candidate => candidate.candidate_code === selectedCode) ?? null : null;
    const selectedExcluded = selectedCode ? excluded.find(entry => entry.candidate_code === selectedCode) ?? null
      : (rawSelected ? excluded.find(entry => [rawSelected.fingerprint, rawSelected.normalized_fingerprint,
        rawSelected.content_fingerprint].filter(Boolean).some(fp => entry.fingerprint === fp
          || entry.normalized_fingerprint === fp)) ?? null : null);
    const selectionStale = Boolean(raw.selection_stale) || Boolean(selectedCode && !selectedValid);
    const availableCount = effective.filter(item => item.content_available).length;
    const contentUnavailable = effective.length > 0 && availableCount === 0;
    const selectedBase = selectedValid ?? (selectedCode && !selectedExcluded
      ? effective.find(item => item.candidate_code === selectedCode) ?? null : null);
    const selected = selectedBase ? {...selectedBase,
      content_available: Boolean(selectedBase.candidate_code && resolved.get(selectedBase.candidate_code)),
      ...(selectedBase.candidate_code && resolved.get(selectedBase.candidate_code) !== null
        && resolved.get(selectedBase.candidate_code) !== undefined
        ? {content_length: contentLength(resolved.get(selectedBase.candidate_code))} : {})} : null;
    let state;
    if (raw.state === 'received') state = 'received';
    else if (contentUnavailable) state = 'content_unavailable';
    else if (selected) state = 'selected';
    else if (!effective.length) state = 'none';
    else if (effective.length > 1) state = 'multiple';
    else state = 'single';
    const needsConfirmation = state === 'multiple' || (selectionStale && effective.length > 0);
    const deterministicExcluded = excluded.filter(entry => entry.exclusion_label === '已排除：确定性退稿').length;
    const oldVersionExcluded = excluded.some(entry =>
      String(entry.exclusion_reason_code ?? '').toLowerCase() === 'check_version_changed');
    const excludedNote = excluded.length
      ? `已排除 ${excluded.length} 份不进入当前候选的稿件${deterministicExcluded
        ? `（其中确定性退稿 ${deterministicExcluded} 份，见 excluded 的排除原因与可读位置）` : ''}；`
        + (oldVersionExcluded ? '旧校验版本下的稿件需按当前规则重新预检后再使用；' : '') : '';
    const defaultNext = state === 'content_unavailable'
      ? '平台只保存内容指纹，本机暂存正文已不可取回，无法生成内容差异；'
        + '可让作者重新交稿后再查询，或核对候选短码、来源、提交时间与版本后明确确认按编号选择'
        + '（确认时带 acknowledge_unavailable=true，平台只记录该确认，不校验正文）。'
      : state === 'multiple'
        ? '存在多份有效候选，必须由授权责任人明确选择候选短码后再确认；确认时带 candidate_set_version。'
        : state === 'selected'
          ? '已明确选择候选；请按返回的预检结果继续交稿，不要再交另一份正文。'
          : state === 'single'
            ? (selectionStale
              ? '原选择已失效（候选已被排除或候选集合已变化）；请按当前有效候选短码重新确认后再交稿，'
                + '确认时带最新的 candidate_set_version。'
              : '仅有一份有效候选；如尚未选择，请带候选短码与 candidate_set_version 确认后再交稿。')
            : state === 'received'
              ? '平台已正式收稿并签发回执；无需再选择候选，只有独立审核结论能走旧回执纠正；改创作稿请负责人预览重跑影响。'
              : '当前没有可选候选；请让作者交完整正文，或先按退稿原因改稿后重交。';
    const base = {...raw, candidates: effective, excluded, selected, state,
      selected_candidate_code: selected?.candidate_code ?? null,
      selection_stale: selectionStale,
      ...(selectedExcluded ? {selected_excluded: {candidate_code: selectedExcluded.candidate_code,
        exclusion_reason: selectedExcluded.exclusion_reason,
        exclusion_label: selectedExcluded.exclusion_label}} : {}),
      candidate_count: candidates.length, effective_candidate_count: effective.length,
      excluded_count: excluded.length,
      ...(contentUnavailable ? {candidate_state: raw.state, content_state: 'unavailable',
        reason_code: 'CANDIDATE_CONTENT_UNAVAILABLE', recoverable: true} : {}),
      content_policy: {...(raw.content_policy ?? {}), stores_body: false, lookup_by: 'content_fingerprint',
        fallback: 'content_ref/local_spool', plugin_local_spool: true}};
    base.candidates = effective.map(item => ({...item, selectable: item.selectable !== false
      && !hostEndedStatuses.has(item.status)}));
    base.next_action = `${excludedNote}${raw.next_action ?? defaultNext}`;
    base.needs_author_confirmation = needsConfirmation;
    return base;
  }
  async function candidateTarget(args, execution) {
    const parent = execution.agent;
    const runtime = ctx.get('subagents');
    const root = parent && runtime ? runtime.rootOf(parent) : null;
    const suppliedRun = typeof args.run_id === 'string' ? args.run_id.trim() : '';
    const suppliedTask = typeof args.task_id === 'string' ? args.task_id.trim() : '';
    if (suppliedRun && !runPattern.test(suppliedRun)) throw new Error('轮次编号格式不正确，请使用六位轮次短编号或历史长编号');
    if (suppliedTask && !taskPattern.test(suppliedTask)) throw new Error('任务编号格式不正确，请使用六位任务短编号或历史任务编号');
    let binding = null;
    let runId = suppliedRun || null;
    let taskId = suppliedTask || null;
    const matchesTask = bindingItem => !suppliedTask
      || [bindingItem.task_id, bindingItem.task_short_id, bindingItem.task_code]
        .some(id => id && sameIdentifier(id, suppliedTask));
    const matchesRun = bindingItem => !suppliedRun
      || [bindingItem.run_id, bindingItem.run_code].some(id => id && sameIdentifier(id, suppliedRun));
    const active = assigned.get(parent?.id);
    if (active?.binding && matchesTask(active.binding) && matchesRun(active.binding)) binding = active.binding;
    if (!binding) {
      let matches = await matchingBindings({...(suppliedRun ? {runId: suppliedRun} : {}),
        ...(suppliedTask ? {taskId: suppliedTask} : {})});
      if (!suppliedRun && !suppliedTask) matches = await matchingBindings({author: parent.id});
      const own = matches.filter(item => !item.author || sameIdentifier(item.author, parent.id));
      if (own.length) matches = own;
      if (matches.length > 1 && (suppliedRun || suppliedTask)) {
        const narrowed = matches.filter(item => !suppliedRun || matchesRun(item))
          .filter(item => !suppliedTask || matchesTask(item))
          .filter(item => parent && sameIdentifier(item.author, parent.id));
        if (narrowed.length === 1) matches = narrowed;
      }
      if (matches.length > 1) {
        throw denialError(`TASK_NOT_IN_RUN：找到多项候选任务，请同时带轮次与任务短码后再查询：`
          + `${matches.map(bindingShortCode).filter(Boolean).join('、')}。本次没有猜测任务。`,
        {candidates: matches.map(bindingShortCode).filter(Boolean)});
      }
      if (matches.length === 1) binding = matches[0];
    }
    if (!binding) {
      if (!suppliedRun && !suppliedTask) throw new Error('请提供轮次编号或任务编号以查询候选稿');
      const dispatcher = root?.id && sameIdentifier(root.id, parent.id) ? parent.id : root?.id ?? parent.id;
      const recovered = await recoverBinding(suppliedRun || suppliedTask, suppliedTask, parent, execution.signal, {
        dispatcher,
        ...(sameIdentifier(parent.id, dispatcher) ? {omitAgent: true} : {}),
      });
      if (recovered.unknown) throw bindingRecoveryError(recovered.cause, {runRef: suppliedRun || suppliedTask,
        taskRef: suppliedTask});
      if (recovered.error) throw recovered.error;
      binding = recovered.binding;
    }
    if (!binding) throw new Error('没有找到该轮次/任务的派工记录，无法查询候选；请先按原轮次继续恢复派工');
    runId = binding.run_id ?? runId;
    taskId = binding.task_id ?? taskId;
    if (!runId || !taskId) throw new Error('派工记录缺少轮次或任务编号，无法查询候选');
    if (suppliedTask && !matchesTask(binding)) throw new Error('TASK_NOT_IN_RUN：任务编号与当前派工记录不一致，请核对后重试');
    if (suppliedRun && !matchesRun(binding)) throw new Error('RUN_NOT_FOUND：轮次编号与当前派工记录不一致，请核对后重试');
    const dispatcher = binding.dispatcher ?? (root?.id ?? parent.id);
    const author = binding.author ?? parent.id;
    return {parent, root, binding, runId, taskId, dispatcher, author, conversation: parent.id};
  }
  function candidatePayload(target, extra = {}) {
    // 候选查询、确认与回读都显式带本项目当前校验版本；平台按“显式 → 任务记录 → 运行唯一 → 流程”
    // 的顺序取值，不能让旧流程版本 1.6.2 把本轮 1.6.2-p0-1 的暂存稿误排为旧版本。
    return {conversation: target.conversation, task_id: target.taskId,
      agent: target.author, dispatcher: target.dispatcher,
      check_version: deliveryValidationVersion,
      ...(target.binding ? {dispatch_binding: target.binding} : {}), ...extra};
  }
  async function queryCandidates(args, execution) {
    const target = await candidateTarget(args, execution);
    const platform = await request(`director-run/${target.runId}/candidates`, candidatePayload(target),
      execution.signal);
    const report = await candidateReport(target.runId, target.taskId, platform, target.binding);
    return {...report, run_id: target.runId, task_id: target.taskId,
      candidate_set_version: report.candidate_set_version ?? platform?.candidate_set_version,
      ...(target.binding ? {binding: {writer_generation: target.binding.writer_generation,
        dispatch_generation: target.binding.dispatch_generation,
        input_revision: target.binding.input_revision}} : {})};
  }
  async function confirmCandidate(args, execution) {
    const target = await candidateTarget(args, execution);
    const candidateCode = typeof args.candidate_code === 'string' ? args.candidate_code.trim() : '';
    if (!candidateCode) throw new Error('请提供要确认的候选短码（可通过查询候选稿取得）');
    if (args.candidate_set_version === undefined || args.candidate_set_version === null
      || String(args.candidate_set_version).trim() === '') {
      throw new Error('确认候选须带 candidate_set_version；请先查询候选稿并按当前版本提交，避免确认已过期的候选集合');
    }
    let current = null;
    try {
      const platform = await request(`director-run/${target.runId}/candidates`, candidatePayload(target),
        execution.signal);
      current = await candidateReport(target.runId, target.taskId, platform, target.binding);
    } catch (cause) {
      // 查询只为补取内容与核对版本；查询失败时仍把确认交给平台事务校验，不凭本地猜测放行。
      if (cause?.code && ['RUN_NOT_FOUND', 'TASK_NOT_IN_RUN', 'AUTHORIZATION_EXPIRED', 'INVALID_ARGUMENT']
        .includes(cause.code)) throw cause;
    }
    const chosen = current?.candidates?.find(item => item.candidate_code === candidateCode) ?? null;
    // 确认失败/版本冲突时把平台当前候选集合完整回给调用方：短码、集合版本、排除项与原因、选择与下一步。
    const currentMeta = current ? {
      check_version: current.check_version ?? deliveryValidationVersion,
      check_version_source: current.check_version_source ?? 'plugin_explicit',
      candidate_set_version: current.candidate_set_version ?? null,
      candidates: current.candidates ?? [], excluded: current.excluded ?? [],
      candidate_count: current.candidate_count ?? current.candidates?.length ?? 0,
      effective_candidate_count: current.effective_candidate_count ?? current.candidates?.length ?? 0,
      excluded_count: current.excluded_count ?? current.excluded?.length ?? 0,
      selected: current.selected ?? null, selected_candidate_code: current.selected_candidate_code ?? null,
      selection: current.selection ?? null, selection_history: current.selection_history ?? [],
      selection_stale: Boolean(current.selection_stale), state: current.state ?? null,
      raw_staging: current.raw_staging ?? [], raw_staging_count: current.raw_staging_count ?? 0,
      needs_author_confirmation: current.needs_author_confirmation} : {};
    if (current && !chosen) {
      const dropped = current.excluded?.find(item => item.candidate_code === candidateCode
        || item.short_code === candidateCode) ?? null;
      if (dropped) {
        return {confirmed: false, reused: false, code: 'CANDIDATE_EXCLUDED',
          reason: `候选 ${candidateCode} 已被排除，不进入当前候选集合：${dropped.exclusion_reason ?? '已排除'}；`
            + '未提交确认，旧选择不会生效。',
          ...currentMeta, excluded_candidate: dropped,
          next_action: dropped.exclusion_label === '已排除：确定性退稿'
            ? '请按退稿原因修改正文后重新交稿；新稿会按当前版本重新登记为候选，不要确认已排除的旧稿。'
            : '请重新查询候选稿，按当前有效候选与最新 candidate_set_version 选择。'};
      }
      return {confirmed: false, reused: false, code: 'CANDIDATE_NOT_FOUND',
        reason: `候选短码 ${candidateCode} 不在当前候选集合中（当前集合版本 ${current.candidate_set_version ?? '未知'}）；`
          + '请重新查询候选稿后再选择，未提交确认。',
        ...currentMeta,
        next_action: '重新查询候选稿，按当前候选短码与 candidate_set_version 选择；旧选择已失效。'};
    }
    if (current && String(current.candidate_set_version ?? '') !== String(args.candidate_set_version)) {
      return {confirmed: false, reused: false, code: 'CANDIDATE_SET_CHANGED',
        reason: `候选集合已变化：提交的版本是 ${args.candidate_set_version}，当前版本是 `
          + `${current.candidate_set_version ?? '未知'}；本次确认未提交，请按当前候选重新选择。`,
        ...currentMeta,
        next_action: '按当前候选列表重新选择候选短码，并带最新 candidate_set_version 再确认。'};
    }
    const unavailable = Boolean(current && chosen && !chosen.content_available
      && (current.state === 'content_unavailable' || chosen.content_available === false));
    const acknowledge = args.acknowledge_unavailable === true;
    if (unavailable && !acknowledge) {
      return {confirmed: false, reused: false, code: 'CANDIDATE_CONTENT_UNAVAILABLE',
        recoverable: true, ...currentMeta,
        reason: `候选 ${candidateCode} 的正文已无法从本机暂存取回，无法核对内容差异；本次未确认。`
          + '可让作者重新交稿后再查询，或核对候选短码、来源、提交时间与版本后，带 acknowledge_unavailable=true 明确确认按编号选择。',
        next_action: '需要明确确认：如仍按该候选短码交稿，请带 acknowledge_unavailable=true 再次调用确认；'
          + '平台只记录该确认，不校验正文，请先核对可读位置中的来源、提交时间与作者。'};
    }
    const body = candidatePayload(target, {candidate_code: candidateCode,
      candidate_set_version: args.candidate_set_version,
      ...(acknowledge ? {acknowledge_unavailable: true} : {}),
      ...(typeof args.reason === 'string' && args.reason.trim() ? {reason: args.reason.trim()} : {}),
      ...(Number.isInteger(args.expected_sequence) ? {expected_sequence: args.expected_sequence} : {})});
    try {
      const confirmed = await request(`director-run/${target.runId}/confirm_candidate`, body, execution.signal);
      appendReceiptLog({run: target.runId, task: target.taskId, step: 'candidate_confirmed',
        operation: 'confirm_candidate', source: 'plugin', reason_code: confirmed?.reused ? 'CANDIDATE_REUSED' : 'CANDIDATE_SELECTED',
        candidate_code: candidateCode, candidate_set_version: confirmed?.candidate_set_version
          ?? args.candidate_set_version, acknowledge_unavailable: acknowledge || undefined, result: 'confirmed'});
      return {...confirmed, confirmed: true,
        candidate_set_version: confirmed?.candidate_set_version ?? args.candidate_set_version,
        ...(acknowledge ? {acknowledge_unavailable: true} : {}),
        next_action: confirmed?.next_action
          ?? (confirmed?.reused ? '该选择此前已确认，本次沿用同一选择，未重复写入；继续预检/提交即可。'
            : '选择已记录；下一步按当前候选与版本做预检并交稿，不要再交另一份正文。')};
    } catch (cause) {
      const code = cause?.code ?? 'CONFIRM_FAILED';
      if (['CANDIDATE_SET_CHANGED', 'CANDIDATE_NOT_FOUND', 'ALREADY_RECEIVED', 'VERSION_CONFLICT',
        'AUTHORIZATION_EXPIRED', 'SCOPE_MISMATCH', 'AUTHOR_MISMATCH'].includes(code)) {
        appendReceiptLog({run: target.runId, task: target.taskId, step: 'candidate_confirm_rejected',
          operation: 'confirm_candidate', source: 'plugin', reason_code: code,
          candidate_code: candidateCode, candidate_set_version: args.candidate_set_version,
          response_reason: String(cause.message ?? '').slice(0, 200), result: 'rejected'});
        const details = cause.details && typeof cause.details === 'object' ? cause.details : {};
        // 平台拒绝时已带最新候选集合/版本/排除项/选择；原样回传，避免调用方只能看到一句失败原因。
        const detail = {...(details.details && typeof details.details === 'object' ? details.details : {}),
          ...details};
        return {...detail, confirmed: false, reused: false, code,
          reason: String(cause.message ?? '').slice(0, 400),
          candidate_set_version: detail.candidate_set_version ?? detail.latest_candidate_set_version ?? null,
          candidates: detail.candidates ?? [], excluded: detail.excluded ?? [],
          selected: detail.selected ?? null,
          check_version: detail.check_version ?? deliveryValidationVersion,
          next_action: detail.next_action
            ?? '候选集合或授权已变化；请重新查询候选稿，按当前候选与版本重新选择。'};
      }
      throw cause;
    }
  }

  /** 校验派工身份和层级，处理不创建轮次的查询与动作；其余返回平台受理后的视图。 */
  async function prepareWorkflow(args, execution, requestId) {
    const parent = execution.agent;
    const runtime = ctx.get('subagents');
    const {signal} = execution;
    const root = parent && runtime ? runtime.rootOf(parent) : null;
    if (!parent || !runtime || !root) {
      throw new Error('请在可派工的 Harness 对话中开工');
    }
    // 确认接手、候选查询/确认与恢复状态不创建子会话，叶子目标会话也可以调用；先于派工层级检查。
    if (args.action === 'confirm_reassign') {
      return {result: await requestConfirmReassign(args, execution)};
    }
    if (['candidates', 'delivery_candidates'].includes(args.action)) {
      return {result: await queryCandidates(args, execution)};
    }
    if (['confirm_candidate', 'confirm_delivery_candidate'].includes(args.action)) {
      return {result: await confirmCandidate(args, execution)};
    }
    if (args.action === 'recovery') {
      return {result: await recoveryStatus(args, execution)};
    }
    // 只有还能创建下一层的 Agent 能派工；开工和续跑同一口径，由宿主当前最深层级决定。
    assertDispatchAllowed(runtime, parent);
    if (args.action === 'reassign') {
      if (!runPattern.test(args.run_id ?? '') || !taskPattern.test(args.task_id ?? '') || !args.reason?.trim()) {
        throw new Error('改派须指定轮次编号、任务编号与原因');
      }
      if (typeof args.dispatcher === 'string' && args.dispatcher.trim()
        && !sameIdentifier(args.dispatcher.trim(), parent.id)) {
        throw new Error('改派只更换任务作者，不更换调度者；更换调度者请使用 takeover（管理员恢复调度权另走平台恢复入口）');
      }
      return {result: await requestReassign(args, parent, signal)};
    }
    // 发起与续跑随请求提交主 Agent 选定的执行设置、用户明确授权和宿主模型清单；
    // 开工预览同样带上，用户能在预览里看到将要使用的模型和缺项。
    // 旧写法若只传“预览接管原轮”，不许再打到会真的换人的普通接管路由。
    // 可以安全地把无目标、无授权号的只读预览交给专用入口，权限仍由宿主和平台核对。
    const compatibilityPreview = args.action === 'takeover' && !args.handover_id && !args.dispatcher
      && args.recover_orphan !== true;
    const orphanRecovery = args.action === 'recover_orphan'
      || (args.action === 'takeover' && args.recover_orphan === true) || compatibilityPreview;
    const takeoverPreview = compatibilityPreview || (orphanRecovery && args.preview_only !== false);
    if (args.action === 'takeover' && args.preview_only === true && !orphanRecovery) {
      const nextAction = '正常交接由当前负责人用 transfer 加 preview_only=true 查看影响；带 handover_id 的接管确认是正式操作。若旧负责人失联或错绑，请由原派工主会话本人调用 woai_recover_orphaned_run。';
      throw denialError('TAKEOVER_PREVIEW_WRONG_ACTION：普通 takeover 不支持这类预览；本次没有发送请求，也没有换人。' + nextAction,
        {reason_code: 'TAKEOVER_PREVIEW_WRONG_ACTION', next_action: nextAction});
    }
    let settings = {};
    const settingsAction = !['knowledge', 'overview', 'takeover', 'recover_orphan', 'transfer', 'correct',
      'need_material', 'abandon_run'].includes(args.action) && !(args.stage === 'image' && !args.run_id);
    if (settingsAction) {
      const prepared = await settingsRequestFields(ctx, parent, args, {signal, platform: platformInfo, root});
      if (prepared.error) throw new Error(prepared.error);
      settings = prepared.fields;
    }
    if (args.action === 'knowledge') {
      const input = args.knowledge ?? {};
      if (!args.project_id || !input.action || input.payload || input.clip ||
          (input.project_id && input.project_id !== args.project_id)) {
        throw new Error('请选择项目，并在 knowledge 中直接填写知识中心动作和参数');
      }
      if (input.action.startsWith('kb_')) {
        return {result: await request('write', {...input, project_id: args.project_id, conversation: parent.id}, signal)};
      }
      if (!['directory','search','read','batch_read','detail','state','relations','migrate_preview'].includes(input.action)) {
        throw new Error('请选择知识中心查询动作');
      }
      return {result: await request('query', {...input, resource: 'kb', project_id: args.project_id}, signal)};
    }
    if (['takeover', 'recover_orphan', 'transfer', 'correct', 'need_material'].includes(args.action)) {
      // B5/B6/B12：接管、独立审核交接、旧回执纠正与缺料等待。dispatcher 是宿主里的实际调度者会话标识。
      if (typeof args.run_id !== 'string' || !runPattern.test(args.run_id)) {
        throw new Error('请提供本轮的六位或长轮次编号');
      }
      const caller = parent.id;
      const target = typeof args.dispatcher === 'string' && args.dispatcher.trim()
        ? args.dispatcher.trim() : caller;
      const canDelegate = dispatchLimit(runtime) === undefined || delegationDepth(parent) < dispatchLimit(runtime);
      if (args.requested_by && args.requested_by !== caller) {
        throw denialError('SCOPE_MISMATCH：发起身份必须是当前宿主会话，不能用其他人的会话编号代发。');
      }
      const common = {conversation: caller, requested_by: caller, delegate_capable: canDelegate};
      const task = {};
      if (['correct', 'need_material'].includes(args.action)) {
        if (typeof args.task_id !== 'string' || !taskPattern.test(args.task_id)) {
          throw new Error('请提供本任务的任务编号');
        }
        task.task_id = args.task_id;
      }
      let body;
      // 用独立平台动作。旧后端遇到未知动作会拒绝，绝不能把预览当成普通接管。
      let platformAction = args.action;
      if (args.action === 'takeover' || orphanRecovery) {
        if (orphanRecovery && (target !== caller || root.id !== caller || args.handover_id)) {
          throw denialError('主动接管须由最外层原派工主会话本人发起；不能指定他人、转给子代理或混用授权号。');
        }
        if (orphanRecovery && !takeoverPreview && (typeof args.project_id !== 'string' || !args.project_id.trim()
          || typeof args.reason !== 'string' || !args.reason.trim())) {
          throw denialError('INVALID_ARGUMENT：正式主动接管须填写预览核对过的项目、原轮次及明确原因；本次没有换人。');
        }
        if (args.handover_id && target !== caller) {
          throw denialError('SCOPE_MISMATCH：接管授权只能由指定接手人本人确认。');
        }
        body = {...common, dispatcher: target,
          target_resolution: resolveDispatchHandoverTarget(runtime, parent, root, target),
          ...(args.handover_id ? {handover_id: args.handover_id} : {}),
          ...(args.project_id ? {project_id: args.project_id} : {}),
          ...(args.reason ? {reason: args.reason} : {})};
        if (orphanRecovery) {
          platformAction = 'orphan_takeover';
          if (takeoverPreview && !body.reason?.trim()) body.reason = '预览原负责人错绑或失联能否接回';
          const preview = await request(`director-run/${args.run_id}/${platformAction}`,
            {...body, preview_only: true}, signal);
          const recoveryEntry = {tool: orphanRecoveryToolName, run_id: args.run_id,
            ...(preview?.project_id ? {project_id: preview.project_id} : args.project_id ? {project_id: args.project_id} : {})};
          if (preview?.reused) return {result: {...preview, preview: true,
            recovery_entry: recoveryEntry,
            next_action: '当前主会话已是负责人；本次未换人。如仍未推进，按原轮次恢复监督。'}};
          if (preview?.status !== 'orphan_probe') {
            throw denialError('ORPHAN_PREVIEW_UNVERIFIED：平台未返回专用主动接管预览结果，没有换人；不要改用普通 takeover。');
          }
          const ownerProbe = await verifyOrphanOwnerMissing(runtime, root, preview.dispatcher, signal);
          if (takeoverPreview) {
            return {result: {...preview, status: 'orphan_ready', preview: true, assigned: false,
              recovery_entry: recoveryEntry,
              next_action: '已核实可主动接管。预览未换人；用户明确确认后，由本主会话用 woai_recover_orphaned_run，带上回包里的项目、原轮次及原因，并填 confirm=true。不要让子代理提交。'}};
          }
          body.owner_probe = ownerProbe;
          body.expected_takeover_generation = preview.takeovers;
        }
      } else if (args.action === 'transfer') {
        if (args.task_id && !args.dispatcher) {
          throw new Error('交接更换整轮调度者，不会改派单个审核员。任务未领取时，请当前负责人只传原 run_id 恢复调度，不填 action；确需交接请明确指定有派工资格的非作者 dispatcher。');
        }
        body = {...common, dispatcher: target,
          target_resolution: resolveDispatchHandoverTarget(runtime, parent, root, target),
          ...(args.reason ? {reason: args.reason} : {}),
          ...(args.author_session_id ? {author_session_id: args.author_session_id} : {}),
          ...(Number.isInteger(args.expected_revision) ? {expected_revision: args.expected_revision} : {}),
          ...(args.preview_only ? {preview_only: true} : {})};
      } else if (args.action === 'correct') {
        if (!['placeholder', 'trial', 'missing_material'].includes(args.invalid_kind)) {
          throw new Error('仅可纠正独立审核结论：placeholder、trial 或 missing_material。已收创作稿冲突请由负责人核对并预览对应阶段的重跑影响。');
        }
        body = {...common, dispatcher: caller, ...task,
          ...(args.expected_receipt_id ? {expected_receipt_id: args.expected_receipt_id} : {}),
          invalid_kind: args.invalid_kind, invalid_scope: args.invalid_scope ?? 'whole',
          reason: args.reason ?? '', ...(args.upstream_changed ? {upstream_changed: true} : {})};
      } else {
        body = {...common, dispatcher: caller, ...task,
          missing: Array.isArray(args.missing) ? args.missing : [],
          ...(Array.isArray(args.clauses) ? {clauses: args.clauses} : {}),
          ...(args.reason ? {reason: args.reason} : {})};
      }
      const result = await request(`director-run/${args.run_id}/${platformAction}`, body, signal);
      // 平台识别的失效原因与人工声明不一致时提示人工复核，不自行改写平台记录。
      if (args.action === 'correct' && result?.correction?.detected_mismatch === true) {
        return {result: {...result, note: '平台识别的失效原因与人工声明不一致，需人工复核；'
          + '原回执已保留，纠正范围以平台记录为准'}};
      }
      // 接管成功后立即核对本轮授权范围内是否还有待推进任务；未登记恢复记录时交由接管事件继续。
      if (['takeover', 'recover_orphan', 'transfer'].includes(args.action) && !args.preview_only && !result?.reused
          && result?.status === 'running' && result?.run_id && sameIdentifier(result.dispatcher, target)) {
        const actor = liveAgent(target);
        if (actor) {
          await loadRecoveryState();
          const entry = {run_id: result.run_id, conversation: target, dispatcher: target,
            active: true, status: 'running', owner: target, source: 'handover',
            takeover_generation: result.takeovers, updated_at: new Date().toISOString()};
          recoveryWatchersFor(target).set(result.run_id, entry);
          await persistRecoveryState(target);
          scheduleRecoveryForAgent(actor, {trigger: 'takeover', runId: result.run_id});
        } else result.next_action = '已交接调度权，接手方尚未上线。上线后按原 run_id 恢复监督，不重开轮次。';
      }
      return {result};
    }
    if (args.action === 'overview') {
      // dispatcher 为平台可选的当前调度者身份；拿不到宿主身份时省略，后端未启用该字段时忽略。
      const overview = await query('list', {resource: 'workflow_status', project_id: args.project_id,
        conversation: parent.id, dispatcher: parent.id}, execution);
      const recovery = await recoveryOverviewFor(execution?.agent ?? parent).catch(() => null);
      return {result: recovery ? {...overview, recovery} : overview};
    }
    if (args.action === 'preview') {
      // 只读预览：显示实际起点、采用稿与修订、派发口径、自动接续范围、模型和缺项，不创建轮次。
      const view = await request('director-run/start', {...args, ...settings, conversation: parent.id,
        dispatcher: parent.id, request_id: requestId, preview_only: true}, signal);
      return {result: {
        ...(view.task_settings_text ? {} : settings.task_settings
          ? {task_settings: settings.task_settings,
            task_settings_text: executionSettingsText(settings.task_settings)} : {}),
        ...displayStartView(view)}};
    }
    if (['set_serial_plan', 'abandon_run', 'rerun_stage'].includes(args.action)) {
      if (args.action === 'set_serial_plan' && !args.stop &&
          (!Number.isInteger(args.script_target) || !Number.isInteger(args.downstream_target))) {
        throw new Error('请明确剧本和下游各做到第几集，只写剧本时下游填 0');
      }
      const result = await request('write', {...args, ...settings, conversation: parent.id}, signal);
      if (result.preview || result.status === 'waiting') return {result};
      if (args.action === 'set_serial_plan') {
        runConversations.add(parent.id);
        return {started: {view: result, parent, args, requestId, kind: 'serial',
          settings: settings.task_settings, settingsText: settings.task_settings
            ? executionSettingsText(settings.task_settings) : null,
          authorization: settings.task_settings_authorization ?? null,
          availableModels: settings.available_models ?? null}};
      }
      if (args.action === 'rerun_stage' && result.run_id) {
        runConversations.add(parent.id);
        return {started: {view: result, parent, args, requestId, kind: 'rerun',
          settings: settings.task_settings, settingsText: settings.task_settings
            ? executionSettingsText(settings.task_settings) : null,
          authorization: settings.task_settings_authorization ?? null,
          availableModels: settings.available_models ?? null}};
      }
      return {result};
    }
    if (args.stage === 'image' && !args.run_id) {
      const scope = {...args, conversation: parent.id};
      let status = await request('director-image-jobs', scope, signal);
      while (args.wait_for_images && status.status === 'generating') {
        const stream = await request('director-image-events', scope, signal, true);
        if (!stream?.body) return {result: stream};
        for await (const view of eventFrames(stream)) status = view;
        if (status.status === 'waiting') status = await request('director-image-jobs', scope, signal);
      }
      return {result: {...status, stage: 'image', run_id: args.image_preparation_run_id}};
    }
    if (args.run_id) pendingPrefix(args.run_id);
    runConversations.add(parent.id);
    // 只恢复当前节点、放行即停：恢复范围按同一套拼写发给平台，登记与清除都用平台解析后的内部编号。
    const recoverOnly = args.recover_only === true;
    // 恢复范围两种历史拼写含义一致：统一带 only_current，同时保留旧字段名兼容旧服务端。
    const recoverFields = recoverOnly ? {only_current: true, recover_only: true, stop_after_release: true} : {};
    const status = args.run_id
      ? await request(`director-run/${args.run_id}/resume`, {conversation: parent.id, dispatcher: parent.id,
        ...(args.task_id ? {task_id: args.task_id} : {}),
        ...settings, ...recoverFields}, signal)
      : await request('director-run/start', {...args, ...settings, conversation: parent.id, dispatcher: parent.id,
        request_id: requestId, ...recoverFields}, signal);
    // 平台返回的内部轮次编号才是恢复范围和停止记录的对象；输入的长/短编号同时保留为别名。
    const platformRunId = status?.run_id ?? status?.run?.run_id ?? null;
    const runAliases = runIdentityIds(platformRunId, status?.code, args.run_id);
    const previousAliases = runIdentityIds(args.run_id);
    if (recoverOnly) rememberRecoverOnly(...runAliases);
    else forgetRecoverOnly(...runAliases, ...previousAliases);
    // 用户明确续跑原轮次：清除本轮的自动唤醒停止记录，恢复派工；长/短编号任一枚举都能清到。
    clearUserStopped(...runAliases, ...previousAliases);
    return {started: {view: displayStartView(status), parent, args, requestId,
      settings: settings.task_settings, settingsText: settings.task_settings
        ? executionSettingsText(settings.task_settings) : null,
      authorization: settings.task_settings_authorization ?? null,
      availableModels: settings.available_models ?? null,
      recoverOnly, platformRunId, runAliases,
      kind: recoverOnly ? 'recover' : args.through ? 'through' : 'single'}};
  }

  /** 已结束或暂停的同步结果也带上本次发起设置、授权和模型清单，用户能看到实际用了什么。 */
  function withSettingsView(view, started) {
    if (!view || typeof view !== 'object' || view.error) return view;
    const settings = view.task_settings ?? started.settings ?? null;
    const fields = {
      ...(settings && !view.task_settings ? {task_settings: settings} : {}),
      ...(settings && !view.task_settings_text && !view.task_settings
        ? {task_settings_text: started.settingsText ?? executionSettingsText(settings)} : {}),
      ...(started.authorization && !view.task_settings_authorization
        ? {task_settings_authorization: started.authorization} : {}),
      ...(started.availableModels?.length && !view.available_models
        ? {available_models: started.availableModels} : {}),
    };
    return Object.keys(fields).length ? {...view, ...fields} : view;
  }

  /** 平台在派工前核对执行设置未通过：原样展示阻塞项、保留轮次，不重试派工、不改用其他模型。 */
  function blockedStatus(status) {
    if (!status || status.status !== 'blocked') return status;
    const reasons = Array.isArray(status.blocked) ? status.blocked.filter(Boolean)
      : typeof status.blocked === 'string' && status.blocked ? [status.blocked] : [];
    return {...status,
      blocked: reasons,
      status_label: '派工前核对未通过',
      status_text: `派工前执行设置核对未通过：${reasons.length ? reasons.join('；') : '平台没有说明原因'}。`
        + '本轮次和已收成果已保留，不会重试派工，也不会改用其他服务商或默认模型；'
        + '请让用户重新选择可用的服务商、模型和思考强度后再继续。'};
  }

  /** 从平台受理后的视图继续收稿、连续开工和串链；工具调用与后台任务共用这一段。 */
  async function completeWorkflow(started, execution) {
    return withSettingsView(await completeWorkflowInner(started, execution), started);
  }

  async function completeWorkflowInner(started, execution) {
    const {view: rawView, parent, args, requestId, kind} = started;
    const status = blockedStatus(rawView);
    const {signal} = execution;
    if (kind === 'serial') return followSerial(status, execution);
    if (kind === 'rerun') {
      return {...status, execution: await runWorkflow({run_id: status.run_id}, execution, requestId)};
    }
    if (kind === 'through') {
      return runThrough({...args, wait_for_images: true}, execution, requestId, status);
    }
    const followContext = {jobId: execution?.jobId ?? null,
      actor: execution?.actor ?? (execution?.jobId ? null : execution?.agent) ?? null,
      // 同步执行（当前回合内）时调用工具的主对话此刻确实在线；后台作业里 actor 只是受理时快照，须按注册表重新核对。
      actorCurrent: !execution?.jobId, rootSession: execution?.rootSessionId ?? null};
    if (!status.review_runs) {
      const view = await followWorkflow(status, parent, signal, followContext);
      if (status.batch_waiting?.length && view.documents) {
        return {...view, documents: {...view.documents, waiting: [...(view.documents.waiting ?? []), ...status.batch_waiting]}};
      }
      // 只恢复当前节点、放行即停：本节点放行后就返回，不自动接续分镜等后续工序。
      if (kind === 'recover' || started.recoverOnly) return view;
      return followSerial(await saveBatchDelivery(view), execution);
    }
    const reviews = await Promise.all(status.review_runs.map(review => followWorkflow(review, parent, signal,
      followContext)));
    const pending = reviews.find(review => review.status !== 'released');
    const frames = reviews.flatMap(review => review.documents?.keyframes ?? []);
    return {...(pending ?? reviews[0]), review_runs: reviews, receipts: reviews.flatMap(review => review.receipts ?? []),
      documents: {keyframes: [...new Map(frames.map(frame => [frame.id, frame])).values()],
        waiting: [...reviews.flatMap(review => review.documents?.waiting ?? []), ...(status.batch_waiting ?? [])]}};
  }

  async function runWorkflow(args, execution, requestId) {
    const prepared = await prepareWorkflow(args, execution, requestId);
    return 'result' in prepared ? prepared.result : completeWorkflow(prepared.started, execution);
  }

  /** 一段可读的进度摘要，用于开工受理结果和后台任务完成通知。 */
  function workflowSummary(view) {
    if (!view) return '没有返回结果';
    const parts = [];
    if (view.status) parts.push(`状态 ${view.status}`);
    if (view.stage) parts.push(`阶段 ${view.stage}`);
    if (view.code || view.run_id) parts.push(`轮次 ${view.code ?? view.run_id}`);
    if (view.missing?.length) parts.push(`缺项 ${view.missing.join('；')}`);
    if (view.waiting?.length && !view.missing?.length) parts.push(`等待 ${view.waiting.join('；')}`);
    return parts.join('，') || '已完成';
  }

  function acceptedResult(started, jobId, deduplicated, extra = {}) {
    const view = started.view ?? {};
    const statusLabels = {running: '执行中', released: '已放行', paused: '等待补交或继续',
      waiting: '等待条件', ready: '可继续', disconnected: '连接中断', abandoned: '已废弃',
      blocked: '派工前核对未通过'};
    const watcher = extra.watcher ?? (view.run_id ? watcherFor(view.run_id) : null);
    const lifecycle = lifecycleView(watcher);
    const guidance = waitGuidanceFor(watcher, view);
    const responsible = watcher?.responsible ?? {dispatcher: watcher?.dispatcher ?? started.parent?.id ?? null,
      parent_session: watcher?.parent_session ?? started.parent?.id ?? null,
      root_session: watcher?.root_session ?? null};
    const nextStep = extra.next_step ?? watcher?.next_step
      ?? (jobId ? '后台监督继续收稿/推进；先查回执、任务、成员与监督，再决定下一步'
        : '后台监督未建立；平台待办保留，下一次事件会继续核对并按原轮次恢复');
    const pendingReason = extra.reason ?? watcher?.waiting_host?.reason
      ?? watcher?.supervisor_start_error?.message ?? '后台监督作业暂未建立';
    return {accepted: true, background: Boolean(jobId), job_id: jobId ?? null, deduplicated: Boolean(deduplicated),
      ...(jobId ? {} : {supervisor_pending: true}),
      supervisor_state: lifecycle?.supervisor_state ?? (jobId ? 'pending' : 'pending'),
      supervisor_established: Boolean(lifecycle?.supervisor_established ?? (lifecycle?.supervisor_state === 'established')),
      supervisor_job_id: lifecycle?.supervisor_job_id ?? jobId ?? null,
      supervisor_job_owner: lifecycle?.supervisor_job_owner ?? (jobId ? supervisorOwnerUnowned : null),
      supervisor_job_owner_kind: lifecycle?.supervisor_job_owner_kind
        ?? supervisorOwnerKind(lifecycle?.supervisor_job_owner ?? (jobId ? supervisorOwnerUnowned : null)),
      supervisor_stage: lifecycle?.supervisor_stage ?? watcher?.supervisor_stage ?? null,
      supervisor_host_tracked: lifecycle?.supervisor_host_tracked ?? watcher?.supervisor_host_tracked ?? null,
      supervisor_platform_confirmed: lifecycle?.supervisor_platform_confirmed
        ?? watcher?.supervisor_platform_confirmed ?? null,
      supervisor_first_snapshot_at: lifecycle?.supervisor_first_snapshot_at
        ?? watcher?.supervisor_first_snapshot_at ?? null,
      supervisor_established_conditions: lifecycle?.supervisor_established_conditions
        ?? watcher?.supervisor_established_conditions ?? null,
      supervisor_start_error: lifecycle?.supervisor_start_error ?? watcher?.supervisor_start_error ?? null,
      dispatch_delivery: lifecycle?.dispatch_delivery ?? watcher?.dispatch_delivery ?? null,
      next_task_claimed: Boolean(lifecycle?.next_task_claimed ?? watcher?.next_task_claimed),
      lifecycle, confirmed_facts: confirmedFacts(watcher),
      next_step: nextStep, next_step_owner: watcher?.next_step_owner ?? watcher?.dispatcher ?? started.parent?.id ?? null,
      responsible, dispatcher: watcher?.dispatcher ?? started.parent?.id ?? null,
      parent_session: watcher?.parent_session ?? started.parent?.id ?? null,
      root_session: watcher?.root_session ?? null,
      waiting_host: watcher?.waiting_host ?? extra.waiting_host ?? null,
      pending_notifications: (watcher?.notifications ?? []).filter(item => !item.delivered_at).slice(-10),
      wait_guidance: guidance,
      run_id: view.run_id ?? null, code: view.code ?? null, stage: view.stage ?? null, status: view.status ?? null,
      status_label: statusLabels[view.status] ?? null,
      // B4：让用户看到当前对话实际加载的插件版本与本机服务的版本口径。
      plugin_version: version,
      ...(platformInfo?.build_version ? {service_version: platformInfo.build_version} : {}),
      ...(platformInfo?.workflow_version ? {workflow_version: platformInfo.workflow_version} : {}),
      ...(platformInfo?.workflow_digest ? {workflow_digest: platformInfo.workflow_digest} : {}),
      project_id: view.project_id ?? started.args?.project_id ?? null,
      episode_id: view.episode_id ?? started.args?.episode_id ?? null,
      // B5：展示当前调度者与接管次数；平台未提供该字段时不展示。
      ...(view.dispatch_owner !== undefined ? {dispatch_owner: view.dispatch_owner} : {}),
      ...(view.takeovers !== undefined ? {takeovers: view.takeovers} : {}),
      adopted: view.adopted ?? null, dispatch_text: view.dispatch_text ?? null,
      active: view.active ?? [], started_runs: view.started ?? [], pending_runs: view.pending ?? [],
      waiting: view.missing ?? view.waiting ?? [],
      // 派工记录：发起设置、实际设置、授权来源、适用范围与执行时间；平台无法报告的项如实标“无法核实”。
      ...(view.task_settings_text ? {task_settings_text: view.task_settings_text}
        : started.settingsText ? {task_settings_text: started.settingsText} : {}),
      ...(view.task_settings ? {task_settings: view.task_settings}
        : started.settings ? {task_settings: started.settings} : {}),
      ...(view.task_settings_effective ? {task_settings_effective: view.task_settings_effective} : {}),
      ...(view.task_settings_authorization ? {task_settings_authorization: view.task_settings_authorization}
        : started.authorization ? {task_settings_authorization: started.authorization} : {}),
      ...(started.availableModels?.length ? {available_models: started.availableModels} : {}),
      ...(view.dispatch_settings ? {dispatch_settings: view.dispatch_settings} : {}),
      ...(view.settings_verification ? {settings_verification: view.settings_verification} : {}),
      ...(Array.isArray(view.blocked) && view.blocked.length ? {blocked: view.blocked} : {}),
      text: view.status === 'blocked' && view.status_text
        ? view.status_text
        : jobId
          ? `平台已受理（${workflowSummary(view)}）。后台继续收稿和推进；后台作业结束不等于业务完成，`
            + `完成情况以正式回执与平台状态为准。当前监督：${lifecycle?.supervisor_state ?? 'pending'}，`
            + `下一步：${nextStep}（责任人：${responsible.dispatcher ?? responsible.parent_session ?? '未登记'}）。`
            + '可用 woai_run_director_workflow 的 overview / recovery 查看回执、任务、成员、监督与下一步；'
            + '未确认送达前不承诺完成通知，未送达的进度会保留到下一事件。'
          : `平台已受理（${workflowSummary(view)}）。后台监督暂未建立：${pendingReason}。`
            + '本次不占用当前回合、不进入同步长等，平台待办保留；下一次事件会核对并按原轮次恢复。'
            + `下一步：${nextStep}（责任人：${responsible.dispatcher ?? responsible.parent_session ?? '未登记'}）；`
            + '可用 overview / recovery 查看监督与等待原因。'};
  }

  const RELOAD_STOP_REASON = '__drama_pipeline_plugin_reload__';
  function captureRootId(...agents) {
    for (const agent of agents) {
      if (!agent?.id) continue;
      const live = agentsRegistryAvailable() ? liveAgent(agent.id) : agent;
      if (!live) continue;
      try {
        const rootId = agentIdOf(rootOfAgent(live));
        if (rootId) return {id: rootId, from: live.id};
      } catch { /* 继续用其他在线入口取根 */ }
    }
    return null;
  }
  /** 受理时就把分层状态、责任人、父会话与树根写入恢复记录，随后负责人释放也能按同一记录续接。 */
  function seedAcceptedWatcher(started, view, execution, parent) {
    const conv = parent.id;
    const runId = view.run_id;
    if (!runId) return null;
    const map = recoveryWatchersFor(conv);
    const watcher = map.get(runId) ?? {run_id: runId, conversation: conv,
      created_at: new Date().toISOString()};
    map.set(runId, watcher);
    const now = new Date().toISOString();
    const liveParent = liveAgent(parent.id);
    const root = captureRootId(liveParent, execution?.agent, parent);
    const dispatcher = view.dispatcher ?? watcher.dispatcher ?? parent.id;
    if (!watcher.root_session && root?.id) watcher.root_session = root.id;
    watcher.parent_session = watcher.parent_session ?? conv;
    watcher.dispatcher = dispatcher;
    watcher.owner = watcher.owner ?? dispatcher;
    watcher.run_code = watcher.run_code ?? view.code ?? runId;
    watcher.accepted_at = watcher.accepted_at ?? now;
    watcher.last_event = 'accepted';
    watcher.last_event_at = now;
    watcher.source = 'accepted';
    watcher.status = runStatusValue(view.status) ?? 'running';
    watcher.active = true;
    watcher.supervisor_job_owner = supervisorOwnerValue(watcher.supervisor_job_owner);
    if (!['established', 'pending'].includes(watcher.supervisor_state) || watcher.manual_stop
      || watcher.supervisor_state === 'exited' || watcher.supervisor_state === 'restored') {
      watcher.supervisor_state = 'pending';
      watcher.supervisor_stage = 'pending_start';
      watcher.supervisor_established = false;
      watcher.supervisor_established_conditions = null;
      watcher.supervisor_first_snapshot_at = null;
      watcher.supervisor_platform_confirmed = false;
      watcher.supervisor_host_tracked = false;
    }
    // 用户显式开工/续跑是新的明确事件：清除上一次手动停止标记，允许建立新监督。
    if (watcher.manual_stop && !watcher.manual_stop.cleared_at) {
      watcher.manual_stop = {...watcher.manual_stop, cleared_at: now, cleared_by: 'accepted'};
      watcher.supervisor_blocked = null;
    }
    watcher.next_step = '平台已受理，准备建立后台监督并领取任务；先查回执、任务、成员与监督';
    watcher.next_step_owner = dispatcher;
    watcher.responsible = {dispatcher, parent_session: conv,
      root_session: watcher.root_session ?? null,
      author: watcher.responsible?.author ?? null};
    watcher.updated_at = now;
    return watcher;
  }

  /** 工具受理后把后续监督交给独立后台任务；无主作业额度不足时显式登记待恢复，不静默同步长等。 */
  async function scheduleRun(started, execution) {
    const view = started.view ?? {};
    const follows = Boolean(view.run_id) && (view.status === 'running' ||
      (view.review_runs ?? []).some(item => item.status === 'running') ||
      (view.started ?? []).length > 0 || (view.pending ?? []).length > 0 ||
      ['through', 'serial', 'rerun'].includes(started.kind));
    if (!follows) return completeWorkflow(started, execution);
    const jobs = ctx.get('jobs');
    if (!jobs || typeof jobs.start !== 'function') {
      // 极端环境完全没有作业服务：只能保留原进程内等待；受理文案与恢复记录不能声称已有跨释放的持续监督。
      appendReceiptLog({run: view.run_id, step: 'supervisor_host_unavailable', operation: 'supervise',
        source: 'plugin', reason_code: 'JOB_SERVICE_UNAVAILABLE', result: 'in_process_fallback'});
      return completeWorkflow(started, execution);
    }
    const key = view.run_id ?? `${started.kind}:${started.parent.id}:${started.requestId}`;
    const existing = backgroundRuns.get(key);
    if (existing) {
      const watcher = watcherFor(view.run_id, started.parent.id);
      return acceptedResult(started, existing, true, {watcher});
    }
    const parent = started.parent;
    const conv = parent.id;
    const runId = view.run_id;
    const watcher = seedAcceptedWatcher(started, view, execution, parent);
    const controller = new AbortController();
    const rootId = watcher?.root_session ?? captureRootId(liveAgent(parent.id), execution?.agent)?.id ?? null;
    // 后台作业归属于树根/总负责人会话：分集负责人释放后作业仍可继续；树根释放时宿主会结束作业，
    // 平台待办保留，由后续树根上线事件重建。树根离线时尝试无主作业，宿主没有无主控制器就如实登记待恢复。
    const ownerInfo = resolveSupervisorOwner(parent, rootId);
    const ownerId = ownerInfo.owner ?? null;
    const jobOwner = ownerId ?? supervisorOwnerUnowned;
    if (watcher && ownerInfo.rootId && !watcher.root_session) watcher.root_session = ownerInfo.rootId;
    if (watcher) watcher.supervisor_owner_attempted = ownerId;
    const detached = {agent: parent, signal: controller.signal, rootCallId: started.requestId,
      jobId: null, actor: liveAgent(parent.id) ?? liveAgent(execution?.agent?.id) ?? null,
      rootSessionId: ownerInfo.rootId ?? rootId, ownerSessionId: ownerId, parentRunId: null};
    const markWatcher = values => {
      if (!watcher) return;
      Object.assign(watcher, values, {updated_at: new Date().toISOString()});
    };
    const finishJobNotice = async (job, outcome, detail) => {
      const current = watcherFor(runId, conv);
      if (!current) return;
      current.background_job_finished_at = new Date().toISOString();
      current.last_job_outcome = outcome;
      current.updated_at = new Date().toISOString();
      const label = outcome === 'completed'
        ? '后台作业已结束：当前业务完成情况仍以正式回执与平台状态为准，不要只凭作业结束判断'
        : `后台作业结束（${outcome}）：${detail || '未提供原因'}；平台待办保留，下一次事件会核对恢复`;
      appendReceiptLog({run: runId, step: 'background_job_finished', operation: 'supervise',
        source: 'plugin', background_job_id: job?.id ?? null, job_outcome: outcome,
        reason_code: outcome === 'completed' ? 'JOB_COMPLETED' : 'JOB_FAILED',
        result: outcome});
      await notifyWatcher(current, {kind: 'background_job_finished', text: label,
        key: `background_job_finished:${job?.id ?? runId}`}, {conversation: conv,
        wake: outcome === 'killed' || outcome === 'failed'});
    };
    let jobId = null;
    const spec = {
      kind: 'drama-pipeline',
      label: `短剧工作流 ${workflowSummary(view)}`.slice(0, 100),
      outputLimitBytes: 16000,
      ...(ownerId ? {owner: ownerId} : {}),
      run(job) {
        jobId = job.id;
        detached.jobId = job.id;
        if (watcher) {
          markWatcher({supervisor_job_id: job.id, supervisor_job_owner: jobOwner,
            supervisor_owner_attempted: ownerId, supervisor_state: 'pending',
            supervisor_stage: 'job_started'});
        }
        supervisorJobs.set(job.id, {run_id: runId, conversation: conv,
          dispatcher: watcher?.dispatcher ?? parent.id, root_session: ownerInfo.rootId ?? rootId,
          owner: ownerId, jobOwner, supervisor_id: null, generation: generationOfView(view),
          started_at: new Date().toISOString(), host: ownerId ? 'session' : 'unowned', kind: 'workflow'});
        const done = (async () => {
          try {
            job.append(`已受理 ${workflowSummary(view)}`);
            const final = await completeWorkflow(started, detached);
            const summary = workflowSummary(final);
            job.append(`结束：${summary}`);
            await finishJobNotice(job, 'completed', summary).catch(() => {});
            return {status: 'completed', detail: `短剧工作流结束：${summary}`.slice(0, 400),
              result: JSON.stringify(final)};
          } catch (cause) {
            const error = toError(cause);
            const aborted = controller.signal.aborted;
            const outcome = aborted ? 'killed' : 'failed';
            await finishJobNotice(job, outcome, error.message).catch(() => {});
            if (aborted) return {status: 'killed', detail: error.message.slice(0, 400)};
            return {status: 'failed', detail: error.message.slice(0, 400)};
          } finally {
            if (backgroundRuns.get(key) === jobId) backgroundRuns.delete(key);
            if (supervisorJobs.get(job.id)?.kind === 'workflow') supervisorJobs.delete(job.id);
          }
        })();
        return {done, cancel: reason => {
          const internal = internalJobStops.has(job.id) || pendingInternalKills.has(job.id)
            || String(reason ?? '').startsWith(RELOAD_STOP_REASON);
          const manual = !internal && !isHostTeardownReason(reason);
          if (manual) {
            recordManualStop(runId, conv, {job_id: job.id, reason,
              supervisorId: watcher?.supervisor_id ?? null,
              generation: watcher?.supervisor_generation ?? null});
          }
          controller.abort(Object.assign(new Error(reason || (manual
            ? '本地监督已手动停止，平台任务保留，可按原轮次继续'
            : '宿主释放后台监督，平台任务保留')), {
            reason_code: internal ? 'PLUGIN_RELOADED' : manual ? 'SUPERVISOR_MANUAL_STOP' : 'HOST_RELEASED',
            hostRelease: !manual && !internal, manualStop: manual, internalStop: internal}));
        }};
      },
    };
    try {
      const startedJobId = jobs.start(spec);
      backgroundRuns.set(key, startedJobId);
      let tracked = false;
      try { tracked = supervisorJobTracked(startedJobId, jobOwner); } catch { tracked = false; }
      if (watcher) {
        markWatcher({supervisor_job_id: startedJobId, supervisor_job_owner: jobOwner,
          supervisor_owner_attempted: ownerId, supervisor_start_error: null,
          supervisor_host_tracked: tracked, supervisor_stage: tracked ? 'job_started' : 'job_unverified',
          supervisor_state: 'pending'});
      }
      await persistRecoveryState(conv).catch(() => {});
      if (watcher) {
        void notifyWatcher(watcher, {kind: 'accepted',
          text: `平台已受理 ${workflowSummary(view)}：后台监督作业 ${startedJobId} 已启动（托管：${ownerId ?? '无主'}；`
            + `宿主可追踪：${tracked ? '是' : '待核对'}；尚未确认监督登记与首帧状态）；`
            + '当前调度者在线时可查回执/任务/监督；完成情况以正式回执为准。',
          key: `accepted:${runId}:${startedJobId}`}, {conversation: conv, wake: false});
      }
      return acceptedResult(started, startedJobId, false, {watcher});
    } catch (cause) {
      backgroundRuns.delete(key);
      const failure = supervisorStartFailure(cause, ownerId);
      if (watcher) {
        noteSupervisorStartFailure(watcher, failure, {conversation: conv, runId, trigger: 'accepted', cause});
        void noteRecovery(conv, {kind: 'supervisor_start_failed', operation: 'supervise',
          source: 'plugin', run_id: runId, reason_code: failure.reason_code,
          key: `supervisor_start_failed:${runId}:${failure.reason_code}`, text: failure.reason,
          result: 'pending', deferPersist: true});
        await persistRecoveryState(conv).catch(() => {});
      }
      appendReceiptLog({run: runId, step: 'supervisor_start_failed', operation: 'supervise',
        source: 'plugin', reason_code: failure.reason_code, raw_code: failure.raw_code ?? null,
        supervisor_job_id: null, supervisor_job_owner: null, result: 'pending'});
      return acceptedResult(started, null, false, {watcher, reason: failure.reason,
        waiting_host: watcher?.waiting_host ?? null});
    }
  }

  /** 工具入口：受理后尽快返回，后续由后台任务继续。 */
  async function dispatchWorkflow(args, execution, requestId) {
    const prepared = await prepareWorkflow(args, execution, requestId);
    if ('result' in prepared) return prepared.result;
    return scheduleRun(prepared.started, execution);
  }

  /** 阶段名兼容：中文阶段名与工作流内部标识都接受，内部统一成标识后再交给平台。 */
  const stageAliases = {'写剧本': 'script', '导演设计': 'director', '物理世界整理': 'world',
    '世界整理': 'world', '转分镜': 'storyboard', '素材规划': 'image_plan', '生图备图': 'image_prepare',
    '图片生成': 'image', '图片审核': 'image_review', '写提示词': 'video_prompt', '采用审核': 'adopted_review'};
  function normalizeStage(stage) {
    if (typeof stage !== 'string') return stage;
    return stageAliases[stage.trim()] ?? stage;
  }

  /**
   * 等待结果展示：本集该阶段已有其他会话在途轮次时，不新建轮次、不显示对方轮次编号；
   * 同对话沿用已有轮次（reused）时明确标出“沿用”，避免被看成新建开工。
   */
  function displayStartView(view) {
    if (!view || typeof view !== 'object') return view;
    // 平台用 duplicate 表示“同一对话原轮次已在途”时，还要看是不是本次资料变了：
    // 资料变化是本对话自己的旧轮次，必须保留编号和继续入口，不能当成其他会话在途藏起来。
    const inputChanged = view.status === 'waiting'
      && (view.input_changed === true || view.reason_code === 'INPUT_VERSION_CHANGED');
    if (inputChanged) {
      const round = view.existing_round && typeof view.existing_round === 'object'
        ? view.existing_round : {};
      const runId = view.run_id ?? round.run_id ?? null;
      const runCode = view.run_code ?? view.code ?? round.run_code ?? round.code ?? null;
      const resume = view.continue ?? (runId || runCode
        ? {action: 'resume', run_id: runId, ...(runCode ? {run_code: runCode} : {})} : undefined);
      return {...view, input_changed: true, run_id: runId, ...(runCode ? {code: runCode} : {}),
        ...(round.run_id ? {existing_round: round} : {}),
        ...(resume ? {continue: resume} : {}),
        next_action: view.next_action ?? '请按当前资料重新预览再开工；确实要用旧进度时，由用户明确继续原轮次',
        note: '本对话原轮次的资料已变化：本次没有新建轮次，也不能直接沿用原轮次进度；'
          + `已保留本对话原轮次编号${runCode ? `（${runCode}）` : ''}和继续入口，`
          + '请按当前资料重新预览再开工；确实要用旧进度时，由用户明确继续原轮次。'};
    }
    const others = view.status === 'waiting' && (view.duplicate === true
      || (Array.isArray(view.missing) && view.missing.some(text => String(text).includes('其他会话'))));
    if (others) {
      const {run_id: hiddenRun, run_code: hiddenCode, code: hiddenShort, existing_round: hiddenRound,
        continue: hiddenContinue, ...rest} = view;
      void hiddenRun; void hiddenCode; void hiddenShort; void hiddenRound; void hiddenContinue;
      return {...rest, duplicate: true, run_id: null, code: null,
        note: '本集该阶段已有其他会话的在途轮次：本次没有新建轮次，也不显示对方轮次编号；'
          + '请等该轮次结束或回到原会话继续。'};
    }
    if (view.reused === true) {
      return {...view, note: view.note ?? '沿用本对话已有轮次（reused），没有新建开工。'};
    }
    return view;
  }

  /** 旧客户端只传导演稿的开工：先预览取实际阶段，补上阶段再预览一次，最后只正式开工一次。 */
  async function startLegacyStage(args, execution, requestId) {
    const parent = execution.agent;
    const runtime = ctx.get('subagents');
    const root = parent && runtime ? runtime.rootOf(parent) : null;
    if (!parent || !runtime || !root) throw new Error('请在可派工的 Harness 对话中开工');
    assertDispatchAllowed(runtime, parent);
    const prepared = await settingsRequestFields(ctx, parent, args,
      {signal: execution.signal, platform: platformInfo, root});
    if (prepared.error) throw new Error(prepared.error);
    const base = {...args, ...prepared.fields, conversation: parent.id, dispatcher: parent.id,
      request_id: requestId, preview_only: true};
    // 第一步：按平台预览口径取本次实际要做的阶段（不猜、不按字段顺序推断）。
    const preview = await request('director-run/start', base, execution.signal);
    const stage = preview.stage_id ?? normalizeStage(preview.stage);
    if (!stage) {
      // 平台没有给出可用阶段（例如仍缺采用稿）：按原口径交给平台判断并返回缺项，不自行补造。
      return displayStartView(preview);
    }
    // 第二步：带补全的阶段再预览一次，确认采用版本、缺项和是否仍有阻塞。
    const confirmed = await request('director-run/start', {...base, stage}, execution.signal);
    const blocked = (confirmed.blockers ?? []).length || (confirmed.missing ?? []).length
      || confirmed.needs_stage || confirmed.status === 'waiting';
    if (blocked) {
      return {...displayStartView(confirmed), preview_stage_used: stage,
        note: confirmed.note ?? '已按实际阶段重新预览；本次没有正式开工，处理缺项或阻塞后再开工。'};
    }
    // 第三步：只正式开工一次，阶段与预览一致；导演稿编号与修订照旧带上供平台核对采用版本。
    return runWorkflow({...args, stage}, execution, requestId);
  }

  async function followSerial(view, execution) {
    if (!view?.serial || view.serial.reason === '用户叫停') return view;
    const children = new Map([...(view.started ?? []), ...(view.pending ?? [])].map(r => [r.run_id, r]));
    if (!children.size) return view;
    const continued = await Promise.all([...children.values()].map(child => {
      const id = child.run_id;
      if (!serialRuns.has(id)) {
        const launch = async () => {
          const status = await request(`director-run/${id}/snapshot`, {conversation: execution.agent.id}, execution.signal);
          if (status.status !== 'running') return status;
          const current = await followWorkflow(status, execution.agent, execution.signal, {
            jobId: execution.jobId ?? null,
            actor: execution.actor ?? (execution.jobId ? null : execution.agent) ?? null,
            actorCurrent: !execution.jobId,
            rootSession: execution.rootSessionId ?? null, parentRunId: view.run_id});
          if (child.kind === 'director' && current.status === 'released') {
            return runThrough({run_id:id}, execution, id, current);
          }
          return followSerial(current, execution);
        };
        serialRuns.set(id, launch().finally(() => serialRuns.delete(id)));
      }
      return serialRuns.get(id);
    }));
    return {...view, continued};
  }

  async function followWorkflow(status, parent, signal, options = {}) {
    if (status.status !== 'running') return blockedStatus(status);
    try {
      return await ensureSupervisor(status.run_id, parent, {trigger: 'follow', status, signal,
        generation: generationOfView(status), takeoverGeneration: takeoverGenerationOf(status),
        jobId: options.jobId ?? null, actor: options.actor ?? null,
        actorCurrent: Boolean(options.actorCurrent),
        rootSession: options.rootSession ?? null, parentRunId: options.parentRunId ?? null});
    } catch (cause) {
      if (signal?.aborted) throw cause;
      return {run_id: status.run_id, stage: status.stage, status: 'disconnected', error: toError(cause).message,
        failed_step: '轮次事件订阅或收稿', pending_scope: '未收稿任务按平台记录保留，收到恢复事件后按原轮次继续'};
    }
  }

  // ── 恢复监督（P0-1）──────────────────────────────────────────────────────
  // 恢复事件通道与单轮次监督分离：单次监督退出不带走通知能力；同一轮次+派工代次只有一个有效监督；
  // 启动、重连、正式回执、接管/改派和工具调用时核对授权范围；宿主缺少可执行上下文时登记等待，不轮询。
  const recoveryTerminalStatuses = new Set(['stopped', 'user_stopped', 'paused', 'closed', 'released',
    'completed', 'failed', 'abandoned', 'cancelled', 'canceled']);
  // 真正结束的轮次才关闭通知；paused 是暂停待恢复，监督退出但独立通道继续等待回执与恢复事件。
  const recoveryEndedStatuses = new Set(['stopped', 'user_stopped', 'closed', 'released',
    'completed', 'failed', 'abandoned', 'cancelled', 'canceled']);
  const recoveryRunningStatuses = new Set(['running', 'active', 'in_progress']);
  const recoveryBlockingCodes = new Set(['USER_STOPPED', 'WAITING_MATERIAL', 'RETRY_LIMIT_REACHED',
    'PERMISSION_DENIED', 'DISPATCH_SESSION_MISMATCH', 'OTHER_BLOCKERS', 'RELEASE_STOP', 'RUN_CLOSED',
    'AUTO_RESUME_BLOCKED', 'SUPERVISOR_MANUAL_STOP', 'RECEIVED_STORYBOARD_CONFLICT']);
  function recoveryRunActive(watcher) {
    if (!watcher) return false;
    const status = String(watcher.status ?? '');
    if (recoveryEndedStatuses.has(status)) return false;
    // 暂停只是等待明确恢复：监督可以退出，但恢复记录与通知通道保持有效，才能接到暂停期间的正式回执。
    if (status === 'paused') return true;
    if (watcher.active === false) return false;
    return !recoveryTerminalStatuses.has(status);
  }
  /** 平台 recovery.state 是“恢复资格/下一任务就绪”状态（ready/resumed/idle），不是轮次运行状态；轮次状态看显式轮次状态。 */
  function recoveryControlState(meta) {
    if (typeof meta?.r?.state === 'string') return meta.r.state;
    if (typeof meta?.state?.state === 'string') return meta.state.state;
    return null;
  }
  // 恢复资格状态值不能当成轮次状态落到 watcher.status 或用于暂停判断。
  const recoveryControlOnlyStates = new Set(['ready', 'resumed', 'idle']);
  function runStatusValue(value) {
    return typeof value === 'string' && value && !recoveryControlOnlyStates.has(value) ? value : undefined;
  }
  /**
   * 真实回包的轮次状态分布在：recover 的 status/run_status、watch 与后续 snapshot 的 status。
   * 只接受显式轮次状态；恢复资格状态（ready/resumed/idle）一律不当轮次状态。
   */
  function explicitRunStatus(meta) {
    const candidates = [meta?.status, meta?.runStatus, meta?.r?.status, meta?.r?.run_status];
    for (const value of candidates) {
      if (typeof value === 'string' && value && !recoveryControlOnlyStates.has(value)) return value;
    }
    return null;
  }
  function recoveryStatusText(meta) {
    const runStatus = explicitRunStatus(meta);
    if (runStatus) return runStatus;
    const control = recoveryControlState(meta);
    return control ?? 'unknown';
  }
  function recoveryIsRunning(meta) {
    const runStatus = explicitRunStatus(meta);
    const control = recoveryControlState(meta);
    if (runStatus === 'paused' || runStatus === 'stopped') return false;
    if (control === 'paused' || control === 'stopped') return false;
    if (runStatus && recoveryRunningStatuses.has(runStatus)) return true;
    if (runStatus && recoveryTerminalStatuses.has(runStatus)) return false;
    // 顶层轮次状态缺失时，才回退到恢复资格状态：running/ready/resumed/idle 视为可推进。
    if (control && (recoveryRunningStatuses.has(control) || recoveryControlOnlyStates.has(control))) {
      return true;
    }
    return meta?.r?.can_advance === true;
  }
  function generationOfView(view) {
    if (!view || typeof view !== 'object') return undefined;
    const candidates = [view.dispatch_generation, view.dispatchGeneration,
      view.recovery_state?.dispatch_generation, view.recovery?.dispatch_generation,
      view.takeover_generation, view.dispatch_owner?.takeovers];
    for (const value of candidates) if (value !== undefined && value !== null) return value;
    return undefined;
  }
  function takeoverGenerationOf(view) {
    if (!view || typeof view !== 'object') return undefined;
    const candidates = [view.takeover_generation, view.takeoverGeneration,
      view.dispatch_owner?.takeovers, view.recovery_state?.takeover_generation,
      view.recovery?.takeover_generation];
    for (const value of candidates) if (Number.isInteger(value)) return value;
    return undefined;
  }
  function recoveryMeta(view) {
    const r = view?.recovery && typeof view.recovery === 'object' ? view.recovery : {};
    const state = view?.recovery_state && typeof view.recovery_state === 'object'
      ? view.recovery_state : typeof view?.recovery_state === 'string' ? {state: view.recovery_state} : {};
    const rawBlockers = Array.isArray(r.blockers) ? r.blockers
      : Array.isArray(state.blockers) ? state.blockers
        : Array.isArray(view?.blockers) ? view.blockers : [];
    const blockers = rawBlockers.map(item => (item && typeof item === 'object')
      ? item : {reason_code: String(item), error: String(item)});
    const blockedBy = Array.isArray(r.blocked_by) ? r.blocked_by
      : Array.isArray(state.blocked_by) ? state.blocked_by
        : Array.isArray(view?.blocked_by) ? view.blocked_by
          : blockers.map(item => item.reason_code).filter(Boolean);
    // 轮次状态只取显式轮次状态（run_status/status 等），绝不用 recovery.state 的 ready/resumed/idle 兜底。
    const explicitStatus = [view?.run_status, view?.runStatus, view?.status,
      r.run_status, r.runStatus, r.status, state.run_status, state.status]
      .find(value => typeof value === 'string' && value && !recoveryControlOnlyStates.has(value)) ?? null;
    // 真实回包把“下一任务是否已领取”放在 lifecycle.next_task_claimed（known=true/false），
    // 而不是顶层 next_task_claimed；两种形状都要认，缺省时保持 undefined，避免把已领取事实冲掉。
    const lifecycleClaim = r.lifecycle?.next_task_claimed ?? state.lifecycle?.next_task_claimed
      ?? view?.lifecycle?.next_task_claimed;
    const lifecycleClaimed = lifecycleClaim && typeof lifecycleClaim === 'object'
      ? (lifecycleClaim.known === true || Boolean(lifecycleClaim.at))
      : typeof lifecycleClaim === 'boolean' ? lifecycleClaim : undefined;
    const nextTaskClaimed = r.next_task_claimed ?? state.next_task_claimed
      ?? view?.next_task_claimed ?? lifecycleClaimed;
    return {r, state, blockers, blockedBy,
      status: explicitStatus,
      active: Array.isArray(view?.active) ? view.active
        : Array.isArray(r.active) ? r.active : Array.isArray(state.active) ? state.active : [],
      claimed: view?.claimed ?? r.claimed ?? state.claimed ?? null,
      autoResumeAllowed: r.auto_resume_allowed ?? state.auto_resume_allowed
        ?? view?.auto_resume_allowed ?? view?.pause?.auto_resume?.allowed ?? view?.auto_resume?.allowed,
      // 平台真实回包：运行中的轮次 auto_resume_allowed 恒为 false（它只表示“从暂停自动续跑”），
      // 是否允许自动推进要看 auto_dispatch_allowed / eligibility.advance / blocked_by。
      autoDispatchAllowed: r.auto_dispatch_allowed ?? state.auto_dispatch_allowed
        ?? view?.auto_dispatch_allowed ?? view?.dispatch?.allowed,
      runResumed: r.run_resumed ?? state.run_resumed ?? view?.resumed,
      supervisorEstablished: r.supervisor_established ?? state.supervisor_established,
      nextTaskClaimed,
      nextTask: r.next_task ?? state.next_task ?? view?.next_task ?? null,
      responsible: r.responsible ?? state.responsible ?? view?.responsible ?? null,
      lastReceipt: r.last_receipt ?? state.last_receipt ?? view?.last_receipt ?? null,
      nextAction: r.next_action ?? state.next_action ?? view?.next_action ?? null,
      dispatcher: r.dispatcher ?? state.dispatcher ?? view?.dispatcher ?? null,
      cursor: r.cursor ?? state.cursor ?? view?.cursor ?? null,
      resumeGeneration: r.resume_generation ?? state.resume_generation,
      supervisorGeneration: r.supervisor_generation ?? state.supervisor_generation,
      eligibility: r.eligibility ?? state.eligibility ?? view?.eligibility ?? null,
      scope: r.scope ?? state.scope ?? null};
  }
  function nextTaskOfView(view) {
    return view?.next_task ?? view?.recovery?.next_task ?? view?.recovery_state?.next_task
      ?? view?.recovery?.lifecycle?.next_task_claimed ?? null;
  }
  /**
   * 判断某个任务在平台视图里是否已经领取/在跑。监督重建后不能对已领取任务再次 claim 或重复派发；
   * 以平台逐任务记录（claimed/state、派工绑定、lifecycle.platform_accepted、回执）为准。
   */
  function taskClaimedInView(view, taskId) {
    if (!view || !taskId) return false;
    const activeState = item => item?.claimed === true || (item?.claimed !== false && !item?.interruption
      && ['running', 'claimed', 'in_progress', 'delivered', 'staged'].includes(String(item?.state ?? '').toLowerCase()));
    const current = view.active?.find?.(task => sameIdentifier(task.task_id, taskId));
    if (current && (current.interruption || current.claimed === false)) return false;
    const receipts = Array.isArray(view.receipts) ? view.receipts : [];
    if (receipts.some(item => sameIdentifier(item?.task_id, taskId))) return true;
    const rec = view.recovery ?? {};
    const recState = view.recovery_state ?? {};
    const bindings = [
      ...(Array.isArray(view.dispatch_bindings) ? view.dispatch_bindings : []),
      ...(view.dispatch_binding ? [view.dispatch_binding] : []),
      ...(Array.isArray(rec.dispatch_bindings) ? rec.dispatch_bindings : []),
    ];
    for (const binding of bindings) {
      if (binding && sameIdentifier(binding.task_id, taskId) && activeState(binding)) return true;
    }
    for (const item of [view.task, rec.task, view.next_task, rec.next_task, recState.next_task]) {
      if (item && sameIdentifier(item.task_id, taskId) && activeState(item)) return true;
    }
    if ((rec.next_task_claimed === true || recState.next_task_claimed === true)
      && sameIdentifier(nextTaskOfView(view)?.task_id, taskId)) return true;
    const lifecycles = [rec.lifecycle, recState.lifecycle, view.lifecycle].filter(Boolean);
    for (const lifecycle of lifecycles) {
      const accepted = lifecycle.platform_accepted;
      if (accepted && accepted.known !== false && sameIdentifier(accepted.task_id, taskId)) {
        const receipt = lifecycle.receipt_received;
        if (!(receipt && sameIdentifier(receipt.task_id, taskId))) return true;
      }
    }
    return false;
  }
  /** 取平台/本地最近一次派工投递事实；只认同一任务，避免把上一批的投递结果串到下一批。 */
  const authorFactFields = ['author_started_at', 'author_started_at_epoch', 'author_started_session',
    'author_started_source', 'author_started_evidence', 'author_started_reported_at', 'author_started_cleared_at'];
  function sameDispatch(left, right) {
    return Boolean(left?.task_id && right?.task_id && sameIdentifier(left.task_id, right.task_id)
      && (left.dispatch_generation ?? 0) === (right.dispatch_generation ?? 0));
  }
  function rememberDispatch(watcher) {
    const delivery = watcher?.dispatch_delivery;
    if (!delivery?.task_id) return;
    const facts = (watcher.dispatch_facts ?? []).filter(item => !sameIdentifier(item.task_id, delivery.task_id));
    facts.push({task_id: delivery.task_id, dispatch_generation: delivery.dispatch_generation, delivery,
      ...Object.fromEntries(authorFactFields.map(field => [field, watcher[field]]))});
    watcher.dispatch_facts = facts.slice(-40);
  }
  function focusDispatch(watcher, delivery) {
    if (!watcher || !delivery) return;
    if (!sameDispatch(watcher.dispatch_delivery, delivery)) {
      rememberDispatch(watcher);
      const known = watcher.dispatch_facts?.find(item => sameDispatch(item, delivery));
      for (const field of authorFactFields) watcher[field] = known?.[field] ?? null;
    }
    watcher.dispatch_delivery = delivery;
    rememberDispatch(watcher);
  }
  function dispatchDeliveryRecord(view, taskId, watcher) {
    const generation = view?.active?.find?.(item => sameIdentifier(item.task_id, taskId))?.dispatch_generation
      ?? view?.dispatch_bindings?.find?.(item => sameIdentifier(item.task_id, taskId))?.dispatch_generation;
    const candidates = [
      view?.dispatch_delivery,
      view?.waiting?.dispatch_delivery,
      view?.recovery?.waiting?.dispatch_delivery,
      view?.recovery_state?.waiting?.dispatch_delivery,
      watcher?.dispatch_delivery,
      watcher?.dispatch_facts?.find(item => sameIdentifier(item.task_id, taskId))?.delivery,
    ].filter(item => item && typeof item === 'object');
    return candidates.find(item => item.recorded !== false && sameIdentifier(item.task_id, taskId)
      && (generation == null || item.dispatch_generation === generation)) ?? null;
  }
  /**
   * 已领取任务是否明确尚未送达、需要按同一任务重发。
   * - not_sent：领取成功但发送前已确认未发出；
   * - unknown 且错误是宿主以“不是当前有效调用方”拒绝：发送在宿主入口即被拒，没有送达；
   * 其余 unknown（可能宿主已接受）保持等待作者回合/回执，不自动重发，避免重复派工。
   */
  function dispatchNeedsRedelivery(view, taskId, watcher) {
    const entry = dispatchDeliveryRecord(view, taskId, watcher);
    if (!entry) return false;
    const state = String(entry.state ?? '').toLowerCase();
    if (state === 'not_sent') return true;
    if (state !== 'unknown') return false;
    // 本代次树根已经进入兜底代发仍被拒绝时，重复自动重派只会原地打转；
    // 旧代次留下的兜底记录不算，新监督仍要按未送达重派。
    const wake = watcher?.dispatcher_wake;
    if (wake?.fallback_at && wake.supervisor_generation != null
      && String(wake.supervisor_generation) === String(watcher?.supervisor_generation ?? '')) return false;
    return /exact live caller|subagent tree access|inactive context|not active/i.test(String(entry.error ?? ''));
  }
  /**
   * 领取下一批前的“当前态依据”：只有平台明确给出当前任务列表（首帧/快照），或明确上一批已收稿，
   * 才允许领取 next_task。 recover/watch 只有 next_task ready 而当前态未知时不能把缺失的 active
   * 当成“无活动任务”。强证据优先：claimed=true、平台已受理但未收稿、next_task 已领取/running，
   * 都说明仍有一批已领取未收，不能提前领取下一批。
   */
  function nextBatchEvidence(view) {
    const rec = view?.recovery && typeof view.recovery === 'object' ? view.recovery : {};
    const state = view?.recovery_state && typeof view.recovery_state === 'object' ? view.recovery_state : {};
    const nextTask = nextTaskOfView(view);
    const nextId = nextTask?.task_id ?? null;
    const receipts = Array.isArray(view?.receipts) ? view.receipts
      : Array.isArray(rec.receipts) ? rec.receipts : [];
    const lastReceipt = view?.last_receipt ?? rec.last_receipt ?? state.last_receipt ?? null;
    const lifecycles = [rec.lifecycle, state.lifecycle, view?.lifecycle]
      .filter(item => item && typeof item === 'object');
    const activeProvided = Array.isArray(view?.active) || Array.isArray(rec.active)
      || Array.isArray(state.active);
    const active = Array.isArray(view?.active) ? view.active
      : Array.isArray(rec.active) ? rec.active
        : Array.isArray(state.active) ? state.active : [];
    const receiptIds = [lastReceipt?.task_id, ...receipts.map(item => item?.task_id),
      ...lifecycles.map(item => item.receipt_received?.known === true
        ? item.receipt_received.task_id : null)].filter(Boolean);
    const receivedPrior = receiptIds.some(id => !nextId || !sameIdentifier(id, nextId));
    let acceptedUnreceived = null;
    let nextRequested = false;
    for (const lifecycle of lifecycles) {
      const accepted = lifecycle.platform_accepted;
      if (accepted?.known === true) {
        const received = lifecycle.receipt_received;
        const receivedSame = received?.known === true
          && (!accepted.task_id || !received.task_id
            || sameIdentifier(received.task_id, accepted.task_id));
        if (!receivedSame) {
          acceptedUnreceived = {task_id: accepted.task_id ?? null,
            task_code: accepted.task_code ?? null};
        }
      }
      const claim = lifecycle.next_task_claimed;
      if (claim?.known === true || claim?.at) nextRequested = true;
    }
    const topClaimed = view?.claimed === true || rec.claimed === true || state.claimed === true;
    const nextState = String(nextTask?.state ?? '').toLowerCase();
    const nextClaimed = Boolean(nextTask?.claimed === true
      || ['running', 'claimed', 'in_progress', 'delivered', 'staged'].includes(nextState)
      || (nextId && taskClaimedInView(view, nextId)));
    const strongClaimed = Boolean(topClaimed || acceptedUnreceived || nextRequested || nextClaimed);
    const activeEmptyKnown = activeProvided && active.length === 0 && !strongClaimed;
    const allow = !strongClaimed && (receivedPrior || activeEmptyKnown);
    return {nextTask, nextId, active, activeProvided, activeEmptyKnown, receivedPrior,
      acceptedUnreceived, topClaimed, nextRequested, nextClaimed, strongClaimed, allow};
  }
  /**
   * 当前态不足以判断能否领取下一批时，给出事实与下一步：只登记待办、等首帧快照确认。
   */
  function nextBatchWaitingHint(view) {
    const evidence = nextBatchEvidence(view);
    const nextTask = evidence.nextTask;
    if (!nextTask?.task_id || evidence.allow || evidence.nextClaimed) return null;
    const accepted = evidence.acceptedUnreceived;
    const acceptedText = accepted?.task_id
      ? `平台记录显示 ${accepted.task_code ?? accepted.task_id} 已领取但尚未收稿；` : '';
    const nextCode = nextTask.task_code ?? nextTask.task_id;
    return {evidence,
      next_step: `${acceptedText}等待首帧确认当前已领取任务；确认已收稿或明确无活动任务后再领取下一批`
        + `（下一任务 ${nextCode} 尚未领取）`,
      reason: `${acceptedText}等待首帧确认当前已领取任务；确认已收稿或明确无活动任务后再领取下一批`};
  }
  /**
   * 把“等待首帧确认当前态”的下一步与待办事实写入恢复记录；只登记事实，不把下一任务标成已领取。
   */
  function applyNextTaskWaiting(conversation, watcher, view, {trigger, supervisorGeneration} = {}) {
    if (!watcher) return null;
    const hint = nextBatchWaitingHint(view);
    if (!hint) return null;
    const next = hint.evidence.nextTask;
    const sameNext = sameIdentifier(watcher.next_task?.task_id, next.task_id);
    watcher.next_task = {...(watcher.next_task ?? {}), ...next,
      claimed: next.claimed === true, state: next.state ?? 'ready'};
    if (!sameNext) watcher.next_task_claimed = false;
    watcher.next_task_waiting = {task_id: next.task_id, task_code: next.task_code ?? null,
      reason_code: 'WAITING_FIRST_SNAPSHOT',
      reason: hint.reason, at: new Date().toISOString(),
      supervisor_generation: supervisorGeneration ?? watcher.supervisor_generation ?? null};
    watcher.next_step = hint.next_step;
    watcher.next_step_owner = watcher.next_step_owner ?? watcher.dispatcher
      ?? watcher.conversation ?? null;
    watcher.updated_at = new Date().toISOString();
    void noteRecovery(conversation, {kind: 'next_task_waiting', event: 'next_task_waiting',
      operation: 'track', source: 'plugin', trigger, run_id: watcher.run_id ?? view?.run_id ?? null,
      run_code: watcher.run_code ?? view?.run_code ?? null,
      task_id: next.task_id, task_code: next.task_code ?? null,
      reason_code: 'WAITING_FIRST_SNAPSHOT',
      key: `next_task_waiting:${watcher.run_id ?? view?.run_id ?? ''}:${next.task_id}:`
        + `${watcher.supervisor_generation ?? ''}`,
      text: hint.reason, result: 'waiting_first_snapshot', deferPersist: true});
    return hint;
  }
  /**
   * 平台“现在不能领取”的拒绝（已有活动/已领取任务、监督尚未建立、下一任务未就绪）：
   * 这不是交稿失败，登记等待与下一步，避免反复尝试或把任务误判失败。
   */
  function claimDeferredCause(cause) {
    if ((cause?.details?.reason_code ?? cause?.code) === 'REVIEW_QUEUE_WAIT') {
      return {reason_code: 'REVIEW_QUEUE_WAIT', reason: toError(cause).message};
    }
    const code = String(cause?.code ?? cause?.details?.reason_code ?? cause?.details?.code ?? '');
    const text = `${code} ${cause?.message ?? ''}`;
    if (/VERSION_CONFLICT|SUPERVISOR_SUPERSEDED|SUPERSEDED/i.test(text)) return null;
    if (/ALREADY_CLAIMED|CLAIMED|BUSY|NOT_READY|ACTIVE_TASK|ACTIVE_TASKS|OTHER_TASK|TASK_RUNNING|TASK_STATE|UNFINISHED|SUPERVISOR.*(NOT|ESTABLISH|ACTIVE|MISSING)|ESTABLISH/i.test(text)
      || /已领取|其他活动任务|活动任务|监督.*(未建立|未登记|未就绪)|尚不能领取|暂不允许领取|暂不能领取|任务.*(运行中|已领取)|下一任务.*(未就绪|未领取)/.test(text)) {
      return {reason_code: code || 'CLAIM_DEFERRED', reason: toError(cause).message};
    }
    return null;
  }
  function recoveryFilePath(conversation) {
    const safe = String(conversation ?? 'unknown').replace(/[^A-Za-z0-9_.-]/g, '_').slice(0, 100) || 'unknown';
    return join(spool, `drama-pipeline-recovery-${safe}.json`);
  }
  function recoveryWatchersFor(conversation) {
    let map = recoveryWatchers.get(conversation);
    if (!map) { map = new Map(); recoveryWatchers.set(conversation, map); }
    return map;
  }
  function watcherConversation(runId, fallback) {
    if (fallback && recoveryWatchers.get(fallback)?.has(runId)) return fallback;
    for (const [conversation, map] of recoveryWatchers) {
      if (recoveryRunActive(map.get(runId))) return conversation;
    }
    return fallback;
  }
  function watcherFor(runId, fallbackConversation) {
    const exact = recoveryWatchers.get(fallbackConversation)?.get(runId);
    if (exact) return exact;
    let historical = null;
    for (const map of recoveryWatchers.values()) {
      const watcher = map.get(runId);
      if (recoveryRunActive(watcher)) return watcher;
      if (watcher) historical = watcher;
    }
    return historical;
  }
  function isHostTeardownReason(reason) {
    return /jobs service disposed|owner disposed/i.test(String(reason ?? ''));
  }
  function jobsService() {
    try { return ctx.get('jobs') ?? null; } catch { return null; }
  }
  function jobSnapshot(jobId, ownerHint) {
    if (!jobId) return null;
    const jobs = jobsService();
    if (!jobs) return null;
    const tracked = supervisorJobs.get(jobId);
    // 宿主按调用方隔离作业可见性：有主作业必须带托管会话编号查询；无主作业不带调用方。
    // 旧记录未登记归属时先按无主查询，再按已记录的树根/负责人补查，避免重载后误判旧作业不存在。
    const owners = [];
    for (const candidate of [ownerHint, tracked?.owner, tracked?.root_session,
      tracked?.dispatcher, tracked?.jobOwner]) {
      const value = supervisorOwnerValue(candidate);
      if (value && !owners.includes(value)) owners.push(value);
    }
    const callers = owners.length ? owners : [undefined];
    for (const caller of callers) {
      try {
        if (typeof jobs.get === 'function') {
          const job = jobs.get(jobId, caller);
          if (job) return job;
        }
      } catch { /* 归属不匹配或已不存在：继续列表核对 */ }
      try {
        if (typeof jobs.list === 'function') {
          const list = jobs.list(caller);
          const found = Array.isArray(list) ? list.find(job => job?.id === jobId) : null;
          if (found) return found;
        }
      } catch { /* 查询失败时继续尝试其他归属 */ }
    }
    return null;
  }
  function jobIsActive(job) {
    if (!job) return false;
    const state = job.status ?? (job.settled === false ? 'running' : job.settled === true ? 'settled' : undefined);
    return state === 'running' || state === 'stopping';
  }
  function killSupervisorJob(jobId, reason, ownerHint) {
    if (!jobId) return false;
    const jobs = jobsService();
    if (!jobs || typeof jobs.kill !== 'function') return false;
    const tracked = supervisorJobs.get(jobId);
    const owners = [];
    for (const candidate of [ownerHint, tracked?.owner, tracked?.root_session,
      tracked?.dispatcher, tracked?.jobOwner]) {
      const value = supervisorOwnerValue(candidate);
      if (value && !owners.includes(value)) owners.push(value);
    }
    for (const caller of (owners.length ? owners : [undefined])) {
      try {
        jobs.kill(jobId, caller, reason);
        return true;
      } catch { /* 尝试下一个可能归属；都不能终止时返回失败 */ }
    }
    return false;
  }
  function jobExitReason(job) {
    if (!job) return {exit: 'job_missing', reasonCode: 'JOB_MISSING'};
    const status = String(job.status ?? '');
    const detail = String(job.detail ?? job.error ?? '');
    if (status === 'killed') {
      if (isHostTeardownReason(detail) || job.settleCause === 'teardown') return {exit: 'owner_released', reasonCode: 'owner_released'};
      return {exit: 'manual_stop', reasonCode: 'manual_stop'};
    }
    if (status === 'failed') return {exit: 'job_failed', reasonCode: 'dispatch_failed'};
    if (status === 'completed' || status === 'settled') return {exit: 'job_completed', reasonCode: 'normal'};
    return {exit: 'job_unknown', reasonCode: 'unknown'};
  }
  function currentDispatcherId(watcher) {
    return watcher?.dispatcher ?? watcher?.responsible?.dispatcher ?? watcher?.conversation ?? null;
  }
  function lifecycleView(watcher) {
    if (!watcher) return null;
    const exitReason = watcher.supervisor_exit_reason ?? watcher.supervisor_exit ?? watcher.last_exit ?? null;
    return {
      platform_accepted: Boolean(watcher.accepted_at || watcher.established_at || watcher.status),
      accepted_at: watcher.accepted_at ?? null,
      supervisor_state: watcher.supervisor_state ?? 'none',
      supervisor_established: watcher.supervisor_state === 'established'
        && watcher.supervisor_established !== false,
      supervisor_stage: watcher.supervisor_stage ?? null,
      supervisor_job_id: watcher.supervisor_job_id ?? null,
      supervisor_job_owner: watcher.supervisor_job_owner ?? null,
      supervisor_job_owner_kind: supervisorOwnerKind(watcher.supervisor_job_owner),
      supervisor_host_tracked: watcher.supervisor_host_tracked ?? null,
      supervisor_platform_confirmed: watcher.supervisor_platform_confirmed ?? null,
      supervisor_first_snapshot_at: watcher.supervisor_first_snapshot_at ?? null,
      supervisor_established_at: watcher.supervisor_established_at ?? null,
      supervisor_established_conditions: watcher.supervisor_established_conditions ?? null,
      supervisor_establishment_basis: watcher.supervisor_establishment_basis ?? null,
      supervisor_capability: watcher.supervisor_capability
        ?? (watcher.supervisor_state === 'degraded' ? 'in_process_only'
          : watcher.supervisor_job_id ? 'host_job' : null),
      supervisor_degraded: Boolean(watcher.supervisor_degraded),
      supervisor_degraded_reason: watcher.supervisor_degraded_reason ?? null,
      supervisor_start_error: watcher.supervisor_start_error ?? null,
      dispatch_delivery: watcher.dispatch_delivery ?? null,
      supervisor_exited_at: watcher.supervisor_exited_at ?? null,
      supervisor_exit_reason: exitReason,
      supervisor_exit_time_known: watcher.supervisor_exit_time_known ?? null,
      supervisor_exits: Array.isArray(watcher.supervisor_exits) ? watcher.supervisor_exits : [],
      author_started_at: watcher.author_started_at ?? null,
      author_session: watcher.author_session ?? watcher.next_task?.agent ?? null,
      receipt_at: watcher.receipt_at ?? null,
      next_task_claimed_at: watcher.next_task_claimed_at ?? null,
      dispatcher: watcher.dispatcher ?? null,
      parent_session: watcher.parent_session ?? watcher.conversation ?? null,
      root_session: watcher.root_session ?? null,
      current_dispatcher: watcher.dispatcher ?? null,
      waiting_host: watcher.waiting_host ?? null,
      manual_stop: watcher.manual_stop ?? null,
    };
  }
  function confirmedFacts(watcher) {
    const lifecycle = lifecycleView(watcher);
    return {
      platform_accepted: Boolean(lifecycle?.platform_accepted),
      supervisor_established: lifecycle?.supervisor_state === 'established',
      author_started: Boolean(lifecycle?.author_started_at),
      formal_receipt: Boolean(watcher?.last_receipt || lifecycle?.receipt_at),
      next_task_claimed: Boolean(watcher?.next_task_claimed),
      supervisor_exited: lifecycle?.supervisor_state === 'exited'
        || (lifecycle?.supervisor_exits?.length ?? 0) > 0,
    };
  }
  function expectedRespondersFor(watcher, view) {
    const responders = [];
    const add = (agent, taskId, source) => {
      if (!agent) return;
      if (responders.some(item => sameIdentifier(item.agent, agent))) return;
      responders.push({agent, task_id: taskId ?? null, source});
    };
    for (const item of Array.isArray(view?.active) ? view.active : []) {
      add(item?.agent ?? item?.author, item?.task_id ?? item?.id, 'active');
    }
    for (const pending of pendingTurns.values()) {
      if (watcher?.run_id && sameIdentifier(pending.runId, watcher.run_id)) {
        add(pending.agent, pending.taskCode ?? pending.taskId, 'pending_turn');
      }
    }
    if (!responders.length && watcher?.next_task?.agent) {
      add(watcher.next_task.agent, watcher.next_task.task_id, 'next_task');
    }
    if (!responders.length && watcher?.author_identity?.agent && watcher?.status === 'running') {
      add(watcher.author_identity.agent, watcher?.next_task?.task_id, 'author_identity');
    }
    return responders;
  }
  function waitGuidanceFor(watcher, view) {
    const responders = expectedRespondersFor(watcher, view);
    const slot = watcher ? supervisorSlots.get(watcher.run_id) : null;
    const supervisorActive = Boolean(slot && !slot.settled)
      || watcher?.supervisor_state === 'established';
    const canWait = responders.length > 0 && supervisorActive;
    const waitingDisabled = Boolean(watcher?.waiting_host || watcher?.manual_stop
      || watcher?.supervisor_blocked || watcher?.blocked_by?.length);
    let reason;
    if (canWait) {
      reason = `有明确回复方（${responders.map(item => item.agent).join('、')}）且监督有效；只建议短等，超时后核对一次。`;
    } else if (!responders.length && !supervisorActive) {
      reason = '当前没有正在执行的作者，也没有有效监督；长等不会被业务变化唤醒，先查回执、任务、成员和监督。';
    } else if (!responders.length) {
      reason = '监督虽在运行，但当前没有正在执行的作者；等待收件箱不会因任务/成员变化而返回，先核对派工和回执。';
    } else if (!supervisorActive) {
      reason = '有作者记录但没有有效监督；等待不会推进监督，先恢复监督或核对回执。';
    } else {
      reason = '当前有阻塞/等待宿主，长等可能空耗；先核对阻塞原因与下一步。';
    }
    return {
      can_wait: canWait && !waitingDisabled,
      expected_responder: responders.length ? responders.map(item => item.agent) : [],
      expected_responders: responders,
      suggested_timeout_ms: 30000,
      max_safe_timeout_ms: 30000,
      guard_threshold_ms: waitGuardThresholdMs,
      guard_enabled: waitGuardEnabled,
      reason,
      next_step_on_timeout: canWait && !waitingDisabled
        ? '超时后先查回执、任务、成员和监督；确认作者仍在运行再短等，状态没变就记录阻塞并报告当前调度者，不重复长等。'
        : '不要等待；先查回执、任务、成员和监督，缺少可执行者时登记等待宿主或报告阻塞。',
      notes: 'wait_agent 没有等待对象参数，只会被调用方自己的新消息唤醒；任务、成员或监督变化不会唤醒等待。'
        + (waitGuardEnabled ? `超过 ${Math.round(waitGuardThresholdMs / 1000)} 秒且能确定无在跑作者、无有效监督、无待处理恢复时，插件会拒绝并给出替代步骤；30 秒以内放行，无法确认时放行。` : ''),
    };
  }
  function waitWatcherForAgent(agentId) {
    let best = null;
    for (const map of recoveryWatchers.values()) {
      for (const watcher of map.values()) {
        if (!recoveryRunActive(watcher)) continue;
        const dispatcher = sameIdentifier(watcher.dispatcher, agentId);
        const parent = sameIdentifier(watcher.parent_session, agentId);
        const conversation = sameIdentifier(watcher.conversation, agentId);
        const root = sameIdentifier(watcher.root_session, agentId);
        if (!dispatcher && !parent && !conversation && !root) continue;
        const score = (dispatcher ? 8 : 0) + (parent ? 4 : 0) + (conversation ? 2 : 0) + (root ? 1 : 0);
        if (!best || score > best.score) best = {watcher, score, dispatcher, parent, conversation, root};
      }
    }
    return best;
  }
  function touchOpenWaits(conversation, label, at) {
    if (!conversation) return;
    let changed = false;
    for (const record of recoveryWaits.get(conversation) ?? []) {
      if (record.ended_at) continue;
      record.last_business_change_at = at ?? new Date().toISOString();
      record.last_business_change = label ?? 'business_event';
      changed = true;
    }
    if (changed) void persistRecoveryState(conversation);
  }
  function waitExpectedResponders(watcher) {
    return watcher ? expectedRespondersFor(watcher, null) : [];
  }
  function supervisorValidFor(watcher) {
    if (!watcher) return false;
    const slot = supervisorSlots.get(watcher.run_id);
    if (slot && !slot.settled && !slot.superseded) return true;
    const adopted = adoptedRuns.get(watcher.run_id);
    if (adopted?.jobId && jobIsActive(jobSnapshot(adopted.jobId))) return true;
    return watcher.supervisor_state === 'established' && !watcher.supervisor_exited_at
      && !watcher.manual_stop;
  }
  function authorRunningFor(watcher, agentId) {
    if (!watcher) return false;
    for (const item of waitExpectedResponders(watcher)) {
      if (agentId && sameIdentifier(item.agent, agentId)) continue;
      if (liveAgent(item.agent)) return true;
    }
    for (const pending of pendingTurns.values()) {
      if (!sameIdentifier(pending.runId, watcher.run_id)) continue;
      if (agentId && sameIdentifier(pending.agent, agentId)) continue;
      if (liveAgent(pending.agent)) return true;
    }
    return false;
  }
  function pendingRecoveryFor(watcher) {
    if (!watcher) return false;
    return Boolean(watcher.waiting_host || watcher.dispatcher_wake?.status === 'sent'
      || watcher.supervisor_state === 'pending');
  }
  function waitCallKey(execution) {
    if (execution?.callId) return `call:${execution.callId}`;
    if (execution?.rootCallId) return `call:${execution.rootCallId}`;
    return `agent:${execution?.agent?.id ?? ''}`;
  }
  function waitRecordFor(execution) {
    const pointer = waitCalls.get(waitCallKey(execution));
    if (!pointer) return null;
    return (recoveryWaits.get(pointer.conversation) ?? []).find(item => item.wait_id === pointer.waitId)
      ?? null;
  }
  function waitDiagnosticsFor(execution) {
    const watcherInfo = waitWatcherForAgent(execution?.agent?.id ?? null);
    const watcher = watcherInfo?.watcher;
    const responders = waitExpectedResponders(watcher);
    const now = new Date().toISOString();
    return {
      watcher, watcherInfo, responders,
      record: {
        wait_id: `wait-${String(execution?.callId ?? execution?.rootCallId ?? randomUUID()).slice(-24)}`,
        call_id: execution?.callId ?? null, root_call_id: execution?.rootCallId ?? null,
        agent: execution?.agent?.id ?? null, agent_name: execution?.agent?.name ?? null,
        role: watcherInfo?.dispatcher || watcherInfo?.parent ? 'leader'
          : watcherInfo?.root ? 'tree_root' : watcherInfo ? 'member' : 'other',
        tracked: Boolean(watcher), run_id: watcher?.run_id ?? null,
        conversation: watcher?.conversation ?? execution?.agent?.id ?? null,
        task_id: watcher?.next_task?.task_id ?? responders[0]?.task_id ?? null,
        associated_task: watcher?.next_task ?? responders[0] ?? null,
        timeout_ms: Number.isFinite(Number(execution?.arguments?.timeout_ms))
          ? Number(execution.arguments.timeout_ms) : 0,
        started_at: now, ended_at: null, duration_ms: null,
        outcome: 'waiting', end_reason: null, interrupted: false,
        expected_responder: responders.map(item => item.agent),
        expected_responders: responders,
        last_business_change_at: watcher?.last_event_at ?? watcher?.updated_at ?? null,
        last_business_change: watcher?.last_event ?? null,
        supervisor_active_at_start: supervisorValidFor(watcher),
        author_running_at_start: authorRunningFor(watcher, execution?.agent?.id ?? null),
        pending_recovery_at_start: pendingRecoveryFor(watcher),
        unattended: false, counted: false, guard_denied: false,
      },
    };
  }
  function recordWaitStart(execution) {
    if (!execution || execution.name !== 'wait_agent') return null;
    const agentId = execution.agent?.id ?? null;
    if (!agentId) return null;
    const key = waitCallKey(execution);
    const existing = waitCalls.get(key);
    if (existing) {
      return (recoveryWaits.get(existing.conversation) ?? []).find(item => item.wait_id === existing.waitId)
        ?? null;
    }
    const {record} = waitDiagnosticsFor(execution);
    const conversation = record.conversation ?? agentId;
    const list = recoveryWaits.get(conversation) ?? [];
    list.push(record);
    recoveryWaits.set(conversation, list.slice(-50));
    waitCalls.set(key, {waitId: record.wait_id, conversation});
    appendReceiptLog({run: record.run_id, task: record.task_id, step: 'wait_started',
      operation: 'wait', source: 'tool', reason_code: 'WAIT_STARTED',
      wait_id: record.wait_id, agent: record.agent, role: record.role,
      timeout_ms: record.timeout_ms, expected_responder: record.expected_responder,
      supervisor_active: record.supervisor_active_at_start,
      author_running: record.author_running_at_start});
    void persistRecoveryState(conversation);
    return record;
  }
  function summarizeWaits(waits) {
    const summary = {total: 0, waiting: 0, timeouts: 0, messages: 0, user_interrupts: 0,
      aborted: 0, disposed: 0, guard_denied: 0, unknown: 0, unattended: 0, unattended_ms: 0};
    for (const item of waits ?? []) {
      summary.total += 1;
      if (item.outcome === 'waiting') summary.waiting += 1;
      else if (item.outcome === 'timeout') summary.timeouts += 1;
      else if (item.outcome === 'message') summary.messages += 1;
      else if (item.outcome === 'user_interrupt') summary.user_interrupts += 1;
      else if (item.outcome === 'aborted') summary.aborted += 1;
      else if (item.outcome === 'disposed') summary.disposed += 1;
      else if (item.outcome === 'guard_denied') summary.guard_denied += 1;
      else summary.unknown += 1;
      if (item.unattended) {
        summary.unattended += 1;
        summary.unattended_ms += Number(item.unattended_ms ?? item.duration_ms ?? 0) || 0;
      }
    }
    return summary;
  }
  function finishWaitRecord(record, outcome, endReason, extra = {}) {
    if (!record || record.ended_at) return record;
    const now = new Date().toISOString();
    record.ended_at = now;
    record.outcome = outcome;
    record.end_reason = endReason ?? null;
    record.duration_ms = Math.max(0, Date.parse(now) - Date.parse(record.started_at));
    record.interrupted = outcome === 'user_interrupt';
    Object.assign(record, extra);
    return record;
  }
  function recordWaitEnd(execution, result) {
    if (!execution || execution.name !== 'wait_agent') return null;
    const record = waitRecordFor(execution);
    if (!record || record.ended_at) return record;
    const agentId = execution.agent?.id ?? record.agent ?? null;
    let outcome;
    let endReason;
    if (result?.isError) {
      const info = result.error?.info ?? {};
      const code = String(info.code ?? '');
      const message = String(result.error?.message ?? info.reason ?? '');
      const userAborted = Boolean(userInterruptAt.get(agentId) && Date.now() - userInterruptAt.get(agentId) < 15000);
      if (userAborted || execution.signal?.reason?.kind === 'user') {
        outcome = 'user_interrupt'; endReason = 'user_interrupt';
      } else if (code === 'WAIT_UNAVAILABLE' || /WAIT_UNAVAILABLE|disposed|unavailable/i.test(message)) {
        outcome = 'disposed'; endReason = 'WAIT_UNAVAILABLE';
      } else if (code === 'ABORTED' || code === 'ABORTED_BEFORE_DISPATCH'
        || execution.signal?.aborted || /abort|cancel/i.test(message)) {
        outcome = 'aborted'; endReason = code || 'aborted';
      } else {
        outcome = 'unknown'; endReason = code || 'error_without_wait_evidence';
      }
    } else {
      const value = result?.value;
      if (value && typeof value === 'object' && 'timedOut' in value) {
        if (value.timedOut === true) { outcome = 'timeout'; endReason = 'timeout'; }
        else if (value.timedOut === false) { outcome = 'message'; endReason = 'message'; }
        else { outcome = 'unknown'; endReason = 'timedOut_not_boolean'; }
      } else {
        outcome = 'unknown'; endReason = 'no_wait_result_evidence';
      }
    }
    const watcher = waitWatcherForAgent(agentId)?.watcher
      ?? (record.conversation ? watcherFor(record.run_id, record.conversation) : null);
    const authorLive = authorRunningFor(watcher, agentId);
    const supervisorActive = supervisorValidFor(watcher);
    const pendingRecovery = pendingRecoveryFor(watcher);
    const unattended = outcome !== 'message' && outcome !== 'user_interrupt'
      && !authorLive && !supervisorActive && !pendingRecovery;
    finishWaitRecord(record, outcome, endReason,
      {unattended, counted: true,
        author_running_at_end: authorLive, supervisor_active_at_end: supervisorActive,
        pending_recovery_at_end: pendingRecovery});
    // 无人可等耗时必须在起止时间与总时长算好后再写，否则会得到空值。
    record.unattended_ms = unattended ? record.duration_ms : 0;
    waitCalls.delete(waitCallKey(execution));
    const conversation = record.conversation;
    appendReceiptLog({run: record.run_id, task: record.task_id, step: 'wait_ended',
      operation: 'wait', source: 'tool', reason_code: outcome === 'timeout' ? 'WAIT_TIMEOUT'
        : outcome === 'user_interrupt' ? 'WAIT_USER_INTERRUPT'
          : outcome === 'guard_denied' ? 'WAIT_GUARD_DENIED' : 'WAIT_ENDED',
      wait_id: record.wait_id, agent: record.agent, outcome, end_reason: endReason,
      duration_ms: record.duration_ms, expected_responder: record.expected_responder,
      unattended, supervisor_active: supervisorActive, author_running: authorLive,
      pending_recovery: pendingRecovery});
    void noteRecovery(conversation, {kind: outcome === 'timeout' ? 'wait_timeout'
      : outcome === 'user_interrupt' ? 'wait_user_interrupt' : outcome === 'guard_denied'
        ? 'wait_guard_denied' : 'wait_ended',
    operation: 'wait', source: 'tool', run_id: record.run_id, run: record.run_id,
    task_id: record.task_id, wait_id: record.wait_id, agent: record.agent, outcome,
    end_reason: endReason, duration_ms: record.duration_ms, unattended,
    key: `wait_end:${record.wait_id}`});
    void persistRecoveryState(conversation);
    return record;
  }
  function interruptWaitRecords(agentId, {outcome = 'user_interrupt', endReason = 'user_interrupt',
    onlyOpen = false} = {}) {
    let changed = false;
    const cutoff = Date.now() - 15000;
    for (const [conversation, list] of recoveryWaits) {
      for (const record of list) {
        if (!sameIdentifier(record.agent, agentId)) continue;
        if (record.ended_at) {
          // 工具结果可能先以“中止”到达，随后回合结束才说明是用户打断；在短时间内把这类等待改判为用户打断。
          if (!onlyOpen && record.outcome === 'aborted'
            && Date.parse(record.ended_at) >= cutoff) {
            record.outcome = outcome;
            record.end_reason = endReason;
            record.interrupted = outcome === 'user_interrupt';
            if (outcome === 'user_interrupt') {
              // 用户主动打断不是“无人可等”；改判后不再计入 unattended 与空耗时长。
              record.unattended = false;
              record.unattended_ms = 0;
            }
            changed = true;
          }
          continue;
        }
        finishWaitRecord(record, outcome, endReason, {interrupted: outcome === 'user_interrupt'});
        const watcher = watcherFor(record.run_id, record.conversation);
        const unattended = outcome !== 'user_interrupt'
          && !authorRunningFor(watcher, agentId) && !supervisorValidFor(watcher)
          && !pendingRecoveryFor(watcher);
        record.unattended = unattended;
        record.counted = true;
        record.unattended_ms = unattended ? record.duration_ms : 0;
        appendReceiptLog({run: record.run_id, task: record.task_id, step: 'wait_ended',
          operation: 'wait', source: 'event', reason_code: outcome === 'user_interrupt'
            ? 'WAIT_USER_INTERRUPT' : 'WAIT_INTERRUPTED',
          wait_id: record.wait_id, agent: record.agent, outcome, end_reason: endReason,
          duration_ms: record.duration_ms, unattended});
        void noteRecovery(conversation, {kind: outcome === 'user_interrupt'
          ? 'wait_user_interrupt' : 'wait_interrupted', operation: 'wait', source: 'event',
        run_id: record.run_id, run: record.run_id, task_id: record.task_id,
        wait_id: record.wait_id, agent: record.agent, outcome, end_reason: endReason,
        duration_ms: record.duration_ms, unattended, key: `wait_end:${record.wait_id}`});
        changed = true;
      }
    }
    for (const [key, pointer] of [...waitCalls.entries()]) {
      const list = recoveryWaits.get(pointer.conversation) ?? [];
      const record = list.find(item => item.wait_id === pointer.waitId);
      if (!record || record.ended_at || sameIdentifier(record.agent, agentId)) waitCalls.delete(key);
    }
    if (changed) {
      for (const [conversation, list] of recoveryWaits) {
        if (list.some(record => sameIdentifier(record.agent, agentId))) void persistRecoveryState(conversation);
      }
    }
    return changed;
  }
  function waitRecordsFor(conversations) {
    const list = [];
    for (const conversation of conversations) {
      list.push(...(recoveryWaits.get(conversation) ?? []).map(record => ({...record,
        conversation})));
    }
    return list.sort((a, b) => String(a.started_at).localeCompare(String(b.started_at))).slice(-50);
  }
  function waitOutcomeLabel(watcher) {
    if (!watcher) return 'unknown';
    if (watcher.manual_stop && !watcher.manual_stop.cleared_at) return 'manual_stop';
    if (watcher.waiting_host) return 'waiting_host';
    return 'active';
  }
  /** 窄范围守卫：只拒绝“已跟踪的活跃轮次负责人 + 超阈值长等 + 能确认无人可等”的 wait_agent。 */
  function guardWaitExecution(execution) {
    if (!waitGuardEnabled || execution?.name !== 'wait_agent') return undefined;
    const agentId = execution.agent?.id ?? null;
    if (!agentId) return undefined;
    const timeout = Number(execution.arguments?.timeout_ms ?? 0);
    if (!Number.isFinite(timeout) || timeout <= waitGuardThresholdMs) return undefined;
    const info = waitWatcherForAgent(agentId);
    const watcher = info?.watcher;
    if (!watcher || !(info.dispatcher || info.parent)) return undefined;
    if (!recoveryRunActive(watcher)) return undefined;
    if (authorRunningFor(watcher, agentId)) return undefined;
    if (supervisorValidFor(watcher)) return undefined;
    if (pendingRecoveryFor(watcher)) return undefined;
    if (watcher.dispatcher_wake?.status === 'sent') return undefined;
    const manual = Boolean(watcher.manual_stop && !watcher.manual_stop.cleared_at);
    const reason = manual
      ? 'WAIT_UNATTENDED：后台监督此前已被手动停止，轮次不会自动重建；wait_agent 不会被任务、成员或回执变化唤醒，长等只会空耗。请先向用户说明“已手动停止、待办保留”，由用户明确继续或由当前调度者执行恢复后再推进；等待期间只做短等（30 秒以内）。'
      : 'WAIT_UNATTENDED：当前轮次没有正在运行的作者，也没有有效监督或待处理的恢复事件；wait_agent 只等调用方自己的新消息，不会被任务、成员或回执变化唤醒，长等只会空耗。请先查看回执、任务、成员与监督；有作者在跑再短等（30 秒以内），无人可等时登记等待或向用户报告阻塞，不要长等。';
    const record = recordWaitStart(execution);
    const now = new Date().toISOString();
    if (record && !record.ended_at) {
      finishWaitRecord(record, 'guard_denied', 'unattended_leader_wait',
        {unattended: true, counted: true, guard_denied: true,
          guard_reason: manual ? 'SUPERVISOR_MANUAL_STOP' : 'NO_AUTHOR_NO_SUPERVISOR_NO_RECOVERY',
          ended_at: now});
      record.unattended_ms = record.duration_ms;
      record.ended_at = record.ended_at ?? now;
      waitCalls.delete(waitCallKey(execution));
      appendReceiptLog({run: record.run_id, task: record.task_id, step: 'wait_guard_denied',
        operation: 'wait', source: 'guard', reason_code: 'DIRECTOR_WAIT_UNATTENDED',
        wait_id: record.wait_id, agent: record.agent, timeout_ms: record.timeout_ms,
        outcome: 'guard_denied', end_reason: record.end_reason,
        guard_reason: record.guard_reason, unattended: true,
        expected_responder: record.expected_responder});
      void noteRecovery(record.conversation, {kind: 'wait_guard_denied', operation: 'wait',
        source: 'guard', run_id: record.run_id, run: record.run_id, task_id: record.task_id,
        wait_id: record.wait_id, agent: record.agent, outcome: 'guard_denied',
        end_reason: record.end_reason, guard_reason: record.guard_reason,
        key: `wait_end:${record.wait_id}`});
      void persistRecoveryState(record.conversation);
    }
    return {reason, info: {name: 'WaitUnattendedError', code: 'DIRECTOR_WAIT_UNATTENDED',
      reason: manual ? 'SUPERVISOR_MANUAL_STOP' : 'NO_AUTHOR_NO_SUPERVISOR_NO_RECOVERY'}};
  }
  function installWaitRuntime() {
    if (!waitHooksInstalled) {
      waitHooksInstalled = true;
      try {
        ctx.on('tools/pre-execute', async (execution, next) => {
          try {
            if (execution?.name === 'wait_agent') recordWaitStart(execution);
          } catch { /* 诊断失败不阻断工具 */ }
          return next();
        });
        ctx.on('tools/result', (execution, result) => {
          try {
            if (execution?.name === 'wait_agent') recordWaitEnd(execution, result);
          } catch (cause) {
            appendReceiptLog({step: 'wait_record_failed', operation: 'wait', source: 'tool',
              reason_code: failureCode(cause, 'WAIT_RECORD_FAILED')});
          }
        });
      } catch (cause) {
        appendReceiptLog({step: 'wait_hooks_unavailable', operation: 'wait', source: 'plugin',
          reason_code: failureCode(cause, 'WAIT_HOOKS_UNAVAILABLE')});
      }
    }
    if (!waitGuardInstalled && waitGuardEnabled) {
      waitGuardInstalled = true;
      try {
        if (typeof ctx.tools?.guard === 'function') {
          ctx.tools.guard(execution => guardWaitExecution(execution));
        } else {
          appendReceiptLog({step: 'wait_guard_unavailable', operation: 'wait', source: 'plugin',
            reason_code: 'TOOLS_GUARD_UNAVAILABLE'});
        }
      } catch (cause) {
        appendReceiptLog({step: 'wait_guard_unavailable', operation: 'wait', source: 'plugin',
          reason_code: failureCode(cause, 'WAIT_GUARD_UNAVAILABLE')});
      }
    }
  }
  function recordWatcherNotification(watcher, entry) {
    if (!watcher) return null;
    const list = Array.isArray(watcher.notifications) ? [...watcher.notifications] : [];
    if (list.some(item => item.key && item.key === entry.key)) {
      return list.find(item => item.key === entry.key);
    }
    const record = {at: new Date().toISOString(), delivered_at: null, delivery: 'pending', ...entry};
    list.push(record);
    const faults = list.filter(item => ['task_interrupted', 'supervisor_exit', 'supervision_pending'].includes(item.kind)
      && !item.delivered_at);
    watcher.notifications = [...new Set([...list.slice(-20), ...faults])];
    watcher.pending_notifications = watcher.notifications.filter(item => !item.delivered_at).slice(-10);
    return record;
  }
  async function deliverBusinessNotice(watcher, entry, {wake = false, signal} = {}) {
    const dispatcher = currentDispatcherId(watcher);
    const rootId = watcher?.root_session;
    const root = rootId ? liveAgent(rootId) : null;
    const target = dispatcher ? liveAgent(dispatcher) : null;
    const runtime = ctx.get('subagents');
    let delivered = false;
    let delivery = 'pending';
    const noticeSignal = signal ?? AbortSignal.timeout(3000);
    try {
      if (target && root && !sameIdentifier(root.id, target.id)
        && typeof runtime?.sendMessage === 'function') {
        await runtime.sendMessage(root, target.id, [{type: 'text', text: entry.text}], {signal: noticeSignal});
        delivered = true;
        delivery = 'root_message';
      } else if (target && root && sameIdentifier(root.id, target.id)) {
        delivery = 'root_self_pending';
      } else if (!target && root && wake && dispatcher && !sameIdentifier(dispatcher, root.id)
        && typeof runtime?.sendMessage === 'function') {
        // 只有需要负责人本人补处置的通知才冷恢复负责人；普通进度只落盘等待下一次事件。
        await runtime.sendMessage(root, dispatcher, [{type: 'text', text: entry.text}], {signal: noticeSignal});
        delivered = true;
        delivery = 'root_wake_dispatcher';
      }
    } catch {
      delivery = 'failed';
    }
    let deliveredBy = delivered ? (root?.id ?? null) : null;
    let recipient = dispatcher ?? null;
    if (!delivered && wake && ['task_interrupted', 'supervisor_exit', 'supervision_pending'].includes(entry.kind) && root
        && typeof runtime?.sendMessage === 'function') {
      for (const candidate of [entry.origin_agent, dispatcher]) {
        const sender = candidate && !sameIdentifier(candidate, root.id) ? callerAgent(candidate) : null;
        if (!sender) continue;
        try {
          await runtime.sendMessage(sender, root.id, [{type: 'text', text: entry.text}],
            {signal: signal ?? AbortSignal.timeout(3000)});
          delivered = true;
          deliveredBy = sender.id;
          recipient = root.id;
          delivery = 'upstream_alert';
          break;
        } catch {
          delivery = 'upstream_pending';
        }
      }
    }
    entry.delivery = delivery;
    entry.delivery_target = recipient;
    entry.host_sender = deliveredBy;
    entry.delivered_at = delivered ? new Date().toISOString() : null;
    if (!delivered && target) entry.delivery = delivery === 'pending' ? 'pending' : delivery;
    return entry;
  }
  async function flushWorkflowFailures(runId, watcher, conversation) {
    if (!watcher || failureFlushes.has(runId)) return;
    if (!(watcher.pending_failure_reports ?? []).some(item => !item.resolved_at)) return;
    failureFlushes.add(runId);
    const attempted = new Set();
    try {
      while (true) {
        const pending = (watcher.pending_failure_reports ?? []).find(item => !item.resolved_at
          && !attempted.has(item.body.failure_report_id));
        if (!pending) break;
        attempted.add(pending.body.failure_report_id);
        try {
          const reply = await request('director-run/' + runId + '/fail', pending.body, AbortSignal.timeout(5000));
          pending.platform = reply?.obsolete ? 'obsolete' : 'recorded';
          pending.resolved_at = new Date().toISOString();
        } catch (cause) {
          const code = failureCode(cause, 'FAILURE_REPORT_PENDING');
          pending.platform = ['AUTHORIZATION_EXPIRED', 'DISPATCH_SESSION_MISMATCH',
            'SUPERVISOR_SUPERSEDED', 'RUN_CLOSED', 'NOT_FOUND'].includes(code) ? 'obsolete' : 'pending';
          if (pending.platform === 'obsolete') pending.resolved_at = new Date().toISOString();
          appendReceiptLog({run: runId, task: pending.body.task_id, operation: 'report_failure',
            step: 'report_task_failure', reason_code: code, result: pending.platform});
        }
      }
    } finally {
      failureFlushes.delete(runId);
      if (conversation) await persistRecoveryState(conversation);
    }
  }

  async function reportWorkflowFailure(runId, watcher, conversation, body, author) {
    if (!watcher && (!conversation || body.reason_kind === 'user_stop')) {
      try {
        return await request('director-run/' + runId + '/fail', body, AbortSignal.timeout(5000));
      } catch (cause) {
        if (!conversation) throw cause;
      }
    }
    if (!watcher) {
      // 非人工异常在同步宿主也先建立持久待报记录，避免只有后台模式才会上报。
      watcher = {run_id: runId, conversation, dispatcher: body.dispatcher, status: 'running',
        active: true, root_session: captureRootId(liveAgent(body.dispatcher))?.id ?? null};
      recoveryWatchersFor(conversation).set(runId, watcher);
    }
    const items = watcher.pending_failure_reports ?? [];
    if (!items.some(item => item.body.failure_report_id === body.failure_report_id)) {
      watcher.pending_failure_reports = [...items.filter(item => !item.resolved_at),
        ...items.filter(item => item.resolved_at).slice(-30),
        {body, at: new Date().toISOString(), platform: 'pending'}];
      await persistRecoveryState(conversation);
    }
    const task = watcher.next_task?.task_id === body.task_id ? watcher.next_task?.task_code : null;
    const text = '轮次 ' + (watcher.run_code ?? runId) + ' 的任务 ' + (task ?? body.task_id)
      + ' 已中断：' + body.error + '。'
      + (body.reason_kind === 'user_stop' ? '已保留现场，等待用户明确继续。'
        : '已保留原任务，其他可执行任务继续；请核对重试或接手状态。');
    await Promise.allSettled([
      notifyWatcher(watcher, {kind: 'task_interrupted', text, origin_agent: author ?? null,
        key: 'failure:' + body.failure_report_id}, {conversation, wake: true}),
      flushWorkflowFailures(runId, watcher, conversation),
    ]);
  }

  async function notifyWatcher(watcher, notice, {conversation, wake = false, signal} = {}) {
    if (!watcher) return null;
    const conv = conversation ?? watcher.conversation ?? watcherFor(watcher.run_id)?.conversation;
    const entry = recordWatcherNotification(watcher, {run_id: watcher.run_id, ...notice,
      key: notice.key ?? `${notice.kind}:${watcher.run_id}:${notice.at ?? notice.serial ?? ''}`});
    if (entry && !entry.delivered_at) {
      await deliverBusinessNotice(watcher, entry, {wake, signal});
      watcher.pending_notifications = (watcher.notifications ?? [])
        .filter(item => !item.delivered_at).slice(-10);
    }
    if (conv) {
      if (entry?.delivered_at) {
        void noteRecovery(conv, {kind: 'notice_delivered', operation: 'recovery', source: 'plugin',
          run_id: watcher.run_id, run_code: watcher.run_code ?? null,
          key: `notice_delivered:${entry.key}:${entry.delivered_at}`,
          text: (entry.delivery === 'upstream_alert' ? '异常已上报上级：' : '进度通知已送达当前调度者：') + entry.text, result: 'delivered', deferPersist: true});
      } else {
        void noteRecovery(conv, {kind: 'notice_pending', operation: 'recovery', source: 'plugin',
          run_id: watcher.run_id, run_code: watcher.run_code ?? null,
          key: `notice_pending:${entry?.key ?? notice.kind ?? ''}`,
          text: `通知暂未送达，已落盘待查看：${notice.text}`, result: 'pending', deferPersist: true});
      }
      await persistRecoveryState(conv);
    }
    return entry;
  }
  function publicWatcher(watcher) {
    if (!watcher) return null;
    const slot = supervisorSlots.get(watcher.run_id);
    const supervisorActive = Boolean(slot && !slot.settled);
    return {run_id: watcher.run_id, run_code: watcher.run_code ?? null,
      established_at: watcher.established_at ?? null,
      task_id: watcher.next_task?.task_id ?? watcher.task_id ?? null,
      task_code: watcher.next_task?.task_code ?? watcher.task_code ?? null,
      status: watcher.status ?? null, stage: watcher.stage ?? null,
      dispatcher: watcher.dispatcher ?? null, owner: watcher.owner ?? watcher.responsible?.dispatcher
        ?? watcher.dispatcher ?? null,
      dispatch_generation: watcher.dispatch_generation ?? null,
      takeover_generation: watcher.takeover_generation ?? null,
      dispatch_binding: watcher.dispatch_binding ?? null,
      recovery_state: watcher.recovery_state ?? null,
      recovery: watcher.recovery ?? null,
      blockers: watcher.blockers ?? [], blocked_by: watcher.blocked_by ?? [],
      author_identity: watcher.author_identity ?? null,
      last_receipt: watcher.last_receipt ?? null, next_task: watcher.next_task ?? null,
      responsible: watcher.responsible ?? null, next_action: watcher.next_action ?? null,
      supervisor: {established: Boolean(watcher.supervisor_state === 'established'),
        state: watcher.supervisor_state ?? 'none', active: supervisorActive,
        supervisor_id: watcher.supervisor_id ?? null,
        supervisor_generation: watcher.supervisor_generation ?? null,
        trigger: watcher.supervisor_trigger ?? null,
        exited_at: watcher.supervisor_exited_at ?? null, last_exit: watcher.last_exit ?? null},
      supervisor_established: watcher.supervisor_state === 'established' || Boolean(watcher.supervisor_established),
      next_task_claimed: Boolean(watcher.next_task_claimed ?? watcher.recovery_state?.next_task_claimed),
      run_resumed: Boolean(watcher.run_resumed ?? watcher.recovery_state?.run_resumed),
      waiting_host: watcher.waiting_host ?? null,
      dispatcher_session: watcher.dispatcher ?? null,
      parent_session: watcher.parent_session ?? watcher.conversation ?? null,
      root_session: watcher.root_session ?? null,
      current_dispatcher: watcher.dispatcher ?? null,
      supervisor_job_id: watcher.supervisor_job_id ?? null,
      supervisor_job_owner: watcher.supervisor_job_owner ?? null,
      supervisor_stage: watcher.supervisor_stage ?? null,
      supervisor_host_tracked: watcher.supervisor_host_tracked ?? null,
      supervisor_platform_confirmed: watcher.supervisor_platform_confirmed ?? null,
      supervisor_first_snapshot_at: watcher.supervisor_first_snapshot_at ?? null,
      supervisor_established_conditions: watcher.supervisor_established_conditions ?? null,
      supervisor_establishment_basis: watcher.supervisor_establishment_basis ?? null,
      supervisor_capability: watcher.supervisor_capability
        ?? (watcher.supervisor_state === 'degraded' ? 'in_process_only'
          : watcher.supervisor_job_id ? 'host_job' : null),
      supervisor_degraded: Boolean(watcher.supervisor_degraded),
      supervisor_degraded_reason: watcher.supervisor_degraded_reason ?? null,
      supervisor_start_error: watcher.supervisor_start_error ?? null,
      author_started_at: watcher.author_started_at ?? null,
      author_started_source: watcher.author_started_source ?? null,
      author_started_session: watcher.author_started_session ?? null,
      dispatch_delivery: watcher.dispatch_delivery ?? null,
      dispatch_delivery_history: watcher.dispatch_delivery_history ?? [],
      candidate_summary: watcher.candidate_summary ?? null,
      ...(watcher.candidate_check_version !== undefined
        ? {check_version: watcher.candidate_check_version,
          check_version_source: watcher.candidate_check_version_source ?? null} : {}),
      ...(watcher.candidate_candidate_set_version !== undefined
        ? {candidate_set_version: watcher.candidate_candidate_set_version} : {}),
      ...(watcher.candidate_candidate_excluded !== undefined
        ? {candidate_excluded: watcher.candidate_candidate_excluded} : {}),
      ...(watcher.candidate_raw_staging !== undefined
        ? {raw_staging: watcher.candidate_raw_staging,
          raw_staging_count: watcher.candidate_raw_staging_count ?? null} : {}),
      supervisor_established_at: watcher.supervisor_established_at ?? null,
      supervisor_exited_at: watcher.supervisor_exited_at ?? null,
      supervisor_exit_reason: watcher.supervisor_exit_reason ?? watcher.last_exit ?? null,
      supervisor_exit_time_known: watcher.supervisor_exit_time_known ?? null,
      supervisor_exits: watcher.supervisor_exits ?? [],
      lifecycle: lifecycleView(watcher),
      confirmed_facts: confirmedFacts(watcher),
      next_step: watcher.next_step ?? watcher.next_action ?? null,
      next_step_owner: watcher.next_step_owner ?? watcher.responsible?.dispatcher
        ?? watcher.dispatcher ?? null,
      responsible: watcher.responsible ?? {dispatcher: watcher.dispatcher ?? null,
        parent_session: watcher.parent_session ?? watcher.conversation ?? null,
        root_session: watcher.root_session ?? null},
      manual_stop: watcher.manual_stop ?? null,
      pending_notifications: (watcher.notifications ?? []).filter(item => !item.delivered_at).slice(-10),
      notifications: (watcher.notifications ?? []).slice(-10),
      dispatcher_wake: watcher.dispatcher_wake ?? null,
      wait_guidance: waitGuidanceFor(watcher),
      active: recoveryRunActive(watcher), source: watcher.source ?? null,
      last_error: watcher.last_error ?? null, updated_at: watcher.updated_at ?? null};
  }
  function recoveryChannelView(conversation) {
    const channel = recoveryChannels.get(conversation);
    return {conversation, connected: Boolean(channel?.connected), supported: channel?.supported ?? null,
      cursor: recoveryCursors.get(conversation) ?? channel?.cursor ?? null,
      waiting_host: channel?.waitingHost ?? null, last_error: channel?.lastError ?? null,
      supervisors: [...supervisorSlots.entries()].filter(([runId]) => {
        const watcher = watcherFor(runId, conversation);
        return watcher && sameIdentifier(watcher.conversation ?? conversation, conversation);
      }).map(([runId, slot]) => ({run_id: runId, supervisor_id: slot.supervisorId,
        generation: slot.generation, trigger: slot.trigger, settled: slot.settled}))};
  }
  async function persistRecoveryState(conversation, {strict = false, checkpoint} = {}) {
    if (!conversation) return;
    const map = recoveryWatchers.get(conversation);
    const notices = recoveryNotices.get(conversation) ?? [];
    const waits = (recoveryWaits.get(conversation) ?? []).slice(-50);
    const watchers = [...(map?.values() ?? [])].map(watcher => ({...watcher, active: recoveryRunActive(watcher)}));
    const channel = recoveryChannels.get(conversation);
    const file = recoveryFilePath(conversation);
    const previous = recoveryWriteChains.get(conversation) ?? Promise.resolve();
    const next = previous.catch(() => {}).then(async () => {
      // 队列中的普通状态写入不得把刚持久化的逐帧确认位置退回旧值。
      const cursor = checkpoint ?? recoveryCursors.get(conversation) ?? channel?.cursor ?? null;
      if (!watchers.length && !notices.length && !waits.length && !cursor) {
        await unlink(file).catch(error => { if (error.code !== 'ENOENT') throw error; });
        return;
      }
      const record = {conversation, updated_at: new Date().toISOString(),
        cursor,
        channel: {connected: Boolean(channel?.connected), supported: channel?.supported ?? null,
          waiting_host: channel?.waitingHost ?? null, last_error: channel?.lastError ?? null},
        watchers, notices: notices.slice(-80), waits};
      await writeAtomic(file, JSON.stringify(record, null, 2), {strict: true});
      if (checkpoint) {
        recoveryCursors.set(conversation, checkpoint);
        if (channel) channel.cursor = checkpoint;
      }
    }).catch(cause => {
      appendReceiptLog({step: 'recovery_checkpoint_failed', operation: 'recovery', source: 'plugin',
        reason_code: failureCode(cause, 'RECOVERY_CHECKPOINT_FAILED')});
      if (strict) throw cause;
    });
    recoveryWriteChains.set(conversation, next);
    return next;
  }
  async function loadRecoveryState() {
    if (recoveryLoaded) return;
    if (recoveryLoading) { await recoveryLoading; return; }
    recoveryLoading = (async () => {
      let names = [];
      try { names = await readdir(spool); } catch { names = []; }
      for (const name of names) {
        if (!name.startsWith('drama-pipeline-recovery-') || !name.endsWith('.json')) continue;
        let record;
        try { record = JSON.parse(await readFile(join(spool, name), 'utf8')); } catch { continue; }
        const conversation = record?.conversation;
        if (!conversation) continue;
        const map = recoveryWatchersFor(conversation);
        for (const watcher of Array.isArray(record.watchers) ? record.watchers : []) {
          if (!watcher?.run_id || map.has(watcher.run_id)) continue;
          map.set(watcher.run_id, {...watcher, conversation: watcher.conversation ?? conversation,
            active: recoveryRunActive(watcher), restored: true,
            // 保留上一进程的监督身份、代次与作业编号供启动对账；旧实例已不在内存，不当作当前有效监督。
            supervisor_id: null,
            restored_supervisor_id: watcher.supervisor_id ?? watcher.restored_supervisor_id ?? null,
            restored_supervisor_state: watcher.supervisor_state ?? 'none',
            supervisor_state: watcher.supervisor_state === 'established' ? 'restored'
              : (watcher.supervisor_state ?? 'none')});
        }
        if (Array.isArray(record.notices) && !recoveryNotices.has(conversation)) {
          recoveryNotices.set(conversation, record.notices.slice(-80));
        }
        if (Array.isArray(record.waits) && !recoveryWaits.has(conversation)) {
          recoveryWaits.set(conversation, record.waits.slice(-50).map(item => ({...item})));
        }
        if (record.cursor && !recoveryCursors.has(conversation)) recoveryCursors.set(conversation, record.cursor);
      }
      recoveryLoaded = true;
    })();
    try { await recoveryLoading; } finally { recoveryLoading = null; }
  }
  function recoverySeenSet(conversation) {
    let set = recoverySeen.get(conversation);
    if (!set) { set = new Set(); recoverySeen.set(conversation, set); }
    return set;
  }
  async function noteRecovery(conversation, notice) {
    if (!conversation) return false;
    const key = notice.key ?? `${notice.kind ?? notice.event ?? 'notice'}:${notice.run_id ?? ''}:${notice.cursor ?? ''}:${notice.task_id ?? ''}:${notice.receipt_id ?? ''}`;
    const seen = recoverySeenSet(conversation);
    if (seen.has(key)) return false;
    seen.add(key);
    if (seen.size > 400) { for (const item of [...seen].slice(0, 100)) seen.delete(item); }
    const entry = {at: new Date().toISOString(), ...notice, key};
    const list = recoveryNotices.get(conversation) ?? [];
    list.push(entry);
    recoveryNotices.set(conversation, list.slice(-80));
    appendReceiptLog({run: notice.run_id ?? notice.run, task: notice.task_id ?? notice.task,
      step: notice.kind ?? 'recovery_notice', operation: notice.operation ?? 'recovery',
      source: notice.source ?? 'recovery', recovery_trigger: notice.trigger ?? null,
      event: notice.event ?? null, reason_code: notice.reason_code ?? null,
      supervisor_id: notice.supervisor_id ?? null,
      supervisor_generation: notice.supervisor_generation ?? null,
      generation: notice.generation ?? null, result: notice.result ?? 'noted'});
    if (!notice.deferPersist) void persistRecoveryState(conversation);
    return true;
  }
  function recoveryWaitEntry(conversation, runId, reasonCode, reason, nextAction) {
    const watcher = watcherFor(runId, conversation);
    const entry = {reason_code: reasonCode, reason,
      next_action: nextAction ?? '宿主下一次可用事件（用户发消息、新会话创建、工具调用或平台恢复通知）到来时自动继续；无需反复查询。',
      at: new Date().toISOString(), retry_on: 'host_event_or_tool'};
    if (watcher) {
      watcher.waiting_host = entry;
      watcher.updated_at = new Date().toISOString();
    }
    return entry;
  }
  function recordWaitingHost(conversation, runId, reasonCode, reason, nextAction) {
    const entry = recoveryWaitEntry(conversation, runId, reasonCode, reason, nextAction);
    void noteRecovery(conversation, {kind: 'waiting_host', operation: 'recovery', run_id: runId,
      run: runId, reason_code: reasonCode, trigger: null,
      key: `waiting_host:${runId}:${reasonCode}`, deferPersist: true});
    void persistRecoveryState(conversation);
    return entry;
  }
  /**
   * 解析“平台调度身份”和“宿主可执行发送者”：
   * - parent 始终是平台调度者（负责人/接管者）的身份，可能只是冷会话占位，不能拿它当已释放的 Agent 发送；
   * - actor 是当前真实在线的发送者：负责人在线用负责人，负责人离线但树根在线用树根；
   * - 两者都不在线时 actor 为空，调用方应登记等待宿主，不得领取或失败。
   * 树根只作宿主发送者，不替换平台 conversation/dispatcher。
   */
  function recoveryDispatchContextFor(conversation, dispatcher, parentHint, watcher, options = {}) {
    const effective = dispatcher ?? watcher?.dispatcher ?? conversation;
    const watcherRoot = watcher?.root_session ?? null;
    let rootId = watcherRoot;
    let root = rootId ? liveAgent(rootId) : null;
    // 只在能取得确切存活实例时调用 rootOf；已释放的旧对象不能用于取根。
    for (const candidate of [parentHint, options.actorHint, liveAgent(effective), liveAgent(conversation)]) {
      if (root) break;
      if (!candidate?.id) continue;
      const live = liveAgent(candidate.id);
      if (!live) continue;
      try {
        const resolved = rootOfAgent(live);
        if (resolved?.id) {
          rootId = resolved.id;
          root = liveAgent(resolved.id) ?? resolved;
          break;
        }
      } catch { /* 继续尝试其他在线入口 */ }
    }
    const liveDispatcher = liveAgent(effective);
    const actor = liveDispatcher ?? root ?? null;
    const parent = liveDispatcher ?? {id: effective, display_name: null, cold: true};
    return {conversation, dispatcher: effective, parent, actor, rootId: rootId ?? null,
      root, mode: liveDispatcher ? 'dispatcher' : root ? 'root' : 'none'};
  }
  function recoveryParentFor(conversation, dispatcher, parentHint) {
    return recoveryDispatchContextFor(conversation, dispatcher, parentHint, null).actor;
  }
  /** 当前调度者与树根都不可用时，登记等待宿主；保留平台待办与恢复目标，不误报监督已建立。 */
  function registerWaitingHost(conversation, watcher, runId, reasonCode, reason) {
    const entry = recoveryWaitEntry(conversation, runId, reasonCode, reason,
      '等待下一次宿主事件（用户消息、树根/负责人上线、作者交付、工具调用或平台恢复通知）后继续；不轮询。');
    if (watcher) {
      watcher.waiting_host = entry;
      watcher.updated_at = new Date().toISOString();
    }
    void noteRecovery(conversation, {kind: 'waiting_host', operation: 'recovery', source: 'plugin',
      run_id: runId, run_code: watcher?.run_code ?? null, reason_code: reasonCode,
      key: `waiting_host:${runId}:${reasonCode}`, deferPersist: true,
      text: `等待宿主恢复：${reason}`});
    if (watcher) {
      void notifyWatcher(watcher, {kind: 'waiting_host', text: `等待宿主恢复：${reason}`,
        key: `waiting_host:${runId}:${reasonCode}`}, {conversation, wake: false});
    }
    return entry;
  }
  /**
   * 作者是否开始只认平台回读的插件上报事实或宿主回合证据（见 recordAuthorStarted）。
   * 平台明确回 author_started=false 时清除旧时间、来源和会话（纠正错报）；缺省或 lifecycle.known=false
   * 只表示未知，不能据此清掉已确认的开始事实。active/已领取不等于作者已开始。
   */
  function applyPlatformAuthorStarted(watcher, view) {
    if (!watcher || !view || typeof view !== 'object') return;
    const topFalse = view.author_started === false
      || (view.watch && typeof view.watch === 'object' && view.watch.author_started === false);
    if (topFalse) {
      watcher.author_started_at = null;
      watcher.author_started_at_epoch = null;
      watcher.author_started_session = null;
      watcher.author_started_source = null;
      watcher.author_started_evidence = null;
      watcher.author_started_reported_at = null;
      watcher.author_started_cleared_at = new Date().toISOString();
      return;
    }
    const lifecycle = view.lifecycle?.author_started ?? view.recovery?.lifecycle?.author_started ?? null;
    const lifecycleKnown = lifecycle && typeof lifecycle === 'object' ? lifecycle.known === true : false;
    const explicitTrue = view.author_started === true
      || (view.watch && typeof view.watch === 'object' && view.watch.author_started === true)
      || lifecycleKnown;
    if (!explicitTrue) return;
    const startedRaw = view.author_started_at ?? view.watch?.author_started_at
      ?? view.recovery?.author_started_at
      ?? (lifecycleKnown ? lifecycle.at : null);
    const startedMs = typeof startedRaw === 'number' ? startedRaw * 1000
      : startedRaw ? new Date(startedRaw).getTime() : NaN;
    if (Number.isFinite(startedMs)) {
      watcher.author_started_at = new Date(startedMs).toISOString();
      watcher.author_started_at_epoch = Math.floor(startedMs / 1000);
    }
    const session = view.author_session ?? view.watch?.author_session
      ?? view.author_started_session ?? (lifecycleKnown ? lifecycle.session : null);
    if (session) watcher.author_started_session = session;
    const source = view.author_started_source ?? view.watch?.author_started_source
      ?? (lifecycleKnown ? lifecycle.source : null);
    if (watcher.author_started_at || source) {
      watcher.author_started_source = source && source !== 'unknown' ? source : 'platform_readback';
      watcher.author_started_cleared_at = null;
    }
  }
  function applyRecoveryFields(watcher, meta, view, extra = {}) {
    if (!watcher) return;
    const mergedRecoveryState = {...(watcher.recovery_state ?? {}), ...(meta.state ?? {})};
    if (meta.r?.state) mergedRecoveryState.state = meta.r.state;
    if (meta.runResumed !== undefined) mergedRecoveryState.run_resumed = meta.runResumed;
    if (meta.supervisorEstablished !== undefined) {
      mergedRecoveryState.supervisor_established = meta.supervisorEstablished;
    }
    // 恢复/监听回包可能不带当前任务列表（无法证明下一任务未领取）；本地已确认领取的同一任务不能被
    // 这种“当前态未知”的回包冲成未领取，否则监督重建后会重复领取。明确带当前任务列表的回包才可纠正。
    const incomingActiveKnown = Array.isArray(view?.active) || Array.isArray(view?.recovery?.active)
      || Array.isArray(view?.recovery_state?.active);
    const incomingNext = meta.nextTask;
    const sameNextTask = !incomingNext?.task_id || !watcher.next_task?.task_id
      || sameIdentifier(incomingNext.task_id, watcher.next_task.task_id);
    const interrupted = view?.event === 'task_interrupted' && view.interruption_current !== false
      && sameIdentifier(view.task_id, incomingNext?.task_id ?? watcher.next_task?.task_id);
    const keepLocalClaim = watcher.next_task_claimed === true && meta.nextTaskClaimed !== true
      && !incomingActiveKnown && sameNextTask && !interrupted && !incomingNext?.interruption;
    if (interrupted) {
      mergedRecoveryState.next_task_claimed = false;
      watcher.next_task_claimed = false;
      watcher.next_task_claimed_at = null;
    }
    if (meta.nextTaskClaimed !== undefined) {
      const effectiveClaim = keepLocalClaim ? true : meta.nextTaskClaimed;
      mergedRecoveryState.next_task_claimed = effectiveClaim;
      watcher.next_task_claimed = Boolean(effectiveClaim);
    }
    watcher.recovery_state = mergedRecoveryState;
    watcher.recovery = {...(watcher.recovery ?? {}), ...(meta.r ?? {})};
    if (meta.blockers.length || watcher.blockers) watcher.blockers = meta.blockers;
    watcher.blocked_by = meta.blockedBy ?? [];
    if (meta.autoResumeAllowed !== undefined) watcher.auto_resume_allowed = meta.autoResumeAllowed;
    if (meta.autoDispatchAllowed !== undefined) watcher.auto_dispatch_allowed = meta.autoDispatchAllowed;
    if (meta.nextTask) {
      watcher.next_task = keepLocalClaim
        ? {...meta.nextTask, claimed: true, state: watcher.next_task?.state ?? 'claimed'}
        : meta.nextTask;
    }
    if (meta.lastReceipt) watcher.last_receipt = meta.lastReceipt;
    if (meta.responsible) watcher.responsible = meta.responsible;
    if (meta.nextAction) watcher.next_action = meta.nextAction;
    if (meta.dispatcher) watcher.dispatcher = meta.dispatcher;
    if (meta.owner) watcher.owner = meta.owner;
    const status = runStatusValue(extra.status) ?? runStatusValue(meta.status);
    if (status) watcher.status = status;
    if (view?.stage) watcher.stage = view.stage;
    if (view?.run_code) watcher.run_code = view.run_code;
    if (meta.resumeGeneration !== undefined) watcher.resume_generation = meta.resumeGeneration;
    if (meta.supervisorGeneration != null
        && Number(meta.supervisorGeneration) >= Number(watcher.supervisor_generation ?? 0)) {
      watcher.supervisor_generation = meta.supervisorGeneration;
    }
    if (view?.dispatch_generation !== undefined) watcher.dispatch_generation = view.dispatch_generation;
    if (view?.takeover_generation !== undefined) watcher.takeover_generation = view.takeover_generation;
    if (view?.dispatch_binding) watcher.dispatch_binding = view.dispatch_binding;
    if (view?.eligibility) watcher.eligibility = view.eligibility;
    if (meta.scope) watcher.scope = meta.scope;
    // 平台回读的派工投递事实：recorded=false 表示平台尚未收到过上报（不是“未知结果”），
    // 此时保留本地已有事实；recorded=true 或旧服务端无该标记时，仅当比本地记录更新才采用。
    const platformDelivery = view?.dispatch_delivery ?? view?.lifecycle?.dispatch_delivery
      ?? view?.waiting?.dispatch_delivery ?? null;
    if (platformDelivery && typeof platformDelivery === 'object'
      && dispatchDeliveryStates.includes(String(platformDelivery.state ?? ''))) {
      const localAt = Number(watcher.dispatch_delivery?.at ?? 0);
      const incomingAt = Number(platformDelivery.at ?? 0);
      const unrecorded = platformDelivery.recorded === false;
      const previous = watcher.dispatch_delivery;
      const older = sameIdentifier(previous?.task_id, platformDelivery.task_id)
        && Number(previous?.dispatch_generation ?? 0) > Number(platformDelivery.dispatch_generation ?? 0);
      if (!older && !(unrecorded && !platformDelivery.task_id) && (!previous || !sameDispatch(previous, platformDelivery)
          || (!unrecorded && incomingAt >= localAt))) {
        focusDispatch(watcher, sameDispatch(previous, platformDelivery)
          ? {...previous, ...platformDelivery} : platformDelivery);
      }
    }
    applyPlatformAuthorStarted(watcher, view);
    rememberDispatch(watcher);
    if (watcher.author_started_at
      || (platformDelivery && platformDelivery.recorded !== false
        && ['sent', 'delivered'].includes(String(platformDelivery.state ?? '')))) {
      clearDispatchUnknownWait(watcher);
    }
    watcher.active = recoveryRunActive(watcher);
    watcher.updated_at = new Date().toISOString();
  }
  function autoSuperviseBlock(meta, watcher) {
    if (watcher?.manual_stop && !watcher.manual_stop.cleared_at) {
      return {ok: false, reason_code: 'SUPERVISOR_MANUAL_STOP',
        reason: '后台监督已被手动停止，不能自动 rebuild；需用户明确继续、平台恢复或接管等明确恢复事件后才会重新建立'};
    }
    const codes = (meta.blockedBy ?? []).map(item => typeof item === 'string' ? item : item?.reason_code)
      .filter(Boolean);
    const blocking = codes.filter(code => recoveryBlockingCodes.has(code));
    // 真实平台回包里，运行中的轮次 auto_resume_allowed 恒为 false（该字段只表示“是否允许从暂停自动续跑”），
    // 不能据此阻止运行中轮次重建监督。运行中的限制看 blocked_by 与 eligibility.advance.allowed；
    // 暂停轮次优先给出 blocked_by 的具体原因码，blocked_by 为空而 allowed=false 时才回 AUTO_RESUME_BLOCKED。
    // 暂停只看显式轮次状态；recovery.state='ready'/'resumed' 等恢复资格状态不代表轮次暂停。
    const pausedRun = explicitRunStatus(meta)?.toLowerCase() === 'paused'
      || (!explicitRunStatus(meta) && recoveryControlState(meta) === 'paused');
    if (blocking.length) {
      return {ok: false, reason_code: blocking[0],
        reason: `${pausedRun ? '轮次暂停且' : '平台登记了阻止自动恢复的原因：'}${blocking.join('、')}；需用户或当前调度者明确继续`};
    }
    if (pausedRun && meta.autoResumeAllowed === false) {
      return {ok: false, reason_code: 'AUTO_RESUME_BLOCKED',
        reason: '轮次处于暂停且平台不允许自动续跑，需由用户或当前调度者明确继续'};
    }
    const advance = meta?.r?.eligibility?.advance ?? meta?.eligibility?.advance
      ?? (watcher?.eligibility?.advance) ?? null;
    if (advance && advance.allowed === false) {
      return {ok: false, reason_code: advance.reason_code ?? 'ADVANCE_NOT_ALLOWED',
        reason: advance.reason ?? '平台当前不允许推进下一任务'};
    }
    if (!recoveryIsRunning(meta)) {
      return {ok: false, reason_code: 'RUN_NOT_RUNNING',
        reason: `轮次当前状态为 ${recoveryStatusText(meta)}，等待明确的恢复事件`};
    }
    return {ok: true};
  }
  function recordResumedNotice(conversation, watcher, meta, {cursor, source, trigger}) {
    if (meta.runResumed !== true) return;
    const generation = meta.resumeGeneration ?? watcher.resume_generation ?? null;
    void noteRecovery(conversation, {kind: 'run_resumed', event: 'run_resumed', operation: 'recovery',
      source: source ?? 'recovery', trigger, run_id: watcher.run_id, run_code: watcher.run_code,
      cursor: cursor ?? null, resume_generation: generation,
      key: `run_resumed:${watcher.run_id}:${generation ?? 'once'}`,
      text: '轮次已恢复，按恢复事件继续推进', result: 'resumed'});
  }
  /** 派工结果未知的等待：作者回合、正式回执或平台已确认送达等事实到达后清除，避免一直挂着等待。 */
  function clearDispatchUnknownWait(watcher) {
    if (watcher?.waiting_host?.reason_code !== 'DISPATCH_DELIVERY_UNKNOWN') return false;
    watcher.waiting_host = null;
    watcher.next_step = '派工投递结果已由作者回合或平台事实确认；按当前事实继续，不重复派工';
    watcher.updated_at = new Date().toISOString();
    return true;
  }
  function recordReceiptNotice(conversation, watcher, meta, {cursor, source, trigger}) {
    const receipt = meta.lastReceipt;
    if (!receipt || typeof receipt !== 'object') return;
    clearDispatchUnknownWait(watcher);
    const id = receipt.receipt_id ?? receipt.task_id ?? receipt.task_code;
    if (!id) return;
    // 以已登记通知集合去重，不用 watcher.last_receipt 对比：字段往往已先写入，再比对会把新回执吞掉。
    const key = `receipt_received:${watcher.run_id}:${id}`;
    watcher.receipt_at = watcher.receipt_at ?? new Date().toISOString();
    touchOpenWaits(conversation, 'receipt_received', watcher.receipt_at);
    const receiptLabel = receipt.task_name ?? receipt.task_code ?? receipt.task_id ?? '任务';
    void notifyWatcher(watcher, {kind: 'receipt_received',
      text: `已取得正式回执：${receiptLabel}；当前调度者 ${watcher.dispatcher ?? conversation} 可继续核对下一任务或收尾。`,
      key: `receipt_notice:${watcher.run_id}:${id}`}, {conversation, wake: true});
    void noteRecovery(conversation, {kind: 'receipt_received', event: 'receipt_received',
      operation: 'recovery', source: source ?? 'recovery', trigger, run_id: watcher.run_id,
      run_code: watcher.run_code, task_id: receipt.task_id ?? null,
      receipt_id: receipt.receipt_id ?? null, cursor: cursor ?? null, key,
      text: `已取得正式回执：${receipt.task_name ?? receipt.task_code ?? receipt.task_id ?? '任务'}`,
      result: 'received'});
  }
  function recordClaimNotice(runId, task, {conversation, parent, trigger} = {}) {
    const conv = watcherConversation(runId, conversation ?? parent?.id);
    const watcher = watcherFor(runId, conv);
    if (!watcher || !conv) return;
    const taskId = task.task_id ?? task.id ?? null;
    const taskCode = task.task_code ?? task.code ?? null;
    watcher.next_task = {task_id: taskId, task_code: taskCode,
      name: task.name ?? task.phase ?? null, phase: task.phase ?? null,
      agent: task.agent ?? null, state: 'claimed',
      dispatch_generation: dispatchBinding(task)?.dispatch_generation ?? watcher.dispatch_generation ?? null};
    watcher.next_task_claimed = true;
    watcher.next_task_claimed_at = watcher.next_task_claimed_at ?? new Date().toISOString();
    touchOpenWaits(conv, 'next_task_claimed', watcher.next_task_claimed_at);
    if (watcher.recovery_state) watcher.recovery_state.next_task_claimed = true;
    watcher.updated_at = new Date().toISOString();
    void noteRecovery(conv, {kind: 'next_task_claimed', event: 'next_task_claimed', operation: 'claim',
      source: 'plugin', trigger, run_id: runId, run_code: task.run_code ?? watcher.run_code,
      task_id: taskId, task_code: taskCode,
      generation: watcher.next_task.dispatch_generation,
      text: `下一任务已领取：${task.name ?? task.phase ?? '任务'}（${taskCode ?? taskId ?? '未编号'}）`,
      result: 'claimed'});
  }
  const internalJobStops = new Set();
  function recordManualStop(runId, conversation, {job_id, reason, supervisorId, generation} = {}) {
    const conv = watcherConversation(runId, conversation);
    const watcher = watcherFor(runId, conv);
    if (!watcher) return null;
    const at = new Date().toISOString();
    const manual = {at, job_id: job_id ?? null, reason: reason || '未提供原因', by: 'job_kill',
      supervisor_id: supervisorId ?? null, generation: generation ?? watcher.supervisor_generation ?? null};
    watcher.manual_stop = manual;
    watcher.supervisor_blocked = {reason_code: 'SUPERVISOR_MANUAL_STOP',
      reason: '后台监督作业被手动停止；不会自动重建，需明确的恢复事件（平台恢复、接管或用户明确继续）',
      at};
    watcher.next_step = '后台监督已手动停止；平台待办保留，需明确恢复事件后重新建立监督，不要重复空等';
    watcher.next_step_owner = watcher.dispatcher ?? watcher.responsible?.dispatcher ?? null;
    watcher.updated_at = at;
    void noteRecovery(conv, {kind: 'supervisor_manual_stop', operation: 'watch', source: 'plugin',
      run_id: runId, run_code: watcher.run_code ?? null,
      reason_code: 'SUPERVISOR_MANUAL_STOP', trigger: 'job_kill',
      key: `manual_stop:${runId}:${job_id ?? ''}:${at}`,
      text: `后台监督被手动停止（作业 ${job_id ?? '未知'}）；平台任务保留，不会自动重建，需明确恢复事件`,
      result: 'manual_stop', deferPersist: true});
    void notifyWatcher(watcher, {kind: 'supervisor_manual_stop',
      text: `后台监督已被手动停止（作业 ${job_id ?? '未知'}）：平台待办保留，不会自动重建；请由用户明确继续、平台恢复或接管后再继续。`,
      key: `manual_stop_notice:${runId}:${job_id ?? ''}`}, {conversation: conv, wake: true});
    appendReceiptLog({run: runId, step: 'supervisor_manual_stop', operation: 'watch', source: 'plugin',
      supervisor_exit: 'manual_stop', reason_code: 'SUPERVISOR_MANUAL_STOP',
      supervisor_id: supervisorId ?? null, supervisor_generation: generation ?? null,
      supervisor_job_id: job_id ?? null, trigger: 'job_kill', result: 'manual_stop'});
    void persistRecoveryState(conv);
    return manual;
  }
  async function ensureSupervisor(runId, parent, {trigger = 'follow', generation, takeoverGeneration,
    status, signal, actor, actorCurrent, rootSession, jobId, parentRunId} = {}) {
    if (!parent?.id) return null;
    const gen = String(generation ?? generationOfView(status) ?? '0');
    // 重载后仍在运行的旧无主作业：若已接管，则本实例不再启动第二条监督；等作业事件到达再决定。
    const adopted = adoptedRuns.get(runId);
    if (adopted?.jobId) {
      const job = jobSnapshot(adopted.jobId, adopted.owner ?? adopted.jobOwner
        ?? adopted.root_session ?? adopted.dispatcher);
      if (job && jobIsActive(job)) {
        if (!adopted.promise) {
          adopted.promise = new Promise(resolve => { adopted.resolve = resolve; });
        }
        return adopted.promise;
      }
      adoptedRuns.delete(runId);
      adopted.resolve?.({run_id: runId, status: 'adopted_job_ended', supervisor_exit: 'job_missing'});
    }
    const existing = supervisorSlots.get(runId);
    // 已有一个真实运行中的监督作业时，树根/负责人上线等事件不能另起监督把它顶掉：
    // 否则原监督正在等作者交稿的登记会随替换丢失，作者交回时无人收取；监督退出通知又会反过来再触发新监督。
    // 只有明确的恢复/接管，或旧作业已不存在（例如宿主重启），才允许建立新监督。
    const activeWatcher = watcherFor(runId, parent.id);
    if (!jobId && activeWatcher?.supervisor_job_id
      && !['takeover', 'recovery', 'startup', 'reconnect'].includes(String(trigger))) {
      const activeJob = jobSnapshot(activeWatcher.supervisor_job_id,
        activeWatcher.supervisor_job_owner ?? activeWatcher.root_session ?? parent.id);
      const activeJobOwner = activeWatcher.supervisor_job_owner ?? activeWatcher.root_session ?? null;
      // 作业 owner 已离线的（如树根释放）：让正常退出/待恢复流程处理，不能当成“已有有效监督”直接忽略。
      const ownerStillLive = !activeJobOwner || Boolean(liveAgent(activeJobOwner));
      if (activeJob && jobIsActive(activeJob) && ownerStillLive) {
        appendReceiptLog({run: runId, step: 'supervisor_already_active', operation: 'watch',
          source: 'plugin', reason_code: 'SUPERVISOR_ALREADY_ACTIVE',
          supervisor_id: activeWatcher.supervisor_id ?? null,
          supervisor_generation: activeWatcher.supervisor_generation ?? null,
          supervisor_job_id: activeWatcher.supervisor_job_id, recovery_trigger: trigger ?? null,
          result: 'kept'});
        // 当前实例里正是这条监督时，树根/负责人上线仍要唤醒它（例如它在等可执行会话），不能只回“已有监督”。
        if (existing && !existing.settled) {
          setTimeout(() => {
            try { supervisorKicks.get(runId)?.(); } catch { /* 下一次事件会重试 */ }
          }, 0);
        }
        return {run_id: runId, status: 'supervised', supervisor_state: 'active',
          reason_code: 'SUPERVISOR_ALREADY_ACTIVE', supervisor_job_id: activeWatcher.supervisor_job_id,
          next_action: '同一轮次已有有效监督，本次事件不另起监督；等待原监督继续收稿。'};
      }
    }
    const watcherBefore = activeWatcher;
    if (existing && !existing.settled && String(existing.generation) === gen
      && String(existing.parent?.id) === String(parent.id)) {
      // 负责人/树根已上线时，恢复查询调用应能唤醒正在等待发送者的监督。
      setTimeout(() => {
        try { supervisorKicks.get(runId)?.(); } catch { /* 下一次事件会重试 */ }
      }, 0);
      return existing.promise;
    }
    if (existing && !existing.settled) {
      existing.superseded = true;
      existing.controller.abort(Object.assign(new Error('同一轮次已有更新的监督代次或调度者，旧监督退出'),
        {superseded: true, reason_code: 'SUPERVISOR_SUPERSEDED'}));
      await existing.promise.catch(() => {});
    }
    const controller = new AbortController();
    const supervisorId = `harness-${parent.id}-${runId}-${randomUUID().slice(0, 8)}`;
    const combined = signal ? AbortSignal.any([signal, controller.signal]) : controller.signal;
    const effectiveRoot = rootSession ?? activeWatcher?.root_session ?? null;
    const ownerInfo = resolveSupervisorOwner(parent, effectiveRoot);
    const ownerId = ownerInfo.owner ?? null;
    const jobOwner = ownerId ?? supervisorOwnerUnowned;
    if (ownerInfo.rootId && watcherBefore && !watcherBefore.root_session) watcherBefore.root_session = ownerInfo.rootId;
    // 控制器/托管会话不可用时，非能力变化事件不反复尝试建作业；额度已满和一般失败仍按事件重试。
    if (!jobId && watcherBefore && !supervisorPendingRetryAllowed(watcherBefore, ownerId, trigger)) {
      const previous = watcherBefore.supervisor_start_error;
      // 恢复查询在进入这里前可能已清掉旧等待；跳过重试时要把能力限制的等待与下一步恢复，
      // 否则用户看到“没有等待原因也没有继续”，会误以为已经恢复。
      if (!watcherBefore.waiting_host && previous?.reason_code === 'JOB_CONTROLLER_UNAVAILABLE') {
        watcherBefore.waiting_host = recoveryWaitEntry(
          watcherBefore.conversation ?? parent.id, runId, 'JOB_CONTROLLER_UNAVAILABLE',
          previous.reason ?? '后台监督未建立：当前宿主没有可用的后台作业控制器；平台待办保留，不占用当前回合',
          '等待宿主提供可用作业控制器或树根/总负责人上线后再继续；不要用长等待代替推进。');
        watcherBefore.next_step = previous.reason ?? watcherBefore.next_step;
        watcherBefore.next_step_owner = watcherBefore.dispatcher ?? parent.id;
        watcherBefore.updated_at = new Date().toISOString();
        await persistRecoveryState(watcherBefore.conversation ?? parent.id).catch(() => {});
      }
      return {run_id: runId, status: 'supervision_pending', supervisor_state: 'pending',
        reason_code: previous?.reason_code ?? 'JOB_CONTROLLER_UNAVAILABLE',
        waiting_host: watcherBefore.waiting_host ?? null,
        next_action: watcherBefore.waiting_host?.next_action ?? '等待宿主能力或托管会话变化后再继续。',
        retry_skipped: 'capability_unchanged'};
    }
    let slot;
    let resolveStarted;
    const started = new Promise(resolve => { resolveStarted = resolve; });
    // 非作业路径不会消费 started；它随 supervise 拒绝时必须自行吞掉，否则会成为未处理拒绝。
    started.catch(() => {});
    function startSupervise() {
      const promise = supervise(runId, parent, combined, {trigger, supervisorId, generation: gen, status,
        actor, actorCurrent: Boolean(actorCurrent), rootSession: effectiveRoot, jobId: slot?.jobId ?? jobId ?? null,
        parentRunId: parentRunId ?? null,
        takeoverGeneration: takeoverGeneration ?? takeoverGenerationOf(status)})
        .catch(cause => {
          if (cause?.superseded || cause?.code === 'SUPERVISOR_SUPERSEDED'
            || cause?.details?.reason_code === 'SUPERVISOR_SUPERSEDED') {
            return {run_id: runId, status: 'superseded', supervisor_exit: 'superseded',
              reason_code: 'SUPERVISOR_SUPERSEDED', next_action: '同一轮次已有更新的有效监督。'};
          }
          throw cause;
        })
        .finally(() => {
          if (slot) slot.settled = true;
          if (supervisorSlots.get(runId) === slot) supervisorSlots.delete(runId);
          if (supervisors.get(runId) === promise) supervisors.delete(runId);
        });
      slot.promise = promise;
      resolveStarted(promise);
      return promise;
    }
    slot = {promise: null, controller, generation: gen, trigger, supervisorId, parent,
      actor: actor ?? parent, rootSession: ownerInfo.rootId ?? effectiveRoot, startedAt: Date.now(), settled: false,
      superseded: false, jobId: jobId ?? null, jobOwner: jobId ? (jobOwner ?? null) : jobOwner,
      owner: ownerId, hosted: Boolean(jobId)};
    // 已在无主作业内（受理后的整轮监督）直接复用该作业，不再嵌套第二个后台任务。
    if (jobId) {
      supervisorSlots.set(runId, slot);
      const promise = startSupervise();
      supervisors.set(runId, promise);
      return promise;
    }
    const jobs = jobsService();
    if (!jobs || typeof jobs.start !== 'function') {
      // 极端环境没有作业服务：只能在当前进程内续接，随后明确标为 degraded（不宣称监督已建立、不保证跨释放）。
      appendReceiptLog({run: runId, step: 'supervisor_host_unavailable', operation: 'supervise',
        source: 'plugin', recovery_trigger: trigger ?? null,
        reason_code: 'JOB_SERVICE_UNAVAILABLE', result: 'in_process_only'});
      supervisorSlots.set(runId, slot);
      const promise = startSupervise();
      supervisors.set(runId, promise);
      return promise;
    }
    // 恢复/事件建立的监督优先交给树根/总负责人会话托管：分集负责人释放不会取消它；
    // 树根释放会结束作业并进入待恢复，下次树根上线重建。树根离线时退回无主作业。
    // 若先起裸监督再启动作业，额度满时会出现“没有作业可追踪的监督”；因此先起作业，由作业内启动。
    const label = `短剧监督 ${watcherBefore?.run_code ?? runId}`.slice(0, 100);
    try {
      const hostJobId = jobs.start({
        kind: 'drama-pipeline', label, outputLimitBytes: 16000,
        ...(ownerId ? {owner: ownerId} : {}),
        run(job) {
          slot.jobId = job.id;
          slot.jobOwner = jobOwner;
          slot.hosted = true;
          supervisorJobs.set(job.id, {run_id: runId, conversation: parent.id,
            dispatcher: parent.id, root_session: ownerInfo.rootId ?? effectiveRoot,
            owner: ownerId, jobOwner, supervisor_id: supervisorId,
            generation: gen, started_at: new Date().toISOString(), host: ownerId ? 'session' : 'unowned'});
          const promise = startSupervise();
          return {
            done: promise.then(result => ({
              status: 'completed',
              detail: `监督已结束：${result?.status ?? '已退出'}`.slice(0, 400),
              result: JSON.stringify(result ?? null)}), cause => ({
                status: 'failed', detail: toError(cause).message.slice(0, 400)})),
            cancel: reason => {
              const internal = internalJobStops.has(job.id) || pendingInternalKills.has(job.id)
                || String(reason ?? '').startsWith(RELOAD_STOP_REASON);
              const manual = !internal && !isHostTeardownReason(reason);
              if (manual) {
                recordManualStop(runId, parent.id, {job_id: job.id, reason,
                  supervisorId, generation: gen});
              }
              controller.abort(Object.assign(new Error(reason || (manual
                ? '监督作业被手动停止，平台任务保留，需明确恢复事件'
                : '宿主释放监督运行，平台任务保留')),
              {reason_code: internal ? 'PLUGIN_RELOADED' : manual ? 'SUPERVISOR_MANUAL_STOP' : 'HOST_RELEASED',
                hostRelease: !manual && !internal, manualStop: manual, internalStop: internal}));
            },
          };
        },
      });
      slot.jobId = hostJobId;
      slot.hosted = true;
      slot.jobOwner = jobOwner;
      let tracked = false;
      try { tracked = supervisorJobTracked(hostJobId, jobOwner); } catch { tracked = false; }
      slot.hostTracked = tracked;
      if (supervisorJobs.has(hostJobId)) {
        supervisorJobs.get(hostJobId).supervisor_id = supervisorId;
        supervisorJobs.get(hostJobId).owner = ownerId;
        supervisorJobs.get(hostJobId).jobOwner = jobOwner;
      }
      const watcherStarted = watcherFor(runId, parent.id);
      if (watcherStarted) {
        watcherStarted.supervisor_state = 'pending';
        watcherStarted.supervisor_stage = tracked ? 'job_started' : 'job_unverified';
        watcherStarted.supervisor_job_id = hostJobId;
        watcherStarted.supervisor_job_owner = jobOwner;
        watcherStarted.supervisor_owner_attempted = ownerId;
        watcherStarted.supervisor_host_tracked = tracked;
        watcherStarted.supervisor_platform_confirmed = false;
        watcherStarted.supervisor_first_snapshot_at = null;
        watcherStarted.supervisor_established = false;
        watcherStarted.updated_at = new Date().toISOString();
      }
      supervisorSlots.set(runId, slot);
      const promise = slot.promise ?? started;
      supervisors.set(runId, promise);
      return promise;
    } catch (cause) {
      const failure = supervisorStartFailure(cause, ownerId);
      const watcher = watcherFor(runId, parent.id);
      if (watcher) {
        noteSupervisorStartFailure(watcher, failure, {conversation: parent.id, runId, trigger, cause});
        void noteRecovery(parent.id, {kind: 'supervisor_start_failed', operation: 'supervise',
          source: 'plugin', trigger, run_id: runId, reason_code: failure.reason_code,
          key: `supervisor_start_failed:${runId}:${failure.reason_code}`, text: failure.reason,
          result: 'pending', deferPersist: true});
        await persistRecoveryState(parent.id).catch(() => {});
      }
      appendReceiptLog({run: runId, step: 'supervisor_start_failed', operation: 'supervise',
        source: 'plugin', recovery_trigger: trigger ?? null, reason_code: failure.reason_code,
        raw_code: failure.raw_code ?? null, supervisor_job_id: null, result: 'pending'});
      return {run_id: runId, status: 'supervision_pending', supervisor_state: 'pending',
        reason_code: failure.reason_code, waiting_host: watcher?.waiting_host ?? null,
        next_action: watcher?.waiting_host?.next_action ?? null};
    }
  }
  async function stopSupervisor(runId, reason = 'superseded') {
    const slot = supervisorSlots.get(runId);
    if (!slot || slot.settled) return;
    slot.superseded = reason === 'superseded';
    slot.controller.abort(Object.assign(new Error(reason),
      {superseded: slot.superseded, reason_code: reason}));
    await slot.promise.catch(() => {});
  }
  async function applyWatchResult(runId, parent, watched, {trigger, supervisorId, supervisorGeneration,
    conversation, parentRunId} = {}) {
    const conv = watcherConversation(runId, conversation ?? parent.id);
    const map = recoveryWatchersFor(conv);
    const existing = map.get(runId) ?? {run_id: runId, created_at: new Date().toISOString()};
    const watcher = {...existing, conversation: conv, source: trigger, updated_at: new Date().toISOString()};
    map.set(runId, watcher);
    const meta = recoveryMeta(watched);
    applyRecoveryFields(watcher, meta, watched,
      {status: runStatusValue(watched?.status) ?? runStatusValue(existing.status)});
    watcher.established_at = watched?.established_at
      ?? watched?.recovery?.established_at ?? watched?.recovery_state?.established_at
      ?? existing.established_at ?? new Date().toISOString();
    watcher.status = runStatusValue(watched?.status) ?? runStatusValue(existing.status) ?? 'running';
    watcher.active = recoveryRunActive(watcher);
    watcher.dispatcher = watched?.dispatcher ?? existing.dispatcher ?? parent.id;
    watcher.owner = watcher.owner ?? watcher.dispatcher;
    watcher.parent_session = watcher.parent_session ?? conversation ?? parent.id;
    if (parentRunId) watcher.parent_run_id = parentRunId;
    watcher.root_session = watcher.root_session ?? captureRootId(liveAgent(parent.id), parent)?.id ?? null;
    watcher.run_code = watched?.run_code ?? existing.run_code;
    watcher.supervisor_id = supervisorId ?? null;
    watcher.supervisor_generation = supervisorGeneration ?? watcher.supervisor_generation ?? null;
    const slotNow = supervisorSlots.get(runId);
    const existingOwner = supervisorOwnerValue(watcher.supervisor_job_owner);
    watcher.supervisor_job_id = slotNow?.jobId ?? watcher.supervisor_job_id ?? null;
    const jobOwner = supervisorOwnerValue(slotNow?.jobOwner) ?? existingOwner
      ?? (watcher.supervisor_job_id ? supervisorOwnerUnowned : null);
    watcher.supervisor_job_owner = jobOwner;
    watcher.supervisor_owner_attempted = supervisorOwnerValue(slotNow?.owner) ?? existingOwner
      ?? watcher.supervisor_owner_attempted ?? null;
    const watchGeneration = watched?.watch?.supervisor_generation ?? null;
    const generationMatches = watchGeneration == null
      || String(watchGeneration) === String(watcher.supervisor_generation ?? '');
    const platformConfirmed = watched?.watch?.active !== false && generationMatches
      && !watched?.watch?.superseded;
    watcher.supervisor_platform_confirmed = platformConfirmed;
    watcher.supervisor_watch_confirmed_at = platformConfirmed
      ? new Date().toISOString() : watcher.supervisor_watch_confirmed_at ?? null;
    watcher.supervisor_generation_basis = watchGeneration == null ? 'request' : 'watch_reply';
    watcher.supervisor_exit_reason = null;
    watcher.supervisor_exit_time_known = null;
    watcher.supervisor_trigger = trigger ?? 'follow';
    // watch 回包只证明平台受理了当前代次监督；是否“已建立”还要等宿主作业可追踪与事件首帧，
    // 三条件未齐时保持 pending 并写明阶段，不再先报“监督已建立”。
    const hostJobService = Boolean(jobsService());
    if (!hostJobService) {
      watcher.supervisor_state = 'pending';
      watcher.supervisor_established = false;
      watcher.supervisor_stage = 'awaiting_first_snapshot_in_process';
      watcher.supervisor_establishment_basis = 'in_process_only';
      watcher.supervisor_capability = 'in_process_only';
      watcher.supervisor_degraded = false;
      watcher.supervisor_degraded_reason = null;
      watcher.waiting_host = null;
      watcher.last_error = null;
      watcher.next_step = '平台已确认监督代次，等待首帧状态后在进程内续接；当前环境无后台作业服务，不保证跨释放，平台不显示监督已建立';
      watcher.next_step_owner = watcher.dispatcher ?? parent.id;
    } else {
      const tracked = Boolean(watcher.supervisor_job_id)
        && supervisorJobTracked(watcher.supervisor_job_id, watcher.supervisor_job_owner);
      watcher.supervisor_host_tracked = tracked;
      watcher.supervisor_state = 'pending';
      watcher.supervisor_established = false;
      watcher.supervisor_capability = 'host_job';
      watcher.supervisor_degraded = false;
      watcher.supervisor_degraded_reason = null;
      watcher.supervisor_stage = tracked ? 'watch_confirmed' : 'host_unverified';
      watcher.supervisor_establishment_basis = 'host_job';
      watcher.last_error = null;
      watcher.next_step = tracked
        ? '平台已确认监督代次，等待事件首帧确认当前状态'
        : '平台已确认监督代次，但宿主作业当前不可追踪；等待作业归属核对与事件首帧';
      watcher.next_step_owner = watcher.dispatcher ?? parent.id;
    }
    // watch 回包通常不带当前任务列表：若已有下一批待办但没有当前态依据，先登记“等待首帧确认”，
    // 不把缺失的 active 当成无活动任务，也不显示成已领取。
    if (runStatusValue(watcher.status) === 'running') {
      applyNextTaskWaiting(conv, watcher, watched, {trigger: 'watch', supervisorGeneration});
    }
    if (Number.isInteger(watched?.sequence)) watcher.sequence = watched.sequence;
    // watch 回包的位置不是本机已处理的通知；只由独立通知流确认游标。
    if (meta.runResumed) {
      watcher.run_resumed = true;
      recordResumedNotice(conv, watcher, meta, {cursor: watched?.cursor, source: 'watch', trigger});
    }
    if (watched?.watch?.superseded_previous) {
      void noteRecovery(conv, {kind: 'supervisor_superseded', event: 'takeover', operation: 'watch',
        source: 'watch', trigger, run_id: runId, supervisor_id: supervisorId,
        text: '旧监督已被新监督取代，旧监督退出后由当前监督继续', result: 'superseded'});
    }
    await persistRecoveryState(conv);
    // 监督登记成功后另开独立通知通道：单一监督退出（如轮次暂停）后，收稿与恢复事件仍能到达。
    void openRecoveryChannel(conv, {trigger: 'watch'}).catch(cause => {
      appendReceiptLog({run: runId, step: 'recovery_channel_start_failed', operation: 'recovery',
        source: 'plugin', recovery_trigger: trigger ?? null,
        reason_code: failureCode(cause, 'RECOVERY_CHANNEL_FAILED')});
    });
    return watcher;
  }
  /**
   * 首帧或后续状态到达后重新核对三条件：宿主作业可追踪、平台已确认当前代次监督、已收到有效状态。
   * 只有三条件同时成立才把监督标为 established 并发出“监督已建立”事实；宿主没有作业服务时，
   * 仅平台确认+首帧可维持进程内续接，但明确记为 degraded（能力 in_process_only），不宣称已建立或跨释放持续。
   */
  async function establishSupervisorFromStatus(runId, status, {conversation, parent, trigger, supervisorId} = {}) {
    const watcher = watcherFor(runId, conversation);
    if (!watcher || !status || typeof status !== 'object' || Array.isArray(status)) return null;
    if (status.run_id && !sameIdentifier(status.run_id, runId) && !sameIdentifier(status.run_code, runId)) return null;
    if (!status.status && !status.recovery_state && !status.recovery && !status.run_id && !status.run_code) return null;
    const conv = watcherConversation(runId, conversation ?? parent?.id);
    const now = new Date().toISOString();
    if (!watcher.supervisor_first_snapshot_at) watcher.supervisor_first_snapshot_at = now;
    watcher.supervisor_last_snapshot_at = now;
    const hostJobService = Boolean(jobsService());
    const hostTracked = Boolean(watcher.supervisor_job_id)
      && hostJobService && supervisorJobTracked(watcher.supervisor_job_id, watcher.supervisor_job_owner);
    watcher.supervisor_host_tracked = hostJobService ? hostTracked : false;
    const platformConfirmed = Boolean(watcher.supervisor_platform_confirmed);
    const conditions = {
      host_job_service: hostJobService, host_job_tracked: hostTracked,
      platform_confirmed: platformConfirmed, first_snapshot: true,
    };
    watcher.supervisor_established_conditions = conditions;
    watcher.supervisor_capability = hostJobService ? 'host_job' : 'in_process_only';
    if (hostJobService && !hostTracked) {
      watcher.supervisor_state = 'pending';
      watcher.supervisor_established = false;
      watcher.supervisor_stage = platformConfirmed ? 'host_unverified' : 'watch_unconfirmed';
      watcher.next_step = '平台已确认监督代次并收到首帧，但宿主作业仍不可追踪；等宿主作业归属核对后再确认监督持续';
      watcher.updated_at = now;
      await persistRecoveryState(conv).catch(() => {});
      return watcher;
    }
    if (!platformConfirmed) {
      watcher.supervisor_state = 'pending';
      watcher.supervisor_established = false;
      watcher.supervisor_stage = 'watch_unconfirmed';
      watcher.next_step = '已收到首帧状态，但平台未确认当前代次监督；不声称监督已建立，等待监督登记结果';
      watcher.updated_at = now;
      await persistRecoveryState(conv).catch(() => {});
      return watcher;
    }
    if (!hostJobService) {
      // 旧宿主没有后台作业服务：最多算“进程内降级续接”，不是监督已建立。
      // 三条件中的宿主作业可追踪不成立，因此 supervisor_established=false，平台/看板不得显示监督已建立，
      // 也不发“监督已建立”事件；等待记录与下一步写明能力和限制。
      watcher.supervisor_state = 'degraded';
      watcher.supervisor_stage = 'in_process_only';
      watcher.supervisor_established = false;
      watcher.supervisor_establishment_basis = 'in_process_only';
      watcher.supervisor_capability = 'in_process_only';
      watcher.supervisor_degraded = true;
      watcher.supervisor_degraded_reason = 'HOST_JOB_SERVICE_UNAVAILABLE';
      watcher.supervisor_established_at = null;
      watcher.waiting_host = recoveryWaitEntry(conv, runId, 'HOST_JOB_SERVICE_UNAVAILABLE',
        '当前环境无后台作业服务：仅在进程内续接，不保证跨释放持续',
        '等待宿主提供后台作业服务后再建立可持续监督；当前进程内仍按平台事件收稿/推进，不进入同步长等。');
      watcher.next_step = '当前环境无后台作业服务：仅在进程内续接，不保证跨释放；平台不显示监督已建立';
      watcher.next_step_owner = watcher.dispatcher ?? parent?.id ?? null;
      watcher.updated_at = now;
      void noteRecovery(conv, {kind: 'supervision_degraded', event: 'supervision_degraded',
        operation: 'watch', source: 'watch', trigger, run_id: runId, run_code: watcher.run_code,
        supervisor_id: supervisorId ?? watcher.supervisor_id ?? null,
        supervisor_generation: watcher.supervisor_generation,
        reason_code: 'HOST_JOB_SERVICE_UNAVAILABLE',
        key: `supervision_degraded:${runId}:${watcher.supervisor_id ?? supervisorId ?? 'current'}`,
        text: '当前环境无后台作业服务：仅在进程内续接，不保证跨释放；监督未建立',
        result: 'degraded', deferPersist: true});
      await persistRecoveryState(conv).catch(() => {});
      return watcher;
    }
    const wasEstablished = watcher.supervisor_state === 'established' && watcher.supervisor_established === true;
    watcher.supervisor_state = 'established';
    watcher.supervisor_stage = 'established';
    watcher.supervisor_established = true;
    watcher.supervisor_establishment_basis = 'host_job';
    watcher.supervisor_capability = 'host_job';
    watcher.supervisor_degraded = false;
    watcher.supervisor_degraded_reason = null;
    watcher.supervisor_established_at = watcher.supervisor_established_at ?? now;
    watcher.supervisor_exit_reason = null;
    watcher.supervisor_exit_time_known = null;
    watcher.waiting_host = null;
    watcher.last_error = null;
    watcher.next_step = '监督已建立（宿主作业可追踪、平台已确认当前代次、首帧已收到），正在按平台事件收稿/推进';
    watcher.next_step_owner = watcher.dispatcher ?? parent?.id ?? null;
    watcher.updated_at = now;
    if (!wasEstablished) {
      void noteRecovery(conv, {kind: 'supervisor_established', event: 'supervisor_established',
        operation: 'watch', source: 'watch', trigger, run_id: runId, run_code: watcher.run_code,
        supervisor_id: supervisorId ?? watcher.supervisor_id ?? null,
        supervisor_generation: watcher.supervisor_generation,
        basis: watcher.supervisor_establishment_basis,
        key: `supervisor_established:${runId}:${watcher.supervisor_id ?? supervisorId ?? 'current'}`,
        text: `监督已建立：宿主作业 ${watcher.supervisor_job_id ?? '未知'}（托管 ${watcher.supervisor_job_owner ?? '未知'}）可追踪、`
          + `平台已确认第 ${watcher.supervisor_generation ?? '当前'} 代监督、首帧已收到`,
        result: 'established', deferPersist: true});
    }
    await persistRecoveryState(conv).catch(() => {});
    return watcher;
  }
  /** 单轮次监督的 SSE 状态变化：同步到恢复记录并登记收稿/恢复事实；监督退出由 finally 单独留痕。 */
  async function observeRunStatus(runId, status, {conversation, parent, trigger} = {}) {
    if (!status || typeof status !== 'object') return null;
    const conv = watcherConversation(runId, conversation ?? parent?.id);
    const map = recoveryWatchersFor(conv);
    const existing = map.get(runId);
    if (!existing) return null;
    const watcher = {...existing, updated_at: new Date().toISOString()};
    map.set(runId, watcher);
    const meta = recoveryMeta(status);
    applyRecoveryFields(watcher, meta, status,
      {status: runStatusValue(status.status) ?? runStatusValue(existing.status)});
    watcher.active = recoveryRunActive(watcher);
    if (status.run_code) watcher.run_code = status.run_code;
    if (Number.isInteger(status.sequence)) watcher.sequence = status.sequence;
    watcher.last_event = 'status';
    watcher.last_event_at = new Date().toISOString();
    if (meta.runResumed) {
      watcher.run_resumed = true;
      recordResumedNotice(conv, watcher, meta, {cursor: status.cursor, source: 'status', trigger});
    }
    recordReceiptNotice(conv, watcher, meta, {cursor: status.cursor, source: 'status', trigger});
    await persistRecoveryState(conv);
    return watcher;
  }
  async function recordSupervisorExit(runId, {conversation, supervisorId, supervisorGeneration, trigger,
    exit, status, terminal, jobId, jobOwner, exitAt, exitTimeKnown, reasonCode, detail,
    reportWatch = false, dispatcher, hostSender, lastConfirmedSequence, notify = true} = {}) {
    const conv = watcherConversation(runId, conversation);
    const registered = watcherFor(runId, conv);
    const displaced = registered?.supervisor_id && supervisorId
      && !sameIdentifier(registered.supervisor_id, supervisorId);
    const watcher = displaced ? null : registered;
    // 只有明确的结束/暂停状态才能作为终态写入；恢复通道先告知停止、事件流最后一帧仍是 running 时，
    // 不能把 running 当成终态覆盖已经写入的 stopped/paused。
    const endedStatus = status && (recoveryEndedStatuses.has(String(status)) || String(status) === 'paused');
    const terminalStatus = terminal?.status ?? (exit === 'run_ended' && endedStatus ? status : null);
    const at = exitAt ?? new Date().toISOString();
    const timeKnown = exitTimeKnown ?? true;
    const exitName = exit ?? 'unknown';
    const code = reasonCode ?? (terminal ? terminal.reason_code ?? terminal.status ?? exitName : exitName);
    const entry = {supervisor_id: supervisorId ?? null,
      supervisor_generation: supervisorGeneration ?? watcher?.supervisor_generation ?? null,
      job_id: jobId ?? watcher?.supervisor_job_id ?? null, at, time_known: timeKnown,
      exit: exitName, reason_code: code, detail: detail ?? null};
    if (watcher) {
      watcher.supervisor_state = 'exited';
      watcher.supervisor_id = null;
      watcher.supervisor_generation = supervisorGeneration ?? watcher.supervisor_generation ?? null;
      watcher.supervisor_exited_at = at;
      watcher.supervisor_exit_time_known = timeKnown;
      watcher.supervisor_exit_reason = exitName;
      watcher.supervisor_exit_detail = detail ?? null;
      watcher.last_exit = exitName;
      watcher.supervisor_trigger = trigger ?? watcher.supervisor_trigger;
      const history = Array.isArray(watcher.supervisor_exits) ? [...watcher.supervisor_exits] : [];
      const exists = history.some(item => item.supervisor_id === entry.supervisor_id
        && item.job_id === entry.job_id && item.at === entry.at && item.exit === entry.exit);
      if (!exists) history.push(entry);
      watcher.supervisor_exits = history.slice(-8);
      watcher.supervisor_job_id = jobId ?? watcher.supervisor_job_id ?? null;
      const exitOwner = supervisorOwnerValue(jobOwner) ?? supervisorOwnerValue(watcher.supervisor_job_owner)
        ?? (watcher.supervisor_job_id ? supervisorOwnerUnowned : null);
      watcher.supervisor_job_owner = exitOwner;
      watcher.supervisor_job_owner_kind = supervisorOwnerKind(exitOwner);
      watcher.supervisor_stage = 'exited';
      watcher.supervisor_established = false;
      watcher.supervisor_platform_confirmed = false;
      watcher.supervisor_host_tracked = false;
      if (terminalStatus) {
        watcher.status = terminalStatus;
        watcher.active = recoveryRunActive(watcher);
      } else {
        watcher.active = recoveryRunActive(watcher);
      }
      const manual = exitName === 'manual_stop';
      if (manual) {
        watcher.supervisor_blocked = {reason_code: 'SUPERVISOR_MANUAL_STOP',
          reason: '后台监督作业被手动停止；不会自动重建，需明确的恢复事件', at};
        watcher.next_step = '后台监督已手动停止；平台待办保留，不会自动重建，需用户明确继续、平台恢复或接管';
      } else if (exitName === 'owner_released' || exitName === 'host_released' || exitName === 'plugin_reloaded'
        || exitName === 'host_restart' || exitName === 'job_missing') {
        watcher.waiting_host = watcher.waiting_host ?? recoveryWaitEntry(conv, runId,
          exitName === 'owner_released' ? 'OWNER_RELEASED' : 'HOST_SESSION_NOT_READY',
          '旧监督已退出，平台待办保留；等待下一次宿主事件或树根/负责人上线后重建监督',
          '不轮询；下一次用户消息、负责人/树根上线、作者交付或平台恢复事件时继续。');
        watcher.next_step = `监督已退出（${exitName}）；平台待办保留，等待下一次宿主事件重建监督`;
      } else if (exitName === 'run_paused') {
        watcher.next_step = '轮次暂停，监督退出；等待用户/平台恢复事件后继续，不自动领取';
      } else if (exitName === 'run_ended') {
        watcher.next_step = `轮次已结束（${terminalStatus ?? '未知状态'}）；保留正式回执与下一步记录`;
      } else if (exitName === 'superseded') {
        watcher.next_step = '已被更新代次的监督取代；旧监督不再领取或收稿';
      } else if (['stream_ended', 'dispatch_failed', 'job_failed'].includes(exitName)) {
        watcher.next_step = '监督意外中断；平台待办保留，等待下一次宿主事件或恢复事件后重建';
      } else {
        watcher.next_step = `监督已退出（${exitName}）；平台待办与回执记录保留，按恢复事件继续`;
      }
      watcher.next_step_owner = watcher.dispatcher ?? watcher.responsible?.dispatcher ?? null;
      watcher.updated_at = at;
    }
    appendReceiptLog({run: runId, step: 'supervisor_exit', operation: 'watch', source: 'plugin',
      supervisor_exit: exitName, recovery_trigger: trigger ?? null,
      supervisor_id: supervisorId ?? null, supervisor_generation: supervisorGeneration ?? null,
      supervisor_job_id: jobId ?? null, reason_code: code,
      exit_time_known: timeKnown, result: 'exited'});
    // 平台登记退出：带监督代次，旧监督迟到不会覆盖新监督；平台不支持时只保留本地退出记录。
    if (reportWatch) {
      const platformExitReason = {superseded: 'superseded', manual_stop: 'manual_stop',
        run_paused: 'run_paused', run_ended: 'normal', owner_released: 'owner_released',
        host_released: 'owner_released', plugin_reloaded: 'host_restart', host_restart: 'host_restart',
        dispatch_failed: 'dispatch_failed', job_failed: 'dispatch_failed', job_completed: 'normal',
        stream_ended: 'dispatch_failed', aborted: 'host_restart', job_missing: 'host_restart',
        user_stop: 'user_stop'}[exitName] ?? 'unknown';
      try {
        await request(`director-run/${runId}/watch`, {
          state: 'exited', conversation: conv, dispatcher: dispatcher ?? watcher?.dispatcher ?? conv,
          supervisor_id: supervisorId ?? watcher?.supervisor_id ?? null,
          supervisor_generation: supervisorGeneration ?? watcher?.supervisor_generation ?? null,
          exit_reason: platformExitReason,
          ...(dispatcher || watcher?.dispatcher ? {dispatcher: dispatcher ?? watcher?.dispatcher} : {}),
          ...(hostSender ? {host_sender: hostSender} : {}),
          ...(Number.isInteger(lastConfirmedSequence) ? {last_confirmed_sequence: lastConfirmedSequence}
            : watcher?.sequence !== undefined && Number.isInteger(watcher.sequence)
              ? {last_confirmed_sequence: watcher.sequence} : {}),
        }, AbortSignal.timeout(5000));
      } catch (cause) {
        appendReceiptLog({run: runId, step: 'supervisor_exit_report_failed', operation: 'watch',
          source: 'plugin', reason_code: failureCode(cause, 'SUPERVISOR_EXIT_REPORT_FAILED'),
          supervisor_exit: exitName, result: 'local_only'});
      }
    }
    if (conv && watcher) {
      if (notify) {
        const diagnostic = detail ? ' 原因：' + detail : '';
        const text = `后台监督已退出（${exitName}）：${watcher.next_step ?? '平台待办与回执记录保留'}。当前调度者 ${watcher.dispatcher ?? conv}。${diagnostic}`;
        void notifyWatcher(watcher, {kind: 'supervisor_exit', text,
          key: `supervisor_exit:${runId}:${jobId ?? supervisorId ?? ''}:${exitName}`},
        {conversation: conv, wake: ['manual_stop', 'owner_released', 'host_released', 'plugin_reloaded',
          'dispatch_failed', 'job_failed', 'stream_ended'].includes(exitName)});
      }
      await persistRecoveryState(conv);
    }
    return entry;
  }
  /**
   * 作者真正开始：只认宿主回合事件（turn/start 或匹配到本任务的 user/message）与平台回执，
   * 不再用 active/领取态推断。发现作者回合后同时回补投递结果（此前 sent/unknown → delivered），
   * 并把 author_started 上报平台；监督已退出时只落本地证据，下一次 watch 登记补报。
   */
  async function reportAuthorStartedEvidence(agent, event, {runId: hintRunId = null, taskId = null} = {}) {
    if (!agent) return null;
    const at = new Date();
    const atIso = at.toISOString();
    const atSec = Math.floor(at.getTime() / 1000);
    const eventType = event?.type ?? event?.event ?? 'user/message';
    const turnId = event?.data?.turn_id ?? event?.turn_id ?? null;
    for (const [conv, map] of recoveryWatchers) {
      for (const watcher of map.values()) {
        if (!watcher || !recoveryRunActive(watcher)) continue;
        if (hintRunId && !sameIdentifier(watcher.run_id, hintRunId)
          && !sameIdentifier(watcher.run_code, hintRunId)) continue;
        rememberDispatch(watcher);
        const candidates = (watcher.dispatch_facts ?? []).filter(fact => {
          const delivery = fact.delivery;
          if (taskId && !sameIdentifier(delivery.task_id, taskId)) return false;
          if (!taskId && !delivery.author_session) return false;
          if (delivery.author_session && !sameIdentifier(delivery.author_session, agent)) return false;
          if (receipts.get(receiptKey(watcher.run_id, delivery.task_id))?.state === 'received') return false;
          return ['sent', 'delivered', 'unknown'].includes(delivery.state);
        });
        // 同一作者可能同时负责多个批次；等待含任务标识的宿主消息，不以最新一次投递猜测。
        if (candidates.length !== 1) continue;
        const delivery = candidates[0].delivery;
        focusDispatch(watcher, delivery);
        if (watcher.author_started_at) continue;
        watcher.author_started_at = atIso;
        watcher.author_started_at_epoch = atSec;
        watcher.author_started_session = agent;
        watcher.author_started_source = 'host_turn';
        watcher.author_started_evidence = {event: eventType, turn_id: turnId, at: atIso};
        watcher.updated_at = atIso;
        let deliveryUpdate = null;
        if (delivery.state !== 'delivered') {
          const updated = {...delivery, state: 'delivered', state_label: dispatchDeliveryLabels.delivered,
            at: atSec, step: '作者回合开始（投递结果回补）', author_session: agent};
          focusDispatch(watcher, updated);
          watcher.dispatch_delivery_history = [...(Array.isArray(watcher.dispatch_delivery_history)
            ? watcher.dispatch_delivery_history : []), updated].slice(-20);
          deliveryUpdate = updated;
        }
        rememberDispatch(watcher);
        clearDispatchUnknownWait(watcher);
        await persistRecoveryState(conv).catch(() => {});
        const gen = Number(watcher.supervisor_generation);
        if (watcher.supervisor_state !== 'exited' && watcher.supervisor_id) {
          try {
            const payload = {conversation: conv, dispatcher: watcher.dispatcher ?? conv,
              supervisor_id: watcher.supervisor_id, state: 'established',
              ...(Number.isInteger(gen) && gen > 0 ? {supervisor_generation: gen} : {}),
              author_started: true, author_started_at: atSec, author_session: agent,
              task_id: delivery.task_id, dispatch_generation: delivery.dispatch_generation,
              ...(turnId ? {turn_id: turnId} : {}),
              ...(deliveryUpdate ? {dispatch_delivery: deliveryUpdate} : {})};
            await request(`director-run/${watcher.run_id}/watch`, payload, AbortSignal.timeout(4000));
            if (sameDispatch(watcher.dispatch_delivery, delivery)) {
              watcher.author_started_reported_at = new Date().toISOString();
              rememberDispatch(watcher);
            }
            appendReceiptLog({run: watcher.run_code ?? watcher.run_id,
              task: delivery.task_code ?? delivery.task_id, turn: turnId,
              step: 'author_started_reported', source: 'event', result: 'reported'});
          } catch (cause) {
            appendReceiptLog({run: watcher.run_code ?? watcher.run_id,
              task: delivery.task_code ?? delivery.task_id, step: 'author_started_report_failed',
              source: 'event', reason_code: failureCode(cause, 'AUTHOR_STARTED_REPORT_FAILED')});
          }
        }
        await persistRecoveryState(conv).catch(() => {});
        return watcher;
      }
    }
    return null;
  }

  async function applyRecoverResult(conversation, runId, view, {trigger, dispatcher, parentHint, directLookup} = {}) {
    const conv = directLookup ? conversation : watcherConversation(runId, conversation);
    const map = recoveryWatchersFor(conv);
    const existing = map.get(runId) ?? {run_id: runId, conversation: conv,
      created_at: new Date().toISOString()};
    const watcher = {...existing, conversation: conv, source: trigger ?? 'recover',
      updated_at: new Date().toISOString()};
    map.set(runId, watcher);
    const meta = recoveryMeta(view);
    const effectiveDispatcher = view?.dispatcher ?? meta.dispatcher ?? dispatcher
      ?? watcher.dispatcher ?? conversation;
    // 只写显式轮次状态；recovery.state 的 ready/resumed/idle 绝不能写进 watcher.status。
    applyRecoveryFields(watcher, meta, view);
    if (!runStatusValue(watcher.status)) watcher.status = 'running';
    watcher.dispatcher = effectiveDispatcher;
    watcher.owner = watcher.owner ?? meta.responsible?.dispatcher ?? effectiveDispatcher;
    watcher.run_code = view?.run_code ?? watcher.run_code ?? null;
    watcher.parent_session = watcher.parent_session ?? conv;
    // 树根 id 只在负责人/树根仍在线时捕获；后续树根重开即按此 id 匹配并续接。
    let dispatchContext = recoveryDispatchContextFor(conv, effectiveDispatcher, parentHint, watcher);
    if (!watcher.root_session && dispatchContext.rootId) watcher.root_session = dispatchContext.rootId;
    // 作者是否开始只认平台回读的插件上报事实或宿主回合证据；active/已领取只表示任务在途，
    // 不能当成作者已开始（否则会把“已领取未开工”误报成“作者已开始”）。
    const platformStartedAt = view?.author_started_at ?? view?.lifecycle?.author_started_at
      ?? view?.recovery?.author_started_at ?? null;
    if (platformStartedAt && !watcher.author_started_at) {
      const startedMs = typeof platformStartedAt === 'number'
        ? platformStartedAt * 1000 : new Date(platformStartedAt).getTime();
      if (Number.isFinite(startedMs)) {
        watcher.author_started_at = new Date(startedMs).toISOString();
        watcher.author_started_source = 'platform_readback';
      }
    }
    if (!watcher.accepted_at && view?.accepted_at) watcher.accepted_at = view.accepted_at;
    watcher.active = recoveryRunActive(watcher);
    watcher.last_recover_at = new Date().toISOString();
    watcher.last_error = null;
    watcher.eligibility = view?.eligibility ?? watcher.eligibility ?? null;
    // 回读责任人只认真实会话：显示名若映射不到平台成员表，就明确报“未登记/无权限”，不当作可交稿身份。
    const viewBinding = dispatchBinding(view) ?? dispatchBinding(view?.task) ?? watcher.dispatch_binding;
    if (viewBinding?.author) {
      const identity = resolveMemberIdentity(view?.members ?? meta.r?.members, viewBinding.author);
      watcher.author_identity = {verified: identity.verified, agent: identity.agent ?? viewBinding.author,
        display_name: identity.display_name ?? null, source: identity.source,
        platform_author: viewBinding.author};
      if (!identity.verified) {
        watcher.next_action = '当前责任人只有显示名，平台成员表未登记对应真实会话；'
          + '请当前调度者用真实会话编号改派并登记成员后再交稿';
        void noteRecovery(conv, {kind: 'identity_unverified', operation: 'recovery', source: 'recover',
          trigger, run_id: runId, run_code: watcher.run_code,
          reason_code: 'AUTHOR_NOT_REGISTERED', key: `identity:${runId}:${viewBinding.author}`,
          text: '回读发现责任人未登记真实会话：显示名不能用于授权或交稿',
          result: 'unverified', deferPersist: true});
      }
    }
    if (meta.r?.staging?.candidate_summary ?? view?.staging?.candidate_summary) {
      watcher.candidate_summary = meta.r.staging.candidate_summary ?? view.staging.candidate_summary;
    }
    // 回读也带同一校验版本与候选集合版本，避免查询用 1.6.2-p0-1、回读却显示 1.6.2 造成口径不一致。
    const stagingView = meta.r?.staging ?? view?.staging ?? null;
    for (const key of ['check_version', 'check_version_source', 'candidate_set_version',
      'candidate_excluded', 'raw_staging', 'raw_staging_count']) {
      const value = stagingView?.[key] ?? view?.[key] ?? meta.r?.[key];
      if (value !== undefined) watcher[`candidate_${key}`] = value;
    }
    if (meta.runResumed) {
      watcher.run_resumed = true;
      recordResumedNotice(conv, watcher, meta, {cursor: view?.cursor, source: 'recover', trigger});
    }
    if (meta.nextTaskClaimed && meta.nextTask) {
      const next = meta.nextTask;
      watcher.next_task = {...(watcher.next_task ?? {}), ...next, state: next.state ?? 'claimed'};
      watcher.next_task_claimed = true;
      void noteRecovery(conv, {kind: 'next_task_claimed', event: 'next_task_claimed',
        operation: 'recovery', source: 'recover', trigger, run_id: runId,
        run_code: watcher.run_code, task_id: next.task_id ?? null, task_code: next.task_code ?? null,
        key: `claim:${runId}:${next.task_id ?? byTaskKey(next)}`,
        text: `下一任务已领取：${next.name ?? next.task_name ?? next.task_code ?? '任务'}`,
        result: 'claimed', deferPersist: true});
    }
    recordReceiptNotice(conv, watcher, meta, {cursor: view?.cursor, source: 'recover', trigger});
    // 明确的恢复查询/接管才清除“手动停止监督”标记；用户打断或平台暂停不能自动解锁。
    if (watcher.manual_stop && !watcher.manual_stop.cleared_at
      && ['recovery', 'takeover'].includes(trigger)) {
      watcher.manual_stop = {...watcher.manual_stop, cleared_at: new Date().toISOString(),
        cleared_by: trigger};
      void noteRecovery(conv, {kind: 'manual_stop_cleared', operation: 'recovery', source: 'plugin',
        trigger, run_id: runId, reason_code: 'EXPLICIT_RECOVERY_EVENT',
        key: `manual_stop_cleared:${runId}:${trigger}:${watcher.manual_stop.at ?? ''}`,
        text: '收到明确的恢复/接管事件，允许按当前状态重新建立监督', result: 'cleared', deferPersist: true});
    }
    // 公开“轮次已恢复 / 监督已建立 / 下一任务已领取”三类状态，避免把“监督在等”误报成“仍在写”。
    const auto = autoSuperviseBlock(meta, watcher);
    let started = false;
    if (auto.ok) {
      // recover 回包若只给 next_task ready、没有当前任务列表也没收稿记录：登记等待首帧，不提前领取。
      applyNextTaskWaiting(conv, watcher, view,
        {trigger: trigger ?? 'recover', supervisorGeneration: watcher.supervisor_generation});
      dispatchContext = recoveryDispatchContextFor(conv, effectiveDispatcher, parentHint, watcher);
      if (!watcher.root_session && dispatchContext.rootId) watcher.root_session = dispatchContext.rootId;
      if (!dispatchContext.actor) {
        // 负责人与树根都不在线：停手并登记等待，不领取、不判失败、不轮询；负责人/树根上线事件再续接。
        registerWaitingHost(conv, watcher, runId, 'HOST_SESSION_NOT_READY',
          `轮次可继续，但宿主当前没有可执行上下文（调度会话 ${effectiveDispatcher} 与树根都未就绪或未在本机注册）`);
        void noteRecovery(conv, {kind: 'waiting_host', operation: 'recovery', source: 'recover',
          trigger, run_id: runId, reason_code: 'HOST_SESSION_NOT_READY',
          key: `waiting_host:${runId}:HOST_SESSION_NOT_READY`, deferPersist: true,
          text: '等待宿主恢复：负责人与树根都不在线，已保留待办，下一次宿主事件继续'});
      } else {
        // 负责人仍离线、正在等待树根唤醒/兜底时，新的恢复查询不能把“等待负责人”记录清掉；
        // 只有负责人真实在线或等待已由后续事件结束时才清空。
        const waitingDispatcher = ['WAITING_DISPATCHER', 'ROOT_FALLBACK_DISPATCH']
          .includes(watcher.waiting_host?.reason_code)
          && !liveAgent(effectiveDispatcher);
        if (!waitingDispatcher) watcher.waiting_host = null;
        recoveryHints.set(conv, dispatchContext.actor);
        started = true;
        void ensureSupervisor(runId, dispatchContext.parent, {
          actor: dispatchContext.actor, rootSession: dispatchContext.rootId,
          trigger: trigger === 'follow' ? 'recovery' : (trigger ?? 'recovery'),
          generation: generationOfView(view) ?? watcher.dispatch_generation,
          takeoverGeneration: takeoverGenerationOf(view),
          status: {...view, status: 'running'}}).catch(cause => {
          appendReceiptLog({run: runId, step: 'supervisor_start_failed', operation: 'supervise',
            source: 'plugin', recovery_trigger: trigger ?? null,
            reason_code: failureCode(cause, 'SUPERVISOR_START_FAILED')});
        });
      }
    } else if (auto.reason_code !== 'RUN_NOT_RUNNING') {
      watcher.supervisor_blocked = {reason_code: auto.reason_code, reason: auto.reason,
        at: new Date().toISOString()};
      if (recoveryBlockingCodes.has(auto.reason_code)) {
        void noteRecovery(conv, {kind: 'run_paused', event: 'auto_resume_blocked', operation: 'recovery',
          source: 'recover', trigger, run_id: runId, reason_code: auto.reason_code,
          key: `blocked:${runId}:${auto.reason_code}:${watcher.supervisor_generation ?? ''}`,
          text: `轮次暂停，未自动继续：${auto.reason}`, deferPersist: true});
      }
    } else {
      watcher.supervisor_blocked = null;
    }
    if (!auto.ok && (meta.blockedBy ?? []).some(code => ['USER_STOPPED', 'WAITING_MATERIAL',
      'RETRY_LIMIT_REACHED', 'RUN_CLOSED', 'RELEASE_STOP'].includes(code))) {
      await stopSupervisor(runId, 'run_paused');
    } else if (!auto.ok && (watcher.status === 'paused'
      || recoveryEndedStatuses.has(String(watcher.status)))) {
      await stopSupervisor(runId, watcher.status === 'paused' ? 'run_paused' : 'run_ended');
    }
    await persistRecoveryState(conv);
    return {watcher, meta, auto, started};
  }
  const byTaskKey = task => task?.task_code ?? task?.task_id ?? task?.name ?? '';
  async function reconcileRun(conversation, runId, {trigger = 'event', dispatcher, parentHint, taskId, scheduledAt,
    directLookup = false} = {}) {
    await loadRecoveryState();
    const conv = directLookup ? conversation : watcherConversation(runId, conversation);
    const watcher = directLookup ? null : watcherFor(runId, conv);
    const effectiveDispatcher = dispatcher ?? watcher?.dispatcher ?? conv ?? conversation;
    // 宿主上下线事件有合并延时，网络回包也可能晚于作业释放；旧事件不能复活已退出的一代。
    const staleHostEvent = () => {
      const current = watcherFor(runId, conv);
      return scheduledAt && ['agent_created', 'agent_disposed', 'host_event'].includes(trigger)
        && current?.supervisor_state === 'exited'
        && Date.parse(current.supervisor_exited_at) > scheduledAt;
    };
    if (staleHostEvent()) return null;
    // 同一轮次可能有多个待办任务（例如连续分镜批次），平台恢复接口必须带任务短码才能唯一定位；
    // 优先用已跟踪且仍被领取的原任务，不拿尚未领取的下一任务当恢复目标。
    const knownTaskId = taskId ?? (trigger === 'formal_receipt' ? watcher?.next_task?.task_id : null)
      ?? watcher?.target?.task_id
      ?? (watcher?.next_task_claimed ? watcher.next_task?.task_id : null)
      ?? (Array.isArray(watcher?.existing_claims) && watcher.existing_claims.length === 1
        ? watcher.existing_claims[0]?.task_id : null);
    try {
      let view;
      try {
        view = await request(`director-run/${runId}/recover`, {conversation: conv,
          dispatcher: effectiveDispatcher, ...(knownTaskId ? {task_id: knownTaskId} : {})},
        AbortSignal.timeout(15000));
      } catch (cause) {
        // 多个待办或本地任务已过期不等于丧失调度权。只允许当前调度者按原轮次取完整快照。
        if (failureCode(cause) !== 'TASK_NOT_IN_RUN' || taskId) throw cause;
        view = await request(`director-run/${runId}/snapshot`, {conversation: conv,
          dispatcher: effectiveDispatcher}, AbortSignal.timeout(15000));
        const owner = view?.dispatch_owner?.agent_id ?? view?.recovery?.responsible?.dispatcher;
        if (!owner || !sameIdentifier(owner, effectiveDispatcher)
            || !(sameIdentifier(view?.run_id, runId) || sameIdentifier(view?.code, runId))) throw cause;
      }
      if (staleHostEvent()) return null;
      if (directLookup) {
        const actualOwner = view?.dispatcher ?? view?.dispatch_owner?.agent_id
          ?? view?.recovery?.responsible?.dispatcher ?? view?.dispatch_binding?.dispatcher;
        // 轮次原会话可负责托管已登记的子调度者，但不能借用别的树的授权。
        const originalConversation = view?.conversation ?? view?.dispatch_binding?.conversation;
        if (actualOwner && !sameIdentifier(actualOwner, conv) && !sameIdentifier(originalConversation, conv)) {
          throw new Error('当前会话不是该轮调度者，请由本轮负责人按原轮次恢复监督。');
        }
        runId = view?.run_id ?? runId;
      }
      const applied = await applyRecoverResult(conv, runId, view, {trigger, dispatcher: effectiveDispatcher,
        parentHint, directLookup});
      const activeWatcher = applied?.watcher ?? watcher;
      await flushWorkflowFailures(runId, activeWatcher, conv);
      for (const notice of activeWatcher?.notifications ?? []) {
        if (['task_interrupted', 'supervisor_exit', 'supervision_pending'].includes(notice.kind) && !notice.delivered_at) {
          await notifyWatcher(activeWatcher, notice, {conversation: conv, wake: true});
        }
      }
      return applied;
    } catch (cause) {
      if (staleHostEvent()) return null;
      const code = failureCode(cause, 'RECOVER_FAILED');
      if (directLookup) throw cause;
      if (watcher) {
        watcher.last_error = {reason_code: code, reason: toError(cause).message,
          at: new Date().toISOString(), trigger};
        watcher.updated_at = new Date().toISOString();
        if (['RUN_NOT_FOUND', 'NOT_FOUND', 'DISPATCH_SESSION_MISMATCH', 'AUTHORIZATION_EXPIRED'].includes(code)) {
          // 定位或授权失败不能冒充业务已结束；保留轮次，提示上级确认调度者。
          watcher.status = 'awaiting_handoff'; watcher.active = false;
          await notifyWatcher(watcher, {kind: 'task_interrupted',
            text: '暂不能恢复轮次 ' + (watcher.run_code ?? runId) + '：' + watcher.last_error.reason
              + '。原任务和回执保留，请核对当前调度权。',
            key: 'recovery-authority:' + runId + ':' + code}, {conversation: conv, wake: true});
        } else {
          await notifyWatcher(watcher, {kind: 'task_interrupted',
            text: '轮次 ' + (watcher.run_code ?? runId) + ' 恢复核对未完成：' + watcher.last_error.reason
              + '。未重复派工，保留原任务等待下次恢复。',
            key: 'recover-retry:' + runId + ':' + code}, {conversation: conv, wake: true});
        }
        await persistRecoveryState(conv);
      }
      appendReceiptLog({run: runId, step: 'recover_failed', operation: 'recover', source: 'plugin',
        reason_code: code, recovery_trigger: trigger ?? null, result: 'failed'});
      return null;
    }
  }
  function currentDispatcherFor(conversation) {
    let dispatcher = null;
    for (const watcher of recoveryWatchers.get(conversation)?.values() ?? []) {
      if (recoveryRunActive(watcher) && watcher.dispatcher) dispatcher = watcher.dispatcher;
      else if (!dispatcher && watcher.dispatcher) dispatcher = watcher.dispatcher;
    }
    return dispatcher ?? conversation;
  }
  function conversationHasActiveRecovery(conversation) {
    return [...(recoveryWatchers.get(conversation)?.values() ?? [])].some(recoveryRunActive);
  }
  async function openRecoveryChannel(conversation, {trigger = 'event', force = false} = {}) {
    if (!conversation) return null;
    const existing = recoveryChannels.get(conversation);
    if (existing && !force) return existing.promise;
    if (existing && force) {
      existing.controller.abort();
      recoveryChannels.delete(conversation);
    }
    const controller = new AbortController();
    const channel = {conversation, controller, trigger, cursor: recoveryCursors.get(conversation) ?? null,
      connected: false, connecting: false, attempts: 0, failures: 0, supported: null,
      waitingHost: null, lastError: null, promise: null};
    recoveryChannels.set(conversation, channel);
    channel.promise = runRecoveryLoop(channel).finally(() => {
      if (recoveryChannels.get(conversation) === channel) recoveryChannels.delete(conversation);
      void persistRecoveryState(conversation);
    });
    return channel.promise;
  }
  function sleepAbortable(ms, signal) {
    return new Promise(resolve => {
      if (signal?.aborted) { resolve(); return; }
      const timer = setTimeout(() => { signal?.removeEventListener('abort', done); resolve(); }, ms);
      const done = () => { clearTimeout(timer); resolve(); };
      signal?.addEventListener('abort', done, {once: true});
    });
  }
  async function runRecoveryLoop(channel) {
    const conversation = channel.conversation;
    let backoff = 1000;
    while (!channel.controller.signal.aborted) {
      if (!conversationHasActiveRecovery(conversation)) break;
      const dispatcher = currentDispatcherFor(conversation);
      const payload = {conversation, replay_unacked: true,
        ...(dispatcher && !sameIdentifier(dispatcher, conversation) ? {dispatcher} : {}),
        ...(channel.cursor ? {since: channel.cursor} : {})};
      try {
        channel.connecting = true;
        const response = await request('director-recovery-events', payload, channel.controller.signal, true);
        channel.connecting = false;
        if (!response?.body || typeof response.body.getReader !== 'function') {
          channel.supported = false;
          appendReceiptLog({step: 'recovery_channel_unavailable', operation: 'recovery', source: 'plugin',
            reason_code: 'RECOVERY_CHANNEL_NOT_STREAM', recovery_trigger: channel.trigger});
          break;
        }
        channel.supported = true;
        channel.connected = true;
        channel.attempts = 0;
        channel.failures = 0;
        channel.lastError = null;
        backoff = 1000;
        appendReceiptLog({step: 'recovery_channel_connected', operation: 'recovery', source: 'plugin',
          reason_code: 'CONNECTED', recovery_trigger: channel.trigger});
        void persistRecoveryState(conversation);
        for await (const frame of eventFrames(response)) {
          if (channel.controller.signal.aborted) break;
          try {
            await handleRecoveryFrame(conversation, frame, {trigger: channel.trigger,
              parent: liveAgent(conversation)});
            if (!conversationHasActiveRecovery(conversation)) {
              channel.controller.abort();
              break;
            }
          } catch (cause) {
            appendReceiptLog({step: 'recovery_frame_failed', operation: 'recovery', source: 'plugin',
              reason_code: failureCode(cause, 'RECOVERY_FRAME_FAILED'), recovery_trigger: channel.trigger});
            throw cause;
          }
        }
        channel.connected = false;
        if (channel.controller.signal.aborted) break;
        appendReceiptLog({step: 'recovery_channel_closed', operation: 'recovery', source: 'plugin',
          reason_code: 'STREAM_ENDED', recovery_trigger: channel.trigger});
        if (!conversationHasActiveRecovery(conversation)) break;
      } catch (cause) {
        channel.connecting = false;
        channel.connected = false;
        if (channel.controller.signal.aborted) break;
        channel.failures += 1;
        channel.lastError = {reason_code: failureCode(cause, 'RECOVERY_CHANNEL_FAILED'),
          reason: toError(cause).message, at: new Date().toISOString()};
        const unsupported = /404|405|Unexpected endpoint|Unsupported|不支持|工作流读取失败|not found/i
          .test(String(cause?.message ?? ''));
        appendReceiptLog({step: 'recovery_channel_failed', operation: 'recovery', source: 'plugin',
          reason_code: channel.lastError.reason_code, recovery_trigger: channel.trigger,
          attempt: channel.failures, result: unsupported ? 'unsupported' : 'retry'});
        if (unsupported) { channel.supported = false; break; }
        if (!conversationHasActiveRecovery(conversation)) break;
        await sleepAbortable(Math.min(backoff, 10000), channel.controller.signal);
        backoff = Math.min(backoff * 2, 10000);
        continue;
      }
      if (channel.controller.signal.aborted) break;
      await sleepAbortable(300, channel.controller.signal);
    }
    channel.connected = false;
  }
  async function handleRecoveryFrame(conversation, frame, {trigger, parent} = {}) {
    if (!frame || typeof frame !== 'object') return;
    const channel = recoveryChannels.get(conversation);
    if (frame.event === 'recovery_snapshot') {
      await applyRecoverySnapshot(conversation, frame, {trigger, parent});
      // 快照是当前状态，游标是补发区间的终点，不能先跨过尚未处理的异常。
      if (Number(frame.replay_count ?? frame.pending_count ?? 0) > 0) return;
    } else {
      await applyRecoveryEvent(conversation, frame, {trigger, parent});
    }
    if (channel && (channel.controller.signal.aborted || recoveryChannels.get(conversation) !== channel)) return;
    const prior = recoveryCursors.get(conversation) ?? channel?.cursor;
    let checkpoint = frame.cursor ?? prior;
    if (!frame.reset && prior && typeof checkpoint === 'string'
        && /^\d{13}\|/.test(checkpoint) && checkpoint < prior) checkpoint = prior;
    // 落盘必须成功。失败时中断本次流，从上一次成功位置回放，不能吞错后处理更晚通知。
    await persistRecoveryState(conversation, {strict: true, checkpoint});
    if (frame.notice_id && frame.run_id && frame.recipient && sameIdentifier(frame.recipient, conversation)) {
      try {
        await request(`director-run/${frame.run_id}/ack_notices`, {conversation, dispatcher: conversation,
          notice_ids: [frame.notice_id]}, AbortSignal.timeout(4000));
      } catch (cause) {
        appendReceiptLog({run: frame.run_id, step: 'recovery_ack_pending', operation: 'recovery',
          reason_code: failureCode(cause, 'RECOVERY_ACK_PENDING')});
      }
    }
  }
  async function applyRecoverySnapshot(conversation, frame, {trigger, parent} = {}) {
    await loadRecoveryState();
    const map = recoveryWatchersFor(conversation);
    const runs = Array.isArray(frame.runs) ? frame.runs : [];
    const seen = new Set();
    for (const run of runs) {
      if (!run?.run_id) continue;
      seen.add(run.run_id);
      const watcher = {...(map.get(run.run_id) ?? {run_id: run.run_id, created_at: new Date().toISOString()}),
        conversation, source: 'recovery_snapshot', updated_at: new Date().toISOString()};
      map.set(run.run_id, watcher);
      const meta = recoveryMeta(run);
      applyRecoveryFields(watcher, meta, run, {status: runStatusValue(run.status) ?? runStatusValue(meta.status)});
      watcher.active = recoveryRunActive(watcher);
      watcher.run_code = run.run_code ?? watcher.run_code ?? null;
      watcher.dispatcher = run.dispatcher ?? meta.dispatcher ?? watcher.dispatcher ?? conversation;
      watcher.owner = watcher.owner ?? watcher.dispatcher;
      watcher.waiting_host = null;
      watcher.last_error = null;
    }
    for (const [runId, watcher] of map) {
      if (seen.has(runId)) continue;
      if (recoveryRunActive(watcher)) {
        watcher.status = 'closed';
        watcher.active = false;
        watcher.updated_at = new Date().toISOString();
        void noteRecovery(conversation, {kind: 'run_closed', operation: 'recovery', source: 'recovery_snapshot',
          trigger, run_id: runId, run_code: watcher.run_code,
          key: `closed:${runId}:${frame.cursor ?? ''}`, text: '轮次已不在待恢复列表，监督目标关闭'});
      }
    }
    await persistRecoveryState(conversation);
    for (const run of runs) {
      if (!run?.run_id || !recoveryRunActive(map.get(run.run_id))) continue;
      const view = {...run, recovery_state: run.recovery_state, recovery: run.recovery};
      await applyRecoverResult(conversation, run.run_id, view,
        {trigger: trigger === 'startup' ? 'startup' : 'reconnect',
          dispatcher: run.dispatcher ?? conversation, parentHint: parent});
    }
  }
  async function applyRecoveryEvent(conversation, frame, {trigger, parent} = {}) {
    await loadRecoveryState();
    const runId = frame.run_id;
    if (!runId) return;
    const map = recoveryWatchersFor(conversation);
    // 首帧之后的历史通知不覆盖更新的暂停、接管或收稿状态；仍须上报未解决的中断。
    if (frame.snapshot_replay) {
      const current = map.get(runId);
      if (current && frame.event === 'task_interrupted' && frame.interruption_current !== false) {
        await notifyInterruptedFrame(conversation, current, frame);
      }
      return;
    }
    const watcher = {...(map.get(runId) ?? {run_id: runId, conversation, created_at: new Date().toISOString()}),
      conversation, source: frame.source ?? 'recovery_event', updated_at: new Date().toISOString()};
    map.set(runId, watcher);
    const meta = recoveryMeta(frame);
    applyRecoveryFields(watcher, meta, frame,
      {status: runStatusValue(frame.status) ?? runStatusValue(frame.run_status) ?? runStatusValue(meta.status)});
    const event = frame.event ?? 'recovery_event';
    watcher.last_event = event;
    watcher.last_event_at = frame.at ?? new Date().toISOString();
    touchOpenWaits(conversation, event, watcher.last_event_at);
    if (frame.run_code) watcher.run_code = frame.run_code;
    if (frame.dispatcher) watcher.dispatcher = frame.dispatcher;
    if (frame.task_id && !watcher.next_task) {
      watcher.next_task = {task_id: frame.task_id, task_code: frame.task_code ?? null,
        name: frame.task_name ?? null, state: event === 'task_claimed' ? 'claimed' : (watcher.next_task?.state ?? null)};
    }
    watcher.active = recoveryRunActive(watcher);
    if (event === 'run_resumed' || event === 'run_recovered') {
      watcher.run_resumed = true;
      // 明确的恢复事件代表轮次已恢复；即使通知帧仍带暂停时的旧状态，也不能继续按暂停处理。
      watcher.status = 'running';
      watcher.active = true;
      void noteRecovery(conversation, {kind: 'run_resumed', event, operation: 'recovery',
        source: frame.source ?? 'recovery', trigger, run_id: runId, run_code: watcher.run_code,
        cursor: frame.cursor ?? null, resume_generation: frame.recovery_state?.resume_generation
          ?? frame.recovery?.resume_generation ?? null,
        key: `run_resumed:${runId}:${frame.cursor ?? frame.recovery_state?.resume_generation ?? ''}`,
        text: '轮次已恢复，按恢复事件继续推进', result: 'resumed', deferPersist: true});
    } else if (event === 'task_interrupted') {
      if (frame.interruption_current !== false) await notifyInterruptedFrame(conversation, watcher, frame);
    } else if (event === 'run_paused') {
      watcher.status = 'paused';
      watcher.active = true;
      void noteRecovery(conversation, {kind: 'run_paused', event, operation: 'recovery',
        source: frame.source ?? 'recovery', trigger, run_id: runId, run_code: watcher.run_code,
        reason_code: (meta.blockedBy ?? [])[0] ?? frame.reason_code ?? 'RUN_PAUSED',
        cursor: frame.cursor ?? null,
        key: `run_paused:${runId}:${frame.cursor ?? frame.reason_code ?? ''}`,
        text: '轮次已暂停；不会把暂停当作完成，等待用户或恢复事件', result: 'paused', deferPersist: true});
      await stopSupervisor(runId, 'run_paused');
    } else if (event === 'run_stopped') {
      watcher.status = 'stopped';
      watcher.active = false;
      void noteRecovery(conversation, {kind: 'run_stopped', event, operation: 'recovery',
        source: frame.source ?? 'recovery', trigger, run_id: runId, run_code: watcher.run_code,
        reason_code: (meta.blockedBy ?? [])[0] ?? frame.reason_code ?? 'RUN_STOPPED',
        cursor: frame.cursor ?? null,
        key: `run_stopped:${runId}:${frame.cursor ?? frame.reason_code ?? ''}`,
        text: '轮次已停止；人工停止不会被自动清除，需用户明确继续', result: 'stopped', deferPersist: true});
      await stopSupervisor(runId, 'run_ended');
    } else if (event === 'takeover') {
      const newDispatcher = frame.recovery?.responsible?.dispatcher ?? frame.dispatcher
        ?? watcher.dispatcher ?? conversation;
      watcher.dispatcher = newDispatcher;
      watcher.owner = newDispatcher;
      void noteRecovery(conversation, {kind: 'takeover', event, operation: 'recovery',
        source: frame.source ?? 'recovery', trigger, run_id: runId, run_code: watcher.run_code,
        cursor: frame.cursor ?? null,
        key: `takeover:${runId}:${frame.cursor ?? frame.takeover_generation ?? ''}`,
        text: `调度已接管：当前调度者 ${newDispatcher}；作者改派与调度接管分别记录`,
        result: 'takeover', deferPersist: true});
      const slot = supervisorSlots.get(runId);
      if (slot && !slot.settled && !sameIdentifier(slot.parent?.id, newDispatcher)) {
        await stopSupervisor(runId, 'superseded');
      }
    } else if (event === 'reassign') {
      void noteRecovery(conversation, {kind: 'reassign', event, operation: 'recovery',
        source: frame.source ?? 'recovery', trigger, run_id: runId, run_code: watcher.run_code,
        task_id: frame.task_id ?? null, task_code: frame.task_code ?? null,
        cursor: frame.cursor ?? null, key: `reassign:${runId}:${frame.cursor ?? frame.task_id ?? ''}`,
        text: '作者已改派；原监督不沿用旧绑定，后续由当前调度者按新绑定继续',
        result: 'reassigned', deferPersist: true});
      // 作者改派后旧监督持有的绑定作废：先让旧监督退出，再按平台当前绑定重建。
      await stopSupervisor(runId, 'reassigned');
    } else if (event === 'task_claimed') {
      const next = {task_id: frame.task_id ?? null, task_code: frame.task_code ?? null,
        name: frame.task_name ?? null, phase: frame.phase ?? null, state: 'claimed'};
      // 平台会重放历史任务（例如 rel1 已领取）的 task_claimed；若当前已有另一项待领取的下一任务，
      // 不能把待领取任务覆盖成旧任务，只登记为已领取任务跟踪。
      const existingNext = watcher.next_task;
      const differentPendingNext = existingNext?.task_id
        && !sameIdentifier(existingNext.task_id, next.task_id) && !watcher.next_task_claimed;
      if (differentPendingNext) {
        watcher.existing_claims = [...(watcher.existing_claims ?? []).filter(item =>
          !sameIdentifier(item.task_id, next.task_id)),
          {task_id: next.task_id, task_code: next.task_code, claimed: true,
            tracked_at: new Date().toISOString()}];
        watcher.next_step = `已领取任务 ${next.task_code ?? next.task_id}，待核对开工与回执；只跟踪、不重复领取或派发，`
          + `下一任务 ${existingNext.task_code ?? existingNext.task_id} 待其完成后再领取`;
        watcher.updated_at = new Date().toISOString();
        void noteRecovery(conversation, {kind: 'existing_claim_tracked', event: 'task_claimed',
          operation: 'track', source: frame.source ?? 'recovery', trigger, run_id: runId,
          run_code: watcher.run_code, task_id: next.task_id, task_code: next.task_code,
          cursor: frame.cursor ?? null, key: `track:${runId}:${next.task_id}:${frame.cursor ?? ''}`,
          text: `发现已领取任务 ${next.task_code ?? next.task_id}，只跟踪、不重复领取、不重复派发`,
          result: 'tracked', deferPersist: true});
      } else {
        watcher.next_task = {...(watcher.next_task ?? {}), ...next};
        watcher.next_task_claimed = true;
        if (watcher.recovery_state) watcher.recovery_state.next_task_claimed = true;
        void noteRecovery(conversation, {kind: 'next_task_claimed', event, operation: 'recovery',
          source: frame.source ?? 'recovery', trigger, run_id: runId, run_code: watcher.run_code,
          task_id: next.task_id, task_code: next.task_code, cursor: frame.cursor ?? null,
          key: `claim:${runId}:${next.task_id ?? next.task_code ?? frame.cursor ?? ''}`,
          text: `下一任务已领取：${next.name ?? next.task_code ?? '任务'}`,
          result: 'claimed', deferPersist: true});
      }
    }
    if (meta.runResumed === true && watcher.status === 'running') {
      watcher.run_resumed = true;
      recordResumedNotice(conversation, watcher, meta, {cursor: frame.cursor, source: 'recovery', trigger});
    }
    if (meta.nextTaskClaimed && meta.nextTask && event !== 'task_claimed') {
      watcher.next_task = {...(watcher.next_task ?? {}), ...meta.nextTask};
      watcher.next_task_claimed = true;
      void noteRecovery(conversation, {kind: 'next_task_claimed', event, operation: 'recovery',
        source: frame.source ?? 'recovery', trigger, run_id: runId,
        task_id: meta.nextTask.task_id ?? null, task_code: meta.nextTask.task_code ?? null,
        key: `claim:${runId}:${meta.nextTask.task_id ?? byTaskKey(meta.nextTask)}`,
        text: `下一任务已领取：${meta.nextTask.name ?? meta.nextTask.task_code ?? '任务'}`,
        deferPersist: true, result: 'claimed'});
    }
    recordReceiptNotice(conversation, watcher, meta, {cursor: frame.cursor, source: 'recovery', trigger});
    const auto = autoSuperviseBlock(meta, watcher);
    // task_claimed 只登记“下一任务已领取”，不据此另起监督：领取由当前有效监督完成，避免重复监督。
    const retryable = event === 'task_interrupted' && frame.interruption_current === true
      && frame.interruption?.state === 'retry_wait';
    const successor = event === 'receipt_received' && meta.nextTask?.state === 'ready'
      && !meta.nextTaskClaimed && !meta.nextTask?.claimed;
    const slot = supervisorSlots.get(runId);
    if ((retryable || successor) && auto.ok && (!slot || slot.settled)
        && sameIdentifier(frame.recipient, conversation) && sameIdentifier(watcher.dispatcher, conversation)) {
      // 先回读当前绑定、轮次状态及是否已领取。事件本身不作为再次派工的依据。
      scheduleRecoveryForAgent(liveAgent(conversation) ?? {id: conversation},
        {trigger: retryable ? 'task_retry' : 'formal_receipt', runId});
    }
    if (['run_resumed', 'run_recovered', 'takeover', 'reassign'].includes(event) && auto.ok) {
      const parentFor = recoveryParentFor(conversation, watcher.dispatcher ?? conversation, parent);
      if (!parentFor) {
        watcher.waiting_host = recoveryWaitEntry(conversation, runId, 'HOST_SESSION_NOT_READY',
          `轮次可继续，但宿主当前没有可执行上下文（调度会话 ${watcher.dispatcher ?? conversation} 未就绪）`, null);
        void noteRecovery(conversation, {kind: 'waiting_host', operation: 'recovery', trigger, run_id: runId,
          reason_code: 'HOST_SESSION_NOT_READY', key: `waiting_host:${runId}:HOST_SESSION_NOT_READY`,
          deferPersist: true, text: '等待宿主恢复：宿主当前没有可执行上下文，已登记待恢复，下一可用事件继续'});
      } else {
        watcher.waiting_host = null;
        recoveryHints.set(conversation, parentFor);
        void ensureSupervisor(runId, parentFor, {trigger: 'recovery',
          generation: generationOfView(frame) ?? watcher.dispatch_generation,
          takeoverGeneration: takeoverGenerationOf(frame),
          status: {...frame, status: 'running'}}).catch(cause => {
          appendReceiptLog({run: runId, step: 'supervisor_start_failed', operation: 'supervise',
            source: 'plugin', recovery_trigger: trigger ?? null,
            reason_code: failureCode(cause, 'SUPERVISOR_START_FAILED')});
        });
      }
    }
    await persistRecoveryState(conversation);
  }
  async function notifyInterruptedFrame(conversation, watcher, frame) {
    const entry = frame.interruption ?? {};
    const id = entry.report_id ?? frame.notice_id ?? frame.cursor;
    if (!id) throw new Error('中断通知缺少编号，无法安全确认');
    const text = '轮次 ' + (watcher.run_code ?? watcher.run_id) + ' 的任务 '
      + (entry.task_code ?? frame.task_code ?? '未完成') + ' 已中断：' + (entry.error ?? '本次未收到中断详情')
      + '。' + (entry.next_action ?? frame.next_action ?? '请当前负责人核对原任务。');
    await notifyWatcher(watcher, {kind: 'task_interrupted', text, origin_agent: entry.last_author,
      key: 'failure:' + id}, {conversation, wake: true});
  }
  async function recoveryStatus(args, execution) {
    await loadRecoveryState();
    const agent = execution?.agent;
    const runtime = ctx.get('subagents');
    let root = agent;
    try { root = runtime?.rootOf?.(agent) ?? agent; } catch { root = agent; }
    const runFilter = args?.run_id;
    const parentHint = agent;
    const selected = [];
    const reconciled = new Set();
    for (const [conversation, map] of recoveryWatchers) {
      for (const watcher of map.values()) {
        const related = sameIdentifier(conversation, root?.id) || sameIdentifier(conversation, agent?.id)
          || sameIdentifier(watcher.dispatcher, agent?.id) || sameIdentifier(watcher.conversation, root?.id)
          || sameIdentifier(watcher.responsible?.dispatcher, agent?.id)
          || sameIdentifier(watcher.owner, agent?.id)
          || sameIdentifier(watcher.root_session, agent?.id)
          || sameIdentifier(watcher.root_session, root?.id)
          || sameIdentifier(watcher.parent_session, agent?.id);
        if (related && (!runFilter || sameIdentifier(watcher.run_id, runFilter)
            || sameIdentifier(watcher.run_code, runFilter))) selected.push([conversation, watcher]);
      }
    }
    if (runFilter && !selected.length) {
      // 子会话也可能是本轮实际调度者。没有本机恢复记录时不要冒用树根或别的会话。
      const conv = agent?.id ?? root?.id;
      if (conv) {
        recoveryHints.set(conv, agent);
        const result = await reconcileRun(conv, runFilter, {trigger: 'status_query', dispatcher: conv,
          parentHint, directLookup: true});
        if (result?.watcher) {
          selected.push([conv, result.watcher]);
          reconciled.add(result.watcher.run_id ?? runFilter);
        }
      }
    }
    for (const [conversation, watcher] of selected) {
      if (!recoveryRunActive(watcher)) continue;
      // 新查询刚回读并建立监督的轮次不再重复恢复查询，避免同一事件里重复唤醒/重复监督。
      if (reconciled.has(watcher.run_id)) continue;
      if (sameIdentifier(conversation, root?.id) || sameIdentifier(conversation, agent?.id)) {
        recoveryHints.set(conversation, agent);
      }
      await reconcileRun(conversation, watcher.run_id, {trigger: 'status_query',
        dispatcher: watcher.dispatcher ?? conversation, parentHint: agent});
    }
    const conversations = [...new Set(selected.map(([conversation]) => conversation))];
    const primary = conversations[0] ?? root?.id ?? agent?.id;
    const runs = await Promise.all(selected.map(async ([conversation, watcher]) => {
      const fresh = watcherFor(watcher.run_id, conversation) ?? watcher;
      // pendingReassignFor 需要读取内存/落盘记录，必须等待结果后再放入工具返回值，不能漏出 Promise。
      return {...publicWatcher(fresh), conversation,
        pending_reassign: (await pendingReassignFor({runId: fresh.run_id})) ?? null};
    }));
    const selectedRun = id => runs.some(run => sameIdentifier(run.run_id, id)
      || sameIdentifier(run.run_code, id));
    const notices = (recoveryNotices.get(primary) ?? [])
      .filter(item => !runFilter || selectedRun(item.run_id)).slice(-12);
    const waitConversations = new Set([...conversations, primary, root?.id, agent?.id].filter(Boolean));
    let waits = waitRecordsFor([...waitConversations]);
    if (runFilter) waits = waits.filter(item => selectedRun(item.run_id));
    const wait_summary = summarizeWaits(waits);
    let waiting = null;
    for (const run of runs) if (run.waiting_host) { waiting = run.waiting_host; break; }
    const blocked = runs.find(run => (run.blockers ?? []).length || (run.blocked_by ?? []).length);
    const pausedRun = runs.find(run => run.status === 'paused');
    const claimed = runs.find(run => run.next_task_claimed);
    let nextAction;
    if (waiting) nextAction = `等待宿主恢复：${waiting.reason}；${waiting.next_action}`;
    else if (blocked) nextAction = blocked.next_action
      ?? `轮次被阻止自动继续：${(blocked.blocked_by ?? []).map(item => typeof item === 'string' ? item : item?.reason_code).filter(Boolean).join('、') || '请查看阻止原因'}`;
    else if (pausedRun) nextAction = '轮次仍处于暂停：监督已退出，独立通知通道继续等待正式回执或明确的恢复事件；'
      + '人工停止和暂停不会被自动清除，需用户或当前调度者明确继续后再推进。';
    else if (runs.some(run => run.supervisor.active)) {
      nextAction = `${runs.some(run => run.run_resumed) ? '轮次已恢复；' : ''}监督已建立，正在按恢复事件继续收稿；`
        + `${claimed ? '下一任务已领取；' : ''}无需轮询。`;
    } else if (runs.length) nextAction = '已核对待恢复轮次，但尚未建立有效监督；请查看各轮次的下一步。';
    else nextAction = '当前没有已登记的待恢复轮次；如轮次仍在运行，请继续/恢复以建立监督。';
    return {conversation: primary, runs, notices,
      channel: primary ? recoveryChannelView(primary) : null,
      waits, wait_summary,
      pending_reassignments: [...pendingReassignments.values()].filter(item => selectedRun(item.run_id))
        .map(item => ({...item})),
      next_action: nextAction};
  }
  async function recoveryOverviewFor(agent) {
    await loadRecoveryState();
    const runtime = ctx.get('subagents');
    let root = agent;
    try { root = runtime?.rootOf?.(agent) ?? agent; } catch { root = agent; }
    const runs = [];
    const conversations = new Set();
    for (const [conversation, map] of recoveryWatchers) {
      for (const watcher of map.values()) {
        const related = sameIdentifier(conversation, root?.id) || sameIdentifier(conversation, agent?.id)
          || sameIdentifier(watcher.dispatcher, agent?.id) || sameIdentifier(watcher.responsible?.dispatcher, agent?.id)
          || sameIdentifier(watcher.owner, agent?.id)
          || sameIdentifier(watcher.root_session, agent?.id)
          || sameIdentifier(watcher.root_session, root?.id)
          || sameIdentifier(watcher.parent_session, agent?.id);
        if (!related) continue;
        conversations.add(conversation);
        runs.push({...publicWatcher(watcher), conversation});
      }
    }
    const waitConversations = new Set([...conversations, root?.id, agent?.id].filter(Boolean));
    const waits = waitRecordsFor([...waitConversations]);
    const wait_summary = summarizeWaits(waits);
    if (!runs.length) {
      return {runs: [], notices: [], active: 0, waiting_host: null,
        waits, wait_summary,
        next_action: '当前没有已登记的待恢复轮次。'};
    }
    const primary = [...conversations][0];
    const waiting = runs.find(run => run.waiting_host)?.waiting_host ?? null;
    return {runs, active: runs.filter(run => run.active).length,
      waiting_host: waiting, channel: primary ? recoveryChannelView(primary) : null,
      notices: (recoveryNotices.get(primary) ?? []).slice(-5),
      waits, wait_summary,
      next_action: waiting ? `等待宿主恢复：${waiting.reason}` : '恢复监督由独立通知通道维护，不轮询数据库。'};
  }
  /** 只对本插件的无主作业事件作出反应；其他作业/其他插件的事件不碰。 */
  function ourJobLike(job) {
    if (!job) return false;
    return String(job.kind ?? '') === 'drama-pipeline'
      || /^短剧(工作流|监督)\s/.test(String(job.label ?? ''));
  }
  function subscribeJobEvents() {
    if (jobEventsDisposer) return;
    const jobs = jobsService();
    const events = jobs?.events;
    if (!events || typeof events.subscribe !== 'function') return;
    try {
      jobEventsDisposer = events.subscribe({owners: 'all'}, event => {
        try { onJobEvent(event); } catch (cause) {
          appendReceiptLog({step: 'job_event_handler_failed', operation: 'watch', source: 'plugin',
            reason_code: failureCode(cause, 'JOB_EVENT_FAILED')});
        }
      });
    } catch (cause) {
      appendReceiptLog({step: 'job_events_subscribe_failed', operation: 'watch', source: 'plugin',
        reason_code: failureCode(cause, 'JOB_EVENTS_UNAVAILABLE')});
    }
  }
  function onJobEvent(event) {
    if (!event || typeof event !== 'object') return;
    const trackedEarly = event.id ? supervisorJobs.get(event.id) : null;
    const hintedOwner = event.job?.owner ?? trackedEarly?.owner ?? trackedEarly?.jobOwner
      ?? trackedEarly?.root_session;
    const job = event.job ?? (event.id ? jobSnapshot(event.id, hintedOwner) : null);
    const id = job?.id ?? event.id;
    if (!id) return;
    if (event.type !== 'settled' && event.type !== 'removed') return;
    if (event.type === 'settled' || event.type === 'removed') pendingInternalKills.delete(id);
    const tracked = supervisorJobs.get(id);
    if (!tracked) return;
    const eventOwner = supervisorOwnerValue(job?.owner) ?? supervisorOwnerValue(tracked.owner)
      ?? supervisorOwnerValue(tracked.jobOwner) ?? null;
    const adopted = [...adoptedRuns.values()].find(entry => entry.jobId === id);
    const finish = async () => {
      if (adopted) {
        if (event.type === 'removed' && !adopted.settled) return; // settled 先到；removed 不重复记
        const watcher = watcherFor(tracked.run_id, tracked.conversation);
        const cause = event.cause ?? job?.settleCause ?? (event.type === 'removed' ? 'teardown' : 'producer');
        const manual = Boolean(watcher?.manual_stop && !watcher.manual_stop.cleared_at);
        const exit = cause === 'teardown' ? 'host_released'
          : cause === 'kill' ? (manual ? 'manual_stop' : 'plugin_reloaded')
            : 'job_completed';
        const finishedAt = Number.isFinite(job?.finishedAt) ? job.finishedAt : null;
        if (watcher && !adopted.settled) {
          adopted.settled = true;
          await recordSupervisorExit(watcher.run_id, {conversation: tracked.conversation,
            supervisorId: watcher.adopted_supervisor_id ?? watcher.restored_supervisor_id
              ?? watcher.supervisor_id ?? null,
            supervisorGeneration: watcher.supervisor_generation ?? null,
            jobId: id, jobOwner: eventOwner ?? watcher.supervisor_job_owner ?? null, exit,
            exitAt: finishedAt ? new Date(finishedAt).toISOString() : new Date().toISOString(),
            exitTimeKnown: Boolean(finishedAt), dispatcher: watcher.dispatcher,
            detail: job?.detail ?? null, reportWatch: false,
            reasonCode: cause === 'kill' && !manual ? 'PLUGIN_RELOADED' : exit}).catch(() => {});
        }
        adoptedRuns.delete(tracked.run_id);
        adopted.resolve?.({run_id: tracked.run_id, status: 'adopted_job_ended',
          supervisor_exit: exit, job_id: id});
        supervisorJobs.delete(id);
        return;
      }
      if (event.type === 'settled') {
        // 本实例启动的监督由 supervise 的 finally 记录退出；这里补一条作业层完成事实，并处理“槽已丢失”的异常。
        const watcher = watcherFor(tracked.run_id, tracked.conversation);
        const slot = supervisorSlots.get(tracked.run_id);
        if (watcher && (!slot || slot.settled) && watcher.supervisor_state === 'established'
          && !watcher.manual_stop) {
          const exit = event.cause === 'teardown' ? 'host_released'
            : event.cause === 'kill' ? 'plugin_reloaded' : 'job_completed';
          const finishedAt = Number.isFinite(job?.finishedAt) ? job.finishedAt : null;
          await recordSupervisorExit(watcher.run_id, {conversation: tracked.conversation,
            jobId: id, jobOwner: eventOwner ?? watcher.supervisor_job_owner ?? null, exit,
            exitAt: finishedAt ? new Date(finishedAt).toISOString() : new Date().toISOString(),
            exitTimeKnown: Boolean(finishedAt), dispatcher: watcher.dispatcher,
            detail: job?.detail ?? null, reportWatch: false}).catch(() => {});
        }
        if (supervisorJobs.get(id)?.kind !== 'workflow') supervisorJobs.delete(id);
      } else if (event.type === 'removed') {
        supervisorJobs.delete(id);
      }
    };
    void finish().catch(() => {});
  }
  /** 重载后核对旧无主作业：已建立的旧监督可接管继续；待恢复/不匹配/过期代次先停旧再重建。 */
  async function reconcileOrphanJobs() {
    if (orphanReconcileDone) return {skipped: true};
    orphanReconcileDone = true;
    subscribeJobEvents();
    await loadRecoveryState();
    const jobs = jobsService();
    if (!jobs || typeof jobs.start !== 'function') return {available: false};
    if (typeof jobs.list !== 'function') {
      appendReceiptLog({step: 'orphan_reconcile_unavailable', operation: 'watch', source: 'plugin',
        reason_code: 'JOB_LIST_UNAVAILABLE', result: 'cannot_verify'});
      return {available: false, reason: 'JOB_LIST_UNAVAILABLE'};
    }
    // 宿主 jobs.list(caller) 只回“无主作业 + 调用者自己的作业”；重载接管必须按监督记录里的
    // 实际归属逐个调用者查询（树根/调度者/原归属），只查一次无主列表会漏掉树根名下的旧作业。
    const ownerCallers = new Set();
    for (const [, map] of recoveryWatchers) {
      for (const watcher of map.values()) {
        for (const candidate of [watcher.supervisor_job_owner, watcher.job_owner, watcher.owner,
          watcher.root_session, watcher.dispatcher, watcher.conversation]) {
          const owner = supervisorOwnerValue(candidate);
          if (owner) ownerCallers.add(owner);
        }
      }
    }
    const jobsById = new Map();
    let listSucceeded = false;
    try {
      const listed = await jobs.list();
      listSucceeded = true;
      for (const job of (Array.isArray(listed) ? listed : [])) {
        if (job?.id) jobsById.set(job.id, job);
      }
    } catch (cause) {
      appendReceiptLog({step: 'orphan_reconcile_list_failed', operation: 'watch', source: 'plugin',
        reason_code: failureCode(cause, 'JOB_LIST_FAILED'), result: 'cannot_verify'});
    }
    for (const caller of ownerCallers) {
      try {
        const owned = await jobs.list(caller);
        listSucceeded = true;
        for (const job of (Array.isArray(owned) ? owned : [])) {
          if (!job?.id) continue;
          const previous = jobsById.get(job.id) ?? {};
          jobsById.set(job.id, {...previous, ...job,
            ...(job.owner === undefined && previous.owner !== undefined ? {owner: previous.owner} : {})});
        }
      } catch (cause) {
        appendReceiptLog({step: 'orphan_reconcile_owner_list_failed', operation: 'watch', source: 'plugin',
          owner: caller, reason_code: failureCode(cause, 'JOB_LIST_FAILED'), result: 'cannot_verify'});
      }
    }
    if (!listSucceeded) {
      appendReceiptLog({step: 'orphan_reconcile_unavailable', operation: 'watch', source: 'plugin',
        reason_code: 'JOB_LIST_FAILED', result: 'cannot_verify'});
      return {available: false, reason: 'JOB_LIST_FAILED'};
    }
    const all = [...jobsById.values()];
    const activeJobs = all.filter(job => job && ourJobLike(job) && jobIsActive(job));
    const activeIds = new Set(activeJobs.map(job => job.id));
    const changed = new Set();
    const now = new Date().toISOString();
    let adopted = 0;
    let stopped = 0;
    let missing = 0;
    const handledJobs = new Set();
    for (const [conversation, map] of recoveryWatchers) {
      for (const watcher of map.values()) {
        if (!recoveryRunActive(watcher) && watcher.supervisor_state !== 'established' && !watcher.adopted_after_reload) continue;
        const jid = watcher.supervisor_job_id ?? null;
        const job = jid ? activeJobs.find(item => item.id === jid) : null;
        if (job) {
          handledJobs.add(job.id);
          const canAdopt = recoveryRunActive(watcher)
            && ['established', 'restored'].includes(String(watcher.supervisor_state ?? ''))
            && !watcher.manual_stop && !watcher.supervisor_exit_reason
            && (watcher.adopted_after_reload || watcher.supervisor_established || watcher.established_at);
          if (canAdopt) {
            // 归属以宿主作业实际 owner 为准；旧记录没有归属时才回退到记录里的树根/调度者。
            const jobOwner = supervisorOwnerValue(job.owner)
              ?? supervisorOwnerValue(watcher.supervisor_job_owner)
              ?? supervisorOwnerValue(watcher.root_session)
              ?? supervisorOwnerValue(watcher.dispatcher) ?? null;
            const entry = {jobId: job.id, runId: watcher.run_id, conversation,
              dispatcher: watcher.dispatcher, owner: jobOwner, jobOwner,
              promise: null, resolve: null, settled: false};
            entry.promise = new Promise(resolve => { entry.resolve = resolve; });
            adoptedRuns.set(watcher.run_id, entry);
            // 重载后旧实例不在内存，但原监督身份必须保留在接管记录里，供退出留痕与旧回执核对。
            const previousSupervisorId = watcher.restored_supervisor_id
              ?? watcher.supervisor_id ?? null;
            supervisorJobs.set(job.id, {run_id: watcher.run_id, conversation,
              dispatcher: watcher.dispatcher ?? conversation,
              root_session: watcher.root_session ?? jobOwner,
              supervisor_id: previousSupervisorId,
              generation: watcher.supervisor_generation ?? null,
              started_at: new Date(job.startedAt ?? Date.now()).toISOString(),
              owner: jobOwner, jobOwner, host: jobOwner ? 'session' : 'unowned',
              adopted: true, kind: 'supervisor'});
            watcher.adopted_after_reload = true;
            watcher.adopted_supervisor_id = previousSupervisorId;
            watcher.supervisor_state = 'established';
            watcher.supervisor_job_id = job.id;
            watcher.supervisor_job_owner = jobOwner ?? 'unowned';
            watcher.root_session = watcher.root_session ?? jobOwner ?? null;
            watcher.waiting_host = null;
            watcher.updated_at = now;
            changed.add(conversation);
            adopted += 1;
            appendReceiptLog({run: watcher.run_id, step: 'old_job_adopted', operation: 'watch',
              source: 'plugin', supervisor_job_id: job.id, owner: jobOwner,
              owner_kind: supervisorOwnerKind(jobOwner), result: 'adopted',
              reason_code: 'PLUGIN_RELOAD_ADOPTED'});
          } else {
            pendingInternalKills.add(job.id);
            killSupervisorJob(job.id, `${RELOAD_STOP_REASON}:${watcher.run_id}`,
              supervisorOwnerValue(job.owner) ?? supervisorOwnerValue(watcher.supervisor_job_owner)
                ?? supervisorOwnerValue(watcher.root_session) ?? supervisorOwnerValue(watcher.dispatcher));
            stopped += 1;
            const previousGeneration = watcher.supervisor_generation ?? null;
            watcher.supervisor_job_owner = supervisorOwnerValue(job.owner)
              ?? supervisorOwnerValue(watcher.supervisor_job_owner) ?? null;
            watcher.supervisor_exit_reason = 'plugin_reloaded';
            watcher.supervisor_exited_at = now;
            watcher.supervisor_exit_time_known = true;
            watcher.supervisor_exits = [...(Array.isArray(watcher.supervisor_exits) ? watcher.supervisor_exits : []),
              {supervisor_id: watcher.supervisor_id ?? null, supervisor_generation: previousGeneration,
                job_id: job.id, at: now, time_known: true, exit: 'plugin_reloaded',
                reason_code: 'PLUGIN_RELOADED', detail: '插件重载后旧监督停止，准备重建'}].slice(-8);
            watcher.supervisor_state = 'pending';
            watcher.waiting_host = recoveryWaitEntry(conversation, watcher.run_id, 'SUPERVISOR_RELOADED',
              '插件重载：旧监督已停止，等待下一次可用入口重建监督；旧代次迟到不会被平台接受。',
              '等待负责人/树根/用户事件后继续；不轮询。');
            watcher.next_step = '插件重载：旧监督已停止，等待可用入口重建监督';
            watcher.next_step_owner = watcher.dispatcher ?? conversation;
            watcher.updated_at = now;
            changed.add(conversation);
            appendReceiptLog({run: watcher.run_id, step: 'old_job_stopped', operation: 'watch',
              source: 'plugin', supervisor_job_id: job.id, reason_code: 'PLUGIN_RELOADED',
              supervisor_generation: previousGeneration, result: 'stopped_before_rebuild'});
          }
        } else if (jid && !activeIds.has(jid) && !adoptedRuns.has(watcher.run_id)) {
          // 记录过作业但宿主里已找不到：DSH 重启/作业已结束；退出时间不可精确知道。
          const wasActive = recoveryRunActive(watcher);
          if (wasActive && ['established', 'restored', 'pending'].includes(String(watcher.supervisor_state ?? ''))) {
            const missingExit = watcher.manual_stop && !watcher.manual_stop.cleared_at
              ? 'manual_stop' : 'job_missing';
            watcher.supervisor_state = 'exited';
            watcher.supervisor_exit_reason = missingExit;
            watcher.supervisor_exited_at = watcher.supervisor_exited_at ?? now;
            watcher.supervisor_exit_time_known = false;
            watcher.supervisor_job_id = null;
            watcher.supervisor_exits = [...(Array.isArray(watcher.supervisor_exits) ? watcher.supervisor_exits : []),
              {supervisor_id: watcher.supervisor_id ?? null,
                supervisor_generation: watcher.supervisor_generation ?? null,
                job_id: jid, at: now, time_known: false, exit: missingExit,
                reason_code: 'JOB_MISSING', detail: '重载后未找到旧作业'}].slice(-8);
            if (missingExit === 'manual_stop') {
              watcher.waiting_host = null;
              watcher.next_step = '旧监督作业已不在，且此前为手动停止；不会自动重建，需明确恢复事件';
            } else {
              watcher.waiting_host = recoveryWaitEntry(conversation, watcher.run_id, 'SUPERVISOR_JOB_MISSING',
                '插件重载后未找到旧后台监督作业（宿主重启或作业已结束，退出时间未知）；平台待办保留，等待下一次事件重建监督',
                '等待负责人/树根/用户事件；不轮询、不重复领取。');
              watcher.next_step = '旧监督作业已不在（退出时间未知）；等待下一次宿主事件重建监督';
            }
            watcher.next_step_owner = watcher.dispatcher ?? conversation;
            watcher.updated_at = now;
            changed.add(conversation);
            missing += 1;
            appendReceiptLog({run: watcher.run_id, step: 'old_job_missing', operation: 'watch',
              source: 'plugin', supervisor_job_id: jid, reason_code: 'JOB_MISSING',
              result: 'exit_time_unknown'});
          }
        }
      }
    }
    for (const job of activeJobs) {
      if (supervisorJobs.has(job.id) || handledJobs.has(job.id)) continue;
      pendingInternalKills.add(job.id);
      killSupervisorJob(job.id, `${RELOAD_STOP_REASON}:orphan`, supervisorOwnerValue(job.owner));
      stopped += 1;
      appendReceiptLog({step: 'orphan_job_stopped', operation: 'watch', source: 'plugin',
        supervisor_job_id: job.id, reason_code: 'PLUGIN_RELOADED_ORPHAN',
        result: 'stopped_unmatched'});
    }
    for (const conversation of changed) await persistRecoveryState(conversation).catch(() => {});
    appendReceiptLog({step: 'orphan_reconcile', operation: 'watch', source: 'plugin',
      result: adopted ? 'adopted' : stopped ? 'stopped' : missing ? 'missing' : 'clean',
      orphan_adopted: adopted, orphan_stopped: stopped, old_job_missing: missing,
      active_plugin_jobs: activeJobs.length});
    return {available: true, adopted, stopped, missing, active_jobs: activeJobs.length};
  }

  /** 树根/负责人/作者/接管者任一真实会话上线，都能匹配到对应轮次；子轮次若父轮次仍活跃则交由父监督跟进。 */
  function watcherMatchesAgent(watcher, conversation, agent, root) {
    const ids = [agent?.id, root?.id].filter(Boolean);
    if (!ids.length) return false;
    const fields = [conversation, watcher.conversation, watcher.dispatcher,
      watcher.responsible?.dispatcher, watcher.parent_session, watcher.root_session];
    return fields.some(value => value && ids.some(id => sameIdentifier(value, id)));
  }
  function activeParentWatcherFor(conversation, watcher) {
    if (!watcher?.parent_run_id) return null;
    const parent = recoveryWatchers.get(conversation)?.get(watcher.parent_run_id)
      ?? [...recoveryWatchers.values()].map(map => map.get(watcher.parent_run_id)).find(Boolean);
    return parent && recoveryRunActive(parent) ? parent : null;
  }
  async function resumeRecoveryForAgent(agent, {trigger = 'event', runId, scheduledAt} = {}) {
    await loadRecoveryState();
    if (!agent?.id) return;
    const runtime = ctx.get('subagents');
    let root = agent;
    try { root = runtime?.rootOf?.(agent) ?? agent; } catch { root = agent; }
    const conversations = new Set();
    for (const [conversation, map] of recoveryWatchers) {
      for (const watcher of map.values()) {
        if (!recoveryRunActive(watcher)) continue;
        // 收稿只核对本次任务所属轮次，不能把其他仍在运行的轮次一并唤醒（避免跨轮次重复恢复/派工）。
        if (runId && !sameIdentifier(watcher.run_id, runId)
          && !sameIdentifier(watcher.run_code, runId)) continue;
        // 收稿时若本轮的监督仍在运行，由原监督继续观察事件即可；不要让收稿触发第二条监督或重放暂存。
        if (trigger === 'formal_receipt' && watcher.status !== 'paused') {
          const slot = supervisorSlots.get(watcher.run_id);
          if (slot && !slot.settled) continue;
        }
        if (!watcherMatchesAgent(watcher, conversation, agent, root)) continue;
        // 树根重开时，子轮次由其仍活跃的父轮次监督续接；父轮次已结束时才单独恢复子轮次。
        if (activeParentWatcherFor(conversation, watcher)) continue;
        conversations.add(conversation);
      }
    }
    for (const conversation of conversations) {
      if (sameIdentifier(conversation, root?.id) || sameIdentifier(conversation, agent.id)) {
        recoveryHints.set(conversation, agent);
      }
      const active = [...(recoveryWatchers.get(conversation)?.values() ?? [])]
        .filter(watcher => recoveryRunActive(watcher) && !activeParentWatcherFor(conversation, watcher)
          && (!runId || sameIdentifier(watcher.run_id, runId) || sameIdentifier(watcher.run_code, runId))
          && watcherMatchesAgent(watcher, conversation, agent, root));
      if (!active.length) continue;
      void openRecoveryChannel(conversation, {trigger});
      for (const watcher of active) {
        const dispatcher = watcher.dispatcher ?? conversation;
        const context = recoveryDispatchContextFor(conversation, dispatcher, agent, watcher);
        const parentHint = context.actor ?? agent;
        if (context.rootId && !watcher.root_session) watcher.root_session = context.rootId;
        if (parentHint) recoveryHints.set(conversation, parentHint);
        await reconcileRun(conversation, watcher.run_id, {trigger, dispatcher, parentHint, scheduledAt});
      }
    }
  }
  function scheduleRecoveryForAgent(agent, {trigger = 'event', runId} = {}) {
    const scheduled = {at: Date.now()};
    const run = async () => {
      await ensureRecoveryLoaded();
      const hasActive = [...recoveryWatchers.values()].some(map =>
        [...map.values()].some(watcher => recoveryRunActive(watcher)
          && (!runId || sameIdentifier(watcher.run_id, runId)
            || sameIdentifier(watcher.run_code, runId))));
      if (!hasActive) return;
      await resumeRecoveryForAgent(agent, {trigger, runId, scheduledAt: scheduled.at});
    };
    const key = `${trigger}:${agent?.id ?? ''}:${runId ?? ''}`;
    if (recoveryDebounces.has(key)) {
      recoveryDebounces.get(key).at = scheduled.at;
      return;
    }
    setTimeout(() => {
      recoveryDebounces.delete(key);
      void run().catch(cause => appendReceiptLog({step: 'recovery_resume_failed', operation: 'recovery',
        source: 'event', recovery_trigger: trigger, reason_code: failureCode(cause, 'RECOVERY_RESUME_FAILED')}));
    }, trigger === 'startup' ? 0 : 120);
    recoveryDebounces.set(key, scheduled);
  }
  async function ensureRecoveryLoaded() {
    await loadRecoveryState();
  }
  async function resumeRecoveryFromDisk() {
    await loadRecoveryState();
    if (!recoveryLoaded) return;
    // 重载后先核对旧无主作业：能接管的由旧监督继续，不能接管的先停旧代次再重建，避免双监督。
    await reconcileOrphanJobs().catch(cause => {
      appendReceiptLog({step: 'orphan_reconcile_failed', operation: 'watch', source: 'plugin',
        reason_code: failureCode(cause, 'ORPHAN_RECONCILE_FAILED')});
    });
    for (const [conversation, map] of recoveryWatchers) {
      const activeWatchers = [...map.values()].filter(watcher => recoveryRunActive(watcher)
        && !activeParentWatcherFor(conversation, watcher));
      if (!activeWatchers.length) continue;
      const live = liveAgent(conversation);
      // 只续接当前宿主确实能执行或能调度的轮次；树根重开也算可用入口（由树根唤醒负责人或兜底发送）。
      const ready = [];
      for (const watcher of activeWatchers) {
        const dispatcher = watcher.dispatcher ?? conversation;
        const context = recoveryDispatchContextFor(conversation, dispatcher, null, watcher);
        if (context.actor) {
          ready.push({watcher, dispatcher, context});
        } else {
          registerWaitingHost(conversation, watcher, watcher.run_id, 'HOST_SESSION_NOT_READY',
            '轮次可继续，但负责人、树根与调度会话都未就绪；等待宿主下一次可用事件后继续，不轮询。');
        }
      }
      if (!ready.length) continue;
      if (live) recoveryHints.set(conversation, live);
      void openRecoveryChannel(conversation, {trigger: 'startup'});
      for (const {watcher, dispatcher, context} of ready) {
        if (context.rootId && !watcher.root_session) watcher.root_session = context.rootId;
        if (context.actor) recoveryHints.set(conversation, context.actor);
        await reconcileRun(conversation, watcher.run_id,
          {trigger: 'startup', dispatcher, parentHint: context.actor}).catch(() => {});
      }
    }
  }

  async function continueVideoPrompts(scope, storyboard, review, execution) {
    const segments = new Set((review.documents?.keyframes ?? []).map(frame => frame.segment_id));
    return Promise.all([...segments].map(async segmentId => {
      const reviews = (review.review_runs ?? [review]).filter(item =>
        item.documents?.keyframes?.some(frame => frame.segment_id === segmentId));
      const source = reviews.length <= 1 ? (reviews[0]?.run_id ?? review.run_id) :
        createHash('sha256').update(JSON.stringify(reviews.map(item => item.run_id).sort())).digest('hex');
      const prompt = await runWorkflow({...scope, stage: 'video_prompt', segment_id: segmentId,
        storyboard_document_id: storyboard}, execution, `${source}:video:${segmentId}`);
      return {...prompt, stage: 'video_prompt', segment_id: segmentId};
    }));
  }

  async function reviewImageBatch(scope, storyboard, generation, id, execution) {
    const review = await runWorkflow({...scope, stage: 'image_review', storyboard_document_id: storyboard,
      image_preparation_run_id: id}, execution, `${id}:image_review`);
    if (!generation.reused_keyframes?.length) return review;
    const frames = [...(review.documents?.keyframes ?? []), ...generation.reused_keyframes];
    return {...review, run_id: review.run_id ?? id, documents: {...review.documents,
      keyframes: [...new Map(frames.map(frame => [frame.id, frame])).values()]}};
  }

  async function runThrough(args, execution, firstRequest, initial) {
    const workflow = await query('get_workflow', {}, execution);
    const result = [];
    let current = initial ?? await runWorkflow({...args, wait_for_images: true}, execution, firstRequest);
    result.push(current);
    const scope = {project_id: current.project_id ?? args.project_id, episode_id: current.episode_id ?? args.episode_id,
      workflow_profile_id: args.workflow_profile_id};
    if (current.stage === 'image' && current.status === 'waiting' &&
        (current.reviewable?.length || current.reused_keyframes?.length)) {
      const storyboard = current.adopted?.document_id ?? args.storyboard_document_id;
      const review = await reviewImageBatch(scope, storyboard, current, current.run_id, execution);
      const prompts = await continueVideoPrompts(scope, storyboard, review, execution);
      return {...current, review, steps: [...result, review, ...prompts]};
    }
    if (current.stage === 'image_review' && current.status === 'paused' && current.documents?.keyframes?.length) {
      const ready = await continueVideoPrompts(scope, current.adopted?.document_id ?? args.storyboard_document_id, current, execution);
      return {...current, steps: [...result, ...ready]};
    }
    while (['released', 'ready'].includes(current.status)) {
      if (current.serial || current.documents?.world?.historical || !workflow.chain?.includes(current.stage)) break;
      const next = workflow.chain[workflow.chain.indexOf(current.stage) + 1];
      if (!next) break;
      const id = current.run_id ?? args.image_preparation_run_id;
      const documents = current.documents ?? {};
      const storyboard = documents.storyboard?.id ?? current.adopted?.document_id ?? args.storyboard_document_id;
      const step = {
        director: {stage: 'director', script_document_id: documents.script?.id, revision: documents.script?.revision},
        world: {stage: 'world', director_document_id: documents.director_design?.id,
          revision: documents.director_design?.revision},
        // 继续进入转分镜也显式带阶段；导演稿编号与修订只用于核对采用版本，可由平台按放行记录校验。
        storyboard: {stage: 'storyboard',
          ...(documents.director_design?.id ? {director_document_id: documents.director_design.id} : {}),
          ...(documents.director_design?.revision !== undefined
            ? {revision: documents.director_design.revision} : {})},
        image_plan: {stage: 'image_plan', storyboard_document_id: storyboard},
        image_prepare: {stage: 'image_prepare', storyboard_document_id: storyboard, image_plan_document_id: documents.image_plan?.id,
          segment_id: args.segment_id},
        image: {stage: 'image', image_preparation_run_id: id, wait_for_images: true},
        image_review: {stage: 'image_review', storyboard_document_id: storyboard, image_preparation_run_id: id},
      }[next];
      if (next === 'keyframe_confirm') {
        const prompts = await continueVideoPrompts(scope, storyboard, current, execution);
        const missing = [...(documents.waiting ?? []), ...prompts.flatMap(item => item.missing ?? [])];
        if (!prompts.length && !missing.length) missing.push('没有已自检放行的关键帧');
        return {status: !missing.length && prompts.every(item => item.status === 'released') ? 'released' : 'waiting',
          stage: 'image_review', run_id: id, steps: [...result, ...prompts], ...(missing.length ? {missing} : {})};
      }
      if (!step) break;
      if (next === 'image') {
        const generation = await runWorkflow({...scope, ...step}, execution, `${id}:image`);
        result.push(generation);
        const partial = generation.status === 'waiting';
        if (generation.status !== 'ready' && (!partial || !generation.reviewable?.length && !generation.reused_keyframes?.length)) {
          return {...generation, run_id: id, steps: result};
        }
        current = await reviewImageBatch(scope, storyboard, generation, id, execution);
        if (partial || current.status === 'paused') {
          const prompts = await continueVideoPrompts(scope, storyboard, current, execution);
          if (partial) return {...generation, run_id: id, review: current, steps: [...result, current, ...prompts]};
          return {...current, steps: [...result, current, ...prompts]};
        }
      } else {
        current = await runWorkflow({...scope, ...step}, execution, `${id ?? firstRequest}:${next}`);
      }
      result.push(current);
    }
    return {...current, steps: result};
  }

  /**
   * 读取分镜台提交的意见（返修意见）：与 MCP 的 repair_opinions 动作共用同一个后端意见服务，
   * 只读、可并发；返回同一意见编号、目标、原文、版本、状态与分页。查询失败/无权限直接报错，
   * 不返回空列表冒充“没有意见”，也不以“问题反馈”替代。
   */
  async function queryRepairOpinions(args, execution) {
    const input = args && typeof args === 'object' ? args : {};
    const text = value => (typeof value === 'string' ? value.trim() : '');
    // 文本类筛选原样去空格传递；镜头号既可能是数字也可能是带字母的镜头编号，按文本传，不丢非数字值。
    const scalarText = value => (typeof value === 'string' ? value.trim()
      : typeof value === 'number' && Number.isFinite(value) ? String(value) : '');
    const payload = {};
    for (const key of ['project_id', 'episode_id', 'opinion_id', 'opinion_code',
      'request_id', 'segment_id', 'keyframe_id', 'reference_asset_id', 'plan_key',
      'image_no', 'shot']) {
      const value = scalarText(input[key]);
      if (value) payload[key] = value;
    }
    // 帧序/分页只接受整数；给了非法值就明确报错，不静默忽略导致查询范围被放宽。
    for (const key of ['frame', 'limit', 'offset']) {
      const raw = input[key];
      if (raw === undefined || raw === null || raw === '') continue;
      const value = Number(raw);
      if (!Number.isFinite(value) || !Number.isInteger(value)
        || (key === 'frame' && value < 1) || (key === 'limit' && (value < 1 || value > 500))
        || (key === 'offset' && value < 0)) {
        throw new Error(`读取分镜台意见的参数 ${key} 须为整数${key === 'frame' ? '且不小于 1' : key === 'limit' ? '且在 1 到 500 之间' : '且不小于 0'}；本次未发起查询。`);
      }
      payload[key] = value;
    }
    if (input.target_type !== undefined && input.target_type !== null && input.target_type !== '') {
      const target = text(input.target_type);
      if (target) payload.target_type = target;
    }
    if (Array.isArray(input.status)) {
      const values = input.status.map(item => text(item)).filter(Boolean);
      if (values.length) payload.status = values;
    } else if (text(input.status)) {
      payload.status = text(input.status);
    }
    // 至少要有项目、集或意见编号之一；只给镜头/段/图位时无法确定范围，不发起无范围扫描。
    if (!payload.project_id && !payload.episode_id && !payload.opinion_id && !payload.opinion_code) {
      throw new Error('读取分镜台意见须至少提供项目编号（project_id）、集编号（episode_id）或意见编号（opinion_id / opinion_code）之一；'
        + '请先确认当前项目或用户给出的意见编号，再查询，不要凭“问题反馈”推断意见是否已保存。');
    }
    payload.limit = Math.min(500, Math.max(1, Number.isFinite(Number(payload.limit)) ? Math.floor(Number(payload.limit)) : 100));
    payload.offset = Math.max(0, Number.isFinite(Number(payload.offset)) ? Math.floor(Number(payload.offset)) : 0);
    const signal = execution?.signal ?? new AbortController().signal;
    let data;
    try {
      data = await request('repair-opinions/query', payload, signal);
    } catch (cause) {
      const code = cause?.code ?? '';
      const message = String(cause?.message ?? cause ?? '').slice(0, 300);
      if (['FORBIDDEN', 'PERMISSION_DENIED', 'NOT_AUTHORIZED', 'SCOPE_MISMATCH', 'AUTHORIZATION_EXPIRED']
        .includes(code) || /无权限|未授权|权限不足|not authorized|forbidden|permission/i.test(message)) {
        const denied = new Error(`无权限读取分镜台意见：${message}；请使用有权限的账号，或让项目负责人授权后重试。`
          + '本次没有返回意见列表，不能据此判断没有意见。');
        denied.code = code || 'NOT_AUTHORIZED';
        throw denied;
      }
      const failed = new Error(`读取分镜台意见失败：${message}；这不代表没有意见，也不代表提交未成功。`
        + '请确认本机短剧平台已启动、查询范围正确后重试；权限不足与查询失败分别处理，不要用“问题反馈”替代分镜台意见。');
      failed.code = code || 'REPAIR_OPINIONS_QUERY_FAILED';
      throw failed;
    }
    const result = data && typeof data === 'object' ? data : {};
    const items = Array.isArray(result.items) ? result.items : [];
    const count = Number.isFinite(Number(result.count)) ? Number(result.count) : items.length;
    const total = Number.isFinite(Number(result.total)) ? Number(result.total) : count;
    const hasMore = result.has_more ?? (total > payload.offset + items.length);
    const scopeText = result.scope ?? '';
    const scopeDescription = typeof scopeText === 'string' ? scopeText
      : (scopeText && typeof scopeText === 'object' ? JSON.stringify(scopeText) : '');
    return {...result, items, count, total, limit: result.limit ?? payload.limit,
      offset: result.offset ?? payload.offset, has_more: Boolean(hasMore),
      read_entry: '分镜台提交的意见（返修意见）',
      query: payload,
      ...(count ? {} : {empty_result: true, empty_reason: '未命中：按本次项目、范围与筛选条件没有找到意见；'
        + '未命中不等于没有提交成功或没有意见，请核对项目、集、对象与筛选条件后再查。'}),
      next_action: result.next_action ?? (count
        ? (hasMore ? `当前返回 ${items.length} 条，共 ${total} 条；还有更多，请调整 offset 或缩小范围后继续读取。`
          : '可按意见编号查看原文、目标与版本；处理前先核对当前生效版本与状态。')
        : `未命中：已按 ${scopeDescription || '本次范围'} 查询；请核对项目、集、对象、图位与状态筛选；`
          + '未命中不等于没有提交成功，权限不足或查询失败也不会返回空列表。')};
  }

  registerTool({
    name: 'woai_query_repair_opinions',
    description: '只读查询分镜台提交的意见（返修意见）：按项目、集、意见编号、段、镜头、图位、图片需求、'
      + '图片版本/关键帧、参考素材或处理状态筛选，返回同一意见编号、提交对象与位置、原文、用户看到的版本、'
      + '当前生效版本、处理状态、历史执行人与分页。返修 Skill/Agent 读取用户说的“分镜台提交的意见”时用本工具'
      + '或 MCP 的 repair_opinions；仅查询“问题反馈”不能推断分镜台意见是否已保存。无结果时说明实际查询范围与'
      + '筛选条件，区分未命中、无权限与查询失败；权限不足或服务不可用会直接报错，不返回空列表。',
    parameters: {type: 'object', additionalProperties: false, properties: {
      project_id: {type: 'string', description: '短剧项目编号；跨集查询时必填（或给意见编号）'},
      episode_id: {type: 'string', description: '集编号；未给集数时按项目跨各集查询'},
      opinion_id: {type: 'string', description: '意见编号（稳定编号，如 OP-000001 或内部编号）；已知编号可直接定位'},
      opinion_code: {type: 'string', description: '意见短编号（与 opinion_id 二选一）'},
      status: {oneOf: [{type: 'string'}, {type: 'array', items: {type: 'string'}}],
        description: '处理状态：待处理/open/pending、待返修/rework、已处理/resolved；不填时返回全部状态，能找到刚提交的意见'},
      target_type: {type: 'string', enum: ['shot', 'plan', 'request', 'keyframe', 'reference'],
        description: '意见对象类型：镜头、规划条目、图片需求、关键帧或参考素材'},
      request_id: {type: 'string', description: '图片需求编号'},
      image_no: {type: 'integer', minimum: 1, description: '图位序号'},
      segment_id: {type: 'string', description: '分镜段编号'},
      shot: {oneOf: [{type: 'string'}, {type: 'integer'}], description: '镜头编号或镜号'},
      frame: {oneOf: [{type: 'string'}, {type: 'integer'}], description: '关键帧/画面编号'},
      keyframe_id: {type: 'string', description: '关键帧编号'},
      reference_asset_id: {type: 'string', description: '参考素材编号'},
      plan_key: {type: 'string', description: '规划条目键'},
      limit: {type: 'integer', minimum: 1, maximum: 500, description: '每页条数，默认 100，最大 500'},
      offset: {type: 'integer', minimum: 0, description: '偏移量，默认 0'},
    }},
    output,
    timeoutMs: 15000,
    isConcurrencySafe: () => true,
    execute(args, execution) {
      return queryRepairOpinions(args, execution);
    },
  });

  registerTool({
    name: orphanRecoveryToolName,
    description: '主动接管孤儿轮次的专用工具：负责人编号填错、换人后旧负责人不存在或失联时，由最外层原派工主会话本人调用，不要转给子代理，不要改用普通 takeover、overview 或 transfer。只读预览只需原轮次短码或长码，已知项目或原因可以附上。正式接管必须填写已核对的项目、轮次及原因。不填 confirm 或填 false 只预览，不修改归属；收到 orphan_ready 且用户明确确认后才填 confirm=true 正式接管。只在核实原调度资格、当前负责人确实不存在且无有效监督后换人，保留原轮次、正式回执和人工暂停。',
    parameters: {type: 'object', additionalProperties: false, required: ['run_id'], properties: {
      project_id: {type: 'string', minLength: 1, description: '正式接管必填：用预览核对的项目编号或项目短码'},
      run_id: {type: 'string', description: '原轮次六位短码或长编号，不是任务编号'},
      reason: {type: 'string', minLength: 1, description: '正式接管必填：用户确认换人的原因，例如原负责人编号错绑'},
      confirm: {type: 'boolean', description: '不填或 false：只读预览；仅用户明确确认正式接管后填 true'},
    }},
    output,
    timeoutMs: 45000,
    isConcurrencySafe(args) { return args?.confirm !== true; },
    async execute(args, execution) {
      return runWorkflow({action: 'recover_orphan', project_id: args.project_id, run_id: args.run_id,
        reason: args.reason, preview_only: args.confirm !== true},
      execution, String(execution.rootCallId ?? randomUUID()));
    },
  });

  registerTool({
    name: 'woai_run_director_workflow',
    description: '从采用的资料开工短剧制作环节，或在原对话恢复。开工和续跑在平台受理后立即返回已开始项与等待原因，后台继续收稿和推进；可用 overview 查看运行一览，用 preview 先看起点、口径和缺项。连写请明确剧本、下游各到第几集，只写剧本时下游填 0。可叫停或重跑，先预览影响，再按确认结果操作。错绑或失联负责人的孤儿轮次用专用 woai_recover_orphaned_run（默认只读；最外层原派工主会话本人执行，不转子代理）；常规同树更换调度或确认有授权的交接才用 takeover，不能拿普通 takeover 当主动接管预览。创作任务接手或改派用 reassign、整轮独立审核调度交接用 transfer（不是换单个审核员）、仅审核结论纠正用 correct、缺料等待用 need_material，均按轮次编号操作。已分配不代表开工：原任务未领取且没有监督时，当前负责人只传 run_id 恢复原轮次，不填 action；明确恢复中断项再带 task_id。候选稿查询用 candidates、明确选择用 confirm_candidate；宿主无法解析真实会话的待确认改派由目标会话用 confirm_reassign 确认；恢复状态用 recovery 查看。后台作业结束不代表业务完成；若返回“后台监督暂未建立”或等待宿主，不要用长等待代替推进：先用 recovery 看回执、任务、成员、监督与下一步，只有明确的作者正在运行时才建议短等；未确认通知送达前，不承诺“结束后会收到通知”。开工和续跑沿用当前对话选定的服务商、模型和思考强度；只有用户明确给出 model_provider、model_name、reasoning_effort、model_scope 才切换，普通“继续”不算授权，切换前可先用 woai_list_drama_models 刷新清单。',
    parameters: {type: 'object', additionalProperties: false, properties: {
      project_id: {type: 'string'}, episode_id: {type: 'string'}, script_document_id: {type: 'string'},
      director_document_id: {type: 'string', description: '物理世界整理采用的导演稿编号'},
      action: {type: 'string', enum: ['overview', 'preview', 'set_serial_plan', 'abandon_run', 'rerun_stage',
        'knowledge', 'takeover', 'recover_orphan', 'transfer', 'reassign', 'correct', 'need_material',
        'candidates', 'delivery_candidates', 'confirm_candidate', 'confirm_delivery_candidate',
        'confirm_reassign', 'recovery']},
      knowledge: {type: 'object', description:'主 Agent 按知识中心使用 Skill 查询或维护指定项目，仅填写知识中心动作与参数'},
      script_target: {type: 'integer', minimum: 1}, downstream_target: {type: 'integer', minimum: 0},
      stop: {type: 'boolean'}, episode_no: {type: 'integer', minimum: 1}, preview_only: {type: 'boolean'},
      reason: {type: 'string'}, downstream: {type: 'string', enum: ['wait_new','keep_old']},
      model_provider: {type: 'string', description: '用户明确选定的服务商；切换模型时与模型、思考强度、生效范围一起填'},
      model_name: {type: 'string', description: '用户明确选定的模型名称'},
      reasoning_effort: {type: 'string',
        description: '用户明确选定的思考强度：auto（自动）、off（关闭）或该模型支持的等级'},
      model_scope: {type: 'string',
        description: '本次用户授权的生效范围，例如 run（仅本次轮次）或 project（本项目后续任务）'},
      adopted_revision: {type: 'integer', minimum: 1},
      stage: {type: 'string', enum: ['script', 'director', 'world', 'storyboard', 'image_plan', 'image_prepare',
        'image', 'image_review', 'video_prompt', 'adopted_review',
        '写剧本', '导演设计', '物理世界整理', '世界整理', '转分镜', '素材规划', '生图备图',
        '图片生成', '图片审核', '写提示词', '采用审核']},
      review_request_id: {type: 'string', description: '短剧平台提交审核返回的交接编号'},
      author_session_id: {type: 'string', description: '当前主对话下实际创作该稿件的原子会话编号'},
      dispatcher: {type: 'string', description: '接管或独立审核交接的接手人身份；普通调用由插件自动取宿主实际会话'},
      handover_id: {type: 'string', description: '指定接手会话本人用 action=takeover 确认本轮待接管授权，填写转交或管理员恢复返回的完整授权号。确认前原负责人不变'},
      recover_orphan: {type: 'boolean', description: '兼容旧的 takeover + recover_orphan 写法；主动接回错绑或失联轮次优先用 woai_recover_orphaned_run，或 action=recover_orphan（不得混用 handover_id，默认只读预览）'},
      source_document_id: {type: 'string'}, start: {type: 'integer', minimum: 1}, end: {type: 'integer', minimum: 1},
      storyboard_document_id: {type: 'string'}, image_plan_document_id: {type: 'string'},
      image_preparation_run_id: {type: 'string'}, image_request_id: {type: 'string'},
      workflow_profile_id: {type: 'string'}, segment_id: {type: 'string'},
      task_id: {type: 'string', description: '改派、候选查询/确认、审核纠正或缺料等待对应的任务编号。明确恢复中断任务时与 run_id 一起传，不填 action；不传此项不重置任务重试次数。'},
      reassign_to: {type: 'string', description: 'reassign 改派未收稿的创作任务，填写接手人的真实会话编号或显示名；仅在未指定接手人、显示名及待确认时才由调度者本人接手。显示名须由宿主核实或转待确认，不能直接作为授权身份'},
      reassign_display_name: {type: 'string', description: '改派目标的显示名称，只用于称呼与待确认匹配，不能作为领取或授权身份'},
      confirm_required: {type: 'boolean', description: '仅填 reassign_display_name 时必须为 true，等目标会话本人确认后才切换旧责任人'},
      expected_writer_generation: {type: 'integer', minimum: 0, description: '改派前核对的当前作者代次'},
      pending_id: {type: 'string', description: 'confirm_reassign 确认的待确认改派编号'},
      candidate_code: {type: 'string', description: 'confirm_candidate 要确认的候选短码'},
      candidate_set_version: {oneOf: [{type: 'string'}, {type: 'number'}],
        description: '确认候选时核对的候选集合版本，必须与查询到的当前版本一致'},
      acknowledge_unavailable: {type: 'boolean',
        description: '本地正文已取不回时，明确确认按候选编号选择；平台只记录确认，不校验正文'},
      expected_sequence: {type: 'integer', minimum: 0},
      expected_revision: {type: 'integer', minimum: 1, description: '独立审核交接时核对的稿件修订'},
      expected_receipt_id: {type: 'string', description: '旧回执纠正时核对的回执编号'},
      invalid_kind: {type: 'string', enum: ['placeholder', 'trial', 'missing_material'],
        description: '旧回执的无效类型：占位、试交或因缺料无法判断'},
      invalid_scope: {oneOf: [{type: 'object', additionalProperties: true},
        {type: 'string', enum: ['whole']}], description: '旧回执失效范围，整份用 whole 或 {clauses:[...]}'},
      correction_id: {type: 'string', description: '纠正后补交使用的纠正编号'},
      missing: {type: 'array', items: {type: 'string'}, description: '缺料等待时缺少的资料'},
      clauses: {type: 'array', items: {type: 'string'}, description: '缺料等待时受影响的条款'},
      delegate_capable: {type: 'boolean', description: '兼容字段；实际派工资格由插件核对宿主，不接受参数自报'},
      requested_by: {type: 'string', description: '兼容字段；必须与当前实际宿主会话一致，通常省略'},
      revision: {type: 'integer', minimum: 1, description: '本次采用的导演稿或剧本的修订'},
      write_granularity: {type: 'string', enum: ['per_scene', 'whole_episode'],
                          description: '本次转分镜写作：per_scene 逐场（默认）或 whole_episode 整集一次'},
      review_granularity: {type: 'string', enum: ['per_segment', 'full'],
                           description: '本次审核：per_segment 按规则分段（默认）或 full 整份一次'},
      run_id: {type: 'string'}, through: {type: 'boolean', description: '沿平台配置继续后续工序'},
      recover_only: {type: 'boolean',
        description: '只恢复当前节点、放行即停：交稿后不连带启动分镜等后续工序，不重新审核已完成项'},
    }},
    output,
    timeoutMs: 1800000,
    // 已具备并发保护的派工动作允许同一条消息里并行发起；改计划、废弃、重跑、知识写入与图片等待按顺序执行。
    isConcurrencySafe(args) {
      if (!args || typeof args !== 'object') return false;
      if (args.action === 'recover_orphan') return args.preview_only !== false;
      if (['abandon_run', 'rerun_stage', 'set_serial_plan', 'takeover', 'transfer', 'reassign', 'correct',
        'need_material', 'confirm_candidate', 'confirm_delivery_candidate', 'confirm_reassign'].includes(args.action)) return false;
      // 知识中心查询只读可并行；知识写入会被多个对话共享，不能声明为可并行。
      if (args.action === 'knowledge') return !String(args.knowledge?.action ?? '').startsWith('kb_');
      if (['preview', 'overview', 'candidates', 'delivery_candidates', 'recovery'].includes(args.action)) return true;
      if (args.stage === 'image' && !args.run_id) return false;
      return true;
    },
    async execute(input, execution) {
      const id = String(execution.rootCallId ?? randomUUID());
      // 阶段名兼容：中文阶段名与内部标识都接受，统一成内部标识后再透传给平台。
      const args = input && typeof input === 'object' && input.stage !== undefined
        ? {...input, stage: normalizeStage(input.stage)} : input;
      if (args.action) return runWorkflow(args, execution, id);
      if (args.stage === 'world' && !args.director_document_id) throw new Error('请选择本集采用导演稿');
      // 显式阶段原样透传：预览、正式开工和自动接续使用同一个阶段字段，插件不推断、不清空。
      // 旧客户端只传导演稿时不补造阶段，而是先按预览取实际阶段、补全后再正式开工一次。
      if (!args.stage && args.director_document_id && !args.run_id && !args.through && !args.recover_only) {
        return startLegacyStage(args, execution, id);
      }
      if (args.stage === 'adopted_review' && !args.run_id) {
        const subagents = ctx.get('subagents');
        const parent = execution.agent && subagents?.rootOf(execution.agent);
        if (!parent || !args.review_request_id || !args.author_session_id ||
            !(await subagents.listDescendants(parent.id, execution.signal)).some(agent => agent.id === args.author_session_id)) {
          throw new Error('请在原主对话提供审核交接编号和实际创作该稿的原子会话');
        }
        return dispatchWorkflow(args, execution, id);
      }
      return dispatchWorkflow(args, execution, id);
    },
  });

  registerTool({
    name: 'woai_read_drama_material',
    description: '按任务资料编号补领采用版本的规则、Skill、文稿、原文行段、白模或实际图片。',
    parameters: {type: 'object', additionalProperties: false, required: ['material_id'], properties: {
      knowledge: {type: 'object', description: '用知识中心使用 Skill 的资料编号查询当前项目，传知识中心的查询动作和条件'},
      material_id: {type: 'string'}, start: {type: 'integer', minimum: 1}, end: {type: 'integer', minimum: 1},
      file: {type: 'string'},
      camera: {type: 'object', additionalProperties: false, required: ['position', 'target'], properties: {
        position: {type: 'array', minItems: 3, maxItems: 3, items: {type: 'number'}},
        target: {type: 'array', minItems: 3, maxItems: 3, items: {type: 'number'}},
        fov: {type: 'number', minimum: 10, maximum: 120},
      }},
      label_objects: {type: 'boolean'},
    }},
    output: {schema: objectSchema, render: (_args, {media, ...info}) => [
      {type: 'text', text: JSON.stringify(info)}, ...(media ?? []),
    ]},
    timeoutMs: 22000,
    isConcurrencySafe: () => true,
    async execute({camera, label_objects, ...args}, execution) {
      const agent = execution.agent;
      const scope = agent && assigned.get(agent.id);
      if (!scope || scope.agent !== agent.id) {
        throw new Error('请在当前任务的子 Agent 会话中领取资料；如插件已重启，请让主 Agent 按原轮次继续以恢复派工绑定');
      }
      // 资料领取与交稿共用同一绑定：司机和同树其他会话不能凭对话关系领取原作者任务资料。
      const root = ctx.get('subagents')?.rootOf?.(agent)?.id;
      const denial = claimDenial(scope.binding) ?? authorDenial(scope.binding, agent, root);
      if (denial) throw denialError(denial);
      const runId = scope.binding?.run_id ?? scope.runId;
      const conversation = scope.binding?.conversation ?? scope.conversation;
      const taskId = scope.binding?.task_id ?? scope.taskId;
      const {model_chain, ...material} = await request(`director-run/${runId}/material`,
        {...args, ...(camera ? {view_model: true} : {}), task_id: taskId,
         conversation, agent: agent.id}, execution.signal);
      const result = camera ? await modelView(model_chain, material, camera, label_objects) : material;
      if (!result.media?.length) return result;
      const attachments = ctx.get('attachments');
      if (!attachments?.admitPromptContent) throw new Error('当前 Harness 缺少图像附件服务');
      return {...result, media: await attachments.admitPromptContent(result.media)};
    },
  });

  registerTool({
    name: 'woai_submit_director_task',
    description: '由收到任务的导演工作流子 Agent 交稿。按原任务编号提交 JSON 产物，平台先自动检查格式与完整性再正式收稿并返回回执。'
      + '审核结论只由本任务独立审核员提交。分镜按本批场段、单元和整轮已收编号核对；若已收批次互相冲突，停止改本批编号，先请负责人预览重跑影响。'
      + 'check_only=true 只检查格式和完整性：不保存正式交付、不签发回执、不占审核次数，也不凭旧回执判定通过；'
      + '文档类任务由插件收取聊天中的完整正文，调用本工具只做检查，检查后仍需返回完整正文。'
      + '文档类任务没有活跃接收者时，用 formal_submit=true 按同一任务直接正式补交：result 传完整正文，'
      + '插件会先原样留存、核对已有回执、预检并正式提交取回真实回执；同稿只收一次，不同稿不覆盖、要求选择。'
      + '世界放行前如有档案差异，预检会返回逐项候选与 preview_version；用 adoptions（档案编号与当前版本）'
      + '在本工具内确认沿用后再检查，确认只记采用，不改原稿与回执。'
      + '轮次和任务可直接用六位编号引用。',
    parameters: {type: 'object', required: ['result'],
      additionalProperties: false, properties: {
        run_id: {type: 'string', description: '通常无需填写，插件按本次派工自动关联'},
        conversation: {type: 'string', description: '通常无需填写，插件按本次派工自动关联'},
        task_id: {type: 'string', description: '通常无需填写，插件按本次派工自动关联'},
        result: {oneOf: [objectSchema, {type: 'string'}],
          description: '要交的产物；文档类任务用 formal_submit 时直接交完整正文'},
        check_only: {type: 'boolean', description: '只检查格式和完整性，不保存正式交付'},
        formal_submit: {type: 'boolean', description: '文档类任务的正式补交模式：按同一任务直接提交完整正文并取得真实回执；'
          + '与 check_only 不能同时使用'},
        correction_id: {type: 'string', description: '旧回执纠正后的补交编号；通常由插件按本次派工自动关联'},
        adoptions: {type: 'array', description: '确认沿用的档案：按预检候选逐项填写 profile_id、adopted_version；'
          + '同名的再带 name，需改写本集末状态的再带 episode_end_state', items: objectSchema},
        preview_version: {type: 'string', description: '预检返回的预览令牌；档案或采用稿在预检后变化时平台会退回新差异'},
        reason: {type: 'string', description: '本次确认沿用的依据，写入确认记录'},
      }},
    output,
    timeoutMs: 22000,
    isConcurrencySafe: () => true,
    async execute({run_id, conversation, task_id, result, check_only, formal_submit, correction_id,
      adoptions, preview_version, reason}, execution) {
      const agent = execution.agent;
      const runtime = ctx.get('subagents');
      if (!agent || !runtime) throw new Error('请在此任务所属的 Harness 对话中交稿');
      const root = runtime.rootOf?.(agent)?.id;
      const suppliedRun = typeof run_id === 'string' && run_id.trim() ? run_id.trim() : '';
      const suppliedTask = typeof task_id === 'string' && task_id.trim() ? task_id.trim() : '';
      // 编号按平台六位短编号或历史长编号解析；传错格式直接说明，不从字面长度猜归属。
      if (suppliedRun && !runPattern.test(suppliedRun)) {
        throw new Error('轮次编号格式不正确，请使用派工消息里的六位轮次短编号或历史长编号');
      }
      if (suppliedTask && !taskPattern.test(suppliedTask)) {
        throw new Error('任务编号格式不正确，请使用派工消息里的六位任务短编号或历史长编号');
      }
      const active = assigned.get(agent.id);
      const scope = active && (!suppliedTask || [active.taskId, active.binding?.task_short_id, active.binding?.task_code]
        .some(id => sameIdentifier(id, suppliedTask))) && (!suppliedRun || [active.runId, active.binding?.run_code]
        .some(id => sameIdentifier(id, suppliedRun))) ? active : null;
      let binding = scope?.binding ?? null;
      let delivery = scope?.delivery;
      const snapshot = scope?.snapshot ?? {};
      let runId = suppliedRun;
      let taskId = suppliedTask;
      let targetConversation = null;
      // 1）内存绑定优先：交稿工具与后台收件共用同一份绑定核对作者、轮次、任务和调度对话。
      if (scope) {
        if (binding) {
          runId = binding.run_id ?? scope.runId;
          taskId = binding.task_id ?? scope.taskId;
          targetConversation = binding.conversation ?? scope.conversation;
          delivery = binding.delivery_mode ?? scope.delivery;
        } else {
          runId = scope.runId;
          taskId = scope.taskId;
          targetConversation = scope.conversation;
          delivery = scope.delivery;
          if (!runConversations.has(scope.conversation)) {
            throw new Error('交稿须来自原任务所属对话中的子 Agent；如插件已重启，请先让主 Agent 按原轮次继续以恢复派工绑定');
          }
        }
        correction_id = correction_id ?? scope.correction_id;
      } else {
        // 2）无内存绑定：按任务/轮次或作者查已持久化绑定。交稿权限由平台判定，插件不因
        //    “当前会话不是原作者”预先拦截；同一任务多项匹配时才需要任务短码区分。
        const byIds = suppliedRun || suppliedTask
          ? await matchingBindings({...(suppliedRun ? {runId: suppliedRun} : {}),
            ...(suppliedTask ? {taskId: suppliedTask} : {})})
          : [];
        const own = byIds.filter(item => !item.author || sameIdentifier(item.author, agent.id));
        const matches = suppliedTask || suppliedRun
          ? (own.length ? own : byIds)
          : await matchingBindings({author: agent.id});
        if (matches.length > 1) {
          const codes = matches.map(bindingShortCode).filter(Boolean);
          throw denialError(`TASK_NOT_IN_RUN：同一作者有多项可交任务，请按派工消息里的任务短码选择后再交：${codes.join('、')}。`
            + '本次没有猜测任务，也没有改交其他任务。', {candidates: codes});
        }
        if (matches.length === 1) {
          [binding] = matches;
          runId = binding.run_id ?? suppliedRun;
          taskId = binding.task_id ?? suppliedTask;
          targetConversation = binding.conversation;
          delivery = binding.delivery_mode;
          rememberBinding(binding);
        }
      }
      // 3）无内存绑定、无本地持久化绑定，也没有本次派工登记的对话：先按宿主可信作者身份和
      //    任务/轮次短码向平台恢复绑定，恢复前不向平台提交任何正文。禁止用根会话或模型填写的
      //    旧对话号当归属；恢复出的调度会话、交付方式、writer_generation 和 input_revision
      //    用于后续暂存、预检与正式提交，任务改派后也按最新领取记录带上改派代次。
      if (!binding && !targetConversation) {
        const ref = suppliedRun || suppliedTask;
        if (!ref) throw bindingRecoveryError(null, {});
        const recovered = await recoverBinding(ref, suppliedTask, agent, execution.signal);
        const outcome = recoveredTarget(recovered, agent, {runRef: ref, taskRef: suppliedTask, root, snapshot});
        if (outcome.view) return outcome.view;
        binding = outcome.binding;
      }
      runId = binding?.run_id ?? runId;
      taskId = binding?.task_id ?? taskId;
      delivery = binding?.delivery_mode
        ?? (documentDeliveryPhases.has(binding?.phase) ? 'document' : delivery);
      if (!taskId) throw new Error('请按派工消息里的六位任务编号交稿；插件重启后编号取自派工消息，不以对话号猜归属');
      if (!runId) throw new Error('请按派工消息里的六位轮次编号交稿；插件重启后编号取自派工消息');
      if (!runPattern.test(runId) || !taskPattern.test(taskId)) {
        throw new Error('交稿编号格式不正确，请使用派工消息里的六位或历史长编号');
      }
      const checkOnly = check_only === true;
      const formalSubmit = formal_submit === true;
      if (formalSubmit && checkOnly) {
        throw new Error('formal_submit 与 check_only 不能同时使用：只管预检不会收稿；要正式补交请只用 formal_submit=true，'
          + 'result 传完整正文。本次没有提交，也没有占用回执。');
      }

      const perform = async target => {
        const document = (target.binding?.delivery_mode ?? delivery) === 'document';
        const recoverOnly = isRecoverOnly(target.runId, target.binding?.run_id, target.binding?.run_code);
        // 用宿主可信的当前会话/Agent 身份提交：不填根会话，也不填派工消息里的旧对话号。
        // 实际提交人身份随 agent 传给平台，由平台按本轮操作权限自动判定并登记接手关系。
        const payload = {...snapshot, ...(correction_id ? {correction_id} : {}),
          ...(recoverOnly ? {stop_after_release: true} : {}),
          ...(target.binding ? {dispatch_binding: target.binding} : {}),
          conversation: agent.id, task_id: target.taskId, agent: agent.id, result};
        // 文档类任务的正式补交：result 传完整正文，插件直接走与自动收件相同的暂存、预检、提交与回执流程。
        // 这条路径只在作者明确要求正式补交时使用，不改变“仅预检/仅暂存”的语义。
        if (formalSubmit && document) {
          const candidate = typeof result === 'string' ? result
            : (result && typeof result === 'object' ? JSON.stringify(result, null, 2) : '');
          if (!candidate.trim()) {
            throw new Error('正式补交需要把完整正文放在 result 里；本次没有提交，也没有占用回执。');
          }
          let prepared;
          try {
            prepared = await prepareDocumentDelivery({runId: target.runId, taskId: target.taskId,
              agent: agent.id, candidate, binding: target.binding,
              conversation: target.binding?.conversation, task: scope?.task, snapshot,
              correctionId: correction_id ?? scope?.correction_id, source: 'tool'});
          } catch (cause) {
            if (!cause.notBody) {
              updateReceipt({runId: target.runId, taskId: target.taskId, binding: target.binding,
                author: target.binding?.author ?? agent.id, delivery: 'document', state: 'failed',
                reasonCode: failureCode(cause, 'SPOOL_WRITE_FAILED'),
                reason: `正文留存失败，未向平台提交：${toError(cause).message}`, step: 'save_raw'});
            }
            throw cause;
          }
          updateReceipt({runId: target.runId, taskId: target.taskId, binding: target.binding,
            author: target.binding?.author ?? agent.id, delivery: 'document', state: 'saved',
            reasonCode: 'RAW_SAVED', reason: '正式补交正文已原样留存，摘要已生成，尚未向平台提交',
            digest: prepared.digest, digestLength: prepared.length, step: 'save_raw'});
          try {
            const view = await deliverDocumentDelivery({runId: target.runId, taskId: target.taskId,
              agent: agent.id, candidate, prepared, signal: execution.signal, source: 'tool'});
            return {...view, formal_submit: true, check_only: false};
          } catch (cause) {
            // 响应丢失但回读确认已收稿：如实显示已收稿与回读依据，不显示成失败。
            if (cause.receiptView) return {...cause.receiptView, formal_submit: true, check_only: false};
            const record = cause.receiptRecord ?? receiptFor(target.runId, target.taskId);
            if (record?.state === 'awaiting_confirmation') {
              return {...(cause.details ?? {}), formal_submit: true, check_only: false,
                receipt_state: record.state, receipt_label: receiptStateLabel(record.state),
                needs_author_confirmation: true, status_text: record.reason
                  ?? '尚未正式收稿：同一任务已有不同正文的正式回执或存在多份候选，需要明确选择后再交。'};
            }
            if (record?.state === 'saved') {
              return {...(cause.details ?? {}), formal_submit: true, check_only: false,
                valid: false, waiting_material: waitingMaterial(cause),
                receipt_state: record.state, receipt_label: receiptStateLabel(record.state),
                receipt_reason_code: record.reason_code,
                status_text: `提交结果未知，未显示已收稿：${record.reason ?? toError(cause).message}。`
                  + '正文与摘要已保存；重连后先回读平台已有回执，再决定是否重试，不要反复重投同一份稿。'};
            }
            throw cause;
          }
        }
        // 文档类任务由插件收取聊天中的完整正文，工具只承担检查，避免绕过正式收稿路径。
        if (checkOnly || document) {
          const mode = document ? 'document' : (target.binding?.delivery_mode ?? delivery ?? 'tool');
          const receipt = await receiptStatusView({runId: target.runId, taskId: target.taskId,
            binding: target.binding, delivery: mode, document});
          // 世界放行的档案差异：先按作者确认的采用项写回确认记录，再走同一校验器预检。
          const reuseAdoptions = Array.isArray(adoptions) ? adoptions : null;
          if (reuseAdoptions && reuseAdoptions.length) {
            let confirmed;
            try {
              confirmed = await confirmReuse(target.runId, {
                conversation: agent.id, task_id: target.taskId, agent: agent.id,
                ...(target.binding ? {dispatch_binding: target.binding} : {}),
                adoptions: reuseAdoptions,
                ...(preview_version ? {preview_version} : {}),
                ...(reason ? {reason} : {}),
              }, execution.signal);
            } catch (cause) {
              if (cause?.code && (isolationCodes.has(cause.code) || nonRetryableCodes.has(cause.code))) {
                return confirmView({...(cause.details ?? {}), confirmed: false,
                  code: cause.code, reason: cause.message});
              }
              throw cause;
            }
            if (confirmed?.confirmed !== true) return confirmView(confirmed);
            if (confirmed?.preview_version) payload.preview_version = confirmed.preview_version;
            const checked = await request(`director-run/${target.runId}/check`, payload, execution.signal);
            const view = checkedView(checked, {checkOnly, document, deliveryMode: mode, receipt});
            // 确认结果与本次预检一起回给模型：既说明写入了什么，也不把“已确认”说成“已收稿”。
            const confirmedView = confirmView(confirmed);
            view.confirmed = true;
            if (confirmedView.confirmation_id) view.confirmation_id = confirmedView.confirmation_id;
            view.status_text = `${confirmedView.status_text} ${view.status_text}`;
            return view;
          }
          const checked = await request(`director-run/${target.runId}/check`, payload, execution.signal);
          return checkedView(checked, {checkOnly, document, deliveryMode: mode, receipt});
        }
        const meta = bindingMeta(target.binding, {author: agent.id, delivery_mode: 'tool',
          input_revision: target.binding?.input_revision, dispatcher: target.binding?.dispatcher,
          platform_bound: target.binding?.source === 'platform'});
        const digest = createHash('sha256').update(JSON.stringify(result)).digest('hex');
        const contentMeta = {...meta, digest};
        const staged = stagedView(await stageDraft(target.runId, payload, contentMeta, execution.signal),
          {mode: 'active'});
        if (staged?.received || staged?.reused) {
          // 平台已有同稿回执：直接沿用，不重复上传、不重复写项目。
          if (target.binding) await forgetBinding(target.binding);
          updateReceipt({runId: target.runId, taskId: target.taskId, binding: target.binding,
            author: target.binding?.author ?? agent.id, delivery: 'tool', state: 'received',
            reasonCode: 'RECEIPT_REUSED', reason: '平台暂存登记判定已有正式回执，本次沿用',
            receiptId: staged.receipt?.receipt_id, digest, step: 'stage_reused'});
          return receiptView({...(staged.receipt ?? {}), ...(staged.reused ? {reused: true} : {})},
            {document: false});
        }
        if (staged?.isolated) {
          const detail = staged.isolated;
          updateReceipt({runId: target.runId, taskId: target.taskId, binding: target.binding,
            author: target.binding?.author ?? agent.id, delivery: 'tool', state: 'rejected',
            reasonCode: detail.reason_code, reason: detail.reason, digest, step: 'stage_isolated'});
          return {...staged, check_only: false,
            status_text: `已隔离，未收稿：${detail.reason_code}：${detail.reason}`
              + (detail.next_action ? `；下一步：${detail.next_action}` : '')
              + '。原稿已留痕，不需要现场手删文件；请按原因修正后由当前责任人重新提交。'};
        }
        if (staged?.needs_author_confirmation) {
          updateReceipt({runId: target.runId, taskId: target.taskId, binding: target.binding,
            author: target.binding?.author ?? agent.id, delivery: 'tool', state: 'awaiting_confirmation',
            reasonCode: 'MULTIPLE_CANDIDATES', reason: '同一任务存在多份不同候选，平台没有自动选择',
            digest, step: 'stage_confirming'});
          return {...staged, check_only: false,
            status_text: '尚未正式收稿：同一任务存在多份不同候选，平台没有自动选择；'
              + '请原作者核对差异后明确确认其中一份。'};
        }
        if (staged?.hold) {
          updateReceipt({runId: target.runId, taskId: target.taskId, binding: target.binding,
            author: target.binding?.author ?? agent.id, delivery: 'tool', state: 'staged',
            reasonCode: staged.reasonCode ?? 'STAGED',
            reason: '平台已登记暂存稿，尚未正式提交，不算已收稿', digest, step: 'stage_held'});
          return {...staged, check_only: false,
            status_text: `尚未正式收稿：${staged.note}。正文已原样留存，不会丢失；`
              + '先核对平台回执或等作者确认后再提交，不要重复提交同一份稿。'};
        }
        const file = await saveSubmission(target.runId, payload, contentMeta);
        try {
          const checked = await precheck(target.runId, payload, execution.signal);
          if (checked?.received === true && contentVerdict(checked).different !== true) {
            // 平台回复已收：同稿才能沿用原回执；不能凭旧回执算本次新交付。
            const verdict = contentVerdict(checked);
            await unlink(file).catch(() => {});
            updateReceipt({runId: target.runId, taskId: target.taskId, binding: target.binding,
              author: target.binding?.author ?? agent.id, delivery: 'tool', state: 'received',
              reasonCode: 'RECEIPT_EXISTS', reason: verdict.same
                ? '平台回复已收的是同一份稿，本次沿用原回执，不重复交付'
                : '平台按原回执回复，本次内容没有作为正式交付检查',
              receiptId: checked.receipt?.receipt_id, digest, step: 'check_received'});
            return checkedView(checked, {checkOnly: true, document,
              deliveryMode: document ? 'document' : (target.binding?.delivery_mode ?? delivery ?? 'tool')});
          }
          // 预检令牌带回正式提交，供平台在事务内发现预检后的并发版本变化。
          if (checked?.precheck_token) payload.precheck_token = checked.precheck_token;
          if (checked?.dispatch_binding) payload.dispatch_binding = checked.dispatch_binding;
          const receipt = await upload(target.runId, payload, execution.signal);
          const isolated = currentIsolation(receipt?.isolated);
          if (isolated) {
            await isolateSpoolFile(file, {reasonCode: isolated.reason_code, reason: isolated.reason});
            updateReceipt({runId: target.runId, taskId: target.taskId, binding: target.binding,
              author: target.binding?.author ?? agent.id, delivery: 'tool', state: 'rejected',
              reasonCode: isolated.reason_code, reason: isolated.reason, digest, step: 'submit_isolated',
              firstError: firstActionableError(isolated)});
            return receiptView(receipt, {document: false});
          }
          if (receipt?.needs_author_confirmation) {
            await rename(file, `${file}.confirming`).catch(() => {});
            updateReceipt({runId: target.runId, taskId: target.taskId, binding: target.binding,
              author: target.binding?.author ?? agent.id, delivery: 'tool', state: 'awaiting_confirmation',
              reasonCode: 'NEEDS_CONFIRMATION', reason: '平台要求先确认候选，尚未正式收稿', digest,
              step: 'submit_confirming'});
            return receiptView(receipt, {document: false});
          }
          // 叫停期间迟到交稿：平台只保存为待处理内容、没有回执，既不是已收稿也不是失败。
          const held = heldSubmission(receipt);
          if (held) {
            await rename(file, `${file}.held`).catch(() => {});
            const record = updateReceipt({runId: target.runId, taskId: target.taskId,
              binding: target.binding,
              author: target.binding?.author ?? agent.id, delivery: 'tool', state: 'held',
              reasonCode: held.reason_code, reason: held.reason, digest, step: 'submit_held_user_stop'});
            return attachReceipt({submission: payload, receipt, ...heldView(receipt)}, record);
          }
          await unlink(file).catch(() => {});
          if (target.binding) await forgetBinding(target.binding);
          const missing = !receipt?.receipt_id;
          updateReceipt({runId: target.runId, taskId: target.taskId, binding: target.binding,
            author: target.binding?.author ?? agent.id, delivery: 'tool',
            state: missing ? 'received_missing_receipt' : 'received',
            reasonCode: missing ? 'RECEIPT_MISSING' : 'RECEIVED',
            reason: missing ? '平台已确认收稿但没有返回回执编号；先回读核对，不重复提交'
              : '平台已正式收稿并签发回执',
            receiptId: receipt?.receipt_id, digest, step: 'received'});
          const recoveryNote = await retainReceiptSuccessor(receipt, agent);
          return receiptView(receipt, {document: false, recoveryNote});
        } catch (cause) {
          const waiting = waitingMaterial(cause);
          const isolated = cause.details?.isolated;
          if (waiting) {
            await unlink(file).catch(() => {});
            updateReceipt({runId: target.runId, taskId: target.taskId, binding: target.binding,
              author: target.binding?.author ?? agent.id, delivery: 'tool', state: 'saved',
              reasonCode: 'WAITING_MATERIAL', reason: `等待补料：${waiting.join('；')}`, digest,
              step: 'waiting_material'});
            return {valid: false, waiting_material: waiting,
              status_text: `仅预检，未收稿：本任务在等补料 ${waiting.join('；')}；补齐前不算交稿失败，补齐后再交本项。`};
          }
          // 同一任务已有不同正文：保留原回执、标记冲突，要求显式纠正，不自动覆盖。
          if (cause.alreadyReceived) {
            await rename(file, `${file}.conflict`).catch(() => {});
            updateReceipt({runId: target.runId, taskId: target.taskId, binding: target.binding,
              author: target.binding?.author ?? agent.id, delivery: 'tool', state: 'awaiting_confirmation',
              reasonCode: 'DIFFERENT_CONTENT', reason: '同一任务已有不同正文的正式回执，本次正文没有写入',
              digest, step: 'submit_conflict'});
            const receipt = cause.details?.receipt;
            const error = new Error(`同一任务已有不同正文的正式回执${receipt?.receipt_id
              ? `（原回执 ${receipt.receipt_id}）` : ''}：本次正文没有写入，平台保留已受理版本。`
              + '独立审核结论可走旧回执纠正后补交；创作稿请负责人先预览重跑影响；插件不会自动覆盖。');
            error.code = cause.code;
            error.details = cause.details;
            error.rejected = true;
            error.conflict = true;
            throw error;
          }
          if (isolated && (isolated.retryable === false || isolationCodes.has(isolated.reason_code))
            || cause.code && isolationCodes.has(cause.code)) {
            // 身份、领取或档案版本不符：原稿隔离留痕，不自动重传；不要现场手删文件。
            await isolateSpoolFile(file, {reasonCode: isolated?.reason_code ?? cause.code,
              reason: isolated?.reason ?? cause.message, receipt: isolated?.receipt});
            updateReceipt({runId: target.runId, taskId: target.taskId, binding: target.binding,
              author: target.binding?.author ?? agent.id, delivery: 'tool', state: 'rejected',
              reasonCode: isolated?.reason_code ?? cause.code, reason: isolated?.reason ?? cause.message,
              digest, step: 'submit_isolated', firstError: firstActionableError(cause.details ?? isolated)});
          } else if (cause.rejected) {
            await unlink(file).catch(() => {});
            // 保留首个可操作的校验错误与逐项问题数；后续聊天摘要或解析失败不能覆盖这条根因。
            updateReceipt({runId: target.runId, taskId: target.taskId, binding: target.binding,
              author: target.binding?.author ?? agent.id, delivery: 'tool', state: 'rejected',
              reasonCode: cause.code ?? 'REJECTED', reason: cause.message, digest, step: 'submit_rejected',
              firstError: firstActionableError(cause.details ?? cause.extra),
              extra: {issue_count: Array.isArray(cause.details?.errors) ? cause.details.errors.length : undefined}});
          } else if (failureCode(cause) === 'NETWORK') {
            // 响应丢失：回读并按平台结论核对是否本次这份稿，同稿才显示已收稿。
            const readback = await readbackSubmission(target.runId, target.taskId, agent.id, payload,
              execution.signal, {localDigest: digest});
            if (readback.same) {
              await unlink(file).catch(() => {});
              if (target.binding) await forgetBinding(target.binding);
              const receivedRecord = updateReceipt({runId: target.runId, taskId: target.taskId,
                binding: target.binding,
                author: target.binding?.author ?? agent.id, delivery: 'tool', state: 'received',
                reasonCode: 'RECEIPT_READBACK',
                reason: '提交响应丢失，回读平台确认已有同一份内容的正式回执，本次按回读结果确认',
                receiptId: readback.receipt?.receipt_id, digest, step: 'readback_after_network'});
              return {...attachReceipt({...receiptView({...readback.receipt, readback: true}, {document: false}),
                readback: true, content_verdict: readback.verdict}, receivedRecord)};
            }
            if (readback.receipt) {
              // 已有回执但不能证明同稿：保留待交稿为差异候选，不拿旧回执当本次成功。
              await rename(file, `${file}.${readback.same === false ? 'conflict' : 'unverified'}`)
                .catch(() => {});
              updateReceipt({runId: target.runId, taskId: target.taskId, binding: target.binding,
                author: target.binding?.author ?? agent.id, delivery: 'tool',
                state: 'awaiting_confirmation',
                reasonCode: readback.same === false ? 'DIFFERENT_CONTENT' : 'RECEIPT_UNVERIFIED',
                reason: readback.same === false
                  ? '提交结果未知，回读发现该任务已有另一份内容的正式回执；原回执保留，本次正文留作差异候选'
                  : '提交结果未知，回读发现该任务已有正式回执但无法确认是否本次这份；原文保留待核对',
                digest, step: 'readback_mismatch'});
              const error = new Error(`提交结果未知且该任务已有正式回执`
                + `（原回执 ${readback.receipt.receipt_id ?? '编号未知'}），`
                + (readback.same === false ? '本次正文与已收内容不同' : '本次正文无法确认与已收内容相同')
                + '：不会用旧回执当作本次交付，本次正文已原样留作差异候选。'
                + '独立审核结论可走旧回执纠正后补交；创作稿请负责人先预览重跑影响。');
              error.code = readback.same === false ? 'CONTENT_MISMATCH' : 'RECEIPT_UNVERIFIED';
              error.details = {receipt: readback.receipt, content_verdict: readback.verdict};
              error.rejected = true;
              error.conflict = true;
              throw error;
            }
            updateReceipt({runId: target.runId, taskId: target.taskId, binding: target.binding,
              author: target.binding?.author ?? agent.id, delivery: 'tool', state: 'saved',
              reasonCode: 'NETWORK',
              reason: readback.unknown
                ? '提交结果未知：回读平台时没有取得可核对的回执；正文已保存，未显示已收稿'
                : '提交结果未知：已回读平台，未发现本任务正式回执；正文已保存，未显示已收稿',
              digest, step: 'network_unknown'});
          } else {
            updateReceipt({runId: target.runId, taskId: target.taskId, binding: target.binding,
              author: target.binding?.author ?? agent.id, delivery: 'tool', state: 'failed',
              reasonCode: failureCode(cause, 'HOST_EVENT_FAILED'), reason: toError(cause).message,
              digest, step: 'submit_failed', firstError: firstActionableError(cause.details ?? cause.extra)});
          }
          // 网络等不确定失败保留待交稿，重连后按身份与版本安全重传。
          throw cause;
        }
      };

      // 交稿权限由平台判定，插件只负责定位轮次与任务并按当前会话身份提交；不猜对话，不用根会话兜底。
      let target = {runId, taskId, binding};
      try {
        return await perform(target);
      } catch (cause) {
        if (target.binding || !recoverableSubmissionError(cause)) throw cause;
        // 旧口径内存记录没有绑定：平台明确编号、调度会话或权限不符时，用恢复接口核对后再按原任务重试一次。
        const ref = suppliedRun || suppliedTask || target.runId || target.taskId;
        const recovered = await recoverBinding(ref, suppliedTask || target.taskId, agent, execution.signal);
        const outcome = recoveredTarget(recovered, agent, {runRef: ref, taskRef: suppliedTask || target.taskId,
          root, snapshot});
        if (outcome.view) return outcome.view;
        return perform({runId: outcome.binding.run_id, taskId: outcome.binding.task_id,
          binding: outcome.binding});
      }
    },
  });

  // 插件启动时只对落盘后仍有待恢复轮次的对话重开恢复通知并核对；没有历史状态时不发起任何后台请求。
  void resumeRecoveryFromDisk().catch(cause => appendReceiptLog({step: 'recovery_restore_failed',
    operation: 'recovery', source: 'plugin', reason_code: failureCode(cause, 'RECOVERY_RESTORE_FAILED')}));
}

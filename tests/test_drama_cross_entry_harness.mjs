/**
 * 管线跨入口联合验收（插件侧）：把平台真实响应结构原样喂给插件判定。
 *
 * 数据来源：tests/test_drama_cross_entry.py 实跑平台入口后写出的
 * temp/drama-cross-entry-contract.json。运行本文件前先跑该 pytest，
 * 否则使用文件末尾内嵌的冻结快照（结构与字段名一致，用于单独跑本文件）。
 *
 * 每条用例写清：谁产生响应（平台哪个入口）、谁消费（插件哪个工具/判定）、断言什么。
 * 平台字段一旦改名或改语义，契约用例会失败，提示两端一起改，而不是各自猜。
 */
import test from './drama_harness_inbox.mjs';
import assert from 'node:assert/strict';
import {randomUUID} from 'node:crypto';
import {readFile, readdir, unlink, writeFile} from 'node:fs/promises';
import {join} from 'node:path';
import {fileURLToPath} from 'node:url';

import {apply} from '../scripts/drama-pipeline-harness.mjs';

// 冻结快照由 tests/test_drama_cross_entry.py 的实跑结果裁剪而来，仅当契约文件缺失时使用。
const RECORDED = {
 "backend": {
  "digest_algorithm": "sha256(json.dumps(sort_keys=True, ensure_ascii=False, separators=(\",\", \":\")))",
  "pause_kinds": [
   "child_ended",
   "disconnect",
   "host_cancel",
   "rejected",
   "timeout",
   "unknown",
   "user_stop"
  ],
  "recover_scope_aliases": [
   "only_current",
   "recover_only",
   "stop_after_release"
  ],
  "sample_fingerprint": "078cd183fb5fc65ea97424467c65483804aa5c3b50e63afb28bee26febf4192b",
  "sample_result": {
   "combinations": [],
   "conflicts": [],
   "creation_plans": [
    {
     "basis": "采用剧本",
     "conception": "道具交接",
     "creation_id": "AC-001",
     "decision": "primary",
     "location": {
      "end_anchor": "结束",
      "scene": "场01",
      "start_anchor": "开始"
     }
    }
   ],
   "overall_conception": "初版",
   "project": {
    "episode": 1,
    "name": "跨入口试验",
    "scope": "整集",
    "script_version": 1
   },
   "schema": "artistic_creation_plan.v1",
   "unresolved_conditions": []
  },
  "user_stop_kinds": [
   "user_stop",
   "host_cancel"
  ]
 },
 "image_review": {
  "owner_conversation": "native-chat",
  "owner_run": "drama-pipeline-991df384879d57a7b82d48bcb44e5afe",
  "reused_round": {
   "run_id": "drama-pipeline-991df384879d57a7b82d48bcb44e5afe",
   "stage": "image_review",
   "status": "running"
  },
  "valid_round": {
   "run_id": "drama-pipeline-991df384879d57a7b82d48bcb44e5afe",
   "stage": "image_review",
   "status": "running"
  }
 },
 "late_submission": {
  "check": {
   "check": {
    "phase": "ideas",
    "run_code": "S7AYY5",
    "state": "running",
    "task_code": "H6XVJ2",
    "task_id": "a081c7d61f164c97a848117ac4292c18"
   },
   "check_only": true,
   "checked_now": false,
   "code": "WORKFLOW_STOPPED",
   "next_action": "需要用户在主对话明确继续（恢复调度）后再交稿",
   "reason": "本轮已由用户明确叫停，不是可恢复的暂停：暂不能收稿；迟到稿件只会保存为待处理内容",
   "reason_code": "USER_STOPPED",
   "receipt": null,
   "received": false,
   "run_status": "paused",
   "stale_receipt": true,
   "state": "manual_stop",
   "state_label": "人工停机",
   "stop": {
    "at": 1797242578,
    "kind": "user_stop",
    "label": "人工打断",
    "message": "用户叫停本轮",
    "source": "pause",
    "stopped": true,
    "task_id": "a081c7d61f164c97a848117ac4292c18"
   },
   "user_stopped": true,
   "valid": false
  },
  "stop_snapshot": {
   "pause": {
    "at": 1797242578,
    "kind": "user_stop",
    "message": "用户叫停本轮",
    "task_id": "a081c7d61f164c97a848117ac4292c18"
   },
   "receipts": [],
   "run_id": "drama-pipeline-2ed7d686ca5d56a4bfc48e91f40dcb2a",
   "status": "paused"
  },
  "submit": {
   "auto_retry_allowed": false,
   "held": true,
   "held_count": 1,
   "needs_author_confirmation": false,
   "next_action": "需要用户在主对话明确继续（恢复调度）后，才能把待处理稿件转正式收稿；不要自动重试，继续等待用户决定",
   "pending": {
    "at": 1797242578,
    "author": "a7521f89-0208-49fd-80ab-b54618f5ac74",
    "auto_retry_allowed": false,
    "delivery_mode": "document",
    "fingerprint": "078cd183fb5fc65ea97424467c65483804aa5c3b50e63afb28bee26febf4192b",
    "id": "843a3e751c9d47aa81cd7590d5af8954",
    "input_revision": 1,
    "reason_code": "USER_STOPPED",
    "receipt_id": null,
    "resolved": false,
    "resolved_at": null,
    "retryable": false,
    "status": "pending_user_stop",
    "task_id": "a081c7d61f164c97a848117ac4292c18"
   },
   "reason": "本轮已由用户明确叫停；本次正文只保存为待处理内容，未收稿、未推进、未发布、未触发连写",
   "reason_code": "USER_STOPPED",
   "receipt": null,
   "received": false,
   "retryable": false,
   "reused": false,
   "run_code": "S7AYY5",
   "run_id": "drama-pipeline-2ed7d686ca5d56a4bfc48e91f40dcb2a",
   "saved_pending": true,
   "state": "held_user_stop",
   "state_label": "已叫停，稿件已保存为待处理内容",
   "stop": {
    "at": 1797242578,
    "kind": "user_stop",
    "label": "人工打断",
    "message": "用户叫停本轮",
    "source": "pause",
    "stopped": true,
    "task_id": "a081c7d61f164c97a848117ac4292c18"
   },
   "task_code": "H6XVJ2",
   "task_id": "a081c7d61f164c97a848117ac4292c18"
  }
 },
 "mismatch": {
  "check_different": {
   "already_received": true,
   "check": {
    "phase": "ideas",
    "run_code": "R95G42",
    "state": "received",
    "task_code": "BFFFBR",
    "task_id": "5e0d0bd2f84e451cadad918a9066ce7e"
   },
   "check_only": true,
   "checked_now": true,
   "conflict": {
    "code": "ALREADY_RECEIVED",
    "message": "本次正文与已收稿内容不同，旧回执不能用于新内容",
    "received_fingerprint": "078cd183fb5fc65ea97424467c65483804aa5c3b50e63afb28bee26febf4192b",
    "submitted_fingerprint": "395f6be35e31481012a1b46f2c6064a6727ebff8e5fb93bf2c0149f7a47a5402"
   },
   "content_match": "different",
   "content_verdict": {
    "content_match": "different",
    "invalid_content": null,
    "matched_by": null,
    "normalized_fingerprint": "078cd183fb5fc65ea97424467c65483804aa5c3b50e63afb28bee26febf4192b",
    "raw_fingerprint": "078cd183fb5fc65ea97424467c65483804aa5c3b50e63afb28bee26febf4192b",
    "reason": "本次正文与已收稿件不同",
    "reason_code": "CONTENT_MISMATCH",
    "receipt_id": "b96b4d57612e4479b616ae3a0d7fe28d",
    "received_fingerprint": "078cd183fb5fc65ea97424467c65483804aa5c3b50e63afb28bee26febf4192b",
    "received_normalized_fingerprint": "078cd183fb5fc65ea97424467c65483804aa5c3b50e63afb28bee26febf4192b",
    "same_content": false,
    "submitted_fingerprint": "395f6be35e31481012a1b46f2c6064a6727ebff8e5fb93bf2c0149f7a47a5402",
    "submitted_normalized_fingerprint": "395f6be35e31481012a1b46f2c6064a6727ebff8e5fb93bf2c0149f7a47a5402"
   },
   "next_action": "核对是否应交给原任务；确需改稿请按运行主控台重跑或走旧回执纠正",
   "normalized_fingerprint": "078cd183fb5fc65ea97424467c65483804aa5c3b50e63afb28bee26febf4192b",
   "raw_fingerprint": "078cd183fb5fc65ea97424467c65483804aa5c3b50e63afb28bee26febf4192b",
   "reason": "该任务已收的是另一份稿子，本次内容与已收内容不同；不能按已收稿通过，旧回执也不能用于本次内容",
   "reason_code": "CONTENT_MISMATCH",
   "receipt": null,
   "received": false,
   "received_receipt": {
    "agent": "cd466dc3-e482-4750-b7bd-21f81c4a7c89",
    "code": "X8N9ZR",
    "delivery": "document",
    "dispatch_binding": {
     "author": "cd466dc3-e482-4750-b7bd-21f81c4a7c89",
     "claimed": true,
     "claimed_at": 1797242578,
     "conversation": "parallel-chat",
     "delivery_mode": "document",
     "dispatcher": "parallel-chat",
     "established_at": 1797242578,
     "expired": false,
     "input_revision": 1,
     "original_author": "cd466dc3-e482-4750-b7bd-21f81c4a7c89",
     "run_code": "R95G42",
     "run_id": "drama-pipeline-2ed7d686ca5d56a4bfc48e91f40dcb2a",
     "state": "running",
     "takeover_generation": 0,
     "task_code": "BFFFBR",
     "task_id": "5e0d0bd2f84e451cadad918a9066ce7e",
     "writer_generation": 0
    },
    "fingerprint": "078cd183fb5fc65ea97424467c65483804aa5c3b50e63afb28bee26febf4192b",
    "input_revision": 1,
    "normalized_fingerprint": "078cd183fb5fc65ea97424467c65483804aa5c3b50e63afb28bee26febf4192b",
    "original_agent": "cd466dc3-e482-4750-b7bd-21f81c4a7c89",
    "phase": "ideas",
    "prechecked": false,
    "raw_fingerprint": "078cd183fb5fc65ea97424467c65483804aa5c3b50e63afb28bee26febf4192b",
    "receipt_id": "b96b4d57612e4479b616ae3a0d7fe28d",
    "reused": false,
    "run_code": "R95G42",
    "run_id": "drama-pipeline-2ed7d686ca5d56a4bfc48e91f40dcb2a",
    "submitted_by": "cd466dc3-e482-4750-b7bd-21f81c4a7c89",
    "task_code": "BFFFBR",
    "task_id": "5e0d0bd2f84e451cadad918a9066ce7e",
    "writer_generation": 0
   },
   "same_content": false,
   "stale_receipt": true,
   "state": "received",
   "state_label": "已收稿",
   "valid": false
  },
  "check_same": {
   "auto_takeover": false,
   "check": {
    "phase": "ideas",
    "run_code": "R95G42",
    "state": "received",
    "task_code": "BFFFBR",
    "task_id": "5e0d0bd2f84e451cadad918a9066ce7e"
   },
   "check_only": true,
   "checked_now": true,
   "content_match": "same",
   "content_verdict": {
    "content_match": "same",
    "invalid_content": null,
    "matched_by": "normalized",
    "normalized_fingerprint": "078cd183fb5fc65ea97424467c65483804aa5c3b50e63afb28bee26febf4192b",
    "raw_fingerprint": "078cd183fb5fc65ea97424467c65483804aa5c3b50e63afb28bee26febf4192b",
    "reason": "本次正文与已收稿件是同一份内容（写法归一后一致）",
    "reason_code": null,
    "receipt_id": "b96b4d57612e4479b616ae3a0d7fe28d",
    "received_fingerprint": "078cd183fb5fc65ea97424467c65483804aa5c3b50e63afb28bee26febf4192b",
    "received_normalized_fingerprint": "078cd183fb5fc65ea97424467c65483804aa5c3b50e63afb28bee26febf4192b",
    "same_content": true,
    "submitted_fingerprint": "078cd183fb5fc65ea97424467c65483804aa5c3b50e63afb28bee26febf4192b",
    "submitted_normalized_fingerprint": "078cd183fb5fc65ea97424467c65483804aa5c3b50e63afb28bee26febf4192b"
   },
   "next_action": "已收稿，无需重复提交",
   "normalized_fingerprint": "078cd183fb5fc65ea97424467c65483804aa5c3b50e63afb28bee26febf4192b",
   "original_author": "cd466dc3-e482-4750-b7bd-21f81c4a7c89",
   "raw_fingerprint": "078cd183fb5fc65ea97424467c65483804aa5c3b50e63afb28bee26febf4192b",
   "reason": "本次正文与已收内容一致；沿用原回执，不签发新回执",
   "receipt": {
    "agent": "cd466dc3-e482-4750-b7bd-21f81c4a7c89",
    "code": "X8N9ZR",
    "delivery": "document",
    "dispatch_binding": {
     "author": "cd466dc3-e482-4750-b7bd-21f81c4a7c89",
     "claimed": true,
     "claimed_at": 1797242578,
     "conversation": "parallel-chat",
     "delivery_mode": "document",
     "dispatcher": "parallel-chat",
     "established_at": 1797242578,
     "expired": false,
     "input_revision": 1,
     "original_author": "cd466dc3-e482-4750-b7bd-21f81c4a7c89",
     "run_code": "R95G42",
     "run_id": "drama-pipeline-2ed7d686ca5d56a4bfc48e91f40dcb2a",
     "state": "running",
     "takeover_generation": 0,
     "task_code": "BFFFBR",
     "task_id": "5e0d0bd2f84e451cadad918a9066ce7e",
     "writer_generation": 0
    },
    "fingerprint": "078cd183fb5fc65ea97424467c65483804aa5c3b50e63afb28bee26febf4192b",
    "input_revision": 1,
    "normalized_fingerprint": "078cd183fb5fc65ea97424467c65483804aa5c3b50e63afb28bee26febf4192b",
    "original_agent": "cd466dc3-e482-4750-b7bd-21f81c4a7c89",
    "phase": "ideas",
    "prechecked": false,
    "raw_fingerprint": "078cd183fb5fc65ea97424467c65483804aa5c3b50e63afb28bee26febf4192b",
    "receipt_id": "b96b4d57612e4479b616ae3a0d7fe28d",
    "reused": false,
    "run_code": "R95G42",
    "run_id": "drama-pipeline-2ed7d686ca5d56a4bfc48e91f40dcb2a",
    "submitted_by": "cd466dc3-e482-4750-b7bd-21f81c4a7c89",
    "task_code": "BFFFBR",
    "task_id": "5e0d0bd2f84e451cadad918a9066ce7e",
    "writer_generation": 0
   },
   "received": true,
   "same_content": true,
   "stale_receipt": false,
   "state": "received",
   "state_label": "已收稿",
   "submitted_by": "cd466dc3-e482-4750-b7bd-21f81c4a7c89",
   "takeover": null,
   "valid": true,
   "writer_changes": []
  },
  "receipt": {
   "agent": "cd466dc3-e482-4750-b7bd-21f81c4a7c89",
   "code": "X8N9ZR",
   "delivery": "document",
   "dispatch_binding": {
    "author": "cd466dc3-e482-4750-b7bd-21f81c4a7c89",
    "claimed": true,
    "claimed_at": 1797242578,
    "conversation": "parallel-chat",
    "delivery_mode": "document",
    "dispatcher": "parallel-chat",
    "established_at": 1797242578,
    "expired": false,
    "input_revision": 1,
    "original_author": "cd466dc3-e482-4750-b7bd-21f81c4a7c89",
    "run_code": "R95G42",
    "run_id": "drama-pipeline-2ed7d686ca5d56a4bfc48e91f40dcb2a",
    "state": "running",
    "takeover_generation": 0,
    "task_code": "BFFFBR",
    "task_id": "5e0d0bd2f84e451cadad918a9066ce7e",
    "writer_generation": 0
   },
   "fingerprint": "078cd183fb5fc65ea97424467c65483804aa5c3b50e63afb28bee26febf4192b",
   "input_revision": 1,
   "normalized_fingerprint": "078cd183fb5fc65ea97424467c65483804aa5c3b50e63afb28bee26febf4192b",
   "original_agent": "cd466dc3-e482-4750-b7bd-21f81c4a7c89",
   "phase": "ideas",
   "prechecked": false,
   "raw_fingerprint": "078cd183fb5fc65ea97424467c65483804aa5c3b50e63afb28bee26febf4192b",
   "receipt_id": "b96b4d57612e4479b616ae3a0d7fe28d",
   "reused": false,
   "run_code": "R95G42",
   "run_id": "drama-pipeline-2ed7d686ca5d56a4bfc48e91f40dcb2a",
   "submitted_by": "cd466dc3-e482-4750-b7bd-21f81c4a7c89",
   "task_code": "BFFFBR",
   "task_id": "5e0d0bd2f84e451cadad918a9066ce7e",
   "writer_generation": 0
  },
  "submit_different_error": {
   "error": {
    "code": "ALREADY_RECEIVED",
    "content_match": "different",
    "content_verdict": {
     "content_match": "different",
     "invalid_content": null,
     "matched_by": null,
     "normalized_fingerprint": "078cd183fb5fc65ea97424467c65483804aa5c3b50e63afb28bee26febf4192b",
     "raw_fingerprint": "078cd183fb5fc65ea97424467c65483804aa5c3b50e63afb28bee26febf4192b",
     "reason": "本次正文与已收稿件不同",
     "reason_code": "CONTENT_MISMATCH",
     "receipt_id": "b96b4d57612e4479b616ae3a0d7fe28d",
     "received_fingerprint": "078cd183fb5fc65ea97424467c65483804aa5c3b50e63afb28bee26febf4192b",
     "received_normalized_fingerprint": "078cd183fb5fc65ea97424467c65483804aa5c3b50e63afb28bee26febf4192b",
     "same_content": false,
     "submitted_fingerprint": "395f6be35e31481012a1b46f2c6064a6727ebff8e5fb93bf2c0149f7a47a5402",
     "submitted_normalized_fingerprint": "395f6be35e31481012a1b46f2c6064a6727ebff8e5fb93bf2c0149f7a47a5402"
    },
    "errors": [
     {
      "allowed_values": null,
      "code": "ALREADY_RECEIVED",
      "field": null,
      "message": "该任务已有不同交稿，将保留原回执",
      "reason": "该任务已有不同交稿，将保留原回执"
     }
    ],
    "isolated": {
     "at": 1797242578,
     "author": "cd466dc3-e482-4750-b7bd-21f81c4a7c89",
     "delivery_mode": "document",
     "fingerprint": "395f6be35e31481012a1b46f2c6064a6727ebff8e5fb93bf2c0149f7a47a5402",
     "id": "b7adec0a076d43ca80cc490fb8ec6291",
     "input_revision": 1,
     "next_action": "该任务已有正式回执；确需改稿请走旧回执纠正或重跑",
     "reason": "该任务已有不同交稿，将保留原回执",
     "reason_code": "superseded",
     "reason_label": "已有不同正式回执",
     "retryable": false,
     "superseded": true,
     "takeover_generation": null,
     "task_id": "5e0d0bd2f84e451cadad918a9066ce7e"
    },
    "matched_by": null,
    "message": "该任务已有不同交稿，将保留原回执",
    "needs_author_confirmation": true,
    "next_action": "如确需改稿，请走旧回执纠正或重跑，不重复投递；本次正文不会被当成已收稿",
    "normalized_fingerprint": "078cd183fb5fc65ea97424467c65483804aa5c3b50e63afb28bee26febf4192b",
    "raw_fingerprint": "078cd183fb5fc65ea97424467c65483804aa5c3b50e63afb28bee26febf4192b",
    "reason": "该任务已有不同交稿，将保留原回执",
    "reason_code": "superseded",
    "reason_label": "已有不同正式回执",
    "receipt": {
     "agent": "cd466dc3-e482-4750-b7bd-21f81c4a7c89",
     "code": "X8N9ZR",
     "delivery": "document",
     "dispatch_binding": {
      "author": "cd466dc3-e482-4750-b7bd-21f81c4a7c89",
      "claimed": true,
      "claimed_at": 1797242578,
      "conversation": "parallel-chat",
      "delivery_mode": "document",
      "dispatcher": "parallel-chat",
      "established_at": 1797242578,
      "expired": false,
      "input_revision": 1,
      "original_author": "cd466dc3-e482-4750-b7bd-21f81c4a7c89",
      "run_code": "R95G42",
      "run_id": "drama-pipeline-2ed7d686ca5d56a4bfc48e91f40dcb2a",
      "state": "running",
      "takeover_generation": 0,
      "task_code": "BFFFBR",
      "task_id": "5e0d0bd2f84e451cadad918a9066ce7e",
      "writer_generation": 0
     },
     "fingerprint": "078cd183fb5fc65ea97424467c65483804aa5c3b50e63afb28bee26febf4192b",
     "input_revision": 1,
     "normalized_fingerprint": "078cd183fb5fc65ea97424467c65483804aa5c3b50e63afb28bee26febf4192b",
     "original_agent": "cd466dc3-e482-4750-b7bd-21f81c4a7c89",
     "phase": "ideas",
     "prechecked": false,
     "raw_fingerprint": "078cd183fb5fc65ea97424467c65483804aa5c3b50e63afb28bee26febf4192b",
     "receipt_id": "b96b4d57612e4479b616ae3a0d7fe28d",
     "reused": false,
     "run_code": "R95G42",
     "run_id": "drama-pipeline-2ed7d686ca5d56a4bfc48e91f40dcb2a",
     "submitted_by": "cd466dc3-e482-4750-b7bd-21f81c4a7c89",
     "task_code": "BFFFBR",
     "task_id": "5e0d0bd2f84e451cadad918a9066ce7e",
     "writer_generation": 0
    },
    "received_fingerprint": "078cd183fb5fc65ea97424467c65483804aa5c3b50e63afb28bee26febf4192b",
    "received_normalized_fingerprint": "078cd183fb5fc65ea97424467c65483804aa5c3b50e63afb28bee26febf4192b",
    "retryable": false,
    "same_content": false,
    "submitted_fingerprint": "395f6be35e31481012a1b46f2c6064a6727ebff8e5fb93bf2c0149f7a47a5402",
    "submitted_normalized_fingerprint": "395f6be35e31481012a1b46f2c6064a6727ebff8e5fb93bf2c0149f7a47a5402"
   },
   "isError": true
  }
 },
 "notifications": {
  "internal_run_id": "run-notify",
  "other_wakes": 0,
  "resolved": {
   "long": "run-notify",
   "run_code": "run-notify",
   "task_code": "run-notify"
  },
  "run_code": "XTVNPX",
  "target_wakes": 3,
  "task_codes": {
   "n1": "8EXRVS",
   "n2": "Y5QSRK",
   "n3": "PUUPMV"
  },
  "wake_key": "internal run id"
 },
 "receipt_fingerprint": {
  "check_same": {
   "auto_takeover": false,
   "check": {
    "phase": "ideas",
    "run_code": "2K7P72",
    "state": "received",
    "task_code": "NGHDSF",
    "task_id": "a59dea92ac0541aa819435997cade7a3"
   },
   "check_only": true,
   "checked_now": true,
   "content_match": "same",
   "content_verdict": {
    "content_match": "same",
    "invalid_content": null,
    "matched_by": "normalized",
    "normalized_fingerprint": "078cd183fb5fc65ea97424467c65483804aa5c3b50e63afb28bee26febf4192b",
    "raw_fingerprint": "078cd183fb5fc65ea97424467c65483804aa5c3b50e63afb28bee26febf4192b",
    "reason": "本次正文与已收稿件是同一份内容（写法归一后一致）",
    "reason_code": null,
    "receipt_id": "4fdd80d2106f418bac5e2b3f5271c681",
    "received_fingerprint": "078cd183fb5fc65ea97424467c65483804aa5c3b50e63afb28bee26febf4192b",
    "received_normalized_fingerprint": "078cd183fb5fc65ea97424467c65483804aa5c3b50e63afb28bee26febf4192b",
    "same_content": true,
    "submitted_fingerprint": "078cd183fb5fc65ea97424467c65483804aa5c3b50e63afb28bee26febf4192b",
    "submitted_normalized_fingerprint": "078cd183fb5fc65ea97424467c65483804aa5c3b50e63afb28bee26febf4192b"
   },
   "next_action": "已收稿，无需重复提交",
   "normalized_fingerprint": "078cd183fb5fc65ea97424467c65483804aa5c3b50e63afb28bee26febf4192b",
   "original_author": "88d1a786-1561-42f8-bfa9-ae4f3d5f23c4",
   "raw_fingerprint": "078cd183fb5fc65ea97424467c65483804aa5c3b50e63afb28bee26febf4192b",
   "reason": "本次正文与已收内容一致；沿用原回执，不签发新回执",
   "receipt": {
    "agent": "88d1a786-1561-42f8-bfa9-ae4f3d5f23c4",
    "code": "UTJSJA",
    "delivery": "document",
    "dispatch_binding": {
     "author": "88d1a786-1561-42f8-bfa9-ae4f3d5f23c4",
     "claimed": true,
     "claimed_at": 1797242579,
     "conversation": "parallel-chat",
     "delivery_mode": "document",
     "dispatcher": "parallel-chat",
     "established_at": 1797242579,
     "expired": false,
     "input_revision": 1,
     "original_author": "88d1a786-1561-42f8-bfa9-ae4f3d5f23c4",
     "run_code": "2K7P72",
     "run_id": "drama-pipeline-2ed7d686ca5d56a4bfc48e91f40dcb2a",
     "state": "running",
     "takeover_generation": 0,
     "task_code": "NGHDSF",
     "task_id": "a59dea92ac0541aa819435997cade7a3",
     "writer_generation": 0
    },
    "fingerprint": "078cd183fb5fc65ea97424467c65483804aa5c3b50e63afb28bee26febf4192b",
    "input_revision": 1,
    "normalized_fingerprint": "078cd183fb5fc65ea97424467c65483804aa5c3b50e63afb28bee26febf4192b",
    "original_agent": "88d1a786-1561-42f8-bfa9-ae4f3d5f23c4",
    "phase": "ideas",
    "prechecked": false,
    "raw_fingerprint": "078cd183fb5fc65ea97424467c65483804aa5c3b50e63afb28bee26febf4192b",
    "receipt_id": "4fdd80d2106f418bac5e2b3f5271c681",
    "reused": false,
    "run_code": "2K7P72",
    "run_id": "drama-pipeline-2ed7d686ca5d56a4bfc48e91f40dcb2a",
    "submitted_by": "88d1a786-1561-42f8-bfa9-ae4f3d5f23c4",
    "task_code": "NGHDSF",
    "task_id": "a59dea92ac0541aa819435997cade7a3",
    "writer_generation": 0
   },
   "received": true,
   "same_content": true,
   "stale_receipt": false,
   "state": "received",
   "state_label": "已收稿",
   "submitted_by": "88d1a786-1561-42f8-bfa9-ae4f3d5f23c4",
   "takeover": null,
   "valid": true,
   "writer_changes": []
  },
  "legacy_receipt": {
   "agent": "88d1a786-1561-42f8-bfa9-ae4f3d5f23c4",
   "code": "UTJSJA",
   "delivery": "document",
   "dispatch_binding": {
    "author": "88d1a786-1561-42f8-bfa9-ae4f3d5f23c4",
    "claimed": true,
    "claimed_at": 1797242579,
    "conversation": "parallel-chat",
    "delivery_mode": "document",
    "dispatcher": "parallel-chat",
    "established_at": 1797242579,
    "expired": false,
    "input_revision": 1,
    "original_author": "88d1a786-1561-42f8-bfa9-ae4f3d5f23c4",
    "run_code": "2K7P72",
    "run_id": "drama-pipeline-2ed7d686ca5d56a4bfc48e91f40dcb2a",
    "state": "running",
    "takeover_generation": 0,
    "task_code": "NGHDSF",
    "task_id": "a59dea92ac0541aa819435997cade7a3",
    "writer_generation": 0
   },
   "input_revision": 1,
   "original_agent": "88d1a786-1561-42f8-bfa9-ae4f3d5f23c4",
   "phase": "ideas",
   "prechecked": false,
   "receipt_id": "4fdd80d2106f418bac5e2b3f5271c681",
   "reused": false,
   "run_code": "2K7P72",
   "run_id": "drama-pipeline-2ed7d686ca5d56a4bfc48e91f40dcb2a",
   "submitted_by": "88d1a786-1561-42f8-bfa9-ae4f3d5f23c4",
   "task_code": "NGHDSF",
   "task_id": "a59dea92ac0541aa819435997cade7a3",
   "writer_generation": 0
  },
  "receipt": {
   "agent": "88d1a786-1561-42f8-bfa9-ae4f3d5f23c4",
   "code": "UTJSJA",
   "delivery": "document",
   "dispatch_binding": {
    "author": "88d1a786-1561-42f8-bfa9-ae4f3d5f23c4",
    "claimed": true,
    "claimed_at": 1797242579,
    "conversation": "parallel-chat",
    "delivery_mode": "document",
    "dispatcher": "parallel-chat",
    "established_at": 1797242579,
    "expired": false,
    "input_revision": 1,
    "original_author": "88d1a786-1561-42f8-bfa9-ae4f3d5f23c4",
    "run_code": "2K7P72",
    "run_id": "drama-pipeline-2ed7d686ca5d56a4bfc48e91f40dcb2a",
    "state": "running",
    "takeover_generation": 0,
    "task_code": "NGHDSF",
    "task_id": "a59dea92ac0541aa819435997cade7a3",
    "writer_generation": 0
   },
   "fingerprint": "078cd183fb5fc65ea97424467c65483804aa5c3b50e63afb28bee26febf4192b",
   "input_revision": 1,
   "normalized_fingerprint": "078cd183fb5fc65ea97424467c65483804aa5c3b50e63afb28bee26febf4192b",
   "original_agent": "88d1a786-1561-42f8-bfa9-ae4f3d5f23c4",
   "phase": "ideas",
   "prechecked": false,
   "raw_fingerprint": "078cd183fb5fc65ea97424467c65483804aa5c3b50e63afb28bee26febf4192b",
   "receipt_id": "4fdd80d2106f418bac5e2b3f5271c681",
   "reused": false,
   "run_code": "2K7P72",
   "run_id": "drama-pipeline-2ed7d686ca5d56a4bfc48e91f40dcb2a",
   "submitted_by": "88d1a786-1561-42f8-bfa9-ae4f3d5f23c4",
   "task_code": "NGHDSF",
   "task_id": "a59dea92ac0541aa819435997cade7a3",
   "writer_generation": 0
  },
  "received_fingerprint": "078cd183fb5fc65ea97424467c65483804aa5c3b50e63afb28bee26febf4192b",
  "snapshot_receipt": {
   "agent": "88d1a786-1561-42f8-bfa9-ae4f3d5f23c4",
   "code": "UTJSJA",
   "delivery": "document",
   "dispatch_binding": {
    "author": "88d1a786-1561-42f8-bfa9-ae4f3d5f23c4",
    "claimed": true,
    "claimed_at": 1797242579,
    "conversation": "parallel-chat",
    "delivery_mode": "document",
    "dispatcher": "parallel-chat",
    "established_at": 1797242579,
    "expired": false,
    "input_revision": 1,
    "original_author": "88d1a786-1561-42f8-bfa9-ae4f3d5f23c4",
    "run_code": "2K7P72",
    "run_id": "drama-pipeline-2ed7d686ca5d56a4bfc48e91f40dcb2a",
    "state": "running",
    "takeover_generation": 0,
    "task_code": "NGHDSF",
    "task_id": "a59dea92ac0541aa819435997cade7a3",
    "writer_generation": 0
   },
   "fingerprint": "078cd183fb5fc65ea97424467c65483804aa5c3b50e63afb28bee26febf4192b",
   "input_revision": 1,
   "normalized_fingerprint": "078cd183fb5fc65ea97424467c65483804aa5c3b50e63afb28bee26febf4192b",
   "original_agent": "88d1a786-1561-42f8-bfa9-ae4f3d5f23c4",
   "phase": "ideas",
   "prechecked": false,
   "raw_fingerprint": "078cd183fb5fc65ea97424467c65483804aa5c3b50e63afb28bee26febf4192b",
   "receipt_id": "4fdd80d2106f418bac5e2b3f5271c681",
   "reused": false,
   "run_code": "2K7P72",
   "run_id": "drama-pipeline-2ed7d686ca5d56a4bfc48e91f40dcb2a",
   "submitted_by": "88d1a786-1561-42f8-bfa9-ae4f3d5f23c4",
   "task_code": "NGHDSF",
   "task_id": "a59dea92ac0541aa819435997cade7a3",
   "writer_generation": 0
  },
  "submitted_fingerprint": "078cd183fb5fc65ea97424467c65483804aa5c3b50e63afb28bee26febf4192b"
 },
 "recovery_scope": {
  "aliases": [
   "only_current",
   "recover_only",
   "stop_after_release"
  ],
  "current_node": {
   "pause": null,
   "release_stop": {
    "at": 1,
    "downstream_started": false,
    "requested_stop": true,
    "task_id": "rel1"
   },
   "resume_scope": {
    "at": 1797242578,
    "by": "chat",
    "downstream_started": false,
    "note": "只恢复当前节点，放行即停，不连带启动分镜；需要继续连写时由用户明确恢复全流程",
    "run_id": "run-scope-only_current",
    "scope": "current_node",
    "task_id": "rel1"
   },
   "run_id": "run-scope-only_current",
   "status": "running"
  },
  "serial_skipped": {
   "at": 1797242578,
   "next_action": "需要继续连写时，由用户明确恢复全流程后按连写目标补开轮次",
   "reason": "恢复范围仅限当前节点，放行即停，未自动续写下一集或下游",
   "resume_scope": {
    "at": 1797242578,
    "by": "chat",
    "downstream_started": false,
    "note": "只恢复当前节点，放行即停，不连带启动分镜；需要继续连写时由用户明确恢复全流程",
    "run_id": "run-scope-stop_after_release",
    "scope": "current_node",
    "task_id": "rel1"
   }
  }
 },
 "staging": {
  "check": {
   "check_only": true,
   "checked": {
    "phase": "ideas",
    "state": "running",
    "task_id": "d49bfb4c43bb423b92865c128accac57"
   },
   "checked_now": true,
   "delivery_mode": "document",
   "dispatch_binding": {
    "author": "7e93088d-99d2-4fd3-8186-bd9195d911ad",
    "claimed": true,
    "claimed_at": 1797242578,
    "conversation": "parallel-chat",
    "delivery_mode": "document",
    "dispatcher": "parallel-chat",
    "established_at": 1797242578,
    "expired": false,
    "input_revision": 1,
    "original_author": "7e93088d-99d2-4fd3-8186-bd9195d911ad",
    "run_code": "MR4J3G",
    "run_id": "drama-pipeline-2ed7d686ca5d56a4bfc48e91f40dcb2a",
    "state": "running",
    "takeover_generation": 0,
    "task_code": "E5S5X8",
    "task_id": "d49bfb4c43bb423b92865c128accac57",
    "writer_generation": 0
   },
   "next_action": "正式交稿时平台会再次核对身份、版本和内容并签发回执",
   "note": "仅预检，未收稿：不写回执、不推进流程",
   "precheck": true,
   "reason": "格式与完整性检查通过，未保存交付也未签发回执",
   "receipt": null,
   "received": false,
   "state": "prechecked",
   "state_label": "已预检（未收稿）",
   "valid": true
  },
  "conflict": {
   "auto_retry_allowed": false,
   "candidates": [
    {
     "at": 1797242578,
     "author": "7e93088d-99d2-4fd3-8186-bd9195d911ad",
     "delivery_mode": "document",
     "fingerprint": "078cd183fb5fc65ea97424467c65483804aa5c3b50e63afb28bee26febf4192b",
     "id": "432bcc32af204057a5719d771f3c4c2e",
     "input_revision": 1,
     "reason_code": null,
     "retryable": false,
     "status": "staged",
     "superseded": false,
     "takeover_generation": 0,
     "task_id": "d49bfb4c43bb423b92865c128accac57"
    },
    {
     "at": 1797242578,
     "author": "7e93088d-99d2-4fd3-8186-bd9195d911ad",
     "delivery_mode": "document",
     "fingerprint": "6e401a6968dd9898f22d438270bd0b7ec2dc6f3f6a38a5c0a4dbc51110914164",
     "id": "45c580b70d9f4e37829e64cac6459327",
     "input_revision": 1,
     "reason_code": null,
     "retryable": false,
     "status": "staged",
     "superseded": false,
     "takeover_generation": 0,
     "task_id": "d49bfb4c43bb423b92865c128accac57"
    }
   ],
   "isolated": null,
   "needs_author_confirmation": true,
   "note": "暂存已登记，等待正式提交",
   "received": false,
   "retryable": false,
   "reused": false,
   "run_id": "drama-pipeline-2ed7d686ca5d56a4bfc48e91f40dcb2a",
   "staged": {
    "at": 1797242578,
    "author": "7e93088d-99d2-4fd3-8186-bd9195d911ad",
    "delivery_mode": "document",
    "fingerprint": "6e401a6968dd9898f22d438270bd0b7ec2dc6f3f6a38a5c0a4dbc51110914164",
    "id": "45c580b70d9f4e37829e64cac6459327",
    "input_revision": 1,
    "reason_code": null,
    "retryable": false,
    "status": "staged",
    "superseded": false,
    "takeover_generation": 0,
    "task_id": "d49bfb4c43bb423b92865c128accac57"
   },
   "task_code": "E5S5X8",
   "task_id": "d49bfb4c43bb423b92865c128accac57"
  },
  "duplicate": {
   "isolated": null,
   "needs_author_confirmation": false,
   "note": "同一任务同一修订已登记过同稿暂存，直接复用",
   "received": false,
   "retryable": false,
   "reused": true,
   "run_id": "drama-pipeline-2ed7d686ca5d56a4bfc48e91f40dcb2a",
   "staged": {
    "at": 1797242578,
    "author": "7e93088d-99d2-4fd3-8186-bd9195d911ad",
    "delivery_mode": "document",
    "fingerprint": "078cd183fb5fc65ea97424467c65483804aa5c3b50e63afb28bee26febf4192b",
    "id": "432bcc32af204057a5719d771f3c4c2e",
    "input_revision": 1,
    "reason_code": null,
    "retryable": false,
    "status": "staged",
    "superseded": false,
    "takeover_generation": 0,
    "task_id": "d49bfb4c43bb423b92865c128accac57"
   },
   "task_code": "E5S5X8",
   "task_id": "d49bfb4c43bb423b92865c128accac57"
  },
  "first": {
   "auto_retry_allowed": false,
   "candidates": [
    {
     "at": 1797242578,
     "author": "7e93088d-99d2-4fd3-8186-bd9195d911ad",
     "delivery_mode": "document",
     "fingerprint": "078cd183fb5fc65ea97424467c65483804aa5c3b50e63afb28bee26febf4192b",
     "id": "432bcc32af204057a5719d771f3c4c2e",
     "input_revision": 1,
     "reason_code": null,
     "retryable": false,
     "status": "staged",
     "superseded": false,
     "takeover_generation": 0,
     "task_id": "d49bfb4c43bb423b92865c128accac57"
    }
   ],
   "isolated": null,
   "needs_author_confirmation": false,
   "note": "暂存已登记，等待正式提交",
   "received": false,
   "retryable": false,
   "reused": false,
   "run_id": "drama-pipeline-2ed7d686ca5d56a4bfc48e91f40dcb2a",
   "staged": {
    "at": 1797242578,
    "author": "7e93088d-99d2-4fd3-8186-bd9195d911ad",
    "delivery_mode": "document",
    "fingerprint": "078cd183fb5fc65ea97424467c65483804aa5c3b50e63afb28bee26febf4192b",
    "id": "432bcc32af204057a5719d771f3c4c2e",
    "input_revision": 1,
    "reason_code": null,
    "retryable": false,
    "status": "staged",
    "superseded": false,
    "takeover_generation": 0,
    "task_id": "d49bfb4c43bb423b92865c128accac57"
   },
   "task_code": "E5S5X8",
   "task_id": "d49bfb4c43bb423b92865c128accac57"
  },
  "receipt": {
   "agent": "7e93088d-99d2-4fd3-8186-bd9195d911ad",
   "code": "EMQRCY",
   "delivery": "document",
   "dispatch_binding": {
    "author": "7e93088d-99d2-4fd3-8186-bd9195d911ad",
    "claimed": true,
    "claimed_at": 1797242578,
    "conversation": "parallel-chat",
    "delivery_mode": "document",
    "dispatcher": "parallel-chat",
    "established_at": 1797242578,
    "expired": false,
    "input_revision": 1,
    "original_author": "7e93088d-99d2-4fd3-8186-bd9195d911ad",
    "run_code": "MR4J3G",
    "run_id": "drama-pipeline-2ed7d686ca5d56a4bfc48e91f40dcb2a",
    "state": "running",
    "takeover_generation": 0,
    "task_code": "E5S5X8",
    "task_id": "d49bfb4c43bb423b92865c128accac57",
    "writer_generation": 0
   },
   "fingerprint": "078cd183fb5fc65ea97424467c65483804aa5c3b50e63afb28bee26febf4192b",
   "input_revision": 1,
   "normalized_fingerprint": "078cd183fb5fc65ea97424467c65483804aa5c3b50e63afb28bee26febf4192b",
   "original_agent": "7e93088d-99d2-4fd3-8186-bd9195d911ad",
   "phase": "ideas",
   "prechecked": false,
   "raw_fingerprint": "078cd183fb5fc65ea97424467c65483804aa5c3b50e63afb28bee26febf4192b",
   "receipt_id": "b6ace8fde4a44431bbf42f1b6b357f71",
   "reused": false,
   "run_code": "MR4J3G",
   "run_id": "drama-pipeline-2ed7d686ca5d56a4bfc48e91f40dcb2a",
   "submitted_by": "7e93088d-99d2-4fd3-8186-bd9195d911ad",
   "task_code": "E5S5X8",
   "task_id": "d49bfb4c43bb423b92865c128accac57",
   "writer_generation": 0
  }
 },
 "start_reuse": {
  "changed": {
   "blockers": [
    {
     "current_revision": 2,
     "field": "script_document_id",
     "label": "采用剧本",
     "message": "采用剧本版本已变化：原轮次按第1版开工，现在是第2版",
     "previous_revision": 1,
     "reason_code": "revision_changed"
    }
   ],
   "continue": {
    "action": "resume",
    "note": "仅在用户明确继续旧进度时使用；不要为绕过版本变化自动接续",
    "run_id": "drama-pipeline-2ed7d686ca5d56a4bfc48e91f40dcb2a"
   },
   "duplicate": true,
   "existing_round": {
    "in_progress": true,
    "run_code": "WCTT6R",
    "run_id": "drama-pipeline-2ed7d686ca5d56a4bfc48e91f40dcb2a",
    "status": "running"
   },
   "input_changed": true,
   "missing": [
    "采用剧本版本已变化：原轮次按第1版开工，现在是第2版"
   ],
   "next_action": "请按当前资料重新预览再开工；确实要用旧进度时，由用户明确继续原轮次",
   "reason": "本次开工依据与原轮次不同：不能直接沿用原轮次进度",
   "reason_code": "INPUT_VERSION_CHANGED",
   "reused": false,
   "run_code": "WCTT6R",
   "run_id": "drama-pipeline-2ed7d686ca5d56a4bfc48e91f40dcb2a",
   "stage": null,
   "status": "waiting"
  },
  "idempotent": {
   "reused": true,
   "run_id": "drama-pipeline-2ed7d686ca5d56a4bfc48e91f40dcb2a",
   "stage": "director",
   "status": "running"
  }
 }
};

const parent = {id: 'main-chat'};
const spool = fileURLToPath(new URL('../temp/', import.meta.url));
const contractPath = join(spool, 'drama-cross-entry-contract.json');

/** 两处已知契约差异已修复，用例按正式断言运行；不再保留严格模式开关与 TODO 放行。 */

const CASES = await loadContract();
const contractLabel = CASES.__source === 'captured'
  ? 'temp/drama-cross-entry-contract.json（后端实跑捕获）'
  : '内嵌冻结快照';

async function loadContract() {
  try {
    const parsed = JSON.parse(await readFile(contractPath, 'utf8'));
    return {...contractCase(parsed), __source: 'captured'};
  } catch {
    return {...RECORDED, __source: 'recorded'};
  }
}

/** 后端捕获文件按 cases 分节；兼容内嵌快照的扁平结构。 */
function contractCase(parsed) {
  if (!parsed?.cases) return parsed;
  const cases = parsed.cases;
  return {backend: parsed.backend ?? {}, late_submission: cases.late_submission,
    staging: cases.staging, mismatch: cases.mismatch, notifications: cases.notifications,
    recovery_scope: cases.recovery_scope, start_reuse: cases.start_reuse,
    image_review: cases.image_review, receipt_fingerprint: cases.receipt_fingerprint};
}

// ---------------------------------------------------------------- 契约字段：两端同名同义

test(`跨入口契约字段在平台响应与插件判定之间同名同义（${contractLabel}）`, () => {
  const late = CASES.late_submission;
  // 叫停后迟到交稿：平台明确“没收稿、只保存待处理、不可自动重试”，插件要按这些字段判断。
  for (const key of ['received', 'held', 'saved_pending', 'state', 'state_label', 'reason',
    'retryable', 'auto_retry_allowed', 'receipt', 'pending', 'held_count', 'next_action',
    'reason_code']) {
    assert.ok(key in late.submit, `迟到交稿响应缺字段 ${key}`);
  }
  assert.equal(late.submit.received, false);
  assert.equal(late.submit.held, true);
  assert.equal(late.submit.saved_pending, true);
  assert.equal(late.submit.receipt, null);
  assert.equal(late.submit.pending.status, 'pending_user_stop');
  assert.equal(late.submit.pending.fingerprint, CASES.backend.sample_fingerprint,
    '待处理内容指纹与平台内容摘要同口径');
  for (const key of ['valid', 'received', 'state', 'state_label', 'checked_now',
    'user_stopped', 'reason_code', 'code', 'stop']) {
    assert.ok(key in late.check, `叫停预检响应缺字段 ${key}`);
  }
  assert.equal(late.check.user_stopped, true);
  assert.equal(late.check.state, 'manual_stop');
  assert.equal(late.check.code, 'WORKFLOW_STOPPED');

  // 首次暂存：只是登记，不能当隔离或已收稿。
  for (const key of ['received', 'reused', 'staged', 'isolated', 'retryable',
    'auto_retry_allowed', 'needs_author_confirmation', 'note']) {
    assert.ok(key in CASES.staging.first, `暂存响应缺字段 ${key}`);
  }
  assert.equal(CASES.staging.first.received, false);
  assert.equal(CASES.staging.first.isolated, null);
  assert.equal(CASES.staging.first.staged.fingerprint, CASES.backend.sample_fingerprint);
  assert.equal(CASES.staging.duplicate.reused, true);
  assert.equal(CASES.staging.conflict.needs_author_confirmation, true);
  assert.ok(CASES.staging.conflict.candidates.length >= 2, '多候选要原样返回候选清单');
  const receipt = CASES.staging.receipt;
  for (const key of ['receipt_id', 'run_id', 'task_id', 'task_code', 'phase', 'fingerprint',
    'raw_fingerprint', 'normalized_fingerprint', 'prechecked']) {
    assert.ok(key in receipt, `回执缺字段 ${key}`);
  }
  assert.equal(receipt.fingerprint, CASES.backend.sample_fingerprint);
  assert.equal(receipt.raw_fingerprint, CASES.backend.sample_fingerprint);

  // 已收任务同稿/异稿：同稿给 receipt，异稿给旧回执 + 冲突字段。
  for (const key of ['valid', 'received', 'same_content', 'content_match', 'content_verdict',
    'receipt', 'state']) {
    assert.ok(key in CASES.mismatch.check_same, `同稿预检缺字段 ${key}`);
  }
  for (const key of ['valid', 'received', 'already_received', 'stale_receipt', 'same_content',
    'content_match', 'reason_code', 'received_receipt', 'content_verdict', 'conflict']) {
    assert.ok(key in CASES.mismatch.check_different, `异稿预检缺字段 ${key}`);
  }
  assert.equal(CASES.mismatch.check_different.conflict.code, 'ALREADY_RECEIVED');
  assert.notEqual(CASES.mismatch.check_different.content_verdict.submitted_fingerprint,
    CASES.mismatch.check_different.content_verdict.received_fingerprint,
    '不同稿的两侧指纹必须不同');

  // 正式提交异稿：平台用错误信封返回旧回执，插件不能把它当成功。
  const rejected = CASES.mismatch.submit_different_error;
  assert.equal(rejected.isError, true);
  assert.equal(rejected.error.code, 'ALREADY_RECEIVED');
  assert.ok(rejected.error.receipt?.receipt_id, '错误详情要带原回执编号');
  assert.equal(rejected.error.needs_author_confirmation, true);
  assert.equal(rejected.error.reason_code, 'superseded');

  // 开工复用：改资料后是“同一对话旧轮次资料变了”，不是其他会话在途。
  const changed = CASES.start_reuse.changed;
  for (const key of ['status', 'reused', 'input_changed', 'duplicate', 'existing_round',
    'blockers', 'missing', 'reason_code', 'continue', 'next_action']) {
    assert.ok(key in changed, `差异开工响应缺字段 ${key}`);
  }
  assert.equal(changed.status, 'waiting');
  assert.equal(changed.reused, false);
  assert.equal(changed.input_changed, true);
  assert.equal(changed.reason_code, 'INPUT_VERSION_CHANGED');
  assert.equal(changed.existing_round.run_id, CASES.start_reuse.idempotent.run_id,
    '差异视图里的在途轮次就是本对话自己的原轮次');
  assert.equal(changed.continue.action, 'resume');
  assert.equal(CASES.start_reuse.idempotent.reused, true);

  // 单节点恢复：三种拼写都等价，范围落在当前节点，下游不启动。
  const scopeView = CASES.recovery_scope.current_node;
  assert.deepEqual(CASES.backend.recover_scope_aliases.slice().sort(),
    ['only_current', 'recover_only', 'stop_after_release']);
  assert.equal(scopeView.resume_scope.scope, 'current_node');
  assert.equal(scopeView.resume_scope.downstream_started, false);
  assert.equal(scopeView.resume_scope.task_id, 'rel1');
  assert.ok(scopeView.release_stop, '本次恢复仍保留放行即停记录');
  assert.equal(CASES.recovery_scope.serial_skipped.resume_scope.scope, 'current_node');
  assert.match(CASES.recovery_scope.serial_skipped.reason, /未自动续写/);

  // 短编号通知：三种写法解析到同一内部轮次，其他轮次不被唤醒。
  assert.equal(CASES.notifications.resolved.long, CASES.notifications.internal_run_id);
  assert.equal(CASES.notifications.resolved.run_code, CASES.notifications.internal_run_id);
  assert.equal(CASES.notifications.resolved.task_code, CASES.notifications.internal_run_id);
  assert.ok(CASES.notifications.target_wakes >= 3, '同一轮次三个任务各一次通知');
  assert.equal(CASES.notifications.other_wakes, 0, '其他轮次不被唤醒');

  // 图片审核归属：废弃轮不占图片，有效轮被选中且可复用。
  assert.equal(CASES.image_review.valid_round.run_id, CASES.image_review.owner_run);
  assert.equal(CASES.image_review.reused_round.run_id, CASES.image_review.valid_round.run_id);
  assert.equal(CASES.image_review.owner_conversation, 'native-chat');

  // 回执指纹：快照回执与提交回执同字段同名；历史回执缺指纹时插件按预检结论回退。
  const fp = CASES.receipt_fingerprint;
  for (const key of ['fingerprint', 'raw_fingerprint', 'normalized_fingerprint']) {
    assert.equal(fp.snapshot_receipt[key], fp.receipt[key], `快照回执的 ${key} 应与提交回执一致`);
  }
  for (const key of ['fingerprint', 'raw_fingerprint', 'normalized_fingerprint']) {
    assert.equal(key in fp.legacy_receipt, false, `历史回执模拟应缺 ${key}`);
  }
  assert.equal(fp.receipt.fingerprint, fp.submitted_fingerprint);
  assert.equal(fp.check_same.content_verdict.matched_by, 'normalized');
});

// ---------------------------------------------------------------- 叫停后迟到交稿

test('叫停后迟到交稿：平台只保存为待处理内容，插件不得显示已收稿也不得自动重试', async () => {
  const runId = newRunId();
  const toolTask = newTaskId();
  const toolCode = newShortCode();
  const documentTask = newTaskId();
  const documentCode = newShortCode();
  const author = 'late-submission-author';
  const platform = mockPlatform(({name}) => {
    if (name === 'stage') return ok(CASES.staging.first);
    if (name === 'check') return ok(CASES.late_submission.check);
    if (name === 'submit') return ok(CASES.late_submission.submit);
    if (name === 'snapshot') return ok({receipts: []});
    if (name === 'fail') return ok({});
    throw new Error(`Unexpected endpoint ${name}`);
  });
  try {
    const tools = new Map();
    freshApply(tools, {native: {rootOf: () => parent, resolveMaxDepth: () => 2}});
    const submitTool = tools.get('woai_submit_director_task');
    // 1）工具交付：收尾只看回执编号的旧口径会把待处理结果说成已收稿。
    await writeBinding(bindingFixture({runId, taskId: toolTask, taskCode: toolCode, author,
      deliveryMode: 'tool'}));
    const result = await submitTool.execute(
      {task_id: toolCode, result: CASES.backend.sample_result, formal_submit: true},
      {agent: {id: author}, signal: AbortSignal.timeout(5000)});
    assert.equal(platform.calls.filter(call => call.name === 'submit').length, 1,
      '叫停期间迟到交稿只发送一次，不自动重试');
    assert.equal(result.received, false, '平台明确未收稿，插件结果不能写成已收');
    assert.equal(result.held, true, '平台明确登记为待处理内容');
    assert.equal(result.receipt, null, '平台没有签发回执，不能造出回执');
    assert.doesNotMatch(result.status_text, /已收稿/,
      '平台没收稿、只保存为待处理，插件不得显示已收稿');
    assert.match(result.status_text, /待处理|已保存/,
      '要告诉用户正文已保存为待处理内容，等用户继续后再收稿');
    assert.match(result.status_text, /叫停/, '要说明本轮已被用户叫停');
    assert.match(result.status_text, /不要重试|不重试/, '不得引导用户或插件自动重试');
    assert.match(result.status_text, /不是.*失败|不算.*失败|不要当成交稿失败/, '不能当成交稿失败');
    assert.equal((await waitReceiptRecord(runId, toolTask, 'held')).state, 'held',
      '工具交付的收件状态要留成待处理，不能记成已收稿');

    // 2）文档交付：同根因，收尾按回执编号判断也会误报已收稿。
    await writeBinding(bindingFixture({runId, taskId: documentTask, taskCode: documentCode, author,
      deliveryMode: 'document'}));
    const document = await submitTool.execute(
      {task_id: documentCode, result: JSON.stringify(CASES.backend.sample_result), formal_submit: true},
      {agent: {id: author}, signal: AbortSignal.timeout(5000)});
    assert.equal(document.received, false, '文档交付同样未收稿');
    assert.equal(document.held, true);
    assert.doesNotMatch(document.status_text, /已收稿/,
      '文档交付不得显示“已收稿：已正式收稿并取得回执”');
    assert.match(document.status_text, /待处理|已保存/);
    assert.doesNotMatch(document.status_text, /缺回执/, '不能把待处理说成“已收稿但缺回执”');
    assert.equal((await waitReceiptRecord(runId, documentTask, 'held')).state, 'held');
    assert.equal(platform.calls.filter(call => call.name === 'submit').length, 2,
      '两种交付各只发送一次，都不自动重试');
  } finally {
    platform.restore();
    await cleanupRunFiles(runId);
  }
});

// ---------------------------------------------------------------- 首次暂存

test('首次暂存只是登记：按真实平台结构继续预检和正式提交，不误判已隔离', async () => {
  const runId = newRunId();
  const author = 'stage-author';
  const firstTask = newTaskId();
  const firstCode = newShortCode();
  const candidateTask = newTaskId();
  const candidateCode = newShortCode();
  let stages = 0;
  let checks = 0;
  let submits = 0;
  let conflictMode = false;
  const platform = mockPlatform(({name, body}) => {
    if (name === 'stage') {
      stages += 1;
      if (conflictMode || body.task_id === candidateTask) return ok(CASES.staging.conflict);
      return ok(CASES.staging.first);
    }
    if (name === 'check') {
      checks += 1;
      return ok(CASES.staging.check);
    }
    if (name === 'submit') {
      submits += 1;
      return ok({...CASES.staging.receipt, task_id: body.task_id, run_id: runId});
    }
    if (name === 'fail') return ok({});
    throw new Error(`Unexpected endpoint ${name}`);
  });
  try {
    const tools = new Map();
    freshApply(tools, {native: {rootOf: () => parent, resolveMaxDepth: () => 2}});
    const submitTool = tools.get('woai_submit_director_task');
    await writeBinding(bindingFixture({runId, taskId: firstTask, taskCode: firstCode, author,
      deliveryMode: 'tool'}));
    const result = await submitTool.execute(
      {task_id: firstCode, result: CASES.backend.sample_result, formal_submit: true},
      {agent: {id: author}, signal: AbortSignal.timeout(5000)});
    assert.equal(stages, 1, '首次暂存只登记一次');
    assert.equal(checks, 1, '暂存之后必须继续预检');
    assert.equal(submits, 1, '暂存成功后必须继续正式提交');
    assert.equal(result.receipt_id, CASES.staging.receipt.receipt_id);
    assert.match(result.status_text, /已收稿/);
    assert.doesNotMatch(result.status_text, /隔离/, '正常暂存不是隔离');

    // 多候选：平台要求原作者确认时停在等待，不预检、不提交。
    conflictMode = true;
    await writeBinding(bindingFixture({runId, taskId: candidateTask, taskCode: candidateCode,
      author, deliveryMode: 'tool'}));
    const checksBefore = checks;
    const submitsBefore = submits;
    const waiting = await submitTool.execute(
      {task_id: candidateCode, result: {'另一版': true}, formal_submit: true},
      {agent: {id: author}, signal: AbortSignal.timeout(5000)});
    assert.equal(waiting.needs_author_confirmation, true, '多候选必须交给原作者确认');
    assert.match(waiting.status_text, /多份不同候选|尚未正式收稿/);
    assert.equal(checks, checksBefore, '多候选不再预检');
    assert.equal(submits, submitsBefore, '多候选不自动提交');
  } finally {
    platform.restore();
    await cleanupRunFiles(runId);
  }
});

// ---------------------------------------------------------------- 同稿 / 异稿预检

test('已收任务同稿与异稿：同稿沿用原回执，异稿明确未收稿且旧回执只作参考', async () => {
  const runId = newRunId();
  const taskId = newTaskId();
  const taskCode = newShortCode();
  const author = 'check-author';
  const platform = mockPlatform(({name, body}) => {
    if (name === 'check') {
      return ok(body.result?.marker === 'different'
        ? CASES.mismatch.check_different : CASES.mismatch.check_same);
    }
    if (name === 'fail') return ok({});
    throw new Error(`Unexpected endpoint ${name}`);
  });
  try {
    const tools = new Map();
    freshApply(tools, {native: {rootOf: () => parent, resolveMaxDepth: () => 2}});
    await writeBinding(bindingFixture({runId, taskId, taskCode, author, deliveryMode: 'tool'}));
    const submitTool = tools.get('woai_submit_director_task');

    const same = await submitTool.execute(
      {task_id: taskCode, result: {marker: 'same'}, check_only: true},
      {agent: {id: author}, signal: AbortSignal.timeout(5000)});
    assert.equal(same.check_passed, false, '已收稿的同一份稿不能再算新通过');
    assert.equal(same.same_content, true);
    assert.equal(same.receipt_id, CASES.mismatch.check_same.receipt.receipt_id);
    assert.match(same.status_text, /同一份稿/);
    assert.match(same.status_text, /未新增收稿/);

    const different = await submitTool.execute(
      {task_id: taskCode, result: {marker: 'different'}, check_only: true},
      {agent: {id: author}, signal: AbortSignal.timeout(5000)});
    assert.equal(different.check_passed, false, '不同内容不能按已收稿通过');
    assert.equal(different.same_content, false);
    assert.equal(different.receipt, null, '不同稿不能把旧回执当作本次回执');
    assert.equal(different.existing_receipt?.receipt_id,
      CASES.mismatch.check_different.received_receipt.receipt_id,
      '旧回执编号来自平台 received_receipt 字段，只作差异参考');
    assert.equal(different.submitted_fingerprint,
      CASES.mismatch.check_different.content_verdict.submitted_fingerprint,
      '本次内容指纹来自平台 content_verdict');
    assert.equal(different.received_fingerprint, CASES.backend.sample_fingerprint);
    assert.match(different.status_text, /另一份稿/);
    assert.match(different.status_text, /未收稿/);
    assert.match(different.status_text, /旧回执/);
    assert.ok(platform.calls.every(call => !['stage', 'submit'].includes(call.name)),
      '预检不写入也不提交');
  } finally {
    platform.restore();
    await cleanupRunFiles(runId);
  }
});

// ---------------------------------------------------------------- 异稿正式提交错误

test('已收任务再交异稿：平台旧回执错误原样返回，插件不得报本次成功', async () => {
  const runId = newRunId();
  const taskId = newTaskId();
  const taskCode = newShortCode();
  const author = 'conflict-author';
  const platform = mockPlatform(({name}) => {
    if (name === 'stage') return ok(CASES.staging.first);
    if (name === 'check') return ok(CASES.mismatch.check_different);
    if (name === 'submit') return Response.json(CASES.mismatch.submit_different_error);
    if (name === 'fail') return ok({});
    throw new Error(`Unexpected endpoint ${name}`);
  });
  try {
    const tools = new Map();
    freshApply(tools, {native: {rootOf: () => parent, resolveMaxDepth: () => 2}});
    await writeBinding(bindingFixture({runId, taskId, taskCode, author, deliveryMode: 'tool'}));
    await assert.rejects(
      tools.get('woai_submit_director_task').execute(
        {task_id: taskCode, result: {'另一版': true}, formal_submit: true},
        {agent: {id: author}, signal: AbortSignal.timeout(5000)}),
      error => error.code === 'ALREADY_RECEIVED'
        && /本次正文没有写入/.test(error.message)
        && error.message.includes(CASES.mismatch.submit_different_error.error.receipt.receipt_id),
      '异稿必须按平台冲突错误拒绝，并保留原回执编号');
    assert.equal(platform.calls.filter(call => call.name === 'submit').length, 1);
  } finally {
    platform.restore();
    await cleanupRunFiles(runId);
  }
});

// ---------------------------------------------------------------- 单节点恢复

test('单节点恢复：插件发送平台认可的三种拼写，恢复范围按当前节点原样透传', async () => {
  // 平台视图字段原样使用捕获值；轮次编号换成格式合法的随机编号，供插件定位与绑定。
  const longRunId = newRunId();
  const taskId = newTaskId();
  const taskCode = newShortCode();
  const shortCode = newShortCode();
  const author = 'recover-author';
  const platform = mockPlatform(({name}) => {
    if (name === 'resume') {
      // 只替换轮次编号，并把状态改成暂停以避免真实事件流；其余字段就是平台捕获值。
      return ok({...CASES.recovery_scope.current_node, run_id: longRunId, code: shortCode,
        status: 'paused'});
    }
    if (name === 'check') return ok(CASES.staging.check);
    if (name === 'fail') return ok({});
    throw new Error(`Unexpected endpoint ${name}`);
  });
  try {
    const tools = new Map();
    freshApply(tools, {native: {rootOf: () => parent, resolveMaxDepth: () => 2}});
    const resumed = await tools.get('woai_run_director_workflow').execute(
      {...platformScope, run_id: shortCode, recover_only: true},
      {agent: parent, rootCallId: 'recover-cross-entry', signal: AbortSignal.timeout(5000)});
    const resumeBody = platform.calls.find(call => call.name === 'resume').body;
    for (const alias of CASES.backend.recover_scope_aliases) {
      assert.equal(resumeBody[alias], true, `恢复请求必须带平台认可的 ${alias} 拼写`);
    }
    assert.equal(resumed.resume_scope.scope, 'current_node');
    assert.equal(resumed.resume_scope.downstream_started, false);
    assert.ok(resumed.release_stop, '捕获视图里的放行即停记录原样带回');

    await writeBinding(bindingFixture({runId: longRunId, taskId, taskCode, author,
      deliveryMode: 'tool'}));
    await tools.get('woai_submit_director_task').execute(
      {task_id: taskCode, result: {'结论': 'pass'}, check_only: true},
      {agent: {id: author}, signal: AbortSignal.timeout(5000)});
    const checkBody = platform.calls.find(call => call.name === 'check').body;
    assert.equal(checkBody.stop_after_release, true,
      '按平台内部编号登记的恢复范围要作用到后续交稿：放行即停');
  } finally {
    platform.restore();
    await cleanupRunFiles(longRunId);
  }
});

// ---------------------------------------------------------------- 开工复用

test('改资料重开：平台返回等待与差异，插件不得说成其他会话在途轮次', async () => {
  const tools = new Map();
  const agent = modelAgent();
  const {llm, calls: catalogCalls} = modelHost();
  void catalogCalls;
  const platform = mockPlatform(({name, body}) => {
    if (name === 'start') {
      return ok(body.request_id === 'changed-request'
        ? CASES.start_reuse.changed : CASES.start_reuse.idempotent);
    }
    if (name === 'fail') return ok({});
    throw new Error(`Unexpected endpoint ${name}`);
  });
  try {
    apply({get: key => key === 'subagents' ? {rootOf: () => agent, resolveMaxDepth: () => 2}
      : key === 'llm' ? llm : undefined, on() {},
    tools: {register: tool => tools.set(tool.name, tool)}});
    const run = tools.get('woai_run_director_workflow');

    const idempotent = await run.execute({...platformScope, action: 'preview', stage: 'director',
      script_document_id: 'adopted', revision: 1},
      {agent, rootCallId: 'same-request', signal: AbortSignal.timeout(5000)});
    assert.equal(idempotent.reused, true);
    assert.match(idempotent.note, /沿用/, '同请求幂等复用时明确标出沿用');

    const changed = await run.execute({...platformScope, action: 'preview', stage: 'director',
      script_document_id: 'adopted', revision: 2},
      {agent, rootCallId: 'changed-request', signal: AbortSignal.timeout(5000)});
    assert.equal(changed.status, 'waiting');
    assert.equal(changed.input_changed, true, '平台已明确是本次资料变了');
    assert.equal(changed.reason_code, 'INPUT_VERSION_CHANGED');
    assert.doesNotMatch(changed.note ?? '', /其他会话/,
      '这是本对话原轮次的资料变化，不是其他会话在途');
    assert.equal(changed.run_id, CASES.start_reuse.changed.run_id,
      '差异视图要保留本对话原轮次，便于用户明确继续');
    assert.equal(changed.existing_round?.run_id, CASES.start_reuse.changed.existing_round.run_id);
    assert.equal(changed.continue?.action, 'resume', '要保留“继续原轮次”入口');
    assert.match(changed.note ?? '', /资料已变化|资料变了/, '要点明是本对话原轮次的资料变化');
    assert.match(changed.note ?? '', /继续原轮次|重新预览/, '要给出可执行下一步');
  } finally {
    platform.restore();
  }
});

// ---------------------------------------------------------------- 回执指纹回读

test('提交响应丢失回读：平台回执原始指纹与插件算法同口径，缺指纹时按预检结论回退', async () => {
  const runId = newRunId();
  const author = 'readback-author';
  const sameTask = newTaskId();
  const sameCode = newShortCode();
  const legacyTask = newTaskId();
  const legacyCode = newShortCode();
  let mode = 'raw';
  let legacyChecks = 0;
  const platform = mockPlatform(({name, body}) => {
    if (name === 'stage') return ok(CASES.staging.first);
    if (name === 'submit') throw new TypeError('fetch failed');
    if (name === 'snapshot') {
      const receipt = mode === 'raw'
        ? {...CASES.receipt_fingerprint.snapshot_receipt, task_id: body.task_id, run_id: runId}
        : {...CASES.receipt_fingerprint.legacy_receipt, task_id: body.task_id, run_id: runId};
      return ok({...platformScope, run_id: runId, receipts: [receipt]});
    }
    if (name === 'check') {
      // 正式提交前预检：正常、未收稿；回读时平台按同稿判定。
      if (mode === 'legacy') {
        legacyChecks += 1;
        return ok(legacyChecks === 1
          ? CASES.staging.check : CASES.receipt_fingerprint.check_same);
      }
      return ok(CASES.staging.check);
    }
    if (name === 'fail') return ok({});
    throw new Error(`Unexpected endpoint ${name}`);
  });
  try {
    const tools = new Map();
    freshApply(tools, {native: {rootOf: () => parent, resolveMaxDepth: () => 2}});
    const submitTool = tools.get('woai_submit_director_task');
    // 平台回执里的原始指纹是后端捕获值；插件用同一份正文重算后必须相等。
    await writeBinding(bindingFixture({runId, taskId: sameTask, taskCode: sameCode, author,
      deliveryMode: 'tool'}));
    const confirmed = await submitTool.execute(
      {task_id: sameCode, result: CASES.backend.sample_result, formal_submit: true},
      {agent: {id: author}, signal: AbortSignal.timeout(5000)});
    assert.equal(confirmed.readback, true, '指纹一致才按回读确认已收稿');
    assert.equal(confirmed.receipt_state, 'received');
    assert.equal(confirmed.content_verdict?.matched_by, 'raw',
      '插件重算的原始指纹与平台回执 fingerprint 相等，说明两端同口径');

    // 历史回执没有内容指纹：不认回读相同，交回平台预检结论判断。
    mode = 'legacy';
    await writeBinding(bindingFixture({runId, taskId: legacyTask, taskCode: legacyCode, author,
      deliveryMode: 'tool'}));
    const fallback = await submitTool.execute(
      {task_id: legacyCode, result: CASES.backend.sample_result, formal_submit: true},
      {agent: {id: author}, signal: AbortSignal.timeout(5000)});
    assert.equal(fallback.readback, true, '平台预检判定同稿时按预检结论回退确认');
    assert.equal(fallback.receipt_state, 'received');
    assert.notEqual(fallback.content_verdict?.matched_by, 'raw');
  } finally {
    platform.restore();
    await cleanupRunFiles(runId);
  }
});

// ---------------------------------------------------------------- 工具环境与桩

const platformScope = {project_id: 'project', episode_id: 'episode'};

/** 启动引导：声明暂存与恢复入口，版本口径取冻结值。 */
function bootstrap() {
  return Response.json({token: 'test', delivery_stage: true, delivery_recovery: true,
    features: ['delivery_stage'], workflow_version: '1.6.2',
    plugin_compat: {min_plugin_version: '1.0.0', max_plugin_version: '1.99.99',
      max_is_inclusive: true, compatible_major: '1'}});
}

const ok = data => Response.json({ok: true, data});

/** 平台桩：把契约里的真实响应结构按入口原样返回，并记录插件实际发出的请求体。 */
function mockPlatform(handler) {
  const calls = [];
  const original = globalThis.fetch;
  globalThis.fetch = async (url, options = {}) => {
    const path = new URL(url).pathname;
    if (path === '/api/bootstrap') return bootstrap();
    const body = JSON.parse(options.body ?? '{}');
    const name = path.split('/').at(-1);
    calls.push({name, path, body});
    return handler({name, path, body});
  };
  return {calls, restore() {
    globalThis.fetch = original;
  }};
}

const shortAlphabet = '23456789ABCDEFGHJKMNPQRSTUVWXYZ';
function newShortCode() {
  let code = '';
  for (let index = 0; index < 6; index += 1) {
    code += shortAlphabet[Math.floor(Math.random() * shortAlphabet.length)];
  }
  return code;
}
const newRunId = () => `drama-pipeline-${randomUUID().replace(/-/g, '')}`;
const newTaskId = () => randomUUID().replace(/-/g, '');

function bindingFixture({runId, taskId, taskCode, author, conversation = parent.id,
  revision = 1, deliveryMode = 'tool', claimed = true, generation = 0}) {
  return {run_id: runId, task_id: taskId, ...(taskCode ? {task_short_id: taskCode} : {}),
    conversation, author, dispatcher: conversation, takeover_generation: generation,
    claimed, delivery_mode: deliveryMode, input_revision: revision,
    established_at: new Date().toISOString()};
}

const bindingPath = binding => join(spool, `${binding.run_id}-派工绑定-${binding.task_id}.json`);
const writeBinding = async binding => {
  await writeFile(bindingPath(binding), JSON.stringify(binding), 'utf8');
};

function freshApply(tools, {jobs, native} = {}) {
  apply({get: key => key === 'subagents' ? native : key === 'jobs' ? jobs : undefined, on() {},
    tools: {register: tool => tools.set(tool.name, tool)}});
}

async function cleanupRunFiles(...runIds) {
  for (const name of await readdir(spool)) {
    if (runIds.some(runId => name.startsWith(runId))) await unlink(join(spool, name)).catch(() => {});
  }
}

for (const mode of ['pending', 'reused', 'different', 'paused']) {
  test('正式回执后监督缺失：' + mode + '，只恢复本人可续作的原轮次', async () => {
    const runId = newRunId(), taskId = newTaskId(), taskCode = newShortCode();
    const owner = 'sub-driver-' + randomUUID().slice(0, 8);
    const author = mode === 'different' ? 'someone-else' : owner;
    const agent = {id: author, status: 'idle'}, root = {id: 'root-' + owner};
    const next = {task_id: newTaskId(), task_code: newShortCode(), state: 'ready',
      phase: 'production_review', claimed: false, agent: 'independent-reviewer'};
    const binding = bindingFixture({runId, taskId, taskCode, author, conversation: owner});
    const receipt = {run_id: runId, task_id: taskId, receipt_id: 'receipt-' + taskId,
      reused: mode === 'reused', submitted_by: author, dispatch_binding: binding,
      paused: mode === 'paused', eligibility: {advance: {allowed: mode !== 'paused'}},
      supervision: {watch: {active: false, exit_reason: null}},
      waiting: {state: 'no_executor', reason_code: 'NO_ACTIVE_SUPERVISOR',
        responsible: {dispatcher: owner}, recovery_situation: {next_task: next}}};
    const platform = mockPlatform(({name}) => {
      if (name === 'stage') return ok(CASES.staging.first);
      if (name === 'check') return ok(CASES.staging.check);
      if (name === 'submit') return ok(receipt);
      if (name === 'director-recovery-events') return new Response('not found', {status: 404});
      // 模拟正式回执之后、重连之前用户主动停机。必须按新状态停止。
      if (name === 'recover') return ok({run_id: runId, status: 'paused', dispatcher: owner,
        blocked_by: ['USER_STOPPED'], next_task: next, eligibility: {advance: {allowed: false}}});
      throw new Error('不允许的调用：' + name);
    });
    try {
      const tools = new Map();
      freshApply(tools, {native: {rootOf: () => root, resolveMaxDepth: () => 2}});
      await writeBinding(binding);
      const result = await tools.get('woai_submit_director_task').execute(
        {task_id: taskCode, result: CASES.backend.sample_result, formal_submit: true},
        {agent, signal: AbortSignal.timeout(5000)});
      assert.equal(result.receipt_id, receipt.receipt_id);
      await new Promise(resolve => setTimeout(resolve, 300));
      const lookup = platform.calls.filter(item => item.name === 'recover');
      assert.equal(lookup.length, mode === 'pending' ? 1 : 0);
      if (mode === 'pending') {
        assert.equal(lookup[0].body.conversation, owner);
        assert.equal(lookup[0].body.task_id, next.task_id);
        assert.equal(lookup[0].path.includes(runId), true);
      }
      assert.equal(platform.calls.filter(item => item.name === 'submit').length, 1);
      assert.equal(platform.calls.some(item => ['claim', 'resume', 'transfer', 'watch'].includes(item.name)), false);
    } finally {
      platform.restore();
    }
  });
}

/** 收件状态异步落盘：等指定状态出现再核对，避免刚提交就读到上一状态。 */
async function waitReceiptRecord(runId, taskId, state) {
  const file = join(spool, `${runId}-收件状态-${taskId}.json`);
  const deadline = Date.now() + 4000;
  let last = null;
  while (Date.now() < deadline) {
    try {
      last = JSON.parse(await readFile(file, 'utf8'));
      if (last?.state === state) return last;
    } catch {
      // 文件还没落盘，继续等。
    }
    await new Promise(resolve => setTimeout(resolve, 20));
  }
  assert.fail(`收件状态没有落盘到 ${state}：${JSON.stringify(last)}`);
}

/** 主 Agent 当前选定的模型与宿主模型注册表（预览会带上执行设置）。 */
function modelHost() {
  const llm = {
    listProviders: () => [{id: 'deepseek', name: 'DeepSeek'}],
    listModels: async () => [{id: 'deepseek-chat', name: 'DeepSeek Chat'}],
    resolveModelInfo: async () => ({}),
  };
  return {llm, calls: {catalog: 0}};
}

function modelAgent() {
  return {id: 'main-chat', options: {provider: 'deepseek', model: 'deepseek-chat'}};
}

{
 "project_id": "a16060d0ac1f49c4a086d05a38f15240",
 "stage": "转分镜",
 "skill_token": {
  "field": "rules_token",
  "required_for": "文档、提示词和规则写入；批量建分镜段不要求",
  "how": "调用 skill 工具读取短剧技能，取返回的 rules_token，放请求顶层"
 },
 "rule_tokens": [
  {
   "id": "123c12e214984c26abe327f9b0f6d587",
   "title": "导演设计转分镜",
   "revision": 29,
   "tasks": [
    "转分镜"
   ],
   "timing": "创作前必读",
   "scope_mode": "general",
   "categories": [],
   "scope_label": "通用",
   "migration_pending": false,
   "migration_issues": [],
   "legacy_scope": [
    "通用"
   ],
   "how": "读取该规则详情，取返回的 rule_token"
  },
  {
   "id": "ccac9d534ad04e48b27924225e9d5b0c",
   "title": "分镜表演提升规则",
   "revision": 3,
   "tasks": [
    "转分镜"
   ],
   "timing": "创作前必读",
   "scope_mode": "general",
   "categories": [],
   "scope_label": "通用",
   "migration_pending": false,
   "migration_issues": [],
   "legacy_scope": [
    "通用"
   ],
   "how": "读取该规则详情，取返回的 rule_token"
  }
 ],
 "placement": {
  "rules_token": "请求顶层 rules_token，不能放进数组项",
  "rule_tokens": "请求顶层 rule_tokens 数组，不能放进数组项"
 },
 "note": "规则修订或适用分类变化后旧凭证失效，需要重新读取；本查询不签发凭证。"
}
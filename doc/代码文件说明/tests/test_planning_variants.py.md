# test_planning_variants.py

## 提示词正文去重（2026-10-27）

新增test_auto_context_omits_only_prompt_text_duplicated_by_script：断言完整Script模式下与script.prompt逐字相同的prompt省略content、其余条目保留正文，讨论模式仍下发全部正文。使用隔离数据库与模拟模型，不调用真实模型或GPU。

## 列表交互修订（2026-10-27）

增加可见页顺序映射、拒绝重复/外批次id，以及旧消息幂等回执未含页映射时的兼容验证。使用隔离数据库及模拟讨论，不调用真实模型。

代码路径：`tests/test_planning_variants.py`。适用版本：v0.5，2026-10-27。

v0.5多提示词专项隔离验证，复用test_core.client、test_planning及test_comfyui.queue替身。覆盖独立编辑及过期版本、同策划不同提示词入队与冻结、逐条目标缺口排除删除/失败/倒放、幂等/达标跳过、上传来源快照、三阶段修复复检、检查连接失败及单条复查、批量跳过已有问题结论与修改后重查、历史不同文稿映射和幂等迁移，以及auto/edit_one模型指定修改时公共字段与其他提示词保持原样、程序结构/时长错误不能被模型通过结论覆盖。

模型调用由DeepSeek.structured替身接管，凭据读取使用测试值；不进行真实模型、ComfyUI或目标机请求。临时SQLite、对象目录由原fixture隔离并回收。

声音规则专项验证实际检查/修复/复检请求携带新增声音协议，并验证新规则指纹使旧通过结论失效；不把替身模型结果当作真实声音语义验证。

# asset_checks.test.cjs

## 当前行为（2026-10-26）

真实Vue SSR断言八项紧凑状态、可聚焦和tooltip，区分灰/绿/红、候选待发布、缓存失败及模拟跳过。人工接受保留诊断，旧错误不归错阶段。运行node --test tests/frontend/asset_checks.test.cjs。

依据：视频素材交互与统一处理需求及方案（doc/版本/v0.5）。既有段落中的策划采用门槛、折叠明细和分散检查按钮由本节覆盖。

代码路径：`tests/frontend/asset_checks.test.cjs`。适用v0.5。依据[AssetChecks组件说明](../../frontend-admin/src/AssetChecks.vue.md)及当前业务需求第5.1节。

使用Node内置test/assert、项目TypeScript和Vue SFC编译器编译真实AssetChecks.vue，在独立vm上下文加载，再用Vue server-renderer渲染。断言八项成功勾选、可用与首尾人工确认独立、等待和失败不勾选、错误详情及旧颜色版本保留、模拟跳过/静音无需不冒充真实缓存、旧字段缺失与白平衡新待办不推断成功。无服务、网络、文件修改或真实模型调用，输入是内存构造的API形状数据；失败由断言定位具体行。

仓库根目录使用Node执行`node --test tests/frontend/asset_checks.test.cjs`。目前7项通过；SSR不替代浏览器布局及实际点击验收。

新增口型失败时转码成功但未发布、白平衡分析/复检成功但待整套发布的真实SSR断言；列表名称采用视频转码/可用性检查。

旧记录混入缓存错误的回归保留背景告警、过滤完全相同的缓存错误，并说明旧转码结果未单独记录。

人工处置SSR断言：保留当前画面显示人工接受及勾选，原背景warnings仍在、不冒充“校正已应用”；original未发布显示等待不勾选。检查明细目前7项SSR用例。


## 自动校正通过后的人工处理提示

在原7项SSR之外，新增2项colorStatus真实TypeScript模块用例：旧/新接口自动通过且带参考图提示不要求人工处理；真正失败、缺图仍提示；在制和已人工接受不重复提示，旧applied但新步骤失败仍要求处理。该文件共9项通过，前端全部22项通过。

新增渲染检查：策划生成来源显示按生成参考通过及未做视觉检测，不得显示已人工确认。

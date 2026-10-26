# generation_queue.test.cjs

补充旧后台队列接口404回归：读取错误给出重新加载控制后台的明确提示，loaded保持false，点击生成不发出POST。

路径：`tests/frontend/generation_queue.test.cjs`。使用Node内置test/assert/vm和项目已有TypeScript/Vue依赖，运行真实api.ts与generationQueue.ts，HTTP由内存函数替代，不产生网络请求。另编译真实Vue单文件组件并用服务端渲染验证绑定和反向字段，无浏览器/旧前端补测。

在仓库根目录执行`node --test tests/frontend/generation_queue.test.cjs`。覆盖：控制令牌过期恢复、原幂等键/请求体保留、字段错误、未知结果不重发、刷新恢复只读、提交成功查询失败、未核对参数拒绝、各活动状态编辑锁、未启用和次数限制、全局队列参数/回收路径，以及策划/队列/反向编辑器无写入副作用的真实Vue渲染。

用独立vm模块、内存sessionStorage与受控计时器隔离状态。编译读取受信任的项目源文件，vm不是第三方脚本安全沙箱。输出Node TAP测试结果，断言失败非零。替身不能证明真实ComfyUI、DPAPI、媒体处理、接口权限或浏览器排版。

// 挂载壳：真实实现保持在 scripts/drama-pipeline-harness.mjs。
// 重新导出可让插件的 import.meta.url 继续指向仓库原文件，
// 从而 temp/ 暂存目录与 blockout-studio 依赖按原相对路径解析。
export * from '../drama-pipeline-harness.mjs';

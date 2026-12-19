# SUPERSEDED — 架构治理快照（历史归档）

**SUPERSEDED（2026-12-19）**：本目录是 2026-11-14 的 `manifest v8` 架构治理快照，保留用于
历史追溯，不是现行架构事实源，也不再接入门禁。

当前事实源是：

- [`docs/architecture.md`](../architecture.md)：现行分层叙事与模块职责；
- [`docs/architecture/budget.json`](../architecture/budget.json)：结构预算与棘轮；
- [`scripts/check_shape.py`](../../scripts/check_shape.py)：类/函数/导出/环门禁；
- [`scripts/import_graph.py`](../../scripts/import_graph.py)：import graph 与循环依赖口径。

不要用本目录的 `deps.json` / `brief.md` 判断当前依赖或节点数量；其中的数字只描述当时的
快照。需要更新架构时改 `architecture.md` 与 `budget.json`，不重新生成这个旧快照。

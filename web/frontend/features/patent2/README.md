# 集群实施例离线验证

这组测试使用真实结果核对集群固定实施例的输入与执行证据。集群执行展示与实时记录消费位于 `../cluster-coordination`。

原始记录保留在 `results/patent2_examples/`，供离线对照。执行 `node --test features/patent2/model.test.mjs features/patent2/live.test.mjs` 时，可通过 `PATENT2_ARCHIVE` 指定其中一份记录，另可通过 `PATENT2_JOURNAL` 提供同一任务的实时记录，核对最终证据。

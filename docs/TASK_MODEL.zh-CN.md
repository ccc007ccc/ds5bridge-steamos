# 任务状态模型

## 单任务原则

本地构建、更新、删除和 Loader 卸载清理共享一个后端互斥锁。同一时刻最多一个
模块任务。前端按钮只发起任务，任务状态完全来自后端的 `task.json`。

## 状态

```text
idle
  └── running
        ├── succeeded
        ├── failed
        └── interrupted
```

`running` 任务的阶段按真实执行边界更新：

```text
preflight
verify_payload
download_builder
verify_builder
load_builder
download_headers
extract_source
compile_first
compile_second
compare_outputs
validate_bundle
publish_bundle
unload_previous
load_candidate
commit_state
cleanup
```

删除任务使用：

```text
preflight → unload_modules → delete_bundles → cleanup → succeeded
```

Decky `_uninstall` 先安排延迟事务；若 15 秒内没有新版本 `_main` 取消，事务额外
执行 `delete_builder` 和 `delete_plugin_state`。

## 持久快照

`task.json` 使用固定 schema，至少包含：

```json
{
  "schema": 1,
  "id": "uuid",
  "kind": "build_install",
  "status": "running",
  "stage": "compile_first",
  "stage_index": 8,
  "stage_total": 15,
  "started_at": "RFC3339 UTC",
  "updated_at": "RFC3339 UTC",
  "bytes_done": null,
  "bytes_total": null,
  "message": "正在第一次编译",
  "error_code": null,
  "log": []
}
```

日志只保留最近 200 条、单条不超过 2 KiB，并去除 URL 查询、环境变量和任意宿主
路径。每个阶段和日志追加后，以临时文件、`fsync`、原子 rename 更新快照。

## 恢复

插件启动时若发现 `running`：

- 子进程仍属于当前插件实例：继续展示；
- Loader/系统重启导致子进程消失：标为 `interrupted`，清理受管工作区，再核对
  活动 bundle；
- 已完成发布但尚未写最终状态：依据 bundle receipt 和 `/sys/module` 完成或回滚；
- 无法证明所有权：停止恢复并报告冲突，不猜测、不递归强删。

终态快照会一直保留到下一次任务开始，使用户能看到上一次成功结果或失败原因。

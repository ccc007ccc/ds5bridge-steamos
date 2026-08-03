# 任务状态模型

## 单任务原则

本地构建、更新、总启停、模块删除和 Loader 卸载清理串行执行。前端按钮只发起
任务，权威状态来自后端 `task.json`。

```text
idle → running → succeeded | failed | interrupted
```

## 真实阶段

本地构建按现有编译阶段执行，并在运行中的更新前后增加：

```text
pause_runtime
  → preflight → verify_payload → download_builder → verify_builder
  → load_builder → download_headers → extract_source
  → compile_first → compile_second → compare_outputs → validate_bundle
  → store_bundle → unload_previous → load_new_modules → commit_state → cleanup
  → resume_runtime
```

总启用：

```text
migrate_legacy → load_modules → install_policies → enable_hook
→ restart_bluetooth → start_runtime → verify_runtime → verify_audio
```

总停止：

```text
stop_runtime → disable_hook → restart_bluetooth → unload_modules
```

模块删除：

```text
stop_bridge → preflight → unload_modules → delete_bundles → cleanup
```

阶段只在真实执行边界更新。成功消息、失败阶段、已耗时、下载字节和最近 200 条安全
日志都会持久保存；页面关闭不会丢失。

## 恢复

- Loader/系统重启中断构建：标为 `interrupted`，清理工作区并核对 bundle 收据；
- 插件重载：旧实例只快速停止 runtime；新实例在总开关为开时幂等接管，为关时完整
  清理中断遗留状态；
- runtime 意外退出：状态订阅立即转为错误，不伪装成仍在运行；
- 更新构建失败：恢复上一 bundle，并尽力恢复原运行状态；
- 无法证明模块、进程或系统文件所有权：停止操作并保留可诊断状态。

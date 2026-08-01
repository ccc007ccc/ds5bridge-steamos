# 架构

## 产品边界

本仓库是 DS5Bridge 的 SteamOS 下游产品，不是跨发行版框架。它组合
`ds5bridge-kernel` 的唯一内核源码，后续再组合 `ds5bridge-runtime`；当前阶段只
完成模块本地构建与生命周期。

Decky Loader 是产品监督器：插件 Python 后端随 Loader 启动，没有单独的
DS5Bridge systemd 服务，也没有需要用户再次点击更新的后台副本。插件升级时，
前端、后端和固定源码 payload 一起升级。

```text
Decky 前端
    │ 固定 RPC
    ▼
插件内 Python 后端
    ├── 持久任务状态与有界日志
    ├── SteamOS 主机探测
    ├── rootless Podman 本地构建
    └── 模块安装、替换、加载与删除
            │
            ▼
    ds5bridge_vhci.ko + ds5bridge_gadget.ko
```

## 固定职责

### Decky 前端

- 只渲染后端权威快照，不自行推断模块状态。
- 只显示当前可执行的主动作。
- 显示真实阶段、已耗时、下载字节、阶段日志和失败恢复动作。
- 页面关闭和重新打开不会取消任务。
- Quick Access 侧栏按状态收敛：当前内核没有可用模块时只显示本地安装；模块
  可用后只显示真实运行状态和“高级功能”入口。
- “高级功能”使用 Decky `routerHook` 注册全屏页面。模块更新、重新构建、加载、
  删除和完整任务日志放在全屏页面；后续手柄、音频和麦克风设置继续作为独立页面
  加入同一导航。
- 采样率、连接状态等字段只有后端提供真实运行快照时才显示；未知状态不伪装成 0。

### 插件 Python 后端

- 使用 Decky 提供的插件目录、数据目录和日志目录。
- 串行执行一个有破坏性的模块任务，拒绝并发更新或删除。
- 每个外部命令都使用固定绝对路径、参数数组、空白最小环境和超时。
- 以 Decky 桌面用户运行 rootless Podman；只在最终加载/卸载模块时使用插件的
  root 身份。
- 启动时核对磁盘收据、当前 `uname -r` 和 `/sys/module`，恢复真实状态。

### ds5bridge-kernel

- 内核 C 源码只来自固定 release archive，不在本仓库复制或分叉。
- 插件包构建阶段下载并校验约 127 KB 的固定源码 archive，然后把它放入插件
  payload。普通用户构建模块时不再下载源码。
- 首次本地构建准备固定 builder OCI。它是编译环境，不是预编译模块。
- SteamOS headers 必须对应当前完整 `uname -r`；最终 `.ko` 仍校验 vermagic、
  模块名、ABI、依赖、哈希和 bundle manifest。

## 持久目录

只使用 Decky 分配的目录：

```text
DECKY_PLUGIN_DIR/
  payload/kernel/             固定源码 archive、plan 与 pin

DECKY_PLUGIN_RUNTIME_DIR/
  state.json                  权威模块状态与活动收据
  task.json                   可恢复任务快照
  modules/<kernel>/<build>/   已验证模块与 manifest
  cache/builder/              builder 下载断点和校验收据
  work/<task-id>/             当前任务暂存，结束后删除
```

任何删除都必须解析到 `DECKY_PLUGIN_RUNTIME_DIR` 内、拒绝符号链接，并依据本仓库
写入的 schema 收据逐项删除。模块不复制到 `/usr/lib/modules`，也不运行 `depmod`；
插件直接从受管目录执行 `insmod`，避免 SteamOS 系统更新覆盖安装结果。

## 模块事务

安装和更新使用同一事务：

1. 在独立工作区准备 builder、headers 和源码。
2. 完全断网编译两次并逐字节比较发布文件。
3. 校验 manifest、SHA-256、完整 vermagic、模块 ABI 与 load order。
4. 把新 bundle 原子发布到新版本目录，旧 bundle 此时仍可用。
5. 若旧模块已加载，按逆序卸载旧模块。
6. 按收据顺序加载新模块并核对 `/sys/module`。
7. 加载失败时卸载任何新模块并恢复旧 bundle。
8. 成功后更新 `state.json`，再删除旧 bundle 和工作区。

因此“更新模块”不会先删除当前可用版本，也不会在构建失败后把按钮变回空白的
“安装模块”。

## Decky 生命周期

- `_main`：先取消旧版本安排的延迟卸载，再恢复任务快照；若当前内核有活动
  bundle，自动核对并加载。
- `_unload`：取消仍由插件持有的子进程并等待清理；不删除模块文件，不移除
  builder cache，不把更新/Loader 重启误判为卸载。
- Decky Loader 在真正卸载和版本更新时都会调用旧版本 `_uninstall`，因此钩子
  不能立即删除。它只安排一个 15 秒后执行的一次性清理进程；新版本 `_main`
  会立即取消该事务。真正卸载时没有替代版本启动，事务才卸载受管模块并删除
  bundle、任务、cache 和受管 builder image。它不是 systemd 服务，也不常驻。
- 未知或外来同名模块会阻止清理并留下日志和收据，不会被强制删除。

## 暂不实现

- 预编译模块在线下载；
- 其他 Linux 发行版；
- 手柄、震动、音频和麦克风调节；
- 独立 updater 或后台服务；
- Stable/Stage 8 宣称。当前插件包明确是 Stage 7 开发测试产品。

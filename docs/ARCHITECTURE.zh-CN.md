# 架构

## 产品边界

本仓库是 DS5Bridge 的 SteamOS 下游产品。它组合两份上游资产：

- `ds5bridge-kernel`：为当前完整 SteamOS 内核本地构建两个模块；
- `ds5bridge-runtime`：前台 runtime、BlueZ preload hook 和版本化控制合同。

Decky Loader 是唯一监督器。插件没有自己的 systemd 服务、独立后台副本或第二套
更新流程；前端、Python 后端、runtime、hook 和固定源码 payload 随同一个 Decky
插件包升级。

内核仓库只发布源码 commit，不发布内核模块或源码 Release。插件打包时直接对固定
commit 执行确定性 `git archive`，把约 100 KiB 的源码归档放进插件；每台机器都
为自己的完整运行内核编译。约 248 MiB 的 SteamOS 编译工具链是本下游维护的独立
缓存资产，只在首次使用或工具链真正变化时下载，其中不含预编译 DS5Bridge 模块。

```text
Quick Access / 全屏 UI
          │ Decky 固定 RPC
          ▼
插件 Python 后端
  ├── 本地构建与模块收据
  ├── 总启停事务与任务日志
  ├── runtime 子进程监督
  └── control.sock 状态/设置代理
          │
          ├── ds5bridge_vhci + ds5bridge_gadget
          ├── bluetooth.service + preload hook
          └── ds5bridge-runtime（前台子进程）
```

## 总启停事务

“启用 DS5Bridge”按固定顺序执行：

1. 验证当前内核 bundle、runtime 和 hook 的固定 SHA-256；
2. 迁移仓库重构前遗留的 `ds5bridge.service` 与旧 BlueZ hook；
3. 加载受收据保护的两个内核模块；
4. 准备内部音频卡 udev 规则和 WirePlumber 路由规则；
5. 把 hook 临时复制到 `/run/ds5bridge-steamos`；
6. 写入 `/run/systemd/system/bluetooth.service.d` 临时 drop-in 并重启 BlueZ；
7. 从 `/proc/<bluez-pid>/maps` 验证新 hook 已实际加载；
8. 按 SHA-256 把 runtime ELF 固化到 `/run/ds5bridge-steamos/executables`；
9. 由插件直接启动该临时快照并核对协议 20 控制 socket。

这里使用 BlueZ 的 systemd drop-in，是因为 hook 只能在 BlueZ 进程启动时注入；它
不等于给 DS5Bridge 增加独立服务。hook 必须暂存到 `/run`，因为 SteamOS 的
`bluetooth.service` 启用了 `ProtectHome=true`，无法读取 Decky 插件所在的
`/home`。runtime 快照则隔离 Decky 的原地解压：插件更新可以覆盖包内 ELF，而不
会写到旧进程正在执行的 inode。两者都是当前插件包内容的哈希校验副本，不是独立
后台或第二套更新源，并在卸载或系统重启后清理。

“停止 DS5Bridge”严格逆序执行：停止桥接和 runtime、移除 hook、重启 BlueZ 恢复
原始行为，再卸载两个内核模块。任何一步失败都会保留错误和任务日志，不会把部分
完成伪装成关闭成功。

WirePlumber profile 策略不依赖易变的 ALSA `Controller`/`Controller_1` 编号，
只匹配虚拟总线标识 `usb-ds5bridge-v`。它在持久 profile 恢复之后重新选择当前
可用路由：耳机 profile 可用时使用立体声 `Headphones`，否则使用内置单声道
`Speaker`；检测到耳麦麦克风时优先使用包含 `Headset` 的组合，否则保留内置
`Mic`。该钩子只在插孔/profile 事件发生时运行，不进入音频热路径，也不会影响
同时连接的原生 USB 手柄；Decky 卸载会删除规则和钩子。

runtime 进入 `bridged` 后，插件以 5 秒间隔低频核对 PipeWire 图中的虚拟声卡、
内部四声道 ALSA 节点及其链接。若重枚举期间的临时 `EBUSY` 使内部节点丢失，插件
先从 PipeWire 动态取得 ALSA card 编号；原始 playback PCM 仍被游戏占用时只等待，
全部关闭后才将该声卡切到 `off` 再恢复原 profile。健康图不执行任何操作，也不重启
全局 PipeWire 或 WirePlumber 服务；桥接停止后监控任务立即取消。

原生 DualSense UCM 的内置麦克风读取 raw capture channel 0，耳麦麦克风暴露两个
capture channel。Runtime 把解码后的单声道样本等值写入两个 raw channel，因此
两种 UCM 路由都不会丢失麦克风信号，且默认 0 dB 不做额外缩放。

插件更新会核对 BlueZ 当前映射的 hook inode 与 payload 哈希。两者一致时只重启
runtime，不重启 Bluetooth；hook 二进制或 drop-in 变化、映射缺失时才重启
Bluetooth，使真正的 hook 更新生效。

## Runtime 控制面

Python 后端保持一个 2 Hz 的有界状态订阅，只缓存 runtime 的真实 `status` 与
`telemetry`。前端不维护第二套设置状态，也不显示伪造的 0。设置请求只能转发合同
允许的方法：

- 虚拟 USB 上报模式、无操作断开；
- 普通震动、HD 触觉和自适应扳机调整；
- 声音输出、触觉声道、扬声器 dB 增益、音频缓冲和发送间隔；
- 扬声器/触觉左右声道校准；
- 麦克风授权、来源和校准；
- 互斥且可停止的循环扬声器/HD 触觉音频自测；
- 输入和音频独立恢复默认值。

Runtime 设置由上游 runtime 原子保存；插件只代理协议，不复制业务逻辑。
“关于”页的 runtime 版本直接读取同一状态快照，插件版本随包固定；源码入口分别
指向 SteamOS 下游、runtime 和内核仓库。

## 目录与所有权

```text
DECKY_PLUGIN_DIR/
  payload/kernel/             固定 commit 的内核源码归档
  payload/runtime/            固定 runtime、hook、控制合同

DECKY_PLUGIN_RUNTIME_DIR/
  state.json                  模块活动收据
  task.json                   可恢复任务快照
  modules/                    已验证模块 bundle
  cache/builder/              SteamOS 工具链下载缓存
  active-generation.json      当前插件进程代次；仅用于区分更新与真实卸载
  uninstall-watch/            Loader 请求卸载后创建的临时清理快照

/run/ds5bridge-steamos/       hook、runtime 执行快照与当前会话；重启即失效
/var/lib/ds5bridge-steamos/   root 私有 runtime 设置
```

模块不复制到 `/usr/lib/modules`，插件按收据直接 `insmod`。`/run` 与 `/var/lib`
目录均有固定所有权标记；插件卸载只删除认识的文件，发现未知对象即拒绝扩大清理。
Decky 创建的 data/settings 根目录会保留原有 UID 与权限，只清空其中的 DS5Bridge
内容，避免重新安装后生成 root 私有目录。

## Decky 生命周期

- `_main`：先登记当前插件进程代次，用它取消旧版本在 Loader 更新期间安排的卸载，
  再接管明确开始且中断的卸载事务，最后恢复任务；若持久总开关为开，恢复完整运行
  事务。普通 Decky 重载或 SteamOS 重启不会创建清理监视器，也不会被推断为卸载。
  v0.2.15 留下的旧式“父进程退出即卸载”状态只清除快照，不继续删除模块。
- `_unload`：在 Loader 的短时限内只向有收据的 runtime 发出退出信号；hook、BlueZ
  和模块保持原状，避免普通更新被完整停机事务拖死。若进程尚未退出则保留收据，
  新实例核对 PID、启动时刻和实际可执行文件哈希后继续接管。runtime 从 `/run` 的
  内容寻址快照执行，因此 Loader 在调用 `_unload` 前原地解压插件也不会被 ELF
  `ETXTBSY` 阻塞。
- 新 `_main`：立即写入新代次；由 `_uninstall` 创建的旧监视器据此确认这是更新，只删除自己的临时
  快照，不触碰模块、builder、hook 或设置。总开关为开时新实例幂等接管完整运行
  事务；总开关为关时执行一次完整停止。
- `_uninstall`：只有 Loader 明确进入卸载流程时才保存约 1 MiB 的独立清理快照并
  启动监视器。等待短暂的新代次窗口后若没有替代实例，它会先停止 runtime、恢复并
  核对原生 BlueZ，再分别删除模块 bundle、
  builder 镜像/下载缓存、runtime 状态和受管系统规则。单步失败不会跳过后续恢复
  步骤，并保留收据和日志供重新安装后的 `_main` 接管。

## 暂不实现

- 预编译模块在线下载；
- 其他 Linux 发行版；

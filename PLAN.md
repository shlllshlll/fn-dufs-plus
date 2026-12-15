# fnOS dufsplus 设计稿（实现语言待定）

> **注意：本文档已过时于“实现”一节。** 曾按 Go 实现并跑通，后在讨论中按你的要求删除，
> 现在重新选型。仍然成立的部分是**架构与约束**（第 1–4 节的网关拓扑、第 6 节的脚本职责、
> 第 7 节的安全边界、第 8 节的验收标准），因为它们是平台特性和 dufs 行为决定的，换语言不会变。
> 第 5、9 节和第 10 节涉及具体实现，等语言定稿后再更新。

目标：一个安装即用的飞牛 FPK，把 **dufs** 包进来，固定打开 `--render-try-index`，
通过**统一网关**提供飞牛官方远程访问，并提供一个自己写的 Web UI 来配置 dufs 参数、管理启停、
指定服务目录。

商店里的 dufs 应用只能跑默认参数，这个方案的核心增量就是 **参数可配 + 状态可控 + 目录可选**。

---

## 1. 为什么必须这样架构（先说不这么做的后果）

事实（见 `docs/probe-notes.md`）：dufs 对**不匹配 `--path-prefix` 的请求直接返回 400**。

所以如果按"两个网关入口"来做——
入口 A `gatewayPrefix=/app/dufsplus` 指 dufs，入口 B `gatewayPrefix=/app/dufsplus/admin` 指管理服务——
A 是 B 的父前缀，网关转发时前缀重叠，请求很可能落到 dufs 上被 400 掉；
而网关是否按"最长前缀优先"路由，官方文档没有承诺。**这个风险不值得赌。**

因此采用**单入口、单 socket、一个进程统一接管**：

```
浏览器 / 飞牛 App / 官方远程访问
        │  https://<fnOS域名>/app/dufsplus/...
        ▼
   飞牛统一网关（校验 NAS 登录态，注入 X-Trim-Userid / X-Trim-Isadmin / X-Trim-Username）
        │  转发到 unix socket
        ▼
  /var/apps/dufsplus/target/app.sock
        │
        ▼
  dufsplus（管理服务：Python 3 标准库，跑在系统自带 python3 上）
        ├── /app/dufsplus/            → 设置 UI + 管理 API（读配置、启停、看日志、选目录）
        └── /app/dufsplus/files/...   → 反代到 dufs（unix socket: files.sock）
                                          dufs 侧 --path-prefix /app/dufsplus/files
                                          dufs 固定 --render-try-index
```

- 只有 `app.sock` 是对外 socket；`files.sock` 是内部 socket，只有我们的 Go 服务连。
- 全链路不出 TCP 端口，天然随系统域名走官方远程访问；也没有"端口裸露绕过登录"的问题。
- `/app/dufsplus` 是唯一注册前缀，不存在前缀歧义。

**代价**：文件流量多经过一层 Go 反代（`httputil.ReverseProxy`，流式、支持 Range/WebDAV 方法）。
NAS 场景下这一跳是内存拷贝级别，可接受；换来的是路由确定性和设置 UI 与文件服务同源。

---

## 2. 安装后的目录与进程

```
/var/apps/dufsplus
├── target/                      ← TRIM_APPDEST
│   ├── bin/dufs                 ← dufs 0.47.0（musl 静态，按架构分别打包）
│   └── server/                  ← 管理服务（.py + index.html，架构无关）
│   ├── ui/                      ← app/ui，入口配置 + 图标
│   ├── app.sock                 ← 网关 socket（运行时创建，chmod 0666）
│   └── files.sock               ← dufs 内部 socket（运行时创建）
├── etc/                         ← TRIM_PKGETC（持久配置）
│   ├── config.json              ← 我们 UI 的唯一事实来源
│   └── (dufs 的启动参数由 config.json 直接渲染成 argv，不落 yaml)
├── var/                         ← TRIM_PKGVAR（运行数据）
│   ├── dufsplus.pid
│   └── dufs.log                 ← dufs 的 --log-file
└── cmd/                         ← 生命周期脚本
```

进程关系：`cmd/main start` 只拉起 **dufsplus**，由它 fork/监督 dufs 子进程。
好处是 pid 文件只有一个、状态判断唯一、配置变更时能原地重启 dufs 而不动管理服务。

---

## 3. 包结构（源仓库）

```
fn-dufs-plus/
├── package/                     ← 公共包骨架（架构无关）
│   ├── manifest
│   ├── ICON.PNG                 ← 64×64
│   ├── ICON_256.PNG             ← 256×256
│   ├── app/ui/config            ← 网关入口
│   ├── app/ui/images/icon_{64,256}.png
│   ├── cmd/{main,install_init,install_callback,upgrade_init,upgrade_callback,
│   │        uninstall_init,uninstall_callback,config_init,config_callback}
│   ├── config/privilege
│   ├── config/resource
│   ├── wizard/{install,config,uninstall}
│   └── (默认配置由 `dufsplus -init-config` 生成，不单独存放)
├── package/app/server/          ← 管理服务源码（纯标准库 Python + 设置页）
├── tools/                       ← 取 dufs 二进制 + 校验 sha256 + 编译 Go 的脚本
├── overlay-amd64/               ← app/bin/{dufs,dufsplus}（x86_64 linux）
├── overlay-arm64/               ← app/bin/{dufs,dufsplus}（aarch64 linux）
├── build.sh                     ← 调用 skill 的 fpk.py build + inspect
├── docs/probe-notes.md
└── PLAN.md
```

构建命令（skill 规定的方式，源仓库只读、隔离 staging）：

```bash
python3 "$SKILL_DIR/scripts/fpk.py" build \
  --project  package \
  --out      dist \
  --arch     both \
  --overlay-amd64 overlay-amd64 \
  --overlay-arm64 overlay-arm64
```

产物：`dufsplus-1.0.0-fnos-amd64.fpk`、`dufsplus-1.0.0-fnos-arm64.fpk` + 各自 `.sha256`。
**不做 `platform=all`**：包里有原生二进制。

---

## 4. manifest 草案

```ini
appname               = dufsplus
version               = 1.0.0
display_name          = DUFS 增强版
desc                  = dufs 文件服务，支持 index.html 尝试渲染、参数可视化配置与启停管理。
source                = thirdparty
platform              = x86            # arm 包改成 arm
maintainer            = <待填>
maintainer_url        = <待填>
os_min_version        = 1.1.3100       # 统一网关要求的下限
desktop_uidir         = ui
desktop_applaunchname = dufsplus.files
ctl_stop              = true
checkport             = false          # 只监听 unix socket，没有固定端口
disable_authorization_path = false     # 保留"授权目录"，这是读 /vol* 的前提
```

`app/ui/config`：

```json
{
  ".url": {
    "dufsplus.files": {
      "title": "DUFS 文件",
      "icon": "images/icon_{0}.png",
      "type": "iframe",
      "protocol": "",
      "gatewayPrefix": "/app/dufsplus",
      "gatewaySocket": "app.sock",
      "url": "/app/dufsplus/files/",
      "allUsers": true
    },
    "dufsplus.admin": {
      "title": "DUFS 设置",
      "icon": "images/icon_{0}.png",
      "type": "iframe",
      "protocol": "",
      "gatewayPrefix": "/app/dufsplus",
      "gatewaySocket": "app.sock",
      "url": "/app/dufsplus/",
      "allUsers": false,
      "control": { "accessPerm": "readonly" }
    }
  }
}
```

注意：两个入口**共用同一个 `gatewayPrefix` + 同一个 socket**，只是 `url` 不同。
这样"文件"卡片直接落到文件浏览，"设置"卡片直接落到管理页，
前缀唯一、路由无歧义。若网关不接受重复前缀注册，退化为单个入口（设置页从文件页顶栏进入）。
→ **这一点没有设备无法验证，是首个要在真机上确认的点。**

---

## 5. 设置 UI 的设计

一个内嵌在 Go 二进制里的单页（无构建步骤、无前端框架、无外网依赖），风格贴近飞牛浅色主题，
自适应窄屏（飞牛 App 里也能用）。

**顶栏**：运行状态徽标（运行中/已停止/异常）、dufs 版本、当前网关地址、开始/停止/重启按钮。

**四个分区**：

1. **服务目录**：文本框 + 「浏览…」按钮（服务端目录列表接口，只允许 `/vol*` 下路径），
   下方一行提示"若目录无法读取，请到应用设置 → 授权目录授予本应用"。
   默认值在安装向导里取；没取到就落到应用自己的 `home` 目录。
2. **访问与权限**：只读 / 可写 / 全功能三档（映射到 `--allow-upload/--allow-delete/--allow-search/
   --allow-archive/--allow-hash/--allow-symlink`），以及细项开关。
   默认**只读**，避免一装就能删文件。
3. **渲染模式**：`--render-try-index`（默认开，且是这个项目存在的理由）、
   `--render-index`、`--render-spa` 三选一（互斥，UI 里用单选），`--hidden` 隐藏规则（默认
   `.DS_Store,.git,@eaDir,#recycle`）。
4. **鉴权与日志**：可选 dufs 自带 `--auth`（简单模式：用户名/密码/读写，或高级模式直接填规则串），
   日志级别/格式，日志尾部实时查看（最近 200 行）。

**保存语义**：保存 → 校验 → 写 `config.json` → 重新渲染 argv → 重启 dufs → 回读状态。
校验失败不落盘。所有改配置/启停的接口都要求 `X-Trim-Isadmin: true`，非管理员只能只读查看。

---

## 6. 生命周期脚本职责

| 脚本 | 做什么 |
| --- | --- |
| `install_init` | 检查架构与磁盘，无副作用 |
| `install_callback` | 用 `dufsplus -init-config` 生成 `etc/config.json`（已存在则只做迁移，不动用户设置），校验 dufs 二进制可执行 |
| `upgrade_init` | 备份旧 `config.json` |
| `upgrade_callback` | 配置迁移（新增字段补默认值），保留用户改动 |
| `uninstall_init` | 停进程，清理 socket |
| `uninstall_callback` | 按 `wizard/uninstall` 的选择决定是否删除 `etc/`（配置）与 `var/`（日志） |
| `config_init` / `config_callback` | 校验向导值 → 写回 `config.json` → SIGHUP 让服务重载并重启 dufs |
| `main start\|stop\|status` | 委派给 `dufsplus --ctl start\|stop\|status`；`status` 返回 0/3；启动失败把 dufs 的原始错误写进 `TRIM_TEMP_LOGFILE` |

`main` 的失败路径要具体：端口/socket 建不起来、目录不存在、目录无权限，分别给不同提示，
不能只写"启动失败"。

---

## 7. 向导（原生表单，做兜底，不替代 Web UI）

- `wizard/install`：`wizard_root_path`（默认 `home`）、`wizard_mode`（只读/可写/全功能）。
- `wizard/config`：同上两项，用于"应用设置"里快速改，不必进 Web UI。
- `wizard/uninstall`：`switch` 询问是否删除配置与日志。

---

## 8. 安全边界（会写进 README 和 UI 提示）

- 不请求 root：`run-as=package`，只监听 unix socket，不开放公网端口。
- 网关已保证"已登录"，但**登录 ≠ 有权限看这个目录**；dufs 是全局根目录模型，不做按用户隔离。
  因此 UI 明确写："任何能登录 NAS 的用户都能访问该目录，除非另配 dufs 鉴权"。
- 默认只读；写权限需要用户显式打开。
- 目录浏览接口只接受 `/vol*` 下、经 `realpath` 解引用后仍在授权范围内的路径，防 `..` 与符号链接逃逸。
- 不打包 `.DS_Store`、`.git`、私钥、本地 env；构建由 skill 的隔离 staging + `inspect` 审计兜底。

---

## 9. 交付物与验收

1. 两个架构的 `.fpk` + `.sha256`，附 dufs/Go 二进制的 sha256 清单（供应链可追溯）。
2. `fpk.py inspect` 全绿：无路径穿越、无符号链接逃逸、单一 ELF 架构、无 Mach-O、无 `.DS_Store`、
   `manifest.checksum` 与 `app.tgz` 一致。
3. 一份 README：安装、授权目录、远程访问怎么用、每个配置项含义、故障排查。
4. **明确标注未验证项**（无设备）：安装/升级/卸载真实行为、网关是否接受重复前缀注册、
   LAN 端口（若做）、官方远程访问实际可达性。

---

## 10. 分阶段实施

| 阶段 | 内容 | 产出 |
| --- | --- | --- |
| P1 | 骨架 + 二进制获取管线（dufs 固定 0.47.0 校验 sha256、Go 交叉编译）| `overlay-*/` 里有可审计的二进制 |
| P2 | 管理服务：配置模型、argv 渲染、进程监督、反代 `/files/*` | 本机（macOS）能跑起来自测 |
| P3 | 设置 UI（内嵌页面）+ 目录浏览接口 | 本机浏览器可操作 |
| P4 | 生命周期脚本 + 向导 + 配置迁移 | 脚本级自测（模拟 TRIM_* 变量） |
| P5 | 图标、manifest、双架构构建、`inspect` 审计、README | 两个 `.fpk` + 报告 |

---

## 需要你拍板的 5 件事

已于讨论中确认，实现即按下面执行：

1. **访问方式：只做网关**，不开 TCP 端口。socket 只在 `target/` 下，不暴露端口。
2. **目录选择：用飞牛的授权目录 + 自建选择器**。用户在「应用设置 → 授权目录」授权，
   我们的 `/api/browse` 只在 `TRIM_DATA_ACCESSIBLE_PATHS` 范围内列目录；
   不引入 `micro_app=true` 与 `pickSharedFile`，避免版本门槛和微应用环境依赖。
3. **默认权限：只读**。
4. **标识：`appname=dufsplus`，`display_name=DUFS Plus`**。
5. **`--auth`：支持，默认关闭**，简单模式与高级规则串都有，口令在界面回显与日志里脱敏。

## 实施状态（已完成）

| 阶段 | 状态 | 证据 |
| --- | --- | --- |
| P1 二进制管线 | 完成 | dufs 0.47.0 双架构 sha256 校验通过，唯一原生二进制 |
| P2 管理服务 | 完成 | Python 标准库实现：配置渲染、进程监督、健康探活、`/files` 反代实测通过 |
| P3 设置 UI | 完成 | 内嵌单页；目录浏览越界被拒（`/etc` 返回「不在授权目录内」） |
| P4 生命周期 | 完成 | 模拟安装目录跑通 install / start / status / config 重载 / uninstall |
| P5 打包审计 | 完成 | 双架构 FPK（2.1 MB / 1.9 MB）+ sha256，`inspect` 全绿，无 `.DS_Store`，包内仅 dufs 一个原生二进制 |

### 实现语言的三轮变更（记录在案）

1. 初版按 Go 实现并跑通（配置/监督/反代/UI 全部验证通过，包 5.1 MB）。
2. 讨论后认为「语言选型」应作为显式决策而非默认值，Go 版按你的要求删除。
3. 最终定为 **Python 3 + 系统自带 `/usr/bin/python3` + 纯标准库**，理由：
   - 飞牛底座是 Debian 12，自带 python3（第三方实测 3.11.2），生态里有同形态先例
     （`fnos-upslink`：`app/server.py` + 单文件前端 + `cmd/` 脚本，明确"只依赖系统自带 python3"）；
   - 不声明 `install_dep_apps` → 不拉 python312 / nodejs_v22，装机即用；
   - 仓库里没有编译产物，包体积从 5.1 MB 降到 2.1 MB；
   - 代价：只能用标准库（PEP 668 让系统 python 不能直接 pip install），反代需手写。

实施过程中与初版计划的差异：

- 不再渲染 `dufs.yaml`，改为直接构造 argv。理由：argv 不经过引号解析，路径含空格/引号也不会变形。
- 取消 `package/defaults/config.json`。理由：默认值由 Go 侧 `-init-config` 生成，避免两处默认值漂移。
- 新增 `-init-config` / `-migrate` / `-version` 三个子模式，让安装/升级脚本不依赖 python/jq。
- 新增 SIGHUP 重新加载，供升级脚本与配置向导通知运行中的实例。
- 唯一事实来源是 `config.json`；权限档位 `mode` 权威地决定写能力，避免矛盾组合。

## 交付后仍待真机确认

见 `docs/verify-on-device.md`，其中最需要优先确认的是
「网关是否接受 `/app/dufsplus` 与 `/app/dufsplus/admin` 父子前缀共用同一 socket」。
若不接受，删掉 `dufsplus.admin` 入口即可，设置页仍可从 `/app/dufsplus/` 打开。

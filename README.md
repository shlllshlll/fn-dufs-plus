# DUFS Plus — 飞牛 fnOS 的 dufs 应用包

把 [dufs](https://github.com/sigoden/dufs) 打包成飞牛 fnOS 原生应用（`.fpk`）：
默认开启 `--render-try-index`，通过**统一网关**提供访问（随系统域名一起被官方远程访问覆盖），
并提供一个设置界面来改参数、管启停、选目录。

商店里的 dufs 应用只能跑默认参数；这个包把「参数可配 + 状态可控 + 目录可选」补上。

| 项 | 值 |
| --- | --- |
| 应用 ID | `dufsplus` |
| 显示名 | DUFS Plus |
| dufs 版本 | 0.47.0（musl 静态链接，x86_64 / aarch64 各一份） |
| 管理服务 | Python 3，**纯标准库**，直接用系统自带的 `/usr/bin/python3` |
| 运行时依赖 | **无**。不声明 `install_dep_apps`，不装任何运行时应用，不 import 任何第三方包 |
| 应用架构 | `x86`（amd64）与 `arm`（arm64）两个独立包 |
| 运行身份 | 专用包用户 `dufsplus`，**不使用 root** |
| 对外入口 | 统一网关 `/app/dufsplus`，只监听 Unix Socket，不开 TCP 端口 |

## 它是怎么跑的

```
飞牛统一网关（校验 NAS 登录态，注入 X-Trim-Userid / Isadmin / Username）
        │  转发到 /var/apps/dufsplus/target/app.sock
        ▼
dufsplus（Python 标准库写的管理服务）
        ├── /app/dufsplus/           设置界面（配置、启停、日志、目录选择）
        ├── /app/dufsplus/admin/     同一页面的别名入口
        └── /app/dufsplus/files/...  原样转给 dufs（unix socket: files.sock）
                                       dufs 固定 --path-prefix /app/dufsplus/files
```

为什么中间要有一层：

1. **dufs 对不匹配 `--path-prefix` 的请求直接返回 400**（实测）。所以不能把 dufs 挂在网关父前缀上、
   再往下面挂第二个服务——请求会被 dufs 以 400 拒绝。必须由一个进程统一接管前缀，
   只把 `/files` 子路径转给 dufs。
2. **设置页必须由自己的进程吐出**。fnOS 不托管前端，`app/ui/` 只是入口元数据。

`cmd/main` 只负责把管理服务拉起来，dufs 是它的子进程。这样只有一个 pid 文件，
「应用是否在运行」不会有第二套答案；dufs 起不来时管理界面仍然可用，用户还能进去改回正确配置。

## 安装

```bash
# 在设备上（或先 scp 过去）
sha256sum -c dufsplus-1.0.0-fnos-amd64.fpk.sha256
appcenter-cli install-fpk dufsplus-1.0.0-fnos-amd64.fpk     # x86_64 设备
appcenter-cli install-fpk dufsplus-1.0.0-fnos-arm64.fpk     # ARM64 设备
```

也可以走应用中心的「手动安装」。本地构建的包未签名，安装时系统会提示
「未经验证应用安全提示」，本地测试忽略即可；上架商店需要开发者证书签名。

安装过程**不询问任何配置**——只需要点「下一步」。原因很实际：安装这一刻还没有授权目录，
这时候问"用哪个目录"既无法验证也读不到，只会让人瞎填。所有配置都在装完之后、在已授权范围内做。

## 第一次使用：先授权目录，再选目录

这是最容易卡住的一步，务必按顺序来：

1. 打开应用中心 → DUFS Plus → **应用设置 → 授权目录**，把要对外提供服务的目录
   （例如 `/vol1/1000/share`）授权给本应用。
2. 打开桌面的 **DUFS Plus 设置** 卡片，点「浏览…」选中该目录，保存。
3. 点「打开文件页」或在桌面打开 **DUFS Plus 文件** 卡片。

第 1 步不能跳过：应用以专用用户 `dufsplus` 运行，没有 ACL 授权就读不到 `/vol1/...`。
界面在这种情况下会明确报「没有读取权限」，而不是显示空目录。

授权之后**不需要重启应用**：飞牛在授权变化时会调 `cmd/config_callback`，它把新的授权路径
落盘到 `var/accessible.paths` 并发 `SIGHUP`，运行中的管理服务重读该文件、重建目录浏览器的根列表。
（环境变量在进程启动后就固定了，只能靠这条旁路带进来——这也是早期版本"授权了却看不到"的原因。）

另外，目录浏览器的根里始终包含 `/vol1..12` 这些存储卷入口，方便你从卷根往下走；
真正的读取边界仍由包用户的 ACL 决定，读不到的目录会明确提示去授权，而不是显示空目录。

## 远程访问

`/app/dufsplus` 挂在系统访问域名下，网关在转发前校验 NAS 登录态。
所以**飞牛官方远程访问能打开 NAS 时，这个路径也能打开**，不需要端口映射，也不需要反代。

```
https://<你的 fnOS 访问地址>/app/dufsplus/files/
```

不要在公网上再给这个应用单独开端口——那会绕过 NAS 登录态。

### 没登录直接访问会怎样（实测行为）

用 `https://<fnos.net 域名>/app/dufsplus/files/` 这种**未登录的直连地址**访问，会得到
`invalid token`。这不是应用返回的——请求在到达本应用的 socket 之前，就被飞牛的远程访问层
或统一网关拦下了，我们的进程根本没有被调用（可对照 `var/dufs.log` 里没有对应记录来确认）。

这是**预期行为，也是必须的行为**：文件服务不能对匿名访问者开放。只是错误呈现方式不够友好
（理想情况应 302 到登录页），这一点属于平台侧，应用无法干预。

因此：

- 正常入口永远是从 fnOS 桌面 / 飞牛 App 点开应用，门禁会带上登录态；
- **把直连 URL 发给没有 NAS 账号的人是不会通的**。要让外部的人看到文件，只能：
  1. 给对方开一个 fnOS 账号（应用本身 `allUsers=true`，普通用户即可浏览）；
  2. 或者改用端口服务模型（本应用当前**只走网关**，没有开端口）。

## 设置页能改什么

| 分区 | 内容 |
| --- | --- |
| 服务目录 | dufs 的根目录，带目录选择器；保存时会校验当前用户能否读取，读不到直接拒绝并提示去授权 |
| 权限 | 只读 / 可写；搜索、打包下载、取哈希、符号链接、CORS 细项开关 |
| 渲染方式 | `尝试 index.html`（render-try-index，默认）/ `仅 index.html` / `SPA`；隐藏规则 |
| 鉴权 | dufs 自带账号，默认关闭；支持简单模式与高级规则串 |
| 日志 | 访问日志与错误日志尾部，可刷新 |

页面顶部有「文件 / 设置」两个视图切换，配好目录后默认停在文件视图：

- **嵌入式浏览**：文件视图用 iframe 加载 `files/`，与设置同源、同一套 NAS 登录态；
- **完整浏览器能力**：右上角「新标签页打开」把同一个地址放到独立标签页（下载、手机手势、书签都正常）；
- **只做设置**：切到设置视图即可，文件视图不加载。

只有**一个桌面入口**，也就只有一个网关前缀——没有父子前缀并存的路由歧义。

顶栏有运行状态、dufs 版本、启动 / 停止 / 重启按钮。保存配置会自动重启 dufs 让参数生效；
如果你之前是**手动停止**的，保存不会擅自把服务拉起来。

非管理员只能查看：改配置、启停、读日志都会被服务端拒绝（网关的 `X-Trim-Isadmin` 头是唯一闸门）。
日志含客户端 IP 与访问过的文件名，因此只对管理员开放。

## 配置文件

唯一事实来源是 `@appconf/dufsplus/config.json`：

```json
{
  "version": 1,
  "root_path": "/vol1/1000/share",
  "mode": "readonly",
  "render": "try_index",
  "hidden": ".DS_Store,.git,@eaDir,#recycle,#snapshot",
  "allow_search": true,
  "allow_archive": true,
  "allow_hash": true,
  "allow_upload": false,
  "allow_delete": false,
  "allow_symlink": false,
  "enable_cors": false,
  "compress": "low",
  "log_format": "",
  "auth_enabled": false,
  "auth_user": "",
  "auth_password": "",
  "auth_readonly": true,
  "auth_rules": ""
}
```

`mode=write` 权威地打开上传与删除；`mode=readonly` 强制关掉写能力，
避免界面出现「只读但仍能删除」这种自相矛盾的组合。

改完文件后 `kill -HUP <dufsplus 的 pid>` 即可让服务重新加载（升级脚本和配置向导就是这么做的）。

## 为什么用系统自带 python3

飞牛 fnOS 底座是 Debian 12，自带 `/usr/bin/python3`（实测 3.11.2）。
本应用**刻意不声明 `install_dep_apps`**：不拉 `python312` / `nodejs_v22` 这类运行时应用，
也不需要 Go/Rust 编译产物。代价是只能用标准库，好处是：

- 装完即用，不等待下载运行时；
- 包体积 2.1 MB（对比：自带 Go 二进制那版是 5.1 MB）；
- 仓库里没有编译产物，出问题直接读 `.py`。

约束（已在 `cmd/install_init` 里检查）：

- 需要 **Python ≥ 3.8**，缺失或过低会在安装阶段报错，而不是等用户点开应用才发现；
- **只用标准库**。Debian 12 的 PEP 668 让系统 python 不能直接 `pip install`，
  所以本应用不 import 任何第三方包，也不需要 venv。

## 版本规则

fpk 版本是三段式 `X.Y.Z`，两段各管一件事：

| 段 | 谁决定 | 什么时候变 |
| --- | --- | --- |
| `X.Y` | 我们自己 | **改应用逻辑**时手动推进：`--app minor`（1.0.x → 1.1.0）或 `--app major`（→ 2.0.0） |
| `Z` | dufs | **dufs 每换一个版本就 +1**，不需要手工记；推进逻辑版本时归零 |

版本状态存在 [`tools/versions.json`](tools/versions.json)：`app` 段是我们的 major/minor，
`dufs` 段是钉住的版本与各架构 sha256，`state` 段记录"上次随包发布的 fpk 版本 / dufs 版本"。
`state` 的存在让 bump 幂等——同一个 dufs 版本跑多少次 `build.sh` 都不会把 `Z` 顶上去。

### 升 dufs（日常操作）

1. 改 `tools/versions.json` 的 `dufs.version` 和两个 `sha256`（从 GitHub Release 的 asset digest 取）；
2. `./build.sh`。

脚本会自动把 `Z` +1，并把 `dufs_shipped` 记账。哈希对不上时 `fetch-dufs.sh` 直接退出，
不会用实测值替换期望值。

### 改我们自己的逻辑

```bash
./build.sh --app minor     # 1.0.7 -> 1.1.0
./build.sh --app major     # 1.1.3 -> 2.0.0
```

### 其它命令

```bash
python3 tools/bump.py --show    # 看当前版本、dufs 版本、上次发布记录
python3 tools/bump.py --check   # 只比对 manifest 与规则算出的版本，不一致退出 1（CI 用）
./build.sh --no-bump            # 不碰版本号，按 manifest 现值打包（应急）
```

## 构建

```bash
./build.sh
```

流程：`tools/bump.py --sync` 推进版本 → `tools/fetch-dufs.sh` 按 `versions.json`
取 dufs 并校验 SHA-256 → 检查 `package/app/server/` 里只有 `.py` / `.html`
（防止误引入二进制）→ 语法检查 → `tools/package.py` 隔离 staging、合并架构 overlay、
改写 manifest、调 fnpack、解包复核。

打包器是本仓库自带的（[`tools/package.py`](tools/package.py)），**不依赖外部 skill 仓库**，
所以 clone 下来只要有 fnpack 就能构建。它能找到 fnpack 的顺序是：

```bash
./build.sh --fnpack /path/to/fnpack     # 显式指定
FNPACK_BIN=/path/to/fnpack ./build.sh   # 环境变量
fnpack                                  # PATH 里
~/.cache/fn-fpk-builder-skill/...       # 装过 fn-fpk-builder-skill 时的本地缓存
```

产物在 `dist/dufsplus-<版本>-fnos-{amd64,arm64}.fpk` 及各自 `.sha256`。

### 打包时的自检

`tools/package.py` 每个包都会验一遍，任一项不过就失败：

- 外层结构齐全（manifest / app.tgz / cmd 九个脚本 / config / wizard / 图标）；
- `manifest.checksum` 等于 `app.tgz` 的 MD5（fnpack 自己算的，我们只核对）；
- `manifest.platform` 与目标架构一致（`amd64→x86`、`arm64→arm`）；
- 包内每个 ELF 的 `e_machine` 与目标架构一致，且拒绝 Mach-O / PE；
- 不存在 `.DS_Store`、绝对路径、`..`、越界符号链接、`.fpk`/`.pem`/密钥文件。

## CI

[`.github/workflows/fpk.yml`](.github/workflows/fpk.yml)：

| 触发 | 行为 |
| --- | --- |
| push 到 `main` / 任意 PR | 版本一致性检查 → 装 fnpack（钉 1.2.3 + 校验 SHA-256）→ 双架构构建 → 自检 → 上传 artifacts |
| push `v*` 标签 | 上面全部 + 用 `gh release create` 发布 Release（附两个 `.fpk` 与 `.sha256`） |
| 手动 `workflow_dispatch` | 同上，不发布 |

两个刻意的设计：

- CI 跑 `./build.sh --no-bump`，**不在流水线里改版本号**；版本必须在本地推进好后提交，
  否则 `tools/bump.py --check` 会让它失败。
- 打标签时校验 `v1.3.0` 与 `package/manifest` 的 `version` 完全一致，防止发错版本。

## 供应链

| 组件 | 版本 | 校验 |
| --- | --- | --- |
| dufs (x86_64 musl) | 0.47.0 | `c715c44b…206aa4`（见 `tools/versions.json`） |
| dufs (aarch64 musl) | 0.47.0 | `faf1c961…95800a`（见 `tools/versions.json`） |
| 管理服务 | 本仓库 `package/app/server/` | 纯文本，无编译产物 |
| fnpack | 1.2.3 (darwin-arm64) | `d40cb008…e74bf77` |

版本与哈希的唯一来源是 [`tools/versions.json`](tools/versions.json)，
`fetch-dufs.sh` 不再内嵌任何魔法数字；校验失败直接退出，不会用实测值替换期望值。

## 已知限制与未验证项

管理服务、反代、鉴权、启停、目录越界拦截、大文件流式（20 MB 上传下载字节一致）、
Range（206）、WebDAV（PROPFIND 207）都在本机（macOS + 系统 python3）跑通了，
但**没有飞牛设备**，以下必须在真机上确认：

1. **系统 python3 的实际版本**（预期 3.11.x）以及是否带 PEP 668 标记。本应用不装包，所以
   后者不影响运行，但要在 README 里说准。
2. **网关接受两种入口写法**：`app/ui/config` 注册了 `dufsplus.files`（`/app/dufsplus`）和
   `dufsplus.admin`（`/app/dufsplus/admin`），共用同一个 `app.sock`。
   若网关拒绝父子前缀同时注册，删掉 admin 那条即可，设置页仍可从 `/app/dufsplus/` 打开。
3. **官方远程访问可达性**：文档说网关复用系统访问域名，实际穿透效果待测。
4. **安装 / 升级 / 卸载真实行为**：脚本只在模拟环境（假 `TRIM_*` 变量）里跑过。
5. **包用户读写 `/vol*`**：依赖「应用设置 → 授权目录」，ACL 生效细节待真机验证。
6. **Python 反代的并发表现**：一个请求一个线程，家用够用；重并发未压测。
7. **嵌套 iframe**：桌面入口本身是 `iframe`，文件视图在其内部再嵌一层。桌面端与飞牛 App 的
   WebUI 容器是否都允许嵌套，需真机确认；若某处被拦，用「新标签页打开」即可绕过。

## 目录结构

```
fn-dufs-plus/
├── package/
│   ├── app/server/       管理服务（纯标准库，5 个 .py + 设置页 index.html）
│   ├── app/ui/           入口配置与图标
│   ├── cmd/              9 个生命周期脚本（bash）
│   ├── config/           privilege、resource
│   ├── wizard/           install / config / uninstall
│   └── manifest
├── tools/                package.py（打包）/ bump.py（版本）/ fetch-dufs.sh / 图标
├── .github/workflows/    fpk.yml（构建与发布）
├── overlay-amd64/        app/bin/dufs（x86_64，唯一原生二进制）
├── overlay-arm64/        app/bin/dufs（aarch64）
├── build.sh
├── PLAN.md               设计与决策记录
└── docs/                 探测证据、真机验证清单
```

## 许可

本应用包代码由本仓库提供，可自行取用。随包分发的 dufs 采用 MIT / Apache-2.0 双许可，
版权归 dufs 作者所有（<https://github.com/sigoden/dufs>）。

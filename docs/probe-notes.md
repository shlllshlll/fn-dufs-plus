# 探测笔记（2026-12-15）

本轮只做取证，不写实现。所有结论都标了证据来源：**文档** = developer.fnnas.com 原文，
**实测** = 本机跑出来的结果，**推断** = 尚未验证的合理推测。

## 1. 平台侧（飞牛 fnOS）

### 1.1 统一网关是唯一正确的"远程访问"路径

- **文档**（`docs/update-log`，2026-12-02）：「移除 `index.cgi` 方案。静态页面和系统域名访问请使用统一网关。」
  → 老的 CGI 入口已经废弃，不要照旧教程做。
- **文档**（`docs/core-concepts/gateway-registration`）：网关注册 `gatewayPrefix` + `gatewaySocket`，
  系统先校验 NAS 登录态，再把请求转发到 `/var/apps/{appname}/target/{gatewaySocket}`，
  并附带 `X-Trim-Userid` / `X-Trim-Isadmin` / `X-Trim-Username` 头。
- **文档**（同上）：「复用系统访问域名」「HTTP 和 WebSocket 路由应保持在声明的 `gatewayPrefix` 下」。
- **推断**：因此走网关的应用，天然随系统域名一起被飞牛官方远程访问/DDNS 覆盖，
  不需要单独映射端口。这正是"fpk 支持官方远程访问"的实际机制。**待设备验证**。

### 1.2 端口服务与网关是两套模型，不能混谈

| 能力 | 端口服务 | 统一网关 |
| --- | --- | --- |
| NAS 登录态 | 不接入 | 转发前校验，并提供用户 Header |
| 访问地址 | 独立端口 | `/app/{appname}` |
| 远程访问 | 需自行端口映射 | 随系统域名 |

（来源：`docs/core-concepts/gateway-registration` 的对比表）

### 1.3 入口与权限要点

- **文档**：`gatewayPrefix` 只能是 `/app/{appname}` 或 `/app/{appname}/{customPath}`；`gatewaySocket` 只填文件名。
- **文档**：`app/ui/config` 是 JSON，多个入口放在 `.url` 下，`desktop_applaunchname` 决定应用卡片打开哪个入口。
- **文档**：`config/privilege` 默认 `run-as=package`（专用包用户）；root 模式强烈不建议。
- **文档**（`docs/core-concepts/privilege`）：应用默认**没有**用户文件访问权；
  需要读 `/vol*` 目录时必须由用户授权（应用设置里加授权目录，或接 开放 API 的授权接口）。
  这条是本项目最大的实操坑：包用户读不到 `/vol1/...` 不是 bug。

### 1.4 打包工具现状

- **文档**（`docs/update-log`，2026-12-03）：fnpack 已到 **V1.3.4**；签名能力从 1.3.3 起。
- **实测**：本机装的 fnpack **1.2.3** `build --help` 只有 `-d/--directory`，
  **没有 `--nosign`**，直接 `fnpack build` 就产出未签名包（exit 0）。
  → 文档里的 `--nosign` 是 1.3.x 的说法，与 1.2.3 不符；我们的流程用 1.2.3 构建未签名包即可，
    上架才需要 1.3.x + 开发者证书。技能固定 1.2.3 与本机一致，暂不升级。
- **实测**：`fnpack create` 官方模板会带入 `.DS_Store`（`app/`、`app/ui/`、`app/ui/images/` 都有），
  打包前必须清理，技能也明确要求拒绝这类文件。
- **实测**：模板 `manifest` 用 `key = value`（等号两边有空格），`platform` 默认 `x86`；
  模板 `app/ui/config` 里用 `{display_name}` / `{port}` / `{url-path}` 占位符。
- **实测**：模板图标 64×64 与 256×256 PNG(RGBA) 都在根目录（`ICON.PNG`、`ICON_256.PNG`）+ `app/ui/images/icon_{64,256}.png`。

### 1.5 向导能力

- **文档**（`docs/core-concepts/wizard`）：四种向导文件都是"步骤数组"，字段类型只有
  `text` / `password` / `radio` / `checkbox` / `select` / `switch` / `tips`。
  **没有**文件/目录选择器类型。
  → 想"点选目录"，要么自己写 UI + 目录浏览接口，要么接前端 JS SDK 的 `pickSharedFile`（见 1.6）。

### 1.6 开放 API（可选增强）

- **文档**（`/api/calling`）：`pickSharedFile` / `pickUserFile` 需要 `manifest` 里 `micro_app=true` +
  `config/resource` 里 `api-scope`，且系统 ≥ `1.2.0401`、App ≥ `1.34.0`。
  管理员选目录后系统会把 ACL 授予应用用户 —— 这是"选目录"最原生的做法，但代价是版本门槛和微应用环境。
- **推断**：为了兼容老系统、也为了少一层依赖，v1 优先自己实现目录浏览接口；
  `pickSharedFile` 作为后续可选增强。**待你拍板**。

## 2. dufs 侧（v0.47.0，实测于 macOS arm64 构建，行为与 Linux 构建同源）

固定版本 **v0.47.0**（2026-10-17 发布）。相关 release 资产与 sha256：

| 资产 | sha256 | 说明 |
| --- | --- | --- |
| `dufs-v0.47.0-x86_64-unknown-linux-musl.tar.gz` | `c715c44b195f6133ca0f47e6fdc8d6015ec64b7fd9ac8e1c578ca23a92206aa4` | 静态链接，x86 包用 |
| `dufs-v0.47.0-aarch64-unknown-linux-musl.tar.gz` | `faf1c961ad47c5d636b14956b6279e1278453517cd5d3c274d21d522b495800a` | 静态链接，arm 包用 |
| `dufs-v0.47.0-aarch64-apple-darwin.tar.gz` | `8a9dd5f67f1d32e5808ca3cf1b5499322cd48d2cc82562b1984b49ebaef331ee` | 仅本机实验用，不进包 |

musl 版本是纯静态，不依赖 glibc，正好避开不同 fnOS 版本的 libc 差异。

### 2.1 dufs 可以自己监听 Unix Socket —— 不需要反代

`dufs --help` 原文：`-b, --bind <addrs>  Specify bind address or unix socket`。
README 明确给了 `dufs -b /tmp/dufs.socket` 的用法。
v0.47.0 的 changelog 还专门修了 `Bind unix socket address only once (#761)`。

### 2.2 实测记录（`/tmp/dufs-lab`）

```bash
./dufs root -b /tmp/dufs-lab/t.sock --path-prefix /app/dufsplus --render-try-index
```

| 请求（`curl --unix-socket t.sock`） | 结果 | 结论 |
| --- | --- | --- |
| `GET /app/dufsplus/` | `INDEX-ROOT` | 前缀剥离正确，`--render-try-index` 生效 |
| `GET /app/dufsplus/sub/` | `INDEX-SUB` | 子目录 index.html 同样生效 |
| `GET /app/dufsplus/plain/` | HTML 目录列表 | 没有 index.html 时回退列表（正是 try-index 语义） |
| `GET /app/dufsplus/plain`（无尾斜杠） | `200`，直接返回列表 | **不发 301**，不需要网关改写 Location |
| `HEAD /app/dufsplus/plain/file.txt` | `200` + `Content-Disposition`/`Etag` | 文件头正常 |
| `GET /app/dufsplus/__dufs__/health` | `200` | 有健康检查端点，可用于启动探活 |
| `GET /other/x`（错误前缀） | **`400`** | dufs 会拒绝不匹配前缀的请求 ← 设计上的重要约束 |
| `GET /app/dufsplus`（裸前缀） | `200` + `INDEX-ROOT` | 裸前缀也能直接出根目录 |

上一行"错误前缀 400"是关键：**不能把 dufs 挂在网关父前缀上、再往下挂别的服务**，
否则别的路径会被 dufs 以 400 拒绝。

### 2.3 多地址绑定（一个进程同时监听 socket + TCP）

```bash
./dufs root -b /tmp/dufs-lab/a.sock -b 127.0.0.1:5599 --render-try-index
# 输出：Listening on: /tmp/dufs-lab/a.sock  127.0.0.1:5599
```

- **实测**：多个 `-b` 都生效（逗号分隔 `-b "/tmp/b.sock,127.0.0.1:5598"` 也生效）。
- **实测受限**：本机 macOS 沙箱禁止 TCP listen，`curl` 到 `127.0.0.1:5599` 是
  `Connection refused`、`lsof -iTCP:5599` 为空 —— 这是**本机沙箱限制，不是 dufs 的问题**。
  Unix Socket 那条通路是通的实际证明。
  → "网关 + 可选 LAN 端口"在 Linux 设备上应可用，但**本机无法验证 TCP 一侧**，需要标为未验证。

### 2.4 配置文件（YAML）

`dufs --config cfg.yaml` 实测可用，键名与 CLI 一一对应：

```yaml
serve-path: root
bind: /tmp/dufs-lab/c.sock
path-prefix: /app/dufsplus
render-try-index: true
allow-upload: true
hidden:
  - .DS_Store
  - .git
```

→ 我们不需要在 Go/bash 里拼一长串命令行，让 dufs 直接读生成的 YAML 更稳。

### 2.5 其他有用事实

- 支持环境变量 `DUFS_*` 覆盖同名选项（`DUFS_RENDER_TRY_INDEX=true` 等）。
- `--auth` 规则格式：`user:pass@/dir:rw,/other:ro`，无账号用 `@/`；支持 `$6$` sha-512 哈希口令。
- `--hidden` 是 glob，只匹配文件名不匹配路径。
- 启动失败错误是可直接展示给用户的：
  - `Error: Failed to bind \`...\`` + `No such file or directory (os error 2)`
  - `Error: Path \`/x/y\` doesn't exist`
  → 可以原样写进 `TRIM_TEMP_LOGFILE`，满足"启动失败要说明原因"的要求。
- Socket 文件权限实测为 `srwxr-xr-x`（0755）。Linux 下连接 Unix Socket 需要 socket 文件的**写**权限，
  所以启动后要 `chmod 0666`，否则以非 root 身份运行的网关进程可能连不上。

## 3. 结论对设计的三个硬约束

1. **网关前缀不能被切碎**：dufs 对不匹配前缀的请求返回 400，所以"一个前缀下挂两个服务"必须由一个
   服务统一接管（我们自己的 Go 管理服务），再把 `/files/*` 转给 dufs。
2. **不靠 CGI、不靠端口**：远程访问靠统一网关；端口只在明确要 LAN 直连/WebDAV 时才加。
3. **读用户目录必须先授权**：`run-as=package` 的包用户对 `/vol*` 无权限，必须在应用设置授权目录
   （或走 SDK 授权），我们的 UI 要能引导并明确报错，而不是静默列空目录。

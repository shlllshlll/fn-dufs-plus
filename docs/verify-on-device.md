# 真机验证清单

本机（macOS）已经验证的部分见 README「已知限制与未验证项」。这份清单是**到了飞牛设备上要按顺序做的事**，
每项都给了可复制的命令。全部跑完之前，不要把包当作已验证。

前置：设备可 SSH，`appcenter-cli` 可用，已有一个存储卷。

---

## 0. 选对架构，并确认系统 python3

```bash
uname -m            # x86_64 -> 用 amd64 包；aarch64 -> 用 arm64 包
python3 --version   # 预期 3.11.x（Debian 12 自带）；本应用要求 >= 3.8
ls -l /usr/bin/python3
```

本应用**不声明 `install_dep_apps`**，直接用系统 python3。
如果 `python3 --version` 不是 3.8+，安装阶段就会被拦下并给出明确提示。

装错架构会在安装阶段就被拦下（`install_init` 会跑 `dufs --version`），
报「架构不匹配或文件损坏」。

## 1. 安装

```bash
scp dufsplus-1.0.0-fnos-amd64.fpk root@<设备>:/tmp/
ssh root@<设备>
cd /tmp
sha256sum -c dufsplus-1.0.0-fnos-amd64.fpk.sha256   # 先校验再安装
appcenter-cli install-fpk dufsplus-1.0.0-fnos-amd64.fpk
```

**看什么**

- 安装是否成功，有没有签名提示（未签名包属预期）。
- `ls -l /var/apps/dufsplus/` 是否有 `target cmd etc var home` 等目录。
- `cat /var/apps/dufsplus/etc/config.json` 是否存在且 `root_path` 合理。
- 安装向导**只有一页说明、没有任何输入框**；装完 `config.json` 的 `root_path` 应为空字符串，
  且 `dufs` 此时不启动（`app.sock` 存在、`files.sock` 不存在），这是预期行为。
- `install_init` 阶段 `target/` 还是空的，不得检查包内文件；包内文件检查必须在
  `install_callback` 里跑（本仓库曾因此在真实安装时报"缺少 main.py"）。

## 2. 启动与状态

```bash
appcenter-cli start dufsplus
appcenter-cli list | grep dufsplus
ls -l /var/apps/dufsplus/target/*.sock      # 应有 app.sock 和 files.sock
cat /vol*/@appdata/dufsplus/dufsplus.log    # 管理服务日志
cat /vol*/@appdata/dufsplus/dufs.log        # dufs 访问日志
cat /vol*/@appdata/dufsplus/dufs.err.log    # dufs 自身报错
ps aux | grep -E "dufs(plus)? " | grep -v grep
```

**看什么**

- `status` 应返回运行中；`appcenter-cli stop` 后应变成未运行。
- 两个 socket 都在，`app.sock` 权限应为 `srw-rw-rw-`。
- 进程应以 `dufsplus` 用户运行，**不是 root**：
  `ps -o user,pid,cmd -p "$(cat /vol*/@appdata/dufsplus/dufsplus.pid)"`，
  命令行里应看到 `python3 .../server/main.py` 和子进程 `.../bin/dufs`。
- 重复 start 不应产生第二个进程（幂等）。

## 3. 授权目录与目录选择器（最容易翻车的一步）

```bash
# 先确认包用户确实读不到未授权目录
sudo -u dufsplus ls /vol1/ 2>&1 | head
```

然后：应用中心 → DUFS Plus → 应用设置 → **授权目录** → 添加 `/vol1/<你要共享的目录>`。

**看什么**

- 授权前，设置页「浏览…」选到该目录应报「没有读取权限」，而不是空目录。
- 授权后**不要重启应用**，直接在设置页点「浏览…」——应能立刻看到该目录（验证 `accessible.paths`
  与 SIGHUP 这条旁路生效）。看不到就先确认 `cat /vol*/@appdata/dufsplus/accessible.paths` 是否已更新。
- 选一个**未授权**的目录去保存，应被拒绝并提示去授权，而不是存进去之后 dufs 读不到。
- 选择器里始终能看到 `/vol1…` 这类卷入口，用于从卷根往下浏览。
- 保存后 `config.json` 的 `root_path` 更新，dufs 自动重启（访问日志里能看到新的启动记录）。

## 4. 网关入口（关键未验证项）

桌面应只有**一张卡片**：DUFS Plus。打开后是页内两个视图（文件 / 设置）。

**看什么**

1. 地址应是 `https://<设备地址>/app/dufsplus/`（唯一入口）。
2. 配好目录后默认显示文件视图，`iframe` 里能看到目录列表；点「设置」切到表单。
3. 点右上角「新标签页打开」，同一地址应在独立标签页可访问（下载、手机手势正常）。
4. 若文件视图空白但「新标签页打开」正常，说明是嵌套 iframe 被宿主拦了，记下机型与 App 版本。
3. 目录放一个 `index.html`：访问该目录应**直接渲染 index.html**；删除后再访问应回退成列表
   —— 这就是 `--render-try-index` 的行为，是本项目的核心诉求，必须亲眼确认。
5. 如果整张卡报 404 或 502：检查 `app/ui/config` 里 `gatewayPrefix` 与 `gatewaySocket`
   是否写对，以及 `cmd/main status` 是否返回 0。
6. 用非管理员账号登录：设置页应只读，点保存/启停应被拒绝（403），日志区应提示「仅管理员可见」。

## 5. 官方远程访问

```bash
# 设备本地先确认网关路径可用
curl -s -o /dev/null -w "%{http_code}\n" http://127.0.0.1:5666/app/dufsplus/files/
```

然后关闭手机 Wi-Fi、切到蜂窝网络，用飞牛 App 的远程访问打开同一个应用。

**看什么**

- 远程访问下 `/app/dufsplus/files/` 能打开。
- **未登录直连**（无痕窗口打开同一个 URL）应被拒绝。实测返回 `invalid token`——这是平台侧
  拦截，不是应用返回的；同一时刻 `var/dufs.log` 里不应出现该请求，可据此确认边界。
- 如果远程访问打不开但局域网能开，记录下具体表现——这属于网关/穿透层面，需要按官方渠道确认。

## 6. 配置与鉴权

- 在设置页把权限从「只读」改「可写」→ 保存 → 文件页应能上传、删除。
- 改回「只读」→ 上传应返回 403。
- 开启 dufs 鉴权（用户名/口令）→ 保存 → 匿名访问应 401，带凭证应 200。
- 打开日志页：访问日志应实时增长；错误日志在没有异常时为空。

## 7. 升级与卸载

```bash
# 升级：先改 manifest 的 version 重新打包，然后
appcenter-cli install-fpk dufsplus-1.0.1-fnos-amd64.fpk
```

**看什么**

- 升级后配置保留（`config.json` 里的 `root_path` 没被重置），
  `/vol*/@appdata/dufsplus/` 下有 `config.json.bak-*` 备份。
- 升级过程中 dufs 会被重启，设置页应能重新连上。

卸载（**注意**：不会删除你共享出去的数据目录）：

```bash
appcenter-cli stop dufsplus
appcenter-cli uninstall dufsplus     # 具体子命令以设备上的 --help 为准
```

**看什么**

- 进程与 socket 都被清理，没有残留 `dufs` 进程。
- 卸载向导选「删除配置」时，`config.json` 和日志被删；不选则保留。
- 你共享的 `/vol1/...` 数据目录**一个文件都不能少**。

## 8. 出问题时收集什么

```bash
python3 --version                                   # 先确认运行时
cat /vol*/@appdata/dufsplus/dufsplus.log            # 管理服务日志
cat /vol*/@appdata/dufsplus/dufs.err.log            # dufs 自身报错
ls -l /var/apps/dufsplus/target/*.sock
ps -o user,pid,cmd -p "$(cat /vol*/@appdata/dufsplus/dufsplus.pid)"
pgrep -af "server/main.py|bin/dufs"
cat /var/apps/dufsplus/etc/config.json
```

常见原因对照：

| 现象 | 原因 | 处理 |
| --- | --- | --- |
| 文件页 503，提示服务未运行 | dufs 没起来 | 看 `dufs.err.log`：目录不存在 / 目录无权限 / 鉴权口令为空 |
| 目录能授权但列表为空 | 包用户无 ACL | 重新在应用设置里授权该目录，重启应用 |
| 设置页保存后 403 | 非管理员账号 | 用管理员登录 |
| 上传 403 | 处于只读模式 | 改成可写并保存 |
| 网关路径 404 | 入口注册被拒 | 见第 4 节第 4 条 |
| 启动即失败，提示找不到 python3 | 系统环境被改动 | `ls -l /usr/bin/python3`；本应用不装运行时，需恢复系统 python3 |

## 9. 回滚

出问题先停应用（不影响数据），需要回退旧版本时：卸载 → 安装旧包 → 用
`/vol*/@appdata/dufsplus/config.json.bak-*` 恢复配置。你共享出去的目录始终未被改动。

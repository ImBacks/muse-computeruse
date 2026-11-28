# Muse 控制电脑完整流程（FlaUI-MCP 版 · 自包含版）

> **本文档自包含**：部署流程、全部客户端/桥脚本（全文或等价复现规格）、以及原本只存在于连接器文档里的全部操作规则，都内置在本文里。另一个 agent / Muse 只看这一份文档，就能从零把整套系统部署起来、把所有规则配置好、并完成第 10 节的端到端验收。
> 文中不含任何真实个人信息：机器、账号、地址一律用 `<占位符>`，部署时按第 2 节参数表替换。密钥一律只写存放位置，不写值。
> 本方案曾用另一套操控栈（截图+坐标路线），因太慢已整体替换为 FlaUI-MCP（无障碍树路线）；旧栈的部署与删除细节与跑通本流程无关，不在本文范围内。

---

## 1. 总体架构与原理

```
┌──────────────────────── Muse VM（云电脑）────────────────────────┐
│ agent → flaui_call.py ──HTTP──► 127.0.0.1:<本地转发端口>（默认 18100）│
│                                  │ SSH 隧道（mcp-tunnel.sh 自愈环） │
└──────────────────────────────────┼────────────────────────────────┘
        Tailscale 隧道代理 <代理地址:端口>（tailnet 专用口，非普通出口）
                                   │ SSH（密钥登录，PC 的主账号 <用户名>）
┌──────────────────────── 目标PC（Windows PC）───────────────────────┐
│ sshd ──转发──► 127.0.0.1:<桥端口>（默认 8100）                        │
│                  bridge.py v2.1（登录会话内，计划任务自启）         │
│                    │ stdio（NDJSON），桥代办 MCP initialize 握手    │
│                  FlaUI.Mcp.exe ──UI Automation──► 桌面应用         │
└───────────────────────────────────────────────────────────────────┘
```

为什么中间要有一座「桥」（bridge.py），两个硬原因：

- **FlaUI-MCP 是 stdio 型 MCP**，官方只提供本地管道接口，没有 HTTP 服务，没法直接穿隧道。
- **SSH 登录进的是 Session 0**（服务会话，没有桌面），在那里启动的程序看不见用户的桌面应用。操控进程必须住在用户的**交互会话**里：计划任务以交互令牌（/it）在登录时启动桥，桥再守护 FlaUI.Mcp.exe。

为什么不用「截图+坐标」路线：实测整屏截图约 0.5 MB、单步 9–11 秒，且每次调用有约 1.5–2 秒的链路过路费。FlaUI 路线走**无障碍树（UI Automation）+ 元素引用（ref）+ 批量调用（windows_batch）**：不看图、按编号操作、多动作打包一次过隧道，等效一轮操作约 3 秒（旧路线约 44 秒，对比见第 8 节）。

## 2. 参数表（部署前先定好，全文占位符以此为准）

| 占位符 | 含义 | 怎么定 |
|---|---|---|
| `<PC名>` | 目标 PC 的代号 | 自取，仅用于文件/任务命名 |
| `<用户名>` | PC 上日常登录的主账号 | 桥要以此账号的交互会话运行（权限与风险见第 11 节） |
| `<目标PC的Tailscale地址>` | PC 在 tailnet 内的 IP | 装好 Tailscale 后在客户端里看（100.x 段） |
| `<VM的tailnet地址>` | VM 在 tailnet 内的 IP | 同上 |
| `<VM设备名>` | VM 加入 tailnet 时的设备名 | 自取 |
| `<代理地址:端口>` | VM 到 tailnet 的隧道代理 | 由 VM 的运行环境提供；**与普通上网出口是两个口，走错直接断管**。若 VM 能直连 tailnet，可不用代理（隧道脚本的 EGRESS_PROXY 留空） |
| `<桥端口>` | 桥在 PC 上监听的本地端口 | 默认 8100，只绑 127.0.0.1 |
| `<本地转发端口>` | VM 侧隧道转发口 | 默认 18100 |
| 桥密钥 | bridge.py 的访问密钥 | 部署时随机生成（48 位十六进制即可），存文件、权限 600，只经 scp 传递，永不进聊天/日志 |
| SSH 密钥对 | VM → PC 的登录密钥 | 专用一对，私钥在 VM 的 `~/.ssh/`（600），公钥放 PC（见 4-A） |

## 3. 软件清单（全部免费）

### 目标PC 侧

| 软件 | 来源 | 用途 |
|---|---|---|
| Tailscale | tailscale.com | 与 VM 组网（tailnet） |
| OpenSSH Server | Windows 可选功能 | SSH 桥：密钥登录 + 端口转发 |
| uv（含其托管 CPython 3.12.13） | winget 安装 astral-sh.uv | 跑 bridge.py（只需 Python 标准库） |
| FlaUI-MCP v1.5.0（win-x64 自包含版） | GitHub `starpia-forge/FlaUI-MCP` Releases | 操控服务端本体：单文件 FlaUI.Mcp.exe（162 MB，自带 .NET 运行时）。发布 zip 约 66 MB，SHA256 `59030be88ced91e79b1a756894a6b6ef705ffb4e33d9f5010f5cd14df79a5974`（部署时以 Release 页为准复核） |
| bridge.py / start-bridge.cmd / bridge_key.txt | 自写（规格与复现提示词见 4-C） | stdio→HTTP 桥、启动脚本、桥密钥 |

注：FlaUI-MCP 原仓库是 shanselman/FlaUI-MCP；采用的是其积极维护的分支 starpia-forge 版（32 个 windows_* 工具，含自动等待/重试、UWP 窗口识别等修复）。

### Muse VM 侧

| 软件 | 用途 |
|---|---|
| Tailscale 客户端 | VM 以 `<VM设备名>` 加入 tailnet |
| OpenSSH 客户端 + nc | 隧道：经代理连目标PC |
| Python venv（httpx） | 跑客户端脚本 |
| mcp-tunnel.sh / ensure-tunnel.sh | 隧道自愈环 + 按需拉起（全文见 4-D） |

## 4. 部署流程

### 阶段 0：冷启动分支（新的 Muse 还连不上 PC、也下载不了东西时）

**适用情形**：Muse 尚未加入 tailnet / 到不了 PC / 其出口下不动发布包——即阶段 A–D 的第一步就迈不出去。此时不要硬试：改走「本地 agent 先配置，Muse 后接管」的两段式：

1. **Muse 先在自己一侧备好两样东西**：(a) 生成专用 SSH 密钥对，把**公钥文本**交给用户（公钥不保密，可直接粘贴）；(b) 把下面「本地 agent 提示词」里的占位符替换好，整段交给用户。
2. **用户把提示词投喂给 PC 本地的 agent**（任何能在 Windows 上执行命令的本地智能体），它按提示词把 PC 侧全部配置好，并按固定格式回报。
3. **用户把回报块贴回给 Muse**（注意：回报块里**不含**桥密钥明文；密钥由用户本人从 PC 的 bridge_key.txt 里通过 Muse 的安全录入交给 Muse，写入 VM 的 flaui_bridge_key 文件）。
4. **Muse 接管**：按回报填好参数表与 tunnel.env → 跑 ensure-tunnel → health → 执行第 10 节验收清单；哪项不过，就用已通的 SSH 远程补哪项（桥文件、计划任务都能经 scp/SSH 补齐）。

**配置清单（PC 侧最终应具备的全部东西，本地 agent 逐项落实并自检）**

- [ ] Tailscale 已安装并登录到与 Muse 同一个 tailnet（登录需用户本人操作，agent 到这一步要停下来等用户）
- [ ] OpenSSH Server 已启用：`PasswordAuthentication no`、`AllowTcpForwarding yes`、服务自启；防火墙只放行 Tailscale 网段（100.64.0.0/10）
- [ ] Muse 的 SSH 公钥已放入 `C:\ProgramData\ssh\administrators_authorized_keys`（主账号为管理员时；否则放该用户 `~\.ssh\authorized_keys`），ACL 已收紧
- [ ] uv 已安装（自带托管 CPython 3.12.13）
- [ ] `C:\Users\<用户名>\FlaUI-MCP\FlaUI.Mcp.exe` 已就位（GitHub starpia-forge/FlaUI-MCP v1.5.0 win-x64 自包含版，SHA256 已校验）
- [ ] 同目录下 bridge.py（按 4-C 规格）、start-bridge.cmd、bridge_key.txt（随机 48 位十六进制，权限收紧）齐全
- [ ] 计划任务 `flaui-mcp-bridge` 已创建（登录自启、/it 交互令牌、以主账号运行）并已启动
- [ ] 本机自检通过：`http://127.0.0.1:<桥端口>/health` 返回 ready=true 且 version="2.1"

**本地 agent 提示词（整段投喂；投喂前把尖括号占位符换成真实值）**

```text
你是在这台 Windows 电脑上本地运行的智能体。请把这台电脑配置成可被
远程 Muse 通过 FlaUI-MCP 操控的服务端，全部做完并自检，最后按
规定的格式回报。需要管理员权限的步骤就提权执行；需要人交互的只有
一步（Tailscale 登录），到那一步停下来明确告诉用户去登录，登录完
再继续。

参数：
- 我的主账号用户名：<用户名>
- Muse 的 SSH 公钥（整行粘贴）：<ssh-ed25519 AAAA...>
- 桥端口：8100

步骤：
1) 装 Tailscale（winget install Tailscale.Tailscale），启动后停下
   让用户登录到指定 tailnet；登录后记录本机 Tailscale IP（100.x）。
2) 启用 OpenSSH Server：Add-WindowsCapability 装
   OpenSSH.Server~~~~0.0.1.0；启动 sshd 并设为自动；编辑
   C:\ProgramData\ssh\sshd_config 确保有 PasswordAuthentication no
   与 AllowTcpForwarding yes；防火墙：安装器会自动建一条放行任意
   来源的默认规则 OpenSSH-Server-In-TCP，必须把它的
   RemoteAddress 限定为 100.64.0.0/10（或禁用它再自建一条只放行
   该网段的规则）——只新增规则而不处理默认规则等于没收紧。
3) 把上面的 SSH 公钥写入 C:\ProgramData\ssh\
   administrators_authorized_keys（若我的账号不是管理员，改写到
   我的 %USERPROFILE%\.ssh\authorized_keys），并收紧该文件 ACL。
4) 装 uv（winget install astral-sh.uv），确认 uv 能提供 CPython
   3.12（uv python install 3.12）。
5) 从 GitHub 的 starpia-forge/FlaUI-MCP Releases 下载 v1.5.0 的
   win-x64 自包含 zip，校验 SHA256 =
   59030be88ced91e79b1a756894a6b6ef705ffb4e33d9f5010f5cd14df79a5974
   （若 Release 页给出更新的哈希，以页面为准并在回报里注明），
   解压出 FlaUI.Mcp.exe 放到 %USERPROFILE%\FlaUI-MCP\。
6) 在同目录写三个文件：
   a. bridge_key.txt：一行随机 48 位十六进制密钥，用
      python -c "import secrets; print(secrets.token_hex(24))"
      生成（注意 [guid]::NewGuid() 去横杠只有 32 位，不够），
      文件 ACL 只留我本人和 SYSTEM。不要在回报里写出密钥明文。
   b. bridge.py：一个 stdio→HTTP 桥，只用 Python 标准库 + ctypes：
      - 启动时开进程 DPI 感知；以 stdio 拉起同目录的
        FlaUI.Mcp.exe，代客户端完成 MCP initialize 握手（之后发
        notifications/initialized），成功置 ready；
      - 读线程逐行读子进程 stdout，带 id 的响应按 id 唤醒等待者；
        子进程发来的请求只代答 ping，其余回 -32601；子进程死后下
        一条请求自动重启并重新握手；
      - ThreadingHTTPServer 只绑 127.0.0.1:8100：GET /health 免
        密钥，返回 {"ok": true, "ready": bool, "version": "2.1",
        "pid": int, "virtual_tools": [...]}；POST /rpc 校验请求头
        X-Bridge-Key 与 bridge_key.txt（常量时间比较、每次现读），
        请求体是一条 JSON-RPC，带 id 的转发并等同 id 响应（桥内
        超时 90 秒回 504 并强制重置卡死的子进程；客户端超时设
        120 秒，故意大于桥内超时，避免客户端先断），不带 id 的
        通知转发并回 202；
      - 稳定性三件：日志 bridge.log 达 5 MB 自动轮转（只留一份
        .1）；HTTP 层忽略短连接的连接重置类错误（WinError 10054
        家族），不刷错误日志；
      - 窗口匹配要排除假窗口与输入法窗口：标题/类名为
        WxTrayIconMessageWindow、Default IME、MSCTFIME UI、
        EVR Fullscreen Window 的不是真窗口；含 wetype/输入法 的
        窗口（微信输入法组件）除非目标明确是输入法否则跳过；
        应用名做中英文别名展开（如 wechat/weixin/微信、
        notepad/记事本 同组匹配）；
      - 拦截 tools/list 追加 7 个虚拟工具 schema、拦截 tools/call
        本地执行：bridge_windows（枚举显示器与全部顶层窗口：标
        题/进程/pid/rect/最小化状态/所在屏，并对应 FlaUI 的
        windows_list_windows handle）、bridge_activate_window
        （跨屏原位还原+聚焦已有窗口，含最小化与托盘唤醒，默认不
        挪屏）、bridge_find_elements（桥内对 snapshot 树按关键词/
        角色/深度/仅交互过滤，输出带祖先路径与 ref）、bridge_open
        （ShellExecuteW 打开 exe/UWP/URL/URI/文件/文件夹；
        reuseExisting 默认 true，已安装应用先尝试 activate 复用，
        但 cmd/powershell/pwsh/wt/notepad/explorer 等多实例程序
        与带 args 时默认不复用）、bridge_paste（复用子进程的
        windows_set_clipboard + windows_batch 执行可选点 ref 聚焦
        + 可选 Ctrl+A + Ctrl+V + 可选回车，不直接调 SendInput）、
        bridge_screenshot_compact（GDI+ 抓屏或按进程/标题抓窗，
        缩放成 JPEG，返回含 captureSource/各屏 rect 与缩放/
        captureRegion/imageSize/scale 的元数据，并记录坐标变换）、
        bridge_click_xy（coordSpace="image" 时按最近一次 compact
        截图的变换换算到物理像素，SendInput 点击）；
      - 转发 windows_snapshot 时支持可选过滤参数 query/roles/
        maxDepth/interactiveOnly/maxResults（桥内裁剪）；
      - 日志写同目录 bridge.log，只记时间/方法/工具名/耗时/错误，
        绝不记请求或响应内容。
   c. start-bridge.cmd：cd 到 %USERPROFILE%\FlaUI-MCP，用 uv 托
      管 CPython 的带版本号真实路径（形如 %USERPROFILE%\
      AppData\Roaming\uv\python\cpython-3.12.13-windows-x86_64-
      none\python.exe，不要用不带版本号的 junction 路径，会报
      os error 448）运行 bridge.py，进程输出追加到
      bridge-stderr.log（不要写 bridge.log——那是 bridge.py 自己
      的结构化日志，两边同写一个文件会抢锁丢日志）。
7) 建计划任务：schtasks /create /tn "flaui-mcp-bridge" /tr
   "%USERPROFILE%\FlaUI-MCP\start-bridge.cmd" /sc onlogon /ru
   <用户名> /it /f，然后 /run 启动它，等 15 秒。
8) 自检：Invoke-WebRequest http://127.0.0.1:8100/health 应返回
   ready=true、version="2.1"；再带 X-Bridge-Key 请求头 POST
   /rpc 发一条 tools/list，应数到 39 个工具。不达标就按日志排障
   修好再回报，不要把未完成状态当完成回报。

回报格式（严格按这个块输出，不要加密钥明文）：
PC_TAILSCALE_IP=<100.x 地址>
BRIDGE_HEALTH=<health 接口的原始 JSON>
TOOLS_COUNT=<tools/list 数到的工具数>
FLAUI_SHA256_OK=<yes/no>
SSH_PUBKEY_PLACED=<yes/no>
TASK_STATUS=<计划任务状态>
BRIDGE_KEY_LOCATION=%USERPROFILE%\FlaUI-MCP\bridge_key.txt（密钥请用户本人从该文件取，给 Muse 时走安全录入，不要贴在回报里）
NOTES=<遇到的问题与处理，没有就写 none>
```

**Muse 接管清单（收到回报后依次做）**

1. 核对回报：BRIDGE_HEALTH 里 ready=true、version="2.1"，TOOLS_COUNT=39；缺项先记下，接管后用 SSH 补。
2. 从用户处经安全录入拿到桥密钥明文，写入 VM 客户端目录的 `flaui_bridge_key`（权限 600），永不打印。
3. 填 tunnel.env（PC 的 Tailscale IP、用户名、SSH 私钥路径、代理）→ `./venv/bin/python flaui_call.py health` 应直接通（客户端自带隧道自愈，会自己拉起隧道）。
4. 跑第 10 节端到端验收清单，全过才算接管完成；不过的项按第 9 节排障顺序处理。

### 阶段 A：基础链路（Tailscale + SSH）

1. VM 与目标PC 都装 Tailscale、登入同一 tailnet；记下两边地址（参数表）。
2. 目标PC 开 OpenSSH Server，并改 `sshd_config`：`PasswordAuthentication no`、`AllowTcpForwarding yes`（出厂为 no，必须改）；防火墙只放行 Tailscale 网段（100.64.0.0/10）——**注意安装器自带的默认入站规则 `OpenSSH-Server-In-TCP` 放行任意来源，必须把它的 RemoteAddress 改成 100.64.0.0/10（或禁用它再自建规则），只新增规则不处理默认规则等于没收紧**。
3. VM 生成专用 SSH 密钥对；公钥放到 PC：主账号是管理员时，公钥文件是 `C:\ProgramData\ssh\administrators_authorized_keys`（写后收紧 ACL，只留管理员与 SYSTEM）；非管理员账号则放该用户 `~\.ssh\authorized_keys`。
4. 验证：VM 上 `ssh -F ssh_config_<PC名> <PC名>` 能免密登录（此会话是 Session 0，只用于运维与传文件，看不见桌面，属正常）。

现成的 ssh_config 模板（放 VM 的客户端目录，名字自取）：

```sshconfig
Host <PC名>
  HostName <目标PC的Tailscale地址>
  User <用户名>
  IdentityFile ~/.ssh/<PC名>_bridge
  UserKnownHostsFile ~/.ssh/known_hosts
  StrictHostKeyChecking accept-new
  BatchMode yes
  ConnectTimeout 15
  ProxyCommand nc -X connect -x <代理地址:端口> %h %p
```

（VM 能直连 tailnet 时删掉 ProxyCommand 一行。）

### 阶段 B：FlaUI-MCP 与桥（目标PC 侧）

1. 在 VM 上下载 FlaUI-MCP 发布包并校验 SHA256；生成桥密钥（48 位十六进制随机串）。
2. 经 scp（走同一 SSH 通道）把四件套推到 `C:\Users\<用户名>\FlaUI-MCP\`：FlaUI.Mcp.exe、bridge.py、start-bridge.cmd、bridge_key.txt。162 MB 传输约需 2–3 分钟。
3. 建登录自启任务（SSH 里执行）：
   `schtasks /create /tn "flaui-mcp-bridge" /tr "C:\Users\<用户名>\FlaUI-MCP\start-bridge.cmd" /sc onlogon /ru <用户名> /it /f`
   然后 `schtasks /run /tn "flaui-mcp-bridge"` 立即启动一次；等十几秒（桥要先完成与子进程的握手才绑端口），再做第 10 节验收第 1–2 项。
4. start-bridge.cmd 全文（三行实质内容）：

```bat
@echo off
rem FlaUI-MCP bridge launcher - runs in the interactive session via the
rem "flaui-mcp-bridge" logon scheduled task. Uses the real (non-junction)
rem uv-managed CPython path; the junction path fails with os error 448.
rem Redirects process stderr/stdout to bridge-stderr.log so it never collides
rem with bridge.py's own structured bridge.log.
cd /d %USERPROFILE%\FlaUI-MCP
"%USERPROFILE%\AppData\Roaming\uv\python\cpython-3.12.13-windows-x86_64-none\python.exe" bridge.py >> bridge-stderr.log 2>&1
```

必须用带版本号的**真实路径**：不带版本号的 junction 路径（`cpython-3.12-windows-x86_64-none`）在部分会话下报 os error 448「不受信任的装入点」（实测踩过）。

桥没在跑时的恢复手法（记住这一条就够）：SSH 到 PC 执行 `schtasks /run /tn "flaui-mcp-bridge"`，等约 15 秒再查健康状态。

### 阶段 C：桥的规格（bridge.py v2.1 / start-bridge.cmd / bridge_key.txt）

这三件是自写的，没有现成下载。桥的职责一句话：**住在交互会话里，把 stdio 型的 FlaUI.Mcp.exe 包装成一个带密钥的本地 HTTP JSON-RPC 服务，并在桥层注入 7 个高杠杆虚拟工具（多屏感知、窗口唤醒、视觉兜底）**。照下面的规格可复写出一份等价实现；文末附可直接投喂给 coding agent 的复现提示词。

**C-1 基础层（与 v1 相同，向后兼容旧客户端）**

1. 定位：与 FlaUI.Mcp.exe、bridge_key.txt 同目录运行；启动时先检查 exe 在不在，缺失就记日志退出。只用 Python 标准库（另加 ctypes 调 Win32/GDI+，见 C-2）。
2. 子进程管理：以 stdio（文本模式、行缓冲）拉起 FlaUI.Mcp.exe，stderr 丢弃；一个读线程逐行读子进程 stdout 并按 JSON 解析。
3. 握手由桥代办：启动后桥自己向子进程发 `initialize`（protocolVersion 用服务端支持的版本，如 2025-03-26；clientInfo 自报 bridge 名与版本号），收到结果再发 `notifications/initialized`，置 ready=true；握手失败 ready=false 并记日志。
4. HTTP 面（ThreadingHTTPServer，只绑 127.0.0.1:<桥端口>）：
   - `GET /health`（免密钥）：返回 `{"ok": true, "ready": <bool>, "version": "2.1", "pid": <int>, "virtual_tools": [<7 个工具名>]}`；其余路径 404。
   - `POST /rpc`（需请求头 `X-Bridge-Key`）：每次请求现读 bridge_key.txt 并用常量时间比较（hmac.compare_digest），不符 401；请求体是一条 JSON-RPC——带 id 的按 id 登记到 pending 表后写入子进程 stdin，读线程收到同 id 响应再唤醒等待者（**桥内超时 90 秒**，超时回 504 + JSON-RPC 错误体，**并强制重置卡死的子进程**）；不带 id 的是通知，直接转发并回 202 空体。客户端（flaui_call.py）的超时设 120 秒，故意大于桥内 90 秒，避免客户端先断连。
   - 子进程若发来 server-initiated 请求：只代答 `ping`，其余回 -32601。
5. 自愈：子进程已死时，下一条请求先重启子进程并重做握手；进程被停时把所有 pending 等待者以空响应释放，避免调用方悬死。
6. 密钥与日志：bridge_key.txt 是部署时生成的随机密钥，只经 scp 推送、不过聊天；日志追加写同目录 bridge.log，只记时间、方法/工具名、耗时与错误，**永不记请求/响应载荷**，写日志失败不许影响主流程；**日志达 5 MB 自动轮转**（只留一份 .1）。进程自身的 stdout/stderr 由 start-bridge.cmd 重定向到 **bridge-stderr.log**，与 bridge.log 分开，互不抢锁。
7. 连接噪声免疫：HTTP 服务层（handle_error）忽略短连接的连接重置类错误（ConnectionResetError / BrokenPipeError / ConnectionAbortedError，即 WinError 10054 家族），不让探活/断开把错误日志刷满。

**C-2 虚拟工具层（v2.0/v2.1 的核心增量）**

桥拦截 `tools/list`：在 FlaUI 原生 32 个 windows_* 工具之外，追加 7 个 bridge_* 虚拟工具的 schema；桥拦截 `tools/call`：目标是虚拟工具时桥本地执行，否则转发给子进程。桥启动时先开启进程级 DPI 感知（SetProcessDpiAwareness），保证多屏坐标与截图都是物理像素。

1. **bridge_windows** `{query?, includeHidden?}`——多屏窗口总览：用 EnumDisplayMonitors/GetMonitorInfoW 枚举显示器（index、rect、缩放、是否主屏）；枚举全部顶层窗口（标题、进程名、pid、rect），用 GetWindowPlacement 判状态（normal/maximized/minimized），按 rect 算每个窗口所在屏，并通过解析 FlaUI 的 windows_list_windows 输出把系统窗口与 FlaUI 的 handle（w1、w2…）对应起来。输出含 MONITORS 与 WINDOWS 两段。
2. **bridge_activate_window** `{title?, processName?, moveToMonitor?, tryTray=true}`——按标题子串或进程名找已有窗口（跨屏、含最小化）：ShowWindow 还原 + SetForegroundWindow 聚焦，**默认原位唤醒（不传 moveToMonitor 就不挪屏）**；找不到窗口时走托盘唤醒（枚举托盘图标按关键词双击/点击）。返回 JSON：handle、title、process、monitor、previousMonitor、previousState、currentState、rect、inPlace。
3. **bridge_find_elements** `{handle?, query?, roles?, interactiveOnly?, maxDepth?, maxResults?, verbose?}`——桥内调 windows_snapshot 拿树后本地过滤（关键词/角色/深度/仅交互控件），按「祖先路径 + [ref=…]」输出命中的元素，并报告 total_nodes/matched/reduced 比例。返回的 ref 可直接喂 windows_click / windows_batch。
4. **bridge_open** `{target, args?, waitMs?, listWindows?, reuseExisting?}`——用 ShellExecuteW 打开任意目标：exe、UWP（如 calc.exe、ms-settings:bluetooth 这类 URI）、URL、文件、文件夹。**reuseExisting 默认 true**：对「看起来是已安装应用」的目标，先在任意屏（含最小化）找已有窗口并 activate 复用，避免多开；**例外**：cmd / powershell / pwsh / wt / notepad / explorer 这类天生多实例的程序默认不复用（且带 args 时也不复用）。返回打开结果 + 最新窗口列表。
5. **bridge_paste** `{text, ref?, selectAll?, submit?, waitAfterMs?}`——中文/长文本的防输入法输入，一次调用完成。实现是**复用 FlaUI 子进程的原生工具**（不是桥自己调剪贴板 API/SendInput——纯 SendInput 不认 ref）：先经子进程调 windows_set_clipboard 写入 text，再经子进程调 windows_batch 执行 [click(ref)（如给了 ref）、wait 80ms、Ctrl+A（如 selectAll）、Ctrl+V、wait 80ms + Enter（如 submit）]。
6. **bridge_screenshot_compact** `{monitor?, title?, processName?, maxWidth=1280, quality=65, region?}`——视觉兜底截图：用 GDI+ 抓取（整块指定屏 / monitor="all" 双屏 / 按 title 或 processName 只抓某个窗口所在的区域），缩放为 JPEG（约 40–90 KB）。返回图片 + JSON 元数据（captureSource、各屏 rect 与缩放、captureRegion、imageSize、scaleX/scaleY），并把这次抓取的坐标变换记为「最近一次变换」供 click_xy 使用。
7. **bridge_click_xy** `{x, y, button?, doubleClick?, coordSpace?, imageWidth?, imageHeight?, waitAfterMs?}`——坐标点击兜底：coordSpace="image" 时按「最近一次 compact 截图」的变换把图内坐标换算成物理像素（自动处理多屏偏移与各屏不同缩放）；coordSpace 缺省为物理坐标。用 SendInput 绝对坐标点击（HiDPI 感知）。返回实际点击的物理坐标与点击后的前台窗口标题。

**C-2 附：窗口匹配的排除名单与别名（activate / find / windows 共用，微信 4.x 实测）**

- **假窗口排除**：标题或类名命中 `WxTrayIconMessageWindow`（微信托盘消息窗）、`Default IME`、`MSCTFIME UI`、`EVR Fullscreen Window` 的窗口不是可操作真窗口，匹配时一律跳过——否则 bridge_activate_window 会「唤醒」一个看不见的托盘窗还报成功。
- **输入法窗口**：标题/进程含 `wetype` 或「输入法」的窗口（微信输入法组件，如「微信输入法-关于」wetype_update）默认跳过，除非调用目标明确就是输入法。
- **中英文别名展开**：应用名匹配前做别名组展开，同一组的名字互认（如 {wechat, weixin, 微信}、{notepad, 记事本}），这样按进程名 Weixin 找「微信」标题的窗口才不会落空。

**C-3 windows_snapshot 透明过滤**

桥转发 windows_snapshot 时识别可选参数 query / roles / maxDepth / interactiveOnly / maxResults：先向子进程取全树，再在桥内按 C-2.3 的同一套过滤逻辑裁剪后返回（原生 FlaUI 没有这些参数，是桥层加的）。bridge_find_elements 就是这套过滤的独立入口。

**复现提示词（把下面整段连同本文档交给任意 coding agent，即可让它写出等价的桥）**

```text
请用 Python 标准库 + ctypes（不许引入第三方包）写两个文件，部署在
Windows 用户的交互会话里（由登录计划任务拉起），运行环境是 uv 托管
的 CPython 3.12：

1) bridge.py —— 一个 stdio→HTTP 桥（版本自报 2.1）：
   基础层：
   - 与 FlaUI.Mcp.exe（stdio 型 MCP 服务端，NDJSON 收发 JSON-RPC）和
     bridge_key.txt（一行随机密钥）同目录；
   - 启动时开启进程 DPI 感知，再以 stdio 拉起 FlaUI.Mcp.exe 子进程，
     代客户端完成 MCP initialize 握手（随后发
     notifications/initialized），成功后标记 ready；
   - 读线程逐行读子进程 stdout：带 id 的响应按 id 唤醒等待者；子进程
     发来的请求只代答 ping，其余回 -32601；
   - 对外开只绑 127.0.0.1 的 ThreadingHTTPServer：
     GET /health 免密钥，返回 {"ok": true, "ready": bool,
     "version": "2.1", "pid": int, "virtual_tools": [...]}；
     POST /rpc 校验请求头 X-Bridge-Key 与 bridge_key.txt（常量时间
     比较，每次请求现读文件）：请求体是一条 JSON-RPC，带 id 的转发
     并等同 id 响应（桥内超时 90 秒，超时回 504 并强制重置卡死的
     子进程；客户端超时另设 120 秒，故意大于桥内超时），不带 id
     的通知直接转发并回 202；
   - 子进程死后，下一条请求自动重启并重新握手；日志只记时间、方法/
     工具名、耗时和错误，绝不记请求/响应内容，日志写失败不影响主
     流程；日志达 5 MB 自动轮转（只留一份 .1）；HTTP 层忽略短连接
     的连接重置类错误（WinError 10054 家族），不刷错误日志；
   - 窗口匹配排除假窗口（WxTrayIconMessageWindow、Default IME、
     MSCTFIME UI、EVR Fullscreen Window）与输入法窗口（含
     wetype/输入法 的窗口，目标明确是输入法时除外），应用名做中
     英文别名展开（wechat/weixin/微信、notepad/记事本同组互认）；
   虚拟工具层（拦截 tools/list 追加 schema、拦截 tools/call 本地执行）：
   - bridge_windows：枚举显示器（rect/缩放/主屏）与全部顶层窗口
     （标题/进程/pid/rect/GetWindowPlacement 状态/所在屏），并把系统
     窗口与 FlaUI 的 windows_list_windows handle 对应起来输出；
   - bridge_activate_window {title|processName, moveToMonitor?,
     tryTray}：跨屏找已有窗口（含最小化），ShowWindow 还原 +
     SetForegroundWindow 聚焦，默认原位不挪屏；找不到时尝试托盘
     唤醒；返回含 monitor/previousState/currentState/inPlace 的 JSON；
   - bridge_find_elements {handle?, query?, roles?, interactiveOnly?,
     maxDepth?, maxResults?}：桥内对 windows_snapshot 的树本地过滤，
     按「祖先路径 + [ref]」输出，ref 可直接用于 windows_click/batch；
   - bridge_open {target, args?, reuseExisting?}：ShellExecuteW
     打开 exe/UWP/URL/URI/文件/文件夹；reuseExisting 默认 true：
     已安装应用先在任意屏（含最小化）找已有窗口 activate 复用，
     但 cmd/powershell/pwsh/wt/notepad/explorer 等多实例程序默认
     不复用、带 args 时也不复用；返回结果 + 最新窗口列表；
   - bridge_paste {text, ref?, selectAll?, submit?}：实现必须复用
     子进程的原生工具——先调 windows_set_clipboard 写 text，再调
     windows_batch 执行 [click(ref)?, Ctrl+A?, Ctrl+V, Enter?]
     （不要自己调剪贴板 API 或 SendInput，纯 SendInput 不认 ref）；
   - bridge_screenshot_compact {monitor?|title?|processName?,
     maxWidth, quality}：GDI+ 抓屏/抓窗，缩放成 JPEG，返回图片 +
     含 captureSource/各屏 rect 与缩放/captureRegion/imageSize/
     scale 的 JSON 元数据，并记录本次坐标变换为「最近一次变换」；
   - bridge_click_xy {x, y, coordSpace?}：coordSpace="image" 时按
     最近一次 compact 截图的变换换算到物理像素（处理多屏偏移与
     不同缩放），SendInput 点击，返回实际物理坐标与前台窗口标题；
   - windows_snapshot 转发时支持可选过滤参数 query/roles/maxDepth/
     interactiveOnly/maxResults（桥内裁剪后再返回）。
2) start-bridge.cmd —— cd 到安装目录，用 uv CPython 的带版本号真实
   路径（不要用 junction 路径，会报 os error 448）运行 bridge.py，
   进程输出追加到 bridge-stderr.log（与 bridge.py 自写的结构化
   日志 bridge.log 分开，互不抢锁）。

验收：启动后 GET /health 返回 ready=true 且 version="2.1"；带正确
密钥 POST /rpc 发 tools/list 应得 39 个工具（32 windows_* + 7
bridge_*）；密钥错误返回 401；杀掉 FlaUI.Mcp.exe 后再发一条请求，
桥能自动拉起并正常回应；bridge_windows 能列出双屏与每窗所在屏/
最小化状态；对一个最小化在副屏的应用调 bridge_activate_window，
应原位还原且焦点进该窗口；bridge_screenshot_compact
{"processName": ...} 能只截该窗口，bridge_click_xy 用该图坐标
点击应落在该屏的正确物理位置。
```

### 阶段 D：VM 侧隧道（mcp-tunnel.sh / ensure-tunnel.sh / tunnel.env）

隧道是按需启动的自愈环：没有 cron、没有轮询——agent 干活前调一次 ensure-tunnel.sh，环自己在后台保持连接（断线退避重连；PC 从未可达时 10 次快速失败后退出，等下次按需再拉）。检测用 PID 文件，不用 pgrep（`pgrep -f` 会匹配到执行命令自身）。

`tunnel.env`（放客户端目录，权限 600；被 flaui_call.py 的自愈逻辑与手动 ensure 调用读取）：

```bash
TAILSCALE_IP=<目标PC的Tailscale地址>
SSH_USER=<用户名>
SSH_KEY=<VM上SSH私钥的绝对路径>
EGRESS_PROXY=<代理地址:端口>
```

（VM 能直连 tailnet 时删掉 EGRESS_PROXY 一行。）

`mcp-tunnel.sh` 全文（端口在脚本内以默认值写死：本地 18100 → PC 8100；改端口时与参数表、桥、客户端四处一起改）：

```bash
#!/bin/bash
# Self-healing SSH tunnel (no ControlMaster multiplexing).
# Forwards VM 127.0.0.1:18100 -> PC 127.0.0.1:8100 (FlaUI-MCP bridge).
#
# TEMPLATE — set these to your own values before use. Nothing in this file
# is specific to one setup: there are no hardcoded addresses, accounts,
# key paths, or proxy hostnames below.
#
# Required environment variables:
#   TAILSCALE_IP   your PC's Tailscale IP (the SSH target)
#   SSH_USER       the SSH account on the PC (key login, no password)
#   SSH_KEY        path to your SSH private key (0600)
# Optional:
#   EGRESS_PROXY   your VM's egress proxy host:port (host:port form).
#                  Set it only if your VM cannot reach the tailnet directly.
#                  If unset, ssh connects directly (no ProxyCommand).
#   SSH_CMD (default /usr/bin/ssh), TUNNEL_LOG, TUNNEL_MAX_INITIAL_FAILURES=10,
#   TUNNEL_BACKOFF_BASE=5, TUNNEL_BACKOFF_MAX=60
#
# EVENT-DRIVEN, NOT POLLING: this script is started ON DEMAND only — the
# agent runs it (via ensure-tunnel.sh) right before a desktop task. Nothing
# wakes up on a timer, no agent run, no tokens while it idles. While it runs,
# the loop below keeps itself alive: if ssh drops AFTER a successful
# connection, it reconnects with backoff, forever. If the PC was never
# reachable (off / Tailscale off / sshd down), it gives up after
# MAX_INITIAL_FAILURES consecutive fast failures and exits — the next
# on-demand check will try again. That is the whole watchdog: a dumb shell
# loop, not a cron.
set -u

# Die as a group. ensure-tunnel.sh starts this script via setsid, so it
# leads its own process group; when the loop is killed, its ssh child
# must die too — otherwise the orphan keeps holding the forwarded port
# and every later check sees a "listening" but dead tunnel.
# Note: ssh & sleep are run in background + `wait`, because bash defers
# TERM traps while waiting on a foreground child; `wait` is immediately
# interruptible by SIGTERM/SIGINT. Disarm trap inside handler to prevent
# signal re-entry when `kill 0` signals our own process group.
if [ "$(ps -o pgid= -p $$ 2>/dev/null | tr -d ' ')" = "$$" ]; then
  trap 'trap - EXIT TERM INT; kill 0 2>/dev/null; exit' EXIT TERM INT
fi

if [ -z "${TAILSCALE_IP:-}" ]; then
  echo "error: TAILSCALE_IP is not set — set it to your PC's Tailscale IP before use" >&2
  exit 2
fi
if [ -z "${SSH_USER:-}" ]; then
  echo "error: SSH_USER is not set — set it to the SSH account on the PC before use" >&2
  exit 2
fi
if [ -z "${SSH_KEY:-}" ]; then
  echo "error: SSH_KEY is not set — set it to the path of your SSH private key (0600)" >&2
  exit 2
fi

SSH_CMD="${SSH_CMD:-/usr/bin/ssh}"
LOG="${TUNNEL_LOG:-$HOME/workspace/mcp-client/tunnel-restarts.log}"
PIDFILE="$HOME/workspace/mcp-client/mcp-tunnel.pid"
MAX_INITIAL_FAILURES="${TUNNEL_MAX_INITIAL_FAILURES:-10}"
BACKOFF_BASE="${TUNNEL_BACKOFF_BASE:-5}"
BACKOFF_MAX="${TUNNEL_BACKOFF_MAX:-60}"
CONNECTED_SECS="${TUNNEL_CONNECTED_SECS:-30}"

echo $$ >"$PIDFILE"

failures=0
reconnects=0
connected_once=0
delay="$BACKOFF_BASE"

log() { echo "$(date -Is) $*" >>"$LOG"; }

SSH_OPTS=(
  -i "$SSH_KEY"
  -o StrictHostKeyChecking=accept-new
  -o "UserKnownHostsFile=$HOME/.ssh/known_hosts"
  -o BatchMode=yes
  -o ExitOnForwardFailure=yes
  -o ServerAliveInterval=30
  -o ServerAliveCountMax=3
  -L 18100:127.0.0.1:8100 -N
)
if [ -n "${EGRESS_PROXY:-}" ]; then
  SSH_OPTS+=(-o "ProxyCommand=nc -X connect -x $EGRESS_PROXY %h %p")
fi

while true; do
  start="$(date +%s)"
  "$SSH_CMD" "${SSH_OPTS[@]}" "$SSH_USER@$TAILSCALE_IP" &
  wait $!
  rc=$?
  elapsed=$(( $(date +%s) - start ))

  # A run lasting >=CONNECTED_SECS counts as "was connected" (ssh -N only
  # exits on drop / clean close after that long); reset the never-connected
  # counter.
  if [ "$elapsed" -ge "$CONNECTED_SECS" ]; then
    connected_once=1
    failures=0
    delay="$BACKOFF_BASE"
    log "tunnel dropped after ${elapsed}s (exit $rc); reconnecting"
  else
    if [ "$connected_once" -eq 1 ]; then
      # Was connected before: the drop is transient (or the PC went off
      # mid-session). Keep retrying with backoff, forever, in this background
      # process — it costs no agent tokens. It only ends when the tunnel is
      # killed or the PC comes back.
      reconnects=$((reconnects + 1))
      log "tunnel down after ${elapsed}s (exit $rc), reconnect attempt $reconnects (was connected before, retrying)"
    else
      failures=$((failures + 1))
      log "tunnel ssh exited after ${elapsed}s (exit $rc), consecutive fast failure $failures/$MAX_INITIAL_FAILURES"
      if [ "$failures" -ge "$MAX_INITIAL_FAILURES" ]; then
        log "giving up: PC never reachable after $failures attempts; next on-demand check will retry"
        exit 1
      fi
    fi
  fi

  sleep "$delay" &
  wait $!
  delay=$(( delay * 2 ))
  [ "$delay" -gt "$BACKOFF_MAX" ] && delay="$BACKOFF_MAX"
done
```

`ensure-tunnel.sh` 全文（幂等，随时可调；exit 0 = 隧道在，exit 2 = PC 大概率关机/未登录/Tailscale 或 sshd 没起）：

```bash
#!/bin/bash
# On-demand tunnel check. Idempotent; safe to call any time.
# Forwards VM 127.0.0.1:18100 -> PC 127.0.0.1:8100 (FlaUI-MCP bridge).
#
# CALL THIS ONLY BEFORE A DESKTOP TASK. There is deliberately NO cron and NO
# polling behind it (a 5-minute check would be 288
# agent runs/day and burn the token quota — rejected in favour of
# wake-on-demand: silent otherwise).
#
# How it works: this script starts mcp-tunnel.sh if it is not already
# running. mcp-tunnel.sh IS the loop (self-healing, backoff, give-up after
# 10 fast failures when the PC was never reachable) — there is no separate
# supervisor and no systemd. The loop is a dumb shell process: no agent,
# no tokens while it runs. After a VM replacement the loop is gone; the
# next on-demand call restarts it.
#
# Detection uses a PID file (mcp-tunnel.sh writes its own PID), NOT pgrep:
# pgrep -f matches this very script's own command line and gives false
# positives when run from an agent exec call.
#
# Exit codes: 0 = tunnel listening on 18100; 2 = started it but no listener
# within 10s (PC likely off / Tailscale off / sshd down / MCP server down —
# check those first, do NOT retry in a loop here; the loop keeps retrying
# in the background, and the next on-demand call tries again).
# Every (re)start is logged to tunnel-restarts.log so stuck points are
# remembered.
set -u
TUNNEL_SCRIPT="$(dirname "$0")/mcp-tunnel.sh"
PIDFILE="$HOME/workspace/mcp-client/mcp-tunnel.pid"
LOG="$HOME/workspace/mcp-client/tunnel-restarts.log"

# --force: the stale-tunnel case. Something still listens on 18100 (the
# old ssh), but the far end is dead, so connections die mid-flight. Kill
# the old tunnel's whole process group (mcp-tunnel.sh runs under setsid
# and traps to take its ssh child with it), wait for the port to free,
# then fall through and start a fresh loop.
if [ "${1:-}" = "--force" ]; then
  if [ -f "$PIDFILE" ] && kill -0 "$(cat "$PIDFILE")" 2>/dev/null; then
    TPID="$(cat "$PIDFILE")"
    PGID="$(ps -o pgid= -p "$TPID" 2>/dev/null | tr -d ' ')"
    if [ -n "$PGID" ]; then
      kill -TERM -- "-$PGID" 2>/dev/null || kill -TERM "$TPID" 2>/dev/null
    else
      kill -TERM "$TPID" 2>/dev/null
    fi
    echo "$(date -Is) tunnel force-restart: killed group of pid $TPID" >>"$LOG"
  fi
  for _ in $(seq 1 10); do
    ss -ltn 2>/dev/null | grep -q ':18100 ' || break
    sleep 0.5
  done
fi

# Tunnel is up if something is listening on 18100.
if ss -ltn 2>/dev/null | grep -q ':18100 '; then
  exit 0
fi

# Loop already running? Check its PID file.
if [ -f "$PIDFILE" ] && kill -0 "$(cat "$PIDFILE")" 2>/dev/null; then
  for _ in $(seq 1 10); do
    sleep 1
    if ss -ltn 2>/dev/null | grep -q ':18100 '; then
      exit 0
    fi
  done
  exit 2
fi

# Start the loop detached (no systemd: /etc does not survive VM replacement).
setsid "$TUNNEL_SCRIPT" >>"$LOG" 2>&1 </dev/null &
echo "$(date -Is) tunnel loop (re)started on demand" >>"$LOG"

for _ in $(seq 1 10); do
  sleep 1
  if ss -ltn 2>/dev/null | grep -q ':18100 '; then
    exit 0
  fi
done
exit 2
```

注：脚本里的 `$HOME/workspace/mcp-client/` 是客户端目录的约定位置，换目录时全局替换这两处路径。

### 阶段 E：VM 侧客户端（flaui_call.py 全文）

放客户端目录，venv 的 python 运行（venv 只需 httpx）。桥密钥存同目录 `flaui_bridge_key`（权限 600），客户端读文件、永不打印。客户端已内置隧道自愈（规则六）：连接失败时自动跑一次 ensure-tunnel.sh 再重试（假活自动 `--force` 重拉），每个进程最多自愈一次。

```python
#!/usr/bin/env python3
"""Minimal client for the FlaUI-MCP bridge on the target PC.

Talks JSON-RPC over HTTP to http://127.0.0.1:18100/rpc (SSH tunnel to the
bridge in the PC's interactive session). The bridge owns the MCP initialize
handshake, so this client sends tools/list and tools/call directly.

Usage:
  flaui_call.py list-tools
  flaui_call.py call <tool> '<json-args>'
  flaui_call.py health
"""
import base64
import itertools
import json
import os
import random
import subprocess
import sys
import time

import httpx

URL = "http://127.0.0.1:18100"
HERE = os.path.dirname(os.path.abspath(__file__))
KEY_FILE = os.path.join(HERE, "flaui_bridge_key")
# Ids must be unique across client processes: the bridge matches replies
# by id, and a fixed 1000-start let a late reply be delivered to the next
# process's first request (observed live: list_windows received a
# stale focused-element reply).
_ids = itertools.count(random.randint(100_000, 900_000) * 1000)


def _key():
    with open(KEY_FILE, "r", encoding="utf-8") as f:
        return f.read().strip()


_healed = False


def _heal_tunnel(force=False):
    """Run ensure-tunnel.sh once (user rule 6): callers should never
    spend a separate step on tunnel upkeep. Returns the script's exit
    code (0 = tunnel up, 2 = PC unreachable). At most one heal per
    process, so a dead PC can't cause a heal storm.

    force=True is for the stale-tunnel case (port listening locally but
    the far end is dead): ensure-tunnel.sh --force kills the old tunnel
    process group first, because a plain ensure sees :18100 listening
    and exits 0 without doing anything."""
    global _healed
    if _healed:
        return 2
    _healed = True
    print("[flaui_call] connection failed; running ensure-tunnel.sh%s once"
          % (" --force" if force else ""), file=sys.stderr)
    try:
        p = subprocess.run(
            ["bash", "-c",
             "set -a; [ -f ./tunnel.env ] && . ./tunnel.env; "
             "./ensure-tunnel.sh" + (" --force" if force else "")],
            cwd=HERE, capture_output=True, text=True, timeout=90)
        return p.returncode
    except (OSError, subprocess.TimeoutExpired) as exc:
        print("[flaui_call] ensure-tunnel failed: %r" % (exc,),
              file=sys.stderr)
        return 2


# Transport failures that justify one heal+retry. ConnectError /
# ConnectTimeout mean nothing is listening (plain heal). RemoteProtocol-
# Error / ReadError are the stale-tunnel signature: the local ssh still
# accepts the TCP connection, then the forward dies mid-flight (force
# heal: the old tunnel process group must be killed and restarted).
_HEALABLE = (httpx.ConnectError, httpx.ConnectTimeout,
             httpx.RemoteProtocolError, httpx.ReadError)


def _heal_for(exc):
    return _heal_tunnel(
        force=not isinstance(exc, (httpx.ConnectError,
                                   httpx.ConnectTimeout)))


def rpc(method, params=None, timeout=120):
    payload = {"jsonrpc": "2.0", "id": next(_ids), "method": method}
    if params is not None:
        payload["params"] = params
    try:
        with httpx.Client(trust_env=False, timeout=timeout) as c:
            r = c.post(URL + "/rpc", json=payload,
                       headers={"X-Bridge-Key": _key()})
    except _HEALABLE as exc:
        if _heal_for(exc) != 0:
            raise RuntimeError(
                "bridge unreachable and ensure-tunnel could not restore "
                "it (PC off / not logged in / Tailscale or sshd down) — "
                "do not retry in a loop")
        payload["id"] = next(_ids)
        with httpx.Client(trust_env=False, timeout=timeout) as c:
            r = c.post(URL + "/rpc", json=payload,
                       headers={"X-Bridge-Key": _key()})
    r.raise_for_status()
    return r.json()


def main(argv):
    if len(argv) < 2:
        print(__doc__)
        return 2
    cmd = argv[1]
    if cmd == "health":
        try:
            with httpx.Client(trust_env=False, timeout=15) as c:
                r = c.get(URL + "/health")
        except _HEALABLE as exc:
            if _heal_for(exc) != 0:
                print('{"ok": false, "error": "tunnel down, heal failed"}')
                return 1
            with httpx.Client(trust_env=False, timeout=15) as c:
                r = c.get(URL + "/health")
        print(r.text)
        return 0
    if cmd == "list-tools":
        resp = rpc("tools/list")
        tools = resp.get("result", {}).get("tools", [])
        for t in tools:
            print(t["name"])
        print("TOTAL", len(tools))
        return 0
    if cmd == "call":
        name = argv[2]
        args = json.loads(argv[3]) if len(argv) > 3 else {}
        resp = rpc("tools/call", {"name": name, "arguments": args})
        # Image content (screenshots) is tens of KB of base64: decode it
        # to a file and reference the path instead of truncating the
        # JSON mid-image (the old [:6000] print corrupted every CLI
        # screenshot). Scripts that import rpc() are unaffected.
        content = resp.get("result", {}).get("content", [])
        stamp = time.strftime("%Y%m%d_%H%M%S")
        for i, item in enumerate(content):
            if item.get("type") == "image" and item.get("data"):
                raw = base64.b64decode(item["data"])
                mime = item.get("mimeType", "image/jpeg")
                ext = "png" if "png" in mime.lower() else "jpg"
                path = "/tmp/flaui_shot_%s_%d.%s" % (stamp, i, ext)
                with open(path, "wb") as f:
                    f.write(raw)
                resp["result"]["content"][i] = {
                    "type": "image",
                    "mimeType": mime,
                    "bytes": len(raw),
                    "saved_to": path,
                }
        print(json.dumps(resp, ensure_ascii=False, indent=1))
        return 0
    print("unknown command:", cmd)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv))
```

用法：

```
./venv/bin/python flaui_call.py health
./venv/bin/python flaui_call.py list-tools
./venv/bin/python flaui_call.py call windows_snapshot '{"handle":"w1"}'
```

### 阶段 F：会话执行库（flaui_session.py 全文）

任务脚本一律 import 它，不要逐条手敲 flaui_call.py 拼流程。它把第 5 节的三大纪律写进了代码：parse_tree 解析 snapshot 文本树并跟踪分组（section），find 做三元组锚定，gate 是核对门断言（失败抛 GateFail，调用方停手重观察）。

```python
#!/usr/bin/env python3
"""Session helpers for FlaUI-MCP work: one process, parsed tree, triple
anchors and verify gates.

Discipline encoded here (set by the user):
1. Verify gates: after an action, re-read the tree and assert a landmark.
   A failed gate raises GateFail; the caller stops and re-observes instead
   of escalating to blind keys (no Tab-walking, no repeated arrows).
2. One task, one session: a task script imports this module and runs the
   whole flow in a single process, so snapshot refs never cross commands.
3. Triple anchors: elements are matched by (name, control type, section /
   neighbour context), never by name alone. Where a name is garbage
   (some apps give their chat input a meaningless name), match by type +
   structural position instead.
"""
import re
import time

from flaui_call import rpc


class GateFail(Exception):
    pass


def call(name, args=None, timeout=120):
    resp = rpc("tools/call", {"name": name, "arguments": args or {}},
               timeout=timeout)
    result = resp.get("result", {})
    texts = [c.get("text", "") for c in result.get("content", [])
             if c.get("type") == "text"]
    return result.get("isError", False), "\n".join(texts)


LINE_RE = re.compile(
    r'^(\s*)- (\S+)(?: "(.*?)")? \[ref=([wm]\d+(?:e\d+)?)\](.*)$')


class El:
    __slots__ = ("depth", "type", "name", "ref", "flags", "section", "idx")

    def __init__(self, depth, type_, name, ref, flags, idx):
        self.depth = depth
        self.type = type_
        self.name = name or ""
        self.ref = ref
        self.flags = flags or ""
        self.section = None  # nearest preceding group-header name
        self.idx = idx

    def __repr__(self):
        return "<%s %r %s sec=%r>" % (self.type, self.name, self.ref,
                                      self.section)


# Names WeChat uses as section headers inside search results / lists.
SECTION_NAMES = {
    "搜索网络结果", "功能", "联系人", "群聊", "最近使用", "聊天记录",
    "公众号", "小程序", "朋友圈", "视频号",
}


def parse_tree(text):
    """Parse a windows_snapshot text tree into El objects with sections."""
    els = []
    for line in text.splitlines():
        m = LINE_RE.match(line.rstrip())
        if not m:
            continue
        indent, type_, name, ref, flags = m.groups()
        els.append(El(len(indent) // 2, type_, name, ref, flags, len(els)))
    # Section = nearest preceding element (any depth above) whose name is a
    # known section header; a header applies until the next header.
    current = None
    for el in els:
        if el.name in SECTION_NAMES and el.type in ("text", "group",
                                                   "listitem", "header"):
            current = el.name
            el.section = current
        else:
            el.section = current
    return els


def snapshot(handle):
    err, text = call("windows_snapshot", {"handle": handle})
    if err:
        raise GateFail("snapshot failed for %s: %s" % (handle, text[:200]))
    return parse_tree(text), text


def find(els, name=None, type_=None, section_in=None, section_not=None,
         name_prefix=False):
    """Triple-anchor find: name + control type + section context."""
    out = []
    for el in els:
        if type_ is not None and el.type != type_:
            continue
        if name is not None:
            if name_prefix:
                if not el.name.startswith(name):
                    continue
            elif el.name != name:
                continue
        if section_in is not None and el.section not in section_in:
            continue
        if section_not is not None and el.section in section_not:
            continue
        out.append(el)
    return out


def gate(cond, what):
    if not cond:
        raise GateFail("gate failed: %s" % what)
    return True


def selected_ok(inspect_text):
    """Selection gate tolerant of bridge/FlaUI formatting variants:
    'isSelected=true', 'isSelected: true', any case, spaces anywhere."""
    s = inspect_text.replace(" ", "").lower()
    return "isselected=true" in s or "isselected:true" in s


class Timer:
    def __init__(self):
        self.t0 = time.time()
        self.marks = []

    def mark(self, label):
        self.marks.append((label, time.time() - self.t0))
        return self.marks[-1][1]
```

## 5. 操作规则（全部内置 · 与连接器文档同等效力）

以下规则是这套系统的使用宪法，原本写在连接器文档里，现全文内置于此。部署完成后，把这一节连同第 6、7 节一起作为操作方的长期规则加载，不要临场自由发挥。

### 三大纪律（所有桌面任务适用）

1. **每步设核对门，过不了就停**：动作后必须回读一个预期地标（窗口标题、分组标题、焦点元素、输入框值）再继续；对不上就停下来重新观察，**禁止**升级到盲按 Tab、连按方向键、在搜索框乱按回车这类动作。
2. **一个任务一次会话干完**：整个流程在一个进程/脚本里完成（import 第 4-F 节的 flaui_session），动作链用 windows_batch 打包；元素编号（ref）不跨命令攒状态——**窗口 handle 与 ref 会在调用间重新编号**，必须在任务会话内现查现用。
3. **锚点用三元组认**：名字 + 控件类型 + 所在分组/邻居，三者对齐才动手；同名条目先看它属于哪个分组。名字是乱码或无意义时（如某些应用给输入框起的内部名），按控件类型 + 结构位置认。

### 规则一：动作优先级金字塔——能不点 GUI 就绝不点 GUI

1. **文件读写/搜索** → 走 SSH 或文件接口，**禁止**开资源管理器点击翻找。
2. **操作已安装应用** → 先 bridge_activate_window 唤醒现有窗口（规则七），找不到才 bridge_open 新开；**开应用/网页/系统设置** → bridge_open（target 可为 exe / UWP / URL / ms-settings: 等 URI），**禁止**点开始菜单翻找。windows_launch 只作普通 exe 的备选（UWP 严禁，见速查卡）。
3. **输入中文或长文本** → 强制 **bridge_paste**（一次调用完成点 ref + 剪贴板粘贴），**禁用 type**（避开中文输入法灾难）。手动等价做法是 windows_set_clipboard + Ctrl+V。短英文/数字可用 fill（SetValue）；type 只留给短 ASCII 且无 fill 可用的场合。
4. **窗口内高频操作** → 优先快捷键（Ctrl+L、Ctrl+F、Ctrl+T、Ctrl+K、Enter、Esc）。注意：快捷键打给哪个窗口由焦点决定，用前仍须过核对门（焦点元素在目标窗口内）。

### 规则二：禁止先跑 list-tools——防错速查卡（字段以实测 schema 为准）

| 工具 | 必填/常用字段 | 防错点 |
|---|---|---|
| **bridge_windows** | query、includeHidden（均可选） | **查看窗口的第一选择（替代 windows_list_windows）**：一次给出双屏布局（每屏 rect/缩放）+ 每窗的 mon/state（normal/maximized/minimized）/proc/pid/rect/handle。注意不同 pid 的窗口可能同 handle，动手前用 query 锁定目标进程再核对 |
| **bridge_activate_window** | title、processName（二选一）；moveToMonitor、tryTray | 操作已安装应用前的**必经一步**：跨屏原位还原最小化/托盘窗口并聚焦，返回 JSON（monitor/previousState/currentState/inPlace）。**不要传 moveToMonitor**（保持原屏）；返回未找到才 bridge_open |
| **bridge_find_elements** | handle、query、roles、interactiveOnly、maxDepth、maxResults、verbose（均可选） | **找控件的第一选择**：先 find，不要上来拉全量 snapshot。桥内本地过滤，返回带祖先路径的 `[ref=w1eXX]` 可直接喂 click/batch；桥内约 30ms |
| **bridge_open** | **target**；args、waitMs、listWindows、reuseExisting | 开应用/UWP/网页/设置的正道（ShellExecuteW）；reuseExisting 默认 true（已开的应用先 activate 复用，cmd/powershell/notepad/explorer 等多实例程序与带 args 时除外）；返回含最新窗口列表；约 6s（含列表转储）。目标机器上某个 UWP 应用若未注册协议，系统会弹「没有可打开此链接的应用」——那是机器状态问题，不是桥的故障（见第 9 节） |
| **bridge_paste** | **text**；ref、selectAll、submit、waitAfterMs | 中文/长文本输入正道：一次调用 = 点 ref + 剪贴板 + Ctrl+V（+可选 Ctrl+A / Enter） |
| **bridge_screenshot_compact** | maxWidth、quality、region；monitor（1/2/"all"）、title、processName | 视觉兜底截图：JPEG 约 40–90 KB，自带坐标元数据（captureSource 标明来源窗/屏）。按窗直截优先：{"processName":"Weixin"}；截副屏整屏用 {"monitor":2} |
| **bridge_click_xy** | **x、y**；button、doubleClick、coordSpace、imageWidth/Height、waitAfterMs | 坐标点击兜底（HiDPI 感知 SendInput）：coordSpace:"image" 时直接用最近一次 compact 截图的图内坐标，桥自动换算到**截图来源屏**的物理像素（实测主屏图 100,28 → 物理 200,56；副屏窗口图 185,318 → 物理 3352,467） |
| windows_list_windows | 无必填 | 已被 bridge_windows 替代（无屏幕/状态信息）；仅作备选。按**进程名**认窗口，不按标题 |
| windows_snapshot | handle（可省=前台覆盖层）、verbose；桥层过滤参数 query/roles/maxDepth/interactiveOnly/maxResults | 原生 FlaUI 无 maxDepth 等参数，是**桥层**实现的过滤——经本桥调用时可传；优先用 bridge_find_elements 代替全量拉树 |
| windows_focused_element | 无 | 自绘应用（如微信）的唯一入口；打字/按键前先用它核对焦点 |
| windows_batch | actions[]、stopOnError（默认 true） | 动作枚举：click/type/fill/wait/waitFor/snapshot/keys/hover/scroll/assert/drag；**fill 的文本字段叫 `value`，不是 text** |
| windows_click | ref；button、doubleClick | 默认是 Invoke；某些自绘列表项（如微信搜索结果）**必须 doubleClick:true** 才打开 |
| windows_fill | **ref + value** | SetValue 直写，不触发输入法；写完回读 value 验证 |
| windows_type | text；ref 可省（=打给焦点元素）、submit | **禁用于中文/长文本**（规则一）；只打短 ASCII |
| windows_keys | keys；ref 可选（先聚焦再发键） | 键名如 `Ctrl+V`、`Enter`、`Escape`；空格分隔是序列 |
| windows_set_clipboard / windows_get_clipboard | set 的 text 必填 | 剪贴板读写；get 可回读验证。**注意：要粘贴文件时绝不能用 set_clipboard 写文本，会冲掉已复制的文件对象** |
| windows_wait_for | condition；ref 或 handle+selector；text；timeoutMs | condition 可用 visible/hidden/enabled/disabled/exists/missing/textEquals/textContains/valueEquals |
| windows_launch | app；args[] | **UWP 严禁使用**（找窗超时约 64s）；UWP 走 bridge_open |
| windows_screenshot | handle 可省（=前台窗）、ref、fullScreen | fullScreen:true 可截整屏（约 0.7 MB/张，费时），只作兜底；日常优先 bridge_screenshot_compact |

其余 windows_* 工具（attach、inspect、get_text、get_value、set_value、hover、scroll、drag、context_menu、dialog、screenshot_diff、window_state、tray_list、tray_invoke、assert、grid_cell、dismiss_menu、close）按 FlaUI-MCP 上游文档使用；inspect 常用于读元素的 Selection 状态（如文件是否已选中）。

### 规则三：Batch 打包 + 等待后验证

- 已拿到 ref 的连续动作（点输入框 → 填/贴内容 → 点确认）**必须**合并进单次 windows_batch，严禁一步一次调用。
- 点击会触发加载/弹窗的按钮后，在 batch 里接 wait 或 waitFor（500~800ms 起）再 snapshot/assert 读状态。**杜绝**「点完立刻 snapshot 没看到变化 → 重复再点一次把刚弹出的窗口关掉」。

### 规则四：2 次失败熔断换招

同一目标找 2 次没找到、或同一动作执行 2 次界面没按预期变化 → **禁止继续重复**，强制按梯子升级：换快捷键 → **视觉兜底（bridge_screenshot_compact 看图 + bridge_click_xy 按图内坐标点）** → 换命令行/SSH → 停下来问用户。汇报时写明两次失败各是什么。

### 规则五：常用软件快捷卡（见第 6 节）

### 规则六：隧道自愈已内置，不要再单独跑 ensure-tunnel

flaui_call.py 已改造（实测通过）：rpc/health 遇 ConnectError / ConnectTimeout 自动跑一次 ensure-tunnel.sh 并重试；遇隧道假活签名（RemoteProtocolError / ReadError）自动跑 `ensure-tunnel.sh --force` 强杀旧隧道进程组并重拉；每进程最多自愈一次。直接调工具即可。若自愈失败（ensure-tunnel exit 2）= PC 关机/未登录/Tailscale 或 sshd 没起，报告并停手，不要循环重试。

### 规则七：多屏与窗口唤醒（桥 v2.1）

（屏参数以 bridge_windows 的实测输出为准；典型双屏：主屏 2560×1440 @150%，副屏 1920×1080 @100% 在右侧。）

1. **查看窗口优先 bridge_windows**（替代 windows_list_windows）：先看清目标窗在哪一屏、是否 minimized、handle 是多少，再动手。
2. **操作已安装应用（微信、Chrome、飞书等）前，一律先 bridge_activate_window**（{"title":"微信"} 或 {"processName":"Weixin"}）：它在窗口原屏原位还原/从托盘唤醒并聚焦；**不要传 moveToMonitor**（保持原屏，不打扰主屏）；只有返回未找到时才 bridge_open 新开。实测教训：某国产聊天应用常年最小化在副屏——不先 activate，后面的焦点核对会反复失败。
3. **禁止对 minimized 状态的窗口直接 snapshot**：先 bridge_activate_window 还原，再 bridge_find_elements。
4. **副屏视觉兜底**：优先按窗直截 bridge_screenshot_compact {"processName":"Weixin"}（或 {"monitor":2} 截整块副屏）；点击直接传该图的 image 坐标给 bridge_click_xy，桥自动换算到副屏物理像素。

## 6. 常用软件快捷卡

- **微信（Weixin）**：窗口标题「微信」，按进程 Weixin 认。**动手前先 bridge_windows 看它在哪屏/是否最小化（常驻副屏且最小化），再 bridge_activate_window {"processName":"Weixin"} 原位唤醒**（规则七）。主窗口 snapshot 恒为约 54 个壳元素（列表/聊天区 Qt 自绘，无 UIA 树）——聊天元素只能靠 windows_focused_element 到达，气泡最终靠截图核对（按窗直截 bridge_screenshot_compact {"processName":"Weixin"}）。完整剧本见第 7 节。
- **Chrome（chrome）**：标题=网页标题，按进程 chrome 认；网页内容有完整 UIA 树。常用键：Ctrl+L 地址栏、Ctrl+T 新标签、Ctrl+F 页内查找（注意与其它应用搜索的焦点之争，先核对焦点窗口）。用户日常在用的浏览器窗口里可能有正在编辑的页面，往输入框打字前先三思核对。
- **WPS（wps）**：docx 等文档默认在 WPS 打开。文档类操作优先走文件接口/SSH 处理内容，非必要不进 GUI 改文档；进 GUI 时以快捷键为主（Ctrl+S 保存、Ctrl+F 查找），改完必须回读文件验证。
- **资源管理器（explorer）**：文件搜索/读取**禁用**（规则一）。仅作「复制文件 → 去聊天应用粘贴发送」的中转（第 7 节发文件剧本）。同路径可能有多个窗口，其中有元素极少的空壳窗——逐个 focus + snapshot，认元素多的那个。

## 7. 微信剧本（实测打通的两条路线）

微信（PC 版）是自绘界面，是这套系统里最难啃的应用；以下每条都是实测踩出来的。发消息与发文件都以「文件传输助手」为默认目标（用户自己的账号内中转，无对外影响）。

### 7.1 微信的实测脾气（先读再动手）

- 主窗口 snapshot 永远只有约 54 个壳元素：会话列表和聊天区是 Qt 自绘，**任何状态下都不进 snapshot**；聊天区元素只能通过 windows_focused_element 到达。
- Ctrl+F 开搜索，但面板已开着时再按 Ctrl+F 会把它关掉——先 Escape 复位再 Ctrl+F。打字前先核对焦点元素 == 本窗口的 textbox「搜索」，对不上停手（用户本人在用机器时焦点会被抢走，核对门就是防这个的）。
- 搜索框用 windows_fill（SetValue）写，不要 type（会把上次残留文字拼在后面）；写完回读 value == 联系人名才继续。
- 无参数 windows_snapshot 返回的是**前台覆盖层**的树：搜索结果里「搜索网络结果」分组下有同名网页条目（陷阱），真会话在「功能 / 联系人」分组下——三元组锚点就锚这个分组。
- 搜索结果**单击（Invoke）只会关掉搜索、打不开会话**；必须 windows_click 带 doubleClick:true。
- 会话打开的地标：焦点元素变成名字恰为联系人名的 textbox（就是输入框）。发送后回读输入框 value == 空。
- 消息气泡 UIA 看不见，最终核对靠截图看图（列表置顶预览 + 气泡 + 时间）。注意 windows_screenshot 截微信窗口偶尔只返回左半边裁剪图——整屏/整窗核对优先 bridge_screenshot_compact。
- 微信在托盘驻留时，点任务栏图标会先弹一个短暂的「进入微信」小窗（会自消失），不是主窗口，别对着它操作；正道是 bridge_activate_window。
- 微信 4.x 有一批**假窗口**：托盘消息窗（WxTrayIconMessageWindow）、输入法窗（Default IME / MSCTFIME UI）、微信输入法组件窗（wetype_update 的「微信输入法-关于」）——按标题找窗口时会被它们冒充。桥 v2.1 已内置排除名单与 wechat/weixin/微信 别名展开（见 4-C 附则）；若 activate 返回的窗口看不见，先怀疑唤醒了假窗口。
- 微信窗口常最小化在副屏（规则七）：先 bridge_windows 确认位置与状态，再 activate 原位唤醒。

### 7.2 发文本消息（wechat_send.py 全文）

用法：`wechat_send.py [联系人] [消息]`，默认文件传输助手 / 你好。走的是 Ctrl+F 搜索路线；若焦点核对反复失败，改走 7.4 的视觉直达路线。

```python
#!/usr/bin/env python3
"""Send a message to a WeChat conversation (default: 文件传输助手 / 你好).

One process, one session, under the user's three disciplines:
verify gates after every step (stop on mismatch, never escalate to
blind Tab/arrows), the action chain packed into windows_batch, and
triple anchors (name + control type + section/neighbour) for elements.

Measured WeChat facts this recipe is built on (live-verified):
- windows_snapshot of the main window is a ~54-element shell in EVERY
  state; the conversation list and chat pane are custom-drawn (Qt)
  and never appear in snapshots. Chat elements are reachable only via
  windows_focused_element.
- Ctrl+F opens search; gate the FOCUSED element (textbox 搜索 in the
  main window) before typing anything. Ctrl+F with the panel already
  open toggles it shut, so reset with Escape first.
- Fill (SetValue) the search box; typing appends to leftover text.
  Gate the box value == contact before proceeding.
- windows_snapshot() with NO handle returns the foreground overlay
  tree with the search results: a same-named trap entry sits under
  搜索网络结果 (web); the real conversation is the listitem under
  功能/联系人. Anchor on the section; never press Enter in the box
  (Enter opens the 搜一搜 web page).
- Single click (Invoke) on the result only dismisses search; a real
  DOUBLE click opens the chat.
- Chat-open landmark: the focused element becomes a textbox named
  exactly like the conversation (the input). Send via bridge_paste
  (IME-safe for Chinese and ASCII alike; it clicks the input, pastes
  and submits with Enter in one call), gate on the input value being
  empty. Never `type` Chinese text (rule 1).
- The final bubble is UIA-invisible: the calling agent verifies it on
  a screenshot of the window.

Usage: wechat_send.py [contact] [message]
"""
import re
import sys
import time

sys.path.insert(0, '.')
from flaui_session import Timer, call, find, gate, parse_tree, GateFail

CONTACT = sys.argv[1] if len(sys.argv) > 1 else "文件传输助手"
MESSAGE = sys.argv[2] if len(sys.argv) > 2 else "你好"
t = Timer()


def log(label):
    print("[%5.1fs] %s" % (t.mark(label), label), flush=True)


def focused():
    err, text = call("windows_focused_element", {})
    return text


def snap_overlay():
    err, text = call("windows_snapshot", {})
    if err:
        raise GateFail("overlay snapshot failed: %s" % text[:200])
    return parse_tree(text)


def value_of(ref):
    err, got = call("windows_get_value", {"ref": ref})
    m = re.search(r'value:\s*(.*?)\s*readonly:', got, re.S)
    return m.group(1).strip() if m else None


def main():
    # --- Step 0 (v2.1): wake WeChat in place first (rule 7). If your
    # bridge is older, fall back to the list+focus steps below.
    call("bridge_activate_window", {"processName": "Weixin"})
    time.sleep(1.0)

    # --- Step 1: lock the main WeChat window by PROCESS, not title.
    err, text = call("windows_list_windows")
    gate(not err, "list windows")
    wins = []
    for line in text.splitlines():
        parts = line.strip().lstrip("- ").split(": ", 1)
        if len(parts) == 2 and "(" in parts[1]:
            wins.append((parts[0], parts[1].rsplit("(", 1)[1].rstrip(")")))
    main = [h for h, p in wins if p == "Weixin"]
    gate(main, "Weixin main window present (saw %s)" % (wins,))
    handle = main[0]
    log("locked main WeChat window %s by process" % handle)

    err, _ = call("windows_focus", {"handle": handle})
    gate(not err, "focus main window")
    # windows_focus can silently lose to a heavier foreground window
    # (measured: Ctrl+F landed in Explorer's search box). Verify
    # keyboard focus really is inside this window before keys.
    for _ in range(4):
        if ("in window %s" % handle) in focused():
            break
        call("windows_focus", {"handle": handle})
        time.sleep(0.7)
    gate(("in window %s" % handle) in focused(),
         "keyboard focus verified inside WeChat (saw: %s)"
         % focused()[:120])

    # --- Step 2: reset leftover search state, open search, gate the
    # focused element before putting any text anywhere.
    call("windows_keys", {"keys": "Escape"})
    time.sleep(0.6)
    err, _ = call("windows_keys", {"keys": "Ctrl+F"})
    gate(not err, "send Ctrl+F")
    time.sleep(1.0)
    foc = focused()
    m = re.search(r'Focused: (w\d+e\d+) \(textbox "搜索"\) in window (%s)\b'
                  % handle, foc)
    gate(m, "focused element is the search box in %s (saw: %s)"
         % (handle, foc[:120]))
    search_ref = m.group(1)
    log("gate passed: search box focused (%s)" % search_ref)

    err, _ = call("windows_fill", {"ref": search_ref, "value": CONTACT})
    gate(not err, "fill contact name")
    gate(value_of(search_ref) == CONTACT,
         "search box value is exactly the contact")
    time.sleep(1.8)

    # --- Step 3: triple-anchor the result in the overlay tree.
    els = snap_overlay()
    if not find(els, name="搜索网络结果"):
        log("overlay not in snapshot; refocusing and retrying once")
        call("windows_focus", {"handle": handle})
        time.sleep(0.6)
        els = snap_overlay()
    gate(find(els, name="搜索网络结果"),
         "overlay tree visible (sections: %s)"
         % sorted({e.section for e in els if e.section}))
    cands = find(els, name=CONTACT, type_="listitem",
                 section_in={"功能", "联系人", "群聊", "最近使用"})
    if not cands:
        cands = find(els, name=CONTACT, type_="listitem",
                     section_not={"搜索网络结果"})
    gate(cands, "contact result in a non-web section (matches: %s)"
         % [(e.name, e.section, e.ref) for e in els if e.name == CONTACT])
    log("anchored result: %s" % (cands[0],))

    # --- Step 4: DOUBLE click opens the chat (Invoke does not).
    err, text = call("windows_click",
                     {"ref": cands[0].ref, "doubleClick": True})
    gate(not err, "double-click contact result")
    time.sleep(1.2)

    # --- Gate: the input of THIS conversation has focus.
    foc = focused()
    m = re.search(r'Focused: (w\d+e\d+) \(textbox "%s"\) in window (%s)\b'
                  % (re.escape(CONTACT), handle), foc)
    gate(m, "chat input focused for %s (saw: %s)" % (CONTACT, foc[:120]))
    input_ref = m.group(1)
    log("gate passed: chat open, input %s focused" % input_ref)

    # --- Step 5: send via bridge_paste (rule 1: no `type` for Chinese;
    # paste is IME-safe for ASCII too). One call: click input, paste,
    # Enter.
    err, text = call("bridge_paste", {"ref": input_ref, "text": MESSAGE,
                                      "submit": True})
    gate(not err, "bridge_paste send")
    gate("error" not in text.lower(), "paste steps clean: %s" % text[:160])
    time.sleep(0.6)

    # --- Final gate: input value empty. Bubble check is visual.
    gate(value_of(input_ref) == "",
         "input value cleared after send")
    log("DONE (tree-level): sent %r to %s — verify bubble on screenshot"
        % (MESSAGE, CONTACT))


if __name__ == "__main__":
    try:
        main()
    except GateFail as exc:
        print("STOPPED AT GATE: %s" % exc, flush=True)
        sys.exit(3)
```

注：脚本 Step 0 的 bridge_activate_window 是 v2.1 桥的唤醒步；桥为旧版时删掉 Step 0、靠 Step 1 的 focus 重试也能走通（更慢）。Step 5 已默认用 bridge_paste 发送（中英文都安全）；只有桥版本太旧、没有 bridge_paste 时，才临时退回 windows_batch 的 type+Enter，且只发短 ASCII。

### 7.3 发文件（wechat_send_file.py 全文，参数化版）

原理：资源管理器里选中文件 Ctrl+C（剪贴板里是文件对象）→ 微信打开目标会话 → Ctrl+V 暂存 → **看图核对暂存卡片的文件名与大小** → 回车发送 → 截图核对气泡。两段式（stage/send）就是为了让 agent 在发送前亲眼核对。剪贴板纪律：复制文件之后到粘贴之前，**绝不能**调用 bridge_paste / windows_set_clipboard 写文本，会冲掉文件对象。

```python
#!/usr/bin/env python3
"""Send a local file to a WeChat conversation via Explorer copy + paste.

Two phases, both fully gated:
  stage: Explorer opens the folder, the target file is selected
         (triple anchor: listitem + name contains the unique marker),
         Ctrl+C; WeChat is woken in place (bridge_activate_window),
         the conversation is opened (focus gate on its input), Ctrl+V
         stages the file, and a per-window screenshot is saved for the
         agent to eyeball BEFORE anything is sent.
  send:  re-gates that the conversation input still has focus, then
         presses Enter and saves a post-send screenshot.

Configure the three constants below for your file, or pass them as
argv: wechat_send_file.py stage|send <folder> <unique-marker> <name>
"""
import base64
import re
import sys
import time

sys.path.insert(0, '.')
from flaui_call import rpc
from flaui_session import (Timer, call, find, gate, parse_tree,
                           selected_ok, GateFail)

FOLDER = sys.argv[2] if len(sys.argv) > 2 else r"C:\Users\<用户名>\Desktop\<文件夹>"
FILE_MARK = sys.argv[3] if len(sys.argv) > 3 else "<文件名中的唯一字串>"
FILE_NAME = sys.argv[4] if len(sys.argv) > 4 else "<完整文件名>"
CONTACT = "文件传输助手"
t = Timer()


def log(label):
    print("[%5.1fs] %s" % (t.mark(label), label), flush=True)


def focused():
    err, text = call("windows_focused_element", {})
    return text


def win_shot(path):
    """Per-window compact screenshot of WeChat, whichever monitor."""
    r = rpc("tools/call", {"name": "bridge_screenshot_compact",
                           "arguments": {"processName": "Weixin",
                                         "quality": 70}})
    for c in r.get("result", {}).get("content", []):
        if c.get("type") == "image":
            open(path, "wb").write(base64.b64decode(c["data"]))
            return path
    raise GateFail("per-window screenshot returned no image")


def input_gate():
    foc = focused()
    return re.search(
        r'Focused: (w\d+e\d+) \(textbox "%s"\) in window (w\d+)\b'
        % re.escape(CONTACT), foc)


def find_file_window():
    """Return (handle, item) of an explorer window listing the target.
    Re-lists windows on every scan so restored handles are never stale."""
    def scan():
        err, text = call("windows_list_windows")
        gate(not err, "list windows")
        wins = []
        for line in text.splitlines():
            parts = line.strip().lstrip("- ").split(": ", 1)
            if len(parts) == 2 and "(" in parts[1]:
                wins.append((parts[0], parts[1].rsplit("(", 1)[1].rstrip(")")))
        for ehandle in [h for h, p in wins if p == "explorer"]:
            call("windows_focus", {"handle": ehandle})
            time.sleep(0.8)
            err, text = call("windows_snapshot", {"handle": ehandle})
            if err:
                continue
            els = parse_tree(text)
            items = [e for e in els if FILE_MARK in e.name
                     and e.type in ("listitem", "treeitem", "dataitem")]
            if items:
                return ehandle, items[0]
        return None, None

    hit = scan()
    if hit[1] is not None:
        return hit
    # Second pass: the folder's window may be MINIMIZED — a minimized
    # window's snapshot shows no files and windows_focus won't restore
    # it. Wake it by title (the folder's leaf name) and rescan fresh.
    leaf = FOLDER.rstrip("\\").split("\\")[-1]
    call("bridge_activate_window", {"title": leaf})
    time.sleep(1.2)
    return scan()


def stage():
    ehandle, item = find_file_window()
    if item is None:
        err, txt = call("bridge_open", {"target": FOLDER})
        gate(not err, "bridge_open folder: %s" % txt[:100])
        time.sleep(2.5)
        ehandle, item = find_file_window()
    gate(item is not None, "target file listed in an explorer window")
    log("anchored file item: %s" % (item,))
    err, _ = call("windows_click", {"ref": item.ref})
    gate(not err, "click file item")
    time.sleep(0.4)
    err, ins = call("windows_inspect", {"ref": item.ref})
    gate(selected_ok(ins), "file item selected")
    err, _ = call("windows_keys", {"keys": "Ctrl+C", "ref": item.ref})
    gate(not err, "Ctrl+C the file")
    log("file copied: %s" % FILE_NAME)
    err, txt = call("bridge_activate_window", {"processName": "Weixin"})
    gate(not err, "activate Weixin: %s" % txt[:120])
    time.sleep(1.0)
    m = input_gate()
    if not m:
        p = win_shot("/tmp/wx_nav.jpg")
        raise GateFail("target chat not open after activate; nav shot "
                       "at %s — agent clicks the row visually (7.4)" % p)
    log("chat input focused: %s" % m.group(1))
    err, _ = call("windows_keys", {"keys": "Ctrl+V", "ref": m.group(1)})
    gate(not err, "Ctrl+V into chat input")
    time.sleep(2.0)
    p = win_shot("/tmp/wx_stage.jpg")
    log("STAGED — screenshot at %s; verify before 'send'" % p)


def send():
    m = input_gate()
    gate(m, "chat input still focused (saw: %s)" % focused()[:120])
    err, _ = call("windows_keys", {"keys": "Enter", "ref": m.group(1)})
    gate(not err, "Enter to send")
    time.sleep(3.5)
    p = win_shot("/tmp/wx_sent.jpg")
    log("SENT — screenshot at %s" % p)


if __name__ == "__main__":
    try:
        if len(sys.argv) > 1 and sys.argv[1] == "send":
            send()
        else:
            stage()
    except GateFail as exc:
        print("STOPPED AT GATE: %s" % exc, flush=True)
        sys.exit(3)
```

### 7.4 视觉直达路线（搜索路线被焦点问题卡住时的正道）

1. bridge_activate_window {"processName":"Weixin"} 原位唤醒，windows_focused_element 验证焦点在微信窗内（焦点常落在已打开会话的输入框上，名字=该会话名）。
2. bridge_screenshot_compact {"processName":"Weixin"} 截微信整窗，看清会话列表。
3. bridge_click_xy 用图内坐标单击目标会话行（会话行单击即打开）。
4. 核对门：焦点 == 以目标会话命名的 textbox，再继续粘贴/输入/Enter。

## 8. 实测速度（同机同隧道，单次调用墙钟）

| 动作 | FlaUI-MCP 栈 | 旧截图栈（已弃用） |
|---|---|---|
| 列出全部工具 | **1.2s**（39 个） | —（会话初始化更慢） |
| 看一个窗口的结构树 | **1.2s** | 9.6s（整桌面树） |
| 桥内找元素（bridge_find_elements） | **约 30ms**（桥内）/ 约 1.2s（经隧道） | 无此能力 |
| 批量填字+核对（一次调用） | **0.8–1.1s** | 无批量，逐个调用 |
| 读元素文本 | **1.5s** | 含在 Snapshot 里 |
| 点击 / 打字 | 含在 batch 内 | 7.8s / 7.9s |
| 启动普通 exe（bridge_open / launch） | **约 6s**（含冷启动与窗口列表） | 约 8s 且常失败 |
| 唤醒副屏最小化窗口（bridge_activate_window） | **约 1–2s** | 无此能力 |

等效一轮「切窗＋看＋点＋打字＋核对」：FlaUI 约 **3 秒**，旧栈约 **44 秒**，约 10 倍差距。

## 9. 已知坑与排障（全部实测踩过）

1. **UWP 应用别用 windows_launch**：如计算器 calc.exe——窗口不归该 exe 进程（由 ApplicationFrameHost 托管），找窗超时约 64 秒才报错。改走 bridge_open（ShellExecuteW）。
2. **某 UWP 协议未注册时会弹系统对话框**：bridge_open 打开某应用后系统弹「获取打开此链接的应用——你的电脑没有可打开此链接的应用」，说明该应用在这台机器上没装好/协议未注册（实测有机器的计算器就是如此），与桥无关；别再拿它当测试靶，要修需从应用商店重装该应用。
3. **batch 里 fill 的文本字段叫 `value`**，不是 `text`（写错会报 Missing ref or value）。
4. **窗口 handle 与元素 ref 会重新编号**：不同时刻的 bridge_windows / list 输出里，同一窗口的 handle 可能不同（甚至两个不同 pid 的窗口同标一个 handle）；一律在任务会话内现查现用（纪律 2）。
5. **最小化窗口没有可用 UIA 树**：对 minimized 的窗口 snapshot 只会拿到残缺结果——先 activate 还原（规则七.3）。
6. **桥的启动有先后**：bridge.py 先完成子进程 initialize 握手才绑定桥端口；任务刚拉起的头几秒 health 不通是正常现象，等十几秒再判故障。
7. **隧道假活**：目标PC 注销/重登录后，VM 侧隧道可能端口还在监听、TCP 也能握手，但转发一用就断（httpx 抛 RemoteProtocolError / ReadError，而不是 ConnectError）。客户端已覆盖这种签名：识别后自动跑 `ensure-tunnel.sh --force`（杀旧隧道进程组再重拉）。mcp-tunnel.sh 自带组级 trap（setsid 领队时生效，且 ssh/sleep 用后台+wait 保证 SIGTERM 立即响应），杀 mcp-tunnel.pid 记录的 PID 会连带关掉其 ssh 子进程，不再留孤儿占端口；万一仍有残留，按端口查到 pid 手动杀掉。**绝不要**用带转发参数原文的 `pkill -f`——会匹配到执行命令自身把 shell 杀掉（踩过）。
8. **杀进程先看命令行**：目标PC 上可能有用户其他工具借 uv 缓存运行，按名字批量杀 python 会误伤。先用 Get-CimInstance 查 CommandLine 再动手。
9. **uv 缓存锁**：有程序正从 uv 缓存运行时，`uv cache clean` 会一直等待，不要 --force（会扰动正在运行的工具）。
10. **RPC id 必须进程级随机**：桥按 id 对回包，客户端若用固定 id 起点，迟到的回包会串进下一个进程的第一条请求（实测踩过）——flaui_call.py 已用随机基数，改客户端时保留这一点。
11. **微信专属坑**：见 7.1 全清单（54 元素壳、Ctrl+F 开关性、搜索框残留、搜一搜陷阱、单击不开会话、托盘「进入微信」小窗、窗口截图偶发裁剪）。

**排障顺序**：

1. `flaui_call.py health` 不通 → 客户端会自愈一次；仍不通先查 PC 是否开机、已登录、Tailscale/sshd 是否在（ensure-tunnel exit 2 的含义），不要循环重试。
2. 隧道通但 health 不通（连接被断开/无响应）→ 桥进程多半不在：SSH 上 PC 查 `netstat -ano | findstr <桥端口>`，无监听就 `schtasks /run /tn "flaui-mcp-bridge"` 拉起，等约 15 秒再查。
3. health 通但 ready=false → 子进程握手失败，重启计划任务；仍不行看 bridge.log（桥自己的结构化日志，5 MB 轮转）与 bridge-stderr.log（启动脚本重定向的进程输出，两者已分开、不会互相抢锁）。
4. 某个应用树读不到/元素点不动 → 多半是该应用没暴露无障碍树（自绘界面），走视觉兜底（compact 截图 + click_xy），再不行换命令行/SSH，最后才请用户协助。

## 10. 端到端验收清单（部署或接管后逐项打勾，全过才算跑通）

基础与桥：

- [ ] `flaui_call.py health` 返回 ok=true、ready=true、version="2.1"、virtual_tools 含 7 个 bridge_* 工具
- [ ] `flaui_call.py list-tools` 数到 **39** 个工具（32 windows_* + 7 bridge_*）
- [ ] 故意用错误密钥发一条 /rpc，返回 401
- [ ] 杀掉 PC 上的 FlaUI.Mcp.exe，再发一条请求，桥自动拉起并正常回应
- [ ] 杀掉 VM 侧隧道（按 mcp-tunnel.pid 的 PID）：其 ssh 子进程应被组级 trap 连带关闭、18100 端口随之释放（可用 ss 复查）；直接调一次 health，客户端自动拉起隧道并返回 ready（规则六）

操控能力：

- [ ] bridge_windows 列出全部显示器（rect/缩放）与窗口（每窗的屏、state、进程、handle）
- [ ] bridge_find_elements 对一个大窗口按关键词找控件，返回带 ref 的结果，且明显小于全量 snapshot
- [ ] bridge_open 打开一个普通 exe（如记事本）成功；打开一个 UWP 或 ms-settings: URI 不卡死（区别于 windows_launch 的 64 秒超时）
- [ ] bridge_paste 向记事本粘贴一段中文长文本，一次到位、无输入法截胡；用 windows_get_text / windows_get_value 回读**记事本编辑框里的实际内容**与原文一致（只回读剪贴板不算数——那测的是剪贴板，不是粘贴）
- [ ] 对副屏上最小化的应用调 bridge_activate_window（不传 moveToMonitor）：原位还原、焦点进该窗口、bridge_windows 复查 state=normal
- [ ] bridge_screenshot_compact {"processName": ...} 只截到目标窗口；用该图坐标 bridge_click_xy 点击，返回的物理坐标落在该窗口 rect 内

微信剧本（以文件传输助手为目标）：

- [ ] wechat_send.py 发一条文本消息，截图核对气泡与列表预览
- [ ] wechat_send_file.py 发一个小文件：stage 截图里暂存卡片文件名/大小正确，send 后截图里出现文件气泡

## 11. 安全模型与停用

- FlaUI.Mcp.exe 以用户本人登录会话权限运行、无沙箱；发布二进制未签名（风险以 SHA256 校验 + 官方 GitHub 发布渠道缓解）。用主账号跑桥是便利与风险的权衡：真正的边界是组合防线——桥只绑 127.0.0.1 + 桥密钥（文件 600，经 scp/安全录入传递、不过聊天明文）+ SSH 密钥登录 + 防火墙只放行 Tailscale 网段。
- 停用：PC 上 `schtasks /end /tn flaui-mcp-bridge`；彻底卸载再加 `/delete` 并删 `C:\Users\<用户名>\FlaUI-MCP` 目录；VM 侧停隧道环、删客户端与 flaui_bridge_key。连 SSH 桥一起停：管理员 `Stop-Service sshd`。

## 12. 文件地图

目标PC：

- `C:\Users\<用户名>\FlaUI-MCP\`（FlaUI.Mcp.exe、bridge.py、start-bridge.cmd、bridge_key.txt、bridge.log、bridge-stderr.log）
- 计划任务：`flaui-mcp-bridge`（登录自启）
- `C:\ProgramData\ssh\administrators_authorized_keys`（VM 公钥）

VM（客户端目录，约定 `~/workspace/mcp-client/`）：

- `flaui_call.py`、`flaui_session.py`、`wechat_send.py`、`wechat_send_file.py`
- `flaui_bridge_key`（600）、`tunnel.env`（600）、`ssh_config_<PC名>`
- `mcp-tunnel.sh`、`ensure-tunnel.sh`、`mcp-tunnel.pid`、`tunnel-restarts.log`、`venv/`

VM（存档目录，约定 `~/workspace/flaui-trial/`）：

- FlaUI-MCP 发布包 zip 与 SHA256 记录、bridge.py 各版本存档（改桥时新旧对照用）

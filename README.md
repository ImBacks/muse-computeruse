<div align="center">

<img src="assets/hero-banner.jpg" alt="Muse Computer Use — Semantic-First Windows Control via FlaUI-MCP Bridge" width="100%" />

<br />

# Muse Computer Use

**专为 Muse 打造的语义树优先、多屏原位唤醒 Windows 远程操控方案**

<p>
  <a href="docs/COMPLETE_GUIDE.md"><img src="https://img.shields.io/badge/Bridge-v2.1-2563EB?style=for-the-badge&logo=python&logoColor=white" alt="Bridge v2.1" /></a>
  <a href="https://github.com/starpia-forge/FlaUI-MCP"><img src="https://img.shields.io/badge/FlaUI--MCP-v1.5.0-06B6D4?style=for-the-badge&logo=windows&logoColor=white" alt="FlaUI-MCP v1.5.0" /></a>
  <img src="https://img.shields.io/badge/Tools-39_(32_UIA_+_7_Bridge)-0B1220?style=for-the-badge" alt="39 Tools" />
  <img src="https://img.shields.io/badge/Speedup-10x_(3s_vs_44s)-F59E0B?style=for-the-badge" alt="10x Faster" />
  <a href="LICENSE"><img src="https://img.shields.io/badge/License-MIT-141F33?style=for-the-badge" alt="MIT License" /></a>
</p>

[![M8ven Score](https://m8ven.ai/badge/mcp/trrrrrryg-muse-computeruse-njtfd9?v=e0032f941b1aee06119a675918e962be)](https://m8ven.ai/mcp/trrrrrryg-muse-computeruse-njtfd9?s=readme)

<p>
  <a href="#为什么换掉截图坐标路线">设计动机</a> ·
  <a href="#系统架构与核心原理">系统架构</a> ·
  <a href="#bridge-v21-七大增强能力">桥 v2.1 能力</a> ·
  <a href="#多屏与防呆操作逻辑">多屏与防呆</a> ·
  <a href="#实测性能对比">速度实测</a> ·
  <a href="#快速开始">快速开始</a> ·
  <a href="docs/COMPLETE_GUIDE.md">完整部署手册</a>
</p>

</div>

---

> **一句话定位**：专为 **Muse** 打造的本地 Windows 电脑操控套件——让 **Muse** 经由 **Tailscale + 自愈 SSH 隧道 → 本机交互会话桥（`bridge.py v2.1`）→ FlaUI-MCP**，以 **3 秒一轮**的节奏稳定操控你的本地 Windows 电脑：平时走 **Windows UI Automation 语义树 + 批量动作**，遇到微信等自绘界面自动切 **40 KB 压缩 JPEG 视觉兜底**，并原生支持 **双屏混合 DPI 原位还原**。

<br />

## 为什么换掉「截图 + 坐标」路线？

传统的远程电脑操控（整屏截 PNG → 大模型看图 → 猜坐标点击）在实际使用中往往显得“又慢又蠢”：本来两步能做完的事，动辄耗费 3~5 分钟且反复重连、重复点击。根因集中在四处：

| 痛点 | 传统截图栈（已淘汰） | Muse Computer Use（FlaUI-MCP + Bridge v2.1） |
| :--- | :--- | :--- |
| **感知成本** | 整屏 PNG 约 `500 KB+`，传图 + 读图单步 `9–11s` | 默认走 **UIA 无障碍语义树**（`1.2s`），`bridge_find_elements` 本地剪枝缩减 **80–95%** 噪声 |
| **多步执行** | 每次点击/输入单独过隧道，一轮操作 `~44s` | **`windows_batch`** + **`bridge_paste`** 一次打包执行，一轮等效 **`~3s`（提速 10x+）** |
| **多屏与最小化** | 只看主屏、看不到副屏最小化/托盘窗口，常在主屏重复新开应用 | **`bridge_windows`** + **`bridge_activate_window`** 全屏感知，副屏最小化/托盘窗口**原位还原操作** |
| **自绘界面盲区** | 纯 UIA 树遇到微信/Canvas 会死循环盲搜 | **按需视觉逃生舱**：GDI+ 压缩至 **`40–65 KB` JPEG**，传图内坐标自动映射跨屏物理像素 |

---

## 系统架构与核心原理

<div align="center">
  <img src="assets/architecture-flow.jpg" alt="Four-stage remote Windows automation pipeline" width="100%" />
</div>

<br />

### 为什么中间必须有一座 `bridge.py` 桥？

1. **协议转换与会话托管**：`FlaUI.Mcp.exe` 是纯本地 `stdio`（NDJSON）型 MCP 服务端，没有 HTTP 接口。`bridge.py` 常驻宿主并代办一次 MCP `initialize` 握手，对外仅绑定 `127.0.0.1:8100` 提供带密钥校验的 JSON-RPC HTTP 接口，穿过 SSH 隧道即可直连。
2. **跨越 Windows Session 0 隔离**：通过 SSH 登进 Windows 默认落在 **Session 0（服务会话）**，看不到任何用户桌面窗口。因此桥必须由登录计划任务（`schtasks /sc onlogon /it`）在用户的**交互会话（Session 1）**内启动，再由桥守护 `FlaUI.Mcp.exe`。

### 端到端决策与容错流

```mermaid
flowchart LR
    A["Muse VM Agent<br/>flaui_call.py / flaui_session.py"] -->|"HTTP JSON-RPC<br/>自动自愈 SSH 隧道"| B["Tailscale + SSH<br/>127.0.0.1:18100 → 8100"]
    B -->|"X-Bridge-Key<br/>常量时间鉴权"| C["bridge.py v2.1<br/>交互会话 Session 1"]
    C -->|"默认路径 (90%)"| D["FlaUI-MCP v1.5.0<br/>32 个 UIA 语义工具"]
    C -->|"7 个桥增强工具"| E["多屏窗口唤醒 / 树剪枝<br/>ShellExecute / 40KB JPEG"]
    D --> F["核对门 Verify Gate<br/>焦点 / 控件值 / 截图确认"]
    E --> F
    F -->|"连错 2 次触发熔断"| E
```

---

## Bridge v2.1 七大增强能力

原生 `FlaUI-MCP v1.5.0` 提供 32 个 `windows_*` 原子工具。`bridge.py v2.1` **零第三方依赖**（纯 Python 3.12 标准库 + Win32/GDI+ `ctypes`），在 `tools/list` 与 `tools/call` 层透明注入 **7 个高杠杆复合工具**（总计 **39** 个工具），精准补齐实战中的高频卡点：

<table>
  <tr>
    <td width="50%" valign="top">
      <strong>🖥️ <code>bridge_windows</code> · 双屏全景视图</strong><br />
      通过 <code>EnumDisplayMonitors</code> 与 <code>GetWindowPlacement</code> 一次列出所有显示器（分辨率、坐标、DPI 缩放）及全部顶层窗口的<strong>所在屏号、最小化/正常状态、进程名与 FlaUI 句柄</strong>。
    </td>
    <td width="50%" valign="top">
      <strong>🎯 <code>bridge_activate_window</code> · 原位唤醒防重开</strong><br />
      跨屏定位已运行应用（含最小化、托盘隐藏与微信 4.x 多进程），默认<strong>在原屏幕原位还原并置顶</strong>，自动屏蔽 <code>WxTrayIconMessageWindow</code> 与微信输入法假窗口，绝不拖回主屏。
    </td>
  </tr>
  <tr>
    <td width="50%" valign="top">
      <strong>🔍 <code>bridge_find_elements</code> · 树本地剪枝</strong><br />
      在桥本地对 <code>windows_snapshot</code> 按关键词、角色、深度和仅交互控件过滤，输出带祖先面包屑的实时 <code>[ref=w1eXX]</code>；实测 Chrome 窗口节点压缩 <strong>94.3%</strong>，桥内耗时仅 <strong>~30 ms</strong>。
    </td>
    <td width="50%" valign="top">
      <strong>🚀 <code>bridge_open</code> · 秒开应用/UWP/URL</strong><br />
      在交互会话内经 <code>ShellExecuteW</code> 直开程序、UWP（如 <code>ms-settings:</code>）、网址或目录，彻底规避 <code>windows_launch</code> 开 UWP 卡 64 秒的坑；默认 <code>reuseExisting=true</code> 避免重复多开。
    </td>
  </tr>
  <tr>
    <td width="50%" valign="top">
      <strong>📋 <code>bridge_paste</code> · 防输入法中文粘贴</strong><br />
      复用子进程 <code>windows_set_clipboard</code> + <code>windows_batch</code>，一次调用完成「聚焦 <code>ref</code> → 可选全选 → <code>Ctrl+V</code> → 可选回车」，彻底免疫搜狗/微信/微软拼音吞字乱码。
    </td>
    <td width="50%" valign="top">
      <strong>📸 <code>bridge_screenshot_compact</code> + <code>bridge_click_xy</code></strong><br />
      GDI+ Per-Monitor DPI 抓屏（支持 <code>monitor: 1 | 2 | "all"</code> 或按 <code>processName</code> 单窗裁切），缩至 <strong>40–65 KB JPEG</strong>；点击直接传 <code>coordSpace: "image"</code>，自动跨 150%/100% 混合 DPI 映射物理坐标并做 <code>GetCursorPos</code> 二次校核。
    </td>
  </tr>
</table>

> **工程稳定性加固**：`bridge.py` 与 `start-bridge.cmd` 分离日志（`bridge.log` 5 MB 自动轮转仅记工具名与耗时，不记载荷；进程输出独立写入 `bridge-stderr.log` 防锁死）；桥内超时 90s（严格小于客户端 120s）触发时自动重置卡死子进程；静默吸收 CLI 短连接断开的 `WinError 10054` 噪音。

---

## 多屏与防呆操作逻辑

为了让 **Muse** 真正“不犯蠢、不重复点击”，仓库把实战验证过的操作纪律同时写进了 **执行库（`vm-client/flaui_session.py`）** 和 **完整手册（`docs/COMPLETE_GUIDE.md`）**：

1. **动作优先级金字塔（能不点 GUI 绝不点 GUI）**
   - 读写/搜索文件 → 走 SSH 或文件通道，禁止翻资源管理器；
   - 唤起已装软件 → 一律先 `bridge_activate_window` 原位还原，未找到才 `bridge_open`；
   - 中文与长文本 → 强制 `bridge_paste`，禁用 `windows_type`；
   - 窗口内导航 → 优先快捷键（`Ctrl+L`、`Ctrl+F`、`Escape`）与 `windows_batch`。
2. **三大铁律**
   - **核对门（Verify Gate）**：每步动作后必须回读预期地标（焦点窗口、搜索框值、选中态），不过门立刻停手重观察，严禁盲按 `Tab` / 方向键；
   - **单会话执行**：同一任务在一个 Python 进程内跑完，窗口 `handle` 与元素 `ref` 现查现用、不跨命令缓存；
   - **三元组锚点**：按「名称 + 控件类型 + 所属分组」联合定位（例如微信搜索中避开 `搜索网络结果` 陷阱，精准命中 `联系人/功能` 下的会话项）。
3. **2 次失败熔断升级**
   - 同一控件找 2 次未果或操作 2 次无变化，强制换招：`UIA 树` → `快捷键` → `bridge_screenshot_compact + bridge_click_xy` → `SSH/命令行` → `询问用户`。
4. **隧道按需自愈（零 Cron / 零空转 Token）**
   - `flaui_call.py` 内置单次自愈：`ConnectError` 自动拉起隧道；遇到 PC 休眠/重登录后的“隧道假活”（`RemoteProtocolError / ReadError`）自动调用 `ensure-tunnel.sh --force` 强杀旧隧道进程组并重连；`mcp-tunnel.sh` 以 `setsid` + 后台 `wait` 响应 `SIGTERM`，彻底杜绝孤儿 `ssh` 进程占端口。

---

## 实测性能对比

同机（双屏 Windows PC：主屏 `2560×1440 @ 150%` + 副屏 `1920×1080 @ 100%`）同隧道（VM → Tailscale 代理 → SSH）单次调用墙钟实测：

| 操作场景 | 旧截图栈（Windows-MCP） | Muse Computer Use（FlaUI + Bridge v2.1） | 提升 |
| :--- | :---: | :---: | :---: |
| 读取单窗口结构树 | `9.6s`（整桌面树） | **`1.2s`**（`bridge_find_elements` 桥内 `~30ms`） | **8x** |
| 批量填字 + 点击 + 核对 | 逐个调用（`~7.8s/步`） | **`0.8–1.1s`**（`windows_batch` 打包一次调用） | **7–10x** |
| 副屏最小化应用原位唤醒 | ❌ 不可见/易主屏重开 | **`1–2s`**（`bridge_activate_window` 原位还原） | **从无到有** |
| 兜底视觉截图体积与耗时 | `~500–700 KB` PNG（`9–11s`） | **`39–66 KB` JPEG**（桥内 `93–156ms`） | **体积 ↓90%** |
| **等效一轮完整操控**（切窗+看+点+打字+核对） | **`~44 秒`** | **`~3 秒`** | **≈ 14x** |

---

## 快速开始

> 📘 **完整零基础自包含手册**：包含全部参数表、OpenSSH 防火墙收紧细节、冷启动两段式提示词、39 工具速查卡、微信收发完整剧本及 13 项端到端验收清单，请直接阅读 👉 **[`docs/COMPLETE_GUIDE.md`](docs/COMPLETE_GUIDE.md)**。

### 路线 A：冷启动（推荐 · 让本地智能体先配 PC，Muse 后接管）

如果你的 Muse 尚未加入 Tailscale 或无法直接下载 GitHub 发布包：
1. 在 Muse 侧生成专用 SSH 密钥对，拿到公钥；
2. 打开 [`docs/COMPLETE_GUIDE.md`](docs/COMPLETE_GUIDE.md) 第 4 节「**阶段 0：冷启动分支**」，替换尖括号占位符后将提示词投喂给 PC 本地智能体自动配置；
3. 将生成的 `bridge_key.txt` 通过安全录入交给 Muse 写入 `flaui_bridge_key`（权限 `600`），跑第 10 节验收清单即可。

### 路线 B：手动部署（3 步跑通）

#### 1. 目标 Windows PC 侧（交互会话）
1. 安装 **Tailscale**、启用 **OpenSSH Server**（开启 `AllowTcpForwarding yes`、关闭密码登录、并将默认防火墙规则 `OpenSSH-Server-In-TCP` 的 `RemoteAddress` 收紧为 `100.64.0.0/10`）、安装 **uv**（`uv python install 3.12`）。
2. 从 [`starpia-forge/FlaUI-MCP` Releases](https://github.com/starpia-forge/FlaUI-MCP/releases) 下载 `v1.5.0` win-x64 自包含版，将 `FlaUI.Mcp.exe` 与本仓库 `pc-bridge/` 下的 `bridge.py`、`start-bridge.cmd`、`run-hidden.vbs` 放入 `%USERPROFILE%\FlaUI-MCP\`，并在同目录生成 48 位随机密钥 `bridge_key.txt`：
   ```powershell
   python -c "import secrets; print(secrets.token_hex(24))" > $env:USERPROFILE\FlaUI-MCP\bridge_key.txt
   ```
3. 创建交互式登录计划任务并启动：
   ```powershell
   schtasks /create /tn "flaui-mcp-bridge" /tr "wscript.exe %USERPROFILE%\FlaUI-MCP\run-hidden.vbs" /sc onlogon /ru <用户名> /it /f
   schtasks /run /tn "flaui-mcp-bridge"
   ```
   > 计划任务经 `run-hidden.vbs` 以隐藏窗口方式拉起 `start-bridge.cmd`：桥在后台静默运行，桌面上不会出现常驻终端窗口。

#### 2. Muse VM 侧
1. 复制 `vm-client/` 到 `~/workspace/mcp-client/`，创建 venv 并安装 `httpx`；
2. 基于 `tunnel.env.example` 创建 `tunnel.env`（`chmod 600`），写入桥密钥到 `flaui_bridge_key`（`chmod 600`）；
3. 直接验证（客户端会自动按需拉起 SSH 隧道）：
   ```bash
   ./venv/bin/python flaui_call.py health
   ./venv/bin/python flaui_call.py list-tools
   ./venv/bin/python flaui_call.py call bridge_windows '{}'
   ```

#### 3. 试试实测通过的微信剧本
```bash
# 向文件传输助手发送中文消息（自动副屏原位唤醒 + 三元组锚定 + 防输入法粘贴）
./venv/bin/python ../examples/wechat_send.py "文件传输助手" "你好"

# 两段式发送本地文件（stage 暂存并截图核对 -> send 确认发送）
./venv/bin/python ../examples/wechat_send_file.py stage "C:\Users\<用户名>\Desktop\<文件夹>" "<文件名唯一片段>" "<完整文件名>"
./venv/bin/python ../examples/wechat_send_file.py send
```

---

## 可选：在 Muse 中添加连接检查面板

部署跑通后，可以让 Muse 帮你建一个**连接检查面板**（Muse 的 Space 页面），把整条链路的健康状态变成一眼可见的仪表盘：

- **每次打开面板自动全检**：桥的 `/health`、SSH 隧道连通性、文件连接，以及你依赖的其他服务（如模型网关、邮箱等连接器），逐项实测，而不是只看配置写没写；
- **逐项呈现**：每条连接一个状态点（正常 / 注意 / 异常）、一句人话详情（如「ready · v2.1 · 39 个工具」「密钥将在 27 天后到期」）、本次耗时与上次检查时间；异常时给出具体故障原因（如「隧道假活」「桥未运行」），而不是一个笼统的红叉；
- **检查期间不空白**：先展示上次结果，后台检查跑完自动刷新；另有「重新检查」按钮可随时手动再测，短时间内重复打开会自动去重，不重复发起；
- **零额外守护进程**：检查只在打开面板时由 Muse 的后台任务执行，平时不轮询、不耗配额。

链路出问题时先看面板：哪一层红了，就按完整手册第 9 节的排障顺序处理哪一层，省去逐层手测的时间。

---

## 仓库结构

```text
muse-computeruse/
├── README.md                        # 项目总览与架构可视化文档
├── LICENSE                          # MIT 开源协议
├── .gitignore                       # 严格屏蔽密钥、tunnel.env、大体积 exe 与运行日志
├── assets/
│   ├── hero-banner.jpg              # 仓库视觉头图
│   └── architecture-flow.jpg        # 四段式远程操控架构图
├── docs/
│   └── COMPLETE_GUIDE.md            # 自包含部署、操作宪法、排障与端到端验收全手册
├── pc-bridge/
│   ├── bridge.py                    # Windows 交互会话 stdio->HTTP 桥 (v2.1, 纯标准库)
│   ├── start-bridge.cmd             # 防 junction 报错启动脚本 (独立 bridge-stderr.log)
│   └── run-hidden.vbs               # 静默启动器 (计划任务经它隐藏拉起 .cmd，桌面无终端窗口)
├── vm-client/
│   ├── flaui_call.py                # 极简客户端 (内置隧道自愈、假活 --force、截图自动落盘)
│   ├── flaui_session.py             # 会话执行库 (树解析、三元组锚点、核对门、弹窗 ref 支持)
│   ├── mcp-tunnel.sh                # 按需自愈 SSH 隧道环 (setsid 进程组级 SIGTERM 清理)
│   ├── ensure-tunnel.sh             # 幂等隧道探活与 --force 强杀重拉脚本
│   ├── tunnel.env.example           # 隧道环境变量模板
│   └── ssh_config.example           # SSH 配置模板
└── examples/
    ├── wechat_send.py               # 微信文本发送剧本 (bridge_paste + 三元组 + 核对门)
    └── wechat_send_file.py          # 微信两段式文件发送剧本 (副屏最小化唤醒 + 看图核对)
```

---

## 安全模型

`FlaUI.Mcp.exe` 运行在用户登录交互会话内且无应用沙箱，安全性由**四层纵深组合防线**保证：

1. **回环隔离**：`bridge.py` 仅监听 `127.0.0.1:8100`，不暴露局域网或公网端口；
2. **常量时间密钥鉴权**：`/rpc` 每次现读 `bridge_key.txt`（48 位十六进制、`600`/ACL 收紧）并用 `hmac.compare_digest` 校验，密钥永不进日志与聊天；
3. **SSH 仅密钥登录**：禁用密码认证（`PasswordAuthentication no`），专用密钥对登录；
4. **Tailscale 网段白名单**：将 Windows 防火墙默认的 `OpenSSH-Server-In-TCP` 规则 `RemoteAddress` 收紧至 `100.64.0.0/10`，阻断非 Tailnet 访问。

---

<div align="center">
  <sub>Built on <a href="https://github.com/starpia-forge/FlaUI-MCP">starpia-forge/FlaUI-MCP</a> · Tailscale · OpenSSH · Python 3.12 Stdlib</sub>
</div>

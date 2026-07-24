# JDO 车机自动化测试平台

面向车机生态 App 的跨品牌自动化回归平台。平台把官方测试用例、自动化脚本、真实设备、执行任务、Allure 报告和覆盖率看板串成一条工作流，目标是“一次编写、多品牌执行、结果统一沉淀”。

当前实现采用 **FastAPI + SQLite** 后端和**免构建静态前端**。后端同时托管 API、前端资源与 Allure HTML，不需要 Node.js、npm 或前端打包流程。

## 快速启动

### 环境要求

- Python 3.10+
- 真机执行时需要可用的 ADB 环境和已登记的真实设备 serial
- 生成 Allure HTML 时需要 Java 与 Allure CLI；未安装不影响平台基础页面、报告明细和 Excel 导出

仅启动平台页面与 API 时，安装后端依赖即可：

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -r backend\requirements.txt
python -m uvicorn app.main:app --app-dir backend --host 127.0.0.1 --port 8770
```

启动后访问 <http://127.0.0.1:8770>，默认演示账号为 `admin / 123456`。首次启动会自动创建 SQLite 数据库并写入演示种子数据。

需要执行仓库内 JDO 真机脚本或运行开发测试时，还必须安装测试框架依赖：

```powershell
python -m pip install -r framework\requirements.txt
adb version
java -version
allure --version
python -m pytest backend\tests -q
```

`start.bat` 只负责启动已经准备好的 Python 环境，不会自动创建虚拟环境或安装依赖。Media_automation、Media_automation_Zcode 等外部上传包若有额外依赖，也需要按对应框架说明预先安装。平台运行本身不需要 Node.js、npm 或前端构建；Node.js 只在开发者主动执行前端语法检查时使用。

`start.bat` 默认监听 `127.0.0.1:8770`，可通过 `JDO_HOST`、`JDO_PORT` 覆盖。只有在受信任网络且明确了解当前鉴权限制时，才应把 `JDO_HOST` 设置为 `0.0.0.0` 供其他主机访问。

> 当前认证是原型阶段的轻量校验，并非生产级服务端会话或权限系统。正式部署前应替换为完整鉴权并修改默认密码。

## Gerrit 获取与提交

Gerrit 项目页：<http://jdo-gerrit.aijidou.com/#/admin/projects/jdo-test-platform>。页面地址中的 `#/admin/...` 是管理界面，不是 Git clone URL；本项目使用 SSH：

```powershell
$env:GERRIT_USER = "你的 Gerrit 用户名"  # 当前维护账号示例：martinma
git clone "ssh://${env:GERRIT_USER}@jdo-gerrit.aijidou.com:29418/jdo-test-platform"
cd jdo-test-platform
scp -O -P 29418 "${env:GERRIT_USER}@jdo-gerrit.aijidou.com:hooks/commit-msg" .git/hooks/commit-msg
```

Gerrit 2.15 的 SSH 服务只支持旧版 `ssh-rsa` 签名。新版 OpenSSH 若报 `Permission denied (publickey)`，先确认本机公钥已登记到 Gerrit 的 **Settings → SSH Public Keys**，再在个人 `~/.ssh/config` 中为该主机添加 `PubkeyAcceptedAlgorithms +ssh-rsa`；这属于本机兼容配置，不进入仓库。

开发提交必须使用已绑定到 Gerrit 账号的姓名和邮箱，并由 `commit-msg` hook 写入 `Change-Id`。完成本地验证后推送评审引用，不直接覆盖主分支：

```powershell
git push origin HEAD:refs/for/master
```

## 当前核心能力

### 用例、脚本与多框架适配

- 从官方测试报告 Excel 导入功能用例，统一维护覆盖率分母。
- 自动扫描并执行仓库 `framework/testcases/` 内的 JDO pytest 框架，也支持上传并执行 Media_automation、Media_automation_Zcode 外部框架 zip。
- 当前上传的通用 JDO `.py/.zip` 只支持扫描、版本管理和下载；执行命令仍固定使用仓库 `framework/testcases/`，不能把“上传成功”理解为“执行该上传包”。
- 当前适配 `framework/`、Media_automation（ADB-XML）和 Media_automation_Zcode（uiautomator2）。
- 每套框架通过独立适配器解析用例映射与执行差异，共用收集、进度、设备注入和结果落库能力。
- 自动化覆盖状态由脚本与用例映射计算，不依赖人工填写；看板同时展示全量与 P1/P2 重点口径。

### 真实设备执行与终止

- 执行请求使用设备表中的真实 `device_id` 解析 ADB serial，不使用品牌硬编码地址。
- 设备管理可直接填写 IPv4（格式示例 `192.0.2.110`），保存时统一补为 `:5555`；显式端口和 USB serial 也受支持，非法 IPv4/端口会在入库前拒绝。`192.0.2.0/24` 是 RFC 5737 文档网段，服务会拒绝把它保存为真实设备，实际地址只写入本机运行时数据库。
- 执行链路包含设备排队、环境预检、pytest 收集与执行、实时进度、结果落库和 Allure 产物归档。
- 离开执行中心再返回或刷新页面时，前端会优先恢复浏览器保存/URL 指定的活动 job；两者均不可用时通过 `GET /api/run/active` 发现当前服务进程中的活动任务，并恢复其任务上下文、进度矩阵、实时日志和终止能力。
- 执行中心支持终止排队中、预检中或运行中的任务，并安全结束对应测试进程树。
- 终止后保留已经完成的结果，其余节点与功能用例收口为“已取消”，报告中保留取消时间和原因。

### 测试报告

- 支持按日期、App、品牌和状态组合筛选，并展开查看 pytest 节点与功能用例明细。
- Excel 导出沿用当前筛选条件。
- 真机执行直接使用 pytest 产生的 Allure Results；模拟或历史数据可按明细合成，HTML 生成后缓存并由平台同源托管。
- 支持单条报告永久删除。删除前使用与现有设计一致的确认弹窗，后端在报告级锁内删除报告、用例明细及独占的 Allure Results/HTML，避免与后台生成任务竞争。

### 语音测试

- “测试管理 → 语音测试”集成正式语料库、神经语音播放、落域接口校验、ADB 实车语音测试和语音历史报告。
- 语音前端与 `/api/voice-test/*` 接口均由当前 FastAPI 进程托管，不需要再启动原语音平台的 Node 服务或 8080 端口。
- 新生成音频、车机日志与语音报告统一写入 `backend/data/voice-test/`，属于运行时数据，不进入 Gerrit。
- 迁移期间可通过 `JDO_VOICE_LEGACY_ROOT` 指向旧语音平台目录，只读复用历史音频和报告；未配置或目录不存在时不影响新平台运行。
- 落域接口域名默认仅允许 `plugin-approval.jdocloud.com`，可通过 `JDO_VOICE_DOMAIN_ALLOWED_HOSTS` 配置逗号分隔的受信任域名。

### 前端体验

- 使用 `#/dash`、`#/reports` 等 hash 路由；刷新、浏览器后退/前进和复制当前地址都能恢复对应模块及路由参数。
- 未勾选“记住我”时，登录态保存在当前标签页会话中，刷新后保持；勾选后写入浏览器本地存储，关闭并重新打开浏览器仍可恢复。主动退出会同时清除两类状态。
- 平台 favicon 与左上角品牌图标保持一致。
- Tabler 图标字体已本地化并在首屏预加载；预加载与 `@font-face` 使用完全一致的版本 URL，前端仅在 `document.fonts` 确认字体可用后显示图标，避免冷启动时出现“X”缺字框。
- 前端 ES 模块和样式默认重新校验缓存，修改后刷新即可生效。

## 工程结构

```text
├─ backend/
│  ├─ app/
│  │  ├─ main.py             # FastAPI 入口、API 注册、静态前端与 Allure 托管
│  │  ├─ config.py           # 路径、端口、框架标识和执行参数
│  │  ├─ db.py               # SQLite 建表、迁移与种子数据
│  │  ├─ api/                # HTTP 路由层
│  │  └─ services/           # 业务服务、执行引擎、框架适配、Allure 与报告服务
│  ├─ requirements.txt
│  └─ tests/                 # 执行、取消、设备运行时与前端状态契约测试
├─ frontend/
│  ├─ index.html             # 免构建页面外壳
│  ├─ favicon.svg            # 浏览器标签页图标
│  ├─ css/                   # 设计 token 与组件样式
│  ├─ js/                    # API、状态、主题、hash 路由和模块视图
│  ├─ voice-test/            # 同源托管的语音测试前端与正式语料数据
│  └─ vendor/                # 本地化 Chart.js 与 Tabler 图标字体
├─ framework/                # 仓库内 pytest + uiautomator2 建议框架
├─ doc/                      # 需求、架构、上下文、执行验收和脚本规范
├─ reports/                  # 运行时 Allure Results/HTML（不进入 Git）
└─ start.bat                 # Windows 一键启动
```

更细的文档入口见 [doc/README.md](doc/README.md)。

## 运行时数据与仓库边界

以下内容由平台运行时生成，已通过 `.gitignore` 排除，不应提交到仓库：

- `backend/data/`：SQLite 数据库、上传包、解压后的外部框架、执行工作区、进度文件等。
- `reports/`：Allure Results、生成后的 Allure HTML、截图和相关测试产物。
- Python 缓存、pytest 缓存、本机 IDE/开发助手配置。

因此，克隆仓库后首次启动会得到一套新的本地种子库，不会包含原环境的设备 serial、上传脚本、执行历史或报告。新库不会创建示例台架，必须在“设备管理”中接入真实 ADB serial 后才能进入执行中心；历史版本遗留的 OEM 占位编号和文档示例地址会在启动时清理。设备管理支持新增、编辑、探活和删除，排队中、执行中或已隔离的设备禁止删除，历史报告中的设备快照不受影响。需要重置本地演示数据时，可停止服务后删除 `backend/data/jdo.db`，再重新启动。

活动 job、进度、设备队列和隔离状态仍只保存在当前 Python 进程内。`GET /api/run/active` 默认返回该进程中按更新时间倒序排列的活动任务公开快照；`include_terminal=true` 可用于诊断终态快照。服务重启会清空这些状态，多 worker/多实例之间也不会共享，因此当前应以单 worker 运行。后续服务器 MySQL 集中化仍为待办，切换前的历史报告、报告明细及既有 Allure/附件明确不迁移，只从切换后保存新报告。

## 安全边界

- 当前 `/api/auth/login` 不签发 JWT 或服务端 Session，也没有 RBAC；包括报告、脚本版本和设备删除在内的 API 尚未形成权限边界。
- 默认账号仅用于本地演示。共享部署前必须修改默认密码；在补齐密码哈希、服务端鉴权、CORS 白名单、操作审计和备份恢复前，只能运行在受信任网络。
- 真实设备地址、账号、Token、Webhook、数据库、上传包、日志、截图和 Allure 产物不得进入 Git/Gerrit；提交前需检查暂存内容并对附件脱敏。

## 验证建议

服务启动后可先检查健康接口：

```powershell
Invoke-RestMethod http://127.0.0.1:8770/api/health
```

开发环境安装 pytest 后，可以运行后端契约与运行时测试：

```powershell
python -m pytest backend\tests -q
```

涉及界面或执行链路的改动建议至少完成以下人工验收：

1. 登录后刷新当前 hash 页面；分别验证“记住我”开启与关闭时的恢复范围，以及主动退出。
2. 从侧栏切换模块，验证地址、刷新、后退和前进的一致性；首次进入时确认 favicon 和侧栏图标无缺字符。
3. 使用非生产设备执行小任务，核对排队、预检和实时进度；执行期间切到其他模块再返回并刷新执行中心，确认仍展示同一 job 的矩阵、日志和终止按钮，然后核对主动终止与最终报告状态。
4. 在测试报告页验证组合筛选、按筛选导出、打开 Allure，以及对临时报告执行删除并确认数据库与 Allure 文件同步清理。

## 文档导航

| 文档 | 说明 |
|---|---|
| [需求文档](doc/需求文档.md) | 项目背景、模块目标与业务口径 |
| [项目文档](doc/项目文档.md) | 技术架构、工程设计与实现说明 |
| [上下文](doc/上下文.md) | 已确定的实现决策与跨会话工作快照 |
| [执行引擎修复与验收](doc/执行引擎修复与验收.md) | 设备、预检、锁、状态、取消和验收细则 |
| [脚本框架规范](doc/脚本框架规范.md) | 自动化脚本作者的目录、标记和接入规范 |
| [原型-交互版.html](doc/原型-交互版.html) | 离线交互原型与设计对齐基准 |
| [自动化资产-交互原型.html](doc/自动化资产-交互原型.html) | 脚本、版本、节点与映射交互参考 |

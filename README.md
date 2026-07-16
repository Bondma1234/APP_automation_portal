# JDO 车机自动化测试平台

面向车机生态 App 的跨品牌自动化回归平台。平台把官方测试用例、自动化脚本、真实设备、执行任务、Allure 报告和覆盖率看板串成一条工作流，目标是“一次编写、多品牌执行、结果统一沉淀”。

当前实现采用 **FastAPI + SQLite** 后端和**免构建静态前端**。后端同时托管 API、前端资源与 Allure HTML，不需要 Node.js、npm 或前端打包流程。

## 快速启动

### 环境要求

- Python 3.10+
- 真机执行时需要可用的 ADB 环境和已登记的真实设备 serial
- 查看或生成 Allure HTML 时需要 Java 与 Allure CLI；未安装不影响平台基础页面和 Excel 导出

Windows 下可直接双击项目根目录的 `start.bat`，也可以执行：

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -r backend\requirements.txt
python -m uvicorn app.main:app --app-dir backend --host 0.0.0.0 --port 8770
```

启动后访问 <http://127.0.0.1:8770>，默认演示账号为 `admin / 123456`。首次启动会自动创建 SQLite 数据库并写入演示种子数据。

> 当前认证是原型阶段的轻量校验，并非生产级服务端会话或权限系统。正式部署前应替换为完整鉴权并修改默认密码。

## 当前核心能力

### 用例、脚本与多框架适配

- 从官方测试报告 Excel 导入功能用例，统一维护覆盖率分母。
- 自动扫描仓库内的 JDO pytest 框架，也支持上传外部框架 zip。
- 当前适配 `framework/`、Media_automation（ADB-XML）和 Media_automation_Zcode（uiautomator2）。
- 每套框架通过独立适配器解析用例映射与执行差异，共用收集、进度、设备注入和结果落库能力。
- 自动化覆盖状态由脚本与用例映射计算，不依赖人工填写；看板同时展示全量与 P1/P2 重点口径。

### 真实设备执行与终止

- 执行请求使用设备表中的真实 `device_id` 解析 ADB serial，不使用品牌硬编码地址。
- 执行链路包含设备排队、环境预检、pytest 收集与执行、实时进度、结果落库和 Allure 产物归档。
- 执行中心支持终止排队中、预检中或运行中的任务，并安全结束对应测试进程树。
- 终止后保留已经完成的结果，其余节点与功能用例收口为“已取消”，报告中保留取消时间和原因。

### 测试报告

- 支持按日期、App、品牌和状态组合筛选，并展开查看 pytest 节点与功能用例明细。
- Excel 导出沿用当前筛选条件。
- 真机执行直接使用 pytest 产生的 Allure Results；模拟或历史数据可按明细合成，HTML 生成后缓存并由平台同源托管。
- 支持单条报告永久删除。删除前使用与现有设计一致的确认弹窗，后端在报告级锁内删除报告、用例明细及独占的 Allure Results/HTML，避免与后台生成任务竞争。

### 前端体验

- 使用 `#/dash`、`#/reports` 等 hash 路由；刷新、浏览器后退/前进和复制当前地址都能恢复对应模块及路由参数。
- 未勾选“记住我”时，登录态保存在当前标签页会话中，刷新后保持；勾选后写入浏览器本地存储，关闭并重新打开浏览器仍可恢复。主动退出会同时清除两类状态。
- 平台 favicon 与左上角品牌图标保持一致。
- Tabler 图标字体已本地化并在首屏预加载；后端显式返回正确的字体 MIME 类型并对版本化字体长期缓存，避免首次进入出现缺字符方框。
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
- Python 缓存、pytest 缓存、本机 IDE 配置和本地 Claude 设置。

因此，克隆仓库后首次启动会得到一套新的本地种子库，不会包含原环境的设备 serial、上传脚本、执行历史或报告。需要重置本地演示数据时，可停止服务后删除 `backend/data/jdo.db`，再重新启动。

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
3. 使用非生产设备执行小任务，核对排队、预检、实时进度、主动终止和最终报告状态。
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

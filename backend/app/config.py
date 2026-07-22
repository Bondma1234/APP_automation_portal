"""全局配置：路径、服务端口、业务常量。

分层约定：
    api/       路由层 —— 只做参数接收与响应包装，不写业务逻辑
    services/  业务层 —— 全部业务规则在这里，可单测
    db.py      数据层 —— SQLite 连接、建表、种子数据
"""
import os
from pathlib import Path

# ---------- 路径 ----------
BASE_DIR = Path(__file__).resolve().parent.parent      # backend/
PROJECT_ROOT = BASE_DIR.parent                          # 项目根目录
DATA_DIR = Path(os.getenv("JDO_DATA_DIR", BASE_DIR / "data")).resolve()  # SQLite 与上传文件
UPLOAD_DIR = DATA_DIR / "uploads"                       # 脚本原件（供下载）
DB_PATH = DATA_DIR / "jdo.db"                           # 删除此文件可重建种子库
FRONTEND_DIR = PROJECT_ROOT / "frontend"                # 免构建静态前端
FRAMEWORK_DIR = PROJECT_ROOT / "framework"              # pytest 测试框架（脚本作者产出）

# ---------- 语音测试子模块 ----------
# 大体积音频、车机日志和历史报告属于运行时数据，不进入 Gerrit。旧平台目录仅作为
# 平滑迁移期间的只读数据源；新生成内容全部写入 backend/data/voice-test。
VOICE_TEST_FRONTEND_DIR = FRONTEND_DIR / "voice-test"
VOICE_TEST_DATA_DIR = Path(
    os.getenv("JDO_VOICE_DATA_DIR", DATA_DIR / "voice-test")
).resolve()
VOICE_TEST_AUDIO_DIR = VOICE_TEST_DATA_DIR / "generated-audio"
VOICE_TEST_EVIDENCE_DIR = VOICE_TEST_DATA_DIR / "evidence"
VOICE_TEST_REPORTS_DIR = VOICE_TEST_DATA_DIR / "reports"
VOICE_TEST_LEGACY_ROOT = Path(
    os.getenv("JDO_VOICE_LEGACY_ROOT", PROJECT_ROOT.parent / "voice-test-platform")
).resolve()
VOICE_TEST_LEGACY_AUDIO_DIR = VOICE_TEST_LEGACY_ROOT / "assets" / "generated-audio"
VOICE_TEST_LEGACY_EVIDENCE_DIR = VOICE_TEST_LEGACY_ROOT / "evidence"
VOICE_TEST_LEGACY_REPORTS_DIR = VOICE_TEST_LEGACY_ROOT / "reports"
VOICE_DOMAIN_ALLOWED_HOSTS = tuple(
    host.strip().lower()
    for host in os.getenv(
        "JDO_VOICE_DOMAIN_ALLOWED_HOSTS", "plugin-approval.jdocloud.com"
    ).split(",")
    if host.strip()
)

# ---------- 服务 ----------
# 默认仅监听本机；需要局域网访问时由部署环境显式覆盖。
HOST = (os.getenv("JDO_HOST") or "").strip() or "127.0.0.1"
PORT = int((os.getenv("JDO_PORT") or "").strip() or "8770")

# ---------- 业务常量（与原型一致） ----------
# 品牌矩阵：设备按品牌注册，执行/覆盖率按品牌维度展开
BRANDS = ["奥迪", "保时捷", "大众", "宝马", "奔驰"]

# App 全名 -> 矩阵短名（执行矩阵行标签用，如「酷我·播放控制」）
APP_SHORT = {
    "酷我音乐": "酷我", "喜马拉雅": "喜马", "乐听": "乐听",
    "爱奇艺": "爱奇艺", "Launcher": "Launcher", "车内会议": "会议",
}

# 官方测试报告 Excel 的 app sheet 名 -> (平台 App 全名, 用例编号前缀)
# 用例编号 = 前缀-4位序号（如 KW-0001），供各框架的映射引用；公共表结构异常不导入。
OFFICIAL_APP_SHEETS = {
    "酷我": ("酷我音乐", "KW"),
    "喜马拉雅": ("喜马拉雅", "XM"),
    "乐听": ("乐听", "LT"),
    "爱奇艺": ("爱奇艺", "IQ"),
}

# 框架标识
FRAMEWORK_JDO = "jdo_framework"          # 我们的 framework/（@pytest.mark.case 标记）
FRAMEWORK_MEDIA = "media_automation"     # Media_automation 包（docs CSV 映射，ADB-XML 驱动）
FRAMEWORK_ZCODE = "media_zcode"          # Media_automation_Zcode 包（markdown 映射，u2 驱动）

# 预估节省人力：每条自动化用例按人工执行 10 分钟折算，8 小时 = 1 人天
MANUAL_MINUTES_PER_CASE = 10
WORK_MINUTES_PER_DAY = 480

# ---------- 真机执行 ----------
# 真机不再按品牌硬编码地址；执行请求必须从 devices.id 解析真实 devices.udid。
PROGRESS_DIR = DATA_DIR / "progress"     # 真机执行的进度 jsonl（框架 conftest 回写）
COLLECT_TIMEOUT = 60                     # 预收集（--collect-only）超时（秒）
REAL_RUN_TIMEOUT = int(os.getenv("JDO_REAL_RUN_TIMEOUT", "2700"))  # 最少 45 分钟
REAL_RUN_TIMEOUT_PER_NODE = int(os.getenv("JDO_RUN_TIMEOUT_PER_NODE", "90"))
RUN_WORK_DIR = DATA_DIR / "runs"         # 每个 job/设备独立工作区

# ---------- Allure 报告 ----------
# 真机执行：pytest --alluredir 产出结果；模拟/种子报告：点击时按报告明细合成结果 JSON。
# HTML 惰性生成（首次点击 5~15s），生成后永久缓存；由 /allure/<报告id>/ 静态托管。
REPORTS_DIR = Path(os.getenv("JDO_REPORTS_DIR", PROJECT_ROOT / "reports")).resolve()
ALLURE_RESULTS_DIR = REPORTS_DIR / "allure-results"   # 每报告一个结果目录
ALLURE_HTML_DIR = REPORTS_DIR / "allure-html"         # 每报告一个 HTML 目录
ALLURE_GENERATE_TIMEOUT = 120            # allure generate 超时（秒，Java 冷启动较慢）

# 脚本上传大小上限（MB）：防止大文件整包读入内存拖垮服务
MAX_UPLOAD_MB = 50

# 登录（原型阶段为最简校验，后续可替换为 JWT，见 api/auth.py）
DEFAULT_ADMIN = ("admin", "123456")

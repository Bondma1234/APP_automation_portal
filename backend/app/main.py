"""JDO 车机自动化测试平台 —— FastAPI 入口。

启动：运行项目根目录 start.bat；默认访问 http://127.0.0.1:8770
监听地址和端口可通过 JDO_HOST / JDO_PORT 环境变量覆盖。
后端同时托管 frontend/ 静态前端，天然同源无跨域。
"""
import mimetypes
from pathlib import Path

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles

from . import config, db
from .api import all_routers

# Windows 的 MIME 注册表可能把字体识别成 text/plain，导致浏览器首次加载图标字体失败。
mimetypes.add_type("font/woff2", ".woff2")
mimetypes.add_type("font/woff", ".woff")
mimetypes.add_type("font/ttf", ".ttf")


class NoCacheStaticFiles(StaticFiles):
    """前端静态文件禁用强缓存：免构建工程「改完刷新即生效」的保障。

    浏览器对 ES 模块有激进的内存缓存，改了 js 刷新页面可能仍跑旧代码；
    no-cache 要求每次向服务器校验（配合 ETag，未变仍走 304，开销可忽略）。
    """

    def file_response(self, *args, **kwargs):
        resp = super().file_response(*args, **kwargs)
        suffix = Path(args[0]).suffix.lower() if args else ""
        if suffix in {".woff2", ".woff", ".ttf"}:
            # 字体 URL 带版本号，可长期缓存；避免每次进入都重新等待大字体文件。
            resp.headers["Cache-Control"] = "public, max-age=31536000, immutable"
        else:
            resp.headers["Cache-Control"] = "no-cache"
        return resp

app = FastAPI(title="JDO 车机自动化测试平台", version="0.2.0")

# 开发期允许跨域（前端也可独立起静态服务调试）；同源部署时不影响
app.add_middleware(CORSMiddleware, allow_origins=["*"], allow_methods=["*"], allow_headers=["*"])


@app.on_event("startup")
def startup():
    db.init_db()   # 建库建表 + 首次种子数据（幂等）
    try:
        from .services import voice_test_service
        voice_test_service.init_runtime()
    except Exception:
        pass
    try:
        from .services import scanner
        scanner.sync_framework_scripts()   # 仓库框架脚本纳入覆盖率（无框架目录时为空操作）
    except Exception:
        pass   # 扫描失败不阻塞平台启动
    try:
        from .services import allure_service
        allure_service.warm_up()           # 预热历史报告的 Allure HTML（后台串行，不阻塞启动）
    except Exception:
        pass


for r in all_routers:
    app.include_router(r)

# Allure HTML 静态托管（须在 "/" 兜底挂载之前注册）：/allure/<报告id>/index.html
config.ALLURE_HTML_DIR.mkdir(parents=True, exist_ok=True)
app.mount("/allure", StaticFiles(directory=config.ALLURE_HTML_DIR, html=True), name="allure")

# 语音测试前端由同一 FastAPI 进程托管；其 API 和运行时文件路由已在上方注册。
app.mount(
    "/voice-test",
    NoCacheStaticFiles(directory=config.VOICE_TEST_FRONTEND_DIR, html=True),
    name="voice-test",
)

# 静态前端挂在最后：/api/* 之外的路径都由前端接管（html=True 使 / 返回 index.html）
app.mount("/", NoCacheStaticFiles(directory=config.FRONTEND_DIR, html=True), name="frontend")

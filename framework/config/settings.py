"""框架配置：设备地址、被测包名与各模块入口 Activity。

★ 架构关键（P0 真机探明，勿凭直觉改）：
Oneinfo 是「一个 App 包 com.jidouauto.media 内含 4 个媒体模块」
（喜马拉雅 / 酷我 / 爱奇艺 / 乐听），不是 4 个独立 APK；
各模块有独立 Activity，用 am start -n 直接拉起（品牌无关，不点 Launcher）。
"""
import os

# 设备必须由平台根据 device_id 注入；本地运行也必须显式设置 JDO_DEVICE。
# 不保留任何台架地址兜底，避免忘记配置时误连到另一台真实设备。
DEFAULT_DEVICE = os.environ.get("JDO_DEVICE", "").strip()

# Oneinfo 媒体聚合包
MEDIA_PKG = "com.jidouauto.media"

# 各模块入口 Activity（酷我为 P0 实测值；其余待抓取后补全）
ACTIVITIES = {
    "kuwo": f"{MEDIA_PKG}/.ui.kuwo.main.KuwoMainActivity",
    # "ximalaya": f"{MEDIA_PKG}/.ui.xmly...",   # TODO: 真机 dumpsys 抓取后补
    # "iqiyi":    f"{MEDIA_PKG}/.ui.iqiyi...",
    # "leting":   f"{MEDIA_PKG}/.ui.leting...",
}

# 显式等待默认超时（秒）
WAIT_TIMEOUT = 10

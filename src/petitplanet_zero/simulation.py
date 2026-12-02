"""Synthetic visual fixtures shared by the desktop mock and image replay."""

import os
from functools import lru_cache
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont


PROMPTS = {
    "closed": "遊戲尚未開放",
    "button": "開始遊戲",
    "maintenance": "伺服器維護中",
    "ready": "伺服器已開放",
    "connecting": "正在連線",
    "timeout": "連線逾時",
    "rate_limit": "操作過於頻繁",
    "queue": "佇列等待中",
    "character": "角色建立畫面",
    "in_game": "已進入遊戲",
    "update_confirmation": "請確認下載更新",
    "update_progress": "正在下載更新",
    "login_required": "請先登入",
    "session_expired": "工作階段已失效",
    "login_success": "登入成功",
    "login_failure": "登入驗證失敗",
    "captcha": "請輸入驗證碼",
    "mfa": "請完成雙重驗證",
    "unknown": "",
}


@lru_cache(maxsize=1)
def _font():
    fonts = Path(os.environ.get("WINDIR", r"C:\Windows")) / "Fonts"
    return ImageFont.truetype(fonts / "msjh.ttc", 28)


def render_frame(name: str) -> Image.Image:
    image = Image.new("RGB", (768, 432), (246, 246, 246))
    draw = ImageDraw.Draw(image)
    draw.text((269, 85), PROMPTS[name], fill=(24, 24, 24), font=_font(), anchor="mm")
    if name == "update_confirmation":
        draw.rounded_rectangle((306, 178, 462, 230), 8, fill=(219, 233, 246))
        draw.line([(360, 202), (375, 215), (407, 189)], fill=(23, 89, 143), width=5)
    elif name == "update_progress":
        draw.rounded_rectangle((160, 187, 608, 207), 10, fill=(221, 229, 236))
        draw.rounded_rectangle((160, 187, 428, 207), 10, fill=(23, 89, 143))
    return image

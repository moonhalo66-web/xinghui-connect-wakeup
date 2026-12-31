"""Validate outbound images locally before handing a path to OneBot."""
from pathlib import Path
import warnings

from PIL import Image

MAX_FILE = 24 * 1024 * 1024
MAX_PIXELS = 40 * 1024 * 1024
MAX_FRAMES = 300


def verify_image_artifact(path, min_bytes=1):
    """Check actual format and decode every frame, with limits on total work."""
    file = Path(path)
    try:
        if not file.is_file() or not min_bytes <= file.stat().st_size <= MAX_FILE:
            return False, "文件不存在、为空或超过 24 MiB"
        with warnings.catch_warnings():
            warnings.simplefilter("error", Image.DecompressionBombWarning)
            with Image.open(file) as img:
                if img.format not in {"PNG", "JPEG", "GIF", "WEBP", "BMP"}:
                    return False, "不支持的图片格式"
                if img.width * img.height > MAX_PIXELS:
                    return False, "单帧尺寸过大"
                img.verify()
            with Image.open(file) as img:
                pixels = 0
                for index in range(MAX_FRAMES + 1):
                    try:
                        img.seek(index)
                    except EOFError:
                        if index:
                            break
                        return False, "图片无可用帧"
                    pixels += img.width * img.height
                    if index == MAX_FRAMES or pixels > MAX_PIXELS * 2:
                        return False, "图片帧数或解码总量过大"
                    img.load()
        return True, "ok"
    except Exception as exc:
        return False, f"图片无法完整解码 ({type(exc).__name__})"

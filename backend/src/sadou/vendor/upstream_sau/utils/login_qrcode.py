# -*- coding: utf-8 -*-
from datetime import datetime
import base64
import json
import os
from pathlib import Path
import sys

import cv2
import numpy as np
import segno


def build_login_qrcode_path(account_file: str, suffix: str = "login_qrcode") -> Path:
    account_path = Path(account_file)
    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    return account_path.with_name(f"{account_path.stem}_{suffix}_{timestamp}.png")


_MAX_QR_RAW_BYTES = 256 * 1024
_MAX_QR_EVENT_LINE_BYTES = 512 * 1024
_EMITTED_QR_PATHS: set[str] = set()


def emit_desktop_qrcode(
    *,
    data_url: str | None = None,
    image_path: Path | None = None,
    message: str = "二维码已就绪，请使用手机 App 扫码登录",
) -> None:
    """Emit a waiting_human event carrying an inline QR code data URL for Sadou."""
    try:
        from utils.sau_events import emit_sau_event
    except Exception:
        return
    try:
        encoded: str | None = None
        if data_url and data_url.startswith("data:image/"):
            if "," not in data_url:
                return
            header, b64_part = data_url.split(",", 1)
            if ";base64" not in header:
                return
            compact = "".join(b64_part.split())
            max_b64_chars = ((_MAX_QR_RAW_BYTES + 2) // 3) * 4
            if not compact or len(compact) > max_b64_chars:
                return
            padding = 2 if compact.endswith("==") else (1 if compact.endswith("=") else 0)
            exact_raw = (len(compact) * 3) // 4 - padding
            if exact_raw <= 0 or exact_raw > _MAX_QR_RAW_BYTES:
                return
            raw_bytes = base64.b64decode(compact, validate=True)
            if not raw_bytes or len(raw_bytes) > _MAX_QR_RAW_BYTES:
                return
            encoded = data_url
            if image_path is not None:
                _EMITTED_QR_PATHS.add(str(image_path))
        elif image_path is not None:
            key = str(image_path)
            if key in _EMITTED_QR_PATHS or not image_path.is_file():
                return
            raw = image_path.read_bytes()
            if not raw or len(raw) > _MAX_QR_RAW_BYTES:
                return
            encoded = "data:image/png;base64," + base64.b64encode(raw).decode("ascii")
            _EMITTED_QR_PATHS.add(key)

        if not encoded:
            return
        line_bytes = len(
            json.dumps(
                {"event": "waiting_human", "reason": "qr_login", "message": message, "qr_data_url": encoded},
                ensure_ascii=False,
            ).encode("utf-8")
        )
        if line_bytes > _MAX_QR_EVENT_LINE_BYTES:
            return
        emit_sau_event("waiting_human", reason="qr_login", message=message, qr_data_url=encoded)
    except Exception:
        return


def save_data_url_image(data_url: str, output_path: Path) -> Path:
    if not data_url.startswith("data:image/"):
        raise ValueError("二维码地址不是 data:image 格式")

    header, encoded = data_url.split(",", 1)
    if ";base64" not in header:
        raise ValueError("二维码图片不是 base64 编码")

    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_bytes(base64.b64decode(encoded))
    emit_desktop_qrcode(data_url=data_url, image_path=output_path)
    return output_path


def remove_qrcode_file(qrcode_path: Path | None) -> bool:
    if qrcode_path and qrcode_path.exists():
        qrcode_path.unlink()
        return True
    return False


def decode_qrcode_from_path(qrcode_path: Path) -> str | None:
    emit_desktop_qrcode(image_path=qrcode_path)
    if os.environ.get("SAU_DESKTOP_EVENTS", "").strip() == "1":
        return "__desktop_inline__"
    # Windows 下 cv2.imread 对中文路径不稳定，优先走 numpy+imdecode
    image = None
    try:
        data = np.fromfile(str(qrcode_path), dtype=np.uint8)
        if data.size > 0:
            image = cv2.imdecode(data, cv2.IMREAD_COLOR)
    except Exception:
        image = None
    if image is None:
        image = cv2.imread(str(qrcode_path))
    if image is None:
        return None

    detector = cv2.QRCodeDetector()
    qrcode_content, _, _ = detector.detectAndDecode(image)
    return qrcode_content or None


def _print_ascii_qrcode(qrcode) -> None:
    border = 1
    rows = list(qrcode.matrix)
    empty_line = "  " * (len(rows[0]) + border * 2)
    print(empty_line)
    for row in rows:
        line = ["  "] * border
        line.extend("##" if cell else "  " for cell in row)
        line.extend(["  "] * border)
        print("".join(line))
    print(empty_line)


def print_terminal_qrcode(
    qrcode_content: str,
    qrcode_path: Path,
    app_name: str,
    compact: bool = True,
    border: int = 0,
) -> None:
    if os.environ.get("SAU_DESKTOP_EVENTS", "").strip() == "1":
        return
    print()
    print(f"请使用{app_name}扫描下方二维码登录：")
    qrcode = segno.make(qrcode_content, error="L", boost_error=False)
    try:
        if hasattr(sys.stdout, "reconfigure"):
            sys.stdout.reconfigure(encoding="utf-8")
        qrcode.terminal(compact=compact, border=border)
    except (UnicodeEncodeError, OSError):
        print("当前终端不支持 Unicode 二维码字符，已切换为 ASCII 打印：")
        _print_ascii_qrcode(qrcode)
    print("在 Windows 下建议使用 Windows Terminal（支持 UTF-8，可完整显示二维码）")
    print(f"否则请打开 {qrcode_path} 扫码")
    print()

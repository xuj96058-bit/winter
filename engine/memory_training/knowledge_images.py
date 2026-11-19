"""Validate bounded, immutable image evidence without OCR or network access."""
from io import BytesIO
import hashlib
from pathlib import PurePosixPath
import warnings


MAX_IMAGES = 8
MAX_IMAGE_BYTES = 10 * 1024 * 1024
MAX_TOTAL_IMAGE_BYTES = 20 * 1024 * 1024
MAX_IMAGE_PIXELS = 25_000_000
MAX_IMAGE_EXPERIENCE_CHARS = 24000
IMAGE_ONLY_TEXT = '本來源僅提供圖片，未附文字說明。請以原圖為依據；此句為系統說明，並非作者原文。'
_FORMATS = {'JPEG': ('image/jpeg', {'.jpg', '.jpeg'}),
            'PNG': ('image/png', {'.png'}), 'WEBP': ('image/webp', {'.webp'})}


def validate_images(images):
    """Return metadata with original bytes; never resize or alter chart evidence."""
    if images is None:
        return []
    if not isinstance(images, (list, tuple)) or len(images) > MAX_IMAGES:
        raise ValueError('每筆經驗最多可附 8 張圖片。')
    if not images:
        return []
    try:
        from PIL import Image, UnidentifiedImageError
    except ImportError:
        raise ValueError('圖片驗證需要 Pillow；請安裝專案 requirements-ui.txt。') from None
    result, total = [], 0
    for ordinal, item in enumerate(images, 1):
        if not isinstance(item, dict):
            raise ValueError('圖片附件格式無效。')
        filename = str(item.get('filename', '')).replace('\\', '/').split('/')[-1]
        data = item.get('data')
        if (not filename or len(filename) > 240 or
                any(ord(character) < 32 or ord(character) == 127 for character in filename)):
            raise ValueError('請提供有效的圖片檔名（240 字以內）。')
        if not isinstance(data, bytes) or not data or len(data) > MAX_IMAGE_BYTES:
            raise ValueError('每張圖片必須非空，且不得超過 10 MiB。')
        total += len(data)
        if total > MAX_TOTAL_IMAGE_BYTES:
            raise ValueError('每筆經驗的圖片總量不得超過 20 MiB。')
        try:
            with warnings.catch_warnings():
                warnings.simplefilter('error', Image.DecompressionBombWarning)
                with Image.open(BytesIO(data)) as picture:
                    image_format = picture.format
                    if image_format not in _FORMATS:
                        raise ValueError('圖片僅支援 JPEG、PNG 或 WebP。')
                    media_type, extensions = _FORMATS[image_format]
                    if PurePosixPath(filename).suffix.lower() not in extensions:
                        raise ValueError('圖片副檔名與實際格式不一致，請使用正確的 JPEG、PNG 或 WebP 檔名。')
                    width, height = picture.size
                    if width < 1 or height < 1 or width * height > MAX_IMAGE_PIXELS:
                        raise ValueError('圖片解析度不可超過 2500 萬像素，請提供較小的原圖或分圖。')
                    if getattr(picture, 'n_frames', 1) != 1:
                        raise ValueError('目前僅支援靜態圖片，請把動畫另存為要分析的單張圖片。')
                    picture.verify()
                # verify checks the file structure; load also rejects truncated
                # compressed pixel data before anything reaches the database.
                with Image.open(BytesIO(data)) as picture:
                    picture.load()
        except (Image.DecompressionBombWarning, Image.DecompressionBombError):
            raise ValueError('圖片解析度過大，請提供較小的原圖或分圖。') from None
        except (UnidentifiedImageError, OSError, SyntaxError, EOFError):
            raise ValueError('圖片無法讀取，請確認檔案完整且為 JPEG、PNG 或 WebP。') from None
        result.append({'ordinal': ordinal, 'filename': filename, 'data': data,
                       'media_type': media_type, 'sha256': hashlib.sha256(data).hexdigest(),
                       'width': width, 'height': height, 'size_bytes': len(data)})
    return result


def experience_fingerprint(text, images):
    """Keep image order meaningful and avoid collisions with ordinary text imports."""
    import json
    identity = json.dumps({'type': 'image-experience-v1', 'text': text,
                           'images': [item['sha256'] for item in images]},
                          ensure_ascii=False, separators=(',', ':')).encode('utf-8')
    return hashlib.sha256(identity).hexdigest()

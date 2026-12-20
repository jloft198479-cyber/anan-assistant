from __future__ import annotations

import base64
import io
import threading
from collections import OrderedDict
from pathlib import Path


class PdfRenderer:
    def __init__(self, path: str | Path, width: int = 1600, cache_size: int = 8) -> None:
        import pypdfium2 as pdfium

        self.path = str(path)
        self.width = width
        self.cache_size = cache_size
        self._doc = pdfium.PdfDocument(self.path)
        self._lock = threading.Lock()
        self._cache: OrderedDict[int, bytes] = OrderedDict()

    @property
    def page_count(self) -> int:
        return len(self._doc)

    def page_text(self, index: int) -> str:
        with self._lock:
            page = self._doc[index]
            try:
                textpage = page.get_textpage()
                try:
                    return textpage.get_text_range() or ""
                finally:
                    textpage.close()
            finally:
                page.close()

    def render_jpeg(self, index: int) -> bytes:
        with self._lock:
            cached = self._cache.get(index)
            if cached is not None:
                self._cache.move_to_end(index)
                return cached

            page = self._doc[index]
            try:
                scale = self.width / page.get_width()
                bitmap = page.render(scale=scale)
                try:
                    image = bitmap.to_pil().convert("RGB")
                finally:
                    bitmap.close()
            finally:
                page.close()

            buffer = io.BytesIO()
            image.save(buffer, format="JPEG", quality=85)
            data = buffer.getvalue()
            self._cache[index] = data
            if len(self._cache) > self.cache_size:
                self._cache.popitem(last=False)
            return data

    def data_url(self, index: int) -> str:
        encoded = base64.b64encode(self.render_jpeg(index)).decode("ascii")
        return "data:image/jpeg;base64," + encoded

    def close(self) -> None:
        with self._lock:
            self._doc.close()

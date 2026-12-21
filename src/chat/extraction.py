"""Resource-limited document reader run in a short-lived worker."""

import io
import sys
from functools import lru_cache
from zipfile import ZipFile


@lru_cache(maxsize=1)
def engine():
    from rapidocr_onnxruntime import RapidOCR

    return RapidOCR(intra_op_num_threads=2, inter_op_num_threads=1)


def recognize(image):
    import numpy as np

    image.thumbnail((2200, 2200))
    hits, _ = engine()(np.asarray(image.convert("RGB"))[:, :, ::-1].copy())
    rows = []
    for box, word, _ in sorted(hits or [], key=lambda item: item[0][0][1]):
        x, y = box[0]
        if not rows or y - rows[-1][0] > max(6, (box[3][1] - y) * 0.55):
            rows.append((y, []))
        rows[-1][1].append((x, word))
    return "\n".join("\t".join(w for _, w in sorted(row)) for _, row in rows)


def pages(ext, raw):
    import pymupdf as pdf
    from PIL import Image, ImageOps

    stream = io.BytesIO(raw)
    if ext in ("png", "jpeg", "jpg"):
        with Image.open(stream, formats=["JPEG", "PNG"]) as im:
            if im.width * im.height > 16000000:
                raise ValueError
            yield recognize(ImageOps.exif_transpose(im))
    elif ext == "pdf":
        with pdf.open(stream=raw, filetype="pdf") as doc:
            if doc.needs_pass or len(doc) > 60:
                raise ValueError
            for page in doc:
                text = page.get_text(sort=True)
                if not text.strip() and not page.get_images():
                    continue
                if len(text.strip()) < 20 and page.get_images():
                    scale = min(2, 2000 / max(page.rect.width, page.rect.height))
                    pix = page.get_pixmap(
                        matrix=pdf.Matrix(scale, scale), colorspace=pdf.csRGB
                    )
                    text = recognize(
                        Image.frombytes("RGB", (pix.width, pix.height), pix.samples)
                    )
                yield text
    else:
        with ZipFile(stream) as archive:
            if (
                len(archive.infolist()) > 1500
                or sum(f.file_size for f in archive.infolist()) > 32000000
            ):
                raise ValueError
            if any(n.endswith("vbaProject.bin") for n in archive.namelist()):
                raise ValueError
        stream.seek(0)
        if ext == "docx":
            from docx import Document

            doc = Document(stream)
            for p in doc.paragraphs:
                yield p.text
            for table in doc.tables:
                for row in table.rows:
                    yield "\t".join(c.text for c in row.cells)
        elif ext == "xlsx":
            from openpyxl import load_workbook

            book = load_workbook(
                stream, read_only=True, data_only=True, keep_links=False
            )
            for sheet in book:
                if sheet.sheet_state != "visible":
                    continue
                if (sheet.max_row or 0) > 3000 or (sheet.max_column or 0) > 100:
                    raise ValueError
                for row in sheet.values:
                    yield "\t".join("" if c is None else str(c) for c in row)
            book.close()


if __name__ == "__main__":
    total = 0
    for part in pages(sys.argv[1], sys.stdin.buffer.read()):
        total += len(part) + 1
        if total > 100000:
            raise ValueError
        sys.stdout.buffer.write((part + "\n").encode("utf8"))

"""What's in a file you attach: a photo made ready for the model, or a document's text.

    read(path)                           in a process of its own (below), so a broken or hostile
                                         file can't hang the web server or use up its memory
    python -m nexus_chat.reading <path>  that process: prints JSON

A photo comes back turned upright, made smaller and saved again as JPEG, which also drops
where it was taken. A document comes back as text, its pages separated by form feeds. The
document itself isn't kept. Scans, and the words in a photo, are read with Tesseract, if
that's installed.
"""
from __future__ import annotations

import base64
import io
import json
import os
import re
import shutil
import subprocess
import sys
import time
import zipfile

SIZE_MAX = 25 * 1024 * 1024
TEXT_MAX = 1_000_000            # characters kept of a document
PHOTO_PIXELS, PHOTO_SIDE = 2_000_000, 2600      # the page makes photos this small already (chat.js)
PIXELS_MAX = 80_000_000
PAGES_MAX = 600
SCAN_CHARS = 40                 # a page; fewer than this and it's a scan
SCAN_PAGES, SCAN_S = 10, 40
TIMEOUT = 55
MEMORY = 3 * 1024 ** 3
WORD = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"


class Unreadable(Exception):
    pass


def read(path: str) -> dict:
    """{"kind": "photo", "data": JPEG, "text": any words in it} or {"kind": "file", "text", "pages"}. Raises Unreadable."""
    here = os.path.dirname(os.path.abspath(__file__))
    more = {"creationflags": subprocess.CREATE_NO_WINDOW} if os.name == "nt" else {}
    try:
        out = subprocess.run([sys.executable, "-W", "ignore", "-m", f"{os.path.basename(here)}.reading", os.path.abspath(path)],
                             cwd=os.path.dirname(here), stdin=subprocess.DEVNULL, capture_output=True, timeout=TIMEOUT, check=False, **more)
        found = json.loads(out.stdout)
    except subprocess.TimeoutExpired:
        raise Unreadable("That file took too long to read") from None
    except ValueError:
        raise Unreadable("That file couldn't be read") from None
    if found.get("error"):
        raise Unreadable(found["error"])
    if found["kind"] == "photo":
        found["data"] = base64.b64decode(found["data"])
    return found


def shrunk(data: bytes, pixels: int = PHOTO_PIXELS) -> bytes:
    """A photo as JPEG, upright, with no more than this many pixels."""
    from PIL import Image, ImageOps
    with Image.open(io.BytesIO(data)) as im:
        if im.size[0] * im.size[1] > PIXELS_MAX:
            raise Unreadable("That photo is too large")
        im = ImageOps.exif_transpose(im)
        scale = min(1, (pixels / (im.size[0] * im.size[1])) ** 0.5, PHOTO_SIDE / max(im.size))
        if im.mode in ("RGBA", "LA", "P", "PA"):        # see-through parts white, not black
            im = im.convert("RGBA")
            back = Image.new("RGBA", im.size, "white")
            back.alpha_composite(im)
            im = back
        im = im.convert("RGB")
        if scale < 1:
            im = im.resize((max(1, round(im.size[0] * scale)), max(1, round(im.size[1] * scale))), Image.LANCZOS)
        out = io.BytesIO()
        im.save(out, "JPEG", quality=86)
        return out.getvalue()


# --- in the process of its own -----------------------------------------------------------------

def tidy(text: str) -> str:
    text = re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f\ud800-\udfff]", "", text.replace("\r\n", "\n").replace("\r", "\n"))
    return re.sub(r"\n[ \t]*\n(?:[ \t]*\n)+", "\n\n", re.sub(r"[ \t]+\n", "\n", text)).strip()


def tesseract() -> str | None:
    # A service's PATH may hold only its own programs.
    return shutil.which("tesseract") or shutil.which("tesseract", path="/usr/bin:/usr/local/bin:/opt/homebrew/bin")


def ocr(exe: str, picture: bytes, seconds: float) -> str:
    """Raises subprocess.TimeoutExpired."""
    have = subprocess.run([exe, "--list-langs"], capture_output=True, text=True, timeout=10, check=False).stdout.split()
    langs = "+".join(x for x in ("eng", "rus") if x in have) or "eng"
    out = subprocess.run([exe, "stdin", "stdout", "-l", langs], input=picture, capture_output=True, timeout=seconds, check=False)
    return tidy(out.stdout.decode("utf-8", "replace"))


def words_in(photo: bytes) -> str:
    """A sign, a screenshot, a page. Nothing if it's only the specks OCR finds in any photo."""
    exe = tesseract()
    if not exe:
        return ""
    try:
        text = ocr(exe, photo, 20)
    except (subprocess.SubprocessError, OSError):
        return ""
    lines = [x for x in text.split("\n") if re.search(r"[^\W\d_]{3}|\d{2}", x)]
    real = re.findall(r"[^\W\d_]{3,}", " ".join(lines))
    return "\n".join(lines) if len(real) >= 4 and sum(map(len, real)) > 0.45 * len("".join("".join(lines).split())) else ""


def scanned(doc) -> list[str]:
    exe = tesseract()
    if not exe:
        raise Unreadable("That PDF is a scan, with no text to read. Send photos of its pages instead")
    out, end = [], time.monotonic() + SCAN_S
    for i in range(min(SCAN_PAGES, doc.page_count)):
        if time.monotonic() > end - 4:
            break
        page = doc[i]
        size = max(1.0, page.rect.width * page.rect.height / 72 ** 2)       # square inches
        png = page.get_pixmap(dpi=int(min(200, (8_000_000 / size) ** 0.5))).tobytes("png")
        try:
            out.append(ocr(exe, png, max(3.0, end - time.monotonic())))
        except subprocess.TimeoutExpired:
            break
    return out


def pdf(data: bytes) -> dict:
    import pymupdf
    try:
        doc = pymupdf.open(stream=data, filetype="pdf")
    except Exception:  # noqa: BLE001
        raise Unreadable("That PDF can't be opened") from None
    with doc:
        if doc.needs_pass:
            raise Unreadable("That PDF has a password")
        total = doc.page_count
        pages = [tidy(doc[i].get_text(sort=True)) for i in range(min(PAGES_MAX, total))]
        if sum(map(len, pages)) < SCAN_CHARS * max(1, len(pages)):
            pages = scanned(doc)
    return {"text": "\f".join(pages), "pages": total}


def word(archive: zipfile.ZipFile) -> dict:
    from xml.etree import ElementTree
    if archive.getinfo("word/document.xml").file_size > 40_000_000:
        raise Unreadable("That document is too long")
    xml = archive.read("word/document.xml")
    if b"<!DOCTYPE" in xml[:2000]:
        raise Unreadable("That document can't be read")

    def words(e) -> str:
        return "".join(x.text or "" if x.tag == WORD + "t" else "\t" if x.tag == WORD + "tab" else "\n" if x.tag in (WORD + "br", WORD + "cr") else ""
                       for x in e.iter())

    out = []

    def walk(e):
        for x in e:
            if x.tag == WORD + "p":
                out.append(words(x))
            elif x.tag == WORD + "tbl":
                out.extend(" | ".join(" ".join(words(c).split()) for c in row.findall(WORD + "tc")) for row in x.iter(WORD + "tr"))
            elif x.tag in (WORD + "body", WORD + "sdt", WORD + "sdtContent"):
                walk(x)

    walk(ElementTree.fromstring(xml))
    return {"text": tidy("\n".join(out)), "pages": 0}


def plain(data: bytes) -> dict:
    if data[:2] in (b"\xff\xfe", b"\xfe\xff"):
        text = data.decode("utf-16", "replace")
    elif b"\0" in data[:8000]:
        raise Unreadable("That kind of file can't be read. Photos, PDFs, Word documents and text files can")
    else:
        try:
            text = data.decode("utf-8-sig")
        except UnicodeDecodeError:
            text = data.decode("cp1252", "replace")
    return {"text": tidy(text), "pages": 0}


def look_inside(data: bytes) -> dict:
    if b"%PDF-" in data[:1024]:
        out = pdf(data)
    elif data[:3] == b"\xff\xd8\xff" or data[:8] == b"\x89PNG\r\n\x1a\n" or data[:4] == b"GIF8" or (data[:4] == b"RIFF" and data[8:12] == b"WEBP"):
        try:
            photo = shrunk(data)
        except Unreadable:
            raise
        except Exception:  # noqa: BLE001
            raise Unreadable("That photo can't be opened") from None
        return {"kind": "photo", "data": base64.b64encode(photo).decode(), "text": words_in(photo)[:6000]}
    elif data[4:8] == b"ftyp" and data[8:12] in (b"heic", b"heix", b"hevc", b"heim", b"mif1", b"avif"):
        raise Unreadable("This browser can't open that kind of photo. Send it as a JPEG")
    elif data[:4] == b"PK\x03\x04":
        try:
            with zipfile.ZipFile(io.BytesIO(data)) as archive:
                if "xl/workbook.xml" in archive.namelist():
                    raise Unreadable("Spreadsheets can't be read as they are. Save it as CSV first")
                if "word/document.xml" not in archive.namelist():
                    raise Unreadable("That kind of file can't be read. Photos, PDFs, Word documents and text files can")
                out = word(archive)
        except Unreadable:
            raise
        except Exception:  # noqa: BLE001
            raise Unreadable("That document can't be opened") from None
    else:
        out = plain(data)
    if not out["text"].replace("\f", "").strip():
        raise Unreadable("There's no text in that file")
    return {"kind": "file", "text": out["text"][:TEXT_MAX], "pages": out["pages"]}


def main(path: str) -> dict:
    try:
        import resource
        resource.setrlimit(resource.RLIMIT_AS, (MEMORY, MEMORY))
    except (ImportError, ValueError, OSError):      # Windows has none
        pass
    try:
        with open(path, "rb") as fh:
            return look_inside(fh.read(SIZE_MAX + 1))
    except Unreadable as exc:
        return {"error": str(exc)}
    except Exception:  # noqa: BLE001
        return {"error": "That file couldn't be read"}


if __name__ == "__main__":
    print(json.dumps(main(sys.argv[1])))

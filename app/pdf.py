import re
from io import BytesIO

from pypdf import PdfReader

MAX_BYTES = 5 * 1024 * 1024
MAX_PAGES = 3


class PDFError(ValueError):
    pass


def read_pdf(contents: bytes) -> list[str]:
    if len(contents) > MAX_BYTES:
        raise PDFError("El PDF supera los 5 MB.")
    if not contents.startswith(b"%PDF-"):
        if b"%PDF" in contents[:1024] or contents.startswith(b"%PDF"):
            raise PDFError("El PDF está dañado o incompleto.")
        raise PDFError("El archivo no es un PDF.")
    try:
        reader = PdfReader(BytesIO(contents))
        if reader.is_encrypted:
            raise PDFError("El PDF está cifrado. Usá una copia sin contraseña o completá los campos.")
        if not 1 <= len(reader.pages) <= MAX_PAGES:
            raise PDFError("El PDF debe tener entre 1 y 3 páginas.")
        pages = [page.extract_text() or "" for page in reader.pages]
    except PDFError:
        raise
    except Exception as exc:
        raise PDFError("El PDF está dañado o incompleto.") from exc
    if sum(len(re.findall(r"\w", page)) for page in pages) < 30:
        raise PDFError("El PDF no tiene suficiente texto seleccionable.")
    if sum(map(len, pages)) > 90_000:
        raise PDFError("El PDF contiene demasiado texto para la extracción.")
    return pages

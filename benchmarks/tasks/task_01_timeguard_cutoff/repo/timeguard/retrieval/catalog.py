"""Standalone helper copied from TimeGuard-RAG-Refactor catalog.py (read-only isolation)."""


def doc_name(chunk):
    name = next(
        (
            chunk[key].strip()
            for key in ("document_name", "document_keyword", "docnm_kwd")
            if isinstance(chunk.get(key), str) and chunk[key].strip()
        ),
        "",
    )
    name = name.replace("\\", "/").rsplit("/", 1)[-1]
    return (name[:-4] if name.casefold().endswith(".pdf") else name).casefold()

"""Importiert versionierte Demo-Dokumente in einen laufenden Advisory Core."""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import textwrap
from pathlib import Path
from urllib.error import URLError
from urllib.request import Request, urlopen

import yaml

from advisory.knowledge.domain import KnowledgeChunk

_SECTION = re.compile(r"(?m)^\s*(?:#{1,6}\s+(.+)|((?:Artikel\s+|§\s*)\d+[a-z]?(?:[^\n]*)))\s*$")
_FORMATS = {".json", ".md", ".pdf"}


def load_chunks(path: Path) -> list[KnowledgeChunk]:
    if path.suffix == ".json":
        document = json.loads(path.read_text(encoding="utf-8"))
        default_kind = document.get("kind") or {"regulatory": "regulation", "products": "product"}.get(path.stem)
        return [KnowledgeChunk.model_validate({"kind": default_kind, **chunk}) for chunk in document["chunks"]]
    if path.suffix == ".pdf":
        metadata = yaml.safe_load(path.with_suffix(".yaml").read_text(encoding="utf-8"))
        text = subprocess.run(["pdftotext", "-enc", "UTF-8", str(path.resolve()), "-"],
                              check=True, capture_output=True, text=True, encoding="utf-8", timeout=60).stdout
    else:
        _, separator, rest = path.read_text(encoding="utf-8").partition("---\n")
        meta, ending, text = rest.partition("\n---\n")
        if not separator or not ending:
            raise ValueError(f"YAML-Frontmatter fehlt in {path}")
        metadata = yaml.safe_load(meta)
    if not isinstance(metadata, dict) or not text.strip():
        raise ValueError(f"Dokument oder Metadaten fehlen in {path}")

    chunks = []
    locator, start = metadata["locator"], 0
    sections = []
    for heading in _SECTION.finditer(text):
        sections.append((locator, text[start:heading.start()].strip()))
        locator, start = heading.group(1) or heading.group(2), heading.end()
    sections.append((locator, text[start:].strip()))
    for locator, section in sections:
        # Konservatives Offline-Limit; der Import benötigt keinen Modell-Tokenizer.
        for paragraph in textwrap.wrap(section, width=600):
            chunks.append(KnowledgeChunk.model_validate({**metadata, "locator": locator, "text": paragraph,
                "id": f"{metadata['id']}-{metadata.get('version', 'demo-1')}-{len(chunks) + 1}"}))
    if not chunks:
        raise ValueError(f"Keine Textabschnitte in {path}")
    return chunks


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, required=True)
    parser.add_argument("--core-url", default="http://localhost:8000")
    args = parser.parse_args()
    sources = sorted(args.source.rglob("*")) if args.source.is_dir() else [args.source]
    try:
        chunks = [chunk for path in sources if path.is_file() and path.suffix in _FORMATS for chunk in load_chunks(path)]
        if not chunks:
            raise ValueError("Keine importierbaren Dokumente gefunden")
        for offset in range(0, len(chunks), 500):
            request = Request(f"{args.core_url.rstrip('/')}/api/v1/knowledge/documents",
                              data=json.dumps({"chunks": [chunk.model_dump(mode="json") for chunk in chunks[offset:offset+500]]}).encode(),
                              headers={"Content-Type": "application/json", "Authorization": "Bearer dev-B-001"})
            with urlopen(request, timeout=30) as reply:
                reply.read()
    except (ValueError, KeyError, OSError, URLError, subprocess.SubprocessError) as exc:
        parser.exit(1, f"Import fehlgeschlagen: {exc}\n")
    print(f"{len(chunks)} Fundstellen importiert.")


if __name__ == "__main__":
    main()

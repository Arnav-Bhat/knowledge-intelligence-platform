"""Application-facing document ingestion service."""

import hashlib
from collections.abc import Callable
from typing import BinaryIO

from app.core.config import get_capacity_profile
from app.core.demo import current_workspace_capacity
from app.core.exceptions import AppException, DocumentParseError
from app.services.documents.models import Document
from app.services.documents.parsers.base import DocumentParser, ParseResult
from app.services.documents.parsers.csv_tsv import CsvTsvParser
from app.services.documents.parsers.registry import (
    ParserRegistry,
    build_default_registry,
)
from app.services.documents.validation import normalize_filename, validate_upload

_MAX_EXTRACTED_CHARS = 4_000_000


class DocumentIngestionService:
    """Validate, select a parser, and produce a normalized Document."""

    def __init__(
        self,
        registry: ParserRegistry | None = None,
        max_upload_bytes: int | None = None,
    ) -> None:
        self._registry = registry or build_default_registry()
        self._max_upload_bytes = (
            max_upload_bytes
            if max_upload_bytes is not None
            else get_capacity_profile().max_upload_bytes
        )

    def read_upload(self, file: BinaryIO) -> bytes:
        content = file.read(self._max_upload_bytes + 1)
        if len(content) > self._max_upload_bytes:
            raise AppException(
                "The file exceeds the configured upload limit.",
                code="upload_too_large",
                status_code=413,
            )
        return content

    def ingest(
        self,
        filename: str | None,
        content: bytes,
        media_type: str | None = None,
        *,
        password: str | None = None,
        ocr: bool = False,
        ocr_language: str = "eng",
        include_notes: bool = True,
        on_progress: Callable[[int, int], None] | None = None,
        is_cancelled: Callable[[], bool] | None = None,
    ) -> Document:
        safe_name = validate_upload(filename, content, self._max_upload_bytes)
        parser: DocumentParser = self._registry.select(safe_name, media_type)
        options = {}
        if parser.name == "pdf" and (password or ocr or on_progress or is_cancelled):
            options = dict(
                password=password,
                ocr=ocr,
                ocr_language=ocr_language,
                on_progress=on_progress,
                is_cancelled=is_cancelled,
            )
        elif parser.name == "pptx" and not include_notes:
            options = dict(include_notes=False)
        parsed = parser.parse(safe_name, content, **options)
        return self._create_document(
            parser, parsed, safe_name, hashlib.sha256(content).hexdigest()
        )

    def ingest_retained(
        self,
        filename: str,
        source: BinaryIO,
        media_type: str | None,
        document_id: str,
        **options,
    ) -> Document:
        """Parse an already validated retained source using its admission hash."""
        safe_name = normalize_filename(filename)
        parser = self._registry.select(safe_name, media_type)
        if isinstance(parser, CsvTsvParser):
            parsed = parser.parse_stream(safe_name, source)
            return self._create_document(parser, parsed, safe_name, document_id)
        return self.ingest(safe_name, self.read_upload(source), media_type, **options)

    @staticmethod
    def _create_document(
        parser: DocumentParser, parsed: ParseResult, safe_name: str, doc_id: str
    ) -> Document:
        if len(parsed.text) > _MAX_EXTRACTED_CHARS:
            raise DocumentParseError(
                "Extracted text exceeds the limit. Split the file into smaller parts."
            )

        metadata = {**parsed.metadata, "parser": parser.name}
        if parsed.source_spans:
            metadata["source_spans"] = parsed.source_spans
        return Document.create(
            document_id=doc_id,
            filename=safe_name,
            media_type=parsed.media_type,
            text=parsed.text,
            metadata=metadata,
        )


def get_document_ingestion_service() -> DocumentIngestionService:
    """FastAPI dependency for document ingestion."""
    return DocumentIngestionService(
        max_upload_bytes=current_workspace_capacity().max_upload_bytes
    )

from __future__ import annotations

from typing import TYPE_CHECKING

from pgvector.sqlalchemy import VECTOR
from sqlalchemy import CheckConstraint, Computed, ForeignKey, Index, Integer, Text, UniqueConstraint, text
from sqlalchemy.orm import Mapped, mapped_column, relationship

from ..base import Base, CreatedAtMixin, identity_pk

if TYPE_CHECKING:
    from .pipeline import Segment

BGE_M3_MODEL = "bge-m3"
BGE_M3_DIMENSIONS = 1024


class TextEmbedding(CreatedAtMixin, Base):
    __tablename__ = "text_embeddings"
    __table_args__ = (
        UniqueConstraint("segment_id", "model"),
        CheckConstraint("model <> ''", name="model_not_blank"),
        CheckConstraint(
            f"model <> '{BGE_M3_MODEL}' OR vector_dims(embedding) = {BGE_M3_DIMENSIONS}",
            name="bge_m3_dimensions",
        ),
        Index(
            "ix_text_embeddings_bge_m3_hnsw",
            text(f"(embedding::vector({BGE_M3_DIMENSIONS})) vector_cosine_ops"),
            postgresql_using="hnsw",
            postgresql_where=text(f"model = '{BGE_M3_MODEL}'"),
        ),
    )

    id: Mapped[int] = identity_pk()
    segment_id: Mapped[int] = mapped_column(ForeignKey("segments.id", ondelete="CASCADE"))
    model: Mapped[str] = mapped_column(Text)
    embedding: Mapped[list[float]] = mapped_column(VECTOR())
    dimensions: Mapped[int] = mapped_column(Integer, Computed("vector_dims(embedding)", persisted=True))

    segment: Mapped[Segment] = relationship(back_populates="embeddings")

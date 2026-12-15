from __future__ import annotations

from sqlalchemy import text
from sqlalchemy.orm import Session

from recorder.db.models import Segment, TextEmbedding

from .factories import make_device, make_recording, make_segment, make_utterance, make_window, unit_vector


def plan(session: Session, statement: str, **params: object) -> str:
    session.execute(text("SET LOCAL enable_seqscan = off"))
    rows = session.execute(text(f"EXPLAIN {statement}"), params).scalars().all()
    return "\n".join(rows)


def seed_utterances(session: Session) -> None:
    recording = make_recording(session, make_device(session))
    window = make_window(session, recording)
    segment = make_segment(session, recording)
    for index, content in enumerate(
        [
            "Les enfants jouent dans la maison depuis ce matin",
            "Elle mangeait des pommes de terre ce soir",
            "La réunion avec le client est déplacée à jeudi",
        ]
    ):
        make_utterance(session, window, segment, content=content, start=index * 5)
    session.commit()


def matching(session: Session, query: str) -> list[str]:
    return list(
        session.execute(
            text("SELECT text FROM utterances WHERE fts @@ plainto_tsquery('french', :query) ORDER BY id"),
            {"query": query},
        ).scalars()
    )


def test_french_stemming_matches_inflected_forms(session: Session) -> None:
    seed_utterances(session)
    assert matching(session, "maisons") == ["Les enfants jouent dans la maison depuis ce matin"]
    assert matching(session, "manger") == ["Elle mangeait des pommes de terre ce soir"]
    assert matching(session, "enfant") == ["Les enfants jouent dans la maison depuis ce matin"]


def test_french_stop_words_do_not_match_everything(session: Session) -> None:
    seed_utterances(session)
    assert matching(session, "client réunion") == ["La réunion avec le client est déplacée à jeudi"]
    assert matching(session, "dragon") == []


def test_full_text_index_is_used_for_utterance_search(session: Session) -> None:
    seed_utterances(session)
    result = plan(session, "SELECT id FROM utterances WHERE fts @@ plainto_tsquery('french', 'maison')")
    assert "ix_utterances_fts" in result


def test_utterance_search_vector_follows_text_updates(session: Session) -> None:
    seed_utterances(session)
    session.execute(text("UPDATE utterances SET text = 'On parle de voitures électriques' WHERE text LIKE 'Elle%'"))
    session.commit()
    assert matching(session, "manger") == []
    assert matching(session, "voiture") == ["On parle de voitures électriques"]


def test_segment_summary_is_searchable_and_follows_updates(session: Session) -> None:
    segment = make_segment(session, make_recording(session, make_device(session)))
    assert (
        session.execute(
            text("SELECT summary_fts = ''::tsvector FROM segments WHERE id = :id"), {"id": segment.id}
        ).scalar()
        is True
    )
    session.execute(
        text("UPDATE segments SET summary = 'Discussion sur les vacances des enfants' WHERE id = :id"),
        {"id": segment.id},
    )
    session.commit()
    found = (
        session.execute(text("SELECT id FROM segments WHERE summary_fts @@ plainto_tsquery('french', 'vacance')"))
        .scalars()
        .all()
    )
    assert found == [segment.id]
    result = plan(session, "SELECT id FROM segments WHERE summary_fts @@ plainto_tsquery('french', 'vacance')")
    assert "ix_segments_summary_fts" in result


def seed_embeddings(session: Session, count: int = 40) -> list[int]:
    recording = make_recording(session, make_device(session))
    segments: list[Segment] = [make_segment(session, recording, index * 60, index * 60 + 30) for index in range(count)]
    session.add_all(
        TextEmbedding(segment_id=segment.id, model="bge-m3", embedding=unit_vector(1024, index))
        for index, segment in enumerate(segments)
    )
    session.commit()
    return [segment.id for segment in segments]


NEAREST = (
    "SELECT segment_id FROM text_embeddings WHERE model = 'bge-m3' "
    "ORDER BY embedding::vector(1024) <=> CAST(:query AS vector(1024)) LIMIT 1"
)


def literal(vector: list[float]) -> str:
    return "[" + ",".join(str(value) for value in vector) + "]"


def test_nearest_neighbour_returns_the_matching_segment(session: Session) -> None:
    ids = seed_embeddings(session)
    for index in (0, 7, 39):
        nearest = session.execute(text(NEAREST), {"query": literal(unit_vector(1024, index))}).scalar()
        assert nearest == ids[index]


def test_hnsw_index_serves_cosine_search_for_the_configured_model(session: Session) -> None:
    seed_embeddings(session)
    result = plan(session, NEAREST, query=literal(unit_vector(1024, 3)))
    assert "ix_text_embeddings_bge_m3_hnsw" in result


def test_other_models_share_the_table_without_breaking_the_index(session: Session) -> None:
    ids = seed_embeddings(session, count=10)
    session.add(TextEmbedding(segment_id=ids[0], model="other-384", embedding=unit_vector(384, 2)))
    session.commit()
    nearest = session.execute(text(NEAREST), {"query": literal(unit_vector(1024, 4))}).scalar()
    assert nearest == ids[4]


def test_dimensions_column_is_generated(session: Session) -> None:
    ids = seed_embeddings(session, count=2)
    session.add(TextEmbedding(segment_id=ids[0], model="other-8", embedding=unit_vector(8, 2)))
    session.commit()
    rows = session.execute(
        text("SELECT model, dimensions FROM text_embeddings WHERE segment_id = :id"), {"id": ids[0]}
    ).all()
    dimensions: dict[str, int] = {model: size for model, size in rows}
    assert dimensions == {"bge-m3": 1024, "other-8": 8}

from __future__ import annotations

import numpy as np

from recorder.pipeline.diarization import Speaker, Turn, assign_speakers, speakers_of
from recorder.pipeline.stt import Sentence, Word

TURNS = [Turn(0, 2, slot=0), Turn(2, 4, slot=1), Turn(6, 8, slot=0)]


def say(text: str, *starts: float) -> Sentence:
    """Words last half a second. One that starts with an apostrophe is glued to the previous one."""
    pieces = text.replace("'", " '").split()
    words = [
        Word(piece, start, start + 0.5, glued=piece.startswith("'"))
        for piece, start in zip(pieces, starts, strict=True)
    ]
    return Sentence(text, starts[0], starts[-1] + 0.5, words=words)


def test_a_sentence_by_one_speaker_is_kept_whole() -> None:
    sentence = say("Tu viens ?", 2.1, 2.6, 2.9)
    [kept] = assign_speakers([sentence], TURNS)
    assert (kept.text, kept.words, kept.slot) == (sentence.text, sentence.words, 1)


def test_a_sentence_is_cut_where_the_speaker_changes() -> None:
    pieces = assign_speakers([say("Tu viens ? Oui j'arrive. Super", 0.5, 1, 1.4, 2.1, 2.6, 2.8, 6.5)], TURNS)
    assert [(piece.text, piece.start_s, piece.end_s, piece.slot) for piece in pieces] == [
        ("Tu viens ?", 0.5, 1.9, 0),
        ("Oui j'arrive.", 2.1, 3.3, 1),
        ("Super", 6.5, 7.0, 0),
    ]
    assert [len(piece.words) for piece in pieces] == [3, 3, 1]


def test_glued_words_stay_together() -> None:
    pieces = assign_speakers([say("À l'école", 1, 1.6, 2.1)], TURNS)
    assert [(piece.text, piece.slot) for piece in pieces] == [("À l'école", 0)]


def test_a_word_across_a_change_goes_to_whoever_speaks_the_most() -> None:
    assert [piece.slot for piece in assign_speakers([say("oui", 1.6), say("non", 1.9)], TURNS)] == [0, 1]


def test_a_word_in_a_silence_goes_to_the_closest_speaker() -> None:
    assert [piece.slot for piece in assign_speakers([say("hein", 4.1), say("bon", 5.4)], TURNS)] == [1, 0]


def test_a_sentence_without_words_is_not_cut() -> None:
    assert assign_speakers([Sentence("Bonjour", 1.5, 4)], TURNS) == [Sentence("Bonjour", 1.5, 4, slot=1)]


def test_nobody_was_heard() -> None:
    sentence = say("Bonjour", 1)
    assert assign_speakers([sentence], []) == [sentence]


def test_a_speaker_without_a_usable_embedding_is_left_out() -> None:
    embeddings = {1: np.array([0.0, 1.0]), 0: np.array([1.0, 0.0]), 2: np.zeros(2), 3: np.array([np.nan, 1.0])}
    assert speakers_of(TURNS, embeddings) == [Speaker(0, 4, [1.0, 0.0]), Speaker(1, 2, [0.0, 1.0])]

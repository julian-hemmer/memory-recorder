"""Synthetic French conversations to find names in (#25), for the unit tests and for `test_names_llm.py`.

Each line is (speaker, text, cue): the speaker is a letter, or None when no voice was recognised; the cue is what a
perfect model would point at in that line, (name, kind). `expected` is who each speaker is, as far as can be told.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from recorder.db.models import NameCue
from recorder.pipeline.names import Line

CALLED, INTRODUCED, SELF = NameCue.ADDRESSED, NameCue.INTRODUCED, NameCue.SELF_INTRODUCED
T0 = datetime(2026, 12, 14, 9, 0, tzinfo=UTC)
VOICE_IDS = {"A": 101, "B": 102, "C": 103, "D": 104}


@dataclass(frozen=True)
class Dialogue:
    title: str
    lines: list[tuple[str | None, str, tuple[str, NameCue] | None]]
    expected: dict[str, str]  # speaker -> name; a speaker absent here must get no name

    def as_lines(self, gap_s: float = 4) -> list[Line]:
        return [
            Line(
                utterance_id=index + 1,
                voice_id=VOICE_IDS[speaker] if speaker else None,
                starts_at=T0 + timedelta(seconds=index * gap_s),
                ends_at=T0 + timedelta(seconds=index * gap_s + 3),
                text=text,
            )
            for index, (speaker, text, _) in enumerate(self.lines)
        ]


DIALOGUES = [
    Dialogue(
        "greeting",
        [
            ("A", "Salut Marc, ça va ?", ("Marc", CALLED)),
            ("B", "Ouais tranquille, et toi ?", None),
            ("A", "Ça va. Tu as fini le projet ?", None),
            ("B", "Presque, il me reste la partie réseau.", None),
        ],
        {"B": "Marc"},
    ),
    Dialogue(
        "introduction",
        [
            ("A", "Je te présente Julie, elle bosse avec moi.", ("Julie", INTRODUCED)),
            ("C", "Enchantée !", None),
            ("B", "Enchanté, moi c'est Karim.", ("Karim", SELF)),
            ("C", "Tu fais quoi dans la vie, Karim ?", ("Karim", CALLED)),
            ("B", "Je suis à l'EIP avec lui.", None),
        ],
        {"C": "Julie", "B": "Karim"},
    ),
    Dialogue(
        "someone absent",
        [
            ("A", "Tu as vu Thomas hier ?", None),
            ("B", "Non, il était à Lyon chez ses parents.", None),
            ("A", "Ah d'accord. Sarah m'a dit qu'il revenait lundi.", None),
            ("B", "Possible, je lui écrirai.", None),
        ],
        {},
    ),
    Dialogue(
        "question at the end",
        [
            ("A", "On mange où ce midi ?", None),
            ("B", "Je sais pas, au Crous ?", None),
            ("A", "Encore ? Tu en penses quoi, Léa ?", ("Léa", CALLED)),
            ("C", "Moi je veux bien des sushis.", None),
            ("B", "Va pour les sushis.", None),
        ],
        {"C": "Léa"},
    ),
    Dialogue(
        "unknown speaker calls",
        [
            (None, "Hé Paul, tu peux venir ?", ("Paul", CALLED)),
            ("B", "J'arrive !", None),
            ("A", "Il est toujours en retard lui.", None),
        ],
        {},
    ),
    Dialogue(
        "self introduction on the phone",
        [
            ("A", "Allô ?", None),
            ("B", "Bonjour, je m'appelle Nadia, je vous appelle pour le rendez-vous.", ("Nadia", SELF)),
            ("A", "Ah oui bonjour, c'est pour jeudi c'est ça ?", None),
            ("B", "Oui, jeudi à quatorze heures.", None),
        ],
        {"B": "Nadia"},
    ),
    Dialogue(
        "nickname, and a brand",
        [
            ("A", "Bon Toto, tu ramènes la PlayStation ce soir ?", ("Toto", CALLED)),
            ("B", "Ouais si ma mère est d'accord.", None),
            ("A", "Trop bien, on fera FIFA.", None),
        ],
        {"B": "Toto"},
    ),
    Dialogue(
        "someone present, then talked about",
        [
            ("A", "Julie, tu me passes le sel ?", ("Julie", CALLED)),
            ("C", "Tiens.", None),
            ("B", "Elle cuisine trop bien, Julie.", None),
            ("A", "C'est clair.", None),
        ],
        {"C": "Julie"},
    ),
    Dialogue(
        "characters of a film",
        [
            ("A", "Tu as vu le dernier Batman ?", None),
            ("B", "Oui, Bruce Wayne est trop fort dedans.", None),
            ("A", "Moi j'ai préféré le Joker.", None),
        ],
        {},
    ),
]

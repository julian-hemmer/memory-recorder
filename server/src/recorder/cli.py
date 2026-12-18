"""The `recorder` command: what the web UI cannot do, or not yet (voices, web sessions)."""

from __future__ import annotations

import argparse
import random
import sys
from collections.abc import Sequence
from pathlib import Path

from sqlalchemy import ScalarSelect, func, select
from sqlalchemy.orm import Session, sessionmaker

from .api.auth import close_all
from .config import Settings, get_settings
from .db import create_db_engine, create_session_factory
from .db.models import Utterance, Voice, VoiceEmbedding
from .pipeline.diarization import Diarizer, PyannoteDiarizer
from .pipeline.voice_tuning import Sample, TuningError, collect, compare, find_clips, outcome
from .pipeline.voices import VoiceError, label, merge

THRESHOLDS = [step / 100 for step in range(30, 95, 5)]


def list_voices(sessions: sessionmaker[Session]) -> None:
    def count(table: type[Utterance] | type[VoiceEmbedding]) -> ScalarSelect[int]:
        return select(func.count()).where(table.voice_id == Voice.id).correlate(Voice).scalar_subquery()

    last_heard = select(func.max(Utterance.starts_at)).where(Utterance.voice_id == Voice.id).scalar_subquery()
    with sessions() as session:
        rows = session.execute(
            select(Voice, count(Utterance), count(VoiceEmbedding), last_heard).order_by(Voice.id)
        ).all()
    print(f"{'id':>6}  {'utterances':>10}  {'embeddings':>10}  {'last heard (UTC)':16}  name")
    for voice, utterances, embeddings, heard in rows:
        print(
            f"{voice.id:>6}  {utterances:>10}  {embeddings:>10}  "
            f"{heard.strftime('%Y-%m-%d %H:%M') if heard else '-':16}  {label(voice)}"
        )


def merge_voices(sessions: sessionmaker[Session], settings: Settings, kept: int, other: int) -> None:
    with sessions.begin() as session:
        voice = merge(session, kept, other, settings.speakers)
        print(f"voice #{other} is now part of #{kept} ({label(voice)})")


def tune_voices(diarizer: Diarizer, settings: Settings, folder: Path, conversations: int, length_s: float) -> None:
    cfg = settings.speakers
    clips = find_clips(folder)
    print(f"{len(clips)} people, {conversations} conversations of {length_s:.0f} s")
    samples: list[Sample] = []
    for number, found in enumerate(collect(clips, diarizer, conversations, length_s, random.Random(0)), start=1):
        samples += found
        print(f"\rconversation {number}/{conversations}", end="", file=sys.stderr, flush=True)
    print(file=sys.stderr)
    comparisons = compare(samples, cfg)
    if not comparisons:
        raise TuningError("nobody was heard in two conversations: ask for more of them (--conversations)")
    print(f"{len(comparisons)} speakers compared with the other conversations\n")
    print("threshold  recognised  taken for someone else  stranger taken for a known voice")
    for threshold in sorted({*THRESHOLDS, cfg.match_threshold}):
        result = outcome(comparisons, threshold)
        mark = "  <- speakers.match_threshold" if threshold == cfg.match_threshold else ""
        print(
            f"{threshold:>9.2f}  {result.recognised:>10.0%}  {result.mistaken:>22.0%}  {result.confused:>32.0%}{mark}"
        )


def revoke_sessions(sessions: sessionmaker[Session]) -> None:
    print(f"{close_all(sessions)} web sessions closed: everybody must log in again")


def parse(argv: Sequence[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(prog="recorder", description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("sessions", help="the logins of the web UI").add_subparsers(
        dest="action", required=True
    ).add_parser("revoke", help="log everybody out of the web UI (a stolen cookie stops working)")
    voices = commands.add_parser("voices", help="the people the system recognises")
    actions = voices.add_subparsers(dest="action", required=True)
    actions.add_parser("list", help="every voice, with or without a name")
    merging = actions.add_parser("merge", help="two voices are the same person (cannot be undone)")
    merging.add_argument("kept", type=int, help="id of the voice to keep")
    merging.add_argument("other", type=int, help="id of the voice that becomes part of it")
    tuning = actions.add_parser("tune", help="how well people are told apart at each speakers.match_threshold")
    tuning.add_argument("folder", type=Path, help="one subfolder per person, with their recordings")
    tuning.add_argument("--conversations", type=int, default=20, help="how many to make up (default: 20)")
    tuning.add_argument("--length", type=float, default=120, metavar="SECONDS", help="of each one (default: 120)")
    return parser.parse_args(argv)


def main(argv: Sequence[str] | None = None) -> None:
    args = parse(argv)
    settings = get_settings()
    try:
        if args.command == "voices" and args.action == "tune":  # needs the model, but no database
            tune_voices(PyannoteDiarizer(settings.diarization), settings, args.folder, args.conversations, args.length)
            return
        engine = create_db_engine(settings.secrets.database_url)
        try:
            sessions = create_session_factory(engine)
            if args.command == "sessions":
                revoke_sessions(sessions)
            elif args.action == "list":
                list_voices(sessions)
            else:
                merge_voices(sessions, settings, args.kept, args.other)
        finally:
            engine.dispose()
    except (VoiceError, TuningError) as error:
        sys.exit(f"recorder: {error}")


if __name__ == "__main__":
    main()

"""Group sentences into segments, the classification unit."""

from __future__ import annotations

from typing import Protocol

from recorder.config import SegmenterCfg


class Timed(Protocol):
    start_s: float
    end_s: float


def group_sentences(sentences: list[Timed], cfg: SegmenterCfg) -> list[list[int]]:
    """Return groups of sentence indices (sentences sorted by start time).

    1. Start a new group on a silence longer than split_gap_s or when the group would exceed max_s.
    2. Merge groups shorter than min_s into the nearest neighbour (by silence) when that silence is at most
       merge_gap_s and the merged group stays within max_s.
    """
    if not sentences:
        return []
    groups: list[list[int]] = [[0]]
    for i in range(1, len(sentences)):
        current = groups[-1]
        gap = sentences[i].start_s - sentences[current[-1]].end_s
        too_long = sentences[i].end_s - sentences[current[0]].start_s > cfg.max_s
        if gap > cfg.split_gap_s or too_long:
            groups.append([i])
        else:
            current.append(i)

    def span(g: list[int]) -> float:
        return sentences[g[-1]].end_s - sentences[g[0]].start_s

    changed = True
    while changed and len(groups) > 1:
        changed = False
        for gi, group in enumerate(groups):
            if span(group) >= cfg.min_s:
                continue
            options = []
            if gi > 0:
                prev = groups[gi - 1]
                gap = sentences[group[0]].start_s - sentences[prev[-1]].end_s
                if gap <= cfg.merge_gap_s and sentences[group[-1]].end_s - sentences[prev[0]].start_s <= cfg.max_s:
                    options.append((gap, gi - 1))
            if gi + 1 < len(groups):
                nxt = groups[gi + 1]
                gap = sentences[nxt[0]].start_s - sentences[group[-1]].end_s
                if gap <= cfg.merge_gap_s and sentences[nxt[-1]].end_s - sentences[group[0]].start_s <= cfg.max_s:
                    options.append((gap, gi + 1))
            if not options:
                continue
            _, target = min(options)
            lo, hi = sorted((gi, target))
            groups[lo] = groups[lo] + groups[hi]
            del groups[hi]
            changed = True
            break
    return groups

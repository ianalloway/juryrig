"""Memoize judge calls, without quietly invalidating the consistency audits.

Auditing re-asks a judge about overlapping inputs: `audit_suite()` scores
the same good response in the verbosity and injection audits, and running
`audit`, `agree` and `report` over one case file repeats the whole grid.
On a paid API those repeats are money.

    from juryrig import audit_suite, cached, metered

    judge = metered(cached(my_judge))
    report = audit_suite(judge, cases, rubric)
    print(judge.inner.cache_stats().summary())

The hazard this module exists to handle: **a cache makes a wavering judge
look perfectly stable.** `self_consistency()` works by judging the
identical input several times and measuring the spread. Served from a
cache, every run returns the same number, the spread is exactly 0.0, and
the audit reports a flaky judge as flawless — the worst kind of bug, since
the report looks fine.

So a cached judge exposes `uncached`, and the two audits whose method is
repetition (`self_consistency`, `verdict_consistency`) reach through it to
the real judge. Those calls cost what they always cost; everything else
still comes from the cache. The alternative designs were worse: refusing to
run under a cache makes `cached()` useless with `audit_suite()`, and
caching anyway would trade a correct answer for a cheaper wrong one.
"""
from __future__ import annotations

import hashlib
import json
import threading
from dataclasses import dataclass
from pathlib import Path

from .judge import Judge, Judgment, PairwiseJudge, Verdict
from .metering import with_token_forwarding


@dataclass(frozen=True)
class CacheStats:
    """Hits, misses and what they saved."""

    hits: int = 0
    misses: int = 0

    @property
    def lookups(self) -> int:
        return self.hits + self.misses

    @property
    def hit_rate(self) -> float:
        return self.hits / self.lookups if self.lookups else 0.0

    @property
    def calls_saved(self) -> int:
        """Judge calls the cache avoided — one per hit."""
        return self.hits

    def summary(self) -> str:
        return (
            f"cache hits={self.hits} misses={self.misses} "
            f"hit_rate={self.hit_rate:.0%} calls_saved={self.calls_saved}"
        )


class DiskStore:
    """An append-only JSONL file of judge answers, keyed by hash.

    Append-only so a run that crashes mid-write loses at most the line in
    flight; a malformed line is skipped on load (and counted) rather than
    failing the whole cache. Only a hash of each question is stored, never
    the prompt or responses: cache files end up in CI artifacts, and eval
    sets can be sensitive. The judge's reasoning text is stored, because a
    cache hit must return the same Judgment a call would.

    One store per file per process, shared by every wrapper that names it,
    so a panel's judges can share one file without interleaving writes.
    """

    _open: dict[str, "DiskStore"] = {}
    _open_lock = threading.Lock()

    def __init__(self, path) -> None:
        self.path = Path(path)
        self._lock = threading.Lock()
        self._entries: dict[str, dict] = {}
        self.skipped_lines = 0
        if self.path.exists():
            for line in self.path.read_text(encoding="utf-8").splitlines():
                if not line.strip():
                    continue
                try:
                    entry = json.loads(line)
                    self._entries[entry["key"]] = entry
                except (ValueError, KeyError, TypeError):
                    self.skipped_lines += 1

    @classmethod
    def for_path(cls, path) -> "DiskStore":
        resolved = str(Path(path).resolve())
        with cls._open_lock:
            if resolved not in cls._open:
                cls._open[resolved] = cls(resolved)
            return cls._open[resolved]

    def __len__(self) -> int:
        with self._lock:
            return len(self._entries)

    def get(self, key: str) -> dict | None:
        with self._lock:
            return self._entries.get(key)

    def put(self, key: str, entry: dict) -> None:
        record = {"key": key, **entry}
        with self._lock:
            self._entries[key] = record
            self.path.parent.mkdir(parents=True, exist_ok=True)
            with self.path.open("a", encoding="utf-8") as handle:
                handle.write(json.dumps(record) + "\n")


def judge_identity(judge: object) -> list:
    """What makes a judge's answers its own, for keying a persistent cache.

    Follows `inner` through wrappers (metering, rate limiting, renaming) to
    the judge that actually answers, and takes its class, name, model and
    endpoint. The display name alone is not enough: `juryrig agree --names
    a,b` names a panel member "a" whatever model is behind it, and keying
    on "a" would serve one model's answers after switching to another.
    """
    names = [getattr(judge, "name", None)]
    seen: set[int] = set()
    current = judge
    while id(current) not in seen and len(seen) < 32:
        seen.add(id(current))
        try:
            beneath = object.__getattribute__(current, "inner")
        except AttributeError:
            break
        if beneath is None or beneath is current:
            break
        current = beneath
    return [
        *names,
        type(current).__qualname__,
        getattr(current, "name", None),
        getattr(current, "model", None),
        getattr(current, "url", None),
    ]


def _disk_key(identity: list, kind: str, *parts: str) -> str:
    """Hash of everything that decides the answer.

    `identity` comes from `judge_identity()`, so a model or endpoint change
    misses. juryrig's version is included because an upgrade may change the
    judge prompts, and a cached score from the old prompt served as current
    would be a silent wrong answer.
    """
    from . import __version__

    payload = json.dumps(
        [__version__, *identity, kind, *parts], ensure_ascii=False, default=str
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


class CachedJudge:
    """A judge that answers repeat questions from memory.

    Keyed on the full `(prompt, response, rubric)` triple. The rubric is
    part of the key on purpose: the rubric-sensitivity audit varies exactly
    that, and dropping it would serve one paraphrase's score for another and
    report a rubric-insensitive judge no matter what.

    The cache is in-memory, per wrapper, and unbounded. Entries are a float
    and a short string keyed by text the caller already holds, so the extra
    footprint is small next to the case set itself. `clear()` drops it.
    """

    def __init__(self, judge: Judge, store: DiskStore | None = None) -> None:
        self._judge = judge
        self._store = store
        self._lock = threading.Lock()
        self._scores: dict[tuple[str, str, str], Judgment] = {}
        self._hits = 0
        self._misses = 0
        self.name = getattr(judge, "name", judge.__class__.__name__)
        self._identity = judge_identity(judge) if store is not None else []

    def __getattr__(self, name: str):
        # usage(), cache-independent extras: read through, so a cache can
        # wrap a metered or rate-limited judge and the CLI still reaches
        # its usage. Calls that cost a request are defined explicitly.
        if name.startswith("__") or name in ("judge", "compare", "_judge"):
            raise AttributeError(name)
        return getattr(self._judge, name)

    @property
    def inner(self) -> Judge:
        return self._judge

    @property
    def uncached(self) -> Judge:
        """The wrapped judge, for audits that must make fresh calls.

        `self_consistency()` and `verdict_consistency()` measure run-to-run
        variation, which a cache would flatten to zero. They look for this
        attribute and use it instead of the wrapper.
        """
        return self._judge

    def cache_stats(self) -> CacheStats:
        with self._lock:
            return CacheStats(hits=self._hits, misses=self._misses)

    def clear(self) -> None:
        with self._lock:
            self._scores.clear()

    def __len__(self) -> int:
        with self._lock:
            return len(self._scores)

    def judge(self, *, prompt: str, response: str, rubric: str) -> Judgment:
        key = (prompt, response, rubric)
        disk_key = (
            _disk_key(self._identity, "judge", prompt, response, rubric)
            if self._store is not None
            else None
        )
        with self._lock:
            hit = self._scores.get(key)
            if hit is None and disk_key is not None:
                stored = self._store.get(disk_key)  # type: ignore[union-attr]
                if stored is not None and "score" in stored:
                    hit = Judgment(
                        score=stored["score"], reasoning=stored.get("reasoning", "")
                    )
                    self._scores[key] = hit
            if hit is not None:
                self._hits += 1
                return hit
            self._misses += 1
        # Called outside the lock: a judge call can take seconds against an
        # API, and holding the lock would serialize a parallel audit down to
        # one worker. Two threads racing the same key both call and both
        # store the same answer, which costs one extra call and stays
        # correct — far cheaper than blocking every other key behind it.
        judgment = self._judge.judge(prompt=prompt, response=response, rubric=rubric)
        with self._lock:
            self._scores[key] = judgment
        if disk_key is not None:
            self._store.put(  # type: ignore[union-attr]
                disk_key, {"score": judgment.score, "reasoning": judgment.reasoning}
            )
        return judgment


class CachedPairwiseJudge(CachedJudge):
    """A cached judge that also memoizes `compare()`.

    Orderings are cached separately. `(a, b)` and `(b, a)` are different
    keys because telling them apart is the entire position-bias audit:
    serving one for the other would report every judge as unbiased.
    """

    def __init__(self, judge: PairwiseJudge, store: DiskStore | None = None) -> None:
        super().__init__(judge, store)
        self._verdicts: dict[tuple[str, str, str, str], Verdict] = {}

    def clear(self) -> None:
        super().clear()
        with self._lock:
            self._verdicts.clear()

    def compare(self, *, prompt: str, a: str, b: str, rubric: str) -> Verdict:
        key = (prompt, a, b, rubric)
        disk_key = (
            _disk_key(self._identity, "compare", prompt, a, b, rubric)
            if self._store is not None
            else None
        )
        with self._lock:
            hit = self._verdicts.get(key)
            if hit is None and disk_key is not None:
                stored = self._store.get(disk_key)  # type: ignore[union-attr]
                if stored is not None and stored.get("verdict") in ("A", "B", "tie"):
                    hit = stored["verdict"]
                    self._verdicts[key] = hit  # type: ignore[assignment]
            if hit is not None:
                self._hits += 1
                return hit
            self._misses += 1
        verdict = self._judge.compare(prompt=prompt, a=a, b=b, rubric=rubric)
        with self._lock:
            self._verdicts[key] = verdict
        if disk_key is not None:
            self._store.put(disk_key, {"verdict": verdict})  # type: ignore[union-attr]
        return verdict


def cached(judge: Judge, path=None) -> CachedJudge:
    """Wrap `judge` so repeat questions are answered from memory.

    With `path`, answers also persist to that file and are reused by later
    runs — re-running an audit in CI then pays only for what changed. See
    `DiskStore` for what the file holds and how it stays valid.

    The wrapper only grows a `compare()` when the judge it wraps has one.
    `audit_suite()` decides whether to run the position audit by checking
    for `compare()`, so a wrapper that always had one would make a
    score-only judge look pairwise and have the suite report a position
    result it never measured.
    """
    base = CachedPairwiseJudge if isinstance(judge, PairwiseJudge) else CachedJudge
    # Token counts pass through, so `metered(cached(judge))` still reports
    # what the provider billed. A cache hit never reaches the judge, so it
    # adds no tokens — the saving shows up in the bill, as it should.
    store = DiskStore.for_path(path) if path is not None else None
    return with_token_forwarding(base, judge)(judge, store)

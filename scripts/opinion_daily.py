#!/usr/bin/env python3
"""Daily opinion automation for usnews7.com (owner order 2026-12-05).

Once a day this publishes 3 opinion articles in the Opinion section,
bylined with the owner's name, Nadeem. Each opinion is grounded in
ONE specific news story from the day's newsroom, is independent in
voice (talking justice, not taking a partisan side), and carries a
real photo (the source story's own stored image).

Flow: pick 3 diverse topics from today's published news -> write 3
opinions (Pollinations text, the same provider as the rewrite
pipeline) -> reuse each source story's stored image -> insert as
Mode R articles (content_mode "B" + rewrite_status "done", so the
sitegen ships the opinion body) with a Nadeem byline and a
section_override of "opinion" -> log the day's run.

Idempotent: running twice in one day publishes nothing the second
time (the day's opinions are counted first). The script is safe to
re-run after a partial failure: it skips source stories that already
have an opinion for the day.

Writing: the daily GitHub Actions run calls Pollinations (fresh
runner IP, 100 replies/day/IP, 45 s pace — 3 calls take ~2.5 min).
For a manual/test run, pass --opinions-json with pre-written
opinions (the VM's shared egress IP is rate-limited on
Pollinations, HTTP 402, so the first test run used this mode).

Transparency (owner order): the opinions are written by Muse (AI)
at the owner's order and published under his name. He is the owner
and takes responsibility. No "written by AI" label is added to the
published article unless he asks for one — the byline is "Nadeem".

Usage::

    python scripts/opinion_daily.py --db data/ane.db
    python scripts/opinion_daily.py --db data/ane.db --dry-run
    python scripts/opinion_daily.py --db data/ane.db \\
        --opinions-json /tmp/opinions-dec5.json
    python scripts/opinion_daily.py --db data/ane.db --date 2026-12-05

The --opinions-json file is a JSON list of 3 objects, each with:
``source_id`` (the news article id the opinion is grounded in),
``title`` (original opinion title), ``dek`` (1-2 sentence summary),
``body`` (the opinion text, 700-900 words, never under 650). The
script validates each body against the writing standard and inserts
it.
"""

from __future__ import annotations

import argparse
import json
import math
import os
import re
import sys
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT))

from sqlalchemy import create_engine  # noqa: E402
from sqlalchemy.orm import sessionmaker  # noqa: E402

from backend.app.models import Article, ArticleMetadata, Source  # noqa: E402
from backend.app.services.classifier import (  # noqa: E402
    classify_section, classify_topics)
from backend.app.services.fingerprints import (  # noqa: E402
    exact_fingerprint, text_fingerprint)
from backend.app.services.rewrite_providers import (  # noqa: E402
    PollinationsTextProvider)
from backend.app.services.slugify import slugify, unique_slug  # noqa: E402
from backend.app.services.url_normalizer import normalize_url  # noqa: E402

#: The dedicated (inactive) source for opinion pieces. is_active=0
#: so the feed monitor never tries to fetch it; feed_url is a
#: placeholder (the column is NOT NULL).
OPINION_SOURCE_SLUG = "usnews7-opinion"
OPINION_SOURCE_NAME = "USNews7 Opinion"
OPINION_SOURCE_FEED_URL = "https://usnews7.com/opinion/"
OPINION_SOURCE_SITE_URL = "https://usnews7.com/opinion/"

OPINION_AUTHOR = "Nadeem"
OPINIONS_PER_DAY = 3
#: Writing standard (owner order 2026-12-06): detailed opinions in
#: the manner of famous opinion writers — 700-900 words, a proper
#: hook, a clear five-part structure (hook -> context -> argument ->
#: counterpoint -> conclusion), and a strong ending. The hard floor
#: is 650 words (a little slack under the 700 target); the site's
#: 200-word Mode A gate is satisfied by any opinion that passes it.
OPINION_MIN_WORDS = 650
OPINION_TARGET_WORDS = "700-900"
SITE_URL = "https://usnews7.com"
LOG_PATH = REPO_ROOT / "data" / "opinion-log.json"

#: Significance weight by section (war topics get their own bonus).
SECTION_SCORE = {
    "world": 20, "politics": 15, "us": 10, "business": 8,
    "health": 8, "tech": 5, "ai": 5, "science": 5,
    "sports": 2, "culture": 2, "opinion": 0,
}
#: A war/conflict topic is the biggest world story of the day.
WAR_TOPIC_BONUS = 30
#: Yesterday's topics are deprioritised (not banned — a dominant
#: story may legitimately lead two days running).
YESTERDAY_PENALTY = 50


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _day_bounds(day: datetime) -> tuple[datetime, datetime]:
    """UTC midnight-to-midnight bounds for one date."""
    start = day.replace(hour=0, minute=0, second=0, microsecond=0)
    return start, start + timedelta(days=1)


def _word_count(text: str) -> int:
    return len((text or "").split())


def _article_dict(article: Article, extra: dict | None) -> dict:
    """The dict the classifier wants, with the rewrite text as the
    body (Mode B articles have no body_text — the facts live in
    rewrite_text)."""
    extra = extra or {}
    return {
        "title": article.title or "",
        "body_text": article.rewrite_text or article.body_text or "",
        "summary": article.summary or "",
        "section_override": extra.get("section_override"),
        "topics_override": extra.get("topics_override"),
    }


def _diversity_key(article: Article, extra: dict | None) -> str:
    """What makes one story a *different* topic from another: its
    war/conflict topic id when it has one, else its section."""
    d = _article_dict(article, extra)
    topics = classify_topics(d)
    if topics:
        return f"topic:{topics[0]}"
    return f"section:{classify_section(d)}"


def get_or_create_opinion_source(session) -> Source:
    """The dedicated opinion source (inactive — never fetched)."""
    source = (session.query(Source)
              .filter(Source.slug == OPINION_SOURCE_SLUG).first())
    if source is None:
        source = Source(
            name=OPINION_SOURCE_NAME,
            slug=OPINION_SOURCE_SLUG,
            feed_url=OPINION_SOURCE_FEED_URL,
            site_url=OPINION_SOURCE_SITE_URL,
            language="en",
            category="opinion",
            feed_format="rss",
            is_active=False,
        )
        session.add(source)
        session.flush()
    return source


def opinions_for_day(session, source_id: int,
                     day: datetime) -> list[Article]:
    """Opinions already published for one day (idempotency check)."""
    start, end = _day_bounds(day)
    return (session.query(Article)
            .filter(Article.source_id == source_id)
            .filter(Article.processing_status == "published")
            .filter(Article.discovered_at >= start)
            .filter(Article.discovered_at < end)
            .order_by(Article.id)
            .all())


def _yesterday_keys(session, source_id: int, day: datetime) -> set[str]:
    """The diversity keys of yesterday's opinions (from their
    recorded source stories), so today prefers different topics."""
    yesterday = day - timedelta(days=1)
    keys: set[str] = set()
    for op in opinions_for_day(session, source_id, yesterday):
        meta = (session.query(ArticleMetadata)
                .filter(ArticleMetadata.article_id == op.id).first())
        src_id = (meta.extra or {}).get("opinion_source_id") if meta else None
        if not src_id:
            continue
        src = session.query(Article).filter(Article.id == src_id).first()
        if src is None:
            continue
        src_meta = (session.query(ArticleMetadata)
                    .filter(ArticleMetadata.article_id == src.id).first())
        keys.add(_diversity_key(src, src_meta.extra if src_meta else None))
    return keys


def select_topics(session, day: datetime,
                  limit: int = OPINIONS_PER_DAY) -> list[Article]:
    """Pick up to ``limit`` source stories from today's published
    news: the most significant world stories, one per diversity
    key (different regions/issues), yesterday's keys pushed down.

    Only Mode R stories qualify (rewrite done + a stored real
    photo), because the opinion reuses the source story's image.
    """
    start, end = _day_bounds(day)
    candidates = (session.query(Article)
                  .filter(Article.processing_status == "published")
                  .filter(Article.content_mode == "B")
                  .filter(Article.rewrite_status == "done")
                  .filter(Article.rewrite_text.isnot(None))
                  .filter(Article.rewrite_image_local_path.isnot(None))
                  .filter(Article.original_published_at >= start)
                  .filter(Article.original_published_at < end)
                  .order_by(Article.original_published_at.desc())
                  .all())
    if not candidates:
        return []

    source = get_or_create_opinion_source(session)
    yesterday = _yesterday_keys(session, source.id, day)

    scored: list[tuple[float, Article, str]] = []
    for art in candidates:
        meta = (session.query(ArticleMetadata)
                .filter(ArticleMetadata.article_id == art.id).first())
        extra = meta.extra if meta else None
        d = _article_dict(art, extra)
        key = _diversity_key(art, extra)
        score = float(SECTION_SCORE.get(classify_section(d), 0))
        if classify_topics(d):
            score += WAR_TOPIC_BONUS
        # More substance in the rewrite = more to write about.
        score += min(10.0, _word_count(art.rewrite_text) / 100.0)
        if key in yesterday:
            score -= YESTERDAY_PENALTY
        scored.append((score, art, key))

    scored.sort(key=lambda t: (-t[0], -t[1].id))
    picked: list[Article] = []
    used_keys: set[str] = set()
    for _score, art, key in scored:
        if key in used_keys:
            continue
        picked.append(art)
        used_keys.add(key)
        if len(picked) == limit:
            return picked
    # Fewer distinct keys than the limit: fill with the next best
    # stories regardless of key (a big day may genuinely have only
    # one or two dominant topics).
    for _score, art, _key in scored:
        if art in picked:
            continue
        picked.append(art)
        if len(picked) == limit:
            return picked
    return picked


OPINION_PROMPT = """You are writing an opinion piece for USNews7, a world
news site. Write it the way a famous opinion writer would: detailed,
structured, with an opening that grabs the reader and an ending that
stays with them. The opinion must be INDEPENDENT and talk JUSTICE —
not take a partisan side.

SOURCE STORY (the facts — use ONLY these facts; do not invent
quotes, stats, names, dates or events, and do not state anything
not in the source):
Title: {title}
Summary: {dek}
Story: {body}

STRUCTURE — write the opinion in this order, as plain paragraphs
(no section headings, no bullet points, no numbered list):
1. HOOK (first paragraph): grab the reader at once. Open with a
   striking fact, a vivid image, a sharp question, or a bold claim
   that makes the reader want to keep reading. NEVER open with a flat
   news lead such as "This week...", "In recent days...", "The world
   watched as..." or a date-led sentence such as "On Saturday, ...".
2. CONTEXT: what is happening — the facts from the source story,
   told clearly and in full. Give the reader the whole picture.
3. ARGUMENT: the opinion's central point, developed in depth with
   evidence and reasoning from the source. Explain why it matters,
   who is affected, and what is at stake. This is the heart of the
   piece — give it room.
4. COUNTERPOINT: state the strongest opposing or complicating view
   FAIRLY, then answer it. This is what makes the piece independent
   rather than one-sided: acknowledge the complexity, and apply the
   same principles to all parties.
5. CONCLUSION: a strong, memorable ending that ties the piece
   together and leaves a lasting impression — a final thought, a
   question that lingers, or a clear statement of what justice
   requires. NEVER trail off, and never merely repeat the opening.

RULES:
- Independent: not aligned with any party, ideology or government.
  No partisan framing, no cheering for a side.
- Justice: focus on fairness, human rights, the rule of law, who is
  affected, and what a just outcome requires. Ask what justice
  demands, not who "wins".
- Even-handed: apply the same principles to all parties. If a party
  has violated international law or human rights, you may say so on
  the basis of the facts and the law — but do not become a mouthpiece
  for the other side.
- Grounded: every factual claim comes from the source story above.
  If a fact is not in the source, do not state it.
- Detailed: 700-900 words of body text (never under 650). More
  depth, more substance, more development of the argument — a real,
  substantial opinion piece, not a short note.
- Voice: clear and authoritative. Concrete detail over abstraction.
  Vary sentence length. Every paragraph must earn its place.
- Title: original, with craft — a good opinion title that reflects
  the justice angle, not a news headline and not sensationalised.

Reply in exactly this format, nothing else:
TITLE: <your original title>
BODY:
<the opinion body, plain paragraphs separated by blank lines>
"""


def write_opinion(provider, source: Article) -> tuple[str, str, str]:
    """Write one opinion from one source story. Returns
    (title, dek, body). Raises on provider failure or a body under
    the 650-word floor of the writing standard (target 700-900)."""
    body_text = (source.rewrite_text or "").strip()
    prompt = OPINION_PROMPT.format(
        title=(source.title or "").strip(),
        dek=(source.summary or "").strip(),
        body=body_text[:6000])
    result = provider.rewrite(prompt)
    if not result.ok:
        raise RuntimeError(f"opinion provider failed: {result.error}")
    text = (result.text or "").strip()
    title = ""
    body = ""
    m = re.search(r"^TITLE:\s*(.+)$", text, re.MULTILINE)
    if m:
        title = m.group(1).strip()
    m = re.search(r"^BODY:\s*\n(.*)$", text, re.MULTILINE | re.DOTALL)
    if m:
        body = m.group(1).strip()
    if not title or not body:
        raise RuntimeError("opinion provider reply missing TITLE/BODY")
    words = _word_count(body)
    if words < OPINION_MIN_WORDS:
        raise RuntimeError(
            f"opinion body too short: {words} words "
            f"(need >= {OPINION_MIN_WORDS}, target "
            f"{OPINION_TARGET_WORDS})")
    # The dek is the first sentence or two of the body.
    first = body.split("\n\n")[0].strip()
    dek = first if len(first) <= 300 else first[:297].rsplit(" ", 1)[0] + "..."
    return title, dek, body


def validate_opinion(title: str, dek: str, body: str) -> list[str]:
    """Check a pre-written opinion (manual/test mode). Returns a
    list of problems (empty = valid)."""
    problems: list[str] = []
    if not (title or "").strip():
        problems.append("missing title")
    if not (dek or "").strip():
        problems.append("missing dek")
    words = _word_count(body)
    if words < OPINION_MIN_WORDS:
        problems.append(
            f"body too short: {words} words "
            f"(need >= {OPINION_MIN_WORDS}, target "
            f"{OPINION_TARGET_WORDS})")
    return problems


def insert_opinion(session, source: Article, title: str, dek: str,
                   body: str) -> Article:
    """Insert one opinion as a Mode R article (content_mode "B" +
    rewrite_status "done" + rewrite_text, so the sitegen ships the
    opinion body with the source story's stored image). Returns the
    new Article row."""
    opinion_source = get_or_create_opinion_source(session)
    now = _utcnow()
    public_id = uuid.uuid4().hex
    base_slug = slugify(title, public_id)
    slug = unique_slug(session, base_slug)
    url = f"{SITE_URL}/article/{slug}/"
    normalized_url, _fp = normalize_url(url)
    words = _word_count(body)
    article = Article(
        source_id=opinion_source.id,
        canonical_url=url,
        normalized_url=normalized_url,
        original_url=url,
        slug=slug,
        title=title.strip(),
        fingerprint=exact_fingerprint(normalized_url, title.strip()),
        content_hash=text_fingerprint(body),
        discovered_at=now,
        published_at=now,
        original_published_at=now,
        processing_status="published",
        content_mode="B",
        word_count=words,
        raw_word_count=words,
        summary=dek.strip(),
        body_text=None,
        public_id=public_id,
        published_url=url,
        rewrite_status="done",
        rewrite_text=body.strip(),
        rewrite_attempts=1,
        rewrite_model="opinion",
        rewrite_image_kind=source.rewrite_image_kind,
        rewrite_image_local_path=source.rewrite_image_local_path,
        rewrite_image_url=source.rewrite_image_url,
        rewrite_image_credit=source.rewrite_image_credit,
        rewrite_updated_at=now,
    )
    session.add(article)
    session.flush()
    meta = ArticleMetadata(
        article_id=article.id,
        author=OPINION_AUTHOR,
        language="en",
        seo_title=title.strip(),
        seo_description=dek.strip(),
        reading_time_minutes=max(1, math.ceil(words / 200)),
        extra={
            "section_override": "opinion",
            "opinion_source_id": source.id,
            "opinion_source_slug": source.slug,
            "opinion_source_title": source.title,
        },
    )
    session.add(meta)
    session.flush()
    return article


def _load_manual(path: str) -> list[dict]:
    with open(path, encoding="utf-8") as fh:
        data = json.load(fh)
    if not isinstance(data, list):
        raise ValueError("--opinions-json must be a JSON list")
    return data


def _append_log(entries: list[dict], log_path: Path = LOG_PATH) -> None:
    """Append to the opinion log. ``log_path`` is injectable so tests
    never touch the real ``data/opinion-log.json``."""
    log: list[dict] = []
    if log_path.is_file():
        try:
            log = json.loads(log_path.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError):
            log = []
    log.extend(entries)
    log_path.write_text(json.dumps(log, indent=2, ensure_ascii=False),
                        encoding="utf-8")


def _find_opinion_source(session):
    """The opinion source row, or None (read-only — never creates)."""
    return (session.query(Source)
            .filter(Source.slug == OPINION_SOURCE_SLUG).first())


def _done_source_ids(session, source_id: int, day: datetime) -> set[int]:
    """Source-story ids that already have an opinion for the day."""
    done: set[int] = set()
    for op in opinions_for_day(session, source_id, day):
        meta = (session.query(ArticleMetadata)
                .filter(ArticleMetadata.article_id == op.id).first())
        if meta and (meta.extra or {}).get("opinion_source_id"):
            done.add((meta.extra or {})["opinion_source_id"])
    return done


def prepare_opinions(session, day: datetime,
                     opinions_json: str | None) -> list[dict]:
    """Phase A (slow, read-only on the DB): pick source stories and
    write the opinions. Returns prepared opinions as dicts
    (``source_id``, ``title``, ``dek``, ``body``). Writes nothing
    to the DB, so the caller can rebase onto the freshest DB before
    inserting."""
    source = _find_opinion_source(session)
    source_id = source.id if source else None
    existing = (opinions_for_day(session, source_id, day)
                if source_id else [])
    if len(existing) >= OPINIONS_PER_DAY:
        print(f"Already {len(existing)} opinions for {day.date()}: "
              f"nothing to prepare (idempotent).")
        return []

    if opinions_json:
        manual = _load_manual(opinions_json)
        if len(manual) != OPINIONS_PER_DAY:
            raise ValueError(f"--opinions-json must hold exactly "
                             f"{OPINIONS_PER_DAY} opinions, got "
                             f"{len(manual)}")
        picks: list[Article] = []
        for item in manual:
            src = (session.query(Article)
                   .filter(Article.id == item["source_id"]).first())
            if src is None:
                raise ValueError(f"source story not found: "
                                 f"id {item['source_id']}")
            picks.append(src)
    else:
        picks = select_topics(session, day)
        if len(picks) < OPINIONS_PER_DAY:
            print(f"Only {len(picks)} suitable source stories today "
                  f"(need {OPINIONS_PER_DAY}); preparing {len(picks)}.")
        if not picks:
            print("No suitable source stories today; nothing to do.")
            return []

    done = _done_source_ids(session, source_id, day) if source_id else set()
    todo = [(src, manual[i] if opinions_json else None)
            for i, src in enumerate(picks) if src.id not in done]
    if not todo:
        print("All picked source stories already have an opinion "
              "today; nothing to do.")
        return []

    provider = None if opinions_json else PollinationsTextProvider()
    prepared: list[dict] = []
    for src, manual_item in todo:
        if manual_item is not None:
            title = (manual_item.get("title") or "").strip()
            dek = (manual_item.get("dek") or "").strip()
            body = (manual_item.get("body") or "").strip()
            problems = validate_opinion(title, dek, body)
            if problems:
                raise ValueError(f"Opinion for source {src.id} "
                                 f"invalid: {'; '.join(problems)}")
        else:
            print(f"Writing opinion from: {src.title}")
            title, dek, body = write_opinion(provider, src)
        prepared.append({"source_id": src.id, "title": title,
                         "dek": dek, "body": body})
        print(f"  -> {title} ({_word_count(body)} words)")
    return prepared


def insert_opinions(session, day: datetime,
                    prepared: list[dict],
                    log_path: Path = LOG_PATH) -> list[dict]:
    """Phase B (fast): idempotency check + insert + commit + log.
    Returns the log entries. Safe to re-run: already-inserted
    source stories are skipped. ``log_path`` is injectable so tests
    never touch the real ``data/opinion-log.json``."""
    if not prepared:
        return []
    opinion_source = get_or_create_opinion_source(session)
    done = _done_source_ids(session, opinion_source.id, day)
    entries: list[dict] = []
    for item in prepared:
        src = (session.query(Article)
               .filter(Article.id == item["source_id"]).first())
        if src is None:
            print(f"Source story gone: id {item['source_id']}; skipping")
            continue
        if src.id in done:
            print(f"Source {src.id} already has an opinion today; "
                  f"skipping")
            continue
        article = insert_opinion(session, src, item["title"],
                                 item["dek"], item["body"])
        entries.append({
            "date": day.date().isoformat(),
            "title": item["title"],
            "url": article.published_url,
            "slug": article.slug,
            "byline": OPINION_AUTHOR,
            "source_story_id": src.id,
            "source_story_title": src.title,
            "source_story_slug": src.slug,
            "word_count": _word_count(item["body"]),
            "image": src.rewrite_image_local_path,
        })
        print(f"Published: {item['title']}")
        print(f"  URL: {article.published_url}")
        print(f"  Source: {src.title} (id {src.id})")
    if entries:
        session.commit()
        _append_log(entries, log_path)
    return entries


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Publish 3 daily opinion articles (bylined Nadeem).")
    parser.add_argument("--db", required=True, help="SQLite DB path.")
    parser.add_argument("--date", default=None,
                        help="Day to publish for (YYYY-MM-DD, UTC); "
                             "default today.")
    parser.add_argument("--dry-run", action="store_true",
                        help="Pick topics and report, publish nothing.")
    parser.add_argument("--opinions-json", default=None,
                        help="JSON list of pre-written opinions "
                             "({source_id, title, dek, body}); skips "
                             "the Pollinations writing step.")
    parser.add_argument("--prepare", default=None, metavar="FILE",
                        help="Phase A only: pick topics + write "
                             "opinions, save them to FILE, write "
                             "nothing to the DB.")
    parser.add_argument("--insert-from", default=None, metavar="FILE",
                        help="Phase B only: read prepared opinions "
                             "from FILE and insert them.")
    args = parser.parse_args()

    db_path = Path(args.db)
    if not db_path.is_file():
        print(f"DB not found: {db_path}")
        return 2
    if args.date:
        day = datetime.strptime(args.date, "%Y-%m-%d").replace(
            tzinfo=timezone.utc)
    else:
        day = _utcnow()

    engine = create_engine(f"sqlite:///{db_path}")
    Session = sessionmaker(bind=engine)
    session = Session()
    try:
        if args.prepare:
            prepared = prepare_opinions(session, day, args.opinions_json)
            Path(args.prepare).write_text(
                json.dumps(prepared, indent=2, ensure_ascii=False),
                encoding="utf-8")
            print(f"Prepared {len(prepared)} opinion(s) -> "
                  f"{args.prepare}")
            return 0
        if args.insert_from:
            with open(args.insert_from, encoding="utf-8") as fh:
                prepared = json.load(fh)
            entries = insert_opinions(session, day, prepared)
            print(f"Done: {len(entries)} opinion(s) published for "
                  f"{day.date()}.")
            return 0
        # All-in-one (manual runs): prepare, then insert.
        prepared = prepare_opinions(session, day, args.opinions_json)
        if args.dry_run:
            print("Dry run: publishing nothing.")
            return 0
        entries = insert_opinions(session, day, prepared)
        print(f"Done: {len(entries)} opinion(s) published for "
              f"{day.date()}.")
        return 0
    except (ValueError, RuntimeError) as exc:
        print(f"ERROR: {exc}")
        return 1
    finally:
        session.close()


if __name__ == "__main__":
    raise SystemExit(main())

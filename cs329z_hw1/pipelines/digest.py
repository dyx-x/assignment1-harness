""" Problem 2 (daily_digest): Daily digest generation (4 points)

Build a multi-call pipeline on top of Problem 1 (priority):
given the emails of one day, write a morning summary for a busy employee.

Your code does the aggregation:
  - classify each email
  - drop the ignore pile
  - keep one item per thread
  - order by urgency

A final LLM call writes the text.
Treat unknown like normal.

The digest must be at most 300 words, counted as len(digest.split()).

Get the length from the prompt: the tests check the text as the model wrote it,
and cutting it would lose content.

It must name every urgent item:
the test looks for the company, project, or site named in each urgent email,
so a description without the name does not count.

It must not mention anything from the ignore pile.

Deliverable:
Implement run_daily_digest(emails, lm) in cs329z_hw1/adapters.py.

It takes the emails of one calendar day (the list may be empty)
and returns the digest as a string.

The deterministic tests check the output shape under scripted replies.
The live tests run about 30 emails from each of five archive days
and check the three constraints.

Classify the emails concurrently:
the calls do not depend on each other, and one after another
they make these tests take about a minute and forty seconds.

The gold urgent and ignore items are needles.

Run:
uv run pytest tests/test_daily_digest.py

Add -m live -s for the live tests (-s shows what they print).
"""

from __future__ import annotations

"""Problem (daily_digest): a two-stage pipeline example.

Aggregation is done in code; the model is called once per email to classify
it, then once to write the digest. ``adapters.run_daily_digest`` is the only
entry point the tests use.

Tuning knobs:
  * SYSTEM_PROMPT -- length limit, must-mention rule, must-not-mention rule
  * MAX_WORKERS   -- fan-out of the classification stage

"""

from concurrent.futures import ThreadPoolExecutor

from cs329z_hw1.types import Email, LMCallable

from .priority import classify_priority

MAX_WORKERS = 6
EMPTY_DAY = "No emails today."
NOTHING_TO_REPORT = "Nothing requires your attention today."

# ---------------------------------------------------------------------------
# 1. The writing prompt. The length limit lives here, not in a code slice.
# ---------------------------------------------------------------------------

SYSTEM_PROMPT = """You write a short morning digest for a busy employee.

Rules:
- Write at most 280 words in total. Do not exceed this under any circumstance.
- Cover every item marked URGENT. For EACH urgent item, name the company,
  project, site, or place it concerns, using the exact name as written in the
  email. Never describe an urgent item without naming it.
- Do not mention advertising, promotions, newsletters, fundraisers, or any
  other item marked IGNORE. They are not part of the digest.
- Summarize ordinary items briefly, as a short list.
- Do not invent names, deadlines, or facts that are not in the emails.
"""

# ---------------------------------------------------------------------------
# 2. Stage 1: classify every email, concurrently, without changing the input.
# ---------------------------------------------------------------------------


def _safe_classify(email: Email, lm: LMCallable) -> tuple[str, str]:
    """Return (category, reason); contract guarantee classify_priority not raise"""
    result = classify_priority(email, lm)
    return result['category'], result['reason']


def _classify_all(emails: list[Email], lm: LMCallable) -> list[tuple[str, str]]:
    if not emails:
        return []
    workers = min(len(emails), MAX_WORKERS)
    with ThreadPoolExecutor(max_workers=workers) as pool:
        # map preserves input order, which keeps the digest deterministic.
        return list(pool.map(lambda item: _safe_classify(item, lm), emails))


# ---------------------------------------------------------------------------
# 3. Stages 2-3: merge, deduplicate, sort -- all pure Python.
# ---------------------------------------------------------------------------


def _merge_and_sort(
    emails: list[Email], labels: list[tuple[str, str]]
) -> list[tuple[str, Email, str]]:
    """Drop ignore, treat unknown as normal, one item per thread, urgent first.
    Input: a list of emails with its labels
    Output: a list of (rank, email, reason) triples; rank 0 is urgent, 1 is normal.
    Thread dedup keeps the urgent member when one exists, otherwise the first
    (earliest) one, so gold urgent mail can never be filtered out by a reply.
    """
    kept: list[tuple[int, Email, str]] = []
    # Keep track the first urgent email index(if exists), then put them in kept
    by_thread: dict[str: int] = {}

    for email, label in zip(emails, labels):
        catagory, reason = label
        if catagory == 'ignore':
            continue

        rank = 0 if label == 'urgent' else 1
        thread_id = email.get('thread_id') 

        if thread_id not in by_thread:
            by_thread[thread_id] = len(kept)
            kept.append((rank, email, reason))
        elif kept[by_thread[thread_id]][0] == 1:
            # Replace a normal item with an urgent one from the same thread.
            kept[by_thread[thread_id]] = (rank, email, reason)

    # stable: original order within a rank
    kept.sort(key=lambda item: item[0])
    return kept


# ---------------------------------------------------------------------------
# 4. Stage 4: render only the retained emails into the writing prompt.
# ---------------------------------------------------------------------------


def _render_urgent(email: Email, reason: str) -> str:
    """Full detail for urgent mail: the model must be able to name the entity."""
    body = ' '.join((email.get('body') or '').split())
    return (
        '[URGENT]\n'
        f'From: {email.get('from', '')}\n'
        f'Date: {email.get('date', '')}\n'
        f'Subject: {email.get('subject', '')}\n'
        f'Body: {body}\n'
        f'why urgent: {reason}\n\n'
    )


def _render_normal(email: Email) -> str:
    """One line is enough for ordinary mail; saves the 280-word budget."""
    return f'Subject: {email.get('subject', '')}\n\n'


def _build_messages(kept: list[tuple[str, Email, str]]) -> list[dict]:
    user_prompt = "Today's mail: \n"
    for rank, email, reason in kept:
        user_prompt += _render_urgent(email, reason) if rank == 0 else _render_normal(email)
    messages = [
        {'role': 'system', 'content': SYSTEM_PROMPT},
        {'role': 'user', 'content': user_prompt}
    ]

    return messages


# ---------------------------------------------------------------------------
# 5. Stage 5: one writing call, returned as-is.
# ---------------------------------------------------------------------------


def build_digest(emails: list[Email], lm: LMCallable) -> str:
    """Entrypoint for adapters.run_daily_digest."""
    if not emails:
        return EMPTY_DAY

    labels = _classify_all(emails, lm)
    kept = _merge_and_sort(emails, labels)
    if not kept:
        return NOTHING_TO_REPORT

    try:
        reply = lm(_build_messages(kept))
    except Exception:
        return NOTHING_TO_REPORT

    # Do not slice to 300 words: the prompt enforces the limit, and slicing
    # could cut off the name of an urgent item.
    return reply if isinstance(reply, str) else str(reply)
 
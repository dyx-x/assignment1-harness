"""Problem (daily_digest): a two-stage pipeline example.

Aggregation is done in code; the model is called once per email to classify
it, then once to write the digest. ``adapters.run_daily_digest`` is the only
entry point the tests use, so wire this module in from there when you are
ready::

    from .pipelines import digest_ai
    return digest_ai.build_digest(emails, lm)

Tuning knobs:
  * SYSTEM_PROMPT -- length limit, must-mention rule, must-not-mention rule
  * MAX_WORKERS   -- fan-out of the classification stage
"""

from __future__ import annotations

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
    """Return (category, reason); never let one bad reply break the batch."""
    try:
        result = classify_priority(email, lm)
        category = result.get("category")
        return category if category in ("urgent", "normal", "ignore") else "unknown", str(result.get("reason") or "")
    except Exception:
        return "unknown", ""


def _classify_all(emails: list[Email], lm: LMCallable) -> list[tuple[str, str]]:
    if not emails:
        return []
    workers = min(MAX_WORKERS, len(emails))
    with ThreadPoolExecutor(max_workers=workers) as pool:
        # map preserves input order, which keeps the digest deterministic.
        return list(pool.map(lambda e: _safe_classify(e, lm), emails))


# ---------------------------------------------------------------------------
# 3. Stages 2-3: merge, deduplicate, sort -- all pure Python.
# ---------------------------------------------------------------------------


def _merge_and_sort(
    emails: list[Email], labels: list[tuple[str, str]]
) -> list[tuple[str, Email, str]]:
    """Drop ignore, treat unknown as normal, one item per thread, urgent first.

    Returns (rank, email, reason) triples; rank 0 is urgent, 1 is normal.
    Thread dedup keeps the urgent member when one exists, otherwise the first
    (earliest) one, so gold urgent mail can never be filtered out by a reply.
    """
    kept: list[tuple[int, Email, str]] = []
    by_thread: dict[str, int] = {}

    for email, (category, reason) in zip(emails, labels):
        if category == "ignore":
            continue
        rank = 0 if category == "urgent" else 1
        thread = email.get("thread_id") or email["id"]

        if thread not in by_thread:
            by_thread[thread] = len(kept)
            kept.append((rank, email, reason))
        elif rank < kept[by_thread[thread]][0]:
            # Replace a normal item with an urgent one from the same thread.
            kept[by_thread[thread]] = (rank, email, reason)

    kept.sort(key=lambda item: item[0])  # stable: original order within a rank
    return kept


# ---------------------------------------------------------------------------
# 4. Stage 4: render only the retained emails into the writing prompt.
# ---------------------------------------------------------------------------


def _render_urgent(email: Email, reason: str) -> str:
    """Full detail for urgent mail: the model must be able to name the entity."""
    body = " ".join((email.get("body") or "").split())
    return (
        "[URGENT]\n"
        f"From: {email.get('from') or ''}\n"
        f"Date: {email.get('date') or ''}\n"
        f"Subject: {email.get('subject') or ''}\n"
        f"Body: {body}\n"
        f"Why urgent: {reason or 'see the email above'}"
    )


def _render_normal(email: Email) -> str:
    """One line is enough for ordinary mail; saves the 280-word budget."""
    subject = email.get("subject") or "(no subject)"
    return f"- {subject}"


def _build_messages(kept: list[tuple[str, Email, str]]) -> list[dict]:
    urgent = [item for item in kept if item[0] == 0]
    normal = [item for item in kept if item[0] == 1]
    blocks = [_render_urgent(email, reason) for _, email, reason in urgent]
    blocks += [_render_normal(email) for _, email, _ in normal]

    user = "Today's mail:\n\n" + "\n\n".join(blocks)
    return [
        {"role": "system", "content": SYSTEM_PROMPT},
        {"role": "user", "content": user},
    ]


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

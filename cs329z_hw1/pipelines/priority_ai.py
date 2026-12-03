"""Problem (priority): a framework implementation.

The adapter in ``cs329z_hw1/adapters.py`` is the only entry point the tests
use. Everything here lives inside your package, so it gets copied at grading.

Tuning knobs for live accuracy:
  * SYSTEM_PROMPT  -- the rubric and the requested output format
  * _parse_reply   -- how tolerant you are when the model ignores the format
"""

from __future__ import annotations

import json
import re

from cs329z_hw1.types import Email, LMCallable

LABELS = ("urgent", "normal", "ignore")
FALLBACK_REASON = "No category label found in the model reply."

# ---------------------------------------------------------------------------
# 1. Prompt: the rubric goes in the system message, the email in the user one
# ---------------------------------------------------------------------------

SYSTEM_PROMPT = """You triage incoming email. Classify each message from the
viewpoint of the person in the To: field, at the time it was sent. Decide what
THAT PERSON should do with it, not how important the topic is overall.

Labels:
- urgent: the recipient must act or decide soon AND there is time pressure
  (same day, next working day, or a stated deadline within two working days).
  A live problem the recipient owns -- outage, failed payment, a customer or
  manager escalating -- also counts, if it needs action within that window.
- normal: legitimate work or personal mail for this recipient or a small
  group, with no deadline within two working days. Status updates, FYIs,
  ordinary questions, documents for review without a near deadline, meeting
  scheduling for later, replies in an existing thread, personal notes.
- ignore: mail the recipient can leave unread at no cost -- advertising,
  spam, newsletters, news digests, announcements to large employee lists,
  automated notices that ask nothing of this recipient.

Wording does not decide the label. "URGENT" in the subject of a mass mailing
is still ignore. A calm "I need your signature by 3pm today" is urgent. Ads
are ignore even when they say "act now". A short personal note from someone
the recipient knows is normal.

Reply in exactly this format, nothing else:
CATEGORY: <urgent|normal|ignore>
REASON: <one short sentence>
"""


def _render_email(email: Email) -> str:
    """Read-only rendering. Never mutate the email dict (tests compare it)."""
    to = ", ".join(email.get("to") or [])
    return (
        f"From: {email.get('from', '')}\n"
        f"To: {to}\n"
        f"Date: {email.get('date', '')}\n"
        f"Subject: {email.get('subject', '')}\n\n"
        f"{email.get('body', '')}"
    )


# ---------------------------------------------------------------------------
# 2. Parsing: strict format first, tolerant fallback second
# ---------------------------------------------------------------------------

_WORD = re.compile(r"\b(urgent|normal|ignore)\b")


def _parse_reply(reply: str) -> dict:
    """Map ANY model reply to a valid {category, reason}; never raise.

    Why two stages: the real model follows the requested format almost always,
    but the deterministic tests feed replies in arbitrary shapes. The strict
    path wins when available; the fallback only handles the messy cases.
    """
    text = reply if isinstance(reply, str) else ""
    low = text.lower()

    category = None

    # Strict path A: "CATEGORY: urgent" style line.
    m = re.search(r"\bcategory\s*:\s*(urgent|normal|ignore)\b", low)
    if m:
        category = m.group(1)

    # Strict path B: JSON object with a "category" field.
    if category is None:
        try:
            obj = json.loads(text)
            if isinstance(obj, dict) and str(obj.get("category", "")).lower() in LABELS:
                category = str(obj["category"]).lower()
        except (ValueError, TypeError):
            pass

    # Fallback: find label words anywhere in the whole reply (not just line 1).
    # One distinct label -> use it. Zero or several -> unknown, never a guess.
    if category is None:
        found = set(_WORD.findall(low))
        category = next(iter(found)) if len(found) == 1 else "unknown"

    return {"category": category, "reason": _extract_reason(text) or FALLBACK_REASON}


def _extract_reason(text: str) -> str:
    m = re.search(r"\breason\s*:\s*(.+)", text, flags=re.IGNORECASE)
    if m:
        return m.group(1).strip()
    try:
        obj = json.loads(text)
        if isinstance(obj, dict):
            return str(obj.get("reason") or obj.get("why") or "").strip()
    except (ValueError, TypeError):
        pass
    return text.strip()[:300]


# ---------------------------------------------------------------------------
# 3. Entry point
# ---------------------------------------------------------------------------

def classify_priority(email: Email, lm: LMCallable) -> dict:
    """Classify one email. The adapter delegates straight here."""
    messages = [
        {"role": "system", "content": SYSTEM_PROMPT},
        {"role": "user", "content": _render_email(email)},
    ]
    try:
        reply = lm(messages)
    except Exception:
        # "does not raise" is part of the contract. OutputTruncated costs
        # money but carries no usable text, so treat it as no label.
        return {"category": "unknown", "reason": FALLBACK_REASON}
    return _parse_reply(reply)

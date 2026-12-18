"""search_faqs: small, explainable keyword ranking. It prefers returning nothing to returning a near miss."""

import math
import re
from typing import TYPE_CHECKING, Any

from ..access import Caller, visible_faq_audiences
from ..errors import invalid
from .registry import tool

if TYPE_CHECKING:
    from ..store import Store

STOPWORDS = set(
    """a an and are as at be but by can could do does for from get go has have how i if in is it its
me my of on or our please should so tell that the their there this to us was we what when where which who why
will with would you your about any he his him she her they them son daughter child kid back policy""".split()
)
# Words people use for the same thing as an FAQ's wording. Only genuine equivalents belong here.
SYNONYMS = {
    "move": "reschedule",
    "moved": "reschedule",
    "moving": "reschedule",
    "postpone": "reschedule",
    "postponed": "reschedule",
    "shift": "reschedule",
    "rebook": "reschedule",
    "programme": "program",
    "reimburse": "refund",
    "reimbursement": "refund",
    "money": "refund",
    "see": "visible",
    "held": "happen",
    "pay": "payment",
    "paying": "payment",
    "paid": "payment",
    "travelling": "travel",
    "traveling": "travel",
    "dec": "december",
    "jan": "january",
}
_GENERIC_CATEGORIES = frozenset({"general", "internal", "sessions"})
MAX_RESULTS = 3


def _stem(word: str) -> str:
    word = SYNONYMS.get(word, word)
    if word.endswith("ies") and len(word) > 4:
        word = word[:-3] + "y"
    else:
        for suffix in ("ing", "ed", "es", "s"):
            if word.endswith(suffix) and len(word) > len(suffix) + 2 and not word.endswith("ss"):
                word = word[: -len(suffix)]
                break
    return word.rstrip("e")


def tokens(text: str) -> set[str]:
    words = re.findall(r"[a-z0-9]+", text.lower().replace("'s", ""))
    return {_stem(w) for w in words if w not in STOPWORDS}


def search(faqs: list[dict[str, Any]], query: str) -> list[dict[str, Any]]:
    wanted = tokens(query)
    if not wanted:
        raise invalid("The query has no searchable words. Ask the user what they want to know.")
    docs = [
        (
            f,
            tokens(f["question"])
            | (tokens(f["category"]) if f.get("category") not in _GENERIC_CATEGORIES else set()),
            tokens(f["answer"]),
        )
        for f in faqs
    ]
    idf = {
        t: math.log(1 + len(docs) / (1 + sum(t in q or t in a for _, q, a in docs))) for t in wanted
    }
    scored = []
    for faq, q, a in docs:
        hits = {t for t in wanted if t in q or t in a}
        # A near miss is worse than no answer: most of what was asked must be covered.
        if len(hits) / len(wanted) <= 0.5:
            continue
        score = sum(idf[t] * (3 if t in q else 1) for t in hits)
        if any(t in q for t in hits):
            scored.append((score, faq["updated_at"], faq))
    scored.sort(key=lambda x: (-x[0], x[2]["faq_id"]))
    return [f for _, _, f in scored[:MAX_RESULTS]]


@tool(
    "search_faqs",
    """Search the programme FAQs (sessions, rescheduling rules, refunds, payments, workshops, pausing, support,
    privacy and so on) and return the best matches, most relevant first. Use it for policy and "how does X
    work" questions; use the other tools for a specific student's own data. Pass the user's question in
    plain words. Only current answers are returned and the caller only gets FAQs they are allowed to see.
    An empty 'results' list means the FAQs do not cover the question: tell the user you don't have that
    information (and offer escalate_to_coach) instead of improvising an answer. Errors: invalid_request if the query is empty or has no searchable words.""",
    {
        "query": {
            "type": "string",
            "minLength": 1,
            "maxLength": 300,
            "description": "The question in plain words, e.g. 'how long is a mentor session'.",
        }
    },
    required=["query"],
    examples=[
        {"query": "how long is a mentor session"},
        {"query": "what is the refund policy"},
        {"query": "can we move Thursday's session"},
    ],
)
def search_faqs(store: "Store", caller: Caller, args: dict[str, Any]) -> dict[str, Any]:
    if "query" not in args:
        raise invalid("'query' is required.")
    audiences = visible_faq_audiences(caller)
    visible = [f for f in store.faqs if f["audience"] in audiences]
    return {
        "results": [
            {k: f[k] for k in ("faq_id", "question", "answer", "updated_at")}
            for f in search(visible, args["query"])
        ]
    }

"""Fixed Egyptian Arabic wording built in code (no LLM): ask templates, term
explanations, and the small keyword rules that read a customer's short answers.

Every question the agent asks comes from here. Each slot has two or more wordings;
when the same slot is asked again right after (the answer did not give the value),
the next wording is used, so the customer never gets the same words twice in a row.
"""

from __future__ import annotations

import re
from typing import Literal

from app.agent.normalize import normalize_text

# Area chips: the canonical areas of GET /listings/meta/areas, with the Arabic names
# customers use. Each chip text maps back to its area id (area_synonyms.json).
AREA_CHIPS: tuple[tuple[str, str], ...] = (
    ("new_cairo", "التجمع"),
    ("sheikh_zayed", "الشيخ زايد"),
    ("october_6", "أكتوبر"),
    ("new_capital", "العاصمة الإدارية"),
    ("mostakbal_city", "مستقبل سيتي"),
    ("north_coast_ras_el_hekma", "الساحل الشمالي"),
    ("maadi", "المعادي"),
)

BUDGET_KIND_CASH_CHIP = "ميزانيتي كلها كاش"
BUDGET_KIND_DOWN_CHIP = "ده المقدم"

# slot -> wordings, tried in order on consecutive asks. Numbers in examples are
# written by us, never by an LLM; the ask node authorizes them for the number guard.
ASK_TEMPLATES: dict[str, tuple[str, ...]] = {
    "area": (
        "تحب تسكن في أنهي منطقة؟ اختار من تحت أو اكتب اسم المنطقة.",
        ("عشان أرشحلك وحدات مناسبة محتاج أعرف المنطقة. دي المناطق اللي عندنا فيها وحدات، "
         "اختار واحدة منها، مثلاً: التجمع أو الشيخ زايد."),
        "قولي اسم منطقة واحدة تحب تبدأ بيها، وبعدين نقدر نشوف غيرها. مثلاً: أكتوبر أو العاصمة الإدارية.",
    ),
    "budget_kind": (
        "الـ{amount} دول ميزانيتك كلها كاش، ولا ده المقدم؟",
    ),
    "down_payment": (
        "معاك كام تدفعه مقدم (أول دفعة)؟ مثلاً: مليون جنيه",
        "محتاج رقم تقريبي للمقدم عشان أحسبلك الوحدات اللي تقدر عليها. مثلاً: ٧٠٠ ألف",
        ("المقدم هو أول مبلغ بتدفعه وقت التعاقد. تقدر تدفع كام كده تقريباً؟ "
         "اكتب الرقم بس، مثلاً: ٥٠٠ ألف أو مليون ونص"),
    ),
    "monthly": (
        "تقدر تدفع قسط كام في الشهر تقريباً؟ مثلاً: ٢٠ ألف",
        "اكتبلي رقم تقريبي للقسط الشهري اللي يريحك، حتى لو مش متأكد. مثلاً: ٢٥ ألف",
        ("القسط هو المبلغ اللي بتدفعه كل شهر بعد المقدم. أقصى مبلغ مريح ليك في الشهر كام؟ "
         "مثلاً: ١٥ ألف أو ٣٠ ألف"),
    ),
    "timeline": (
        "ناوي تشتري إمتى؟ خلال ٣ شهور، خلال سنة، ولا بعد كده؟",
        "عشان أرتبلك الأولويات: الشراء هيكون قريب (خلال ٣ شهور)، ولا خلال السنة دي، ولا لسه بدري؟",
    ),
    "purpose": (
        "الوحدة هتكون للسكن ولا للاستثمار؟",
        "هتسكن فيها بنفسك، ولا بتشتري كاستثمار (إيجار أو إعادة بيع)؟",
    ),
}
# Used when the customer's area answer was too broad ("القاهرة الكبرى", "أي مكان").
AREA_TOO_BROAD = (
    "دي منطقة واسعة شوية 🙂 دي المناطق اللي عندنا فيها وحدات دلوقتي، اختار اللي تناسبك منها:"
)

QUICK_REPLIES: dict[str, tuple[str, ...]] = {
    "area": tuple(label for _id, label in AREA_CHIPS),
    "budget_kind": (BUDGET_KIND_CASH_CHIP, BUDGET_KIND_DOWN_CHIP),
    "timeline": ("خلال ٣ شهور", "خلال سنة", "بعد سنة"),
    "purpose": ("للسكن", "للاستثمار"),
}

_ARABIC_DIGITS = str.maketrans("0123456789.", "٠١٢٣٤٥٦٧٨٩٫")


def arabic_amount(value: float) -> str:
    """"١٠ مليون", "٢٫٥ مليون", "٥٠٠ ألف", "٥٠٠٠ جنيه": short and readable."""
    if value >= 1_000_000:
        number, unit = value / 1_000_000, "مليون"
    elif value >= 10_000:
        number, unit = value / 1_000, "ألف"
    else:
        number, unit = value, "جنيه"
    text = f"{number:.2f}".rstrip("0").rstrip(".")
    return f"{text.translate(_ARABIC_DIGITS)} {unit}"


def ask_text(slot: str, attempt: int = 0, **values: str) -> str:
    """The wording for ``slot`` on its ``attempt``-th consecutive ask (0 = first)."""
    options = ASK_TEMPLATES[slot]
    return options[attempt % len(options)].format(**values)


# ---- term explanations (the "explain" intent) ----

Term = Literal["مقدم", "قسط", "دفعة استلام", "كاش", "تقسيط", "سنين السداد"]

DEFINITIONS: dict[str, str] = {
    "مقدم": "المقدم هو أول دفعة بتدفعها وقت التعاقد على الوحدة، والباقي بيتقسط بعد كده.",
    "قسط": "القسط هو المبلغ اللي بتدفعه بشكل منتظم (كل شهر أو كل تلات شهور) "
           "لحد ما تخلص باقي تمن الوحدة بعد المقدم.",
    "دفعة استلام": "دفعة الاستلام مبلغ بتدفعه لما تستلم الوحدة، وبيكون منفصل عن المقدم والأقساط.",
    "كاش": "كاش يعني تدفع تمن الوحدة كله مرة واحدة من غير تقسيط.",
    "تقسيط": "التقسيط يعني تدفع مقدم، وبعدين تكمل باقي التمن على أقساط على كام سنة.",
    "سنين السداد": "سنين السداد هي المدة اللي هتقسط عليها باقي تمن الوحدة، "
                   "وكل ما تطول القسط بيقل.",
}
# Longest / most specific first: "تقسيط" holds "قسط".
_TERM_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("سنين السداد", re.compile(r"(?:سنين|سنوات|مده|فتره)\s*(?:ال)?سداد")),
    ("دفعة استلام", re.compile(r"دفعه\s*(?:ال)?استلام|الاستلام")),
    ("تقسيط", re.compile(r"تقسيط|installments?\s*plan")),
    ("قسط", re.compile(r"قسط|اقساط|installment|monthly")),
    ("مقدم", re.compile(r"مقدم|down\s*payment|اول\s*دفعه")),
    ("كاش", re.compile(r"كاش|cash")),
)
# The term the bot was asking about when the customer asked "يعني إيه؟".
SLOT_TERMS: dict[str, tuple[str, ...]] = {
    "down_payment": ("مقدم",),
    "monthly": ("قسط",),
    "budget_kind": ("كاش", "تقسيط"),
}
_EXPLAIN_CUE = re.compile(
    r"معناه|معناها|معني|معنى|مش\s*فاهم|مش\s*فاهمه|مفهمتش|"
    r"what\s+(?:is|does)|meaning|يقصد\s*(?:اي|ايه)|تقصد\s*(?:اي|ايه)"
)
# "يعني ايه" / "يعني اي" asks for a meaning when it ends the message or a term is named.
_WHAT_MEANS = re.compile(r"يعني\s*(?:اي|ايه)(?!\w)")
_SHORT_WHAT_IS = re.compile(r"^(?:يعني\s*)?(?:اي|ايه)\s+(?:هو|هي)\s+")


def _clean(text: str | None) -> str:
    return (normalize_text(text or "") or "").casefold()


def named_terms(text: str | None) -> list[str]:
    cleaned = _clean(text)
    found: list[str] = []
    for term, pattern in _TERM_PATTERNS:
        if pattern.search(cleaned):
            if term == "قسط" and "تقسيط" in found and "قسط" not in cleaned.replace("تقسيط", ""):
                continue
            found.append(term)
    return found


def explain_terms(text: str | None, asked_slot: str | None) -> list[str]:
    """Terms to define when the message asks what a word means, else [].

    "المقدم ده معناه إيه؟", "يعني إيه قسط؟", or a bare "يعني اي معناه اي" right
    after a question (then the pending slot's term).
    """
    cleaned = _clean(text)
    if not cleaned:
        return []
    short = len(cleaned.split()) <= 6
    terms = named_terms(cleaned)
    what_means = _WHAT_MEANS.search(cleaned)
    asks_meaning = what_means is not None and (
        bool(terms) or not cleaned[what_means.end():].strip(" ؟?!.")
    )
    if not (_EXPLAIN_CUE.search(cleaned) or asks_meaning
            or (short and _SHORT_WHAT_IS.search(cleaned))):
        return []
    if terms:
        return terms
    return list(SLOT_TERMS.get(asked_slot or "", ()))


def explanation(terms: list[str]) -> str:
    return " ".join(DEFINITIONS[t] for t in terms if t in DEFINITIONS)


# ---- short-answer rules ----

_BROAD_AREA = re.compile(
    r"القاهره\s*الكبر[يى]|^\s*(?:في\s*)?القاهره\s*$|^\s*(?:في\s*)?مصر\s*$|اي\s*مكان|اي\s*حته|"
    r"اي\s*منطقه|مش\s*عارف|مش\s*فارق|مش\s*مهم|انت\s*اختار|اختارلي|any\s*(?:where|area|place)|"
    r"don'?t\s*know|anywhere"
)


def is_broad_area(text: str | None) -> bool:
    """An area answer too broad to search ("القاهرة الكبرى", "أي مكان", "مش عارف")."""
    return bool(_BROAD_AREA.search(_clean(text)))


_CASH_WORDS = re.compile(r"كاش|cash|كلها|كله|ميزانيتي|ميزانيه|اجمالي|total|السعر|تمن|ثمن")
_DOWN_WORDS = re.compile(r"مقدم|تقسيط|قسط|اقساط|installment|down")


def budget_kind_answer(text: str | None) -> str | None:
    """"cash", "down" or None: the answer to "ميزانيتك كلها كاش، ولا ده المقدم؟"."""
    cleaned = _clean(text)
    if _DOWN_WORDS.search(cleaned) and not re.search(r"مش\s*(?:ال)?مقدم|من\s*غير\s*تقسيط", cleaned):
        return "down"
    if _CASH_WORDS.search(cleaned):
        return "cash"
    return None


# Words that make an amount a TOTAL budget without doubt ("شقة في حدود ٥ مليون").
_CLEAR_TOTAL = re.compile(
    r"حدود|ميزانيه|ميزانيتي|budget|كاش|cash|اجمالي|total|بسعر|سعرها|سعره|السعر الكلي|تمنها|ثمنها|"
    r"لحد|مش\s*اكتر\s*من|ماتزيدش|متزيدش|ميزيدش"
)


def total_budget_is_clear(text: str | None) -> bool:
    return bool(_CLEAR_TOTAL.search(_clean(text)))


_TIMELINE_RULES: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("12m+", re.compile(r"بعد\s*(?:ال)?سن[هت]|بعد\s*سنتين|السنه\s*الجايه|لسه\s*بدري|مش\s*مستعجل|"
                        r"after\s*a?\s*year|next\s*year")),
    ("0-3m", re.compile(r"خلال\s*(?:3|تلات|ثلاث)\s*(?:شهور|اشهر)|دلوقتي|حالا|فورا|قريب|"
                        r"الشهر\s*(?:ده|الجاي)|asap|right\s*now")),
    ("3-12m", re.compile(r"خلال\s*(?:ال)?سنه|السنه\s*دي|خلال\s*(?:[4-9]|1[0-2]|سته|ست)\s*(?:شهور|اشهر)|"
                         r"within\s*a\s*year|this\s*year")),
)
_LIVE = re.compile(r"(?<!\w)(?:لل)?سكن|اسكن|هسكن|نسكن|اعيش|نعيش|live|living")
_INVEST = re.compile(r"استثمار|استثمر|ايجار|اجر|اعاده\s*بيع|invest|rent")


def rule_timeline(text: str | None) -> str | None:
    cleaned = _clean(text)
    for value, pattern in _TIMELINE_RULES:
        if pattern.search(cleaned):
            return value
    return None


def rule_purpose(text: str | None) -> str | None:
    cleaned = _clean(text)
    live, invest = bool(_LIVE.search(cleaned)), bool(_INVEST.search(cleaned))
    if live == invest:
        return None
    return "live" if live else "invest"

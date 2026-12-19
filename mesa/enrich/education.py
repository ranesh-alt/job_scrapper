"""Check 5: what education the JD asks for.

assess(description, complete, rules) -> {"outcome", "label", "evidence"}
Outcomes and their pass / fail meaning come from rules.education. The terms searched for are rules.education.masters_terms
and bachelors_terms; this module only knows how to read a sentence around them (is it a requirement, a preference, or is the
degree being talked about for somebody other than the candidate).
"""
import re

LABELS = {"masters_required": "Master's/MBA required", "bachelors_and_masters": "Master's/MBA required", "masters_preferred": "Master's/MBA preferred",
          "bachelors_only": "Bachelor's only", "not_stated": "Not stated", "not_checked": "Not checked"}

_B = r"(?<![A-Za-z0-9])"
_E = r"(?![A-Za-z0-9])"
PREF = re.compile(_B + r"(?:prefer(?:red|ably|ence|able|s)?|(?:a|an|added|big|huge|definite|strong|major|distinct)\s+(?:plus|advantage|bonus)|plus\s+point|"
                  r"good[\s-]to[\s-]have|nice[\s-]to[\s-]have|great[\s-]to[\s-]have|desirable|desired|advantage(?:ous)?|bonus|brownie\s+points?|ideally|optional|"
                  r"not\s+(?:mandatory|required|necessary|essential|compulsory|a\s+must|needed)|would\s+be\s+(?:great|good|helpful|nice)|"
                  r"(?:is|are)\s+welcome|welcome\s+to\s+apply|can\s+(?:also\s+)?apply|may\s+(?:also\s+)?apply|\(plus\))" + _E, re.I)
REQ = re.compile(_B + r"(?:required|requirements?|must|mandatory|essential|compulsory|necessary|need(?:ed|s)?|minimum|"
                 r"should\s+(?:have|be|hold|possess)|only)" + _E, re.I)
NOT_REQ = re.compile(r"not\s+(?:a\s+)?$", re.I)
# the degree is about someone or something else: a programme being sold or run, students, the founders
OTHERS_AFTER = re.compile(r"^(?:\W*[\w'’&/.-]+){0,2}?\W*(?:hiring|recruit\w*|admissions?|courses?|coaching|placements?|program(?:me)?s?|"
                          r"colleges?|campus\w*|internships?|entrance|prep|curriculum|market|segment|vertical|category|leads?|enrol\w*)" + _E, re.I)
PEOPLE_AFTER = re.compile(r"^(?:\W*[\w'’&/.-]+){0,2}?\W*(?:aspirants?|students?|interns?|learners?|applicants?|batch(?:es)?)" + _E, re.I)
OTHERS_BEFORE = re.compile(_B + r"(?:sell(?:ing|s)?|counsel\w*|promot\w*|enrol\w*|teach\w*|mentor(?:ing|s)?|recruit\w*|hire|hiring|onboard\w*|"
                           r"manag(?:e|es|ing)|run(?:s|ning)?|launch\w*|admissions?\s+for|leads?\s+for)\b[^.;]{0,45}$", re.I)
ABOUT_COMPANY = re.compile(_B + r"(?:found(?:ed|ers?|ing\s+team)|co-?founders?|backed\s+by|led\s+by|started\s+by|built\s+by|leadership\s+team|"
                           r"our\s+team|team\s+(?:of|from|comprises|includes)|investors?|alumni\s+network)" + _E, re.I)
CANDIDATE = re.compile(_B + r"(?:degree|qualifications?|graduates?\s+from|from\s+(?:an?\s+|the\s+)?(?:top|tier|premier|reputed|leading|good|"
                       r"recogni[sz]ed|best|IIM|ISB|XLRI)|holders?|grads?|you\s+(?:have|are|hold)|we\s+(?:are\s+)?look(?:ing)?\s+for)" + _E, re.I)
MASTER_VERB_NEXT = re.compile(r"^\s+(?:the|our|your|their|this|that|these|those|new|it|all|every|any|each|a|an|how|what|complex|multiple|both)\b", re.I)
MASTER_NOUN_PREV = re.compile(r"(?:scrum|web|quiz|grand|task|zen|chess|past|old|school|station|pay|post|ring|toast|head|band)[\s-]+$", re.I)
DEGREE_FIELD = re.compile(r"^\s+(?:business|science|arts|technology|engineering|management|commerce|computer|public|laws?|design|philosophy|"
                          r"economics|finance|social|education|statistics|data|applied|marketing|human|international|health|pharmacy|"
                          r"architecture|planning|studies|[A-Z]{2,5}\b)", re.I)
CONNECT_AND = re.compile(r"\+|&|" + _B + r"(?:and|with|plus|along\s+with|followed\s+by|as\s+well\s+as|coupled\s+with)" + _E, re.I)
CONNECT_OR = re.compile(r"/|,|" + _B + r"or" + _E, re.I)
CONNECT = re.compile(CONNECT_AND.pattern + "|" + CONNECT_OR.pattern, re.I)
ABBREV = re.compile(r"(?:\b(?:[A-Za-z]\.){1,4}|\b(?:e\.g|i\.e|etc|sr|jr|mr|mrs|ms|dr|no|yrs?|approx|min|max|vs|incl|inc|ltd|pvt|govt|dept|exp|B\.?Tech|M\.?Tech|B\.?Com|B\.?Sc|M\.?Sc)\.)$", re.I)


def term_rx(term):
    """Regex for one rules term: whole word, case-insensitive, flexible apostrophes / hyphens / dots.
    Two-letter dotted terms ('B.E.') keep their dots and case so they cannot match the word 'be'."""
    letters = re.sub(r"[^A-Za-z0-9]", "", term)
    strict = len(letters) <= 2
    out = []
    for i, ch in enumerate(term):
        if ch in "'’":
            out.append("['’`]?")
        elif ch == "-":
            out.append(r"[-\s]?")
        elif ch == " ":
            out.append(r"[\s-]+")
        elif ch == ".":
            last = i == len(term) - 1
            out.append(r"\.?" if last else (r"\.\s?" if strict else r"\.?\s?"))
        else:
            out.append(re.escape(ch) if strict else "[%s%s]" % (ch.lower(), ch.upper()) if ch.isalpha() else re.escape(ch))
    body = "".join(out)
    if term.isupper() and term.isalpha():          # acronyms: MBA, PGDM, IIM -> MBAs, IIMs
        body += "(?:['’]?s)?"
    return _B + body + _E


def _compile(terms):
    terms = sorted(set(t for t in terms if t), key=len, reverse=True)      # longest first: 'post-graduation' before 'graduation'
    return re.compile("|".join("(?:%s)" % term_rx(t) for t in terms)) if terms else None


def sentences(text):
    """JD text -> sentences / bullet lines."""
    t = (text or "").replace("\r", "\n").replace("’", "'").replace("‘", "'").replace("\u00a0", " ")
    t = re.sub(r"[•·▪●◦■►✓✔➤➢]|\s[*]\s", "\n", t)
    t = re.sub(r"^\s*[-–—*]\s+", "", t, flags=re.M)
    out = []
    for line in t.split("\n"):
        line = re.sub(r"\s+", " ", line).strip()
        if not line:
            continue
        start = 0
        for m in re.finditer(r"[.!?](?=\s+[A-Z0-9\"(])", line):
            if m.group() == "." and ABBREV.search(line[start:m.end()]):
                continue
            out.append(line[start:m.end()].strip()); start = m.end()
        if line[start:].strip():
            out.append(line[start:].strip())
    return out


def _valid_master(sent, m):
    """Is this match a degree, rather than 'master' the verb / noun?"""
    word = re.sub(r"[^a-z]", "", m.group().lower())
    before, after = sent[:m.start()], sent[m.end():]
    if word in ("masters", "master"):
        if MASTER_NOUN_PREV.search(before):                       # Scrum Masters, Quiz Master's
            return False
        if "'" not in m.group() and MASTER_VERB_NEXT.search(after):     # 'masters the art of'
            return False
    if word == "masterof":
        return bool(DEGREE_FIELD.search(after))                   # 'Master of Business Administration', not 'master of spreadsheets'
    return True


def _about_others(sent, start, end, has_cue):
    """True when the degree in sent[start:end] is not being asked of the candidate."""
    before, after = sent[:start], sent[end:]
    if OTHERS_AFTER.search(after) and not CANDIDATE.search(sent):      # 'MBA admissions', 'MBA hiring programme': a thing, whatever else the sentence says
        return True
    if has_cue:
        return False
    if PEOPLE_AFTER.search(after) and not CANDIDATE.search(sent):      # 'MBA students' with no 'preferred / can apply' around it
        return True
    if OTHERS_BEFORE.search(before) and not CANDIDATE.search(sent):
        return True
    if ABOUT_COMPANY.search(sent):
        return True
    return False


def _cues(text):
    """-> (preference cue positions, requirement cue positions) in text."""
    pref = [m.start() for m in PREF.finditer(text)]
    spans = [(m.start(), m.end()) for m in PREF.finditer(text)]
    req = [m.start() for m in REQ.finditer(text)
           if not NOT_REQ.search(text[:m.start()]) and not any(a <= m.start() < b for a, b in spans)]
    return pref, req


def _clauses(sent):
    """(start, end) spans of the clauses of a sentence."""
    spans, start = [], 0
    for m in re.finditer(r"[;()|]|,\s|\s[-–—]\s|\sbut\s", sent):
        spans.append((start, m.start())); start = m.end()
    spans.append((start, len(sent)))
    return spans


def _strength(sent, pos, masters, bachelors):
    """'preferred' | 'required' | None for the master's mention at `pos`."""
    for a, b in _clauses(sent):
        if a <= pos < b or pos == b == len(sent):
            pref, req = _cues(sent[a:b])
            if pref: return "preferred"
            if req: return "required"
            break
    cands = []
    for a, b in _clauses(sent):
        has_m = any(a <= m < b for m in masters)
        has_b = any(a <= x < b for x in bachelors)
        if has_b and not has_m:
            continue                                   # 'Bachelor's degree required, MBA from a top school': the cue belongs to the bachelor's
        pref, req = _cues(sent[a:b])
        cands += [(abs(a + p - pos), "preferred") for p in pref] + [(abs(a + p - pos), "required") for p in req]
    return min(cands)[1] if cands else None


def _mask(sent, spans):
    s = list(sent)
    for a, b in spans:
        for i in range(a, min(b, len(s))):
            s[i] = "#"
    return "".join(s)


def _result(outcome, evidence=""):
    ev = re.sub(r"\s+", " ", evidence or "").strip()
    return {"outcome": outcome, "label": LABELS[outcome], "evidence": ev[:400]}


def assess(description, complete, rules):
    ed = rules["education"]
    m_rx, b_rx = _compile(ed["masters_terms"]), _compile(ed["bachelors_terms"])
    found = []            # (rank, order, outcome, sentence)
    bachelor_sentence = None
    for n, sent in enumerate(sentences(description)):
        ms = [m for m in (m_rx.finditer(sent) if m_rx else []) if _valid_master(sent, m)]
        mask_spans = []
        for m in ms:
            tail = re.match(r"(?:\s+(?:or\s+equivalent|level))?(?:\s+(?:degree|diploma|qualification|programme|program))?(?:\s+in\b)?", sent[m.end():])
            mask_spans.append((m.start(), m.end() + (tail.end() if tail else 0)))
        masked = _mask(sent, mask_spans)
        bs = [b for b in (b_rx.finditer(masked) if b_rx else [])]
        pref_all, req_all = _cues(sent)
        has_cue = bool(pref_all or req_all)
        b_spans = [(b.start(), b.end()) for b in bs if not _about_others(sent, b.start(), b.end(), has_cue)]
        b_pos = [a for a, _ in b_spans]
        m_pos = [m.start() for m in ms]
        loose_grad = [(g.start(), g.end()) for g in re.finditer(_B + r"graduates?" + _E, masked, re.I)      # 'Graduate / MBA': an alternative, not a rules term
                      if not re.search(r"#\s*$", masked[:g.start()])]                                       # ... but 'IIM graduates' is the candidate, not an alternative
        for m in ms:
            if _about_others(sent, m.start(), m.end(), has_cue):
                continue
            strength = _strength(sent, m.start(), m_pos, b_pos)
            link = None
            near = [sp for sp in b_spans + loose_grad if abs(sp[0] - m.start()) <= 300]
            if near:
                p = min(near, key=lambda sp: abs(sp[0] - m.start()))
                # the joining word closest to the master's term decides: '..., Electrical or a related discipline, and a full-time MBA' is 'and'
                if p[0] < m.start():
                    joins = list(CONNECT.finditer(masked[p[1]:m.start()]))
                    j = joins[-1] if joins else None
                else:
                    j = CONNECT.search(masked[m.end():p[0]])
                link = None if not j else ("and" if CONNECT_AND.fullmatch(j.group()) else "or")
            if strength == "preferred":
                found.append((1, n, "masters_preferred", sent))
            elif link == "or":
                found.append((3, n, "masters_preferred", sent))            # either degree is accepted: the master's is not required
            elif strength == "required" and link != "and":
                found.append((0, n, "masters_required", sent))
            elif link == "and":
                found.append((2, n, "bachelors_and_masters", sent))
            else:
                found.append((4, n, "masters_required", sent))             # named as the qualification, no softener
        if b_pos and bachelor_sentence is None:
            bachelor_sentence = sent
    if found:
        rank, _, outcome, sent = min(found, key=lambda f: (f[0], f[1]))
        return _result(outcome, sent)
    if not complete:
        return _result("not_checked")           # a partial JD with no master's term proves nothing
    if bachelor_sentence:
        return _result("bachelors_only", bachelor_sentence)
    return _result("not_stated")


def status(outcome, rules):
    """pass / fail / unknown for an outcome, from rules.education.outcomes."""
    return rules["education"]["outcomes"].get(outcome, "unknown")


def detail(res):
    o, ev = res["outcome"], res["evidence"]
    quote = f': "{ev[:200]}"' if ev else ""
    return {"masters_required": "JD asks for a Master's or MBA" + quote,
            "bachelors_and_masters": "JD asks for a Bachelor's plus a Master's or MBA" + quote,
            "masters_preferred": "JD prefers a Master's or MBA" + quote,
            "bachelors_only": "JD asks only for a bachelor's degree" + quote,
            "not_stated": "JD names no degree requirement",
            "not_checked": "Education not checked: the full JD could not be read"}[o]

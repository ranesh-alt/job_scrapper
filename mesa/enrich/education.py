"""Check 5: what education the JD asks of the candidate.

assess(description, complete, rules, company=None) -> {"outcome", "label", "evidence"}

Outcomes and their pass / fail meaning come from rules.education. The degree terms are rules.education.masters_terms and
bachelors_terms. This module knows how to READ a JD around them:
  * which sentences are about the candidate at all (the company blurb, client lists and team descriptions are skipped),
  * whether a term is a degree here ("master the product", "graduation of features", "Masters India", "PGP encryption" are not),
  * whether it is required, preferred, an alternative to a bachelor's, or explicitly not needed ("MBA not required"),
  * Naukri's "UG: ... PG: ..." education block, which is a form the recruiter clicks through, not the JD's own statement.
The reading vocabulary below (cue words, section headers, the extra degree spellings) is kept in code; rules.education may override
the two extra-spelling lists with `bachelors_patterns` / `masters_patterns` (regular expressions). See docs/notes/C.md.
"""
import re

LABELS = {"masters_required": "Master's/MBA required", "bachelors_and_masters": "Master's/MBA required", "masters_preferred": "Master's/MBA preferred",
          "bachelors_only": "Bachelor's only", "not_stated": "Not stated", "not_checked": "Not checked"}

_B = r"(?<![A-Za-z0-9])"
_E = r"(?![A-Za-z0-9])"
PREF = re.compile(_B + r"(?:prefer(?:red|ably|ence|able|s)?|(?:a|an|added|big|huge|definite|strong|major|distinct)\s+(?:plus|advantage|bonus)|plus\s+point|"
                  r"good[\s-]to[\s-]have|nice[\s-]to[\s-]have|great[\s-]to[\s-]have|desirable|desired|advantage(?:ous)?|bonus|brownie\s+points?|ideally|optional|"
                  r"useful|helpful|beneficial|valued|would\s+be\s+(?:great|good|helpful|nice)|"
                  r"(?:is|are)\s+welcome|welcome\s+to\s+apply|can\s+(?:also\s+)?apply|may\s+(?:also\s+)?apply|\(plus\))" + _E, re.I)
REQ = re.compile(_B + r"(?:required|requirements?|must|mandatory|essential|compulsory|necessary|need(?:ed|s)?|minimum|"
                 r"should\s+(?:have|be|hold|possess)|only)" + _E, re.I)
NOT_BEFORE_CUE = re.compile(r"(?:not|n't)\s+(?:a\s+|an\s+|strictly\s+|absolutely\s+)?$", re.I)
# "MBA not required", "Post Graduation Not Required", "a Master's is not a must"
NEG_AFTER = re.compile(r"^(?:\s*\))?(?:\s+(?:degree|degrees|qualification|diploma))?\s*(?:,|-|–|:)?\s*(?:is|are|was)?\s*(?:not|n't)\s+(?:a\s+|an\s+|strictly\s+|at\s+all\s+)?"
                       r"(?:required|needed|necessary|mandatory|must|essential|compulsory|expected|requirement|prerequisite|pre-requisite|important)", re.I)
# "No MBA needed", "we do not need an MBA", "without a degree"
NEG_BEFORE = re.compile(r"(?:(?<![A-Za-z])no|(?<![A-Za-z])not|n't)\s+"
                        r"(?:(?:need|needs|require|requires|expect|expects|want|insist\s+on|looking\s+for|ask\s+for|asking\s+for|care\s+(?:about|for)|mandate)\s+)?"
                        r"(?:(?:an?|any|the|formal|specific|particular)\s+){0,2}(?:[A-Za-z.'/-]+\s*(?:/|or)\s*)?$", re.I)

# ---- the degree is about someone or something else: a programme being sold or run, students, people the candidate will manage
OTHERS_AFTER = re.compile(r"^(?:\W*[\w'&/.-]+){0,2}?\W*(?:hiring|recruit\w*|admissions?|courses?|coaching|placements?|program(?:me)?s?|"
                          r"colleges?|campus\w*|internships?|entrance|prep|curriculum|market|segment|vertical|category|leads?|enrol\w*)" + _E, re.I)
PEOPLE_AFTER = re.compile(r"^(?:\W*[\w'&/.-]+){0,2}?\W*(?:aspirants?|students?|interns?|learners?|applicants?)" + _E, re.I)
# the verb governs the degree: "managing MBA graduates", "sell our MBA courses", "counsel ... on our online MBA"
VERB_BEFORE = re.compile(_B + r"(?:sell(?:ing|s)?|counsel\w*|promot\w*|enrol\w*|teach\w*|mentor(?:ing|s)?|coach(?:ing|es)?|train(?:ing|s)?|onboard\w*|"
                         r"manag(?:e|es|ing)|supervis\w+|run(?:s|ning)?|launch\w*|admissions?\s+for|leads?\s+for|facilitat\w+|market(?:ing)?)\b[^.;]{0,80}$", re.I)
HIRE_BEFORE = re.compile(_B + r"(?:hire|hiring|recruit(?:ing|s)?|interview(?:ing)?|source|sourcing)\b[^.;]{0,45}$", re.I)
WE_WANT = re.compile(_B + r"(?:we(?:'re|\s+are)?\s+(?:look\w*|seek\w*|hir\w+|want|need|prefer|expect|require)|looking\s+(?:for|to\s+hire)|seeking)" + _E, re.I)
CANDIDATE = re.compile(_B + r"(?:degree|qualifications?|graduates?\s+from|from\s+(?:an?\s+|the\s+)?(?:top|tier|premier|reputed|leading|good|"
                       r"recogni[sz]ed|best|IIM|ISB|XLRI)|holders?|grads?|you\s+(?:have|are|hold)|we\s+(?:are\s+)?look(?:ing)?\s+for)" + _E, re.I)

# ---- which part of the posting is speaking: the company about itself, or the role about the candidate
COMPANY_HDR = re.compile(r"^\W*(?:about\s+(?!(?:the\s+|this\s+|your\s+)?(?:role|job|position|opportunity|profile|internship|candidate|you|work)\b)[^:.\n]{0,60}|"
                         r"who\s+we\s+are|what\s+we\s+do|company\s+(?:overview|description|profile|background|details)|our\s+(?:story|mission|vision|journey|team|culture|values|investors|clients)|"
                         r"the\s+company|why\s+(?:join\s+)?us|why\s+work\s+with\s+us|life\s+at\b[^:.\n]{0,40}|perks(?:\s+(?:and|&)\s+benefits)?|benefits|what\s+we\s+offer|"
                         r"what(?:'s|\s+is)\s+in\s+it\s+for\s+you|compensation(?:\s+(?:and|&)\s+benefits)?)\s*(?::|-|–|—|$)", re.I)
ROLE_HDR = re.compile(r"^\W*(?:(?:key\s+|job\s+|basic\s+|minimum\s+|preferred\s+|desired\s+|required\s+|educational?\s+|academic\s+|candidate\s+|role\s+|your\s+|the\s+)*"
                      r"(?:requirements?|qualifications?|education|eligibility|criteria|responsibilit(?:y|ies)|skills?|experience|profile|must[\s-]haves?|"
                      r"good[\s-]to[\s-]haves?|nice[\s-]to[\s-]haves?|description|role|duties|expectations)|"
                      r"about\s+(?:the\s+|this\s+|your\s+)?(?:role|job|position|opportunity|profile|internship|candidate|you|work)|"
                      r"who\s+(?:you\s+are|we(?:'re|\s+are)\s+looking\s+for|should\s+apply|can\s+apply)|what\s+(?:you(?:'ll|\s+will)?\s+(?:do|need|bring|have)|we(?:'re|\s+are)\s+looking\s+for|we\s+(?:need|expect|look\s+for))|"
                      r"you\s+(?:will|should|must|are|have)|ideal\s+candidate|the\s+ideal|desired\s+candidate|we(?:'re|\s+are)\s+looking\s+for|looking\s+for)\b", re.I)
# a sentence in the company's own voice
COMPANY_VOICE = re.compile(_B + r"(?:(?:co-?)?founded\s+(?:by|in)|founding\s+team\s+(?:of|from|includes|comprises|has)|backed\s+by|funded\s+by|started\s+by|built\s+by|"
                           r"incubated|accelerated\s+by|came\s+together|set\s+out\s+to|alumni[\s-](?:led|founded|run|backed)|alumni\s+network|leadership\s+team\s+(?:of|from|includes|comprises|has|is)|"
                           r"our\s+(?:team|clients?|customers?|investors?|partners?|portfolio|mission|vision|platform|products?|company|story|journey|founders?)|"
                           r"team\s+(?:from|comprises|includes)|team\s+of\s+(?:ex-|alumni|iit|iim|former)|clients?\s+include|customers?\s+include|"
                           r"trusted\s+by|headquartered|portfolio\s+compan\w+)" + _E, re.I)
WE_DO = re.compile(r"(?:^|[,;:]\s+|\band\s+)(?:we|our\s+company)\s*(?:'re|'ve|are|were|have|had|build|built|help|offer|provide|work|believe|serve|make|operate|enable|aim|"
                   r"started|began|power|partner|speciali[sz]e|focus|deliver|create|run|bring|sell|manufacture|develop|design)\b(?!\s+(?:look\w*|seek\w*|hiring|searching|on\s+the\s+lookout))", re.I)
SUBJECT_IS = re.compile(r"^(?:(?:[A-Z][\w'&.+-]*|[a-z]+[A-Z][\w'&.+-]*|\d+[A-Za-z][\w'&.+-]*)(?:\s+|$)){1,5}(?:\([^)]{0,40}\)\s+)?"
                        r"(?:is|are|was|has|provides|offers|builds|helps|enables|delivers|operates|serves|speciali[sz]es|works|aims|empowers|makes|develops|runs|"
                        r"connects|partners|focuses|simplifies|sells|manufactures|designs|creates|powers|brings)\b")
GENERIC_SUBJECT = re.compile(r"^(?:this|the|it|education|qualifications?|degree|graduation|experience|candidates?|applicants?|you|he|she|they|we|there|role|position|"
                             r"job|requirements?|eligibility|skills?|location|salary|ctc|compensation|note|what|who|why|how|if|a|an|must|should|preferred|minimum|ideal)\b", re.I)
CAND_MARK = re.compile(_B + r"(?:you|your|candidates?|applicants?|required|requirements?|requires?|needs?|expects?|wants?|must|should|prefer\w*|qualifications?|eligib\w+|looking\s+for|seeking|"
                       r"mandatory|years?\s+of\s+experience|yrs)" + _E, re.I)

# ---- is this word a degree here?
MASTER_NOUN_PREV = re.compile(r"(?:scrum|web|quiz|grand|task|zen|chess|past|old|school|station|pay|post|ring|toast|head|band|data|revenue|sales|growth|excel|deal|style)[\s-]+$", re.I)
MASTERS_NEXT_OK = re.compile(r"^(?:['’]s?)?\s*(?:$|[,.;:)/(\]|&+-]|–|—|(?:degrees?|diploma|in|or|and|level|program(?:me)?s?|qualification|from|is|are|will|would|with|an?|holders?|"
                             r"candidates?|graduates?|preferred|required|equivalent|mandatory|desirable|optional|not|\(|only|must|should|completed|pursuing|plus)\b)", re.I)
MASTERS_PREV_OK = re.compile(r"(?:\b(?:or|hold|holds|holding|completed|pursuing|bachelor'?s|minimum|education|qualification)|[/:(])\s*$", re.I)
DEGREE_FIELD = re.compile(r"^\s+(?:business|science|arts|technology|engineering|management|commerce|computer|public|laws?|design|philosophy|"
                          r"economics|finance|social|education|statistics|data|applied|marketing|human|international|health|pharmacy|"
                          r"architecture|planning|studies|[A-Z]{2,5}\b)", re.I)
PGP_NOT = re.compile(r"^\s*(?:encrypt\w*|keys?|sign\w*|public|private|fingerprint|decrypt\w*|gpg)", re.I)
INST_COMPANY_AFTER = re.compile(r"^(?:[\s-]*[A-Z]{2,5})?[\s-]*(?:alumni|alum)[\s-](?:led|founded|run|backed)", re.I)
GRADUATION_BAD_PREV = re.compile(r"(?:\b(?:to|towards|until|till|upon|the|their|your|its|his|her|our|product|feature|pilot|customer|user|student)\s+)$", re.I)
GRADUATION_BAD_NEXT = re.compile(r"^\s+(?:of(?!\s+(?:any|a|an)\b)|ceremony|day|rate|rates|party|criteria|path|plan|process|stage|to\b|into\b)", re.I)
DEGREE_IN_BAD_PREV = re.compile(r"\b(?:high|higher|great|greater|large|larger|significant|considerable|certain|fair|good|strong|some|varying|extreme|deep|remarkable|"
                                r"exceptional|same|what|any|small|lesser|low|utmost|maximum)\s+$", re.I)

# ---- degree spellings beyond the rules terms (EDU-3 / EDU-5). rules.education.bachelors_patterns / masters_patterns replace them.
EXTRA_BACHELORS = [
    r"(?i:under-?grad(?:uate)?s?)(?!\s+(?:students?|courses?|program(?:me)?s?|admissions?|colleges?|studies|level))",
    # 'graduate' as a noun for the candidate: "graduate from", "Engineering graduate", "a graduate with"
    # ('fresh graduates', 'recent graduates', 'sharp graduates' say how junior the role is, not which degree: they are not read as a requirement)
    r"(?i:(?:(?:engineering|commerce|science|arts|law|management|business|economics|tech(?:nical)?|iit|nit|bits|iiit|srcc|du)\s+|\ban?\s+|\bbe\s+an?\s+)graduates?)"
    r"(?!\s+(?:trainee|engineer\s+trainee|program(?:me)?|school|students?|hiring|level\s+hiring|to\b|into\b))",
    r"(?<!\d\s)(?i:graduates?)(?=\s+(?:from|in|with|of\s+(?:any|an?)\b|degree)|\s*/)",
    r"B\.?S\.?(?=\s*/|\s+in\b|\s+degree|\s+or\b)", r"B\.?E\.?(?=\s*/|\s*,|\s+in\b|\s+or\b|\s*\()", r"B\.?A\.?(?=\s*/\s*B|\s+degree|\s+in\s+[A-Z])",
    r"(?i:(?:engineering|college|university|technical)\s+degree)", r"(?i:degree\s+from)", r"(?i:engineer(?:ing)?\s+from\s+(?:an?\s+|the\s+)?(?:top|tier|premier|reputed|leading|iit|nit|bits))",
]
EXTRA_MASTERS = [
    r"(?i:PG\s+(?:diploma|degree|program(?:me)?|qualification)|PGD(?![A-Za-z]))", r"(?i:post-?grad(?![A-Za-z]))",
    r"M\.?S\.?(?=\s*/|\s+in\s+(?!(?:office|excel|word|teams|project|dynamics|sql|access|power)\b)|\s+degree|\s+or\b(?!\s+(?:google|g-?suite)))",
    r"(?i:advanced\s+degree)", r"(?i:business\s+school|b-?school)(?=\s+(?:graduates?|grads?|background|alum\w*|degree))",
]

CONNECT_AND = re.compile(r"\+|&|" + _B + r"(?:and|with|plus|along\s+with|followed\s+by|as\s+well\s+as|coupled\s+with)" + _E, re.I)
CONNECT_OR = re.compile(r"/|,|" + _B + r"or" + _E, re.I)
CONNECT = re.compile(CONNECT_AND.pattern + "|" + CONNECT_OR.pattern, re.I)
ABBREV = re.compile(r"(?:\b(?:[A-Za-z]\.){1,4}|\b(?:e\.g|i\.e|etc|sr|jr|mr|mrs|ms|dr|no|yrs?|approx|min|max|vs|incl|inc|ltd|pvt|govt|dept|exp|B\.?Tech|M\.?Tech|B\.?Com|B\.?Sc|M\.?Sc)\.)$", re.I)

# ---- Naukri's education block: "UG: Any Graduate PG: Any Postgraduate Doctorate: Doctorate Not Required"
NAUKRI_FIELD = re.compile(r"(?<![A-Za-z])(UG|PG|Doctorate)\s*:\s*(.*?)(?=(?<![A-Za-z])(?:UG|PG|Doctorate)\s*:|\n|$)", re.S)
NAUKRI_NONE = re.compile(r"not\s+required|not\s+applicable|^\s*(?:none|na|n/a|-)?\s*$", re.I)
NAUKRI_ANY = re.compile(r"^\s*any\s+(?:graduate|post\s*-?\s*graduate|doctorate|ph\.?d)\b", re.I)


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


def _compile(terms, extra=()):
    terms = sorted(set(t for t in terms if t), key=len, reverse=True)      # longest first: 'post-graduation' before 'graduation'
    parts = ["(?:%s)" % term_rx(t) for t in terms] + ["(?:%s%s%s)" % (_B, p, _E) for p in extra]
    return re.compile("|".join(parts)) if parts else None


def _clean(text):
    t = (text or "").replace("\r", "\n").replace("’", "'").replace("‘", "'").replace("`", "'").replace("\u00a0", " ")
    return t


def sentences(text):
    """JD text -> sentences / bullet lines."""
    t = _clean(text)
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


# ---------------------------------------------------------------- is the match a degree?
def _valid_master(sent, m):
    word = re.sub(r"[^a-z]", "", m.group().lower())
    before, after = sent[:m.start()], sent[m.end():]
    if word in ("masters", "master"):
        if MASTER_NOUN_PREV.search(before):                       # Scrum Masters, Revenue Masters
            return False
        # 'Masters India', 'Masters' Union', 'masters the art': a degree only when what surrounds it reads like one
        return bool(MASTERS_NEXT_OK.match(after) or MASTERS_PREV_OK.search(before))
    if word == "masterof":
        return bool(DEGREE_FIELD.search(after))                   # 'Master of Business Administration', not 'master of spreadsheets'
    if word in ("pgp", "pgps"):
        return not PGP_NOT.match(after)                           # PGP encryption
    if word in ("iim", "iims", "isb", "xlri") and INST_COMPANY_AFTER.match(after):
        return False                                              # 'IIT-IIM alumni-led'
    return True


def _valid_bachelor(sent, m):
    word = m.group().lower()
    before, after = sent[:m.start()], sent[m.end():]
    if word == "graduation":
        return not (GRADUATION_BAD_PREV.search(before) or GRADUATION_BAD_NEXT.match(after))     # 'graduation of features', 'pilots to graduation'
    if re.fullmatch(r"degree\s+in", word):
        return not DEGREE_IN_BAD_PREV.search(before)              # 'a high degree in ownership'
    if re.fullmatch(r"graduates?", word) and re.search(r"(?:\bto|\bwill|\bcan|\bwould|\bcould|\bthen|\bthey|\bwho|\bstudents)\s+$", before, re.I):
        return False                                              # verb: 'to graduate', 'will graduate'
    return True


def _negated(sent, start, end):
    """'MBA not required', 'No MBA needed', 'we do not need an MBA': the degree is named only to say it is not asked."""
    return bool(NEG_AFTER.match(sent[end:]) or NEG_BEFORE.search(sent[:start]))


def _about_others(sent, start, end, has_cue):
    """True when the degree in sent[start:end] is not being asked of the candidate."""
    before, after = sent[:start], sent[end:]
    if OTHERS_AFTER.search(after) and not CANDIDATE.search(sent):      # 'MBA admissions', 'MBA hiring programme': a thing, whatever else the sentence says
        return True
    if VERB_BEFORE.search(before) and not CANDIDATE.search(sent):      # 'managing MBA graduates is a plus', 'sell our MBA courses'
        return True
    if HIRE_BEFORE.search(before) and not WE_WANT.search(sent) and not CANDIDATE.search(sent):     # 'own campus hiring across IIMs'
        return True
    if has_cue:
        return False
    if PEOPLE_AFTER.search(after) and not CANDIDATE.search(sent):      # 'MBA students' with no 'preferred / can apply' around it
        return True
    return False


def _company_voice(sent, valid_terms, company=None):
    """Is this sentence the company describing itself (blurb, clients, team), rather than asking something of the candidate?"""
    if COMPANY_VOICE.search(sent) or WE_DO.search(sent):
        return True
    first = (company or "").split()[0].lower() if (company or "").split() else ""
    if len(first) >= 3 and re.match(re.escape(first) + r"(?![a-z0-9])", sent.lower()):       # the sentence starts with the employer's own name
        return True
    m = SUBJECT_IS.match(sent)
    if m and not GENERIC_SUBJECT.match(sent):
        subject_end = m.end()
        if not any(a < subject_end for a, _ in valid_terms):           # 'MBA is a must' is not a company sentence; 'Masters India is a ...' is
            return True
    return False


def _cues(text):
    """-> (preference cue positions, requirement cue positions) in text."""
    pref = [m.start() for m in PREF.finditer(text)]
    spans = [(m.start(), m.end()) for m in PREF.finditer(text)]
    req = [m.start() for m in REQ.finditer(text)
           if not NOT_BEFORE_CUE.search(text[:m.start()]) and not any(a <= m.start() < b for a, b in spans)]
    return pref, req


def _clauses(sent):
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


# ---------------------------------------------------------------- Naukri's form block
def naukri_block(text, m_rx):
    """-> (text without the block, verdict, evidence). verdict: 'masters' when the PG field names a specific master's-level degree,
    'bachelors' when the UG field names a specific degree and the PG field says none is required, else None (a form default: says nothing)."""
    fields = {}
    for m in NAUKRI_FIELD.finditer(text):
        fields.setdefault(m.group(1).upper() if m.group(1).lower() != "doctorate" else "DOC", re.sub(r"\s+", " ", m.group(2)).strip(" ,;."))
    if "UG" not in fields and "PG" not in fields:
        return text, None, ""
    if not ("UG" in fields and "PG" in fields) and not any(NAUKRI_NONE.search(v) or NAUKRI_ANY.match(v) for v in fields.values()):
        return text, None, ""                                      # a lone 'PG: ...' in running prose is not the Naukri form
    rest = NAUKRI_FIELD.sub(" \n", text)
    evidence = " ".join(f"{k if k != 'DOC' else 'Doctorate'}: {v}" for k, v in fields.items())
    ug, pg = fields.get("UG", ""), fields.get("PG", "")
    pg_specific = bool(pg) and not NAUKRI_NONE.search(pg) and not NAUKRI_ANY.match(pg)
    ug_specific = bool(ug) and not NAUKRI_NONE.search(ug) and not NAUKRI_ANY.match(ug)
    if pg_specific and m_rx and any(_valid_master(pg, m) for m in m_rx.finditer(pg)):
        return rest, "masters", evidence
    if ug_specific and pg and NAUKRI_NONE.search(pg):
        return rest, "bachelors", evidence
    return rest, None, evidence


# ---------------------------------------------------------------- the check
def assess(description, complete, rules, company=None):
    """company (optional): the employer's name, used only to recognise sentences that describe the company."""
    ed = rules["education"]
    m_rx = _compile(ed["masters_terms"], ed.get("masters_patterns", EXTRA_MASTERS))
    b_rx = _compile(ed["bachelors_terms"], ed.get("bachelors_patterns", EXTRA_BACHELORS))
    text, form, form_evidence = naukri_block(_clean(description), m_rx)
    brand = re.split(r"\s+[-–—|(]|\s+(?:pvt|private|ltd|limited|inc|llp|technologies|labs)\b", (company or "").strip(), flags=re.I)[0].strip() or None
    found = []            # (rank, order, outcome, sentence)
    bachelor_sentence = None
    in_company = False
    for n, sent in enumerate(sentences(text)):
        # which part of the posting is this?
        if ROLE_HDR.match(sent):
            in_company = False
        elif COMPANY_HDR.match(sent):
            in_company = True
        ms = [m for m in (m_rx.finditer(sent) if m_rx else []) if _valid_master(sent, m)]
        mask_spans = []
        for m in ms:
            tail = re.match(r"(?:\s+(?:or\s+equivalent|level))?(?:\s+(?:degree|diploma|qualification|programme|program))?(?:\s+in\b)?", sent[m.end():])
            mask_spans.append((m.start(), m.end() + (tail.end() if tail else 0)))
        masked = _mask(sent, mask_spans)
        bs = [b for b in (b_rx.finditer(masked) if b_rx else []) if _valid_bachelor(masked, b)
              and not re.search(r"#\s*$", masked[:b.start()])                                  # 'IIM graduates' is the master's candidate, not an alternative
              and not re.match(r"\s+from\s+(?:an?\s+|the\s+)?#", masked[b.end():])]              # 'graduates from IIM'
        if not ms and not bs:
            continue
        valid_spans = [(m.start(), m.end()) for m in ms] + [(b.start(), b.end()) for b in bs]
        if in_company and not ROLE_HDR.match(sent):
            if not CAND_MARK.search(sent):
                continue                                               # still inside 'About us'
            in_company = False                                         # the text has moved on to the candidate without a header
        elif _company_voice(sent, valid_spans, brand) and not CAND_MARK.search(sent):
            continue
        pref_all, req_all = _cues(sent)
        has_cue = bool(pref_all or req_all)
        ms = [m for m in ms if not _about_others(sent, m.start(), m.end(), has_cue)]
        b_spans = [(b.start(), b.end()) for b in bs if not _about_others(sent, b.start(), b.end(), has_cue) and not _negated(sent, b.start(), b.end())]
        b_pos = [a for a, _ in b_spans]
        m_pos = [m.start() for m in ms]
        for m in ms:
            negated = _negated(sent, m.start(), m.end())
            strength = _strength(sent, m.start(), m_pos, b_pos)
            if negated:
                if strength == "preferred":                            # 'an MBA is a plus but not required'
                    found.append((1, n, "masters_preferred", sent))
                continue                                               # 'MBA not required': named only to say it is not asked
            link = None
            near = [sp for sp in b_spans if abs(sp[0] - m.start()) <= 300]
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
    if form == "masters":
        return _result("masters_required", form_evidence)               # the recruiter picked a specific master's degree in Naukri's form
    if not complete:
        return _result("not_checked")           # a partial JD with no master's term proves nothing
    if bachelor_sentence:
        return _result("bachelors_only", bachelor_sentence)
    if form == "bachelors":
        return _result("bachelors_only", form_evidence)                  # a specific UG degree chosen and 'PG not required'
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

"""Sector tagging for startups (AI / SaaS / Fintech ...) from whatever text we have about the company:
LinkedIn industry, Wellfound/YC one-liner, YC industry tags. Keyword rules, first specific match wins; "AI" is an extra tag
because most new startups are both (e.g. an AI-native Fintech)."""
import re

SECTORS = [  # (sector, regex) - most specific first
    ("Fintech", r"fintech|payment|lending|\bloans?\b|credit|insurance|insurtech|neo-?bank|wealth|trading|invest(ment|ing)|banking|\bupi\b|financial services|\bnbfc\b|mutual fund|remittance|accounting software"),
    ("Healthtech", r"health|medical|pharma|biotech|diagnostic|wellness|fitness|clinic|\bhospitals?\b|therapeutic|mental"),
    ("Edtech", r"edtech|education|e-?learning|upskill|learning platform|tutoring|university|school|coaching"),
    ("Web3 / Crypto", r"web3|blockchain|crypto|\bdefi\b|\bnft\b|token"),
    ("Climate / Energy / Agri", r"climate|energy|solar|sustainab|clean ?tech|\bev\b|electric vehicle|battery|agri|farm|carbon|renewable"),
    ("Logistics / Mobility", r"logistic|supply chain|mobility|transport|delivery|fleet|freight|warehouse|shipping|automotive|ride"),
    ("Gaming / Media", r"gaming|\bgames?\b|media|entertainment|creator|music|video streaming|sports|content platform|fantasy"),
    ("Proptech / Real estate", r"real estate|proptech|construction|housing|rental"),
    ("Travel / Hospitality", r"travel|hospitality|hotel|tourism|airline|restaurant"),
    ("Hardware / DeepTech", r"hardware|robotic|semiconductor|\biot\b|drone|space tech|manufactur|deep ?tech|electronics"),
    ("E-commerce / D2C", r"d2c|direct[- ]to[- ]consumer|e-?commerce|retail|consumer|fashion|beauty|apparel|grocery|quick commerce|marketplace|food and beverage|jewel|lifestyle|furniture"),
    ("SaaS / B2B software", r"saas|b2b|software|enterprise|\bapi\b|cloud|developer tools|devops|\bcrm\b|\berp\b|analytics|it services|information technology|technology, information|platform|automation|cyber|security"),
]
AI = re.compile(r"\bai\b|artificial intelligence|machine learning|\bml\b|\bllm|genai|generative|agentic|computer vision|\bnlp\b|chatbot|voice ai|\bai-", re.I)
OTHER = "Other / unclassified"


def classify(*texts):
    """-> list of sectors, primary first; 'AI' appended when the text says so."""
    t = " ".join(x for x in texts if x)
    if not t.strip():
        return [OTHER]
    out = []
    for name, rx in SECTORS:
        if re.search(rx, t, re.I):
            out.append(name)
            break
    if AI.search(t):
        out.append("AI")
    return out or [OTHER]

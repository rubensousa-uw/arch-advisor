"""Pre-execution task labels. Inputs never leave the process."""
import os
import re

DIFFICULTIES = ("simple", "standard", "complex", "unknown")

# Never derive database identifiers from free-form text.
CATEGORIES = (
    ("second-opinion", "review", r"segunda opini[aã]o|second opinion|review|rev[êe]|revis[aã]o"),
    ("verification", "tests", r"testa|testar|verify|verifica|run (?:the )?tests|valida|check"),
    ("complex", "design", r"architecture|arquite[ct]t?ura|design|refactor|refatora|investiga|debug|diagnostica"),
    ("routine", "implementation", r"fix|corrige|implementa|implement|adiciona|add|altera|update|atualiza|cria|create"),
    ("session", "analysis", r"an[aá]lise|analisa|analy[sz]e|explain|explica|compara|compare"),
)
RESULTS = {"funcionou": "accepted", "resolvido": "accepted", "it worked": "accepted",
           "accepted": "accepted", "✅": "accepted", "não funcionou": "rejected",
           "não resolveu": "rejected", "didn't work": "rejected", "rejected": "rejected", "❌": "rejected"}


def classify(prompt):
    text = re.sub(r"^(?:(?:por favor|please|faz|uma?|podes|can you)\s+)+", "", prompt)
    suffix = next(("-" + tag for tag in ("python", "typescript", "javascript", "sql", "rust", "swift")
                   if re.search(r"\b" + tag + r"\b", text)), "")
    for role, name, pattern in CATEGORIES:
        if re.match(r"(?:" + pattern + r")\b", text):
            return role, "direct-" + name + suffix
    return "session", "direct-general" + suffix


def difficulty(prompt, role):
    """Use only cues available before the task. Do not learn difficulty from latency."""
    explicit = os.getenv("ARCH_ADVISOR_DIFFICULTY")
    if explicit in DIFFICULTIES:
        return explicit
    if role == "complex" or re.search(
            r"\b(deadlock|race condition|concurrency|concorrência|arquitetura|architecture|"
            r"migraç[ãõ]o|migration|distributed|distribuíd[oa]|redesign|refactor|refatora)\b", prompt):
        return "complex"
    if re.search(r"\b(gralha|typo|ortografia|spelling|rename|renomeia|formata|formatting|whitespace)\b", prompt):
        return "simple"
    if role != "session" or classify(prompt)[1].startswith("direct-analysis"):
        return "standard"
    return "unknown"


def correction(prompt):
    return bool(re.match(r"^(?:tenta (?:outra vez|de novo|novamente)|try again|"
                         r"(?:isso |isto )?ainda não funciona|still (?:broken|fails)|"
                         r"não funcionou[,;.]|that didn.t work[,;.])(?=\s|$|[.!?])", prompt))

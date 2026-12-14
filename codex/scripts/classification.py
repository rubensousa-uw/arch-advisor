"""Bounded PT/EN task labels. Inputs never leave the process."""
import os
import re
import unicodedata

DIFFICULTIES = ("simple", "standard", "complex", "unknown")

# Prefer the first action over later incidental references (e.g. "fix the tests").
CATEGORIES = (
    ("routine", "version-control", r"commit|push|git (?:commit|push|merge|rebase)|(?:publica[r]?|publish) (?:no |on |to )?github"),
    ("second-opinion", "review", r"segunda opiniao|second opinion|review|reve|rever|revisao|revisa[r]?|audita[r]?|audit|code review"),
    ("verification", "tests", r"testa[r]?|verify|verifica[r]?|valida[r]?|validate|check|"
                              r"(?:run|rerun|execute|corre[r]?|executa[r]?) (?:the |os |a )?(?:tests?|testes?|suite|pytest|unittest)"),
    ("complex", "design", r"architecture|arquitect?ura|arquitetura|design|refactor(?:ing)?|refatora[r]?|"
                          r"investiga[r]?|investigate|debug|diagnostica[r]?|diagnose|redesign|migrar?"),
    ("routine", "implementation", r"fix|corrige|corrigir|repair|resolve[r]?|implementa[r]?|implement|adiciona[r]?|"
                                  r"add|altera[r]?|change|update|atualiza[r]?|cria[r]?|create|build|write|escreve[r]?|"
                                  r"rename|renomeia|renomear|remove[r]?|replace|instala[r]?|install"),
    ("session", "analysis", r"analise|analisa[r]?|analy[sz]e|explain|explica[r]?|compara[r]?|compare|"
                            r"pesquisa[r]?|research|find|encontra[r]?|summari[sz]e|resume|resumir|identify|identifica[r]?"),
)
RESULTS = {"funcionou": "accepted", "resolvido": "accepted", "it worked": "accepted",
           "accepted": "accepted", "✅": "accepted", "não funcionou": "rejected",
           "não resolveu": "rejected", "didn't work": "rejected", "rejected": "rejected", "❌": "rejected"}


def normalized(prompt):
    return "".join(c for c in unicodedata.normalize("NFD", prompt[:2048].casefold())
                   if not unicodedata.combining(c))


def classify(prompt):
    text = normalized(prompt)
    suffix = next(("-" + tag for tag in ("python", "typescript", "javascript", "sql", "rust", "swift")
                   if re.search(r"\b" + tag + r"\b", text)), "")
    if re.match(r"^(?:why|how|where|what|which|when|porque|por que|como|onde|qual|quais|o que|quando)\b", text.strip()):
        return "session", "direct-analysis" + suffix
    matches = []
    for role, name, pattern in CATEGORIES:
        match = re.search(r"\b(?:" + pattern + r")\b", text)
        if match and not re.search(r"\b(?:nao|never|not|don't)\s+$", text[:match.start()]):
            matches.append((match.start(), role, name))
    if matches:
        _, role, name = min(matches)
        return role, "direct-" + name + suffix
    if re.search(r"\b(?:why|how|where|what|which|when|porque|por que|como|onde|qual|quais|"
                 r"quanto|quantos|o que|que|quando|sera que|is there|are there)\b", text):
        return "session", "direct-analysis" + suffix
    return "session", "direct-general" + suffix


def difficulty(prompt, role):
    """Use pre-execution cues, never latency, test failures or retry counts."""
    explicit = os.getenv("ARCH_ADVISOR_DIFFICULTY")
    if explicit in DIFFICULTIES:
        return explicit
    text = normalized(prompt)
    if role == "complex" or re.search(
            r"\b(deadlock|race condition|concurrency|concorrencia|arquitectura|arquitetura|architecture|"
            r"migracao|migration|distributed|distribuid[oa]|redesign|refactor(?:ing)?|refatora[r]?|"
            r"multi[- ]service|multiple services|varios servicos|cross[- ]project|varios projetos)\b", text):
        return "complex"
    if re.search(r"\b(gralha|typo|ortografia|spelling|rename|renomeia|renomear|formata|formatting|whitespace)\b", text):
        return "simple"
    if role != "session" or classify(text)[1].startswith("direct-analysis"):
        return "standard"
    return "unknown"


def refine(role, context, level, signals):
    """Only disambiguate generic requests. Keep specific intent and explicit difficulty."""
    if context.startswith("direct-general"):
        for key, new_role, name in (("edits", "routine", "implementation"),
                                    ("reviews", "second-opinion", "review"),
                                    ("tests", "verification", "tests"),
                                    ("reads", "session", "analysis")):
            if signals[key]:
                role, context = new_role, context.replace("general", name, 1)
                if level == "unknown" and os.getenv("ARCH_ADVISOR_DIFFICULTY") not in DIFFICULTIES:
                    level = "standard"
                return role, context, level, key
        return role, context, level, "ambiguous"
    return role, context, level, "prompt"


def correction(prompt):
    return bool(re.match(r"^(?:(?:please|por favor)[, ]+)?(?:tenta (?:outra vez|de novo|novamente)|"
                         r"try again|retry|(?:isso |isto )?ainda (?:nao funciona|falha|esta errado)|"
                         r"continua a (?:falhar|dar erro)|(?:it )?still (?:broken|fails|doesn't work)|"
                         r"nao funcionou|nao resolveu|(?:that |it )?didn.t work)(?=\s|$|[,;.!?])", normalized(prompt)))

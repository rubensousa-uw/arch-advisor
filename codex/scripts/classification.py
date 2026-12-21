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
                              r"(?:run|rerun|execute|corre[r]?|executa[r]?) (?:the |os |a )?"
                              r"(?:(?:python|typescript|javascript|sql|rust|swift) )?(?:tests?|testes?|suite|pytest|unittest)"),
    ("complex", "design", r"architecture|arquitect?ura|arquitetura|design|refactor(?:ing)?|refatora[r]?|"
                          r"investiga[r]?|investigate|debug|diagnostica[r]?|diagnose|redesign|migrar?"),
    ("routine", "implementation", r"fix|corrige|corrigir|repair|resolve[r]?|implementa[r]?|implement|adiciona[r]?|"
                                  r"add|altera[r]?|change|update|atualiza[r]?|cria[r]?|create|build|write|escreve[r]?|"
                                  r"rename|renomeia|renomear|remove[r]?|replace|instala[r]?|install"),
    ("session", "analysis", r"analise|analisa[r]?|analy[sz]e|explain|explica[r]?|compara[r]?|compare|"
                            r"pesquisa[r]?|research|find|encontra[r]?|summari[sz]e|resume|resumir|identify|identifica[r]?"),
)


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


RETRY = re.compile(
    r"^(?:(?:please|por favor)[, ]+)?(?:tenta (?:outra vez|de novo|novamente)|"
    r"try again|retry|corrige de novo|(?:redo (?:it|that)|refaz (?:isso|isto)|"
    r"(?:fix|correct) (?:it|that|this)|(?:corrige|corrigir) (?:isso|isto))(?=[.!?]*$))\b")
VERDICT = re.compile(
    r"^(?P<positive>(?:(?:agora|ja) )?(?:funcionou|funciona|(?:esta |ficou )?resolvido|esta a funcionar|deu certo)|"
    r"(?:(?:it|that|this) )?(?:worked|works(?: now)?|is fixed)|that fixed it|it's fixed|accepted|✅)|"
    r"^(?P<negative>(?:(?:isso|isto) )?(?:ainda )?(?:nao (?:funcionou|funciona|resolveu)|"
    r"continua a (?:falhar|dar erro)|esta errado)|ainda falha|"
    r"(?:(?:that|it|this) )?(?:did(?:n't| not) work|doesn't work|still (?:fails|doesn't work|broken|not working)|is still broken)|"
    r"rejected|❌)")
SEPARATOR = r"(?:[ \t]*[!.,;\n]+\s*|$)"


def followup(prompt):
    """Split only an explicit opening verdict and a distinct action. Never infer from thanks."""
    text = normalized(prompt).strip().replace("’", "'")
    if RETRY.match(text):
        return None, text, not text.endswith("?")
    match = VERDICT.match(text)
    if not match or len(prompt) > 2048:
        return None, text, False
    rest = text[match.end():]
    split = re.match(SEPARATOR, rest)
    if not split:
        if match["negative"] and rest.startswith(" ") and "?" not in rest:
            return None, text, True
        return None, text, False
    action = re.sub(r"^(?:muito obrigad[oa]|obrigad[oa]|thanks|thank you)" + SEPARATOR, "", rest[split.end():])
    outcome = "accepted" if match["positive"] else "rejected"
    if not action:
        return outcome, "", False
    action = re.sub(r"^(?:agora|now|next|a seguir)[, ]+", "", action)
    request = re.sub(r"^(?:please|por favor|can you|could you|podes|faz)[, ]+", "", action)
    retry = RETRY.match(request)
    if outcome == "rejected" and (retry or re.match(
            r"^(?:corrige|corrigir|investiga|resolve|fix|correct|investigate|debug|repair)\b", request)):
        return outcome, action, True
    if not retry and any(re.match(r"^(?:" + pattern + r")\b", request) for _, _, pattern in CATEGORIES):
        return outcome, action, False
    return None, text, False

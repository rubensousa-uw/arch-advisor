"""Suggest where a prompt should run, by kind of task. Local keywords only: no model call, nothing stored.

The hint is added after the prompt, so it never invalidates the session's cached context.
It stays silent for work that belongs in the current session and when the task is unclear.
"""
from contextlib import contextmanager
import os
from pathlib import Path
import re
import shlex

import autoselect
import limits
from classification import classify, difficulty, followup, normalized

SUBSCRIPTIONS = re.compile(r"(?=.*\b(?:claude|anthropic|codex|chatgpt|openai|opencode)\b)(?=.*\b(?:subscri\w+|assinaturas?)\b)"
                           r"(?=.*\b(?:tenho(?! (?:de|que)\b)|temos(?! (?:de|que)\b)|pago|cancelei|assinei|subscrevi|deixei de|"
                           r"i have(?! to\b)|i pay|i cancel\w*|i subscribe\w*|i got|my)\b)", re.S)
CLIENT = r"(?:o |a |the )?(?:claude|anthropic|codex|chatgpt|openai|opencode)\b"
SUBSCRIPTION_LIST = re.compile(rf"\b(?:tenho|i(?: only)? have) (?:so |apenas |only )?{CLIENT}(?: \w+){{0,2}}(?:,| e| and| \+| mais) {CLIENT}")
SECURITY = re.compile(r"\b(?:seguranca|security|vulnerab\w*|xss|csrf|ssrf|sql injection|autenticacao|authentication|"
                      r"autorizacao|authorization|encryption|encriptacao|criptografia)\b")
HARD = re.compile(r"\b(?:refactor(?:ing)?|refatora[r]?|debug|diagnostica[r]?|diagnose|investiga[r]?|investigate|migra[r]?|"
                  r"migracao|migration|deadlock|race condition|concurrency|concorrencia)\b")
TESTS = re.compile(r"\b(?:tests?|testes?|testa[r]?|suite|pytest|unittest|lint)\b")
DOCUMENT = re.compile(r"\b(?:escreve[r]?|cria[r]?|redige|redigir|prepara[r]?|faz|write|draft|prepare|create)\b.{0,40}?"
                      r"\b(?:proposta|proposal|estrategia|strategy|memo|artigo|article|newsletter|comunicado|"
                      r"business case|pitch|documento)\b")
# In a repository these words mean code, even next to "strategy" or "article".
CODE = re.compile(r"\b(?:code|codigo|class|classe|interface|pattern|padrao|function|funcao|method|metodo|module|modulo|"
                  r"component|componente|endpoint|schema|script|hook|page|pagina|form|formulario|button|botao|route|rota)\b")
# Outside a repository, only an explicit piece of work gets a hint. Plain questions stay silent.
WORK = re.compile(r"\b(?:escreve[r]?|cria[r]?|redige|redigir|prepara[r]?|faz|rever|reve|revisa[r]?|analisa[r]?|calcula[r]?|"
                  r"pesquisa[r]?|compara[r]?|resume|resumir|planeia|planear|write|draft|prepare|create|review|analy[sz]e|"
                  r"calculate|research|compare|summari[sz]e|plan|traduz(?:ir)?|translate|extrai[r]?|extract|negoceia[r]?|negociar|"
                  r"negotiate|avalia[r]?|evaluate|assess)\b")
QUESTION = re.compile(r"(?:why|how|where|what|which|when|porque|por que|como|onde|qual|quais|quanto|quantos|o que|quando)\b")
ANALYSIS = re.compile(r"\b(?:analisa[r]?|pesquisa[r]?|compara[r]?|resume|resumir|analy[sz]e|research|compare|summari[sz]e|"
                      r"avalia[r]?|evaluate|assess)\b")
# Verbs that rarely mean code, for folders that keep documents under version control.
DESK = re.compile(ANALYSIS.pattern + r"|\b(?:prepara[r]?|redige|redigir|prepare|draft|traduz(?:ir)?|translate|negoceia[r]?|negociar|negotiate)\b")
BUILD = re.compile(r"\b(?:app|site|website|api|dashboard|bug|git|deploy|plugin|teste?s?|parser|pr|diff|branch|commit|service|"
                   r"servico|query|table|tabela|column|coluna|import|export|logic|logica|refactor)\b")
# First match wins, so the narrower subjects come first.
SUBJECTS = (
    ("legal", r"contratos?|contracts?|juridic[oa]s?|legal|clausulas?|clauses?|nda|rgpd|gdpr|termos e condicoes|"
              r"terms of service|litigios?|legislacao"),
    ("finance", r"orcamentos?|budgets?|faturas?|facturas?|invoices?|contabilidade|accounting|iva|irs|irc|vat|tax(?:es)?|"
                r"impostos?|cash ?flow|tesouraria|balancetes?|financas|financeir[oa]s?|financial|finance|valuation|cap table"),
    ("healthcare", r"medic[oa]s?|medical|medicamentos?|medicina|medicine|clinic[oa]s?|clinical|saude|health(?:care)?|"
                   r"sintomas?|symptoms?|pacientes?|patients?"),
    ("engineering", r"engenharia (?:civil|mecanica|estrutural|eletrica|electrica|electrotecnica)|"
                    r"(?:civil|mechanical|structural|electrical) engineering|termodinamica|thermodynamics|hidraulic[oa]s?"),
    ("economics", r"macroeconomi[ac]s?|economics|inflacao|inflation|pib|gdp|politica monetaria|monetary policy|"
                  r"elasticidade|analise economica|economic analysis"),
    ("documents", r"propostas?|proposals?|estrategias?|strateg(?:y|ies)|memos?|artigos?|articles?|newsletters?|comunicados?|"
                  r"business case|pitch|documentos?|relatorios?|reports?|apresentac(?:ao|oes)|presentations?|emails?"),
)
# Difficulty of work without code. Hard subjects win: a wrong "simple" costs quality, a wrong "complex" only a little money.
# "Short" or "simple" must describe the thing to make, not its subject ("a small company", "short-term").
SMALL = r"(?:simples|simple|rapid[oa]s?|quick|curt[oa]s?|short|breves?|brief|basic[oa]?s?)"
PIECE = (r"(?:resumos?|notas?|memos?|emails?|mensage(?:m|ns)|textos?|listas?|tabelas?|cartas?|artigos?|propostas?|orcamentos?|"
         r"relatorios?|documentos?|comunicados?|analises?|comparac(?:ao|oes)|revis(?:ao|oes)|planos?|traduc(?:ao|oes)|tarefas?|"
         r"coisas?|summar(?:y|ies)|notes?|messages?|texts?|lists?|letters?|articles?|proposals?|budgets?|reports?|documents?|"
         r"analys[ie]s|comparisons?|reviews?|plans?|translations?|tasks?|overviews?|answers?|respostas?)")
EASY = re.compile(rf"\b(?:{PIECE}(?: (?:muito|bem|mais))? {SMALL}(?! prazo)|{SMALL} (?!term\b|ratio\b|prazo\b)(?:[\w-]+ )?{PIECE})\b")
DEEP = re.compile(r"\b(?:complex[oa]?s?|complicad[oa]s?|detalhad[oa]s?|detailed|aprofundad[oa]s?|exaustiv[oa]s?|in-depth|thorough|"
                  r"comprehensive|negocia\w*|negoceia\w*|negotiat\w*|riscos?|risks?|litigios?|litigation|due diligence|fus(?:ao|oes)|"
                  r"mergers?|aquisic(?:ao|oes)|acquisitions?|reestruturac(?:ao|oes)|restructuring|auditorias?|audit|"
                  r"modelos? financeiros?|financial models?|plano de negocios?|business (?:plan|case)|valuation|cenarios?|"
                  r"scenarios?|plurianua(?:l|is)|multi-?year|estrateg\w+|strateg\w+|parecer|legal opinion|compliance|"
                  r"precos de transferencia|transfer pricing|previs(?:ao|oes)|forecasts?|ensaios? clinicos?|clinical trials?|"
                  r"arquitec?tura|architecture|migrac(?:ao|oes)|migrations?)\b")
LIGHT = re.compile(r"\b(?:resume|resumir|summari[sz]e|traduz(?:ir)?|translate|emails?|comunicados?|lembretes?|extrai[r]?|extract)\b")
# A simple change is worth a lane only when it is repeated in many places.
WIDE = re.compile(r"\b(?:(?:todos|todas) (?:os|as)|em todo|all (?:the )?(?:files|usages|occurrences|modules|places)|everywhere|"
                  r"across|whole (?:repo|project|codebase))\b")
PASTED = re.compile(r"<pasted_content\b.*?(?:</pasted_content[^>]*>|$)", re.S)


def subject(text, default):
    return next((name for name, words in SUBJECTS if re.search(rf"\b(?:{words})\b", text)), default)


def depth(prompt, writing=False):
    """Security makes a review complex. A security change already has its own, stronger place, so it needs another sign."""
    explicit = os.getenv("ARCH_ADVISOR_DIFFICULTY")
    if explicit in autoselect.LEVELS:
        return explicit
    text = normalized(prompt)
    return ("complex" if DEEP.search(text) or HARD.search(text) or not writing and SECURITY.search(text)
            else "simple" if EASY.search(text) or LIGHT.search(text) else "standard")


def kind(prompt, repository):
    """Return a task that has a better place than the current session, or None."""
    text = normalized(prompt)
    role, context = classify(prompt)
    name = context.removeprefix("direct-")
    if name.startswith("version-control") or name.startswith("analysis") and QUESTION.match(text):
        return None
    if not repository:
        if CODE.search(text) or BUILD.search(text) or not WORK.search(text):
            return None
        return subject(text, "analysis" if ANALYSIS.search(text) else None)
    if DOCUMENT.search(text) and not CODE.search(text):
        return subject(text, "documents")
    if DESK.search(text) and not CODE.search(text) and not BUILD.search(text):
        found = subject(text, None)
        if found and found != "documents":
            return found
    if name.startswith(("general", "analysis")):
        return None
    if name.startswith("review"):
        return "review"
    if name.startswith("tests"):
        return "tests" if TESTS.search(text) else None
    if difficulty(prompt, role) == "simple":
        return "repeated" if WIDE.search(text) else None
    if SECURITY.search(text):
        return "escalation"
    if HARD.search(text):
        return "complex"
    if name.startswith("design"):
        return None
    return "routine"


def lane(host, workspace, role, level="standard"):
    """Name a lane with the settings it will really use, including saved overrides."""
    if (role, level) in autoselect.VARIANTS:
        with difficulty_of(level):
            return lane(host, workspace, role) + (f", with `DIFFICULTY: {level}`" if host == "claude" else f", with `--difficulty {level}`")
    if role == "second-opinion":
        where = "the arch-advisor:second-opinion agent" if host == "claude" else "`advisor.py opinion`"
    else:
        where = f"the arch-advisor:implementer-{role} agent" if host == "claude" else f"`advisor.py run {role}`"
    try:
        context = os.getenv("ARCH_ADVISOR_TASK_CLASS", "general")
        if host == "codex":
            import advisor
            provider, model, effort, _ = advisor.selection(advisor.effective(workspace, context)[0], role)
        else:
            import claude_config
            key = "2nd-advisor" if role == "second-opinion" else role
            entry = claude_config.effective(claude_config.config_path(workspace), key, workspace, context)["lanes"][key]
            provider, model, effort = "codex", entry["model"], entry["default_effort"]
        import fallback
        blocked = limits.active()
        automatic = (advisor.selection(advisor.effective(workspace, context, resolve=False)[0], role)[1] == autoselect.AUTO
                     if host == "codex" else entry.get("_automatic", False))
        key = "second-opinion-claude" if role == "second-opinion" and provider == "claude" else role
        choices = fallback.plan(key, workspace, fallback.Choice(provider, model, effort), automatic, blocked)
        if provider in blocked or provider not in (autoselect.subscriptions() or (provider,)):
            why = f"{provider} is exhausted until {limits.local_time(blocked[provider])}" if provider in blocked else f"no {provider} subscription"
            if choices:
                choice = choices[0]
                return f"{where} ({why}; {choice.provider} {choice.model or 'default model'}, effort {choice.effort or 'inherited'})"
            return f"{where} ({why}; no available lane)"
        if choices:
            # An automatic lane may start on another subscription.
            provider, model, effort = choices[0].provider, choices[0].model, choices[0].effort
        return f"{where} ({model or 'client default model'}, effort {effort or 'inherited'})"
    except (OSError, ValueError, KeyError, TypeError):
        return where


@contextmanager
def difficulty_of(level):
    before = os.environ.get("ARCH_ADVISOR_DIFFICULTY")
    os.environ["ARCH_ADVISOR_DIFFICULTY"] = level
    try:
        yield
    finally:
        os.environ.pop("ARCH_ADVISOR_DIFFICULTY")
        if before is not None:
            os.environ["ARCH_ADVISOR_DIFFICULTY"] = before


def escalation(host, workspace, level="complex"):
    if host == "codex":
        return lane(host, workspace, "complex")

    def settings(level):
        with difficulty_of(level):
            chosen = autoselect.option("escalation")
        if not chosen:
            return ""
        alias = re.match(r"claude-([a-z]+)-", chosen["model"])
        return f"model {alias.group(1) if alias else chosen['model']}" + (f" and effort {chosen['effort']}" if chosen["effort"] else "")
    text = settings(level)
    others = [f"{item}, {settings(item)}" for item in autoselect.LEVELS if settings(item) != text]
    return ("the arch-advisor:implementer-escalation agent" + (f" with {text}" if text else "")
            + (f" ({level}; if you judge it differently: {'; '.join(others)})" if others else ""))


def hint(host, event):
    if (os.getenv("ARCH_ADVISOR_ROUTING") == "0" or os.getenv("ARCH_ADVISOR_NESTED") == "1" or event.get("agent_id")
            or event.get("hook_event_name") != "UserPromptSubmit" or not event.get("cwd")):
        return None
    prompt = PASTED.sub(" ", event.get("prompt") or "").strip()
    # Slash commands and automatic messages (subagent reports, schedules) are not requests to route.
    if not prompt or prompt[0] in "/<":
        return None
    workspace = Path(event["cwd"]).resolve()
    text = normalized(prompt)
    # A short message may list them on several lines. In a long one, the words must share a line.
    if (any(map(SUBSCRIPTIONS.match, [text] if len(text) < 500 else text.splitlines()))
            or len(text) < 200 and SUBSCRIPTION_LIST.search(text)):
        return (f"Arch Advisor subscriptions (keyword guess): if the user is saying which AI subscriptions they have, run "
                f"`python3 {shlex.quote(str(Path(__file__).with_name('adaptive.py')))} models --subscriptions` followed by all of them "
                "(claude, codex, opencode; ask if the full list is unclear), then show the resulting table.")
    # Worktrees and submodules have a .git file. An empty .git folder is not a repository.
    repository = any((git := folder / ".git").is_file() or (git / "HEAD").is_file() for folder in (workspace, *workspace.parents))
    verdict, action, retry = followup(prompt)
    if repository and (retry or verdict == "rejected"):
        advice = ("correction → if a lane wrote this, send it back to the same lane with its CODEX_THREAD_ID, so its context "
                  "stays cached; otherwise fix it here. If it has now failed twice, use "
                  f"{escalation(host, workspace)} with a clean specification.")
    else:
        task = kind(action, repository) if action else None
        if not task:
            return None
        if task in autoselect.KINDS:
            level = depth(action)
            enough = autoselect.advise(task, level, host, blocked=limits.exhausted())
            if not enough:
                return None
            # Log mode: the owner reviews these lines before anything is delegated by itself.
            advice = (f"{level} {task} → {enough}. Log mode: this line delegates nothing, so do the work here. End your final reply "
                      f"with one line: `Arch Advisor log: {level} {task} → would delegate to <client, model, effort>` (the first "
                      "option), or "
                      f"`Arch Advisor log: {level} {task} → would stay here: <reason>` if the task is small, needs this conversation, "
                      "or this session already uses that model and effort. Never change model or effort in this session.")
        elif task == "tests":
            advice = "tests → if a lane wrote the code, resume that lane with its CODEX_THREAD_ID; otherwise run them here."
        elif task == "review":
            level = depth(action)
            advice = f"{level} review → {lane(host, workspace, 'second-opinion', level)}."
        elif task == "repeated":
            advice = f"simple change in many places → {lane(host, workspace, 'routine', 'simple')}. A few places stay here."
        elif task == "escalation":
            advice = f"security-sensitive change → {escalation(host, workspace, depth(action, writing=True))}."
        elif task == "complex":
            advice = f"hard debugging or wide refactor → {lane(host, workspace, 'complex')}. A quick look stays here."
        else:
            advice = (f"code change → {lane(host, workspace, 'routine')} once the specification is settled. A small edit, "
                      "or one whose files you already have in context, stays here.")
    return "Arch Advisor route (keyword guess; the user's instructions win): " + advice

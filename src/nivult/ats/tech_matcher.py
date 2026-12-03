"""Matcher tecnologico deterministico, lineare e con guardie contestuali."""
from __future__ import annotations

import re
import threading
import unicodedata
from collections.abc import Iterable
from dataclasses import dataclass

_ASCII_TRANSLATE = {codice: codice + 32 for codice in range(ord("A"), ord("Z") + 1)}
_CASE_SENSITIVE = frozenset({"R", "C", "Go", "SAS", "SAP"})
_CONTEXT_RADIUS = 96


def ascii_fold(testo: str) -> str:
    """Ripiega solo A-Z: la lunghezza e ogni indice Unicode restano invariati."""
    return testo.translate(_ASCII_TRANSLATE)


@dataclass(frozen=True, slots=True)
class Technology:
    slug: str
    name: str
    aliases: tuple[str, ...] = ()
    published: bool = True
    rule: str | None = None

    @property
    def patterns(self) -> tuple[str, ...]:
        return (self.name, *self.aliases)


CATALOGO = (
    Technology("r", "R", ("RStudio",), rule="r"),
    Technology("c", "C"),
    Technology("cpp", "C++"),
    Technology("csharp", "C#"),
    Technology("dotnet", ".NET", ("ASP.NET", ".NET Core")),
    Technology("go", "Go", ("Golang",), rule="go"),
    Technology("java", "Java", rule="java"),
    Technology("javascript", "JavaScript", ("JS",)),
    Technology("nodejs", "Node.js", ("Node", "NodeJS")),
    Technology("typescript", "TypeScript"),
    Technology("python", "Python"),
    Technology("rust", "Rust", rule="rust"),
    Technology("spark", "Spark", ("Apache Spark", "PySpark"), rule="spark"),
    Technology("chef", "Chef", ("Chef Infra",), rule="chef"),
    Technology("sas", "SAS"),
    Technology("sap", "SAP", ("SAP S/4HANA",)),
    Technology("oracle", "Oracle", ("Oracle Database", "Oracle Cloud"), rule="oracle"),
    Technology("snowflake", "Snowflake", ("Snowflake Data Cloud",), rule="snowflake"),
    Technology("salesforce", "Salesforce"),
    Technology("workday", "Workday"),
    Technology("phoenix", "Phoenix", ("Apache Phoenix",), rule="phoenix"),
    Technology("cypress", "Cypress", ("Cypress.io",), rule="cypress"),
    Technology(
        "aurora", "Aurora", ("Amazon Aurora", "AWS Aurora", "Aurora PostgreSQL"),
        rule="aurora",
    ),
    Technology("delphi", "Delphi", ("Embarcadero Delphi",), rule="delphi"),
    Technology("alpine", "Alpine", ("Alpine Linux", "Alpine.js"), rule="alpine"),
    Technology("php", "PHP"),
    Technology("ruby", "Ruby"),
    Technology("scala", "Scala"),
    Technology("kotlin", "Kotlin"),
    Technology("swift", "Swift"),
    Technology("sql", "SQL"),
    Technology("postgresql", "PostgreSQL", ("Postgres",)),
    Technology("mysql", "MySQL"),
    Technology("mongodb", "MongoDB"),
    Technology("redis", "Redis"),
    Technology("kafka", "Kafka"),
    Technology("aws", "AWS"),
    Technology("azure", "Azure"),
    Technology("docker", "Docker"),
    Technology("kubernetes", "Kubernetes", ("K8s",)),
    Technology("terraform", "Terraform"),
    Technology("linux", "Linux"),
    Technology("react", "React"),
    Technology("angular", "Angular"),
    Technology("vue", "Vue"),
    Technology("django", "Django"),
    Technology("flask", "Flask"),
    Technology("spring", "Spring", ("Spring Boot",)),
    Technology("hadoop", "Hadoop"),
    Technology("elixir", "Elixir"),
    Technology("dbt", "dbt"),
    Technology("airflow", "Airflow"),
    Technology("ansible", "Ansible"),
    Technology("puppet", "Puppet"),
    Technology("playwright", "Playwright"),
    Technology("selenium", "Selenium"),
    Technology("gcp", "GCP", ("Google Cloud", "Google Cloud Platform")),
    Technology("git", "Git"),
    Technology("github", "GitHub"),
    Technology("gitlab", "GitLab"),
    Technology("jenkins", "Jenkins"),
    Technology("circleci", "CircleCI"),
    Technology("github-actions", "GitHub Actions"),
    Technology("argocd", "ArgoCD", ("Argo CD",)),
    Technology("helm", "Helm"),
    Technology("prometheus", "Prometheus"),
    Technology("grafana", "Grafana"),
    Technology("datadog", "Datadog"),
    Technology("cloudflare", "Cloudflare"),
    Technology("nginx", "Nginx"),
    Technology("apache", "Apache", ("Apache HTTP Server",)),
    Technology("bash", "Bash"),
    Technology("powershell", "PowerShell"),
    Technology("vmware", "VMware"),
    Technology("openshift", "OpenShift"),
    Technology("istio", "Istio"),
    Technology("packer", "Packer"),
    Technology("vault", "Vault", ("HashiCorp Vault",)),
    Technology("databricks", "Databricks"),
    Technology("power-bi", "Power BI", ("Microsoft Power BI",)),
    Technology("tableau", "Tableau"),
    Technology("looker", "Looker"),
    Technology("bigquery", "BigQuery", ("Google BigQuery",)),
    Technology("redshift", "Redshift", ("Amazon Redshift", "AWS Redshift")),
    Technology("clickhouse", "ClickHouse"),
    Technology("elasticsearch", "Elasticsearch"),
    Technology("opensearch", "OpenSearch"),
    Technology("presto", "Presto"),
    Technology("trino", "Trino"),
    Technology("fivetran", "Fivetran"),
    Technology("superset", "Superset", ("Apache Superset",)),
    Technology("qlik", "Qlik", ("Qlik Sense", "QlikView")),
    Technology("alteryx", "Alteryx"),
    Technology("pytorch", "PyTorch"),
    Technology("tensorflow", "TensorFlow"),
    Technology("scikit-learn", "Scikit-learn", ("scikit learn", "sklearn")),
    Technology("langchain", "LangChain"),
    Technology("openai", "OpenAI"),
    Technology("chatgpt", "ChatGPT"),
    Technology("claude", "Claude", ("Claude AI",)),
    Technology(
        "copilot", "Copilot", ("Microsoft Copilot", "GitHub Copilot"),
    ),
    Technology("servicenow", "ServiceNow"),
    Technology("hubspot", "HubSpot"),
    Technology("jira", "Jira"),
    Technology("confluence", "Confluence"),
    Technology("sharepoint", "SharePoint", ("Microsoft SharePoint",)),
    Technology(
        "microsoft-365", "Microsoft 365", ("Office 365", "M365", "MS 365"),
    ),
    Technology("excel", "Excel", ("Microsoft Excel",)),
    Technology("teams", "Teams", ("Microsoft Teams",)),
    Technology("slack", "Slack"),
    Technology(
        "dynamics-365", "Dynamics 365",
        ("Microsoft Dynamics", "Microsoft Dynamics 365", "MS Dynamics"),
    ),
    Technology("netsuite", "NetSuite"),
    Technology("shopify", "Shopify"),
    Technology("magento", "Magento", ("Adobe Magento",)),
    Technology("wordpress", "WordPress"),
    Technology("drupal", "Drupal"),
    Technology("adobe-experience-manager", "Adobe Experience Manager", ("AEM",)),
    Technology("zendesk", "Zendesk"),
    Technology("intercom", "Intercom"),
    Technology("marketo", "Marketo", ("Adobe Marketo", "Marketo Engage")),
    Technology("pardot", "Pardot", ("Salesforce Pardot",)),
    Technology("okta", "Okta"),
    Technology("splunk", "Splunk"),
    Technology("crowdstrike", "CrowdStrike", ("CrowdStrike Falcon",)),
    Technology("palo-alto-networks", "Palo Alto Networks"),
    Technology("fortinet", "Fortinet", ("FortiGate",)),
    Technology("cisco", "Cisco"),
    Technology("stripe", "Stripe"),
    Technology("twilio", "Twilio"),
    Technology("figma", "Figma"),
    Technology("autocad", "AutoCAD"),
    Technology("solidworks", "SolidWorks"),
    Technology("revit", "Revit", ("Autodesk Revit",)),
    Technology("matlab", "MATLAB"),
    Technology("labview", "LabVIEW"),
    Technology("html", "HTML", ("HTML5",)),
    Technology("css", "CSS", ("CSS3",)),
    Technology("sass", "Sass", ("SCSS",)),
    Technology("tailwind-css", "Tailwind CSS", ("Tailwind",)),
    Technology("nextjs", "Next.js", ("NextJS",)),
    Technology("nuxt", "Nuxt", ("Nuxt.js", "NuxtJS")),
    Technology("nestjs", "NestJS", ("Nest.js",)),
    Technology("fastapi", "FastAPI"),
    Technology("express", "Express", ("Express.js", "ExpressJS")),
    Technology("graphql", "GraphQL"),
    Technology("grpc", "gRPC"),
    Technology("android", "Android"),
    Technology("ios", "iOS"),
    Technology("flutter", "Flutter"),
    Technology("react-native", "React Native"),
    Technology(
        "sql-server", "SQL Server", ("MSSQL", "Microsoft SQL Server"),
    ),
    Technology("sqlite", "SQLite"),
    Technology("cassandra", "Cassandra", ("Apache Cassandra",)),
    Technology("dynamodb", "DynamoDB", ("Amazon DynamoDB", "AWS DynamoDB")),
    Technology("neo4j", "Neo4j"),
    Technology("rabbitmq", "RabbitMQ"),
)


def proiezione_pubblica(
        catalogo: Iterable[Technology] = CATALOGO) -> frozenset[tuple[str, str]]:
    """Solo coppie slug/nome pubblicate; non importa ne' costruisce automi."""
    return frozenset((voce.slug, voce.name) for voce in catalogo if voce.published)


PROIEZIONE_PUBBLICA = proiezione_pubblica()


@dataclass(frozen=True, slots=True)
class TechMatch:
    slug: str
    name: str
    alias: str
    start: int
    end: int

    @property
    def span(self) -> tuple[int, int]:
        return self.start, self.end + 1


@dataclass(frozen=True, slots=True)
class _Pattern:
    slug: str
    name: str
    alias: str
    rule: str | None
    pattern_id: int = -1

    @property
    def length(self) -> int:
        return len(self.alias)


@dataclass(frozen=True, slots=True)
class _Candidate:
    slug: str
    name: str
    alias: str
    start: int
    end: int
    rule: str | None

    @property
    def length(self) -> int:
        return self.end - self.start + 1


def _word(carattere: str) -> bool:
    return (
        carattere == "_"
        or carattere.isalnum()
        or unicodedata.category(carattere).startswith("M")
    )


def _boundaries(testo: str, candidato: _Candidate) -> bool:
    alias = candidato.alias
    before = testo[candidato.start - 1] if candidato.start else ""
    after = testo[candidato.end + 1] if candidato.end + 1 < len(testo) else ""
    first, last = alias[0], alias[-1]
    if first == ".":
        if before == ".":
            return False
    elif _word(first) and before and _word(before):
        return False
    if last in "+#":
        if after and (_word(after) or after == last):
            return False
    elif _word(last) and after and _word(after):
        return False
    if alias == "Node" and ascii_fold(testo[candidato.end + 1:candidato.end + 4]) == ".js":
        return False
    return not (alias in {"C", "R"} and after in {"+", "#"})


def _compile(pattern: str) -> re.Pattern[str]:
    return re.compile(pattern)


_LANGUAGE = (
    r"developer|engineer|programmer|programming|language|framework|library|software|"
    r"backend|back-end|coding|code|sdk|api|application|systems?|embedded|stack"
)
_DATA = r"data|database|sql|cloud|warehouse|analytics|etl|elt|pipeline|big data"

_NEGATIVE = {
    "spark": _compile(
        r"\bspark\s+(?:joy|creativity|curiosity|interest|excitement|conversation|"
        r"inspiration|imagination|innovation|change|growth|learning|passion)\b"
    ),
    "rust": _compile(
        r"\brust\s+(?:prevention|preventative|protection|removal|remover|treatment|"
        r"inhibitor|inhibitors|corrosion|resistance|resistant|repair|paint|coating|"
        r"stains?|damage|proof|proofing)\b|\b(?:anti|prevent|remove|treat)(?:ing|s)?[ -]rust\b"
    ),
    "chef": _compile(
        r"\b(?:chef\s+de\s+(?:partie|cuisine)|sous\s+chef|executive\s+chef|head\s+chef|"
        r"pastry\s+chef|commis\s+chef|chef\s+(?:cuisinier|cuoco|di\s+cucina)|"
        r"chef\s+(?:kitchen|restaurant|culinary|baker|cook))\b"
    ),
    "go": _compile(
        r"\bgo\s+(?:to|beyond|further|forward|home|live|market|green|wild|"
        r"outside|online|mobile|global|paperless|digital|cashless|contactless)\b|"
        r"\bgo[-\s]+live\b|\bgo[-\s]+to[-\s]+market\b|"
        r"\bgo-to\b|\blet(?:'s| us)\s+go\b"
    ),
    "r": _compile(r"\br\s*(?:&|and)\s*d\b"),
    "java": _compile(
        r"\bjava\s*,\s*(?:indonesia|central java|east java|west java)\b|"
        r"\b(?:island|isola)\s+(?:of\s+)?java\b|\bjava\s+(?:island|isola|sea|mare)\b"
    ),
    "oracle": _compile(
        r"\boracle\s*,\s*(?:az|arizona)\b|\boracle\s+(?:park|stadium|town|city)\b|"
        r"\boracle\s+of\s+delphi\b"
    ),
    "snowflake": _compile(
        r"\b(?:a|the|each|single|little|real|actual)\s+snowflake\b|"
        r"\bsnowflake\s+(?:in\s+(?:winter|the\s+snow)|weather|ice|frost|snow|winter)\b|"
        r"\b(?:snow|winter|weather|ice|frost)\s+snowflake\b"
    ),
    "phoenix": _compile(
        r"\bphoenix\s*,\s*(?:az|arizona)\b|\bphoenix\s+(?:office|location|site|"
        r"headquarters|hq|downtown|airport|suns|arizona)\b|\b(?:downtown|city\s+of)\s+phoenix\b"
    ),
    "cypress": _compile(
        r"\bcypress\s*,\s*(?:ca|california|tx|texas|fl|florida)\b|"
        r"\bcypress\s+(?:tree|trees|wood|forest|grove|garden|office|location|headquarters)\b|"
        r"\b(?:tree|trees|wood|forest|grove)\s+cypress\b"
    ),
    "aurora": _compile(
        r"\baurora\s*,\s*(?:co|colorado|il|illinois|oh|ohio|in|indiana|mo|missouri|"
        r"on|ontario)\b|\baurora\s+(?:borealis|australis|northern\s+lights|"
        r"office|location|headquarters|city)\b|\bnorthern\s+lights\s+aurora\b"
    ),
    "delphi": _compile(
        r"\bdelphi\s*,\s*greece\b|\bdelphi\s+(?:greece|archaeological|archaeology|"
        r"temple|oracle|ruins|museum|site)\b|\b(?:temple|oracle|ruins)\s+of\s+delphi\b"
    ),
    "alpine": _compile(
        r"\balpine\s*,\s*(?:ca|california|ut|utah|tx|texas|nj|new jersey)\b|"
        r"\balpine\s+(?:mountains?|region|village|valley|ski|skiing|resort|"
        r"landscape|meadow|meadows|forest|forests|office|location)\b|"
        r"\b(?:french|swiss|italian|austrian)\s+alpine\b"
    ),
}

_POSITIVE = {
    "spark": _compile(
        rf"\b(?:apache\s+spark|pyspark|spark\s+(?:{_DATA}|streaming|scala|developer|"
        rf"engineer|cluster|job|jobs|application|framework)|spark\s+(?:with|and|/)\s+"
        rf"(?:scala|kafka|hadoop|python|sql)|(?:scala|kafka|hadoop|python)\s+(?:and|with|/)\s+spark)\b"
    ),
    "rust": _compile(
        rf"\brust\s+(?:{_LANGUAGE}|cargo|crate|crates|rustacean|memory\s+safety)\b|"
        rf"\b(?:{_LANGUAGE})\s+(?:in|with|using)\s+rust\b|\b(?:cargo|rustacean)\s+rust\b"
    ),
    "chef": _compile(
        r"\bchef\s+(?:infra|automate|configuration|devops|infrastructure|cookbook|"
        r"cookbooks|recipe|recipes|client|server|workstation|developer|engineer)\b|"
        r"\b(?:configuration\s+management|devops|infrastructure|ansible|puppet)\s+"
        r"(?:with|and|using|/)?\s*chef\b"
    ),
    "go": _compile(
        rf"\bgo\s+(?:{_LANGUAGE}|goroutine|goroutines|module|modules)\b|"
        rf"\b(?:{_LANGUAGE})\s+(?:in|with|using)\s+go\b|"
        r"\b(?:knowledge|experience|proficiency|conoscenza|esperienza)\s+"
        r"(?:of|in|with|di|con)\s+go\b|\bgolang\b"
    ),
    "r": _compile(
        rf"\br\s+(?:{_LANGUAGE}|{_DATA}|statistics|statistical|tidyverse|shiny|ggplot)\b|"
        rf"\b(?:{_LANGUAGE}|statistics|statistical)\s+(?:in|with|using)\s+r\b|"
        r"\b(?:knowledge|experience|proficiency|conoscenza|esperienza)\s+"
        r"(?:of|in|with|di|con)\s+r\b|\brstudio\b"
    ),
    "oracle": _compile(
        rf"\boracle\s+(?:{_DATA}|developer|engineer|database|dba|erp|e-business|"
        r"fusion|financials|cloud|sql|pl/sql)\b"
    ),
    "snowflake": _compile(
        rf"\bsnowflake\s+(?:{_DATA}|developer|engineer|schema|snowsql|worksheet|"
        r"data\s+cloud)\b|\b(?:{_DATA})\s+(?:with|and|using|in|on)\s+snowflake\b"
    ),
    "phoenix": _compile(
        rf"\b(?:apache\s+phoenix|phoenix\s+(?:{_LANGUAGE}|elixir|hbase|web|liveview)|"
        r"phoenix\s+(?:with|and|/)\s+elixir)\b"
    ),
    "cypress": _compile(
        r"\bcypress(?:\.io)?\s+(?:test|tests|testing|qa|automation|javascript|"
        r"typescript|developer|engineer|framework|e2e|end-to-end)\b|"
        r"\b(?:test|tests|testing|qa|automation|e2e|playwright|selenium)\s+"
        r"(?:with|and|using|/)?\s*cypress\b"
    ),
    "aurora": _compile(
        rf"\b(?:(?:amazon|aws)\s+aurora|aurora\s+(?:{_DATA}|rds|postgres|postgresql|"
        r"mysql|developer|engineer|cluster|instance)|aurora\s+(?:with|and|/)\s+"
        r"(?:postgres|postgresql|mysql|aws|rds))\b"
    ),
    "delphi": _compile(
        rf"\b(?:embarcadero\s+delphi|delphi\s+(?:{_LANGUAGE}|object\s+pascal|pascal|"
        r"rad\s+studio|vcl|firemonkey)|object\s+pascal\s+(?:with|and|/)\s+delphi)\b"
    ),
    "alpine": _compile(
        r"\b(?:alpine\s+(?:linux|js|javascript|docker|container|containers|image|"
        r"images|developer|engineer|framework)|alpine\.js|docker\s+alpine)\b"
    ),
}

_STRONG_ALIASES = {
    "go": frozenset({"golang"}),
    "r": frozenset({"rstudio"}),
    "spark": frozenset({"apache spark", "pyspark"}),
    "chef": frozenset({"chef infra"}),
    "oracle": frozenset({"oracle database", "oracle cloud"}),
    "snowflake": frozenset({"snowflake data cloud"}),
    "phoenix": frozenset({"apache phoenix"}),
    "cypress": frozenset({"cypress.io"}),
    "aurora": frozenset({"amazon aurora", "aws aurora", "aurora postgresql"}),
    "delphi": frozenset({"embarcadero delphi"}),
    "alpine": frozenset({"alpine linux", "alpine.js"}),
}


def _at(pattern: re.Pattern[str], finestra: str, start: int, end: int) -> bool:
    return any(
        match.start() <= end and match.end() - 1 >= start
        for match in pattern.finditer(finestra)
    )


def _nearby_neighbors(
        candidati: list[_Candidate], anchors: list[_Candidate]) -> set[int]:
    risultato: set[int] = set()
    ordered = sorted(enumerate(candidati), key=lambda item: (item[1].start, item[1].end))
    anchors = sorted(anchors, key=lambda item: (item.start, item.end))
    left = 0
    for indice, candidato in ordered:
        minimo = candidato.start - _CONTEXT_RADIUS
        massimo = candidato.end + _CONTEXT_RADIUS
        while left < len(anchors) and anchors[left].end < minimo:
            left += 1
        pos = left
        while pos < len(anchors) and anchors[pos].start <= massimo:
            altro = anchors[pos]
            if (altro is not candidato and altro.slug != candidato.slug
                    and altro.start <= massimo and altro.end >= minimo):
                risultato.add(indice)
                break
            pos += 1
    return risultato


def _strong(candidato: _Candidate) -> bool:
    return ascii_fold(candidato.alias) in _STRONG_ALIASES.get(candidato.slug, ())


class TechMatcher:
    """Due automi per catalogo; usare `matcher_globale` nel processo batch."""

    def __init__(self, catalogo: Iterable[Technology] = CATALOGO):
        import ahocorasick

        self.catalogo = tuple(catalogo)
        sensibili: list[_Pattern] = []
        insensibili: list[_Pattern] = []
        for voce in self.catalogo:
            if not voce.published:
                continue
            for alias in voce.patterns:
                if not alias:
                    raise ValueError(f"alias vuoto per {voce.slug}")
                pattern = _Pattern(voce.slug, voce.name, alias, voce.rule)
                if alias in _CASE_SENSITIVE:
                    sensibili.append(pattern)
                else:
                    insensibili.append(pattern)
        self.case_sensitive, self._sensibili = self._build(
            ahocorasick, sensibili, sensitive=True)
        self.case_insensitive, self._insensibili = self._build(
            ahocorasick, insensibili, sensitive=False)
        self.pattern_len_sensitive = {
            chiave: len(pattern.alias) for chiave, pattern in self._sensibili.items()}
        self.pattern_len_insensitive = {
            chiave: len(pattern.alias) for chiave, pattern in self._insensibili.items()}

    @staticmethod
    def _build(ahocorasick, patterns: list[_Pattern], *, sensitive: bool):
        automaton = ahocorasick.Automaton(ahocorasick.STORE_INTS)
        per_chiave: dict[str, _Pattern] = {}
        for pattern in sorted(patterns, key=lambda item: (item.alias, item.slug)):
            chiave = pattern.alias if sensitive else ascii_fold(pattern.alias)
            precedente = per_chiave.get(chiave)
            if precedente is not None:
                if precedente.slug != pattern.slug:
                    raise ValueError(f"alias condiviso da due tecnologie: {chiave}")
                continue
            per_chiave[chiave] = pattern
        metadata: dict[int, _Pattern] = {}
        for chiave in sorted(per_chiave):
            pattern = per_chiave[chiave]
            pattern = _Pattern(
                pattern.slug, pattern.name, pattern.alias, pattern.rule, len(metadata))
            automaton.add_word(chiave, pattern.pattern_id)
            metadata[pattern.pattern_id] = pattern
        automaton.make_automaton()
        return automaton, metadata

    @property
    def pattern_lengths(self) -> tuple[dict[int, int], dict[int, int]]:
        return self.pattern_len_sensitive, self.pattern_len_insensitive

    def _candidates(self, testo: str, piegato: str) -> list[_Candidate]:
        candidati: list[_Candidate] = []
        for automaton, metadata, sorgente, lengths in (
            (self.case_sensitive, self._sensibili, testo, self.pattern_len_sensitive),
            (
                self.case_insensitive, self._insensibili, piegato,
                self.pattern_len_insensitive,
            ),
        ):
            if not metadata:
                continue
            for end, pattern_id in automaton.iter(sorgente):
                pattern = metadata[pattern_id]
                start = end - lengths[pattern_id] + 1
                candidato = _Candidate(
                    pattern.slug, pattern.name, pattern.alias, start, end, pattern.rule)
                if _boundaries(testo, candidato):
                    candidati.append(candidato)
        return candidati

    def _accept(
            self, candidato: _Candidate, testo: str, piegato: str, *,
            vicino: bool, coppia: bool) -> bool:
        if candidato.rule is None:
            return True
        lo = max(0, candidato.start - _CONTEXT_RADIUS)
        hi = min(len(testo), candidato.end + _CONTEXT_RADIUS + 1)
        finestra = piegato[lo:hi]
        start, end = candidato.start - lo, candidato.end - lo
        negativo = _NEGATIVE.get(candidato.rule)
        if negativo is not None and _at(negativo, finestra, start, end):
            return False
        if _strong(candidato) or vicino:
            return True
        if coppia and candidato.slug in {"go", "rust"}:
            return True
        if candidato.rule in {"java", "oracle"}:
            return True
        positivo = _POSITIVE.get(candidato.rule)
        return positivo is not None and _at(positivo, finestra, start, end)

    def find_matches(self, testo: str) -> tuple[TechMatch, ...]:
        if not testo:
            return ()
        piegato = ascii_fold(testo)
        candidati = self._candidates(testo, piegato)
        if not candidati:
            return ()
        anchors = [
            candidato for candidato in candidati
            if candidato.rule is None or _strong(candidato)
        ]
        vicini = _nearby_neighbors(candidati, anchors)
        coppie = _nearby_neighbors(
            candidati, [c for c in candidati if c.slug in {"go", "rust"}])
        accettati = []
        for indice, candidato in enumerate(candidati):
            if self._accept(
                    candidato, testo, piegato,
                    vicino=indice in vicini, coppia=indice in coppie):
                accettati.append(candidato)
        tenuti: list[_Candidate] = []
        for candidato in sorted(
                accettati,
                key=lambda c: (-c.length, c.start, c.end, c.slug, c.alias)):
            if all(candidato.end < altro.start or candidato.start > altro.end
                   for altro in tenuti):
                tenuti.append(candidato)
        return tuple(
            TechMatch(c.slug, c.name, c.alias, c.start, c.end)
            for c in sorted(tenuti, key=lambda c: (c.start, -c.length, c.slug, c.alias))
        )

    def extract(self, testo: str) -> list[str]:
        return sorted({match.slug for match in self.find_matches(testo)})

    def match(self, testo: str) -> list[str]:
        return self.extract(testo)


_MATCHER: TechMatcher | None = None
_LOCK = threading.Lock()


def matcher_globale() -> TechMatcher:
    global _MATCHER
    if _MATCHER is None:
        with _LOCK:
            if _MATCHER is None:
                _MATCHER = TechMatcher()
    return _MATCHER


def trova(testo: str) -> tuple[TechMatch, ...]:
    return matcher_globale().find_matches(testo)


def estrai(testo: str) -> list[str]:
    return matcher_globale().extract(testo)

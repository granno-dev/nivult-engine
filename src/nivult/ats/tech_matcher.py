"""Matcher tecnologico deterministico, lineare e con guardie contestuali."""
from __future__ import annotations

import re
import threading
import unicodedata
from collections.abc import Iterable
from dataclasses import dataclass

_ASCII_TRANSLATE = {codice: codice + 32 for codice in range(ord("A"), ord("Z") + 1)}
_CASE_SENSITIVE = frozenset({"R", "C", "Go", "SAS", "SAP", "iOS", "React", "Tableau", "Slack"})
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
    Technology("c", "C", rule="c"),
    Technology("cpp", "C++"),
    Technology("csharp", "C#"),
    Technology("dotnet", ".NET", ("ASP.NET", ".NET Core")),
    Technology("go", "Go", ("Golang",), rule="go"),
    Technology("java", "Java", rule="java"),
    Technology("javascript", "JavaScript", ("JS",)),
    Technology("nodejs", "Node.js", ("Node", "NodeJS"), rule="node"),
    Technology("typescript", "TypeScript"),
    Technology("python", "Python", rule="python"),
    Technology("rust", "Rust", rule="rust"),
    Technology("spark", "Spark", ("Apache Spark", "PySpark"), rule="spark"),
    Technology(
        "chef", "Chef", ("Chef Infra", "Chef Habitat", "Opscode Chef"), rule="chef",
    ),
    Technology("sas", "SAS"),
    Technology("sap", "SAP", ("SAP S/4HANA",)),
    Technology("oracle", "Oracle", ("Oracle Database", "Oracle Cloud"), rule="oracle"),
    Technology("snowflake", "Snowflake", ("Snowflake Data Cloud",), rule="snowflake"),
    Technology("salesforce", "Salesforce"),
    Technology("workday", "Workday", rule="workday"),
    Technology("phoenix", "Phoenix", ("Apache Phoenix",), rule="phoenix"),
    Technology("cypress", "Cypress", ("Cypress.io",), rule="cypress"),
    Technology(
        "aurora", "Aurora", ("Amazon Aurora", "AWS Aurora", "Aurora PostgreSQL"),
        rule="aurora",
    ),
    Technology("delphi", "Delphi", ("Embarcadero Delphi",), rule="delphi"),
    Technology("alpine", "Alpine", ("Alpine Linux", "Alpine.js"), rule="alpine"),
    Technology("php", "PHP"),
    Technology("ruby", "Ruby", rule="ruby"),
    Technology("scala", "Scala", rule="scala"),
    Technology("kotlin", "Kotlin"),
    Technology("swift", "Swift", rule="swift"),
    Technology("sql", "SQL"),
    Technology("postgresql", "PostgreSQL", ("Postgres",)),
    Technology("mysql", "MySQL"),
    Technology("mongodb", "MongoDB"),
    Technology("redis", "Redis"),
    Technology("kafka", "Kafka"),
    Technology("aws", "AWS"),
    Technology("azure", "Azure", ("Microsoft Azure",), rule="azure"),
    Technology("docker", "Docker", rule="docker"),
    Technology("kubernetes", "Kubernetes", ("K8s",)),
    Technology("terraform", "Terraform"),
    Technology("linux", "Linux"),
    Technology("react", "React", ("React.js",), rule="react"),
    Technology("angular", "Angular", rule="angular"),
    Technology("vue", "Vue", ("Vue.js",), rule="vue"),
    Technology("django", "Django"),
    Technology("flask", "Flask", rule="flask"),
    Technology(
        "spring", "Spring",
        ("Spring Boot", "Spring Framework", "Spring MVC", "Spring Cloud", "Spring Security"),
        rule="spring",
    ),
    Technology("hadoop", "Hadoop"),
    Technology("elixir", "Elixir", rule="elixir"),
    Technology("dbt", "dbt"),
    Technology("airflow", "Airflow", ("Apache Airflow",), rule="airflow"),
    Technology("ansible", "Ansible"),
    Technology("puppet", "Puppet", rule="puppet"),
    Technology("playwright", "Playwright", rule="playwright"),
    Technology("selenium", "Selenium", rule="selenium"),
    Technology("gcp", "GCP", ("Google Cloud", "Google Cloud Platform")),
    Technology("git", "Git", rule="git"),
    Technology("github", "GitHub"),
    Technology("gitlab", "GitLab"),
    Technology("jenkins", "Jenkins"),
    Technology("circleci", "CircleCI"),
    Technology("github-actions", "GitHub Actions"),
    Technology("argocd", "ArgoCD", ("Argo CD",)),
    Technology("helm", "Helm", rule="helm"),
    Technology("prometheus", "Prometheus", rule="prometheus"),
    Technology("grafana", "Grafana"),
    Technology("datadog", "Datadog"),
    Technology("cloudflare", "Cloudflare"),
    Technology("nginx", "Nginx"),
    Technology("apache", "Apache", ("Apache HTTP Server",), rule="apache"),
    Technology("bash", "Bash", rule="bash"),
    Technology("powershell", "PowerShell"),
    Technology("vmware", "VMware"),
    Technology("openshift", "OpenShift"),
    Technology("istio", "Istio"),
    Technology("packer", "Packer", ("HashiCorp Packer",), rule="packer"),
    Technology("vault", "Vault", ("HashiCorp Vault",), rule="vault"),
    Technology("databricks", "Databricks"),
    Technology("power-bi", "Power BI", ("Microsoft Power BI",)),
    Technology("tableau", "Tableau", rule="tableau"),
    Technology("looker", "Looker", rule="looker"),
    Technology("bigquery", "BigQuery", ("Google BigQuery",)),
    Technology(
        "redshift", "Redshift", ("Amazon Redshift", "AWS Redshift"), rule="redshift",
    ),
    Technology("clickhouse", "ClickHouse"),
    Technology("elasticsearch", "Elasticsearch"),
    Technology("opensearch", "OpenSearch"),
    Technology("presto", "Presto", rule="presto"),
    Technology("trino", "Trino"),
    Technology("fivetran", "Fivetran"),
    Technology("superset", "Superset", ("Apache Superset",), rule="superset"),
    Technology("qlik", "Qlik", ("Qlik Sense", "QlikView")),
    Technology("alteryx", "Alteryx"),
    Technology("pytorch", "PyTorch"),
    Technology("tensorflow", "TensorFlow"),
    Technology("scikit-learn", "Scikit-learn", ("scikit learn", "sklearn")),
    Technology("langchain", "LangChain"),
    Technology("openai", "OpenAI"),
    Technology("chatgpt", "ChatGPT"),
    Technology("claude", "Claude", ("Claude AI",), rule="claude"),
    Technology(
        "copilot", "Copilot", ("Microsoft Copilot", "GitHub Copilot"), rule="copilot",
    ),
    Technology("servicenow", "ServiceNow"),
    Technology("hubspot", "HubSpot"),
    Technology("jira", "Jira"),
    Technology("confluence", "Confluence", rule="confluence"),
    Technology("sharepoint", "SharePoint", ("Microsoft SharePoint",)),
    Technology(
        "microsoft-365", "Microsoft 365", ("Office 365", "M365", "MS 365"),
    ),
    Technology("excel", "Excel", ("Microsoft Excel", "MS Excel"), rule="excel"),
    Technology("teams", "Teams", ("Microsoft Teams", "MS Teams"), rule="teams"),
    Technology("slack", "Slack", rule="slack"),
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
    Technology("intercom", "Intercom", rule="intercom"),
    Technology("marketo", "Marketo", ("Adobe Marketo", "Marketo Engage")),
    Technology("pardot", "Pardot", ("Salesforce Pardot",)),
    Technology("okta", "Okta"),
    Technology("splunk", "Splunk"),
    Technology("crowdstrike", "CrowdStrike", ("CrowdStrike Falcon",)),
    Technology("palo-alto-networks", "Palo Alto Networks"),
    Technology("fortinet", "Fortinet", ("FortiGate",)),
    Technology("cisco", "Cisco"),
    Technology("stripe", "Stripe", rule="stripe"),
    Technology("twilio", "Twilio"),
    Technology("figma", "Figma"),
    Technology("autocad", "AutoCAD"),
    Technology("solidworks", "SolidWorks"),
    Technology("revit", "Revit", ("Autodesk Revit",)),
    Technology("matlab", "MATLAB"),
    Technology("labview", "LabVIEW"),
    Technology("html", "HTML", ("HTML5",)),
    Technology("css", "CSS", ("CSS3",)),
    Technology("sass", "Sass", ("SCSS",), rule="sass"),
    Technology("tailwind-css", "Tailwind CSS", ("Tailwind",), rule="tailwind"),
    Technology("nextjs", "Next.js", ("NextJS",)),
    Technology("nuxt", "Nuxt", ("Nuxt.js", "NuxtJS")),
    Technology("nestjs", "NestJS", ("Nest.js",)),
    Technology("fastapi", "FastAPI"),
    Technology("express", "Express", ("Express.js", "ExpressJS"), rule="express"),
    Technology("graphql", "GraphQL"),
    Technology("grpc", "gRPC"),
    Technology("android", "Android", rule="android"),
    Technology("ios", "iOS", rule="ios"),
    Technology("flutter", "Flutter", rule="flutter"),
    Technology("react-native", "React Native"),
    Technology(
        "sql-server", "SQL Server", ("MSSQL", "Microsoft SQL Server"),
    ),
    Technology("sqlite", "SQLite"),
    Technology("cassandra", "Cassandra", ("Apache Cassandra",), rule="cassandra"),
    Technology("dynamodb", "DynamoDB", ("Amazon DynamoDB", "AWS DynamoDB")),
    Technology("neo4j", "Neo4j"),
    Technology("rabbitmq", "RabbitMQ"),
    Technology(
        "microsoft-office", "Microsoft Office",
        ("MS Office", "MS-Office", "Microsoft Office Suite"),
    ),
    Technology("microsoft-word", "Microsoft Word", ("MS Word", "Word"), rule="word"),
    Technology("powerpoint", "PowerPoint", ("Microsoft PowerPoint",)),
    Technology("microsoft-outlook", "Microsoft Outlook", ("Outlook",), rule="outlook"),
    Technology("windows-server", "Windows Server"),
    Technology("microsoft-windows", "Microsoft Windows"),
    Technology("active-directory", "Active Directory"),
    Technology("azure-devops", "Azure DevOps"),
    Technology("google-workspace", "Google Workspace"),
    Technology("google-sheets", "Google Sheets"),
    Technology("google-analytics", "Google Analytics"),
    Technology("adobe-photoshop", "Adobe Photoshop", ("Photoshop",)),
    Technology("adobe-illustrator", "Adobe Illustrator", ("Illustrator",)),
    Technology("canva", "Canva"),
    Technology("claude-code", "Claude Code"),
    Technology(
        "zoom", "Zoom", ("Zoom Meetings", "Zoom Rooms", "Zoom Workplace"), rule="zoom",
    ),
    Technology("cursor", "Cursor", ("Cursor AI", "Cursor IDE"), rule="cursor"),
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
    "c": _compile(
        r"\bc['’]est\b|\bc\s*-\s*(?:level|suite|executive)\b|\bd\s*\.\s*c\b|"
        r"\b(?:p|pp)\s*&\s*c\b|\bc\s*\.\s*n\s*\.\s*a\b|\bvitamin\s+c\b|"
        r"\bc\s*-\s*section\b|\b(?:grade|option|plan|choice)\s+c\b|"
        r"\bc\s+(?:major|minor|drive)\b"
    ),
    "teams": _compile(
        r"\b(?:facility|facilities|maintenance|cross-functional|project|sales|support|"
        r"engineering|clinical|medical|security|leadership|management|sports?|"
        r"operations?|development)\s+teams\b|\b(?:our|the|these|those|both)\s+teams\b|"
        r"\bteams\s+(?:of|work|working|collaborate|across|around|throughout)\b"
    ),
    "spring": _compile(
        r"\bspring\s+(?:cleaning|break|collection|season|water|mattress|coil|"
        r"in\s+your\s+step|and\s+summer|/summer|tide|onion)\b|"
        r"\b(?:in|during|last|next|early|late)\s+spring\b|\bspring!\b"
    ),
    "chef": _compile(
        r"\bchef\s+de\s+[a-zà-ÿ]+\b|\bchef\s+d['’][a-zà-ÿ]+\b|"
        r"\b(?:sous|executive|head|line|pastry|sushi|commis|private|personal|"
        r"restaurant|kitchen|culinary|baker|cook)\s+chef\b|"
        r"\bchef\s+(?:cuisinier|cuoco|kitchen|restaurant|culinary|baker|cook)\b|"
        r"\b(?:der|die|das|unser|unsere|unserer)\s+chef\b"
    ),
    "excel": _compile(
        r"\b(?:to|will|would|can|could|must|should|shall)\s+excel\b|"
        r"\bexcel\s+(?:at|in|beyond|above)\b"
    ),
    "word": _compile(
        r"\bword\s+(?:choice|count|of\s+mouth|for\s+word|games?)\b|"
        r"\b(?:last|final|kind|spoken|written)\s+word\b|\bin\s+other\s+words\b"
    ),
    "outlook": _compile(
        r"\b(?:economic|economical|market|job|career|business|positive|negative|"
        r"optimistic|pessimistic|financial|future|industry)\s+outlook\b|"
        r"\boutlook\s+(?:for|on|remains|looks)\b"
    ),
    "zoom": _compile(
        r"\bzoom\s+(?:in|out|lens|lenses|camera|photography|fatigue)\b|"
        r"\b(?:camera|optical|digital)\s+zoom\b"
    ),
    "cursor": _compile(
        r"\b(?:mouse|database|db|sql|blinking|text)\s+cursor\b|"
        r"\bcursor\s+(?:position|movement|visibility|blinking)\b"
    ),
    "spark": _compile(
        r"\bspark\s+(?:joy|creativity|curiosity|interest|excitement|conversation|"
        r"inspiration|imagination|innovation|change|growth|learning|passion)\b"
    ),
    "rust": _compile(
        r"\brust\s+(?:prevention|preventative|protection|removal|remover|treatment|"
        r"inhibitor|inhibitors|corrosion|resistance|resistant|repair|paint|coating|"
        r"stains?|damage|proof|proofing|on\s+metal)\b|"
        r"\b(?:anti|prevent|remove|treat)(?:ing|s)?[ -]rust\b"
    ),
    "go": _compile(
        r"\bgo\s+(?:to|beyond|further|forward|home|live|market|green|wild|"
        r"outside|online|mobile|global|paperless|digital|cashless|contactless)\b|"
        r"\bgo[-\s]+live\b|\bgo[-\s]+to[-\s]+market\b|"
        r"\bgo-to\b|\blet(?:'s| us)\s+go\b"
    ),
    "r": _compile(r"\br\s*(?:&|and)\s*d\b|\btype\s+r\b|\br\s*-\s*\d+\b"),
    "java": _compile(
        r"\bjava\s*,\s*(?:indonesia|central java|east java|west java)\b|"
        r"\b(?:island|isola)\s+(?:of\s+)?java\b|\bjava\s+(?:island|isola|sea|mare)\b|"
        r"\b(?:cup\s+of|coffee)\s+java\b"
    ),
    "oracle": _compile(
        r"\boracle\s*,\s*(?:az|arizona)\b|\boracle\s+(?:park|stadium|town|city)\b|"
        r"\boracle\s+(?:of|at)\s+delphi\b|\b(?:consult|consulted|consulting)\s+"
        r"(?:an|the)\s+oracle\b"
    ),
    "snowflake": _compile(
        r"\b(?:a|the|each|single|little|real|actual)\s+snowflake\b|"
        r"\bsnowflake\s+(?:in\s+(?:winter|the\s+snow)|weather|ice|frost|snow|winter)\b|"
        r"\b(?:snow|winter|weather|ice|frost)\s+snowflake\b"
    ),
    "phoenix": _compile(
        r"\bphoenix\s*,\s*(?:az|arizona)\b|\bphoenix\s+(?:office|location|site|"
        r"headquarters|hq|downtown|airport|suns|arizona|rebirth|mythology)\b|"
        r"\b(?:downtown|city\s+of)\s+phoenix\b"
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
        r"temple|oracle|ruins|museum|site|method|technique)\b|"
        r"\b(?:temple|oracle|ruins)\s+of\s+delphi\b"
    ),
    "alpine": _compile(
        r"\balpine\s*,\s*(?:ca|california|ut|utah|tx|texas|nj|new jersey)\b|"
        r"\balpine\s+(?:mountains?|region|village|valley|ski|skiing|resort|"
        r"landscape|meadow|meadows|forest|forests|office|location)\b|"
        r"\b(?:french|swiss|italian|austrian)\s+alpine\b"
    ),
    "node": _compile(r"\b(?:network|graph|tree|cluster|failed|failing)\s+node\b|\bnode\s+(?:failure|failures)\b"),
    "python": _compile(r"\b(?:ball|burmese|reticulated)\s+python\b|\bpython\s+(?:snake|regius|reptile)\b"),
    "workday": _compile(r"\b(?:typical|normal|each|every|during\s+the|throughout\s+the)\s+workday\b|\bworkday\s+(?:morning|hours)\b"),
    "ruby": _compile(r"\b(?:ruby\s+(?:gemstone|jewel|jewellery|jewelry|red)|ruby\s+tuesday)\b"),
    "scala": _compile(r"\bscala\s+(?:salariale|mobile|musicale|di|del|della|a)\b|\bteatro\s+alla\s+scala\b"),
    "swift": _compile(r"\bswift\s+(?:action|response|reply|reaction|bird)\b|\b(?:taylor\s+swift|suzuki\s+swift)\b"),
    "azure": _compile(r"\bazure\s+(?:sky|skies|blue|colour|color)\b"),
    "docker": _compile(r"\b(?:docker|dock\s+worker)\s+(?:at|on)\s+the\s+(?:dock|docks|port)\b"),
    "react": _compile(r"\breact\s+(?:to|with|against|emotionally|chemically|fast|quickly)\b"),
    "angular": _compile(r"\bangular\s+(?:momentum|velocity|shape|face|acceleration)\b"),
    "vue": _compile(r"\b(?:vue\s+(?:sur|de|depuis|d'ensemble|aérienne|panoramique)|point\s+de\s+vue|belle\s+vue|à\s+vue)\b"),
    "flask": _compile(r"\b(?:hip|vacuum|laboratory|lab|thermos)\s+flask\b|\bflask\s+of\b"),
    "elixir": _compile(r"\belixir\s+(?:of\s+life|of\s+youth|potion|medicine)\b|\b(?:magic|magical)\s+elixir\b"),
    "airflow": _compile(r"\bairflow\s+(?:in\s+the\s+room|ventilation|cooling|hvac|air\s+conditioning)\b|\b(?:hvac|ventilation|cooling)\s+airflow\b"),
    "puppet": _compile(r"\bpuppet\s+(?:show|theatre|theater|government|regime)\b|\b(?:hand|sock)\s+puppet\b"),
    "playwright": _compile(r"\bplaywright\s+(?:theatre|theater|drama|play|plays|festival)\b|\b(?:theatre|theater)\s+playwright\b"),
    "selenium": _compile(r"\bselenium\s+(?:element|supplement|supplements|deficiency|toxicity)\b"),
    "git": _compile(r"\b(?:old|silly|stupid)\s+git\b"),
    "helm": _compile(r"\b(?:at|take|takes|taking)\s+the\s+helm\b|\bhelm\s+(?:helmet|casco)\b"),
    "prometheus": _compile(r"\bprometheus\s+(?:myth|mythology|titan|fire|movie|film)\b"),
    "apache": _compile(r"\bapache\s+(?:helicopter|helicopters|tribe|people|ah-64)\b"),
    "bash": _compile(r"\b(?:birthday|summer|party|big)\s+bash\b|\bbash\s+(?:on|someone|somebody)\b"),
    "packer": _compile(r"\bpacker\s+(?:warehouse|food|meat|packing)\b|\b(?:warehouse|food|meat)\s+packer\b"),
    "vault": _compile(r"\b(?:bank|burial|pole)\s+vault\b|\bvault\s+(?:ceiling|gymnastics)\b"),
    "looker": _compile(r"\b(?:good|great|real)\s+looker\b"),
    "redshift": _compile(r"\b(?:redshift\s+(?:cosmology|doppler|spectrum|galaxy|galaxies)|gravitational\s+redshift)\b"),
    "presto": _compile(r"\b(?:a|ci\s+vediamo|arrivederci)\s+presto\b|\bpresto\s+(?:music|tempo|magic)\b"),
    "superset": _compile(r"\bsuperset\s+(?:workout|exercise|exercises|gym|math|mathematics)\b"),
    "claude": _compile(r"\bclaude\s+(?:monet|debussy|levy|lelouch|françois|francois)\b"),
    "copilot": _compile(r"\b(?:airline|aircraft|flight|aviation)\s+copilot\b|\bcopilot\s+(?:aircraft|flight|first\s+officer)\b"),
    "confluence": _compile(r"\bconfluence\s+(?:of\s+(?:rivers|ideas|events|factors))\b"),
    "slack": _compile(r"\b(?:cut\s+(?:some|me)\s+slack|slack\s+off|economic\s+slack|slack\s+rope)\b"),
    "intercom": _compile(r"\bintercom\s+(?:system|doorbell|building|apartment)\b|\b(?:door|building)\s+intercom\b"),
    "stripe": _compile(r"\bstripe\s+(?:shirt|fabric|pattern|design|uniform)\b|\b(?:shirt|fabric)\s+stripe\b"),
    "sass": _compile(r"\b(?:sass\s+back|back\s+sass|sass\s+mouth)\b"),
    "tailwind": _compile(r"\btailwind\s+(?:aviation|cycling|flight|wind)\b|\b(?:strong|favourable|favorable)\s+tailwind\b"),
    "express": _compile(r"\bexpress\s+(?:yourself|consent|train|delivery|courier|shipping)\b|\b(?:train|courier|delivery)\s+express\b"),
    "android": _compile(r"\bandroid\s+(?:robot|science\s+fiction|sci-fi)\b"),
    "ios": _compile(r"\bios\s+(?:greece|greek|island|ferry)\b"),
    "flutter": _compile(r"\bflutter\s+(?:in\s+the\s+wind|wings|heart|heartbeat|eyelashes)\b"),
    "cassandra": _compile(r"\bcassandra\s+(?:mythology|prophetess|greek)\b"),
    "tableau": _compile(r"\btableau\s+(?:de\s+(?:bord|chasse|suivi|service)|noir|blanc|peinture)\b|\b(?:peindre|peint)\s+(?:un|le)\s+tableau\b"),
}

_POSITIVE = {
    "c": _compile(
        r"\b(?:ansi|embedded|objective)\s+c\b|\bc\s+(?:programming|language|developer|"
        r"engineer|code|coding|development)\b|\bc\s*(?:/|,|\bor\b|\band\b)\s*"
        r"(?:c\+\+|c#|python|java|go|rust|r)(?=\s|$|[,.;])|"
        r"\b(?:c\+\+|c#|python|java|go|rust|r)\s*(?:/|,|\bor\b|\band\b)\s*c\b"
    ),
    "teams": _compile(
        r"\bteams\s+(?:channels|meetings|meeting|chat|calls|calling|workspace|"
        r"integration|administration|voice|telephony)\b|\b(?:microsoft\s+365|office\s+365|"
        r"sharepoint|outlook|slack|zoom)\s*(?:,|/|\band\b|\bwith\b)\s*teams\b|"
        r"\b(?:collaboration|communication|video\s+conferencing)\s+(?:tool|platform|software)?"
        r"\s*(?:with|using|via)?\s*teams\b"
    ),
    "spring": _compile(
        r"\bspring\s+(?:boot|framework|mvc|cloud|security|data|batch|webflux)\b|"
        r"\b(?:java|jvm|kotlin|maven|gradle)\s+(?:developer|engineer|backend|framework|"
        r"application|stack)?\s*(?:and|with|using|/|,)?\s*spring\b"
    ),
    "chef": _compile(
        r"\bchef\s+(?:infra|habitat|automate|configuration|devops|infrastructure|"
        r"cookbook|cookbooks|recipe|recipes|client|server|workstation)\b|"
        r"\b(?:configuration\s+management|devops|infrastructure\s+as\s+code|iac|"
        r"ansible|puppet|terraform)\s+(?:with|and|using|/)?\s*chef\b"
    ),
    "excel": _compile(
        r"\bexcel\s+(?:spreadsheet|spreadsheets|workbook|workbooks|formula|formulas|"
        r"vba|power\s+query|pivot|office|microsoft\s+365)\b|"
        r"\bexcel\s*(?:,|/|\band\b)\s*(?:powerpoint|word|outlook)\b|"
        r"\b(?:spreadsheet|spreadsheets|workbook|vba|power\s+query|microsoft\s+office|"
        r"ms\s+office|office|powerpoint|word|outlook)\s*(?:,|/|\band\b|\bwith\b)\s*excel\b"
    ),
    "word": _compile(
        r"\bword\s+(?:document|documents|docx|vba|office|"
        r"microsoft\s+365)\b|\b(?:microsoft\s+office|ms\s+office|office|docx|"
        r"excel|powerpoint|outlook)\s*(?:,|/|\band\b|\bwith\b)\s*word\b"
    ),
    "outlook": _compile(
        r"\boutlook\s+(?:email|e-mail|calendar|exchange|mailbox|office|microsoft\s+365)\b|"
        r"\b(?:email|e-mail|calendar|exchange|microsoft\s+office|office|excel|word|"
        r"powerpoint)\s*(?:,|/|\band\b|\bwith\b)\s*outlook\b"
    ),
    "zoom": _compile(
        r"\bzoom\s+(?:meetings|meeting|rooms|room|webinar|webinars|video|conference|"
        r"conferencing|calls|call|sdk|api|workplace)\b|\b(?:video|video\s+conferencing|"
        r"webinar|virtual\s+meetings?)\s+(?:with|using|via|platform)?\s*zoom\b"
    ),
    "cursor": _compile(
        r"\bcursor\s+(?:ai|ide|editor|coding|code|programming|autocomplete)\b|"
        r"\b(?:ai|ide|code\s+editor|coding\s+editor)\s+(?:with|using|tool)?\s*cursor\b"
    ),
    "spark": _compile(
        rf"\b(?:apache\s+spark|pyspark|spark\s+(?:{_DATA}|streaming|scala|developer|"
        rf"engineer|cluster|job|jobs|application|framework)|spark\s+(?:with|and|/)\s+"
        rf"(?:scala|kafka|hadoop|python|sql)|(?:scala|kafka|hadoop|python)\s+(?:and|with|/)\s+spark)\b"
    ),
    "rust": _compile(
        rf"\brust\s+(?:{_LANGUAGE}|cargo|crate|crates|rustacean|memory\s+safety)\b|"
        rf"\b(?:{_LANGUAGE})\s+(?:in|with|using)\s+rust\b|\b(?:cargo|rustacean)\s+rust\b|"
        r"\brust\s*(?:,|/|\bor\b|\band\b)\s*(?:go|python|c\+\+|c#|java)\b|"
        r"\b(?:go|python|c\+\+|c#|java)\s*(?:,|/|\bor\b|\band\b)\s*rust\b"
    ),
    "go": _compile(
        rf"\bgo\s+(?:{_LANGUAGE}|goroutine|goroutines|module|modules)\b|"
        rf"\b(?:{_LANGUAGE})\s+(?:in|with|using)\s+go\b|"
        r"\b(?:knowledge|experience|proficiency|conoscenza|esperienza)\s+"
        r"(?:of|in|with|di|con)\s+go\b|\bgolang\b|"
        r"\bgo\s*(?:,|/|\bor\b|\band\b)\s*(?:rust|python|c\+\+|c#|java|r)\b|"
        r"\b(?:rust|python|c\+\+|c#|java|r)\s*(?:,|/|\bor\b|\band\b)\s*go\b"
    ),
    "r": _compile(
        rf"\br\s+(?:{_LANGUAGE}|{_DATA}|statistics|statistical|tidyverse|shiny|ggplot)\b|"
        rf"\b(?:{_LANGUAGE}|statistics|statistical)\s+(?:in|with|using)\s+r\b|"
        r"\b(?:knowledge|experience|proficiency|conoscenza|esperienza)\s+"
        r"(?:of|in|with|di|con)\s+r\b|\brstudio\b|"
        r"\br\s*(?:,|/|\bor\b|\band\b)\s*(?:python|sql|scala|go|rust)\b|"
        r"\b(?:python|sql|scala|go|rust)\s*(?:,|/|\bor\b|\band\b)\s*r\b"
    ),
    "java": _compile(r"\bjava\b"),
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
    "node": _compile(r"\bnode\s+(?:javascript|js|npm|backend|runtime|developer|engineer|framework)\b|\b(?:javascript|npm|backend|runtime)\s+(?:with|using|and)?\s*node\b"),
    "python": _compile(r"\bpython\b"),
    "workday": _compile(
        r"\bworkday\s+(?:hcm|financials?|studio|extend|tenant|integrations?|"
        r"consultant|developer|reporting|security|platform|releases?|orchestrate|"
        r"pro|domain|implementation)\b|\b(?:implementation|integrations?|"
        r"deployment|migration)\s+(?:of|for|with|on)?\s*workday\b"
    ),
    "ruby": _compile(r"\bruby\s+(?:on\s+rails|rails|gem|gems|rspec|jruby|programming|developer|engineer)\b"),
    "scala": _compile(r"\bscala\s+(?:programming|developer|engineer|jvm|sbt|akka|spark)\b|\b(?:jvm|sbt|akka|spark)\s+(?:with|and|using)?\s*scala\b"),
    "swift": _compile(r"\bswift\s+(?:ios|xcode|uikit|swiftui|objective-c|developer|programming|mobile)\b|\b(?:ios|xcode|uikit|swiftui|objective-c)\s+(?:with|and|using)?\s*swift\b"),
    "azure": _compile(r"\bazure\b"),
    "docker": _compile(r"\bdocker\b"),
    "react": _compile(r"\breact\b"),
    "angular": _compile(r"\bangular\s+(?:framework|cli|typescript|components?|developer|frontend|front-end)\b"),
    "vue": _compile(r"\bvue\s+(?:js|3|2|nuxt|vite|composition\s+api|developer|frontend)\b|\b(?:nuxt|vite|frontend|javascript)\s+(?:with|and|using)?\s*vue\b"),
    "flask": _compile(r"\bflask\s+(?:python|jinja|wsgi|api|framework|developer)\b|\bpython\s+(?:with|and|using)?\s*flask\b"),
    "elixir": _compile(r"\belixir\s+(?:erlang|phoenix|otp|beam|mix|programming|developer)\b"),
    "airflow": _compile(r"\bairflow\s+(?:dag|dags|scheduler|workflow|workflows|orchestration|data)\b|\bapache\s+airflow\b"),
    "puppet": _compile(r"\bpuppet\s+(?:configuration|manifest|manifests|module|modules|facter|devops|server)\b"),
    "playwright": _compile(r"\bplaywright\s+(?:test|tests|testing|browser|browsers|e2e|end-to-end|automation)\b"),
    "selenium": _compile(r"\bselenium\s+(?:webdriver|test|tests|testing|browser|automation|grid)\b"),
    "git": _compile(r"\bgit\b"),
    "helm": _compile(r"\bhelm\s+(?:chart|charts|kubernetes|release|releases|values\.yaml)\b"),
    "prometheus": _compile(r"\bprometheus\s+(?:monitoring|metrics|alertmanager|grafana|exporter)\b"),
    "apache": _compile(r"\bapache\s+(?:http|httpd|web\s+server|http\s+server)\b"),
    "bash": _compile(r"\bbash\s+(?:shell|script|scripts|scripting|terminal|zsh|linux)\b"),
    "packer": _compile(r"\bpacker\s+(?:image|images|template|templates|builder|builders|hcl|hashicorp)\b|\bhashicorp\s+packer\b"),
    "vault": _compile(r"\bvault\s+(?:secrets?|kv|token|tokens|policy|policies|hashicorp)\b|\bhashicorp\s+vault\b"),
    "looker": _compile(r"\blooker\s+(?:lookml|explore|explores|dashboard|dashboards|google\s+cloud|data|bi)\b"),
    "redshift": _compile(r"\bredshift\s+(?:cluster|clusters|sql|data\s+warehouse|database|spectrum)\b|\b(?:amazon|aws)\s+redshift\b"),
    "presto": _compile(r"\bpresto\s+(?:sql|trino|query|queries|connector|connectors|database)\b"),
    "superset": _compile(r"\bsuperset\s+(?:dashboard|dashboards|bi|sql|data|analytics)\b|\bapache\s+superset\b"),
    "claude": _compile(r"\bclaude\s+(?:ai|anthropic|llm|model|models|api|code)\b|\banthropic\s+claude\b"),
    "copilot": _compile(r"\bcopilot\s+(?:ai|coding|llm|github|microsoft|studio)\b|\b(?:github|microsoft)\s+copilot\b"),
    "confluence": _compile(r"\bconfluence\s+(?:atlassian|wiki|pages|spaces|jira|cloud|data\s+center)\b|\batlassian\s+confluence\b"),
    "slack": _compile(r"\bslack\b"),
    "intercom": _compile(r"\bintercom\s+(?:crm|customer|messaging|chat|support|api|integration)\b"),
    "stripe": _compile(r"\bstripe\b"),
    "sass": _compile(r"\bsass\s+(?:css|stylesheet|stylesheets|mixin|mixins|scss)\b|\bscss\b"),
    "tailwind": _compile(r"\btailwind\s+(?:css|utility|classes|config|frontend)\b"),
    "express": _compile(r"\bexpress\s+(?:js|node|node\.js|middleware|api|framework)\b|\bnode(?:\.js)?\s+(?:with|and|using)?\s*express\b"),
    "android": _compile(r"\bandroid\s+(?:sdk|kotlin|gradle|mobile|app|apps|developer|studio)\b"),
    "ios": _compile(r"\bios\s+(?:iphone|xcode|swift|mobile|app|apps|developer|sdk)\b|\b(?:iphone|xcode|swift)\s+(?:with|and|using)?\s*ios\b"),
    "flutter": _compile(r"\bflutter\s+(?:dart|widget|widgets|mobile|developer|app|apps)\b"),
    "cassandra": _compile(r"\bcassandra\s+(?:nosql|cql|database|cluster|clusters)\b|\bapache\s+cassandra\b"),
    "tableau": _compile(r"\btableau\b"),
}

_STRONG_ALIASES = {
    "go": frozenset({"golang"}),
    "r": frozenset({"rstudio"}),
    "nodejs": frozenset({"node.js", "nodejs"}),
    "spark": frozenset({"apache spark", "pyspark"}),
    "chef": frozenset({"chef infra", "chef habitat", "opscode chef"}),
    "oracle": frozenset({"oracle database", "oracle cloud"}),
    "snowflake": frozenset({"snowflake data cloud"}),
    "phoenix": frozenset({"apache phoenix"}),
    "cypress": frozenset({"cypress.io"}),
    "aurora": frozenset({"amazon aurora", "aws aurora", "aurora postgresql"}),
    "delphi": frozenset({"embarcadero delphi"}),
    "alpine": frozenset({"alpine linux", "alpine.js"}),
    "airflow": frozenset({"apache airflow"}),
    "apache": frozenset({"apache http server"}),
    "packer": frozenset({"hashicorp packer"}),
    "vault": frozenset({"hashicorp vault"}),
    "redshift": frozenset({"amazon redshift", "aws redshift"}),
    "superset": frozenset({"apache superset"}),
    "claude": frozenset({"claude ai"}),
    "copilot": frozenset({"microsoft copilot", "github copilot"}),
    "excel": frozenset({"microsoft excel", "ms excel"}),
    "teams": frozenset({"microsoft teams", "ms teams"}),
    "microsoft-word": frozenset({"microsoft word", "ms word"}),
    "microsoft-outlook": frozenset({"microsoft outlook"}),
    "sass": frozenset({"scss"}),
    "express": frozenset({"express.js", "expressjs"}),
    "cassandra": frozenset({"apache cassandra"}),
    "zoom": frozenset({"zoom meetings", "zoom rooms", "zoom workplace"}),
    "cursor": frozenset({"cursor ai", "cursor ide"}),
    "tailwind-css": frozenset({"tailwind css"}),
    "react": frozenset({"react.js"}),
    "vue": frozenset({"vue.js"}),
}


def _at(pattern: re.Pattern[str], finestra: str, start: int, end: int) -> bool:
    return any(
        match.start() <= end and match.end() - 1 >= start
        for match in pattern.finditer(finestra)
    )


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

    def _accept(self, candidato: _Candidate, testo: str, piegato: str) -> bool:
        if candidato.rule is None:
            return True
        lo = max(0, candidato.start - _CONTEXT_RADIUS)
        hi = min(len(testo), candidato.end + _CONTEXT_RADIUS + 1)
        finestra = piegato[lo:hi]
        start, end = candidato.start - lo, candidato.end - lo
        negativo = _NEGATIVE.get(candidato.rule)
        if negativo is not None and _at(negativo, finestra, start, end):
            return False
        if _strong(candidato):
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
        accettati = []
        for candidato in candidati:
            if self._accept(candidato, testo, piegato):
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

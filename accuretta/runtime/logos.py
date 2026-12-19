# SPDX-License-Identifier: AGPL-3.0-only
"""Matching a model maker's name to a vendored logo when no rule names one.

Moved out of bridge.py unchanged; bridge.py re-exports every name here.
"""
from __future__ import annotations

import json
import re
from accuretta.core.paths import ROOT


_LOGO_DIR = ROOT / "assets" / "vendor" / "lobe-icons"


_LOGO_INDEX: dict | None = None


def _match_logo(name: str) -> str:
    """A vendored logo for a maker we have no rule for ("LiquidAI", "Nous
    Research"): match its name, with a trailing AI / Labs / Research and the
    like dropped, against the logo files. "" when nothing fits."""
    global _LOGO_INDEX
    if _LOGO_INDEX is None:
        try:
            _LOGO_INDEX = {re.sub(r"[^a-z0-9]", "", p.stem.lower()): p.stem for p in _LOGO_DIR.glob("*.svg")}
        except OSError:
            _LOGO_INDEX = {}
    slug = re.sub(r"[^a-z0-9]", "", str(name or "").lower())
    for candidate in (slug, re.sub(r"(?:ai|labs?|research|inc|org|team|hf|community)$", "", slug)):
        if candidate and candidate in _LOGO_INDEX:
            return _LOGO_INDEX[candidate]
    return ""


# ---- MCP server logos ---------------------------------------------------------
# Brand logos for MCP servers: Simple Icons (assets/vendor/simple-icons: every logo
# under CC0 or a credit-only license) and the lobe-icons set the model menu uses. A
# server with no logo of its own shows the Model Context Protocol mark, never a
# look-alike.
_SI_DIR = ROOT / "assets" / "vendor" / "simple-icons"

MCP_LOGO_FALLBACK = "lobe-icons/mcp"

# Services people run MCP servers for: any word of a server's name, package or
# address can name them (subject to _MCP_PLAIN_WORDS). The other ~3,000 Simple
# Icons brands count only when they are the whole name, package or address (see
# _mcp_index), so a word inside a longer name doesn't pull in an unrelated logo.
_MCP_CURATED = frozenset("""
github gitlab bitbucket git stripe paypal square shopify notion linear figma atlassian jira confluence
trello asana clickup todoist airtable miro sentry supabase vercel cloudflare netlify neon postgresql mysql
mongodb redis sqlite elasticsearch docker kubernetes terraform hashicorp google googledrive googlemaps
googlecalendar gmail googlesheets googledocs googlecloud googleanalytics firebase youtube puppeteer brave
upstash zapier make n8n discord telegram whatsapp obsidian spotify reddit x dropbox box grafana datadog
pagerduty prometheus newrelic databricks neo4j prisma planetscale algolia contentful wordpress intercom
zendesk calendly hubspot mailchimp resend postman snyk jetbrains raycast duckduckgo wikipedia arxiv npm
pypi gitea circleci render railway flydotio digitalocean qdrant milvus framer webflow mermaid excalidraw
zoom stackoverflow gitbook clerk auth0 okta 1password bitwarden kagi brevo mixpanel posthog
""".split())

# Lobe-icons brands an MCP server can name. Simple Icons no longer carries
# Microsoft, AWS, Azure or OpenAI, and has no Exa, Firecrawl or Tavily.
_MCP_LOBE = {"openai", "microsoft", "aws", "azure", "exa", "firecrawl", "tavily", "bing", "anthropic",
             "ollama", "langchain", "huggingface", "perplexity", "jina", "mistral", "cohere", "deepseek",
             "qwen", "nvidia", "meta", "apple", "ibm", "grok", "minimax", "kimi", "snowflake"}

# Other spellings that name the same brand.
_MCP_ALIASES = {
    "postgres": "postgresql", "pg": "postgresql", "pgvector": "postgresql", "gdrive": "googledrive",
    "gmaps": "googlemaps", "gcal": "googlecalendar", "gsheets": "googlesheets", "gdocs": "googledocs",
    "gcp": "googlecloud", "bigquery": "googlecloud", "k8s": "kubernetes", "kubectl": "kubernetes",
    "mongo": "mongodb", "hf": "huggingface", "githubcopilot": "github", "gh": "github", "twitter": "x",
    "fly": "flydotio", "flyio": "flydotio", "elastic": "elasticsearch", "amazon": "aws", "bedrock": "aws",
    "xai": "grok", "claude": "anthropic", "chatgpt": "openai", "office365": "microsoft", "m365": "microsoft",
    "outlook": "microsoft", "teams": "microsoft", "onedrive": "microsoft", "sharepoint": "microsoft",
    "mssql": "microsoft", "azuredevops": "azure", "atlassianjira": "jira", "jsm": "atlassian",
}

# Brand names that are also everyday words ("box", "linear", "make"): they count
# only when they are the whole name, the whole package, or the web address.
_MCP_PLAIN_WORDS = {"x", "make", "box", "square", "render", "neon", "git", "zoom", "railway", "clerk",
                    "resend", "framer", "linear", "mermaid", "meta", "apple"}

# Words in names, packages and addresses that never name the brand.
_MCP_NOISE = {"mcp", "server", "servers", "modelcontextprotocol", "official", "remote", "sse", "http",
              "https", "stdio", "api", "npx", "uvx", "uv", "run", "node", "python", "py", "js",
              "ts", "latest", "y", "i", "rm", "the", "cli", "tool", "tools", "plugin", "io", "com", "app",
              "dev", "ai", "net", "org", "co", "www", "ghcr", "hub", "local", "my", "sdk", "connector",
              "integration", "bridge", "proxy", "client", "streamable", "v1", "v2", "v3", "beta", "main",
              "src", "dist", "index", "start", "stdin", "env", "e", "it", "pkg", "package", "registry",
              "npmjs"}

# Programs that only start a server: their name says nothing about its brand.
_MCP_RUNNERS = {"npx", "uvx", "uv", "docker", "podman", "node", "python", "python3", "py", "bun", "bunx",
                "deno", "pnpm", "pnpx", "yarn", "npm", "pipx", "cmd", "powershell", "pwsh", "bash", "sh"}

_MCP_LOGOS: dict | None = None
_MCP_INDEX: dict | None = None


def _mcp_logo_table() -> dict:
    global _MCP_LOGOS
    if _MCP_LOGOS is None:
        table = {slug: f"simple-icons/{slug}" for slug in _MCP_CURATED if (_SI_DIR / f"{slug}.svg").is_file()}
        for stem in _MCP_LOBE:
            if (_LOGO_DIR / f"{stem}.svg").is_file():
                table[stem] = f"lobe-icons/{stem}"
        _MCP_LOGOS = table
    return _MCP_LOGOS


def _mcp_index() -> dict:
    """Every shipped Simple Icons brand by its name ("godotengine", and "godot" for
    a name ending in Engine, Linux, Suite...; assets/vendor/simple-icons/index.json),
    minus brand names that are everyday server names (files, shell, task...)."""
    global _MCP_INDEX
    if _MCP_INDEX is None:
        try:
            keys = json.loads((_SI_DIR / "index.json").read_text(encoding="utf-8")).get("keys") or {}
            _MCP_INDEX = {k: f"simple-icons/{v}" for k, v in keys.items()
                          if isinstance(v, str) and (_SI_DIR / f"{v}.svg").is_file()}
        except (OSError, ValueError):
            _MCP_INDEX = {}
    return _MCP_INDEX


def _mcp_words(text: str) -> list[str]:
    return [w for w in re.split(r"[^a-z0-9]+", str(text or "").lower()) if w and w not in _MCP_NOISE
            and not w.isdigit()]


def _mcp_is_path(text: str) -> bool:
    """A script or file path ("server.py", ".\\tools\\x.js", "C:/mcp/run.exe"), not a package."""
    t = str(text or "")
    return bool(re.search(r"(?i)\.(?:py|pyw|js|mjs|cjs|ts|json|exe|sh|bat|cmd|ps1|jar|toml|ya?ml|dll)$", t)
                or re.match(r"^(?:\.{1,2}[\\/]|[A-Za-z]:[\\/]|/|~)", t) or "\\" in t)


def _mcp_host_words(text: str) -> list[str]:
    m = re.search(r"https?://([^/:?#\s]+)", str(text or ""), re.I)
    return _mcp_words(m.group(1).replace(".", " ")) if m else []


def _mcp_match(words: list[str], table: dict, whole: bool) -> str:
    """Longest run of neighbouring words first ("google drive" before "google")."""
    for size in (3, 2, 1):
        for i in range(len(words) - size + 1):
            key = "".join(words[i:i + size])
            key = _MCP_ALIASES.get(key, key)
            if key not in table:
                continue
            if key in _MCP_PLAIN_WORDS and not (whole and len(words) == size):
                continue
            return table[key]
    return ""


def mcp_server_logo(name: str = "", command: str = "", args=(), url: str = "") -> str:
    """The logo for an MCP server, as "<set>/<file>" under assets/vendor
    ("simple-icons/github", "lobe-icons/openai"), from its name, its command's
    package or image, and its web address; the MCP mark when none fits."""
    table = _mcp_logo_table()
    texts = [str(a) for a in (args or []) if isinstance(a, (str, int, float))]
    hosts = [w for t in [url, *texts] for w in [_mcp_host_words(t)] if w]
    runner = re.sub(r"(?i)\.(?:exe|cmd|bat)$", "", re.split(r"[\\/]", str(command or ""))[-1]).lower()
    sources = [_mcp_words(name)]
    sources += [_mcp_words(t) for t in ([] if runner in _MCP_RUNNERS else [command]) + texts
                if not re.match(r"(?i)https?://", t) and not t.startswith("-") and not _mcp_is_path(t)]
    for words in sources:
        hit = _mcp_match(words, table, whole=True)
        if hit:
            return hit
    for words in hosts:
        # an address names its brand outright (mcp.linear.app, api.githubcopilot.com)
        hit = _mcp_match(words[-1:] if len(words) > 1 else words, table, whole=True) \
            or _mcp_match(words, table, whole=True)
        if hit:
            return hit
    # Any other brand: only the whole name, a whole package or image, or an
    # address's main label ("godot", "pythonanywhere-mcp-server", "@blender/mcp").
    # A script or file the command runs is not a package: "x.py" is no X.
    index = _mcp_index()
    for words in sources + [w[-1:] if len(w) > 1 else w for w in hosts]:
        key = "".join(words)
        key = _MCP_ALIASES.get(key, key)
        if key in index:
            return index[key]
    return MCP_LOGO_FALLBACK

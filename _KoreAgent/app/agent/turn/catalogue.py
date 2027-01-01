"""Build a compact, turn-local menu from the *permitted* tool catalogue.

These are descriptions of services, not patterns to match against requests.
The chat model chooses a group via a native call. Newly registered skills get
a group automatically. No persistent active-tool selection is changed here.
"""
from collections import defaultdict

from sessions.tool_catalog import filter_local_payload, _registered_tool_description
from skills_catalog_builder import build_tool_definitions
from skill_manager import skill_manager
from web_tools_state import SEARCH_TOOLS

# Split large suites at existing API boundaries. A group is also a paging unit
# for schemas, including third-party skills which can grow without warning.
PAGE = 10
GROUPS = {
    "FileAccess Skill":           ("files", "Read, find and write local files and directories"),
    "DateTime Skill":             ("clock", "Local date, time and weekday"),
    "SystemInfo Skill":           ("system", "Live computer and runtime information"),
    "System One Decision Skill":  ("decision", "Score or classify supplied material"),
    "Tool Selection":             ("settings", "Inspect or manage saved skills and tool selections"),
    "Working Data":               ("working", "Read, filter, rank or transform stored conversation data"),
    "koredatagateway":            ("research", "Search downloaded news, books, reference and archived sources in KoreData"),
    "koreliveweb":                ("web", "Verify current facts using live public sources and official sites"),
    "korecomms":                  ("delivery", "Deliver a message only on explicit request"),
    "korecron":                   ("schedule", "Inspect or run scheduled jobs"),
    "koregraph":                  ("graph", "Read graph connections"),
    "koregraph_edit":             ("graph_edit", "Modify graph connections"),
}

SEARCH = {"koredata_research", "koredata_search", "koredata_search_recent",
          "koredata_get_full_text", "koredata_savedsearch_list", "koredata_savedsearch_run"}
READERS = {"working_data_list", "working_data_get", "working_data_inspect",
           "working_data_peek", "working_data_fetch_full_text", "working_data_query"}
DOCS = {"doc": "documents", "sheet": "spreadsheets", "pres": "presentations",
        "diag": "diagrams", "file": "document_files"}


def group(entry):
    name  = entry["name"]
    skill = entry.get("skill_name") or entry.get("origin") or "other"
    if name == "lookup_wikipedia":
        return "wikipedia", "Look up an encyclopedic summary on Wikipedia"
    if name == "get_page_links_text":
        return "link_text", "List website links in plain text"
    if skill == "koredatagateway" and name not in SEARCH:
        return "indexed_readers", "Read a particular indexed item, article, chunk or book"
    if skill == "FileAccess Skill" and name.startswith("folder_"):
        return "folders", "List, find or create directories"
    if skill == "Working Data" and name in READERS:
        return "read_results", "Inspect saved results or open a Working Data collection"
    if skill == "Working Data" and name in {"working_data_clear", "working_data_delete", "working_data_drop_where"}:
        return "remove_results", "Delete Working Data or remove selected rows"
    if skill == "koredocs":
        kind = name.split("_")[1] if "_" in name else "other"
        if kind == "sheet":
            if name.startswith(("koredocs_sheet_rows_", "koredocs_sheet_table_")):
                return "sheet_rows", "KoreDocs"
            if name.startswith(("koredocs_sheet_range_", "koredocs_sheet_cells_", "koredocs_sheet_named_")):
                return "sheet_cells", "KoreDocs"
        if kind in {"metadata", "folder", "folders"}:
            return "document_metadata", "KoreDocs"
        return DOCS.get(kind, "document_admin"), "KoreDocs"
    return GROUPS.get(skill, (skill, entry.get("description", "")[:90]))


class Menu:
    def __init__(self, entries, payload):
        self.groups = {}
        self.menu   = {}
        self.opened = []
        self.names  = set()
        self.defs   = {}
        buckets     = defaultdict(list)
        descriptions = {}
        for entry in entries:
            key, description = group(entry)
            buckets[key].append(entry["name"])
            descriptions.setdefault(key, description)
            self.names.add(entry["name"])
        for key, names in buckets.items():
            for pos in range(0, len(names), PAGE):
                label = key if not pos else f"{key}_{pos // PAGE + 1}"
                while label in self.groups:
                    label += "_next"
                page = names[pos:pos + PAGE]
                self.groups[label] = page
                hint = descriptions[key]
                if len(names) > PAGE or hint == "KoreDocs":
                    # Expose operations, not the full schema or repeated service prefixes.
                    hint += " " + ", ".join(n.removeprefix("koredocs_").removeprefix("working_data_")
                                            for n in page)
                self.menu[label] = hint
        if "web" in self.menu and not self.names & SEARCH_TOOLS:
            self.menu["web"] += ". Navigate from known URLs and follow links. No general search engine."
        self.payload = payload

    def selector(self):
        return dict(type="function", function=dict(
            name="open_tools",
            description="Choose one or two capabilities for the next step. Switch at any time. This loads schemas only.",
            parameters=dict(type="object", required=["groups"], additionalProperties=False, properties=dict(
                groups=dict(type="array", minItems=1, maxItems=2,
                            items=dict(type="string", enum=list(self.groups)))))))

    def select(self, groups):
        if (not isinstance(groups, list) or not 1 <= len(groups) <= 2
                or any(not isinstance(g, str) or g not in self.groups for g in groups)):
            raise ValueError("Choose one or two exact group names from the menu.")
        self.opened = list(dict.fromkeys(groups))
        return self.selected()

    def selected(self):
        names = [name for key in self.opened for name in self.groups[key]]
        # Readers are useful immediately after a search. Never inject the full
        # Working Data administration suite simply because a result exists.
        if "research" in self.opened:
            names.extend(["working_data_get", "working_data_fetch_full_text"])
        if any(key in DOCS.values() for key in self.opened):
            names.append("koredocs_file_get")
        return list(dict.fromkeys(name for name in names if name in self.names))

    def definitions(self, blocked):
        names   = [n for n in self.selected() if n not in blocked]
        missing = set(names) - self.defs.keys()
        if missing:
            local = filter_local_payload(self.payload, missing)
            for definition in build_tool_definitions(local):
                self.defs[definition["function"]["name"]] = definition
            for name in missing - self.defs.keys():
                tool = skill_manager.get_tool(name)
                if tool and tool.get("transport") == "http":
                    self.defs[name] = dict(type="function", function=dict(
                        name=name, description=_registered_tool_description(tool), parameters=tool["parameters"]))
        definitions = [self.defs[name] for name in names if name in self.defs]
        if self.groups:
            definitions.append(self.selector())
        return definitions

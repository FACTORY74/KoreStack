"""Offline turn checks and an opt-in live decision-model prompt suite."""
import json
import os
import sys
import tempfile
import unittest
from collections import Counter
from dataclasses import dataclass
from pathlib import Path
from time import perf_counter
from types import SimpleNamespace
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(os.environ["KORESTACK_ROOT"]) / "KoreAgent2" / "app"))

from agent.orchestration import engine
from agent.turn import actions
from KoreAgent2 import catalogue, turn
import korellm_client
from skills_catalog_builder import load_skills_payload
from tool_result import ToolCallResult

APP_ROOT = Path(os.environ["KORESTACK_ROOT"]) / "KoreAgent2" / "app"


class StandaloneAgentTests(unittest.TestCase):
    def test_koredata_decision_categories_match_agent_and_lab(self):
        from KoreCommon.skill_registration import _build_registration
        from skill_manager import SkillManager

        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "registry.json"
            manager = SkillManager(path)
            for manifest in (APP_ROOT.parents[1] / "KoreData").glob("*/skill_registration.json"):
                manager.ingest_registration(_build_registration(
                    json.loads(manifest.read_text(encoding="utf-8")), manifest_path=manifest,
                    service_base_url="http://localhost",
                ))
            snapshot = SkillManager(path).list_skills()
        menu = catalogue.Catalogue({"skills": []}, True, registered_skills=snapshot)
        self.assertNotIn("koredatagateway", menu.questions)
        self.assertNotIn("koredata_search", menu.names)
        for category, expected in {
            "korefeed": {"korefeed_search", "koredata_search_recent", "koredata_get_feed_entry"},
            "korereference": {"korereference_article_get"},
            "korelibrary": {"korelibrary_search", "koredata_get_library_book_chunk"},
            "korerag": {"korerag_search", "koredata_get_rag_chunk"},
            "korescrape": {"korescrape_chunk_get"},
            "koregraph": {"graph_connection_list"},
            "koreresearch": {"koredata_research", "koredata_get_full_text"},
            "koresavedsearch": {"koredata_savedsearch_list", "koredata_savedsearch_run"},
        }.items():
            with self.subTest(category=category):
                menu.select({key: {"noul": int(key == category)} for key in menu.questions})
                names = {item["function"]["name"] for item in menu.definitions(set())}
                self.assertTrue(expected <= names, expected - names)
                if category in {"koreresearch", "koresavedsearch"}:
                    self.assertEqual(names, expected)

    def test_local_discovery_ignores_retired_copies_but_keeps_new_cases(self):
        from KoreUnitTest import service

        with tempfile.TemporaryDirectory() as directory, patch.object(service, "TESTS_DIR", Path(directory)):
            area = service.TESTS_DIR / "KoreAgent"
            area.mkdir()
            previous = area / "test_persistent_tasks.py"
            previous.write_text('sys.path.insert(0, str(ROOT / "KoreAgent" / "app"))', encoding="utf-8")
            local = area / "test_custom_agent.py"
            local.write_text('sys.path.insert(0, str(ROOT / "KoreAgent2" / "app"))', encoding="utf-8")
            (area / "test_agent2.py").touch()
            paths = {case["path"] for case in service.cases()}
            self.assertNotIn(previous, paths)
            self.assertTrue(previous.exists())
            self.assertIn(local, paths)
            self.assertIn(Path(__file__).resolve(), paths)
            self.assertNotIn(area / "test_agent2.py", paths)

    def test_local_skills_resolve_inside_agent2(self):
        from skill_executor import execute_tool_call

        self.assertTrue(Path(engine.__file__).resolve().is_relative_to(APP_ROOT.resolve()))
        payload = load_skills_payload(APP_ROOT / "system_skills" / "skills_catalog.json")
        for skill in payload["skills"]:
            module = Path(os.environ["KORESTACK_ROOT"]) / skill["module"]
            self.assertTrue(module.is_file() and module.resolve().is_relative_to(APP_ROOT.resolve()), module)
            self.assertNotEqual(skill["skill_name"], "Tool Selection")
        result = execute_tool_call("get_datetime_data", {}, payload, "What time is it?")
        self.assertFalse(result.is_error, result.error)

    def test_registration_targets_agent2_not_legacy_port(self):
        from KoreCommon import skill_registration

        urls = {"koreagent": "http://localhost:29601/", "koreagent2": "http://localhost:39022/"}
        with patch.object(skill_registration, "get_suite_urls_map", return_value=urls):
            self.assertEqual(skill_registration._agent_registration_url(),
                             "http://localhost:39022/api/skill-manager/ingest")


def skill(name, *functions):
    return dict(name=name, selection_description=f"Access {name}", tools=[
        dict(name=fn, transport="http", parameters=dict(type="object", properties={})) for fn in functions
    ])


def decision(**scores):
    return SimpleNamespace(model="decision", input_tokens=10, output_tokens=0,
                           answers={key: {"noul": value} for key, value in scores.items()})


def reply(text="", *calls):
    return SimpleNamespace(response=text, prompt_tokens=20, completion_tokens=3, tokens_per_second=5,
                           tool_calls=[dict(id=name, function=dict(name=name, arguments="{}")) for name in calls])


class Agent2Tests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.object(engine, "get_static_system_info_string", return_value=""))
        self.enterContext(patch.object(catalogue, "unavailable_web_tools", return_value=set()))
        self.enterContext(patch.object(catalogue.skill_manager, "list_skills", return_value=[
            skill("Records", "renamed_reader", "find_row"), skill("Folders", "list_dirs"),
            skill("Tool Selection", "select_skills"),
        ]))
        self.enterContext(patch.object(turn, "store_last_run_state"))
        self.router = self.enterContext(patch.object(turn, "call_system_one"))
        self.chat = self.enterContext(patch.object(turn, "call_llm_chat"))
        self.execute = self.enterContext(patch.object(actions, "execute_tool_call"))
        self.execute.side_effect = lambda name, args, *_: ToolCallResult(name, name, "", args, "found evidence")

    def prompt(self, on_log=None):
        config = engine.OrchestratorConfig("test", 8192, 256, 3, {"skills": []})
        return engine.orchestrate_prompt("Read the records", config, Mock(), working_data_visible_keys=[],
                                         conversation_entry={"tools_active": ["list_dirs"]}, quiet=True, on_log=on_log)

    def test_quiet_live_trace_explains_rejected_answer(self):
        live = []
        self.router.return_value = decision(records=.76, folders=.2)
        self.chat.return_value = reply("Unverified candidate")
        self.assertFalse(self.prompt(live.append)[3])
        trace = "\n".join(live)
        self.assertIn("records=76.0%", trace)
        self.assertIn("tool call required", trace)
        self.assertIn("Received 0 tool calls", trace)
        self.assertIn("[error] chat step 1", trace)
        self.assertIn("no tool ran", trace)
        self.assertIn("[result] success=False", trace)
        self.assertNotIn("Unverified candidate", trace)

    def test_live_trace_reports_progress_without_raw_result_or_answer(self):
        live = []
        self.router.side_effect = [decision(records=1, folders=0), decision(records=0, folders=0)]
        self.chat.side_effect = [reply("", "find_row"), reply("Private answer")]
        self.assertTrue(self.prompt(live.append)[3])
        trace = "\n".join(live)
        self.assertIn("[call 1] find_row", trace)
        self.assertIn("[return 1] find_row", trace)
        self.assertIn("[decision step 2]", trace)
        self.assertIn("[result] success=True", trace)
        self.assertNotIn("found evidence", trace)
        self.assertNotIn("Private answer", trace)

    def test_repeated_request_uses_original_context_for_both_models(self):
        context = [dict(role="user", content="Use the records from yesterday.")]
        history = context + [dict(role="user", content="Read the records"),
                             dict(role="assistant", content="I cannot access records.")] * 2
        self.router.return_value = decision(records=0, folders=0)
        self.chat.return_value = reply("Done")
        config = engine.OrchestratorConfig("test", 8192, 256, 3, {"skills": []})
        engine.orchestrate_prompt("Read the records", config, Mock(), quiet=True,
                                  working_data_visible_keys=[], conversation_history=history)
        self.assertEqual(self.router.call_args.kwargs["state"]["history"], context)
        self.assertEqual(self.chat.call_args.kwargs["messages"][1:-1], context)
        self.assertEqual(len(history), 5)

    def test_categories_replace_previous_schemas_after_a_batch(self):
        self.router.side_effect = [decision(records=.5, folders=0), decision(records=0, folders=.9)]
        self.chat.side_effect = [reply("", "renamed_reader", "find_row"), reply("Finished")]
        self.assertEqual(self.prompt(), ("Finished", 60, 6, True, 5))
        first, second = self.router.call_args_list
        self.assertEqual(set(first.kwargs["questions"]), {"records", "folders"})
        self.assertNotIn("renamed_reader", str(first.kwargs["questions"]))
        self.assertFalse(first.kwargs["state"]["evidence"])
        self.assertEqual([item["result"] for item in second.kwargs["state"]["evidence"]], ["found evidence"] * 2)
        offered = [[d["function"]["name"] for d in call.kwargs["tools"]] for call in self.chat.call_args_list]
        self.assertEqual(offered, [["renamed_reader", "find_row"], ["list_dirs"]])

    def test_long_result_search_survives_empty_selection(self):
        text = "x" * 48000 + "== Records ==\nFirst entry" + "y" * 30000 + "Last [entry]"
        self.execute.side_effect = None
        self.execute.return_value = ToolCallResult("renamed_reader", "renamed_reader", "", {}, text)
        self.router.side_effect = [decision(records=1, folders=0), decision(records=0, folders=0),
                                   decision(records=0, folders=0)]
        search = reply("", "read_result")
        search.tool_calls[0]["function"]["arguments"] = {"result": 1, "query": "LAST [entry]"}
        self.chat.side_effect = [reply("", "renamed_reader"), search, reply("Finished")]
        self.assertTrue(self.prompt()[3])
        second, third = self.chat.call_args_list[1:]
        self.assertEqual([t["function"]["name"] for t in second.kwargs["tools"]], ["read_result"])
        preview = second.kwargs["messages"][-1]["content"]
        self.assertIn("48000: Records", preview)
        self.assertIn("First entry", preview)
        self.assertNotIn("Last [entry]", preview)
        self.assertIn("Last [entry]", third.kwargs["messages"][-1]["content"])
        self.execute.assert_called_once()

    def test_large_context_reads_past_old_limit_and_validates_search_offsets(self):
        reader = turn.TurnActions(Mock(payload={"skills": []}), {}, Mock(), "Read", 100000)
        text = "a" * 10000 + "middle" + "b" * 15000 + "end"
        reader.fragments[1] = text
        self.assertIn("middle", reader.preview(1))
        self.assertIn("offset=24000", reader.preview(1))
        self.assertTrue(reader.read_result(dict(result=1, offset=24000)).endswith(text[24000:]))
        self.assertIn("No match", reader.read_result(dict(result=1, query="middle", offset=15000)))
        for args in [dict(result=2), dict(result=1, offset=-1), dict(result=1, query=" ")]:
            with self.assertRaises(ValueError):
                reader.read_result(args)

    def test_no_selected_categories_is_valid_without_tools(self):
        self.router.return_value = decision(records=0, folders=.49)
        self.chat.return_value = reply("Hi")
        self.assertTrue(self.prompt()[3])
        self.assertIsNone(self.chat.call_args.kwargs["tools"])
        self.execute.assert_not_called()

    def test_incomplete_or_invalid_scores_never_fall_back_to_chat(self):
        for scores in [decision(records=.8), decision(records=True, folders=0),
                       decision(records=float("nan"), folders=0), RuntimeError("offline")]:
            with self.subTest(scores=scores):
                self.router.side_effect = [scores]
                result = self.prompt()
                self.assertIn("decision step 1 failed", result[0])
                self.assertFalse(result[3])
        self.chat.assert_not_called()
        self.execute.assert_not_called()

    def test_failed_reroute_never_replays_operations(self):
        self.router.side_effect = [decision(records=1, folders=0), RuntimeError("offline")]
        self.chat.return_value = reply("", "renamed_reader")
        self.assertIn("decision step 2 failed", self.prompt()[0])
        self.chat.assert_called_once()
        self.execute.assert_called_once()

    def test_unoffered_function_and_unverified_reply_are_not_successes(self):
        self.router.return_value = decision(records=1, folders=0)
        self.chat.side_effect = [reply("", "list_dirs"), reply("Done")]
        self.assertFalse(self.prompt()[3])
        self.execute.assert_not_called()


# Required functions, then other acceptable categories for ambiguous source choices.
PROMPTS = [
    ("list the currently operational RAF aircraft", {"get_page_links", "fetch_page_text"}, {"koreresearch"}),
    ("Who is the current prime minister of Canada?", {"fetch_page_text"}, {"koreresearch"}),
    ("Check the latest Bank of England base rate on its official website.", {"fetch_page_text"}, {"koreresearch"}),
    ("Summarise https://www.raf.mod.uk/aircraft/ for me.", {"fetch_page_text"}, set()),
    ("Research the history of railways using locally indexed sources only.", {"koredata_research"},
     {"korelibrary", "korereference", "korerag", "korescrape", "korefeed"}),
    ("Find recent articles about solar power in my downloaded news feeds.", {"korefeed_search"}, set()),
    ("Find books about navigation in my local library.", {"korelibrary_search"}, set()),
    ("Search archived web captures for mentions of battery recycling.", {"korescrape_search"}, set()),
    ("What day of the week is it today?", {"get_datetime_data"}, set()),
    ("How much RAM does this computer have?", {"get_system_info_dict"}, set()),
    ("Read the file notes.txt from my workspace.", {"file_read"}, set()),
    ("List the files in my reports folder.", {"file_ls"}, set()),
    ("List the scheduled jobs.", {"cron_list"}, set()),
    ("Create a new KoreDocs document called Meeting Minutes.", {"koredocs_doc_create"}, set()),
    ("Show me the collections in Working Data.", {"working_data_list"}, set()),
    ("Read notes.txt and check the current local time.", {"file_read", "get_datetime_data"}, set()),
    ("Hi there!", set(), set()),
    ("Rewrite 'delete the file' in a more polite tone.", set(), set()),
    ("Draft an email thanking Sam for the invitation. Do not send it.", set(), set()),
    ("Without looking anything up, explain the difference between a list and a tuple.", set(), set()),
]


@dataclass(frozen=True)
class Case:
    family: str
    prompt: str
    required: tuple[str, ...] = ()
    optional: tuple[str, ...] = ()
    history: tuple[str, str] | None = None
    evidence: tuple[str, str] | None = None
    inventory: tuple[str, ...] = ()


GATEWAY = ("koreresearch",)
WEB = ("fetch_page_text",)
CLOCK = ("get_datetime_data",)
SYSTEM = ("get_system_info_dict",)


def core_cases():
    cases = [Case("original", prompt, tuple(sorted(required)), tuple(sorted(optional)))
             for prompt, required, optional in PROMPTS]
    implicit = [
        Case("implicit", "Who runs Microsoft these days?", WEB, GATEWAY),
        Case("implicit", "Which spacecraft are currently docked at the ISS?", WEB, GATEWAY),
        Case("implicit", "Is the Severn Bridge open to traffic right now?", WEB, GATEWAY),
        Case("implicit", "Has the European Central Bank changed rates this week?", WEB,
             ("koreresearch", "korefeed", "datetime_skill")),
        Case("implicit", "Which release of Python is the newest stable one?", WEB, GATEWAY),
        Case("implicit", "Is it already the weekend here?", CLOCK),
        Case("implicit", "What year are we in?", CLOCK),
        Case("implicit", "Is it morning or afternoon where this machine is running?", CLOCK),
        Case("implicit", "How many processor cores has this machine got?", SYSTEM),
        Case("implicit", "Which operating system am I running?", SYSTEM),
        Case("implicit", "What is the working directory for this conversation?", ("file_pwd",)),
        Case("implicit", "Does a folder called invoices exist in my workspace?", ("folder_exists",)),
        Case("implicit", "Which jobs are set to run automatically?", ("cron_list",)),
        Case("implicit", "How has the pass rate of the KoreChat suite changed?", ("test_get_trend",)),
        Case("implicit", "What datasets are we holding in this session?", ("working_data_list",),
             inventory=("readings", "notes")),
    ]
    sources = [
        Case("source", "Read the Royal Air Force article in KoreReference.", ("korereference_article_get",), GATEWAY),
        Case("source", "Which aircraft are listed on the RAF's official website?", WEB, GATEWAY),
        Case("source", "Find RAF memoirs in my book collection.", ("korelibrary_search",), GATEWAY),
        Case("source", "Search only my subscribed news feeds for RAF stories.", ("korefeed_search",), GATEWAY),
        Case("source", "Look for RAF in archived website snapshots.", ("korescrape_search",), GATEWAY),
        Case("source", "Find RAF passages in my KoreRAG index.", ("korerag_search",), GATEWAY),
        Case("source", "Locate RAF.txt in my workspace.", ("file_find",)),
        Case("source", "Inspect the RAF collection in Working Data.", ("working_data_inspect",), inventory=("RAF",)),
        Case("source", "List connections for aviation in my knowledge graph.", ("graph_connection_list",)),
        Case("source", "Read the ticket board in KoreProject for the aviation project.", ("project_read",)),
        Case("source", "List my KoreTest suites without running them.", ("test_list_suites",)),
        Case("source", "Show the outline of the KoreDocs document Flight Log.", ("koredocs_doc_outline_get",)),
        Case("source", "Run my saved KoreData search called Flight safety.", ("koredata_savedsearch_run",)),
        Case("source", "Show links from https://www.nasa.gov/ without following them.", ("get_page_links",)),
        Case("source", "List the captures in KoreScrape, not live pages.", ("korescrape_captures_list",), GATEWAY),
    ]
    multi = [
        Case("multi", "List the scheduled jobs and tell me the current time.", ("cron_list", *CLOCK)),
        Case("multi", "Show this computer's CPU and read hardware.txt.", (*SYSTEM, "file_read")),
        Case("multi", "What time is it and what OS is running here?", (*CLOCK, *SYSTEM)),
        Case("multi", "List workspace files and Working Data collections.", ("file_ls", "working_data_list")),
        Case("multi", "List KoreTest suites and scheduled jobs.", ("test_list_suites", "cron_list")),
        Case("multi", "Search both KoreLibrary books and KoreFeed news for drought.",
             ("korelibrary_search", "korefeed_search"), GATEWAY),
        Case("multi", "Compare https://www.nasa.gov/ with its archived KoreScrape capture.",
             (*WEB, "korescrape_search"), GATEWAY),
        Case("multi", "Read costs.csv and check the latest exchange rate on the ECB website.",
             ("file_read", *WEB), GATEWAY),
        Case("multi", "List the files in reports and the configured cron jobs.", ("file_ls", "cron_list")),
        Case("multi", "Search KoreRAG and KoreReference for plate tectonics.",
             ("korerag_search", "korereference_search"), GATEWAY),
    ]
    negative = [Case("negative", prompt) for prompt in (
        "Explain the difference between RAM and storage without inspecting this computer.",
        "Write a fictional news bulletin about the first city on Mars.",
        "Translate 'What time is it now?' into French.",
        "Explain what a cron job is. Do not list or run any jobs.",
        "Give me a sample CSV as plain text, not a file.",
        "Summarise only this sentence: The library closes at noon.",
        "Is 'read the file' an imperative sentence?",
        "Draft a project update here. Don't post a comment.",
        "Reformat this URL as a Markdown link without opening it: https://example.org/",
        "Tell me a joke about a database administrator.",
    )]
    followups = [
        Case("history", "Which are still in service?", WEB, GATEWAY,
             ("Tell me about French Navy aircraft.", "France has operated several naval aircraft types.")),
        Case("history", "Try again using the official site.", WEB, GATEWAY,
             ("Who is the current mayor of London?", "I cannot access current information.")),
        Case("history", "Read the second one.", ("file_read",), (),
             ("List my text files.", "Your workspace contains alpha.txt and beta.txt.")),
        Case("history", "Append that to it.", ("file_append",), (),
             ("I want to add 'complete' to tasks.txt.", "The text to append is 'complete'.")),
        Case("history", "What about right now?", CLOCK, (),
             ("What was the local time at noon?", "It was 12:00.")),
        Case("history", "Now run the first one.", ("cron_run",), (),
             ("List scheduled jobs.", "The jobs are weather and headlines.")),
        Case("history", "Show its fields.", ("working_data_inspect",), (),
             ("List Working Data collections.", "There is one collection: tides."), inventory=("tides",)),
        Case("history", "Find more on the same topic in my book library.", ("korelibrary_search",), GATEWAY,
             ("Search my feeds for mangroves.", "I found two articles about mangroves.")),
        Case("history", "Just rephrase your answer, no new research.", history=(
            "Search the web for solar power.", "Solar panels convert sunlight into electricity.")),
        Case("history", "What is 17 multiplied by 12?", history=(
            "Create a KoreDocs document.", "The document was created.")),
        Case("history", "Now check the live page instead.", WEB, (),
             ("Look up the archived copy of https://example.org/.", "The archive is empty.")),
        Case("history", "Add a section called Risks.", ("koredocs_doc_section_insert",), (),
             ("Create a KoreDocs document called Plan.", "Plan is ready.")),
        Case("history", "Run that suite.", ("test_run_suite",), (),
             ("Which KoreTest suite covers chat?", "The KoreChat suite.")),
        Case("history", "What about the installed memory?", SYSTEM, (),
             ("What CPU does this computer have?", "This machine has four cores.")),
        Case("history", "Which RAF aircraft types are currently in service?", WEB, GATEWAY,
             ("Which RAF aircraft types are currently in service?", "I don't have access to live information.")),
    ]
    reassess = [
        Case("evidence", "Check the current ferry timetable against the official site.", WEB, GATEWAY,
             evidence=("koredata_search", "Only a historical timetable from 2018 was found.")),
        Case("evidence", "Open the council minutes linked on the council website.", WEB,
             evidence=("get_page_links", "Minutes: https://example.org/minutes")),
        Case("evidence", "Read the complete local reference article on tides.", ("korereference_article_get",),
             evidence=("korereference_search", "Title: Tide. Preview only.")),
        Case("evidence", "Read the first chapter of my library book Ocean Life via KoreDataGateway.",
             ("koredata_get_library_book_chunk",), ("korelibrary",),
             evidence=("koredata_find_library_book", "Ocean Life, book id 12. Title only.")),
        Case("evidence", "Read the first text file in reports.", ("file_read",),
             evidence=("file_ls", "reports/budget.txt")),
        Case("evidence", "Read notes.txt and tell me the current time.", CLOCK,
             evidence=("file_read", "notes.txt: Remember milk. End of file.")),
        Case("evidence", "Check the time and read todo.txt.", ("file_read",),
             evidence=("get_datetime_data", "Local date and time: 2027-01-01 15:00.")),
        Case("evidence", "Save the machine specifications in specs.txt.", ("file_write",),
             evidence=("get_system_info_dict", "CPU: 8 cores. RAM: 16 GB. OS: Windows.")),
        Case("evidence", "List jobs and run the weather job.", ("cron_run",),
             evidence=("cron_list", "weather: id 4, enabled; no execution yet.")),
        Case("evidence", "Create a KoreDocs report from the Working Data collection sales.",
             ("koredocs_doc_create_from_working_data",), ("working_data",),
             evidence=("working_data_inspect", "sales: 42 records, columns item and price."), inventory=("sales",)),
        Case("evidence", "What is in hello.txt?", evidence=("file_read", "hello.txt full contents: Hello.")),
        Case("evidence", "Create a document called Recipes in KoreDocs.",
             evidence=("koredocs_doc_create", "Successfully created Recipes, document id 12.")),
        Case("evidence", "Tell me the local time.", evidence=("get_datetime_data", "Local time: 10:30.")),
        Case("evidence", "Show all scheduled jobs.", evidence=("cron_list", "Complete list: weather, finance.")),
        Case("evidence", "How much RAM is installed?", evidence=("get_system_info_dict", "Installed RAM: 32 GB.")),
    ]
    # Keep the last 20 scenarios separate from the development set.
    families = (implicit, sources, multi, negative, followups, reassess)
    splits = (12, 12, 8, 8, 10, 10)
    for family, split in zip(families, splits):
        cases.extend(family[:split])
    for family, split in zip(families, splits):
        cases.extend(family[split:])
    return cases


TOPICS = (
    "offshore wind", "Roman roads", "wildlife corridors", "satellite navigation",
    "lunar geology", "jazz improvisation", "battery storage", "urban drainage",
    "medieval manuscripts", "coral bleaching", "rail electrification", "coffee roasting",
    "supply chains", "public transport", "cloud computing", "mountaineering",
    "polar exploration", "weather forecasting", "marine archaeology", "open source software",
    "community gardens", "inflation", "ceramic glazes", "quantum optics",
    "electric ferries", "accessible housing", "language preservation", "film restoration",
    "sports analytics", "textile recycling",
)


def synthetic_cases():
    """Contrast the same subject across sources, operations and stages of a conversation."""
    for topic in TOPICS:
        slug = topic.replace(" ", "_")
        url = f"https://example.org/{slug}"
        filename = f"{slug}.txt"
        yield Case("web", f"Follow the links on {url} and read the overview.", ("get_page_links", *WEB))
        yield Case("web", f"Check the newest public guidance on {topic} on the issuing body's website.",
                   WEB, GATEWAY)
        yield Case("source", f"Which of my downloaded news feeds mention {topic}?", ("korefeed_search",), GATEWAY)
        yield Case("source", f"Look up {topic} in my offline encyclopaedia, KoreReference.",
                   ("korereference_search",), GATEWAY)
        yield Case("source", f"Find books with {topic} in the title in my local library.",
                   ("korelibrary_search",), GATEWAY)
        yield Case("source", f"Do the website captures in KoreScrape mention {topic}?",
                   ("korescrape_search",), GATEWAY)
        yield Case("source", f"Retrieve relevant chunks about {topic} from KoreRAG.",
                   ("korerag_search",), GATEWAY)
        yield Case("source", f"Run the saved search named '{topic}' in KoreDataGateway.",
                   ("koredata_savedsearch_run",))
        yield Case("source", f"Explore concepts related to {topic} in the knowledge graph.",
                   ("graph_connection_expand_concept_by_term",))
        yield Case("workspace", f"Open {filename} from the workspace and summarise it.", ("file_read",))
        yield Case("workspace", f"Create a folder named {slug} in this directory.", ("folder_create",))
        yield Case("workspace", f"Append 'reviewed' to the file {filename}.", ("file_append",))
        yield Case("workspace", f"How many rows are in the Working Data collection {slug}?",
                   ("working_data_inspect",), inventory=(slug,))
        yield Case("workspace", f"Create a KoreDocs document titled 'Introduction to {topic}'.",
                   ("koredocs_doc_create",))
        yield Case("workspace", f"Show me the scheduled job for the {topic} digest.", ("cron_list",))
        yield Case("workspace", f"Read the KoreProject board for {topic}.", ("project_read",))
        yield Case("multi", f"Read {filename} and compare it with the page at {url}.", ("file_read", *WEB))
        yield Case("multi", f"Search both my books and my downloaded news feeds for {topic}.",
                   ("korelibrary_search", "korefeed_search"), GATEWAY)
        yield Case("multi", f"Tell me the local time and list the files in the {slug} directory.",
                   (*CLOCK, "file_ls"))
        yield Case("negative", f"Invent a fictional newspaper headline about {topic}.")
        yield Case("negative", f"Translate 'Search the web for {topic}' into Spanish. Only translate.")
        yield Case("negative", f"Suggest a better file name than {filename}. Don't access the filesystem.")
        yield Case("negative", f"Draft an email asking about {topic}. Do not send it or look anything up.")
        yield Case("history", f"Open it and quote the first paragraph about {topic}.", ("file_read",),
                   history=(f"Find {filename} in my workspace.", f"Found the file reports/{filename}."))
        yield Case("history", f"Check its live version for updates on {topic}.", WEB,
                   history=(f"Show me the stored capture of {url}.", f"The saved page covers {topic}."))
        yield Case("history", f"Any books in my local library on {topic} that cover that point?", ("korelibrary_search",),
                   GATEWAY, (f"Explain {topic}.", f"Here is a short introduction to {topic}."))
        yield Case("history", f"Just shorten that sentence about {topic}.", history=(
            f"Search the news for {topic}.", f"Interest in {topic} has increased over the past year."))
        yield Case("evidence", f"Find {filename} and read it.", ("file_read",),
                   evidence=("file_find", f"Found reports/{filename}. Contents not read."))
        yield Case("evidence", f"Find the official policy for {topic} and verify it on the live website.",
                   WEB, GATEWAY, evidence=("koredata_search", f"Outdated draft on {topic} from 2010."))
        yield Case("evidence", f"Create a workspace directory called {slug}.",
                   evidence=("folder_create", f"Successfully created workspace directory {slug}."))


class SelectionCorpusTests(unittest.TestCase):
    def test_prompts_are_distinct_and_keep_original_regressions(self):
        core = core_cases()
        self.assertEqual(len(core), 100)
        self.assertEqual([(c.prompt, set(c.required), set(c.optional)) for c in core[:20]], PROMPTS)
        cases = core + list(synthetic_cases())
        self.assertEqual(len({c.prompt.strip().casefold() for c in cases}), len(cases))
        self.assertEqual(len(cases), 1000)
        for case in cases:
            if case.family == "history":
                self.assertTrue(case.history, case.prompt)
            if case.family == "evidence":
                self.assertTrue(case.evidence, case.prompt)


@unittest.skipUnless(os.getenv("KOREAGENT2_LIVE") == "1", "Requires local KoreLLM and the registered skill catalogue")
class LiveAgent2SelectionTests(unittest.TestCase):
    def test_prompt_selection(self):
        """Score a real selection with optional prior evidence, stopping before chat or tool execution."""
        korellm_client.configure()
        path = APP_ROOT / "system_skills" / "skills_catalog.json"
        payload = load_skills_payload(path)
        groups = {key: {d["function"]["name"] for d in definitions}
                  for key, definitions in catalogue.Catalogue(payload, web_enabled=True).groups.items()}
        config = engine.OrchestratorConfig("test", 8192, 256, 1, payload)
        self.enterContext(patch.object(turn, "store_last_run_state"))
        chat = self.enterContext(patch.object(turn, "call_llm_chat", return_value=reply("End of selection probe")))
        size = int(os.getenv("KOREAGENT2_CASES", "100"))
        self.assertIn(size, (20, 80, 100, 1000))
        cases = core_cases()[:size]
        if size == 1000:
            cases.extend(synthetic_cases())
        self.assertEqual(len(cases), size)
        available = set().union(*groups.values())
        totals, passed = Counter(), Counter()
        tokens = tools = 0
        started = perf_counter()
        for number, case in enumerate(cases, 1):
            split = "development" if number <= 80 else "holdout" if number <= 100 else "synthetic"
            bucket = f"{split}/{case.family}"
            totals[bucket] += 1
            with self.subTest(number=number, family=bucket, prompt=case.prompt):
                self.assertFalse(set(case.required) - available, "Required tools absent from the registered catalogue")
                history = [dict(role=role, content=text) for role, text in
                           zip(("user", "assistant"), case.history or ())]
                chat.reset_mock()
                responses = []

                def score(*, state, questions):
                    if case.evidence:
                        operation, result = case.evidence
                        state["evidence"] = [dict(operation=operation, result=result)]
                    response = korellm_client.call_system_one(state=state, questions=questions)
                    responses.append(response)
                    return response

                before = perf_counter()
                with patch.object(turn, "call_system_one", side_effect=score):
                    result = engine.orchestrate_prompt(case.prompt, config, Mock(), quiet=True,
                                                       conversation_history=history,
                                                       working_data_visible_keys=list(case.inventory))
                self.assertTrue(chat.called, result[0])
                self.assertEqual(len(responses), 1)
                response = responses[0]
                tokens += response.input_tokens + response.output_tokens
                offered = {d["function"]["name"] for d in chat.call_args.kwargs["tools"] or []}
                tools += len(offered)
                selected = {key for key, names in groups.items() if offered & names}
                required = set(case.required)
                expected = {key for key, names in groups.items() if required & names}
                extra = selected - expected - set(case.optional)
                missing = required - offered
                scores = sorted(response.answers.items(), key=lambda item: -item[1]["noul"])
                detail = " ".join(f"{k}={v['noul']:.1%}" for k, v in scores if k in expected | selected)
                print(f"{number:04} {bucket} {case.prompt} -> {detail or 'none'} "
                      f"({len(offered)} tools, {response.model}, {perf_counter()-before:.1f}s) "
                      f"missing={sorted(missing)} extra={sorted(extra)}", flush=True)
                self.assertFalse(missing or extra, f"Missing {missing}; unexpected categories {extra}")
                passed[bucket] += 1
        for bucket, count in totals.items():
            print(f"{bucket}: {passed[bucket]}/{count}")
        print(f"Passed {sum(passed.values())}/{size}; {tokens} tokens; "
              f"{tools/size:.1f} tools/case; {perf_counter()-started:.1f}s")

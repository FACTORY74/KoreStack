"""Integration regressions for current agent, Working Data and LiveWeb interfaces."""
import json
import urllib.error
import os
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

CODE_DIR = Path(os.environ["KORESTACK_ROOT"]) / "KoreAgent" / "app"
sys.path.insert(0, str(CODE_DIR))

from agent.tool_runtime import loop as tool_loop_module
from agent.tool_runtime.guards import extract_graph_connection_batch_from_text, is_unsubmitted_graph_batch
from agent.orchestration.history import ConversationHistory
from input_layer import koreconv_input
from sessions.runtime import bind_session, get_active_session_id
from sessions.service import SessionService
from working_data import (
    build_persisted_working_data_payload, get_working_data_value, hydrate_working_data,
    working_data_clear, working_data_save,
)
from system_skills.FileAccess.file_access_skill import file_read, folder_create
from system_skills.SystemInfo.system_info_skill import get_system_info_string
from agent.tool_runtime.loop import _derive_auto_working_data_key
from agent.tool_runtime.recovery import normalize_tool_request
from conversation_state import decode_background_context, encode_background_context
from skill_executor import execute_tool_call
from skills_catalog_builder import build_tool_definitions, load_skills_payload
from system_skills.FileAccess.file_access_skill import file_write
from system_skills.WorkingData.collections import service as datasets_module
from system_skills.WorkingData.collections import store as datasets_store
from system_skills.WorkingData.collections.service import (
    auto_route_tool_result, clear_session_datasets, dataset_drop_where, dataset_expand_full_text,
    dataset_filter, dataset_get, dataset_inspect, dataset_list, dataset_rename, dataset_save,
    dataset_write_koredoc, get_persisted_collections_payload, restore_persisted_datasets,
)
from tool_result import ToolCallResult
from KoreCommon.skill_registration import _build_registration, register_manifest
from skill_manager import SkillManager
from KoreLiveWeb.app.web_fetch import fetch_page_text
from KoreLiveWeb.app.web_search_ddg import search_web


class RegressionTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.skills_payload = load_skills_payload(CODE_DIR / "system_skills" / "skills_catalog.json")

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.enterContext(patch.dict(os.environ, KORE_SUITE_DATAUSER=tmp.name))
        self.enterContext(patch("KoreCommon.datauser_fs.get_datauser_root", return_value=self.root))
        self.enterContext(patch("KoreDocs.app.documents.korefile.service.list_files", return_value=[]))
        self.enterContext(patch.object(datasets_store, "_DB_PATH", self.root / "datasets.db"))
        self.enterContext(patch.object(datasets_module, "_SESSION_DATASETS", {}))
        datasets_store.init_db()
        self.addCleanup(working_data_clear, "test_session")

    def test_extract_graph_connection_batch_from_final_answer(self) -> None:
        text = '\n[\n  ["Office for Budget Responsibility", "reports_to", "U.K. Government"],\n  {"subject": "HM Treasury", "predicate": "reports_to", "object": "U.K. Government"}\n]\n'
        connections = extract_graph_connection_batch_from_text(text)
        self.assertEqual(connections, [{'start': 'Office for Budget Responsibility', 'connection': 'reports_to', 'end': 'U.K. Government'}, {'start': 'HM Treasury', 'connection': 'reports_to', 'end': 'U.K. Government'}])

    def test_graph_write_guard_forces_tool_call_for_printed_triples(self) -> None:
        calls: list[tuple[str, dict]] = []

        class _DummyLogger:

            def log(self, _message: str='') -> None:
                pass

            def log_file_only(self, _message: str='') -> None:
                pass

            def log_section(self, _title: str) -> None:
                pass

            def log_section_file_only(self, _title: str) -> None:
                pass

        class _FakeResult:

            def __init__(self, response: str, tool_calls: list | None=None) -> None:
                self.response = response
                self.message = {'content': response}
                self.finish_reason = 'tool_calls' if tool_calls else 'stop'
                self.prompt_tokens = 10
                self.completion_tokens = 5
                self.tokens_per_second = 1.0
                self.tool_calls = tool_calls or []
        responses = [
            _FakeResult('[["A", "reports_to", "B"]]'),
            _FakeResult('', [{'function': {
                'name': 'graph_connection_create_many',
                'arguments': {'connections': [{'start': 'A', 'connection': 'reports_to', 'end': 'B'}]},
            }}]),
            _FakeResult('Added to graph.'),
        ]

        def fake_call_llm_chat(**_kwargs):
            return responses.pop(0)

        def fake_execute_tool_call(func_name, arguments, *_args):
            calls.append((func_name, arguments))
            return ToolCallResult(tool=func_name, function=func_name, module='mcp_client', arguments=arguments, result={'accepted': 1, 'errors': []})
        config = SimpleNamespace(resolved_model='test-model', max_iterations=3, num_ctx=8192, skills_payload={'skills': []})
        tool_defs = [{'type': 'function', 'function': {'name': 'graph_connection_create_many', 'description': 'Create graph connections', 'parameters': {'type': 'object', 'properties': {}}}}]
        messages = [{'role': 'system', 'content': 'system'}, {'role': 'user', 'content': 'add these triples to the graph'}]
        context_map = [{'round': 0, 'role': 'sys', 'label': 'system', 'chars': 6, 'auto_key': None, 'msg_idx': 0}, {'round': 0, 'role': 'user', 'label': 'prompt', 'chars': 32, 'auto_key': None, 'msg_idx': 1}]
        with patch.object(tool_loop_module, 'execute_tool_call', side_effect=fake_execute_tool_call):
            final_response, _prompt_tokens, _completion_tokens, run_success, _tps, tool_outputs = tool_loop_module.run_tool_loop(config=config, messages=messages, tool_defs=tool_defs, catalog_gates={}, context_map=context_map, user_prompt='add these triples to the graph', logger=_DummyLogger(), quiet=True, call_llm_chat=fake_call_llm_chat, stop_requested=lambda: False, clear_stop=lambda: None)
        self.assertTrue(run_success)
        self.assertEqual(final_response, 'Added to graph.')
        self.assertEqual(len(tool_outputs), 1)
        self.assertEqual(calls[0][0], 'graph_connection_create_many')
        self.assertEqual(calls[0][1], {'connections': [{'start': 'A', 'connection': 'reports_to', 'end': 'B'}]})

    def test_tool_limit_synthesis_preserves_requested_json_schema(self) -> None:
        class _DummyLogger:

            def log(self, _message: str='') -> None:
                pass

            def log_file_only(self, _message: str='') -> None:
                pass

            def log_section(self, _title: str) -> None:
                pass

            def log_section_file_only(self, _title: str) -> None:
                pass

        class _FakeResult:

            def __init__(self, response: str, tool_calls: list | None=None) -> None:
                self.response = response
                self.message = {'content': response}
                self.finish_reason = 'tool_calls' if tool_calls else 'stop'
                self.prompt_tokens = 10
                self.completion_tokens = 5
                self.tokens_per_second = 1.0
                self.tool_calls = tool_calls or []

        tool_call = {
            'id': 'call-1',
            'type': 'function',
            'function': {'name': 'probe_tool', 'arguments': '{}'},
        }
        responses = [
            _FakeResult('', [tool_call]),
            _FakeResult('{"status":"continue","summary":"One step done","next_action":"Continue"}'),
        ]
        requests = []

        def fake_call_llm_chat(**kwargs):
            requests.append([dict(message) for message in kwargs['messages']])
            return responses.pop(0)

        def fake_execute_tool_call(func_name, arguments, *_args):
            return ToolCallResult(
                tool=func_name,
                function=func_name,
                module='test',
                arguments=arguments,
                result={'ok': True},
            )

        config = SimpleNamespace(
            resolved_model='test-model',
            max_iterations=2,
            num_ctx=8192,
            skills_payload={'skills': []},
        )
        tool_defs = [{
            'type': 'function',
            'function': {'name': 'probe_tool', 'description': 'Probe', 'parameters': {'type': 'object'}},
        }]
        messages = [
            {'role': 'system', 'content': 'system'},
            {'role': 'user', 'content': 'Return a task checkpoint as JSON.'},
        ]
        context_map = [
            {'round': 0, 'role': 'sys', 'label': 'system', 'chars': 6, 'auto_key': None, 'msg_idx': 0},
            {'round': 0, 'role': 'user', 'label': 'prompt', 'chars': 38, 'auto_key': None, 'msg_idx': 1},
        ]

        with patch.object(tool_loop_module, 'execute_tool_call', side_effect=fake_execute_tool_call):
            final_response, _, _, successful, _, _ = tool_loop_module.run_tool_loop(
                config=config,
                messages=messages,
                tool_defs=tool_defs,
                catalog_gates={},
                context_map=context_map,
                user_prompt='Return a task checkpoint as JSON.',
                logger=_DummyLogger(),
                quiet=True,
                call_llm_chat=fake_call_llm_chat,
                stop_requested=lambda: False,
                clear_stop=lambda: None,
            )

        self.assertTrue(successful)
        self.assertIn('"status":"continue"', final_response)
        self.assertIn('Follow the exact output format or schema', requests[1][-1]['content'])
        self.assertIn('return the required JSON fields', requests[1][-1]['content'])

    def test_execute_tool_call_runs_datetime(self) -> None:
        result = execute_tool_call(tool_name='get_datetime_data', arguments={}, skills_payload=self.skills_payload)
        self.assertEqual(result['function'], 'get_datetime_data')
        self.assertIsNotNone(result['result'])
        self.assertNotIn('error', str(result['result']).lower())

    def test_build_tool_definitions_has_entries(self) -> None:
        tool_defs = build_tool_definitions(self.skills_payload)
        self.assertGreater(len(tool_defs), 0)
        for tool in tool_defs:
            self.assertEqual(tool['type'], 'function')
            self.assertIn('name', tool['function'])
            self.assertIn('parameters', tool['function'])
            self.assertEqual(tool['function']['parameters']['type'], 'object')

    def test_normalize_tool_request_adapts_saved_search_name_alias(self) -> None:
        func_name, arguments, note = normalize_tool_request('koredata_savedsearch_run', {'saved_search_name': 'AINews'})
        self.assertEqual(func_name, 'koredata_savedsearch_run')
        self.assertEqual(arguments, {'name': 'AINews'})
        self.assertIn('`saved_search_name` -> `name`', note or '')

    def test_normalize_tool_request_keeps_canonical_saved_search_name(self) -> None:
        _, arguments, note = normalize_tool_request('koredata_savedsearch_run', {'name': 'AINews'})
        self.assertEqual(arguments, {'name': 'AINews'})
        self.assertIsNone(note)

    def test_normalize_tool_request_rejects_conflicting_saved_search_names(self) -> None:
        with self.assertRaisesRegex(ValueError, 'conflicting `name` and `saved_search_name`'):
            normalize_tool_request('koredata_savedsearch_run', {'name': 'AINews', 'saved_search_name': 'DevNews'})

    def test_normalize_tool_request_leaves_unmapped_tool_arguments_untouched(self) -> None:
        _, arguments, note = normalize_tool_request('koredata_search', {'saved_search_name': 'AINews'})
        self.assertEqual(arguments, {'saved_search_name': 'AINews'})
        self.assertIsNone(note)

    def test_fetch_page_text_query_mode_falls_back_to_raw_page_text(self) -> None:
        html_text = '<html><body>unused</body></html>'
        body_text = '# BBC News\n\n### First headline from the page\n\nA paragraph with enough words to survive extraction and give the caller usable page content.\n\n### Second headline from the page\n\nAnother paragraph with enough words to survive extraction and keep the page useful.'
        with patch('KoreLiveWeb.app.web_fetch._fetch_html', return_value=(html_text, 'https://www.bbc.co.uk/news')):
            with patch('KoreLiveWeb.app.web_fetch._extract_content', return_value=('BBC News', body_text)):
                with patch('KoreLiveWeb.app.web_fetch._get_active_model', return_value='gpt-oss:20b'):
                    with patch('KoreLiveWeb.app.web_fetch._get_active_num_ctx', return_value=131072):
                        with patch('KoreLiveWeb.app.web_fetch._call_llm_chat', return_value=SimpleNamespace(response='Not found on this page.')):
                            result = fetch_page_text(url='https://news.bbc.co.uk', max_words=400, timeout_seconds=30, query='headlines')
        self.assertEqual(result['status'], 'ok')
        result = result['content']
        self.assertIn('# BBC News', result)
        self.assertIn('### First headline from the page', result)
        self.assertIn('### Second headline from the page', result)
        self.assertNotEqual(result.strip(), 'Not found on this page.')

    def test_fetch_page_text_query_miss_returns_large_raw_fallback(self) -> None:
        html_text = '<html><body>unused</body></html>'
        long_body = ' '.join((f'word{i}' for i in range(3000)))
        with patch('KoreLiveWeb.app.web_fetch._fetch_html', return_value=(html_text, 'https://example.com/stats')):
            with patch('KoreLiveWeb.app.web_fetch._extract_content', return_value=('Stats Page', long_body)):
                with patch('KoreLiveWeb.app.web_fetch._get_active_model', return_value='gpt-oss:20b'):
                    with patch('KoreLiveWeb.app.web_fetch._get_active_num_ctx', return_value=131072):
                        with patch('KoreLiveWeb.app.web_fetch._call_llm_chat', return_value=SimpleNamespace(response='Not found on this page.')):
                            result = fetch_page_text(url='https://example.com/stats', max_words=400, timeout_seconds=30, query='list all historical winners')
        self.assertEqual(result['status'], 'ok')
        result = result['content']
        body_words = result.split()[3:]
        self.assertEqual(result.split()[0:2], ['#', 'Stats'])
        self.assertGreaterEqual(len(body_words), 2500)

    def test_background_context_round_trip_is_versioned(self) -> None:
        encoded = encode_background_context([{'turn': 4, 'user_prompt': 'Find the latest feed items about batteries.', 'assistant_response': 'I found three relevant stories.', 'skill_outputs': [{'skill': 'koredata_search', 'summary': '3 results'}]}])
        payload = json.loads(encoded)
        restored_turns, warning = decode_background_context(encoded)
        self.assertEqual(payload['version'], 1)
        self.assertIsNone(warning)
        self.assertEqual(restored_turns[0]['turn'], 4)
        self.assertEqual(restored_turns[0]['skill_outputs'][0]['skill'], 'koredata_search')

    def test_dataset_rename_preserves_dataset_id(self) -> None:
        session_id = 'dataset_test'
        dataset_save('feed_items_raw', [{'title': 'Alpha', 'url': 'https://example.com/a', 'source': 'Example'}, {'title': 'Beta', 'url': 'https://example.com/b', 'source': 'Example'}], session_id=session_id)
        before = json.loads(dataset_inspect('feed_items_raw', session_id=session_id))
        rename_result = dataset_rename('feed_items_raw', 'feed_items_relevant', session_id=session_id)
        after = json.loads(dataset_inspect('feed_items_relevant', session_id=session_id))
        self.assertIn('feed_items_relevant', rename_result)
        self.assertEqual(before['dataset_id'], after['dataset_id'])

    def test_dataset_drop_where_forks_by_default(self) -> None:
        session_id = 'dataset_test'
        dataset_save('feed_items_raw', [{'title': 'Alpha', 'url': 'https://example.com/a'}, {'title': 'Alpha duplicate', 'url': 'https://example.com/a'}, {'title': 'Beta', 'url': 'https://example.com/b'}], session_id=session_id)
        result = dataset_drop_where('feed_items_raw', 'duplicate by url', save_as='feed_items_deduped', session_id=session_id)
        original = json.loads(dataset_inspect('feed_items_raw', session_id=session_id))
        deduped = json.loads(dataset_inspect('feed_items_deduped', session_id=session_id))
        self.assertIn('feed_items_deduped', result)
        self.assertEqual(original['count'], 3)
        self.assertEqual(deduped['count'], 2)

    def test_dataset_filter_uses_projected_records(self) -> None:
        session_id = 'dataset_filter'
        dataset_save('feed_items_raw', [{'title': 'Renewable energy accelerates', 'url': 'https://example.com/a', 'body': 'solar body'}, {'title': 'Football transfer rumours', 'url': 'https://example.com/b', 'body': 'sports body'}], session_id=session_id)

        def fake_call_llm_chat(**kwargs):
            content = kwargs['messages'][1]['content']
            if 'Renewable energy accelerates' in content:
                return SimpleNamespace(response='{"keep": true, "reason": "topical"}')
            return SimpleNamespace(response='{"keep": false, "reason": "off-topic"}')
        with patch('llm_client.get_active_model', return_value='gpt-oss:20b'):
            with patch('llm_client.get_active_num_ctx', return_value=131072):
                with patch('llm_client.call_llm_chat', side_effect=fake_call_llm_chat):
                    result = dataset_filter('feed_items_raw', 'Keep only items about renewable energy.', save_as='feed_items_relevant', fields=['title', 'url'], session_id=session_id)
        filtered = json.loads(dataset_inspect('feed_items_relevant', session_id=session_id))
        self.assertIn('feed_items_relevant', result)
        self.assertEqual(filtered['count'], 1)

    def test_dataset_persistence_round_trip_handles_spillover(self) -> None:
        session_id = 'dataset_restore'
        large_records = [{'title': f'Article {index}', 'url': f'https://example.com/{index}', 'body': 'x' * 12000} for index in range(5)]
        dataset_save('feed_items_raw', large_records, session_id=session_id)
        payload = get_persisted_collections_payload(session_id)
        self.assertFalse(payload['feed_items_raw']['inline'])
        self.assertEqual(payload['feed_items_raw']['count'], 5)
        clear_session_datasets(session_id)
        restore_persisted_datasets(payload, session_id)
        listed = dataset_get('feed_items_raw', max_records=1, fields=['title', 'url'], session_id=session_id)
        self.assertIn('Article 0', listed)

    def test_dataset_reports_missing_spillover_row(self) -> None:
        session_id = 'dataset_restore'
        large_records = [{'title': f'Article {index}', 'url': f'https://example.com/{index}', 'body': 'x' * 12000} for index in range(5)]
        dataset_save('feed_items_raw', large_records, session_id=session_id)
        payload = get_persisted_collections_payload(session_id)
        dataset_id = payload['feed_items_raw']['dataset_id']
        datasets_store.delete_dataset(dataset_id)
        clear_session_datasets(session_id)
        restore_persisted_datasets(payload, session_id)
        result = json.loads(dataset_inspect('feed_items_raw', session_id=session_id))
        self.assertFalse(result['ok'])
        self.assertIn('missing spillover row', result['error'])

    def test_dataset_get_returns_paged_envelope(self) -> None:
        session_id = 'dataset_paging'
        dataset_save('feed_items_raw', [{'id': index, 'title': f'Story {index}', 'url': f'https://example.com/{index}'} for index in range(6)], session_id=session_id)
        payload = json.loads(dataset_get('feed_items_raw', offset=2, limit=2, fields=['id', 'title'], session_id=session_id))
        self.assertEqual(payload['name'], 'feed_items_raw')
        self.assertEqual(payload['total_count'], 6)
        self.assertEqual(payload['offset'], 2)
        self.assertEqual(payload['limit'], 2)
        self.assertEqual(payload['returned'], 2)
        self.assertTrue(payload['has_more'])
        self.assertEqual(payload['next_offset'], 4)
        self.assertEqual(payload['records'], [{'id': 2, 'title': 'Story 2'}, {'id': 3, 'title': 'Story 3'}])

    def test_dataset_write_koredoc_writes_real_dataset_rows(self) -> None:
        session_id = 'dataset_export'
        dataset_save('drone_test_raw_5', [{'id': 4037, 'title': 'Real story alpha', 'source': 'AP', 'snippet': 'Alpha snippet', 'url': 'https://example.com/a'}, {'id': 4463, 'title': 'Real story beta', 'source': 'UKDJ', 'snippet': 'Beta snippet', 'url': 'https://example.com/b'}], source_tool='koredata_search', session_id=session_id)
        with tempfile.TemporaryDirectory() as tmp:
            tmp_root = Path(tmp)
            data_dir = tmp_root / 'data'
            data_dir.mkdir(parents=True, exist_ok=True)
            with patch("KoreCommon.datauser_fs.get_datauser_root", return_value=data_dir):
                result = dataset_write_koredoc('drone_test_raw_5', 'feeds2', session_id=session_id)
            exported = data_dir / 'feeds2' / 'drone_test_raw_5.koredoc'
            self.assertTrue(exported.exists())
            content = exported.read_text(encoding='utf-8')
        self.assertIn("Exported dataset 'drone_test_raw_5' records 1-2 of 2", result)
        self.assertIn("KoreDocs document 'drone_test_raw_5.koredoc'", result)
        self.assertIn("at 'feeds2/drone_test_raw_5.koredoc'", result)
        self.assertNotIn('Wrote ', result)
        self.assertIn('Real story alpha', content)
        self.assertIn('Real story beta', content)
        self.assertNotIn('sample snippet', content.lower())

    def test_full_text_reads_overlap_and_keep_order(self):
        from threading import Barrier
        barrier = Barrier(2, timeout=3)
        def read(ref, **kwargs):
            barrier.wait()
            return {"body": ref}
        with patch.object(datasets_module, "_fetch_full_text_payload", side_effect=read):
            rows, errors = datasets_module._expand_records_with_full_text(
                [{"artifact_ref": str(n)} for n in range(2)], base_url="http://example.test")
        self.assertEqual(errors, [])
        self.assertEqual([r["body"] for r in rows], ["0", "1"])

    def test_working_data_failures_are_not_successes(self):
        from skill_executor import _is_skill_error
        for value in ("Dataset 'a' not found.", "Error during dataset ranking: offline",
                      '{"ok":false,"error":"missing"}', {"ok":False}):
            self.assertTrue(_is_skill_error(value))
        self.assertFalse(_is_skill_error('{"ok":true,"error":""}'))

    def test_mixed_duplicate_reads_are_paired_and_write_allows_reread(self):
        def request(i, path, name="file_read"):
            return {"id": str(i), "function": {"name": name, "arguments": {"path": path}}}
        rounds = [[request(1, "a")], [request(2, "b")], [request(3, "a"), request(4, "c")],
                  [request(5, "a", "file_write"), request(6, "a")], []]
        replies = [SimpleNamespace(response="" if calls else "done", tool_calls=calls, message={},
                                   finish_reason="tool_calls" if calls else "stop", prompt_tokens=1,
                                   completion_tokens=1, tokens_per_second=1.) for calls in rounds]
        messages = [{"role": "user", "content": "test"}]
        def execute(name, args, *_):
            return ToolCallResult(name, name, "", args, "ok")
        config = SimpleNamespace(resolved_model="test", max_iterations=5, num_ctx=8192, skills_payload={"skills": []})
        with patch.object(tool_loop_module, "execute_tool_call", side_effect=execute) as run:
            tool_loop_module.run_tool_loop(
                config=config, messages=messages, tool_defs=[], catalog_gates={}, context_map=[],
                user_prompt="test", logger=Mock(), quiet=True, call_llm_chat=Mock(side_effect=replies),
                stop_requested=lambda: False, clear_stop=lambda: None)
        self.assertEqual([c.args[1]["path"] for c in run.call_args_list], ["a", "b", "c", "a", "a"])
        results = [m for m in messages if m["role"] == "tool"]
        self.assertEqual([m["tool_call_id"] for m in results], list("123456"))
        self.assertIn("Duplicate", results[2]["content"])

    def test_repeated_turns_keep_distinct_result_keys(self):
        keys = {_derive_auto_working_data_key("fetch_page_text", {}, 1, 1) for _ in range(2)}
        self.assertEqual(len(keys), 2)

    def test_rank_and_expand_preserve_selection_boundaries(self):
        rows = [{"score": i, "artifact_ref": str(i)} for i in range(35)]
        dataset_save("scores", rows, session_id="ranktest")
        datasets_module.dataset_rank("scores", "score", count=1, save_as="top", session_id="ranktest")
        self.assertEqual(json.loads(dataset_get("top", fields=["score"], session_id="ranktest"))["records"][0]["score"], 34)
        with patch.object(datasets_module, "_get_koredata_gateway_base_url", return_value="http://example.test"), \
             patch.object(datasets_module, "_fetch_full_text_payload", side_effect=lambda ref, **kw: {"body":"full"} if ref=="2" else {"error":"offline"}):
            dataset_expand_full_text("scores", offset=1, limit=2, replace=True, session_id="ranktest")
        result = json.loads(dataset_get("scores", fields=["score", "body"], session_id="ranktest"))
        self.assertEqual(result["total_count"], 35)
        self.assertEqual(result["records"][1]["score"], 1)
        self.assertEqual(result["records"][2]["body"], "full")

    def test_dataset_expand_full_text_creates_enriched_dataset(self) -> None:
        session_id = 'dataset_fulltext'
        dataset_save('drone_test_raw_6', [{'artifact_ref': 'feed_entry|domain=tech|id=42', 'title': 'Drone story', 'snippet': 'preview'}, {'artifact_ref': 'reference_article|title=Drone%20warfare', 'title': 'Drone warfare', 'snippet': 'preview'}, {'title': 'Missing ref row', 'snippet': 'preview'}], source_tool='koredata_search', source_args={'query': 'drones', 'domains': ['feeds', 'reference']}, session_id=session_id)

        def fake_fetch(refid: str, *, client=None, base_url: str='') -> dict:
            if refid == 'feed_entry|domain=tech|id=42':
                return {'page_text': 'Full feed body', 'domain': 'tech', 'id': 42}
            if refid == 'reference_article|title=Drone%20warfare':
                return {'body': 'Full reference body', 'title': 'Drone warfare'}
            return {'error': 'not found'}
        with patch.object(datasets_module, '_get_koredata_gateway_base_url', return_value='http://127.0.0.1:9603'):
            with patch.object(datasets_module, '_fetch_full_text_payload', side_effect=fake_fetch):
                result = dataset_expand_full_text('drone_test_raw_6', save_as='drone_test_fulltext', session_id=session_id)
        self.assertIn("Created dataset 'drone_test_fulltext'", result)
        self.assertIn('expanded 2/3 selected records', result)
        self.assertIn('Skipped 1 record', result)
        expanded_payload = json.loads(dataset_get('drone_test_fulltext', fields=['artifact_ref', 'page_text', 'body'], session_id=session_id))
        self.assertEqual(expanded_payload['total_count'], 2)
        self.assertEqual(expanded_payload['records'][0]['artifact_ref'], 'feed_entry|domain=tech|id=42')
        self.assertEqual(expanded_payload['records'][0]['page_text'], 'Full feed body')
        self.assertEqual(expanded_payload['records'][1]['body'], 'Full reference body')
        manifest = json.loads(dataset_inspect('drone_test_fulltext', session_id=session_id))
        self.assertEqual(manifest['source_tool'], 'dataset_expand_full_text')

    def test_file_write_blocks_suspicious_placeholder_koredoc_content(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_root = Path(tmp)
            data_dir = tmp_root / 'data'
            data_dir.mkdir(parents=True, exist_ok=True)
            with patch("KoreCommon.datauser_fs.get_datauser_root", return_value=data_dir):
                result = file_write('KoreDocs/feeds2/drone_test_raw_5.koredoc', '### Record 1\n- **Snippet:** This is a sample snippet for entry 1.\n')
        self.assertIn('refusing to write suspicious placeholder content', result)

    def test_dataset_get_uses_deterministic_scratch_key(self) -> None:
        key = _derive_auto_working_data_key('working_data_get', {'name': 'drone_test_raw_5', 'offset': 20, 'limit': 10, 'fields': ['id', 'title']}, 7, 1)
        self.assertEqual(key, '_working_data_get_drone_test_raw_5_o20_l10_fid_title')

    def test_auto_route_tool_result_saves_record_collections_as_dataset(self) -> None:
        session_id = 'dataset_auto'
        manifest = auto_route_tool_result('koredata_search', {'query': 'renewable energy', 'domains': ['feeds']}, [{'title': f'Story {index}', 'url': f'https://example.com/{index}', 'source': 'Example'} for index in range(5)], session_id=session_id)
        self.assertIsNotNone(manifest)
        self.assertIn("Dataset 'koredata_search_1' created", manifest)
        self.assertIn('dataset_rename', manifest)
        self.assertIn('koredata_search_1', dataset_list(session_id=session_id))

    def test_auto_route_tool_result_parses_stringified_json_results(self) -> None:
        session_id = 'dataset_auto_json'
        payload = json.dumps({'query': 'drones', 'results': [{'title': f'Story {index}', 'url': f'https://example.com/{index}', 'source': 'Example'} for index in range(5)]})
        manifest = auto_route_tool_result('koredata_search', {'query': 'drones', 'domains': ['feeds']}, payload, session_id=session_id)
        self.assertIsNotNone(manifest)
        self.assertIn('5 records', manifest)
        self.assertIn('koredata_search_1', dataset_list(session_id=session_id))

    def test_auto_route_tool_result_skips_dataset_get_payloads(self) -> None:
        session_id = 'dataset_auto_skip_get'
        payload = json.dumps([{'id': index, 'title': f'Story {index}', 'url': f'https://example.com/{index}'} for index in range(5)])
        manifest = auto_route_tool_result('working_data_get', {'name': 'feed_items_raw', 'max_records': 5}, payload, session_id=session_id)
        self.assertIsNone(manifest)
        self.assertEqual(dataset_list(session_id=session_id), 'No datasets stored.')

    def test_dataset_save_accepts_results_envelope_dict(self) -> None:
        session_id = 'dataset_save_envelope'
        message = dataset_save('feed_items_raw', {'query': 'drones', 'results': [{'title': 'Story 1', 'url': 'https://example.com/1', 'source': 'Example'}, {'title': 'Story 2', 'url': 'https://example.com/2', 'source': 'Example'}]}, source_tool='koredata_search', source_args={'query': 'drones', 'domains': ['feeds']}, session_id=session_id)
        self.assertIn("Saved dataset 'feed_items_raw' (2 records", message)

    def test_search_web_prefer_article_urls_promotes_article_results(self) -> None:
        html_text = ''.join(["<a rel='nofollow' href='https://example.com/category/ai' class='result-link'>AI category</a>", "<td class='result-snippet'>Hub page for AI coverage.</td>", "<a rel='nofollow' href='https://example.com/news/openai-releases-new-model' class='result-link'>OpenAI releases new model</a>", "<td class='result-snippet'>Detailed article page.</td>"])
        with patch('KoreLiveWeb.app.web_search_ddg._fetch_html', return_value=(html_text, 'https://lite.duckduckgo.com/lite/?q=ai')):
            with patch('KoreLiveWeb.app.web_search_ddg.time.sleep', return_value=None):
                default_results = search_web(query='recent AI news', max_results=2, timeout_seconds=10)
                article_results = search_web(query='recent AI news', max_results=2, timeout_seconds=10, prefer_article_urls=True)
        self.assertEqual(default_results[0]['page_kind'], 'hub')
        self.assertEqual(default_results[1]['page_kind'], 'article')
        self.assertEqual(article_results[0]['page_kind'], 'article')
        self.assertEqual(article_results[1]['page_kind'], 'hub')

    def test_search_web_extracts_results_when_ddg_attributes_are_reordered(self) -> None:
        html_text = ''.join(['<a class="result-link result-link--body" rel="nofollow" href="https://example.com/news/openai-releases-new-model">OpenAI releases new model</a>', '<td class="result-snippet">Detailed article page.</td>', '<a data-testid="organic" href="https://example.com/category/ai" class="result-link extra">AI category</a>', '<td class="result-snippet">Hub page for AI coverage.</td>'])
        with patch('KoreLiveWeb.app.web_search_ddg._fetch_html', return_value=(html_text, 'https://lite.duckduckgo.com/lite/?q=ai')):
            with patch('KoreLiveWeb.app.web_search_ddg.time.sleep', return_value=None):
                results = search_web(query='recent AI news', max_results=2, timeout_seconds=10)
        self.assertEqual(len(results), 2)
        self.assertEqual(results[0]['title'], 'OpenAI releases new model')
        self.assertEqual(results[0]['page_kind'], 'article')
        self.assertEqual(results[1]['title'], 'AI category')
        self.assertEqual(results[1]['page_kind'], 'hub')


    def test_write_file_writes_system_info_csv(self):
        file_write("stats.csv", get_system_info_string())
        data = (self.root / "stats.csv").read_text(encoding="utf-8")
        self.assertIn("os=", data)
        self.assertIn("python=", data)

    def test_read_file_from_datauser(self):
        (self.root / "sites.json").write_text('{"ok":true}', encoding="utf-8")
        self.assertIn('{"ok":true}', file_read("sites.json"))

    def test_create_folder_in_datauser(self):
        folder_create("reports")
        self.assertTrue((self.root / "reports").is_dir())

    def test_graph_preview_is_not_a_write(self):
        self.assertFalse(is_unsubmitted_graph_batch("Show the graph", '[["A","to","B"]]'))

    def test_graph_request_requires_structured_data(self):
        self.assertFalse(is_unsubmitted_graph_batch("Add to the graph", "I need more details."))

    def test_bound_session_restored_between_siblings(self):
        with bind_session("parent"):
            with bind_session("child"):
                self.assertEqual(get_active_session_id(), "child")
            self.assertEqual(get_active_session_id(), "parent")

    def test_bound_session_restored_on_failure(self):
        original = get_active_session_id()
        with self.assertRaises(ValueError), bind_session("child"):
            raise ValueError("interrupted")
        self.assertEqual(get_active_session_id(), original)

    def test_bound_working_data_is_isolated(self):
        with bind_session("test_session"):
            working_data_save("topic", "alpha")
            with bind_session("other"):
                self.assertIsNone(get_working_data_value("topic"))
            self.assertEqual(get_working_data_value("topic"), "alpha")

    def test_value_and_collection_survive_session_restore(self):
        working_data_save("count", "one", session_id="test_session")
        working_data_save("rows", [{"id": 5}], session_id="test_session")
        payload = build_persisted_working_data_payload("test_session")
        working_data_clear("test_session")
        hydrate_working_data(payload, "test_session")
        self.assertEqual(get_working_data_value("count", "test_session"), "one")
        self.assertEqual(json.loads(dataset_get("rows", session_id="test_session"))["records"], [{"id": 5}])

    def test_history_evicts_complete_turns(self):
        history = ConversationHistory(max_turns=1)
        history.add("a", "b")
        history.add("c", "d")
        self.assertEqual([m["content"] for m in history.as_list()], ["c", "d"])

    def test_load_session_rebuilds_history_from_korechat(self):
        service = Mock(_conversation_history_cls=ConversationHistory)
        service.kc_get_conversation_for_session.return_value = {"id": 8, "working_data": {"values": {"a": "b"}}}
        service.kc_get.return_value = [
            {"id": 1, "direction": "inbound", "content": "one"},
            {"id": 2, "direction": "inbound", "content": "two"},
            {"id": 3, "direction": "outbound", "reply_to": 2, "content": "second"},
            {"id": 4, "direction": "outbound", "reply_to": 1, "content": "first"},
        ]
        history = SessionService.load_session(service, "test_session")
        self.assertEqual([m["content"] for m in history.as_list()], ["one", "first", "two", "second"])
        self.assertEqual(service._hydrate_working_data.call_args.args[0], {"values": {"a": "b"}})

    def test_load_session_restores_collections_from_korechat(self):
        dataset_save("items", [{"id": 7}], session_id="source")
        service = Mock(_conversation_history_cls=ConversationHistory, _hydrate_working_data=hydrate_working_data)
        service.kc_get_conversation_for_session.return_value = {
            "id": 8, "working_data": build_persisted_working_data_payload("source"),
        }
        service.kc_get.return_value = []
        SessionService.load_session(service, "test_session")
        self.assertEqual(json.loads(dataset_get("items", session_id="test_session"))["records"], [{"id": 7}])

    def test_delete_session_state_deletes_korechat_record(self):
        import threading
        service = Mock(_kc_conv_cache_lock=threading.Lock(), _kc_conv_cache={})
        service.kc_get_conversation_for_session.return_value = {"id": 7}
        SessionService.delete_session_state(service, "test_session")
        service.kc_delete.assert_called_once_with("/conversations/7")
        service._working_data_clear.assert_called_once_with("test_session")

    def test_web_prompt_requests_correlated_reply(self):
        service = Mock()
        service.kc_ensure_conversation.return_value = {"id": 12}
        service.kc_post.return_value = {"id": 25}
        result = SessionService.kc_submit_prompt(service, "test_session", "Hello")
        self.assertEqual(result, {"message_id": 25, "conversation_id": 12})
        self.assertTrue(service.kc_post.call_args.args[1]["response_payload"]["correlate_reply"])

    def test_queue_label_identifies_original_prompt(self):
        event = {"payload": '{"inbound_id":1}', "conversation": {"messages": [
            {"id": 1, "direction": "inbound", "content": "first"},
            {"id": 2, "direction": "inbound", "content": "second"},
        ]}}
        self.assertEqual(koreconv_input._event_prompt_label(event), "first")

    def test_koreconv_prompt_separates_working_data(self):
        conv = {"working_data": {"values": {"topic": "alpha"}, "collections": {"items": {"count": 3}}}}
        prompt = koreconv_input._build_prompt(conv, [{"direction": "inbound", "content": "hi"}])
        self.assertIn("alpha", prompt)
        self.assertIn("items", prompt)

    def registration(self):
        manifest = CODE_DIR.parents[1] / "KoreDocs" / "skill_registration.json"
        return _build_registration(
            json.loads(manifest.read_text(encoding="utf-8")),
            manifest_path=manifest, service_base_url="http://localhost:29610/",
        )

    def test_registered_tool_resolves_service_url(self):
        tools = {t["name"]: t for skill in self.registration()["skills"] for t in skill["tools"]}
        self.assertEqual(tools["koredocs_sheet_table_create"]["invoke_url"],
                         "http://localhost:29610/api/skills/koredocs_sheet_table_create/invoke")

    def test_failed_registration_preserves_transport_error(self):
        manifest = CODE_DIR.parents[1] / "KoreDocs" / "skill_registration.json"
        with patch("urllib.request.urlopen", side_effect=urllib.error.URLError("offline")):
            with self.assertRaisesRegex(RuntimeError, "offline") as raised:
                register_manifest(manifest, service_base_url="http://localhost", attempts=1)
        self.assertIsInstance(raised.exception.__cause__, urllib.error.URLError)

    def test_registration_requires_service_owner(self):
        with self.assertRaisesRegex(ValueError, "service"):
            _build_registration({"skills": [{}]}, manifest_path=self.root, service_base_url="http://localhost")

    def test_registration_rejects_relative_invocation_path(self):
        raw = {"service": "demo", "skills": [{"tools": [{"name": "tool", "invoke_path": "missing-slash"}]}]}
        with self.assertRaisesRegex(ValueError, "invoke_path"):
            _build_registration(raw, manifest_path=self.root, service_base_url="http://localhost")

    def test_repeated_registration_does_not_duplicate_tools(self):
        manager = SkillManager(self.root / "registry.json")
        manager.ingest_registration(self.registration())
        first = manager.list_tools()
        manager.ingest_registration(self.registration())
        self.assertGreater(len(first), 0)
        self.assertEqual(first, manager.list_tools())

    def test_registration_round_trip_preserves_registered_sheet_tool(self):
        path = self.root / "registry.json"
        SkillManager(path).ingest_registration(self.registration())
        tool = SkillManager(path).get_tool("koredocs_sheet_table_create")
        self.assertEqual(tool["transport"], "http")
        self.assertIn("headers", tool["parameters"]["required"])

    def test_service_removal_keeps_other_tools(self):
        manager = SkillManager(self.root / "registry.json")
        manager.ingest_registration(self.registration())
        self.assertFalse(manager.unregister("absent"))
        self.assertIsNotNone(manager.get_tool("koredocs_sheet_table_create"))

    def test_invalid_registration_json_has_clear_error(self):
        manager = SkillManager(self.root / "registry.json")
        with self.assertRaisesRegex(ValueError, "invalid registration JSON"):
            manager.ingest_registration("{bad")

    def test_history_excludes_archived_and_current_messages(self):
        messages = [
            {"id": 1, "direction": "inbound", "content": "old", "summarised": 1},
            {"id": 2, "direction": "outbound", "content": "prior"},
            {"id": 3, "direction": "inbound", "content": "now"},
        ]
        self.assertEqual(koreconv_input._build_conversation_history(messages, current_inbound_id=3),
                         [{"role": "assistant", "content": "prior"}])

    def test_unmatched_reply_is_not_assigned_to_pending_prompt(self):
        service = Mock()
        service.kc_conversation_id_for_session.return_value = 1
        service.kc_get.return_value = [
            {"id": 2, "direction": "inbound", "content": "now"},
            {"id": 3, "direction": "outbound", "reply_to": 1, "content": "unrelated"},
        ]
        turns = SessionService.get_session_turns(service, "test_session")
        self.assertEqual([t["content"] for t in turns], ["now"])

    def test_stale_web_event_does_not_run_model_twice(self):
        from contextlib import nullcontext
        event = {"id": 2, "event_type": "response_needed", "conversation": {"id": 7},
                 "payload": {"inbound_id": 15}}
        with (
            patch.object(koreconv_input, "_get_base_url", return_value="http://test"),
            patch.object(koreconv_input, "_http_get", return_value=[{"id": 16}]) as get,
            patch.object(koreconv_input, "orchestrate_prompt") as run,
            patch.object(koreconv_input, "_complete_event") as complete,
        ):
            koreconv_input._handle_event(event, Mock(), self.root, lambda path: nullcontext(),
                                         lambda **kw: self.root / "log", Mock(), Mock())
        self.assertIn("reply_to=15", get.call_args.args[1])
        complete.assert_called_once()
        run.assert_not_called()

    def test_session_delete_does_not_touch_unknown_conversation(self):
        import threading
        service = Mock(_kc_conv_cache_lock=threading.Lock(), _kc_conv_cache={})
        service.kc_get_conversation_for_session.return_value = None
        SessionService.delete_session_state(service, "test_session")
        service.kc_delete.assert_not_called()

    def test_get_turns_preserves_telemetry(self):
        service = Mock()
        service.kc_conversation_id_for_session.return_value = 1
        service.kc_get.return_value = [
            {"id": 1, "direction": "inbound", "content": "now"},
            {"id": 2, "direction": "outbound", "content": "result", "metadata": '{"telemetry":{"context_tokens":42}}'},
        ]
        turns = SessionService.get_session_turns(service, "test_session")
        self.assertEqual(turns[-1]["telemetry"]["context_tokens"], 42)

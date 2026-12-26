"""Offline integration tests. No real profiles, credentials, model or listening service required."""
import io
import json
import os
import sys
import tempfile
import threading
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'source'))

from ebooklib import epub
import config
from app import _bind_server
from server import create_app
from state_manager import Store
from translator import FatalAPIError

INI = """[api]
; 中文注释
api_key = demo
base_url = https://reader.invalid/v1
model = test
[lookup]
engine = same
[cloud]
sync_enabled = false
[vision]
model = demo
"""


class ReaderTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.cfgpath = self.root / 'config.ini'
        self.cfgpath.write_text(INI, encoding='utf8')
        with patch.object(config, '_BASE_DIR', tmp.name):
            self.cfg = config.load_config(str(self.cfgpath))
        self.app = create_app(self.cfg)
        self.app.testing = True
        self.web = self.app.test_client()
        self.store = self.app.config['STORE']
        self.addCleanup(self.store.close)
        self.tr = self.app.config['TRANSLATOR']
        self.key = 'a' * 32
        self.path = '/api/books/' + self.key
        self.folder = Path(self.cfg.books_dir) / self.key
        self.folder.mkdir()
        self.store.add_book(self.key, 'Test', 'Editor', None, 2, 3, 'en')
        self.store.init_segments(self.key, [
            dict(index=0, chapter_index=0, text='One day.'),
            dict(index=1, chapter_index=0, text='Two words.'),
            dict(index=2, chapter_index=1, text='A ÉCOLE \n by the sea.'),
        ])
        for i in range(2):
            (self.folder / f'ch_{i}.html').write_text('<p>Text</p>')
        self.store.set_glossary(self.key, {})

    def test_shelf_invalidates_local_and_other_window(self):
        def progress():
            return self.web.get('/api/books').get_json()[0]['progress']

        self.assertEqual(progress(), dict(total=3, done=0, failed=0))
        self.store.save_results_bulk(self.key, [dict(index=0, translated='一')])
        self.assertEqual(progress()['done'], 1)
        other = Store(self.cfg.db_path)
        self.addCleanup(other.close)
        other.save_results_bulk(self.key, [dict(index=1, status='failed')])
        self.assertEqual(progress(), dict(total=3, done=1, failed=1))

    def test_two_windows_atomic_readtime(self):
        other = Store(self.cfg.db_path)
        self.addCleanup(other.close)
        with ThreadPoolExecutor(8) as pool:
            tasks = [pool.submit((other if i % 2 else self.store).add_read_seconds, self.key, 1)
                     for i in range(120)]
            for task in tasks:
                task.result()
        self.assertEqual(other.total_read_seconds(), 120)

    def test_port_conflict_does_not_reuse_backend(self):
        with _bind_server(self.app, '127.0.0.1', 0) as first:
            with _bind_server(self.app, '127.0.0.1', first.server_port) as second:
                self.assertNotEqual(first.server_port, second.server_port)

    def test_repair_missing_chapter_and_keep_notes(self):
        b = epub.EpubBook()
        b.set_identifier('demo')
        b.set_title('Little Boat')
        b.set_language('en')
        ch = epub.EpubHtml(title='Sea', file_name='part.xhtml', lang='en')
        ch.content = '<h1>Sea</h1><p>At dawn we woke.</p>'
        b.add_item(ch)
        b.toc = (ch,)
        b.spine = ['nav', ch]
        b.add_item(epub.EpubNcx())
        b.add_item(epub.EpubNav())
        path = self.root / 'demo.epub'
        epub.write_epub(str(path), b)

        def upload():
            return self.web.post('/api/books/import', data={'file': (io.BytesIO(path.read_bytes()), 'demo.epub')}).get_json()

        key = upload()['book_hash']
        self.assertTrue(upload()['already_exists'])
        self.store.add_annotation(key, 0, 1, 'highlight', 'dawn')
        self.store.set_progress(key, 0, 1)
        self.store.add_read_seconds(key, 12)
        f = Path(self.cfg.books_dir) / key / 'ch_0.html'
        f.unlink()
        self.assertTrue(upload().get('repaired'))
        self.assertIn('At dawn', f.read_text('utf8'))
        self.assertEqual(self.store.get_progress(key)['seg_index'], 1)
        self.assertEqual(len(self.store.list_annotations(key)), 1)
        self.assertEqual(self.store.get_book(key)['total_read_seconds'], 12)

    def test_invalid_and_incomplete_uploads(self):
        for payload in [{}, {'file': (io.BytesIO(b'bad'), 'a.txt')},
                        {'file': (io.BytesIO(b'bad'), 'a.epub')}]:
            res = self.web.post('/api/books/import', data=payload)
            self.assertEqual(res.status_code, 400)
            self.assertIn('error', res.get_json())
        self.assertEqual(len(self.store.list_books()), 1)

    def test_missing_cloud_file_and_unknown_chapter(self):
        self.store.add_book('other', 'Remote', 'E', None, 2, 4, 'en')
        r = self.web.get('/api/books/other/chapter/0')
        self.assertEqual(r.status_code, 409)
        self.assertTrue(r.get_json()['need_file'])
        self.assertEqual(self.web.get(self.path+'/chapter/900').status_code, 404)
        self.assertEqual(self.web.get('/api/books/unknown/chapters').status_code, 404)

    def test_chapter_and_damaged_titles(self):
        (self.folder/'titles.json').write_text('{incomplete')
        titles = self.web.get(self.path+'/chapters').get_json()
        self.assertEqual(len(titles), 2)
        self.assertEqual(self.web.get(self.path+'/chapter/0?toc=1').get_json()['chapters'], titles)

    def test_locate_unicode_and_missing(self):
        result = self.web.post(self.path+'/locate', json={'word': 'école by'}).get_json()
        self.assertEqual(result['seg_index'], 2)
        self.assertEqual(result['chapter_index'], 1)
        self.assertEqual(self.web.post(self.path+'/locate', json={'word': 'absent'}).status_code, 404)

    def test_settings_without_missing_keys_or_stale_vision(self):
        params = dict(api_key='fresh%key', base_url='https://demo.invalid/v1', model='new',
                      lookup_engine='cloud', lookup_api_key='lookup',
                      lookup_base_url='https://word.invalid/v1', lookup_model='dict')
        res = self.web.post('/api/settings', json=params)
        self.assertEqual(res.status_code, 200)
        self.assertIn('中文注释', self.cfgpath.read_text('utf8'))
        self.assertEqual(self.cfg.vision_api_key, 'lookup')
        self.assertEqual(self.cfg.api_key, 'fresh%key')
        self.assertEqual(self.tr.cfg.api_key, 'demo')
        self.assertEqual(self.web.get('/api/settings').get_json()['lookup_model'], 'dict')
        self.assertEqual(self.web.post('/api/theme', json={'theme': 'dark'}).status_code, 200)
        self.assertIn('default_theme = dark', self.cfgpath.read_text('utf8'))

    def test_palette_initial_render(self):
        for name in ('blue', 'graphite', 'sand', 'iris', 'rose'):
            self.assertEqual(self.web.post('/api/prefs', json={'palette': name}).status_code, 200)
            page = self.web.get('/').get_data(as_text=True)
            self.assertIn(f'data-palette="{name}"', page)
            self.assertEqual(page.count('name="palette"'), 5)

    def test_first_run_config_is_valid_and_never_overwritten(self):
        import app
        with patch.object(app, '_base_dir', return_value=str(self.root / 'fresh')), \
             patch.object(app, '_resource_dir', return_value=str(Path(__file__).resolve().parents[1])):
            (self.root / 'fresh').mkdir()
            path = app._config_path()
            self.assertEqual(config.load_config(path).api_key, 'sk-not-configured')
            Path(path).write_text('existing', encoding='utf8')
            self.assertEqual(Path(app._config_path()).read_text('utf8'), 'existing')

    def test_idle_options_and_preservation(self):
        params = dict(api_key='local', base_url='http://127.0.0.1:8080/v1', model='test')
        info = lambda: self.web.get('/api/local-llm').get_json()
        self.assertEqual(info()['idle_minutes'], 0)
        for minutes in (1, 5, 15, 30, 0):
            res = self.web.post('/api/settings', json=dict(params, idle_minutes=minutes))
            self.assertEqual(res.status_code, 200)
            self.assertEqual(info()['idle_minutes'], minutes)
            with patch.object(config, '_BASE_DIR', str(self.root)):
                self.assertEqual(config.load_config(str(self.cfgpath)).idle_minutes, minutes)
            self.web.post('/api/settings', json=params)
            self.assertEqual(self.cfg.idle_minutes, minutes)
        saved = self.cfgpath.read_bytes()
        for bad in (True, False, '5', 1.5, -1, 31, None, {}):
            res = self.web.post('/api/settings', json=dict(params, idle_minutes=bad))
            self.assertEqual(res.status_code, 400)
        self.assertEqual(saved, self.cfgpath.read_bytes())

    def test_local_idle_args(self):
        import local_llm
        home = self.root / 'local-llm'
        (home / 'models').mkdir(parents=True)
        (home / 'models' / 'test.gguf').touch()
        (home / 'llama').mkdir()
        (home / 'llama' / 'llama-server.exe').touch()
        with patch.object(local_llm, '_PROC', None), patch('local_llm.subprocess.Popen') as popen:
            self.assertTrue(local_llm._spawn(str(self.root), 8080, 'test'))
            baseline = popen.call_args.args[0]
            self.assertNotIn('--sleep-idle-seconds', baseline)
            self.assertTrue(local_llm._spawn(str(self.root), 8080, 'test', 5))
            self.assertEqual(popen.call_args.args[0], baseline + ['--sleep-idle-seconds', '300'])

    def test_sleep_status_does_not_probe_external_services(self):
        import local_llm
        with patch.object(local_llm, '_PROC', None), patch('urllib.request.build_opener') as opener:
            self.assertFalse(local_llm.is_sleeping(8080))
            opener.assert_not_called()

    def test_configuration_rollback(self):
        original = self.cfgpath.read_bytes()
        with patch('config.os.replace', side_effect=OSError('disk')):
            res = self.web.post('/api/theme', json={'theme': 'dark'})
        self.assertEqual(res.status_code, 500)
        self.assertEqual(original, self.cfgpath.read_bytes())
        self.assertEqual(self.cfg.default_theme, 'light')
        self.assertEqual([p.name for p in self.root.iterdir() if p.is_file()], ['config.ini'])

    def test_malformed_inputs(self):
        for path, payload in [
            ('/api/theme', []), ('/api/translate', {'text': 7}),
            ('/api/translate-image', {'src': 'bad'}), ('/api/settings', {}),
            ('/api/tts', {'text': 'x' * 501}), ('/api/dictionary', {'text': 'x'*61}),
            (self.path+'/annotations', {'chapter_index': [], 'type': 'highlight'}),
            (self.path+'/readtime', {'seconds': 'bad'}),
            (self.path+'/progress', {'chapter_index': 2**85}),
        ]:
            with self.subTest(path=path):
                self.assertEqual(self.web.post(path, json=payload).status_code, 400)
        self.assertEqual(self.store.total_read_seconds(), 0)

    def test_annotation_lifecycle(self):
        rv = self.web.post(self.path+'/annotations', json=dict(
            chapter_index=0, seg_index=1, type='highlight', text='Two', start=0, end=3))
        saved = self.web.get(self.path+'/chapter/0').get_json()['highlights'][0]
        self.assertEqual((saved['start'], saved['end']), (0, 3))
        self.web.delete('/api/annotations/'+str(rv.get_json()['id']))
        self.assertEqual(self.store.list_annotations(self.key), [])

    def test_progress_preserves_segment(self):
        self.web.post(self.path+'/progress', json=dict(chapter_index=1, seg_index=2, percent=.75))
        self.web.post(self.path+'/progress', json=dict(chapter_index=1))
        row = self.web.get('/api/progress').get_json()[self.key]
        self.assertEqual((row['seg_index'], row['percent']), (2, .75))

    def test_delete_removes_time_and_stale_progress(self):
        self.store.add_read_seconds(self.key, 15)
        self.assertTrue(self.web.delete(self.path).get_json()['ok'])
        self.assertEqual(self.store.read_times_by_device(self.key), {})
        self.assertFalse(self.folder.exists())
        self.assertEqual(self.web.post(self.path+'/progress', json={}).status_code, 404)

    def test_image_cache_and_dictionary_history(self):
        (self.folder/'assets').mkdir()
        (self.folder/'assets'/'d.png').write_bytes(b'demo')
        payload = dict(src='/static/books/'+self.key+'/assets/d.png')
        with patch.object(self.tr, '_vision_chat', return_value=json.dumps(dict(
            items=[dict(en='Blue', zh='蓝', x=1, y=2, w=20, h=10)]))) as call:
            first = self.web.post('/api/translate-image', json=payload).get_json()
            second = self.web.post('/api/translate-image', json=payload).get_json()
            self.assertEqual(first['items'][0]['zh'], '蓝')
            self.assertTrue(second['cached'])
            self.assertEqual(call.call_count, 1)
        with patch.object(self.tr, 'lookup_word', return_value=dict(word='Star')):
            self.web.post('/api/dictionary', json=dict(text='Star', book_hash=self.key, chapter_index=1))
        self.assertEqual(self.web.get('/api/dictionary/history').get_json()[0]['word'], 'Star')
        self.web.delete('/api/dictionary/history/word?word=Star')
        self.assertEqual(self.store.list_dict_history(), [])

    def test_lookup_history_preserves_cached_entry(self):
        # The structured response is cached with the active engine tag.
        reply = json.dumps(dict(word="Star", entries=[dict(pos="n.", meaning="星星")]))
        with patch.object(self.tr, "_chat", return_value=reply) as chat:
            self.web.post("/api/dictionary", json=dict(text="Star", book_hash=self.key))
            item = self.web.get("/api/dictionary/history").get_json()[0]
            self.assertIsNotNone(item["entry"])
            self.assertEqual(item["entry"]["entries"][0]["meaning"], "星星")
            self.assertEqual(chat.call_count, 1)

    def test_chapter_resume_and_cached_phrase(self):
        self.store.save_results_bulk(self.key, [dict(index=1, translated='已完成')])
        with patch.object(self.tr, 'translate_batch', return_value=['一天']) as call:
            for _ in range(2):
                response = self.web.post(self.path+'/chapter/0/translate', json={}).get_json()
                self.assertEqual(response['translations'], {'0': '一天', '1': '已完成'})
            self.assertEqual(call.call_count, 1)
        with patch.object(self.tr, '_chat', return_value='缓存') as call:
            for _ in range(2):
                self.assertEqual(self.tr.translate_phrase('cache'), '缓存')
            self.assertEqual(call.call_count, 1)

    def test_fatal_translation_error(self):
        with patch.object(self.tr, 'translate_batch', side_effect=FatalAPIError('测试失败')):
            rv = self.web.post(self.path+'/chapter/0/translate', json={})
            self.assertEqual(rv.status_code, 400)
            self.assertEqual(self.store.stats(self.key)['done'], 0)

    def test_parallel_chapter_then_book_and_duplicate_start(self):
        entered, release = threading.Event(), threading.Event()
        calls = []

        def translate(texts, *_):
            calls.extend(texts)
            entered.set()
            release.wait(3)
            return ['译文'] * len(texts)

        with patch.object(self.tr, 'translate_batch', side_effect=translate), ThreadPoolExecutor(1) as pool:
            running = pool.submit(self.app.test_client().post, self.path+'/chapter/0/translate', json={})
            self.assertTrue(entered.wait(2))
            for _ in range(4):
                self.assertEqual(self.web.post(self.path+'/translate', json={}).get_json()['status'], 'running')
            release.set()
            self.assertEqual(running.result().status_code, 200)
            for _ in range(80):
                result = self.web.get(self.path+'/translate/progress').get_json()
                if result['status'] != 'running':
                    break
                time.sleep(.025)
        self.assertEqual(result['status'], 'done')
        self.assertEqual(result['done'], 3)
        self.assertEqual(len(calls), 3)

    def test_cancel_before_work(self):
        event = threading.Event()
        event.set()
        with patch.object(self.tr, 'translate_batch') as call:
            self.assertTrue(self.tr.translate_book(self.key, event, lambda *_: None)['cancelled'])
            call.assert_not_called()

    def test_sqlite_batch_rollback(self):
        with self.assertRaises(KeyError):
            self.store.save_results_bulk(self.key, [dict(index=0, translated='a'), {}])
        self.assertEqual(self.store.stats(self.key)['done'], 0)
        self.assertFalse(self.store._conn.in_transaction)


if __name__ == '__main__':
    unittest.main()

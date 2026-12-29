import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from urllib.parse import parse_qs

import main


class Playback(unittest.TestCase):
    report = dict(songId='2043177987', playlistId='6670809825', action='play', listenMs=4500)

    def test_start_and_finish(self):
        start = main.build_event(dict(self.report, action='startplay'))
        self.assertEqual(start, {'action': 'startplay', 'json': {
            'id': '2043177987', 'type': 'song', 'content': 'id=6670809825',
            'mainsite': '1', 'mainsiteWeb': '1',
        }})
        end = main.build_event(dict(self.report, end='playend'))
        self.assertEqual(end, {'action': 'play', 'json': dict(
            start['json'], time=5, end='playend', source='list', sourceId='6670809825', wifi=0, download=0,
        )})

    def test_threshold_rounding_and_cap(self):
        for ms, expected in [(0, None), (3000, None), (3001, 3), (4499, 4), (4500, 5), (64940, 65)]:
            event = main.build_event(dict(self.report, listenMs=ms))
            self.assertEqual(event and event['json']['time'], expected)
        capped = main.build_event(dict(self.report, durationMs=4000))
        self.assertEqual(capped['json']['time'], 4)
        with self.assertRaises(ValueError):
            main.build_event(dict(self.report, listenMs=-200))

    def test_weapi_reference_vector(self):
        # wyy1/tests/test_weapi.py input, checked with independent OpenSSL/Node operations.
        payload = {'logs': '[{"action":"play","json":{"id":"2043177987"}}]', 'csrf_token': 'abc'}
        self.assertEqual(main.encrypt_form(payload, b'1234567890abcdef'), {
            'params': 'xXM7SXCQNvwS8f8kgmlIWxNgZK3ieH5hH4cimw8/ag7g9LTgpC9INl7ezQitWols8A7GNX6GN485dPzWXI1tnh54Cal8gizQvn+OhVnGlAYaHtVL4MPX9OXcXBKGQWp/g67e1y8meUBz9Rmq3mQWh7dXb5chd0pf9G1TbyBkm5tEV/vZvXLIVzgjM3yz3voa',
            'encSecKey': 'bc05a756cb87b1a2674efda9e90a27d641dcbbe2e6b7be3b61193e47315c298183d409578ac80502bd441d82bf1611d6d9238bcaf64794d096417b726373fdd8cf4a9e9d31d198d6d785ffa3d0a2e8c621b4d6c019fabe0ca6f3a815d9f2a4875a0bcab968f331f394566e1162603ed1dd002aa89b47fd8dcbc77d2c6976efed',
        })

    @patch('main.http.client.HTTPSConnection')
    def test_request_and_response(self, connect):
        client = connect.return_value
        response = client.getresponse.return_value
        response.status = 200
        response.read.return_value = b'{"code":200}'
        request = dict(self.report, cookie='MUSIC_U=fixture; __csrf=test+/')
        with patch('main.encrypt_form', wraps=main.encrypt_form) as sign:
            self.assertEqual(main.submit(request), {'code': 200, 'seconds': 5})
        payload = sign.call_args.args[0]
        self.assertEqual(json.loads(payload['logs']), [main.build_event(self.report)])
        self.assertEqual(payload['csrf_token'], 'test+/')
        self.assertEqual(connect.call_args.args, ('clientlogusf.music.163.com',))
        args, kwargs = client.request.call_args
        self.assertEqual(args, ('POST', '/weapi/feedback/weblog?csrf_token=test%2B%2F'))
        self.assertEqual(kwargs['headers']['Cookie'], request['cookie'])
        self.assertEqual(set(parse_qs(kwargs['body'].decode())), {'params', 'encSecKey'})
        response.read.return_value = b'{"code":401}'
        self.assertEqual(main.submit(request)['error'], 'NETEASE_WEBLOG_REJECTED')
        response.read.return_value = b'<html>error</html>'
        self.assertEqual(main.submit(request)['error'], 'NETEASE_WEBLOG_RESPONSE')
        response.status = 302
        self.assertEqual(main.submit(request)['error'], 'NETEASE_WEBLOG_HTTP')
        self.assertEqual(client.close.call_count, 4)

    @patch('main.http.client.HTTPSConnection')
    def test_skips_without_account_or_duration(self, connect):
        self.assertEqual(main.submit(self.report)['error'], 'NETEASE_LOGIN_REQUIRED')
        short = dict(self.report, cookie='fixture=value', listenMs=3000)
        self.assertEqual(main.submit(short)['error'], 'LISTEN_REPORT_NOT_ELIGIBLE')
        connect.assert_not_called()

    @patch('main.encrypt_form', side_effect=AssertionError('unexpected weblog fallback'))
    @patch('main.upload_ncbl')
    def test_desktop_worker_routing_and_receipts(self, upload, _web):
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp) / 'profile.json'
            report = dict(self.report, mode='ncbl', cookie='MUSIC_U=fixture', fee=8,
                          deviceStateFile=str(state), durationMs=77958, end='interrupt')
            self.assertEqual(main.submit(report)['error'], 'LISTEN_REPORT_NOT_ELIGIBLE')
            upload.assert_not_called()
            upload.return_value = {'accepted': True, 'code': 200}
            main.submit(dict(report, action='startplay'))
            start = upload.call_args
            self.assertEqual(start.args[1:], ('_plv', report['songId'], report['playlistId'], 78))
            self.assertNotIn('fixture', state.read_text())
            upload.return_value = {'accepted': True, 'code': 200, 'playedSeconds': 5}
            self.assertEqual(main.submit(dict(report, listenMs=5900))['seconds'], 5)
            self.assertEqual(upload.call_args.kwargs['played_seconds'], 5)
            self.assertTrue(upload.call_args.kwargs['interrupted'])
            self.assertEqual(upload.call_args.kwargs['profile'], start.kwargs['profile'])
            self.assertEqual(upload.call_args.kwargs['fee'], 8)
            upload.return_value = {'accepted': False, 'code': 200, 'error': 'FILE_NOT_IN_SUCCESSFILES'}
            result = main.submit(dict(report, listenMs=80000, offsetSeconds=5, end='playend'))
            self.assertEqual(upload.call_args.args[1], '_pld')
            self.assertEqual(upload.call_args.kwargs['played_seconds'], 73)
            self.assertFalse(upload.call_args.kwargs['interrupted'])
            self.assertFalse(result['retryable'])
            self.assertEqual(result['error'], 'NETEASE_NCBL_FILE_NOT_IN_SUCCESSFILES')
            for reason, retry in [('NETWORK_AFTER_SEND: TimeoutError', False), ('NETWORK_CONNECT_FAILED', True)]:
                upload.return_value = {'accepted': False, 'error': reason}
                self.assertEqual(main.submit(dict(report, listenMs=6000))['retryable'], retry)

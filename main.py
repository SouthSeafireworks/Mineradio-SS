"""One Mineradio playback event per invocation. Input and result are JSON on stdio."""

import base64
import http.client
import json
import re
import secrets
import string
import sys
from pathlib import Path
from urllib.parse import quote, urlencode

from cryptography.hazmat.primitives import padding
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

if not getattr(sys, 'frozen', False):
    sys.path.insert(0, str(Path(__file__).resolve().parent / 'ncbl-listen-reporter'))

from ncbl import DeviceProfile, parse_cookie_string, upload_ncbl


HOST = 'clientlogusf.music.163.com'
PATH = '/weapi/feedback/weblog'
ORIGIN = 'https://music.163.com'
WEB_KEY = b'0CoJUm6Qyw8W8jud'
IV = b'0102030405060708'
MODULUS = int(
    '00e0b509f6259df8642dbc35662901477df22677ec152b5ff68ace615bb7b725152b3ab17a876aea8a5aa76d2e'
    '417629ec4ee341f56135fccf695280104e0312ecbda92557c93870114af6c9d05c4f7f0c3685b7a46bee255932575'
    'cce10b424d813cfe4875d3e82047b97ddef52741d546b8e289dc6935b3ece0462db0a22b8e7', 16,
)


def compact(value):
    return json.dumps(value, ensure_ascii=False, separators=(',', ':'), allow_nan=False)


def aes_base64(data, key):
    padder = padding.PKCS7(128).padder()
    padded = padder.update(data) + padder.finalize()
    encryptor = Cipher(algorithms.AES(key), modes.CBC(IV)).encryptor()
    return base64.b64encode(encryptor.update(padded) + encryptor.finalize())


def encrypt_form(payload, secret=None):
    if secret is None:
        alphabet = string.ascii_letters + string.digits
        secret = ''.join(secrets.choice(alphabet) for _ in range(16)).encode('ascii')
    if len(secret) != 16:
        raise ValueError('invalid key length')
    inner = aes_base64(compact(payload).encode('utf-8'), WEB_KEY)
    # The existing web client packs the 16 bytes least-significant byte first.
    encrypted_key = pow(int.from_bytes(secret, 'little'), 65537, MODULUS)
    return {'params': aes_base64(inner, secret).decode('ascii'), 'encSecKey': f'{encrypted_key:0256x}'}


def build_event(report):
    song_id = str(report['songId'])
    playlist_id = str(report.get('playlistId') or '0')
    if not re.fullmatch(r'[1-9][0-9]{0,23}', song_id) or not re.fullmatch(r'[0-9]{1,24}', playlist_id):
        raise ValueError('invalid song or playlist')
    action = report['action']
    fields = {'id': song_id, 'type': 'song', 'content': 'id=' + playlist_id,
              'mainsite': '1', 'mainsiteWeb': '1'}
    if action == 'play':
        played, duration = report['listenMs'], report.get('durationMs', 0)
        if any(type(ms) is not int or not 0 <= ms <= 43_200_000 for ms in (played, duration)):
            raise ValueError('invalid duration')
        if duration:
            played = min(played, duration)
        if played <= 3000:
            return None
        end = report.get('end', 'ui')
        if end not in ('ui', 'playend', 'interrupt'):
            raise ValueError('invalid end reason')
        # Gate on measured milliseconds before applying positive Math.round semantics.
        fields.update(time=(played + 500) // 1000, end=end, source='list',
                      sourceId=playlist_id, wifi=0, download=0)
    elif action != 'startplay':
        raise ValueError('invalid action')
    return {'action': action, 'json': fields}


def submit_desktop(report):
    cookie = report.get('cookie', '')
    if '\r' in cookie or '\n' in cookie or not parse_cookie_string(cookie).get('MUSIC_U'):
        return {'error': 'NETEASE_LOGIN_REQUIRED'}
    action = report['action']
    duration = report['durationMs']
    if action not in ('startplay', 'play') or type(duration) is not int or not 0 < duration <= 43_200_000:
        raise ValueError('invalid desktop event')
    interrupted = report.get('end') != 'playend'
    seconds = 0
    if action == 'play':
        played = report['listenMs']
        offset = report.get('offsetSeconds', 0)
        if type(played) is not int or type(offset) is not int or offset < 0:
            raise ValueError('invalid desktop segment')
        played = min(played, min(duration, 10_800_000) - offset * 1000)
        if played < (5000 if interrupted else 1000):
            return {'error': 'LISTEN_REPORT_NOT_ELIGIBLE'}
        seconds = (played + (0 if interrupted else 500)) // 1000

    profile = DeviceProfile.load(report['deviceStateFile'], device_name='Mineradio')
    result = upload_ncbl(
        cookie, '_plv' if action == 'startplay' else '_pld', report['songId'],
        report['playlistId'], (duration + 500) // 1000, fee=report.get('fee', 0),
        played_seconds=seconds, interrupted=interrupted, profile=profile, timeout=5,
    )
    # The library also checks that successfiles contains this exact upload.
    if not result.get('accepted'):
        reason = (result.get('error') or 'FAILED').split(':', 1)[0]
        return {'error': 'NETEASE_NCBL_' + reason, 'code': result.get('code'),
                'retryable': reason == 'NETWORK_CONNECT_FAILED'}
    return {'code': 200, 'seconds': result.get('playedSeconds')}


def submit(report):
    if report.get('mode') == 'ncbl':
        return submit_desktop(report)
    if report.get('mode', 'weblog') != 'weblog':
        raise ValueError('invalid report mode')
    event = build_event(report)
    if event is None:
        return {'error': 'LISTEN_REPORT_NOT_ELIGIBLE'}
    cookie = report.get('cookie', '')
    if not cookie or '\r' in cookie or '\n' in cookie:
        return {'error': 'NETEASE_LOGIN_REQUIRED'}
    csrf = next((part.strip()[7:] for part in cookie.split(';') if part.strip().startswith('__csrf=')), '')
    form = encrypt_form({'logs': compact([event]), 'csrf_token': csrf})
    headers = {
        'Content-Type': 'application/x-www-form-urlencoded', 'Cookie': cookie,
        'Origin': ORIGIN, 'Referer': ORIGIN + '/', 'Accept': '*/*',
        'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 '
                      '(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36',
    }
    # A fixed destination, no automatic redirects or retries of a submitted event.
    connection = http.client.HTTPSConnection(HOST, timeout=6)
    try:
        connection.request('POST', PATH + '?csrf_token=' + quote(csrf, safe=''),
                           body=urlencode(form).encode('ascii'), headers=headers)
        response = connection.getresponse()
        if response.status != 200:
            return {'error': 'NETEASE_WEBLOG_HTTP', 'code': response.status}
        try:
            result = json.loads(response.read(65536))
        except ValueError:
            return {'error': 'NETEASE_WEBLOG_RESPONSE'}
    finally:
        connection.close()
    code = result.get('code') if isinstance(result, dict) else None
    if code != 200:
        return {'error': 'NETEASE_WEBLOG_REJECTED', 'code': code if type(code) is int else None}
    return {'code': 200, 'seconds': event['json'].get('time')}


def main():
    prefix = 'NETEASE_WEBLOG_'
    try:
        report = json.load(sys.stdin.buffer)
        if report.get('mode') == 'ncbl':
            prefix = 'NETEASE_NCBL_'
        result = submit(report)
    except (KeyError, TypeError, ValueError, AttributeError):
        result = {'error': prefix + 'INPUT'}
    except (OSError, http.client.HTTPException):
        result = {'error': prefix + 'NETWORK'}
    # Only structured status is returned. Never echo a request, URL, or error body.
    sys.stdout.write(compact(result))


if __name__ == '__main__':
    main()

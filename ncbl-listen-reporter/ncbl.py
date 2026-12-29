"""NetEase desktop NCBL v3 listening report client.

This module handles PC clientlog uploads. Mineradio's main.py supplies the
current account, device profile and measured playback duration.
"""

from __future__ import annotations

import gzip
import http.client
import json
import os
import re
import secrets
import struct
import time
import urllib.parse
import urllib.request
import zlib
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Mapping
from urllib.parse import quote

NCBL_VERSION = 3
NCBL_MAGIC = b"NCBL"
ZK_META_BLOCK = 0x4343
NCBL_MODULUS = int(
    "FD90BD466FF9BC8A3FEC2FBCF263B90D5C564879FA5D7AAB89B31C1D5CB4139D", 16
)
RSA_EXPONENT = 65537
RSA_KEY_BYTES = 32
CHACHA_NONCE_BYTES = 12
ZSTD_RAW_BLOCK_MAX = 131072
NCBL_FRAME_CHUNK = 0x8000
NCBL_MAX_META_BYTES = 60000

UPLOAD_HOSTS = ("clientlog3.music.163.com", "music.163.com")
UPLOAD_PATH = "/api/clientlog/encrypt/upload?multiupload=true"
SONG_DETAIL_URL = "https://music.163.com/api/v3/song/detail"

APPVER = "3.1.35.205293"
APPVER_SHORT = "3.1.35"
APPVER_BUILD = "205293"
OSVER = "Microsoft-Windows-10-Professional-build-19045-64bit"
CHANNEL = "netease"
CLIENT_SIGN = (
    "18:C0:4D:B9:8F:FE@@@"
    "453832335F384641365F424635335F303030315F303031425F343434415F343643365F333638332"
    "@@@@@@"
    "6ff673ef74955b38bce2fa8562d95c976ed4758b1227c4e9ee345987cee17bc9"
)
USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; WOW64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Safari/537.36 Chrome/91.0.4472.164 "
    "NeteaseMusicDesktop/3.1.35"
)
REFERER = "https://music.163.com/di"
DEVICE_SIGN_HASH = "c9156c3"


def _compact_json(value: Any) -> bytes:
    return json.dumps(
        value, ensure_ascii=False, separators=(",", ":"), allow_nan=False
    ).encode("utf-8")


def _le32(value: int) -> bytes:
    return struct.pack("<I", value & 0xFFFFFFFF)


def _chacha_rotl(value: int, count: int) -> int:
    return ((value << count) & 0xFFFFFFFF) | (value >> (32 - count))


def _chacha_quarter_round(state: list[int], a: int, b: int, c: int, d: int) -> None:
    state[a] = (state[a] + state[b]) & 0xFFFFFFFF
    state[d] ^= state[a]
    state[d] = _chacha_rotl(state[d], 16)
    state[c] = (state[c] + state[d]) & 0xFFFFFFFF
    state[b] ^= state[c]
    state[b] = _chacha_rotl(state[b], 12)
    state[a] = (state[a] + state[b]) & 0xFFFFFFFF
    state[d] ^= state[a]
    state[d] = _chacha_rotl(state[d], 8)
    state[c] = (state[c] + state[d]) & 0xFFFFFFFF
    state[b] ^= state[c]
    state[b] = _chacha_rotl(state[b], 7)


def chacha20_xor(key: bytes, counter: int, nonce: bytes, data: bytes) -> bytes:
    """IETF ChaCha20 (RFC 8439) with a 32-bit counter and 12-byte nonce."""
    if len(key) != 32:
        raise ValueError("ChaCha20 key must be 32 bytes")
    if len(nonce) != CHACHA_NONCE_BYTES:
        raise ValueError("ChaCha20 nonce must be 12 bytes")
    if not data:
        return b""
    key_words = [int.from_bytes(key[i : i + 4], "little") for i in range(0, 32, 4)]
    nonce_words = [
        int.from_bytes(nonce[i : i + 4], "little") for i in range(0, 12, 4)
    ]
    out = bytearray(len(data))
    base_counter = counter & 0xFFFFFFFF
    for offset in range(0, len(data), 64):
        state = [
            0x61707865,
            0x3320646E,
            0x79622D32,
            0x6B206574,
            *key_words,
            (base_counter + (offset >> 6)) & 0xFFFFFFFF,
            *nonce_words,
        ]
        working = state.copy()
        for _ in range(10):
            _chacha_quarter_round(working, 0, 4, 8, 12)
            _chacha_quarter_round(working, 1, 5, 9, 13)
            _chacha_quarter_round(working, 2, 6, 10, 14)
            _chacha_quarter_round(working, 3, 7, 11, 15)
            _chacha_quarter_round(working, 0, 5, 10, 15)
            _chacha_quarter_round(working, 1, 6, 11, 12)
            _chacha_quarter_round(working, 2, 7, 8, 13)
            _chacha_quarter_round(working, 3, 4, 9, 14)
        end = min(offset + 64, len(data))
        for index in range(offset, end):
            word_index = (index - offset) // 4
            word = (working[word_index] + state[word_index]) & 0xFFFFFFFF
            shift = ((index - offset) % 4) * 8
            out[index] = data[index] ^ ((word >> shift) & 0xFF)
    return bytes(out)


def _write_zstd_block_header(out: bytearray, last: bool, size: int) -> None:
    header = (1 if last else 0) | (size << 3)
    out.extend(header.to_bytes(3, "little"))


def zstd_raw_frame(data: bytes) -> bytes:
    """Build a valid zstd frame made of uncompressed (raw) blocks.

    The desktop client accepts raw blocks; this avoids a zstd dependency.
    """
    length = len(data)
    out = bytearray(b"\x28\xb5\x2f\xfd\xa0")
    out.extend(_le32(length))
    if length == 0:
        _write_zstd_block_header(out, True, 0)
        return bytes(out)
    offsets = range(0, length, ZSTD_RAW_BLOCK_MAX)
    for offset in offsets:
        end = min(offset + ZSTD_RAW_BLOCK_MAX, length)
        _write_zstd_block_header(out, end == length, end - offset)
        out.extend(data[offset:end])
    return bytes(out)


def derive_public_key(key_a: bytes) -> bytes:
    if len(key_a) != 32:
        raise ValueError("NCBL keyA must be 32 bytes")
    value = pow(int.from_bytes(key_a, "big"), RSA_EXPONENT, NCBL_MODULUS)
    return value.to_bytes(RSA_KEY_BYTES, "big")


def encrypt_ncbl(
    meta: bytes,
    body: bytes,
    *,
    key_a: bytes | None = None,
    uuid_bytes: bytes | None = None,
    base_seq: int | None = None,
) -> bytes:
    """Encrypt one NCBL v3 payload (meta block + zstd body frames)."""
    if key_a is None:
        key_a = bytearray(secrets.token_bytes(32))
        if key_a[0] >= 0xA3:
            key_a[0] = 0xA2
        key_a = bytes(key_a)
    if len(key_a) != 32:
        raise ValueError("NCBL keyA must be 32 bytes")
    key_b = derive_public_key(key_a)

    if uuid_bytes is None:
        uuid_bytes = bytearray(secrets.token_bytes(16))
    else:
        uuid_bytes = bytearray(uuid_bytes)
    if len(uuid_bytes) != 16:
        raise ValueError("NCBL uuid must be 16 bytes")
    uuid_bytes[6] = (uuid_bytes[6] & 0x0F) | 0x40
    uuid_bytes[8] = (uuid_bytes[8] & 0x3F) | 0x80
    uuid_bytes = bytes(uuid_bytes)

    nonce = uuid_bytes[:CHACHA_NONCE_BYTES]
    counter = int.from_bytes(uuid_bytes[12:16], "little") >> 2
    if base_seq is None:
        base_seq = secrets.randbelow(65536)

    meta_cipher = chacha20_xor(key_b, counter, nonce, meta)
    meta_block = struct.pack("<HH", ZK_META_BLOCK, len(meta_cipher)) + meta_cipher

    compressed = zstd_raw_frame(body)
    trailing = bytearray()
    seq = base_seq
    offset = 0
    while True:
        end = min(offset + NCBL_FRAME_CHUNK, len(compressed))
        chunk = compressed[offset:end]
        cipher = chacha20_xor(key_a, counter, nonce, chunk)
        trailing.extend(struct.pack("<HI", len(cipher), seq))
        trailing.extend(cipher)
        seq += 1
        if end >= len(compressed):
            break
        offset = end
    frame_count = seq - base_seq

    header_len = 70 + len(meta_block)
    out = bytearray()
    out.extend(NCBL_MAGIC)
    out.extend(_le32(NCBL_VERSION))
    out.extend(struct.pack("<H", header_len))
    out.extend(uuid_bytes)
    out.extend(key_b)
    out.extend(_le32(base_seq))
    out.extend(_le32(base_seq + frame_count - 1))
    out.extend(_le32(len(trailing)))
    out.extend(meta_block)
    out.extend(trailing)
    return bytes(out)


DEFAULT_DEVICE_NAME = "Mineradio"


def normalize_device_name(value: Any, default: str = DEFAULT_DEVICE_NAME) -> str:
    text = str(value or "").strip()
    if not text or len(text) > 64 or any(ord(char) < 32 for char in text):
        return default
    return text


@dataclass
class DeviceProfile:
    device_id: str
    wnmcid: str
    nmtid: str
    nuid: str
    device_name: str = DEFAULT_DEVICE_NAME

    @classmethod
    def generate(
        cls, now_ms: int | None = None, device_name: str = DEFAULT_DEVICE_NAME
    ) -> "DeviceProfile":
        if now_ms is None:
            now_ms = int(time.time() * 1000)
        letters = "abcdefghijklmnopqrstuvwxyz"
        prefix = "".join(secrets.choice(letters) for _ in range(6))
        return cls(
            device_id=secrets.token_hex(26).upper(),
            wnmcid=f"{prefix}.{now_ms}.01.0",
            nmtid=secrets.token_hex(16),
            nuid=secrets.token_hex(32),
            device_name=normalize_device_name(device_name),
        )

    @classmethod
    def load(
        cls,
        path: str | os.PathLike[str],
        device_name: str | None = None,
    ) -> "DeviceProfile":
        file_path = Path(path)
        try:
            data = json.loads(file_path.read_text(encoding="utf-8"))
            profile = cls(
                device_id=str(data["deviceId"]),
                wnmcid=str(data["wnmcid"]),
                nmtid=str(data["nmtid"]),
                nuid=str(data["nuid"]),
                device_name=normalize_device_name(
                    data.get("deviceName", data.get("mode", ""))
                ),
            )
            if not (
                re.fullmatch(r"[0-9A-F]{52}", profile.device_id)
                and re.fullmatch(r"[a-z]{6}\.\d+\.01\.0", profile.wnmcid)
                and re.fullmatch(r"[0-9a-f]{32}", profile.nmtid)
                and re.fullmatch(r"[0-9a-f]{64}", profile.nuid)
            ):
                raise ValueError("invalid device state")
            if device_name is not None:
                profile.device_name = normalize_device_name(device_name)
            if not data.get("deviceName") or data.get("deviceName") != profile.device_name:
                profile.save(file_path)
            return profile
        except (OSError, ValueError, KeyError, TypeError):
            pass
        profile = cls.generate(device_name=device_name or DEFAULT_DEVICE_NAME)
        profile.save(file_path)
        return profile

    def save(self, path: str | os.PathLike[str]) -> None:
        file_path = Path(path)
        file_path.parent.mkdir(parents=True, exist_ok=True)
        temp = file_path.with_name(file_path.name + f".tmp-{os.getpid()}")
        temp.write_text(
            json.dumps(
                {
                    "deviceId": self.device_id,
                    "wnmcid": self.wnmcid,
                    "nmtid": self.nmtid,
                    "nuid": self.nuid,
                    "deviceName": self.device_name,
                },
                ensure_ascii=False,
                indent=2,
            ),
            encoding="utf-8",
        )
        os.replace(temp, file_path)


def parse_cookie_string(cookie: str) -> dict[str, str]:
    result: dict[str, str] = {}
    for part in (cookie or "").split(";"):
        part = part.strip()
        if not part or "=" not in part:
            continue
        name, value = part.split("=", 1)
        name = name.strip()
        if name:
            result[name] = value.strip()
    return result


def build_cookie_pairs(
    cookie: str,
    profile: DeviceProfile,
    now_ms: int | None = None,
) -> list[tuple[str, str]]:
    cookies = parse_cookie_string(cookie)
    music_u = cookies.get("MUSIC_U", "")
    if not music_u:
        raise ValueError("MUSIC_U is required for desktop reporting")
    if now_ms is None:
        now_ms = int(time.time() * 1000)
    nuid = profile.nuid
    return [
        ("JSESSIONID-WYYY", ""),
        ("MUSIC_U", music_u),
        ("NMTID", profile.nmtid),
        ("WEVNSM", "1.0.0"),
        ("WNMCID", profile.wnmcid),
        ("__csrf", cookies.get("__csrf", "")),
        ("__remember_me", "true"),
        ("_iuqxldmzr_", "33"),
        ("_ntes_nnid", f"{nuid},{now_ms}"),
        ("_ntes_nuid", nuid),
        ("appver", APPVER),
        ("channel", CHANNEL),
        ("clientSign", CLIENT_SIGN),
        ("deviceId", profile.device_id),
        ("mode", normalize_device_name(profile.device_name)),
        ("ntes_kaola_ad", "1"),
        ("os", "pc"),
        ("osver", OSVER),
    ]


def _validate_id(value: Any, name: str, allow_zero: bool = False) -> str:
    text = str(value).strip()
    if not re.fullmatch(r"[0-9]{1,24}", text):
        raise ValueError(f"invalid {name}")
    if not allow_zero and int(text) <= 0:
        raise ValueError(f"invalid {name}")
    return text


def parse_song_meta(payload: Any) -> dict[str, Any]:
    if not isinstance(payload, dict):
        raise ValueError("invalid song detail payload")
    songs = payload.get("songs")
    if not isinstance(songs, list) or not songs or not isinstance(songs[0], dict):
        raise ValueError("song not found")
    song = songs[0]
    try:
        track_id = int(song["id"])
        duration_ms = int(song.get("dt") or 0)
        fee = int(song.get("fee") or 0)
        album = song.get("al") if isinstance(song.get("al"), dict) else {}
        album_id = int(album.get("id") or 0)
    except (KeyError, TypeError, ValueError) as exc:
        raise ValueError("invalid song detail fields") from exc
    if track_id <= 0:
        raise ValueError("invalid song id")
    artists = [
        str(item.get("name"))
        for item in (song.get("ar") or [])
        if isinstance(item, dict) and item.get("name")
    ]
    duration_seconds = max(1, (duration_ms + 500) // 1000) if duration_ms > 0 else 0
    return {
        "id": str(track_id),
        "name": str(song.get("name") or ""),
        "artists": "/".join(artists),
        "durationSeconds": duration_seconds,
        "durationMs": duration_ms,
        "fee": max(0, min(fee, 255)),
        "albumId": max(0, album_id),
        "albumName": str(album.get("name") or ""),
    }


def fetch_song_meta(track_id: Any, timeout: float = 10.0) -> dict[str, Any]:
    track = _validate_id(track_id, "track id")
    body = urllib.parse.urlencode(
        {"c": json.dumps([{"id": int(track)}], separators=(",", ":"))}
    ).encode("ascii")
    request = urllib.request.Request(
        SONG_DETAIL_URL,
        data=body,
        headers={
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36",
            "Referer": "https://music.163.com/",
            "Content-Type": "application/x-www-form-urlencoded",
        },
    )
    with urllib.request.urlopen(request, timeout=timeout) as response:
        if getattr(response, "status", 200) != 200:
            raise ValueError(f"song detail HTTP {response.status}")
        raw = response.read(512 * 1024)
    try:
        payload = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError) as exc:
        raise ValueError("invalid song detail response") from exc
    return parse_song_meta(payload)


def build_record(
    action: str,
    track_id: Any,
    source_id: Any,
    duration: Any,
    *,
    fee: Any = 0,
    played_seconds: Any = 0,
    interrupted: bool = False,
    now_ms: int | None = None,
) -> dict[str, Any]:
    if action not in ("_plv", "_pld"):
        raise ValueError("action must be _plv or _pld")
    track = _validate_id(track_id, "track id")
    source = _validate_id(source_id, "source id", allow_zero=True)
    try:
        duration_value = int(duration)
        fee_value = int(fee)
        played_value = int(played_seconds)
    except (TypeError, ValueError) as exc:
        raise ValueError("duration, fee and played seconds must be integers") from exc
    if not 0 <= duration_value <= 24 * 60 * 60:
        raise ValueError("duration out of range")
    if not 0 <= fee_value <= 255:
        raise ValueError("fee out of range")
    if now_ms is None:
        now_ms = int(time.time() * 1000)

    record: dict[str, Any] = {
        "mode": "circulation",
        "download": 0,
        "alg": "",
        "status": "front",
        "id": track,
        "bitrate": 320,
        "type": "song",
        "is_listentogether": 0,
        "source": "list",
        "is_heart": 0,
        "resource_ratio": "",
        "resource_time": duration_value,
        "bitrate_level": "exhigh",
        "vipType": "0",
        "fee": fee_value,
        "file": 4,
        "rightSource": 0,
        "sourceId": source,
        "sourcetype": "track",
        "libra_abt": "",
        "channel": CHANNEL,
        "curStartChannel": "",
    }
    if action == "_plv":
        record.update(
            {
                "musiceffect_id": "",
                "app_mode": 2,
                "_addrefer": (
                    f"[F:63][{now_ms}#933#{APPVER_SHORT}#{APPVER_BUILD}#{DEVICE_SIGN_HASH}]"
                    f"[e][2][23][cell_pc_songlist_song:2|page_pc_songlist_songflow|"
                    f"page_mine_like_music][{track}:song:x:x|:::|{source}:list::]"
                ),
                "_multirefers": [
                    "[F:26][s][18][_ai]",
                    "[F:26][s][12][_ai]",
                    (
                        f"[F:63][{now_ms}#933#{APPVER_SHORT}#{APPVER_BUILD}#{DEVICE_SIGN_HASH}]"
                        "[e][2][8][cell_pc_main_tab_entrance:6|page_pc_main_tab]"
                        "[我喜欢的音乐:spm::|:::]"
                    ),
                    "[F:26][s][5][_ai]",
                    "[F:26][s][0][_ai]",
                ],
            }
        )
    else:
        played = max(0, min(played_value, max(duration_value, 0)))
        record.update(
            {
                "time": played,
                "realtime": played,
                "musiceffect_id": "1001",
                "app_mode": 1,
                "lyriceffect": "default",
                "displayMode": "classic",
                "end": "interrupt" if interrupted else "playend",
                "_addrefer": (
                    f"[F:63][{now_ms}#616#{APPVER_SHORT}#{APPVER_BUILD}#{DEVICE_SIGN_HASH}]"
                    f"[e][2][92][btn_pc_cover_play|cell_pc_songlist_song:6|"
                    f"page_pc_songlist_songflow|page_mine_like_music]"
                    f"[:::|{track}:song:x:x|:::|{source}:list::]"
                ),
                "_multirefers": [
                    "[F:26][s][87][_ai]",
                    "[F:26][s][81][_ai]",
                    "[F:26][s][75][_ai]",
                    "[F:26][s][69][_ai]",
                    "[F:26][s][63][_ai]",
                ],
            }
        )
    return record


def build_log_line(
    action: str, record: Mapping[str, Any], timestamp: int | None = None
) -> bytes:
    if timestamp is None:
        timestamp = int(time.time())
    return (
        str(int(timestamp)).encode("ascii")
        + b"\x01"
        + action.encode("ascii")
        + b"\x01"
        + _compact_json(record)
    )


def build_multipart(
    payload: bytes,
    *,
    boundary: str | None = None,
    file_name: str | None = None,
) -> tuple[bytes, str, str]:
    if boundary is None:
        boundary = secrets.token_hex(16)
    if file_name is None:
        suffix = secrets.randbits(32)
        if suffix == 0:
            suffix = 1
        file_name = f"op_{10000 + (suffix % 90000)}_0_{suffix}"
    body = (
        f"--{boundary}\r\n"
        f'Content-Disposition: form-data; name="file"; filename="{file_name}"\r\n'
        "Content-Type: multipart/form-data\r\n\r\n"
    ).encode("utf-8")
    body += payload
    body += f"\r\n--{boundary}--\r\n".encode("ascii")
    return body, boundary, file_name


@dataclass
class PreparedUpload:
    action: str
    record: dict[str, Any]
    line: bytes
    meta: bytes
    payload: bytes
    file_name: str
    boundary: str
    body: bytes
    headers: dict[str, str]
    cookie_header: str


def prepare_upload(
    cookie: str,
    action: str,
    track_id: Any,
    source_id: Any,
    duration: Any,
    *,
    fee: Any = 0,
    played_seconds: Any = 0,
    interrupted: bool = False,
    profile: DeviceProfile | None = None,
    now_ms: int | None = None,
    now_sec: int | None = None,
    key_a: bytes | None = None,
    uuid_bytes: bytes | None = None,
    base_seq: int | None = None,
    boundary: str | None = None,
    file_name: str | None = None,
) -> PreparedUpload:
    if profile is None:
        profile = DeviceProfile.generate(now_ms)
    if now_ms is None:
        now_ms = int(time.time() * 1000)
    if now_sec is None:
        now_sec = int(time.time())
    pairs = build_cookie_pairs(cookie, profile, now_ms)
    meta_obj = {name: value for name, value in pairs if name != "__remember_me"}
    meta = _compact_json(meta_obj)
    if len(meta) >= NCBL_MAX_META_BYTES:
        raise ValueError("meta too large")
    record = build_record(
        action,
        track_id,
        source_id,
        duration,
        fee=fee,
        played_seconds=played_seconds,
        interrupted=interrupted,
        now_ms=now_ms,
    )
    line = build_log_line(action, record, now_sec)
    payload = encrypt_ncbl(
        meta, line, key_a=key_a, uuid_bytes=uuid_bytes, base_seq=base_seq
    )
    body, boundary, file_name = build_multipart(
        payload, boundary=boundary, file_name=file_name
    )
    cookie_parts = []
    for name, value in pairs:
        if name == "mode" or any(ord(char) > 127 for char in value):
            value = quote(value, safe="-_.!~*'()")
        cookie_parts.append(f"{name}={value}")
    cookie_header = "; ".join(cookie_parts)
    headers = {
        "Content-Type": f"multipart/form-data; boundary={boundary}",
        "Referer": REFERER,
        "User-Agent": USER_AGENT,
        "Accept-Encoding": "gzip,deflate",
        "Accept-Language": "zh-CN,zh;q=0.8",
        "Cookie": cookie_header,
    }
    return PreparedUpload(
        action=action,
        record=record,
        line=line,
        meta=meta,
        payload=payload,
        file_name=file_name,
        boundary=boundary,
        body=body,
        headers=headers,
        cookie_header=cookie_header,
    )


def _decode_body(data: bytes, encoding: str | None) -> bytes:
    if not encoding:
        return data
    encodings = [item.strip().lower() for item in encoding.split(",") if item.strip()]
    for encoding_name in reversed(encodings):
        if encoding_name == "gzip":
            data = gzip.decompress(data)
        elif encoding_name == "deflate":
            try:
                data = zlib.decompress(data)
            except zlib.error:
                data = zlib.decompress(data, -zlib.MAX_WBITS)
    return data


def parse_upload_response(
    http_status: int, body: bytes, file_name: str, content_encoding: str | None = None
) -> dict[str, Any]:
    result: dict[str, Any] = {
        "accepted": False,
        "httpStatus": http_status,
        "code": None,
        "successFiles": [],
        "fileName": file_name,
        "error": None,
    }
    if not 200 <= http_status < 300:
        result["error"] = f"HTTP_{http_status}"
        return result
    try:
        decoded = _decode_body(body, content_encoding)
        parsed = json.loads(decoded.decode("utf-8"))
    except (OSError, ValueError, zlib.error):
        result["error"] = "INVALID_RESPONSE_JSON"
        return result
    if not isinstance(parsed, dict):
        result["error"] = "INVALID_RESPONSE_JSON"
        return result
    code = parsed.get("code")
    if type(code) is not int:
        result["error"] = "INVALID_RESPONSE_CODE"
        return result
    result["code"] = code
    data = parsed.get("data")
    files = data.get("successfiles") if isinstance(data, dict) else None
    if isinstance(files, list):
        result["successFiles"] = [str(item) for item in files]
    if code != 200:
        result["error"] = f"REJECTED_CODE_{code}"
        return result
    if file_name not in result["successFiles"]:
        result["error"] = "FILE_NOT_IN_SUCCESSFILES"
        return result
    result["accepted"] = True
    return result


def upload_ncbl(
    cookie: str,
    action: str,
    track_id: Any,
    source_id: Any,
    duration: Any,
    *,
    fee: Any = 0,
    played_seconds: Any = 0,
    interrupted: bool = False,
    profile: DeviceProfile | None = None,
    now_ms: int | None = None,
    now_sec: int | None = None,
    timeout: float = 15.0,
) -> dict[str, Any]:
    prepared = prepare_upload(
        cookie,
        action,
        track_id,
        source_id,
        duration,
        fee=fee,
        played_seconds=played_seconds,
        interrupted=interrupted,
        profile=profile,
        now_ms=now_ms,
        now_sec=now_sec,
    )
    last_connect_error: str | None = None
    for host in UPLOAD_HOSTS:
        connection = http.client.HTTPSConnection(host, timeout=timeout)
        try:
            try:
                connection.connect()
            except OSError as exc:
                last_connect_error = f"{host}: {exc.__class__.__name__}"
                connection.close()
                continue
            try:
                connection.request("POST", UPLOAD_PATH, prepared.body, prepared.headers)
                response = connection.getresponse()
                raw = response.read(1024 * 1024)
                parsed = parse_upload_response(
                    response.status, raw, prepared.file_name, response.getheader("Content-Encoding")
                )
                parsed["host"] = host
                parsed["action"] = action
                if action == "_pld":
                    parsed["playedSeconds"] = prepared.record.get("time", 0)
                return parsed
            except (OSError, http.client.HTTPException) as exc:
                # The request may already have reached the server. Never retry it.
                return {
                    "accepted": False,
                    "host": host,
                    "action": action,
                    "fileName": prepared.file_name,
                    "error": f"NETWORK_AFTER_SEND: {exc.__class__.__name__}",
                }
        finally:
            connection.close()
    return {
        "accepted": False,
        "host": None,
        "action": action,
        "fileName": prepared.file_name,
        "error": "NETWORK_CONNECT_FAILED",
        "detail": last_connect_error,
    }


__all__ = [
    "APPVER",
    "CHANNEL",
    "CLIENT_SIGN",
    "DEFAULT_DEVICE_NAME",
    "DeviceProfile",
    "NCBL_MODULUS",
    "PreparedUpload",
    "UPLOAD_HOSTS",
    "UPLOAD_PATH",
    "build_cookie_pairs",
    "build_log_line",
    "build_multipart",
    "build_record",
    "chacha20_xor",
    "derive_public_key",
    "encrypt_ncbl",
    "fetch_song_meta",
    "normalize_device_name",
    "parse_cookie_string",
    "parse_song_meta",
    "parse_upload_response",
    "prepare_upload",
    "upload_ncbl",
    "zstd_raw_frame",
]

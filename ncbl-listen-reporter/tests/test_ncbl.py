from __future__ import annotations

import gzip
import json
import struct
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import ncbl


class ChaCha20Tests(unittest.TestCase):
    def test_rfc8439_vector(self):
        key = bytes(range(32))
        nonce = bytes.fromhex("000000000000004a00000000")
        plaintext = (
            b"Ladies and Gentlemen of the class of '99: If I could offer you "
            b"only one tip for the future, sunscreen would be it."
        )
        expected = bytes.fromhex(
            "6e2e359a2568f98041ba0728dd0d6981"
            "e97e7aec1d4360c20a27afccfd9fae0b"
            "f91b65c5524733ab8f593dabcd62b357"
            "1639d624e65152ab8f530c359f0861d8"
            "07ca0dbf500d6a6156a38e088a22b65e"
            "52bc514d16ccf806818ce91ab7793736"
            "5af90bbf74a35be6b40b8eedf2785e42"
            "874d"
        )
        actual = ncbl.chacha20_xor(key, 1, nonce, plaintext)
        self.assertEqual(actual, expected)
        self.assertEqual(ncbl.chacha20_xor(key, 1, nonce, actual), plaintext)


class ZstdRawFrameTests(unittest.TestCase):
    def test_blocks_are_valid_raw_blocks(self):
        for length in (0, 1, 17, 131072, 131073, 300000):
            data = bytes((index * 37) % 256 for index in range(length))
            frame = ncbl.zstd_raw_frame(data)
            self.assertEqual(frame[:5], b"\x28\xb5\x2f\xfd\xa0")
            self.assertEqual(int.from_bytes(frame[5:9], "little"), length)
            offset = 9
            chunks = []
            while True:
                header = int.from_bytes(frame[offset : offset + 3], "little")
                offset += 3
                last = header & 1
                block_type = (header >> 1) & 0x3
                block_size = header >> 3
                self.assertEqual(block_type, 0)
                chunks.append(frame[offset : offset + block_size])
                offset += block_size
                self.assertLessEqual(block_size, ncbl.ZSTD_RAW_BLOCK_MAX)
                if last:
                    break
            self.assertEqual(b"".join(chunks), data)
            self.assertEqual(offset, len(frame))

    def test_zstandard_decompresses(self):
        try:
            import zstandard
        except ImportError:
            self.skipTest("zstandard not installed")
        data = ("网易云 NCBL 测试 " * 5000).encode("utf-8")
        frame = ncbl.zstd_raw_frame(data)
        self.assertEqual(
            zstandard.ZstdDecompressor().decompress(frame, max_output_size=len(data)),
            data,
        )


class NcblEncryptTests(unittest.TestCase):
    def test_roundtrip_header_meta_and_frames(self):
        key_a = bytes(range(1, 33))
        uuid_bytes = bytes(range(16))
        base_seq = 4321
        meta = json.dumps(
            {"MUSIC_U": "u", "deviceId": "D", "os": "pc"}, separators=(",", ":")
        ).encode("utf-8")
        body = (
            "1700000000\x01_pld\x01"
            '{"id":"1472252408","time":60,"_multirefers":["中文"]}'
        ).encode("utf-8")
        frame = ncbl.encrypt_ncbl(
            meta, body, key_a=key_a, uuid_bytes=uuid_bytes, base_seq=base_seq
        )

        self.assertEqual(frame[:4], b"NCBL")
        self.assertEqual(int.from_bytes(frame[4:8], "little"), 3)
        header_len = int.from_bytes(frame[8:10], "little")
        uuid_out = frame[10:26]
        key_b = frame[26:58]
        first_seq = int.from_bytes(frame[58:62], "little")
        last_seq = int.from_bytes(frame[62:66], "little")
        trailing_len = int.from_bytes(frame[66:70], "little")

        self.assertEqual((uuid_out[6] & 0xF0), 0x40)
        self.assertEqual((uuid_out[8] & 0xC0), 0x80)
        self.assertEqual(key_b, ncbl.derive_public_key(key_a))
        self.assertEqual(first_seq, base_seq)
        self.assertEqual(header_len, 70 + 4 + len(meta))
        self.assertEqual(trailing_len, len(frame) - header_len)

        nonce = uuid_out[:12]
        counter = int.from_bytes(uuid_out[12:16], "little") >> 2

        meta_offset = 70
        magic = int.from_bytes(frame[meta_offset : meta_offset + 2], "little")
        meta_len = int.from_bytes(frame[meta_offset + 2 : meta_offset + 4], "little")
        self.assertEqual(magic, 0x4343)
        meta_cipher = frame[meta_offset + 4 : meta_offset + 4 + meta_len]
        self.assertEqual(ncbl.chacha20_xor(key_b, counter, nonce, meta_cipher), meta)

        trailing = frame[header_len : header_len + trailing_len]
        offset = 0
        seq = base_seq
        encrypted_chunks = []
        while offset < len(trailing):
            chunk_len = int.from_bytes(trailing[offset : offset + 2], "little")
            chunk_seq = int.from_bytes(trailing[offset + 2 : offset + 6], "little")
            offset += 6
            self.assertEqual(chunk_seq, seq)
            encrypted_chunks.append(trailing[offset : offset + chunk_len])
            offset += chunk_len
            seq += 1
        self.assertEqual(offset, len(trailing))
        self.assertEqual(last_seq, seq - 1)

        plain_chunks = [
            ncbl.chacha20_xor(key_a, counter, nonce, chunk)
            for chunk in encrypted_chunks
        ]
        self.assertEqual(b"".join(plain_chunks), ncbl.zstd_raw_frame(body))

    def test_default_key_leading_byte_bound(self):
        meta = b'{"a":1}'
        for _ in range(30):
            frame = ncbl.encrypt_ncbl(meta, b"x" * 100)
            self.assertEqual(frame[:4], b"NCBL")
            self.assertEqual(int.from_bytes(frame[4:8], "little"), 3)
            self.assertLessEqual(int.from_bytes(frame[26:58], "big"), ncbl.NCBL_MODULUS)


class SongMetaTests(unittest.TestCase):
    def test_parse_song_meta(self):
        payload = {
            "songs": [
                {
                    "id": 1833805540,
                    "name": "皎洁的笑颜 Moonlike Smile",
                    "dt": 77958,
                    "fee": 0,
                    "al": {"id": 125398111, "name": "原神"},
                    "ar": [{"name": "陈致逸"}, {"name": "HOYO-MiX"}],
                }
            ]
        }
        meta = ncbl.parse_song_meta(payload)
        self.assertEqual(meta["id"], "1833805540")
        self.assertEqual(meta["name"], "皎洁的笑颜 Moonlike Smile")
        self.assertEqual(meta["artists"], "陈致逸/HOYO-MiX")
        self.assertEqual(meta["durationSeconds"], 78)
        self.assertEqual(meta["fee"], 0)
        self.assertEqual(meta["albumId"], 125398111)

    def test_parse_song_meta_errors(self):
        with self.assertRaises(ValueError):
            ncbl.parse_song_meta({})
        with self.assertRaises(ValueError):
            ncbl.parse_song_meta({"songs": []})
        with self.assertRaises(ValueError):
            ncbl.parse_song_meta({"songs": [{"id": 0}]})


class RecordAndUploadTests(unittest.TestCase):
    def _profile(self):
        return ncbl.DeviceProfile(
            device_id="A" * 52,
            wnmcid="abcdef.1700000000000.01.0",
            nmtid="b" * 32,
            nuid="c" * 64,
        )

    def test_cookie_pairs_and_meta(self):
        profile = self._profile()
        cookie = "foo=bar; MUSIC_U=music-u-value; __csrf=csrf-value"
        pairs = ncbl.build_cookie_pairs(cookie, profile, 1700000000000)
        mapping = dict(pairs)
        self.assertEqual(pairs[0], ("JSESSIONID-WYYY", ""))
        self.assertEqual(mapping["MUSIC_U"], "music-u-value")
        self.assertEqual(mapping["__csrf"], "csrf-value")
        self.assertEqual(mapping["appver"], "3.1.35.205293")
        self.assertEqual(mapping["os"], "pc")
        self.assertEqual(mapping["deviceId"], "A" * 52)
        self.assertEqual(mapping["mode"], "Mineradio")
        self.assertEqual(mapping["_ntes_nnid"], f"{'c' * 64},1700000000000")
        self.assertNotIn("foo", mapping)
        with self.assertRaises(ValueError):
            ncbl.build_cookie_pairs("__csrf=only-csrf", profile)

    def test_records(self):
        start = ncbl.build_record(
            "_plv", 1472252408, 123456, 234, fee=8, now_ms=1700000000000
        )
        self.assertEqual(start["app_mode"], 2)
        self.assertEqual(start["resource_time"], 234)
        self.assertEqual(start["fee"], 8)
        self.assertNotIn("time", start)
        self.assertNotIn("end", start)
        self.assertIn("我喜欢的音乐", start["_multirefers"][2])
        self.assertIn("1472252408:song:x:x", start["_addrefer"])

        played = ncbl.build_record(
            "_pld",
            1472252408,
            123456,
            200,
            played_seconds=999,
            interrupted=True,
            now_ms=1700000000000,
        )
        self.assertEqual(played["time"], 200)
        self.assertEqual(played["realtime"], 200)
        self.assertEqual(played["end"], "interrupt")
        self.assertEqual(played["app_mode"], 1)
        self.assertEqual(played["musiceffect_id"], "1001")
        self.assertEqual(played["sourceId"], "123456")

        completed = ncbl.build_record("_pld", 1, 0, 200, played_seconds=61)
        self.assertEqual(completed["end"], "playend")
        self.assertEqual(completed["time"], 61)

        clamped = ncbl.build_record("_pld", 1, 0, 200, played_seconds=-5)
        self.assertEqual(clamped["time"], 0)

    def test_log_line(self):
        record = ncbl.build_record("_plv", 123, 456, 100, now_ms=1700000000000)
        line = ncbl.build_log_line("_plv", record, timestamp=1700000000)
        self.assertTrue(line.startswith(b"1700000000\x01_plv\x01{"))
        parts = line.split(b"\x01")
        self.assertEqual(len(parts), 3)
        self.assertEqual(json.loads(parts[2].decode("utf-8")), record)
        self.assertIn("我喜欢的音乐".encode("utf-8"), line)

    def test_prepare_upload_multipart_headers(self):
        profile = self._profile()
        profile.device_name = "桌面"
        prepared = ncbl.prepare_upload(
            "MUSIC_U=u; __csrf=c",
            "_pld",
            1472252408,
            "123456",
            200,
            fee=1,
            played_seconds=61,
            interrupted=False,
            profile=profile,
            now_ms=1700000000000,
            now_sec=1700000000,
            key_a=bytes(range(32)),
            uuid_bytes=b"\x01" * 16,
            base_seq=7,
            boundary="fixedboundary",
            file_name="op_12345_0_1",
        )
        self.assertEqual(prepared.file_name, "op_12345_0_1")
        self.assertTrue(
            prepared.headers["Content-Type"].startswith(
                "multipart/form-data; boundary=fixedboundary"
            )
        )
        self.assertIn("MUSIC_U=u", prepared.cookie_header)
        self.assertIn("__remember_me=true", prepared.cookie_header)
        self.assertIn("mode=%E6%A1%8C%E9%9D%A2", prepared.cookie_header)
        meta = json.loads(prepared.meta.decode("utf-8"))
        self.assertNotIn("__remember_me", meta)
        self.assertEqual(meta["__csrf"], "c")
        self.assertEqual(meta["mode"], "桌面")
        self.assertTrue(prepared.body.startswith(b"--fixedboundary\r\n"))
        self.assertIn(b'name="file"; filename="op_12345_0_1"', prepared.body)
        self.assertTrue(prepared.body.endswith(b"\r\n--fixedboundary--\r\n"))
        self.assertIn(prepared.payload, prepared.body)

    def test_parse_upload_response(self):
        ok = ncbl.parse_upload_response(
            200,
            json.dumps(
                {"code": 200, "data": {"successfiles": ["op_1_0_1"]}}
            ).encode("utf-8"),
            "op_1_0_1",
        )
        self.assertTrue(ok["accepted"])
        self.assertEqual(ok["successFiles"], ["op_1_0_1"])

        gz = ncbl.parse_upload_response(
            200,
            gzip.compress(
                json.dumps(
                    {"code": 200, "data": {"successfiles": ["op_1_0_1"]}}
                ).encode("utf-8")
            ),
            "op_1_0_1",
            "gzip",
        )
        self.assertTrue(gz["accepted"])

        missing = ncbl.parse_upload_response(
            200,
            json.dumps({"code": 200, "data": {"successfiles": ["other"]}}).encode(
                "utf-8"
            ),
            "op_1_0_1",
        )
        self.assertFalse(missing["accepted"])
        self.assertEqual(missing["error"], "FILE_NOT_IN_SUCCESSFILES")

        rejected = ncbl.parse_upload_response(
            200, json.dumps({"code": 301}).encode("utf-8"), "op_1_0_1"
        )
        self.assertFalse(rejected["accepted"])
        self.assertEqual(rejected["error"], "REJECTED_CODE_301")

        invalid = ncbl.parse_upload_response(200, b"not json", "op_1_0_1")
        self.assertFalse(invalid["accepted"])
        self.assertEqual(invalid["error"], "INVALID_RESPONSE_JSON")

        http_error = ncbl.parse_upload_response(503, b"", "op_1_0_1")
        self.assertFalse(http_error["accepted"])
        self.assertEqual(http_error["error"], "HTTP_503")


class DeviceProfileTests(unittest.TestCase):
    def test_persistence_and_format(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "nested" / "state.json"
            first = ncbl.DeviceProfile.load(path)
            self.assertTrue(path.is_file())
            self.assertEqual(first.device_name, "Mineradio")
            second = ncbl.DeviceProfile.load(path)
            self.assertEqual(first, second)
            self.assertRegex(first.device_id, r"^[0-9A-F]{52}$")
            self.assertRegex(first.wnmcid, r"^[a-z]{6}\.\d+\.01\.0$")
            self.assertRegex(first.nmtid, r"^[0-9a-f]{32}$")
            self.assertRegex(first.nuid, r"^[0-9a-f]{64}$")
            renamed = ncbl.DeviceProfile.load(path, device_name="测试电脑")
            self.assertEqual(renamed.device_name, "测试电脑")
            self.assertEqual(renamed.device_id, first.device_id)
            self.assertEqual(ncbl.DeviceProfile.load(path).device_name, "测试电脑")


if __name__ == "__main__":
    unittest.main()

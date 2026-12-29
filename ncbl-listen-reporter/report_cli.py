#!/usr/bin/env python3
"""CLI and interactive entry for the standalone NetEase desktop NCBL v3 client."""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
from pathlib import Path

from ncbl import (
    DeviceProfile,
    fetch_song_meta,
    prepare_upload,
    upload_ncbl,
)

VERSION = "1.2.0"


def _read_cookie(args: argparse.Namespace) -> str:
    if args.cookie_file:
        return Path(args.cookie_file).read_text(encoding="utf-8").strip()
    inline = args.cookie or os.environ.get("NETEASE_COOKIE", "")
    if inline:
        return inline.strip()
    raise SystemExit("missing cookie: pass --cookie-file, --cookie, or NETEASE_COOKIE")


def _common_parser(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--cookie-file", help="file containing the raw NetEase cookie")
    parser.add_argument("--cookie", help="raw cookie string (visible in process args)")
    parser.add_argument("--state-file", default="ncbl-device-state.json")
    parser.add_argument("--device-name", help="device display name written to mode; default Mineradio")
    parser.add_argument("--track-id", required=True, type=int)
    parser.add_argument("--source-id", type=int, default=None, help="playlist/album source id (default: album id)")
    parser.add_argument("--duration", type=int, default=None, help="track duration in seconds (default: fetched)")
    parser.add_argument("--fee", type=int, default=None, help="track fee (default: fetched)")
    parser.add_argument("--dry-run", action="store_true", help="build payload without sending")
    parser.add_argument("--timeout", type=float, default=15.0)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Send NetEase desktop NCBL v3 start/duration events."
    )
    parser.add_argument("--version", action="version", version=f"ncbl-report {VERSION}")
    sub = parser.add_subparsers(dest="command", required=True)

    start = sub.add_parser("start", help="send _plv (play start) event")
    _common_parser(start)

    duration = sub.add_parser("duration", help="send _pld (played duration) event")
    _common_parser(duration)
    duration.add_argument("--played", required=True, type=int, help="played seconds")
    duration.add_argument("--interrupt", action="store_true", help="ended by user/skip")
    return parser


def _resolve_meta(args: argparse.Namespace) -> tuple[int, int, int, dict | None]:
    if args.duration is not None and args.source_id is not None and args.fee is not None:
        return args.duration, args.source_id, args.fee, None
    meta = fetch_song_meta(args.track_id, timeout=min(args.timeout, 10.0))
    duration = args.duration if args.duration is not None else meta["durationSeconds"]
    source_id = args.source_id if args.source_id is not None else meta["albumId"]
    fee = args.fee if args.fee is not None else meta["fee"]
    return int(duration), int(source_id), int(fee), meta


def run(argv: list[str] | None = None) -> dict:
    args = build_parser().parse_args(argv)
    return _run_command(args)


def _run_command(args: argparse.Namespace) -> dict:
    cookie = _read_cookie(args)
    profile = DeviceProfile.load(args.state_file, device_name=args.device_name)
    duration, source_id, fee, meta = _resolve_meta(args)
    action = "_plv" if args.command == "start" else "_pld"
    played = 0 if action == "_plv" else args.played
    interrupted = action == "_pld" and args.interrupt

    if args.dry_run:
        prepared = prepare_upload(
            cookie,
            action,
            args.track_id,
            source_id,
            duration,
            fee=fee,
            played_seconds=played,
            interrupted=interrupted,
            profile=profile,
        )
        result = {
            "accepted": None,
            "dryRun": True,
            "action": action,
            "trackId": str(args.track_id),
            "sourceId": str(source_id),
            "durationSeconds": duration,
            "fee": fee,
            "deviceName": profile.device_name,
            "record": prepared.record,
            "line": prepared.line.decode("utf-8"),
            "payloadBytes": len(prepared.payload),
            "fileName": prepared.file_name,
            "cookieNames": [part.split("=", 1)[0] for part in prepared.cookie_header.split("; ")],
        }
        if meta:
            result["song"] = meta
        return result

    return upload_ncbl(
        cookie,
        action,
        args.track_id,
        source_id,
        duration,
        fee=fee,
        played_seconds=played,
        interrupted=interrupted,
        profile=profile,
        timeout=args.timeout,
    )


def _ask(prompt: str, default: str = "") -> str:
    suffix = f" [{default}]" if default else ""
    value = input(f"{prompt}{suffix}: ").strip()
    return value or default


def _ask_int(prompt: str, default: int | None = None, minimum: int | None = None) -> int:
    while True:
        raw = _ask(prompt, "" if default is None else str(default))
        try:
            value = int(raw)
        except ValueError:
            print("请输入整数。")
            continue
        if minimum is not None and value < minimum:
            print(f"不能小于 {minimum}。")
            continue
        return value


def _normalize_cookie(raw: str) -> str:
    value = raw.strip()
    if value.lower().startswith("cookie:"):
        value = value.split(":", 1)[1].strip()
    return value


def _print_result(result: dict) -> None:
    print(json.dumps(result, ensure_ascii=False, indent=2))
    if result.get("dryRun"):
        return
    if result.get("accepted"):
        print("结果：服务端已确认收到该日志文件。")
    else:
        print(f"结果：未确认接收，原因={result.get('error')}")


def interactive() -> int:
    print(f"网易云桌面端 NCBL v3 听歌上报 {VERSION}")
    print("提示：Cookie 需要包含 MUSIC_U，通常同时包含 __csrf。")
    try:
        raw_cookie = _ask("Cookie 文件路径或直接粘贴 Cookie", "cookie.txt")
        if "MUSIC_U=" in raw_cookie:
            cookie = _normalize_cookie(raw_cookie)
        else:
            cookie_path = Path(raw_cookie)
            if not cookie_path.is_file():
                print(f"找不到 Cookie 文件：{cookie_path}")
                return 1
            cookie = _normalize_cookie(cookie_path.read_text(encoding="utf-8"))

        state_file = _ask("设备状态文件", "ncbl-device-state.json")
        current_profile = DeviceProfile.load(state_file)
        device_name = _ask("设备显示名称", current_profile.device_name)
        profile = DeviceProfile.load(state_file, device_name=device_name)
        track_id = _ask_int("歌曲 ID（track id）", minimum=1)

        meta = None
        try:
            meta = fetch_song_meta(track_id)
            print(
                "已获取歌曲："
                f"{meta['name']} - {meta['artists']} | "
                f"时长 {meta['durationSeconds']}s | fee {meta['fee']} | 专辑 ID {meta['albumId']}"
            )
        except Exception as exc:
            print(f"自动获取歌曲信息失败（{exc}），请手动填写。")

        duration_default = meta["durationSeconds"] if meta else None
        source_default = meta["albumId"] if meta else 0
        fee_default = meta["fee"] if meta else 0
        duration = _ask_int("歌曲总时长（秒）", duration_default, minimum=1)
        source_id = _ask_int("来源 ID（歌单/专辑 ID）", source_default, minimum=0)
        fee = _ask_int("歌曲 fee", fee_default, minimum=0)

        print("请选择操作：")
        print("  1) 只发开播事件 _plv")
        print("  2) 只发时长事件 _pld")
        print("  3) 先发开播，等待播放结束后再结算时长（推荐）")
        choice = _ask("选择", "3")

        if choice == "1":
            result = upload_ncbl(
                cookie, "_plv", track_id, source_id, duration, fee=fee, profile=profile
            )
            _print_result(result)
            return 0 if result.get("accepted") else 1

        if choice == "2":
            played = _ask_int("实际播放秒数", minimum=0)
            interrupted = _ask("是否中途切歌/暂停？(y/N)", "N").lower() in ("y", "yes", "1")
            result = upload_ncbl(
                cookie,
                "_pld",
                track_id,
                source_id,
                duration,
                fee=fee,
                played_seconds=played,
                interrupted=interrupted,
                profile=profile,
            )
            _print_result(result)
            return 0 if result.get("accepted") else 1

        start_result = upload_ncbl(
            cookie, "_plv", track_id, source_id, duration, fee=fee, profile=profile
        )
        print("开播回执：")
        _print_result(start_result)
        started = time.monotonic()
        input("现在请在 Mineradio 中播放这首歌曲，播放结束或切歌后按回车结算...")
        elapsed = max(1, int(round(time.monotonic() - started)))
        played = _ask_int("实际播放秒数", elapsed, minimum=0)
        interrupted = _ask("是否中途切歌/暂停？(y/N)", "N").lower() in ("y", "yes", "1")
        duration_result = upload_ncbl(
            cookie,
            "_pld",
            track_id,
            source_id,
            duration,
            fee=fee,
            played_seconds=played,
            interrupted=interrupted,
            profile=profile,
        )
        print("时长回执：")
        _print_result(duration_result)
        return 0 if duration_result.get("accepted") else 1
    except (EOFError, KeyboardInterrupt):
        print("\n已取消。")
        return 130


def _configure_utf8_stdio() -> None:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, OSError, ValueError):
            pass


def main(argv: list[str] | None = None) -> int:
    _configure_utf8_stdio()
    if argv is None and len(sys.argv) == 1:
        code = interactive()
        try:
            input("按回车退出...")
        except (EOFError, KeyboardInterrupt):
            pass
        return code
    result = run(argv)
    print(json.dumps(result, ensure_ascii=False, separators=(",", ":")))
    if result.get("dryRun"):
        return 0
    return 0 if result.get("accepted") else 1


if __name__ == "__main__":
    sys.exit(main())

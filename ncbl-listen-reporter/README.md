# ncbl-listen-reporter

网易云桌面端 NCBL v3 听歌事件上报实现。Mineradio 的 `main.py` 和本目录的独立命令行工具共用 `ncbl.py`。播放器通过标准输入接收单次播放事件，在用户数据目录按账号分别保存设备状态，设备显示名称使用 `Mineradio`。下文的参数和默认值适用于独立命令行工具。

## 这个方案和现有网页上报的区别

现有 Mineradio 走的是网页端：

- 域名：`clientlogusf.music.163.com`
- 路径：`/weapi/feedback/weblog`
- 事件：`startplay` / `play`

本目录实现桌面客户端使用的：

- 域名：`clientlog3.music.163.com`（`music.163.com` 兜底）
- 路径：`/api/clientlog/encrypt/upload?multiupload=true`
- 事件：`_plv`（开播）/ `_pld`（时长结算）
- 请求体：NCBL v3 二进制帧，`multipart/form-data` 字段 `file`
- 成功判断：HTTP 2xx 且响应 `code == 200` 且 `data.successfiles` 包含本次上传的文件名

## 文件

- `ncbl.py`：NCBL v3 加密、事件组装、Cookie/设备身份、HTTP 上传、响应校验
- `report_cli.py`：命令行入口
- `tests/test_ncbl.py`：离线单元测试

实现只依赖 Python 标准库。zstd 部分使用无压缩 raw block 构造合法 zstd 帧，不引入第三方依赖。

## 用法

### 交互模式（双击或直接运行 exe）

直接运行 `ncbl-report.exe` 或 `python report_cli.py`，按提示输入即可：

- Cookie 可以填文件路径，也可以直接粘贴 `MUSIC_U=...; __csrf=...`
- 输入歌曲 ID 后会自动获取歌名、歌手、时长、`fee` 和专辑 ID，回车即可沿默认值继续
- 新设备显示名称默认 `Mineradio`，会写入桌面端 `mode` 字段（网易云 App 的播放记录设备名可能仍显示“未知”）
- 选择 `3` 会先发送开播事件，然后在 Mineradio 播放歌曲，结束后按回车自动结算时长

### 命令行模式

准备当前账号的原始 Cookie 文件（需要包含 `MUSIC_U`，建议同时包含 `__csrf`）。
`--duration`、`--source-id`、`--fee` 可省略，程序会自动查询歌曲详情并用专辑 ID、时长和 `fee` 补全：

```powershell
python -B -X utf8 report_cli.py start `
  --cookie-file .\cookie.txt `
  --state-file .\device-state.json `
  --track-id 1472252408
```

播放一段时间后，发送时长结算（`--played` 是实际播放秒数，`--interrupt` 表示中途切歌/暂停结算，否则按 `playend`）：

```powershell
python -B -X utf8 report_cli.py duration `
  --cookie-file .\cookie.txt `
  --state-file .\device-state.json `
  --track-id 1472252408 `
  --played 61 `
  --interrupt
```

需要手动指定来源或参数时，仍可显式传 `--source-id`、`--duration`、`--fee`：

```powershell
python -B -X utf8 report_cli.py start `
  --cookie-file .\cookie.txt `
  --state-file .\device-state.json `
  --track-id 1472252408 `
  --source-id 2412784944 `
  --duration 234 `
  --fee 0
```

加 `--dry-run` 只生成并打印事件内容、歌曲信息、载荷大小和字段名，不发送网络请求。`--version` 可查看程序版本。

`--source-id` 省略时默认使用歌曲的专辑 ID；如果你明确知道当前播放歌单，建议显式传入歌单 ID。

`device-state.json` 会持久化 `deviceId` / `WNMCID` / `NMTID` / `_ntes_nuid` 以及设备显示名称 `deviceName`（默认 `Mineradio`）。同一账号/机器应复用同一份状态文件，不要每次请求重新生成。命令行可用 `--device-name 我的电脑` 显式指定设备显示名称。

## 返回结果

命令输出一行 JSON：

- `accepted: true`：服务端返回 `successfiles` 且包含本次文件名
- `accepted: false` 且 `error`：
  - `NETWORK_CONNECT_FAILED`：主备域名都未建立连接
  - `NETWORK_AFTER_SEND`：请求可能已送达，按设计不重试，避免重复上报
  - `FILE_NOT_IN_SUCCESSFILES`：返回 `code=200` 但文件未确认入库
  - `REJECTED_CODE_*` / `HTTP_*` / `INVALID_RESPONSE_*`：服务端或网络异常
- 退出码：`accepted` 为真或 `--dry-run` 时返回 0，否则返回 1

注意：`accepted` 只代表网易云日志服务确认收到文件，不代表“今日收听”或累计时长立即刷新。仍需通过 `listen_data_total`、`listen_data_today_song` 或手机端页面另行核对。

## 接入时建议保留的口径

这些口径来自参考实现，接入 Mineradio 时建议沿用：

- 开播时每轮只发一次 `_plv`
- 暂停时结算已播增量；切歌/播完结算剩余
- `interrupt` 少于 5 秒不上报，`playend` 尾段至少 1 秒才上报
- 已播秒数按曲长封顶，单曲累计超过 3 小时不再上报
- 每日总上报不超过 24 小时
- 待补队列落盘；只有发送前连接失败才重试，已发出但无回执的事件不重发
- 时长必须来自真实播放计时，不要把拖动进度或未播放时间算进去

## 离线验证

在 `ncbl-listen-reporter` 目录运行：

```powershell
python -B -X utf8 -m unittest discover -s tests -p test_ncbl.py -v
```

当前测试覆盖 ChaCha20 RFC 8439 向量、zstd raw frame、NCBL 帧结构与加解密回环、事件字段、Cookie/meta、multipart 格式、响应成功判定及设备状态持久化。

本目录只完成离线验证，未在本次工作中使用真实账号向网易云提交事件；上线前需用测试账号单独确认“今日收听”和时长统计是否入账。

# Mineradio-SS

感谢原作者 [XxHuberrr](https://github.com/XxHuberrr/Mineradio) 开源 Mineradio。原项目官网：[mineradio.cn](https://mineradio.cn/)。

## v2.2.1 更新 · 2026-12-29

- **网易云听歌时长**：在「视觉控制台 → 常用 → 听歌时长上报」中，可选择网页端（默认，weblog）或桌面端（NCBL v3）。切换从下一首生效，同一次播放只用一种方式。桌面端按实际播放时长分段上报，暂停后继续听不会重复计算。
- **桌面歌词**：点击底部播放栏「词」旁的「桌」即可开关桌面歌词。重启后自动恢复上次的开关状态。
- **窗口恢复**：修复从托盘快速打开后窗口再次隐藏的问题，改进启动时异常最小化和界面异常退出后的恢复。
- **PowerShell 闪窗**：减少启动时的辅助进程，后台清理内存时不再自动请求管理员权限。

## 本作修改情况

- 桌面歌词支持翻译展示、样式配置和翻译匹配优化。
- 登录网易云音乐后，播放器可同步听歌记录。上报方式和最近一次时长回执可在「听歌时长上报 → 网易云音乐」中查看。回执表示日志服务的接收结果，实际入账以网易云统计为准。

## 开发运行

安装 Node.js 和 Python 3.10+，在项目根目录运行：

```bash
npm ci
python -m pip install -r requirements.txt
npm start
```

在 Windows 上打包，先执行 `python -m pip install pyinstaller`，再执行 `npm run build:win`。安装包内置上报组件，使用安装包无需另装 Python。

## 声明

本项目是社区修改版，与网易云音乐等第三方平台无隶属关系。请使用自己的账号，遵守平台协议。若涉及侵权或厂商需删除相关内容，请通过 [Issues](https://github.com/SouthSeafireworks/Mineradio-SS/issues) 联系维护者。

[更新日志](CHANGELOG.md) · [隐私说明](PRIVACY.md) · [开源许可](LICENSE)

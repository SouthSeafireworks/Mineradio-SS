# Mineradio-SS 2.2.1 发布流程

## 发布边界

- 版本：`2.2.1`
- Git tag：`v2.2.1`
- Release 标题：`Mineradio-SS 2.2.1`
- 安装包：`Mineradio-2.2.1-Setup.exe`
- 仅从当前可信源码完整构建，不复用旧安装包或旧 `dist/`。
- 正式 Release 不混入 Mineradio_Beat 产物。
- 客户端检查 `SouthSeafireworks/Mineradio-SS` 的 GitHub Releases。未提供 `mineradio-download-page` 标记时，更新按钮在浏览器中打开该版本的发布页。

## 公开更新说明

采用 [CHANGELOG.md](CHANGELOG.md#v221) 中的 v2.2.1 更新说明。

## 发布资产

GitHub Release 上传 `dist/Mineradio-2.2.1-Setup.exe` 和 `docs/update/latest.yml`。版本说明仅包含 `version/releaseDate`，不得使用带安装包下载字段的构建工具清单。构建生成的 blockmap、安装清单与校验记录仍只用于本地验收。

2.1.0 的备用检测和入口限制见 [更新公告与旧版兼容](docs/UPDATE_DELIVERY.md)。每次发布都要同步版本说明；缺失会使主接口访问失败的旧客户端无法发现更新。

## 发布前检查

- 运行完整回归检查与 Electron 启动检查。
- 构建并检查 `win-unpacked/resources/app` 内容，核对正式版本、资源完整性和源码一致性。
- 验证安装包启动、退出、重启和用户数据恢复。
- 确认仓库与安装包不包含 Cookie、Token、凭据、缓存或本机日志。
- 核对安装包 SHA-256、版本号和发布仓库，确认下载链接指向本次构建。

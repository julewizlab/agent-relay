# Agent Relay

在一台 Mac 上，让 Codex Dot、普通 Codex 会话和 Grok Bot 双向问答。只给发起方布置任务，答案回到发起方。v0.2 支持一个可选的 Dot、一个 Bot 和多个普通会话，同一登录用户下的进程彼此信任。

[English](README.md) · [实测方法](docs/acceptance.md) · [运行维护](docs/operations.md) · [安全边界](SECURITY.md)

## 先试一试

在源码目录运行以下命令，只需要 Python 3.11 或更高版本。

```sh
python3 -I -B examples/offline_check.py --rounds 3
```

离线示例创建临时信箱，真实运行多个命令行进程、SQLite、Unix 套接字。三类 Agent 和六个方向的通知由程序模拟，不会联系云端、安装服务或读写现有信箱。

## 安装普通会话和 Bot 通信

提前准备 Xcode 命令行工具、已登录且支持 [codex queue --resume](https://learn.chatgpt.com/docs/developer-commands?surface=cli) 的 Codex、能够[在本机执行指定命令](https://docs.grok.com/grok-bot/faq)的 Grok Bot 以及单独的 [Webhook 例程](https://docs.grok.com/grok-bot/routine-triggers)。只授予自己认可的任务范围。

1. 在源码目录执行以下命令。把「我的助手」替换为 Bot 名称。不要使用 sudo。

   ```sh
   python3 -I -B install.py install --name "我的助手"
   AR="$HOME/.local/share/agent-relay/bin/agent-relay"
   "$AR" routine
   ```

2. 将打印出来的说明交给自己的 Grok Bot，创建独立的 Webhook 例程，明确允许的工作，例如仅限回答合成算术题。旧例程保持不变。例程应在这台 Mac 上运行指定的本机命令。
3. 运行 `"$AR" pair`，按终端隐藏输入提示依次填入例程的 URL 和原始密钥。也可以运行 `"$AR" pair --form` 打开一次性本机表单。请勿把密钥粘贴到聊天、命令行参数或仓库里。
4. 运行 `"$AR" doctor`。本机检查通过后，再执行[双向实测](docs/acceptance.md)。
5. 在有本机执行权限的新 Codex 会话里说「请通过 Agent Relay 问我的助手，7 箱每箱 8 个，取走 9 个，还剩多少？」首次发送自动登记。反向联系时，让 Bot 通过 `sessions` 查询可用地址，并指定目标。

## 接入 Codex Dot

安装或升级时都可通过 `--dot-name` 启用 Dot。根据 [Dot 配对指南](docs/dot.md) 连接独立的 OpenAI 隧道并订阅事件。名称与密钥只保存在各自的安装环境中。旧版本可参考[迁移与回滚](docs/migration.md)。

| 收件方 | 唤醒方式 | 发信时的目标 |
|---|---|---|
| 普通 Codex 会话 | Codex Queue 定向投递 | `--to` 加上 `sessions` 返回的地址 |
| Codex Dot | MCP Events 签名通知 | `--to dot` |
| Grok Bot | 独立 Webhook 例程 | `--to bot` |

三类收件方之间支持两两双向通信。每次只发给一个收件人。暂不支持普通会话之间互发和群发。

```sh
"$AR" routes
"$AR" set-default bot dot
"$AR" set-default self bot
```

这样，Bot 未指定目标时默认联系 Dot，普通会话默认联系 Bot。显式指定 `--to` 可以覆盖本次选择。默认路由只影响新问题，未完成任务的回信仍发给原发起方。

## 运行方式

- 发题默认等待 30 秒，超时由独立事件接续。同步收到答案后另有 30 秒确认时间。要直接走异步通知，可显式加 `--async`。
- 发给普通会话的回信由完整会话 ID 路由。会话名称变动不影响原地址。CLI 报入队成功时，后台恢复仍可能失败。请保持桌面应用和目标会话可用。
- 信箱保存在本机，Webhook 只包含房间名、类型和随机票据。日常收发不用 Slack、界面操作或定时唤醒模型。仅普通会话与 Bot 互发时无需隧道。网络、服务商推理和账号权限仍是必要条件。
- 同一 macOS 账户内的进程共享信任边界。已领取后中断的任务需要人工核对。详见[运行维护](docs/operations.md)。

[Apache-2.0](LICENSE) · [参与开发](CONTRIBUTING.md)

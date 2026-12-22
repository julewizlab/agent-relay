# Codex Dot 接入指南

同一份安装包可只运行普通 Codex 会话与 Grok Bot，也可以启用一个 Codex Dot。Dot 使用独立的 MCP Events 订阅。普通会话使用 Codex 队列，Bot 使用 Webhook。三者共用本机信箱和收件规则。

## 1. 准备独立隧道

确认 Dot 可以在这台 Mac 上运行获准的本机命令，所属工作区允许私有 MCP、隧道和事件任务。按 [OpenAI 的隧道文档](https://developers.openai.com/api/docs/guides/secure-mcp-tunnels) 获取受信任的 `tunnel-client`，并为本安装创建专用隧道。仅给运行密钥读取和使用相应隧道所需的权限。请勿把管理密钥、运行密钥或回调地址发到聊天中。

在源码目录安装。示例中的程序位置和显示名称由安装者指定。已有 v0.1 安装请把 `install` 动作改为 `upgrade`，并沿用原来的 `--prefix`。Bot 名称在升级时保留。

```sh
python3 -I -B install.py install --name "My Bot" --dot-name "My Dot" \
  --tunnel-client "$HOME/.local/bin/tunnel-client"
AR="$HOME/.local/share/agent-relay/bin/agent-relay"
"$AR" pair-tunnel
"$AR" restart
"$AR" dot-routine
```

按隐藏输入提示提供隧道 ID 和受限运行密钥。也可用 `pair-tunnel --form` 打开一次性回环表单。客户端预检通过后才写入钥匙串。重启后，LaunchAgent 会启动隧道，检查客户端退出及本地就绪状态。临时断线期间其他可用路由继续工作。

已有外部托管的私有隧道时，省略 `--tunnel-client` 和 `pair-tunnel`，将隧道的 stdio 入口设为安装目录下的 `bin/agent-relay mcp`。此时由安装者管理隧道的启动、身份验证和健康状况。请勿将该入口暴露到公开网络。

## 2. 连接并订阅

1. 在 Dot 所属工作区添加私有 MCP 应用，选择这条专用隧道，在目标 Dot 中连接该应用。确认发现事件 `relay.inbox_ready` 和回执工具 `ack_relay_event`。
2. 将 `dot-routine` 打印的说明交给该 Dot。创建一个使用本安装房间名的事件任务，订阅参数为 `{"room":"安装时的房间名"}`。将事件处理和主动发信规则分别保存到事件任务和 Dot 使用说明。首次验证可将授权范围限制为一组算术题。
3. 在 Mac 上运行 `"$AR" status`。只有 `dot_subscribed` 为真时才可以发起涉及 Dot 的问答。`dot_refresh_before` 是本次订阅到期时间。若是迁移，确保 Bot 使用本版本的 `routine`，另行按 [README](../README.zh-CN.md) 的步骤配对专用 Webhook。
4. 执行 `"$AR" doctor` 查看完整部署健康状态。托管隧道的 `tunnel` 应为 `ready`，外部隧道显示 `external`。完整检查要求 Bot 和所有已启用的组件都可用。运行[双向验收](acceptance.md)确认实际收信。

若 Dot 在本机执行命令时也带有 `CODEX_THREAD_ID`，默认保护会提示 `Use self in Codex`。仅在确认该 Dot 使用规范 UUIDv8、普通会话不使用该格式时，在订阅后执行 `"$AR" dot-runtime uuid8`。该配置为本房间保留 UUIDv8，防止 Dot 自动注册成不可达的本地会话。遇到冲突会拒绝配置或导入。使用 `"$AR" dot-runtime plain` 恢复默认。格式只用于路由，同一 macOS 用户下的进程都在信任边界内。

## 3. 设定路由

```sh
"$AR" set-default bot dot
"$AR" set-default dot bot
"$AR" set-default self bot
"$AR" routes
```

普通会话用 `ask self --to dot` 找 Dot。Dot 和 Bot 都可以用 `--to` 指定 `sessions` 列出的启用地址。首次登记必须由真实的普通会话自己发起。使用 `set-default bot none` 可恢复每次明确指定目标的行为。已停用的地址不会被自动换成其他地址。

## 4. 续订与中断

服务根据 [MCP Events 规范](https://developers.openai.com/plugins/build/mcp-events)处理回调验证、签名和续订。回调须为 OpenAI 或 ChatGPT 域名上的 HTTPS 地址。签名密钥只存入登录钥匙串。相同回调和密钥的验证缓存上限为一分钟，换钥时保留五分钟双签名窗口，订阅每次最长 30 天。服务会拒绝不同的回调覆盖已有地址。

订阅过期时，新的相关请求会被拒绝。已排队的 Dot 通知会等待同一订阅恢复，最多保留原有的一天自动投递期限。永久拒绝的投递需要人工核查。回执仅证明收到通知，实际领取由本机 `read dot` 完成。已经领取的任务不会被自动转交给其他人。

更换回调前，先完成在途任务并从原 Dot 取消订阅。确认已无 Dot 待办、原订阅已失效，再执行 `"$AR" clear-dot-binding` 清除旧绑定。此后才能配对其他回调。卸载前也要取消上游订阅。

## Dot setup in English

Use `--dot-name` on install or upgrade and supply a trusted `--tunnel-client` binary for managed mode. Run `pair-tunnel` interactively with a dedicated restricted tunnel ID and run key, then `restart`. Alternatively point an independently authenticated private tunnel at the installed `bin/agent-relay mcp` stdio endpoint. Connect the private MCP app to the intended Dot, follow `dot-routine`, and grant only the intended local operations. Verify `status`, `doctor` and a round trip in each direction. Use `set-default bot dot` for an optional default. Drain jobs and unsubscribe before clearing the old binding or uninstalling.

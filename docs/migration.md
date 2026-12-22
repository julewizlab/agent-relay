# 升级、迁移与回滚

长期使用同一安装包。显示名称、默认收件人、会话绑定、消息记录和钥匙串条目都保存在安装环境中。开发和正式使用可以分别固定版本。正式使用前先校验安装包的 SHA-256，并在隔离前缀完成验收。

## Agent Relay v0.1 原地升级

1. 记录当前版本、前缀和房间名，等 `status` 中的待办归零。暂停上游例程和发信，停止旧服务。保留原安装包。仅在服务停止后备份私有前缀和相应启动项，限制备份访问权限。
2. 在 v0.2 源码目录用原登录用户运行 `python3 -I -B install.py upgrade`。自定义路径追加原 `--prefix`。原有 Bot 配对、地址和任务记录会保留。按需添加 [Dot 参数](dot.md)。默认的普通会话与 Bot 路由保持不变。
3. 核对 `routes`、`sessions`、`status` 和 `doctor`。核对更新后的 `routine`，启用 Dot 时同步更新 Bot 的指令。检查真实双向问答后恢复日常发信。
4. 回滚时先停发并核对新版本的在途工作。停止新服务和新建的 Dot 事件任务，保留新状态以供复核。在原位置恢复与旧版匹配的备份和原有启动项，使用原版本的安装器重新生成技能，确认旧版本与配对。不要回放已处理的消息。备份不包含钥匙串，切换期间勿覆盖已有凭据。

## 独立旧工程迁入全新安装

1. 在独立目录准备新安装、独立的钥匙串账户和技能。测试时使用全新的房间、Webhook 例程和隧道，不要让两套服务收到同一通知。验收完毕后，再安排正式切换。
2. 停止发起新任务，等待原信箱和目标信箱的待办都归零。暂停旧的上游触发器与服务，再制作一致的本机快照。请勿直接拷贝写入中的 SQLite 文件。
3. 在新安装里预览绑定后再导入。示例中的路径指向受信任、已经停止写入的快照。

```sh
AR="$HOME/.local/share/agent-relay/bin/agent-relay"
SOURCE="$HOME/private-backup/events.sqlite3"
"$AR" import-sessions "$SOURCE"
"$AR" import-sessions "$SOURCE" --apply
"$AR" sessions
```

导入器以只读方式打开源数据库，仅取地址、原会话 ID、启用状态与登记时间。支持包含 `codex_bindings` 和 `mailbox` 的旧信箱及已有 Agent Relay 信箱。重复导入相同记录会跳过。地址、会话 ID 或启用状态冲突时整批回滚。停用地址不会被重新启用。归档会话的旧绑定即使保留，也不代表桌面端能唤醒它。

原始信件、历史记录、凭据、旧回调、未完成任务和旧命令行路径均不会迁入。旧信箱留作只读档案。使用新生成的 `routine`、`dot-routine` 和 Skill 切换命令。确保旧 Skill 不再接管同一名称的请求。分别核对新 Dot、Bot 和普通会话的指向及授权。

4. 若验收时用 `--skill-root` 把技能放在独立目录，停用旧技能后，执行 `python3 -I -B install.py move-skill --prefix "$HOME/.local/share/agent-relay" --skill-root "$HOME/.codex/skills"`。同一文件系统内将本安装的技能和归属标记移到目标目录，同时更新安装记录。目标被占用会停止。回滚时用同一命令指定原验收目录。此操作不更改配对、订阅和信箱，也不会刷新正在运行的会话已经加载的技能。另开一个会话验收首次使用。
5. 配好新服务，只有一套触发器和技能处理正式任务。按 [Dot 指南](dot.md) 配置默认路由。验收默认目标、点名目标、回信回原会话、超时和未领取恢复。
6. 如须回滚，先暂停新任务，核对已领取的工作并停止新触发器和服务。恢复原技能和例程后再启动原服务。保留新信箱供核对，禁止把未确认的工作整批重发。

## English summary

For an existing v0.1 prefix, drain requests, stop the worker, back up the private files, then use `install.py upgrade` from the new release under the original login. For a separate legacy mailbox use `import-sessions PATH` on a drained, trusted snapshot and review the preview before adding `--apply`. This imports addresses only. Keep the old history private, pair separate credentials, and switch the upstream instructions and skill together. Use a single active consumer. Stop new work and reconcile in-flight actions before rollback.

# clfeishu

> 说明：本项目最开始来源于 [shenman9/feishu_bot](https://github.com/shenman9/feishu_bot)，当前仓库是从 `feishu_bot` 中抽取出来的子集，并在此基础上做了一些功能、特性修改。

通过飞书操作本地 Claude Code 的机器人服务。

在飞书里直接发 prompt 给 Claude Code，结果以卡片实时回显；工具权限确认、AskUserQuestion 选项、计划审批均通过飞书卡片交互完成。

## 前置条件

- Python 3.10+
- [Claude Code CLI](https://docs.anthropic.com/en/docs/claude-code)（`claude --version` 可正常执行）
- 飞书开放平台已创建应用，获取 `app_id` 和 `app_secret`（见下方「飞书应用配置」）

## 安装

```bash
cd /path/to/clfeishu
bash install.sh
```

install.sh 自动完成：
- 创建 Python 虚拟环境（`~/.local/share/clfeishu/.venv/`）并安装代码包与依赖
- 初始化配置文件到 `~/.config/clfeishu/`
- 注册 systemd 用户服务并设为开机自启
- 安装 `clfeishu` 管理命令到 `~/.local/bin/`
- 安装 Bash / Zsh 自动补全到 `~/.config/clfeishu/shell-completion/`，并写入 shell rc 标记块

**`~/.claude/settings.json`（首次运行时自动修改）：**

服务首次启动后，用户发出第一条消息时，机器人会自动在 `~/.claude/settings.json` 中注册 `PreToolUse` Hook，用于拦截 Claude Code 的工具调用并通过飞书卡片请求用户确认。无需手动修改此文件。

执行 `clfeishu uninstall` 或 `clfeishu purge` 时会自动移除该 Hook 条目，并移除安装脚本写入的 shell completion。

**安装后填写飞书凭证：**

```bash
nano ~/.config/clfeishu/system.yaml
# 填入 app_id 和 app_secret
```

按需调整其他参数（claude 路径、工作目录、权限模式等）：

```bash
nano ~/.config/clfeishu/claude_code.yaml
```

## 使用

```bash
clfeishu start     # 启动服务
clfeishu stop      # 停止服务
clfeishu restart   # 重启服务
clfeishu status    # 查看运行状态
clfeishu status --no-pager
clfeishu log       # 实时查看日志（Ctrl+C 退出）
clfeishu log --no-follow -n 200
clfeishu run       # 前台运行（调试用，不走 systemd）
clfeishu config    # 打开配置文件（飞书凭证 / 运行参数）
clfeishu config system
clfeishu config claude
clfeishu uninstall # 卸载服务和管理命令（保留配置和数据）
clfeishu purge     # 彻底清除（含配置和数据）
```

启动后，在飞书中搜索你的机器人，发送任意消息即可开始使用。

## 目录说明

```
/path/to/clfeishu/       # 源码目录（install.sh 后可保留或删除）
├── bot/                  # 机器人核心代码（install.sh 将其安装到 venv）
├── config/               # 配置模板（*.yaml.example）
├── pyproject.toml        # 包定义与依赖声明
└── install.sh            # 安装脚本

~/.config/clfeishu/      # 配置目录（含密钥，不提交 git）
├── system.yaml           # 飞书应用凭证
└── claude_code.yaml      # 运行参数（claude 路径、权限模式等）

~/.local/share/clfeishu/ # 运行时数据（会话历史、权限文件）
└── .venv/                # Python 虚拟环境（与源码分离）

~/.config/clfeishu/shell-completion/
├── clfeishu.bash         # Bash completion
└── clfeishu.zsh          # Zsh completion
```

## 飞书应用配置

1. 前往[飞书开放平台](https://open.feishu.cn)创建应用
2. 添加「机器人」能力
3. 开通以下权限：

   | 权限标识 | 用途 |
   |---------|------|
   | `im:message` | 读取与发送消息 |
   | `im:message.p2p_msg:readonly` | 私聊消息 |
   | `im:message.group_msg` | 群聊消息 |
   | `im:message.group_at_msg:readonly` | 群聊 @机器人 |
   | `im:message:send_as_bot` | 发送文本和卡片 |
   | `im:message:update` | 流式更新卡片 |
   | `im:message.urgent` | 任务完成加急通知 |
   | `contact:user.base:readonly` | 获取用户信息 |
   | `contact:user.employee_id:readonly` | 获取用户 ID |

4. 在「事件与回调」中启用 **WebSocket 长连接模式**，订阅：
   - `im.message.receive_v1`
   - `card.action.trigger`

5. 发布应用，将 `App ID` 和 `App Secret` 填入 `~/.config/clfeishu/system.yaml`

## 机器人功能

在飞书中直接发消息即为 prompt，Claude Code 执行结果实时更新到卡片。

**内置指令：**

| 指令 | 说明 |
|------|------|
| `/new` | 重置会话 |
| `/session` | 查看当前目录会话并恢复（收藏优先） |
| `/cancel` | 终止当前任务 |
| `/cd <路径>` | 切换工作目录 |
| `/model` | 切换 Claude 模型 |
| `/permission` | 切换权限确认模式 |
| `/compact` | 压缩上下文 |
| `/status` | 查看当前会话状态 |
| `/help` | 完整帮助 |

**多会话并行：** 将机器人拉入不同飞书群，每个群独立运行一个 Claude Code 会话，互不影响。

## 更新

```bash
cd /path/to/clfeishu
git pull
bash install.sh   # 幂等：跳过已存在配置，重新安装代码包和依赖
clfeishu restart
```

## 开发

本地修改代码后，用可编辑安装替代正式安装，`__file__` 始终指向源码目录，数据目录 fallback 路径正确，无需手动设置环境变量：

```bash
~/.local/share/clfeishu/.venv/bin/pip install -e /path/to/clfeishu
clfeishu restart
```

## 卸载

```bash
# 仅移除 systemd 服务和管理命令，保留配置和会话历史
# 重新安装只需再次运行 install.sh
clfeishu uninstall

# 彻底清除：在 uninstall 基础上额外删除配置和数据（含 venv、会话历史）
# 项目源码不受影响
clfeishu purge
```

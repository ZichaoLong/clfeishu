#!/usr/bin/env bash
# feishu-cc 安装脚本
# 用法: bash install.sh
# 功能: 创建 venv、安装代码包与依赖、注册 systemd 用户服务、安装管理命令 feishu-cc

set -euo pipefail

INSTALL_DIR="$(cd "$(dirname "$0")" && pwd)"
SERVICE_NAME="feishu-cc"
SYSTEMD_DIR="$HOME/.config/systemd/user"
SCRIPT_DEST="$HOME/.local/bin/$SERVICE_NAME"
CONFIG_DIR="$HOME/.config/$SERVICE_NAME"              # 配置（含密钥）放在用户 config 目录
DATA_DIR="$HOME/.local/share/$SERVICE_NAME"           # 运行时数据放在用户 data 目录
VENV_DIR="$HOME/.local/share/$SERVICE_NAME/.venv"     # venv 与源码分离，放在数据目录下

# ── 颜色输出 ──────────────────────────────────────────────────
_green()  { echo -e "\033[32m$*\033[0m"; }
_yellow() { echo -e "\033[33m$*\033[0m"; }
_red()    { echo -e "\033[31m$*\033[0m"; }
_bold()   { echo -e "\033[1m$*\033[0m"; }

echo ""
_bold "=== feishu-cc 安装程序 ==="
echo "安装目录: $INSTALL_DIR"
echo "配置目录: $CONFIG_DIR"
echo "数据目录: $DATA_DIR"
echo ""

# ── 1. 前置检查 ───────────────────────────────────────────────
echo "[ 1/6 ] 检查前置条件..."

# 检查 Python 3.10+
PYTHON=""
for py in python3.12 python3.11 python3.10 python3; do
    if command -v "$py" &>/dev/null; then
        ver=$("$py" -c "import sys; print(sys.version_info >= (3,10))" 2>/dev/null || echo "False")
        if [ "$ver" = "True" ]; then
            PYTHON="$py"
            break
        fi
    fi
done
if [ -z "$PYTHON" ]; then
    _red "  [错误] 需要 Python 3.10 或更高版本"
    exit 1
fi
_green "  ✓ Python: $($PYTHON --version)"

# 检查 claude CLI
CLAUDE_PATH=""
for p in "$HOME/.local/bin/claude" "$HOME/.npm-global/bin/claude" \
          "$HOME/.nvm/versions/node/$(ls "$HOME/.nvm/versions/node/" 2>/dev/null | tail -1)/bin/claude" \
          "/usr/local/bin/claude" "/usr/bin/claude"; do
    if [ -x "$p" ]; then
        CLAUDE_PATH="$p"
        break
    fi
done
# 也尝试 PATH 里的 claude
if [ -z "$CLAUDE_PATH" ] && command -v claude &>/dev/null; then
    CLAUDE_PATH="$(command -v claude)"
fi
if [ -z "$CLAUDE_PATH" ]; then
    _yellow "  [警告] 未找到 claude CLI，请确认已安装 Claude Code 并在 PATH 中"
    _yellow "         安装后可在 ~/.config/feishu-cc/claude_code.yaml 中手动设置 claude_path"
    CLAUDE_PATH="claude"
else
    _green "  ✓ Claude CLI: $CLAUDE_PATH"
fi

# 检查 systemd --user
if ! systemctl --user status &>/dev/null; then
    _yellow "  [警告] systemd --user 不可用，将跳过服务注册"
    SKIP_SYSTEMD=true
else
    SKIP_SYSTEMD=false
    _green "  ✓ systemd --user 可用"
fi

# ── 2. 创建虚拟环境 ───────────────────────────────────────────
echo ""
echo "[ 2/6 ] 创建 Python 虚拟环境..."
if [ -d "$VENV_DIR" ]; then
    _yellow "  已存在 venv，跳过创建: $VENV_DIR"
else
    mkdir -p "$(dirname "$VENV_DIR")"
    "$PYTHON" -m venv "$VENV_DIR"
    _green "  ✓ 虚拟环境创建完成: $VENV_DIR"
fi

echo "       安装软件包..."
"$VENV_DIR/bin/pip" install -q --upgrade pip
"$VENV_DIR/bin/pip" install -q "$INSTALL_DIR"
_green "  ✓ 安装完成（代码已部署到 venv，源码目录可删除）"

# 清理 ~/.claude/settings.json 中已失效的旧 hook 路径，避免普通 Claude CLI 报错
"$PYTHON" - <<'PYEOF'
import json
import pathlib
import sys

p = pathlib.Path.home() / ".claude" / "settings.json"
if not p.exists():
    sys.exit(0)

try:
    settings = json.loads(p.read_text())
except Exception:
    sys.exit(0)

hooks = settings.get("hooks", {})
pre = hooks.get("PreToolUse", [])
changed = False
new_pre = []

for rule in pre:
    kept = []
    for hook in rule.get("hooks", []):
        command = hook.get("command", "")
        if "permission_hook.sh" in command and not pathlib.Path(command).expanduser().exists():
            changed = True
            continue
        kept.append(hook)
    if kept:
        nr = dict(rule)
        nr["hooks"] = kept
        new_pre.append(nr)
    elif rule.get("hooks"):
        changed = True

if changed:
    hooks["PreToolUse"] = new_pre
    if not hooks["PreToolUse"]:
        del hooks["PreToolUse"]
    settings["hooks"] = hooks
    p.write_text(json.dumps(settings, indent=2, ensure_ascii=False))
    print("  ✓ 已清理 ~/.claude/settings.json 中失效的旧 hook 路径")
PYEOF

# ── 3. 初始化配置文件 ─────────────────────────────────────────
echo ""
echo "[ 3/6 ] 初始化配置文件..."

mkdir -p "$CONFIG_DIR" "$DATA_DIR"

if [ -f "$CONFIG_DIR/system.yaml" ]; then
    _yellow "  ~/.config/feishu-cc/system.yaml 已存在，跳过（保护现有配置）"
else
    cp "$INSTALL_DIR/config/system.yaml.example" "$CONFIG_DIR/system.yaml"
    _green "  ✓ 已创建 ~/.config/feishu-cc/system.yaml（请填入飞书应用凭证）"
fi

if [ -f "$CONFIG_DIR/claude_code.yaml" ]; then
    _yellow "  ~/.config/feishu-cc/claude_code.yaml 已存在，跳过（保护现有配置）"
else
    cp "$INSTALL_DIR/config/claude_code.yaml.example" "$CONFIG_DIR/claude_code.yaml"
    # 如果找到了 claude 路径，写入配置
    if [ "$CLAUDE_PATH" != "claude" ]; then
        sed -i -E "s|^#?[[:space:]]*claude_path:.*|claude_path: \"$CLAUDE_PATH\"|" "$CONFIG_DIR/claude_code.yaml" 2>/dev/null || true
    fi
    _green "  ✓ 已创建 ~/.config/feishu-cc/claude_code.yaml"
fi

# ── 4. 注册 systemd 用户服务 ──────────────────────────────────
echo ""
echo "[ 4/6 ] 注册 systemd 用户服务..."

if [ "$SKIP_SYSTEMD" = true ]; then
    _yellow "  跳过（systemd --user 不可用）"
else
    mkdir -p "$SYSTEMD_DIR"

    # 构建 PATH（含常见 claude 安装位置）
    EXTRA_PATHS="$HOME/.local/bin:$HOME/.npm-global/bin"
    # 尝试加入 nvm node 路径
    NVM_NODE_BIN=$(ls -d "$HOME/.nvm/versions/node/"*/bin 2>/dev/null | tail -1 || true)
    [ -n "$NVM_NODE_BIN" ] && EXTRA_PATHS="$EXTRA_PATHS:$NVM_NODE_BIN"
    SERVICE_PATH="${EXTRA_PATHS}:/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin"

    cat > "$SYSTEMD_DIR/$SERVICE_NAME.service" << EOF
[Unit]
Description=Feishu Claude Code Bot
After=network-online.target
Wants=network-online.target

[Service]
Type=simple
WorkingDirectory=$DATA_DIR
ExecStart=$VENV_DIR/bin/python -m bot
Environment=CC_CONFIG_DIR=$CONFIG_DIR
Environment=CC_DATA_DIR=$DATA_DIR
Environment=PATH=$SERVICE_PATH
Restart=on-failure
RestartSec=10

[Install]
WantedBy=default.target
EOF

    systemctl --user daemon-reload
    systemctl --user enable "$SERVICE_NAME" 2>/dev/null || true
    _green "  ✓ 服务已注册并设为开机自启: $SYSTEMD_DIR/$SERVICE_NAME.service"

    # 开启 lingering（用户未登录时服务也能运行）
    if loginctl enable-linger "$USER" 2>/dev/null; then
        _green "  ✓ 已开启 lingering（开机自动启动，无需等待登录）"
    else
        _yellow "  [警告] loginctl enable-linger 失败，服务将在用户登录后才启动"
    fi
fi

# ── 5. 安装管理脚本 ───────────────────────────────────────────
echo ""
echo "[ 5/6 ] 安装管理命令 feishu-cc..."

mkdir -p "$(dirname "$SCRIPT_DEST")"

cat > "$SCRIPT_DEST" << SCRIPT
#!/usr/bin/env bash
# feishu-cc 管理脚本（由 install.sh 生成）
INSTALL_DIR="$INSTALL_DIR"
SERVICE_NAME="$SERVICE_NAME"

# 从 ~/.claude/settings.json 移除 feishu-cc 的 PreToolUse hook
_remove_hook() {
    python3 - <<'PYEOF'
import json, pathlib, sys
p = pathlib.Path.home() / ".claude" / "settings.json"
if not p.exists():
    sys.exit(0)
try:
    s = json.loads(p.read_text())
    hooks = s.get("hooks", {})
    pre = hooks.get("PreToolUse", [])
    new_pre = [r for r in pre if not any(
        "permission_hook.sh" in h.get("command", "")
        for h in r.get("hooks", [])
    )]
    if len(new_pre) == len(pre):
        sys.exit(0)
    hooks["PreToolUse"] = new_pre
    if not hooks["PreToolUse"]:
        del hooks["PreToolUse"]
    s["hooks"] = hooks
    p.write_text(json.dumps(s, indent=2, ensure_ascii=False))
    print("  ✓ 已从 ~/.claude/settings.json 移除 feishu-cc hook")
except Exception as e:
    print(f"  [警告] 清理 hook 失败: {e}")
PYEOF
}

case "\${1:-}" in
    start)
        systemctl --user start "\$SERVICE_NAME"
        ;;
    stop)
        systemctl --user stop "\$SERVICE_NAME"
        ;;
    restart)
        systemctl --user restart "\$SERVICE_NAME"
        ;;
    status)
        systemctl --user status "\$SERVICE_NAME"
        ;;
    log)
        journalctl --user -u "\$SERVICE_NAME" -f --output=cat
        ;;
    run)
        # 前台运行（调试用，不走 systemd）
        echo "[feishu-cc] 前台运行模式（Ctrl+C 退出）"
        cd "$DATA_DIR"
        export CC_CONFIG_DIR="$CONFIG_DIR"
        export CC_DATA_DIR="$DATA_DIR"
        exec "$VENV_DIR/bin/python" -m bot
        ;;
    config)
        # 用编辑器打开配置目录
        EDITOR="\${VISUAL:-\${EDITOR:-nano}}"
        echo "配置目录: $CONFIG_DIR"
        echo "  system.yaml      — 飞书应用凭证（app_id / app_secret）"
        echo "  claude_code.yaml — Claude Code 插件参数"
        echo ""
        read -r -p "打开哪个文件？[1] system.yaml  [2] claude_code.yaml  (Enter 取消) " _choice
        case "\$_choice" in
            1) exec "\$EDITOR" "$CONFIG_DIR/system.yaml" ;;
            2) exec "\$EDITOR" "$CONFIG_DIR/claude_code.yaml" ;;
            *) echo "已取消。" ;;
        esac
        ;;
    uninstall)
        echo "即将卸载 feishu-cc，将删除以下内容："
        echo "  systemd 服务:  ~/.config/systemd/user/\$SERVICE_NAME.service"
        echo "  管理命令:      ~/.local/bin/feishu-cc"
        echo ""
        echo "以下内容不会删除（使用 purge 可一并清除）："
        echo "  配置目录:      $CONFIG_DIR"
        echo "  数据目录:      $DATA_DIR  （含 venv、会话历史）"
        echo "  项目源码:      $INSTALL_DIR"
        echo ""
        read -r -p "确认卸载？[y/N] " _confirm
        if [[ "\$_confirm" != "y" && "\$_confirm" != "Y" ]]; then
            echo "已取消。"
            exit 0
        fi
        echo ""
        systemctl --user stop "\$SERVICE_NAME" 2>/dev/null || true
        systemctl --user disable "\$SERVICE_NAME" 2>/dev/null || true
        rm -f "\$HOME/.config/systemd/user/\$SERVICE_NAME.service"
        systemctl --user daemon-reload 2>/dev/null || true
        _remove_hook
        rm -f "\$HOME/.local/bin/feishu-cc"
        echo "卸载完成。配置和数据已保留，重新安装只需运行："
        echo "  bash $INSTALL_DIR/install.sh"
        ;;
    purge)
        echo "即将彻底清除 feishu-cc 所有数据，将删除以下内容："
        echo "  systemd 服务:  ~/.config/systemd/user/\$SERVICE_NAME.service"
        echo "  管理命令:      ~/.local/bin/feishu-cc"
        echo "  配置目录:      $CONFIG_DIR  （含飞书凭证）"
        echo "  数据目录:      $DATA_DIR  （含 venv、会话历史）"
        echo ""
        echo "以下内容不会删除："
        echo "  项目源码:      $INSTALL_DIR"
        echo ""
        read -r -p "确认彻底清除？此操作不可恢复 [y/N] " _confirm
        if [[ "\$_confirm" != "y" && "\$_confirm" != "Y" ]]; then
            echo "已取消。"
            exit 0
        fi
        echo ""
        systemctl --user stop "\$SERVICE_NAME" 2>/dev/null || true
        systemctl --user disable "\$SERVICE_NAME" 2>/dev/null || true
        rm -f "\$HOME/.config/systemd/user/\$SERVICE_NAME.service"
        systemctl --user daemon-reload 2>/dev/null || true
        _remove_hook
        rm -f "\$HOME/.local/bin/feishu-cc"
        rm -rf "$CONFIG_DIR"
        rm -rf "$DATA_DIR"
        echo "已彻底清除。项目源码保留在 $INSTALL_DIR"
        ;;
    *)
        echo "用法: feishu-cc {start|stop|restart|status|log|run|config|uninstall|purge}"
        echo ""
        echo "  start     启动服务（通过 systemd）"
        echo "  stop      停止服务"
        echo "  restart   重启服务"
        echo "  status    查看服务状态"
        echo "  log       查看实时日志（Ctrl+C 退出）"
        echo "  run       前台运行（调试用，直接执行不走 systemd）"
        echo "  config    打开配置文件（飞书凭证 / 插件参数）"
        echo "  uninstall 卸载服务和管理命令（保留配置、数据、源码）"
        echo "  purge     彻底清除（在 uninstall 基础上额外删除配置和数据）"
        ;;
esac
SCRIPT

chmod +x "$SCRIPT_DEST"
_green "  ✓ 管理命令已安装: $SCRIPT_DEST"

# ── 6. 完成 ──────────────────────────────────────────────────
echo ""
echo "[ 6/6 ] 安装完成！"
echo ""
_bold "下一步操作："
echo ""
echo "  1. 编辑飞书应用凭证："
echo "     \$ nano ~/.config/feishu-cc/system.yaml"
echo "     （填入 app_id 和 app_secret）"
echo ""
echo "  2. 按需调整 CC 插件配置："
echo "     \$ nano ~/.config/feishu-cc/claude_code.yaml"
echo ""
echo "  3. 启动服务："
echo "     \$ feishu-cc start"
echo ""
echo "  4. 查看日志确认连接成功："
echo "     \$ feishu-cc log"
echo ""

# 检查 ~/.local/bin 是否在 PATH 中
if [[ ":$PATH:" != *":$HOME/.local/bin:"* ]]; then
    _yellow "注意: ~/.local/bin 不在您的 PATH 中。"
    _yellow "请将以下内容添加到 ~/.bashrc 或 ~/.zshrc："
    _yellow "  export PATH=\"\$HOME/.local/bin:\$PATH\""
    _yellow "然后运行: source ~/.bashrc"
    echo ""
fi

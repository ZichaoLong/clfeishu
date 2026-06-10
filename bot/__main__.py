"""
clfeishu 启动入口

由 systemd 服务或管理脚本 clfeishu 调用：
    python -m bot

配置目录通过环境变量 CLFEISHU_CONFIG_DIR 指定，数据目录通过 CLFEISHU_DATA_DIR 指定。
install.sh 会自动设置这两个变量。
"""

import logging
import os
import signal
import sys
from pathlib import Path

import yaml

from bot.config import load_config
from bot.standalone import ClaudeCodeBot


def main() -> None:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(name)s] %(levelname)s: %(message)s",
    )

    cc_config_dir = os.environ.get("CLFEISHU_CONFIG_DIR")
    if cc_config_dir:
        system_path = Path(cc_config_dir) / "system.yaml"
        if not system_path.exists():
            raise FileNotFoundError(
                f"系统配置文件不存在: {system_path}\n"
                "请运行 bash install.sh 初始化配置，或手动复制 config/system.yaml.example 并填入飞书应用凭证。"
            )
        cfg = yaml.safe_load(system_path.read_text(encoding="utf-8")) or {}
        if not cfg.get("app_id") or not cfg.get("app_secret"):
            raise ValueError(f"{system_path} 中 app_id 和 app_secret 不能为空")
    else:
        cfg = load_config()

    # 将 SIGTERM 转为正常退出，确保 atexit 清理逻辑被触发
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))

    bot = ClaudeCodeBot(cfg["app_id"], cfg["app_secret"])
    bot.start()


if __name__ == "__main__":
    main()

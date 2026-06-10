"""
Claude Code 机器人适配层

将 ClaudeCodeHandler 包装为 FeishuBot 子类，所有消息直接转发给处理器。
首条消息自动触发激活，无需用户手动输入 "CC"。
"""

import logging
import os
from pathlib import Path

from lark_oapi.event.callback.model.p2_card_action_trigger import P2CardActionTriggerResponse

from bot.feishu_bot import FeishuBot
from bot.workspace_handler import WorkspaceClaudeCodeHandler
from bot.constants import KEYWORD

logger = logging.getLogger(__name__)


class ClaudeCodeBot(FeishuBot):
    """Claude Code 飞书机器人

    FeishuBot 基类负责连接与消息收发，ClaudeCodeHandler 处理业务逻辑。
    """

    def __init__(self, app_id: str, app_secret: str):
        super().__init__(app_id, app_secret)
        # 通过环境变量注入配置目录和数据目录（install.sh 负责设置）
        config_dir = Path(os.environ["CLFEISHU_CONFIG_DIR"]) if "CLFEISHU_CONFIG_DIR" in os.environ else None
        data_dir = Path(os.environ["CLFEISHU_DATA_DIR"]) if "CLFEISHU_DATA_DIR" in os.environ else None
        self._handler = WorkspaceClaudeCodeHandler(data_dir=data_dir, config_dir=config_dir)
        self._handler.on_register(self)

    # ---- 消息路由 ----

    def on_message(self, user_id: str, chat_id: str, text: str,
                   message_id: str = "") -> None:
        """将消息转发给处理器；首条消息自动激活，无需发送关键词"""
        state = self._handler._get_state(user_id, chat_id)

        if not state["active"]:
            logger.info("[CC-Standalone] 自动激活用户: user=%s", user_id)
            # 注入关键词触发激活欢迎消息
            self._handler.handle_message(user_id, chat_id, KEYWORD)
            # 若用户第一条消息本身就是 prompt，激活后立即处理，不浪费一轮
            if text.strip().upper() != KEYWORD:
                self._handler.handle_message(user_id, chat_id, text, message_id=message_id)
        else:
            self._handler.handle_message(user_id, chat_id, text, message_id=message_id)

    def on_card_action(
        self, user_id: str, chat_id: str, message_id: str, action_value: dict
    ) -> P2CardActionTriggerResponse:
        """将卡片点击事件（取消、权限确认）转发给处理器"""
        return self._handler.handle_card_action(user_id, chat_id, message_id, action_value)

    def on_file_message(
        self, user_id: str, chat_id: str, message_id: str,
        file_key: str, file_name: str
    ) -> None:
        """将文件消息转发给处理器（预留扩展）"""
        self._handler.handle_file_message(user_id, chat_id, message_id, file_key, file_name)

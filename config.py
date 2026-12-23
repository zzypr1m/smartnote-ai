# -*- coding: utf-8 -*-
"""实验10配置：模型、输入边界、安全限额、资产保留策略集中在此。"""
import os

BASE = os.path.dirname(os.path.abspath(__file__))

APP_VERSION = "0.10.0"

# 模型与接口（密钥只从环境变量读取，不写入代码或仓库）
MODEL = "deepseek-chat"
BASE_URL = "https://api.deepseek.com/chat/completions"
MODEL_TIMEOUT_SECONDS = 45
TEMPERATURE = 0
MAX_TOKENS = 900
PROMPT_VERSION = "v4"
MAX_RETRY = 1

# 输入边界（后端强制校验，不依赖页面限制）
MIN_INPUT_CHARS = 60
MAX_INPUT_CHARS = 4000
MAX_TITLE_CHARS = 100

# 输出要求（程序校验）
SUMMARY_MIN, SUMMARY_MAX = 3, 5
TERMS_MIN = 3
CARDS_MIN = 3

# 运行限额（程序计数，模型不可影响）
MODEL_CALL_LIMIT = 2          # 单任务模型调用次数上限（首次 + 1 次修正）
TASK_DEADLINE_SECONDS = 90    # 单任务总等待上限
CONFIRM_TIMEOUT_SECONDS = 30  # 写入确认等待上限，超时视为拒绝
RATE_LIMIT_TASKS_PER_HOUR = 20

# 资产与保留策略
TASK_RETENTION_DAYS = 30
AUDIT_RETENTION_DAYS = 90
DB_PATH = os.path.join(BASE, "smartnote.db")
EVIDENCE_DIR = os.path.join(BASE, "evidence")
AUDIT_DIR = os.path.join(BASE, "logs", "security")

# 演示用延迟：模拟服务不可用时先显示“处理中”，再返回超时
TIMEOUT_SIMULATION_SECONDS = 2.5
SLOW_SIMULATION_SECONDS = 6.0

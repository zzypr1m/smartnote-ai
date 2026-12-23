# -*- coding: utf-8 -*-
"""实验8集成配置：模型、输入边界、任务与保留策略集中在此。"""
import os

BASE = os.path.dirname(os.path.abspath(__file__))

# 模型与接口（密钥只从环境变量读取，不写入代码或仓库）
MODEL = "deepseek-chat"
BASE_URL = "https://api.deepseek.com/chat/completions"
MODEL_TIMEOUT_SECONDS = 45
TEMPERATURE = 0
MAX_TOKENS = 900
PROMPT_VERSION = "v3"
MAX_RETRY = 1

# 输入边界（后端强制校验，不依赖页面限制）
MIN_INPUT_CHARS = 60
MAX_INPUT_CHARS = 4000

# 输出要求（程序校验）
SUMMARY_MIN, SUMMARY_MAX = 3, 5
TERMS_MIN = 3
CARDS_MIN = 3

# 任务与数据保留
TASK_RETENTION_DAYS = 30
DB_PATH = os.path.join(BASE, "smartnote.db")
EVIDENCE_DIR = os.path.join(BASE, "evidence")

# 演示用延迟：模拟服务不可用时先显示“处理中”，再返回超时
TIMEOUT_SIMULATION_SECONDS = 2.5
SLOW_SIMULATION_SECONDS = 6.0

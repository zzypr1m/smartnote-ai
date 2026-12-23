# 实验9 评测目录说明

评测对象：SmartNote AI 的“课程笔记 → 结构化复习包”AI 链路（`pipeline.ReviewService`），
与实验8集成版使用同一模型、Prompt 与输出校验。

## 运行方式

密钥只从环境变量读取，不写入仓库：

```powershell
$env:DEEPSEEK_API_KEY = "你的密钥"
cd lab9app

# 全量评测（18个用例）
python eval/run_eval.py --version baseline --tag main

# 指定用例、重复多次（稳定性检查）
python eval/run_eval.py --version baseline --tag stab --only C01,C12,C13 --repeat 3
```

## 目录

| 路径 | 内容 |
|---|---|
| `cases.json` | 18个用例、8条质量目标及判定规则 |
| `run_eval.py` | 读取用例—执行—检查—保存结果—汇总 |
| `runs/<版本>/<tag>/results.jsonl` | 逐条记录：用例号、任务号、输入、输出、耗时、Token、判定、错误 |
| `runs/<版本>/<tag>/summary.json` | 通过率、平均耗时、Token、调用次数、费用估算 |
| `runs/<版本>/<tag>/evidence/*.json` | 每次运行的消息、原始输出、尝试记录（Trace） |
| `runs/<版本>/<tag>/console.txt` | 真实控制台输出 |

## 版本

| 版本 | 说明 |
|---|---|
| `baseline` | 实验8集成版（Commit `332a745`，Prompt v2） |
| `r1` | 第一轮：AI链路上界兜底，超过4000字直接拒绝 |
| `r2` | 第二轮：Prompt v3 明确 title 与证据数量，证据上限放宽到5 |

每次运行使用独立的 `evidence` 目录，不读取历史结果，也不启用任何缓存。

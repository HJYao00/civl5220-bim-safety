# 表 8 和表 9 评估记录（2026-12-07）

结果已写入同目录的 `CIVL 5220 Group 8 Final Report (Tables 8 and 9).docx`。

## 表 8

通过 code2video 的 AI Hub Responses 接口调用 deepseek-v4.1-flash-1017，使用 ali 路由和 low reasoning effort。cache_task_id 按模型配置由固定 seed 和本地密钥派生，全部请求复用同一个路由标识。每个案例的每一轮都新建对话。密钥、实际标识和本地工作区路径均不写入报告。

6 例 smoke 均成功调用检查工具，均有 token 记录，其中 3 例保留了原始解释。以下数字仅来自后续 189 次正式运行。

| 指标 | 结果 |
|---|---:|
| 正常完成 | 189/189 |
| 调用检查工具 | 189/189 |
| 最终表格里所问记录的编号、位置、GlobalId、状态和优先级与独立规则结果一致 | 189/189 |
| 整段最终回答通过项目的严格保留检查 | 51/189 |
| 模型原始解释通过检查并保留 | 18/189 |
| 三轮最终目标记录字段一致 | 63/63 |
| 三轮模型原始解释逐字一致 | 0/63 |
| 平均模型调用数 / 每次案例运行 | 3.05 |
| 平均 token / 每次案例运行 | 13,385.7 |
| 平均 token / 单次模型调用 | 4,384.6 |

`group8_bim_safety/outputs/table8/full/` 保留逐例模型原话、最终显示内容、工具调用轨迹、guardrail 结果和各步 token；汇总在同级 `summary.json`。项目的整段回答检查还会将说明与单条目标记录核对，提到同时查到的其他记录也可能导致失败。

## 表 9

8 条 AI 编写的模拟记录先标注，再使用原有规则评分；包含 6 条新描述和 2 条常见用词对照。五条六项全对。H01、H04 从安全变为需核实，H05 从危险 P2 变为需核实 P3。未观察到误判安全。这批数据不能代表组员盲测或真实工地记录。

## 本地复现

在 `group8_bim_safety` 下执行。将 HUB_DIR 指向本地 code2video 的 models_hub 目录，每个新实验使用独立输出目录。

```bash
python scripts/run_table8.py smoke --hub "$HUB_DIR" --out outputs/table8/new-smoke
python scripts/run_table8.py full --hub "$HUB_DIR" --out outputs/table8/new-full
python scripts/summarize_table8.py outputs/table8/new-full
python scripts/run_holdout.py
```

# 项目进度说明（2026-12-01）

## 已完成
- **完整原型**：IFC 位置清单 → 规则判定（FO-01 / AR-01，对应 Cap. 59I r.38A/38B）→ 优先级 P1–P4 → LLM agent（DeepSeek 默认，另支持 OpenAI 兼容接口、Claude、离线模式）→ guardrail → 网页（6 个标签页）/ PDF / CSV / JSON / BCF 2.1。
- **BIM 深度**：IFC 上下文（洞口所在房间、800×600 mm、到 5/F 的坠落高度 3.0 m、走廊服务的房间数、最近楼梯距离）、6/F 状态平面图、BCF 视点、IDS 10/10。
- **评估**：63 个案例（核心 6、扩展 30、对抗 27），六项全对，误判为安全的数量为 0；共 1,465 个自动化测试。
- **独立代码审查**：已做 3 轮，严重问题都已修复或正在修复（见下）。
- **报告插图**：`docs/figures/` 下有 11 张图和 8 张网页截图。
- **计划文档**和**英文最终报告初稿**（已插入 11 张图）在 claude.ai 上。

## 第 5 轮已完成（2026-12-03，按 docs/SPEC.md 第 14 节，规则版本 1.3）
- “整条记录都要确认安全”：状态栏和备注栏只能包含安全表述和该类问题的中性词，否则转人工核实。
- guardrail 改为白名单：说明里提到某条记录时，必须写出它的确切状态（Safe / Hazard / Verification Required）。
- 复测结果：1,465 个测试全部通过；63 个案例在规则和 agent 两种模式下全部正确，误判为安全的数量为 0；116 条 guardrail 攻击 0 条得逞；61 条把危险写在备注里的输入，0 条被判为安全。
- **取舍**：LLM 的说明如果提到记录编号却没写状态标签，会被拦下并改用模板文字（下方表格始终正确）。现场演示前，HAN 用 DeepSeek 多试几次，确认它按提示写出了状态标签。

## 需要组员完成
- **HAN Shijie**：设置 DeepSeek API key，跑 `python scripts/run_evaluation.py --set all --mode agent --provider deepseek --repeats 3`，把结果填进报告表 8。
- **WANG Yibo**：写 6–10 条没见过的 holdout 案例，评估后填进报告表 9。
- **YU Wenxin**：在 BIMcollab Zoom 或 Navisworks 里打开 `outputs/demo/issues.bcfzip` 并截图；在 Revit 里核对 IFC 上下文数值。
- **YAO Huanjin**：对照 e-Legislation 原文核对 checklist.json 里的条文和措施措辞。
- **GONG Yi**：部署到学校服务器，录一段备用演示视频。

## 常用命令（在 group8_bim_safety 目录下）
```
python -m pip install -r requirements.txt
streamlit run app/streamlit_app.py
$env:DEEPSEEK_API_KEY = "sk-..."      # PowerShell；或在 .env 文件里写 DEEPSEEK_API_KEY=sk-...
python -m pytest -q
python scripts/run_demo.py
python scripts/run_evaluation.py --set all --mode both --write-docs
```

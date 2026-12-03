---
name: closeday
description: "前一天的验收与汇报：用户说「closeday」时使用。后台启动 closeday.py 跑行为题、反跑、机制题、草稿转生效、修改规则表待验证转已验证、覆盖表与工作汇报，结束后转告报告路径和要处理的各条。"
---

<!-- 生成物：由 docs/设计/技能/closeday.html 导出，勿手改。改源 HTML 后运行 python3 -I global/engine/docs/export_md.py -->
<!-- sai-skill-deps: global/engine/eval/closeday.py -->

# closeday：前一天的验收与汇报

用户说「closeday」时使用。主体是脚本 `closeday.py`，技能只负责启动它和转告结果；设计见《closeday 搭建》方案页。

## 找仓

- 公开仓 `SAI`：环境变量 `SAI_HOME`；没设时，取本技能文件真实路径（解开软链）往上三级。
- 私有仓 `SAI-private`：环境变量 `SAI_PRIVATE`；没设时取公开仓同级的 `SAI-private`。
- 下文 `$SAI` 指公开仓。

## 步骤

1. **启动**：在后台运行 `python3 -I $SAI/global/engine/eval/closeday.py`，不加参数。告诉用户「closeday 已开跑，可以开工」，不等它结束。有未完成的上一轮时脚本自动续跑。
2. **转告**：脚本结束后，取输出末行 `REPORT <报告 JSON 路径>`，读这份 JSON，告诉用户：
  - 报告路径：JSON 与同名 `.html`（`html` 字段）。
  - 「要处理的」各条（`todo`）：类别、规则、题、通过率；没有就说「无」。
  - 修改规则表转「已验证」的行与保持「待验证」的行及原因（`verify`）；没有就说「无」。
  - `steps` 里状态不是「完成」的步骤与原因。

## 不做

- 不修题、不改规则；要修的走 rule-change。修改规则表只由脚本把全过的「待验证」行改「已验证」（宪章 F3）。
- 不推送公开仓。
- 不等用户确认，不建定时任务。

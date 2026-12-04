---
name: rule-eval
description: "规则验收：用户说「rule-eval」时使用。后台启动 closeday.py --side rule 跑行为题（正跑、反跑）与机制题，再跑 ledger_exit.py 判定待测纠错条目（已结束／回处理环／保持待测），本地提交台账与对策库，转告结果。"
---

<!-- 生成物：由 docs/设计/技能/rule-eval.html 导出，勿手改。改源 HTML 后运行 python3 -I global/engine/docs/export_md.py -->
<!-- sai-skill-deps: global/engine/eval/closeday.py global/engine/eval/ledger_exit.py global/engine/errors/record.py global/engine/errors/measures.py -->

# rule-eval：规则验收

用户说「rule-eval」时使用。验收纠错台账里「待测」条目所挂的对策：规则、对策、闸门有没有真的改好。主体是脚本 `closeday.py --side rule` 与 `ledger_exit.py`，技能只负责启动、提交与转告；判定规则见《错误闭环方案》第四节，设计见任务方案页 2026-12-04《#2 规则验收技能》。

## 找仓

- 公开仓 `SAI`：环境变量 `SAI_HOME`；没设时，取本技能文件真实路径（解开软链）往上三级。
- 私有仓 `SAI-private`：环境变量 `SAI_PRIVATE`；没设时取公开仓同级的 `SAI-private`。
- 下文 `$SAI`、`$PRIV` 指这两个仓。

## 步骤

1. **启动**：在后台运行 `python3 -I $SAI/global/engine/eval/closeday.py --side rule`；用户说「全量」时加 `--full`。告诉用户「rule-eval 已开跑」。脚本报「另一轮在跑」时，告诉用户等那一轮结束再跑，不重试。
2. **台账出口**：脚本结束后取输出末行 `REPORT <报告 JSON 路径>`，运行 `python3 -I $SAI/global/engine/eval/ledger_exit.py --report 报告路径`。中途失败的，修好原因后用同一报告再跑，按出口操作记录续做。
3. **提交**：私有仓只暂存本次改动的台账（`personal/纠错/`、`projects/*/纠错/`）、对策文件（`对策/对策.json`）与两张展示页，本地提交，说明写「rule-eval：运行号 台账出口」；没有改动就不提交。不推送。
4. **查链**：运行 `python3 -I $SAI/global/engine/eval/rulecheck.py --repo $SAI --worktree --refs`（引用失效）和 `sh $SAI/install/rules.sh --check`（入口软链）。软链有问题就运行 `sh $SAI/install/rules.sh` 修好；失效引用不改，列入转告，由用户走 rule-change 修。
5. **转告**：
  - 报告路径（JSON 与同名 `.html`）与出口操作记录路径。
  - 「要处理的」各条（报告 `todo`）；没有就说「无」。
  - 修改规则表转「已验证」的行与保持「待验证」的行及原因（报告 `verify`）。
  - 台账出口：已结束、回处理环、保持待测各几条，每条一句原因；回处理环的条目提示用 error-process 续做。
  - 待定原因为「待人眼」的对策逐条交用户验收（G1）。
  - `steps` 里状态不是「完成」的步骤与原因。
  - 查链结果：修了哪些软链，列出哪些失效引用。

## 不做

- 不跑触发题、真跑题（技能验收归 skill-eval）。
- 不手改台账、对策库状态；只经脚本写。不修题、不改规则；要修的走 rule-change，回处理环的走 error-process。
- 不推送公开仓，不建定时任务。

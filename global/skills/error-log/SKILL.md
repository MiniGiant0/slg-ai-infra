---
name: error-log
description: "记一条纠错：用户输入「/error-log ＋一句话」时使用，只许用户调用。调 record.py 把上一条（或指定的）AI 回复及证据写进纠错台账，转告编号后继续手头任务。"
disable-model-invocation: true
---

<!-- 生成物：由 docs/设计/技能/error-log.html 导出，勿手改。改源 HTML 后运行 python3 -I global/engine/docs/export_md.py -->
<!-- sai-skill-deps: global/engine/errors/record.py -->

# error-log：记一条纠错

用户发现 AI 某条回复错了，输入 `/error-log` 加一句话，记进纠错台账，不打断手头任务。只记事实和证据，不分析、不改规则；收集规则以《错误闭环方案》第二节为准。

## 找仓

- 公开仓 `SAI`：环境变量 `SAI_HOME`；没设时，取本技能文件真实路径（解开软链）往上三级。
- 下文 `$SAI` 指公开仓；私有仓由脚本自己找。

## 步骤

1. **定位出错回复**：默认是本条命令之前的上一条 AI 回复；用户写「上 N 条」时往前数 N 条。从当前会话转录（Claude：`~/.claude/projects/<目录名>/<会话 ID>.jsonl`）取该回复的 `uuid`；同一轮被工具调用拆开的多段，取最后一段文本。
2. **写台账**：运行 `python3 -I $SAI/global/engine/errors/record.py add --source ai-user --client claude --cwd <当前目录> --transcript <转录> --reply-uuid <uuid> --note "<用户原话>"`。用户只输命令、没写话时 `--note` 留空，不替用户编摘要。
3. **提交**：在私有仓只暂存 `personal/纠错/`（或 `projects/<项目>/纠错/`）下本次改动的文件，本地提交，提交说明写「纠错台账：记 E-…」。不推送。
4. **转告**：脚本输出「已记 E-…」「已存在 E-…，合并不新增」或「记录失败：原因」，原样告诉用户，然后回到手头任务。不分析、不改规则、不展开。

## 不做

- 不判这条错成不成立，那是处理环的事。
- 不由 AI 自行调用；用户在对话里批评但没输命令时，AI 提议记一条，用户确认后照上面步骤记。

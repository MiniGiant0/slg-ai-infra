---
name: rule-retrofit
description: "规则存量整改：用户说「rule-retrofit ＋规则 ID」或 rule-change 末步选「现在接」时使用。按一条已定规则把已有内容改到合规：定范围、定判据、盘点抽检、分类定版、执行对账、防复发。改规则本身用 rule-change。"
---

<!-- 生成物：由 docs/设计/技能/rule-retrofit.html 导出，勿手改。改源 HTML 后运行 python3 -I global/engine/docs/export_md.py -->

# rule-retrofit：规则存量整改

用户说「rule-retrofit ＋规则 ID」，或 `rule-change` 末步用户选「现在接」时使用。按一条已定规则，把已有内容改到合规；一次只处理一条规则。设计见任务方案页《#2 规则存量整改技能》；字段、派单模板、工具用法见附件 `$SAI/docs/规格/技能/rule-retrofit附件.md`。

## 找仓

同 `rule-change`：`$SAI` 取 `SAI_HOME` 或本技能真实路径往上三级；`$PRIV` 取 `SAI_PRIVATE` 或公开仓同级的 `SAI-private`。

## 入口（第 0 步）

1. 调任何工具前先输出「走：rule-retrofit，依据〈规则 ID〉」。找不到现行规则：停，转 `rule-change`。
2. 判回溯：规则要求已有成品具备某性质，或有明确的清理决定，才继续；只约束今后某个动作的，结束。两种读法都有依据，按歧义问用户。`rule-change` 末步已判过的沿用。
3. 判量：位置能列全、每个文件不超过 3 处、单一机械动作、无跨文件引用和改义，全满足就直接改源 HTML、导出、过 pre-commit、本地提交，结束。已有精确检查证实零命中，结束。
4. 代码、数据表、美术资源的整改不在本技能内，报用户，结束。
5. 两仓 `git status --porcelain` 查目标目录，有未提交改动先报用户。
6. 建运行目录 `$PRIV/personal/整改记录/〈规则ID〉/〈运行ID〉/`，写 `entry.json`。已有运行目录的按附件「续跑」接着做。

## 分档

| 档 | 判别 | 省略 |
|---|---|---|
| 语义 | 违规靠语义判断 | 不省 |
| 结构 | 现成检查器能逐项定位，覆盖域等于规则域 | 未命中抽检、逐条双审 |
| 重命名 | 封闭词表、按词边界可穷尽、映射无碰撞 | 随机抽检、逐条双审；检查脚本与内容同批改 |

按候选层分档，可混档、共用一本账；穷尽不了的层回语义档。

## 步骤

1. **范围**：Codex 用 `retrofit.py inventory` 列全集、逐项写排除理由；Claude 报读量与私密性 → `scope.json`。**用户定**；定了才派读文件。
2. **标准**：Claude 先写审查清单（`review.json`），Codex 再拟判据及正例、反例、边界例 → `criteria.json`。**用户定**，含用户定的边界。
3. **盘点**：脚本扫描 → `candidates.jsonl`；`retrofit.py sample` 抽未命中，Codex 判读 → `recall.json`。有漏就扩模式重扫。结构、重命名档记跳过依据。
4. **分类**：Codex 逐条初判 删／移及目标／改写及拟文／保留及依据 → `decisions.jsonl`。六项比较（主体、权限、例外、触发、生效窗口、动作）有变的转 `rule-change`；判据读出两种意思或新类型，挂歧义。
5. **定版**：Claude 按清单审。一致的 Claude 定；分歧双方交流最多 2 轮后 Claude 定，终判和依据追加进 `decisions.jsonl`；**歧义条目逐条交用户**，其余先行。
6. **执行**：再查 `git status` 和内容指纹；移动先核目标再清源；只改源 HTML，导出 md → `applied.jsonl`。
7. **验证**：`retrofit.py verify` 对账（删＋移＋改写＋保留＝候选总数，残留只剩保留项）；Claude 审 diff 和移动目标；两仓 pre-commit 通过才本地提交 → `verify.json`。
8. **防复发**：Codex 从盘点模式提精确子集，Claude 审；只查暂存区新增行，接进两仓 pre-commit，先提示 → `guard.json`。在任务页推进步骤登记复核日期；到期报命中与误报，**用户定**是否转拦截。没有精确子集就记缺口，不拿宽口径顶替。
9. **收尾**：写 `close.json`；交付附「Claude 定的有分歧条目」抽查清单（不阻塞）；转办项交 `rule-change`；踩到的坑作为改本技能的 `rule-change` 输入；本地提交。

## 分工

- Codex 默认 gpt-6.2-astra、推理 medium，可按任务换。Claude 先写审查清单再读 Codex 产出。
- 派单只引用户原话并附位置；推断单列「Claude 推断」。
- 用户只在范围、标准、歧义条目、转拦截四处决定，每轮一个。

## 不做

- 不改规则文本、不解释有歧义的规则（交 `rule-change`）。
- 不路由，不推送公开仓。
- 宽口径扫描只用于盘点，不当提交检查。

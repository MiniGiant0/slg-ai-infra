---
name: make-land
description: "共用落地：只由 rule-change、rule-retrofit、error-process 调用，不直接响应用户。合成改动单、批准、改源、导出查链、刷新题、登记、写凭据、提交、收尾交接与失败出口。"
---

<!-- 生成物：由 docs/设计/技能/make-land.html 导出，勿手改。改源 HTML 后运行 python3 -I global/engine/docs/export_md.py -->
<!-- sai-skill-deps: .githooks/pre-commit global/engine/make/make.py global/engine/docs/export_md.py global/engine/eval/fp.py global/engine/eval/hooks.py global/engine/eval/rulecheck.py install/rules.sh -->

# make-land：共用落地

规则与技能的改动都在这里落地，只写一份。由 rule-change 第 5 步调用；rule-retrofit 整改定版后、error-process 交叉裁决后也从这里落地。受管文件见《规则规格》Z5，提交时闸门核制作单。

## 找仓

- 公开仓 `SAI`：环境变量 `SAI_HOME`；没设时，取本技能文件真实路径（解开软链）往上三级。
- 私有仓 `SAI-private`：环境变量 `SAI_PRIVATE`；没设时取公开仓同级的 `SAI-private`。
- 不按当前目录找。下文 `$SAI`、`$PRIV` 指这两个仓，`$E` 指 `$SAI/global/engine/eval`，「单」指本次制作单文件。

## 步骤

每步按《技能规格》J1 写输入、操作、输出、验证、时限。

1. **合成出单**
  - 输入：〔rule-change 步2 判型单〕；有对应行时〔rule-make 步4 规则片段〕〔skill-make 步4 技能片段〕；或〔外部〕rule-retrofit、error-process 交来的制作单。
  - 操作：合并 files 去重，补齐导出 md 与修改规则表所在页；`python3 -I $SAI/global/engine/make/make.py base 单` 取 head、start，报「停」的不往下做、报用户；status 改待批准。批准依据是用户回复的，向用户出改动单：来源、逻辑分析、条目表（规则 ID｜层·页｜动作｜原文｜新文）、技能表（技能｜动作｜改动步｜衔接）、题表（题号｜动作｜类型｜当场能否跑）、文件表（仓｜文件｜增删改，导出 md 标生成物），结尾「回复1：批准」「回复2：要改哪里」，批准前不改任何文件。依据是整改定版、交叉裁决的不问用户，直接到第 2 步。
  - 输出：改动单〔格式 J2〕。
  - 验证：`python3 -I $SAI/global/engine/make/make.py check 单` 过。
  - 时限：无（等用户）。
2. **批准**
  - 输入：〔步1 改动单〕；〔外部〕用户回复，或整改定版、交叉裁决记录。
  - 操作：回复1：`python3 -I $SAI/global/engine/make/make.py approve 单 --kind 用户回复 --ref 回复1`；回复2：回前段改片段，重做第 1 步；整改定版、交叉裁决用对应 kind，ref 写记录路径。用户取消或改目标走失败出口。
  - 输出：已批准改动单〔格式 J2〕。
  - 验证：approve 退出码 0。
  - 时限：1 分钟。
3. **改源**
  - 输入：〔步2 已批准改动单〕。
  - 操作：先跑 `python3 -I $SAI/global/engine/make/make.py verify 单`（有 done 的核 done，没有的核 start），报冲突的走失败出口「冲突」。只改 files 列的文件：规则页只改源 HTML，退役条目加 `data-retired` 不删；技能改源 HTML；执行器改代码与配置；用户直改了导出物的，把改动回写源 HTML。导出：`python3 -I $SAI/global/engine/docs/export_md.py --repo 仓`。查链：`python3 -I $SAI/global/engine/eval/rulecheck.py --repo $SAI --worktree --refs` 与 `sh $SAI/install/rules.sh --check`；软链问题跑 `sh $SAI/install/rules.sh` 修；引用失效的只做机械修复（改指接替条、从列举里删退役 ID），会改变规则意思的不改，走失败出口。要改 files 以外的文件时，加进 files 回第 1 步重新批准，已有文件的 head、start 不变。改完跑 `python3 -I $SAI/global/engine/make/make.py mark 单` 记本次写入。
  - 输出：改后工作区；查链结果。
  - 验证：两项查链都过。
  - 时限：20 分钟。
4. **刷新题**
  - 输入：〔步2 已批准改动单〕的 questions；〔步3 改后工作区〕。
  - 操作：按 questions 新写（status 草稿）、改（回草稿）、退役题；`python3 -I $E/fp.py affected` 列受影响题，超出 questions 的回第 1 步扩单；逐题复核，每题 history 加一条复核记录：要改的改题，不用改的 change 写「复核未改」，why 写结论与制作 ID；`python3 -I $E/fp.py stamp --ids 题号…`；机制题 `python3 -I $E/hooks.py --bank 题库目录 --check`。行为题、触发题、真跑题不当场跑。改完跑 `python3 -I $SAI/global/engine/make/make.py mark 单`。
  - 输出：复核记录〔格式 J2〕；机制题结果。
  - 验证：受影响题都有本次复核记录；`python3 -I $E/fp.py affected` 再跑为空。
  - 时限：20 分钟。
5. **登记**
  - 输入：〔步2 已批准改动单〕；〔步4 机制题结果〕。
  - 操作：按宪章 F2 在来源方案页修改规则表登记：已有「待改」行的改那一行，来源末尾追加制作 ID 与批准依据；没有的加新行，来源写需求原话或批准依据与制作 ID。状态：没挂题、或只挂了机制题且全过的写「已验证」；挂了行为题、触发题或真跑题的写「待验证」，由 closeday 跑过后转；机制题不过的写「待验证」，收尾附输出，「改规则还是改题」交用户定。改完再导出，跑 `python3 -I $SAI/global/engine/make/make.py mark 单`。
  - 输出：表行。
  - 验证：每个改动的规则 ID 有一行。
  - 时限：5 分钟。
6. **写凭据**
  - 输入：〔步2 已批准改动单〕；〔步3 改后工作区〕；〔步5 表行〕。
  - 操作：`python3 -I $SAI/global/engine/make/make.py land 单`：按工作区记各文件 blob，status 改已落地。
  - 输出：凭据〔格式 J2〕。
  - 验证：land 退出码 0。
  - 时限：1 分钟。
7. **提交**
  - 输入：〔步6 凭据〕。
  - 操作：每仓 `git add` files 与制作单，`git commit -m 'rule-change 制作ID：改什么' -- files 与制作单路径`；pre-commit 在本次提交的实际索引上跑全部检查和落地闸门。不过走失败出口；不得用 `--no-verify` 绕过。不推送。
  - 输出：提交号。
  - 验证：`git log -1 --format=%s` 含制作 ID。
  - 时限：10 分钟。
8. **收尾交接**
  - 输入：〔步2 已批准改动单〕；〔步7 提交号〕。
  - 操作：每仓 `git show --name-status --format= 提交号`，按仓列出增、删、改，导出 md 标生成物，与 files 逐行对照，多的、少的单列。判回溯：新规则是否要求已有内容合规（判法同 rule-retrofit 入口「判回溯」）；要求的问用户「现在接 rule-retrofit，还是登记到总步骤末尾稍后做」，不自动开跑；不要求的写一行理由。
  - 输出：对照结果；交接项。
  - 验证：无多无少，或已单列。
  - 时限：5 分钟。

## 失败出口

任一步出问题按所处阶段走：

| 阶段 | 情形 | 出口 |
|---|---|---|
| 未改源 | 取消、改目标、判型错 | status 改作废；改目标或判型错的回 rule-change 第 2 步重新建单，旧批准作废，已批准范围不因此扩大。 |
| 已改未提交 | 检测不过，修复不出批准范围 | `python3 -I $SAI/global/engine/make/make.py reopen 单` 取消本单暂存、清凭据、退回已批准，回第 3 步改，再走第 4～7 步；要动 files 以外的文件就回第 1 步扩单重批。 |
| 已改未提交 | 检测不过修不好、取消 | `python3 -I $SAI/global/engine/make/make.py revert 单`：当前内容等于本次写入值（done 或 landed）才恢复到 start，不是的停下报告、不覆盖；全部恢复的 status 作废，有没恢复的 status 阻塞并写明。没提交过的作废制作单删掉。 |
| 已改未提交 | 冲突：改源前工作区不等于 start | 不改；回前段重新定位、分析，重新出单批准。 |
| 已提交 | 跨仓一仓已提交另一仓失败；提交后要取消 | 已提交的不回退冒充取消；报告写明哪仓已提交；另一仓制作单 status 改阻塞，blocked 写补做或反向制作的入口。 |
| 任意 | 前置工具未建；修复会改变规则意思 | status 改阻塞，按 F2 登记待改与恢复条件；会改变意思的修复回第 1 步重新批准。 |

## 不做

- 不调模型跑行为题、触发题、真跑题（都归 closeday）。
- 不登记对策。
- 不推送公开仓。

---
name: rule-change
description: "改规则或技能：用户说「rule-change ＋要改的规则或技能」时使用。接需求、判型判层、建制作单，交 rule-make／skill-make 出改动单片段，再交 make-land 批准、落地、提交。"
---

<!-- 生成物：由 docs/设计/技能/rule-change.html 导出，勿手改。改源 HTML 后运行 python3 -I global/engine/docs/export_md.py -->
<!-- sai-skill-deps: .githooks/pre-commit global/engine/make/make.py -->

# rule-change：改规则与技能（制作入口）

用户说「rule-change ＋要改的规则或技能」时使用。技能、钩子与闸门都属于规则，一律从这里进。本技能管接需求、判型判层，再调前段和落地：条文、执行器、换载体、补题交 rule-make，技能交 skill-make，之后交 make-land。判型见《规则规格》Z4，制作单格式见《技能规格》J2；设计见《rule-change 搭建》方案页。

## 找仓

- 公开仓 `SAI`：环境变量 `SAI_HOME`；没设时，取本技能文件真实路径（解开软链）往上三级。
- 私有仓 `SAI-private`：环境变量 `SAI_PRIVATE`；没设时取公开仓同级的 `SAI-private`。
- 不按当前目录找。下文 `$SAI`、`$PRIV` 指这两个仓，`$E` 指 `$SAI/global/engine/eval`，「单」指本次制作单文件。

## 步骤

每步按《技能规格》J1 写输入、操作、输出、验证、时限。

1. **接需求**
  - 输入：〔外部〕用户的要求：用户原话，或 rule-retrofit、error-process、路由交来的要求。
  - 操作：一句话复述要改什么；按宪章 F1 问用户「现在改，还是先记进修改规则表」。对预计涉及的文件跑 `git -C 仓 status --porcelain -- 文件`，有别人的未提交改动就停下报告。用户自己改过导出 md 或 SKILL.md 的，写进需求原话，作为用户直改。
  - 输出：需求原话；选择（现在改／先记）。
  - 验证：用户回复了选择。
  - 时限：无（等用户）。
2. **判型判层**
  - 输入：〔步1 需求原话〕；〔步1 选择〕；〔外部〕《规则规格》Z4、《分层规格》。
  - 操作：建制作单：`python3 -I $SAI/global/engine/make/make.py new --repo SAI --request 原话 --choice 现在改`（私有仓写 SAI-private；选先记的写先记；跨仓的每仓一份，第二份加 `--id` 共用制作 ID）。按 Z4 把要求拆成对象，每个对象在 classify 写一行：obj、kind、act、layer、path；按《分层规格》判层与仓。判不准的问用户。
  - 输出：判型单〔格式 J2〕。
  - 验证：`python3 -I $SAI/global/engine/make/make.py check 单` 过。
  - 时限：5 分钟。
3. **先记出口**
  - 输入：有「先记」时：〔步2 判型单〕。
  - 操作：在来源方案页修改规则表加一行，状态「待改」，来源写需求原话与制作 ID；导出；制作单 status 改阻塞，blocked 写「先记，待用户发起」；`git add` 方案页、导出 md 与制作单，`git commit -- 这几个路径`（pre-commit 照常跑）；结束，不做后面的步。
  - 输出：待改行；阻塞的制作单。
  - 验证：`python3 -I $SAI/global/engine/make/make.py check 单` 过；提交成功。
  - 时限：5 分钟。
4. **调前段**
  - 输入：有「现在改」时：〔步2 判型单〕。
  - 操作：classify 里有条文、执行器、换载体、补题行的，读 `$SAI/global/skills/rule-make/SKILL.md` 照做；有技能行的，读 `$SAI/global/skills/skill-make/SKILL.md` 照做；两类都有的先 rule-make 后 skill-make。
  - 输出：规则片段、技能片段（前段写进同一制作单）。
  - 验证：classify 每行在 analysis 里都有一条。
  - 时限：按前段。
5. **交落地**
  - 输入：〔步2 判型单〕；有条文、执行器、换载体、补题任一类行时〔rule-make 步4 规则片段〕；有技能行时〔skill-make 步4 技能片段〕。
  - 操作：读 `$SAI/global/skills/make-land/SKILL.md`，从第 1 步起照做。
  - 输出：提交号、交接项（由 make-land 第 7、8 步交出）。
  - 验证：make-land 收尾对照无多无少，或已单列。
  - 时限：按 make-land。

## 批量复核

对一页修改规则表的「待改」行逐行走：行里有制作 ID 的，接着用那张制作单，status 改回建单，从第 2 步核对判型；没有的从第 2 步建单。每行单独批准、单独提交，一行不过不挡其他行。

## 不做

- 不调模型跑行为题、触发题、真跑题（都归 closeday）。
- 不登记对策。
- 不推送公开仓。
- 不做存量整改：已有内容按新规则改到合规交 rule-retrofit。

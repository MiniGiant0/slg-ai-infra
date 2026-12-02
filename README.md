# SAI — SLG AI Infra

手游 SLG 开发用的 AI 席位台：席位、规则、钩子、闸门、技能、eval 框架。

状态：搭建中（2026-12-02 起）。

## 本仓放什么

本仓只放**通用层**：换一个人、换一个项目仍成立的内容。个人层与项目层放在私有仓库，不进本仓。分层办法见 [`docs/规格/分层规格.md`](docs/规格/分层规格.md)。

| 路径 | 内容 |
|---|---|
| `docs/设计/` | SAI 框架设计 |
| `docs/规格/` | 各类规格：分层、文档格式；之后加题库、诉求清单、事实登记表、席位卡、对策 |
| `global/rules/` | 通用宪章、通用对策、席位卡模板 |
| `global/skills/` | 封装后的通用技能 |
| `global/engine/` | 全部代码：钩子、适配器、闸门、自检、eval runner、公私分流检查 |
| `install/` | 安装脚本与钩子登记 |
| `.githooks/` | 本仓提交钩子 |

## 提交前

```sh
git config core.hooksPath .githooks
```

`pre-commit` 调 `global/engine/privacy/check.py --mode public`，需要本机有私有仓库（默认 `~/SAI-private`，可用环境变量 `SAI_PRIVATE` 指定）提供禁入词表；没有时拦提交。

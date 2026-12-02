<!-- 生成物：由 docs/设计/仓库说明.html 导出，勿手改。改源 HTML 后运行 python3 -I global/engine/docs/export_md.py -->

# SAI — SLG AI Infra

手游 SLG 开发用的 AI 席位台：席位、规则、钩子、闸门、技能、eval 框架。状态：搭建中（2026-12-02 起）。

## 本仓放什么

本仓只放**通用层**：换一个人、换一个项目仍成立的内容。个人层与项目层放在私有仓，不进本仓。

| 路径 | 内容 |
|---|---|
| `docs/` | 设计与规格，源文件是 HTML 方案页 |
| `global/` | 通用规则、通用技能、SAI 引擎代码 |
| `install/` | 安装脚本与钩子登记 |
| `.githooks/` | 提交钩子 |

细则：[分层规格](docs/规格/仓库与文档/分层规格.md)、[文档格式规格](docs/规格/仓库与文档/文档格式规格.md)。

## 文档怎么改

文档的源文件是 HTML；仓库里的 md（包括本文件）都是从 HTML 导出的生成物，不手改。改 HTML 后运行：

```
python3 -I global/engine/docs/export_md.py
```

## 中台

只读浏览两仓的 HTML 方案页，只绑本机。常驻（macOS launchd，开机自启、退出自动拉起）：

```
install/hub.sh            # 安装或更新并启动，缺省端口 3700（SAI_HUB_PORT 可改）
install/hub.sh uninstall  # 停止并删除
```

## 提交前

```
git config core.hooksPath .githooks
```

pre-commit 做两项检查：公私分流（需要本机有私有仓提供禁入词表，默认为与本仓同级的 `SAI-private`，可用环境变量 `SAI_PRIVATE` 指定），以及 md 导出校验。

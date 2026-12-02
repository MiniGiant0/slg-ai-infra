"""方案页主题内联：把 theme.css / theme.js（唯一源）写进页面的 <style data-theme> / <script data-theme>。
用法：python3 -I global/engine/docs/theme.py 页面.html ...   （写入）
      python3 -I global/engine/docs/theme.py --check --repo <仓库>  （核对已接入主题的页面与源一致；带状态的步骤列表须用 class="steps"）
未接入主题的页面（没有 data-theme 标记）不处理。规格：宪章《方案页》。
"""
import argparse, os, re, sys
from pathlib import Path
HERE = Path(__file__).resolve().parent
CSS = (HERE / "theme.css").read_text(encoding="utf-8")
JS = (HERE / "theme.js").read_text(encoding="utf-8")
STYLE = re.compile(r"<style[^>]*>.*?</style>", re.S)
SCRIPT_T = re.compile(r"<script data-theme>.*?</script>\n?", re.S)
SCRIPT_ANY = re.compile(r"<script>.*?</script>\n?", re.S)
# 宪章《方案页》F4：带状态的步骤列表须用主题步骤样式（<ol class="steps">）
PLAIN_OL = re.compile(r'<ol(?![^>]*class="steps")[^>]*>(.*?)</ol>', re.S)
STATUS = re.compile(r"<strong>(完成|进行中|待开始|暂停)")


def themed(s: str) -> str:
    s = STYLE.sub(lambda m: "<style data-theme>\n" + CSS + "</style>", s, count=1)
    s = SCRIPT_T.sub("", s)
    s = SCRIPT_ANY.sub("", s)  # 页内自写脚本由主题脚本取代
    return s.replace("</body>", "<script data-theme>\n" + JS + "</script>\n</body>", 1)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("files", nargs="*")
    ap.add_argument("--check", action="store_true")
    ap.add_argument("--repo", default=".")
    a = ap.parse_args()
    if a.check:
        bad = []
        for dp, dn, fn in os.walk(a.repo):
            dn[:] = [d for d in dn if not d.startswith(".")]
            for f in fn:
                if f.endswith(".html"):
                    p = Path(dp) / f; s = p.read_text(encoding="utf-8")
                    if "data-theme" in s and themed(s) != s:
                        bad.append(f"{p}：主题与源不一致（运行 theme.py 重写）")
                    if any(STATUS.search(m.group(1)) for m in PLAIN_OL.finditer(s)):
                        bad.append(f"{p}：带状态的步骤列表未用 <ol class=\"steps\">（F4）")
        if bad:
            print("主题检查不过：\n  " + "\n  ".join(bad), file=sys.stderr); sys.exit(1)
        return
    for f in a.files:
        p = Path(f); p.write_text(themed(p.read_text(encoding="utf-8")), encoding="utf-8"); print("主题", f)


if __name__ == "__main__":
    main()

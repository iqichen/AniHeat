// 台词字体：读 data/quotes.json 里全部台词用字，从完整霞鹜臻楷（scripts/fonts/LXGWZhenKaiGB-Regular.ttf）裁出
// cache/fonts/ZhenKai-quotes.woff2。需要 fonttools + brotli（pip install fonttools brotli）。
// 没装时只警告、保留现有字体文件，不挡构建。
import { execFileSync } from "node:child_process";
import { python, root } from "./pyenv.mjs";
const py = `
import json, sys, os
try:
    from fontTools import subset
except ImportError:
    print("WARN 没装 fonttools，跳过裁字体（pip install fonttools brotli）"); sys.exit(0)
with open("data/quotes.json", encoding="utf-8-sig") as f:
    rows = json.load(f)
chars = set("".join(row.get(k) or "" for row in rows for k in ("text", "char", "work", "lines")))
chars |= set(chr(c) for c in range(0x20, 0x7f))           # ASCII
chars |= set("，。！？、；：…—～·「」『』“”‘’（）《》【】")   # 常用中文标点
text = "".join(sorted(chars))
src = "frontend/scripts/fonts/LXGWZhenKaiGB-Regular.ttf"
out = "cache/fonts/ZhenKai-quotes.woff2"
os.makedirs(os.path.dirname(out), exist_ok=True)
opts = subset.Options(); opts.flavor = "woff2"; opts.layout_features = ["*"]; opts.name_IDs = ["*"]
font = subset.load_font(src, opts); s = subset.Subsetter(opts); s.populate(text=text); s.subset(font)
subset.save_font(font, out + ".tmp", opts); os.replace(out + ".tmp", out)
print(f"台词字体已裁：{len(rows)} 句，{len(chars)} 字，{os.path.getsize(out)//1024} KB")
`;
try {
  process.stdout.write(execFileSync(python(), ["-c", py], { cwd: root, encoding: "utf8" }));
} catch (e) {
  console.error(e.stdout || "", e.stderr || e.message);
  process.exit(1);
}

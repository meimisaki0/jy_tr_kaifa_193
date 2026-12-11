import strategies as st
import config

names = {
    "513100": "纳指", "513880": "日2", "513310": "韩半", "513290": "纳生",
    "515980": "人", "159770": "机", "512480": "半",
    "160723": "wti", "513350": "xop", "931248": "中油",
    "518880": "xau", "517520": "金股", "161226": "xag",
    "501225": "费半", "588000": "科50",
}


def show(label, w):
    parts = []
    for code, weight in w.items():
        if weight > 1e-9:
            parts.append(f"{code} {names.get(code, code)} {weight*100:.2f}%")
    return f"{label}: " + "；".join(parts) if parts else f"{label}: 空"


panel = st.load_panel()
results = st.run_all()
base = results["策略4_50选技术补"]
dates = base["dates"]
target = dates[-1]

print("panel start/end:", dates[0].date(), target.date(), "days:", len(dates))
print()
for label, r in results.items():
    if not r["dates"]:
        continue
    i = r["dates"].index(target)
    t = r["trades"][i] if i < len(r["trades"]) else None
    old = t[0] if t else {}
    new = t[1] if t else {}
    print(show(label + " 期末", old))
    print(show(label + " 次日", new))
    print()

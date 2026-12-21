"""FPL assistant v1 - يسحب بياناتك من الفانتزي الرسمي ويطلع توصيات في data.json
تشغيل:  python analyze.py            (يحتاج Python 3.9+ بدون مكتبات إضافية)
"""
import json, os, sys, urllib.request, datetime

TEAM_ID = int(os.environ.get("FPL_TEAM_ID", "10117108"))
BASE = "https://fantasy.premierleague.com/api/"
MOCK = os.environ.get("FPL_MOCK")  # مجلد بيانات تجريبية للاختبار بدون إنترنت
HORIZON = 3  # عدد الجولات القادمة اللي نحللها
POS = {1: "GK", 2: "DEF", 3: "MID", 4: "FWD"}


def get(path):
    if MOCK:
        with open(os.path.join(MOCK, path.strip("/").replace("/", "_") + ".json")) as f:
            return json.load(f)
    req = urllib.request.Request(BASE + path, headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.load(r)


def fnum(x, default=0.0):
    try:
        return float(x)
    except (TypeError, ValueError):
        return default


def upcoming_fixtures(fixtures, start_gw, team_id):
    """يرجع قائمة (gw, difficulty, is_home) للجولات القادمة لفريق معيّن."""
    out = []
    for fx in fixtures:
        gw = fx.get("event")
        if gw is None or gw < start_gw or gw >= start_gw + HORIZON:
            continue
        if fx["team_h"] == team_id:
            out.append((gw, fx["team_h_difficulty"], True))
        elif fx["team_a"] == team_id:
            out.append((gw, fx["team_a_difficulty"], False))
    return sorted(out)


def score_player(p, team_fixtures):
    """نقاط متوقعة مبسطة للجولات القادمة + أسباب مقروءة."""
    reasons = []
    ppg = fnum(p["points_per_game"])
    form = fnum(p["form"])
    ep = fnum(p.get("ep_next"))
    base = 0.4 * ep + 0.3 * form + 0.3 * ppg  # دمج توقع الفانتزي والمستوى الحالي

    # الاحتمال أنه يلعب
    chance = p.get("chance_of_playing_next_round")
    avail = 1.0 if chance is None else chance / 100.0
    if p["status"] in ("i", "s", "u"):  # مصاب / موقوف / غير متاح
        avail = 0.0
    if avail < 1:
        reasons.append(f"احتمال المشاركة {int(avail*100)}%")
    if p.get("news"):
        reasons.append("خبر: " + p["news"][:80])

    # ثبات الدقائق
    played = max(p["minutes"], 1)
    mins_factor = min(1.0, played / 600)  # عينة صغيرة = ثقة أقل
    base *= 0.6 + 0.4 * mins_factor

    # صعوبة المباريات (٢ سهل .. ٥ صعب)
    if team_fixtures:
        mult = sum({1: 1.25, 2: 1.15, 3: 1.0, 4: 0.85, 5: 0.7}.get(d, 1.0) for _, d, _ in team_fixtures)
        mult /= len(team_fixtures)
        avg_diff = sum(d for _, d, _ in team_fixtures) / len(team_fixtures)
        reasons.append(f"صعوبة المباريات القادمة {avg_diff:.1f}/5")
    else:
        mult = 0.0  # ما عنده مباراة (Blank)
        reasons.append("بدون مباراة في الجولات القادمة")
    n_games = len(team_fixtures)

    # الكرات الثابتة والجزاءات
    bonus = 0.0
    if p.get("penalties_order") == 1:
        bonus += 0.6
        reasons.append("ينفذ الجزاءات")
    if p.get("corners_and_indirect_freekicks_order") == 1:
        bonus += 0.3
        reasons.append("ينفذ الركنيات")
    if p.get("direct_freekicks_order") == 1:
        bonus += 0.2
        reasons.append("ينفذ المخالفات المباشرة")

    # خطر الإيقاف بالبطاقات (تقدير تقريبي)
    if p["yellow_cards"] >= 4:
        reasons.append(f"{p['yellow_cards']} بطاقات صفراء - خطر إيقاف")
        base *= 0.95

    per_game = (base + bonus) * mult
    total = per_game * n_games * avail
    return round(total, 2), reasons


def main():
    boot = get("bootstrap-static/")
    fixtures = get("fixtures/")
    teams = {t["id"]: t for t in boot["teams"]}
    players = {p["id"]: p for p in boot["elements"]}

    next_ev = next((e for e in boot["events"] if e.get("is_next")), None)
    cur_ev = next((e for e in boot["events"] if e.get("is_current")), None)
    next_gw = next_ev["id"] if next_ev else cur_ev["id"] + 1
    last_gw = cur_ev["id"] if cur_ev else next_gw - 1

    entry = get(f"entry/{TEAM_ID}/")
    picks = get(f"entry/{TEAM_ID}/event/{last_gw}/picks/")
    bank = picks["entry_history"]["bank"] / 10
    squad_ids = [x["element"] for x in picks["picks"]]

    # حساب كل لاعب في الدوري
    scored = {}
    for pid, p in players.items():
        tf = upcoming_fixtures(fixtures, next_gw, p["team"])
        s, reasons = score_player(p, tf)
        scored[pid] = {
            "id": pid, "name": p["web_name"], "team": teams[p["team"]]["short_name"],
            "pos": POS[p["element_type"]], "price": p["now_cost"] / 10,
            "own": fnum(p["selected_by_percent"]), "score": s, "reasons": reasons,
            "games": len(tf),
        }

    squad = [scored[i] for i in squad_ids]
    for s, pk in zip(squad, picks["picks"]):
        s["is_captain"] = pk["is_captain"]
        s["is_vice"] = pk["is_vice_captain"]
        s["starter"] = pk["position"] <= 11

    # أفضل كابتن من التشكيلة
    ranked = sorted([s for s in squad if s["starter"]], key=lambda x: -x["score"])
    captain, vice = ranked[0], ranked[1]

    # اقتراحات التبديل: نبدل أضعف لاعب بأفضل بديل في نفس المركز ضمن الميزانية
    squad_set = set(squad_ids)
    team_count = {}
    for s in squad:
        team_count[s["team"]] = team_count.get(s["team"], 0) + 1
    suggestions = []
    for out in sorted(squad, key=lambda x: x["score"]):
        budget = out["price"] + bank  # تقريب: نستخدم السعر الحالي بدل سعر البيع الفعلي
        cands = [c for c in scored.values()
                 if c["pos"] == out["pos"] and c["id"] not in squad_set
                 and c["price"] <= budget
                 and (team_count.get(c["team"], 0) < 3 or c["team"] == out["team"])]
        if not cands:
            continue
        best = max(cands, key=lambda c: c["score"])
        gain = round(best["score"] - out["score"], 2)
        if gain > 0:
            suggestions.append({"out": out["name"], "in": best["name"], "pos": out["pos"],
                                "price_in": best["price"], "gain": gain,
                                "why": best["reasons"][:3]})
    suggestions.sort(key=lambda x: -x["gain"])

    free_transfers_note = "عدد التحويلات المجانية غير محسوب في v1 - تأكد منه في التطبيق"
    result = {
        "updated": datetime.datetime.now(datetime.timezone.utc).isoformat(),
        "team": entry["name"], "next_gw": next_gw, "bank": bank,
        "overall_points": entry.get("summary_overall_points"),
        "overall_rank": entry.get("summary_overall_rank"),
        "captain": {"name": captain["name"], "score": captain["score"], "why": captain["reasons"][:3]},
        "vice": {"name": vice["name"], "score": vice["score"]},
        "squad": sorted(squad, key=lambda x: (not x["starter"], -x["score"])),
        "suggestions": suggestions[:5],
        "top_by_position": {pos: sorted([c for c in scored.values() if c["pos"] == pos],
                                        key=lambda c: -c["score"])[:5] for pos in POS.values()},
        "notes": [free_transfers_note,
                  "النموذج v1 مبسط: الفانتزي ep_next + المستوى + صعوبة المباريات + الكرات الثابتة. لا يقرأ الأخبار بعد."],
    }
    with open("data.json", "w", encoding="utf-8") as f:
        json.dump(result, f, ensure_ascii=False, indent=2)

    # سجل التوقعات لنقارنها لاحقًا بالنتائج الفعلية (أساس التعلم من الأخطاء)
    hist_path = "predictions.json"
    hist = json.load(open(hist_path, encoding="utf-8")) if os.path.exists(hist_path) else {}
    hist[str(next_gw)] = {s["name"]: s["score"] for s in squad}
    hist[str(next_gw)]["_captain"] = captain["name"]
    with open(hist_path, "w", encoding="utf-8") as f:
        json.dump(hist, f, ensure_ascii=False, indent=2)
    print(f"تم. الجولة {next_gw} | الكابتن المقترح: {captain['name']}")


if __name__ == "__main__":
    try:
        main()
    except Exception as e:
        print("فشل:", repr(e), file=sys.stderr)
        sys.exit(1)

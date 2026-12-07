"""메타 광고 성과 → data/ad_perf.json (레퍼런스함 🎬 제작완료 카드의 성과 연동용)

입력 두 가지 중 하나:
  1) Meta Ads MCP 응답 저장본 (Claude가 가져옴, 기본)
       python scripts/ad_perf_build.py --lifetime .local/meta_lifetime.json --recent .local/meta_recent.json --push
     - lifetime = level=ad, date_preset=maximum, amount_spent>0
       fields: id,name,campaign_name,adset_name,effective_status,created_time,amount_spent,
               impressions,link_click,ctr,omni_purchase,omni_purchase_values
     - recent   = 같은 조건, date_preset=last_14d (id,name,amount_spent,impressions,link_click,omni_purchase,omni_purchase_values)
  2) 메타 토큰이 생기면 직접 호출 (스케줄 자동화용)
       set META_ACCESS_TOKEN=...  →  python scripts/ad_perf_build.py --graph --push

저장소가 공개라서 숫자는 AES-GCM으로 암호화해서 올린다.
키는 references.json 의 vault.adk (없으면 만들어서 넣음) — 로그인한 앱만 풀어서 보여줌.
"""
import argparse, base64, json, os, secrets, subprocess, sys, urllib.parse, urllib.request
from datetime import datetime, timezone
from pathlib import Path

from cryptography.hazmat.primitives.ciphers.aead import AESGCM

ROOT = Path(__file__).resolve().parent.parent
REFS = ROOT / "data" / "references.json"
OUT = ROOT / "data" / "ad_perf.json"
ACCOUNT = "706112365442772"
RECENT_DAYS = 14
BREAKEVEN_CPA = 29000  # 손익분기 CPA(원) — 바뀌면 여기만 고치기


def git(*a, check=True):
    return subprocess.run(["git", *a], cwd=ROOT, check=check, capture_output=True, text=True, encoding="utf-8")


def num(v):
    if v is None or v == "":
        return 0.0
    if isinstance(v, dict):
        v = v.get("value")
    try:
        return float(str(v).replace("%", "").replace(",", ""))
    except ValueError:
        return 0.0


def load_mcp(path):
    """MCP 저장본: {"ad_entities": "<json 문자열>"} 또는 리스트 그대로 둘 다 허용."""
    d = json.loads(Path(path).read_text(encoding="utf-8"))
    e = d.get("ad_entities", d) if isinstance(d, dict) else d
    if isinstance(e, str):
        e = json.loads(e)
    if not isinstance(e, list):
        sys.exit(f"알 수 없는 형식: {path}")
    return e


def metrics(r):
    return {
        "spend": round(num(r.get("amount_spent"))),
        "imp": int(num(r.get("impressions"))),
        "clicks": int(num(r.get("link_click"))),
        "purch": int(num(r.get("omni_purchase"))),
        "rev": round(num(r.get("omni_purchase_values"))),
    }


# ---------- 2) Graph API 직접 (토큰 있을 때) ----------
def graph_get(path, params, token):
    params = dict(params, access_token=token)
    out, url = [], f"https://graph.facebook.com/v21.0/{path}?" + urllib.parse.urlencode(params)
    while url:
        with urllib.request.urlopen(url, timeout=60) as r:
            j = json.load(r)
        out += j.get("data", [])
        url = (j.get("paging") or {}).get("next")
    return out


def graph_rows(token, preset):
    rows = graph_get(f"act_{ACCOUNT}/insights", {
        "level": "ad", "date_preset": preset, "limit": 500,
        "fields": "ad_id,ad_name,campaign_name,adset_name,spend,impressions,inline_link_clicks,actions,action_values",
    }, token)
    res = []
    for r in rows:
        act = {a["action_type"]: a["value"] for a in r.get("actions", [])}
        val = {a["action_type"]: a["value"] for a in r.get("action_values", [])}
        res.append({"id": r["ad_id"], "name": r.get("ad_name", ""), "campaign_name": r.get("campaign_name", ""),
                    "adset_name": r.get("adset_name", ""), "amount_spent": r.get("spend"),
                    "impressions": r.get("impressions"), "link_click": r.get("inline_link_clicks"),
                    "omni_purchase": act.get("omni_purchase"), "omni_purchase_values": val.get("omni_purchase")})
    return [r for r in res if num(r["amount_spent"]) > 0]


def graph_status(token):
    ads = graph_get(f"act_{ACCOUNT}/ads", {"fields": "id,effective_status,created_time", "limit": 500}, token)
    return {a["id"]: a for a in ads}


# ---------- 키 ----------
def get_key():
    d = json.loads(REFS.read_text(encoding="utf-8"))
    vault = d.setdefault("vault", {})
    if vault.get("adk"):
        return base64.b64decode(vault["adk"][::-1]), False
    key = secrets.token_bytes(32)
    vault["adk"] = base64.b64encode(key).decode()[::-1]  # 앱 vault.gh 와 같은 방식(뒤집은 base64)
    REFS.write_text(json.dumps(d, ensure_ascii=False, indent=2), encoding="utf-8")
    return key, True


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--lifetime")
    ap.add_argument("--recent")
    ap.add_argument("--graph", action="store_true", help="META_ACCESS_TOKEN 으로 직접 호출")
    ap.add_argument("--push", action="store_true")
    a = ap.parse_args()

    if a.push:
        git("pull", "--rebase", "-q")

    if a.graph:
        token = os.environ.get("META_ACCESS_TOKEN")
        if not token:
            sys.exit("META_ACCESS_TOKEN 환경변수가 없어요 — MCP 저장본(--lifetime/--recent)으로 실행하세요")
        life, recent, st = graph_rows(token, "maximum"), graph_rows(token, f"last_{RECENT_DAYS}d"), graph_status(token)
        for r in life:
            s = st.get(r["id"], {})
            r["effective_status"], r["created_time"] = s.get("effective_status", ""), s.get("created_time", "")
    else:
        if not a.lifetime:
            sys.exit("--lifetime 파일을 주거나 --graph 를 쓰세요")
        life = load_mcp(a.lifetime)
        recent = load_mcp(a.recent) if a.recent else []

    rec = {r["id"]: metrics(r) for r in recent}
    ads = []
    for r in life:
        ads.append({
            "id": str(r["id"]), "name": r.get("name", ""), "campaign": r.get("campaign_name", ""),
            "adset": r.get("adset_name", ""), "status": r.get("effective_status", ""),
            "created": (r.get("created_time") or "")[:10],
            "life": metrics(r), "recent": rec.get(str(r["id"]), {"spend": 0, "imp": 0, "clicks": 0, "purch": 0, "rev": 0}),
        })
    ads.sort(key=lambda x: -x["life"]["spend"])
    payload = {"generatedAt": datetime.now(timezone.utc).isoformat(timespec="seconds"),
               "account": ACCOUNT, "currency": "KRW", "recentDays": RECENT_DAYS,
               "breakevenCpa": BREAKEVEN_CPA, "source": "graph" if a.graph else "mcp", "ads": ads}

    key, new_key = get_key()
    iv = secrets.token_bytes(12)
    ct = AESGCM(key).encrypt(iv, json.dumps(payload, ensure_ascii=False).encode("utf-8"), None)
    OUT.write_text(json.dumps({"v": 1, "enc": "aes-gcm", "generatedAt": payload["generatedAt"],
                               "iv": base64.b64encode(iv).decode(), "data": base64.b64encode(ct).decode()}), encoding="utf-8")

    tot = {k: sum(x["life"][k] for x in ads) for k in ("spend", "purch", "rev")}
    print(f"광고 {len(ads)}개 · 누적 지출 {tot['spend']:,}원 · 구매 {tot['purch']} · 매출 {tot['rev']:,}원"
          + (" · 새 암호키 생성" if new_key else ""))

    if a.push:
        files = ["data/ad_perf.json"] + (["data/references.json"] if new_key else [])
        git("add", *files)
        if git("diff", "--cached", "--quiet", check=False).returncode == 0:
            print("변경 없음"); return
        git("commit", "-q", "-m", f"refbox: ad perf {len(ads)}개")
        for _ in range(3):
            if git("push", "-q", check=False).returncode == 0:
                print("push 완료"); return
            git("pull", "--rebase", "-q")
        sys.exit("push 실패")


if __name__ == "__main__":
    main()

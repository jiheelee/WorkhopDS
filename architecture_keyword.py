import re
from pathlib import Path
from collections import Counter
import math
import pandas as pd
from kiwipiepy import Kiwi
from keybert import KeyBERT
from pathlib import Path


DISTRICTS = ["동구", "서구", "남구", "북구", "광산구"]

# 더 강한 패턴 제거
RE_ORD = re.compile(r"제\s*\d+\s*(?:호|회)")
RE_YEAR = re.compile(r"\d{3,4}\s*년")
RE_NUM = re.compile(r"\b\d+(?:[.,]\d+)?\b")
RE_PUNCT = re.compile(r"[^\w\s·]")
RE_MULTI = re.compile(r"\s+")

STOPWORDS = set([
    "광주", "광주광역시", "대한민국", "국가", "등록", "등록문화재", "국가등록문화재",
    "유형문화재", "문화재자료", "기념물", "명승", "사적", "지정", "승격",
    "조선시대", "일제강점기", "근대", "현대", "개관", "준공", "완공", "증축", "중건",
    "복원", "보수", "이전", "신축", "리모델링",
    "건물", "건축", "건축물", "시설", "공간", "장소", "지역", "현재", "당시",
    "규모", "구성", "가치", "특징", "활용", "사용", "부문"
])

def extract_district(addr: str):
    if not isinstance(addr, str):
        return None
    for d in DISTRICTS:
        if d in addr:
            return d
    return None

def clean_text(text: str) -> str:
    if not isinstance(text, str):
        return ""
    t = text.replace("5·18", "오월민주화")   # 의미 있는 예외는 살리기
    t = RE_ORD.sub(" ", t)
    t = RE_YEAR.sub(" ", t)
    t = RE_NUM.sub(" ", t)
    t = RE_PUNCT.sub(" ", t)
    t = RE_MULTI.sub(" ", t).strip()
    return t

# ✅ Kiwi로 "명사"만 추출해서 키워드 후보를 깔끔하게 만들기
kiwi = Kiwi()

def nouns_only(text: str):
    if not text:
        return []
    tokens = []
    for token, pos, _, _ in kiwi.analyze(text)[0][0]:
        # NNG: 일반명사, NNP: 고유명사
        if pos in ("NNG", "NNP"):
            if len(token) >= 2 and token not in STOPWORDS:
                tokens.append(token)
    return tokens

def log_odds_dirichlet(one: Counter, rest: Counter, alpha=0.01, topn=30, min_count=2):
    vocab = set(one.keys()) | set(rest.keys())
    n1, n0 = sum(one.values()), sum(rest.values())

    out = []
    V = len(vocab) if len(vocab) else 1
    for w in vocab:
        c1, c0 = one.get(w, 0), rest.get(w, 0)
        if c1 < min_count:
            continue
        p1 = (c1 + alpha) / (n1 + alpha * V)
        p0 = (c0 + alpha) / (n0 + alpha * V)
        score = math.log(p1 / (1 - p1 + 1e-12)) - math.log(p0 / (1 - p0 + 1e-12))
        out.append((w, score, c1, c0))
    out.sort(key=lambda x: x[1], reverse=True)
    return out[:topn]

def run_pipeline(csv_path: str, out_prefix="gwangju_ai", topn=30):
    csv_path = Path(csv_path)
    df = pd.read_csv(csv_path, encoding="utf-8")

    df["DIST"] = df["ADDR"].apply(extract_district)
    df = df[df["DIST"].isin(DISTRICTS)].copy()
    df["DC_CN"] = df["DC_CN"].fillna("").map(clean_text)

    print("[구별 레코드 수]")
    print(df["DIST"].value_counts().reindex(DISTRICTS).fillna(0).astype(int).to_string())

    # 구별 토큰 카운트(명사만)
    counters = {}
    for dist in DISTRICTS:
        sub = df[df["DIST"] == dist]
        toks = []
        for s in sub["DC_CN"].tolist():
            toks.extend(nouns_only(s))
        counters[dist] = Counter(toks)

    # ✅ 3단계: One-vs-Rest "차이" 키워드
    rows = []
    for dist in DISTRICTS:
        one = counters[dist]
        rest = Counter()
        for other in DISTRICTS:
            if other != dist:
                rest += counters[other]

        ranked = log_odds_dirichlet(one, rest, alpha=0.01, topn=topn, min_count=2)
        for r, (kw, score, c1, c0) in enumerate(ranked, 1):
            rows.append({
                "DIST": dist, "RANK": r, "KEYWORD": kw,
                "SCORE_LOG_ODDS": score,
                "COUNT_IN_DIST": c1, "COUNT_IN_OTHERS": c0
            })

    out = pd.DataFrame(rows).sort_values(["DIST", "RANK"])
    out_path = csv_path.parent / f"{out_prefix}_onevsrest_nouns.csv"
    out.to_csv(out_path, index=False, encoding="utf-8-sig")
    print(f"\n저장: {out_path}")

    # 콘솔 요약
    for dist in DISTRICTS:
        top10 = out[out["DIST"] == dist].head(10)["KEYWORD"].tolist()
        print(f"- {dist}: " + (", ".join(top10) if top10 else "(결과 없음)"))

    return out
def run_keybert_by_district(csv_path: str, out_prefix="ai_keywords", topn=30):
    df = pd.read_csv(csv_path, encoding="utf-8")
    df["DIST"] = df["ADDR"].apply(extract_district)
    df = df[df["DIST"].isin(DISTRICTS)].copy()
    df["DC_CN"] = df["DC_CN"].fillna("").map(clean_text)

    print("[구별 레코드 수]")
    print(df["DIST"].value_counts().reindex(DISTRICTS).fillna(0).astype(int).to_string())

    # 구별로 명사만 추출하여 빈도 계산
    district_nouns = {}
    for dist in DISTRICTS:
        sub = df[df["DIST"] == dist]
        nouns = []
        for s in sub["DC_CN"].tolist():
            nouns.extend(nouns_only(s))
        # 불용어, 한 글자 제외
        nouns = [n for n in nouns if len(n) > 1 and n not in STOPWORDS]
        district_nouns[dist] = nouns

    # 각 구별로 명사 빈도순 정렬
    rows = []
    for dist in DISTRICTS:
        counter = Counter(district_nouns[dist])
        for rank, (kw, cnt) in enumerate(counter.most_common(topn), 1):
            rows.append({"DIST": dist, "RANK": rank, "KEYWORD": kw, "COUNT": cnt})

    out = pd.DataFrame(rows).sort_values(["DIST", "RANK"])
    # SCRIPT_DIR/data 하위에 저장
    script_dir = Path(__file__).resolve().parent
    data_dir = script_dir / "output"
    data_dir.mkdir(exist_ok=True)
    out_path = data_dir / f"{out_prefix}_nouns_freq.csv"
    out.to_csv(out_path, index=False, encoding="utf-8-sig")
    print(f"\n저장: {out_path}")

    # 콘솔 요약
    for dist in DISTRICTS:
        sub = out[out["DIST"] == dist].head(10)
        if len(sub) == 0:
            print(f"- {dist}: (결과 없음)")
        else:
            print(f"- {dist}: " + ", ".join(sub["KEYWORD"].tolist()))

    return out

# ✅ 핵심: 실행 위치(cwd)와 상관없이 "이 .py 파일이 있는 폴더"를 기준으로 경로 잡기
SCRIPT_DIR = Path(__file__).resolve().parent

if __name__ == "__main__":
    csv_file = SCRIPT_DIR / "ARCHITECTURE_2025.csv"
    run_keybert_by_district(csv_file, out_prefix="gwangju_ai", topn=30)
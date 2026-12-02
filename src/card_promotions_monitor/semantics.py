"""Small, evidence-preserving value parsers shared by adapters and v2.

These parse a scoped offer, never infer a reward from an arbitrary percentage.
Offsets refer to the exact input text, so verification is reproducible offline.
"""
from __future__ import annotations

import re


def reward_claims(text: str) -> list[dict]:
    claims = []
    for clause in re.finditer(r"(?:[^\n。；;，,]|(?<=\d),(?=\d{3}(?:\D|$)))+", text):
        value = clause.group()
        if re.search(r"抽獎|抽出|抽中|有機會|機會獲得", value):
            continue
        for match in re.finditer(r"(?<![\d.])(\d{1,3}(?:\.\d+)?)\s*[%％]", value):
            percent = float(match.group(1))
            before, after = value[:match.start()], value[match.end():]
            if not 0 < percent <= 100:
                continue
            if any(word in value for word in ("折抵", "利率", "利息", "團費", "交通工具費", "手續費", "活儲", "存款")):
                continue
            if not (re.search(r"(?:回饋|刷卡金|現金|加碼|mo幣|mo點|全點|P幣|蝦幣|POINT|點數)", value, re.I)
                    or re.search(r"最高(?:再)?(?:享|達)?\s*$", before)):
                continue
            # A payment ratio, discount or redeemed points are not earned rewards.
            if re.match(r"\s*(?:以上|以下|折|抵|OFF)", after, re.I):
                continue
            claims.append({"kind": "percent", "value": percent,
                           "start": clause.start() + match.start(),
                           "end": clause.start() + match.end(), "quote": match.group(),
                           "context": value.strip()})
        patterns = (
            r"(?:享額外加碼新台幣|再加贈新台幣|最高享「)\s*([\d,]+)元(?:現金回饋|刷卡金)",
            r"(?:新戶|舊戶|附卡|上限|加贈|贈|送|回饋)\s*(?:為|新臺幣|NT\$)?\s*([\d,]+)\s*元刷卡金",
            r"(?:享|贈|送|回饋|加碼贈)\s*(?:一卡通綠點|環保綠點|紅利點數|寶雅會員點數|粉獅幣)\s*([\d,]+)\s*點",
            r"(?:贈|送|回饋|加碼贈)\s*([\d,]+)\s*(?:全點|P幣|蝦幣|mo幣)",
            r"(?:LINE POINTS|小樹點|玉山e point)\s*([\d,]+)\s*點",
            r"(?:回饋|獲得|加碼|享|送|贈)\s*(?:新臺幣|NT\$)?\s*([\d,]+)\s*(?:元)?刷卡金",
            r"(?:最高(?:可)?(?:再)?(?:享|贈|回饋)?|加贈|贈|送|享)\s*(?:賞利點|現金紅利點數|全聯福利點數)?\s*(?:NT\$|\$)?\s*([\d,]+)\s*(?:元|點|mo幣|(?=刷卡金))(?:刷卡金|現折|回饋|玉山)?",
            r"(?:回饋上限|刷卡金|現折)\s*(?:為|新臺幣|新台幣)?\s*(?:NT\$|\$)?\s*([\d,]+)(?![\d,.%％])\s*元?",
        )
        if any(word in value for word in ("保險", "保額", "旅平險", "利率", "循環利息")):
            continue
        for pattern in patterns:
            for match in re.finditer(pattern, value, re.I):
                amount = int(match.group(1).replace(",", ""))
                if amount > 0:
                    claims.append({"kind": "amount", "value": amount,
                                   "start": clause.start() + match.start(),
                                   "end": clause.start() + match.end(), "quote": match.group(),
                                   "context": value.strip()})
    for match in re.finditer(r"(?:贈|享)\s*\n\s*([\d,]+)\s*(?:元|點)", text):
        claims.append({"kind": "amount", "value": int(match.group(1).replace(",", "")),
                       "start": match.start(), "end": match.end(), "quote": match.group(), "context": match.group()})
    # A native column label followed by its bound cell is also literal
    # evidence. Neither thresholds nor quota counts match these labels.
    for kind,pattern in [('percent',r'(?m)^回饋率\s*\n([\d.]+)%'),('amount',r'(?m)^回饋上限\s*\n\(元\)\s*\n([\d,]+)(?![\d,])')]:
        for match in re.finditer(pattern,text):
            value=float(match.group(1)) if kind=='percent' else int(match.group(1).replace(',',''))
            if value>0 and (kind!='percent' or value<=100):
                claims.append({'kind':kind,'value':value,'start':match.start(1),'end':match.end(1),'quote':match.group(1),'context':match.group()})
    for match in re.finditer(r"交易方式\n刷卡金額\n刷卡金回饋\n[^\n]+\n[\d,]+元\n([\d,.]+)(%|元)\n登錄時間[^\n]+", text):
        claims.append({"kind": "percent" if match[2] == "%" else "amount",
                       "value": float(match[1].replace(",", "")), "start": match.start(1),
                       "end": match.end(2), "quote": match[1] + match[2], "context": match[0]})
    for match in re.finditer(r"(?:單筆|累積)[^\n。]{0,40}(?:滿|達)[^\n。]{1,24}\n([\d,]+)\s*(元刷卡金|點小樹點)", text):
        claims.append({"kind":"amount","value":int(match[1].replace(",","")),"start":match.start(1),
                       "end":match.end(),"quote":match[1]+match[2],"context":match[0]})
    for block, _, number, start in issuer_cash_tiers(text):
        claims.append({"kind":"amount", "value":int(number.replace(",", "")), "start":start,
                       "end":start + len(number), "quote":number, "context":block})
    unique = {(item["kind"], item["start"], item["end"]): item for item in claims}
    return list(unique.values())


def reward_values(text: str) -> tuple[float | None, int | None]:
    claims = reward_claims(text)
    return (
        max((item["value"] for item in claims if item["kind"] == "percent"), default=None),
        max((item["value"] for item in claims if item["kind"] == "amount" and reward_unit(item) == "TWD"), default=None),
    )


def reward_unit(claim: dict) -> str:
    if claim["kind"] == "percent":
        return "percent"
    text = claim["context"].replace("賴點卡", "")
    for unit, pattern in (("CNY", r"人民幣|RMB|CNY"), ("JPY", r"日圓|日元|JPY"), ("USD", r"美元|美金|USD|US\$"), ("HKD", r"港幣|港元|HKD")):
        if re.search(pattern, text, re.I):
            return unit
    return "points" if re.search(r"點|mo幣|mo點|蝦幣|P幣|POINT", text, re.I) else "TWD"

def issuer_cash_tiers(raw, bank_id=None):
    """Retain table headers, thresholds, rewards and quotas in one literal proof."""
    schemas = {
        "first": (r"回饋門檻\n回饋金額\n(?:20\d\d年)?每季名額", r"單筆分期滿[\d,]+元\n([\d,]+)元\n[\d,]+名"),
        "ubot": (r"活動門檻\n回饋刷卡金\n限量回饋名額", r"單筆分期滿[\d,]+元\n([\d,]+)元(?:\n[\d,]+份)?"),
        "megabank": (r"單月累積消費\n回饋刷卡金\n每月名額", r"NT\$[\d,]+\s*萬\nNT\$([\d,]+)\n[\d,]+\s*名"),
    }
    for issuer, (header, tier) in schemas.items():
        if bank_id is not None and bank_id != issuer:
            continue
        for block in re.finditer(header + "\n(?:" + tier + "(?:\n|$))+", raw):
            text = block.group().rstrip()
            for match in re.finditer(tier, text):
                yield text, match.group(), match[1], block.start() + match.start(1)

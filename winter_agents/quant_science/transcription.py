"""MathML structure -> bounded, causal mathematical hypotheses.

Original notation is never interpreted as a program. Unknown dimensions or forward variables are
left unresolved. Transfers use locally declared mappings and disclose any changed estimators.
"""
from __future__ import annotations

import re
from hashlib import sha256

_TRANSLATE=str.maketrans({"−":"-","–":"-","≡":"=","′":"'","·":"*","⋅":"*","×":"*",
                          "〈":"⟨","〉":"⟩","∣":"|","\u2062":"*","\u2061":""})


def _notation(node,depth=0):
    if depth>24 or len(node)>90:
        raise ValueError("公式過長。")
    tag=node.tag
    if tag in ("mi","mn","mo"):
        return (node.text or "").strip().translate(_TRANSLATE)[:20]
    if tag in ("annotation","mtext","mspace","mphantom","maligngroup"):
        return ""
    children=[_notation(n,depth+1) for n in node]
    if tag=="mfrac" and len(children)==2:
        return "("+children[0]+")/("+children[1]+")"
    if tag in ("msub","msup","munder","mover") and len(children)==2:
        return children[0]+("_" if tag in ("msub","munder") else "^")+"{"+children[1]+"}"
    if tag in ("munderover","msubsup") and len(children)==3:
        return children[0]+"_{"+children[1]+"}^{"+children[2]+"}"
    if tag=="msqrt":
        return "√("+"".join(children)+")"
    if tag=="mfenced":
        return node.get("open","(")[:1]+"".join(children)+node.get("close",")")[:1]
    return "".join(children)


def _transfer(rhs):
    """Translate a restricted scalar expression via a token scanner, without textual execution.

    This deliberately handles unfamiliar compositions too. Explicit mappings form new, testable
    market analogues. No unrecognised terms, derivatives or hidden fit parameters are filled in.
    """
    aliases={"r":"ret","R":"ret","rv":"rv","RV":"rv","σ":"ewma","v":"abs(ret)",
             "V":"volume","β":"beta","βm":"beta","MOM":"mom","ρ":"efficiency",
             "h":"hurst","H":"hurst","ILLIQ":"amihud","ε":"resid","λ":"hawkes"}
    # Time-dependence has to be an explicit current or past value. t+k cannot be translated.
    pattern=re.compile(r"([a-zA-Zβρσελ]+)(?:_\{t(?:-([1-9][0-9]?))?\}|\(t(?:-([1-9][0-9]?))?\))?|([()+*/-])|([0-9](?:\.[0-9]{1,5})?)")
    result=[]
    refs={}
    i=0
    rhs=rhs.replace("t^{' }","t").replace("t^{'}","t").replace("[","(").replace("]",")")
    while i<len(rhs):
        m=pattern.match(rhs,i)
        if m is None:
            return None
        i=m.end()
        k,lag1,lag2,symbol,const=m.groups()
        if k:
            if k not in aliases:
                return None
            key=aliases[k]
            lag=int(lag1 or lag2 or "0")
            refs[k]=key
            result.append(f"lag({key},{lag})" if lag else key)
        elif const:
            if i<len(rhs) and rhs[i].isdigit():
                return None
            result.append(const)
        else:
            result.append(symbol)
    if len(refs)<2 or len(result)>48:
        return None
    return "".join(result),refs


def jats(body):
    """Keep up to 24 checked equation transcriptions. TeX/images cannot trigger evaluation."""
    out=[]
    known=set()
    for i,block in enumerate(body.iter("disp-formula"),1):
        if i>100 or len(out)>=24:
            break
        node=block.find(".//math")
        if node is None or sum(1 for _ in node.iter())>450:
            continue
        try:
            text=_notation(node).rstrip(".,")
        except ValueError:
            continue
        if not 3<len(text)<=320 or "=" not in text:
            continue
        label=block.findtext("label","")
        label=label if re.fullmatch(r"[\d().a-z]{1,10}",label) else str(i)
        row=dict(label=label,math=text,source_hash=sha256(text.encode()).hexdigest(),
                 level="只定位",formula="",assumptions="",mapping={})
        lhs,rhs=text.split("=",1)
        simple=rhs.replace("t^{'}","t")
        # Multiple dependent equations must actually be present, in order.
        if re.fullmatch(r"\(?(?:\[|\()?R\(t\)-⟨R\(t\)⟩(?:\]|\))?\)?/\(?σ\)?",simple):
            known.add("standard")
            row.update(level="因果改寫",formula="z(ret,60)",mapping={"R":"ret"},
                       assumptions="原樣本均值與標準差改成只看過去 60 日。")
        elif simple=="|r(t)|" and "standard" in known:
            known.add("absolute")
            row.update(level="因果改寫",formula="abs(z(ret,60))",mapping={"r":"z(ret,60)"},
                       assumptions="沿用已識別的標準化收益，取絕對值。")
        elif ("absolute" in known and "∑" in simple and "(1)/(T)" in simple
              and "v(t-i+1)" in simple and "⟨v" in lhs):
            known.add("average")
            row.update(level="因果改寫",formula="avg(abs(z(ret,60)),5)",mapping={"T":"5"},
                       assumptions="平均窗口 T 暫定為 5 個交易日。")
        elif "average" in known and simple=="⟨v(t)⟩_{T_{1}}-⟨v(t)⟩_{T_{2}}":
            row.update(level="因果改寫",formula="avg(abs(z(ret,60)),5)-avg(abs(z(ret,60)),22)",
                       mapping={"T1":"5","T2":"22","v":"abs(z(ret,60))"},
                       assumptions="依前三式，局部標準化，短長窗為 5、22 日。須對照單窗，未復現原文實證。")
        elif (re.fullmatch(r"T_\{Y→X\}(?:\(k,l\))?",lhs) and simple.startswith("∑")
              and "log" in simple and simple.count("|")==2 and simple.count("p(")==3
              and re.search(r"x(?:\^\{\^\})?_\{t\+(?:1|δ)\}",simple)
              and simple.count("_{t}")>=5 and "y" in simple
              and not re.search(r"y(?:\^\{\^\})?_\{t\+",simple)):
            # Replace the original target's t+1 by *today* and shift both conditioning
            # variables back a day. No unobserved x is ever materialized as an input.
            row.update(level="因果改寫",formula="flow(peer,ret)",mapping={"Y":"peer","X":"ret"},
                       assumptions="辨識條件概率比。改用其餘股票與本股日方向，歷史各一階，80 個已完成轉移，"
                                   "取以 2 為底的對數。不沿用原文資料、分箱或未完成的下一日值。")
            known.add("te")
        elif "te" in known and simple=="(Y→X)/[(Y→X)+(X→Y)]":
            row.update(level="結構遷移",formula="flow(peer,ret)/(flow(peer,ret)+flow(ret,peer))",
                       mapping={"Y":"peer","X":"ret"},assumptions="雙向總量為零時保留缺值。只測相對流入，沒有因果結論。")
        elif any(e in simple for e in ("t+","t^+","t_{+}")) or "t+" in lhs:
            row.update(level="拒用",assumptions="含前瞻項，不能當作當下可見特徵。")
        else:
            mapped=_transfer(simple)
            if mapped:
                row.update(level="結構遷移",formula=mapped[0],mapping=mapped[1],
                           assumptions="只借用運算結構。代號對應為本機假設，單位及經濟含義須另驗。")
        out.append(row)
    return out


def checked(rows):
    from . import algebra, catalog
    out=[]
    for row in rows:
        row=row.copy()
        if row.get("formula"):
            try:
                card=algebra.describe(row["formula"],catalog.DEFS)
                row.update(formula=card["formula"],identity=card["identity"])
            except (TypeError,ValueError,ArithmeticError):
                row.update(level="拒用",formula="",assumptions="無法安全地轉成模型。")
        out.append(row)
    return out

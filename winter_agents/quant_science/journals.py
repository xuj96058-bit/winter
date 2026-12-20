"""Read public finance journal metadata, then use only open, licensed journal math.

No URL is taken from a response. The source can only identify a DOI or a PMC identifier.
Remote titles and abstracts are for local extraction; no network request accepts arbitrary text.
"""
from __future__ import annotations

from datetime import date
from hashlib import sha256
import json
import re
from urllib.parse import quote
import xml.etree.ElementTree as ET

DOI=re.compile(r"10\.[0-9]{4,9}/[a-zA-Z0-9_().:+;/\-]{1,150}")
PMC=re.compile(r"PMC[1-9][0-9]{3,8}")
PLOS=re.compile(r"10\.1371/journal\.pone\.[0-9]{7}")
LIMIT=3*1024*1024
API="https://www.ebi.ac.uk/europepmc/webservices/rest/"
# Coarse public research eras. The search interface cannot send an actual start date.
ERAS=("2009","2015","2019","2023","present")
TERMS={
    "trend":("momentum", "time series momentum trend following asset returns"),
    "regime":("entropy", "financial markets entropy structural changes"),
    "volatility":("volatility", "realized volatility finance"),
    "liquidity":("liquidity", "stock market liquidity trading costs price impact"),
    "reversion":("mean reversion", "equity pairs trading cointegration"),
    "learning":("prediction", "return prediction regularized regression quantitative finance"),
    "event":("shocks", "price jumps self exciting financial markets"),
    "exposure":("correlation", "equity covariance matrix portfolio shrinkage"),
}
ALTERNATIVES={
    "trend":("trend following","persistence","scaling"),
    "regime":("mutual information","Hurst exponent","structural change"),
    "volatility":("realized volatility","GARCH","financial time series"),
    "liquidity":("price impact","trading volume","transaction costs"),
    "reversion":("cointegration","correlation","reversal"),
    "learning":("forecasting","nonlinear","kernel"),
    "event":("Hawkes","jumps","crashes"),
    "exposure":("principal component","covariance","systemic risk"),
}


def branch(key):
    name,sep,num=key.partition("~")
    if sep and num not in ("1","2","3"):
        raise ValueError("未知檢索頁。")
    return name,int(num) if sep else 0


FLAG=re.compile(r"\bretract(?:ion|ed|s)?\b|\bcorrigendum\b|\berratum\b|\bcorrection\b|expression of concern|\bwithdrawn\b",re.I)
# Year-end is a conservative disclosure bound for seeds without a verified exact first-online date.
SOURCES=(
 ("10.1111/0022-1082.00163",1999,"Data-Snooping, Technical Trading Rule Performance, and the Bootstrap",
  "Journal of Finance","Sullivan, Timmermann & White",["mom","volume"],["robust"]),
 ("10.1111/0022-1082.00265",2000,"Foundations of Technical Analysis: Computational Algorithms, Statistical Inference, and Empirical Implementation",
  "Journal of Finance","Lo, Mamaysky & Wang",["mom","ret"],["kernel"]),
 ("10.1016/s1386-4181(01)00024-6",2002,"Illiquidity and stock returns: cross-section and time-series effects",
  "Journal of Financial Markets","Amihud",["amihud","volume","impact"],["rank"]),
 ("10.1016/s0047-259x(03)00096-4",2004,"A well-conditioned estimator for large-dimensional covariance matrices",
  "Journal of Multivariate Analysis","Ledoit & Wolf",["shrink","beta"],["normalize"]),
 ("10.1093/jjfinec/nbp001",2009,"A Simple Approximate Long-Memory Model of Realized Volatility",
  "Journal of Financial Econometrics","Corsi",["har","rv"],["smooth"]),
 ("10.1093/rfs/hhv059",2016,"… and the Cross-Section of Expected Returns",
  "Review of Financial Studies","Harvey, Liu & Zhu",["beta","resid"],["robust"]),
 ("10.1111/jofi.12513",2017,"Volatility-Managed Portfolios",
  "Journal of Finance","Moreira & Muir",["rv","ewma","mom"],["adapt"]),
 ("10.1093/rfs/hhaa009",2020,"Empirical Asset Pricing via Machine Learning",
  "Review of Financial Studies","Gu, Kelly & Xiu",["elastic","ridge"],["interaction"]),
)


def url(doi):
    if not DOI.fullmatch(doi) or ".." in doi or "//" in doi:
        raise ValueError("期刊 DOI 無效。")
    return "https://doi.org/"+quote(doi,safe="/-_.():")


def seeds():
    return [dict(id=i,title=t,date=f"{year}-12-31",source="DOI",journal=j,author=a,
                 concepts=c,operators=o,url=url(i),level="期刊書目",evidence={},pages=0)
            for i,year,t,j,a,c,o in SOURCES]


def key_for(role,start,latest=False):
    y=date.fromisoformat(start).year
    era="present" if latest else max((e for e in ERAS[:-1] if int(e)<y),default="2009")
    return role+"/"+era


def request(kind,key):
    if kind=="full" and PMC.fullmatch(key):
        return f"https://pmc-oa-opendata.s3.amazonaws.com/{key}.1/{key}.1.xml",None,LIMIT
    base,batch=branch(key)
    role,_,era=base.partition("/")
    if role not in TERMS or era not in ERAS:
        raise ValueError("只可使用公開的固定學術主題。")
    term,q=TERMS[role]
    if kind=="journal":
        filters="type:journal-article,has-abstract:true"
        if era!="present":
            filters+=",until-pub-date:"+era+"-12-31"
        params={"query.bibliographic":q,"filter":filters,"rows":8,
                "select":"DOI,title,abstract,container-title,published,published-print,published-online,author,update-to"}
        if batch:
            params["offset"]=8*batch
        return "https://api.crossref.org/works",params,320*1024
    if kind=="open":
        if batch:
            term=ALTERNATIVES[role][batch-1]
        query='TITLE_ABS:"stock market" AND TITLE_ABS:"'+term+'" AND OPEN_ACCESS:Y AND JOURNAL:"PLoS One"'
        if era!="present":
            query+=" AND FIRST_PDATE:[1990-01-01 TO "+era+"-12-31]"
        return API+"search",dict(query=query,format="json",pageSize=8,resultType="core"),320*1024
    raise ValueError("沒有這個期刊來源。")


def clean(text,n):
    text=re.sub(r"<[^>]{0,240}>"," ",str(text)[:n*3])
    return " ".join(re.sub(r"[\x00-\x1f<>]"," ",text).split())[:n]


def _date(obj):
    parts=obj["date-parts"][0]
    if not 1<=len(parts)<=3 or any(type(k) is not int for k in parts):
        raise ValueError("期刊日期缺失。")
    if len(parts)==1:
        return str(date(parts[0],12,31))
    if len(parts)==2:
        from calendar import monthrange
        return str(date(*parts,monthrange(*parts)[1]))
    return str(date(*parts))


def parse(kind,raw):
    data=json.loads(raw)
    items=data["message"]["items"] if kind=="journal" else data["resultList"]["result"]
    out=[]
    for item in items[:8]:
        try:
            if kind=="journal":
                doi=item["DOI"].lower()
                title=clean(item["title"][0],195)
                journal=clean(item["container-title"][0],125)
                abstract=clean(item.get("abstract",""),3500)
                released=max(_date(item[k]) for k in ("published","published-online","published-print") if k in item)
                author=clean((item.get("author") or [{}])[0].get("family",""),80)
                if item.get("update-to"):
                    continue
                detail=dict(source="Crossref")
            else:
                doi=item["doi"].lower()
                title=clean(item["title"],195)
                journal="PLOS ONE"
                abstract=clean(item.get("abstractText",""),3500)
                author=clean(item.get("authorString",""),125)
                released=str(date.fromisoformat(item["firstPublicationDate"]))
                if (not PMC.fullmatch(item["pmcid"]) or item["isOpenAccess"]!="Y"
                        or item.get("license") not in ("cc by","cc0") or not PLOS.fullmatch(doi)
                        or FLAG.search(str(item.get("pubTypeList",{}))) or item.get("commentCorrectionList")):
                    continue
                detail=dict(source="Europe PMC",pmcid=item["pmcid"],license=item["license"])
            if not title or not journal or not abstract or FLAG.search(title) or released>str(date.today()):
                continue
            out.append(dict(id=doi,url=url(doi),date=released,title=title,journal=journal,author=author,
                            abstract=abstract,**detail))
        except (KeyError,TypeError,ValueError,IndexError,OverflowError,AttributeError):
            continue
    return out


def full(raw):
    """JATS. No entity resolution, external resources, inline XSL or executable text."""
    if len(raw)>LIMIT or not raw or b"\0" in raw:
        raise ValueError("期刊檔案不合規格。")
    data=raw.decode("utf-8-sig")
    if re.search(r'<!ENTITY|<!DOCTYPE[^>]*\[',data,re.I):
        raise ValueError("不接受自訂 XML 宣告。")
    data=re.sub(r"<!DOCTYPE\s+article\s+(?:PUBLIC|SYSTEM)\s+[^<>\[\]]{1,512}>","",data,count=1)
    if "<!DOCTYPE" in data:
        raise ValueError("期刊格式未支援。")
    root=ET.fromstring(data)
    # Some newer JATS exports use NISO ALI in place of xlink:href. Read only the
    # article-level permissions, never a peer review or a reference's separate licence.
    permissions=root.find("./front/article-meta/permissions/license")
    ali=""
    if permissions is not None:
        ref=permissions.find("./{http://www.niso.org/schemas/ali/1.0/}license_ref")
        if (ref is not None and ref.get("specific-use")=="textmining"
                and ref.get("content-type")=="ccbylicense"):
            ali=(ref.text or "").strip()
    for i,n in enumerate(root.iter()):
        if i>80000:
            raise ValueError("期刊篇幅過長。")
        n.tag=n.tag.rsplit("}",1)[-1]
    if root.tag!="article" or root.get("article-type") not in ("research-article","review-article"):
        raise ValueError("只讀取正式研究與綜述。")
    meta=root.find("./front/article-meta")
    if meta is None or meta.find("title-group") is None:
        raise ValueError("缺少期刊元資料。")
    doi=(meta.findtext("./article-id[@pub-id-type='doi']") or "").strip().lower()
    licence=meta.find("./permissions/license")
    href="" if licence is None else licence.get("{http://www.w3.org/1999/xlink}href","")
    if ali and href and ali.split("://")[-1].rstrip("/")!=href.split("://")[-1].rstrip("/"):
        raise ValueError("期刊授權資訊不一致。")
    href=href or ali
    accepted=re.fullmatch(r"https?://creativecommons\.org/(licenses/by|publicdomain/zero)/(?:[1-4]\.0|2\.5)/?",href)
    if not PLOS.fullmatch(doi) or not accepted or FLAG.search(" ".join(meta.find("title-group").itertext())):
        raise ValueError("期刊身分或開放授權不符。")
    body=root.find("./body")
    if body is None:
        raise ValueError("沒有可讀取的正文。")
    sections=[]
    for sec in body.findall("./sec")[:24]:
        sections.append(clean(" ".join(sec.itertext())[:12000],6500))
    from . import transcription
    eqs=transcription.jats(body)
    return dict(id=doi,pages=sections,n=len(body.findall("./sec")),math=eqs,
                unit="節",licence_url=href,hash=sha256(raw).hexdigest())

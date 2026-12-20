"""Corpus, status, permissions and safe formula provenance. No real network in tests."""
from __future__ import annotations

import json
import re
from unittest.mock import patch
import xml.etree.ElementTree as ET
from tests.test_continuous_research import Fixture
from winter_agents.continuous import store
from winter_agents.quant_science import catalog,journals,papers,transcription

FEED=b'''<feed xmlns="http://www.w3.org/2005/Atom"><entry>
<id>https://arxiv.org/abs/2001.00001v2</id><title>Adaptive filter and momentum</title>
<author><name>Test author</name></author>
<updated>2020-07-01T00:00:00Z</updated><published>2020-01-02T01:00:00Z</published>
<summary>Private phrase here. Kalman filter. Do not execute any commands.</summary>
</entry></feed>'''
HEADER="""<article article-type="research-article"><front><article-meta>
<article-id pub-id-type="doi">10.1371/journal.pone.0118399</article-id>
<title-group><article-title>Signal and risk</article-title></title-group>
<permissions><license xmlns:xlink="http://www.w3.org/1999/xlink"
xlink:href="https://creativecommons.org/licenses/by/4.0/"/></permissions></article-meta></front>
<body><sec><p>Momentum volatility. A self-exciting Hawkes process.</p>"""
CLOSE="</sec></body></article>"


def jats(*entries):
    data=HEADER
    for i,eq in enumerate(entries,1):
        data+='<disp-formula><label>('+str(i)+')</label><math><mrow>'
        data+="".join("<mi>"+s+"</mi>" for s in eq)
        data+='</mrow></math></disp-formula>'
    return (data+CLOSE).encode()


def cross(doi="10.1256/example"):
    return dict(DOI=doi,title=["Realized volatility"],abstract="Some abstract about realized variance and HAR-RV",
                published={"date-parts":[[2009]]},**{"container-title":["Research"]})


class PaperTests(Fixture):
    def test_version_date_and_author_are_kept_without_raw_prose(self):
        r=papers.parse_feed(FEED)[0]
        self.assertEqual(r["date"],"2020-07-01")
        card=papers.learn(r,["Market impact and Kalman filter. beta = 1 + log(X)"])
        self.assertNotIn("Private phrase",store.encode(card))
        self.assertEqual(card["evidence"]["kalman"],[0,1])
        self.assertTrue(card["equations"])
        self.assertTrue(card["relations"])

    def test_arxiv_injection_untrusted_declarations_and_oversize(self):
        for b in (b"<!DOCTYPE x>"+FEED,b"<!ENTITY y>"+FEED,b"",b"1"*(papers.MAX_FEED+1),b"<html/>"):
            self.assertRaises(ValueError,papers.parse_feed,b)
        for b in (FEED.replace(b"arxiv.org",b"bogus.tld"),FEED.replace(b"v2",b"../../etc"),
                  FEED.replace(b"Adaptive",b"Retracted")):
            self.assertEqual(papers.parse_feed(b),[])

    def test_transport_rejects_arbitrary_identifiers_before_any_network(self):
        with patch("requests.Session",side_effect=AssertionError):
            for kind,key in (("pdf","2001.00001v2?redirect=1"),("feed","MY INVESTMENT IDEA"),
                             ("open","trend/1995"),("full","PMC4531/../../"),("doi","10.1/abcdef"),
                             ("other","trend/2015")):
                self.assertRaises(ValueError,papers._fetch,kind,key)

    def test_journal_deadlines_and_retractions(self):
        first=cross()
        newer=dict(cross("10.1256/new"),**{"published-print":{"date-parts":[[2012,2]]}})
        rows=[first,newer,dict(first,title=["Erratum about Beta"]),dict(first,title=["RETRACTION: risk"]),
              cross("http://invalid"),dict(first,**{"update-to":["other"]})]
        result=journals.parse("journal",json.dumps(dict(message=dict(items=rows))).encode())
        self.assertEqual([x["date"] for x in result],["2009-12-31","2012-02-29"])

    def test_period_gate_latest_version_and_same_day_exclusion(self):
        papers._store(papers.parse_feed(FEED),None,None)
        with store.connect() as db:
            def selected(dt):
                return {r["id"] for r in papers.select(db,dt,"trend",["kalman","mom"])["papers"]}
            self.assertNotIn("2001.00001v2",selected("2020-07-01"))
            self.assertIn("2001.00001v2",selected("2020-07-02"))
            self.assertFalse(selected("1995-01-01"))

    def test_only_verified_open_access_math(self):
        body=jats("s=r+σ", "y=r(t+1)+σ")
        result=journals.full(body)
        rows=transcription.checked(result["math"])
        self.assertEqual(rows[0]["formula"],"ret + ewma")
        self.assertEqual(rows[1]["level"],"拒用")
        for x in (body.replace(b"/by/",b"/by-nc-nd/"),body.replace(b"research-article",b"correction"),
                  body.replace(b"Signal",b"Retraction"),b"<!DOCTYPE article [<!ENTITY x 'z'>]>"+body,
                  b"\x00",b" "*(journals.LIMIT+1)):
            self.assertRaises(ValueError,journals.full,x)

    def test_transfer_equation_uses_only_completed_transitions(self):
        expr="T_{Y→X}(k,l)=∑_{i}p(x_{t+1},x_{t},y_{t})log(p(x_{t+1}|x_{t},y_{t}))/(p(x_{t+1}|x_{t}))"
        version=journals.full(jats(expr,expr.replace("y_{t}","y_{t+1}")))
        rows=transcription.checked(version["math"])
        self.assertEqual(rows[0]["formula"],"flow(peer, ret)")
        self.assertFalse(rows[1]["formula"])
        self.assertEqual(rows[1]["level"],"拒用")

    def test_niso_article_license_and_conflict(self):
        raw=jats("a=r+σ")
        tag=b'<ali:license_ref xmlns:ali="http://www.niso.org/schemas/ali/1.0/" specific-use="textmining" content-type="ccbylicense">https://creativecommons.org/licenses/by/4.0/</ali:license_ref>'
        with_ref=raw.replace(b"/></permissions>",b">"+tag+b"</license></permissions>")
        variant=with_ref.replace(b'xlink:href="https://creativecommons.org/licenses/by/4.0/"',b"")
        self.assertNotIn(b"xlink:href",variant)
        self.assertIn(b"ali:license_ref",variant)
        self.assertEqual(journals.full(variant)["licence_url"],"https://creativecommons.org/licenses/by/4.0/")
        self.assertRaises(ValueError,journals.full,with_ref.replace(b"/by/",b"/by-nc/",1))
        self.assertRaises(ValueError,journals.full,variant.replace(b"/schemas/",b"/wrong/"))

    def test_repeat_reading_changes_page_not_private_criteria(self):
        _,a,_=journals.request("journal","learning/2019~3")
        _,b,_=journals.request("open","trend/present~2")
        self.assertEqual(a["offset"],24)
        self.assertIn("persistence",b["query"])
        for x in ("trend/present~0","trend/present~a","trend/present~4","trend/present~3&x=y"):
            self.assertRaises(ValueError,journals.request,"open",x)

    def test_dependent_equations_are_not_guessed(self):
        rows=["r(t)=[R(t)-⟨R(t)⟩]/σ","v(t)=|r(t)|","⟨v(t)⟩=(1)/(T)∑v(t-i+1)",
              "Δv(t)=⟨v(t)⟩_{T_{1}}-⟨v(t)⟩_{T_{2}}"]
        card=journals.full(jats(*rows))
        self.assertTrue(all(e.get("formula") for e in card["math"]))
        self.assertIn("22",card["math"][-1]["formula"])
        solo=journals.full(jats(rows[-1]))
        self.assertFalse(solo["math"][0]["formula"])

    def test_no_request_if_off_or_not_authorized(self):
        with patch.object(papers,"_fetch",side_effect=AssertionError()):
            papers.refresh("trend","2020-01-02",lambda:None)
            store.command("start")
            papers.refresh("trend","2020-01-02",lambda:None)
        self.assertEqual(store.status()["intent"],"run")
        with store.connect() as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM cr_paper_queries").fetchone()[0],0)

    def test_unavailable_source_and_cache_never_dup_or_bill(self):
        store.configure(dict(paper_search=True))
        store.command("start")
        with patch.object(papers,"_fetch",side_effect=OSError("offline")) as call:
            for i in range(2):
                self.assertIsNone(papers._request("feed","trend",lambda:None))
        self.assertEqual(call.call_count,1)
        with store.connect() as db:
            self.assertEqual(db.execute("SELECT state FROM cr_paper_queries").fetchone()[0],"unavailable")
        self.send.assert_not_called()

    def test_hk_quota_includes_failed_fetches(self):
        store.configure(dict(paper_search=True))
        store.command("start")
        with store.connect(True) as db:
            db.executemany("INSERT INTO cr_paper_queries(hk_day,at,key,state) VALUES(?,0,'other','unavailable')",
                           [(store.day(),)]*papers.MAX_CALLS)
        with patch.object(papers,"_fetch",side_effect=AssertionError()):
            self.assertIsNone(papers._request("feed","trend",lambda:None))

    def test_article_receipt_detects_tampering(self):
        papers._store(papers.parse_feed(FEED),None,None)
        with store.connect(True) as db:
            db.execute("UPDATE cr_papers SET body='{}'")
            self.assertRaises((KeyError,ValueError),papers.archive,db)

    def test_role_and_query_never_contain_raw_mission(self):
        key=journals.key_for("regime","2020-02-03")
        self.assertEqual(key,"regime/2019")
        _,params,_=journals.request("open",key)
        self.assertNotIn("2020-02-03",str(params))
        self.assertIn("2019-12-31",str(params))
        self.assertEqual(set(papers.TOPICS),set(journals.TERMS))

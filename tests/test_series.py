"""跨集：前一集的人物、典型脸和情节带进下一集；可以回看前面的集，不能看没看过的。"""
import contextlib
import io
import json
import os
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from core import cli, common, gates, lookup, series, spots, understanding as un
from tests.helpers import make_plan, make_source, person
from tests import test_understanding as tu

GIRL, MAN, at, seen = tu.GIRL, tu.MAN, tu.at, tu.seen


class Series(tu.Watch):
    """借用单片测试的假答卷：两窗算一集，再开下一集。"""
    for _n in [n for n in dir(tu.Watch) if n.startswith("test_")]:
        locals()[_n] = None  # 不重跑父类的测试

    EP = "S01E01"

    def next_ep(self):
        self.start(478_000)
        self.first()
        self.second()
        old = self.d
        with gates.Ledger(old) as g:
            c = json.loads(json.dumps(series.export(g, self.EP, "父亲带 Mia 去集市。"), ensure_ascii=False))
        self.start(478_000)
        common.dump_json(self.d / "carry.json", c)
        return old, c

    def test_who_disambiguates_by_id_and_shows_origin(self):
        """同名候选的完整称呼也带括号，按返回的编号可分别查回旧档。"""
        _, carry = self.next_ep()
        for p in carry["people"]:
            p["name"] = "Alex"
        common.dump_json(self.d / "carry.json", carry)
        with gates.Ledger(self.d) as g:
            g.issue("w0001")

        def who(word):
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                self.assertEqual(cli.main(["who", "--run", str(self.d), word]), 0)
            return json.loads(out.getvalue())

        candidates = who("Alex")["people"]
        ids = [row.split("｜", 1)[0] for row in candidates]
        expected = {f"w0000-{p['id']}": [p["sid"]] for p in carry["people"]}
        self.assertCountEqual(ids, expected.keys())
        for i in ids:
            self.assertEqual(who(i)["source_ids"], expected[i])

    def test_same_person_written_on_one_side(self):
        """“多半是同一人”只写了一边，另一边也看得到；两边都写了、写的是“不是同一人”的，不重复印。"""
        p = lambda i, n, *t: dict(id=i, name=n, notes=[dict(text=x) for x in t])
        book = lambda *ps: dict(people=list(ps), labels={x["id"]: x["name"] for x in ps}, alias={"w0003-p1": "a"} | {x["id"]: x["id"] for x in ps})
        hank, old, joe = p("a", "Hank"), p("b", "老 Hank"), p("c", "Joe", "多半和{老 Hank}是同一人，嗓音一样")
        joe["notes"][0]["text"] = "多半和老 Hank 是同一人，嗓音一样"
        self.assertEqual(un.other_side(book(hank, old, joe)), {"b": ["Joe 那边写着：多半和老 Hank 是同一人，嗓音一样"]})
        self.assertEqual(un.other_side(book(hank, old, p("c", "Joe", "多半和{w0003-p1|卷毛}是同一人"))), {"a": ["Joe 那边写着：多半和卷毛是同一人"]})
        self.assertEqual(un.other_side(book(p("a", "Hank", "多半和 Joe 是同一人"), p("c", "Joe", "多半和 Hank 是同一人"))), {})
        self.assertEqual(un.other_side(book(hank, p("c", "Joe", "和 Hank 不是同一人"))), {})
        self.assertEqual(un.other_side(book(hank, p("c", "相框里的少年", "多半就是 Hank，只凭这顶帽子"))), {"a": ["相框里的少年 那边写着：多半就是 Hank，只凭这顶帽子"]})
        self.assertEqual(un.other_side(book(hank, p("c", "Joe", "常说起 Hank，帽子也学 Hank 戴"))), {})
        self.assertEqual(un.other_side(book(hank, p("c", "Joe")), {"c": dict(text="码头的老板。多半和 Hank 是同一人。常喝酒")}), {"a": ["Joe 那边写着：多半和 Hank 是同一人"]})

    def test_people_and_story_go_on(self):
        old, c = self.next_ep()
        self.assertEqual({p["name"] for p in c["people"]}, {"父亲", "Mia"})
        with gates.Ledger(self.d) as g:
            k = g.issue("w0001")
            self.assertEqual({r["name"] for r in k["roster"]}, {"父亲", "Mia"})
            self.assertEqual(k["previously"], [dict(ep=self.EP, summary="父亲带 Mia 去集市。")])
            self.assertIn("series", k["how"])
            girl = next(r for r in k["roster"] if r["name"] == "Mia")
            self.assertIn(GIRL, girl["former"])
            self.assertTrue(girl["faces"][0].endswith(f"（{self.EP}）"))
            self.assertEqual(girl["relations"], ["父亲的女儿"])
        story = dict(so_far="{Mia} 又出现了", new=[dict(fact="{Mia} 独自回家", **at(300, "seen", "还在集市", win=f"{self.EP}/w0002"))])
        self.turn(0, [person(1, name="Mia", level="name", seen=seen, same_as="Mia", why="同一条辫子同一张脸", face_ref=[girl["faces"][0].split()[0]])], visual="{Mia} 推门进屋", story=story)
        with gates.Ledger(self.d) as g:
            self.assertNotIn("w0000", {f["id"].split("-")[0] for f in g.face_list()})
            book = common.load_json(self.d / "cast.json")
            self.assertEqual(book["alias"]["w0001-p1"], next(p["id"] for p in book["people"] if p.get("name") == "Mia"))
            self.assertEqual(g.audit()["format_issues"], [])
        self.turn(1, [], story=dict(so_far="没有新情况，还是老样子", no_change="空镜头，没有人"))
        with gates.Ledger(self.d) as g:
            d = series.export(g, "S01E02", "")
        girl = next(p for p in d["people"] if p["name"] == "Mia")
        self.assertEqual(girl["eps"], [self.EP, "S01E02"])
        self.assertEqual(next(p for p in c["people"] if p["name"] == "Mia")["sid"], girl["sid"])
        self.assertEqual([x["ep"] for x in d["previously"]], [self.EP, "S01E02"])
        self.assertEqual(next(p for p in d["people"] if p["name"] == "父亲")["eps"], [self.EP])

    def test_corrected_key_fact_is_carried(self):
        """改了判断，带去下一部的要紧事跟着换；旧说法标明是原先记的，原来的记录不动。"""
        self.start(478_000)
        old = "{父亲} 在船舱里翻出一张旧地图，还没看懂"
        dad = person(1, name="父亲", level="look", seen=[dict(x, at=[0.5, 0.4, 0.3]) for x in seen], closest="none", why="没见过")
        self.turn(0, [dad], visual="{父亲} 打开箱子", story=dict(so_far="{父亲} 翻出了东西", new=[dict(fact=old, key=True, **at(300, "seen", "手里展开一张纸")), dict(fact="{父亲} 今晚要出门", key=True, **at(300, "seen", "穿好外套"))]))
        with gates.Ledger(self.d) as g:
            self.assertIn(f"w0001 {old}".replace("{", "").replace("}", ""), [un.then(k).replace("{", "").replace("}", "") for k in g.issue("w0002")["story"]["keys"]])
        self.turn(1, [], story=dict(so_far="其实是乐谱", changed=[dict(was="{父亲} 在船舱里翻出一张旧地图", now="他拿的是一张乐谱", **at(300, "seen", "纸上的五线谱"))]))
        with gates.Ledger(self.d) as g:
            facts = [x["fact"] for x in series.export(g, "S01E01", "")["story"]["new"]]
            self.assertEqual(g.audit()["format_issues"], [])
        self.assertEqual(facts, ["（S01E01）更正：他拿的是一张乐谱（原先记的是：父亲 在船舱里翻出一张旧地图，还没看懂）", "（S01E01）父亲 今晚要出门"])
        memo = [json.loads(x) for x in (self.d / "understanding.jsonl").read_text().splitlines()]
        self.assertEqual(memo[0]["new"][0]["fact"], "父亲 在船舱里翻出一张旧地图，还没看懂")

    def test_only_the_fact_it_quotes_is_corrected(self):
        """同样几个人的别的事、只是有点像的、有两条一样像的，都不动；前面片子带来的也能改，改两次只留最早和最新的说法。"""
        go = lambda keys, was: un.aimed(was, [dict(fact=k) for k in keys], [self.EP])
        a, b = "{Hank} 答应教 {Joe} 修船", f"（{self.EP}）Hank 关上了炉门"
        self.assertEqual(go([a, b], "w0003 " + a), 0)
        self.assertEqual(go([a, b], b), 1)
        for was in ("{Hank} 答应让 {Joe} 住下", "{Hank} 关上了仓库门", "{Ann} 答应教 {Joe} 修船", "{Hank}", "", None):
            self.assertIsNone(go([a, b], was), was)
        self.assertIsNone(go([a, a], a))
        x = lambda was, now: dict(was=was, now=now, ms=1, what="…") | {"from": "seen"}
        s = [("w0000", dict(new=[dict(fact=b, key=True)])), ("w0001", dict(changed=[x("{Hank} 关上了炉门", "他只是推了一下")])), ("w0002", dict(changed=[x("Hank 关上了炉门", "是 {Joe} 关的")]))]
        self.assertEqual(un.state(s, [self.EP])["keys"][0]["fact"], f"（{self.EP}）更正：是 {{Joe}} 关的（原先记的是：Hank 关上了炉门）")

    def test_face_numbers_stay(self):
        """依据里会写“和 F2 比过”。带到下一部，同一张脸还是原来的号；换掉、停用的号不给别人。"""
        old, c = self.next_ep()
        with gates.Ledger(old) as g:
            was = {f["id"]: f["ms"] for f in g.gallery()["faces"]}
        c["people"].reverse()  # 出场多少变了，排的先后就变
        c["faces_used"] = 40  # 前面有几张换掉了，没带过来
        common.dump_json(self.d / "carry.json", c)
        with gates.Ledger(self.d) as g:
            self.assertEqual({f["id"]: f["ms"] for f in g.gallery()["faces"]}, was)
            g.issue("w0001")
        self.turn(0, [person(1, name="穿灰雨衣的男人", level="look", seen=[dict(x, at=[0.5, 0.4, 0.3]) for x in seen], closest="none", why="没见过")], visual="{穿灰雨衣的男人}推门进屋", story=dict(so_far="来了{穿灰雨衣的男人}", no_change="没有"))
        self.turn(1, [], story=dict(so_far="没有新情况", no_change="空镜头"))
        with gates.Ledger(self.d) as g:
            d = series.export(g, "S01E02", "")
        self.assertEqual({s["id"] for p in d["people"] for s in p["seen"]}, {*was, "F41"})
        self.assertEqual(d["faces_used"], 41)
        for p in c["people"]:  # 旧前情没记编号，照原来的先后编
            for s in p["seen"]:
                del s["id"]
        del c["faces_used"]
        common.dump_json(self.d / "carry.json", c)
        with gates.Ledger(self.d) as g:
            self.assertEqual([f["id"] for f in g.gallery()["faces"]][:len(was)], [f"F{i}" for i in range(1, len(was) + 1)])

    def test_question_points_back_to_where_he_was_last_recorded(self):
        """新疑问里的人中间有几段没记到：说出上次记到哪、哪几段没记，跨到前一部也行。问后面会怎样的不提。"""
        old, _ = self.next_ep()
        self.turn(0, [], story=dict(so_far="空屋子", no_change="没有"))
        ask = lambda what: lookup.behind(self.d, "w0002", [dict(kind="question", what=what, who=["Mia"])])
        self.assertEqual(ask("Mia 会不会回来"), [])
        self.assertEqual(ask("Mia 是怎么出去的"), [])  # 前一部的底稿不在，说不准就不说
        with mock.patch.object(series, "prev", lambda e: dict(run=old)):
            r = ask("Mia 是怎么出去的")
            self.assertEqual(ask("Mia 会不会回来"), [])
        self.assertEqual(len(r), 1)
        self.assertTrue(r[0]["last"].startswith("S01E01 w"))
        self.assertEqual(r[0]["not_recorded"][-1], "w0001")
        self.assertIn("--ep S01E01", r[0]["look"])

    def test_card_is_short_but_everyone_can_be_claimed(self):
        """有小传的印详细，其余只留称呼和集号；没印详细的人照样能认领、能查档案。"""
        self.next_ep()
        with gates.Ledger(self.d) as g:
            with self.assertRaises(common.HarnessError) as e:
                g.lives(dict(people=[dict(who="没这人", text="谁"), dict(who="父亲", text=" ")]))
            self.assertIn("没这人", str(e.exception))
            self.assertIn("父亲", str(e.exception))
            g.lives(dict(people=[dict(who="父亲", text="带 Mia 去集市的人。")]))
            k = g.issue("w0001")
            self.assertEqual([(r["name"], r["life"]) for r in k["roster"]], [("父亲", "带 Mia 去集市的人。")])
            self.assertEqual(k["others"], ["Mia（S01E01）"])
            g.print_all(True)
            self.assertEqual({r["name"] for r in g.issue("w0001")["roster"]}, {"父亲", "Mia"})
            g.print_all(False)
            self.assertIn("others", g.issue("w0001"))
        r = lookup.who(self.d, "Mia")
        self.assertIn(GIRL, r["former"])
        self.assertEqual(r["eps"], ["S01E01"])
        self.assertEqual(lookup.who(self.d, GIRL)["name"], "Mia")
        self.assertTrue(lookup.recall(self.d, "Mia")["people"])
        self.assertIn("missing", lookup.recall(self.d, "Mia"))  # 前一集的材料没给
        self.turn(0, [person(1, name="Mia", level="name", seen=[dict(x, at=[0.5, 0.4, 0.3]) for x in seen], same_as="Mia", why="同一条辫子同一张脸", face_ref=[r["faces"][0].split()[0]])], visual="{Mia} 推门进屋", story=dict(so_far="{Mia} 又出现了", no_change="没有"))
        with gates.Ledger(self.d) as g:
            k = g.issue("w0002")
            self.assertEqual({x["name"] for x in k["roster"]}, {"父亲", "Mia"})  # 出过场就印详细
            self.assertNotIn("others", k)
        self.turn(1, [], story=dict(so_far="没有新情况", no_change="空镜头"))
        self.assertGreater(lookup.recall(self.d, "推门")["total"], 0)  # 本集前面的窗也查得到
        one, two = lookup.recall(self.d, ["推门"]), lookup.recall(self.d, ["骑马 推门"])  # 一对引号里写了两个词
        self.assertEqual((two["rows"], "split" in two, "split" in one), (one["rows"], True, False))
        self.assertNotIn("tip", two)
        self.assertNotIn("split", lookup.recall(self.d, ["推门 进屋"]))  # 连着就有，不拆
        self.assertIn("tip", lookup.recall(self.d, ["骑马 划船"]))
        with gates.Ledger(self.d) as g:
            spot = next(x for x in spots.Book(g).rows if not x["ep"])
            data = dict(people=[dict(who="父亲", drop=True), dict(who="Mia", text="父亲的女儿。")], faces=[dict(who="Mia", spot=spot["spot"], look="剪了短发", why="和旧脸比过")])
            self.assertIn("补典型脸 1 张", g.lives(data))
            d = series.export(g, "S01E02", "", data)
            keep = series.export(g, "S01E02", "")
            f = spots.Book(g)
            girl = next(p for p in f.book["people"] if f.book["labels"][p["id"]] == "Mia")["id"]
            old = f.faces[girl][0]
            data["faces"][0]["replace"] = "F99"
            with self.assertRaises(common.HarnessError):
                g.lives(data)
            data["faces"][0]["replace"] = old["id"]
            e = series.export(g, "S01E02", "", data)
            pick = lambda s: dict(faces=[dict(who="Mia", spot=s, look="剪了短发", why="和旧脸比过")])
            for s in ("@", "@0.4,0.3", "@4,0.3,0.2", "@0.4,0.3,0.001", "@1.2.3,0.3,0.2"):  # 位置写错
                with self.assertRaisesRegex(common.HarnessError, "看不懂"):
                    g.lives(pick(spot["spot"] + s))
            for s in ("w0099-p1.1@0.4,0.3,0.2", "@0.4,0.3,0.2"):  # 编号写错
                with self.assertRaisesRegex(common.HarnessError, "没有"):
                    g.lives(pick(s))
            for s in f.of(girl):  # 登记时框偏了：同一刻只留新框，存没存过、有没有写 replace 都一样
                new = [x for p in series.export(g, "S01E02", "", pick(s["spot"] + "@0.4,0.3,0.2"))["people"] if p["name"] == "Mia" for x in p["seen"]]
                self.assertEqual([x["at"] for x in new if (x["ep"], x["ms"]) == (s["ep"] or "S01E02", round(s["ms"]))], [[0.4, 0.3, 0.2]])
        ms = lambda c: [(s["ep"], s["ms"]) for p in c["people"] if p["name"] == "Mia" for s in p["seen"]]
        self.assertEqual(set(ms(d)) - set(ms(e)), {(old["ep"], old["ms"])})  # 换掉的不再带走
        self.assertEqual({p["name"]: (p.get("life") or {}).get("text") for p in d["people"]}, {"父亲": None, "Mia": "父亲的女儿。"})
        self.assertEqual({p["name"]: (p.get("life") or {}).get("ep") for p in keep["people"]}, {"父亲": "S01E01", "Mia": None})
        self.assertIn(("剪了短发", "和旧脸比过"), [(s.get("look"), s.get("why")) for p in d["people"] for s in p["seen"]])

    def test_lives_written_midway_replace_the_old_ones(self):
        _, c = self.next_ep()
        with gates.Ledger(self.d) as g:
            g.lives(dict(people=[dict(who="父亲", text="带 Mia 去集市的人。"), dict(who="Mia", text="跟着父亲的女孩。")]))
            k = g.issue("w0001")
        girl = next(x for x in k["roster"] if x["name"] == "Mia")
        self.turn(0, [person(1, name="Mia", level="name", seen=seen, same_as="Mia", why="同一条辫子同一张脸", face_ref=[girl["faces"][0].split()[0]])], visual="{Mia} 推门进屋", story=dict(so_far="{Mia} 又出现了", no_change="没有"))
        with gates.Ledger(self.d) as g:
            g.lives(dict(people=[dict(who="父亲", drop=True), dict(who="Mia", text="独自回家的女孩。")]))
            k = g.issue("w0002")
            self.assertEqual([(x["name"], x["life"]) for x in k["roster"]], [("Mia", "独自回家的女孩。")])
            self.assertEqual(k["others"], ["父亲（S01E01）"])
        self.turn(1, [], story=dict(so_far="没有新情况", no_change="空镜头"))
        with gates.Ledger(self.d) as g:  # 收尾没再写，就带走途中写的
            self.assertEqual({p["name"]: p.get("life") for p in series.export(g, "S01E02", "")["people"]}, {"父亲": None, "Mia": dict(text="独自回家的女孩。", ep="S01E02")})

    def test_evidence_from_unseen_episode_is_refused(self):
        self.next_ep()
        with gates.Ledger(self.d) as g:
            g.issue("w0001")
        got = self.turn(0, [], story=dict(so_far="还没有看出什么情节", new=[dict(fact="没看过的事", **at(300, "seen", "没看过的", win="S01E05/w0002"))]), ok=False)
        self.assertIn("PROOF_TIME", got)

    def test_look_back_across_episodes(self):
        old, _ = self.next_ep()
        with tempfile.TemporaryDirectory() as t:
            t = Path(t)
            src = make_source(t)
            d = t / self.EP
            d.mkdir()
            shutil.move(src, d / "clip.mp4")
            shutil.copytree(old, d / "run")
            with contextlib.redirect_stdout(io.StringIO()):
                cli.main(["probe", "--source", str(d / "clip.mp4"), "--id", self.EP, "--out", str(d / "timeline.json")])
            tl = common.load_json(d / "timeline.json") | dict(sha256="0" * 64)
            common.dump_json(t / "tl.json", tl)
            base = ["look", "--source", str(d / "clip.mp4"), "--timeline", str(t / "tl.json"), "--run", str(self.d), "--out", str(t / "o"), "--range", "1000", "3000", "--why", "核对女孩是谁"]
            with mock.patch.dict(os.environ, dict(PREV=str(t))):
                out = io.StringIO()
                with gates.Ledger(self.d) as g:
                    g.issue("w0001")
                with contextlib.redirect_stdout(out):
                    self.assertEqual(cli.main([*base, "--win", "w0001", "--ep", self.EP]), 0)
                r = json.loads(out.getvalue())
                self.assertEqual((r["id"], r["win_id"]), ("L1", "w0001"))
                with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
                    self.assertNotEqual(cli.main([*base, "--win", "w0001", "--ep", "S01E02"]), 0)
                    self.assertNotEqual(cli.main([*base, "--win", "w0009", "--ep", self.EP]), 0)
                    sheet = ["castsheet", "--source", str(d / "clip.mp4"), "--timeline", str(t / "tl.json"), "--run", str(self.d), "--out", str(t / "o")]
                    self.assertEqual(cli.main(sheet), 0)
                    self.compare_faces(sheet, t)
                self.assertGreater(lookup.recall(self.d, "Mia")["total"], 0)
        with gates.Ledger(self.d) as g:
            self.assertEqual(g.looks("w0001")["L1"]["win_id"], f"{self.EP}/w0001")

    def test_film_kept_elsewhere(self):
        """前一集的片子搬到别处、硬盘拔了、又插上。FAR_DIR 指到外接硬盘，就在那上面真的读一遍。"""
        old, _ = self.next_ep()
        with tempfile.TemporaryDirectory() as t, tempfile.TemporaryDirectory(dir=os.environ.get("FAR_DIR")) as far:
            t, far = Path(t), Path(far)
            home, here = t / f"local/{self.EP}", t / f"prev/{self.EP}"
            for d in (home, here, far / self.EP):
                d.mkdir(parents=True)
            shutil.move(make_source(t), home / "clip.mp4")
            shutil.copytree(old, here / "run")
            with contextlib.redirect_stdout(io.StringIO()):
                cli.main(["probe", "--source", str(home / "clip.mp4"), "--id", self.EP, "--out", str(here / "timeline.json")])
            own = shutil.copy(home / "clip.mp4", t / "own.mp4")  # 正在看的这一集，一直在本机
            common.dump_json(here / "clip.json", dict(path=str(home / "clip.mp4")))
            plan = common.load_json(self.d / "workplan.json")
            common.dump_json(t / "tl.json", common.load_json(here / "timeline.json") | dict(sha256=plan["source_sha256"]))
            with gates.Ledger(self.d) as g:
                g.issue("w0001")
            base = ["--source", own, "--timeline", t / "tl.json", "--run", self.d, "--out", t / "o"]

            def run(*a, ok=0):
                o = io.StringIO()
                with contextlib.redirect_stdout(o), contextlib.redirect_stderr(o):
                    self.assertEqual(cli.main([*map(str, a)]), ok, o.getvalue())
                return json.loads(o.getvalue()) if not ok else o.getvalue()

            look = lambda: run("look", *base, "--win", "w0001", "--ep", self.EP, "--range", 1000, 3000, "--why", "核对女孩是谁")
            check = lambda: run("facecheck", *base, "--win", "w0001", "--who", "Mia", "--new", "500@0.5,0.5,0.4")
            looks = lambda: len(gates.Ledger(self.d).looks())
            with mock.patch.dict(os.environ, dict(PREV=str(t / "prev"))):
                r = look()  # 在本机
                self.assertTrue(Path(r["files"]["clip"]).exists())
                was = r["recorded"]
                self.assertNotIn("missing", check())

                shutil.copyfile(home / "clip.mp4", far / f"{self.EP}/clip.mp4")  # 看到一半搬走，工作区里的记录不用改
                common.dump_json(home / "clip.json", dict(path=str(far / f"{self.EP}/clip.mp4")))
                (home / "clip.mp4").unlink()
                self.assertTrue(Path(look()["files"]["clip"]).exists())
                self.assertNotIn("missing", run("castsheet", *base, "--who", "Mia"))
                n = looks()

                (far / self.EP).rename(far / "拔了")
                r = look()
                self.assertIn("读不到", r["missing"])
                self.assertEqual((r["recorded"], "files" in r, looks()), (was, False, n))  # 只印当时的记录，不算回看过
                self.assertGreater(lookup.recall(self.d, "Mia")["total"], 0)
                self.assertTrue(run("facespots", "--run", self.d, "--who", "Mia")["people"][0]["spots"])
                self.assertIn("FILM_AWAY", run("castsheet", *base, "--who", "Mia", ok=1))
                r = check()  # 新脸照样能存，看不见的旧脸不用下结论
                self.assertIn("unsure", r["missing"])
                self.assertEqual(r["sheets"][0]["faces"], [])

                (far / "拔了").rename(far / self.EP)
                self.assertIn("files", look())
                with (far / f"{self.EP}/clip.mp4").open("ab") as f:
                    f.write(b"x")
                self.assertIn("missing", look())  # 大小对不上

    def compare_faces(self, sheet, t):
        """点名、挑位置、和新脸一起比：都能用到前一集的人。"""
        def run(*a, ok=0):
            o = io.StringIO()
            with contextlib.redirect_stdout(o), contextlib.redirect_stderr(o):
                self.assertEqual(cli.main([*map(str, a)]), ok, o.getvalue())
            return json.loads(o.getvalue()) if not ok else o.getvalue()

        rows = run("facespots", "--run", self.d, "--who", "Mia")["people"][0]["spots"]
        self.assertTrue(rows and all(r.startswith(f"{self.EP}/w") for r in rows), rows)
        self.assertEqual(run("facespots", "--run", self.d, "--who", "Mia", "--ep", "S01E09")["people"][0]["spots"], [])
        spots_ = [r.split()[0] for r in rows if "/w0001-" in r]  # 合成素材只有几秒，后面的窗取不到画面
        r = run(*sheet, "--name", "two", "--who", "Mia", "--who", "父亲")
        self.assertEqual({c["name"] for c in r["cells"]}, {"Mia", "父亲"})
        r = run(*sheet, "--name", "pick", *[y for x in spots_ for y in ("--spot", x)], "--per-page", 1)
        self.assertEqual([c["spot"] for c in r["cells"]], spots_)
        self.assertEqual(len(r.get("files", [r.get("file")])), len(spots_))
        self.assertIn("UNKNOWN_SPOT", run(*sheet, "--spot", "w0002-p1.1", ok=1))  # 还没看到的窗
        self.assertIn("UNKNOWN_PERSON", run(*sheet, "--who", "没这人", ok=1))
        plan = common.load_json(self.d / "workplan.json")
        same = common.load_json(t / "tl.json") | dict(sha256=plan["source_sha256"])
        common.dump_json(t / "same.json", same)
        check = ["facecheck", *sheet[1:3], "--timeline", t / "same.json", *sheet[5:], "--win", "w0001", "--who", "Mia"]
        r = run(*check, "--new", "500@0.5,0.5,0.4", "--also", "父亲")
        self.assertEqual({c["name"] for c in r["others"]}, {"父亲"})
        with gates.Ledger(self.d) as g:
            row = g.sheets()["K1"]
        self.assertEqual((len(row["faces"]), row["also"]), (1, ["父亲"]))  # 别人的脸不算进要下结论的旧脸
        with mock.patch.dict(os.environ, dict(PREV="没有这个目录")):
            self.assertIn(self.EP, run("facespots", "--run", self.d)["missing"])

    def test_says_which_kind_of_missing(self):
        """编号不认识、材料没带进来，和片子读不到，说法和代号都不一样；编号不能指到别的文件夹。"""
        with tempfile.TemporaryDirectory() as t:
            d = Path(t) / "prev" / self.EP
            d.mkdir(parents=True)
            common.dump_json(d / "timeline.json", {})
            (Path(t) / "timeline.json").write_text("{}")
            with mock.patch.dict(os.environ, dict(PREV=str(Path(t) / "prev"))):
                self.assertEqual(series.prev(self.EP)["dir"], d)
                for ep in ("V77", "..", ".", "", f"../prev/{self.EP}", str(d)):
                    with self.assertRaises(common.HarnessError) as e:
                        series.prev(ep)
                    self.assertEqual(e.exception.code, "UNKNOWN_EPISODE")
                    self.assertIn(self.EP, e.exception.detail)  # 列出能用的编号
                film, both = series.lost([self.EP]), series.lost(["V77", self.EP])
                self.assertEqual((film.code, both.code, series.lost(["V77"]).code), ("FILM_AWAY", "FILM_AWAY", "UNKNOWN_EPISODE"))
                self.assertIn("外接硬盘没插上", film.detail)
                self.assertNotIn("外接硬盘没插上", series.away(["V77"]))
                self.assertIn("没有片子编号 V77", both.detail)
            with mock.patch.dict(os.environ, dict(PREV=str(Path(t) / "没有"))):
                self.assertIn("PREV", series.away([self.EP]))


class OtherNames(Series):
    """编号不是 S01E01 那种写法，带前情、更正、回看、比脸都一样。"""
    for _n in [n for n in dir(Series) if n.startswith("test_") and n not in ("test_look_back_across_episodes", "test_film_kept_elsewhere", "test_people_and_story_go_on", "test_only_the_fact_it_quotes_is_corrected", "test_says_which_kind_of_missing")]:
        locals()[_n] = None
    EP = "V01"


class OddNames(OtherNames):
    EP = "第一部（上）.v1"


if __name__ == "__main__":
    unittest.main()

"""全部看完以后，单独过一遍还挂着的疑问：前后各存一份，结论并进情节，各窗原记录不动。"""
import contextlib
import io
import json
import tempfile
import unittest
from pathlib import Path

from core import cli, common, gates, recap, schema
from tests.helpers import good, make_plan, send


class ShortCalled(unittest.TestCase):
    def test_only_when_most_rows_drop_the_name(self):
        """一窗里多半没写登记的称呼才提醒；零星几条、没人在场的、画面文字不算；照样收下。"""
        row = lambda said, who=("戴草帽的老人",), **k: dict(track="visual", kind="action", observation=said, participants=list(who)) | k
        bare, full = [row(f"他走了 {i} 步") for i in range(5)], [row("{戴草帽的老人} 站起来")] * 5
        self.assertEqual(len(schema.short_called(bare + full)), 5)
        self.assertEqual(schema.short_called(bare + full + full[:1]), [])
        self.assertEqual(schema.short_called(bare[:4]), [])
        self.assertEqual(schema.short_called([row("空屋子", ())] * 6 + [row("名单", kind="on_screen_text")] * 6 + [row("戴草帽的老人坐下")] * 6), [])
        self.assertEqual(len(schema.short_called([dict(track="shot", observation="男人走近", on_screen=["戴草帽的老人"])] * 5)), 5)
        rep = gates._Report()
        gates._check_fields(rep, bare)
        self.assertEqual([i["level"] for i in rep.issues if i["code"] == "NAME_SHORT"], ["notice"])


class Recap(unittest.TestCase):
    def test_each_sentence_once(self):
        """逐段总述大半重复，每句只印头一次出现的那一段；后来被挤掉的那句也在。"""
        with tempfile.TemporaryDirectory() as t:
            d = Path(t)
            rows = ["灯灭了。他听不见。", "灯灭了。他听不见。门开了！", "门开了！船走了。"]
            (d / "understanding.jsonl").write_text(common.jsonl(dict(win_id=f"w{i}", span_ms=[i * 1000, i * 1000 + 1000], so_far=x) for i, x in enumerate(rows)))
            common.dump_json(d / "story.json", dict(so_far=rows[-1], keys=[dict(fact="灯是他关的", ms=500.4)], open=[], closed=[], changed=[]))
            out = recap.material(d)
            self.assertEqual([out.count(x) for x in ("他听不见。", "灯灭了。", "- w1（1000–2000）门开了！\n", "灯是他关的（500）")], [1, 1, 1, 1], out)
            self.assertNotIn("没解开的疑问", out)


class Seconds(unittest.TestCase):
    def test_which_second(self):
        """描述里写第几秒的提醒，照样收下；说多久的、写明从这条开头算的、画面和台词里的不提；程序加的听音原话留得住。"""
        hit = ["口琴，约 71 秒处忽然不响了", "约 4.1 到 4.7 秒镜头猛地后退", "27.5 秒前后安静了一下", "从第 6 秒起换成手风琴", "约 41200 毫秒后哨声没了", "5300ms 处锣敲了一下"]
        for x in hit:
            self.assertEqual(schema.clocked([dict(observation=x)]), [x])
        for x in ("停了约 5 秒", "持续 8 秒后渐弱", "开始后约 6 秒转轻", "倒计时剩 10 秒", "他喊“还有 30 秒！”", "一段 20 秒的独奏", "每 2 秒响一下", "相隔 800 毫秒", "起点误差约 300 毫秒"):
            self.assertEqual(schema.clocked([dict(observation=x)]), [], x)
        self.assertEqual(schema.clocked([dict(track="speech", text="Wait 30 秒")]), [])
        with tempfile.TemporaryDirectory() as t:
            plan = make_plan(duration_ms=60_000)
            with gates.Ledger(Path(t) / "run", plan) as g:
                s = good(plan, plan["windows"][0])
                s["events"].append(dict(track="sound", start_ms=1000, end_ms=9000, kind="music", observation=hit[0], loudness="weak", diegetic="unknown", evidence=["heard"], time_source="model", tol_ms=300, ext=dict(ear_note="起止是大概估的")))
                r = send(g, s)
                self.assertEqual((r["status"], [i["level"] for i in r["issues"] if i["code"] == "TEXT_SECONDS"]), ("done", ["notice"]), r["issues"])
            got = [json.loads(x) for x in (Path(t) / "run/tracks/sound.jsonl").read_text().splitlines()]
            self.assertIn(("起止是大概估的", hit[0]), [((e.get("ext") or {}).get("ear_note"), e["observation"]) for e in got])


class Asks(unittest.TestCase):
    def summary(self, t, run, plan, keep):
        """重写总述：先理材料，再交；缺依据、时间不在片子里的不收；原来的总述和四条轨道不动，重算以后新总述也还在。"""
        f, end = t / "s.json", plan["range_ms"][1]

        def go(d=None):
            if d is not None:
                f.write_text(json.dumps(d))
            with contextlib.redirect_stdout(io.StringIO()) as o, contextlib.redirect_stderr(io.StringIO()) as e:
                code = cli.main(["summary", "--run", str(run), "--obs", str(t / "obs"), *(["--file", str(f)] if d is not None else [])])
            return code, o.getvalue() + e.getvalue()
        code, out = go()
        self.assertEqual((code, "从头到尾读一遍" in out, "还没单独过旧疑问" in out), (0, True, False), out)
        text = (t / "obs/写卷/总述材料.md").read_text()
        for x in ("多半是门卫关的", "灯塔", "没解开的疑问", "逐段总述"):
            self.assertIn(x, text)
        code, out = go(dict(summary="", sound_picture=None, basis=[dict(what="灯", ms=[end + 1]), dict(what="门")], more=1))
        self.assertEqual(code, 1)
        for x in ("summary 是空的", "sound_picture", "第 1 条的时间", "第 2 条要写", "more"):
            self.assertIn(x, out)
        self.assertFalse((run / recap.NAME).exists())
        self.assertEqual(go(dict(summary="{门卫}关了灯。", sound_picture="", basis=[dict(what="关灯", ms=[500])], added=["关灯"], dropped=[]))[0], 0)
        with gates.Ledger(run) as g:
            g.rebuild()
        got = json.loads((run / recap.NAME).read_text())
        self.assertEqual((got["summary"], got["was"]), ("门卫关了灯。", json.loads(keep["story.json"])["so_far"]))
        self.assertEqual({n: (run / n).read_bytes() for n in keep}, keep)

    def test_material_shows_what_was_changed_later(self):
        """看完后用修订改过的，附在那一窗的概述下面，概述原文照印；没新句子的窗也要有；不采用的、只改时间的不列。"""
        with tempfile.TemporaryDirectory() as t:
            d = Path(t)
            (d / "tracks").mkdir()
            line = lambda rows: "".join(json.dumps(x, ensure_ascii=False) + "\n" for x in rows)
            row = lambda i, w, tr, **k: dict(id=i, win_id=w, track=tr, start_ms=1000, end_ms=2000, **k)
            (d / "tracks/visual.jsonl").write_text(line([row("v1", "w0001", "visual", observation="桌上是一盏灯"), row("v2", "w0001", "visual", observation="门开着")]))
            (d / "tracks/speech.jsonl").write_text(line([row("s1", "w0002", "speech", text="开船了", speaker_id="unknown", ext=dict(role="港口广播员")), row("s2", "w0002", "speech", text="走吧", speaker_id="unknown")]))
            (d / "story.json").write_text(json.dumps(dict(so_far="灯亮了。")))
            (d / "cast.json").write_text(json.dumps(dict(labels=dict(p1="老周"), alias={}, people=[])))
            (d / "understanding.jsonl").write_text(line([dict(win_id="w0001", span_ms=[0, 5000], so_far="桌上有一盏灯。"), dict(win_id="w0002", span_ms=[5000, 9000], so_far="桌上有一盏灯。")]))
            before = recap.material(d)
            self.assertNotIn("后来改过", before)
            edit = lambda i, after, **k: dict(id="r", target_id=i, op="edit", after=after, reason="回看过", **k)
            (d / "revisions.jsonl").write_text(line([edit("v1", dict(observation="桌上是一只钟")), edit("v2", dict(observation="门关着"), adopt=False), edit("v2", dict(start_ms=1100)), edit("s1", dict(speaker_id="p1")), edit("s2", dict(candidates=["p1"]))]))
            got = recap.material(d).splitlines()
            i = next(n for n, x in enumerate(got) if x.startswith("- w0001"))
            self.assertEqual(got[i:], ["- w0001（0–5000）桌上有一盏灯。", "  - 后来改过（1000）：原来“桌上是一盏灯”，改成“桌上是一只钟”。理由：回看过",
                                       "- w0002（5000–9000）（没有新写的句子）", "  - 后来改过（1000）：说话人：原来“[港口广播员]”，改成“老周”。理由：回看过", "  - 后来改过（1000）：可能是：原来空着，改成“老周”。理由：回看过"])
            (d / "revisions.jsonl").write_text(line([dict(id="r", target_id="v1", op="retract", reason="看错了")]))
            self.assertIn("“桌上是一盏灯”这条撤掉了。理由：看错了", recap.material(d))

    def test_review(self):
        with tempfile.TemporaryDirectory() as t:
            run, plan = Path(t) / "run", make_plan(duration_ms=900_000)
            first, *rest = plan["windows"]
            wid = first["win_id"]
            ask = lambda q: dict(kind="question", what=q, why="没拍到")
            with gates.Ledger(run, plan) as g:
                s = good(plan, first)
                s["story"] = dict(so_far="开头", open=[ask("灯是谁关的"), ask("箱子里是什么"), ask("信寄到没有")])
                self.assertEqual(send(g, s)["status"], "done")
                with self.assertRaisesRegex(common.LedgerError, "还有窗口没看完"):
                    g.asks()
                for w in rest:
                    self.assertEqual(send(g, good(plan, w))["status"], "done")
                kept = (run / "receipts" / f"{wid}.json").read_bytes()
            f = Path(t) / "c.json"

            def go(*rows):
                f.write_text(json.dumps(dict(close=rows)))
                with contextlib.redirect_stdout(io.StringIO()) as o, contextlib.redirect_stderr(io.StringIO()) as e:
                    code = cli.main(["asks", "--run", str(run), *(["--file", str(f)] if rows else [])])
                return code, o.getvalue() + e.getvalue()
            code, out = go()
            self.assertEqual((code, "灯是谁关的" in out, (run / "asks_before.json").exists()), (0, True, True), out)
            code, out = go(dict(id="t9", result="answered", now="门卫"), dict(id="t1", result="closed", now=""))
            self.assertEqual(code, 1)
            for x in ("t9 不在", "t1 的 result", "t1 没写 now", "t1 要写依据", "依据要写明在哪一窗"):
                self.assertIn(x, out)
            self.assertFalse((run / "asks_after.json").exists())
            proof = {"win": wid, "ms": 500, "from": "inferred", "what": "他手里拿着灯绳"}
            code, out = go(dict(id="t1", result="answered", now="{门卫}关的", **proof), dict(id="t2", result="dropped", now="不影响情节"))
            self.assertEqual((code, "多半是" in out), (0, True), out)
            self.assertIn("left 要写成一句话", go(dict(id="t1", result="likely", now="多半是门卫关的", left=" ", **proof))[1])
            code, out = go(dict(id="t1", result="likely", now="多半是门卫关的", left="他为什么关灯", **proof))  # 只答了一半：收掉它，没答的另成一条接着挂
            s = json.loads((run / "story.json").read_text())
            self.assertEqual((code, "他为什么关灯" in out, [(x["id"], x["what"], x["win_id"]) for x in s["open"]]), (0, True, [("t3", "信寄到没有", wid), ("t1-2", "他为什么关灯", wid)]), out)
            self.assertNotIn("left", s["closed"][0]["closed"])
            self.assertEqual(go(dict(id="t1", result="likely", now="多半是门卫关的", **proof))[0], 0)  # 同一条以后交的为准
            a, b, s = (json.loads((run / n).read_text()) for n in ("asks_before.json", "asks_after.json", "story.json"))
            self.assertEqual(([x["id"] for x in a["open"]], [x["id"] for x in b["open"]], b["counts"]), (["t1", "t2", "t3"], ["t3"], dict(before=3, still_open=1, likely=1, dropped=1)))
            self.assertEqual([x["id"] for x in s["open"]], ["t3"])
            self.assertEqual([(x["id"], x["closed"]["win_id"], x["closed"]["now"]) for x in s["closed"]], [("t1", "after", "多半是门卫关的"), ("t2", "after", "不影响情节")])
            self.assertEqual(b["close"][0]["ms"], json.loads(kept)["origin_ms"] + 500)
            self.assertEqual((run / "receipts" / f"{wid}.json").read_bytes(), kept)
            keep = {n: (run / n).read_bytes() for n in ("story.json", "tracks/speech.jsonl", "tracks/visual.jsonl", "asks_after.json")}

            def echo(d):
                f.write_text(json.dumps(d))
                with contextlib.redirect_stdout(io.StringIO()) as o, contextlib.redirect_stderr(io.StringIO()) as e:
                    code = cli.main(["asks", "--run", str(run), "--echoes", str(f)])
                return code, o.getvalue() + e.getvalue()
            at = lambda w, what: dict(win=w, ms=500, what=what)
            end = rest[-1]["win_id"]
            code, out = echo(dict(echoes=[dict(now=at("w0999", "灯塔"), before=at(wid, "灯塔"), result="yes"), dict(now=at(end, "灯塔"), result="same", link="同一处", **{"from": "seen"})]))
            self.assertEqual(code, 1)
            for x in ("第 1 条的 result", "第 1 条的 now", "第 2 条的 before"):
                self.assertIn(x, out)
            self.assertEqual(echo(dict(echoes=[]))[0], 1)  # 没有也要说一句为什么
            self.assertFalse((run / "echoes.json").exists())
            self.assertEqual(echo(dict(echoes=[], none="片子短，没有前情"))[0], 0)
            code, out = echo(dict(echoes=[dict(now=at(end, "灯塔"), before=at(wid, "灯塔"), result="same", link="同一处", **{"from": "inferred"}), dict(now=at(end, "新来的狗"), result="none")]))
            self.assertEqual((code, "改写 likely" in out), (0, True), out)
            got = json.loads((run / "echoes.json").read_text())
            self.assertEqual((got["counts"], got["echoes"][0]["before"]["film_ms"], "none" in got), (dict(same=1, none=1), json.loads(kept)["origin_ms"] + 500, False))
            self.assertEqual({n: (run / n).read_bytes() for n in keep}, keep)
            self.summary(Path(t), run, plan, keep)
            snap = lambda: {p: p.read_bytes() for p in run.rglob("*") if p.is_file()}
            was = snap()
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(cli.main(["remerge", "--run", str(run), "--out", str(Path(t) / "new")]), 0)
                with contextlib.redirect_stderr(io.StringIO()):
                    self.assertEqual(cli.main(["remerge", "--run", str(run), "--out", str(run / "new")]), 1)
            self.assertEqual(snap(), was)  # 另出一份，原件不动
            self.assertTrue((Path(t) / "new/tracks/shot.jsonl").exists())
            with gates.Ledger(run) as g:
                g.rebuild()
                self.assertEqual(g.pending(), [])
            self.assertEqual([x["id"] for x in json.loads((run / "story.json").read_text())["open"]], ["t3"])


if __name__ == "__main__":
    unittest.main()

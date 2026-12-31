"""No network, databases, model calls, or assumptions about snapshot numbering."""

import io
import unittest
import zipfile

from yanji.projects.indexing import analyze, parser_for
from yanji.projects.tracing import build_trace


def snapshot(**files):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as archive:
        for name, source in files.items():
            archive.writestr("fixture/" + name, source)
    return analyze("sample/trace", "a" * 40, buf.getvalue())


def ref(data, path, method=None):
    return next(
        c["id"]
        for c in data["chunks"]
        if data["files"][c["file"]]["path"] == path and (not method or c["name"] == method)
    )


SERVICE = {
    "Api.java": """package entry;
import core.Handler;
class Api {
    private Handler handler;
    public void dispatch(Object value) {
        // finish();
        String s = "finish()";
        handler.dispatch(value);
    }
}""",
    "Handler.java": "package core;\ninterface Handler { void dispatch(Object o); }",
    "Worker.java": """package jobs;
import core.Handler;
class Worker implements Handler {
    public void dispatch(Object o) {
        if (o == null) finish();
        else finish();
    }
    void finish() {}
}""",
}

SCRIPT = {
    "Writer.java": """package tools;
import static tools.Keys.EVENTS;
class Writer {
    static final DefaultRedisScript<Long> TASK;
    static {
        TASK = new DefaultRedisScript<>();
        TASK.setLocation(new ClassPathResource("lua/publish.lua"));
    }
    StringRedisTemplate template;
    void enqueue(){
        template.execute(
            TASK, Arrays.asList(someKey, EVENTS), value);
    }
}""",
    "Keys.java": """package tools;
class Keys {
  public static final String EVENTS = "events-log";
}""",
    "Reader.java": """package tools;
class Reader {
    static final String STREAM = Keys.EVENTS;
    StringRedisTemplate template;
    void poll(){
        template.opsForStream().read(StreamOffset.create(STREAM, offset));
    }
}""",
    "src/main/resources/lua/publish.lua": """-- redis.call("xadd", KEYS[1], "*", field, value)
redis.call('xadd', KEYS[2], '*', field, value)
""",
}


@unittest.skipUnless(parser_for("Java"), "requires optional Java parser")
class JavaTrace(unittest.TestCase):
    def test_compact_sibling_methods_share_a_line(self):
        d = snapshot(**{"A.java": "class A { void open(){ read(); } void read(){} }"})
        origin = ref(d, "A.java", "open")
        self.assertEqual(build_trace(d, origin)["edges"][0]["target"], ref(d, "A.java", "read"))

    def test_continuation_uses_the_chunk_containing_the_call_line(self):
        source = (
            "class A {\n  void go(){\n"
            + ("    // spacing\n" * 55)
            + "    finish();\n  }\n  void finish(){}\n}"
        )
        d = snapshot(**{"A.java": source})
        dst = ref(d, "A.java", "finish")
        site = build_trace(d, dst)["callers"][0]
        part = next(c for c in d["chunks"] if c["id"] == site["source"])
        self.assertFalse(part["fn"])
        self.assertEqual(site["line"], 58)
        self.assertLessEqual(part["start"], site["line"])
        self.assertGreaterEqual(part["end"], site["line"])

    def test_interface_resolution_depth_call_sites_and_reverse(self):
        d = snapshot(**SERVICE)
        root = ref(d, "Api.java", "dispatch")
        impl = ref(d, "Worker.java", "dispatch")
        finish = ref(d, "Worker.java", "finish")
        links = build_trace(d, root, 1)["edges"]
        self.assertEqual(len(links), 1)
        self.assertEqual(
            (links[0]["target"], links[0]["line"], links[0]["confidence"]), (impl, 8, "inferred")
        )
        self.assertEqual(links[0]["snippet"], "handler.dispatch(value);")
        result = build_trace(d, root)
        self.assertEqual(
            [(e["target"], e["line"], e["depth"]) for e in result["edges"]],
            [(impl, 8, 1), (finish, 5, 2), (finish, 6, 2)],
        )
        self.assertEqual([e["source"] for e in build_trace(d, finish)["callers"]], [impl, impl])

    def test_does_not_guess_multiple_implementations_or_overloads(self):
        d = snapshot(
            **SERVICE,
            **{
                "Other.java": """package core;
class Other implements Handler {
  public void dispatch(Object o) {}
}"""
            },
        )
        self.assertEqual(build_trace(d, ref(d, "Api.java", "dispatch"))["edges"], [])
        d = snapshot(
            **{
                "X.java": """class X {
  void f(int value) {}
  void f(String value) {}
  void g() { f(7); /* h(); */ unknown.h(); }
  void h() {}
}"""
            }
        )
        self.assertEqual(build_trace(d, ref(d, "X.java", "g"))["edges"], [])

    def test_script_and_stream_key_binding(self):
        d = snapshot(**SCRIPT)
        trigger = ref(d, "Writer.java", "enqueue")
        script = ref(d, "src/main/resources/lua/publish.lua")
        reader = ref(d, "Reader.java", "poll")
        result = build_trace(d, trigger)
        self.assertEqual(
            [(e["target"], e["kind"], e["confidence"]) for e in result["edges"]],
            [(script, "script", "direct"), (reader, "event", "inferred")],
        )
        self.assertEqual(len(result["edges"][1]["evidence"]), 4)
        parts = {c["id"]: c for c in d["chunks"]}
        for e in result["edges"]:
            for site in [dict(e, ref=e["source"]), *e["evidence"]]:
                part = parts[site["ref"]]
                self.assertTrue(part["start"] <= site["line"] <= part["end"])
                self.assertIn(site["snippet"], d["files"][part["file"]]["lines"][site["line"] - 1])

    def test_unbound_lua_key_and_commented_calls_never_link(self):
        path = "src/main/resources/lua/publish.lua"
        for body in [
            SCRIPT[path].replace("KEYS[2]", "KEYS[1]"),
            "--[[\n" + SCRIPT[path] + "]]\n",
            "print(\"redis.call('xadd', KEYS[2], '*', name, val)\")",
        ]:
            d = snapshot(**{**SCRIPT, path: body})
            self.assertEqual(build_trace(d, ref(d, path))["edges"], [])

    def test_rocket_topic_must_match(self):
        publisher = """class Publisher {
    RocketMQTemplate bus;
    void forward(){
        bus.syncSend(Channels.CHECKOUT, payload);
    }
}"""
        subscriber = """@RocketMQMessageListener(topic=Channels.CHECKOUT)
class Subscriber {
    public void onMessage(String payload) {}
}"""
        for name, expected in [("CHECKOUT", 1), ("OTHER", 0)]:
            d = snapshot(
                **{
                    "Publisher.java": publisher,
                    "Subscriber.java": subscriber.replace("CHECKOUT", name),
                }
            )
            root = ref(d, "Publisher.java", "forward")
            edges = build_trace(d, root)["edges"]
            self.assertEqual(len(edges), expected)
            if expected:
                self.assertEqual(edges[0]["target"], ref(d, "Subscriber.java", "onMessage"))
                self.assertEqual(edges[0]["confidence"], "inferred")
                self.assertEqual(edges[0]["kind"], "event")


class LocalTrace(unittest.TestCase):
    @unittest.skipUnless(parser_for("Python"), "requires optional Python parser")
    def test_local_calls_cycles_and_parameter_shadowing(self):
        d = snapshot(
            **{
                "main.py": """def first():
    second()
    another_module.third()
    # third()
    return "third()"
def second():
    first()
def third():
    return None
def shadow(third):
    third()
"""
            }
        )
        start = ref(d, "main.py", "first")
        self.assertEqual(
            [e["target"] for e in build_trace(d, start, 8)["edges"]],
            [ref(d, "main.py", "second"), start],
        )
        self.assertEqual(build_trace(d, ref(d, "main.py", "shadow"))["edges"], [])

    @unittest.skipUnless(parser_for("JavaScript"), "requires optional JavaScript parser")
    def test_javascript_calls_and_unknown_reference(self):
        d = snapshot(
            **{"tool.js": "function entry(){ return work(); }\nfunction work(){return 0;}"}
        )
        self.assertEqual(
            build_trace(d, ref(d, "tool.js", "entry"))["edges"][0]["target"],
            ref(d, "tool.js", "work"),
        )
        self.assertRaises(KeyError, build_trace, d, "missing")

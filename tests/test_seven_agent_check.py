"""seven.mjs seed's agent check (2026-12-20), against a stand-in for seven's page over CDP.

The check guards that seven's owner tier files every tool call for the gate. With the owner tier on (owner.tools user
or agent) the agent's major must be in the tested range (--agent-major, 8-10 by default); with it off, a major above
the range seeds and the answer carries untested_agent; below the lowest tested major nothing seeds. The stand-in is a
loopback CDP endpoint (an HTTP /json/version and a WebSocket) that answers seven.mjs's calls the way seven's page did
on 2026-11-18: one seven tab, an agent package.json, and the objects the seeder finds and sets. No browser, no SLICC.
"""
import base64
import hashlib
import json
import re
import shutil
import socket
import socketserver
import struct
import subprocess
import threading
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
WS_GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"


class FakeSevenPage(socketserver.ThreadingTCPServer):
    allow_reuse_address = True
    daemon_threads = True

    def __init__(self, agent: str):
        self.agent = agent
        self.methods: list[str] = []
        super().__init__(("127.0.0.1", 0), CdpHandler)

    @property
    def cdp(self) -> str:
        return f"http://127.0.0.1:{self.server_address[1]}"

    def answer(self, method: str, params: dict):
        self.methods.append(method)
        if method == "Target.getTargets":
            return {"targetInfos": [{"type": "page", "url": "https://seven.sliccy.ai/", "targetId": "t1"}]}
        if method == "Target.attachToTarget":
            return {"sessionId": "s1"}
        if method == "Runtime.queryObjects":
            return {"objects": {"objectId": "all"}}
        if method == "Runtime.callFunctionOn":
            return {"result": {"value": [1, 1, 1, 1]}}
        if method != "Runtime.evaluate":
            return {}
        e = params.get("expression", "")
        if e == "Object.prototype":
            return {"result": {"objectId": "proto"}}
        if "slicc-agent/package.json" in e:
            value = self.agent
        elif "store.connect" in e:
            value = {"status": "connected", "models": [["local/claude-slicc", 200000]], "others": []}
        elif "store.update" in e:
            value = "local/claude-slicc"
        elif "approvalPolicySet" in e:
            tier = re.search(r'tools: "(\w+)"', e).group(1)
            value = {"owner": {"tools": tier}, "sudo": {"tools": "user"}}
        else:
            value = True
        return {"result": {"value": value}}


class CdpHandler(socketserver.StreamRequestHandler):
    def handle(self):
        head = b""
        while b"\r\n\r\n" not in head:
            chunk = self.request.recv(4096)
            if not chunk:
                return
            head += chunk
        lines = head.split(b"\r\n\r\n", 1)[0].decode().split("\r\n")
        path = lines[0].split()[1]
        headers = {k.strip().lower(): v.strip() for k, v in (ln.split(":", 1) for ln in lines[1:] if ":" in ln)}
        if path == "/json/version":
            body = json.dumps({"webSocketDebuggerUrl": f"ws://127.0.0.1:{self.server.server_address[1]}/devtools/browser/x"}).encode()
            self.request.sendall(b"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nContent-Length: %d\r\n"
                                 b"Connection: close\r\n\r\n" % len(body) + body)
            return
        accept = base64.b64encode(hashlib.sha1((headers["sec-websocket-key"] + WS_GUID).encode()).digest()).decode()
        self.request.sendall(("HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
                              f"Sec-WebSocket-Accept: {accept}\r\n\r\n").encode())
        while True:
            msg = self.read_frame()
            if msg is None:
                return
            d = json.loads(msg)
            self.send_frame(json.dumps({"id": d["id"], "result": self.server.answer(d["method"], d.get("params", {}))}))

    def recv_exact(self, n: int) -> bytes:
        buf = b""
        while len(buf) < n:
            chunk = self.request.recv(n - len(buf))
            if not chunk:
                raise ConnectionError
            buf += chunk
        return buf

    def read_frame(self):
        try:
            b0, b1 = self.recv_exact(2)
            if b0 & 0x0F == 8:
                return None
            n = b1 & 0x7F
            if n == 126:
                n = struct.unpack(">H", self.recv_exact(2))[0]
            elif n == 127:
                n = struct.unpack(">Q", self.recv_exact(8))[0]
            mask = self.recv_exact(4) if b1 & 0x80 else b"\0\0\0\0"
            data = self.recv_exact(n)
        except (ConnectionError, OSError):
            return None
        return bytes(c ^ mask[i % 4] for i, c in enumerate(data)).decode()

    def send_frame(self, text: str):
        data = text.encode()
        n = len(data)
        head = bytes([0x81, n]) if n < 126 else bytes([0x81, 126]) + struct.pack(">H", n) if n < 65536 \
            else bytes([0x81, 127]) + struct.pack(">Q", n)
        try:
            self.request.sendall(head + data)
        except OSError:
            pass


@unittest.skipUnless(shutil.which("node"), "node is not installed")
class TheAgentCheck(unittest.TestCase):
    def seed(self, agent: str, tier: str, *extra: str) -> tuple[dict, list[str]]:
        page = FakeSevenPage(agent)
        threading.Thread(target=page.serve_forever, daemon=True).start()
        try:
            p = subprocess.run(["node", str(REPO / "seven.mjs"), "seed", "--cdp", page.cdp,
                                "--endpoint", "http://127.0.0.1:8660/t/x/v1", "--owner-tier", tier, "--timeout", "20",
                                *extra], capture_output=True, text=True, timeout=60)
        finally:
            page.shutdown()
            page.server_close()
        out = json.loads(p.stdout.strip().splitlines()[-1])
        if "Node 22" in out.get("error", ""):
            self.skipTest(out["error"])
        self.assertEqual(p.returncode, 0 if out["ok"] else 1)
        return out, page.methods

    def test_a_tested_major_seeds_with_the_owner_tier_on(self):
        for agent in ("8.1.1", "10.3.3"):
            out, _ = self.seed(agent, "user")
            self.assertTrue(out["ok"], out)
            self.assertEqual(out["agent"], agent)
            self.assertNotIn("untested_agent", out)
            self.assertEqual(out["policy"]["owner"], {"tools": "user"})

    def test_above_the_range_with_the_owner_tier_off_seeds_and_says_so(self):
        out, methods = self.seed("11.0.2", "off")
        self.assertTrue(out["ok"], out)
        self.assertEqual(out["untested_agent"], "11.0.2")
        self.assertEqual(out["policy"]["owner"], {"tools": "off"})
        self.assertIn("Runtime.queryObjects", methods)

    def test_above_the_range_with_the_owner_tier_on_ends_the_job_and_touches_nothing(self):
        for tier in ("user", "agent"):
            out, methods = self.seed("11.0.2", tier)
            self.assertFalse(out["ok"])
            self.assertIn("slicc-agent 11.0.2", out["error"])
            self.assertIn(f"owner.tools {tier}", out["error"])
            self.assertIn("8-10", out["error"])
            self.assertIn('"slicc": 6', out["error"])
            self.assertNotIn("Runtime.queryObjects", methods)

    def test_below_the_floor_nothing_seeds_whatever_the_tier(self):
        for tier in ("user", "off"):
            out, methods = self.seed("7.4.0", tier)
            self.assertFalse(out["ok"])
            self.assertIn("slicc-agent 7.4.0", out["error"])
            self.assertIn("8 or newer", out["error"])
            self.assertNotIn("Runtime.queryObjects", methods)

    def test_the_range_comes_from_agent_major(self):
        out, _ = self.seed("10.3.3", "user", "--agent-major", "8")
        self.assertFalse(out["ok"])
        self.assertIn("tested on slicc-agent 8.", out["error"])
        out, _ = self.seed("9.0.0", "user", "--agent-major", "8,10")
        self.assertFalse(out["ok"])
        out, _ = self.seed("12.1.0", "user", "--agent-major", "8,10-12")
        self.assertTrue(out["ok"], out)


if __name__ == "__main__":
    unittest.main()

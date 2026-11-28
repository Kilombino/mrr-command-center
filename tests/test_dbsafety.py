"""1.6.5: audit.db damaged while running ("file is not a database" every few seconds).

Cause: a Nostr relay socket (wss) was closed from another thread (alerts.publish closing its
Pool) while the relay's reader thread was inside recv(). The descriptor number was freed
while OpenSSL still held it; SQLite got that number for audit.db, OpenSSL read the database
as a TLS record, failed, and wrote its alert into it at offset 5 ('SQLit' + 0x17 0x03 0x03...).

These tests reproduce that sequence with the panel's own code against a local TLS relay, and
check the runtime recovery, the single-instance lock and the quiet network errors.

Run: python3 -m unittest discover -s tests
"""
import base64
import hashlib
import io
import json
import os
import socket
import sqlite3
import ssl
import sys
import tempfile
import threading
import time
import unittest
from contextlib import redirect_stderr
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
import audit  # noqa: E402
import dashboard  # noqa: E402
import mrr_bot  # noqa: E402
import nostr  # noqa: E402

CERT = os.path.join(HERE, "fixtures", "test-tls-cert.pem")
KEY = os.path.join(HERE, "fixtures", "test-tls-key.pem")
ROW = {"subscribed": True, "skey": "k", "worker": "w", "subbed_s": 1, "shares_accepted": 1, "vdiff": "1"}


class TlsRelay:
    """A WebSocket relay over TLS on 127.0.0.1 that only answers the handshake; poke() sends a
    text frame to every connection (what a real relay does when an event or NOTICE comes)."""

    def __init__(self):
        self.ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        self.ctx.load_cert_chain(CERT, KEY)
        self.ls = socket.socket()
        self.ls.bind(("127.0.0.1", 0))
        self.ls.listen(16)
        self.url = "wss://127.0.0.1:%d" % self.ls.getsockname()[1]
        self.conns = []
        threading.Thread(target=self._accept, daemon=True).start()

    def _accept(self):
        while True:
            try:
                c, _ = self.ls.accept()
            except OSError:
                return
            threading.Thread(target=self._serve, args=(c,), daemon=True).start()

    def _serve(self, c):
        try:
            c = self.ctx.wrap_socket(c, server_side=True)
            head = b""
            while b"\r\n\r\n" not in head:
                head += c.recv(4096)
            key = [l.split(":", 1)[1].strip() for l in head.decode().split("\r\n")
                   if l.lower().startswith("sec-websocket-key")][0]
            acc = base64.b64encode(hashlib.sha1((key + "258EAFA5-E914-47DA-95CA-C5AB0DC85B11").encode()).digest()).decode()
            c.sendall(("HTTP/1.1 101 OK\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
                       "Sec-WebSocket-Accept: %s\r\n\r\n" % acc).encode())
            self.conns.append(c)
        except Exception:
            pass

    def poke(self):
        for c in list(self.conns):
            try:
                c.sendall(bytes([0x81, 6]) + b'["x"]!')
            except Exception:
                pass

    def close(self):
        self.ls.close()
        for c in self.conns:
            try:
                c.close()
            except Exception:
                pass


def trusting_context(*a, **k):
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE
    return ctx


class RelayCloseTests(unittest.TestCase):
    def setUp(self):
        self.relay = TlsRelay()
        self.tmp = tempfile.TemporaryDirectory()
        p = mock.patch.object(nostr.ssl, "create_default_context", trusting_context)
        p.start()
        self.addCleanup(p.stop)

    def tearDown(self):
        self.relay.close()
        self.tmp.cleanup()

    def test_closing_a_pool_does_not_write_into_audit_db(self):
        """alerts.publish(): Pool closed by the alert thread, audit.db opened right after, the
        relay sends something. 1.6.4: 'SQLit\\x17\\x03\\x03…' and "file is not a database"."""
        for rnd in range(3):
            d = os.path.join(self.tmp.name, "r%d" % rnd)
            os.makedirs(d)
            a = audit.Audit(d, {"audit": {"db": os.path.join(d, "audit.db")}})
            a.record([ROW], 10)
            self.relay.conns.clear()
            pool = nostr.Pool([self.relay.url])
            t0 = time.time()
            while not all(r.open for r in pool.relays) and time.time() - t0 < 5:
                time.sleep(0.02)
            self.assertTrue(all(r.open for r in pool.relays))
            time.sleep(0.2)                      # the reader thread sits in recv()
            pool.close()
            time.sleep(0.05)
            held = sqlite3.connect(os.path.join(d, "audit.db"))
            held.execute("SELECT count(*) FROM samples").fetchone()
            self.relay.poke()
            for r in pool.relays:
                r.thread.join(5)
                self.assertFalse(r.thread.is_alive(), "the relay thread stops after close()")
            held.close()
            with open(os.path.join(d, "audit.db"), "rb") as f:
                self.assertEqual(f.read(16), b"SQLite format 3\x00")
            a.record([dict(ROW, shares_accepted=2)], 10)

    def test_close_only_shuts_down_and_the_reader_closes(self):
        r = nostr.Relay(self.relay.url)
        t0 = time.time()
        while not r.open and time.time() - t0 < 5:
            time.sleep(0.02)
        sock = r.ws.sock
        real, who = type(sock).close, []

        def spy(self_):
            who.append(threading.get_ident())
            return real(self_)
        with mock.patch.object(type(sock), "close", spy):
            r.close()
            r.thread.join(5)
        self.assertFalse(r.thread.is_alive())
        self.assertEqual(sock.fileno(), -1, "the socket ends closed...")
        self.assertNotIn(threading.get_ident(), who, "...but never from the thread that called Relay.close()")
        self.assertIn(r.thread.ident, who, "...by the relay's own reader thread")

    def test_close_waits_for_a_sender(self):
        """WebSocket.close() takes the write lock: no other thread is inside sendall() then."""
        r = nostr.Relay(self.relay.url)
        t0 = time.time()
        while not r.open and time.time() - t0 < 5:
            time.sleep(0.02)
        ws = r.ws
        ws.wlock.acquire()
        done = threading.Event()
        threading.Thread(target=lambda: (ws.close(), done.set()), daemon=True).start()
        self.assertFalse(done.wait(0.3), "close() waits while a frame is being written")
        ws.wlock.release()
        self.assertTrue(done.wait(3))
        r.close()
        r.thread.join(5)


class RecoveryTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = os.path.join(self.tmp.name, "audit.db")

    def tearDown(self):
        self.tmp.cleanup()

    def damage(self):
        with open(self.path, "r+b") as f:
            f.seek(5)
            f.write(b"\x17\x03\x03\x00\x13" + os.urandom(19))

    def test_damaged_at_runtime_recovers_once(self):
        a = audit.Audit(self.tmp.name, {"audit": {"db": self.path}})
        a.record([ROW], 10)
        self.damage()
        err = io.StringIO()
        with redirect_stderr(err):
            with self.assertRaises(sqlite3.DatabaseError):
                a.record([ROW], 10)          # the operation that finds it still fails...
            a.record([ROW], 10)              # ...the next ones work on a new database
            a.record([ROW], 10)
        self.assertEqual(err.getvalue().count("became damaged while running"), 1)
        aside = [f for f in os.listdir(self.tmp.name) if f.startswith("audit.db.corrupt-")]
        self.assertTrue(any(not f.endswith(("-wal", "-shm")) for f in aside))
        with sqlite3.connect(self.path) as c:
            self.assertEqual(c.execute("SELECT count(*) FROM samples").fetchone()[0], 2)
        self.assertEqual(len(a.recoveries), 1)

    def test_many_threads_one_recovery(self):
        a = audit.Audit(self.tmp.name, {"audit": {"db": self.path}})
        a.record([ROW], 10)
        self.damage()
        fails, oks = [], []
        err = io.StringIO()

        def work():
            for _ in range(20):
                try:
                    a.record([ROW], 10)
                    a.workers()
                    oks.append(1)
                except sqlite3.DatabaseError as e:
                    fails.append(str(e))
                time.sleep(0.005)
        with redirect_stderr(err):
            ts = [threading.Thread(target=work) for _ in range(8)]
            for t in ts:
                t.start()
            for t in ts:
                t.join(30)
        self.assertEqual(err.getvalue().count("became damaged while running"), 1)
        self.assertLessEqual(len(fails), 8)      # at most the operations in flight when it was found
        self.assertGreater(len(oks), 100)
        with open(self.path, "rb") as f:
            self.assertEqual(f.read(16), b"SQLite format 3\x00")

    def test_wal_and_shm_go_with_it_and_old_copies_are_pruned(self):
        a = audit.Audit(self.tmp.name, {"audit": {"db": self.path}})
        a.HEAL_EVERY = 0
        for i in range(5):
            a.record([ROW], 10)
            self.damage()
            with redirect_stderr(io.StringIO()):
                with self.assertRaises(sqlite3.DatabaseError):
                    a.record([ROW], 10)
            time.sleep(1.05)                     # distinct stamps
        mains = [f for f in os.listdir(self.tmp.name)
                 if f.startswith("audit.db.corrupt-") and not f.endswith(("-wal", "-shm"))]
        self.assertEqual(len(mains), audit.Audit.KEEP_DAMAGED)
        a.record([ROW], 10)

    def test_no_recovery_loop(self):
        a = audit.Audit(self.tmp.name, {"audit": {"db": self.path}})
        a.record([ROW], 10)
        err = io.StringIO()
        with redirect_stderr(err):
            for _ in range(3):
                self.damage()
                with self.assertRaises(sqlite3.DatabaseError):
                    a.record([ROW], 10)
        self.assertEqual(err.getvalue().count("became damaged while running"), 1, "one per HEAL_EVERY")

    def test_lock_errors_are_not_damage(self):
        self.assertFalse(audit.is_damaged(sqlite3.OperationalError("database is locked")))
        self.assertTrue(audit.is_damaged(sqlite3.DatabaseError("file is not a database")))
        self.assertTrue(audit.is_damaged(sqlite3.DatabaseError("database disk image is malformed")))

    def test_damaged_at_start_still_recovers(self):
        with open(self.path, "wb") as f:
            f.write(b"not sqlite at all" * 100)
        with redirect_stderr(io.StringIO()) as err:
            a = audit.Audit(self.tmp.name, {"audit": {"db": self.path}})
        self.assertIn("was damaged", err.getvalue())
        a.record([ROW], 10)


class ProcessTests(unittest.TestCase):
    def test_single_instance(self):
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, ".dashboard.lock")
            saved = dashboard._INSTANCE[0]
            try:
                f = dashboard.single_instance(p, wait=0)
                with open(p) as g:
                    self.assertEqual(g.read().strip(), str(os.getpid()))
                with redirect_stderr(io.StringIO()):
                    with self.assertRaises(SystemExit):
                        dashboard.single_instance(p, wait=0.3, sleep=0.1)
                f.close()
                dashboard.single_instance(p, wait=0).close()   # free again: taken at once
            finally:
                dashboard._INSTANCE[0] = saved

    def test_broken_pipe_is_quiet(self):
        srv = dashboard.Server(("127.0.0.1", 0), dashboard.Handler)
        try:
            err = io.StringIO()
            with redirect_stderr(err):
                try:
                    raise BrokenPipeError(32, "Broken pipe")
                except BrokenPipeError:
                    srv.handle_error(None, ("127.0.0.1", 1))
                try:
                    raise ConnectionResetError(104, "reset")
                except ConnectionResetError:
                    srv.handle_error(None, ("127.0.0.1", 1))
            self.assertEqual(err.getvalue(), "")
        finally:
            srv.server_close()

    def test_save_state_from_many_threads(self):
        """A dozen sparklines save MRR's state at once: no request may fail over the temp file."""
        with tempfile.TemporaryDirectory() as d, mock.patch.object(mrr_bot, "STATE_PATH", os.path.join(d, "state.json")):
            errs = []

            def work(i):
                for k in range(100):
                    try:
                        mrr_bot.save_state({"last_nonce": i * 1000 + k, "pad": "x" * 2000})
                    except Exception as e:      # noqa: BLE001
                        errs.append(e)
            ts = [threading.Thread(target=work, args=(i,)) for i in range(8)]
            for t in ts:
                t.start()
            for t in ts:
                t.join()
            self.assertEqual(errs, [])
            with open(os.path.join(d, "state.json")) as f:
                self.assertIn("last_nonce", json.load(f))
            self.assertEqual(os.listdir(d), ["state.json"])

    def test_log_once(self):
        mrr_bot._log_seen.clear()
        out = io.StringIO()
        for _ in range(50):
            mrr_bot.log_once("audit record failed", "file is not a database", out=out)
        self.assertEqual(out.getvalue().count("file is not a database"), 1)
        with mock.patch.object(mrr_bot.time, "time", return_value=time.time() + 700):
            mrr_bot.log_once("audit record failed", "file is not a database", out=out)
        self.assertIn("(repeated 49 times)", out.getvalue())


if __name__ == "__main__":
    unittest.main()

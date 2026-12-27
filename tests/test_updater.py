"""Tests for ongoing_updater against mock Sonarr, qBittorrent and Telegram servers.

Run: python3 -m unittest discover -s tests -v
"""
import ast
import copy
import importlib.util
import json
import os
import re
import socket
import struct
import sys
import tempfile
import threading
import unittest
import urllib.parse
from datetime import timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock

SCRIPT = Path(__file__).resolve().parent.parent / "ongoing_updater.py"
spec = importlib.util.spec_from_file_location("ongoing_updater", SCRIPT)
ou = importlib.util.module_from_spec(spec)
sys.modules["ongoing_updater"] = ou
spec.loader.exec_module(ou)

NOW = ou.utcnow()
TOPIC_A = "https://toloka.example/t100"
POSTER = "https://image.tmdb.org/t/p/original/poster.jpg"


def iso(dt):
    return dt.strftime("%Y-%m-%dT%H:%M:%S.1234567Z")  # 7 fraction digits, like .NET


class World:
    def __init__(self):
        self.series = {"id": 1, "title": "Test Show", "tmdbId": 12345,
                       "images": [{"coverType": "poster", "remoteUrl": POSTER}]}
        self.episodes = []
        self.history = []
        self.releases = []
        self.queue = []
        self.torrents = []
        self.grabbed = []
        self.searches = 0
        self.deleted_queue = []
        self.deleted_torrents = []
        self.on_grab = None
        self.telegram = []
        self.photo_fails = False
        self.button_fails = False
        self.qbit_modern = False  # login replies of qBittorrent 5.2+
        self.imports = []  # history records served by /history/since
        self.manual_files = []  # what Manual Import lists for a download
        self.commands = []
        self.on_command = None
        self.sonarr_language = 1  # id of the UI language
        self.seerr_locale = "en"  # None: Seerr answers with something else


def record_import(world, episode_ids, date=None, upgrade=False):
    """Simulate Sonarr importing episode files (what /history/since returns)."""
    when = iso(date or ou.utcnow())
    for eid in episode_ids:
        ep = next(e for e in world.episodes if e["id"] == eid)
        ep["hasFile"] = True
        if upgrade:
            world.imports.append({"eventType": "episodeFileDeleted", "episodeId": eid,
                                  "seriesId": 1, "date": when, "data": {"Reason": "Upgrade"}})
        world.imports.append({"eventType": "downloadFolderImported", "episodeId": eid,
                              "seriesId": 1, "date": when, "data": {},
                              "episode": {k: ep[k] for k in ("id", "seasonNumber",
                                                             "episodeNumber", "title")},
                              "series": world.series})


def make_episodes(files_upto, aired_upto, total=10, last_air=timedelta(days=1)):
    eps = []
    for n in range(1, total + 1):
        if n <= aired_upto:
            air = NOW - last_air - timedelta(weeks=aired_upto - n)
        else:
            air = NOW + timedelta(weeks=n - aired_upto)
        eps.append({"id": 100 + n, "seriesId": 1, "seasonNumber": 1, "episodeNumber": n,
                    "title": f"Episode {n}" if n != 7 else "TBA",
                    "airDateUtc": iso(air), "monitored": True, "hasFile": n <= files_upto})
    return eps


def make_handlers(world):
    class Json(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def _send(self, code, obj=None):
            body = b"" if obj is None else json.dumps(obj).encode()
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def _parse(self):
            u = urllib.parse.urlparse(self.path)
            return u.path, {k: v[0] for k, v in urllib.parse.parse_qs(u.query).items()}

    class Sonarr(Json):
        def _auth(self):
            if self.headers.get("X-Api-Key") != "key":
                self._send(401, {"error": "unauthorized"})
                return False
            return True

        def do_GET(self):
            if not self._auth():
                return
            path, q = self._parse()
            if path == "/api/v3/system/status":
                return self._send(200, {"version": "4.0.15.2941"})
            if path == "/api/v3/config/ui":
                return self._send(200, {"uiLanguage": world.sonarr_language})
            if path == "/api/v3/series/1":
                return self._send(200, world.series)
            if path == "/api/v3/wanted/missing":
                recs = [{**e, "series": {"title": world.series["title"]}} for e in world.episodes
                        if e["monitored"] and not e["hasFile"]
                        and ou.parse_dt(e["airDateUtc"]) <= ou.utcnow()]
                return self._send(200, {"page": 1, "totalRecords": len(recs), "records": recs})
            if path == "/api/v3/episode":
                return self._send(200, [e for e in world.episodes
                                        if e["seasonNumber"] == int(q["seasonNumber"])])
            if path == "/api/v3/history/series":
                return self._send(200, world.history)
            if path == "/api/v3/history/since":
                since = ou.parse_dt(q["date"])
                return self._send(200, [r for r in world.imports
                                        if ou.parse_dt(r["date"]) >= since])
            if path == "/api/v3/queue":
                return self._send(200, {"page": 1, "totalRecords": len(world.queue),
                                        "records": world.queue})
            if path == "/api/v3/manualimport":
                return self._send(200, [f for f in world.manual_files
                                        if f["downloadId"] == q["downloadId"]])
            if path == "/api/v3/release":
                world.searches += 1
                return self._send(200, world.releases)
            self._send(404)

        def do_POST(self):
            if not self._auth():
                return
            path, _ = self._parse()
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            if path == "/api/v3/release":
                world.grabbed.append(body)
                if world.on_grab:
                    world.on_grab(world, body)
                return self._send(200, body)
            if path == "/api/v3/command":
                world.commands.append(body)
                if world.on_command:
                    world.on_command(world, body)
                return self._send(201, {"id": 1, "name": body["name"]})
            self._send(404)

        def do_DELETE(self):
            if not self._auth():
                return
            path, q = self._parse()
            if path.startswith("/api/v3/queue/"):
                qid = int(path.rsplit("/", 1)[1])
                world.deleted_queue.append((qid, q))
                rec = next(r for r in world.queue if r["id"] == qid)
                world.queue = [r for r in world.queue if r["downloadId"] != rec["downloadId"]]
                return self._send(200)
            self._send(404)

    class QBit(Json):
        def _text(self, code, text="", cookie=None):
            body = text.encode()
            self.send_response(code)
            if cookie:
                self.send_header("Set-Cookie", cookie)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def _authed(self):
            return "=secret" in (self.headers.get("Cookie") or "")

        def do_GET(self):
            path, q = self._parse()
            if not self._authed():
                return self._text(403, "Forbidden")
            if path == "/api/v2/app/version":
                return self._text(200, "v5.0.4")
            if path == "/api/v2/torrents/info":
                ts = world.torrents
                if "hashes" in q:
                    hs = q["hashes"].split("|")
                    ts = [t for t in ts if t["hash"] in hs]
                if "category" in q:
                    ts = [t for t in ts if t["category"] == q["category"]]
                return self._text(200, json.dumps(ts))
            self._text(404)

        def do_POST(self):
            path, _ = self._parse()
            form = {k: v[0] for k, v in urllib.parse.parse_qs(
                self.rfile.read(int(self.headers["Content-Length"])).decode()).items()}
            if path == "/api/v2/auth/login":
                valid = form.get("username") == "admin" and form.get("password") == "pw"
                if world.qbit_modern:
                    if valid:
                        return self._text(204, cookie="QBT_SID_8080=secret; HttpOnly; path=/")
                    return self._text(401, "Unauthorized")
                if valid:
                    return self._text(200, "Ok.", cookie="SID=secret; HttpOnly; path=/")
                return self._text(200, "Fails.")
            if not self._authed():
                return self._text(403, "Forbidden")
            if path == "/api/v2/torrents/delete":
                world.deleted_torrents.append((form["hashes"], form["deleteFiles"]))
                world.torrents = [t for t in world.torrents if t["hash"] != form["hashes"]]
                return self._text(200)
            self._text(404)

    class Telegram(Json):
        def do_POST(self):
            path, _ = self._parse()
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            method = path.rsplit("/", 1)[1]
            if not path.startswith("/botTOKEN/"):
                return self._send(401, {"ok": False})
            if method == "sendPhoto" and world.photo_fails:
                return self._send(400, {"ok": False, "description": "wrong file identifier"})
            if world.button_fails and "reply_markup" in body:
                return self._send(400, {"ok": False, "description": "BUTTON_URL_INVALID"})
            world.telegram.append((method, body))
            self._send(200, {"ok": True})

    class Seerr(Json):
        def do_GET(self):
            if self.path == "/api/v1/settings/public" and world.seerr_locale is not None:
                return self._send(200, {"initialized": True, "locale": world.seerr_locale})
            self._send(200, ["a login page"])

    return Sonarr, QBit, Telegram, Seerr


OLD_TORRENT = {"hash": "aaaa1111", "name": "Test.Show.S01.1080p", "save_path": "/downloads/tv/",
               "content_path": "/downloads/tv/Test.Show.S01.1080p", "category": "tv-sonarr",
               "state": "uploading"}
OTHER_TORRENT = {"hash": "cccc3333", "name": "Other.Show.S02", "save_path": "/downloads/tv/",
                 "content_path": "/downloads/tv/Other.Show.S02", "category": "tv-sonarr",
                 "state": "uploading"}


def old_grab_history(group="UkrDub"):
    return [{"eventType": "grabbed", "downloadId": "AAAA1111", "episodeId": 101,
             "date": iso(NOW - timedelta(days=8)),
             "data": {"Guid": TOPIC_A, "NzbInfoUrl": TOPIC_A, "Size": "5000000000",
                      "PublishedDate": iso(NOW - timedelta(days=8)), "ReleaseGroup": group,
                      "TorrentInfoHash": "aaaa1111", "Indexer": "Toloka (Prowlarr)"}}]


def release(title, guid=TOPIC_A, size=6_000_000_000, eps=None, full=False,
            rejections=("Existing file on disk is of equal or higher preference: WEBDL-1080p v1",),
            protocol="torrent", published=timedelta(hours=12), indexer_id=5, group=None):
    return {"guid": guid, "infoUrl": guid, "indexerId": indexer_id, "indexer": "Toloka (Prowlarr)",
            "title": title, "fullSeason": full, "seasonNumber": 1, "releaseGroup": group,
            "episodeNumbers": list(eps or []), "protocol": protocol, "size": size,
            "publishDate": iso(NOW - published), "rejected": bool(rejections),
            "rejections": list(rejections), "downloadAllowed": True}


def default_on_grab(world, body):
    world.history.append({"eventType": "grabbed", "downloadId": "BBBB2222", "episodeId": 101,
                          "date": iso(ou.utcnow()),
                          "data": {"Guid": body["guid"], "Size": "6000000000"}})
    world.torrents.append({**OLD_TORRENT, "hash": "bbbb2222", "state": "checkingUP"})
    for ep in world.episodes:
        world.queue.append({"id": 900 + ep["episodeNumber"], "seriesId": 1,
                            "episodeId": ep["id"], "downloadId": "BBBB2222",
                            "status": "downloading", "trackedDownloadState": "downloading",
                            "trackedDownloadStatus": "ok"})


class Base(unittest.TestCase):
    def setUp(self):
        self.world = World()
        self.servers = [ThreadingHTTPServer(("127.0.0.1", 0), h)
                        for h in make_handlers(self.world)]
        for srv in self.servers:
            # The default poll interval makes each shutdown take half a second.
            threading.Thread(target=srv.serve_forever, args=(0.02,), daemon=True).start()
        s, q, t, self.seerr_port = (srv.server_port for srv in self.servers)
        self.tmp = tempfile.mkdtemp()
        os.environ.update({
            "SONARR_URL": f"http://127.0.0.1:{s}", "SONARR_API_KEY": "key",
            "QBIT_URL": f"http://127.0.0.1:{q}", "QBIT_USERNAME": "admin", "QBIT_PASSWORD": "pw",
            "TELEGRAM_API_URL": f"http://127.0.0.1:{t}", "TELEGRAM_BOT_TOKEN": "TOKEN",
            "TELEGRAM_CHAT_ID": "111", "SEERR_URL": "https://seerr.example",
            "STATE_FILE": os.path.join(self.tmp, "state.json"), "GRAB_WAIT_SECONDS": "3",
            "LANGUAGE": "en",
        })
        ou.set_language("en")
        for name in ("DRY_RUN", "OTHER_RELEASE_AFTER_HOURS", "NOTIFY_ALL_SEASONS",
                     "TELEGRAM_TOPIC_ID"):
            os.environ.pop(name, None)

    def tearDown(self):
        for srv in self.servers:
            srv.shutdown()
            srv.server_close()

    def ctx(self, dry_run=False):
        cfg = ou.Config()
        cfg.dry_run = dry_run
        return ou.Context(cfg, ou.Sonarr(cfg.sonarr_url, cfg.sonarr_key),
                          ou.QBittorrent(cfg.qbit_url, cfg.qbit_user, cfg.qbit_pass),
                          ou.load_state(cfg.state_file), poll_seconds=0.05,
                          telegram=ou.Telegram(cfg.telegram_api, cfg.telegram_token,
                                               cfg.telegram_chat_ids, cfg.telegram_topic_ids))


class UpdatedTorrentFlow(Base):
    def setUp(self):
        super().setUp()
        w = self.world
        w.episodes = make_episodes(files_upto=5, aired_upto=6)
        w.history = old_grab_history()
        w.torrents = [copy.deepcopy(OLD_TORRENT), copy.deepcopy(OTHER_TORRENT)]
        w.releases = [
            release("Other group S01E01-06 1080p", guid="https://x/t200", eps=range(1, 7),
                    rejections=("Not enough seeders: 0 (minimum 1)",
                                "Existing file on disk is of equal or higher preference: WEBDL-1080p v1")),
            release("Old group S01E01-05 1080p", guid="https://x/t300", eps=range(1, 6)),
            release("Usenet S01E06", guid="nzb1", eps=[6], protocol="usenet", rejections=()),
            release("Queued S01E01-06", guid="https://x/t400", eps=range(1, 7),
                    rejections=("Release in queue already meets cutoff: WEBDL-1080p",)),
            release("Test Show S01E01-06 of 10 1080p", eps=range(1, 7)),
        ]
        w.on_grab = default_on_grab

    def test_full_cycle(self):
        w = self.world
        ctx = self.ctx()
        ou.run_once(ctx)
        self.assertEqual(w.grabbed, [{"guid": TOPIC_A, "indexerId": 5}])
        self.assertEqual(w.deleted_torrents, [("aaaa1111", "false")])
        self.assertEqual([t["hash"] for t in w.torrents], ["cccc3333", "bbbb2222"])
        grab = ctx.state["grabs"][0]
        self.assertEqual(grab["download_id"], "bbbb2222")
        self.assertEqual(grab["target_numbers"], [6])
        self.assertTrue(grab["old_checked"])
        self.assertFalse(grab["queue_done"])
        with open(ctx.cfg.state_file) as fh:
            self.assertEqual(len(json.load(fh)["grabs"]), 1)

        # While downloading: no new search, no notification yet.
        searches = w.searches
        ou.run_once(self.ctx())
        self.assertEqual(w.searches, searches)
        self.assertEqual(len(w.grabbed), 1)
        self.assertEqual(w.telegram, [])

        # Sonarr imported E06; old episodes are "not an upgrade" -> import blocked.
        record_import(w, [106])
        for r in w.queue:
            r.update(status="completed", trackedDownloadState="importBlocked",
                     trackedDownloadStatus="warning")
        ctx2 = self.ctx()
        ou.run_once(ctx2)
        self.assertEqual(len(w.deleted_queue), 1)
        self.assertEqual(w.deleted_queue[0][1], {"removeFromClient": "false", "blocklist": "false"})
        self.assertEqual(w.queue, [])
        self.assertTrue(ctx2.state["grabs"][0]["done"])
        self.assertEqual(len(w.grabbed), 1)
        self.assertEqual(w.searches, searches)

        # One Telegram message with poster, episode title and a Seerr button.
        self.assertEqual(len(w.telegram), 1)
        method, body = w.telegram[0]
        self.assertEqual(method, "sendPhoto")
        self.assertEqual(body["chat_id"], "111")
        self.assertEqual(body["photo"], POSTER)
        self.assertIn("New episode: Test Show", body["caption"])
        self.assertIn("S01E06 — Episode 6", body["caption"])
        self.assertEqual(body["reply_markup"]["inline_keyboard"][0][0]["url"],
                         "https://seerr.example/tv/12345")

        # Nothing repeats on later passes.
        ou.run_once(self.ctx())
        self.assertEqual(len(w.telegram), 1)

    def test_dry_run_changes_nothing(self):
        w = self.world
        ctx = self.ctx(dry_run=True)
        with self.assertLogs("ongoing-updater", "INFO") as logs:
            ou.run_once(ctx)
        self.assertEqual(w.grabbed, [])
        self.assertEqual(w.deleted_torrents, [])
        self.assertFalse(os.path.exists(ctx.cfg.state_file))
        text = "\n".join(logs.output)
        self.assertIn("grabbing \"Test Show S01E01-06 of 10 1080p\"", text)
        self.assertIn("same tracker topic", text)
        self.assertIn("Not enough seeders", text)
        self.assertIn("Release in queue", text)

    def test_tracker_not_updated_yet(self):
        w = self.world
        w.releases = [release("Test Show S01E01-05 of 10", size=5_000_000_000, eps=range(1, 6)),
                      release("Test Show S01 1080p", size=5_010_000_000, full=True)]
        ou.run_once(self.ctx())
        self.assertEqual(w.grabbed, [])
        self.assertEqual(w.searches, 1)

    def test_skip_when_already_downloading(self):
        w = self.world
        w.queue = [{"id": 1, "episodeId": 106, "downloadId": "ZZZ", "status": "downloading",
                    "trackedDownloadState": "downloading"}]
        ou.run_once(self.ctx())
        self.assertEqual(w.searches, 0)

    def test_old_season_left_to_sonarr(self):
        w = self.world
        w.episodes = make_episodes(files_upto=9, aired_upto=10, last_air=timedelta(days=400))
        ou.run_once(self.ctx())
        self.assertEqual(w.searches, 0)


class ReleasePriority(Base):
    """Different releases of a season usually have different dubs."""

    def setUp(self):
        super().setUp()
        w = self.world
        w.episodes = make_episodes(files_upto=5, aired_upto=7)  # E06 and E07 missing
        w.history = old_grab_history(group="UkrDub")
        w.torrents = [copy.deepcopy(OLD_TORRENT)]
        w.on_grab = default_on_grab
        self.other = release("Other dub S01E01-07 1080p", guid="https://x/t900", eps=range(1, 8),
                             group="OtherDub")

    def test_same_topic_wins_even_with_fewer_episodes(self):
        w = self.world
        w.releases = [self.other, release("Test Show S01E01-06 of 10", eps=range(1, 7))]
        ou.run_once(self.ctx())
        self.assertEqual([g["guid"] for g in w.grabbed], [TOPIC_A])

    def test_other_release_never_taken_by_default(self):
        w = self.world
        w.releases = [self.other]
        with self.assertLogs("ongoing-updater", "INFO"):
            ou.run_once(self.ctx(dry_run=True))
        ou.run_once(self.ctx())
        self.assertEqual(w.grabbed, [])

    def test_other_release_after_timeout(self):
        w = self.world
        w.releases = [self.other]
        os.environ["OTHER_RELEASE_AFTER_HOURS"] = "48"  # E06 is ~8 days late
        ou.run_once(self.ctx())
        self.assertEqual([g["guid"] for g in w.grabbed], ["https://x/t900"])

    def test_other_release_timeout_not_reached(self):
        w = self.world
        w.episodes = make_episodes(files_upto=5, aired_upto=6)  # only E06, aired 1 day ago
        w.releases = [self.other]
        os.environ["OTHER_RELEASE_AFTER_HOURS"] = "48"
        ou.run_once(self.ctx())
        self.assertEqual(w.grabbed, [])

    def test_same_release_group_allowed(self):
        w = self.world
        w.releases = [release("UkrDub new topic S01E01-07", guid="https://x/t777",
                              eps=range(1, 8), group="UkrDub")]
        ou.run_once(self.ctx())
        self.assertEqual([g["guid"] for g in w.grabbed], ["https://x/t777"])


class FullSeasonTitles(Base):
    def setUp(self):
        super().setUp()
        self.world.on_grab = default_on_grab
        self.world.torrents = [copy.deepcopy(OLD_TORRENT)]

    def test_unparseable_pack_uses_publish_date(self):
        w = self.world
        w.episodes = make_episodes(files_upto=5, aired_upto=6)
        w.history = old_grab_history()
        w.releases = [release("Test Show Season 1 1080p", full=True)]
        ou.run_once(self.ctx())
        self.assertEqual(len(w.grabbed), 1)

    def test_unparseable_pack_published_before_episode(self):
        w = self.world
        w.episodes = make_episodes(files_upto=5, aired_upto=6)
        w.history = old_grab_history()
        w.releases = [release("Test Show Season 1 1080p", full=True, published=timedelta(days=2))]
        ou.run_once(self.ctx())
        self.assertEqual(w.grabbed, [])

    def test_fresh_request_of_ongoing_season(self):
        w = self.world
        w.torrents = []
        w.episodes = make_episodes(files_upto=0, aired_upto=3)
        w.releases = [release("Тест / Test Show / Сезон: 1 / Серии: 1-3 из 10 [2026, WEB-DL 1080p]",
                              guid="https://x/t500", full=True, rejections=("Full season pack",))]
        ctx = self.ctx()
        ou.run_once(ctx)
        self.assertEqual(w.grabbed, [{"guid": "https://x/t500", "indexerId": 5}])
        self.assertEqual(ctx.state["grabs"][0]["target_numbers"], [1, 2, 3])
        self.assertEqual(w.deleted_torrents, [])

        # Import happens; poster fails -> falls back to a text message listing all three.
        record_import(w, [101, 102, 103])
        w.photo_fails = True
        ou.run_once(self.ctx())
        self.assertEqual(len(w.telegram), 1)
        method, body = w.telegram[0]
        self.assertEqual(method, "sendMessage")
        self.assertIn("New episodes: Test Show", body["text"])
        for n in (1, 2, 3):
            self.assertIn(f"S01E0{n} — Episode {n}", body["text"])


class RangeSonarrMisreads(Base):
    """Prowlarr names Toloka torrents "(S1E1-2)", which Sonarr parses as E01 alone."""

    WEBDL = "Harry Potter (S1) (2026) WEB-DL 1080p Ukr/Eng | sub Ukr/Eng (S1E1-2)"

    def setUp(self):
        super().setUp()
        self.world.episodes = make_episodes(files_upto=1, aired_upto=2, total=8)
        self.world.on_grab = default_on_grab

    def rel(self, title=WEBDL, eps=(1,), **kwargs):
        return {**release(title, eps=eps, **kwargs), "quality": {"quality": {"id": 3}},
                "languages": [{"id": 30, "name": "Ukrainian"}]}

    def dry_run_log(self):
        with self.assertLogs("ongoing-updater", "INFO") as logs:
            ou.run_once(self.ctx(dry_run=True))
        return "\n".join(logs.output)

    def test_grab_names_every_episode_of_the_range(self):
        # Sonarr refuses to import an episode that the grab did not list.
        self.world.releases = [self.rel()]
        ctx = self.ctx()
        ou.run_once(ctx)
        self.assertEqual(self.world.grabbed, [{
            "guid": TOPIC_A, "indexerId": 5, "shouldOverride": True, "seriesId": 1,
            "episodeIds": [101, 102], "quality": {"quality": {"id": 3}},
            "languages": [{"id": 30, "name": "Ukrainian"}]}])
        self.assertEqual(ctx.state["grabs"][0]["target_numbers"], [2])

    def test_dry_run_explains(self):
        self.world.releases = [self.rel()]
        text = self.dry_run_log()
        self.assertIn("[Toloka (Prowlarr)] — fits: E02", text)
        self.assertIn("Sonarr saw only E01", text)

    def test_size_limit_is_scaled_to_the_real_episode_count(self):
        gib = 1024 ** 3
        for size, taken in ((14.1, True), (16.3, False)):  # limit for one episode is 7.9 GB
            with self.subTest(size=size):
                self.world.grabbed = []
                self.world.releases = [self.rel(size=int(size * gib), rejections=(
                    f"{size} GB is larger than maximum allowed 7.9 GB (for 62min)",))]
                ou.run_once(self.ctx())
                self.assertEqual(len(self.world.grabbed), int(taken))

    def test_other_rejections_still_count(self):
        self.world.releases = [self.rel(rejections=("WEBDL-2160p is not wanted in profile",))]
        self.assertIn("rejected: WEBDL-2160p is not wanted in profile", self.dry_run_log())
        ou.run_once(self.ctx())
        self.assertEqual(self.world.grabbed, [])

    def test_size_limit_stands_when_sonarr_counted_right(self):
        self.world.releases = [self.rel("Harry Potter S01E01-02 1080p", eps=(1, 2), rejections=(
            "16.3 GB is larger than maximum allowed 15.8 GB (for 2x 124min)",))]
        ou.run_once(self.ctx())
        self.assertEqual(self.world.grabbed, [])

    def test_not_a_range(self):
        ids = {n: 100 + n for n in range(1, 11)}
        for title in ("Show S01E01-1080p", "Show S01E01 - 10bit 1080p", "Show S01E01-10bit",
                      "Show S01E01-264", "Show (S2E1-2)", "Show S01E01 1080p"):
            with self.subTest(title=title):
                self.assertIsNone(ou.understated_episodes(self.rel(title), 1, ids))
        for title, last in (("Show (S1E1-2 of 8)", 2), ("Show S01E01-E04", 4), ("Show S1E1-S1E3", 3)):
            with self.subTest(title=title):
                self.assertEqual(ou.understated_episodes(self.rel(title), 1, ids),
                                 set(range(1, last + 1)))

    def test_unmatched_series_shows_sonarrs_reason(self):
        self.world.releases = [{**self.rel("Гаррі Поттер / Harry Potter (S1E1-2) (2026) 1080p",
                                           rejections=("Unknown Series",)), "downloadAllowed": False}]
        self.assertIn("Sonarr did not match it to the series: Unknown Series", self.dry_run_log())


class BlockedBySonarr(Base):
    """Sonarr grabbed "(S1E1-2)" itself, took it for E01 and refused the file of E02."""

    NAME = "Harry.Potter.S01.1080p.WEB-DL.Ukr.Eng"
    TITLE = "Harry Potter (S1E1-2) (2026) WEB-DL 1080p H.264 Ukr/Eng | sub Ukr/Eng (S1E1-2)"
    IMPORTED = "Episode file already imported at 12/25/2026 11:46:45"
    REFUSED = f"Episode 1x02 was not found in the grabbed release: {TITLE}"

    def setUp(self):
        super().setUp()
        w = self.world
        w.episodes = make_episodes(files_upto=1, aired_upto=2, total=8)
        w.torrents = [{**OLD_TORRENT, "name": self.NAME}]
        w.history = old_grab_history()
        w.history[0]["sourceTitle"] = self.TITLE
        w.manual_files = [self.file(1, self.IMPORTED), self.file(2, self.REFUSED)]
        self.block([self.IMPORTED], [self.REFUSED])
        w.on_command = self.imports_the_file

    def file(self, number, *reasons):
        return {"path": f"/downloads/tv/{self.NAME}/Harry.Potter.2026.S01E0{number}.mkv",
                "folderName": self.NAME, "series": {"id": 1}, "seasonNumber": 1,
                "episodes": [{"id": 100 + number}], "quality": {"quality": {"id": 3}},
                "languages": [{"id": 30}], "releaseGroup": None, "indexerFlags": 0,
                "releaseType": "singleEpisode", "downloadId": "AAAA1111",
                "rejections": [{"reason": r, "type": "permanent"} for r in reasons]}

    def block(self, *files):
        """The torrent is named like a season, so Sonarr queues it for all eight episodes."""
        messages = [{"title": "One or more episodes expected in this release were not imported "
                              "or missing from the release", "messages": []}]
        messages += [{"title": f"E{n}.mkv", "messages": m} for n, m in enumerate(files, 1)]
        self.world.queue = [
            {"id": 900 + n, "seriesId": 1, "seasonNumber": 1, "episodeId": 100 + n,
             "title": self.NAME, "downloadId": "AAAA1111", "status": "completed",
             "trackedDownloadState": "importBlocked", "trackedDownloadStatus": "warning",
             "statusMessages": messages} for n in range(1, 9)]

    def imports_the_file(self, world, body):
        ids = [i for f in body["files"] for i in f["episodeIds"]]
        record_import(world, ids)
        # Sonarr checks every rule, so the old complaint stays next to the new one.
        self.block([self.IMPORTED], [self.REFUSED, self.IMPORTED])

    def test_whole_story(self):
        w, ctx = self.world, self.ctx()
        ou.run_once(ctx)
        self.assertEqual(len(w.commands), 1)
        self.assertEqual((w.commands[0]["name"], w.commands[0]["importMode"]), ("ManualImport", "copy"))
        [sent] = w.commands[0]["files"]
        self.assertEqual(sent, {
            "path": f"/downloads/tv/{self.NAME}/Harry.Potter.2026.S01E02.mkv",
            "folderName": self.NAME, "seriesId": 1, "episodeIds": [102],
            "quality": {"quality": {"id": 3}}, "languages": [{"id": 30}], "releaseGroup": None,
            "indexerFlags": 0, "releaseType": "singleEpisode", "downloadId": "AAAA1111"})
        self.assertEqual((w.searches, w.deleted_queue), (0, []))

        # Next check: everything is on disk, so the entry goes and the torrent stays.
        ou.run_once(ctx, search=False)
        self.assertEqual(w.deleted_queue, [(901, {"removeFromClient": "false", "blocklist": "false"})])
        self.assertEqual((w.queue, w.deleted_torrents, len(w.commands)), ([], [], 1))

        # A week later the torrent is updated with E03.
        w.episodes[2]["airDateUtc"] = iso(NOW - timedelta(days=1))
        w.on_grab = default_on_grab
        w.releases = [release(self.TITLE.replace("E1-2", "E1-3"), eps=(1,))]
        ou.run_once(ctx)
        self.assertEqual([g["episodeIds"] for g in w.grabbed], [[101, 102, 103]])

    def test_dry_run_only_explains(self):
        ctx = self.ctx(dry_run=True)
        with self.assertLogs("ongoing-updater", "INFO") as logs:
            ou.run_once(ctx)
            ou.run_once(ctx, search=False)
        text = "\n".join(logs.output)
        self.assertEqual(text.count("would import E02"), 1)  # not at every check
        self.block([self.IMPORTED], [self.IMPORTED])
        with self.assertLogs("ongoing-updater", "INFO") as logs:
            ou.run_once(ctx, search=False)
        self.assertIn("would remove", "\n".join(logs.output))
        self.assertEqual((self.world.commands, self.world.deleted_queue), ([], []))

    def test_import_is_not_repeated_at_every_check(self):
        self.world.on_command = None  # Sonarr is still busy
        ctx = self.ctx()
        for _ in range(3):
            ou.run_once(ctx)
        self.assertEqual((len(self.world.commands), self.world.searches), (1, 0))

    def assert_untouched(self):
        ou.run_once(self.ctx(), search=False)
        self.assertEqual((self.world.commands, self.world.deleted_queue), ([], []))

    def test_title_must_include_the_episode(self):
        for title in ("Harry Potter S01E01 1080p", "Harry Potter (S2E1-2) 1080p", None):
            with self.subTest(title=title):
                self.world.history[0]["sourceTitle"] = title
                self.assert_untouched()

    def test_any_other_objection_is_left_to_the_user(self):
        self.world.manual_files[1] = self.file(2, self.REFUSED, "Not enough free space")
        self.assert_untouched()
        self.block([self.IMPORTED], ["Sample"])
        self.assert_untouched()
        self.block()
        self.assert_untouched()

    def test_unmonitored_episode_is_not_imported(self):
        self.world.episodes[1]["monitored"] = False
        self.assert_untouched()

    def test_unfinished_download_is_left_alone(self):
        for record in self.world.queue:
            record["status"] = "downloading"
        self.assert_untouched()

    def test_finished_season_is_left_to_sonarr(self):
        self.world.episodes = make_episodes(files_upto=1, aired_upto=8, total=8,
                                            last_air=timedelta(days=400))
        self.assert_untouched()

    def test_cleanup_can_be_turned_off(self):
        self.block([self.IMPORTED], [self.IMPORTED])
        with mock.patch.dict(os.environ, {"CLEANUP_QUEUE": "false"}):
            self.assert_untouched()


class QbittorrentLogin(Base):
    def test_every_version(self):
        for modern in (False, True):
            self.world.qbit_modern = modern
            with self.subTest(modern=modern):
                self.assertEqual(self.ctx().qbit.version(), "v5.0.4")
                os.environ["QBIT_PASSWORD"] = "WRONG"
                with self.assertRaisesRegex(ou.ApiError, "check QBIT_USERNAME"):
                    self.ctx().qbit.version()
                os.environ["QBIT_PASSWORD"] = "pw"


class DroppedConnections(Base):
    def serve(self, reset):
        """A server that takes the request and hangs up, as Sonarr does while starting."""
        srv = socket.create_server(("127.0.0.1", 0))
        self.addCleanup(srv.close)

        def loop():
            while True:
                try:
                    conn, _ = srv.accept()
                except OSError:
                    return
                conn.recv(65536)
                if reset:  # RST instead of FIN
                    conn.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, struct.pack("hh", 1, 0)
                                    if os.name == "nt" else struct.pack("ii", 1, 0))
                conn.close()

        threading.Thread(target=loop, daemon=True).start()
        return f"http://127.0.0.1:{srv.getsockname()[1]}"

    def test_all_clients_report_unreachable(self):
        for reset in (True, False):
            url = self.serve(reset)
            for name, call in (("sonarr", ou.Sonarr(url, "key").status),
                               ("qbit", ou.QBittorrent(url, "admin", "pw").version),
                               ("telegram", lambda: ou.Telegram(url, "T", ["1"]).send("hi"))):
                with self.subTest(client=name, reset=reset), self.assertRaises(ou.Unreachable):
                    call()

    def test_main_survives(self):
        os.environ["SONARR_URL"] = self.serve(reset=True)
        with mock.patch.dict(os.environ, {"STARTUP_WAIT_SECONDS": "0"}), \
                self.assertLogs("ongoing-updater", "ERROR") as logs:
            self.assertEqual(ou.main(["--once"]), 0)
        self.assertNotIn("Traceback", "\n".join(logs.output))

    def test_waits_for_a_starting_service(self):
        version = mock.Mock(side_effect=[ou.Unreachable("x"), ou.Unreachable("x"), "4.0"])
        with self.assertLogs("ongoing-updater", "INFO") as logs:
            ou.check_connection("Sonarr", version, 60, poll_seconds=0)
        self.assertEqual([r.levelname for r in logs.records], ["INFO", "INFO"])
        self.assertIn("Sonarr 4.0: connected", logs.output[-1])

    def test_does_not_wait_on_a_wrong_key(self):
        version = mock.Mock(side_effect=ou.ApiError("HTTP 401"))
        with self.assertLogs("ongoing-updater", "ERROR"):
            ou.check_connection("Sonarr", version, 60, poll_seconds=0)
        self.assertEqual(version.call_count, 1)

    def test_failed_search_is_repeated_at_the_next_check(self):
        with mock.patch.object(ou, "run_once", side_effect=[ou.Unreachable("x"), None, None]) as run, \
                mock.patch.object(ou.time, "sleep", side_effect=[None, None, KeyboardInterrupt]), \
                self.assertLogs("ongoing-updater", "INFO"), self.assertRaises(KeyboardInterrupt):
            ou.main([])
        self.assertEqual([c.kwargs["search"] for c in run.call_args_list], [True, True, False])


class Parsing(unittest.TestCase):
    def test_titles(self):
        cases = {
            "Test Show S01E01-06 of 10 1080p": set(range(1, 7)),
            "Шоу / Show / Сезон: 1 / Серии: 1-6 из 10 [2026, WEB-DL 1080p]": set(range(1, 7)),
            "Шоу (Сезон 1, серії 1-8 з 12) / Show (2026) WEB-DL 1080p": set(range(1, 9)),
            "Шоу (Сезон 1, 1-8 серії) 2026": set(range(1, 9)),
            "Show.S01E05.1080p.WEB": {5},
            "Show S01E01-E04 1080p": set(range(1, 5)),
            "Show S01E01-S01E04": set(range(1, 5)),
            "Шоу [1-4 из 8] 2026": set(range(1, 5)),
            "Шоу [1-4 of ??]": set(range(1, 5)),
            "Шоу, Серия 3 из 10": {3},
            "Show S01 1080p [2025-2026]": set(),
            "Show S01 2025-2026 серии": set(),
            "Show S01E01-1080p": set(),
            "Show Season 1 Complete": set(),
        }
        for title, expected in cases.items():
            with self.subTest(title=title):
                self.assertEqual(ou.parse_title_episodes(title), expected)

    def test_rejections(self):
        cfg = ou.Config()
        ok = ["Existing file on disk is of equal or higher preference: WEBDL-1080p v1",
              "Existing file on disk has a equal or higher Custom Format score: 0",
              "Existing file meets cutoff: WEBDL-1080p",
              "Not a Custom Format upgrade for existing episode file(s)",
              "Full season pack",
              "Existing file on disk and Quality Profile 'HD' does not allow upgrades"]
        bad = ["Release in queue already meets cutoff: WEBDL-1080p",
               "Grab event in history already meets cutoff: WEBDL-1080p",
               "Release is blocklisted", "Not enough seeders: 0 (minimum 1)",
               "Unknown Series", "Language is not wanted in profile"]
        for r in ok:
            self.assertTrue(ou.is_overridable(r, cfg), r)
        for r in bad:
            self.assertFalse(ou.is_overridable(r, cfg), r)

    def test_parse_dt(self):
        self.assertIsNotNone(ou.parse_dt("2026-10-09T12:34:56.1234567Z"))
        self.assertIsNotNone(ou.parse_dt("2026-10-09T12:34:56Z"))
        self.assertIsNone(ou.parse_dt(None))

    def test_message_escapes_html(self):
        text, poster, button = ou.build_episode_message(
            {"title": "Tom & Jerry <3"}, 2, [{"episodeNumber": 4, "title": "A < B"}], "")
        self.assertIn("Tom &amp; Jerry &lt;3", text)
        self.assertIn("S02E04 — A &lt; B", text)
        self.assertIsNone(poster)
        self.assertIsNone(button)


class Notifications(Base):
    """Which imports produce a Telegram message."""

    def setUp(self):
        super().setUp()
        self.world.episodes = make_episodes(files_upto=5, aired_upto=6)  # E07-E10 still ahead

    def baseline(self):
        ou.run_once(self.ctx(), search=False)  # first start: remember "now", announce nothing

    def test_import_before_first_start_is_not_announced(self):
        record_import(self.world, [106], date=NOW - timedelta(hours=1))
        self.baseline()
        ou.run_once(self.ctx(), search=False)
        self.assertEqual(self.world.telegram, [])

    def test_episode_grabbed_by_sonarr_itself_is_announced(self):
        self.baseline()
        record_import(self.world, [106])
        ou.run_once(self.ctx(), search=False)
        self.assertEqual(len(self.world.telegram), 1)
        self.assertIn("S01E06 — Episode 6", self.world.telegram[0][1]["caption"])
        ou.run_once(self.ctx(), search=False)
        self.assertEqual(len(self.world.telegram), 1)  # never twice

    def test_finished_season_left_to_seerr(self):
        self.world.episodes = make_episodes(files_upto=9, aired_upto=10)
        self.baseline()
        record_import(self.world, [110])  # the finale
        ou.run_once(self.ctx(), search=False)
        self.assertEqual(self.world.telegram, [])

    def test_finished_season_with_notify_all(self):
        os.environ["NOTIFY_ALL_SEASONS"] = "true"
        self.world.episodes = make_episodes(files_upto=9, aired_upto=10)
        self.baseline()
        record_import(self.world, [110])
        ou.run_once(self.ctx(), search=False)
        self.assertEqual(len(self.world.telegram), 1)

    def test_upgrade_is_not_announced(self):
        self.baseline()
        record_import(self.world, [105], upgrade=True)
        ou.run_once(self.ctx(), search=False)
        self.assertEqual(self.world.telegram, [])

    def test_telegram_down_retries_later(self):
        self.baseline()
        record_import(self.world, [106])
        os.environ["TELEGRAM_BOT_TOKEN"] = "WRONG"
        with self.assertLogs("ongoing-updater", "WARNING"):
            ou.run_once(self.ctx(), search=False)
        self.assertEqual(self.world.telegram, [])
        os.environ["TELEGRAM_BOT_TOKEN"] = "TOKEN"
        ou.run_once(self.ctx(), search=False)
        self.assertEqual(len(self.world.telegram), 1)

    def test_check_without_search_does_not_hit_tracker(self):
        self.baseline()
        ou.run_once(self.ctx(), search=False)
        self.assertEqual(self.world.searches, 0)


class TelegramFallback(Base):
    def test_invalid_button_url_falls_back_to_plain_text(self):
        self.world.button_fails = True
        self.ctx().telegram.send("hi", "https://img/x.jpg", ("Відкрити", "http://localhost:5055/tv/1"))
        self.assertEqual(len(self.world.telegram), 1)
        method, body = self.world.telegram[0]
        self.assertEqual(method, "sendMessage")
        self.assertNotIn("reply_markup", body)

    def test_all_attempts_fail_raises(self):
        os.environ["TELEGRAM_BOT_TOKEN"] = "WRONG"
        with self.assertRaises(ou.ApiError):
            self.ctx().telegram.send("hi")


class TelegramTopics(Base):
    def sent_to(self, chats, topics):
        self.world.telegram = []
        os.environ.update({"TELEGRAM_CHAT_ID": chats, "TELEGRAM_TOPIC_ID": topics})
        self.ctx().telegram.send("hi", "https://img/x.jpg")
        return [(b["chat_id"], b.get("message_thread_id", "General")) for _, b in self.world.telegram]

    def test_topic_of_each_chat(self):
        cases = [("-100", "42", [("-100", 42)]),
                 ("-100", "", [("-100", "General")]),
                 ("-100", "1", [("-100", "General")]),  # Telegram rejects the id of General
                 ("-100,-200", "42", [("-100", 42), ("-200", "General")]),
                 ("-100, -200", ", 7", [("-100", "General"), ("-200", 7)]),
                 ("-100", "42,43", [("-100", 42)])]
        for chats, topics, expected in cases:
            with self.subTest(chats=chats, topics=topics):
                self.assertEqual(self.sent_to(chats, topics), expected)

    def test_wrong_topic_id_is_reported(self):
        with self.assertLogs("ongoing-updater", "WARNING") as logs:
            self.assertEqual(self.sent_to("-100", "OnGoing"), [("-100", "General")])
        self.assertIn("OnGoing", logs.output[0])

    def test_simpler_message_stays_in_the_topic(self):
        self.world.photo_fails = self.world.button_fails = True
        os.environ["TELEGRAM_TOPIC_ID"] = "42"
        self.ctx().telegram.send("hi", "https://img/x.jpg", ("Відкрити", "http://localhost/tv/1"))
        [(method, body)] = self.world.telegram
        self.assertEqual((method, body["message_thread_id"]), ("sendMessage", 42))


class Languages(Base):
    def setUp(self):
        super().setUp()
        self.addCleanup(ou.set_language, "en")
        os.environ["LANGUAGE"] = ""
        os.environ["SEERR_URL"] = f"http://127.0.0.1:{self.seerr_port}"

    def detected(self, seerr, sonarr, state=None):
        self.world.seerr_locale, self.world.sonarr_language = seerr, sonarr
        cfg, state = ou.Config(), {} if state is None else state
        with self.assertLogs("ongoing-updater", "INFO") as logs:
            ou.update_language(cfg, ou.Sonarr(cfg.sonarr_url, cfg.sonarr_key), state, announce=True)
        return ou.tr("Open in Seerr"), logs.output[-1]

    def test_follows_seerr_then_sonarr_then_english(self):
        en, es, uk = "Open in Seerr", "Abrir en Seerr", "Відкрити в Seerr"
        cases = [("uk", 1, uk, "Seerr"), ("es_MX", 30, es, "Seerr"), ("en", 30, uk, "Sonarr"),
                 ("en", 3, es, "Sonarr"), ("en", 34, es, "Sonarr"), ("de", 3, es, "Sonarr"),
                 ("en", 1, en, "LANGUAGE"), ("de", 4, en, "LANGUAGE"), (None, 1, en, "LANGUAGE")]
        for seerr, sonarr, text, source in cases:
            with self.subTest(seerr=seerr, sonarr=sonarr):
                got, line = self.detected(seerr, sonarr)
                self.assertEqual(got, text)
                self.assertIn(source, line)

    def test_app_that_is_down_does_not_change_the_language(self):
        state = {}
        self.detected("uk", 1, state)
        self.assertEqual(ou.load_state(os.environ["STATE_FILE"])["language"], "uk")
        self.assertEqual(self.detected(None, 3, state)[0], "Відкрити в Seerr")
        self.assertEqual(self.detected("en", 1, state)[0], "Open in Seerr")  # changed in Seerr

    def test_no_seerr(self):
        os.environ["SEERR_URL"] = ""
        self.assertEqual(self.detected("uk", 3)[0], "Abrir en Seerr")

    def test_setting_wins(self):
        self.world.seerr_locale = "uk"
        os.environ["LANGUAGE"] = "es"
        with self.assertLogs("ongoing-updater", "INFO") as logs:
            self.assertEqual(ou.main(["--once"]), 0)
        text = "\n".join(logs.output)
        self.assertIn("No faltan episodios", text)
        self.assertNotRegex(text, "[\u0400-\u04ff]")

    def test_whole_run_in_the_language_of_seerr(self):
        self.world.seerr_locale = "uk"
        with self.assertLogs("ongoing-updater", "INFO") as logs:
            self.assertEqual(ou.main(["--once"]), 0)
        self.assertIn("Мова: українська (як у Seerr)", "\n".join(logs.output))
        self.assertIn("Пропущених серій немає", "\n".join(logs.output))

    def test_unsupported_setting_is_reported(self):
        os.environ["LANGUAGE"] = "de"
        with self.assertLogs("ongoing-updater", "WARNING") as logs:
            ou.main(["--once"])
        self.assertIn('LANGUAGE: "de" is not supported (en, es, uk)', logs.output[0])

    def test_language_codes(self):
        cases = {"uk": "uk", "UA": "uk", "es-ES": "es", "es_MX": "es", "en_US:en": "en",
                 " EN ": "en", "de": "", "auto": "", "": ""}
        for value, code in cases.items():
            with self.subTest(value):
                self.assertEqual(ou.language_code(value), code)

    def test_telegram_message(self):
        for code, title, button in (("en", "New episode: Show", "Open in Seerr"),
                                    ("es", "Nuevo episodio: Show", "Abrir en Seerr"),
                                    ("uk", "Нова серія: Show", "Відкрити в Seerr")):
            ou.set_language(code)
            text, _, link = ou.build_episode_message({"title": "Show", "tmdbId": 1}, 1,
                                                     [{"episodeNumber": 2}], "https://seerr")
            self.assertIn(title, text)
            self.assertEqual(link[0], button)

    def test_every_message_has_every_translation(self):
        used, bare = set(), []
        for node in ast.walk(ast.parse(SCRIPT.read_text(encoding="utf-8"))):
            if not isinstance(node, ast.Call) or not node.args:
                continue
            name = getattr(node.func, "id", None) or getattr(node.func, "attr", None)
            first = node.args[0]
            if name == "tr":
                self.assertIsInstance(first, ast.Constant, f"line {node.lineno}: not a plain text")
                used.add(first.value)
            elif name in ("info", "warning", "error", "exception", "debug", "detail"):
                text = first.value if isinstance(first, ast.Constant) else "text"
                if not isinstance(first, ast.Call) and re.search(
                        r"[^\W\d_]", re.sub(r"S%02d|%[sdr]|sonarr-ongoing-updater", "", text)):
                    bare.append(f"line {node.lineno}: {text}")
        self.assertEqual(bare, [], "log messages without tr()")
        self.assertEqual(used, set(ou.TRANSLATIONS))
        for english, translations in ou.TRANSLATIONS.items():
            self.assertEqual({"en", *translations}, set(ou.LANGUAGES), english)
            for text in translations.values():
                self.assertEqual(re.findall("%.", text), re.findall("%.", english), text)


class Cli(Base):
    def test_main_once_dry_run(self):
        self.world.episodes = make_episodes(files_upto=5, aired_upto=6)
        self.world.releases = [release("Test Show S01E01-06 of 10 1080p", eps=range(1, 7))]
        with self.assertLogs("ongoing-updater", "INFO"):
            rc = ou.main(["--once", "--dry-run"])
        self.assertEqual(rc, 0)
        self.assertEqual(self.world.grabbed, [])
        self.assertEqual(self.world.searches, 1)

    def test_missing_config(self):
        os.environ["SONARR_API_KEY"] = ""
        with self.assertLogs("ongoing-updater", "ERROR"):
            self.assertEqual(ou.main(["--once"]), 2)


if __name__ == "__main__":
    unittest.main(verbosity=2)

#!/usr/bin/env python
"""End-to-end test of the SQLite/shim deploy: spin up a fresh instance, upload a
couple of battles, drain the queue, tick the crons, and assert the pages show
the right data via the ``api=1`` JSON. Run: ``python test_e2e.py`` (exit != 0 on
failure). In-process via Flask's test client -- no sockets, no sleeping.
"""
import json
import logging
import os
import re
import subprocess
import sys
import tempfile
import time

# Fresh throwaway DB BEFORE importing the app (gae_shim reads this at import).
_tmp = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
_tmp.close()
os.environ["LITERUMBLE_DB"] = _tmp.name

import wsgi_local  # noqa: E402  (imports gae_shim first, starts background threads)
import background   # noqa: E402
import store        # noqa: E402
import structures   # noqa: E402
import UploadedResults  # noqa: E402
from google.appengine.api import taskqueue  # noqa: E402  (the shim)

app = wsgi_local.app
client = app.test_client()

GAME = "TestRumble"

# Each battle gets its own time, as the server discards a result it has already queued
_last_time_ms = [0]


def battle_time_ms():
    _last_time_ms[0] = max(_last_time_ms[0] + 1, int(time.time() * 1000))
    return _last_time_ms[0]


def make_battle(fname, sname, fscore, sscore, game=GAME, settings="", when=None):
    """A minimal valid /UploadedResults body (a 1v1 battle, A-vs-B), fought at `when` (default now)."""
    fields = {
        "client": "1.13.0", "version": "1", "game": game,
        "rounds": "35", "field": "1000x1000", "melee": "NO", "teams": "NO",
        "fname": fname, "sname": sname,
        "fscore": str(fscore), "sscore": str(sscore),
        "fbulletd": str(fscore // 2), "sbulletd": str(sscore // 2),
        "fsurvival": "35" if fscore >= sscore else "0",
        "ssurvival": "0" if fscore >= sscore else "35",
        "user": "tester", "time": str(battle_time_ms() if when is None else int(when * 1000)),
    }
    return "&".join("%s=%s" % kv for kv in fields.items()) + settings


def upload(fname, sname, fscore, sscore, game=GAME, settings=""):
    r = client.post("/UploadedResults", data=make_battle(fname, sname, fscore, sscore, game, settings))
    body = r.get_data(as_text=True)
    assert r.status_code == 200 and "OK" in body, (r.status_code, body)
    assert "added to queue" in body, "upload not accepted: " + body
    return body


def battles(game):
    """The battles of the Alpha-Bravo pairing, which unlike a bot's total never drops when an opponent retires."""
    for pairing in store.load_pairings(game, "Alpha"):
        if pairing.Name == "Bravo":
            return int(pairing.Battles)
    return 0


def get_json(path):
    r = client.get(path)
    assert r.status_code == 200, (path, r.status_code)
    return json.loads(r.get_data(as_text=True))


def main():
    structures._selfcheck()

    # This is one cumulative flow: each scenario's GIVEN is the state the ones
    # above it left behind (a fresh empty DB seeded battle by battle).

    # === Scenario: uploaded battles produce a ranking ===
    # GIVEN a fresh empty rumble
    # WHEN Alpha beats Bravo twice and the queue + crons run
    upload("Alpha", "Bravo", 60, 40)
    upload("Alpha", "Bravo", 65, 35)
    background.drain()
    for path in ("/RumbleStats?regen=1", "/RumbleStats?regen=1&theme=dark",
                 "/", "/?theme=dark"):
        background.tick(path)
    ranks = get_json("/Rankings?game=%s&api=1" % GAME)
    by_name = {b["name"]: b for b in ranks}
    # THEN both bots appear, winner ranked first with the higher APS
    assert set(by_name) == {"Alpha", "Bravo"}, by_name
    assert by_name["Alpha"]["APS"] > by_name["Bravo"]["APS"], ranks
    assert by_name["Alpha"]["APS"] > 50 and by_name["Bravo"]["APS"] < 50, ranks
    assert int(by_name["Alpha"]["battles"]) == 2, by_name["Alpha"]
    assert int(by_name["Alpha"]["pairings"]) == 1, by_name["Alpha"]
    assert ranks[0]["name"] == "Alpha", "winner should rank first: %s" % ranks

    # === Scenario: bot details expose the pairing ===
    # GIVEN Alpha and Bravo have fought
    # WHEN Alpha's details are requested
    detail = get_json("/BotDetails?game=%s&name=Alpha&api=1" % GAME)
    opps = {p["name"]: p for p in detail["pairingsList"]}
    # THEN the pairing vs Bravo is present with the correct sign
    assert detail["name"] == "Alpha" and detail["APS"] > 50, detail
    assert "Bravo" in opps, detail
    assert opps["Bravo"]["APS"] > 50, opps["Bravo"]

    # === Scenario: batch ranking flips the accuracy flag ===
    # GIVEN a rumble whose batch scores are not yet accurate
    # WHEN the hourly-queue cron and a write=true batch run
    accurate_before = structures.Rumble.get_by_key_name(GAME).BatchScoresAccurate
    background.tick("/QueueHourlyBatchRankings")
    taskqueue.add(url="/BatchRankings", payload="write=true")
    background.drain()
    accurate_after = structures.Rumble.get_by_key_name(GAME).BatchScoresAccurate
    ranks = get_json("/Rankings?game=%s&api=1" % GAME)
    # THEN the flag flips and the ranking order is preserved
    assert accurate_before is False, accurate_before
    assert accurate_after is True, accurate_after
    assert ranks[0]["name"] == "Alpha", "batch must not break ranking: %s" % ranks

    # === Scenario: comparing two bots against a shared opponent ===
    # GIVEN Alpha and Bravo each also fought Charlie
    upload("Alpha", "Charlie", 55, 45)
    upload("Bravo", "Charlie", 52, 48)
    background.drain()
    # WHEN the comparison page loads both bots' details
    page = client.get("/BotCompare?game=%s&bota=Alpha&botb=Bravo" % GAME).get_data(as_text=True)
    assert "BotDetails?api=1" in page, page[:200]
    a, b = (json.loads(client.get("/BotDetails?api=1&game=%s&name=%s" % (GAME, n)).get_data(as_text=True))
            for n in ("Alpha", "Bravo"))
    # THEN Charlie is a common opponent, carrying its own rumble score
    common = {p["name"] for p in a["pairingsList"]} & {p["name"] for p in b["pairingsList"]}
    assert "Charlie" in common, common
    charlie = [p for p in a["pairingsList"] if p["name"] == "Charlie"][0]
    assert 0 <= charlie["oppAPS"] <= 100 and 0 <= charlie["oppSurvival"] <= 100, charlie

    # === Scenario: the server recommends a priority battle ===
    # GIVEN all three bots are paired and one pairing has zero sample variance
    upload("Alpha", "Bravo", 60, 40)
    upload("Alpha", "Bravo", 60, 40)
    background.drain()
    # WHEN a further battle is uploaded, picking up the queued recommendation
    body = upload("Alpha", "Charlie", 55, 45)
    background.drain()
    # THEN the response leads with a [BotA,BotB] pairing of two distinct bots
    assert body.startswith("["), "no priority battle returned: %r" % body
    pair = body[1:body.index("]")].split(",")
    known = {"Alpha", "Bravo", "Charlie"}
    assert len(pair) == 2 and pair[0] != pair[1], body
    assert set(p.replace("_", " ") for p in pair) <= known, body

    # === Scenario: data survives across processes ===
    # GIVEN battles written to the SQLite file
    # WHEN a separate process opens its own connection and reads them back
    code = ("import gae_shim, store;"
            "a=store.load_score('%s', 'Alpha');"
            "b=store.load_score('%s', 'Bravo');"
            "print(a.APS, b.APS)" % (GAME, GAME))
    out = subprocess.check_output(
        [sys.executable, "-c", code],
        env={**os.environ, "LITERUMBLE_DB": _tmp.name}, text=True).split()
    aps_a, aps_b = float(out[0]), float(out[1])
    # THEN it sees the same scores
    assert aps_a > aps_b and aps_a > 50, out

    # === Scenario: retiring an old participant ===
    # GIVEN Delta 1.0 has entered the rumble (request names underscore spaces)
    upload("Delta 1.0", "Alpha", 30, 70)
    upload("Delta 1.0", "Charlie", 40, 60)
    background.drain()
    present_before = any(b["name"] == "Delta 1.0"
                         for b in get_json("/Rankings?game=%s&api=1" % GAME))

    def alpha_opps():
        d = get_json("/BotDetails?game=%s&name=Alpha&api=1" % GAME)
        return {p["name"] for p in d["pairingsList"]}
    paired_before = "Delta 1.0" in alpha_opps()
    # WHEN it is removed
    removal = client.post(
        "/RemoveOldParticipant", data="version=1&game=%s&name=Delta_1.0&dummy=NA\n" % GAME
    ).get_data(as_text=True)
    present_after = any(b["name"] == "Delta 1.0"
                        for b in get_json("/Rankings?game=%s&api=1" % GAME))
    # THEN it was present, is acknowledged retired, and is gone from the ranking
    assert present_before, "Delta should have entered the rumble"
    assert "retired" in removal, removal
    assert not present_after, "Delta should be gone after retirement"

    # === Scenario: a retired opponent drops out of pairing views ===
    # GIVEN Delta was Alpha's opponent and is now retired
    # WHEN Alpha's pairings are read
    # THEN Delta was listed before removal and is gone after
    assert paired_before, "Delta should have been one of Alpha's pairings"
    assert "Delta 1.0" not in alpha_opps(), "retired Delta must not show in Alpha's pairings"

    # === Scenario: a retired bot can still be compared by typing its name ===
    # GIVEN Delta is retired but both it and Alpha fought Charlie
    # WHEN Delta's name is entered on the comparison page
    cmp_retired = client.get(
        "/BotDetails?api=1&game=%s&name=Delta%%201.0" % GAME).get_data(as_text=True)
    # THEN its details load with their shared opponent
    assert "ERROR" not in cmp_retired, cmp_retired[:200]
    assert "Charlie" in [p["name"] for p in json.loads(cmp_retired)["pairingsList"]], cmp_retired[:400]
    # AND a name that never fought here is still rejected
    cmp_bogus = client.get(
        "/BotDetails?api=1&game=%s&name=Nope%%209.9" % GAME).get_data(as_text=True)
    assert "ERROR" in cmp_bogus, cmp_bogus[:200]

    # === Scenario: a retired bot keeps its details page ===
    # GIVEN Delta is retired but its pairings against Charlie survived
    # WHEN Delta's details page is opened
    det_retired = client.get(
        "/BotDetails?game=%s&name=Delta 1.0" % GAME).get_data(as_text=True)
    det_json = get_json("/BotDetails?game=%s&name=Delta 1.0&api=1" % GAME)
    # THEN it renders, listing the opponents it still has history against, with
    # its own stats rebuilt from those pairings
    assert "ERROR" not in det_retired, det_retired[:200]
    assert "Charlie" in det_retired, det_retired[:400]
    assert det_json["pairings"] > 0 and det_json["battles"] > 0, det_json
    assert 0.0 <= float(det_json["APS"]) <= 100.0, det_json
    # AND a name that never fought here is still rejected
    det_bogus = client.get(
        "/BotDetails?game=%s&name=Nope 9.9" % GAME).get_data(as_text=True)
    assert "ERROR" in det_bogus, det_bogus[:200]

    # === Scenario: HTML pages render (light and dark theme) ===
    # GIVEN bots exist (the api=1 JSON branches are asserted above); the
    # landing/stats pages show the rumble name, the ranking pages show the bot
    pages = {
        "/": GAME, "/RumbleStats": GAME,
        "/Rankings?game=%s" % GAME: "Alpha",
        "/BotDetails?game=%s&name=Alpha" % GAME: "Alpha",
    }
    for path, needle in pages.items():
        for p in (path, path + ("&" if "?" in path else "?") + "theme=dark"):
            # WHEN the page is fetched in this theme
            html = client.get(p).get_data(as_text=True)
            # THEN its expected content is present
            assert needle in html, "%s missing %s:\n%s" % (p, needle, html[:200])

    # === Scenario: sorting by a column ===
    # GIVEN the ranking and details pages, each with a sort link per column
    def sort_links(path):
        html = client.get(path).get_data(as_text=True)
        return set(re.findall(r'href="((?:Rankings|BotDetails)\?[^"]*order=[^"]*)"', html.replace("&amp;", "&")))
    rank_links = sort_links("/Rankings?game=%s" % GAME)
    detail_links = sort_links("/BotDetails?game=%s&name=Alpha" % GAME)
    # WHEN every sort link is followed
    # THEN each sorts (incl. Latest Battle and the Opponent columns via their attrs)
    assert len(rank_links) >= 10 and len(detail_links) >= 10, (rank_links, detail_links)
    for link in rank_links | detail_links | sort_links("/BotDetails?game=%s&name=Alpha&order=Name" % GAME):
        assert client.get("/" + link).status_code == 200, link
    # AND a leading '-' flips the order
    def first_bot(path):
        return re.search(r'BotDetails\?game=%s&amp;name=(\w+)' % GAME, client.get(path).get_data(as_text=True)).group(1)
    assert first_bot("/Rankings?game=%s&order=APS" % GAME) == "Alpha"
    assert first_bot("/Rankings?game=%s&order=-APS" % GAME) != "Alpha"
    # AND an unknown column is a bad request, while the APIs ignore order
    assert client.get("/Rankings?game=%s&order=Latest+Battle" % GAME).status_code == 400
    assert client.get("/BotDetails?game=%s&name=Alpha&order=bogus" % GAME).status_code == 400
    assert get_json("/Rankings?game=%s&api=1&order=bogus" % GAME) == get_json("/Rankings?game=%s&api=1" % GAME)
    assert get_json("/BotDetails?game=%s&name=Alpha&api=1&order=-bogus" % GAME) == get_json(
        "/BotDetails?game=%s&name=Alpha&api=1" % GAME)

    # === Scenario: RatingsFile feed for roborumble (RATINGS.URL) ===
    # GIVEN bots exist and Delta has been retired
    # WHEN the plain-text ratings feed is fetched (`name=APS,battles,latest`),
    # and once more without the required version
    txt = client.get("/RatingsFile?game=%s&version=1" % GAME).get_data(as_text=True)
    ratings = {}
    for line in txt.splitlines():
        if not line:
            continue
        name, rest = line.split("=", 1)
        ratings[name] = float(rest.split(",")[0])
    no_version = client.get("/RatingsFile?game=%s" % GAME).get_data(as_text=True)
    # THEN active bots are listed, the retired one absent, and version is required
    assert "Alpha" in ratings and ratings["Alpha"] > 50, txt
    assert "Delta_1.0" not in ratings, "retired bot should be gone:\n" + txt
    assert "VERSION" in no_version, no_version

    # === Scenario: cron endpoints are loopback/header protected ===
    # GIVEN a cron-only endpoint
    # WHEN it is hit without, then with, the App Engine cron header
    without_header = client.get("/FetchParseFlags").status_code
    with_header = client.get(
        "/FetchParseFlags", headers={"X-Appengine-Cron": "true"}).status_code
    # THEN it is rejected, then allowed
    assert without_header == 403, without_header
    assert with_header == 200, with_header

    # === Scenario: a rumble stored before these settings existed has them off ===
    # GIVEN a stored rumble without the settings
    # WHEN it is read
    old = structures.Rumble._from_row("OldRumble", {"Name": "OldRumble"})
    # THEN both settings are off
    assert old.HideNames is False and old.ClearData is False, old

    # === Scenario: an upload without the settings works as before ===
    # GIVEN a rumble with the settings off
    before = battles(GAME)
    # WHEN an upload without the settings arrives
    upload("Alpha", "Bravo", 60, 40)
    background.drain()
    # THEN it counts
    assert battles(GAME) == before + 1, battles(GAME)

    # === Scenario: a single upload from a client without a username ===
    # GIVEN a result from the default user
    default_user = make_battle("Alpha", "Bravo", 60, 40).replace("user=tester", "user=Put_Your_Name_Here")
    # WHEN it is uploaded on its own
    lines = client.post("/UploadedResults", data=default_user).get_data(as_text=True).splitlines()
    background.drain()
    # THEN the answer reminds the user, on a line of its own
    assert any(line.startswith("OK. Alpha vs Bravo added to queue in ") for line in lines), lines
    assert "Please set your username in /robocode/roborumble/{rumblename}.txt!" in lines, lines

    # === Scenario: a single upload of an old result ===
    # GIVEN a result fought two days ago
    before = battles(GAME)
    # WHEN it is uploaded on its own
    body = client.post("/UploadedResults", data=make_battle(
        "Alpha", "Bravo", 60, 40, when=time.time() - 2 * 86400)).get_data(as_text=True)
    background.drain()
    # THEN it is refused, and does not count
    assert body == "OK. ERROR: your uploaded data is more than 24 hours old!", body
    assert battles(GAME) == before, battles(GAME)

    # === Scenario: several results in one batch upload ===
    # GIVEN a priority battle waiting for this rumble
    before = battles(GAME)
    structures.global_dict[GAME + "|queue"].append("[Alpha,Charlie]\n")
    old = make_battle("Alpha", "Bravo", 60, 40, when=time.time() - 2 * 86400)
    unreadable = make_battle("Alpha", "Bravo", 60, 40).replace("time=", "time=x")
    overflowing = make_battle("Alpha", "Bravo", 60, 40).replace("time=", "time=" + "9" * 400)
    # WHEN two good results, an old one, two unreadable ones and a blank line
    # arrive in one request, the last line ending as the client ends it
    body = "\n".join([make_battle("Alpha", "Bravo", 60, 40), old, "",
                      unreadable, make_battle("Alpha", "Bravo", 61, 39), overflowing]) + "\r\n"
    logging.disable(logging.ERROR)  # each unreadable result logs an expected error
    r = client.post("/UploadedResultsBatch", data=body)
    logging.disable(logging.NOTSET)
    lines = r.get_data(as_text=True).splitlines()
    background.drain()
    # THEN each result gets a numbered answer, and the good ones count
    assert r.status_code == 200, (r.status_code, lines)
    assert "1: OK. Alpha vs Bravo added to queue" in lines, lines
    assert "2: OK. ERROR: your uploaded data is more than 24 hours old!" in lines, lines
    assert "3: OK. ERROR: the result could not be read." in lines, lines
    assert "4: OK. Alpha vs Bravo added to queue" in lines, lines
    assert "5: OK. ERROR: the result could not be read." in lines, lines
    assert battles(GAME) == before + 2, battles(GAME)
    # AND the priority battle is on a line of its own, as /UploadedResults sends it
    assert "[Alpha,Charlie]" in lines, lines
    # AND the username notice comes only for the default user
    assert not any("Please set your username" in line for line in lines), lines

    # === Scenario: a batch from a client without a username ===
    # GIVEN two results from the default user
    default = [make_battle("Alpha", "Bravo", 60, 40).replace("user=tester", "user=Put_Your_Name_Here")
               for _ in range(2)]
    # WHEN they arrive in one request
    lines = client.post("/UploadedResultsBatch", data="\n".join(default)).get_data(as_text=True).splitlines()
    background.drain()
    # THEN the notice comes once
    assert sum("Please set your username" in line for line in lines) == 1, lines

    # === Scenario: a batch of the largest allowed size ===
    # GIVEN the battles so far
    before = battles(GAME)
    # WHEN as many results as allowed arrive in one request
    r = client.post("/UploadedResultsBatch", data="\n".join(
        [make_battle("Alpha", "Bravo", 60, 40) for _ in range(UploadedResults.MAX_BATCH_SIZE)]))
    lines = r.get_data(as_text=True).splitlines()
    background.drain()
    # THEN all of them count
    assert r.status_code == 200, (r.status_code, lines)
    assert sum("added to queue" in line for line in lines) == UploadedResults.MAX_BATCH_SIZE, lines
    assert "%d: OK. Alpha vs Bravo added to queue" % UploadedResults.MAX_BATCH_SIZE in lines, lines
    assert battles(GAME) == before + UploadedResults.MAX_BATCH_SIZE, battles(GAME)

    # === Scenario: a result uploaded again is not counted twice ===
    # GIVEN a result that has been uploaded on its own, as the client sends it
    before = battles(GAME)
    again = make_battle("Alpha", "Bravo", 60, 40)
    upload_body = again + "\r\n"
    first = client.post("/UploadedResults", data=upload_body).get_data(as_text=True)
    # WHEN the same result is uploaded again on its own, and in a batch
    second = client.post("/UploadedResults", data=upload_body).get_data(as_text=True)
    lines = client.post("/UploadedResultsBatch", data=again).get_data(as_text=True).splitlines()
    background.drain()
    # THEN only the first counts, and the others are answered as discarded with OK
    assert "added to queue" in first, first
    assert second == "OK. Duplicate battle discarded.", second
    assert "1: OK. Duplicate battle discarded." in lines, lines
    assert battles(GAME) == before + 1, battles(GAME)

    # === Scenario: the same battle counts once in each competition ===
    # GIVEN a battle uploaded to this rumble
    other = "OtherRumble"
    # WHEN the same battle is uploaded to another rumble
    lines = client.post("/UploadedResultsBatch", data=again.replace("game=" + GAME, "game=" + other)
                        ).get_data(as_text=True).splitlines()
    background.drain()
    # THEN it counts there too
    assert "1: OK. Alpha vs Bravo added to queue" in lines, lines
    assert battles(other) == 1, battles(other)

    # === Scenario: a result that could not be queued can be uploaded again ===
    # GIVEN the queue refuses a result
    before = battles(GAME)
    refused = make_battle("Alpha", "Bravo", 60, 40)
    real_add = taskqueue.add

    def failing_add(*args, **kwargs):
        raise taskqueue.Error("queue failed")
    taskqueue.add = failing_add
    try:
        failed = client.post("/UploadedResults", data=refused).get_data(as_text=True)
    finally:
        taskqueue.add = real_add
    # WHEN it is uploaded again
    retried = client.post("/UploadedResults", data=refused).get_data(as_text=True)
    background.drain()
    # THEN it is taken the second time
    assert "Task queue error" in failed, failed
    assert "added to queue" in retried, retried
    assert battles(GAME) == before + 1, battles(GAME)

    # === Scenario: a batch that fails on the server can be sent again ===
    # GIVEN the queue fails unexpectedly on the second result of a batch
    before = battles(GAME)
    batch = "\n".join(make_battle("Alpha", "Bravo", 60, 40) for _ in range(2))
    calls = []

    def add_failing_second(*args, **kwargs):
        calls.append(1)
        if len(calls) == 2:
            raise RuntimeError("unexpected")
        return real_add(*args, **kwargs)
    taskqueue.add = add_failing_second
    logging.disable(logging.ERROR)  # the failed request logs an expected error
    try:
        failed = client.post("/UploadedResultsBatch", data=batch)
    finally:
        taskqueue.add = real_add
        logging.disable(logging.NOTSET)
    # WHEN the client sends the whole batch again
    lines = client.post("/UploadedResultsBatch", data=batch).get_data(as_text=True).splitlines()
    background.drain()
    # THEN the request failed, so the client kept the results, and each counts once
    assert failed.status_code == 500, failed.status_code
    assert "1: OK. Duplicate battle discarded." in lines, lines
    assert "2: OK. Alpha vs Bravo added to queue" in lines, lines
    assert battles(GAME) == before + 2, battles(GAME)

    # === Scenario: an empty or too large batch is refused ===
    # GIVEN the battles so far
    before = battles(GAME)
    # WHEN an empty batch and one result too many arrive
    empty = client.post("/UploadedResultsBatch", data="\n")
    too_many = client.post("/UploadedResultsBatch", data="\n".join(
        [make_battle("Alpha", "Bravo", 60, 40) for _ in range(UploadedResults.MAX_BATCH_SIZE + 1)]))
    background.drain()
    # THEN both are refused, and nothing counts
    assert empty.status_code == 400, empty.status_code
    assert too_many.status_code == 413, too_many.status_code
    assert "OK" not in too_many.get_data(as_text=True), too_many.get_data(as_text=True)
    assert battles(GAME) == before, battles(GAME)

    # The rejected uploads below log an expected config-mismatch error each.
    logging.disable(logging.ERROR)
    # === Scenario: a rumble with the settings off rejects results with them on ===
    # GIVEN the same rumble
    before = battles(GAME)
    # WHEN uploads with either setting on arrive, the first as the client sends it
    upload("Alpha", "Bravo", 60, 40, settings="&hidenames=YES\n")
    upload("Alpha", "Bravo", 60, 40, settings="&cleardata=YES")
    background.drain()
    # THEN neither counts
    assert battles(GAME) == before, battles(GAME)

    # === Scenario: a new rumble takes the settings from its first upload ===
    # GIVEN no rumble called HiddenRumble
    # WHEN the first upload has both settings on, as the client sends it
    both = "&cleardata=YES&hidenames=YES\r\n"
    upload("Alpha", "Bravo", 60, 40, game="HiddenRumble", settings=both)
    background.drain()
    # THEN the rumble has them on, and the battle counts
    hidden = structures.Rumble.get_by_key_name("HiddenRumble")
    assert hidden.HideNames is True and hidden.ClearData is True, hidden
    assert battles("HiddenRumble") == 1, battles("HiddenRumble")

    # === Scenario: a rumble with the settings on only takes results with them on ===
    # GIVEN that rumble
    # WHEN uploads with no settings, or only one of them, arrive
    upload("Alpha", "Bravo", 60, 40, game="HiddenRumble")
    upload("Alpha", "Bravo", 60, 40, game="HiddenRumble", settings="&hidenames=YES\n")
    upload("Alpha", "Bravo", 60, 40, game="HiddenRumble", settings="&cleardata=YES")
    background.drain()
    # THEN they do not count, but one with both on does
    assert battles("HiddenRumble") == 1, battles("HiddenRumble")
    upload("Alpha", "Bravo", 61, 39, game="HiddenRumble", settings=both)
    background.drain()
    assert battles("HiddenRumble") == 2, battles("HiddenRumble")

    # === Scenario: markup in an uploaded name is refused ===
    # GIVEN a battle whose bot name carries a script tag
    # WHEN it is uploaded
    evil = "x.Evil<script>alert(1)</script> 1.0"
    r = client.post("/UploadedResults", data=make_battle(evil, "Bravo", 60, 40, game="EvilRumble"))
    background.drain()
    # THEN it is rejected as plain text and no rumble is created
    assert "illegal characters in fname" in r.get_data(as_text=True), r.get_data(as_text=True)
    assert r.mimetype == "text/plain", r.mimetype
    assert structures.Rumble.get_by_key_name("EvilRumble") is None

    # === Scenario: names already stored with markup are escaped on every page ===
    # GIVEN markup in rumble, bot and uploader names that got past the upload check
    raw_game = "Evil<i>Rumble</i>"
    real_check, structures.unsafe_name = structures.unsafe_name, lambda s: False
    try:
        client.post("/UploadedResults", data=make_battle(evil, "Bravo", 60, 40, game=raw_game)
                    .replace("user=tester", "user=<b>u</b>"))
        background.drain()
    finally:
        structures.unsafe_name = real_check
    background.tick("/QueueHourlyBatchRankings")
    background.drain()
    # WHEN each HTML page is rendered
    # THEN no raw tag from the data reaches it
    for path in ["/Rankings?game=" + raw_game, "/BotDetails?game=%s&name=Bravo" % raw_game,
                 "/BotDetails?game=%s&name=x.Evil<script>alert(1)</script>%%201.0" % raw_game,
                 "/RumbleStats?regen=1", "/", "/ClusterMap?game=" + raw_game]:
        html = client.get(path).get_data(as_text=True)
        for tag in ("<script>alert", "<i>Rumble", "<b>u</b>"):
            assert tag not in html, (path, tag)

    # === Scenario: a GET cannot retire a bot ===
    r = client.get("/RemoveOldParticipant?version=1&game=%s&name=Alpha" % GAME)
    assert r.status_code == 405, r.status_code
    logging.disable(logging.NOTSET)

    print("test_e2e OK")


if __name__ == "__main__":
    try:
        main()
    finally:
        for suffix in ("", "-wal", "-shm"):
            try:
                os.unlink(_tmp.name + suffix)
            except OSError:
                pass

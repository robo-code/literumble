#!/usr/bin/env python
import datetime
import hashlib
import json
import logging
import threading
import time
from collections import OrderedDict, deque

from flask import request
from google.appengine.api import taskqueue
from google.appengine.runtime import apiproxy_errors

import structures
from structures import global_dict

# The most results one /UploadedResultsBatch request may carry.
MAX_BATCH_SIZE = 100

DEFAULT_USER_NOTICE = "Please set your username in /robocode/roborumble/{rumblename}.txt!"

# The results queued within the last day, as results older than that are refused
# anyway, so a result that a client uploads again is not counted twice, e.g. when
# the answer to an upload was lost. Kept in memory, so a restart forgets them.
_QUEUED_KEPT_SECONDS = 24 * 60 * 60
_queued = OrderedDict()  # key of a result -> time it was queued, oldest first
_queued_lock = threading.Lock()


def _parse(line):
    """The fields of one result in the client's ``key=value&key=value`` format."""
    results = {}
    for pair in line.split('&'):
        ab = pair.split('=')
        if ab is not None and len(ab) == 2:
            results[ab[0]] = ab[1]
    return results


def _uploads_allowed(now):
    uploads_allowed = global_dict.get("uploads allowed", None)
    uploads_allowed_expired = global_dict.get("uploads allowed check time", None)
    if uploads_allowed is None or uploads_allowed_expired is None or now > uploads_allowed_expired:
        tq = taskqueue.Queue()
        tqs_r = tq.fetch_statistics_async()
        tqs = tqs_r.get_result()
        last_min = tqs.executed_last_minute
        if last_min is None or last_min <= 250:
            last_min = 250
        tasks = tqs.tasks
        if tasks is None:
            tasks = 0
        backlog = float(tasks) / last_min
        uploads_allowed = backlog < 5
        global_dict["uploads allowed"] = uploads_allowed
        global_dict["uploads allowed check time"] = now + datetime.timedelta(1. / (24 * 60))
    return uploads_allowed


def _pop_priority_battle(rumble):
    """The next battle the server wants run in this rumble, or None."""
    rq_name = rumble + "|queue"
    try:
        rumble_queue = global_dict[rq_name]
    except KeyError:
        logging.info("No queue for rumble " + rumble + ", adding one!")
        global_dict[rq_name] = deque()
        return None
    try:
        prio_string = rumble_queue.pop()
    except IndexError:
        return None
    logging.info("sending back priority battle: " + prio_string + ", " + rumble)
    return prio_string


def _result_key(results):
    """The same for a result uploaded again, also when one upload ends a value with a line break."""
    fields = json.dumps({k: v.strip() for k, v in results.items()}, sort_keys=True)
    return hashlib.sha1(fields.encode("utf-8")).digest()


def _claim(key):
    """Remembers a result about to be queued. Returns False if it was queued before."""
    now = time.time()
    with _queued_lock:
        while _queued:
            oldest_key, queued_at = next(iter(_queued.items()))
            if queued_at > now - _QUEUED_KEPT_SECONDS:
                break
            del _queued[oldest_key]
        if key in _queued:
            return False
        _queued[key] = now
        return True


def _release(key):
    """Forgets a result that could not be queued after all, so it can be uploaded again."""
    with _queued_lock:
        _queued.pop(key, None)


def _queue_result(results):
    """Queues one result. Returns (accepted, message, priority battle or None)."""
    bad = [k for k in ("game", "fname", "sname", "user")
           if structures.unsafe_name(results.get(k, ""))]
    if bad:
        logging.info("Unsafe characters in " + ",".join(bad) + ", discarding")
        return False, "OK. ERROR: illegal characters in " + ", ".join(bad) + ", battle discarded.", None

    client = results.get("client", "ERROR")
    version = results.get("version", "ERROR")
    rumble = results.get("game", None)
    bota = results.get("fname", None)
    botb = results.get("sname", None)
    bota_name = botb_name = ""
    if bota and botb:
        bota_name = bota.split(" ")[0].split(".")[-1]
        botb_name = botb.split(" ")[0].split(".")[-1]

    now = structures.utcnow()
    battleTimeStr = results.get("time", None)
    if battleTimeStr is None:
        logging.info("No timestamp, discarding " + bota_name + " vs " + botb_name)
        return False, "OK. ERROR: your uploaded data has no timestamp! Please update your RoboRumble client.", None
    battleTime = structures.utc_from_ms(battleTimeStr)
    logging.info("Uploaded battle run at " + str(battleTime))
    if battleTime < now - datetime.timedelta(1):
        logging.info("Old data uploaded, discarding " + bota_name + " vs " + botb_name + " fought at " + str(battleTime))
        return False, "OK. ERROR: your uploaded data is more than 24 hours old!", None

    if not _uploads_allowed(now):
        logging.info("Queue full, discarding " + bota_name + " vs " + botb_name)
        return False, "OK. Queue full," + bota_name + " vs " + botb_name + " discarded.", None

    if (version in structures.allowed_versions
            and client in structures.allowed_clients
            and rumble is not None
            and bota is not None
            and botb is not None):
        key = _result_key(results)
        if not _claim(key):
            logging.info("Discarding repeated battle: " + bota_name + " vs " + botb_name)
            return False, "OK. Duplicate battle discarded.", None
        try:
            taskqueue.add(url='/HandleQueuedResults', payload=json.dumps(results), headers={'X-AppEngine-FailFast': 'True'})
            logging.info("adding " + bota_name + " vs " + botb_name)
        except apiproxy_errors.OverQuotaError:
            _release(key)
            logging.info("discarding " + bota_name + " vs " + botb_name + " via error")
            return False, "OK. Queue full," + bota_name + " vs " + botb_name + " discarded.", None
        except taskqueue.Error:
            _release(key)
            return False, "OK. Task queue error," + bota_name + " vs " + botb_name + " discarded.", None
        except BaseException:
            _release(key)
            raise

        prio_string = _pop_priority_battle(rumble)
        return True, "OK. " + bota_name + " vs " + botb_name + " added to queue", prio_string

    logging.info("version: " + client)
    return False, "OK. CLIENT NOT SUPPORTED. Use one of: " + str(structures.allowed_clients) + ", not " + client, None


def _elapsed_ms(starttime):
    return str(int(round((time.time() - starttime) * 1000)))


def uploaded_results():
    starttime = time.time()
    results = _parse(request.get_data(as_text=True))

    accepted, message, prio_string = _queue_result(results)
    if not accepted:
        return message

    out = []
    if prio_string:
        out.append(prio_string)
    out.append(message)
    out.append(" in " + _elapsed_ms(starttime) + "ms")
    if results.get("user") == "Put_Your_Name_Here":
        out.append("\n" + DEFAULT_USER_NOTICE)
    return "".join(out)


def uploaded_results_batch():
    """Several results in one request, one per line, each in the /UploadedResults format.

    The answer has a line ``<n>: <message>`` for the n-th result (from 1), with
    the OK or ERROR message /UploadedResults gives for it (without the time it
    took), or ``OK. ERROR: the result could not be read.``, and each priority
    battle on a line of its own, ``[BotA,BotB]``, as /UploadedResults sends it.
    The username reminder comes once after the numbered lines, and the last
    line is ``<count> results handled in <time>ms``.
    """
    starttime = time.time()
    lines = [line.strip() for line in request.get_data(as_text=True).splitlines()]
    lines = [line for line in lines if line]
    if not lines:
        return "ERROR: no results in the request", 400
    if len(lines) > MAX_BATCH_SIZE:
        return ("ERROR: %d results in one request, at most %d are allowed" % (len(lines), MAX_BATCH_SIZE)), 413

    out = []
    default_user = False
    for n, line in enumerate(lines, 1):
        results = _parse(line)
        try:
            accepted, message, prio_string = _queue_result(results)
        except (ValueError, OverflowError, OSError):
            # A value that cannot be read, e.g. the time, which will not change if the line is sent again.
            # Other errors fail the request, so the client keeps the results and sends them again, where
            # the results queued before the error are discarded as repeated.
            logging.exception("Unreadable result %d in batch: %s", n, line)
            accepted, message, prio_string = False, "OK. ERROR: the result could not be read.", None
        if prio_string:
            out.append(prio_string.strip() + "\n")
        out.append("%d: %s\n" % (n, message.replace("\n", " ")))
        if accepted and results.get("user") == "Put_Your_Name_Here":
            default_user = True
    if default_user:
        out.append(DEFAULT_USER_NOTICE + "\n")
    out.append("%d results handled in %sms\n" % (len(lines), _elapsed_ms(starttime)))
    return "".join(out)
